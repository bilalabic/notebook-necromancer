# Requirements Document: reports

## Introduction

The reporter turns a finished run into a report: the report JSON with the sections Summary, Findings, Environment, Links and Result comparison, its diff against the previous report, a PDF for journals and reviewers, a short notification that says only what changed, the per-run resurrection spec and the data behind the reproducibility badge. This spec also owns the `findings` card schema and table, which link-pulse, repair-loop, the verifier and the reporter write through reports' finding sink, secret masking in every report output, the public labels and wording rules, the `paper_status` view the panel reads, the `notifications` outbox with its message content, the `check_failures` record, and the delivery code run by the job kinds `notify`, `notify_digest` and `check_failed_notice`, which is the only deliverer of outbox rows (Slack incoming webhook, Discord webhook, Telegram Bot API). It implements the `reported` run stage and the job kind `render_pdf`. Code lives in `services/worker` (subpackage `reports`).

Not covered here: link states and recovery (link-pulse); environments, install paths, the `cells` table and the shared secret-pattern list (code-pulse); fixes and fix statuses (repair-loop); claim verdicts (verifier); the final run outcome, its reason code, the run close reason `check_failed`, its retries and the enqueueing of reports' job kinds (scheduler-events); the model adapter, its text facade and key selection (repair-loop); rendering the report page, history, PDF button, badge image and public pages, journal spaces, channel destinations and RLS for panel reads (web-panel). Crew's Telegram bot serves only the development night shift and delivers no product notification.

Tables owned: `reports`, `findings`, `badges`, `notifications`, `check_failures`, `resurrection_specs`, and the view `paper_status`. Reads: `runs` (outcome, reason code, close reason and failure time), `run_stages`, `jobs` (submission reference), `papers`, `artifacts`, `targets`, `journal_spaces`, `channel_destinations` (channel destinations, server-side only), `link_checks`, `environments`, `cells`, fix records, `claim_results` (never `claims`). Files: report PDFs and resurrection spec documents in object storage. Tests cite these requirements as `Covers reports R<n>`; a single criterion is cited as `R<n>.<m>`.

## Glossary

- **Report JSON:** the stored report document; validated against a versioned JSON Schema owned by this spec.
- **Public status label:** the paper-level wording used in every output, derived from the paper state (R13).
- **Paper state:** the outcome of the paper's latest reported `code_pulse` or `full_replication` run (`working`, `repaired`, `unrepairable`, `data_missing`) with its reason code; "Not checked yet" when no such run exists.
- **Report output:** any of the report JSON, the PDF, a notification message, the resurrection spec and the badge data.
- **Previous report:** the most recent earlier report of the same paper that contains the section being compared.

## Requirements

### R1: Report creation

**User Story:** As a lab team member, I want every finished run to produce a stored report, so that each check leaves a record.

#### Acceptance Criteria

1. WHEN a run enters the `reported` stage THEN the reporter SHALL store exactly one row in `reports` for that run with the report JSON, its schema version and the creation time.
2. IF the report JSON does not validate against the report schema THEN the reporter SHALL store no report, mark the reported stage outcome as failed and record the validation errors in the stage log.
3. IF a report already exists for a run THEN the reporter SHALL NOT store a second report for it.
4. IF any write tries to change a stored report's JSON THEN the system SHALL reject the write.
5. WHEN a `link_pulse` run is reported THEN the report SHALL contain the Summary and Links sections, and its Summary SHALL repeat the paper state, reason code and achieved level of the paper's latest code-pulse report with that report's date.

**Test:** integration - seeded synthetic runs of each type produce one schema-valid report; a second reporting attempt and an update attempt are rejected.

### R2: Summary section

**User Story:** As a journal editor, I want a summary at the top, so that I see the state of the paper at a glance.

#### Acceptance Criteria

1. WHEN a `code_pulse` or `full_replication` run is reported THEN the Summary SHALL hold the overall status mapped from the run outcome: `working` <- working, `repairable` <- repaired, `unrepairable` <- unrepairable, `data_missing` <- data_missing, together with the run's reason code from scheduler-events.
2. WHEN a report is stored THEN the Summary SHALL hold the run's `requested_level`, `achieved_level` and the achieved level's label ("Ready to run" or "missing: ..." for 0, "Code runs" for 1, "Replicated on critical cells" for 2, "Fully replicated" for 3).
3. WHEN the achieved level is 0 and the static check found missing items THEN the label SHALL list each missing item after "missing: ".
4. WHEN a report is stored THEN the Summary SHALL hold "changes since the previous report" computed by R10.
5. WHEN the overall status is `repairable` THEN the Summary SHALL state that the fix was tried in the sandbox and that the author's repository was not changed.
6. IF a run's job ended with status `check_failed` THEN the reporter SHALL store no report for that run.
7. WHEN code-pulse recorded a "Current version" result (the default-branch head checked at level 1) for the run THEN the Summary SHALL show it in a separate "Current version" block, and that result SHALL NOT change the overall status.
8. WHEN a report is stored THEN the Summary SHALL show the publication date used and its `publication_date_source` (`journal` or `preprint`), and the revision used with its reason (`no_commit_before_publication` or `revision_source = current` when recorded).

**Test:** unit - for each outcome and level, the Summary holds the mapped status, reason code, level label and change list; a `check_failed` job yields no report; a synthetic head result appears only in the "Current version" block and leaves the status unchanged; the date source and revision reason render.

### R3: Findings card schema

**User Story:** As a researcher, I want each problem shown as a card with its evidence, so that I can understand and check it.

#### Acceptance Criteria

1. THE `findings` schema SHALL define for each card: what broke, why, evidence, before snippet, after snippet, fix status, class (`plumbing` or `scientific`), priority (`high`, `medium` or `low`), the writing stage and the run identifier.
2. IF a stage writes a finding that does not validate against the card schema THEN the `findings` table SHALL reject the write, whichever role or code path wrote it.
3. WHEN a finding carries evidence THEN the evidence SHALL be an excerpt of the recorded error output of at most `REPORT_EVIDENCE_MAX_LINES` lines (default 40, proposal) plus the log location.
4. WHEN a finding has a fix THEN the before and after snippets SHALL be taken from the fix diff with `REPORT_DIFF_CONTEXT_LINES` lines of context (default 3, proposal).
5. WHEN a report is built THEN its Findings section SHALL contain every finding of the run ordered by priority `high`, `medium`, `low`.
6. WHEN the reporter assigns a priority THEN it SHALL use: `high` for a finding that blocks the run, a lost data or code item, or class `scientific`; `medium` for a finding resolved by a `works_in_sandbox` fix; `low` for a non-blocking finding (for example a dead supplementary link).

**Test:** unit - schema validation accepts complete synthetic cards and rejects incomplete ones; `db` - an insert of an invalid card as each stage role is rejected by the table; evidence is truncated to the limit; cards are ordered by priority; synthetic findings of each kind get the stated priority.

### R4: Only sandbox-proven fixes appear as working

**User Story:** As a journal editor, I want only fixes that ran in the sandbox shown as working, so that the report never claims an untried fix.

#### Acceptance Criteria

1. WHEN a finding's fix status is `works_in_sandbox` THEN its card SHALL carry the status text "tried in sandbox, works".
2. IF a finding's fix status is `failed_in_sandbox`, `rejected_scientific_cell` or `rejected_target_constant` THEN its card SHALL show that status with its reason and SHALL NOT carry the text "tried in sandbox, works".
3. IF a fix has no recorded sandbox result THEN the reporter SHALL NOT include it in any report output.

**Test:** property-based (Hypothesis) - for generated sets of fixes, the number of cards carrying "tried in sandbox, works" in every report output equals the number of `works_in_sandbox` fixes.

### R5: Scientific findings

**User Story:** As an author, I want scientific problems flagged to me instead of changed, so that the science stays mine.

#### Acceptance Criteria

1. WHEN a finding's class is `scientific` THEN its card SHALL carry the label "needs the author's attention".
2. IF a finding's class is `scientific` THEN its card SHALL have no after snippet.
3. WHEN the run outcome is `unrepairable` because the only possible fix touches a `scientific` cell THEN the report SHALL contain a `scientific` card naming the cell by its `cells` identifier and notebook path.

**Test:** unit - synthetic scientific findings render with the label and without an after snippet.

### R6: Environment section

**User Story:** As a researcher, I want the working package versions as copyable text, so that I can rebuild the environment myself.

#### Acceptance Criteria

1. WHEN the run executed at achieved level 1 or higher THEN the Environment section SHALL list the Python version and every package of the environment's lock file as one `name==version` line per package in a single copyable text block.
2. WHEN a report is stored THEN the Environment section SHALL name the install path that worked: `pinned_to_publication_date`, `unpinned` or `repaired`.
3. IF the run never executed successfully at level 1 or higher THEN the Environment section SHALL state "no verified environment" and list no packages as working.

**Test:** unit - a synthetic lock file renders as `name==version` lines; a failed run renders "no verified environment".

### R7: Links section

**User Story:** As a university repository librarian, I want dead links and their new addresses listed, so that I can fix the record.

#### Acceptance Criteria

1. WHEN a report is stored THEN the Links section SHALL list every checked artifact link with its state `alive`, `dead`, `recovered` or `could_not_check`.
2. WHEN a link is `recovered` THEN the section SHALL show the original address, the new address and its source (`wayback`, `zenodo`, `figshare` or `software_heritage`).
3. THE Links section SHALL list `dead` and `could_not_check` links in separate groups.
4. IF a link is `could_not_check` because an external service or archive was down THEN the section SHALL name the service and the time of the failed check.
5. IF the resolver recorded "code link not found" for the paper THEN the Links section SHALL state "code link not found".

**Test:** unit - synthetic link checks of all four states render in their groups, with recovery sources and named outages.

### R8: Result comparison section

**User Story:** As a reviewer, I want to see which figures and tables matched the paper, with the confidence of each verdict, so that I know how much to trust it.

#### Acceptance Criteria

1. WHEN a report is stored THEN the Result comparison section SHALL list each claim result from `claim_results` with the claim, its table or figure, the verdict, the paper value, the produced value and the tolerance for numeric claims.
2. WHEN a claim result is a figure comparison THEN its row SHALL carry the label "low confidence".
3. WHEN a claim result is qualitative THEN its row SHALL carry the label "LLM assessment, low confidence" and the note that a human makes the final call.
4. WHEN a claim result has reason `budget_exceeded` THEN its row SHALL show "could not be checked" with the text "level 2 exceeded its time or download budget".
5. THE reporter SHALL read claim data only from `claim_results` and SHALL NOT query `claims`.
6. WHEN a numeric claim result is shown THEN its row SHALL show the partial factor stored in the result.

**Test:** unit - synthetic claim results render with verdicts, confidence labels, partial factors and the budget text; an import and query test shows the reporter never references `claims`.

### R9: Data missing reports

**User Story:** As a journal editor, I want lost data reported as its own finding, so that "data missing" is never hidden or turned into a success.

#### Acceptance Criteria

1. WHEN the run outcome is `data_missing` THEN the report SHALL contain a finding card per lost data or code item naming the item, its original address and each archive searched with its result.
2. IF an archive search for a lost item could not be checked THEN that card SHALL state that the archive could not be checked.
3. IF the overall status is `data_missing` THEN no report output SHALL contain the verdict `replicated` or `partial`, the labels "Replicated on critical cells", "Fully replicated", "Reproducible" or "Reproducible with a tested fix".
4. IF a report JSON with overall status `data_missing` contains a claim verdict `replicated` or `partial` THEN schema validation SHALL fail.

**Test:** property-based (Hypothesis) - for generated runs with outcome `data_missing` and arbitrary claim results, no rendered output (JSON, PDF text, notification, badge data) contains the listed verdicts or labels.

### R10: Diff against the previous report

**User Story:** As a lab team member, I want to see what changed since the last report, so that I only read what is new.

#### Acceptance Criteria

1. WHEN a report is stored THEN the reporter SHALL compute its diff against the previous report: overall status change, achieved level change, findings added and resolved (by finding key), link state changes (by URL), claim verdict changes (by claim) and package version changes (by package name).
2. IF no previous report exists THEN the diff SHALL be marked `first_report`.
3. THE diff of a report with itself SHALL be empty.
4. THE items added in diff(a, b) SHALL equal the items removed in diff(b, a).
5. THE diff SHALL be independent of the order of findings, links, claims and packages inside each report.

**Test:** property-based (Hypothesis) - for generated report pairs, diff(r, r) is empty, diff(a, b) mirrors diff(b, a) and shuffling list order does not change the diff.

### R11: Report text and error summaries from the small model

**User Story:** As a researcher, I want short readable summaries, so that I understand a finding without reading the raw log, while the facts stay exact.

#### Acceptance Criteria

1. WHEN the reporter writes summary prose or a finding's "why" text THEN it SHALL request it from the small model (`OPENAI_MODEL_EXTRACT`) through repair-loop's model text facade, which takes the job's `confidential` flag from the stage context.
2. IF generated text contains a number, status, verdict, level label, package version or URL that is not in the structured input of that text THEN the reporter SHALL discard the generated text and use the deterministic template text.
3. IF generated text contains a phrase from the banned-phrase list of R13 THEN the reporter SHALL discard it and use the deterministic template text.
4. IF the model call fails or is refused (deferred by the quota guard, or no key available) THEN the reporter SHALL store the report with the deterministic template text.
5. THE generated text SHALL never set or change a status, fix status, verdict or level stored in the report JSON.
6. WHEN the reporter makes a model call THEN the call SHALL store metadata and token counts only in `model_calls`, never prompt or response text (D33).

**Test:** unit - a faked facade returning text with a changed verdict, an extra number or a banned phrase, or a refusal, leads to the template text; the structured fields are identical in all cases; reporter `model_calls` rows hold no prompt or response text.

### R12: Secret masking

**User Story:** As an author, I want any key found in my notebook masked, so that the report never leaks a secret.

#### Acceptance Criteria

1. WHEN a report output is written THEN the reporter SHALL replace every match of code-pulse's shared secret-pattern list (the same list used to mask stored logs) with `***` followed by the key type.
2. WHEN a report output is written THEN the reporter SHALL replace every occurrence of the value of each configured engine secret environment variable with `***`.
3. IF masking cannot be applied to a text field THEN the reporter SHALL drop that field's content and record the field name in the stage log.

**Test:** property-based (Hypothesis) - synthetic keys generated from each entry of code-pulse's shared pattern list, embedded in generated evidence, snippets and log excerpts, never appear unmasked in the JSON, PDF text, notification or resurrection spec.

### R13: Public wording and public status labels

**User Story:** As an author, I want public outputs worded without blame, so that the board does not read as a judgement on my science.

#### Acceptance Criteria

1. THE reporter SHALL derive the public status label from the paper state, verbatim: working -> "Reproducible", repaired -> "Reproducible with a tested fix", data_missing -> "Code or data unavailable", unrepairable -> "Not automatically repairable", no completed check -> "Not checked yet".
2. THE reporter SHALL NOT use "dead" as a paper or notebook status in any report output; "dead" is used only as a link state.
3. WHEN text is generated for a report output THEN the reporter SHALL check it against a configurable banned-phrase list (default, proposal: "the paper is wrong", "papers are wrong", "fraud", "fake").
4. THE aggregate text about non-running code in board and notification templates SHALL come only from templates worded "N of M notebooks do not run" or "most of the code does not run".
5. WHEN a paper state is shown in any report output THEN its reason code (scheduler-events' list) SHALL be shown with it, except for `working`, which has none.

**Test:** unit - each paper state maps to its label verbatim and carries its reason code; generated outputs for all states contain no banned phrase and no paper-level "dead"; every aggregate template string matches one of the two allowed wordings.

### R14: PDF

**User Story:** As a journal editor, I want a PDF of the report, so that I can send it to reviewers.

#### Acceptance Criteria

1. WHEN a report is stored THEN the reporter SHALL render a PDF containing the paper identifiers, the report date, the five sections present in the report JSON, the public status label with its reason code and the achieved level label.
2. WHEN the PDF is rendered THEN the reporter SHALL store it in object storage at a non-public location and record its location in the `reports` row.
3. IF PDF rendering fails THEN the reporter SHALL keep the stored report, record the failure in the stage log, leave the PDF location empty and retry up to `REPORT_PDF_MAX_ATTEMPTS` (default 3, proposal).
4. WHEN PDF rendering has failed `REPORT_PDF_MAX_ATTEMPTS` times THEN the reporter SHALL set the report's PDF state to `failed` (terminal) and make no further attempt; the report page then shows the PDF as unavailable (web-panel R12.4).
5. WHEN PDF rendering succeeds THEN the reporter SHALL set the report's PDF state to `done` (terminal).

**Test:** integration - a synthetic report renders to a PDF whose extracted text contains every section heading, the label and the reason code; the object is not readable without credentials; a renderer faked to always fail is called exactly 3 times and leaves PDF state `failed` with an empty location.

### R15: Notification messages

**User Story:** As a lab team member, I want a short message only when something changed, so that I am not flooded.

#### Acceptance Criteria

1. WHEN a `notify_digest` job runs for a non-confidential target (scheduler-events' tick enqueues one per target every `NOTIFY_DIGEST_WINDOW`, default 60 minutes, proposal) and reports of the target's papers have unsent changes THEN the reporter SHALL create at most one notification for that target per window covering all those changes.
2. WHEN a notification is created THEN its text SHALL state only non-zero counts of changes (links died, links recovered, notebooks broke, fixes ready, data missing, verdict changes), for example "Since last week, 2 links died and 1 notebook broke; a fix is ready.", plus a link to the panel.
3. IF the diffs since the last notification are empty THEN the reporter SHALL create no notification.
4. WHEN a notification is created THEN its text SHALL be at most `NOTIFY_MAX_CHARS` characters (default 500, proposal).
5. WHEN a notification is created THEN it SHALL be built from the diffs by a deterministic template.
6. IF a job ended with status `check_failed` THEN the reporter SHALL create no change notification for it.
7. WHEN a confidential report is stored THEN the reporter SHALL create its notification at once, without the digest window, and request a `notify` job for it.
8. WHEN a `check_failed_notice` job runs for a run that scheduler-events closed `check_failed` after its retries THEN the reporter SHALL record one `check_failures` row for that run and, if the run is confidential, create one `notifications` row to the journal space's channel with the text "Check failed for submission <submission reference> on <date>." and no other content; the reporter is the only writer of that row and of `check_failures`, and scheduler-events enqueues the job and writes neither.

**Test:** property-based (Hypothesis) - for generated diffs, the message lists exactly the non-zero counts, no notification is created for empty diffs or `check_failed` jobs and the text stays within the length limit; integration - a confidential report notifies immediately, a `check_failed_notice` job for a confidential run yields exactly one "Check failed" row and a second run of the same job yields none; `db` - `necro_scheduler` has no privilege on `notifications` or `check_failures`.

### R16: Notification outbox lifecycle and delivery

**User Story:** As a lab team member, I want the message delivered once to the channel I chose, so that I see it where I work.

#### Acceptance Criteria

1. WHEN a notification is created THEN the reporter SHALL store one `notifications` row per target or journal space, channel and change set with the channel type (`slack`, `telegram` or `discord`), a reference to the destination stored on the target or journal space, the message body, status `pending` and an idempotency key.
2. WHEN a notification row is stored THEN its body SHALL be formatted for its channel: Slack message text with the panel link as `<url|label>`, Telegram message text with the bare panel URL, Discord message content with the bare panel URL.
3. WHEN a delivery job claims a `pending` row THEN the row SHALL move to `delivering` with that job's identifier and a claim expiry, and a second claim on the same row SHALL fail until that expiry has passed.
4. WHEN a delivery succeeds THEN the row's status SHALL become `delivered` with the delivery time.
5. IF delivery fails with a network or channel-service error THEN the delivery job SHALL record the attempt and defer itself with exponential backoff up to `NOTIFY_MAX_ATTEMPTS` (default 5, proposal), and then write status `failed` with the last error.
6. IF a row with the same idempotency key is already `delivered` THEN no delivery job SHALL deliver it again.
7. THE reports delivery code in `services/worker`, run only by the job kinds `notify`, `notify_digest` and `check_failed_notice`, SHALL be the only component that delivers `notifications` rows: a Slack row is POSTed as JSON `{"text": ...}` to the destination's Slack incoming webhook URL; a Discord row is POSTed as JSON `{"content": ...}` to the destination's Discord webhook URL; a Telegram row is sent with the Telegram Bot API `sendMessage` method using the token from `TELEGRAM_BOT_TOKEN` and the destination's chat ID.
8. THE delivery code SHALL read webhook URLs, chat IDs and `TELEGRAM_BOT_TOKEN` only at send time, SHALL register the token and the webhook URL as secret values for log masking before each request, and SHALL write none of them into `notifications`, logs or error texts.
9. IF `TELEGRAM_BOT_TOKEN` is empty THEN the delivery code SHALL mark Telegram rows `failed` with error `telegram_token_missing` and make no request.

**Test:** integration - with two concurrent delivery jobs and faked Slack, Telegram and Discord endpoints, each pending row is claimed by exactly one job, delivered once with its channel's request format, failures defer with backoff and end as `failed`, duplicates are not resent; synthetic webhook URLs and a synthetic token never appear in rows, stored errors or captured logs, including `core.http` retry logs; an empty token gives `telegram_token_missing`.

### R17: Confidential reports

**User Story:** As a journal editor, I want confidential submission reports to reach only me, so that unpublished work stays private.

#### Acceptance Criteria

1. WHEN a run's job has `confidential` = true THEN the reporter SHALL store the report with `confidential` = true.
2. IF a report is confidential THEN the reporter SHALL produce no badge data and no public status label for it.
3. IF a report is confidential THEN its notification SHALL go only to the notification channel of its journal space (owned by web-panel) and its text SHALL contain no code snippet, error output or claim value.
4. WHEN a confidential run's code is deleted by code-pulse THEN the stored report and PDF SHALL remain.
5. WHEN the `confidential_cleanup` job runs for a confidential run (enqueued by scheduler-events once the report JSON is stored, PDF rendering is terminal and `recipe_learning` is terminal) THEN the reporter SHALL delete every `findings` row of that run, whichever stage wrote it, leaving the report JSON as the record.

**Test:** integration - a synthetic confidential run produces a confidential report, no badge data and a notification with counts and a link only; before `confidential_cleanup` runs its `findings` rows remain; after it runs, the run has no `findings` rows and its report JSON still holds every card.

### R18: Resurrection spec

**User Story:** As a maintainer, I want each run recorded as a Kiro-style spec, so that the resurrection can be followed step by step.

#### Acceptance Criteria

1. WHEN a `code_pulse` or `full_replication` run is reported THEN the reporter SHALL store a resurrection spec of three documents: requirements (the paper's claims with their verdicts), design (the environment and fix plan, including Python version and install path) and tasks (one entry per individual repair with its fix status).
2. WHEN a resurrection spec is stored THEN it SHALL be recorded in `resurrection_specs` with the run identifier and the object-storage location.
3. THE `resurrection_specs` table and its object-storage location SHALL grant no access to the repairer's role or credentials.
4. IF a run had no repairs THEN the tasks document SHALL state "no repairs".
5. THE reporter SHALL write the resurrection spec once, when the run is reported, and SHALL reject later updates to it.
6. WHEN a resurrection spec is stored THEN the run's report JSON SHALL hold its identifier, which the report page uses for its link.

**Test:** integration and migration/RLS test - a synthetic repaired run yields three documents referenced from its report JSON; an update attempt is rejected; the repairer's role gets a permission error on the table and its credentials are denied on the storage location.

### R19: Badge data

**User Story:** As an author, I want a badge that states my paper's reproducibility status with its date, so that readers can see it in my README.

#### Acceptance Criteria

1. WHEN a non-confidential `code_pulse` or `full_replication` report is stored THEN the reporter SHALL store badge data for the paper: badge text, achieved level label, check date, report identifier, issuer ("Notebook Necromancer, Ilynt Labs") and the criteria page path.
2. WHEN badge data is stored THEN the badge text SHALL be "Necromancer: " followed by the public status label of R13.1, and the check date SHALL be the date of the run that produced that label.
3. IF a paper has no reported non-confidential `code_pulse` or `full_replication` run THEN the reporter SHALL store no badge row for it, and web-panel SHALL render the badge "Necromancer: Not checked yet" with no check date from the absence of that row (web-panel R14.5).
4. WHEN badge data is stored THEN it SHALL replace the paper's previous badge data and keep the earlier report's data unchanged.
5. IF a job ended with status `check_failed` THEN the reporter SHALL leave the paper's badge data unchanged.

**Test:** unit - each paper state yields "Necromancer: <label>" with the producing run's date; a link-pulse-only paper and a confidential report yield no badge row (web-panel's badge test covers the rendered "Not checked yet"); a `data_missing` report never yields "Reproducible"; a `check_failed` job leaves the previous badge data unchanged.

### R20: Access to reports by engine roles

**User Story:** As a maintainer, I want the repairer kept away from reports, so that the paper values shown in Result comparison cannot reach it.

#### Acceptance Criteria

1. THE migration SHALL grant no privileges on `reports`, `notifications` and `resurrection_specs` to the repairer's role.
2. IF the repairer's role queries `reports` THEN the database SHALL return a permission error.
3. THE reporter's role SHALL hold no privileges on `claims`; its privileges on `claim_results` come from the verifier's migration (verifier R17).
4. THE migrations SHALL revoke every privilege on `reports`, `findings`, `badges`, `resurrection_specs` and `paper_status` from `anon` and `authenticated`, grant `authenticated` only `select` on them, and revoke `execute` from `public`, `anon` and `authenticated` on every function they create.

**Test:** migration/RLS test - against a local Supabase, the repairer's role is denied on the three tables, the reporter's role is denied on `claims`, `anon` is denied on the five relations, `authenticated` can select but not insert, update or delete them, and neither can execute reports' functions.

### R21: Current paper status and failed checks

**User Story:** As a researcher, I want the paper's current state and the date of a failed check shown together, so that an engine failure never looks like a change in my paper.

#### Acceptance Criteria

1. THE migration SHALL create the view `paper_status` with, per paper: the paper state, its reason code, the public status label, the date of the run that produced the label, the latest report identifier and `last_check_failed_at`.
2. WHEN a paper has a run that scheduler-events closed `check_failed` with a failure time later than the check date of the paper's latest report THEN `paper_status.last_check_failed_at` SHALL hold the newest such failure time, and the report page and board SHALL show "Last check failed on <date>" next to the unchanged label (web-panel).
3. WHEN a report is stored whose check date is later than the failure time of every `check_failed` run of the paper THEN `paper_status.last_check_failed_at` SHALL be empty.
4. IF a paper has no reported `code_pulse` or `full_replication` run THEN `paper_status` SHALL show the label "Not checked yet".
5. THE `paper_status` view SHALL expose no confidential paper to `anon` or to users who are not editors of its journal space.

**Test:** migration/RLS test - with seeded reports and `check_failed` runs in both orders, `last_check_failed_at` is set or empty as stated and the label stays the previous one; a paper with no check shows "Not checked yet"; `anon` sees no confidential row.

## Open questions

None. The owner decisions and the cross-spec decisions settle labels, badge text and the notification path (job kinds `notify`, `notify_digest` and `check_failed_notice`, no long-running notifier process); finding priority (R3.6) and the digest window (R15.1, R15.7) are engineering choices written as criteria.
