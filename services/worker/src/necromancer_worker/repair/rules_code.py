"""Code rules for plumbing breakage. Covers repair-loop R6.4-R6.7, R7.5.

Four breakage kinds are handled here, each with a deterministic rule:

* ``author-path`` (R6.4): the file name of the missing path is searched among the working-copy
  files and the pre-downloaded data files. One match gives a path to it. Several matches give the
  one that shares the longest path suffix with the missing path. A tie changes nothing and the
  candidates are returned for the diagnosis report.
* ``platform-lock-in`` (R6.5): ``google.colab`` imports and ``drive.mount`` calls become no-ops
  (``pass``), and a ``/kaggle/input/<x>`` path moves into the run's data directory.
* ``cell-order`` (R6.6): the cell that defines the missing name, and the cells it needs, move in
  front of the failing cell. Only cells labeled ``plumbing`` move, and the relative order of every
  other cell is kept, so the relative order of scientific cells never changes.
* ``hardware-fallback`` (R6.7): no rule. A correct CPU fallback depends on the code, so the result
  carries a hint for the repair agent and no proposal.

Every proposal has source ``rule`` (R7.5). A rule only suggests: ``check_proposal`` (the single
gate) still checks every proposal against the cell labels and the literal guard before a trial.
Error text, cell sources and file names come from a paper's repository. They are data: this
module matches them with regular expressions and parses them with ``ast``, and never evaluates,
imports or follows anything in them.
"""

from __future__ import annotations

import ast
import builtins
import posixpath
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from necromancer_worker.repair.breakage import (
    _MAGIC_LINE,
    _NAME_ERROR,
    BreakageKind,
    _DefinedNames,
    _defines_name,
)
from necromancer_worker.repair.protection import label_of
from necromancer_worker.repair.types import (
    CellLabel,
    CellLabelRow,
    Edit,
    FailingStep,
    FixKind,
    FixProposal,
    FixSource,
    RepairCell,
)
from necromancer_worker.repair.units import source_hash
from necromancer_worker.repair.working_copy import WorkingCopy

DEFAULT_DATA_DIR = "/data"

HARDWARE_HINT = (
    "The error shows that the code needs a CUDA device. No rule fixes this: a correct CPU "
    "fallback depends on the code. Propose one only in plumbing code, for example by selecting "
    "the device from what is available. Do not change a model, a parameter or a calculation."
)

_NO_OP = "pass"
_COLAB = "google.colab"
_DRIVE = "drive"
_MISSING_PATH_PATTERNS = (
    re.compile(r"No such file or directory:\s*b?(['\"])(?P<path>.+?)\1"),
    re.compile(r"\bFile\s+b?(['\"])(?P<path>.+?)\1\s+does not exist"),
    re.compile(r"\bFile\s+(?P<path>[^\s'\"]+)\s+does not exist"),
    re.compile(r"(['\"])(?P<path>(?:~|[A-Za-z]:[\\/]|\\\\|/)[^'\"]*)\1"),
)
_SEPARATORS = re.compile(r"[\\/]+")
_UNSAFE_IN_STRING = re.compile(r"['\"\\\n\r]")
_KAGGLE_INPUT = re.compile(r"(?<![\w.\-/])/kaggle/input(?:/(?P<rest>[^\s'\"\\()\[\],]*))?")


@dataclass(frozen=True, slots=True)
class CodeRuleResult:
    """What the code rules found for one breakage.

    ``proposals`` are the fixes to try, in the order to try them. ``candidates`` lists the files
    of a path tie for the diagnosis report. ``hint`` is a text for the repair agent when no rule
    applies.
    """

    proposals: tuple[FixProposal, ...] = ()
    candidates: tuple[str, ...] = ()
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class _Target:
    """A place a rule may edit: one notebook cell or one ``.py`` file."""

    path: str
    cell_id: str | None
    source: str


@dataclass(frozen=True, slots=True)
class _Candidate:
    """A file that has the name of the missing one."""

    path: str
    from_data: bool


# ---------------------------------------------------------------- shared helpers


def _targets(step: FailingStep, wc: WorkingCopy) -> list[_Target]:
    """Every cell and ``.py`` file of the working copy, the failing cell first."""
    cells = [_Target(cell.notebook_path, cell.cell_id, cell.source) for cell in wc.cells]
    files = [
        _Target(path, None, text) for path, text in sorted(wc.files.items()) if path.endswith(".py")
    ]
    ordered = [*cells, *files]
    first = [target for target in ordered if step.cell_id and target.cell_id == step.cell_id]
    return [*first, *(target for target in ordered if target not in first)]


def _proposals(
    kind: FixKind,
    targets: Sequence[_Target],
    rewrite: Callable[[_Target], str],
    describe: str,
    explanation: str,
) -> tuple[FixProposal, ...]:
    """One proposal per target the rewrite changes, and one for all of them when several change.

    An edit replaces the whole source of its target, so ``old`` occurs exactly once. The diff that
    reaches the report is computed from the states, so it still shows only the changed lines.
    """
    edits: list[Edit] = []
    for target in targets:
        new = rewrite(target)
        if target.source and new != target.source:
            edits.append(Edit(path=target.path, old=target.source, new=new, cell_id=target.cell_id))
    groups: list[tuple[Edit, ...]] = [(edit,) for edit in edits]
    if len(edits) > 1:
        groups.append(tuple(edits))
    return tuple(
        FixProposal(
            source=FixSource.RULE,
            kind=kind,
            description=describe if len(group) == 1 else f"{describe} (all {len(group)} places)",
            edits=group,
            explanation=explanation,
        )
        for group in groups
    )


def _statement(line: str) -> ast.stmt | None:
    """The one statement a source line holds, or ``None`` for anything else."""
    text = line.strip()
    if not text or text.startswith("#"):
        return None
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    return body[0] if len(body) == 1 else None


# ---------------------------------------------------------------- author path


def _missing_path(step: FailingStep) -> str | None:
    for pattern in _MISSING_PATH_PATTERNS:
        found = pattern.search(step.message)
        if found is not None and found.group("path"):
            return found.group("path")
    return None


def _spellings(path: str) -> list[str]:
    """The ways the missing path can be written in source, longest first."""
    single = path.replace("\\\\", "\\")
    options = {path, single, single.replace("\\", "\\\\"), single.replace("\\", "/")}
    return sorted(options, key=len, reverse=True)


def _components(path: str) -> list[str]:
    return [part for part in _SEPARATORS.split(path) if part]


def _shared_suffix(left: Sequence[str], right: Sequence[str]) -> int:
    count = 0
    for a, b in zip(reversed(left), reversed(right), strict=False):
        if a != b:
            break
        count += 1
    return count


def _candidates(name: str, wc: WorkingCopy, data_files: Sequence[str]) -> dict[str, _Candidate]:
    """Files of the working copy and of the pre-downloaded data with the missing file's name."""
    found: dict[str, _Candidate] = {}
    for path in (*wc.files, *(cell.notebook_path for cell in wc.cells)):
        if _components(path)[-1:] == [name]:
            found.setdefault("wc:" + path, _Candidate(path, False))
    for path in data_files:
        if _components(path)[-1:] == [name]:
            found.setdefault("data:" + path, _Candidate(path.lstrip("/"), True))
    return found


def _display(candidate: _Candidate, data_dir: str) -> str:
    if candidate.from_data:
        return posixpath.join(data_dir, candidate.path)
    return candidate.path


def _best_candidates(missing: Sequence[str], found: Mapping[str, _Candidate]) -> list[_Candidate]:
    """The candidates with the longest shared path suffix: one winner, or the tied ones."""
    scored = [(_shared_suffix(missing, _components(c.path)), c) for c in found.values()]
    best = max(score for score, _ in scored)
    return [candidate for score, candidate in scored if score == best]


def _author_path(
    step: FailingStep, wc: WorkingCopy, data_files: Sequence[str], data_dir: str
) -> CodeRuleResult:
    missing = _missing_path(step)
    if missing is None:
        return CodeRuleResult()
    parts = _components(missing)
    if not parts:
        return CodeRuleResult()
    found = _candidates(parts[-1], wc, data_files)
    if not found:
        return CodeRuleResult()
    best = _best_candidates(parts, found)
    if len(best) > 1:
        shown = sorted({_display(candidate, data_dir) for candidate in found.values()})
        return CodeRuleResult(candidates=tuple(shown))
    winner = best[0]
    spellings = _spellings(missing)

    def rewrite(target: _Target) -> str:
        replacement = _relative_path(winner, target, data_dir)
        if _UNSAFE_IN_STRING.search(replacement):
            return target.source
        text = target.source
        for spelling in spellings:
            text = text.replace(spelling, replacement)
        return text

    return CodeRuleResult(
        proposals=_proposals(
            FixKind.AUTHOR_PATH,
            _targets(step, wc),
            rewrite,
            f"point the missing path to {_display(winner, data_dir)}",
            "The file is not at the path the code names; a file with the same name exists.",
        )
    )


def _relative_path(winner: _Candidate, target: _Target, data_dir: str) -> str:
    """The text that replaces the missing path in ``target``."""
    if winner.from_data:
        return posixpath.join(data_dir, winner.path)
    return posixpath.relpath(winner.path, posixpath.dirname(target.path) or ".")


# ---------------------------------------------------------------- platform lock-in


def _is_colab_import(node: ast.stmt) -> bool:
    """An import of ``google.colab`` that brings in nothing besides ``drive``."""
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        return (
            node.level == 0
            and (module == _COLAB or module.startswith(_COLAB + "."))
            and all(alias.name == _DRIVE for alias in node.names)
        )
    if isinstance(node, ast.Import):
        return all(
            alias.name == _COLAB or alias.name.startswith(_COLAB + ".") for alias in node.names
        )
    return False


def _drive_names(statements: Sequence[ast.stmt | None]) -> set[str]:
    """Names that stand for ``google.colab.drive`` in the source."""
    names = {_DRIVE, f"{_COLAB}.{_DRIVE}"}
    for node in statements:
        if isinstance(node, ast.ImportFrom) and node.module == _COLAB:
            names.update(alias.asname or alias.name for alias in node.names if alias.name == _DRIVE)
        elif isinstance(node, ast.Import):
            names.update(
                alias.asname
                for alias in node.names
                if alias.name == f"{_COLAB}.{_DRIVE}" and alias.asname
            )
    return names


def _is_mount_call(node: ast.stmt, drive_names: set[str]) -> bool:
    if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
        return False
    func = node.value.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "mount"
        and ast.unparse(func.value) in drive_names
    )


def _no_op_colab(source: str) -> str:
    """Replace ``google.colab`` imports and ``drive.mount`` calls by ``pass``."""
    lines = source.split("\n")
    statements = [_statement(line) for line in lines]
    drive_names = _drive_names(statements)
    out: list[str] = []
    for line, node in zip(lines, statements, strict=True):
        if node is not None and (_is_colab_import(node) or _is_mount_call(node, drive_names)):
            indent = line[: len(line) - len(line.lstrip(" \t"))]
            out.append(indent + _NO_OP + ("\r" if line.endswith("\r") else ""))
        else:
            out.append(line)
    return "\n".join(out)


def _to_data_dir(source: str, data_dir: str, data_set: frozenset[str]) -> str:
    """Move ``/kaggle/input/<x>`` paths into the run's data directory."""
    base = data_dir.rstrip("/")

    def swap(found: re.Match[str]) -> str:
        rest = found.group("rest") or ""
        trimmed = rest.split("/", 1)[1] if "/" in rest else ""
        chosen = trimmed if rest not in data_set and trimmed in data_set else rest
        return f"{base}/{chosen}" if chosen else base

    return _KAGGLE_INPUT.sub(swap, source)


def _platform(
    step: FailingStep, wc: WorkingCopy, data_files: Sequence[str], data_dir: str
) -> CodeRuleResult:
    data_set = frozenset(path.lstrip("/") for path in data_files)

    def rewrite(target: _Target) -> str:
        return _to_data_dir(_no_op_colab(target.source), data_dir, data_set)

    return CodeRuleResult(
        proposals=_proposals(
            FixKind.PLATFORM_LOCK_IN,
            _targets(step, wc),
            rewrite,
            "replace platform calls with local equivalents",
            "The code uses Colab or Kaggle features that do not exist in the sandbox: mounts "
            "and imports become no-ops and input paths point into the run's data directory.",
        )
    )


# ---------------------------------------------------------------- cell order

_BUILTINS = frozenset(dir(builtins))


def _parse_cell(source: str) -> ast.Module | None:
    try:
        return ast.parse(_MAGIC_LINE.sub(r"\1pass", source))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def _bound_names(tree: ast.Module) -> set[str]:
    """Every name the cell binds anywhere: assignments, parameters, imports, definitions."""
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bound.add(node.name)
        elif isinstance(node, ast.alias):
            bound.add(node.asname or node.name.split(".", 1)[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
    return bound


def _free_reads(source: str) -> set[str]:
    """Names the cell reads and does not bind itself, builtins excluded."""
    tree = _parse_cell(source)
    if tree is None:
        return set()
    loads = {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    return loads - _bound_names(tree) - _BUILTINS


def _top_level_names(source: str) -> set[str]:
    tree = _parse_cell(source)
    if tree is None:
        return set()
    visitor = _DefinedNames()
    visitor.visit(tree)
    return visitor.names


def _moving_group(notebook: Sequence[RepairCell], failing: int, name: str) -> list[int] | None:
    """Positions of the cells that must move in front of the failing cell, or ``None``.

    The first later cell that defines ``name`` moves, and so does every later cell it reads from,
    transitively. A need that only the failing cell itself fulfils cannot be met by moving.
    """
    first = next(
        (i for i in range(failing + 1, len(notebook)) if _defines_name(notebook[i].source, name)),
        None,
    )
    if first is None:
        return None
    defined = [_top_level_names(cell.source) for cell in notebook]
    chosen = [first]
    pending = [first]
    while pending:
        current = pending.pop()
        for read in sorted(_free_reads(notebook[current].source)):
            if any(read in defined[i] for i in range(failing)):
                continue
            if any(read in defined[i] for i in chosen):
                continue
            if read in defined[failing]:
                return None
            later = (i for i in range(failing + 1, len(notebook)) if read in defined[i])
            source = next((i for i in later if i != current), None)
            if source is not None:
                chosen.append(source)
                pending.append(source)
    return sorted(chosen)


def _cell_order(
    step: FailingStep, wc: WorkingCopy, labels: Mapping[str, CellLabelRow]
) -> CodeRuleResult:
    found = _NAME_ERROR.search(step.message)
    failing_cell = next((c for c in wc.cells if step.cell_id and c.cell_id == step.cell_id), None)
    if found is None or failing_cell is None:
        return CodeRuleResult()
    notebook = [c for c in wc.cells if c.notebook_path == failing_cell.notebook_path]
    position = next(i for i, c in enumerate(notebook) if c.cell_id == failing_cell.cell_id)
    group = _moving_group(notebook, position, found.group(1))
    if group is None:
        return CodeRuleResult()
    moving = [notebook[i] for i in group]
    if any(
        label_of(cell.cell_id, source_hash(cell.source), labels) is not CellLabel.PLUMBING
        for cell in moving
    ):
        return CodeRuleResult()
    moving_ids = {cell.cell_id for cell in moving}
    reordered = [
        *notebook[:position],
        *moving,
        notebook[position],
        *(c for c in notebook[position + 1 :] if c.cell_id not in moving_ids),
    ]
    new_notebook = iter(reordered)
    order = tuple(
        next(new_notebook).cell_id
        if cell.notebook_path == failing_cell.notebook_path
        else cell.cell_id
        for cell in wc.cells
    )
    return CodeRuleResult(
        proposals=(
            FixProposal(
                source=FixSource.RULE,
                kind=FixKind.CELL_ORDER,
                description=f"move {len(moving)} plumbing cell(s) before the failing cell",
                cell_order=order,
                explanation=(
                    "The failing cell uses a name that a later cell defines; the defining "
                    "plumbing cells move in front of it and no other cell changes its order."
                ),
            ),
        )
    )


# ---------------------------------------------------------------- entry point


def code_rules(
    kind: BreakageKind,
    step: FailingStep,
    wc: WorkingCopy,
    data_files: Sequence[str],
    *,
    labels: Mapping[str, CellLabelRow] | None = None,
    data_dir: str = DEFAULT_DATA_DIR,
) -> CodeRuleResult:
    """Code fixes for a breakage, in the order to try them (R6.4-R6.7, R7.5).

    ``data_files`` are the pre-downloaded data files as paths relative to ``data_dir``, the run's
    data directory in the sandbox. ``labels`` are the stored cell labels; a cell without a label is
    scientific, so ``cell-order`` moves nothing without them. Other kinds give an empty result.
    """
    if kind is BreakageKind.AUTHOR_PATH:
        return _author_path(step, wc, data_files, data_dir)
    if kind is BreakageKind.PLATFORM_LOCK_IN:
        return _platform(step, wc, data_files, data_dir)
    if kind is BreakageKind.CELL_ORDER:
        return _cell_order(step, wc, labels or {})
    if kind is BreakageKind.HARDWARE:
        return CodeRuleResult(hint=HARDWARE_HINT)
    return CodeRuleResult()
