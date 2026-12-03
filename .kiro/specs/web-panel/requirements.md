# Requirements Document: web-panel

## Introduction

The web panel is the product's face: landing page, sign-in, adding targets with check frequency and notification channel, the pulse board, the report page with history and PDF download, the run timeline, the badge and the paper's public health page with its "Request removal" control, the operator's removal review, and the journal editor space. It also owns Supabase Auth, the `users` and `targets` tables and the RLS policies for every panel read. It implements no run stage: it reads and writes Supabase and enqueues jobs through the enqueue interface, and never runs engine code. Code lives in `apps/web` (Next.js App Router, React, TypeScript strict, Tailwind CSS, shadcn/ui, deployed on Vercel) and `supabase/` (Auth configuration, migrations, policies); the visual design is "Archive after hours", specified in `DESIGN.md` at the repo root (tokens, type, motion, components) with its rule sheet in `.kiro/steering/design.md`. The screens, components and design tokens already exist in `apps/web` on fixtures (`lib/demo/`); the plan wires them to Supabase and does not rebuild them.

Not covered here: resolving targets into papers, institution search results, sub-unit author matching and notebook URL normalization (resolver); the job queue, the job kinds, schedules, the enqueue interface, the daily run limit, the reason-code list, `check_failed` jobs and their retries, the worker heartbeat and its staleness threshold, and OJS submission intake, including linking each intake submission to a journal space (scheduler-events); report content, public status labels, badge data, `paper_status`, PDF rendering, the resurrection spec, the `notifications` outbox and the engine notifier that delivers it (reports); the revision choice, the "Current version" result and `publication_date_source` (code-pulse and resolver); claim verdicts (verifier); stage records and logs (code-pulse, scheduler-events).

Tables owned: `users` (including `is_operator`), `targets` (including `targets.active`, default true; no due-time columns, since schedules live in scheduler-events' `target_schedules`), `subunit_approvals`, `removal_requests`, `journal_spaces` (editor accounts and the notification channel per space), and the server-only channel destinations of targets and journal spaces. Writers of `targets`: the panel, and scheduler-events, which inserts the `targets` row for a journal intake with the journal space's editor as owner. Reads (through RLS): `papers`, `artifacts`, `runs`, `run_stages`, `jobs` (owned by scheduler-events; only jobs of the user's own targets), `reports`, `paper_status`, `findings`, `resurrection_specs`, the resolver's `institution_candidates`, sub-unit candidate lists and `authorships`, and the worker heartbeat record; never `claims` or `claim_results` (the claim table is rendered from the report JSON). Writes: `targets`, `users`, `subunit_approvals`, `removal_requests`, `journal_spaces` and `resolve_target`, `institution_search`, `code_pulse` and `full_replication` job requests through the enqueue interface; the panel never calls the resolver synchronously. Tests cite these requirements as `Covers web-panel R<n>`; a single criterion is cited as `R<n>.<m>`. Web tests run with Playwright against a seeded local Supabase with synthetic data and faked OAuth providers.

## Glossary

- **Public paper:** a paper that is not confidential and has no accepted or author-verified removal request in `removal_requests`. Demo papers are public papers.
- **Public status label:** the label from reports (`paper_status`), used verbatim: "Reproducible", "Reproducible with a tested fix", "Code or data unavailable", "Not automatically repairable", "Not checked yet".
- **Journal space:** a group of confidential targets and runs that scheduler-events' submission intake links to the space, visible only to its editor accounts.
- **Enqueue interface:** the database function `public.enqueue_job` owned by scheduler-events that creates a job and returns `job_id`, `status` (`queued` or `refused`), `reason` (for example `daily_limit`, `forbidden`, `private_key_missing`) and `earliest_run_at`, or a validation error naming the field.
- **Notebook URL:** a Kaggle notebook URL, a Colab notebook URL or a GitHub URL of an `.ipynb` file (blob, raw, nbviewer or Colab-GitHub form).
- **Operator:** an account with `users.is_operator` = true, set only by a migration or the service role, never from the panel.

## Requirements

### R1: Landing page

**User Story:** As a public visitor, I want to paste a paper, notebook or ORCID and see the public board, so that I understand the product in one visit.

#### Acceptance Criteria

1. WHEN a visitor opens `/` THEN the panel SHALL render a link box labeled "Paste a paper, notebook or ORCID".
2. WHEN a visitor submits the link box THEN the panel SHALL classify the input as a DOI, an arXiv ID, an ORCID iD (with a valid checksum) or a notebook URL.
3. IF the input matches none of these formats THEN the panel SHALL show an inline error naming the accepted formats and create no target.
4. WHEN a classified input identifies a public paper THEN the panel SHALL open that paper's public health page.
5. WHEN a classified input does not identify a public paper THEN the panel SHALL open sign-in and, after sign-in, the add-target page prefilled with the input.
6. WHEN `/` is rendered THEN it SHALL show a slice of the public pulse board of at most `LANDING_BOARD_ROWS` rows (default 10, proposal) and a counter of public papers that refreshes every `LANDING_COUNTER_REFRESH` (default 30 s, proposal) without a page reload.
7. WHEN `/` is rendered THEN it SHALL show a "how it works" section of three steps: link pulse, code pulse and result verification.
8. WHEN `/` is rendered THEN it SHALL show, next to the counter of public papers (R1.6), the two counters of R10.11, "notebooks re-run this week" and "tested fixes".

**Test:** Playwright - each input class routes as specified, invalid input shows the error, the board slice and the three counters render, and the public-papers counter updates after a seeded insert.

### R2: Sign-in

**User Story:** As a researcher, I want to sign in with ORCID, GitHub, Google or an email link, so that I can use the account I already have.

#### Acceptance Criteria

1. WHEN a visitor opens `/sign-in` THEN the panel SHALL show buttons for ORCID, GitHub, Google and a one-time email link.
2. WHEN a visitor completes GitHub or Google OAuth or opens a valid one-time email link THEN the panel SHALL create a Supabase Auth session and a `users` row recording the sign-in method.
3. WHEN a visitor completes ORCID OAuth with an iD linked to an existing account THEN the panel SHALL sign them in to that account.
4. WHEN a visitor completes ORCID OAuth with an iD linked to no account THEN the panel SHALL create an account with that iD stored as its verified ORCID.
5. IF a one-time email link is expired or already used THEN the panel SHALL show "This link has expired" and create no session.
6. WHEN a signed-out visitor opens a page that requires an account THEN the panel SHALL redirect to `/sign-in` and return to the requested page after sign-in.
7. WHEN the ORCID button is used THEN a server-side route SHALL run the ORCID OAuth flow, verify the returned iD and issue a Supabase Auth session for the account linked to that iD; the ORCID client secret SHALL never reach the browser.

**Test:** Playwright - with faked OAuth providers (including a faked ORCID authorization server) and a local mail catcher, each method creates a session and the expected `users` row; expired links are refused; a build scan finds no ORCID client secret in `.next/static`.

### R3: Linking ORCID to an account

**User Story:** As a researcher who signed in with GitHub, I want to link my ORCID later, so that my papers are recognized.

#### Acceptance Criteria

1. WHEN a signed-in user completes the ORCID OAuth flow from account settings THEN the panel SHALL store the verified iD in `users.orcid`.
2. IF the iD is already linked to another account THEN the panel SHALL show "This ORCID iD is linked to another account" and leave both accounts unchanged.
3. THE `users` table SHALL enforce that one ORCID iD is linked to at most one account.
4. WHEN a user's ORCID is linked and the user has no Person target for that iD THEN the add-target page SHALL offer a Person target prefilled with the iD.

**Test:** Playwright and migration test - linking stores the iD, a duplicate link is refused by the UI and by a unique constraint, and the prefilled Person target is offered.

### R4: Accounts, targets and RLS

**User Story:** As a lab team member, I want my targets visible only to me, so that what I monitor stays private.

#### Acceptance Criteria

1. THE migration SHALL create `users` (account, sign-in method, linked ORCID, `is_operator`) and `targets` (owner, type, identifier, sub-unit selection, check frequencies, notification channel type, journal space, `active` boolean) with RLS enabled.
2. IF a signed-in user selects, updates or deletes a `targets` row owned by another user THEN the database SHALL return no row or a permission error.
3. IF the `anon` role selects `users` or `targets` THEN the database SHALL return no row.
4. WHEN a signed-in user reads `papers`, `runs`, `run_stages`, `reports` or `findings` THEN RLS SHALL return only rows linked to that user's targets, rows of public papers, and confidential rows of journal spaces where the user is an editor.
5. THE panel SHALL hold no SELECT policy on `claims` or `claim_results` for `anon` or `authenticated`.
6. WHEN a `targets` row is inserted without a value for `active` THEN the database SHALL store `active` = true.
7. THE `targets` table SHALL have no next-due or last-run time columns.
8. WHEN a signed-in user reads `jobs` THEN RLS SHALL return only jobs of that user's own targets (and of journal spaces where the user is an editor).
9. IF an `authenticated` user updates `users.is_operator` THEN the database SHALL reject the write.
10. IF the `anon` role selects, inserts, updates or deletes rows of `users`, `targets`, `journal_spaces`, `journal_space_editors`, `channel_destinations`, `subunit_approvals` or `removal_requests` THEN the database SHALL return a permission error.
11. IF a signed-in user inserts a `targets` row with another user as owner, with a journal space, with a submission ID or with a channel destination that user does not own THEN the database SHALL reject the insert.

**Test:** migration/RLS test - with two seeded users, an editor, an operator and `anon`, every read and write returns exactly the rows listed; an insert without `active` stores true; a schema check finds no due-time columns on `targets`; each user's `jobs` read returns only jobs of their targets; a self-promotion to operator is rejected; every `anon` access to a panel table fails with a permission error; each forbidden `targets` insert is rejected.

### R5: Server-only service role key

**User Story:** As a maintainer, I want the Supabase service role key kept on the server, so that no browser can bypass RLS.

#### Acceptance Criteria

1. THE browser bundle SHALL contain only the Supabase URL and the anon key as Supabase settings.
2. WHEN `next build` runs with a synthetic service role key THEN no file under `.next/static` SHALL contain that key's value or the name `SUPABASE_SERVICE_ROLE_KEY`.
3. THE panel SHALL read the service role key only in server-only modules.

**Test:** build test - after `npm --prefix apps/web run build` with a synthetic key, a scan of `.next/static` finds neither the value nor the variable name.

### R6: Adding a paper or a person

**User Story:** As a researcher, I want to add a paper or a person, so that their code and data are monitored.

#### Acceptance Criteria

1. WHEN a signed-in user opens the add-target page THEN the panel SHALL show the tabs Paper, Person, Institution and Sub-unit.
2. WHEN a user submits a DOI or arXiv ID on the Paper tab THEN the panel SHALL create a `targets` row of type `paper` and enqueue a `resolve_target` job.
3. WHEN a user submits a notebook URL on the Paper tab THEN the panel SHALL create a `targets` row of type `paper` with the URL as its notebook and enqueue a `resolve_target` job, also when no paper is known for that notebook.
4. WHEN a user submits an ORCID iD or a GitHub profile URL on the Person tab THEN the panel SHALL create a `targets` row of type `person` and enqueue a `resolve_target` job.
5. IF the identifier fails format validation THEN the panel SHALL show an inline error and create no target.
6. IF the user already has a target with the same type and identifier THEN the panel SHALL show "Already monitored" and create no second target.
7. WHEN a target is created THEN the panel SHALL list it with the state of its `resolve_target` job read from `jobs` and show its papers as the resolver adds them.

**Test:** Playwright - each tab input (including each notebook URL form) creates the expected `targets` row and one `resolve_target` job; invalid and duplicate inputs create none.

### R7: Adding an institution or a sub-unit

**User Story:** As a university repository librarian, I want to monitor an institution or only one faculty, department or lab, so that I watch exactly my unit.

#### Acceptance Criteria

1. WHEN a user enters an institution name or ROR ID on the Institution or Sub-unit tab THEN the panel SHALL enqueue an `institution_search` job and list the candidates the resolver writes to its `institution_candidates` table for that job.
2. WHEN a user selects an institution on the Institution tab THEN the panel SHALL create a `targets` row of type `institution` with the ROR ID.
3. WHEN a user selects an institution on the Sub-unit tab THEN the panel SHALL enqueue a second `institution_search` job with that institution's ROR ID and list the faculties, departments and labs the resolver writes to `institution_candidates` for that job, letting the user select one or more.
4. WHEN the selected sub-unit has a ROR ID THEN the panel SHALL create a `targets` row of type `sub_unit` with that ROR ID.
5. WHEN the selected or typed sub-unit has no ROR ID THEN the panel SHALL show the matched author list written by the resolver on an approval screen with Approve and Reject buttons.
6. WHEN the user approves the matched author list THEN the panel SHALL store the approval with time and user in `subunit_approvals` and enqueue a `resolve_target` job for the target.
7. IF the user rejects the matched author list THEN the panel SHALL set `targets.active` to false and enqueue no check for the target.
8. THE panel SHALL ask for the approval of a sub-unit's author list only once per target.
9. THE panel SHALL make no synchronous call to the resolver; institution candidates and author lists are read only from the resolver's tables.
10. THE approval screen SHALL offer approval or rejection of the whole matched list only, with no per-author edit control.

**Test:** Playwright - with seeded `institution_candidates` rows for an `institution_search` job, institution and ROR sub-unit targets are created; a non-ROR sub-unit's approval creates one `subunit_approvals` row and one `resolve_target` job, and a rejection sets `active` = false; a second `institution_search` job by ROR ID is enqueued when an institution is picked on the Sub-unit tab; the approval screen has exactly two decision controls; a network capture shows no request from the panel to a resolver endpoint.

### R8: Check frequency, verification level and notification channel

**User Story:** As a lab team member, I want to choose how often checks run, how deep a check goes and where messages go, so that monitoring fits my team.

#### Acceptance Criteria

1. WHEN a target is created without a chosen frequency THEN the panel SHALL store link pulse `weekly` and code pulse `monthly`.
2. WHEN a user edits a target's frequency THEN the panel SHALL offer only the values of a configurable list (default, proposal: link pulse daily, weekly, monthly; code pulse weekly, monthly, quarterly).
3. WHEN a user requests full replication for a paper THEN the panel SHALL enqueue a `full_replication` job (level 3, night queue) and show it as "queued".
4. THE panel SHALL schedule no `full_replication` run without a user request.
5. WHEN a user chooses a notification channel THEN the panel SHALL offer Slack, Telegram, Discord or None, and for Slack, Telegram and Discord ask for the matching destination: a Slack incoming webhook URL, a Telegram chat ID or a Discord webhook URL. None means the target gets no notifications.
6. WHEN a stored channel destination is rendered THEN the panel SHALL show only its last 4 characters.
7. WHEN a user requests a critical-cell check for a paper THEN the panel SHALL enqueue a `code_pulse` job with `requested_level` 2 and show it as "queued".
8. WHEN a channel destination is saved THEN the panel SHALL validate its form (Slack URL on `hooks.slack.com`, Discord URL on `discord.com/api/webhooks`, Telegram chat ID as an optionally negative integer) and store it in a table readable only by the service role and the engine's notifier, never by `anon` or `authenticated`.
9. WHEN a user chooses None THEN the panel SHALL store no channel and no destination for the target and delete any destination stored for it earlier; a target created without a channel choice SHALL also have none.

**Test:** Playwright and RLS test - default frequencies are stored, only listed values are accepted, a full replication request and a level-2 request each create one job with the stated level, invalid destinations are refused, a saved destination renders masked and is unreadable for `authenticated`, and choosing None leaves `channel` and `destination_id` null with the earlier destination row deleted.

### R9: Pulse board

**User Story:** As a researcher replicating a paper, I want a board of monitored papers, so that I see which work and which await repair.

#### Acceptance Criteria

1. WHEN a signed-in user opens the board THEN the panel SHALL list every paper of the user's targets with a mini pulse line, the public status label with its reason code, the last check time and the open findings count.
2. WHEN a row is rendered THEN its mini pulse line SHALL show the paper's last `BOARD_PULSE_POINTS` report states (default 12, proposal), drawn as a pulse for "Reproducible" and "Reproducible with a tested fix", as a flatline for "Not automatically repairable" and "Code or data unavailable", and as a gap for a `check_failed` job.
3. WHEN a row is rendered THEN its open findings count SHALL equal the number of findings in the paper's latest report.
4. WHEN a user applies a filter on status, target, verification level or open findings THEN the board SHALL show only matching rows.
5. THE board SHALL show the public status label verbatim and never the word "dead" as a paper status.
6. WHEN `paper_status.last_check_failed_at` is set for a paper THEN its row SHALL show "Last check failed on <date>" next to the unchanged label.
7. WHEN a paper has no completed check THEN its row SHALL show "Not checked yet".

**Test:** Playwright - seeded papers of each state, one with a newer `check_failed` job and one never checked, render the listed fields, the verbatim labels and the notes; filters reduce rows to the matching set and no row shows "dead".

### R10: Public board and removal requests

**User Story:** As a public visitor, I want a public board of papers, so that I can see which published code runs today; as an author, I want to remove my paper from it in one click.

#### Acceptance Criteria

1. WHEN anyone opens the public board THEN the panel SHALL list every public paper, demo papers included, with no author pre-approval.
2. IF a paper is confidential THEN it SHALL appear on no public board, public page or badge.
3. WHEN anyone opens a public paper's page THEN it SHALL show a "Request removal" button.
4. WHEN a signed-in user whose verified ORCID matches an ORCID iD in the resolver's `authorships` rows for the paper clicks "Request removal" and confirms THEN the panel SHALL store a `removal_requests` row with status `accepted_author` and the paper SHALL leave the public board, and its public page and badge URL SHALL return HTTP 404 from then on.
5. WHEN any other requester submits "Request removal" THEN the panel SHALL store a `removal_requests` row with status `pending` and the requester's contact e-mail, and the paper SHALL stay public.
6. WHEN an operator opens the removal review page THEN the panel SHALL list `pending` requests with Accept and Reject controls; accepting sets status `accepted_operator` and hides the paper as in R10.4, rejecting sets status `rejected` and keeps the paper public.
7. IF a non-operator opens the removal review page or updates a `removal_requests` status THEN the panel SHALL return HTTP 404 and the database SHALL reject the write.
8. THE public board and public pages SHALL use only neutral wording: the public status labels, "Last check failed on <date>" and "Not checked yet", never "dead", "wrong" or "broken" about a paper.
9. IF one source submits more than `REMOVAL_REQUESTS_PER_DAY` unsigned requests (default 5 per IP address per day, proposal) THEN the panel SHALL store no further request from it that day and show "Too many requests today".
10. IF an `anon` or `authenticated` caller writes `users.orcid` or `users.sign_in_method`, or calls the removal request function directly, THEN the database SHALL reject the call, so that only the server's verified ORCID and session user ID decide `accepted_author`.
11. WHEN anyone opens the public board THEN the panel SHALL show three counters counted from stored data of public papers only: the number of public papers (R1.6), "notebooks re-run this week" (public papers' notebooks with a completed run that ended in the last 7 days) and "tested fixes" (findings with fix status `works_in_sandbox` in the latest report of each public paper); a counter SHALL be 0 when no data matches and SHALL never be a constant, and no confidential or removed paper SHALL count.

**Test:** Playwright and RLS test - seeded public, demo and confidential papers: the public board and `anon` queries return the public and demo papers only; a matching-ORCID author's request hides the paper at once and its page returns 404; another user's request stays `pending` until an operator accepts it; a non-operator's status update is rejected; the sixth unsigned request of the day is refused; a self-written ORCID and a direct RPC call of the removal function are rejected for `anon` and `authenticated`; the three counters equal the seeded counts of public papers, notebooks re-run in the last 7 days and tested fixes, ignore confidential and removed papers, and read 0 on an empty database.

### R11: Report page

**User Story:** As a journal editor, I want the full report in the panel, so that I can review a paper's state and evidence.

#### Acceptance Criteria

1. WHEN a user opens a report THEN the panel SHALL render at the top the pulse line and the public status label with its reason code and the achieved level label.
2. WHEN a report is rendered THEN each finding card SHALL show what broke, why, the evidence, the before/after diff, the fix status, the class and the priority.
3. WHEN a card's fix status is `works_in_sandbox` THEN it SHALL show "tried in sandbox, works".
4. WHEN a card's class is `scientific` THEN it SHALL show "needs the author's attention".
5. WHEN a report is rendered THEN the panel SHALL show the claim table from the report JSON with each verdict, its "low confidence" or "LLM assessment, low confidence" label, the partial factor of numeric claims and "could not be checked" for claims with reason `budget_exceeded`.
6. WHEN a user clicks the environment list's copy button THEN the clipboard SHALL hold the report's `name==version` text.
7. WHEN a report is rendered THEN the Links section SHALL show `dead` and `could_not_check` links in separate groups and name any external service outage.
8. IF a report's overall status is `data_missing` THEN the page SHALL show none of the verdicts `replicated` or `partial` and none of the labels "Replicated on critical cells", "Fully replicated", "Reproducible" or "Reproducible with a tested fix".
9. WHEN a report JSON holds a resurrection spec identifier THEN the page SHALL show a link that opens the run's resurrection spec (requirements, design, tasks) for users who can see the report.
10. WHEN `paper_status.last_check_failed_at` is set for the paper THEN the page SHALL show "Last check failed on <date>" next to the unchanged label.
11. WHEN the report JSON holds a "Current version" result THEN the page SHALL show it in a separate "Current version" block that does not change the label.
12. WHEN a report is rendered THEN the page SHALL show the publication date used with its source ("journal date" or "preprint date" from `publication_date_source`) and the revision note when present.

**Test:** Playwright - seeded report JSON of each state renders every listed element, the copy button yields the package text, the resurrection spec link opens its three documents for the owner, a `data_missing` report shows none of the listed verdicts or labels, a newer `check_failed` job shows the note, and the "Current version" block and the date source render.

### R12: Report history and PDF download

**User Story:** As a journal editor, I want earlier reports and a PDF, so that I can compare checks and send the report to reviewers.

#### Acceptance Criteria

1. WHEN a user opens a paper's report history THEN the panel SHALL list all its reports newest first, each with date, run type, public status label and its "changes since the previous report".
2. WHEN a user clicks the PDF button THEN the panel SHALL check access on the server and return the stored PDF through a time-limited link (default 300 s, proposal).
3. IF a user without access to the report requests its PDF THEN the panel SHALL return HTTP 403.
4. IF a report has no stored PDF THEN the PDF button SHALL be disabled with the text "PDF not available".

**Test:** Playwright - seeded history renders newest first; the PDF link works for the owner, returns 403 for another user and is disabled when no PDF is stored.

### R13: Run timeline

**User Story:** As an operator, I want to follow a run's stages live with logs, duration and cost, so that I can see where time and money go.

#### Acceptance Criteria

1. WHEN a user opens a run THEN the panel SHALL list its stages in the order `queued`, `resolving`, `link_check`, `building_environment`, `running`, `repairing` (only when present), `verifying`, `reported` with each stage's state.
2. WHEN a stage record is written or updated THEN the open timeline SHALL show the change within `TIMELINE_REFRESH` (default 5 s, proposal) without a page reload.
3. WHEN a completed stage is shown THEN the panel SHALL show its duration and cost as recorded.
4. WHEN a user expands a stage THEN the panel SHALL show the last `TIMELINE_LOG_LINES` lines of its stored log (default 500, proposal) and a link to the full log.
5. WHEN a run is shown THEN the panel SHALL show its total duration and total cost.
6. IF a stage's log location was cleared (confidential run cleanup by scheduler-events) THEN the panel SHALL show "log deleted" for that stage instead of a log tail and link, and keep its duration and cost.
7. WHEN the run's job ended `check_failed` THEN the timeline SHALL show "Check failed" with the job's end time and retry count, and no outcome.
8. WHEN the panel issues a link to a stage log THEN it SHALL sign only a key under `logs/<run_id>/` of that stage's run in the store recorded for the stage, and only after the user's RLS-checked read of that stage record returned the key; it SHALL sign no other key.

**Test:** Playwright - seeded stage inserts appear within the refresh interval; durations, costs and log tails match the seeded records; a seeded stage with a cleared log location shows "log deleted" with its duration and cost; a `check_failed` job shows "Check failed" and no outcome; a seeded stage whose key lies outside `logs/<run_id>/` gets no signed link, and another user's stage returns 404.

### R14: Badge

**User Story:** As an author, I want an embeddable badge with its date, so that my README shows the paper's status.

#### Acceptance Criteria

1. WHEN a public paper has badge data THEN the panel SHALL serve a badge image at a stable public URL showing the badge text and the date of the check that produced the label (for example "Necromancer: Reproducible · Dec 3, 2026").
2. WHEN a user opens a public paper's page THEN the panel SHALL show a copyable Markdown snippet that embeds the badge and links to the paper's public page.
3. IF a paper is not public THEN its badge URL SHALL return HTTP 404.
4. WHEN anyone opens the badge criteria page THEN it SHALL state the badge criteria and the issuer.
5. WHEN a public paper has no completed check THEN its badge SHALL show "Necromancer: Not checked yet" with no date.

**Test:** Playwright - the badge URL of a seeded public paper returns an image with the label and the producing check's date; a never-checked paper shows "Not checked yet"; non-public papers return 404; the criteria page shows criteria and issuer.

### R15: Public paper health page

**User Story:** As a public visitor, I want a page per paper, so that I can check its health before I try its code.

#### Acceptance Criteria

1. WHEN anyone opens a public paper's page THEN the panel SHALL show the title, the DOI or arXiv ID, the public status label with its reason code, the pulse line, the last check date, the link states and the claim verdict summary from the latest report.
2. WHEN the page shows a paper that is not "Reproducible" THEN it SHALL use the public status label and never the words "dead" or "wrong" about the paper.
3. IF the paper is not public THEN its page SHALL return HTTP 404.
4. WHEN the latest report holds a "Current version" result THEN the page SHALL show it separately, and SHALL show the publication date with its `publication_date_source`.
5. WHEN `paper_status.last_check_failed_at` is set THEN the page SHALL show "Last check failed on <date>".

**Test:** Playwright - a seeded public paper's page renders the listed fields, the "Current version" block, the date source and the failed-check note; a paper with an accepted removal request returns 404.

### R16: Journal editor space

**User Story:** As a journal editor, I want confidential submission reports in a separate space, so that only I see them.

#### Acceptance Criteria

1. WHEN an editor opens the journal space THEN the panel SHALL list the confidential submissions of that space with their run state and report.
2. IF a user who is not an editor of the space requests a confidential target, run, report or PDF THEN the panel SHALL return HTTP 404.
3. IF the `anon` role queries confidential rows THEN RLS SHALL return no row.
4. THE panel SHALL show no confidential paper on any board, public page or badge.
5. THE migration SHALL create `journal_spaces` holding each space's editor accounts and one notification channel type (`slack`, `telegram` or `discord`), with the destination stored as in R8.8.
6. WHEN an editor sets the space's notification channel THEN the panel SHALL offer Slack, Telegram and Discord with the destinations of R8.5 and store the choice for the space.
7. THE panel SHALL offer no control that adds an editor to a space; editors are added by an operator through a migration or the service role.
8. WHEN a confidential submission's job ended `check_failed` THEN the space SHALL show "Check failed on <date>" for that submission.

**Test:** Playwright and RLS test - seeded confidential runs linked to a space are visible to the space's editor only; other users and `anon` get 404 or no rows; an editor's channel choice is stored; no page offers an add-editor control; a failed submission shows the note.

### R17: Engine boundary and engine downtime

**User Story:** As an operator, I want the panel to keep working when the engine is down, so that stored reports stay visible and new requests wait.

#### Acceptance Criteria

1. THE `apps/web` code SHALL import no module from `services/`, `packages/` or `scripts/` and SHALL start no container or engine process.
2. WHEN the panel requests a check THEN it SHALL call only the enqueue interface and show the job state returned and then read from `jobs`.
3. IF the worker heartbeat record is older than scheduler-events' worker staleness threshold THEN the panel SHALL show the banner "The engine is paused; new requests are queued."
4. WHILE the engine is down the panel SHALL render stored boards, reports, PDFs and timelines.
5. WHILE the engine is down a new request SHALL create its job and show it as "queued".
6. WHEN the panel calls the enqueue interface THEN it SHALL pass the panel as the request source and no confidential flag of its own, leaving the confidential flag and the private-key check (`private_key_missing`) to the enqueue interface; the panel SHALL hold no model provider key.

**Test:** Playwright - with no worker running and a stale heartbeat, seeded reports render, a new request shows "queued" and the banner appears; a lint rule fails the build on a forbidden import; a unit test shows every enqueue call passes the panel source and `confidential` false, and a source scan finds no `OPENAI_` name in `apps/web` outside `node_modules`.

### R18: Daily run limit message

**User Story:** As a public visitor, I want to know when my request waits because of the daily limit, so that I do not think it failed.

#### Acceptance Criteria

1. WHEN the enqueue interface returns `reason = daily_limit` THEN the panel SHALL show "Daily run limit reached; your request is queued and will run on <date>." with `<date>` taken from the returned `earliest_run_at`.
2. WHEN the daily run limit is reached THEN the request SHALL appear in the user's list as "queued".
3. THE panel SHALL show no error page for a request over the daily run limit.

**Test:** Playwright - an enqueue result seeded with `reason = daily_limit` and an `earliest_run_at` shows the message with that date and a "queued" row.

### R19: Design system compliance

**User Story:** As a public visitor, I want a readable, consistent interface, so that I can use the panel on desktop and tablet.

#### Acceptance Criteria

1. WHEN any page loads without a stored theme preference THEN it SHALL render the dark theme.
2. WHEN a status is rendered THEN the panel SHALL show the public label verbatim with the glyph and colour `DESIGN.md` (Archive after hours, section 3) assigns it, so that each of the five labels differs from the others by shape and text and not by colour alone; "Last check failed on <date>" SHALL be a neutral note beside an unchanged label.
3. WHEN each of the seven screens (landing, sign-in, add target, pulse board, report, run timeline, badge and public page) is checked THEN an automated WCAG AA check SHALL report no contrast violation.
4. WHEN each screen is rendered at 1440 x 900 and at 768 x 1024 THEN it SHALL have no horizontal scroll and its primary actions SHALL be inside the viewport: landing - link box and its submit button; sign-in - the four sign-in buttons; add target - the four tabs and the submit button; pulse board - the filter controls; report - the PDF button, the environment copy button and the history link; run timeline - the stage list; badge and public page - the badge Markdown copy button and the "Request removal" button.
5. WHEN identifiers, paths, code and diffs are rendered THEN they SHALL use the monospace family of `DESIGN.md` section 4, and labels and captions SHALL NOT.
6. WHEN a user navigates each screen by keyboard only THEN every interactive element SHALL be reachable and show a visible focus indicator.
7. WHEN the timeline, the landing counter or the board update live THEN the panel SHALL receive the change through a Supabase Realtime subscription and SHALL fall back to polling at the same interval when the subscription is not connected.
8. WHEN each screen is rendered at 320 x 640, 390 x 844 and 1440 x 900 THEN it SHALL have no horizontal page scroll, with tables, code and diffs scrolling inside their own box.
9. WHILE the user agent reports `prefers-reduced-motion: reduce` THEN the panel SHALL animate nothing (no ticker, beat draw-in, live pulse, page or list transition) and SHALL show the same information as without it.
10. THE panel SHALL take every colour from the tokens of `app/globals.css`, every duration and easing from `lib/motion.ts` or the `--dur-*` and `--ease-*` tokens, and SHALL write no raw hex colour in a component.

**Test:** Playwright - an automated accessibility scan per screen, viewport checks at both sizes asserting each listed primary action is inside the viewport and at 320, 390 and 1440 px asserting no horizontal page scroll, computed palette and font checks against the `DESIGN.md` tokens, a keyboard traversal, a reduced-motion run showing the same text and no running animation, a source scan finding no raw hex colour in `components/` and `app/` outside `globals.css`, and a live-update check with Realtime blocked that still updates through polling.

## Open questions

1. Unsigned removal requests: O1 sends them to operator review but does not say what the panel collects from the requester. Default applied: a contact e-mail is required and kept until the request is decided (R10.5). - Recommendation: confirm, or allow anonymous requests without contact.
