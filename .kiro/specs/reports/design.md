# Design Document: reports

## Overview

The reporter turns a finished run into an immutable report: a report JSON validated against a versioned JSON Schema, its diff against the previous report, finding cards, a PDF, badge data, a resurrection spec and, when something changed, a `notifications` outbox row that reports' delivery jobs send to Slack (incoming webhook), Discord (webhook) or Telegram (Bot API `sendMessage`). It also owns the public labels, the `paper_status` view the panel reads, the `findings` table with its card schema and production `FindingSink`, the `check_failures` record and secret masking of every report output, using code-pulse's shared pattern list.

Facts come in through Protocols with fakes (scheduler-events' runs, stages and jobs, link-pulse's link checks, repair-loop's fixes, code-pulse's environments and executions, resolver's papers and artifacts, verifier's `claim_results`, web-panel's channel destinations); the builder is a pure function from those facts to the report JSON. Model text (summary prose and the "why" of findings) goes through repair-loop's facade `necromancer_worker.model.complete_text` and is discarded whenever it adds a fact. Stages and job handlers are plain functions (DC8); reports' own `wiring.py` registers them with scheduler-events' `Registry`, and `adapters.py` holds the Postgres implementations of every port (X1).

## Architecture

Package `necromancer_worker.reports` in `services/worker/src/`:

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | Enums and frozen dataclasses of report inputs and outputs | all |
| `config.py` | `ReportsSettings` from `core.settings` | R3, R14, R15, R16 |
| `labels.py` | Public labels, level labels, reason-code text, banned phrases, aggregate templates | R2.2, R13 |
| `ports.py` | Protocols: `RunFacts`, `LinkFacts`, `FixFacts`, `CodeFacts`, `PaperFacts`, `ClaimResultsSource`, `TextModelPort`, `FollowUpEnqueuer`, `ReportStore`, `OutboxStore`, `ChannelDestinations` | all |
| `testing.py` | In-memory fakes of every port | tests |
| `schema/report.schema.json` | Report JSON Schema (draft 2020-12), version `1` | R1.2, R9.4 |
| `schema.py` | Load and validate the schema, plus semantic checks | R1.2, R9.4 |
| `findings.py` | `CARD_SCHEMA`, validation, priority, ordering, evidence and snippet extraction | R3, R4, R5 |
| `masking.py` | Masking of every text field with code-pulse's list and engine secret values | R12 |
| `sections.py` | Summary, Findings, Environment, Links, Result comparison builders | R2, R6, R7, R8, R9 |
| `text.py` | Small-model prose with the fact guard and template fallback | R11 |
| `diff.py` | Report diff | R10 |
| `builder.py` | `build_report` (pure): sections, diff, masking, badge data, resurrection spec input | R1, R17, R19 |
| `badge.py` | Badge data | R19 |
| `resurrection.py` | Resurrection spec documents | R18 |
| `pdf.py` | PDF rendering with reportlab | R14 |
| `messages.py` | Notification text, digest grouping, channel formatting | R15, R16.2 |
| `outbox.py` | Outbox lifecycle on `OutboxStore` | R15.1, R15.7, R16.1, R16.3-R16.6 |
| `delivery.py` | Slack, Discord and Telegram senders and `deliver(notification_id)` used by the three delivery job kinds | R16.5, R16.7-R16.9 |
| `stage.py` | `run_reported`, `run_render_pdf`, `run_notify`, `run_notify_digest`, `run_check_failed_notice`, `delete_confidential` | R1, R14, R15, R16, R17, R19 |
| `pg_store.py` | Postgres `ReportStore` and `OutboxStore` over reports' own tables (role `necro_reporter`) | R1, R16, R20 |
| `finding_sink.py` | `PgFindingSink`: the production `FindingSink` for every stage (X2) | R3.1, R3.2, R12 |
| `adapters.py` | Postgres implementations of the ports over other specs' tables (X1) | R1, R7, R8, R15.8, R16.7 |
| `wiring.py` | `wire(registry, env)`: stage, job kinds, `ReportStatusSource`, cleanup participant, `finding_sink` | X1, X4 |
| `__main__.py` | CLI running one handler for one job (`core.stage.run_cli`) | DC8 |

```mermaid
flowchart LR
  facts[adapters: runs, links, fixes, env, paper, claim_results] --> builder[builder.build_report]
  builder --> sections & diff & badge & resurrection
  builder --> mask[masking] --> schema[schema.validate] --> store[(reports, badges, resurrection_specs)]
  stages[link_check, repairing, verifying, reported] --> sink[PgFindingSink] --> findings[(findings)]
  store --> pdf[pdf.render] --> blob[(reports store)]
  store --> msg[messages] --> outbox[(engine.notifications)] --> delivery[notify / notify_digest / check_failed_notice jobs] --> slack & discord & telegram
  text[text.py via model.complete_text] --> builder
```

Imports allowed: `necromancer_worker.core.*`, modules inside `reports`, and `necromancer_worker.code_pulse.secrets_mask` (the shared pattern list, D16). `wiring.py` may also import `necromancer_worker.model` (the text facade) and `necromancer_worker.scheduler.types` / `registry` (the `Registry` API, `Pool`, `JobKind`, `CleanupTarget`, `CleanupResult`). No module imports `openai`. `wiring.py` imports `adapters.py` and the model facade inside `wire()` and only when the process runs pool `verifier` or `all`, so a repairer or general process that loads reports' wiring for the finding sink never imports the module that reads `claim_results` (rule 4 stays physical).

### Pools, roles and stores (X4)

| Pool | What reports runs there | Credentials it uses |
| --- | --- | --- |
| `verifier` | stage `reported`; job kinds `render_pdf`, `notify`, `notify_digest`, `check_failed_notice`; cleanup participant `reports` | `NECRO_DB_URL_REPORTER`; blob store `reports`; `OPENAI_API_KEY_*` through the model facade; `TELEGRAM_BOT_TOKEN` |
| `general` | `PgFindingSink` for `link_check` cards; the `ReportStatusSource` read by the cleanup sweep | `NECRO_DB_URL_LINK_PULSE`; `NECRO_DB_URL_SCHEDULER` (select on `reports (id, run_id, pdf_state)`) |
| `repairer` | `PgFindingSink` for `repairing` cards | `NECRO_DB_URL_REPAIRER` (insert on `findings` only) |

The general pool holds no reporter DSN, no `reports` store and no model key. The `reports` store lives only in the verifier pool, so the repairer process has neither the store nor its credentials (R18.3). Stage logs of every reports handler are written by scheduler-events' executor to `logs/<run_id>/<stage>.log` in store `reports`, since they run in pool `verifier` (X8); reports never deletes them.

## Components and interfaces

### Types (`types.py`, selected)

```python
class OverallStatus(StrEnum):
    WORKING = "working"; REPAIRABLE = "repairable"; UNREPAIRABLE = "unrepairable"
    DATA_MISSING = "data_missing"
class RunOutcome(StrEnum):
    WORKING = "working"; REPAIRED = "repaired"; UNREPAIRABLE = "unrepairable"
    DATA_MISSING = "data_missing"
class FixStatus(StrEnum):
    WORKS = "works_in_sandbox"; FAILED = "failed_in_sandbox"
    REJECTED_SCIENTIFIC = "rejected_scientific_cell"; REJECTED_CONSTANT = "rejected_target_constant"
class CardStage(StrEnum):
    LINK_CHECK = "link_check"; REPAIRING = "repairing"; VERIFYING = "verifying"; REPORTED = "reported"
class Priority(StrEnum): HIGH = "high"; MEDIUM = "medium"; LOW = "low"
class Channel(StrEnum): SLACK = "slack"; TELEGRAM = "telegram"; DISCORD = "discord"
class OutboxStatus(StrEnum):
    PENDING = "pending"; DELIVERING = "delivering"; DELIVERED = "delivered"; FAILED = "failed"
class NoticeKind(StrEnum): CHANGE = "change"; CHECK_FAILED = "check_failed"
class PdfState(StrEnum): PENDING = "pending"; DONE = "done"; FAILED = "failed"

@dataclass(frozen=True, slots=True)
class ReportInputs:              # everything build_report needs, gathered by stage.py from ports
    run: RunView                 # id, paper_id, job_id, type, outcome, reason_code,
                                 # requested/achieved level, confidential, started/ended, revision,
                                 # current_version
    paper: PaperView             # identifiers, title, publication_date, publication_date_source
    links: Sequence[LinkView]    # url, kind, state, recovery address and source, outage service/time
    findings: Sequence[FindingCard]
    environment: EnvironmentView | None   # python, packages, install path
    claims: Sequence[ClaimResultView]     # verifier's claim_results rows
    level0_missing: Sequence[str]
    code_link_not_found: bool
    previous: StoredReport | None
    texts: Mapping[str, str]     # deterministic or guarded model text, by field path
```

### Labels (`labels.py`)

```python
PUBLIC_LABELS: Mapping[str, str] = {
    "working": "Reproducible", "repaired": "Reproducible with a tested fix",
    "data_missing": "Code or data unavailable", "unrepairable": "Not automatically repairable",
    "not_checked": "Not checked yet",
}
LEVEL_LABELS: Mapping[int, str] = {0: "Ready to run", 1: "Code runs",
                                   2: "Replicated on critical cells", 3: "Fully replicated"}
AGGREGATE_TEMPLATES = ("{n} of {m} notebooks do not run", "most of the code does not run")
def public_label(outcome: RunOutcome | None) -> str
def level_label(level: int, missing: Sequence[str]) -> str     # "missing: a, b" at level 0
def banned_phrases(settings: ReportsSettings) -> tuple[str, ...]
def contains_banned(text: str, phrases: Sequence[str]) -> bool  # case-insensitive, word-bounded
```

The labels are the only source of paper-state wording in the worker; web-panel reads them from `paper_status` and the report JSON, never hardcodes its own (R13.1, D13 replaced by O2). "dead" appears only in the link-state vocabulary (R13.2). The migration of `paper_status` repeats the five label strings in SQL; a `db` test compares them with `PUBLIC_LABELS`.

### Ports (`ports.py`)

```python
class RunFacts(Protocol):             # scheduler-events: runs, run_stages, jobs
    def run(self, run_id: str) -> RunView: ...
    def stage_logs(self, run_id: str) -> Mapping[str, LogLocation | None]: ...  # log_store, log_key
    def failed_run(self, run_id: str) -> FailedRunView: ...  # closed_reason, failed_at, failed_stage,
                                                             # failed_service, confidential,
                                                             # journal_space_id, paper_id,
                                                             # submission_ref
class LinkFacts(Protocol):            # link-pulse: link_checks of the run
    def links(self, run_id: str) -> Sequence[LinkView]: ...
class FixFacts(Protocol):             # repair-loop: repair_attempts with sandbox result
    def fixes(self, run_id: str) -> Sequence[FixView]: ...       # only rows with a sandbox result
class CodeFacts(Protocol):            # code-pulse: code_runs, environments, executions (granted)
    def code_run(self, run_id: str) -> CodeRunView | None: ...
    def environment(self, run_id: str) -> EnvironmentView | None: ...
class PaperFacts(Protocol):           # resolver: papers, artifacts, target_papers, authorships
    def paper(self, paper_id: str) -> PaperView: ...
    def targets_of(self, paper_id: str) -> Sequence[str]: ...
    def papers_of(self, target_id: str) -> Sequence[str]: ...
class ClaimResultsSource(Protocol):   # verifier: verifier_private.claim_results (select granted)
    def results(self, run_id: str) -> Sequence[ClaimResultView]: ...
class TextModelPort(Protocol):        # necromancer_worker.model.facade.ModelFacade.complete_text (X3)
    def __call__(self, ctx: StageContext, purpose: TextPurpose, prompt: TextPrompt
                 ) -> TextReplyLike | TextRefusal: ...  # TextReplyLike (.text) | TextRefusal (.reason)
class FollowUpEnqueuer(Protocol):     # scheduler-events: registry.follow_ups()
    def notify(self, run_id: str | None) -> None: ...
class ChannelDestinations(Protocol):  # web-panel: targets, journal_spaces, channel_destinations
    def of_target(self, target_id: str) -> DestinationRef | None: ...  # channel, destination_id
    def of_space(self, space_id: str) -> DestinationRef | None: ...
    def resolve(self, destination_id: str) -> Destination | None: ...  # webhook URL or chat id;
                                                                       # send time only
class ReportStore(Protocol): ...      # reports, badges, resurrection_specs, findings (read, delete),
                                      # check_failures
class OutboxStore(Protocol):
    def insert(self, row: OutboxRow) -> str | None: ...           # row id; None when the key exists
    def claim(self, row_id: str, job_id: str, now: datetime, lease: timedelta
              ) -> OutboxRow | None: ...
    def mark_delivered(self, row_id: str, at: datetime) -> None: ...
    def mark_retry(self, row_id: str, attempts: int, next_at: datetime, error: str) -> None: ...
    def mark_failed(self, row_id: str, error: str) -> None: ...
    def unsent_changes(self, target_id: str, now: datetime, window: timedelta
                       ) -> Sequence[ChangeSet]: ...
```

`TextModelPort` matches repair-loop's facade `ModelFacade.complete_text(ctx, purpose: Purpose, prompt: Prompt) -> TextReply | ModelRefused`, which takes `job_id` and `confidential` only from the `StageContext` (X3), so reports never passes either flag by hand. Reports calls it with `Purpose.REPORT_TEXT` and a `Prompt(system=..., user=...)` on the small-model `"extract"` tier (`OPENAI_MODEL_EXTRACT`), reading `TextReply.text`. On `ModelRefused`, its `reason` (`quota_deferred`, `key_unavailable`, `provider_error`) is logged and the deterministic template text is used instead (R11.4).

### Schema and validation (`schema.py`)

`report.schema.json` defines `schema_version`, `run`, `paper`, `summary`, `findings`, `environment`, `links`, `result_comparison`, `diff`, `resurrection_spec_id`, `badge`. `validate(report) -> list[str]` runs `jsonschema.Draft202012Validator` and then semantic checks that JSON Schema cannot express cleanly: overall status `data_missing` with any claim verdict `replicated` or `partial`, or any of the forbidden labels anywhere in the document, is an error (R9.3, R9.4); a card with fix status other than `works_in_sandbox` carrying "tried in sandbox, works" is an error (R4.2).

### Findings (`findings.py`, `finding_sink.py`)

```python
CARD_SCHEMA: Mapping[str, JsonValue]     # JSON Schema of a card: what_broke, why,
                                         # evidence{excerpt, log_location}, before, after,
                                         # fix_status, class, priority, stage, run_id,
                                         # optional cell_id, notebook_path, url, claim_id, file, line
def validate_card(card: Mapping[str, JsonValue]) -> list[str]
def evidence_excerpt(error_output: str, log_location: str, max_lines: int) -> Evidence
def snippets(diff: str, context: int) -> tuple[str, str]
def priority(card: Mapping[str, JsonValue]) -> Priority
def order(cards: Sequence[FindingCard]) -> list[FindingCard]   # high, medium, low; stable
def status_text(card: FindingCard) -> str   # "tried in sandbox, works" only for works_in_sandbox

class PgFindingSink:                         # registry.finding_sink (X2)
    def __init__(self, dsns: Mapping[CardStage, str]) -> None: ...
    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None: ...
```

- Priority (R3.6): `high` when the card blocks the run, concerns a lost data or code item, or is `scientific`; `medium` when resolved by a `works_in_sandbox` fix; `low` otherwise.
- `scientific` cards get "needs the author's attention" and no after snippet (R5.1, R5.2).
- Every stage writes cards through `registry.get_finding_sink(role)` in the `CARD_SCHEMA` shape (X2): link-pulse (`link_check`), repair-loop (`repairing`), the verifier (`verifying`) and the reporter itself (`reported`, cards for build or run errors that no repair touched, from `run_stages` and code-pulse's executions). code-pulse writes no cards. The other specs' own `FindingSink` Protocols adapt to `add_finding(run_id, card)`.
- `PgFindingSink.add_finding` fills a missing `priority` with `priority(card)`, computes `finding_key`, masks every text field with `masking.mask_text`, runs `validate_card` and inserts with the DSN of the card's `stage`: `link_check` -> `NECRO_DB_URL_LINK_PULSE`, `repairing` -> `NECRO_DB_URL_REPAIRER`, `verifying` -> `NECRO_DB_URL_VERIFIER`, `reported` -> `NECRO_DB_URL_REPORTER`. `wire()` registers `registry.finding_sink(factory)`, where `factory(role: DbRole)` returns a `PgFindingSink` carrying at most that role's stage DSN from `env`; a card for a stage whose DSN the process does not hold raises `ConfigurationError` and writes nothing.
- The table enforces the schema itself, so a writer that skips `validate_card` is still refused (R3.2): see the `findings` checks under Data model. A `db` property test (Hypothesis) generates cards and requires `validate_card` and the table to accept and reject the same ones.
- The verifier's cheat-check cards name the file, line and claim id, never the matched value (A2); the sink adds no value of its own. Because those cards point at the matching line, no stage role other than `necro_reporter` can read `findings` (see Grants).
- The method name and signature `add_finding(run_id: str, card: Mapping[str, JsonValue]) -> None` are fixed: the verifier's `RegistryFindingSink` calls `registry.get_finding_sink(DbRole.VERIFIER).add_finding(run_id, card)` at call time.

### Masking (`masking.py`)

```python
def mask_text(text: str) -> str        # code_pulse.secrets_mask.mask, then core.logging.mask
def mask_document(doc: JsonValue) -> tuple[JsonValue, list[str]]   # masked doc, dropped field paths
```

`mask_document` walks every string of the report JSON, resurrection spec documents and notification bodies. A string whose masking raises is replaced by `""` and its path recorded in the stage log (R12.3). `core.logging.mask` covers the registered engine secret values (R12.2); the pattern list is code-pulse's single list (R12.1, D16), whose output format `***<type>` reports uses as is.

### Sections and builder (`sections.py`, `builder.py`)

```python
def summary(inputs: ReportInputs) -> JsonValue
def environment_section(env: EnvironmentView | None, achieved: int | None) -> JsonValue
def links_section(links: Sequence[LinkView], code_link_not_found: bool) -> JsonValue
def result_comparison(claims: Sequence[ClaimResultView], status: OverallStatus) -> JsonValue
def build_report(inputs: ReportInputs, settings: ReportsSettings) -> BuiltReport
    # BuiltReport: report JSON, finding cards (masked), badge data | None,
    #              resurrection documents, change set for notifications
```

- Summary (R2): outcome -> overall status, reason code (scheduler-events' list), requested and achieved level with label, "changes since the previous report" from `diff.py`, the `repairable` sentence, the "Current version" block (never changing the status), publication date and `publication_date_source`, revision and its reason. A `link_pulse` run repeats the latest code-pulse report's status and date (R1.5).
- Environment (R6): `name==version` lines in one block and the install path; "no verified environment" below level 1.
- Links (R7): four states, recovered with new address and source, `dead` and `could_not_check` in separate groups, outage service and time, "code link not found".
- Result comparison (R8): rows from `claim_results` with verdict, values, tolerance and partial factor, "low confidence" for figures, "LLM assessment, low confidence" plus the human-final-call note for qualitative claims, "could not be checked" with the budget text for `budget_exceeded`.
- Data missing (R9): one card per lost item with each archive searched; when the status is `data_missing`, claim verdicts other than `data_missing`/`not_checked` cannot appear (the verifier guarantees it; the builder asserts it and the schema check refuses it).
- `build_report` is pure (no I/O) so the property tests run it on generated inputs.

### Model text (`text.py`)

```python
def guarded_text(field: str, facts: Mapping[str, JsonValue], template: str, model: TextModelPort,
                 ctx: StageContext, *, banned: Sequence[str]) -> str
```

The model gets the structured facts of one field as one prompt and returns prose. The guard extracts numbers, statuses, verdicts, level labels, `name==version` strings and URLs from the reply; any token not present in the facts, any banned phrase, a refusal or an error returns the template text (R11.2-R11.4). Structured fields are never derived from text (R11.5). The facade stores metadata and token counts only; repair-loop's column grant on `model_calls` gives the reporter no `prompt_text` or `response_text` column (R11.6, D33, X10).

### Diff (`diff.py`)

```python
@dataclass(frozen=True, slots=True)
class ReportDiff:
    first_report: bool
    status: tuple[str, str] | None
    level: tuple[int | None, int | None] | None
    findings_added: frozenset[str]; findings_resolved: frozenset[str]   # finding keys
    links_changed: Mapping[str, tuple[str | None, str | None]]          # url -> (old, new)
    claims_changed: Mapping[str, tuple[str | None, str | None]]         # claim key -> verdicts
    packages_changed: Mapping[str, tuple[str | None, str | None]]
def diff(previous: JsonValue | None, current: JsonValue) -> ReportDiff
def is_empty(d: ReportDiff) -> bool
```

Every list is compared as a keyed map (finding key = `stable_key(stage, what_broke, cell_id or url)`, link by normalized URL, claim by `claim` + `table_figure`, package by name), so order is irrelevant and `diff(b, a)` mirrors `diff(a, b)` (R10.3-R10.5).

### Badge and resurrection spec (`badge.py`, `resurrection.py`)

```python
def badge_data(run: RunView, report_id: str, label: str, level_label: str) -> BadgeData | None
def resurrection_documents(inputs: ReportInputs) -> ResurrectionDocs   # requirements, design, tasks
```

- Badge (R19): `"Necromancer: " + label`, the date of the run that produced the label, issuer "Notebook Necromancer, Ilynt Labs", criteria path `/badge/criteria`; `None` for confidential runs (R17.2) and for `link_pulse` runs. A `check_failed` run never reaches `run_reported`, so badge data stays as it was (R19.5).
- "Not checked yet" (R19.3): `badges.report_id` stays `not null`, so a paper without a reported non-confidential code-pulse or full-replication run has no badge row. web-panel's `public_board` returns the label "Not checked yet" with no date when a public paper has no badge row, and its badge route renders "Necromancer: Not checked yet" from that (web-panel R14.5); a 404 stays only for papers that are not public.
- Resurrection spec (R18): Markdown documents rendered from the report inputs: requirements = claims with verdicts, design = Python version, install path, environment and fix plan, tasks = one entry per fix with status, or "no repairs". Stored once in the `reports` store under `resurrection/<run_id>/{requirements,design,tasks}.md`, recorded in `resurrection_specs`; no update grant exists.

### PDF (`pdf.py`)

```python
def render_pdf(report: JsonValue) -> bytes
```

reportlab Platypus: title block (paper identifiers, report date, public label with reason code, achieved level label), then the five sections as tables and paragraphs, monospace for numbers and code. A confidential report's title block shows the overall status and reason code instead of a public label. The bytes go to the `reports` store under `reports/<run_id>/report.pdf` (non-public; the panel serves it through a server-checked, time-limited link) with `pdf_key` and `pdf_state = done` (R14.2, R14.5). Failures increment `pdf_attempts`; at `REPORT_PDF_MAX_ATTEMPTS` the state becomes `failed` (terminal) (R14.3, R14.4).

### Messages and outbox (`messages.py`, `outbox.py`)

```python
def change_counts(diffs: Sequence[ReportDiff]) -> ChangeCounts   # links died, recovered, notebooks
                                                                 # broke, fixes ready, data missing,
                                                                 # verdict changes
def message_text(counts: ChangeCounts, period: str, panel_url: str, max_chars: int) -> str | None
def format_for(channel: Channel, text: str, panel_url: str) -> str   # Slack <url|label>; others bare
def digest_row(target_id: str, now: datetime, deps: ReportsDeps) -> OutboxRow | None
def immediate_row(report: StoredReport, deps: ReportsDeps) -> OutboxRow | None   # confidential
def check_failed_row(failed: FailedRunView, deps: ReportsDeps) -> OutboxRow | None
```

- Text (R15.2): only non-zero counts, joined into one sentence ("Since last week, 2 links died and 1 notebook broke; a fix is ready."), then the panel link; `None` when every count is zero (R15.3); truncated at a word boundary to `NOTIFY_MAX_CHARS` (R15.4). Built only from diffs (R15.5).
- Digest (R15.1): `unsent_changes(target_id, now, window)` returns the change sets of non-confidential reports of the target's papers created after the `covers_until` of the target's newest `change` row (or within the last window when the target has none). `digest_row` builds at most one row from them, with `report_ids` and `covers_until = now`; a target whose newest `change` row is younger than `NOTIFY_DIGEST_WINDOW` gets none.
- Confidential (R15.7, R17.3): `immediate_row` addresses the journal space's channel (`ChannelDestinations.of_space`); the body is counts and a link only.
- Idempotency (R16.1, R16.6): `idempotency_key = stable_key(kind, target_or_space, channel, sorted report ids or run id)`; `insert` returns `None` when the key exists, so a repeated job creates no second row.
- Claim (R16.3): `UPDATE engine.notifications SET status = 'delivering', claimed_by_job = $job, claim_expires_at = $now + $lease WHERE id = $row AND (status = 'pending' OR (status = 'delivering' AND claim_expires_at < $now)) AND next_attempt_at <= $now RETURNING *`. Only one job gets the row; a job that died mid-send releases it when the lease (`NOTIFY_CLAIM_LEASE_S`, default 300) expires.

### Delivery (`delivery.py`)

```python
def send(row: OutboxRow, dest: Destination, deps: DeliveryDeps) -> SendResult
def deliver(notification_id: str, ctx: StageContext, deps: ReportsDeps) -> StageResult
```

- Senders (R16.7): Slack `POST <webhook>` JSON `{"text": body}`; Discord `POST <webhook>` JSON `{"content": body}`; Telegram `POST https://api.telegram.org/bot<token>/sendMessage` JSON `{"chat_id": id, "text": body, "disable_web_page_preview": true}`; all through `core.http` (timeout, backoff on network errors inside one attempt, `Unavailable`).
- Secrets (R16.8, R16.9): the destination is resolved from `channel_destinations` at send time; before the request `send` calls `core.logging.register_secret_values` with the webhook URL and, for Telegram, the token and the full request URL, so `core.http`'s retry and error logs mask them. Stored errors are built from status codes and `Unavailable.kind` only, never from URLs. An empty token marks Telegram rows `failed` / `telegram_token_missing` with no request; a missing destination marks the row `failed` / `destination_missing`.
- `deliver` claims the row, sends once, and then: 2xx (Telegram: `ok: true`) -> `delivered` (R16.4) and `StageResult("completed")`; `Unavailable`, 429 or 5xx -> `mark_retry` with `next_at = now + min(cap, base * 2**attempts)` and `StageResult("deferred", details={"not_before": next_at})`, so scheduler-events re-queues the same job (R16.5); at `NOTIFY_MAX_ATTEMPTS`, or for any other 4xx, `failed` and `completed`. A row already `delivered` or claimed by another job returns `completed` without a request (R16.6).

### Stages and job handlers (`stage.py`)

```python
def run_reported(ctx: StageContext, deps: ReportsDeps) -> StageResult
def run_render_pdf(ctx: StageContext, deps: ReportsDeps) -> StageResult           # payload run_id
def run_notify(ctx: StageContext, deps: ReportsDeps) -> StageResult               # notification_id
def run_notify_digest(ctx: StageContext, deps: ReportsDeps) -> StageResult        # target_id
def run_check_failed_notice(ctx: StageContext, deps: ReportsDeps) -> StageResult  # run_id
def delete_confidential(target: CleanupTarget, deps: ReportsDeps) -> CleanupResult
```

- `run_reported`: gather `ReportInputs` from the ports, guarded texts, `build_report`, mask, validate, store the report (with the findings snapshot in the JSON), badge, resurrection spec; then render the PDF once inline. A second call for the same run finds the stored report and returns `completed` without a second row (R1.3). Scheduler-events' router enqueues `render_pdf` itself when `report_status.pdf_terminal(run_id)` is false, so `run_reported` does not return a `follow_up_jobs` key. For a confidential report, after storing `immediate_row` in the outbox, `run_reported` calls `registry.follow_ups().notify(run_id)` (injected as `deps.follow_ups`) to enqueue `notify` (R15.7, R16.1). `confidential` is read only from `ctx`.
- `run_render_pdf`: renders and stores the PDF; on failure increments `pdf_attempts` and returns `deferred` with backoff until `REPORT_PDF_MAX_ATTEMPTS`, then sets `pdf_state = failed` and returns `completed` (R14.3, R14.4).
- `run_notify`: `deliver(payload.notification_id)`.
- `run_notify_digest`: `digest_row` for the payload's target, insert, `deliver`; no row when nothing changed (R15.3). Re-running the job after a deferral finds the stored row by its idempotency key and only delivers.
- `run_check_failed_notice` (R15.6, R15.8): reads `RunFacts.failed_run(run_id)`; refuses unless `closed_reason = 'check_failed'`; inserts the `check_failures` row (`on conflict do nothing`); for a confidential run inserts the single `check_failed` row "Check failed for submission <submission_ref> on <failed_at date>." to the journal space's channel and delivers it. For other runs it writes no notification. Reports is the only writer of that row and of `check_failures`.
- `delete_confidential` (cleanup participant `reports`, pool `verifier`, R17.5): deletes every `findings` row whose `run_id` is the cleanup target's run, whatever stage wrote it and whatever flags the row carries (X7). It deletes nothing else: the report JSON, PDF, resurrection spec, notifications and `check_failures` rows remain as the record (R17.4), and stage logs belong to scheduler-events' cleanup (X8).
- Every handler takes `job_id`, `run_id` and `confidential` from `ctx` only.

### Adapters and wiring (`adapters.py`, `wiring.py`)

`adapters.py` holds the Postgres implementations of the ports over other specs' tables, all as `necro_reporter` except `PgReportStatusSource`:

| Port | Reads | Grant it relies on |
| --- | --- | --- |
| `RunFacts` | `public.runs`, `public.run_stages`, `public.jobs` (`payload ->> 'submission_ref'` of `runs.job_id`) | scheduler-events: `necro_reporter` select on `runs`, `run_stages`, `jobs` |
| `LinkFacts` | link-pulse's `link_checks` | link-pulse |
| `FixFacts` | repair-loop's fix records with a sandbox result | repair-loop |
| `CodeFacts` | `engine.code_runs`, `engine.environments`, `engine.executions` | code-pulse |
| `PaperFacts` | `papers`, `artifacts`, `target_papers`, `authorships` | resolver |
| `ClaimResultsSource` | `verifier_private.claim_results` | verifier R17 |
| `ChannelDestinations` | `targets (id, channel, destination_id, journal_space_id)`, `journal_spaces (id, channel, destination_id)`, `channel_destinations` | web-panel |
| `PgReportStatusSource` | `public.reports (id, run_id, pdf_state)` as `necro_scheduler` | this spec's migration |

```python
def wire(registry: Registry, env: Mapping[str, str]) -> None
```

`wire` always registers `registry.finding_sink(factory)` where `factory(role: DbRole) -> CardSink` returns a `PgFindingSink` carrying at most that role's stage DSN from `env`, and registers `registry.report_status` when `NECRO_DB_URL_SCHEDULER` is present. Stage `reported` -> `run_reported`, job kinds `render_pdf`, `notify`, `notify_digest`, `check_failed_notice` and cleanup participant `reports` -> `delete_confidential` are registered in pool `verifier` with lazy factories that import `adapters` and `necromancer_worker.model` only inside pool `verifier` or `all` (never in `repairer` or `general`), and supply `deps.follow_ups` over `registry.follow_ups()`. `load_wiring` calls reports' `wire` after the verifier's; the verifier reads `registry.get_finding_sink(DbRole.VERIFIER)` at call time, so the order does not matter. `tests/test_reports_wiring.py` covers the registrations per pool, that a `repairer` or `general` environment never imports `reports.adapters` or `necromancer_worker.model`, the role-scoped DSN choice of the sink factory, and follow-up `notify` enqueueing through `registry.follow_ups()`.

## Data model

Migration `supabase/migrations/20261205020000_reports_tables.sql` (owner reports; after the verifier migration, W4).

| Table | Columns |
| --- | --- |
| `public.reports` | `id uuid pk default gen_random_uuid()`, `run_id uuid unique not null`, `paper_id uuid not null`, `run_type text not null check in ('link_pulse','code_pulse','full_replication')`, `schema_version int not null`, `report jsonb not null`, `overall_status text check in ('working','repairable','unrepairable','data_missing')` (null for link_pulse), `reason_code text`, `public_label text` (null for confidential code-pulse and full-replication reports), `achieved_level int`, `confidential boolean not null`, `checked_at timestamptz not null` (end of the run), `created_at timestamptz not null default now()`, `pdf_state text not null default 'pending' check in ('pending','done','failed')`, `pdf_attempts int not null default 0`, `pdf_key text`, check `run_type = 'link_pulse' or confidential = (public_label is null)` (R17.2), RLS enabled |
| `public.findings` | `id uuid pk default gen_random_uuid()`, `run_id uuid not null`, `stage text not null check in ('link_check','repairing','verifying','reported')`, `what_broke text not null check (length(what_broke) > 0)`, `why text not null`, `evidence jsonb check (evidence is null or (jsonb_typeof(evidence) = 'object' and evidence ? 'excerpt' and evidence ? 'log_location'))`, `before_snippet text`, `after_snippet text`, `fix_status text check in (four statuses)`, `class text not null check in ('plumbing','scientific')`, `priority text not null check in ('high','medium','low')`, `cell_id text`, `notebook_path text`, `url text`, `claim_id uuid`, `file text`, `line int`, `finding_key text not null`, `created_at timestamptz not null default now()`, check `class <> 'scientific' or after_snippet is null` (R5.2), check `stage <> 'reported' or fix_status is null` (the reporter writes no fix cards); RLS enabled |
| `public.badges` | `paper_id uuid pk`, `report_id uuid not null references public.reports`, `badge_text text not null`, `level_label text`, `checked_at timestamptz not null`, `issuer text not null`, `criteria_path text not null`, `updated_at timestamptz`, RLS enabled |
| `public.resurrection_specs` | `run_id uuid pk`, `requirements_key text`, `design_key text`, `tasks_key text`, `created_at timestamptz`, RLS enabled |
| `engine.notifications` | `id uuid pk`, `kind text not null check in ('change','check_failed')`, `target_id uuid`, `journal_space_id uuid`, `run_id uuid`, `report_ids uuid[] not null default '{}'`, `covers_until timestamptz`, `channel text check in ('slack','telegram','discord')`, `destination_id uuid not null`, `body text not null`, `idempotency_key text unique not null`, `status text check in ('pending','delivering','delivered','failed')`, `claimed_by_job uuid`, `claim_expires_at timestamptz`, `attempts int not null default 0`, `next_attempt_at timestamptz not null default now()`, `last_error text`, `delivered_at timestamptz`, `created_at timestamptz`; check `target_id is not null or journal_space_id is not null` |
| `engine.check_failures` | `run_id uuid pk`, `paper_id uuid not null`, `failed_at timestamptz not null`, `failed_stage text`, `failed_service text`, `confidential boolean not null`, `notification_id uuid`, `recorded_at timestamptz not null default now()` |

`findings` carries the card schema as constraints, so every writer is held to it, not only callers of `validate_card` (R3.2, X2). The excerpt line limit (R3.3) is a setting and stays in `validate_card` and `evidence_excerpt`.

Triggers (functions in schema `engine`, `security invoker`, `execute` revoked from `public`, `anon`, `authenticated`): `reports_immutable` rejects any update of `report`, `overall_status`, `public_label`, `checked_at`, `run_id`, `confidential` (only the `pdf_*` columns may change) (R1.4); `resurrection_specs_immutable` rejects updates (R18.5).

RLS policies for engine roles (web-panel adds the `authenticated` read policies): `findings` insert `with check (true)` for `necro_link_pulse`, `necro_repairer`, `necro_verifier`, `necro_reporter`, and select and delete for `necro_reporter`; `reports`, `badges`, `resurrection_specs` all commands for `necro_reporter`; `reports` select for `necro_scheduler`.

Grants:

| Role | Privileges |
| --- | --- |
| `necro_reporter` | `select, insert` on `reports`, `resurrection_specs`; `update (pdf_state, pdf_attempts, pdf_key)` on `reports`; `select, insert, update` on `badges`; `select, insert, delete` on `findings`; `select, insert, update` on `engine.notifications`, `engine.check_failures` |
| `necro_link_pulse`, `necro_repairer`, `necro_verifier` | `insert` on `findings` only, never `select` (the sink inserts without `returning`). The verifier's cheat-check cards carry file, line and claim id; a repairer that could read them would learn which of its literals equals a paper value (necro-rules 2), so a `db` test asserts `necro_repairer` and `necro_link_pulse` get a permission error on `select` from `findings` |
| `necro_scheduler` | `select (id, run_id, pdf_state)` on `reports` (`ReportStatusSource`); nothing on `engine.notifications` or `engine.check_failures` (R15.8) |
| `anon` | `revoke all` on `reports`, `findings`, `badges`, `resurrection_specs`, `paper_status`; nothing granted back (R20.4) |
| `authenticated` | `revoke all` on the same five, then `select` only; rows filtered by web-panel's RLS policies (R20.4) |
| `public` | `revoke execute` on `engine.reports_immutable()`, `engine.resurrection_specs_immutable()` (also from `anon`, `authenticated`) |
| `necro_repairer` | nothing beyond `insert` on `findings`; explicitly no `select` on `reports`, `badges`, `resurrection_specs`, `engine.notifications` (R20) |

Migration `supabase/migrations/20261205020100_reports_paper_status.sql` creates the view `public.paper_status` (`security_invoker = true`) over `papers` (resolver), `reports` and `public.runs` (scheduler-events): per paper the latest `code_pulse`/`full_replication` report's outcome, reason code, public label and `checked_at`, the latest report id of any type, and `last_check_failed_at` = the newest `runs.failed_at` with `closed_reason = 'check_failed'` later than the latest report's `checked_at`, else null; papers without such a report get "Not checked yet" (R21). The view reads only `public` relations: `authenticated` has no `usage` on schema `engine`, so it never touches `engine.check_failures`, which stays the idempotency record of `run_check_failed_notice`. With `security_invoker`, web-panel's RLS on `papers`, `reports` and `runs` decides who sees a row, so confidential papers are visible only to their space's editors; `anon` has no grant on the view (R21.5, R20.4). The migration revokes all on `paper_status` from `anon` and `authenticated` and grants `select` to `authenticated`.

Object storage: a dedicated named store `reports` (worker-foundation's named stores; its own bucket and credentials, `NECRO_BLOB_REPORTS_*`) holds `reports/<run_id>/report.pdf`, `resurrection/<run_id>/{requirements,design,tasks}.md` and, written by scheduler-events' executor, the logs `logs/<run_id>/<stage>.log` of the verifier pool's stages (X8). Only the verifier pool lists `reports` in `NECRO_BLOB_STORES`; the repairer's process has neither the store nor its credentials (R18.3). In deployment the store is a private Supabase Storage bucket `reports` reached through its S3 endpoint, so web-panel's server can issue signed, time-limited URLs for the PDF, the resurrection documents and `logs/<run_id>/` keys with the service role (web-panel R12.2).

## Error handling

| Situation | Result |
| --- | --- |
| Report JSON fails validation | no report stored; stage `failed` / `code` with the validation errors in `details` (R1.2) |
| Model text refused (`quota_deferred`, `key_unavailable`, `provider_error`) or rejected by the guard | template text; report still stored (R11) |
| PDF render error | report kept, `pdf_attempts + 1`, `render_pdf` deferred with backoff; `failed` after the limit (R14.3, R14.4) |
| Channel endpoint down, 429, 5xx | job deferred with backoff, then row `failed` with a status-only error (R16.5) |
| Missing destination or token | row `failed` with `destination_missing` / `telegram_token_missing`, no request |
| Card invalid or its stage's DSN absent | sink raises; the table also refuses an invalid row (R3.2) |
| Masking raises on a field | field emptied, path logged (R12.3) |
| `check_failed_notice` for a run not closed `check_failed` | `failed` / `code`, nothing written |
| Database or blob store unavailable | `failed` / `infrastructure` (scheduler-events retries) |

## Testing strategy

- Unit tests with `reports.testing` fakes for every port and a `FakeTextModel` with scripted replies and refusals; `httpx.MockTransport` for the three channels; synthetic reports, links, fixes and claim results only.
- Property-based (Hypothesis), required: report diff (diff(r, r) empty, mirror, order independence, R10); a `data_missing` report never renders replicated/partial or the forbidden labels in JSON, PDF text, notification or badge (R9.3); masking of generated keys from code-pulse's pattern list in every output (R12); "tried in sandbox, works" count equals the `works_in_sandbox` count (R4); notification text lists exactly the non-zero counts and stays within the limit (R15); `validate_card` and the `findings` constraints agree on generated cards (R3.2).
- PDF: render a synthetic report and extract text with `pypdf` (already a worker dependency) to assert headings, label, reason code (R14.1).
- Delivery: two delivery jobs on one row, only one sends; synthetic webhook URLs and token never appear in rows, stored errors or `caplog` output including `core.http` retry records (R16.3, R16.8).
- `db`-marked: migrations, immutability triggers, card constraints per stage role, grants per role (repairer denied on reports, badges, notifications, resurrection_specs; reporter denied on `claims`; `anon` denied and `authenticated` select-only on the five relations; no `execute` on reports' functions, R20), `paper_status` rows for report/`check_failed` orderings as `authenticated` with stand-in policies (R21), outbox claim with two concurrent connections giving each row to exactly one job (R16.3).
- Wiring: registrations per pool, sink DSN selection, import isolation of `adapters` (X1).

## Decisions

1. **PDF with reportlab.** Choice: reportlab, added by the attended first step together with `jsonschema` and `types-jsonschema` (W3). Alternatives: WeasyPrint (needs Pango and other system libraries in the worker image), headless Chromium (large image). Reason: pure Python wheels for both architectures, no Dockerfile change.
2. **Delivery as job kinds, not a loop process.** Choice: the job kinds `notify`, `notify_digest` and `check_failed_notice` in pool `verifier` deliver rows through `delivery.deliver`; retries are job deferrals (X5). Alternatives: a `notify --loop` process with its own compose service (a fourth process type holding channel secrets, and a second scheduler). Reason: the queue already gives claiming, leases, backoff and pool isolation; the channel secrets stay in the one pool that already holds the reporter DSN. Crew's Telegram is not used for product messages.
3. **`paper_status` over `public` relations only.** Choice: a `security_invoker` view over `papers`, `reports` and `public.runs` (`closed_reason`, `failed_at`). Alternatives: reading `engine.check_failures` (every signed-in read fails, since `authenticated` has no `usage` on `engine`); moving `check_failures` to `public` (a second copy of facts `runs` already holds, with its own RLS); a security-definer function filtered by `can_see_paper` (bypasses RLS, so the filter must be rewritten by hand). Reason: `runs` already holds the failure time and web-panel's RLS on it decides visibility; `check_failures` stays in `engine` for notice idempotency only.
4. **A dedicated `reports` blob store.** R18.3 asks that the repairer have no access to the resurrection documents, but the repairer holds the `main` store. Choice: a named store `reports` (own bucket and credentials, listed only by the verifier pool; a private Supabase Storage bucket in deployment so the panel can sign PDF and log links). Alternatives: `main` (repairer has the credentials); `paper_texts` (would widen who reads paper texts). Reason: keeps R18.3 by credentials, not convention, with no change to worker-foundation (named stores are generic).
5. **Findings snapshot in the report JSON.** Choice: the report JSON holds the full masked cards, so `findings` rows can be deleted for confidential runs (R17.5) and the panel renders from the JSON.
6. **One finding sink that connects as the writing stage's role.** Choice: `PgFindingSink` picks the DSN from the card's `stage` (X2, A2). Alternatives: every stage writes through the reporter's role (the reporter DSN would have to be in the general and repairer pools, against X4); each spec writes its own insert SQL (four copies of the card mapping). Reason: one implementation of the card shape and masking, while each process keeps only its own credentials.

Interface assumptions on other specs (their designs must match or say so):

- scheduler-events: `Registry` as in its design (stage, job, cleanup with `CleanupTarget`/`CleanupResult`, `report_status`, `finding_sink(factory: Callable[[DbRole], CardSink])`, `follow_ups() -> FollowUpEnqueuer`); `JobKind` gains `render_pdf`, `notify`, `notify_digest`, `check_failed_notice` (X5); the router enqueues `render_pdf` when `report_status.pdf_terminal(run_id)` is false and `run_reported` enqueues `notify` via `registry.follow_ups().notify(run_id)` (X7); a job handler returning `deferred` with `details["not_before"]` is re-queued without using the retry budget; the tick enqueues `notify_digest` (payload `target_id`) per active non-submission target every `NOTIFY_DIGEST_WINDOW`; closing a run `check_failed` enqueues `check_failed_notice` (payload `run_id`); the intake job's `payload` carries `submission_ref`; grants `necro_reporter` select on `jobs`, `runs`, `run_stages`; stage logs at `logs/<run_id>/<stage>.log` with `run_stages.log_store`.
- web-panel: `necro_reporter` select on `targets (id, channel, destination_id, journal_space_id)`, `journal_spaces (id, channel, destination_id)` and `channel_destinations`; `public_board` returns "Not checked yet" with no date when a public paper has no badge row.
- repair-loop: `ModelFacade.complete_text(ctx, purpose: Purpose, prompt: Prompt) -> TextReply | ModelRefused` with `Purpose.REPORT_TEXT` (X3); column insert on `model_calls` for `necro_reporter` without `prompt_text` and `response_text`.

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | stage, builder, schema, pg_store | `test_reports_stage.py`, `test_reports_schema.py`, `test_reports_migration.py` |
| R2 | sections.summary, labels | `test_reports_sections.py` |
| R3 | findings, finding_sink, `findings` constraints | `test_reports_findings.py`, `test_reports_finding_sink.py` |
| R4 | findings, schema | `test_reports_findings.py` |
| R5 | findings | `test_reports_findings.py` |
| R6, R7, R8 | sections | `test_reports_sections_env_links.py`, `test_reports_data_missing.py` |
| R9 | sections, schema, pdf | `test_reports_data_missing.py`, `test_reports_pdf.py` |
| R10 | diff | `test_reports_diff.py` |
| R11 | text | `test_reports_text.py` |
| R12 | masking, finding_sink | `test_reports_masking.py` |
| R13 | labels | `test_reports_labels.py` |
| R14 | pdf, stage | `test_reports_pdf.py`, `test_reports_stage.py` |
| R15 | messages, outbox, stage | `test_reports_messages.py`, `test_reports_outbox.py`, `test_reports_stage.py` |
| R16 | outbox, delivery, pg_store | `test_reports_outbox.py`, `test_reports_delivery.py`, `test_reports_pg_store.py` |
| R17 | builder, stage | `test_reports_confidential.py` |
| R18 | resurrection, migration | `test_reports_resurrection.py`, `test_reports_migration.py` |
| R19 | badge | `test_reports_badge.py` |
| R20 | migrations | `test_reports_migration.py` |
| R21 | paper_status migration | `test_reports_paper_status.py` |
| X1 wiring | wiring, adapters | `test_reports_wiring.py`, `test_reports_adapters.py` |
