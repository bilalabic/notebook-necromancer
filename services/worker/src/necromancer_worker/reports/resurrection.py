"""Resurrection spec documents of a reported run. Covers reports R18.

Three Markdown documents (requirements, design, tasks) rendered from the report inputs. The
tasks document lists only fixes that ran in the sandbox and worked (necro-rules 5); it never
links or pushes to the author's repository. Every string passes ``masking.mask_text``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from necromancer_worker.reports.findings import status_text
from necromancer_worker.reports.labels import level_label, public_label
from necromancer_worker.reports.masking import mask_text
from necromancer_worker.reports.types import (
    ClaimResultView,
    FindingCard,
    FixStatus,
    ReportInputs,
    RunType,
)

NO_REPAIRS_TEXT = "no repairs"
_SPEC_RUN_TYPES = frozenset({RunType.CODE_PULSE, RunType.FULL_REPLICATION})
_NOT_RECORDED = "not recorded"


@dataclass(frozen=True, slots=True)
class ResurrectionDocs:
    """The three documents of a resurrection spec."""

    requirements: str
    design: str
    tasks: str


def _line(text: str) -> str:
    """Mask a value and fold it onto one line so it cannot break the Markdown layout."""
    return " ".join(mask_text(text).split())


def _requirements(claims: Sequence[ClaimResultView]) -> str:
    lines = ["# Requirements", "", "Claims of the paper with their verdicts.", ""]
    if not claims:
        lines.append("No claims were recorded for this run.")
    ordered = sorted(claims, key=lambda c: (c.table_figure or "", c.claim, c.claim_id))
    for index, claim in enumerate(ordered, start=1):
        where = f" ({_line(claim.table_figure)})" if claim.table_figure else ""
        lines.append(f"{index}. {_line(claim.claim)}{where}: {_line(claim.verdict)}")
    return "\n".join(lines) + "\n"


def _design(inputs: ReportInputs, fixes: Sequence[FindingCard]) -> str:
    run = inputs.run
    env = inputs.environment
    achieved = run.achieved_level
    lines = ["# Design", "", "## Status", ""]
    lines.append(f"- Label: {_line(public_label(run.outcome))}")
    lines.append(f"- Reason code: {_line(run.reason_code or _NOT_RECORDED)}")
    if achieved is None:
        lines.append("- Achieved level: none")
    else:
        lines.append(
            f"- Achieved level: {achieved} ({_line(level_label(achieved, inputs.level0_missing))})"
        )
    lines += ["", "## Environment", ""]
    if env is None:
        lines.append("No verified environment.")
    else:
        lines.append(f"- Python version: {_line(env.python_version or _NOT_RECORDED)}")
        lines.append(f"- Install path: {_line(env.install_path or _NOT_RECORDED)}")
        if env.packages:
            lines += ["", "```", *(_line(f"{n}=={v}") for n, v in sorted(env.packages.items()))]
            lines.append("```")
    lines += ["", "## Fix plan", ""]
    if not fixes:
        lines.append(NO_REPAIRS_TEXT)
    for card in fixes:
        lines.append(f"- {_line(card.what_broke)}: {_line(card.why)}")
    return "\n".join(lines) + "\n"


def _tasks(fixes: Sequence[FindingCard]) -> str:
    lines = ["# Tasks", ""]
    if not fixes:
        lines.append(NO_REPAIRS_TEXT)
    for card in fixes:
        where = f" [{_line(card.cell_id)}]" if card.cell_id else ""
        lines.append(f"- [x] {_line(card.what_broke)}{where}: {_line(status_text(card))}")
    return "\n".join(lines) + "\n"


def resurrection_documents(inputs: ReportInputs) -> ResurrectionDocs:
    """Render the requirements, design and tasks documents of a run (R18.1, R18.4).

    Only fixes with status ``works_in_sandbox`` appear. Raises ``ValueError`` for a run type
    that gets no resurrection spec.
    """
    if inputs.run.type not in _SPEC_RUN_TYPES:
        raise ValueError(f"no resurrection spec for a {inputs.run.type.value} run")
    fixes = [card for card in inputs.findings if card.fix_status is FixStatus.WORKS]
    return ResurrectionDocs(
        requirements=_requirements(inputs.claims),
        design=_design(inputs, fixes),
        tasks=_tasks(fixes),
    )
