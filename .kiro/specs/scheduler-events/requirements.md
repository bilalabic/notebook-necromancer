# Requirements Document: scheduler-events

## Introduction

scheduler-events is the engine's backbone: the job queue, the run state machine, schedules, the ecosystem event trigger, missed-job catch-up, retries, worker scale and heartbeats, run duration and cost totals, deferral, journal submission intake, the daily run limit per account and the enqueue interface that the panel and Kiro Crew use. It owns the transitions between all run stages (`queued` -> `resolving` -> `link_check` -> `building_environment` -> `running` -> `repairing` -> `verifying` -> `reported`) and the final-outcome decision; the work inside each stage belongs to the stage's spec. Every terminal stage result (for example `data_missing`, unrepairable, "missing: notebook", "missing: code link", no level completed) goes to `verifying` and then `reported`, and after `repairing` the next stage is `verifying` (D2). An `environment` or `code` error always goes to `repairing` first; "no level completed" is terminal only after repair ended, and repair-loop's `network_external` failures are retried at the same stage (D29). Event-triggered code pulses do not wait for the target's schedule, but like scheduled code pulses they run in the night window (R2.2, R11.4). Journal submission intake inserts the submission's `targets` row, owned by the journal space's editor (D25). For confidential runs the `confidential_cleanup` job (enqueued once the report JSON is stored and PDF rendering and `recipe_learning` are terminal) calls every owner's deletion; this spec deletes the stored intake payload files and is the only deleter of stage log files (D22, D30, D34). Every job derived from a run copies the run's `confidential` flag (R22). The report and notification jobs (`render_pdf`, `notify`, `notify_digest`, `check_failed_notice`) are queue kinds owned here and handled by reports (R23). It lives in `services/worker` (queue consumer, scheduler, event trigger, missed jobs), with migrations under `supabase/`; where the submission intake endpoint is hosted is a design decision of this spec's `design.md`. Every final outcome carries a reason code from the list owned here (R7.9); `could_not_check` is a link state only, and an infrastructure failure ends the job `check_failed` with no run outcome (R8, O6). Requested levels follow O4 (R18).

Not covered here: the work inside each stage (resolver, link-pulse, code-pulse, repair-loop, verifier, reports); writing `achieved_level` (code-pulse only); the daily token counter and the 90% quota rule (repair-loop; it calls the deferral interface here); notification text and delivery (reports); the panel screens for frequency, the run timeline and queued requests, the `targets` table where frequency and `active` are stored (no due-time columns), `subunit_approvals` and `journal_spaces` (web-panel); recipe learning itself (repair-loop, run as the `recipe_learning` job); Crew's cron, heartbeat and HTTP bridge definitions (`necromancer-crew` repo). The engine keeps scheduling on its own when Crew is down.

Tables: owns `jobs`, `runs`, `run_stages`, `target_schedules` (target, run type, next due, last completed), `target_digests`, `ecosystem_events`, `worker_heartbeats`, `submission_intakes` (metadata and an object reference only), `cleanup_states` and `operator_alerts`. Reads `targets`, `journal_spaces`, `journal_space_editors` and `subunit_approvals` (web-panel), `papers` and `target_papers` (resolver), `environments` and `code_runs` (code-pulse: stored lock files, the recorded notebook list), `reports.pdf_state` (reports) and the verifier's `critical_cells` / `no_mapped_claims` result through the `claim_mapping` job. Writes `targets` rows only for journal intake (R16.7), and the link from submission papers and runs to their journal space. Tests cite these requirements as `Covers scheduler-events R<n>`; a single criterion is cited as `R<n>.<m>`.

## Glossary

- **Job kind:** `resolve_target` (resolve a newly added target's paper list; enqueued by the panel, handled by the resolver), `institution_search` (ROR name search; enqueued by the panel, handled by the resolver), `target_check` (refresh a target's paper list and enqueue its per-paper runs), `link_pulse`, `code_pulse`, `full_replication` (the three run types), `claim_mapping` (the verifier's extraction-then-mapping job of R19), `recipe_learning` (enqueued for every run when it closes, handled by repair-loop under the repairer's role; R20), `confidential_cleanup` (calls each owner's deletion for a confidential run; R20.6), `ecosystem_scan`, and the report jobs handled by reports: `render_pdf`, `notify`, `notify_digest` and `check_failed_notice` (R23).
- **Run-derived job:** a job enqueued for an existing run: `claim_mapping`, `recipe_learning`, `confidential_cleanup`, `render_pdf`, `check_failed_notice`, and `notify` when it names a run.
- **Submission target:** a `targets` row with a non-null `journal_space_id`, created by journal intake (R16.7).
- **Pool:** the worker process class (`general`, `verifier`, `repairer`) that may claim a job phase; each pool connects to the queue with its own database role.
- **Terminal (job):** a job that is `done`, or `failed` after its retry limit; used for `recipe_learning`, PDF rendering and `confidential_cleanup` conditions.
- **Job status:** `queued`, `claimed`, `deferred`, `done`, `failed`, `check_failed` (a run job whose infrastructure retries are exhausted, R8.2). Panel and API callers see `queued`, `claimed` and `deferred` as "queued". A refused enqueue (R16.9) creates no job and returns `refused`.
- **Reason code:** the one code stored with every final outcome; the list is owned here (R7.9).
- **`check_retry_limit`:** the job-level retry limit for infrastructure and exhausted `network_external` failures (default 3, proposal; R8.1).
- **Request source:** `panel`, `schedule`, `event`, `catch_up`, `crew`, `submission`.
- **Night window:** the configured daily time range in which `code_pulse` jobs from schedules and events and all `full_replication` jobs may be claimed (default 01:30-07:30 Europe/Istanbul, proposal; aligned with Crew's 01:30 night-queue start).
- **Lease:** the time a claimed job stays owned by one worker unless renewed.
- **Error class:** `network_external`, `environment`, `code`, `infrastructure`, set by the stage that failed.
- **Infrastructure failure:** the engine itself (not the paper) could not complete a run; it is never a paper state (O6): the job ends `check_failed`, the run gets no outcome and the paper keeps its previous state (R8).
- **Terminal stage result:** a stage result after which no further execution makes sense for the run: `data_missing`, unrepairable, "missing: notebook", "missing: code link", or no level completed after `repairing` ended. An `environment` or `code` error is never a terminal stage result by itself (R4.9).
- **`worker_stale_after`:** the one named setting for worker staleness (R14.3); web-panel cites it.

## Requirements

### R1: Job table and claiming

**User Story:** As an operator, I want workers to take jobs from a Postgres table safely, so that no job is lost or run twice without a separate queue service.

#### Acceptance Criteria

1. THE system SHALL store every job in the `jobs` table with kind, paper or target, request source, requested level, `confidential` flag, requesting account, priority, status, `available_at`, attempt count and creation time.
2. WHEN a worker asks for work THEN the system SHALL claim at most one job in one transaction using `SELECT ... FOR UPDATE SKIP LOCKED`, set it to `claimed` and record the worker ID and a lease expiry (default 15 min, proposal).
3. WHILE a worker processes a job the worker SHALL renew the lease at a configurable interval (default 60 s, proposal).
4. WHEN a lease expires without renewal THEN the system SHALL make the job claimable again with its attempt count increased by one.
5. THE system SHALL NOT let two workers hold an unexpired lease on the same job.

**Test:** property-based (Hypothesis) plus integration against a real Postgres - for generated numbers of concurrent workers and jobs, every job is claimed by exactly one worker at a time and no job is lost.

### R2: Priorities and the night queue

**User Story:** As an operator, I want cheap link pulses to run often and expensive code pulses to run at night, so that the engine stays responsive and costs stay low.

#### Acceptance Criteria

1. WHEN several jobs are claimable THEN the system SHALL claim in this priority order: `resolve_target`, `institution_search`, `claim_mapping`, `check_failed_notice`, `notify`, `render_pdf`, `recipe_learning`, `confidential_cleanup`, `notify_digest`, `target_check`, `link_pulse` and `ecosystem_scan` (one rank), then `code_pulse`, then `full_replication`; within one priority, the earliest `available_at` first.
2. WHILE the time is outside the night window the system SHALL NOT claim `code_pulse` jobs whose request source is `schedule`, `event` or `catch_up`; event-triggered jobs thus skip the target's schedule (R11.4) but wait for the next night window.
3. WHILE the time is outside the night window the system SHALL NOT claim `full_replication` jobs from any source.
4. WHEN a `code_pulse` job's request source is `panel`, `crew` or `submission` THEN the system SHALL make it claimable at any time.
5. THE system SHALL create `full_replication` jobs only from an explicit request and never from a schedule, an event or catch-up.

**Test:** unit - with a faked clock inside and outside the window, the claim order and claimability of each kind and source match the criteria.

### R3: Enqueue interface

**User Story:** As a researcher, I want my request accepted even when the engine is busy or down, so that it simply waits in the queue.

#### Acceptance Criteria

1. THE system SHALL offer one enqueue operation, callable from the panel through Supabase and from Crew, taking kind, target or paper (or a name query for `institution_search`), requested level, request source and `confidential`, and returning `job_id` and `status`, plus `reason = daily_limit` and `earliest_run_at` when the daily run limit applies (R17.4).
2. WHEN the caller is a signed-in user THEN the system SHALL accept the request only for targets and papers that user owns, and SHALL return an authorization error otherwise.
3. WHEN a queued, claimed or deferred job of the same kind and the same deduplication key already exists THEN the system SHALL return that job's ID instead of creating a second job; the key is the paper for `link_pulse`, `code_pulse` and `full_replication`, the target and run type for `target_check`, the target for `resolve_target` and `notify_digest`, and the run for run-derived kinds, so two runs of one paper and the link and code checks of one target never merge.
4. WHEN no worker is running THEN the enqueue operation SHALL still create the job with status `queued`.
5. IF the input is invalid (unknown kind, level outside 0-3, missing target and paper) THEN the system SHALL return a validation error naming the field and create no job.
6. WHEN a `target_check` job runs THEN the system SHALL call the resolver's refresh for the target and enqueue one job of the due run type for each of the target's papers, through criterion 3.
7. THE enqueue operation SHALL accept `resolve_target` and `institution_search` jobs and make them claimable at any time.
8. WHEN a `resolve_target` job completes with resolution result `resolved` THEN the system SHALL set, in `target_schedules`, the target's next `link_pulse` due time to the completion time and its next `code_pulse` due time to the start of the next night window.
9. WHEN the caller is a signed-in user THEN the system SHALL accept only the kinds `resolve_target`, `institution_search`, `link_pulse`, `code_pulse` and `full_replication`, only the request sources `panel` and `crew`, and only the payload fields of `institution_search` (`name`, `ror_id`), and SHALL return a validation error naming the field otherwise.

**Test:** integration - against Supabase with RLS, a user enqueues for an owned target, is refused for another user's target, a duplicate request returns the same job ID, and with no worker running the job stays `queued`; a completed `resolve_target` job makes the first link pulse due at once and the first code pulse due at the next night window; the returned fields are `job_id` and `status` (plus `reason` and `earliest_run_at` under the limit); a signed-in caller passing source `schedule`, a run-derived kind or a submission payload field gets a validation error; a link and a code `target_check` of one target and run-derived jobs of two runs of one paper are separate jobs.

### R4: Run state machine

**User Story:** As a lab team member, I want every run to move through fixed stages with a record per stage, so that the run timeline shows exactly where a run is and what each step cost.

#### Acceptance Criteria

1. WHEN a claimed `link_pulse` job starts THEN the system SHALL create a `runs` row of type `link_pulse` that moves `queued` -> `resolving` -> `link_check` -> `reported`.
2. WHEN a claimed `code_pulse` or `full_replication` job starts THEN the system SHALL create a `runs` row that moves through `queued` -> `resolving` -> `link_check` -> `building_environment` -> `running` -> (`repairing` only on error) -> `verifying` -> `reported`.
3. WHEN a stage starts or ends THEN the system SHALL write its `run_stages` row with start time, end time, duration, outcome, error class if any, log location and cost.
4. IF a stage reports an `environment` or `code` error in a `code_pulse` or `full_replication` run THEN the system SHALL move the run to `repairing`, and when `repairing` ends with a repair outcome (`repaired`, `unrepairable` or `data_missing`, repair-loop R1.5) SHALL move it to `verifying`.
5. IF a transition skips a stage, or goes back to an earlier stage, other than the routes of criteria 4, 7 and 8 and the closes of R5.4, R8.1, R12.3 and R12.4 (failing stage -> run closed `check_failed` under R8.2, no outcome), THEN the system SHALL reject it and leave the run unchanged.
6. WHEN a run is created THEN the system SHALL store its `requested_level`; THE system SHALL NOT write `achieved_level`, which code-pulse alone writes.
7. WHEN a stage of a `code_pulse` or `full_replication` run ends with a terminal stage result THEN the system SHALL move the run directly to `verifying` and then to `reported`, so that the verifier always writes verdicts.
8. WHEN a stage of a `link_pulse` run ends THEN the system SHALL move the run to the next stage of R4.1, with `reported` after `link_check`.
9. WHEN a stage of a `code_pulse` or `full_replication` run reports an `environment` or `code` error THEN the system SHALL move the run to `repairing` before any terminal routing, and SHALL treat "no level completed" as a terminal stage result only after `repairing` has ended.
10. WHEN `repairing` reports failure class `network_external` THEN the system SHALL retry `repairing` per R12.1 and SHALL NOT treat it as a repair outcome or move the run to `verifying`; only the repair outcomes `repaired`, `unrepairable` and `data_missing` lead to `verifying`, and a `deferred` result (quota guard) defers the job under R13.

**Test:** property-based (Hypothesis) - for generated sequences of stage events, every accepted run history follows the stage order for its type, every `environment` or `code` error is followed by `repairing`, every terminal stage result and every repair outcome is followed by `verifying` then `reported`, a repair `network_external` failure is followed by `repairing` again, the only other way to close a run is the R8.2 `check_failed` close with no outcome, every invalid transition is rejected, and no scheduler code path writes `achieved_level`.

### R5: Resume after interruption

**User Story:** As an operator, I want a run that was cut off by a crash or restart to continue where it stopped, so that finished work is not repeated.

#### Acceptance Criteria

1. WHEN a worker claims a job whose run has completed stages THEN the system SHALL start the run at the first stage without a completed `run_stages` row.
2. WHEN a stage was started but not completed THEN the system SHALL mark that `run_stages` row `interrupted` and start a new row for the same stage.
3. THE system SHALL NOT run a stage again for a run that has a completed row for that stage.
4. IF a run has been interrupted more than a configurable number of times (default 3, proposal) THEN the system SHALL end it as an infrastructure failure per R8.
5. THE system SHALL treat a `run_stages` row with outcome `deferred` as neither completed nor interrupted, and SHALL NOT count it toward the limit of criterion 4.
6. WHEN a deferred run job is claimed again THEN the system SHALL open a new `run_stages` row for the stage the run was deferred from and keep the `deferred` row unchanged.

**Test:** integration - a worker process killed during `running` leaves a run that a second worker resumes at `running`, with `resolving` and `link_check` rows unchanged; a run deferred 5 times at the same stage is not closed under criterion 4, and each resume opens a new row for that stage while every `deferred` row stays as written.

### R6: At most one open run per paper

**User Story:** As a maintainer, I want a paper never to have two runs open at once, so that two runs never race on the same environment, findings and report.

#### Acceptance Criteria

1. THE system SHALL enforce with a database constraint that at most one `runs` row per paper is open: its stage is not `reported` and it is not closed `check_failed`. A run whose paper is not known yet (a journal submission before `resolving` ends) SHALL have no paper and SHALL be allowed only at the stages `queued` and `resolving`.
2. WHILE a paper has an open run the system SHALL NOT claim another run job for that paper, and that job SHALL stay `queued`.
3. WHEN a paper's open run reaches `reported` THEN the system SHALL make that paper's next queued run job claimable.
4. THE system SHALL count a run closed `check_failed` (R8.2) as not open for criteria 1-3.
5. WHEN `resolving` ends for a run with no paper THEN the system SHALL set the run's and the job's paper to the paper the resolver reports; IF that paper already has another open run THEN the system SHALL re-queue the job at the next stage with backoff, counting one retry under R8.1, until the other run closes.

**Test:** property-based (Hypothesis) plus integration against a real Postgres - for generated concurrent claims of run jobs over a small set of papers, no paper ever has two open runs, and a `check_failed` run never blocks the paper's next run; a submission run opens with no paper, gets its paper when `resolving` ends, and is rejected by the database at `link_check` without one.

### R7: Final outcome decision

**User Story:** As a journal editor, I want one clear final state per run, decided by a fixed rule, so that "data missing" can never be hidden behind a better-sounding result.

#### Acceptance Criteria

1. WHEN a `code_pulse` or `full_replication` run reaches `reported` THEN the system SHALL set exactly one final outcome from `working`, `repaired`, `unrepairable`, `data_missing`, using the stage signals: a required artifact lost (code-pulse, from link-pulse's `lost` flag, or repair-loop's `data_missing` outcome) or no code available (criterion 7); limits reached, a discontinued external service or a fix that would touch a `scientific` cell (repair-loop); a fix set to `rejected_target_constant` by the verifier (criterion 6); fixes with status `works_in_sandbox` applied (repair-loop).
2. WHEN several outcomes apply THEN the system SHALL choose by the precedence `data_missing` > `unrepairable` > `repaired` > `working`.
3. WHEN a run's final outcome is set THEN the system SHALL reject every later update of that outcome.
4. WHEN a paper is run again (for example with recovered data) THEN the system SHALL create a new `runs` row and leave earlier runs' outcomes unchanged.
5. WHEN a `link_pulse` run reaches `reported` THEN the system SHALL leave its final outcome empty.
6. WHEN the verifier has set any fix of the run to `rejected_target_constant` THEN the system SHALL set the outcome `unrepairable` unless `data_missing` applies.
7. WHEN the paper has no code artifact (resolver `code_link_not_found`) or link-pulse returns `lost = true` for its code artifact (D26) THEN the system SHALL set the outcome `data_missing`.
8. IF a required artifact's link is `dead` with recovery status `could_not_check` THEN the system SHALL treat it as error class `network_external` under R12, never as `data_missing`.
9. WHEN a final outcome is set THEN the system SHALL also store exactly one reason code from this list, owned here: `working` -> none; `repaired` -> `fix_tested`; `unrepairable` -> `fix_rejected` (criterion 6), `limits_reached`, `external_service_discontinued`, `scientific_change_needed` or `environment_not_installable`; `data_missing` -> `data_unavailable` (a lost data artifact) or `code_unavailable` (criterion 7).
10. IF a stage signal carries a reason code not in criterion 9's list, or one that does not belong to the chosen outcome, THEN the system SHALL reject the outcome write and leave the run without an outcome.
11. WHEN several reason codes of the chosen outcome apply THEN the system SHALL store the first in the order of criterion 9's list.

**Test:** property-based (Hypothesis) - for generated signal sets the decision follows the precedence, any signal set containing a lost required artifact or missing code yields `data_missing` (`data_unavailable` or `code_unavailable`), a cheat-check rejection without lost data yields `unrepairable` / `fix_rejected`, `dead` + `could_not_check` never yields `data_missing`, every stored outcome carries exactly one reason code of its own outcome (none for `working`), an unknown or mismatched code is rejected, and no sequence of updates, retries or new runs changes a stored `data_missing` outcome.

### R8: Infrastructure failures are not paper outcomes

**User Story:** As a researcher, I want a run that failed because of the engine kept apart from a run that failed because of the paper, so that my paper is never called unrepairable for our outage.

#### Acceptance Criteria

1. WHEN a run's stage fails with error class `infrastructure`, or with `network_external`, or because of R5.4, THEN the system SHALL retry the job with exponential backoff (default, proposal: 60 s base, factor 2), resuming the same run per R5, until the job has used `check_retry_limit` retries (default 3, proposal); this is ONE budget per job shared by stage-level `network_external` retries (R12.1, R12.5) and job-level retries, never a separate count per stage.
2. WHEN the last allowed retry fails THEN the system SHALL set the job status `check_failed`, close the run with `closed_reason = check_failed`, the failure date, the failing stage and the failing service, and no final outcome; THE system SHALL NOT run `verifying` or report generation for that run.
3. WHEN a run is closed under criterion 2 THEN the system SHALL keep the target's `target_schedules` row unchanged, so the paper waits for its next scheduled check.
4. WHEN a run is closed under criterion 2 THEN the system SHALL leave the paper's latest outcome-bearing run unchanged, so the paper keeps its previous state, and SHALL expose the failure date on the closed run so reports and web-panel show "Last check failed on <date>".
5. THE system SHALL NOT set `unrepairable` or any other final outcome on a run closed under criterion 2, and SHALL NOT enqueue a change notification for it.
6. WHEN a job ends `check_failed` THEN the system SHALL store the failure facts (date, stage, service) on the closed run and enqueue one `check_failed_notice` job with the run ID (R23.4) and one `recipe_learning` job (R20.1); for a confidential job it SHALL then enqueue `confidential_cleanup` (R20.6, with no report JSON or PDF required); THE system SHALL NOT write the `check_failures` row or the editor's "check failed" notification itself (reports R15.6, R15.8 write them).
7. THE retry count used by criterion 1 SHALL be stored on the job (`attempt_count`) and incremented once per retry of any kind, so that a job never exceeds `check_retry_limit` retries in total.

**Test:** unit - for a stubbed stage failing with `infrastructure`, the job is retried 3 times with backoff on the same run, then ends `check_failed` with the run closed, no outcome, the stage and service named, no `verifying` stage, no notification, an unchanged `target_schedules` row and the paper's previous outcome-bearing run unchanged; a job with two `network_external` stage retries and then an `infrastructure` failure gets only one more retry before `check_failed`; every job ending `check_failed` gets one `check_failed_notice` job with its run ID and one `recipe_learning` job; a confidential one also gets `confidential_cleanup`; scheduler code writes no `check_failures` or notification row.

### R9: Per-target schedules

**User Story:** As a lab team member, I want my targets checked at the frequency I chose, so that I learn about breakage without asking.

#### Acceptance Criteria

1. THE system SHALL keep one `target_schedules` row per target and run type (`link_pulse`, `code_pulse`) holding next due time and last completed time, and SHALL compute next due times from the frequencies stored on the target, with defaults link pulse weekly and code pulse monthly; THE system SHALL NOT write due times into `targets`.
2. WHEN a scheduler tick runs (default every 60 s, proposal) and a `target_schedules` row is due THEN the system SHALL enqueue one `target_check` job for that target and that run type with request source `schedule`.
3. WHEN a target is inactive (`targets.active = false`) or its sub-unit resolution is `awaiting_approval` THEN the system SHALL NOT enqueue checks for it.
4. WHEN a target's frequency changes THEN the system SHALL recompute the row's next due time from its last completed time and the new frequency.
5. THE system SHALL compute due times from stored timestamps only, so that a tick in any worker gives the same result.
6. WHEN every run enqueued by one `target_check` job has reached `reported` THEN the system SHALL set that target and run type's `target_schedules` last completed time to the time the last run reported and recompute its next due time.

**Test:** unit - with a faked clock and synthetic targets, due checks are enqueued once per due time from `target_schedules` and never for inactive targets or targets awaiting approval; migration test - `targets` has no due-time column.

### R10: Missed-job catch-up

**User Story:** As an operator, I want checks that were missed while Crew's scheduler was down to happen anyway, so that a judge or user never sees a stale board.

#### Acceptance Criteria

1. WHEN a worker starts, and on every scheduler tick, THEN the system SHALL find every active target, not `awaiting_approval`, whose `target_schedules` last completed time for a run type is older than that run type's frequency and that has no queued, claimed or deferred job of that type.
2. WHEN such a target is found THEN the system SHALL enqueue one `target_check` job for it with request source `catch_up`.
3. WHEN several intervals were missed THEN the system SHALL enqueue one catch-up job, not one per missed interval.
4. THE catch-up SHALL work with no Crew process running.

**Test:** unit - with a faked clock set three intervals past a target's last check and no Crew, one catch-up job is enqueued and a second tick enqueues none; an inactive or `awaiting_approval` target gets none.

### R11: Ecosystem event trigger

**User Story:** As a lab team member, I want papers re-run when a package they depend on is yanked or their Python version reaches end of life, so that I learn about breakage before the next monthly check.

#### Acceptance Criteria

1. WHEN an `ecosystem_scan` job runs (default once per day, proposal) THEN the system SHALL query PyPI for the yanked status of every distinct package version in the stored lock files and query a Python end-of-life data source for every Python version in use.
2. WHEN a yanked release or an end-of-life Python version is found that has no `ecosystem_events` row THEN the system SHALL store one row with kind (`pypi_yanked` or `python_eol`), the package and version or the Python version, and the detection time.
3. WHEN a new event is stored THEN the system SHALL enqueue a `code_pulse` job with request source `event` for every paper whose most recent stored lock file contains that release or uses that Python version.
4. WHEN an event-triggered job is enqueued THEN the system SHALL make it independent of the target's next scheduled time (it is claimable in the next night window per R2.2), and SHALL record the event ID on the job.
5. THE system SHALL enqueue at most one job per paper per event.
6. THE PyPI and end-of-life clients SHALL apply a timeout (default 30 s, proposal), a rate limit (default 5 requests/s, proposal), exponential backoff on network errors only and caching (default 6 h, proposal); IF a source is unavailable THEN the scan SHALL store no event for it and record `source_unavailable` with the source name on the job.

**Test:** integration - with recorded PyPI and end-of-life responses and synthetic lock files, exactly the papers using the yanked release or the end-of-life Python get one `code_pulse` job each, and a rerun of the scan enqueues none.

### R12: Retries by error class

**User Story:** As an operator, I want outages retried and broken code sent to repair, so that retries never hide a real code problem.

#### Acceptance Criteria

1. WHEN a stage fails with error class `network_external` THEN the system SHALL set the job back to `queued` with `available_at` after an exponential backoff (default, proposal: 60 s base, factor 2) and resume at the same stage, counting the retry against the job's single `check_retry_limit` budget (R8.1, R8.7).
2. WHEN a stage fails with error class `environment` or `code` THEN the system SHALL NOT retry it and SHALL route the run to `repairing` per R4.4.
3. WHEN a `link_pulse` run's stage fails with error class `environment` or `code` THEN the system SHALL treat it as an infrastructure failure under R8, since a link pulse has no repair stage.
4. WHEN retries for `network_external` are exhausted THEN the system SHALL close the run under R8.2.
5. WHEN the `repairing` stage fails with error class `network_external` (for example the model API is down) THEN the system SHALL retry it at `repairing` per criterion 1, and SHALL NOT count the failure as a repair outcome.

**Test:** unit - for each error class, a stubbed stage failure leads to the stated retry count and waits, the repair route or the infrastructure close; a `network_external` failure inside `repairing` resumes at `repairing`; `network_external` retries at different stages of one job add up to at most `check_retry_limit` in total.

### R13: Deferring a job

**User Story:** As an operator, I want the quota guard to push a repair to tomorrow without failing it, so that running out of daily model quota never breaks a run.

#### Acceptance Criteria

1. THE system SHALL offer a defer operation taking a job ID, a time and a reason, which sets the job to `deferred` and its `available_at` to that time and releases its lease.
2. WHILE the time is before `available_at` the system SHALL NOT claim a deferred job.
3. WHEN a deferred job is claimed THEN the system SHALL resume its run at the stage it was deferred from, in a new `run_stages` row per R5.6.
4. WHEN a job is deferred THEN the system SHALL close the current `run_stages` row with outcome `deferred`, the reason and the time (neither completed nor interrupted, R5.5), and the run SHALL stay open.
5. WHILE a paper's run is deferred the system SHALL keep it as the paper's one open run (R6), and every other run job for that paper, including a due `link_pulse`, SHALL stay `queued` until the deferred run reaches `reported`.

**Test:** unit - a job deferred during `repairing` until a faked "tomorrow" is not claimable before then, then resumes at `repairing` with the deferral recorded; a `link_pulse` job for the same paper enqueued meanwhile stays `queued` until the deferred run is `reported` and is claimed after it.

### R14: Horizontal workers and heartbeats

**User Story:** As an operator, I want to add workers without configuration changes and see which ones are alive, so that the engine can grow and a dead worker is noticed.

#### Acceptance Criteria

1. THE system SHALL let any number of worker processes run against the same database with no coordination other than the database.
2. WHILE a worker runs it SHALL write its `worker_heartbeats` row (worker ID, pool, host, version, start time, last-seen time, current job ID, whether `OPENAI_API_KEY_PRIVATE` is configured) at a configurable interval (default 30 s, proposal); the pool SHALL be derived from the database role the worker connects with, never taken from the caller.
3. WHEN a worker's last-seen time is older than the setting `worker_stale_after` (default 90 s, i.e. 3 heartbeat intervals, proposal) THEN the system SHALL report it as `stale` in the heartbeat record that Crew and the panel read; this setting is the single staleness threshold for the engine and the panel.
4. WHEN a worker receives a stop signal THEN it SHALL release the lease of its current job within a configurable time (default 10 s, proposal) and mark its heartbeat row `stopped`.

**Test:** integration - two workers process a shared synthetic queue to completion; a stopped worker's job is resumed by the other and its heartbeat shows `stopped`; a frozen worker shows `stale`; a heartbeat sent as `necro_repairer` is stored with pool `repairer`, and a role outside the three pool roles cannot send one.

### R15: Run duration and cost totals

**User Story:** As a lab team member, I want each run's duration and cost shown, so that I can see what monitoring costs.

#### Acceptance Criteria

1. WHEN a run reaches `reported` THEN the system SHALL store its elapsed time (first stage start to `reported`) and its active time (sum of stage durations).
2. WHEN a run reaches `reported` THEN the system SHALL store its total model tokens per model, its estimated model cost in USD and its total sandbox CPU seconds as the sums of its `run_stages` costs.
3. WHEN a stage ends THEN the system SHALL record that stage's cost from the token accounting of the model adapter and the sandbox runner's resource figures.

**Test:** unit - for synthetic stage records, the run totals equal the sums and deferred waiting time is excluded from active time.

### R16: Journal submission intake

**User Story:** As a journal editor, I want a new submission in our OJS test installation to be checked automatically and confidentially, so that the reviewer gets a reproducibility report without anyone running code by hand.

#### Acceptance Criteria

1. THE system SHALL offer an HTTP intake endpoint that accepts submission notifications sent directly from a test OJS installation or forwarded by Crew's HTTP bridge.
2. IF a request carries no valid authentication (HMAC-SHA256 signature over the body with a shared secret from the environment and a timestamp within 5 minutes (default, proposal)) THEN the endpoint SHALL return HTTP 401 and create no job.
3. IF the payload lacks a required field (submission ID, title, submission date, editor account, and a manuscript or at least one code link or code file) THEN the endpoint SHALL return HTTP 422 naming the field and create no job.
4. WHEN a valid request arrives THEN the system SHALL store in `submission_intakes` only the submission metadata and an object-storage reference to the payload files, enqueue a `code_pulse` job with `confidential` true, request source `submission` and the editor's account as requesting account, and return HTTP 202 with the job ID.
5. WHEN the same submission ID and version arrive again THEN the endpoint SHALL return HTTP 200 with the existing job ID and create no new job.
6. THE system SHALL NOT log the shared secret or the signature, and SHALL NOT write the submission's files anywhere a public run can read.
7. WHEN a valid request arrives THEN the system SHALL insert the submission's `targets` row with the editor as owner and the journal space set (`journal_spaces`, `journal_space_editors`, owned by web-panel), or link to the existing target of the same submission ID, and SHALL link the resulting run to that journal space; IF the editor account is not an editor of that journal space THEN the endpoint SHALL return HTTP 422 naming `editor_id` and create nothing.
8. WHEN the `confidential_cleanup` job (R20.6) runs for a confidential run THEN the system SHALL delete the stored intake payload files and clear the object reference, keeping the `submission_intakes` metadata row.
9. IF a confidential job arrives at the intake endpoint or the enqueue operation while the private key is not ready (no worker of the `verifier` pool and no worker of the `repairer` pool has a fresh heartbeat, younger than `worker_stale_after`, that reports `OPENAI_API_KEY_PRIVATE` configured) THEN the system SHALL refuse it with reason `private_key_missing` (intake: HTTP 503 with that reason; enqueue: `status = refused`, `reason = private_key_missing`), create no job and no run, and store no payload file or code; this check SHALL be made in one place, the enqueue operation's database function, and the intake process SHALL hold no OpenAI key.
10. THE intake's shared secret SHALL be read from the environment variable `SUBMISSION_WEBHOOK_SECRET`, listed with an empty placeholder in `.env.example`.

**Test:** integration - signed synthetic payloads create one confidential job and one editor-owned target in the editor's journal space, with the paper and run linked to it and `submission_intakes` holding only metadata and a reference; an unsigned, wrongly signed or stale request gets 401; a replay returns the same job ID and the same target; after `confidential_cleanup` runs the payload object is gone and not before; with only a stale verifier heartbeat, or a repairer heartbeat reporting no private key, a valid signed submission gets HTTP 503 `private_key_missing` and no job, run, `submission_intakes` row or stored object exists afterwards, and a confidential enqueue returns `refused` / `private_key_missing`; an editor outside the journal space gets 422; the intake service's environment holds no `OPENAI_*` variable.

### R17: Daily run limit per account

**User Story:** As an operator, I want a daily run limit per account, so that judges and visitors cannot exhaust the engine, and over-limit requests wait instead of failing.

#### Acceptance Criteria

1. THE system SHALL count, per requesting account and day in the configured timezone, the runs created for that account (the first claim of a run job); re-claims of a deferred or resumed run job SHALL NOT be counted and SHALL NOT be held by criterion 2.
2. WHILE an account's count for the day has reached its limit (default 20 runs per day, proposal) the system SHALL NOT claim that account's run jobs, and they SHALL stay `queued` with reason `daily_limit`.
3. WHEN the day changes THEN the system SHALL make that account's held jobs claimable again in their normal priority order.
4. WHEN a request exceeds the limit THEN the enqueue operation SHALL still create the job and return `status = queued`, `reason = daily_limit` and `earliest_run_at` (the start of the account's next day, or later if the job kind waits for the night window), decided at enqueue time, never an error.
5. WHERE an account is listed in the configured exempt list (operator and demo accounts) the system SHALL NOT apply the limit.

**Test:** unit - with a faked clock, the 21st job of an account stays `queued` with reason `daily_limit`, enqueue returns `reason = daily_limit` and the expected `earliest_run_at`, and the job becomes claimable after midnight; enqueue never returns an error for it; an account at its limit still has its deferred and resumed run jobs claimed, and those re-claims leave the count unchanged.

### R18: Requested verification level

**User Story:** As an operator, I want scheduled code pulses to request a cheap level by default and explicit requests to say what they want, so that most jobs finish at levels 0 and 1.

#### Acceptance Criteria

1. WHEN a `code_pulse` job is created from a schedule, an event or catch-up THEN the system SHALL set its requested level to 1.
2. WHEN a `code_pulse` job is created from the panel or Crew THEN the system SHALL use the requested level given by the caller (0, 1 or 2), or 1 if none is given.
3. WHEN a `full_replication` job is created THEN the system SHALL set its requested level to 3, and SHALL create it only on an explicit request from the panel or Crew (R2.5), claimable only in the night window (R2.3).
4. WHEN a `code_pulse` job is created from a journal submission THEN the system SHALL set its requested level to 2 unless the intake payload names a lower level.
5. IF a `code_pulse` request names level 3 THEN the system SHALL create a `full_replication` job instead.

**Test:** unit - jobs created from each request source carry the stated requested level: schedule, event and catch-up 1; panel and Crew the given level or 1; submission 2; a level-3 request becomes a night-only `full_replication` job.

### R19: Claim-mapping sub-step for levels 2 and 3

**User Story:** As a journal editor, I want critical cells chosen by the verifier before execution, so that level 2 runs exactly the cells behind the paper's main results while the repairer never sees the claims.

#### Acceptance Criteria

1. WHEN the `building_environment` stage of a run with requested level >= 2 has recorded the notebook's cells in code-pulse's `cells` table THEN the system SHALL enqueue one `claim_mapping` job for that run, handled by the verifier, which first runs claim extraction when no claims exist for the paper's text hash and then maps.
2. WHEN a run's requested level is 0 or 1 THEN the system SHALL NOT enqueue a `claim_mapping` job.
3. WHEN the verifier's mapping job ends THEN the system SHALL record on the run's `building_environment` stage record that a `critical_cells` record or a `no_mapped_claims` reason is available, without copying cell lists or claim content into scheduler tables.
4. WHILE the `claim_mapping` job is pending the run job SHALL be deferred through R13 (code-pulse returns a `deferred` stage result and the system defers the job) and SHALL NOT hold a worker; code-pulse's own timeout (default 10 min, proposal, owned by code-pulse) decides when level 2 is skipped with a recorded reason.
5. THE `claim_mapping` job's payload SHALL carry only the run ID and the paper ID, its `confidential` flag SHALL be the run's (R22.2), and the job SHALL NOT be readable by the repairer's database role.
6. WHEN the engine runs with exactly one worker THEN that worker SHALL complete both the `claim_mapping` job and the deferred run job of a level-2 run.

**Test:** integration - with a stubbed verifier, a level-2 run enqueues one `claim_mapping` job after cells are recorded, the run job is `deferred` while it is pending, and its availability flag is set when the stub writes `critical_cells`; with a single worker both jobs finish and the run reaches `reported`; a level-1 run enqueues none; migration/RLS test - the repairer role cannot select `claim_mapping` jobs.

### R20: Recipe learning job

**User Story:** As a maintainer, I want recipe learning to run as its own job after verification, so that only fixes the verifier left uncontested become recipe candidates and nothing is deleted before learning finishes.

#### Acceptance Criteria

1. WHEN any run closes (a `code_pulse` or `full_replication` run after `verifying`, a `link_pulse` run after `link_check`, or any run whose job ended `check_failed` after its last retry (R8.2)) THEN the system SHALL enqueue exactly one `recipe_learning` job for that run, handled by repair-loop code connected with the repairer's database role; for a run that never reached `verifying` the job only records that it ran.
2. THE `recipe_learning` job's payload SHALL carry only the run ID, the paper ID, `final_attempt` (true when the run closed `check_failed` after its last allowed retry), `reached_verifying` (true when the run has a completed `verifying` stage row) and `confidential` (the run's flag), and the job SHALL run with the stage name `reported` in its stage context.
3. WHEN a run is `confidential` THEN the `recipe_learning` job SHALL still be enqueued and SHALL only record that it ran (repair-loop creates no candidates for confidential runs).
4. THE system SHALL start no confidential deletion for a run (R16.8, R21 and the other specs' deletions) except through that run's `confidential_cleanup` job.
5. WHEN a `recipe_learning` job fails THEN the system SHALL retry it up to a configurable limit (default 3, proposal) and then mark it `failed`, which counts as terminal.
6. WHEN a confidential run's report JSON is stored, its PDF rendering is terminal and its `recipe_learning` job is terminal, or its job ended `check_failed` and its `recipe_learning` and `check_failed_notice` jobs are terminal (R8.6), THEN the system SHALL enqueue one `confidential_cleanup` job (never two open at once), which calls each owner's deletion (code-pulse, repair-loop, resolver, verifier, reports, link-pulse, and R16.8 and R21 here) with the run it names and records each call's result per owner.
7. WHEN a run is not confidential THEN the system SHALL NOT enqueue a `confidential_cleanup` job.
8. WHEN a `confidential_cleanup` job is terminal while any owner's recorded deletion state for the run is not `done` THEN the system SHALL record an operator alert naming the run and the owners, and SHALL enqueue a new `confidential_cleanup` job for the run after a configurable wait (default 1 h, proposal), repeating until every owner's state is `done`.
9. WHEN an owner's deletion is called THEN it SHALL delete every row and object it holds for the named run, whatever confidential flag its own rows carry.

**Test:** integration - a run's end of `verifying`, a `link_pulse` run's end of `link_check` and a job ending `check_failed` after its last retry each create one `recipe_learning` job claimed under the repairer role; a job failing 3 times becomes `failed`; for a confidential run (including a confidential `link_pulse` run) `confidential_cleanup` is enqueued only once the report JSON is stored and PDF rendering and `recipe_learning` are terminal (including `failed` after retries), calls every owner's stubbed deletion once, and no deletion happens before it; a public run gets no cleanup job; with one stub owner failing past the job's retries an operator alert is recorded and a new cleanup job runs after the wait and calls only the owners not yet `done`; the `recipe_learning` payload carries exactly the five fields and the handler sees stage `reported`.

### R21: Confidential stage logs

**User Story:** As a journal editor, I want a confidential submission's run logs removed after the report exists, so that only the report remains.

#### Acceptance Criteria

1. WHEN the `confidential_cleanup` job (R20.6) runs for a confidential run THEN the system SHALL delete every stage log file of that run from object storage, in every store that holds one.
2. WHEN those log files are deleted THEN the system SHALL clear the log location on the run's `run_stages` rows and keep their timings, outcomes, error classes and cost.
3. WHEN a run is not confidential THEN the system SHALL keep its stage log files.
4. THE system SHALL be the only component that deletes stage log files; other specs' confidential deletions SHALL NOT delete them.
5. THE system SHALL store each stage log at `logs/<run_id>/<stage>.log` and record the store name and key on the stage row; logs of stages and jobs that run in the `verifier` pool SHALL go to the `reports` store, which the repairer's process does not hold, and all other logs to `main`.

**Test:** integration - after `confidential_cleanup` runs for a synthetic confidential run, its log objects are gone from both stores and its `run_stages` rows keep timings and cost with an empty log location; a public run's logs remain; with stubbed owner deletions, no call other than this spec's removes a log object; a `verifying` log is written to `reports` and a `running` log to `main`, both under `logs/<run_id>/`.

### R22: Confidential flag on every job

**User Story:** As a journal editor, I want every job that touches a confidential submission to stay confidential, so that no follow-up job sends its code or text through the public model key or onto the public board.

#### Acceptance Criteria

1. WHEN the enqueue operation creates a job THEN the system SHALL set `confidential` to true when the caller asks for it, when the job's paper has `papers.confidential` true, or when the job's target is a submission target; THE system SHALL NOT let a signed-in caller lower the flag.
2. WHEN the system enqueues a run-derived job THEN it SHALL copy `runs.confidential` of that run onto the job.
3. WHEN a run is opened THEN it SHALL copy the job's `confidential` flag.
4. THE schedule tick, the catch-up, the `target_check` handler and the ecosystem scan SHALL NOT enqueue any job for a submission target or a confidential paper.
5. THE system SHALL reject any change of a job's or a run's `confidential` flag after insert.

**Test:** property-based (Hypothesis) - for generated combinations of caller flag, paper flag, target kind and caller kind, the stored flag is the logical OR and never false when any input is true; integration - every run-derived job of a confidential run is confidential; a tick, a catch-up, a `target_check` and an ecosystem scan over a set containing a submission target and a confidential paper enqueue nothing for them; an update of `jobs.confidential` or `runs.confidential` fails.

### R23: Report and notification jobs

**User Story:** As a lab team member, I want PDFs, digests and failure notices produced by queued jobs, so that they are retried like any other work and nothing depends on a separate long-running process.

#### Acceptance Criteria

1. THE system SHALL offer the job kinds `render_pdf`, `notify`, `notify_digest` and `check_failed_notice`, claimed only by the `verifier` pool and handled by reports.
2. WHEN a run closes `reported` and its PDF rendering is not terminal THEN the system SHALL enqueue one `render_pdf` job for that run.
3. WHEN a schedule tick runs THEN the system SHALL enqueue one `notify_digest` job for each active target that is not a submission target, has a run closed `reported` since the target's last `notify_digest` job, and had no `notify_digest` job within the digest window (`NOTIFY_DIGEST_WINDOW`, default 60 min, reports R15.1).
4. WHEN a run closes `check_failed` THEN the system SHALL enqueue one `check_failed_notice` job with that run's ID.
5. THE system SHALL offer the `verifier` pool's stage handlers one operation to enqueue `notify` for a run, and SHALL keep at most one queued `notify` job at a time.

**Test:** unit and integration - a run closed `reported` with a pending PDF gets one `render_pdf` job and one with a finished PDF gets none; two ticks within the digest window enqueue one `notify_digest` per eligible target, none for a submission target or a target without a new report; a `check_failed` close gives one `check_failed_notice` job; the general and repairer roles cannot claim these kinds; two `notify` requests while one is queued leave one queued job.

### R24: Client access to engine tables

**User Story:** As an operator, I want the panel's database roles limited to what the panel reads, so that a visitor or a signed-in user can never read queue internals or call engine functions.

#### Acceptance Criteria

1. THE system SHALL revoke every privilege of `anon` on `jobs`, `runs`, `run_stages`, `worker_heartbeats` and `worker_status`, and SHALL grant `authenticated` only `SELECT` on them (rows filtered by web-panel's policies) and `EXECUTE` on the enqueue operation.
2. THE view `worker_status` SHALL run with the caller's permissions (`security_invoker`), so row-level security applies.
3. THE system SHALL revoke `EXECUTE` from `PUBLIC`, `anon` and `authenticated` on every function of this spec other than the enqueue operation, and SHALL grant the queue functions only to the three pool roles.

**Test:** integration against a real Postgres with the Supabase roles - as `anon` every select on the five objects fails; as `authenticated` insert, update and delete fail and select is filtered by RLS; as `anon` and `authenticated` calling `engine.claim_job`, `engine.heartbeat` and `engine.enqueue_follow_up` fails.

## Open questions

1. Cost: on-demand code pulses (panel, Crew, submission) do not wait for the night window. - Default applied: claimable at any time (R2.4); product.md promises editors minutes, and the daily run limit (R17) bounds the cost.
2. Product: event-triggered code pulses skip the target's schedule but wait for the next night window, while product.md says affected papers are re-run "without waiting for the schedule". - Default applied: night window (R2.2, R11.4); the event still beats the monthly schedule by weeks and keeps expensive runs off the day queue.
3. Policy: scheduled jobs count against the target owner's daily run limit; operator and demo accounts are exempt. - Default applied: R17 with the owner as requesting account and the exempt list R17.5, so the 30 demo papers always run.
