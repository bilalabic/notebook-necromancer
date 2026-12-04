"""Pure claim rules: pool phases, priority, night window, one open run per paper, daily limit.

Covers scheduler-events R2.1, R2.2, R2.3, R2.4, R6.2, R13.2, R13.5, R17.1, R17.2, R17.3, R17.4,
R17.5, R23.1.

``pick`` is the reference model of ``engine.claim_job``. Every datetime is timezone-aware; the
night window and the daily-limit day are read in the configured time zones with ``zoneinfo``.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from necromancer_worker.core.clock import ensure_aware
from necromancer_worker.scheduler.config import ClaimConfig
from necromancer_worker.scheduler.types import (
    EnqueueRequest,
    Job,
    JobKind,
    JobStatus,
    Phase,
    Pool,
    RequestSource,
    priority_rank,
)

# Kinds that open a run; the daily limit and the one-open-run rule apply to them only.
RUN_KINDS: Final[frozenset[JobKind]] = frozenset(
    {JobKind.LINK_PULSE, JobKind.CODE_PULSE, JobKind.FULL_REPLICATION}
)

# Report and notification kinds: only the verifier pool claims them (R23.1).
VERIFIER_ONLY_KINDS: Final[frozenset[JobKind]] = frozenset(
    {
        JobKind.RENDER_PDF,
        JobKind.NOTIFY,
        JobKind.NOTIFY_DIGEST,
        JobKind.CHECK_FAILED_NOTICE,
    }
)

# Sources whose code_pulse jobs wait for the night window (R2.2); the others run any time (R2.4).
NIGHT_SOURCES: Final[frozenset[RequestSource]] = frozenset(
    {RequestSource.SCHEDULE, RequestSource.EVENT, RequestSource.CATCH_UP}
)

_GENERAL_KINDS: Final = frozenset(
    {
        JobKind.RESOLVE_TARGET,
        JobKind.INSTITUTION_SEARCH,
        JobKind.TARGET_CHECK,
        JobKind.ECOSYSTEM_SCAN,
        JobKind.CONFIDENTIAL_CLEANUP,
    }
)
_VERIFIER_KINDS: Final = frozenset(
    {JobKind.CLAIM_MAPPING, JobKind.CONFIDENTIAL_CLEANUP} | VERIFIER_ONLY_KINDS
)
_REPAIRER_KINDS: Final = frozenset({JobKind.RECIPE_LEARNING, JobKind.CONFIDENTIAL_CLEANUP})

# Phases a run job of the general pool can carry: a new job, then the stages general owns.
_GENERAL_RUN_PHASES: Final = (
    "queued",
    "general",
    "resolving",
    "link_check",
    "building_environment",
    "running",
)
_VERIFIER_RUN_PHASES: Final = ("verifying", "reported")
_REPAIRER_RUN_PHASES: Final = ("repairing",)


def _build_pool_phases() -> Mapping[Pool, frozenset[tuple[JobKind, str]]]:
    general: set[tuple[JobKind, str]] = {(k, Phase.GENERAL.value) for k in _GENERAL_KINDS}
    verifier: set[tuple[JobKind, str]] = {(k, Phase.VERIFIER.value) for k in _VERIFIER_KINDS}
    repairer: set[tuple[JobKind, str]] = {(k, Phase.REPAIRER.value) for k in _REPAIRER_KINDS}
    for kind in RUN_KINDS:
        general |= {(kind, phase) for phase in _GENERAL_RUN_PHASES}
        verifier |= {(kind, phase) for phase in _VERIFIER_RUN_PHASES}
        repairer |= {(kind, phase) for phase in _REPAIRER_RUN_PHASES}
    # A general worker applies the state machine to every job in phase ``route``, except the
    # report and notification kinds, which only the verifier pool ever touches.
    general |= {(k, Phase.ROUTE.value) for k in JobKind if k not in VERIFIER_ONLY_KINDS}
    return {
        Pool.GENERAL: frozenset(general),
        Pool.VERIFIER: frozenset(verifier),
        Pool.REPAIRER: frozenset(repairer),
    }


# Reference data mirrored by ``engine.pool_phases``: pool -> allowed (kind, phase).
POOL_PHASES: Final[Mapping[Pool, frozenset[tuple[JobKind, str]]]] = _build_pool_phases()


@functools.lru_cache(maxsize=32)
def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone {name!r}") from exc


def _local_instant(day: date, at: time, zone: ZoneInfo) -> datetime:
    """Return the UTC instant of wall-clock ``at`` on local ``day``.

    A time skipped by a clock change moves forward; an ambiguous one takes its first occurrence.
    """
    return datetime.combine(day, at).replace(tzinfo=zone).astimezone(UTC)


@dataclass(frozen=True)
class ClaimView:
    """What a claim decision needs besides the job itself.

    ``open_run_papers`` maps each paper to the ID of its open run (not ``reported``, not closed
    ``check_failed``); a deferred run stays in it (R13.5). A run with no paper holds nothing and
    is absent. ``run_created_at`` lists, per requesting account, the creation time of each run
    (the first claim of a run job, R17.1); only the entries on the current day in the limit
    time zone count.
    """

    config: ClaimConfig = field(default_factory=ClaimConfig)
    open_run_papers: Mapping[str, str] = field(default_factory=dict)
    run_created_at: Mapping[str, Sequence[datetime]] = field(default_factory=dict)

    def runs_today(self, account_id: str, now: datetime) -> int:
        """Count the account's runs created on the day of ``now`` in the limit time zone."""
        zone = _zone(self.config.daily_limit_tz)
        today = ensure_aware(now).astimezone(zone).date()
        created = self.run_created_at.get(account_id, ())
        return sum(1 for at in created if ensure_aware(at).astimezone(zone).date() == today)


def in_night_window(now: datetime, cfg: ClaimConfig) -> bool:
    """Return whether ``now`` lies in the night window (start inclusive, end exclusive).

    The window is read as wall-clock times in ``cfg.night_tz`` and may cross midnight.
    Raises ``ValueError`` when start and end are equal.
    """
    start, end = cfg.night_start, cfg.night_end
    if start == end:
        raise ValueError("night window start and end must differ")
    local = ensure_aware(now).astimezone(_zone(cfg.night_tz)).time()
    if start < end:
        return start <= local < end
    return local >= start or local < end


def next_night_start(now: datetime, cfg: ClaimConfig) -> datetime:
    """Return the first night window start strictly after ``now``, as a UTC datetime."""
    now_utc = ensure_aware(now)
    zone = _zone(cfg.night_tz)
    today = now_utc.astimezone(zone).date()
    starts = (
        _local_instant(today + timedelta(days=offset), cfg.night_start, zone)
        for offset in range(-1, 3)
    )
    return min(start for start in starts if start > now_utc)


def next_day_start(now: datetime, tz: str) -> datetime:
    """Return the first local midnight strictly after ``now`` in zone ``tz``, as UTC."""
    now_utc = ensure_aware(now)
    zone = _zone(tz)
    today = now_utc.astimezone(zone).date()
    return _local_instant(today + timedelta(days=1), time(0, 0), zone)


def needs_night_window(kind: JobKind, source: RequestSource) -> bool:
    """Return whether a job of ``kind`` from ``source`` is claimed only in the night window.

    ``full_replication`` waits for the night from every source (R2.3); ``code_pulse`` waits when
    it comes from a schedule, an event or catch-up (R2.2) and never when a person or the Crew
    asked for it (R2.4).
    """
    if kind is JobKind.FULL_REPLICATION:
        return True
    return kind is JobKind.CODE_PULSE and source in NIGHT_SOURCES


def pool_accepts(pool: Pool, kind: JobKind, phase: str) -> bool:
    """Return whether ``pool`` may claim a job of ``kind`` in ``phase`` (R23.1).

    ``Pool.ALL`` (in-memory runs and tests) accepts everything.
    """
    if pool is Pool.ALL:
        return True
    return (kind, phase) in POOL_PHASES[pool]


def daily_limit_reached(account_id: str | None, runs_today: int, cfg: ClaimConfig) -> bool:
    """Return whether new run jobs of the account are held today (R17.2, R17.5)."""
    if account_id is None or account_id.lower() in cfg.exempt_accounts:
        return False
    return runs_today >= cfg.daily_limit


def _due(job: Job, now: datetime) -> bool:
    """Return whether the job's status and time make it a candidate (R1.4, R13.2)."""
    if job.status in (JobStatus.QUEUED, JobStatus.DEFERRED):
        return ensure_aware(job.available_at) <= now
    if job.status is JobStatus.CLAIMED:
        expires = job.lease_expires_at
        return expires is not None and ensure_aware(expires) <= now
    return False


def _held_by_other_run(job: Job, view: ClaimView) -> bool:
    """Return whether the job's paper has an open run that is not the job's own (R6.2)."""
    if job.paper_id is None:
        return False
    holder = view.open_run_papers.get(job.paper_id)
    return holder is not None and holder != job.run_id


def claimable(job: Job, now: datetime, view: ClaimView, pool: Pool) -> bool:
    """Return whether a worker of ``pool`` may claim ``job`` at ``now``.

    A job is claimable when it is due (queued or deferred with ``available_at`` reached, or
    claimed with an expired lease), its kind and phase belong to the pool, the night window is
    open for the kinds that need it, and, for run kinds, the paper has no other open run and the
    account's daily limit does not hold a first claim.
    """
    now = ensure_aware(now)
    if not _due(job, now) or not pool_accepts(pool, job.kind, job.phase):
        return False
    if needs_night_window(job.kind, job.source) and not in_night_window(now, view.config):
        return False
    if job.kind not in RUN_KINDS:
        return True
    if _held_by_other_run(job, view):
        return False
    if job.first_claimed_at is not None or job.account_id is None:
        return True
    runs_today = view.runs_today(job.account_id, now)
    return not daily_limit_reached(job.account_id, runs_today, view.config)


def pick(jobs: Sequence[Job], now: datetime, view: ClaimView, pool: Pool) -> Job | None:
    """Return the job a worker of ``pool`` claims next, or ``None``.

    Order: priority rank, then ``available_at``, then job ID so the result is deterministic.
    """
    now = ensure_aware(now)
    eligible = [job for job in jobs if claimable(job, now, view, pool)]
    if not eligible:
        return None
    return min(
        eligible,
        key=lambda job: (priority_rank(job.kind), ensure_aware(job.available_at), job.id),
    )


def earliest_run_at(
    req: EnqueueRequest, now: datetime, cfg: ClaimConfig, runs_today: int
) -> datetime | None:
    """Return when a new job of ``req`` can first be claimed, or ``None`` when it can now.

    A run job of an account at its limit waits for the start of the account's next day in the
    limit time zone; a job that needs the night window then waits for the first open window at
    or after that time (R17.4). ``runs_today`` is the account's count for the current day.
    """
    now = ensure_aware(now)
    at = now
    if req.kind in RUN_KINDS and daily_limit_reached(req.account_id, runs_today, cfg):
        at = next_day_start(now, cfg.daily_limit_tz)
    if needs_night_window(req.kind, req.source) and not in_night_window(at, cfg):
        at = next_night_start(at, cfg)
    return None if at == now else at
