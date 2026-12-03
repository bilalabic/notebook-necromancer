"""Stage contract: context, result, error classes and the CLI entry point.

Covers worker-foundation R10.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from necromancer_worker.core.blobstore import BlobStore, make_blobstores
from necromancer_worker.core.clock import Clock, SystemClock
from necromancer_worker.core.ids import new_id
from necromancer_worker.core.logging import configure_logging, get_logger
from necromancer_worker.core.settings import WorkerSettings

StageName = Literal[
    "queued",
    "resolving",
    "link_check",
    "building_environment",
    "running",
    "repairing",
    "verifying",
    "reported",
]

JsonValue = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]

FAILED = "failed"


class ErrorClass(StrEnum):
    """Why a stage failed; decides whether to retry, repair or give up."""

    NETWORK_EXTERNAL = "network_external"
    ENVIRONMENT = "environment"
    CODE = "code"
    INFRASTRUCTURE = "infrastructure"


RETRYABLE: frozenset[ErrorClass] = frozenset(
    {ErrorClass.NETWORK_EXTERNAL, ErrorClass.INFRASTRUCTURE}
)
TO_REPAIR: frozenset[ErrorClass] = frozenset({ErrorClass.ENVIRONMENT, ErrorClass.CODE})


@dataclass(frozen=True)
class StageResult:
    """Outcome of one stage. ``failed`` is the shared outcome and needs an error class."""

    outcome: str
    error_class: ErrorClass | None = None
    reason_code: str | None = None
    details: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.outcome:
            raise ValueError("outcome must not be empty")
        if self.outcome == FAILED and self.error_class is None:
            raise ValueError("a failed result requires an error class")
        if self.outcome != FAILED and self.error_class is not None:
            raise ValueError("only a failed result may carry an error class")
        try:
            json.dumps(dict(self.details), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"details must be JSON-serializable: {exc}") from exc

    def to_json(self) -> str:
        """Serialize to one JSON object."""
        return json.dumps(
            {
                "outcome": self.outcome,
                "error_class": None if self.error_class is None else self.error_class.value,
                "reason_code": self.reason_code,
                "details": dict(self.details),
            },
            sort_keys=True,
            allow_nan=False,
        )


@dataclass(frozen=True)
class StageContext:
    """Everything a stage function receives."""

    run_id: str
    paper_id: str
    job_id: str
    stage: StageName
    confidential: bool
    requested_level: int
    settings: WorkerSettings
    clock: Clock
    logger: logging.Logger
    blobs: Mapping[str, BlobStore]
    target_id: str | None = None
    payload: Mapping[str, JsonValue] = field(default_factory=dict)


StageFn = Callable[[StageContext], StageResult]


def _build_parser(stage: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"necromancer-{stage}")
    parser.add_argument("--paper-id", default=None)
    parser.add_argument("--target-id", default=None)
    parser.add_argument("--payload-json", default="{}")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--job-id", default=None)
    parser.add_argument("--confidential", action="store_true")
    parser.add_argument("--level", type=int, default=1)
    return parser


def run_cli(stage: StageName, fn: StageFn, argv: Sequence[str] | None = None) -> int:
    """Parse arguments, build the context, run ``fn`` and print its result as JSON.

    Exits with code 2 (before calling ``fn``) on bad arguments. Returns 1 when the
    outcome is ``failed`` and 0 otherwise.
    """
    parser = _build_parser(stage)
    args = parser.parse_args(None if argv is None else list(argv))
    if not args.paper_id and not args.target_id:
        parser.error("at least one of --paper-id and --target-id is required")
    try:
        payload = json.loads(args.payload_json)
    except json.JSONDecodeError:
        parser.error("--payload-json must be valid JSON")
    if not isinstance(payload, dict):
        parser.error("--payload-json must be a JSON object")

    settings = WorkerSettings.from_env()
    configure_logging(settings.log_level)
    context = StageContext(
        run_id=args.run_id or new_id(),
        paper_id=args.paper_id or "",
        job_id=args.job_id or new_id(),
        stage=stage,
        confidential=bool(args.confidential),
        requested_level=args.level,
        settings=settings,
        clock=SystemClock(),
        logger=get_logger(f"necromancer_worker.{stage}"),
        blobs=make_blobstores(settings),
        target_id=args.target_id,
        payload=payload,
    )
    result = fn(context)
    sys.stdout.write(result.to_json() + "\n")
    sys.stdout.flush()
    return 1 if result.outcome == FAILED else 0
