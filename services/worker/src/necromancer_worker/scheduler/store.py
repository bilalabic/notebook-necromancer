"""Job store port and its in-memory implementation.

Covers scheduler-events R1.1, R1.2, R1.4, R1.5, R3.3, R3.4, R5.5, R6.1, R6.3, R6.5, R13.1,
R13.4, R22.2, R22.3, R22.5, R23.5.

``SchedulerStore`` is the port every scheduler component codes against. The in-memory store
applies the same pure rules as the SQL functions (``claimability.pick`` is the reference model
of ``engine.claim_job``) and backs the unit tests. Every datetime is timezone-aware.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Final, Protocol

from necromancer_worker.core.clock import Clock, SystemClock, ensure_aware
from necromancer_worker.core.ids import new_id
from necromancer_worker.core.stage import JsonValue, StageName
from necromancer_worker.scheduler import statemachine
from necromancer_worker.scheduler.claimability import (
    POOL_PHASES,
    RUN_KINDS,
    ClaimView,
    daily_limit_reached,
    earliest_run_at,
    pick,
)
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.costs import ModelRunCost, stage_result_payload
from necromancer_worker.scheduler.levels import (
    Caller,
    ValidationError,
    dedupe_key,
    derive_confidential,
    validate_request,
)
from necromancer_worker.scheduler.outcome import validate as validate_outcome
from necromancer_worker.scheduler.types import (
    ClosedReason,
    EnqueueRequest,
    EnqueueResult,
    Failure,
    Job,
    JobKind,
    JobStatus,
    Outcome,
    Phase,
    Pool,
    RequestSource,
    Run,
    RunTotals,
    RunType,
    StageRow,
    phase_for_pool,
)

_log = logging.getLogger(__name__)

# Statuses a duplicate request is matched against (R3.3).
_OPEN_STATUSES: Final = frozenset({JobStatus.QUEUED, JobStatus.CLAIMED, JobStatus.DEFERRED})

# Follow-up kinds each pool's database role may enqueue (R22.2, R23.5).
_FOLLOW_UP_KINDS: Final[Mapping[Pool, frozenset[JobKind]]] = {
    Pool.GENERAL: frozenset(
        {
            JobKind.CLAIM_MAPPING,
            JobKind.RECIPE_LEARNING,
            JobKind.CONFIDENTIAL_CLEANUP,
            JobKind.RENDER_PDF,
            JobKind.CHECK_FAILED_NOTICE,
        }
    ),
    Pool.VERIFIER: frozenset({JobKind.NOTIFY}),
    Pool.REPAIRER: frozenset(),
}
# These kinds exist once per run for good: a finished one is not enqueued again.
_ONCE_PER_RUN: Final = frozenset(
    {
        JobKind.CLAIM_MAPPING,
        JobKind.RECIPE_LEARNING,
        JobKind.RENDER_PDF,
        JobKind.CHECK_FAILED_NOTICE,
    }
)
_KEY_POOLS: Final = (Pool.VERIFIER, Pool.REPAIRER)


class StoreError(ValueError):
    """Raised when a store operation breaks a rule of the queue."""


class LeaseError(StoreError):
    """Raised when a worker acts on a job whose lease it does not hold."""


@dataclass(frozen=True)
class Heartbeat:
    """One worker heartbeat (R14.2); ``private_key_configured`` is false outside key pools."""

    worker_id: str
    pool: Pool
    host: str
    version: str
    state: str
    seen_at: datetime
    job_id: str | None = None
    private_key_configured: bool = False


class SchedulerStore(Protocol):
    """Queue and run storage used by the scheduler."""

    def enqueue(self, req: EnqueueRequest, now: datetime) -> EnqueueResult: ...

    def enqueue_follow_up(
        self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]
    ) -> str | None: ...

    def private_key_ready(self, now: datetime) -> bool: ...

    def claim(self, worker_id: str, pool: Pool, now: datetime) -> Job | None: ...

    def renew(self, job_id: str, worker_id: str, now: datetime) -> bool: ...

    def release(self, job_id: str, worker_id: str) -> None: ...

    def complete_phase(self, job_id: str, worker_id: str, row: StageRow) -> None: ...

    def requeue(
        self,
        job_id: str,
        *,
        phase: str,
        available_at: datetime,
        reason: str | None,
        count_retry: bool,
    ) -> None: ...

    def defer(self, job_id: str, until: datetime, reason: str) -> None: ...

    def finish(self, job_id: str, status: JobStatus, result: Mapping[str, JsonValue]) -> None: ...

    def open_run(self, job: Job, now: datetime) -> Run: ...

    def set_run_paper(self, run_id: str, paper_id: str) -> bool: ...

    def run(self, run_id: str) -> Run: ...

    def stage_rows(self, run_id: str) -> Sequence[StageRow]: ...

    def start_stage(self, run_id: str, stage: StageName, now: datetime) -> StageRow: ...

    def end_stage(self, row: StageRow) -> None: ...

    def move_run(self, run_id: str, to: StageName) -> None: ...

    def set_outcome(self, run_id: str, outcome: Outcome, reason: str | None) -> None: ...

    def close_run(
        self, run_id: str, closed: ClosedReason, failure: Failure | None, totals: RunTotals
    ) -> None: ...

    def heartbeat(self, beat: Heartbeat) -> None: ...


def _is_open(run: Run) -> bool:
    """A run is open until it is ``reported`` or closed ``check_failed`` (R6.1, R6.4)."""
    return run.stage != "reported" and run.closed_reason is not ClosedReason.CHECK_FAILED


def _initial_phase(kind: JobKind) -> str:
    """Return the phase a new job of ``kind`` starts in."""
    if kind in RUN_KINDS:
        return "queued"
    for pool in (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER):
        phase = phase_for_pool(pool).value
        if (kind, phase) in POOL_PHASES[pool]:
            return phase
    raise StoreError(f"no pool claims {kind.value}")


class InMemorySchedulerStore:
    """Dictionary-backed ``SchedulerStore``.

    ``pool`` is the database role the connection would use: it limits ``enqueue_follow_up``
    (``Pool.ALL`` allows every follow-up kind, for tests and single-process runs).
    """

    def __init__(
        self,
        config: ClaimConfig | None = None,
        *,
        pool: Pool = Pool.ALL,
        clock: Clock | None = None,
        id_factory: Callable[[], str] = new_id,
    ) -> None:
        self._config = config or ClaimConfig()
        self._pool = pool
        self._clock: Clock = clock or SystemClock()
        self._new_id = id_factory
        self._jobs: dict[str, Job] = {}
        self._runs: dict[str, Run] = {}
        self._rows: dict[str, list[StageRow]] = {}
        self._job_rows: dict[str, list[StageRow]] = {}
        self._run_created: dict[str, list[datetime]] = {}
        self._reasons: dict[str, str | None] = {}
        self._results: dict[str, Mapping[str, JsonValue]] = {}
        self._closures: dict[str, tuple[Failure | None, RunTotals]] = {}
        self._model_costs: dict[str, ModelRunCost] = {}
        self._beats: dict[str, Heartbeat] = {}
        self._paper_confidential: dict[str, bool] = {}
        self._target_space: dict[str, str | None] = {}
        self._target_owner: dict[str, str | None] = {}

    # -- reference data and test access -------------------------------------------------

    def register_paper(self, paper_id: str, *, confidential: bool = False) -> None:
        """Record ``papers.confidential`` for a paper."""
        self._paper_confidential[paper_id] = confidential

    def register_target(
        self,
        target_id: str,
        *,
        journal_space_id: str | None = None,
        owner: str | None = None,
    ) -> None:
        """Record a target; one with a journal space is a submission target (R22.1)."""
        self._target_space[target_id] = journal_space_id
        self._target_owner[target_id] = owner

    def job(self, job_id: str) -> Job:
        """Return a job; ``KeyError`` when unknown."""
        return self._jobs[job_id]

    def jobs(self) -> Sequence[Job]:
        """Return every job in insertion order."""
        return tuple(self._jobs.values())

    def reason(self, job_id: str) -> str | None:
        """Return the reason of the last requeue or deferral of the job."""
        return self._reasons.get(job_id)

    def result(self, job_id: str) -> Mapping[str, JsonValue] | None:
        """Return the result stored by ``finish`` or ``complete_phase`` for a non-run job."""
        return self._results.get(job_id)

    def set_model_costs(self, run_id: str, cost: ModelRunCost) -> None:
        """Record synthetic ``engine.model_calls`` totals for ``run_id`` in tests."""
        self._model_costs[run_id] = cost

    def model_costs(self, run_id: str) -> ModelRunCost | None:
        """Return recorded model call totals for ``run_id``, or ``None`` when absent."""
        return self._model_costs.get(run_id)

    def job_stage_rows(self, job_id: str) -> Sequence[StageRow]:
        """Return the stage rows stored for a job that has no run."""
        return tuple(self._job_rows.get(job_id, ()))

    def closure(self, run_id: str) -> tuple[Failure | None, RunTotals] | None:
        """Return the failure and totals stored by ``close_run``."""
        return self._closures.get(run_id)

    def heartbeats(self) -> Sequence[Heartbeat]:
        """Return the latest heartbeat of every worker."""
        return tuple(self._beats.values())

    # -- enqueue --------------------------------------------------------------------------

    def enqueue(
        self, req: EnqueueRequest, now: datetime, *, caller: Caller = "engine"
    ) -> EnqueueResult:
        """Validate, deduplicate and insert a job (design.md "Enqueue" steps 2-8).

        A rejected request returns ``refused`` with reason ``validation:<field>`` and no job.
        """
        now = ensure_aware(now)
        checked = validate_request(req, caller)
        if isinstance(checked, ValidationError):
            return EnqueueResult(status="refused", reason=f"validation:{checked.field}")
        req = checked
        if req.parent_job_id is not None and req.parent_job_id not in self._jobs:
            return EnqueueResult(status="refused", reason="validation:parent_job_id")
        target_space = self._target_space.get(req.target_id) if req.target_id else None
        space = target_space or req.journal_space_id
        paper_flag = self._paper_confidential.get(req.paper_id) if req.paper_id else None
        confidential = derive_confidential(req.confidential, paper_flag, space is not None)
        if confidential and not self.private_key_ready(now):
            return EnqueueResult(status="refused", reason="private_key_missing")
        key = dedupe_key(req.kind, req.target_id, req.paper_id, req.run_id, req.payload)
        existing = self._find_open(req.kind, key) if key is not None else None
        if existing is not None:
            self._merge_events(existing, req)
            return EnqueueResult(status=existing.status, job_id=existing.id)
        account = req.account_id or (
            self._target_owner.get(req.target_id) if req.target_id else None
        )
        held = False
        available = now
        earliest: datetime | None = None
        if req.kind in RUN_KINDS and account is not None:
            probe = replace(req, account_id=account)
            runs_today = self._view().runs_today(account, now)
            held = daily_limit_reached(account, runs_today, self._config)
            if held:
                earliest = earliest_run_at(probe, now, self._config, runs_today)
                available = earliest or now
        job = Job(
            id=self._new_id(),
            kind=req.kind,
            status=JobStatus.QUEUED,
            phase=_initial_phase(req.kind),
            source=req.source,
            requested_level=req.requested_level,
            confidential=confidential,
            available_at=available,
            target_id=req.target_id,
            paper_id=req.paper_id,
            run_id=req.run_id,
            account_id=account,
            journal_space_id=space,
            dedupe_key=key,
            payload=dict(req.payload),
            parent_job_id=req.parent_job_id,
        )
        self._jobs[job.id] = job
        return EnqueueResult(
            status=JobStatus.QUEUED,
            job_id=job.id,
            reason="daily_limit" if held else None,
            earliest_run_at=earliest,
        )

    def _find_open(self, kind: JobKind, key: str) -> Job | None:
        for job in self._jobs.values():
            if job.kind is kind and job.dedupe_key == key and job.status in _OPEN_STATUSES:
                return job
        return None

    def _merge_events(self, existing: Job, req: EnqueueRequest) -> None:
        """Append the event ID of an event request to the job it deduplicates into (R11.4)."""
        if req.source is not RequestSource.EVENT:
            return
        new_ids: list[JsonValue] = []
        many = req.payload.get("event_ids")
        if isinstance(many, list):
            new_ids.extend(many)
        one = req.payload.get("event_id")
        if isinstance(one, str):
            new_ids.append(one)
        if not new_ids:
            return
        current = existing.payload.get("event_ids")
        merged: list[JsonValue] = list(current) if isinstance(current, list) else []
        merged.extend(item for item in new_ids if item not in merged)
        payload = dict(existing.payload)
        payload["event_ids"] = merged
        self._jobs[existing.id] = replace(existing, payload=payload)

    def enqueue_follow_up(
        self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]
    ) -> str | None:
        """Enqueue a run-derived job copying identifiers and ``confidential`` from the run.

        Raises ``StoreError`` when this store's pool may not enqueue ``kind`` or the run is
        unknown. Returns the existing job instead of a second one: any status for the kinds
        that exist once per run, a queued one for ``notify`` (R23.5), an open one otherwise.
        """
        if self._pool is Pool.ALL:
            allowed = frozenset().union(*_FOLLOW_UP_KINDS.values())
        else:
            allowed = _FOLLOW_UP_KINDS[self._pool]
        if kind not in allowed:
            raise StoreError(f"pool {self._pool.value} cannot enqueue {kind.value}")
        if run_id is None and kind is not JobKind.NOTIFY:
            raise StoreError(f"{kind.value} needs a run")
        now = self._clock.now()
        run = self._runs.get(run_id) if run_id is not None else None
        if run_id is not None and run is None:
            raise StoreError(f"unknown run {run_id!r}")
        key = dedupe_key(kind, None, None, run_id, {})
        if kind is JobKind.NOTIFY:
            for job in self._jobs.values():
                if job.kind is kind and job.status is JobStatus.QUEUED:
                    return job.id
        else:
            for job in self._jobs.values():
                if (
                    job.kind is kind
                    and job.dedupe_key == key
                    and (kind in _ONCE_PER_RUN or job.status in _OPEN_STATUSES)
                ):
                    return job.id
        body: dict[str, JsonValue] = dict(payload)
        source = RequestSource.EVENT
        account: str | None = None
        if run is not None:
            origin = self._jobs.get(run.job_id)
            if origin is not None:
                source, account = origin.source, origin.account_id
            body["run_id"] = run.id
            body["paper_id"] = run.paper_id
        job = Job(
            id=self._new_id(),
            kind=kind,
            status=JobStatus.QUEUED,
            phase=_initial_phase(kind),
            source=source,
            requested_level=run.requested_level if run is not None else 0,
            confidential=run.confidential if run is not None else False,
            available_at=now,
            target_id=run.target_id if run is not None else None,
            paper_id=run.paper_id if run is not None else None,
            run_id=run_id,
            account_id=account,
            journal_space_id=run.journal_space_id if run is not None else None,
            dedupe_key=key,
            payload=body,
        )
        self._jobs[job.id] = job
        return job.id

    def private_key_ready(self, now: datetime) -> bool:
        """Return whether fresh running verifier and repairer workers report the key (R16.9)."""
        now = ensure_aware(now)
        stale = timedelta(seconds=self._config.worker_stale_after_s)
        for pool in _KEY_POOLS:
            if not any(
                beat.pool is pool
                and beat.state == "running"
                and beat.private_key_configured
                and now - ensure_aware(beat.seen_at) <= stale
                for beat in self._beats.values()
            ):
                return False
        return True

    def heartbeat(self, beat: Heartbeat) -> None:
        """Upsert the worker's heartbeat; a pool without a role is rejected."""
        if beat.pool is Pool.ALL:
            raise StoreError("a heartbeat needs a concrete pool")
        self._beats[beat.worker_id] = replace(beat, seen_at=ensure_aware(beat.seen_at))

    # -- claiming -------------------------------------------------------------------------

    def _view(self) -> ClaimView:
        open_papers = {
            run.paper_id: run.id for run in self._runs.values() if run.paper_id and _is_open(run)
        }
        return ClaimView(
            config=self._config,
            open_run_papers=open_papers,
            run_created_at={k: tuple(v) for k, v in self._run_created.items()},
        )

    def claim(self, worker_id: str, pool: Pool, now: datetime) -> Job | None:
        """Claim the next job for ``pool``: lease, first claim time, expired leases retried."""
        now = ensure_aware(now)
        chosen = pick(tuple(self._jobs.values()), now, self._view(), pool)
        if chosen is None:
            return None
        retried = chosen.status is JobStatus.CLAIMED
        claimed = replace(
            chosen,
            status=JobStatus.CLAIMED,
            lease_owner=worker_id,
            lease_expires_at=now + timedelta(seconds=self._config.lease_s),
            first_claimed_at=chosen.first_claimed_at or now,
            attempt_count=chosen.attempt_count + (1 if retried else 0),
        )
        self._jobs[claimed.id] = claimed
        return claimed

    def renew(self, job_id: str, worker_id: str, now: datetime) -> bool:
        """Extend the lease; only the current owner of a claimed job may (R1.3, R1.5)."""
        job = self._jobs.get(job_id)
        if job is None or job.status is not JobStatus.CLAIMED or job.lease_owner != worker_id:
            return False
        expires = ensure_aware(now) + timedelta(seconds=self._config.lease_s)
        self._jobs[job_id] = replace(job, lease_expires_at=expires)
        return True

    def release(self, job_id: str, worker_id: str) -> None:
        """Give a claimed job back without counting a retry; other workers' calls do nothing."""
        job = self._jobs.get(job_id)
        if job is None or job.status is not JobStatus.CLAIMED or job.lease_owner != worker_id:
            return
        self._jobs[job_id] = self._unleased(job, JobStatus.QUEUED)

    @staticmethod
    def _unleased(job: Job, status: JobStatus) -> Job:
        return replace(job, status=status, lease_owner=None, lease_expires_at=None)

    def _require(self, job_id: str) -> Job:
        try:
            return self._jobs[job_id]
        except KeyError:
            raise StoreError(f"unknown job {job_id!r}") from None

    def complete_phase(self, job_id: str, worker_id: str, row: StageRow) -> None:
        """Store the stage row and send the job to the router (phase ``route``)."""
        job = self._require(job_id)
        if job.status is not JobStatus.CLAIMED or job.lease_owner != worker_id:
            raise LeaseError(f"worker {worker_id!r} does not hold the lease of job {job_id!r}")
        if job.kind in RUN_KINDS and row.run_id is not None:
            self._store_row(row)
        else:
            self._job_rows.setdefault(job_id, []).append(row)
            self._results[job_id] = stage_result_payload(row)
        queued = replace(
            self._unleased(job, JobStatus.QUEUED),
            phase=Phase.ROUTE.value,
            available_at=self._clock.now(),
        )
        self._jobs[job_id] = queued

    def _store_row(self, row: StageRow) -> None:
        assert row.run_id is not None
        rows = self._rows.setdefault(row.run_id, [])
        for index, stored in enumerate(rows):
            if (
                stored.ended_at is None
                and stored.stage == row.stage
                and stored.started_at == row.started_at
            ):
                rows[index] = row
                return
        rows.append(row)

    def requeue(
        self,
        job_id: str,
        *,
        phase: str,
        available_at: datetime,
        reason: str | None,
        count_retry: bool,
    ) -> None:
        """Queue the job again at ``phase``; ``count_retry`` adds one to its attempt count."""
        job = self._require(job_id)
        self._jobs[job_id] = replace(
            self._unleased(job, JobStatus.QUEUED),
            phase=phase,
            available_at=ensure_aware(available_at),
            attempt_count=job.attempt_count + (1 if count_retry else 0),
        )
        self._reasons[job_id] = reason

    def defer(self, job_id: str, until: datetime, reason: str) -> None:
        """Defer the job to ``until``, release its lease and close its open stage row (R13)."""
        job = self._require(job_id)
        until = ensure_aware(until)
        self._jobs[job_id] = replace(self._unleased(job, JobStatus.DEFERRED), available_at=until)
        self._reasons[job_id] = reason
        if job.run_id is None:
            return
        rows = self._rows.get(job.run_id, [])
        for index in range(len(rows) - 1, -1, -1):
            if rows[index].ended_at is None:
                rows[index] = replace(
                    rows[index],
                    outcome="deferred",
                    reason_code=reason,
                    ended_at=self._clock.now(),
                )
                break

    def finish(self, job_id: str, status: JobStatus, result: Mapping[str, JsonValue]) -> None:
        """End the job with a final status and keep its result."""
        if status in _OPEN_STATUSES:
            raise StoreError(f"{status.value} is not a final status")
        job = self._require(job_id)
        self._jobs[job_id] = self._unleased(job, status)
        self._results[job_id] = dict(result)

    # -- runs -----------------------------------------------------------------------------

    def open_run(self, job: Job, now: datetime) -> Run:
        """Open the run of a run job, copying ``confidential`` and its identifiers (R22.3).

        A job that already has a run gets that run back. A run has no paper only while it is
        ``queued`` or ``resolving``; a paper that has another open run is refused (R6.1).
        """
        now = ensure_aware(now)
        if job.run_id is not None and job.run_id in self._runs:
            return self._runs[job.run_id]
        if job.kind not in RUN_KINDS:
            raise StoreError(f"{job.kind.value} does not open a run")
        if job.paper_id is not None:
            holder = self._open_run_of(job.paper_id)
            if holder is not None:
                raise StoreError(f"paper {job.paper_id!r} already has an open run")
        run = Run(
            id=self._new_id(),
            run_type=RunType(job.kind.value),
            stage="queued",
            requested_level=job.requested_level,
            confidential=job.confidential,
            job_id=job.id,
            paper_id=job.paper_id,
            target_id=job.target_id,
            journal_space_id=job.journal_space_id,
        )
        self._runs[run.id] = run
        self._rows[run.id] = []
        if job.account_id is not None:
            self._run_created.setdefault(job.account_id, []).append(now)
        stored = self._jobs.get(job.id)
        if stored is not None:
            self._jobs[job.id] = replace(stored, run_id=run.id)
        return run

    def _open_run_of(self, paper_id: str, *, besides: str | None = None) -> Run | None:
        for run in self._runs.values():
            if run.paper_id == paper_id and run.id != besides and _is_open(run):
                return run
        return None

    def set_run_paper(self, run_id: str, paper_id: str) -> bool:
        """Give a run its paper; ``False`` when another open run holds the paper (R6.5)."""
        run = self.run(run_id)
        if self._open_run_of(paper_id, besides=run_id) is not None:
            return False
        self._runs[run_id] = replace(run, paper_id=paper_id)
        job = self._jobs.get(run.job_id)
        if job is not None:
            self._jobs[job.id] = replace(job, paper_id=paper_id)
        return True

    def run(self, run_id: str) -> Run:
        """Return a run; ``StoreError`` when unknown."""
        try:
            return self._runs[run_id]
        except KeyError:
            raise StoreError(f"unknown run {run_id!r}") from None

    def stage_rows(self, run_id: str) -> Sequence[StageRow]:
        """Return the run's stage rows in the order they started."""
        return tuple(self._rows.get(run_id, ()))

    def start_stage(self, run_id: str, stage: StageName, now: datetime) -> StageRow:
        """Open a stage row for the run (outcome ``started``)."""
        self.run(run_id)
        row = StageRow(run_id=run_id, stage=stage, outcome="started", started_at=ensure_aware(now))
        self._rows.setdefault(run_id, []).append(row)
        return row

    def end_stage(self, row: StageRow) -> None:
        """Replace the open stored row that ``row`` was started from with its ended form."""
        if row.run_id is None:
            raise StoreError("a stage row of a run needs its run ID")
        self.run(row.run_id)
        self._store_row(row)

    def set_stage_detail(self, run_id: str, stage: StageName, key: str, value: JsonValue) -> bool:
        """Merge one key into ``details`` of the run's newest ended ``stage`` row."""
        self.run(run_id)
        rows = self._rows.get(run_id, [])
        for index in range(len(rows) - 1, -1, -1):
            row = rows[index]
            if row.stage == stage and row.ended_at is not None and row.outcome != "data_missing":
                if row.details.get(key) is value:
                    return True
                details: dict[str, JsonValue] = {**row.details, key: value}
                rows[index] = replace(row, details=details)
                return True
        return False

    def move_run(self, run_id: str, to: StageName) -> None:
        """Move the run to stage ``to`` when the state machine allows it (R4.5).

        A run without a paper cannot go beyond ``resolving`` (R6.1).
        """
        run = self.run(run_id)
        if run.closed_reason is not None:
            raise StoreError(f"run {run_id!r} is closed")
        machine_type = statemachine.RunType(run.run_type.value)
        if not statemachine.is_allowed(machine_type, run.stage, to):
            raise StoreError(f"{run.run_type.value} cannot move from {run.stage} to {to}")
        if run.paper_id is None and to not in ("queued", "resolving"):
            raise StoreError("a run without a paper is allowed only at queued and resolving")
        self._runs[run_id] = replace(run, stage=to)

    def set_outcome(self, run_id: str, outcome: Outcome, reason: str | None) -> None:
        """Set the final outcome once; a second call is refused (R7.3)."""
        run = self.run(run_id)
        if run.outcome is not None:
            raise StoreError(f"run {run_id!r} already has an outcome")
        if run.closed_reason is ClosedReason.CHECK_FAILED:
            raise StoreError(f"run {run_id!r} closed {run.closed_reason.value} has no outcome")
        validate_outcome(outcome, reason)
        self._runs[run_id] = replace(run, outcome=outcome, reason_code=reason)

    def close_run(
        self, run_id: str, closed: ClosedReason, failure: Failure | None, totals: RunTotals
    ) -> None:
        """Close the run, keeping the failure facts and totals.

        A run closed ``check_failed`` has no outcome: one stored while the run was open is dropped
        (the database does the same in the one statement that closes it).
        """
        run = self.run(run_id)
        if run.closed_reason is not None:
            raise StoreError(f"run {run_id!r} is already closed")
        if closed is ClosedReason.CHECK_FAILED:
            run = replace(run, outcome=None, reason_code=None)
        self._runs[run_id] = replace(run, closed_reason=closed)
        self._closures[run_id] = (failure, totals)
