# Design Document: scheduler-events

## Overview

scheduler-events turns the stage functions of the other specs into a running engine: a Postgres job table consumed with `FOR UPDATE SKIP LOCKED`, the run state machine with one record per stage, the outcome rule with reason codes, infrastructure retries that end in `check_failed`, per-target schedules and missed-job catch-up, the ecosystem event trigger, journal submission intake, the daily run limit, the run-derived jobs (`claim_mapping`, `recipe_learning`, `confidential_cleanup`, `render_pdf`, `notify`, `check_failed_notice`), the `notify_digest` tick, and the wiring of every stage function. It provides the Postgres adapters of the two specs it imports directly: code-pulse's `RunLevelWriter`, `PaperStore` and `CodeSource`, and the resolver's `TargetReader` (W2). It writes no adapter for the ports of link-pulse, repair-loop, verifier or reports; each of those ships `necromancer_worker.<sub>.wiring` and `<sub>.adapters` (X1, Decision 3).

The design keeps the decisions in pure Python (state machine, outcome rule, retry budget, claimability, levels, confidential flag) and the shared state in Postgres. Every decision function has an in-memory twin used by unit and property tests; the Postgres store is checked against the in-memory store on generated cases (parity tests).

Package: `services/worker/src/necromancer_worker/scheduler/`. It imports `core`, and in its `wiring` and `adapters` modules only, `resolver`, `code_pulse` and `mcp_sources`; `registry.py` names `code_pulse.ports` types under `typing.TYPE_CHECKING` only. It never imports `openai` or `model`.

## Architecture

### Worker pools and database roles

Each worker process runs one pool, chosen by `NECRO_WORKER_POOL`, and connects to the queue with that pool's database role. The pool is derived in SQL from `current_user` (`engine.role_pools`), never from an argument.

| Pool | Queue role | Handles | Process holds |
| --- | --- | --- | --- |
| `general` | `necro_scheduler` | run stages `resolving`, `link_check`, `building_environment`, `running` and phase `route`; jobs `resolve_target`, `institution_search`, `target_check`, `ecosystem_scan`, `confidential_cleanup` phase `general`; schedule ticks and sweeps | DSNs of scheduler, resolver, link-pulse, code-pulse; blob stores `main`, `paper_texts`; no `OPENAI_*`, no reporter DSN, no `reports` store, no notification secrets |
| `verifier` | `necro_verifier` | run stages `verifying`, `reported`; jobs `claim_mapping`, `render_pdf`, `notify`, `notify_digest`, `check_failed_notice`, `confidential_cleanup` phase `verifier` | DSNs of verifier and reporter; stores `main`, `paper_texts`, `reports`; `OPENAI_API_KEY_PUBLIC`, `OPENAI_API_KEY_PRIVATE`; notification secrets (`TELEGRAM_BOT_TOKEN` and reports' other channel variables) |
| `repairer` | `necro_repairer` | run stage `repairing`; jobs `recipe_learning`, `confidential_cleanup` phase `repairer` | DSNs of repairer, code-pulse, link-pulse (repair-loop Decision 3); store `main` only (`NECRO_BLOB_STORES=main`); `OPENAI_API_KEY_PUBLIC`, `OPENAI_API_KEY_PRIVATE` |
| `all` | none | everything, on `InMemorySchedulerStore` only | tests and local dry runs; refuses a Postgres store and `NECRO_ENV=production` |

A run job carries its current stage in `jobs.phase`. When a stage of another pool is next, the job is re-queued with that phase, and only that pool can claim it. This keeps necro-rules 2 and 4 physical: the repairer process never has the paper-text store, the `reports` store, the verifier's role or a claim (Decision 1). Each pool is one compose service with an explicit environment allow-list; only `worker-verifier` and `worker-repairer` receive model keys (Decision 9).

Pools other than `general` never write run state. They run their stage and call `engine.complete_phase`, which stores the `StageResult` on a new `run_stages` row and moves the job to phase `route`; a `general` worker then applies the state machine (Decision 2).

### Module map

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | `JobKind`, `JobStatus`, `RequestSource`, `RunType`, `Pool`, `Phase`, `Outcome`, `ReasonCode`, `ClosedReason`; dataclasses `Job`, `Run`, `StageRow`, `EnqueueRequest`, `EnqueueResult`, `CleanupTarget`, `CleanupResult`; Protocols `CardSink`, `FollowUpEnqueuer` | all |
| `config.py` | `SchedulerSettings.from_env` (defaults below); `config_row()` mirrored into `engine.scheduler_config` (`necro_scheduler` only reads that table and rewrites it through the definer function `engine.set_scheduler_config`) | R2, R8, R9, R14, R17, R20.8, R23.3 |
| `statemachine.py` | Pure stage order per run type, `next_step(run, event) -> Step` | R4, R12.2, R12.3, R12.5 |
| `outcome.py` | Pure outcome and reason-code rule over a run's stage results | R7 |
| `retry.py` | Pure backoff and shared retry budget | R8.1, R8.7, R12.1, R12.4, R20.5 |
| `claimability.py` | Pure claim rules: pool, priority, night window, one open run per paper, daily limit, `earliest_run_at` | R2, R6, R13.2, R17 |
| `levels.py` | Requested level, job-kind and caller rules; enqueue validation; `dedupe_key`; `derive_confidential` | R3.3, R3.5, R3.9, R18, R22.1 |
| `store.py` | `SchedulerStore` Protocol; `InMemorySchedulerStore` using the pure rules | R1, R5, R6, R13, R22 |
| `queue.py` | `QueueClient` over the SQL queue functions; `PgFollowUpEnqueuer` | R1, R13, R14, R23.5 |
| `pg_store.py` | `PgSchedulerStore` (role `necro_scheduler`) | R1, R3-R10, R15-R22 |
| `enqueue.py` | `enqueue(req)` over `public.enqueue_job` and the same Python rules for the in-memory store | R3, R16.9, R17.4, R18, R22.1 |
| `interpret.py` | Map each stage's `StageResult` to a state-machine event; reads `engine.code_runs` for level facts | R4.7, R4.9, R7.1 |
| `router.py` | Apply an event: transitions, retries, deferral, outcome, closing, run-derived jobs | R4-R8, R12, R13, R19, R20, R23.2, R23.4 |
| `executor.py` | Run one claimed job phase: build `StageContext` from the job, call the handler, capture logs and cost, record the result | R4.3, R5.2, R15.3, R20.2 |
| `logs.py` | Per-stage log capture into the pool's log store | R4.3, R21.5 |
| `costs.py` | Cost from `StageResult.details["cost"]`; run totals | R15 |
| `registry.py` | `Registry`: stage, job and cleanup factories per pool, providers (`finding_sink`, `link_checker`, `critical_cells`, `report_status`), follow-up enqueuer; readiness | R14.1, X1 |
| `wiring/__init__.py`, `wiring/resolver.py`, `wiring/code_pulse.py` | Discovery of `<subpackage>.wiring`; resolver and code-pulse wiring | W2 |
| `adapters/target_reader.py` | `PgTargetReader` (resolver's `TargetReader`) | R9.3, W2 |
| `adapters/paper_store.py`, `adapters/code_source.py`, `adapters/run_level_writer.py` | code-pulse ports (the `CriticalCellSource` is the verifier's, registered through `registry.critical_cells`; the scheduler ships none, X1) | R4.6, R16.3, W2 |
| `worker.py` | Worker loop, lease renewal thread, stop signal, heartbeat | R1.3, R14 |
| `schedules.py` | `target_schedules` due computation, tick, first due after `resolve_target`, catch-up, `notify_digest` tick | R3.8, R9, R10, R22.4, R23.3 |
| `target_check.py` | `target_check` handler | R3.6, R22.4 |
| `clients/pypi.py`, `clients/eol.py` | PyPI JSON and Python end-of-life clients on `core.http` | R11.6 |
| `ecosystem.py` | `ecosystem_scan` handler | R11, R22.4 |
| `intake/signature.py`, `intake/payload.py`, `intake/service.py`, `intake/http.py` | Webhook verification, payload schema, intake logic, WSGI app | R16 |
| `cleanup.py` | `confidential_cleanup` eligibility, sweep, phases, re-sweep and operator alert; intake payload and stage log deletion | R16.8, R20.4, R20.6-R20.9, R21 |
| `__main__.py` | `worker`, `tick`, `enqueue`, `serve-intake` subcommands | DC8 |

```mermaid
flowchart LR
  panel[panel / Crew] -->|public.enqueue_job| jobs[(public.jobs)]
  ojs[OJS / Crew bridge] -->|HMAC POST| intake[intake service] -->|public.enqueue_job| jobs
  tick[ticks, catch-up, digests, cleanup sweep] --> jobs
  jobs -->|engine.claim_job SKIP LOCKED| g[general worker] & v[verifier worker] & r[repairer worker]
  g & v & r -->|engine.complete_phase| route[phase route]
  route -->|general: router.py| runs[(runs, run_stages)]
  route -->|engine.enqueue_follow_up| jobs
  v -->|notify via engine.enqueue_follow_up| jobs
```

## Components and interfaces

### Types and settings

```python
class JobKind(StrEnum):
    RESOLVE_TARGET = "resolve_target"; INSTITUTION_SEARCH = "institution_search"
    CLAIM_MAPPING = "claim_mapping"; CHECK_FAILED_NOTICE = "check_failed_notice"
    NOTIFY = "notify"; RENDER_PDF = "render_pdf"; RECIPE_LEARNING = "recipe_learning"
    CONFIDENTIAL_CLEANUP = "confidential_cleanup"; NOTIFY_DIGEST = "notify_digest"
    TARGET_CHECK = "target_check"; LINK_PULSE = "link_pulse"; ECOSYSTEM_SCAN = "ecosystem_scan"
    CODE_PULSE = "code_pulse"; FULL_REPLICATION = "full_replication"

RUN_DERIVED: Final[frozenset[JobKind]]   # claim_mapping, recipe_learning, confidential_cleanup,
                                         # render_pdf, check_failed_notice, notify
CLIENT_KINDS: Final[frozenset[JobKind]]  # resolve_target, institution_search, link_pulse,
                                         # code_pulse, full_replication (R3.9)

class JobStatus(StrEnum): QUEUED, CLAIMED, DEFERRED, DONE, FAILED, CHECK_FAILED
class Pool(StrEnum): GENERAL, VERIFIER, REPAIRER, ALL
class Outcome(StrEnum): WORKING, REPAIRED, UNREPAIRABLE, DATA_MISSING

REASON_CODES: Final[Mapping[Outcome, tuple[str, ...]]] = {
    Outcome.WORKING: (),
    Outcome.REPAIRED: ("fix_tested",),
    Outcome.UNREPAIRABLE: ("fix_rejected", "limits_reached", "external_service_discontinued",
                           "scientific_change_needed", "environment_not_installable"),
    Outcome.DATA_MISSING: ("data_unavailable", "code_unavailable"),
}   # the single owned list (R7.9); order is the tie-break of R7.11

PRIORITY: Final[tuple[frozenset[JobKind], ...]]   # R2.1 ranks; target_check, link_pulse and
                                                  # ecosystem_scan share one rank

@dataclass(frozen=True)
class CleanupTarget:                 # what every cleanup participant receives (R20.9)
    run_id: str; paper_id: str | None; job_id: str
    intake_id: str | None; journal_space_id: str | None

@dataclass(frozen=True)
class CleanupResult:
    participant: str
    state: Literal["done", "failed"]
    deleted: int                     # rows plus objects removed
    detail: str | None               # error type only, never data

class CardSink(Protocol):            # reports' production FindingSink satisfies it (X2)
    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None: ...   # one CARD_SCHEMA-shaped card (reports' FindingSink signature)

class FollowUpEnqueuer(Protocol):    # offered to verifier-pool handlers (R23.5)
    def notify(self, run_id: str | None) -> None: ...
```

`SchedulerSettings` (all `SCHEDULER_*`, defaults are the requirements' proposals): `LEASE_S` 900, `LEASE_RENEW_S` 60, `TICK_S` 60, `NIGHT_START` 01:30, `NIGHT_END` 07:30, `NIGHT_TZ` Europe/Istanbul, `CHECK_RETRY_LIMIT` 3, `BACKOFF_BASE_S` 60, `BACKOFF_FACTOR` 2, `RECIPE_LEARNING_RETRY_LIMIT` 3, `INTERRUPT_LIMIT` 3, `DAILY_LIMIT` 20, `DAILY_LIMIT_TZ` Europe/Istanbul, `EXEMPT_ACCOUNTS` (comma-separated UUIDs), `HEARTBEAT_S` 30, `WORKER_STALE_AFTER_S` 90, `STOP_GRACE_S` 10, `ECOSYSTEM_SCAN_INTERVAL_H` 24, `PYPI_RATE_PER_S` 5, `ECOSYSTEM_TIMEOUT_S` 30, `ECOSYSTEM_CACHE_H` 6, `WEBHOOK_SKEW_S` 300, `INTAKE_MAX_BYTES` 52428800, `INTAKE_BIND` `0.0.0.0:8085` (inside the container; compose publishes it on the host's 127.0.0.1 only), `CLEANUP_RESWEEP_S` 3600; plus `NOTIFY_DIGEST_WINDOW` (minutes, default 60, the variable reports defines, read here so both use one value), `NECRO_WORKER_POOL` (default `general`), `SUBMISSION_WEBHOOK_SECRET` (secret, intake only) and, in `verifier` and `repairer` workers only, `private_key_configured: bool` from whether `OPENAI_API_KEY_PRIVATE` is non-empty (the value is never kept). The migration seeds `engine.scheduler_config` with these defaults; a `general` worker rewrites the claim-relevant subset at start, so SQL and Python use the same night window, limit and staleness (`worker_stale_after`, R14.3, the single threshold web-panel cites).

Frequencies come from web-panel's `targets.link_frequency` / `code_frequency` text values: `daily` 1 day, `weekly` 7 days, `monthly` 30 days, `quarterly` 91 days; an unknown value falls back to the run type's default (link weekly, code monthly) with a warning.

### Pure rules

```python
# statemachine.py
RUN_STAGES: Final[Mapping[RunType, tuple[StageName, ...]]]
@dataclass(frozen=True)
class Step:
    kind: Literal["advance", "retry", "defer", "repair", "verify", "close_reported", "check_failed"]
    to_stage: StageName | None; available_at: datetime | None; reason: str | None
def next_step(run: Run, event: StageEvent, budget: RetryBudget, now: datetime) -> Step: ...
def is_allowed(run_type: RunType, frm: StageName, to: StageName) -> bool: ...

# outcome.py
@dataclass(frozen=True)
class OutcomeSignals:
    data_missing_reason: str | None        # code-pulse data_missing, or repair-loop data_missing
    repair_reason: str | None              # repair-loop's unrepairable or repaired reason
    fix_rejected: bool                     # from the verifier's verifying result
    fixes_tested: bool                     # repair-loop returned repaired / fix_tested
def decide(signals: OutcomeSignals) -> tuple[Outcome, str | None]: ...
def validate(outcome: Outcome, reason: str | None) -> None: ...       # raises OutcomeError (R7.10)

# retry.py
@dataclass(frozen=True)
class RetryBudget:
    used: int; limit: int
def backoff(attempt: int, base_s: float, factor: float) -> timedelta: ...
def after_failure(budget: RetryBudget, now: datetime, base_s: float, factor: float) -> Retry | Exhausted: ...

# claimability.py
def in_night_window(now: datetime, cfg: ClaimConfig) -> bool: ...
def next_night_start(now: datetime, cfg: ClaimConfig) -> datetime: ...
def claimable(job: Job, now: datetime, ctx: ClaimView, pool: Pool) -> bool: ...
def pick(jobs: Sequence[Job], now: datetime, ctx: ClaimView, pool: Pool) -> Job | None: ...
def earliest_run_at(req: EnqueueRequest, now: datetime, cfg: ClaimConfig, runs_today: int) -> datetime | None: ...

# levels.py
def validate_request(req: EnqueueRequest, caller: Literal["jwt", "engine"]) -> EnqueueRequest | ValidationError: ...
def dedupe_key(kind: JobKind, target_id: str | None, paper_id: str | None, run_id: str | None,
               payload: Mapping[str, JsonValue]) -> str | None: ...
def derive_confidential(requested: bool, paper_confidential: bool | None, submission_target: bool) -> bool: ...
```

Routing rules in `next_step` (R4, R12):

| Event | Run type | Step |
| --- | --- | --- |
| stage `completed` / `done` | any | advance to the next stage of `RUN_STAGES` (`link_check` -> `reported` for `link_pulse`) |
| terminal stage result (`data_missing`, `missing: notebook`, `missing: code link`, no level completed after repair) | code / full | `verify` (to `verifying`, then `reported`) |
| `failed` + `environment` / `code` | code / full | `repair` (always before any terminal routing, R4.9) |
| `failed` + `environment` / `code` | `link_pulse` | treated as `infrastructure` (R12.3) |
| `failed` + `network_external` / `infrastructure`, or interrupted more than `INTERRUPT_LIMIT` | any | `retry` at the same stage while the budget lasts, else `check_failed` (R8, R12.1, R12.4) |
| repair outcome `repaired`, `unrepairable` or `data_missing` | code / full | `verify` (R4.4) |
| `repairing` `failed` + `network_external` | code / full | `retry` at `repairing` (R4.10, R12.5) |
| `deferred` (any stage, including repair-loop's quota guard) | any | `defer` until `details["not_before"]` (R13) |
| `verifying` ends | code / full | `close_reported` path: decide the outcome, then `reported` |

`after_failure` uses `jobs.attempt_count` as the one budget: every retry of any kind (stage-level `network_external`, job-level infrastructure, expired lease, interruption, a paper still held by another open run under R6.5) increments it once (R8.1, R8.7).

`dedupe_key` (R3.3): `paper:<paper_id>` for `link_pulse`, `code_pulse`, `full_replication` (a submission job with no paper yet uses `target:<target_id>`); `target:<target_id>:<run_type>` for `target_check`; `target:<target_id>` for `resolve_target` and `notify_digest`; `run:<run_id>` for every run-derived kind except `notify`; `None` for `institution_search`, `ecosystem_scan` and `notify` (which has its own one-queued rule).

`derive_confidential` is the logical OR of its inputs (R22.1); a Hypothesis test pins that it is never false when any input is true.

### Store and queue

```python
class SchedulerStore(Protocol):
    def enqueue(self, req: EnqueueRequest, now: datetime) -> EnqueueResult: ...
    def enqueue_follow_up(self, kind: JobKind, run_id: str | None, payload: Mapping[str, JsonValue]) -> str | None: ...
    def private_key_ready(self, now: datetime) -> bool: ...
    def claim(self, worker_id: str, pool: Pool, now: datetime) -> Job | None: ...
    def renew(self, job_id: str, worker_id: str, now: datetime) -> bool: ...
    def release(self, job_id: str, worker_id: str) -> None: ...
    def complete_phase(self, job_id: str, worker_id: str, row: StageRow) -> None: ...
    def requeue(self, job_id: str, *, phase: str, available_at: datetime, reason: str | None,
                count_retry: bool) -> None: ...
    def defer(self, job_id: str, until: datetime, reason: str) -> None: ...       # R13.1
    def finish(self, job_id: str, status: JobStatus, result: Mapping[str, JsonValue]) -> None: ...
    def open_run(self, job: Job, now: datetime) -> Run: ...                      # R4.1, R4.2, R6, R22.3
    def set_run_paper(self, run_id: str, paper_id: str) -> bool: ...              # R6.5; False when held
    def run(self, run_id: str) -> Run: ...
    def stage_rows(self, run_id: str) -> Sequence[StageRow]: ...
    def start_stage(self, run_id: str, stage: StageName, now: datetime) -> StageRow: ...
    def end_stage(self, row: StageRow) -> None: ...
    def move_run(self, run_id: str, to: StageName) -> None: ...                   # validated (R4.5)
    def set_outcome(self, run_id: str, outcome: Outcome, reason: str | None) -> None: ...  # once (R7.3)
    def close_run(self, run_id: str, closed: ClosedReason, failure: Failure | None, totals: RunTotals) -> None: ...
    def heartbeat(self, beat: Heartbeat) -> None: ...
```

`InMemorySchedulerStore` implements it with dictionaries and the pure rules. `PgSchedulerStore` implements the `general` side with parameterized SQL as `necro_scheduler`; claim, renew, release, `complete_phase`, heartbeat, `private_key_ready` and `enqueue_follow_up` go through `QueueClient`, which calls the SQL functions with the connection of the process's pool role.

SQL functions (`SECURITY DEFINER`, `LANGUAGE plpgsql`, `SET search_path = pg_catalog, public, engine`; `REVOKE EXECUTE ... FROM PUBLIC, anon, authenticated` on each):

| Function | Behaviour | `EXECUTE` granted to |
| --- | --- | --- |
| `engine.claim_job(p_worker text, p_now timestamptz) returns setof public.jobs` | Pool from `current_user` via `engine.role_pools`; candidates are `queued` or `deferred` jobs with `available_at <= p_now`, or `claimed` jobs whose lease expired (attempt +1, R1.4); kind and phase allowed for the pool (`engine.pool_phases`); night window from `engine.scheduler_config` for scheduled/event/catch-up `code_pulse` and all `full_replication` (R2.2-R2.4); run jobs whose paper has another open run are skipped (R6.2, R13.5); a run job never claimed before is skipped while its account is at the daily limit and not exempt (R17.1, R17.2); order by priority rank, then `available_at`; `FOR UPDATE SKIP LOCKED LIMIT 1`; sets `claimed`, `lease_owner`, `lease_expires_at = p_now + lease`, `first_claimed_at` when null. | the three pool roles |
| `engine.renew_lease(p_job uuid, p_worker text, p_now timestamptz) returns boolean` | Extends the lease only for the current owner. | the three pool roles |
| `engine.release_job(p_job uuid, p_worker text)` | Back to `queued` without counting a retry (stop signal, R14.4). | the three pool roles |
| `engine.complete_phase(p_job uuid, p_worker text, p_result jsonb)` | For the lease owner: inserts the `run_stages` row (or the job result for non-run jobs) and sets `phase = 'route'`, `status = 'queued'`, `available_at = now()`. | the three pool roles |
| `engine.heartbeat(p_worker text, p_host text, p_version text, p_job uuid, p_state text, p_private_key boolean)` | Upserts `public.worker_heartbeats`, with `pool` from `current_user` via `engine.role_pools` (R14.2); a role without a pool raises. | the three pool roles |
| `engine.private_key_ready(p_now timestamptz) returns boolean` | True only when, for each of `verifier` and `repairer`, at least one heartbeat row has `state = 'running'`, `p_now - last_seen_at <= worker_stale_after` and `private_key_configured` (R16.9; Decision 5). | `necro_scheduler` |
| `engine.enqueue_follow_up(p_kind text, p_run_id uuid, p_payload jsonb) returns uuid` | Run-derived jobs (R22.2): the allowed kinds per role are `claim_mapping`, `recipe_learning`, `confidential_cleanup`, `render_pdf`, `check_failed_notice` for `necro_scheduler` and `notify` for `necro_verifier`; copies `confidential`, `paper_id`, `target_id`, `journal_space_id` and `requesting_account` from `public.runs` (for `notify` with a null run: `confidential = false`); payload is `p_payload` plus `run_id` and `paper_id`; dedupe by `dedupe_key`, and `notify` returns the queued one if any (R23.5); returns the job ID. | `necro_scheduler`, `necro_verifier` |

The pure `claimability.pick` is the reference model of `engine.claim_job`; a `db` parity test runs both on generated job sets and clocks and requires the same pick (R1, R2, R6, R17).

`PgFollowUpEnqueuer(conn)` implements `FollowUpEnqueuer.notify` over `engine.enqueue_follow_up('notify', ...)` with the verifier pool's queue connection; the executor hands it to the registry before a verifier-pool handler runs (Decision 6).

### Enqueue

```python
def enqueue(store: SchedulerStore, req: EnqueueRequest, now: datetime) -> EnqueueResult: ...
# EnqueueResult(job_id: str | None, status: Literal["queued", "refused"], reason: str | None,
#               earliest_run_at: datetime | None)
```

`public.enqueue_job(p_kind text, p_target_id uuid default null, p_paper_id uuid default null, p_level int default null, p_source text default 'panel', p_confidential boolean default false, p_payload jsonb default '{}', p_requesting_account uuid default null) returns jsonb` is the one enqueue interface (R3.1). Its result is `{"job_id", "status", "reason", "earliest_run_at"}`, `{"job_id": null, "status": "refused", "reason": "private_key_missing"}`, `{"error": "validation", "field": ...}` or `{"error": "forbidden"}`. These names are the contract web-panel uses (X9). It is `SECURITY DEFINER` and `LANGUAGE plpgsql` (its body reads web-panel's `public.targets`, created by a later migration, so it must not be validated at create time), executable by `authenticated` (panel, Crew signed in as an operator account) and `necro_scheduler` (schedules, intake, CLI). In order:

1. Caller: `jwt` when `request.jwt.claims ->> 'sub'` is set, else `engine` (role `necro_scheduler`). For `jwt` callers the kind must be in `CLIENT_KINDS`, the source `panel` or `crew`, the payload empty or (for `institution_search`) only `name` / `ror_id`, and `p_requesting_account` is ignored; else `{"error": "validation", "field": "kind" | "source" | "payload"}` (R3.9). Run-derived kinds are refused for every caller (they go through `engine.enqueue_follow_up`).
2. Validate level 0-3 and that a target or paper (or a name query for `institution_search`) is given, else a validation error and no row (R3.5).
3. For `jwt` callers, the subject must own the target, or a target linked to the paper through `target_papers`, else `{"error": "forbidden"}` (R3.2). The requesting account is the subject; for `engine` callers it is `p_requesting_account`, else the target's owner.
4. Level rules (R18): schedule/event/catch-up `code_pulse` -> 1; panel/Crew -> the given level or 1; submission -> 2 unless lower is given; a level-3 `code_pulse` request becomes `full_replication`; `full_replication` only from panel or Crew (R2.5).
5. `confidential = p_confidential OR papers.confidential OR (targets.journal_space_id IS NOT NULL)`; `jobs.journal_space_id` is copied from the target (R22.1, R16.7).
6. A confidential job is refused with `private_key_missing` unless `engine.private_key_ready(now())` (R16.9).
7. Dedupe: an existing `queued`, `claimed` or `deferred` job with the same kind and `dedupe_key` is returned (R3.3); event jobs append the event ID to `event_ids` (R11.4, R11.5).
8. Insert with `status = queued`; when the account is at its daily limit, `reason = daily_limit` and `earliest_run_at` = start of the account's next day, moved to the next night window start for night-only kinds (R17.4). Never an error for the limit.

The Python `enqueue` calls the function for `PgSchedulerStore` and applies the same rules in `InMemorySchedulerStore`; a parity test covers both.

### Interpretation of stage results

```python
@dataclass(frozen=True)
class StageEvent:
    kind: Literal["completed", "terminal", "failed", "deferred", "repair_outcome", "verified"]
    error_class: ErrorClass | None; reason_code: str | None; details: Mapping[str, JsonValue]
def interpret(stage: StageName, result: StageResult, code_run: CodeRunFacts | None) -> StageEvent: ...
```

| Stage (owner) | Result | Event |
| --- | --- | --- |
| `resolving` (resolver) | `done` with any resolution result; `details["paper_id"]` for a run that had no paper | `completed` (the router sets the run's paper, R6.5) |
| `resolving` | `failed` + class | `failed` |
| `link_check` (link-pulse) | `completed` | `completed` (link states are inputs to later stages, never an outcome, link-pulse R1.6) |
| `building_environment`, `running` (code-pulse) | `data_missing` + reason | `terminal` with that reason |
| | `deferred` | `deferred` (`details["not_before"]`) |
| | `completed` | `completed`; at the end of `running`, `terminal` when `engine.code_runs.level0_label` starts with `missing:` or `levels_completed` is empty after `repairing` ended |
| | `failed` + class | `failed` |
| `repairing` (repair-loop) | `repaired` (`fix_tested`), `unrepairable` (a reason from R7.9's `unrepairable` list) or `data_missing` (`data_unavailable`) | `repair_outcome` with that outcome and reason |
| | `deferred` (quota guard, `details["not_before"]`) | `deferred` |
| | `failed` + class | `failed` |
| `verifying` (verifier) | `completed` with `details["fix_rejected"]: bool` | `verified` |
| `reported` (reports) | `completed` | close the run `reported` |
| any | unknown outcome, or a reason code outside R7.9 or not of that outcome | `failed` + `infrastructure` (fail closed, logged) |

`outcome.signals_from_rows` reads the signals back from the run's `run_stages` rows, not from memory, so a resumed run decides the same outcome (R7, R5). A `data_missing` row from `building_environment`, `running` or `repairing` sets `data_missing_reason`.

### Executor, logs and cost

```python
def execute(job: Job, registry: Registry, deps: ExecutorDeps) -> StageRow: ...
def build_context(job: Job, run: Run | None, stage: StageName, deps: ExecutorDeps) -> StageContext: ...
```

`build_context` fills `core.stage.StageContext` from the job: `run_id`, `paper_id` (empty when unknown), `job_id`, `stage`, `confidential` (the job's flag), `requested_level`, `target_id`, `payload`, settings, clock, a per-stage logger and the process's blob stores. Non-run jobs get a fixed stage name, because core's `StageName` has no job-kind values: `claim_mapping` -> `building_environment`; `recipe_learning`, `render_pdf`, `notify`, `notify_digest`, `check_failed_notice`, `confidential_cleanup` -> `reported` (X13); `resolve_target`, `institution_search`, `target_check`, `ecosystem_scan` -> `queued`.

While the handler runs, `logs.capture(run_id, name, store)` attaches a handler (behind `core.logging.MaskingFilter`) to that logger. The text goes to `logs/<run_id>/<stage>.log` for run stages and `logs/<run_id>/<kind>.log` for run-derived jobs; jobs with no run use `logs/jobs/<job_id>/<kind>.log`. A later row of the same stage appends to the same object (read, concatenate, write). The store is `reports` in the `verifier` pool and `main` elsewhere; the row records `log_store` and `log_key` (R4.3, R21.5). The panel signs a link only for a `logs/<run_id>/` key after its RLS check on `run_stages` (web-panel). An exception escaping a handler becomes `StageResult("failed", INFRASTRUCTURE)` with the exception type only. Cost comes from `result.details["cost"] = {"tokens": {model: n}, "usd": x, "cpu_s": y}` when present (R15.3).

### Router

```python
def route(job: Job, store: SchedulerStore, registry: Registry, settings: SchedulerSettings, now: datetime) -> None: ...
```

Runs in the `general` pool for phase `route`. It reads the newest stage row, interprets it, asks `next_step`, and then moves the run and re-queues the job with the next phase (the pool that owns that stage claims it), re-queues with backoff for a retry, defers, or closes.

- `open_run` copies `confidential`, `target_id` and `journal_space_id` from the job (R22.3, R16.7) and leaves `paper_id` null for a submission job without a paper. After `resolving`, `set_run_paper` sets the paper on the run and the job; when the paper already has another open run it returns `False` and the job is re-queued at `link_check` with backoff, counting one retry (R6.5).
- On entering `reported` it decides and stores the outcome (`outcome.decide`, `set_outcome`, never again after, R7.3); `link_pulse` runs get none (R7.5). Closing `reported` stores elapsed and active time and the cost totals (R15.1, R15.2), finishes the job `done`, makes the paper's next run job claimable (R6.3), updates `target_schedules` when every run of the parent `target_check` is closed (R9.6), enqueues `recipe_learning` (R20.1), and enqueues `render_pdf` when `report_status.pdf_terminal(run_id)` is false (R23.2).
- `check_failed` closes the run with `closed_reason`, `failed_at`, `failed_stage`, `failed_service`, no outcome, no `verifying`, no report, no notification, an unchanged schedule (R8.2-R8.5), and enqueues `check_failed_notice` and `recipe_learning` (R8.6).
- For level >= 2 runs it enqueues one `claim_mapping` job the first time a `building_environment` or `running` result (completed or deferred) arrives while `engine.code_runs.notebooks` is non-empty for the run; code-pulse writes `notebooks` in the same transaction as the cells (X11), and the scheduler role can read `engine.code_runs` but not `engine.cells` (R19.1, R19.2). It records `mapping_available` on the `building_environment` row when that job's result arrives (R19.3).
- Every run-derived job goes through `store.enqueue_follow_up`, which copies `runs.confidential` (R22.2). The `recipe_learning` payload is `{run_id, paper_id, final_attempt, reached_verifying, confidential}` (R20.2, X13).

### Registry and wiring

```python
StageFactory = Callable[[], StageFn]          # called once, lazily, in a process of the given pool
CleanupFn = Callable[[CleanupTarget], CleanupResult]

class Registry:
    def stage(self, stage: StageName, factory: StageFactory, pool: Pool) -> None: ...
    def job(self, kind: JobKind, factory: StageFactory, pool: Pool) -> None: ...
    def cleanup(self, participant: str, factory: Callable[[], CleanupFn], pool: Pool) -> None: ...
    def finding_sink(self, factory: Callable[[DbRole], CardSink]) -> None: ...      # reports (X2)
    def link_checker(self, factory: Callable[[], "LinkChecker"]) -> None: ...      # link-pulse
    def critical_cells(self, factory: Callable[[], "CriticalCellSource"]) -> None: ...  # verifier
    def report_status(self, factory: Callable[[], ReportStatusSource]) -> None: ...  # reports
    def get_finding_sink(self, role: DbRole) -> CardSink: ...          # RegistryError when unset
    def get_link_checker(self) -> "LinkChecker": ...
    def get_critical_cells(self) -> "CriticalCellSource": ...           # NoCriticalCells when unset
    def get_report_status(self) -> ReportStatusSource | None: ...
    def follow_ups(self) -> FollowUpEnqueuer: ...                       # verifier pool only
    def handler(self, pool: Pool, kind: JobKind, phase: str) -> StageFn | None: ...
    def cleanups_for(self, pool: Pool) -> Mapping[str, CleanupFn]: ...
    def phases_for(self, pool: Pool) -> frozenset[tuple[JobKind, str]]: ...
    def ready(self, kind: JobKind) -> bool: ...

class ReportStatusSource(Protocol):
    def report_ready(self, run_id: str) -> bool: ...      # report JSON stored
    def pdf_terminal(self, run_id: str) -> bool: ...      # PDF done, or failed after its retries

def load_wiring(registry: Registry, env: Mapping[str, str]) -> list[str]: ...
```

`LinkChecker` and `CriticalCellSource` are imported from `code_pulse.ports` under `TYPE_CHECKING` only. Factories run lazily, the first time a process of the matching pool needs the handler, so a process never builds deps that need another pool's credentials, and the order of `wire` calls does not matter (Decision 7). `ready(kind)` is true when every stage of the run type has a handler in some pool and a finding sink is registered; a worker advertises only the (kind, phase) pairs it has handlers for, and run kinds only when `ready` (Decision 3).

`load_wiring` calls `wiring.resolver.wire` and `wiring.code_pulse.wire`, then, for each of `link_pulse`, `repair`, `verifier`, `reports`, imports `necromancer_worker.<name>.wiring` if `importlib.util.find_spec` finds it and calls its `wire(registry, env)`. Each of those specs ships its own `adapters.py` with the Postgres implementations of its ports (X1). Missing providers fall back to safe defaults: no `ReportStatusSource` means no `confidential_cleanup` or `render_pdf` is enqueued yet; no `CriticalCellSource` means code-pulse sees "no record" and applies its own timeout.

Resolver wiring (`wiring/resolver.py`): builds `ResolverDeps` with `PostgresResolverStore`, `PgTargetReader`, the worker clients, the necromancer-mcp sources from `mcp_sources.resolver_sources(mcp_sources.client_from_env(env))` when `mcp_sources` is importable (else resolver's `NotConfigured` sources), the `paper_texts` store, and registers `run_resolving` (stage `resolving`), `run_resolve_target`, `run_institution_search` and the `target_check` handler (jobs), and `delete_confidential_text` as cleanup participant `resolver`, all in `general`.

Code-pulse wiring (`wiring/code_pulse.py`): builds code-pulse's ports and registers `run_building_environment`, `run_running` and its confidential cleanup (participant `code_pulse`), all in `general`:

| Port | Implementation |
| --- | --- |
| `PaperStore` | `adapters/paper_store.PgPaperStore` over `public.papers` and `public.artifacts` as `necro_code_pulse` (resolver grants select and insert) |
| `CodeSource` | `adapters/code_source.ResolverCodeSource` over resolver's `GitAdapter`, `SwhAdapter`, `KaggleAdapter`, `ColabAdapter`; commit history from a blobless clone through resolver's `GitRunner` (`git log --format=%H %cI`), newest first; an artifact URL `necro-intake://<intake_id>/code/` copies the objects under `intake/<intake_id>/code/` from store `main` into `dest` (current version, no commits, R16.3) |
| `LinkChecker` | `registry.get_link_checker()` |
| `CriticalCellSource` | `registry.get_critical_cells()`: the verifier's `PgCriticalCellSource` registered through `registry.critical_cells(factory)`; `NoCriticalCells` (defined in `registry.py`) when the verifier is not wired |
| `PackageIndex` | `clients/pypi.PyPiClient.upload_time` |
| `RunLevelWriter` | `adapters/run_level_writer.PgRunLevelWriter`: `UPDATE public.runs SET achieved_level = %s WHERE id = %s` as `necro_code_pulse`, the only grant on that column |
| `FindingSink` (code-pulse's) | adapted from `registry.get_finding_sink(DbRole.CODE_PULSE)` |

`PgTargetReader` implements resolver's `TargetReader` over web-panel's `public.targets` (`id`, `owner_id`, `type`, `identifier`, `ror_id`, `subunit_selection`, `active`, `journal_space_id`) and `public.subunit_approvals` (`target_id`, `decision`, `decided_by`, `decided_at`) as `necro_resolver`.

### Schedules, catch-up, digests and target checks

```python
def due_rows(rows: Sequence[ScheduleRow], targets: Mapping[str, TargetFacts], now: datetime) -> list[ScheduleRow]: ...
def tick(store: SchedulerStore, catalog: TargetCatalog, now: datetime) -> TickReport: ...
def first_due(resolved_at: datetime, cfg: ClaimConfig) -> tuple[datetime, datetime]: ...   # R3.8
def catch_up(store: SchedulerStore, catalog: TargetCatalog, now: datetime) -> list[str]: ...
def digest_tick(store: SchedulerStore, catalog: TargetCatalog, now: datetime) -> list[str]: ...  # R23.3
```

`TargetCatalog` reads `targets.active`, `link_frequency`, `code_frequency` and `journal_space_id` (web-panel) and `target_resolutions.awaiting_approval` (resolver); it returns no submission target (`journal_space_id is not null`) at all, so no schedule path can reach one (R22.4). `tick` runs every `TICK_S` in each `general` worker under a transaction-level advisory lock, so two workers never enqueue the same due row; it enqueues one `target_check` per due row (R9.2) and skips inactive and awaiting-approval targets (R9.3). Frequency changes recompute `next_due_at` from `last_completed_at` (R9.4). `catch_up` runs at worker start and on every tick: a target whose `last_completed_at + frequency < now` and that has no open job of that type gets exactly one `target_check` with source `catch_up` (R10). Due times depend only on stored timestamps (R9.5). `digest_tick` enqueues one `notify_digest` (payload `target_id`) per catalog target with a run closed `reported` after `engine.target_digests.last_enqueued_at` and `last_enqueued_at` older than `NOTIFY_DIGEST_WINDOW`, then sets `last_enqueued_at` (R23.3).

`target_check` handler: calls resolver's `refresh_target`, then enqueues one run job of the due type per linked paper whose `papers.confidential` is false, with `parent_job_id` set (R3.6, R22.4).

### Ecosystem event trigger

`ecosystem_scan` is enqueued by the tick every `ECOSYSTEM_SCAN_INTERVAL_H`. It reads every distinct (package, version) and Python version from `engine.environments` joined to the newest `engine.code_runs` row per paper whose `papers.confidential` is false, queries `https://pypi.org/pypi/<name>/<version>/json` (`info.yanked`) and `https://endoflife.date/api/python.json` (cycle `eol` date <= today), stores new `engine.ecosystem_events` rows (unique on kind, package, version), and enqueues one `code_pulse` job with source `event` and the event ID per affected paper (R11, R22.4). Both clients use `core.http` with the timeout, rate limit and cache settings (R11.6); an unavailable source stores no event and records `source_unavailable` with the source name in the job result.

### Journal intake

```python
def verify_signature(secret: Secret, header: str, body: bytes, now: datetime, skew_s: int) -> bool: ...
def parse_payload(body: bytes, max_bytes: int) -> SubmissionPayload | PayloadError: ...
def handle_submission(body: bytes, header: str, deps: IntakeDeps, now: datetime) -> IntakeResponse: ...
def make_wsgi_app(deps: IntakeDeps) -> WSGIApplication: ...
```

- Endpoint `POST /intake/submission` (R16.1), a stdlib `wsgiref` app run by `python -m necromancer_worker.scheduler serve-intake` as the compose service `intake`: worker image, bound to `SCHEDULER_INTAKE_BIND` (`0.0.0.0:8085` inside the container), published as `127.0.0.1:8085:8085` so only the host's reverse proxy reaches it (Decision 4). Its environment is the scheduler DSN, stores `main` and `paper_texts`, `SUBMISSION_WEBHOOK_SECRET` and the `SCHEDULER_*` settings; it holds no `OPENAI_*` variable (R16.9).
- Header `X-Necro-Signature: t=<unix seconds>,v1=<hex>`; `v1 = HMAC-SHA256(SUBMISSION_WEBHOOK_SECRET, f"{t}." + body)`, compared with `hmac.compare_digest`, `|now - t| <= WEBHOOK_SKEW_S`; failure -> 401, nothing stored (R16.2). The secret and signature are never logged (R16.6, R16.10).
- JSON body: `submission_id`, `version`, `journal_space_id`, `editor_id`, `title`, `submitted_on`, optional `level`, `code_links`, `data_links`, `code_files` (name + base64), `manuscript` (name + base64); missing fields -> 422 naming the field (R16.3). An `editor_id` without a `journal_space_editors` row for that space -> 422 naming `editor_id` (R16.7).
- Private key: `store.private_key_ready(now)` (`engine.private_key_ready`) false -> 503 `private_key_missing`, nothing stored (R16.9).
- Replay of (submission ID, version) -> 200 with the existing job ID (R16.5).
- Otherwise: the manuscript goes to the `paper_texts` store at `intake/<intake_id>/manuscript/<name>` (it may carry target numbers); code files go to `main` at `intake/<intake_id>/code/<name>`; `engine.submission_intakes` stores metadata and these keys only (R16.4, R16.6); a `public.targets` row (`type = 'paper'`, `identifier = submission_id`, `submission_id` set, `journal_space_id` set, `owner_id` = `journal_spaces.intake_owner_id`, `active = true`; web-panel's check `(submission_id is null) = (journal_space_id is null)` holds) is inserted or reused through web-panel's unique key `(journal_space_id, submission_id)` by `SubmissionTargets.ensure_target(space_id, submission_id)` (R16.7); the editor is still checked against `journal_space_editors`, and `p_requesting_account` stays the editor; the job is enqueued through `public.enqueue_job` with `p_confidential = true`, source `submission`, `p_requesting_account` = the editor, and payload references (`intake_id`, `code_files_ref = "necro-intake://<intake_id>/code/"`, `manuscript_ref`) for resolver's `run_resolving`; 202 with the job ID. If `enqueue_job` still refuses (the key became unready), the stored objects and the intake row are deleted and the response is 503.

### Confidential cleanup

Eligibility (R20.6): a confidential run closed `reported` with `report_ready` and `pdf_terminal`, or closed `check_failed` with its `check_failed_notice` job terminal, and in both cases its `recipe_learning` job terminal (`done`, or `failed` after `RECIPE_LEARNING_RETRY_LIMIT`, R20.5). The cleanup sweep in the tick enqueues one `confidential_cleanup` job (dedupe `run:<run_id>`, so never two open at once) per eligible run without one.

The job has three phases, `general` -> `verifier` -> `repairer`, each claimed by its pool. Each phase builds a `CleanupTarget` for the run and calls every participant registered for its pool whose `engine.cleanup_states` row is not `done`, records the `CleanupResult` there, and always moves on to the next phase:

| Pool | Participants |
| --- | --- |
| `general` | `resolver`, `code_pulse`, `link_pulse`, and `scheduler_main` (this spec: intake payload objects in `main` and `paper_texts`, `payload_ref` cleared, `payload_deleted_at` set (R16.8); stage log objects under `logs/<run_id>/` in `main`) |
| `verifier` | `verifier`, `reports`, and `scheduler_reports_logs` (this spec: stage log objects under `logs/<run_id>/` in `reports`) |
| `repairer` | `repair` |

After the last phase, if any state is not `done`, the job is re-queued at the first phase that has one, counting one retry; when the budget is spent the job ends `failed`. The sweep then records one `engine.operator_alerts` row (`kind = 'cleanup_incomplete'`, the run and the owners not `done`), logs it at ERROR, and enqueues a new `confidential_cleanup` job once `CLEANUP_RESWEEP_S` has passed since the last one ended, until every owner is `done` (R20.8). When every log object of the run is gone, `run_stages.log_store` and `log_key` are cleared, keeping timings, outcomes and cost (R21.2). Participants delete everything they hold for the named run regardless of their own rows' flags (R20.9). No other code path deletes confidential data (R20.4); public runs never get the job (R20.7). code-pulse's own deletion covers only `runs/<run_id>/snapshot.tar` and `runs/<run_id>/exec/`, so it never touches `logs/` (X8).

### Worker loop and heartbeats

```python
def run_worker(pool: Pool, deps: WorkerDeps, stop: threading.Event) -> None: ...
```

Loop: `claim_job` -> `execute` (or `route` for phase `route`) -> `complete_phase`/router; a daemon thread renews the lease every `LEASE_RENEW_S` (R1.3); SIGTERM/SIGINT set `stop`, the current handler's job is released within `STOP_GRACE_S` and the heartbeat row is marked `stopped` (R14.4). Heartbeats every `HEARTBEAT_S` (R14.2) carry `private_key_configured` in `verifier` and `repairer` workers and `false` in `general`. `general` workers also run `tick`, `catch_up`, `digest_tick`, the cleanup sweep and the `ecosystem_scan` enqueue on their intervals. `public.worker_status` is a `security_invoker` view adding `stale = now() - last_seen_at > worker_stale_after` (R14.3, R24.2). Workers share nothing but the database (R14.1).

## Data model

Migrations (owner scheduler-events, later than code-pulse's `20261204010000`):

`supabase/migrations/20261204100000_scheduler-events_queue.sql`

| Table | Columns |
| --- | --- |
| `public.jobs` | `id uuid pk`, `kind text check`, `phase text not null`, `status text check in (queued, claimed, deferred, done, failed, check_failed)`, `target_id uuid`, `paper_id uuid`, `run_id uuid`, `parent_job_id uuid`, `journal_space_id uuid`, `request_source text check`, `requested_level int check between 0 and 3`, `confidential boolean not null`, `requesting_account uuid`, `priority int not null`, `dedupe_key text`, `available_at timestamptz not null`, `attempt_count int not null default 0`, `interrupt_count int not null default 0`, `lease_owner text`, `lease_expires_at timestamptz`, `first_claimed_at timestamptz`, `reason text`, `earliest_run_at timestamptz`, `event_ids uuid[] not null default '{}'`, `payload jsonb not null default '{}'`, `result jsonb`, `created_at`, `updated_at timestamptz` |
| `public.runs` | `id uuid pk`, `paper_id uuid` (null only while `stage in ('queued','resolving')`, check), `job_id uuid not null`, `target_id uuid`, `journal_space_id uuid`, `run_type text check`, `requested_level int`, `achieved_level int check between 0 and 3`, `stage text not null`, `confidential boolean not null`, `outcome text check in (working, repaired, unrepairable, data_missing)`, `reason_code text`, `closed_reason text check in (reported, check_failed)`, `failed_at timestamptz`, `failed_stage text`, `failed_service text`, `created_at`, `closed_at timestamptz`, `elapsed_s`, `active_s double precision`, `tokens jsonb`, `cost_usd numeric(12,4)`, `cpu_s double precision` |
| `public.run_stages` | `id uuid pk`, `run_id uuid not null references public.runs`, `stage text`, `started_at`, `ended_at timestamptz`, `duration_s double precision`, `outcome text`, `error_class text`, `reason_code text`, `details jsonb`, `log_store text check in (main, reports)`, `log_key text check (log_key like 'logs/' || run_id || '/%')`, `tokens jsonb`, `cost_usd numeric(12,4)`, `cpu_s double precision`, `worker_id text` |
| `public.worker_heartbeats` | `worker_id text pk`, `pool text check in (general, verifier, repairer)`, `host text`, `version text`, `started_at`, `last_seen_at timestamptz`, `current_job_id uuid`, `state text check in (running, stopped)`, `private_key_configured boolean not null default false` |
| `engine.target_schedules` | `target_id uuid`, `run_type text check in (link_pulse, code_pulse)`, `next_due_at`, `last_completed_at timestamptz`; pk (`target_id`, `run_type`) |
| `engine.target_digests` | `target_id uuid pk`, `last_enqueued_at timestamptz` |
| `engine.ecosystem_events` | `id uuid pk`, `kind text check in (pypi_yanked, python_eol)`, `package text`, `version text`, `python_version text`, `detected_at timestamptz`; unique (`kind`, `coalesce(package,'')`, `coalesce(version,'')`, `coalesce(python_version,'')`) |
| `engine.submission_intakes` | `id uuid pk`, `submission_id text`, `version text`, `journal_space_id uuid`, `editor_id uuid`, `title text`, `submitted_on date`, `payload_ref jsonb`, `target_id uuid`, `job_id uuid`, `received_at`, `payload_deleted_at timestamptz`; unique (`submission_id`, `version`) |
| `engine.cleanup_states` | `run_id uuid`, `participant text`, `pool text`, `state text check in (pending, done, failed)`, `attempts int not null default 0`, `last_error text`, `updated_at timestamptz`; pk (`run_id`, `participant`) |
| `engine.operator_alerts` | `id uuid pk`, `kind text not null`, `run_id uuid`, `detail jsonb`, `created_at timestamptz not null default now()`, `resolved_at timestamptz` |
| `engine.scheduler_config` | single row (`id int pk check = 1`), seeded with the defaults: `night_start time`, `night_end time`, `night_tz text`, `daily_limit int`, `daily_limit_tz text`, `exempt_accounts uuid[]`, `lease_s int`, `worker_stale_after_s int`, `updated_at` |
| `engine.role_pools`, `engine.pool_phases`, `engine.allowed_transitions` | seeded reference data: role -> pool (`necro_scheduler` general, `necro_verifier` verifier, `necro_repairer` repairer); pool -> (kind, phase), with the report and notification kinds in `verifier`; (run type, from, to) |

Indexes and triggers: unique (`kind`, `dedupe_key`) where `status in (queued, claimed, deferred)` and `dedupe_key is not null` (R3.3); unique (`kind`, `run_id`) where `kind in (claim_mapping, recipe_learning, render_pdf, check_failed_notice)` (exactly one per run); unique (`kind`) where `kind = 'notify' and status = 'queued'` (R23.5); index (`status`, `available_at`, `priority`); partial unique index on `runs.paper_id` where `closed_reason is null and paper_id is not null` (R6.1); check (`outcome is null or closed_reason is distinct from 'check_failed'`), so an open run may hold its outcome; trigger `runs_outcome_once` rejecting any change of a non-null `outcome` or `reason_code` (R7.3), except the close that makes an open run `check_failed`, which may drop them; triggers `jobs_confidential_fixed` and `runs_confidential_fixed` rejecting any change of `confidential` (R22.5).

View `public.worker_status` with `security_invoker = true` (heartbeats plus `stale`). RLS is enabled on the four `public` tables with no policies (web-panel adds read policies). No other spec's table is altered; `target_id`, `paper_id`, `journal_space_id` carry no foreign keys because web-panel's tables come later.

Grants (R24, X10):

| Role | Privileges |
| --- | --- |
| `necro_scheduler` | select, insert, update, delete on every table above |
| `necro_verifier` | select on `runs`, `run_stages` (`RunFacts`) |
| `necro_reporter` | select on `runs`, `run_stages`, `jobs` |
| `necro_code_pulse` | `SELECT (id, achieved_level)` and `UPDATE (achieved_level)` on `public.runs` (the `RunLevelWriter`) |
| `necro_repairer`, `necro_link_pulse`, `necro_resolver` | nothing on `jobs`, `runs`, `run_stages` (they use the queue functions; R19.5) |
| `anon` | `REVOKE ALL` on `jobs`, `runs`, `run_stages`, `worker_heartbeats`, `worker_status` |
| `authenticated` | `REVOKE ALL`, then `SELECT` on the same five objects (rows filtered by web-panel's policies) |

`supabase/migrations/20261204100100_scheduler-events_queue_functions.sql`: the seven `engine` functions of "Store and queue" and their grants.

`supabase/migrations/20261204100200_scheduler-events_enqueue.sql`: `public.enqueue_job` (`plpgsql`), `EXECUTE` to `authenticated` and `necro_scheduler`, revoked from `PUBLIC` and `anon`.

Object storage: `logs/<run_id>/...` in `main` (general and repairer pools) and in `reports` (verifier pool); `logs/jobs/<job_id>/...` in `main` or `reports` by the same rule; `intake/<intake_id>/code/...` in `main`; `intake/<intake_id>/manuscript/...` in `paper_texts`. In production `main` and `reports` are private Supabase Storage buckets reached through the S3-compatible endpoint (X8).

## Error handling

| Situation | Behaviour |
| --- | --- |
| Stage `failed` + `network_external` or `infrastructure`, expired lease, too many interruptions | retry with backoff within the job's single `check_retry_limit`; then `check_failed` (R8, R12) |
| Stage `failed` + `environment` or `code` | `repairing`, never retried (R12.2); `link_pulse` -> infrastructure (R12.3) |
| Handler raises | `failed` + `infrastructure` with the exception type in details (message masked) |
| Unknown outcome or reason code | `failed` + `infrastructure`, logged; the outcome write is refused (R7.10) |
| Invalid transition | `TransitionError`, run unchanged (R4.5); the job retries as infrastructure |
| Resolved paper already has an open run | re-queue with backoff, one retry counted (R6.5) |
| Cleanup participant fails | state `failed` recorded; job retried; then operator alert and re-sweep (R20.8) |
| Database unreachable in the worker loop | the loop sleeps with backoff and keeps the heartbeat thread trying; leases expire and other workers take over (R1.4) |
| Intake errors | 401 bad signature, 413 too large, 422 bad payload or editor outside the space, 503 `private_key_missing`, 500 never leaks details |

## Testing strategy

- Pure rules with Hypothesis: state machine over generated stage-event sequences (R4); outcome rule over generated signal sets, including "data missing is never rewritten" and repair-loop `data_missing` (R7); retry budget over mixed failure sequences (R8, R12); claimability and `earliest_run_at` with a `FakeClock` around the night window and day boundaries (R2, R17); levels and caller rules (R3.9, R18); `derive_confidential` is the OR of its inputs (R22.1); `dedupe_key` never merges two runs or the link and code checks of one target (R3.3).
- In-memory store and router: end-to-end runs with fake stage handlers for every stage and a fake registry; deferral, resume, interruption, `check_failed`, submission runs without a paper and the confidential flag on every run-derived job (R5, R6.5, R8, R13, R19, R20, R22, R23).
- `db`-marked (`NECRO_TEST_DATABASE_URL`, `core.migrate`): migrations and grants (repairer cannot select `jobs`, code-pulse can update only `achieved_level`, verifier and reporter read what X10 lists), `anon` has nothing and `authenticated` only select (R24), the dedupe indexes, the outcome and confidential triggers, `engine.claim_job` parity with `claimability.pick`, concurrent claims from several connections (property-based number of workers and jobs, R1.5), `engine.heartbeat` pool from role, `engine.private_key_ready` freshness, `enqueue_job` authorization with `request.jwt.claims`, intake end to end. Tests that need web-panel tables create minimal stand-ins (`targets`, `subunit_approvals`, `journal_spaces`, `journal_space_editors`) with web-panel's column names when they do not exist.
- Worker tests: two in-process workers on the in-memory store finish a shared queue; a stopped worker's job is resumed; a frozen one turns `stale` (R14). A single `all`-pool worker finishes a level-2 run with its `claim_mapping` job (R19.6).
- Compose tests (YAML parse): one service per pool plus `intake`; per-service environment allow-lists; model keys only in `worker-verifier` and `worker-repairer`; intake published on 127.0.0.1 and bound to 0.0.0.0 inside (Decision 4, 9).
- Static tests: no `openai`/`model` import; no scheduler module writes `achieved_level`; only `adapters/run_level_writer.py` mentions the column; only `cleanup.py` deletes `logs/` keys; `code_pulse` names in `registry.py` only under `TYPE_CHECKING`.
- Each test docstring names its requirement: `Covers scheduler-events R<n>.`

## Decisions

1. **Pools with their own database roles and credentials.** Choice: `general`, `verifier`, `repairer` worker processes with the holdings in the pool table; run jobs move between pools through `jobs.phase`. Alternatives: one worker process with every DSN (the repairer would share a process with the paper-text store and the verifier's role, defeating necro-rules 2 and 4); one process per stage (more containers, no gain). Reason: the isolation the steering requires is enforced by what each process holds, and claiming is limited by role in SQL. `reported` and the report jobs run in `verifier` because they need the model keys, the reporter DSN and the `reports` store, none of which `general` may hold. Production therefore needs at least one worker per pool.
2. **Central routing.** Choice: other pools only store their stage result (`engine.complete_phase`); a `general` worker applies the state machine in phase `route`. Alternatives: every pool writes run state (three roles with write access to `runs`, the state machine duplicated across processes). Reason: one writer of run state, simple grants; the cost is one extra short claim per stage.
3. **Wiring by discovery.** Choice: scheduler-events wires resolver and code-pulse itself (it imports them directly and writes their adapters); link-pulse, repair-loop, verifier and reports each ship `necromancer_worker.<sub>.wiring.wire(registry, env)` and `<sub>.adapters`, found by `load_wiring`. A run kind is claimed only when every stage it needs is registered. Alternatives: scheduler-events writes adapters for every spec (cross-plan edits during parallel runs, and this spec would need to know four other schemas). Reason: later specs plug in without touching this package; nothing runs half-wired.
4. **Intake as a small worker-side WSGI service.** Choice: `serve-intake` in the worker image (stdlib `wsgiref`, no new dependency), compose service `intake` that binds `0.0.0.0:8085` inside its container and is published as `127.0.0.1:8085:8085`, behind the operator's reverse proxy; Crew's HTTP bridge forwards with the same signature. Binding 127.0.0.1 inside the container would make the published port unreachable. Alternatives: a Next.js route in `apps/web` (Vercel), which would need the worker's blob credentials, the paper-text store and the private-key check in the panel. Reason: confidential files never pass through the panel host.
5. **Private-key readiness decided once, in SQL.** Neither the panel nor the intake process may hold an OpenAI key, so `engine.private_key_ready` decides from heartbeats: both the `verifier` and the `repairer` pool need a fresh (`worker_stale_after`) running heartbeat that reports `private_key_configured = true` (a boolean only, never the key). `enqueue_job` calls it, and intake calls it before storing anything. A stale or missing heartbeat refuses confidential work with `private_key_missing`.
6. **Run-derived jobs through one function.** Choice: `engine.enqueue_follow_up` with a per-role kind allow-list, copying `confidential` and the run's identifiers from `public.runs`. Alternatives: each caller passes the flag (a forgotten flag would send confidential work through the public key, rule 7). Reason: the flag has one source, and the verifier pool can enqueue `notify` without any grant on `jobs`.
7. **Lazy handler factories.** Choice: `wire` registers factories; a process builds a handler only when its own pool needs it. Alternatives: build every handler at start (a `general` process would need the reporter DSN and model keys just to start). Reason: credentials stay in their pool, and wiring order does not matter.
8. **Logs in the pool's own store.** Choice: verifier-pool logs (which may contain claim values) go to `reports`; other logs to `main`. Alternatives: mask claim values in `main` logs (a masking miss would expose them to the repairer, which holds `main`). Reason: the repairer's process cannot read a store it has no credentials for.
9. **One compose service per pool with an environment allow-list.** Choice: services `worker` (general), `worker-verifier`, `worker-repairer` and `intake`, each listing its variables as `NAME: ${NAME:-}` with no `env_file`. Alternatives: a shared `env_file: .env` (every service would receive every key). Reason: the pool table becomes testable in the compose file; only `worker-verifier` and `worker-repairer` get `OPENAI_API_KEY_*`.

Interface assumptions on other specs (their designs must match or say so):

- web-panel (names owned there, X9): `public.targets(id, owner_id, type in ('paper','person','institution','sub_unit'), identifier, ror_id, subunit_selection, link_frequency text, code_frequency text, journal_space_id, active)` with unique (`owner_id`, `type`, `identifier`); `public.subunit_approvals(target_id, decision, decided_by, decided_at)`; `public.journal_spaces(id, ...)`; `public.journal_space_editors(space_id, user_id)`. Grants: `necro_scheduler` select and insert on `targets`, select on `journal_spaces`, `journal_space_editors`, `subunit_approvals`; `necro_resolver` select on `targets` and `subunit_approvals`. Panel-created targets keep `journal_space_id` null (its insert policy), so a non-null value marks a submission target. web-panel uses this spec's names for `enqueue_job` and its arguments and results, `jobs`, `runs`, `run_stages` (`outcome`, `cost_usd`, `log_store`, `log_key`) and `worker_heartbeats` (`state`, plus `worker_status.stale`).
- resolver: grants `necro_scheduler` select on `papers (id, confidential)` and `target_papers`; `run_resolving` for a run without a paper (a submission) returns the paper in `details["paper_id"]`; `resolve_submission` records uploaded code files as one artifact `kind = 'code'`, `source = 'code'`, `url = 'necro-intake://<intake_id>/code/'` from the payload's `code_files_ref`.
- code-pulse: writes `engine.code_runs.notebooks` in the same transaction as the cells; grants `necro_scheduler` select on `engine.code_runs` and `engine.environments`; its confidential deletion covers only `runs/<run_id>/snapshot.tar` and `runs/<run_id>/exec/`.
- repair-loop: `repairing` returns `repaired` / `unrepairable` / `data_missing` with a reason from R7.9, `deferred` with `details["not_before"]`, or `failed` + class; its wiring registers `repairing`, `recipe_learning` and participant `repair` in `repairer`, and reads `recipe_learning`'s payload (R20.2).
- verifier: `verifying` returns `completed` with `details["fix_rejected"]: bool`; `claim_mapping` returns `completed` with reason `critical_cells` or `no_mapped_claims`; its wiring registers both, the `CriticalCellSource` and participant `verifier`, all in `verifier`.
- reports: its wiring registers `reported`, `render_pdf`, `notify`, `notify_digest`, `check_failed_notice` and participant `reports` in `verifier`, the `ReportStatusSource`, and `finding_sink` whose sink satisfies `CardSink`; its `reported` handler enqueues `notify` through `registry.follow_ups()`; it writes `check_failures` and the editor's "check failed" row; it grants `necro_scheduler` select on `reports (id, run_id, pdf_state)`.
- link-pulse: its wiring registers `link_check` and participant `link_pulse` in `general` and the `link_checker` factory, and builds the necromancer-mcp facade through `mcp_sources.client_from_env`.
- every stage: optional `details["cost"]` as described under "Executor".

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | `queue.py`, `pg_store.py`, `engine.claim_job`, `worker.py` | `test_scheduler_store.py`, `test_scheduler_pg_claim.py` (db, Hypothesis) |
| R2 | `claimability.py`, `engine.claim_job` | `test_scheduler_claimability.py` (Hypothesis), `test_scheduler_pg_claim.py` |
| R3 | `enqueue.py`, `levels.py`, `public.enqueue_job`, `target_check.py`, `schedules.first_due` | `test_scheduler_levels.py`, `test_scheduler_enqueue.py`, `test_scheduler_migration_enqueue.py` (db) |
| R4 | `statemachine.py`, `router.py`, `executor.py` | `test_scheduler_statemachine.py` (Hypothesis), `test_scheduler_router.py` |
| R5 | `router.py`, `store.py` | `test_scheduler_resume.py`, `test_scheduler_check_failed.py` |
| R6 | `runs` index and check, `claimability.py`, `store.set_run_paper` | `test_scheduler_pg_claim.py` (Hypothesis), `test_scheduler_claimability.py`, `test_scheduler_check_failed.py` |
| R7 | `outcome.py`, `interpret.py`, `runs_outcome_once` | `test_scheduler_outcome.py` (Hypothesis), `test_scheduler_migration_queue.py` |
| R8 | `retry.py`, `router.py` | `test_scheduler_retry.py` (Hypothesis), `test_scheduler_check_failed.py`, `test_scheduler_follow_up.py` |
| R9 | `schedules.py` | `test_scheduler_schedules.py` |
| R10 | `schedules.catch_up` | `test_scheduler_catch_up.py` |
| R11 | `ecosystem.py`, `clients/pypi.py`, `clients/eol.py` | `test_scheduler_ecosystem.py`, `test_scheduler_clients.py` |
| R12 | `statemachine.py`, `retry.py` | `test_scheduler_statemachine.py`, `test_scheduler_retry.py` |
| R13 | `store.defer`, `router.py`, `claimability.py` | `test_scheduler_defer.py` |
| R14 | `worker.py`, `registry.py`, `engine.heartbeat` | `test_scheduler_worker.py`, `test_scheduler_migration_functions.py` |
| R15 | `costs.py`, `router.py` | `test_scheduler_costs.py` |
| R16 | `intake/*`, `engine.private_key_ready`, `adapters/code_source.py` | `test_scheduler_intake_signature.py` (Hypothesis), `test_scheduler_intake.py`, `test_scheduler_intake_http.py`, `test_scheduler_code_source.py` |
| R17 | `claimability.py`, `engine.claim_job`, `public.enqueue_job` | `test_scheduler_claimability.py`, `test_scheduler_migration_enqueue.py` |
| R18 | `levels.py`, `public.enqueue_job` | `test_scheduler_levels.py` |
| R19 | `router.py`, `registry.py` (`NoCriticalCells` default) | `test_scheduler_follow_up.py`, `test_scheduler_end_to_end.py` |
| R20 | `router.py`, `cleanup.py` | `test_scheduler_follow_up.py`, `test_scheduler_cleanup.py` |
| R21 | `cleanup.py`, `logs.py` | `test_scheduler_cleanup.py`, `test_scheduler_logs.py` |
| R22 | `levels.derive_confidential`, `public.enqueue_job`, `engine.enqueue_follow_up`, `schedules.py`, `target_check.py`, `ecosystem.py`, confidential triggers | `test_scheduler_levels.py` (Hypothesis), `test_scheduler_follow_up.py`, `test_scheduler_schedules.py`, `test_scheduler_migration_queue.py` |
| R23 | `router.py`, `schedules.digest_tick`, `queue.PgFollowUpEnqueuer`, `engine.pool_phases` | `test_scheduler_follow_up.py`, `test_scheduler_schedules.py`, `test_scheduler_migration_functions.py` |
| R24 | migration grants, `worker_status` | `test_scheduler_migration_queue.py`, `test_scheduler_migration_functions.py` |
| W2 wiring | `registry.py`, `wiring/*`, `adapters/*` | `test_scheduler_registry.py`, `test_scheduler_wiring_resolver.py`, `test_scheduler_wiring_code_pulse.py`, `test_scheduler_adapters.py` |
