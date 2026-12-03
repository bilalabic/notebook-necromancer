# Requirements Document: web-panel

## Introduction

The web panel is the product's face: landing page, sign-in, adding targets with check frequency and notification channel, the pulse board, the report page with history and PDF download, the run timeline, the badge and the paper's public health page, and the journal editor space. It also owns Supabase Auth, the `users` and `targets` tables and the RLS policies for every panel read. It implements no run stage: it reads and writes Supabase and enqueues jobs through the enqueue interface, and never runs engine code. Code lives in `apps/web` (Next.js App Router, React, TypeScript strict, Tailwind CSS, shadcn/ui, deployed on Vercel) and `supabase/` (Auth configuration, migrations, policies); visual rules come from `.kiro/steering/design.md`.

Not covered here: resolving targets into papers, institution search results and sub-unit author matching (resolver); the job queue, the job kinds, schedules, the enqueue interface, the daily run limit, the worker heartbeat and its staleness threshold, and OJS submission intake, including linking each intake submission to a journal space (scheduler-events); report content, public status labels, badge data, PDF rendering, the resurrection spec and the `notifications` outbox (reports); claim verdicts (verifier); stage records and logs (code-pulse, scheduler-events).

Tables owned: `users`, `targets` (including `targets.active`, default true; no due-time columns, since schedules live in scheduler-events' `target_schedules`), `paper_approvals`, `subunit_approvals`, `journal_spaces` (editor accounts and the notification channel per space). Writers of `targets`: the panel, and scheduler-events, which inserts the `targets` row for a journal intake with the journal space's editor as owner. Reads (through RLS): `papers`, `artifacts`, `runs`, `run_stages`, `jobs` (owned by scheduler-events; only jobs of the user's own targets), `reports`, `findings`, `resurrection_specs`, the resolver's `institution_candidates`, sub-unit candidate lists and `authorships`, and the worker heartbeat record; never `claims` or `claim_results` (the claim table is rendered from the report JSON). Writes: `targets`, `users`, `paper_approvals`, `subunit_approvals`, `journal_spaces` and `resolve_target`, `institution_search`, `code_pulse` and `full_replication` job requests through the enqueue interface; the panel never calls the resolver synchronously. Tests cite these requirements as `Covers web-panel R<n>`; a single criterion is cited as `R<n>.<m>`. Web tests run with Playwright against a seeded local Supabase with synthetic data and faked OAuth providers.

## Glossary

- **Public paper:** a paper that is not confidential and has an author approval in `paper_approvals`.
- **Journal space:** a group of confidential targets and runs that scheduler-events' submission intake links to the space, visible only to its editor accounts.
- **Enqueue interface:** the database function owned by scheduler-events that creates a job and returns `job_id`, `status` and, when the daily run limit applies, `reason = daily_limit` with `earliest_run_at`.
- **Notebook URL:** a Kaggle notebook URL, a Colab notebook URL or a GitHub URL of an `.ipynb` file.

## Requirements

### R1: Landing page

**User Story:** As a public visitor, I want to paste a paper, notebook or ORCID and see the public board, so that I understand the product in one visit.

#### Acceptance Criteria

1. WHEN a visitor opens `/` THEN the panel SHALL render a link box labeled "Paste a paper, notebook or ORCID".
2. WHEN a visitor submits the link box THEN the panel SHALL classify the input as a DOI, an arXiv ID, an ORCID iD (with a valid checksum) or a notebook URL (a Kaggle notebook URL, a Colab notebook URL or a GitHub `.ipynb` URL).
3. IF the input matches none of these formats THEN the panel SHALL show an inline error naming the accepted formats and create no target.
4. WHEN a classified input identifies a public paper THEN the panel SHALL open that paper's public health page.
5. WHEN a classified input does not identify a public paper THEN the panel SHALL open sign-in and, after sign-in, the add-target page prefilled with the input.
6. WHEN `/` is rendered THEN it SHALL show a slice of the public pulse board of at most `LANDING_BOARD_ROWS` rows (default 10, proposal) and a counter of public papers that refreshes every `LANDING_COUNTER_REFRESH` (default 30 s, proposal) without a page reload.
7. WHEN `/` is rendered THEN it SHALL show a "how it works" section of three steps: link pulse, code pulse and result verification.

**Test:** Playwright - each input class routes as specified, invalid input shows the error, the board slice and counter render, and the counter updates after a seeded insert.

### R2: Sign-in

**User Story:** As a researcher, I want to sign in with ORCID, GitHub, Google or an email link, so that I can use the account I already have.

#### Acceptance Criteria

1. WHEN a visitor opens `/sign-in` THEN the panel SHALL show buttons for ORCID, GitHub, Google and a one-time email link.
2. WHEN a visitor completes GitHub or Google OAuth or opens a valid one-time email link THEN the panel SHALL create a Supabase Auth session and a `users` row recording the sign-in method.
3. WHEN a visitor completes ORCID OAuth with an iD linked to an existing account THEN the panel SHALL sign them in to that account.
4. WHEN a visitor completes ORCID OAuth with an iD linked to no account THEN the panel SHALL create an account with that iD stored as its verified ORCID.
5. IF a one-time email link is expired or already used THEN the panel SHALL show "This link has expired" and create no session.
6. WHEN a signed-out visitor opens a page that requires an account THEN the panel SHALL redirect to `/sign-in` and return to the requested page after sign-in.

**Test:** Playwright - with faked OAuth providers and a local mail catcher, each method creates a session and the expected `users` row; expired links are refused.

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

1. THE migration SHALL create `users` (account, sign-in method, linked ORCID) and `targets` (owner, type, identifier, sub-unit selection, check frequencies, notification channel, journal space, `active` boolean) with RLS enabled.
2. IF a signed-in user selects, updates or deletes a `targets` row owned by another user THEN the database SHALL return no row or a permission error.
3. IF the `anon` role selects `users` or `targets` THEN the database SHALL return no row.
4. WHEN a signed-in user reads `papers`, `runs`, `run_stages`, `reports` or `findings` THEN RLS SHALL return only rows linked to that user's targets, rows of public papers, and confidential rows of journal spaces where the user is an editor.
5. THE panel SHALL hold no SELECT policy on `claims` or `claim_results` for `anon` or `authenticated`.
6. WHEN a `targets` row is inserted without a value for `active` THEN the database SHALL store `active` = true.
7. THE `targets` table SHALL have no next-due or last-run time columns.
8. WHEN a signed-in user reads `jobs` THEN RLS SHALL return only jobs of that user's own targets (and of journal spaces where the user is an editor).

**Test:** migration/RLS test - with two seeded users, an editor and `anon`, every read and write returns exactly the rows listed; an insert without `active` stores true; a schema check finds no due-time columns on `targets`; each user's `jobs` read returns only jobs of their targets.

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
3. WHEN a user submits a notebook URL (Kaggle, Colab or GitHub `.ipynb`) on the Paper tab THEN the panel SHALL create a `targets` row of type `paper` with the URL as its notebook and enqueue a `resolve_target` job.
4. WHEN a user submits an ORCID iD or a GitHub profile URL on the Person tab THEN the panel SHALL create a `targets` row of type `person` and enqueue a `resolve_target` job.
5. IF the identifier fails format validation THEN the panel SHALL show an inline error and create no target.
6. IF the user already has a target with the same type and identifier THEN the panel SHALL show "Already monitored" and create no second target.
7. WHEN a target is created THEN the panel SHALL list it with the state of its `resolve_target` job read from `jobs` and show its papers as the resolver adds them.

**Test:** Playwright - each tab input creates the expected `targets` row and one `resolve_target` job; invalid and duplicate inputs create none.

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

**Test:** Playwright - with seeded `institution_candidates` rows for an `institution_search` job, institution and ROR sub-unit targets are created; a non-ROR sub-unit's approval creates one `subunit_approvals` row and one `resolve_target` job, and a rejection sets `active` = false; a second `institution_search` job by ROR ID is enqueued when an institution is picked on the Sub-unit tab; a network capture shows no request from the panel to a resolver endpoint.

### R8: Check frequency and notification channel

**User Story:** As a lab team member, I want to choose how often checks run and where messages go, so that monitoring fits my team.

#### Acceptance Criteria

1. WHEN a target is created without a chosen frequency THEN the panel SHALL store link pulse `weekly` and code pulse `monthly`.
2. WHEN a user edits a target's frequency THEN the panel SHALL offer only the values of a configurable list (default, proposal: link pulse daily, weekly, monthly; code pulse weekly, monthly, quarterly).
3. WHEN a user requests full replication for a paper THEN the panel SHALL enqueue a `full_replication` job and show it as "queued".
4. THE panel SHALL schedule no `full_replication` run without a user request.
5. WHEN a user chooses a notification channel THEN the panel SHALL offer Slack, Telegram and Discord and store the channel type and destination on the target.
6. WHEN a stored channel destination is rendered THEN the panel SHALL show only its last 4 characters.

**Test:** Playwright - default frequencies are stored, only listed values are accepted, a full replication request creates one job, and the channel destination renders masked.

### R9: Pulse board

**User Story:** As a researcher replicating a paper, I want a board of monitored papers, so that I see which work and which await repair.

#### Acceptance Criteria

1. WHEN a signed-in user opens the board THEN the panel SHALL list every paper of the user's targets with a mini pulse line, the public status label, the last check time and the open findings count.
2. WHEN a row is rendered THEN its mini pulse line SHALL show the paper's last `BOARD_PULSE_POINTS` report statuses (default 12, proposal), drawn as a pulse for "Working" and "Repairable", as a flatline for "Awaiting repair" and "Data missing", and as a gap for "Could not be checked".
3. WHEN a row is rendered THEN its open findings count SHALL equal the number of findings in the paper's latest report.
4. WHEN a user applies a filter on status, target, verification level or open findings THEN the board SHALL show only matching rows.
5. THE board SHALL show the reports public status label verbatim ("Working", "Repairable", "Awaiting repair", "Data missing", "Could not be checked") and never the word "dead" as a paper status.

**Test:** Playwright - seeded papers of each run result, including `could_not_check`, render the listed fields and the verbatim labels; filters reduce rows to the matching set and no row shows "dead".

### R10: Public board

**User Story:** As a public visitor, I want a public board of papers, so that I can see which published code runs today.

#### Acceptance Criteria

1. WHEN anyone opens the public board THEN the panel SHALL list only public papers.
2. IF a paper is confidential THEN it SHALL appear on no public board, public page or badge.
3. IF a paper has no author approval THEN it SHALL appear on no public board or public page.
4. WHEN a user whose verified ORCID matches an ORCID iD in the resolver's `authorships` rows for a paper approves the paper's results THEN the panel SHALL store a `paper_approvals` row and the paper SHALL become public.
5. WHEN the approving author withdraws the approval THEN the paper SHALL leave the public board and its public page SHALL return HTTP 404.
6. IF a user's verified ORCID matches no `authorships` row of a paper THEN the panel SHALL show no approve control for that paper and the database SHALL reject a `paper_approvals` insert by that user.

**Test:** Playwright and RLS test - with seeded approved, unapproved and confidential papers, the public board and `anon` queries return only approved, non-confidential papers; with seeded `authorships`, only a matching-ORCID user can insert an approval.

### R11: Report page

**User Story:** As a journal editor, I want the full report in the panel, so that I can review a paper's state and evidence.

#### Acceptance Criteria

1. WHEN a user opens a report THEN the panel SHALL render at the top the pulse line and the public status label with the achieved level label.
2. WHEN a report is rendered THEN each finding card SHALL show what broke, why, the evidence, the before/after diff, the fix status, the class and the priority.
3. WHEN a card's fix status is `works_in_sandbox` THEN it SHALL show "tried in sandbox, works".
4. WHEN a card's class is `scientific` THEN it SHALL show "needs the author's attention".
5. WHEN a report is rendered THEN the panel SHALL show the claim table from the report JSON with each verdict, its "low confidence" or "LLM assessment, low confidence" label, and the sample-level caveat when the report holds it.
6. WHEN a user clicks the environment list's copy button THEN the clipboard SHALL hold the report's `name==version` text.
7. WHEN a report is rendered THEN the Links section SHALL show `dead` and `could_not_check` links in separate groups and name any external service outage.
8. IF a report's overall status is `data_missing` THEN the page SHALL show none of the verdicts `replicated` or `partial` and none of the labels "Replicated on a sample", "Fully replicated" or "Revived".
9. WHEN a report JSON holds a resurrection spec identifier THEN the page SHALL show a link that opens the run's resurrection spec (requirements, design, tasks) for users who can see the report.
10. WHEN a report's Summary status is "Could not be checked" THEN the page SHALL show "Could not be checked" as the status.

**Test:** Playwright - seeded report JSON of each status, including "Could not be checked", renders every listed element, the copy button yields the package text, the resurrection spec link opens its three documents for the owner and a `data_missing` report shows none of the listed verdicts or labels.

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

**Test:** Playwright - seeded stage inserts appear within the refresh interval; durations, costs and log tails match the seeded records; a seeded stage with a cleared log location shows "log deleted" with its duration and cost.

### R14: Badge

**User Story:** As an author, I want an embeddable badge with its date, so that my README shows the paper's status.

#### Acceptance Criteria

1. WHEN a public paper has badge data THEN the panel SHALL serve a badge image at a stable public URL showing the badge text and the report date (for example "Necromancer: Revived · Dec 3, 2026").
2. WHEN a user opens a public paper's page THEN the panel SHALL show a copyable Markdown snippet that embeds the badge and links to the paper's public page.
3. IF a paper is not public or has no badge data THEN its badge URL SHALL return HTTP 404.
4. WHEN anyone opens the badge criteria page THEN it SHALL state the badge criteria and the issuer.

**Test:** Playwright - the badge URL of a seeded public paper returns an image with the text and date; non-public papers return 404; the criteria page shows criteria and issuer.

### R15: Public paper health page

**User Story:** As a public visitor, I want a page per paper, so that I can check its health before I try its code.

#### Acceptance Criteria

1. WHEN anyone opens a public paper's page THEN the panel SHALL show the title, the DOI or arXiv ID, the public status label, the pulse line, the last check date, the link states and the claim verdict summary from the latest report.
2. WHEN the page shows a non-working paper THEN it SHALL use the public status label and never the words "dead" or "wrong" about the paper.
3. IF the paper is not public THEN its page SHALL return HTTP 404.

**Test:** Playwright - a seeded public paper's page renders the listed fields; an unapproved paper's page returns 404.

### R16: Journal editor space

**User Story:** As a journal editor, I want confidential submission reports in a separate space, so that only I see them.

#### Acceptance Criteria

1. WHEN an editor opens the journal space THEN the panel SHALL list the confidential submissions of that space with their run state and report.
2. IF a user who is not an editor of the space requests a confidential target, run, report or PDF THEN the panel SHALL return HTTP 404.
3. IF the `anon` role queries confidential rows THEN RLS SHALL return no row.
4. THE panel SHALL show no confidential paper on any board, public page or badge.
5. THE migration SHALL create `journal_spaces` holding each space's editor accounts and one notification channel (type `slack`, `telegram` or `discord` and destination).
6. WHEN an editor sets the space's notification channel THEN the panel SHALL offer Slack, Telegram and Discord and store the choice on `journal_spaces`.

**Test:** Playwright and RLS test - seeded confidential runs linked to a space are visible to the space's editor only; other users and `anon` get 404 or no rows; an editor's channel choice is stored on `journal_spaces`.

### R17: Engine boundary and engine downtime

**User Story:** As an operator, I want the panel to keep working when the engine is down, so that stored reports stay visible and new requests wait.

#### Acceptance Criteria

1. THE `apps/web` code SHALL import no module from `services/`, `packages/` or `scripts/` and SHALL start no container or engine process.
2. WHEN the panel requests a check THEN it SHALL call only the enqueue interface and show the job state returned and then read from `jobs`.
3. IF the worker heartbeat record is older than scheduler-events' worker staleness threshold THEN the panel SHALL show the banner "The engine is paused; new requests are queued."
4. WHILE the engine is down the panel SHALL render stored boards, reports, PDFs and timelines.
5. WHILE the engine is down a new request SHALL create its job and show it as "queued".

**Test:** Playwright - with no worker running and a stale heartbeat, seeded reports render, a new request shows "queued" and the banner appears; a lint rule fails the build on a forbidden import.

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
2. WHEN a status is rendered THEN the panel SHALL use the design.md palette with the reports labels: "Working" -> Revived (green), "Repairable" -> Repairable (amber), "Awaiting repair" -> Dead (gray), "Data missing" -> Data missing (muted red), and "Could not be checked" -> a neutral style distinct from these four (default, proposal: gray outline without fill).
3. WHEN each of the seven screens (landing, sign-in, add target, pulse board, report, run timeline, badge and public page) is checked THEN an automated WCAG AA check SHALL report no contrast violation.
4. WHEN each screen is rendered at 1440 x 900 and at 768 x 1024 THEN it SHALL have no horizontal scroll and its primary actions SHALL be inside the viewport: landing - link box and its submit button; sign-in - the four sign-in buttons; add target - the four tabs and the submit button; pulse board - the filter controls; report - the PDF button, the environment copy button and the history link; run timeline - the stage list; badge and public page - the badge Markdown copy button.
5. WHEN numbers and code are rendered THEN they SHALL use the monospace font token of design.md.
6. WHEN a user navigates each screen by keyboard only THEN every interactive element SHALL be reachable and show a visible focus indicator.

**Test:** Playwright - an automated accessibility scan per screen, viewport checks at both sizes asserting each listed primary action is inside the viewport, computed palette and font checks against design.md tokens, and a keyboard traversal.

## Open questions

1. ORCID sign-in: product.md says sign in with ORCID; tech.md says ORCID is linked to the account; Supabase Auth has no built-in ORCID provider. - Recommendation: a server-side ORCID OAuth route that maps the verified iD to its linked Supabase account (or creates one) and issues a session; this satisfies both sources.
2. How an author approves results for the public board, and whether demo papers need it. - Recommendation: per-paper approval by a user whose verified ORCID matches the paper's `authorships` (R10.4), valid for later reports until withdrawn; demo papers follow the same rule, and the human decides what the board shows if too few approvals arrive.
3. Notebook inputs: Kaggle and Colab notebook URLs and GitHub `.ipynb` URLs are accepted (D12; confirmation owned by resolver's Open questions). A notebook with no paper behind it becomes a Paper target holding the URL. - Recommendation: keep as specified; the resolver attaches the paper if it finds one.
4. Who maintains a journal space's editor list. - Recommendation: the operator maintains it in `journal_spaces`; one or more editors, no other members.
5. Whether a sub-unit's matched author list can be edited before approval. - Recommendation: approve or reject the whole list as product.md describes; per-author removal only if the human asks.
6. Which channel destination the panel stores (Slack webhook URL, Telegram chat ID, Discord webhook URL) depends on who runs the notifier (D14; confirmation owned by reports Open question 1). - Recommendation: store channel type plus one destination string, masked in the UI and readable only server-side.
7. Allowed frequency values beyond the defaults. - Recommendation: the configurable list in R8.2; product.md fixes only the defaults.
8. Live updates for the timeline and the landing counter. - Recommendation: Supabase Realtime with polling as fallback; decide in design.md.
9. design.md has no colour for "Could not be checked". - Recommendation: a gray outline without fill until the Stitch `DESIGN.md` defines one.
