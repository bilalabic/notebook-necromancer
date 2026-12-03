# Implementation Plan: web-panel

Read `requirements.md`, `design.md` in this folder and `.kiro/steering/design.md` first. Every step edits files only (no `npm`, `npx` or `supabase` commands except in attended steps), ships its own Playwright tests in `apps/web/tests/unit` or `apps/web/tests/e2e` whose `test.describe` title or first comment line says `Covers web-panel R<n>`, uses synthetic data only, and leaves `python scripts/verify.py` (lint, typecheck, build) green. TypeScript strict; Server Components by default, Client Components only for interactivity; shadcn/ui and Tailwind tokens only (no ad-hoc colours). The browser may receive only the Supabase URL and anon key. Only steps 6-9 write under `supabase/migrations/`; no other step writes or corrects a migration (a later correction needs its own attended step with a new timestamp).

Attended steps (`force_approval: true`): 1 (creates the app, installs and pins dependencies, edits `supabase/config.toml`), 5 (e2e harness and the `web-e2e` CI job), 6-9 (migrations). Plan order (W5): last, after scheduler-events and reports are merged. Steps 2-4 and 10 onwards can run on the night shift; every e2e test is written after step 5 and runs in the `web-e2e` CI job that step adds. Each step that needs new seeded rows adds them to `tests/e2e/seed.ts`.

- [ ] 1. Create the Next.js app, pinned dependencies and Supabase config (ATTENDED, needs shell)
  - Files: `apps/web/package.json`, `apps/web/package-lock.json`, `next.config.ts`, `tsconfig.json`, `eslint.config.mjs` (with the `no-restricted-imports` rule for `services/`, `packages/`, `scripts/`), `postcss.config.mjs`, `components.json`, `components/ui/*` (shadcn button, card, tabs, input, label, table, badge, dialog, select, tooltip, separator, sonner), `playwright.config.ts` (projects `unit` and `e2e`), `app/layout.tsx`, `app/page.tsx` placeholder, `supabase/config.toml` (schemas, Auth providers, Mailpit, private buckets `main` and `reports`), `.env.example` (web variables from design.md, empty)
  - Shell: `npx create-next-app@<pinned>` (App Router, TypeScript, Tailwind, ESLint, no src dir), `npm install --save-exact @supabase/supabase-js @supabase/ssr server-only`, `npm install --save-exact --save-dev @playwright/test @axe-core/playwright`, `npx shadcn@<pinned> init` and `add` the components above, add a `typecheck` script (`tsc --noEmit`), `supabase init` and edit `config.toml` as in design.md, `python scripts/verify.py`
  - Tests: `tests/unit/smoke.spec.ts` (the unit project runs)
  - _Requirements: R5.1, R17.1, R19.1_

- [ ] 2. Theme, tokens and layout
  - Files: `app/globals.css`, `app/layout.tsx`, `lib/labels.ts`, `tests/unit/labels.spec.ts`
  - Tests: every public label maps to its token; unknown labels map to neutral
  - _Requirements: R19.1, R19.2, R19.5_

- [ ] 3. Environment and Supabase clients
  - Files: `lib/env.ts`, `lib/supabase/server.ts`, `lib/supabase/browser.ts`, `lib/supabase/admin.ts`, `tests/unit/bundle-scan.spec.ts`
  - Tests: bundle scan of `.next/static` for the synthetic service role key, ORCID secret and their names (skipped when no build output exists)
  - _Requirements: R2.7, R5.1, R5.2, R5.3_

- [ ] 4. Input classification
  - Files: `lib/inputs.ts`, `tests/unit/inputs.spec.ts`
  - Tests: DOI, arXiv, ORCID with checksum, GitHub profile, ROR, Kaggle, Drive Colab, GitHub blob/raw/nbviewer/Colab-GitHub `.ipynb`; invalid forms and bad checksums rejected with the accepted list
  - _Requirements: R1.2, R1.3, R6.5_

- [ ] 5. E2E harness and CI job (ATTENDED: edits CI)
  - Files: `apps/web/tests/e2e/global-setup.ts`, `tests/e2e/seed.ts` (auth users of each role through `auth.admin.createUser` with passwords, a `seedRows(table, rows)` helper and a reset of seeded rows; table rows are added by later steps), `tests/e2e/fakes/orcid-server.ts`, `tests/e2e/helpers.ts` (sign in as a seeded user, admin and anon clients, Mailpit lookups), `.github/workflows/ci.yml` (new `web-e2e` job after `repo-rules`: checkout, setup-node, `npm ci`, Supabase CLI action pinned by SHA, `supabase start`, `supabase db reset`, `npx playwright install --with-deps chromium`, `npm run build`, `npx playwright test`; the `verify` job unchanged)
  - Tests: `tests/e2e/harness.spec.ts` (seeded auth users sign in, fake ORCID answers, Mailpit reachable)
  - _Requirements: R2.2_

- [ ] 6. Panel tables migration (ATTENDED, new migration)
  - Files: `supabase/migrations/20261205030000_web-panel_tables.sql`, `tests/e2e/seed.ts` (panel rows)
  - Tests: `tests/e2e/schema.spec.ts` (tables, defaults `active = true`, `weekly`/`monthly`, unique keys, `confidential` generated from `journal_space_id`, no due-time columns on `targets`; `is_operator`, `orcid` and `sign_in_method` updates refused for `authenticated`; `anon` gets a permission error on every panel table including `channel_destinations`; trigger functions not executable by `anon`/`authenticated`)
  - _Requirements: R3.3, R4.1, R4.6, R4.7, R4.9, R4.10, R7.8, R8.1, R10.10, R16.5_

- [ ] 7. RLS policies and grants migration (ATTENDED, new migration)
  - Files: `supabase/migrations/20261205030100_web-panel_rls.sql`, `tests/e2e/seed.ts` (papers, runs, stages, jobs, reports linked to seeded targets)
  - Tests: `tests/e2e/rls-smoke.spec.ts` (two users cannot see each other's targets; `anon` reads no base-table row; a `targets` insert with another owner, a journal space, a submission ID or another user's destination is rejected; `necro_reporter` can select only the granted `targets` and `journal_spaces` columns); full suite in step 29
  - _Requirements: R4.2, R4.3, R4.4, R4.5, R4.8, R4.11, R8.8, R16.3_

- [ ] 8. Public functions migration (ATTENDED, new migration)
  - Files: `supabase/migrations/20261205030200_web-panel_public_api.sql`
  - Tests: `tests/e2e/public-views.spec.ts` (`anon` reads only public, non-removed, non-confidential papers through `public_board()`, `public_paper` and `public_badge`; a public paper with no badge row returns "Necromancer: Not checked yet" with no date; `public_badge` of a non-public paper returns null; `engine_status()` reflects seeded `worker_status` rows)
  - _Requirements: R10.1, R10.2, R14.3, R14.5, R15.3, R17.3_

- [ ] 9. Removal requests migration (ATTENDED, new migration)
  - Files: `supabase/migrations/20261205030300_web-panel_removals.sql`
  - Tests: `tests/e2e/removal-sql.spec.ts` (author ORCID -> `accepted_author`; others -> `pending`; contact required; rate limit; `request_removal` not executable by `anon` or `authenticated`; non-operator update refused; only `pending` -> `accepted_operator`/`rejected`)
  - _Requirements: R10.4, R10.5, R10.7, R10.9, R10.10_

- [ ] 10. Sign-in page, OAuth callback and email link
  - Files: `app/sign-in/page.tsx`, `app/auth/callback/route.ts`, `app/auth/confirm/route.ts`, `tests/e2e/sign-in.spec.ts`
  - Tests: four buttons; email link creates a session and a `users` row; expired link shows "This link has expired"; GitHub and Google buttons redirect to the provider authorize URL; protected page redirects and returns
  - _Requirements: R2.1, R2.2, R2.5, R2.6_

- [ ] 11. ORCID sign-in
  - Files: `lib/orcid.ts`, `app/auth/orcid/start/route.ts`, `app/auth/orcid/callback/route.ts`, `tests/e2e/orcid-sign-in.spec.ts`
  - Tests: with the fake ORCID server, a linked iD signs in to its account; a new iD creates an account with verified ORCID written by the admin client; state mismatch refused
  - _Requirements: R2.3, R2.4, R2.7_

- [ ] 12. ORCID linking in account settings
  - Files: `app/settings/account/page.tsx`, `tests/e2e/orcid-link.spec.ts`
  - Tests: linking stores the iD through the admin client; an iD linked elsewhere shows the conflict message and changes nothing; the prefilled Person target is offered
  - _Requirements: R3.1, R3.2, R3.4_

- [ ] 13. Enqueue wrapper and queued notice
  - Files: `lib/enqueue.ts`, `components/common/QueuedNotice.tsx`, `tests/unit/enqueue.spec.ts`, `tests/e2e/daily-limit.spec.ts`
  - Tests: every call passes `p_source = 'panel'` and `p_confidential = false`; each result shape (`queued`, `daily_limit`, `refused`/`forbidden`, `refused`/`private_key_missing`, validation) maps to its UI state; source scan finds no `OPENAI_` name in `apps/web`; `daily_limit` renders the message with `earliest_run_at`, a "queued" row and no error page
  - _Requirements: R17.2, R17.6, R18.1, R18.2, R18.3_

- [ ] 14. Add target: Paper and Person tabs
  - Files: `app/targets/page.tsx`, `app/targets/new/page.tsx`, `components/targets/AddTargetTabs.tsx`, `tests/e2e/add-target.spec.ts`
  - Tests: each input creates one target and one `resolve_target` job; invalid and duplicate inputs create none; job state shown from `jobs`; landing prefill after sign-in
  - _Requirements: R1.5, R6.1, R6.2, R6.3, R6.4, R6.5, R6.6, R6.7_

- [ ] 15. Institution and Sub-unit tabs with the approval screen
  - Files: `components/targets/AddTargetTabs.tsx`, `app/targets/[id]/approval/page.tsx`, `components/targets/ApprovalScreen.tsx`, `tests/e2e/subunit.spec.ts`
  - Tests: candidates from seeded `institution_candidates`; second search by ROR; ROR sub-unit target; approve -> `subunit_approvals` + `resolve_target`; reject -> `active = false`; two decision controls only; asked once; no resolver request from the page
  - _Requirements: R7.1, R7.2, R7.3, R7.4, R7.5, R7.6, R7.7, R7.8, R7.9, R7.10_

- [ ] 16. Target settings: frequency, level requests, notification channel
  - Files: `app/targets/[id]/page.tsx`, `components/targets/TargetSettingsForm.tsx`, `lib/destinations.ts`, `tests/unit/destinations.spec.ts`, `tests/e2e/target-settings.spec.ts`
  - Tests: only listed values; level-2 and full-replication requests create one job each; destination validation; last 4 characters shown; destination row unreadable for `authenticated`
  - _Requirements: R8.2, R8.3, R8.4, R8.5, R8.6, R8.7, R8.8_

- [ ] 17. Status components
  - Files: `components/status/StatusBadge.tsx`, `components/status/PulseLine.tsx`, `components/status/FailedCheckNote.tsx`, `tests/e2e/status-components.spec.ts`
  - Tests: labels rendered verbatim with reason codes; pulse, flatline and gap shapes; neutral style for "Not checked yet" and failed checks
  - _Requirements: R9.2, R9.5, R9.6, R9.7, R19.2_

- [ ] 18. Own pulse board with filters
  - Files: `app/board/page.tsx`, `components/board/BoardTable.tsx`, `components/board/BoardFilters.tsx`, `lib/queries/board.ts`, `tests/e2e/board.spec.ts`
  - Tests: rows with pulse line, label, last check, open findings count; filters; never "dead"
  - _Requirements: R9.1, R9.2, R9.3, R9.4, R9.5, R9.6, R9.7_

- [ ] 19. Landing page and public board
  - Files: `app/page.tsx`, `app/explore/page.tsx`, `components/landing/LinkBox.tsx`, `components/landing/LiveCounter.tsx`, `lib/live.ts`, `tests/e2e/landing.spec.ts`, `tests/e2e/public-board.spec.ts`
  - Tests: link box routing per input class; board slice limit; counter updates after a seeded insert (Realtime and with Realtime blocked); three-step section; public board lists public and demo papers, no confidential or removed ones, neutral wording
  - _Requirements: R1.1, R1.2, R1.3, R1.4, R1.5, R1.6, R1.7, R10.1, R10.2, R10.8, R19.7_

- [ ] 20. Public paper health page
  - Files: `app/p/[paperId]/page.tsx`, `lib/queries/public-paper.ts`, `tests/e2e/public-page.spec.ts`
  - Tests: listed fields, Current version block, date source, failed-check note, badge Markdown snippet with copy; non-public paper returns 404
  - _Requirements: R14.2, R15.1, R15.2, R15.3, R15.4, R15.5_

- [ ] 21. Removal requests and operator review
  - Files: `lib/removal.ts`, `app/p/[paperId]/actions.ts`, `app/operator/removals/page.tsx`, `tests/e2e/removal.spec.ts`
  - Tests: "Request removal" button; matching-ORCID author hides the paper at once (page 404, badge 404); other requester stays pending until an operator accepts; reject keeps it public; non-operator gets 404; sixth unsigned request shows "Too many requests today"
  - _Requirements: R10.3, R10.4, R10.5, R10.6, R10.7, R10.9_

- [ ] 22. Report page: header and finding cards
  - Files: `app/reports/[reportId]/page.tsx`, `components/report/FindingCard.tsx`, `lib/queries/report.ts`, `tests/e2e/report.spec.ts`
  - Tests: pulse line, label with reason code and level label; card fields; "tried in sandbox, works" and "needs the author's attention"; failed-check note
  - _Requirements: R11.1, R11.2, R11.3, R11.4, R11.10_

- [ ] 23. Report page: claims, environment, links, current version, spec link
  - Files: `components/report/ClaimTable.tsx`, `components/report/EnvironmentList.tsx`, `components/report/LinksSection.tsx`, `components/report/CurrentVersion.tsx`, `components/common/CopyButton.tsx`, `tests/e2e/report-sections.spec.ts`
  - Tests: claim labels, factor, "could not be checked"; copy yields `name==version` text; link groups and outages; Current version block; date source; spec link; `data_missing` report shows no forbidden verdict or label
  - _Requirements: R11.5, R11.6, R11.7, R11.8, R11.9, R11.11, R11.12_

- [ ] 24. Report history, PDF route and resurrection spec page
  - Files: `lib/signed-urls.ts`, `app/papers/[paperId]/reports/page.tsx`, `app/reports/[reportId]/pdf/route.ts`, `app/reports/[reportId]/spec/page.tsx`, `tests/unit/signed-urls.spec.ts`, `tests/e2e/report-history.spec.ts`
  - Tests: newest first with labels and changes; PDF redirect for the owner, 403 for another user, disabled "PDF not available" when `pdf_state <> 'done'`; a `pdf_key` outside `reports/<run_id>/` is not signed; spec page renders three documents as text; unit tests of every prefix check
  - _Requirements: R11.9, R12.1, R12.2, R12.3, R12.4_

- [ ] 25. Run timeline with live updates and stage logs
  - Files: `app/runs/[runId]/page.tsx`, `app/runs/[runId]/logs/[stageId]/route.ts`, `components/timeline/Timeline.tsx`, `lib/signed-urls.ts` (`signLogUrl`), `tests/unit/signed-urls.spec.ts`, `tests/e2e/timeline.spec.ts`
  - Tests: stage order; seeded stage insert appears within the refresh interval with Realtime and with Realtime blocked; `duration_s`, `cost_usd`, log tail from a seeded `logs/<run_id>/<stage>.log` object; "log deleted"; "Check failed" with no outcome; totals; a stage whose `log_key` is outside `logs/<run_id>/` or in another store gets no signed link; another user's stage returns 404
  - _Requirements: R13.1, R13.2, R13.3, R13.4, R13.5, R13.6, R13.7, R13.8, R19.7_

- [ ] 26. Badge endpoint and criteria page
  - Files: `app/badge/[paperId]/route.ts`, `app/badge/criteria/page.tsx`, `lib/badge.ts`, `tests/unit/badge.spec.ts`, `tests/e2e/badge.spec.ts`
  - Tests: SVG holds the badge text and the producing check's date; a public paper with no badge row shows "Necromancer: Not checked yet" with no date (Covers web-panel R14.5); 404 only for non-public papers; criteria and issuer shown
  - _Requirements: R14.1, R14.3, R14.4, R14.5_

- [ ] 27. Journal spaces
  - Files: `app/spaces/page.tsx`, `app/spaces/[spaceId]/page.tsx`, `tests/e2e/spaces.spec.ts`
  - Tests: editor sees space submissions, report and "Check failed on <date>"; non-editor 404; channel form stores the choice; no add-editor control; no confidential paper on boards, public pages or badges
  - _Requirements: R16.1, R16.2, R16.4, R16.6, R16.7, R16.8_

- [ ] 28. Engine banner and engine-down behaviour
  - Files: `components/common/EngineBanner.tsx`, `app/layout.tsx`, `tests/e2e/engine-down.spec.ts`
  - Tests: stale or stopped heartbeats show the banner; stored boards, reports and timelines render; a new request shows "queued"
  - _Requirements: R17.3, R17.4, R17.5_

- [ ] 29. RLS and grants test suite
  - Files: `tests/e2e/rls.spec.ts`
  - Tests: for two users, an editor, an operator and `anon`, every read and write in R4, R10 and R16 returns exactly the listed rows or errors; `anon` permission errors on every panel table; `authenticated` cannot write `users.orcid` or `sign_in_method` or call `request_removal`; forbidden `targets` inserts rejected; no access to `claims`/`claim_results`
  - _Requirements: R4.2, R4.3, R4.4, R4.5, R4.8, R4.10, R4.11, R10.2, R10.10, R16.2, R16.3_

- [ ] 30. Design compliance suite
  - Files: `tests/e2e/design.spec.ts`
  - Tests: axe WCAG AA scan of the seven screens; primary actions inside the viewport at 1440x900 and 768x1024 with no horizontal scroll; dark theme default; computed status colours equal the CSS variables; monospace for numbers and code; keyboard traversal with visible focus
  - _Requirements: R19.1, R19.2, R19.3, R19.4, R19.5, R19.6_
