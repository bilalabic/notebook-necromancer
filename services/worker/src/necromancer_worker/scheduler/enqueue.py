"""The one enqueue API of the scheduler.

Covers scheduler-events R3.1, R3.4, R3.7, R3.9, R16.9, R17.4, R22.1.

Every producer (panel through ``public.enqueue_job``, schedules, intake, event handlers, the
CLI) creates jobs through ``enqueue``. The rules (caller limits, levels, deduplication, the
confidential flag, the private-key check and the daily limit) are applied by the store: the
Postgres store calls ``public.enqueue_job``, the in-memory store applies the same pure rules
from ``levels`` and ``claimability``. A refused request creates no job and carries a reason:
``validation:<field>`` or ``private_key_missing``. A request over the daily limit is never
refused: it is queued with reason ``daily_limit`` and ``earliest_run_at`` set.
"""

from __future__ import annotations

import logging
from datetime import datetime

from necromancer_worker.core.clock import ensure_aware
from necromancer_worker.scheduler.store import SchedulerStore
from necromancer_worker.scheduler.types import EnqueueRequest, EnqueueResult

_log = logging.getLogger(__name__)


def enqueue(store: SchedulerStore, req: EnqueueRequest, now: datetime) -> EnqueueResult:
    """Enqueue ``req`` through ``store`` and return the job, or ``refused`` with a reason.

    ``now`` must be timezone-aware. Only the kind, source and outcome are logged, never the
    payload (R3.4).
    """
    result = store.enqueue(req, ensure_aware(now))
    _log.info(
        "enqueue kind=%s source=%s status=%s reason=%s",
        req.kind.value,
        req.source.value,
        str(result.status),
        result.reason,
    )
    return result
