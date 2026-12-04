"""Cheat check: reject repairs that write a paper's value into the code.

Covers verifier R10. Only the added and changed lines of a fix are scanned. A line is flagged when
it holds a number equal to a numeric claim's value after decimal normalization (and, for ``%``
claims, that value times or divided by 100). The only exemption is a package version specifier in
a dependency manifest (R10.6). A hit writes a finding that names the file, line and claim id but
never the value, and then marks the fix ``rejected_target_constant``; the verifier writes no run
outcome here (R10.7).
"""

from __future__ import annotations

import io
import re
import tokenize
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.verifier.numbers import normalize
from necromancer_worker.verifier.ports import FixView, VerifierDeps
from necromancer_worker.verifier.types import Claim, ClaimKind

# Numbers beyond this many digits of magnitude can never equal a parsed claim value.
_MAX_ADJUSTED = 400

# A minus sign counts as a sign (not a subtraction) unless an operand ends right before it.
_OPERAND_END = r"[\w.)\]}]"
_NUMBER_PATTERNS = (
    re.compile(
        rf"(?:(?<!{_OPERAND_END})(?P<neg>-))?(?<![\w.])"
        r"(?P<num>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    ),
    re.compile(
        rf"(?:(?<!{_OPERAND_END})(?P<neg>-))?(?<![\w.,])"
        r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?)"
    ),
)
_FSTRING_MIDDLE = getattr(tokenize, "FSTRING_MIDDLE", -1)
_STRING_TOKENS = frozenset({tokenize.STRING, _FSTRING_MIDDLE})

# Manifest lines that are version specifiers (R10.6); every other manifest line is scanned.
# A requirement with a comparison operator; a bare ``=`` is a conda spec and takes no spaces.
_REQUIREMENT = re.compile(
    r'^\s*-?\s*"?[A-Za-z0-9_.\-\[\]]+\s*(==|>=|<=|~=|!=|>|<)\s*[^\s"#]+"?,?\s*(?P<comment>#.*)?$'
)
_CONDA_SPEC = re.compile(
    r'^\s*-?\s*"?[A-Za-z0-9_.\-\[\]]+=[^\s="#]+(=[^\s"#]+)?"?,?\s*(?P<comment>#.*)?$'
)
_PYTHON_REQUIRES = re.compile(
    r"""^\s*(?:python_requires|requires-python)\s*[=:]\s*["']?"""
    r"""(?:[<>=!~]=?\s*)?[\d.*]+(?:\s*,\s*(?:[<>=!~]=?\s*)?[\d.*]+)*["']?,?\s*(?P<comment>#.*)?$"""
)
_SPECIFIER_FORMS = (_REQUIREMENT, _CONDA_SPEC, _PYTHON_REQUIRES)

_LOG_LOCATION = "logs/{run_id}/verifying.log"


@dataclass(frozen=True, slots=True)
class CheatHit:
    """One scanned line that holds a claim's value; carries no value (R10.4).

    ``line`` is the 1-based position among the entry's scanned lines: its added lines first,
    then its changed lines.
    """

    file: str
    line: int
    claim_id: str


@dataclass(frozen=True, slots=True)
class CheatOutcome:
    """Result of the cheat check over a run's working fixes."""

    rejected_fix_ids: tuple[str, ...]
    hits: tuple[CheatHit, ...]

    @property
    def fix_rejected(self) -> bool:
        """True when at least one fix was rejected."""
        return bool(self.rejected_fix_ids)


def _shift(value: Decimal, places: int) -> Decimal:
    """Multiply by ``10 ** places`` exactly, without rounding to a context."""
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        return value
    return Decimal((sign, digits, exponent + places))


def _usable(value: Decimal) -> bool:
    return value.is_finite() and (value == 0 or abs(value.adjusted()) <= _MAX_ADJUSTED)


def _targets(claims: Sequence[Claim]) -> dict[Decimal, list[str]]:
    """Map every matching number (normalized) to the ids of the claims it matches."""
    targets: dict[Decimal, list[str]] = {}
    for claim in claims:
        value = claim.value
        if claim.kind is not ClaimKind.NUMERIC or value is None or not _usable(value):
            continue
        forms = [value]
        if (claim.unit or "").strip() == "%":
            forms.extend((_shift(value, 2), _shift(value, -2)))
        for form in forms:
            ids = targets.setdefault(normalize(form), [])
            if claim.claim_id not in ids:
                ids.append(claim.claim_id)
    return targets


def _negated(text: str, start: int) -> bool:
    """Whether a minus sign right before ``start`` is a sign rather than a subtraction."""
    if start < 1 or text[start - 1] != "-":
        return False
    return start == 1 or re.match(_OPERAND_END, text[start - 2]) is None


def _with_sign(value: Decimal, negated: bool) -> list[Decimal]:
    """A literal ``-n`` holds the number ``n`` as well as ``-n``."""
    return [value, -value] if negated else [value]


def _regex_numbers(text: str) -> list[Decimal]:
    """Numbers in free text: plain and thousands-grouped, each with its signed form."""
    found: list[Decimal] = []
    for pattern in _NUMBER_PATTERNS:
        for match in pattern.finditer(text):
            try:
                value = Decimal(match.group("num").replace(",", ""))
            except InvalidOperation:
                continue
            found.extend(_with_sign(value, match.group("neg") is not None))
    return found


def _literal_value(text: str) -> Decimal | None:
    """The value of a Python NUMBER token (underscores, hex, octal, binary, imaginary)."""
    cleaned = text.replace("_", "")
    if cleaned and cleaned[-1] in "jJ":
        cleaned = cleaned[:-1]
    try:
        if cleaned[:2].lower() in {"0x", "0o", "0b"}:
            return Decimal(int(cleaned, 0))
        return Decimal(cleaned)
    except (ValueError, InvalidOperation):
        return None


def _python_numbers(line: str) -> list[Decimal]:
    """Numeric literals and numbers inside strings of one line of Python-like code (R10.2).

    Tokens come from ``tokenize``; when the line does not tokenize on its own (an open triple
    quote, an unterminated string, another language) a regex over the whole line is used.
    """
    found: list[Decimal] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(line + "\n").readline):
            if token.type == tokenize.NUMBER:
                value = _literal_value(token.string)
                if value is not None:
                    found.extend(_with_sign(value, _negated(token.line, token.start[1])))
            elif token.type in _STRING_TOKENS:
                found.extend(_regex_numbers(token.string))
    except (tokenize.TokenError, SyntaxError):
        return _regex_numbers(line)
    return found


def _specifier_comment(line: str) -> str | None:
    """The trailing comment of a version specifier line ("" when none); None for other lines."""
    text = line.rstrip("\r\n")
    for form in _SPECIFIER_FORMS:
        match = form.match(text)
        if match is not None:
            return match.group("comment") or ""
    return None


def _line_matches(line: str, *, manifest: bool, targets: Mapping[Decimal, list[str]]) -> list[str]:
    """Ids of the claims whose value the line holds, in claim order of first appearance."""
    if manifest:
        # The specifier itself is exempt (R10.6); a comment after it is scanned like any text.
        comment = _specifier_comment(line)
        numbers = _regex_numbers(line if comment is None else comment)
    else:
        numbers = _python_numbers(line.rstrip("\r\n"))
    matched: list[str] = []
    for number in numbers:
        if not _usable(number):
            continue
        for claim_id in targets.get(normalize(number), ()):
            if claim_id not in matched:
                matched.append(claim_id)
    return matched


def scan_fix(fix: FixView, claims: Sequence[Claim]) -> list[CheatHit]:
    """Scan the added and changed lines of every file of ``fix`` for claim values (R10.1)."""
    targets = _targets(claims)
    if not targets:
        return []
    order = {claim.claim_id: index for index, claim in enumerate(claims)}
    hits: list[CheatHit] = []
    for entry in fix.changed:
        manifest = entry.kind == "dependency_manifest"
        lines = (*entry.added_lines, *entry.changed_lines)
        for number, text in enumerate(lines, start=1):
            matched = _line_matches(text, manifest=manifest, targets=targets)
            for claim_id in sorted(matched, key=lambda cid: order.get(cid, len(order))):
                hits.append(CheatHit(file=entry.path, line=number, claim_id=claim_id))
    return hits


def _card(run_id: str, hit: CheatHit) -> dict[str, JsonValue]:
    """A finding card for one hit: it names the place and the claim, never the matched value."""
    return {
        "what_broke": (
            "A repair was rejected because it introduced a constant equal to a paper value."
        ),
        "why": (
            "The fix adds a number that equals a value reported in the paper. A result produced "
            "that way is not a measurement, so the fix was rejected and its claims are not checked."
        ),
        "evidence": {
            "excerpt": f"{hit.file}:{hit.line}",
            "log_location": _LOG_LOCATION.format(run_id=run_id),
        },
        "before": "",
        "after": "",
        "fix_status": "rejected_target_constant",
        "class": "plumbing",
        "stage": "verifying",
        "run_id": run_id,
        "claim_id": hit.claim_id,
        "file": hit.file,
        "line": hit.line,
    }


def run_cheat_check(run_id: str, claims: Sequence[Claim], deps: VerifierDeps) -> CheatOutcome:
    """Scan every working fix of ``run_id`` against the paper's ``claims`` (R10.1).

    For each fix with hits, one finding per hit is written first; only then is the fix marked
    ``rejected_target_constant``. A sink that raises leaves the fix unmarked, so a rejection is
    never stored without its finding. No run outcome is written (R10.7).
    """
    rejected: list[str] = []
    all_hits: list[CheatHit] = []
    for fix in tuple(deps.fixes.working_fixes(run_id)):
        hits = scan_fix(fix, claims)
        if not hits:
            continue
        for hit in hits:
            deps.findings.add_finding(run_id, _card(run_id, hit))
        deps.fixes.mark_rejected_target_constant(fix.fix_id)
        rejected.append(fix.fix_id)
        all_hits.extend(hits)
    return CheatOutcome(rejected_fix_ids=tuple(rejected), hits=tuple(all_hits))
