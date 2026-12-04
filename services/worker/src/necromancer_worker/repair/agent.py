"""One round of the repair agent. Covers repair-loop R5.4, R5.5, R10.2, R11.5.

The round is a short conversation with the large model: the prompt from ``prompt.build_prompt``,
then up to ``max_turns`` turns of tool calls. Everything the model sends is data. Its tool calls
run only through ``tools.execute_tool``, which refuses any name but ``edit_file`` and
``run_cell`` and records the refusal; its free text is stored as the explanation and is never
executed or parsed. A tool offered to the model is not a permission: what text in a notebook
asks the model to do cannot widen the tool set, because the set is fixed here and checked again
there (necro-rules 2, 3).

Edits reach ``state.wc`` through ``edit_file``, each one checked by the single proposal gate. The
proposal returned for the round therefore has no edits of its own: the working copy already holds
them, and ``trial.try_proposal`` checks the whole state again as one proposal (R8.8).

The model is reached only through ``ModelPort``. The confidential flag and the run and job IDs
come from the ``StageContext`` and nowhere else (necro-rules 7). A round stops, in this order of
checks, when the next call would pass the round's token budget (the call is not sent), when the
model answers without a tool call, when ``max_turns`` calls were made or when the daily quota is
used up. Other model errors are not handled here; they leave the round to the caller.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol

from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.model.adapter import estimate_tokens
from necromancer_worker.model.types import (
    Message,
    ModelRequest,
    ModelResponse,
    Purpose,
    QuotaExceeded,
    QuotaState,
    TextPart,
    Tier,
    ToolCall,
)
from necromancer_worker.repair.ports import TrialRunner
from necromancer_worker.repair.prompt import build_prompt
from necromancer_worker.repair.protection import label_of
from necromancer_worker.repair.rules_code import DEFAULT_DATA_DIR
from necromancer_worker.repair.tools import EDIT_FILE, TOOLS, LabelUnits, ToolOutcome, execute_tool
from necromancer_worker.repair.types import (
    Attempt,
    CellLabel,
    CellLabelRow,
    Edit,
    EnvironmentInfo,
    FailingStep,
    FixBundle,
    FixKind,
    FixProposal,
    FixSource,
)
from necromancer_worker.repair.units import source_hash
from necromancer_worker.repair.working_copy import WorkingCopy

MAX_EXPLANATION_CHARS: Final[int] = 4000


class ModelPort(Protocol):
    """What the agent needs of the model adapter: one call that returns the reply or raises."""

    def call(self, request: ModelRequest) -> ModelResponse:
        """Send ``request``; raises ``QuotaExceeded`` when nothing was sent for lack of quota."""
        ...


class AgentStop(StrEnum):
    """Why a round ended."""

    NO_TOOL_CALLS = "no_tool_calls"
    MAX_TURNS = "max_turns"
    ROUND_TOKENS = "round_tokens"
    QUOTA = "quota"


@dataclass(frozen=True, slots=True)
class RoundState:
    """Everything one agent round works on besides the stage context.

    ``wc`` is the working copy whose state before the round is its baseline; the agent's edits
    change it. ``labels`` are the stored labels of the run, ``deps`` the IDs of the cells the
    failing cell depends on, ``attempts`` the earlier attempts of this run. ``kind`` is the
    breakage type the loop assigns to a proposal of this round. ``label_units``, ``data_files``
    and ``data_dir`` are passed on to ``tools.execute_tool``.
    """

    wc: WorkingCopy
    step: FailingStep
    deps: Sequence[str]
    labels: Mapping[str, CellLabelRow]
    env: EnvironmentInfo
    attempts: Sequence[Attempt]
    trials: TrialRunner
    kind: FixKind
    label_units: LabelUnits | None = None
    data_files: Sequence[str] = ()
    data_dir: str = DEFAULT_DATA_DIR


@dataclass(frozen=True, slots=True)
class RejectedEdit:
    """An edit that protection or the literal guard rejected, with the reason it gave."""

    edit: Edit
    reason: str


@dataclass(frozen=True, slots=True)
class AgentRoundResult:
    """What one round produced.

    ``proposal`` is ``None`` when the agent left the working copy unchanged. ``bundle``, ``diff``
    and ``changed_lines`` describe the working copy against its state before the round.
    ``refused_tool_calls`` lists every refused call; ``rejected_edits`` those among them that
    touched scientific code. ``tokens_used`` counts the input and output tokens of the calls
    made; ``quota`` is set when the round ended with ``AgentStop.QUOTA``.
    """

    proposal: FixProposal | None
    bundle: FixBundle
    diff: str
    changed_lines: int
    explanation: str
    refused_tool_calls: tuple[str, ...]
    rejected_edits: tuple[RejectedEdit, ...]
    tokens_used: int
    turns: int
    stop: AgentStop
    quota: QuotaState | None = None


def _prompt_labels(state: RoundState) -> dict[str, CellLabel]:
    """The label of each cell for its current source; a stale or missing label is scientific."""
    return {
        cell.cell_id: label_of(cell.cell_id, source_hash(cell.source), state.labels)
        for cell in state.wc.cells
    }


def _text(text: str) -> tuple[TextPart, ...]:
    return (TextPart(text),)


def _rejected_edit(call: ToolCall, outcome: ToolOutcome) -> RejectedEdit | None:
    """The edit of a call that was rejected as scientific, when its arguments have the shape."""
    if call.name != EDIT_FILE or outcome.fix_status is None:
        return None
    args: Mapping[str, JsonValue] = call.arguments
    path, old, new, cell_id = (
        args.get("path"),
        args.get("old"),
        args.get("new"),
        args.get("cell_id"),
    )
    if not (isinstance(path, str) and isinstance(old, str) and isinstance(new, str)):
        return None
    if cell_id is not None and not isinstance(cell_id, str):
        return None
    return RejectedEdit(Edit(path, old, new, cell_id), outcome.reason or "")


def _explanation(texts: Sequence[str]) -> str:
    """The free text of the round, stored as it is and cut to a fixed size."""
    joined = "\n\n".join(text for text in texts if text.strip())
    return joined[:MAX_EXPLANATION_CHARS]


def run_agent_round(
    ctx: StageContext,
    adapter: ModelPort,
    state: RoundState,
    budget_tokens: int,
    max_turns: int,
) -> AgentRoundResult:
    """Run one round of the repair agent on ``state.wc`` and return what it produced."""
    wc = state.wc
    messages: tuple[Message, ...] = build_prompt(
        state.step, wc.cells, state.deps, _prompt_labels(state), state.env, state.attempts
    )
    used = 0
    turns = 0
    texts: list[str] = []
    refused: list[str] = []
    rejected: list[RejectedEdit] = []
    quota: QuotaState | None = None
    stop = AgentStop.MAX_TURNS

    while turns < max_turns:
        request = ModelRequest(
            purpose=Purpose.REPAIR,
            tier=Tier.LARGE,
            confidential=ctx.confidential,
            run_id=ctx.run_id or None,
            job_id=ctx.job_id,
            messages=messages,
            tools=TOOLS,
        )
        if used + estimate_tokens(request) > budget_tokens:
            stop = AgentStop.ROUND_TOKENS
            break
        try:
            response = adapter.call(request)
        except QuotaExceeded as exc:
            quota = exc.state
            stop = AgentStop.QUOTA
            break
        turns += 1
        used += response.input_tokens + response.output_tokens
        texts.append(response.text)
        if not response.tool_calls:
            stop = AgentStop.NO_TOOL_CALLS
            break
        replies: list[Message] = []
        for call in response.tool_calls:
            outcome = execute_tool(
                call,
                wc,
                state.labels,
                state.trials,
                ctx.run_id,
                label_units=state.label_units,
                data_files=state.data_files,
                data_dir=state.data_dir,
            )
            if outcome.refusal is not None:
                refused.append(outcome.refusal)
            found = _rejected_edit(call, outcome)
            if found is not None:
                rejected.append(found)
            replies.append(
                Message(role="tool", parts=_text(outcome.content), tool_call_id=call.call_id)
            )
        called = ", ".join(json.dumps(call.name[:80]) for call in response.tool_calls)
        assistant = Message(
            role="assistant", parts=_text(response.text.strip() or f"(tools: {called})")
        )
        messages = (*messages, assistant, *replies)

    diff = wc.diff()
    explanation = _explanation(texts)
    proposal: FixProposal | None = None
    if diff:
        proposal = FixProposal(
            source=FixSource.MODEL,
            kind=state.kind,
            description="repair agent edits",
            explanation=explanation,
            tokens=used,
            refused_tool_calls=tuple(refused),
        )
    return AgentRoundResult(
        proposal=proposal,
        bundle=wc.bundle(),
        diff=diff,
        changed_lines=wc.changed_lines(),
        explanation=explanation,
        refused_tool_calls=tuple(refused),
        rejected_edits=tuple(rejected),
        tokens_used=used,
        turns=turns,
        stop=stop,
        quota=quota,
    )


__all__ = [
    "MAX_EXPLANATION_CHARS",
    "AgentRoundResult",
    "AgentStop",
    "ModelPort",
    "RejectedEdit",
    "RoundState",
    "run_agent_round",
]
