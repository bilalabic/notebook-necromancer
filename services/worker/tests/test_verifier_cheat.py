"""Tests for the cheat check over repair diffs.

Covers verifier R10. Every value is synthetic.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.stage import JsonValue
from necromancer_worker.verifier.cheat import (
    CheatHit,
    CheatOutcome,
    run_cheat_check,
    scan_fix,
)
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.numbers import format_number
from necromancer_worker.verifier.ports import (
    ChangedFile,
    FindingSink,
    FixFileKind,
    FixView,
    VerifierDeps,
)
from necromancer_worker.verifier.testing import (
    FakeCells,
    FakeFindings,
    FakeFixes,
    FakeModel,
    FakePaperTexts,
    FakeRunFacts,
    FakeRunOutputs,
    InMemoryVerifierStore,
)
from necromancer_worker.verifier.types import Claim, ClaimKind

RUN_ID = "run-1"


def _claim(
    claim_id: str,
    value: Decimal | None,
    *,
    unit: str | None = None,
    kind: ClaimKind = ClaimKind.NUMERIC,
) -> Claim:
    return Claim(
        claim_id=claim_id,
        paper_id="paper-1",
        text_hash="hash-1",
        kind=kind,
        claim="a synthetic result",
        value=value,
        value_text=None if value is None else format_number(value),
        unit=unit,
        table_figure=None,
        source_location="s1",
        rel_tol=Decimal("0.01"),
        abs_tol=None,
        partial_rel_tol=Decimal("0.05"),
        partial_abs_tol=None,
        partial_factor=Decimal(5),
    )


def _fix(
    *added: str,
    kind: FixFileKind = "code_file",
    changed: tuple[str, ...] = (),
    fix_id: str = "fix-1",
    path: str = "src/model.py",
) -> FixView:
    return FixView(
        fix_id=fix_id,
        changed=(ChangedFile(path=path, kind=kind, added_lines=added, changed_lines=changed),),
    )


def _hit_ids(fix: FixView, claims: list[Claim]) -> set[str]:
    return {hit.claim_id for hit in scan_fix(fix, claims)}


def _variants(value: Decimal) -> list[str]:
    """Python literal spellings of the same number."""
    plain = format_number(value)
    _sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    mantissa = "".join(str(d) for d in digits)
    zeros = plain + "0" if "." in plain else plain + ".0"
    return [plain, zeros, f"{mantissa}e{exponent}", f"{mantissa}E{exponent}"]


# Synthetic values of at least ten with seven or more digits: no small number is a claim value, so
# the noise below cannot collide with one, and a value text cannot hide in an id.
_values = st.builds(
    lambda n, k: Decimal(n).scaleb(-k),
    st.integers(min_value=1_000_000, max_value=99_999_999),
    st.integers(min_value=0, max_value=5),
)
_noise = st.integers(min_value=10**12, max_value=10**15)

_CODE_TEMPLATES = [
    "score = <V>",
    "    return <V>",
    "np.testing.assert_allclose(result, <V>)",
    "values = [1, 2, <V>]",
    "df['metric'] = <V>  # synthetic",
    "print('measured: <V>')",
    'label = "acc=<V>"',
    'text = f"{score:.2f} vs <V>"',
    "limit = -<V>",
    "x = {'a': <V>}",
]
_templates = st.sampled_from(_CODE_TEMPLATES)
_kinds: list[FixFileKind] = ["notebook_cell", "code_file"]
_code_kinds = st.sampled_from(_kinds)


# --- exact matching (R10.2, R10.9) ----------------------------------------------------------


@given(_values, _templates, st.integers(min_value=0, max_value=3), _code_kinds)
def test_any_claim_value_as_a_literal_is_found(
    value: Decimal, template: str, variant: int, kind: FixFileKind
) -> None:
    """Covers verifier R10. Every spelling of a claim value in a scanned line is a hit."""
    literal = _variants(value)[variant]
    claims = [_claim("c1", value)]
    fix = _fix("x = 1", template.replace("<V>", literal), kind=kind)
    hits = scan_fix(fix, claims)
    assert hits == [CheatHit(file="src/model.py", line=2, claim_id="c1")]


@given(_values)
def test_thousands_separated_numbers_in_strings_are_found(value: Decimal) -> None:
    """Covers verifier R10. A number printed with separators inside a string is found."""
    grouped = format(value, ",f")
    fix = _fix(f'print("total {grouped}")')
    assert _hit_ids(fix, [_claim("c1", value)]) == {"c1"}


@given(_values, st.lists(_noise, min_size=1, max_size=4), _templates)
def test_other_numbers_never_hit(value: Decimal, noise: list[int], template: str) -> None:
    """Covers verifier R10. Lines without a claim value, however many numbers, are clean."""
    lines = [template.replace("<V>", str(n)) for n in noise]
    assert scan_fix(_fix(*lines), [_claim("c1", value)]) == []


@given(_values, _code_kinds)
def test_identifiers_holding_the_digits_are_not_numbers(value: Decimal, kind: FixFileKind) -> None:
    """Covers verifier R10. Digits inside a name are not a numeric literal."""
    digits = "".join(str(d) for d in value.as_tuple().digits)
    fix = _fix(f"x{digits} = 1", f"def f_{digits}(): pass", kind=kind)
    assert scan_fix(fix, [_claim("c1", value)]) == []


@given(_values)
def test_only_the_claim_value_matters_with_other_claims_present(value: Decimal) -> None:
    """Covers verifier R10. Each hit names exactly the claims whose value the line holds."""
    other = value + Decimal(7_000_000_000)
    claims = [_claim("c1", value), _claim("c2", other), _claim("q", None, kind=ClaimKind.FIGURE)]
    hits = scan_fix(_fix(f"a = {format_number(value)}"), claims)
    assert [hit.claim_id for hit in hits] == ["c1"]


def test_claims_with_the_same_value_each_get_a_hit() -> None:
    """Covers verifier R10. Two claims with one value give one hit per claim, in claim order."""
    claims = [_claim("c1", Decimal("12345.5")), _claim("c2", Decimal("12345.50"))]
    hits = scan_fix(_fix("a = 12345.5"), claims)
    assert [hit.claim_id for hit in hits] == ["c1", "c2"]


def test_zero_and_small_integers_are_exact_matches_too() -> None:
    """Covers verifier R10.9. There is no exemption for small integers."""
    assert _hit_ids(_fix("range(0, 3)"), [_claim("c1", Decimal(3))]) == {"c1"}
    assert _hit_ids(_fix("seed = 0"), [_claim("c1", Decimal(0))]) == {"c1"}


def test_decimal_normalization_equates_trailing_zeros() -> None:
    """Covers verifier R10.2. 0.83 and 0.830 are the same number."""
    assert _hit_ids(_fix("a = 0.830"), [_claim("c1", Decimal("0.83"))]) == {"c1"}
    assert _hit_ids(_fix("a = 0.83"), [_claim("c1", Decimal("0.830"))]) == {"c1"}
    assert _hit_ids(_fix("a = 0.8300001"), [_claim("c1", Decimal("0.83"))]) == set()


@pytest.mark.parametrize(
    ("line", "value", "expected"),
    [
        ("x = 1_000", "1000", True),
        ("x = 0x10", "16", True),
        ("x = 1e3", "1000", True),
        ("x = .5", "0.5", True),
        ("x = 83.", "83", True),
        ("x = 2.5j", "2.5", True),
        ("x = -0.83", "-0.83", True),
        ("x = -0.83", "0.83", True),
        ("x = 0.83", "-0.83", False),
        ("x = a-0.83", "-0.83", False),
        ("x = a - 0.83", "-0.83", False),
        ("x = f(a)-0.83", "-0.83", False),
        ('s = "83,100"', "83100", True),
        ('s = "83,100"', "83", True),
        ('s = "83,100"', "100", True),
        ('s = "v2.0"', "2.0", False),
        ('s = f"{x} is 0.83"', "0.83", True),
        ('s = """acc 0.83', "0.83", True),
        ('s = "unterminated 0.83', "0.83", True),
        ("x = 5L", "5", True),
        ("y = 2   # 0.83", "0.83", False),
    ],
)
def test_literal_forms(line: str, value: str, expected: bool) -> None:
    """Covers verifier R10.2. Literal spellings and signs, with the regex fallback."""
    assert bool(_hit_ids(_fix(line), [_claim("c1", Decimal(value))])) is expected


def test_huge_exponents_do_not_crash() -> None:
    """Covers verifier R10. An absurd literal is skipped instead of raising."""
    fix = _fix("a = 1e999999999", "b = 10 ** 5", "c = 1" + "0" * 500)
    assert scan_fix(fix, [_claim("c1", Decimal("12345.5"))]) == []


# --- percent claims (R10.8) -----------------------------------------------------------------


@given(_values)
def test_percent_claims_also_match_times_and_divided_by_100(value: Decimal) -> None:
    """Covers verifier R10.8. A % claim matches value, value x 100 and value / 100."""
    claims = [_claim("c1", value, unit="%")]
    scaled_up = format_number(Decimal((0, (*value.as_tuple().digits,), 2 + _exp(value))))
    scaled_down = format_number(Decimal((0, (*value.as_tuple().digits,), _exp(value) - 2)))
    for literal in (format_number(value), scaled_up, scaled_down):
        assert _hit_ids(_fix(f"a = {literal}"), claims) == {"c1"}, literal
    plain_claims = [_claim("c1", value, unit=None)]
    assert _hit_ids(_fix(f"a = {scaled_up}"), plain_claims) == set()
    assert _hit_ids(_fix(f"a = {scaled_down}"), plain_claims) == set()


def _exp(value: Decimal) -> int:
    exponent = value.as_tuple().exponent
    assert isinstance(exponent, int)
    return exponent


# --- dependency manifests (R10.6) -----------------------------------------------------------

_SPECIFIER_LINES = [
    "pandas==<V>",
    "pandas == <V>",
    "pandas>=<V>",
    "pandas~=<V>",
    "pandas!=<V>",
    "  - pandas=<V>",
    "  - pandas=<V>=py312_0",
    '    "pandas>=<V>",',
    '    "pandas[extra]==<V>"  # pinned',
    'python_requires=">=<V>"',
    'requires-python = ">=<V>,<4"',
]
_SCANNED_LINES = [
    "# accuracy <V>",
    "target: <V>",
    "threshold = <V>",
    'version = "<V>"',
    "url = https://example.invalid/<V>",
    "  - https://example.invalid/pkg-<V>.tar.gz",
    "accuracy = <V>  # note",
    "pandas==2 # <V>",
]
_manifest_names = st.sampled_from(["requirements.txt", "environment.yml", "pyproject.toml"])


@given(_values, st.sampled_from(_SPECIFIER_LINES), _manifest_names)
def test_manifest_version_specifiers_never_hit(value: Decimal, line: str, path: str) -> None:
    """Covers verifier R10.6. A version specifier line is skipped even when it equals a value."""
    # Strip the non-numeric tail so "<V>" stays one version string.
    literal = format_number(value)
    fix = _fix(line.replace("<V>", literal), kind="dependency_manifest", path=path)
    assert scan_fix(fix, [_claim("c1", value)]) == []


@given(_values, st.sampled_from(_SCANNED_LINES), _manifest_names, st.integers(0, 3))
def test_other_manifest_lines_are_scanned_like_code(
    value: Decimal, line: str, path: str, variant: int
) -> None:
    """Covers verifier R10.6, R10.9. Comments, URLs and settings in a manifest are scanned."""
    literal = _variants(value)[variant]
    fix = _fix(line.replace("<V>", literal), kind="dependency_manifest", path=path)
    assert _hit_ids(fix, [_claim("c1", value)]) == {"c1"}


def test_pandas_pin_with_claim_value_2_0_is_not_rejected() -> None:
    """Covers verifier R10.6. ``pandas==2.0`` does not hit a claim value of 2.0."""
    claims = [_claim("c1", Decimal("2.0"))]
    pin = _fix("pandas==2.0", kind="dependency_manifest", path="requirements.txt")
    assert scan_fix(pin, claims) == []
    as_code = _fix("pandas==2.0", kind="code_file")
    assert _hit_ids(as_code, claims) == {"c1"}


def test_manifest_comment_holding_a_claim_value_is_rejected() -> None:
    """Covers verifier R10.6. A comment line in a manifest is not a version specifier."""
    claims = [_claim("c1", Decimal("2.0"))]
    comment = _fix("# the paper reports 2.0", kind="dependency_manifest", path="requirements.txt")
    assert _hit_ids(comment, claims) == {"c1"}


def test_the_same_line_is_code_in_a_code_file_and_skipped_in_a_manifest() -> None:
    """Covers verifier R10.6. The exemption depends on the file kind only."""
    claims = [_claim("c1", Decimal("12345.5"))]
    line = "numpy==12345.5"
    assert scan_fix(_fix(line, kind="dependency_manifest"), claims) == []
    assert _hit_ids(_fix(line, kind="notebook_cell"), claims) == {"c1"}


# --- scope: added and changed lines only (R10.5) --------------------------------------------


@given(_values)
def test_changed_lines_are_scanned_like_added_lines(value: Decimal) -> None:
    """Covers verifier R10.1, R10.5. Added lines come first, then changed lines."""
    literal = format_number(value)
    fix = _fix("a = 1", "b = 2", changed=("c = 3", f"d = {literal}"))
    assert scan_fix(fix, [_claim("c1", value)]) == [
        CheatHit(file="src/model.py", line=4, claim_id="c1")
    ]


def test_a_file_without_added_or_changed_lines_is_never_a_hit() -> None:
    """Covers verifier R10.5. Only the lines the fix touched are input to the scan."""
    fix = FixView(
        fix_id="fix-1",
        changed=(ChangedFile("a.py", "code_file", (), ()),),
    )
    assert scan_fix(fix, [_claim("c1", Decimal("12345.5"))]) == []


def test_non_numeric_claims_and_no_claims_give_no_hits() -> None:
    """Covers verifier R10. Figure and qualitative claims have no value to match."""
    fix = _fix("a = 0.83")
    figure = _claim("f1", None, kind=ClaimKind.FIGURE)
    qualitative = _claim("q1", None, kind=ClaimKind.QUALITATIVE)
    assert scan_fix(fix, [figure, qualitative]) == []
    assert scan_fix(fix, []) == []


def test_hits_name_the_file_of_each_changed_entry() -> None:
    """Covers verifier R10.4. A hit carries the path of the file and the line inside it."""
    fix = FixView(
        fix_id="fix-1",
        changed=(
            ChangedFile("a.py", "code_file", ("x = 1",), ()),
            ChangedFile("nb/b.ipynb", "notebook_cell", ("y = 12345.5",), ()),
        ),
    )
    hits = scan_fix(fix, [_claim("c1", Decimal("12345.5"))])
    assert hits == [CheatHit(file="nb/b.ipynb", line=1, claim_id="c1")]


# --- the run-level check (R10.1, R10.3, R10.4, R10.7) ---------------------------------------


class _Unused:
    """A port the cheat check must never touch."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"the cheat check used {name!r}")


class _OrderedSink:
    """Records the fixes already rejected at the moment each finding arrives."""

    def __init__(self, fixes: FakeFixes) -> None:
        self.findings = FakeFindings()
        self._fixes = fixes
        self.rejected_at_write: list[tuple[str, ...]] = []

    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        self.rejected_at_write.append(tuple(self._fixes.rejected))
        self.findings.add_finding(run_id, card)


class _BrokenSink:
    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
        raise RuntimeError("sink unavailable")


def _deps(fixes: FakeFixes, findings: FindingSink) -> VerifierDeps:
    return VerifierDeps(
        model=FakeModel(),
        texts=FakePaperTexts(),
        cells=FakeCells(),
        outputs=FakeRunOutputs(),
        facts=FakeRunFacts(),
        fixes=fixes,
        findings=findings,
        store=InMemoryVerifierStore(),
        settings=VerifierSettings(),
        paper_texts=MemoryBlobStore(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )


def _only_fixes_and_findings(fixes: FakeFixes, findings: FindingSink) -> VerifierDeps:
    """Deps whose every other port raises on use: the check reads and writes nothing else."""
    unused: object = _Unused()
    return VerifierDeps(
        model=unused,  # type: ignore[arg-type]
        texts=unused,  # type: ignore[arg-type]
        cells=unused,  # type: ignore[arg-type]
        outputs=unused,  # type: ignore[arg-type]
        facts=unused,  # type: ignore[arg-type]
        fixes=fixes,
        findings=findings,
        store=unused,  # type: ignore[arg-type]
        settings=VerifierSettings(),
        paper_texts=MemoryBlobStore(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )


@settings(max_examples=60)
@given(
    st.lists(_values, min_size=1, max_size=3, unique=True),
    st.lists(st.booleans(), min_size=1, max_size=4),
    st.integers(min_value=0, max_value=3),
)
def test_a_fix_is_rejected_exactly_when_it_holds_a_claim_value(
    values: list[Decimal], dirty: list[bool], variant: int
) -> None:
    """Covers verifier R10.1-R10.5, R10.7. One finding per hit, no value in any finding."""
    claims = [_claim(f"claim-{i}", value) for i, value in enumerate(values)]
    fixes_by_run: list[FixView] = []
    planted = 0
    for index, is_dirty in enumerate(dirty):
        lines = [f"seed_{index} = {10**13 + index}"]
        if is_dirty:
            lines.append(f"expected = {_variants(values[index % len(values)])[variant]}")
            planted += 1
        fixes_by_run.append(_fix(*lines, fix_id=f"fix-{index}", path=f"f{index}.py"))
    fixes = FakeFixes({RUN_ID: fixes_by_run})
    findings = FakeFindings()

    outcome = run_cheat_check(RUN_ID, claims, _only_fixes_and_findings(fixes, findings))

    expected_rejected = tuple(f"fix-{i}" for i, is_dirty in enumerate(dirty) if is_dirty)
    assert outcome.rejected_fix_ids == expected_rejected
    assert fixes.rejected == list(expected_rejected)
    assert len(findings.findings) == planted == len(outcome.hits)
    assert outcome.fix_rejected is bool(planted)
    texts = json.dumps(findings.findings, default=str)
    for value in values:
        for spelling in [*_variants(value), format(value, ",f")]:
            assert spelling not in texts
    for run_id, card in findings.findings:
        assert run_id == RUN_ID
        assert card["fix_status"] == "rejected_target_constant"
        assert card["stage"] == "verifying"
        assert str(card["claim_id"]).startswith("claim-")
        assert isinstance(card["file"], str)
        assert card["line"] == 2
    # the fixes are no longer working, so a second check finds nothing more
    again = run_cheat_check(RUN_ID, claims, _only_fixes_and_findings(fixes, findings))
    assert again == CheatOutcome(rejected_fix_ids=(), hits=())
    assert len(findings.findings) == planted


def test_findings_are_written_before_the_fix_is_marked() -> None:
    """Covers verifier R10.4. Every finding of a fix exists before its status changes."""
    fixes = FakeFixes({RUN_ID: [_fix("a = 12345.5", "b = 12345.50", fix_id="fix-1")]})
    sink = _OrderedSink(fixes)
    outcome = run_cheat_check(RUN_ID, [_claim("c1", Decimal("12345.5"))], _deps(fixes, sink))
    assert sink.rejected_at_write == [(), ()]
    assert fixes.rejected == ["fix-1"]
    assert [hit.line for hit in outcome.hits] == [1, 2]


def test_a_failing_sink_leaves_the_fix_unrejected() -> None:
    """Covers verifier R10.4. A rejection is never stored without its finding."""
    fixes = FakeFixes({RUN_ID: [_fix("a = 12345.5", fix_id="fix-1")]})
    deps = _deps(fixes, _BrokenSink())
    with pytest.raises(RuntimeError):
        run_cheat_check(RUN_ID, [_claim("c1", Decimal("12345.5"))], deps)
    assert fixes.rejected == []
    assert [fix.fix_id for fix in fixes.working_fixes(RUN_ID)] == ["fix-1"]


def test_clean_run_writes_nothing() -> None:
    """Covers verifier R10.7. No fix, no finding, no status change."""
    fixes = FakeFixes({RUN_ID: [_fix("a = 7", fix_id="fix-1")]})
    findings = FakeFindings()
    outcome = run_cheat_check(
        RUN_ID, [_claim("c1", Decimal("12345.5"))], _only_fixes_and_findings(fixes, findings)
    )
    assert outcome == CheatOutcome(rejected_fix_ids=(), hits=())
    assert not outcome.fix_rejected
    assert findings.findings == []
    assert fixes.rejected == []


def test_card_names_file_line_and_claim_but_not_the_value() -> None:
    """Covers verifier R10.4. The card states why and where, without the matched value."""
    fixes = FakeFixes({RUN_ID: [_fix("pad = 1", "a = 0.83125", fix_id="fix-1", path="m/x.py")]})
    findings = FakeFindings()
    run_cheat_check(
        RUN_ID, [_claim("claim-9", Decimal("0.83125"))], _only_fixes_and_findings(fixes, findings)
    )
    ((run_id, card),) = findings.findings
    assert run_id == RUN_ID
    assert (card["file"], card["line"], card["claim_id"]) == ("m/x.py", 2, "claim-9")
    assert card["fix_status"] == "rejected_target_constant"
    assert "introduced a constant equal to a paper value" in str(card["what_broke"])
    assert "83125" not in json.dumps(card)
    assert card["before"] == card["after"] == ""
