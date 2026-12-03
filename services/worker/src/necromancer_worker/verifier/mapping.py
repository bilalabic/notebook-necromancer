"""Deterministic claim-to-cell mapping from cell sources (no model call).

Covers verifier R4.1, R4.2 and, through the source-only locators, R6.1 and R6.3.

A claim maps deterministically when exactly one cell's source writes or displays a file or title
that names the claim's ``table_figure`` (``savefig``, ``to_csv``, ``to_latex``, ``write_image``,
``display``). Cell sources are read with ``ast`` where they parse (IPython magic lines are blanked
first) and with a string-aware regex scan otherwise. Locators come from the cell source and the
claim's description and ``table_figure`` only; the paper value, its text and every cell output are
never read, so the place the produced value is read from is fixed before any output is seen.

Anything this pass cannot decide with certainty stays pending: an ambiguous match is never guessed.
The model fallback and the unmapped record are the next step's job.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Sequence
from dataclasses import dataclass

from necromancer_worker.core.stage import StageContext
from necromancer_worker.verifier.ports import CellView, VerifierDeps
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimMapping,
    Locator,
    MappingMethod,
)

_PRODUCER_SINKS = frozenset({"savefig", "to_csv", "to_latex", "write_image"})
_SINKS = _PRODUCER_SINKS | {"display"}

_REF = re.compile(
    r"(?<![a-z0-9])(figure|fig|table|tab|tbl)[\s._\-]*0*(\d+)(?:\(([a-z])\)|([a-z]))?(?![a-z0-9])"
)
_FILE_LIKE = re.compile(r"\.[A-Za-z0-9]{1,5}$")
_SINK_CALL = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(sorted(_SINKS)) + r")\s*\(")
_STRING_LITERAL = re.compile(r"\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'")
_WORD = re.compile(r"[a-z]+")
_FAMILY_ALIASES = {
    "figure": "fig",
    "fig": "fig",
    "table": "table",
    "tab": "table",
    "tbl": "table",
}
_FAMILY_SPELLINGS = {"fig": ("fig", "figure"), "table": ("table", "tab", "tbl")}

_RefKey = tuple[str, str, str]  # (family, number, panel suffix)


@dataclass(frozen=True, slots=True)
class MappingPass:
    """Result of the deterministic pass: mappings made and the claims left for the fallback."""

    mappings: tuple[ClaimMapping, ...]
    pending: tuple[Claim, ...]


@dataclass(frozen=True, slots=True)
class _NameUse:
    """A string literal handed to a sink call in a cell source."""

    sink: str
    text: str


@dataclass(frozen=True, slots=True)
class _PrintUse:
    """A ``print`` call: the literal text printed before its first value and its value count."""

    label: str | None
    values: int


@dataclass(frozen=True, slots=True)
class _CellScan:
    names: tuple[_NameUse, ...]
    prints: tuple[_PrintUse, ...]
    uncertain_prints: bool  # a print sits in a loop, branch, function or uses starred args


# --- reference keys ------------------------------------------------------------------------


def _ref_keys(text: str) -> set[_RefKey]:
    """Normalized (family, number, panel) references found in ``text`` (``Fig. 3b`` -> fig,3,b)."""
    keys: set[_RefKey] = set()
    for match in _REF.finditer(text.lower()):
        suffix = match.group(3) or match.group(4) or ""
        keys.add((_FAMILY_ALIASES[match.group(1)], match.group(2), suffix))
    return keys


def _claim_key(table_figure: str | None) -> _RefKey | None:
    """The reference the claim names; the first one when the text names several."""
    if not table_figure:
        return None
    match = _REF.search(table_figure.lower())
    if match is None:
        return None
    suffix = match.group(3) or match.group(4) or ""
    return (_FAMILY_ALIASES[match.group(1)], match.group(2), suffix)


def _basename(text: str) -> str:
    return re.split(r"[\\/]", text.strip())[-1]


def _is_file_like(text: str) -> bool:
    return bool(_FILE_LIKE.search(text.strip())) and "\n" not in text


def _is_exact_stem(file_name: str, key: _RefKey) -> bool:
    """True when the file stem is just the reference (``fig3.png`` for Figure 3)."""
    stem = _FILE_LIKE.sub("", file_name.lower())
    squashed = re.sub(r"[^a-z0-9]", "", stem)
    family, number, suffix = key
    return squashed in {f"{name}{number}{suffix}" for name in _FAMILY_SPELLINGS[family]}


# --- cell source scanning ------------------------------------------------------------------


def _blank_magics(source: str) -> str:
    """Replace IPython magic and shell lines by ``pass`` so the rest of the cell parses."""
    lines = []
    for line in source.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("%", "!")):
            lines.append(line[: len(line) - len(stripped)] + "pass")
        else:
            lines.append(line)
    return "\n".join(lines)


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _string_literals(node: ast.AST) -> list[str]:
    return [
        child.value
        for child in ast.walk(node)
        if isinstance(child, ast.Constant) and isinstance(child.value, str)
    ]


_Piece = tuple[str, str]  # ("text", literal) or ("value", "")


def _pieces(node: ast.expr) -> list[_Piece]:
    """Split a printed expression into literal text and value placeholders, in print order."""
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return [("text", node.value)]
        return [("value", "")]
    if isinstance(node, ast.JoinedStr):
        out: list[_Piece] = []
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                out.append(("text", part.value))
            else:
                out.append(("value", ""))
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _pieces(node.left) + _pieces(node.right)
    if (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Mod)
        and isinstance(node.left, ast.Constant)
        and isinstance(node.left.value, str)
    ):
        head, found, _ = node.left.value.partition("%")
        return [("text", head), ("value", "")] if found else [("text", head)]
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
    ):
        head, found, _ = node.func.value.value.partition("{")
        return [("text", head), ("value", "")] if found else [("text", head)]
    return [("value", "")]


def _print_use(call: ast.Call) -> tuple[_PrintUse, bool]:
    """The label and value count of a ``print`` call, and whether its shape is irregular."""
    irregular = any(isinstance(arg, ast.Starred) for arg in call.args)
    irregular = irregular or any(
        kw.arg in {"sep", "file"} or kw.arg is None for kw in call.keywords
    )
    label_parts: list[str] = []
    values = 0
    for arg in call.args:
        if isinstance(arg, ast.Starred):
            continue
        for kind, text in _pieces(arg):
            if kind == "value":
                values += 1
            elif values == 0:
                label_parts.append(text)
        if values == 0:
            label_parts.append(" ")
    label = None if irregular else ("".join(label_parts).strip() or None)
    return _PrintUse(label=label, values=values), irregular


class _Scanner(ast.NodeVisitor):
    """Collects sink string literals and print calls from a parsed cell."""

    def __init__(self) -> None:
        self.names: list[_NameUse] = []
        self.prints: list[tuple[int, int, _PrintUse]] = []
        self.uncertain = False
        self._depth = 0

    def _nested(self, node: ast.AST) -> None:
        self._depth += 1
        self.generic_visit(node)
        self._depth -= 1

    visit_For = visit_AsyncFor = visit_While = visit_If = visit_Try = _nested
    visit_FunctionDef = visit_AsyncFunctionDef = visit_Lambda = _nested
    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _nested

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node)
        if name in _SINKS:
            for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                self.names.extend(_NameUse(sink=name, text=text) for text in _string_literals(arg))
        if isinstance(node.func, ast.Name) and node.func.id == "print":
            use, irregular = _print_use(node)
            self.prints.append((node.lineno, node.col_offset, use))
            if irregular or self._depth > 0:
                self.uncertain = True
        self.generic_visit(node)


def _balanced_segment(source: str, open_index: int) -> str:
    """Text between the ``(`` at ``open_index`` and its match, skipping quoted strings."""
    depth = 0
    quote: str | None = None
    i = open_index
    while i < len(source):
        char = source[i]
        if quote:
            if char == "\\":
                i += 1
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return source[open_index + 1 : i]
        i += 1
    return source[open_index + 1 :]


def _regex_scan(source: str) -> _CellScan:
    """Sink string literals of a cell that does not parse; prints are not read."""
    names: list[_NameUse] = []
    for match in _SINK_CALL.finditer(source):
        segment = _balanced_segment(source, match.end() - 1)
        for literal in _STRING_LITERAL.finditer(segment):
            text = literal.group(1) if literal.group(1) is not None else literal.group(2)
            names.append(_NameUse(sink=match.group(1), text=text))
    return _CellScan(names=tuple(names), prints=(), uncertain_prints=True)


def _scan_cell(source: str) -> _CellScan:
    try:
        tree = ast.parse(_blank_magics(source))
    except (SyntaxError, ValueError):
        return _regex_scan(source)
    scanner = _Scanner()
    scanner.visit(tree)
    ordered = tuple(use for _, _, use in sorted(scanner.prints, key=lambda item: item[:2]))
    return _CellScan(names=tuple(scanner.names), prints=ordered, uncertain_prints=scanner.uncertain)


# --- choosing the cell and the locator -----------------------------------------------------


def _matching_names(scan: _CellScan, key: _RefKey) -> list[_NameUse]:
    return [use for use in scan.names if key in _ref_keys(use.text)]


def _figure_cell(
    key: _RefKey, scans: Sequence[tuple[CellView, _CellScan]]
) -> tuple[CellView, Locator] | None:
    """The one cell that writes a file for the reference, with a ``figure_file`` locator."""
    found: list[tuple[CellView, list[str]]] = []
    for cell, scan in scans:
        files = sorted(
            {
                _basename(use.text)
                for use in _matching_names(scan, key)
                if use.sink in _PRODUCER_SINKS and _is_file_like(use.text)
            }
        )
        if files:
            found.append((cell, files))
    if len(found) != 1:
        return None
    cell, files = found[0]
    exact = [name for name in files if _is_exact_stem(name, key)]
    chosen = exact if exact else files
    if len(chosen) != 1:
        return None
    return cell, Locator(kind="figure_file", file_name=chosen[0])


def _numeric_cell(
    key: _RefKey, scans: Sequence[tuple[CellView, _CellScan]]
) -> tuple[CellView, _CellScan] | None:
    """The one cell that writes (preferred) or displays the reference."""
    producers = [
        (cell, scan)
        for cell, scan in scans
        if any(use.sink in _PRODUCER_SINKS for use in _matching_names(scan, key))
    ]
    pool = producers or [(cell, scan) for cell, scan in scans if _matching_names(scan, key)]
    return pool[0] if len(pool) == 1 else None


def _tokens(text: str) -> set[str]:
    """Lower-case letter words of at least two letters, plural ``s`` removed."""
    return {
        word[:-1] if len(word) > 3 and word.endswith("s") else word
        for word in _WORD.findall(text.lower())
        if len(word) >= 2
    }


def _numeric_locator(claim: Claim, scan: _CellScan) -> Locator | None:
    """A labeled or ordinal locator chosen from the cell's prints and the claim's wording."""
    claim_tokens = _tokens(claim.claim)
    labeled = [use for use in scan.prints if use.label is not None and use.values > 0]
    scored = [(len(_tokens(use.label or "") & claim_tokens), use.label) for use in labeled]
    best = max((score for score, _ in scored), default=0)
    if best > 0:
        labels = {label for score, label in scored if score == best}
        if len(labels) == 1:
            return Locator(kind="labeled_value", label=next(iter(labels)))
    if len(scan.prints) == 1 and scan.prints[0].values == 1:
        only = scan.prints[0]
        if only.label is not None:
            return Locator(kind="labeled_value", label=only.label)
        if not scan.uncertain_prints:
            return Locator(kind="ordinal_value", ordinal=1)
    return None


def map_claims(
    ctx: StageContext,
    claims: Sequence[Claim],
    cells: Sequence[CellView],
    deps: VerifierDeps,
) -> MappingPass:
    """Map claims to producing cells by cell source alone; no model call is made.

    Figure claims need a cell that writes a file named for the reference (``figure_file``).
    Numeric claims map to the cell that writes or displays the reference, with a labeled locator
    when a printed label matches the claim wording, else an ordinal locator when the cell prints a
    single value. Qualitative claims and every claim the pass cannot place with certainty are
    returned as pending.
    """
    del deps  # the fallback in the next step uses the model; this pass never does
    ordered = sorted(cells, key=lambda cell: (cell.notebook_path, cell.index))
    scans = [(cell, _scan_cell(cell.source)) for cell in ordered]
    mappings: list[ClaimMapping] = []
    pending: list[Claim] = []
    for claim in claims:
        key = _claim_key(claim.table_figure)
        mapped: tuple[CellView, Locator] | None = None
        if key is not None and claim.kind is ClaimKind.FIGURE:
            mapped = _figure_cell(key, scans)
        elif key is not None and claim.kind is ClaimKind.NUMERIC:
            found = _numeric_cell(key, scans)
            if found is not None:
                locator = _numeric_locator(claim, found[1])
                if locator is not None:
                    mapped = (found[0], locator)
        if mapped is None:
            pending.append(claim)
            continue
        cell, locator = mapped
        mappings.append(
            ClaimMapping(
                run_id=ctx.run_id,
                claim_id=claim.claim_id,
                cell_id=cell.cell_id,
                snapshot_id=cell.snapshot_id,
                method=MappingMethod.DETERMINISTIC,
                locator=locator,
            )
        )
    return MappingPass(mappings=tuple(mappings), pending=tuple(pending))
