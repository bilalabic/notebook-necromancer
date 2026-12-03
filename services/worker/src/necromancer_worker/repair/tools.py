"""The repair agent's two-tool allowlist. Covers repair-loop R11.1-R11.4, R8.1, R8.2.

The agent may call ``edit_file`` and ``run_cell`` and nothing else. Repository text is data, so
the checks here never look at what a notebook says: any other tool name, an argument shape that
is not exactly the declared one, a path outside the working copy, a data file or pre-downloaded
path, and a file that is not a notebook, a ``.py`` file or one of the three dependency files is
refused, and the refusal is returned as text for the model and as a record for the attempt.

``edit_file`` is checked by ``protection.check_proposal``, the single gate, on a scratch copy of
the working copy. The edit reaches the working copy only when cell and unit protection and the
literal guard accept it, both measured against the state before the round, so a series of
small edits cannot add up to a scientific change. ``run_cell`` forwards to the ``TrialRunner``
port, which is code-pulse's sandbox runner; nothing here starts a process or a container.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from necromancer_worker.core.stage import JsonValue
from necromancer_worker.model.types import ToolCall, ToolSpec
from necromancer_worker.repair.ports import CellOutcome, TrialRunner
from necromancer_worker.repair.protection import check_proposal
from necromancer_worker.repair.rules_code import DEFAULT_DATA_DIR
from necromancer_worker.repair.types import (
    CellLabelRow,
    Edit,
    FixKind,
    FixProposal,
    FixSource,
    FixStatus,
)
from necromancer_worker.repair.units import split
from necromancer_worker.repair.working_copy import WorkingCopy, WorkingCopyError

EDIT_FILE: Final[str] = "edit_file"
RUN_CELL: Final[str] = "run_cell"

MAX_STDOUT_CHARS: Final[int] = 2000
MAX_ERROR_CHARS: Final[int] = 2000
MAX_NAME_CHARS: Final[int] = 80
_TRUNCATED: Final[str] = "...[truncated]"

DEPENDENCY_FILES: Final[frozenset[str]] = frozenset(
    {"requirements.txt", "environment.yml", "pyproject.toml"}
)
_EDIT_REQUIRED: Final[frozenset[str]] = frozenset({"path", "old", "new"})
_EDIT_ALLOWED: Final[frozenset[str]] = _EDIT_REQUIRED | {"cell_id"}
_DRIVE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z]:")
# The proposal kind the gate sees for one edit; the gate itself does not read it.
_KIND: Final[Mapping[str, FixKind]] = {
    "notebook": FixKind.CELL_ORDER,
    "python": FixKind.AUTHOR_PATH,
    "dependency": FixKind.PACKAGE_VERSION,
}

TOOLS: Final[tuple[ToolSpec, ToolSpec]] = (
    ToolSpec(
        name=EDIT_FILE,
        description=(
            "Replace the text `old` (which must occur exactly once) by `new` in a notebook cell, "
            "a .py file, requirements.txt, environment.yml or pyproject.toml of the working copy. "
            "`cell_id` is required for a notebook and not allowed for any other file."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string"},
                "new": {"type": "string"},
                "cell_id": {"type": "string"},
            },
            "required": ["path", "old", "new"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        name=RUN_CELL,
        description=(
            "Run one cell of the current working copy in the sandbox and return that cell's "
            "status, duration, error and a short excerpt of its output."
        ),
        parameters={
            "type": "object",
            "properties": {"cell_id": {"type": "string"}},
            "required": ["cell_id"],
            "additionalProperties": False,
        },
    ),
)

# Returns the labels of the whole run after labeling the units of one ``.py`` file: (path, source).
LabelUnits = Callable[[str, str], Mapping[str, CellLabelRow]]


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """The result of one tool call.

    ``content`` is the text handed back to the model. ``refusal`` is set when the call was
    refused and is the line recorded in the attempt's ``refused_tool_calls``; ``fix_status`` and
    ``reason`` are set when protection or the literal guard rejected an edit
    (``rejected_scientific_cell``). A call that was allowed but failed to run has neither.
    """

    call_id: str
    name: str
    ok: bool
    content: str
    refusal: str | None = None
    fix_status: FixStatus | None = None
    reason: str | None = None

    @property
    def refused(self) -> bool:
        """Whether the call was refused by the allowlist, a path rule or a guard."""
        return self.refusal is not None


def _shown(name: str) -> str:
    """The tool name as recorded: quoted, cut and free of control characters."""
    return json.dumps(name[:MAX_NAME_CHARS])


def _refuse(
    call: ToolCall,
    label: str,
    reason: str,
    *,
    status: FixStatus | None = None,
) -> ToolOutcome:
    prefix = f"{status.value}: " if status is not None else ""
    return ToolOutcome(
        call_id=call.call_id,
        name=call.name,
        ok=False,
        content=f"refused: {prefix}{reason}",
        refusal=f"{label}: {prefix}{reason}",
        fix_status=status,
        reason=reason if status is not None else None,
    )


def _cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(_TRUNCATED))] + _TRUNCATED


def execute_tool(
    call: ToolCall,
    wc: WorkingCopy,
    labels: Mapping[str, CellLabelRow],
    trials: TrialRunner,
    run_id: str,
    *,
    label_units: LabelUnits | None = None,
    data_files: Sequence[str] = (),
    data_dir: str = DEFAULT_DATA_DIR,
) -> ToolOutcome:
    """Execute one tool call of the agent, or refuse it.

    ``labels`` are the stored labels of the run. ``label_units`` labels the units of a ``.py``
    file that has none yet and returns the run's labels; without it an unlabeled unit stays
    ``scientific``. ``data_files`` are the pre-downloaded data files relative to ``data_dir``.
    """
    if call.name == EDIT_FILE:
        return _edit_file(call, wc, labels, label_units, data_files, data_dir)
    if call.name == RUN_CELL:
        return _run_cell(call, wc, trials, run_id)
    return _refuse(
        call,
        _shown(call.name),
        f"no such tool; the allowed tools are {EDIT_FILE} and {RUN_CELL}",
    )


# -- edit_file --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _EditArgs:
    path: str
    old: str
    new: str
    cell_id: str | None


def _parse_edit(arguments: Mapping[str, JsonValue]) -> _EditArgs | str:
    """The edit arguments, or the reason their shape is refused."""
    keys = set(arguments)
    if keys - _EDIT_ALLOWED:
        return "unexpected argument"
    if _EDIT_REQUIRED - keys:
        return "path, old and new are required"
    path = arguments["path"]
    old = arguments["old"]
    new = arguments["new"]
    cell_id = arguments.get("cell_id")
    if not (isinstance(path, str) and isinstance(old, str) and isinstance(new, str)):
        return "path, old and new must be text"
    if cell_id is not None and not isinstance(cell_id, str):
        return "cell_id must be text"
    if not path or "\x00" in path:
        return "the path is not valid"
    return _EditArgs(path=path, old=old, new=new, cell_id=cell_id)


def _slashes(path: str) -> str:
    return path.replace("\\", "/")


def _is_data_path(path: str, data_files: Sequence[str], data_dir: str) -> bool:
    """Whether ``path`` names a data file, a pre-downloaded file or anything under the data dir."""
    candidate = posixpath.normpath(_slashes(path)).lstrip("/")
    root = posixpath.normpath(_slashes(data_dir)).strip("/.")
    names = {posixpath.normpath(_slashes(name)).lstrip("/") for name in data_files}
    if root:
        names |= {posixpath.join(root, name) for name in names}
        if candidate == root or candidate.startswith(root + "/"):
            return True
    return candidate in names


def _inside(path: str) -> str | None:
    """The normalized relative path, or ``None`` when it is absolute or leaves the tree."""
    text = _slashes(path)
    if text.startswith("/") or _DRIVE.match(text):
        return None
    normalized = posixpath.normpath(text)
    if normalized in (".", "..") or normalized.startswith("../"):
        return None
    return normalized


def _resolve(normalized: str, known: Sequence[str]) -> str | None:
    """The working copy's own spelling of a normalized path, or ``None`` when it has none."""
    for key in known:
        if posixpath.normpath(_slashes(key)) == normalized:
            return key
    return None


def _kind(path: str) -> str | None:
    name = posixpath.basename(path)
    if name.endswith(".ipynb"):
        return "notebook"
    if name.endswith(".py"):
        return "python"
    if name in DEPENDENCY_FILES:
        return "dependency"
    return None


def _needs_labels(path: str, source: str, labels: Mapping[str, CellLabelRow]) -> bool:
    try:
        units = split(path, source)
    except ValueError:
        return False
    for unit in units:
        row = labels.get(unit.unit_id)
        if unit.kind != "import" and (row is None or row.source_hash != unit.source_hash):
            return True
    return False


def _edit_file(
    call: ToolCall,
    wc: WorkingCopy,
    labels: Mapping[str, CellLabelRow],
    label_units: LabelUnits | None,
    data_files: Sequence[str],
    data_dir: str,
) -> ToolOutcome:
    def refuse(reason: str, *, status: FixStatus | None = None) -> ToolOutcome:
        return _refuse(call, EDIT_FILE, reason, status=status)

    args = _parse_edit(call.arguments)
    if isinstance(args, str):
        return refuse(args)
    if _is_data_path(args.path, data_files, data_dir):
        return refuse("data files and pre-downloaded paths cannot be edited")
    normalized = _inside(args.path)
    if normalized is None:
        return refuse("the path is outside the working copy")
    kind = _kind(normalized)
    if kind is None:
        return refuse(
            "only notebooks, .py files, requirements.txt, environment.yml and pyproject.toml "
            "can be edited"
        )
    if kind != "notebook" and args.cell_id is not None:
        return refuse("cell_id is only for notebooks")
    if kind == "notebook" and args.cell_id is None:
        return refuse("cell_id is required for a notebook")

    if kind == "notebook":
        known = sorted({cell.notebook_path for cell in wc.cells})
    else:
        known = sorted(wc.files)
    path = _resolve(normalized, known)
    if path is None:
        return refuse("the path is not a file of the working copy")
    if kind == "notebook" and not any(
        cell.cell_id == args.cell_id and cell.notebook_path == path for cell in wc.cells
    ):
        return refuse("the cell is not in that notebook")

    if kind == "dependency" and wc.dependency_file not in (None, path):
        return refuse("the working copy has one dependency file")

    edit = Edit(path=path, old=args.old, new=args.new, cell_id=args.cell_id)
    proposal = FixProposal(
        source=FixSource.MODEL,
        kind=_KIND[kind],
        description=f"edit_file {path}",
        edits=(edit,),
    )
    current = labels
    if kind == "python" and label_units is not None:
        current = _with_unit_labels(wc, path, labels, label_units)
    try:
        verdict = check_proposal(proposal, wc, current)
    except WorkingCopyError as exc:
        return refuse(str(exc))
    if not verdict.accepted:
        return refuse(verdict.reason or "rejected", status=verdict.status)

    wc.apply_edit(edit)
    if kind == "dependency":
        wc.set_dependencies(wc.files[path], path)
    return ToolOutcome(call.call_id, call.name, ok=True, content=f"edited {path}")


def _with_unit_labels(
    wc: WorkingCopy,
    path: str,
    labels: Mapping[str, CellLabelRow],
    label_units: LabelUnits,
) -> Mapping[str, CellLabelRow]:
    """Label the units of ``path`` and of every ``.py`` file already edited this round.

    The single gate checks every edited ``.py`` file against the state before the round, so each
    of them needs its labels, not only the file of this edit. A file whose units are all labeled
    for their current source is not sent to ``label_units``.
    """
    edited = {
        name
        for name, text in wc.files.items()
        if name.endswith(".py") and text != wc.baseline_files.get(name)
    }
    current = labels
    for name in sorted(edited | {path}):
        before = wc.baseline_files.get(name, wc.files.get(name, ""))
        if _needs_labels(name, before, current):
            current = {**current, **label_units(name, before)}
    return current


# -- run_cell ---------------------------------------------------------------------------------


def _run_cell(call: ToolCall, wc: WorkingCopy, trials: TrialRunner, run_id: str) -> ToolOutcome:
    def refuse(reason: str) -> ToolOutcome:
        return _refuse(call, RUN_CELL, reason)

    if set(call.arguments) != {"cell_id"}:
        return refuse("cell_id is the only argument and it is required")
    cell_id = call.arguments["cell_id"]
    if not isinstance(cell_id, str):
        return refuse("cell_id must be text")
    if not any(cell.cell_id == cell_id for cell in wc.cells):
        return refuse("no such cell in the working copy")
    outcome = trials.run_cell(run_id, wc.bundle(), cell_id)
    if outcome.cell_id != cell_id:
        return ToolOutcome(
            call.call_id, call.name, ok=False, content="the runner returned another cell's record"
        )
    return ToolOutcome(
        call.call_id, call.name, ok=outcome.status == "ok", content=_cell_record(outcome)
    )


def _cell_record(outcome: CellOutcome) -> str:
    """The only fields of the cell's fresh record the model sees: no stored original output."""
    record: dict[str, JsonValue] = {
        "cell_id": outcome.cell_id,
        "status": outcome.status,
        "duration_s": outcome.duration_s,
        "error_type": outcome.error_type,
        "message": None if outcome.message is None else _cut(outcome.message, MAX_ERROR_CHARS),
        "stdout_excerpt": _cut(outcome.stdout_excerpt, MAX_STDOUT_CHARS),
    }
    return json.dumps(record, sort_keys=True)


__all__ = [
    "DEPENDENCY_FILES",
    "EDIT_FILE",
    "RUN_CELL",
    "TOOLS",
    "LabelUnits",
    "ToolOutcome",
    "execute_tool",
]
