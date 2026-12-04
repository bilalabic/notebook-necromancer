# Notebook Necromancer — Handoff

**Handed off:** 2026-12-03 23:30 +03
**Reason:** credit budget exhausted; next session picks up here.

---

## 1. Orchestration tools

All orchestration lives in `C:\Users\bilal\workspace\necro-wt\_orch\` (not in this repo — it holds local paths and your Telegram chat id; the public repo stays clean). A copy is at `docs/handoff/orch/` for reference.

Key files:

| File | Purpose |
|---|---|
| `dag.json` | Plan states and step graph |
| `orch.py` | DAG CLI (`status`, `set KEY done`, etc.) — needs `pyyaml` |
| `verify_db.py` | Multi-database verify runner (5 parallel DBs) |
| `scripts/status_telegram.py` | 15-min status to Telegram, Windows Task Scheduler job `NecroStatusTelegram` every 15 min |
| `scripts/telegram.py` | Shared Telegram sender: HTML links, URL buttons, photos, CI log tails |
| `followups-pending.md` | Full open-issue list from builders and reviewers |
| `env-example-pending.md` | Settings not yet in `.env.example` (blocked by permissions rule) |
| `step-brief.md` | Template read by every necro-builder at start |

---

## 2. What is on main

Main commit: `3d6236e` (`feat(web-panel)`, PR #33). All 10 feature plans (274/274 steps) are now landed on `main`.

Plans and fixes fully landed on main:

| Plan | Squash commit | Archive branch |
|---|---|---|
| resolver | (via Task Runner) | — |
| code-pulse | `3efe667` (PR #7) | `archive/code-pulse` |
| necromancer-mcp part 1 | `a38d7b2` (PR #8) | `archive/necromancer-mcp-1` |
| necromancer-mcp part 2 | `95eb7d4` (PR #10) | `archive/necromancer-mcp-2` |
| fix: sandbox arch | `ba534a8` (PR #9) | — |
| fix: engine RLS | `361ffeb` (PR #11) | — |
| repair-loop part 1 | `e909290` (PR #13) | `archive/repair-loop-1` |
| fix: Supavisor & S3 settings | `eed0686` | — |
| scheduler-events | `b4ae96f` (PR #17) | `archive/scheduler-events` |
| fix: Google API key masking | `e80e8b0` (PR #20) | — |
| link-pulse | `f4a4f76` (PR #22) | `archive/link-pulse` |
| verifier | `74c31fd` (PR #24) | `archive/verifier` |
| repair-loop part 2 | `b05ce99` (PR #25) | `archive/repair-loop-2` |
| reports | `4eac01e` (PR #30) | `archive/reports` |
| web-panel | `3d6236e` (PR #33) | `archive/web-panel` |

---

## 3. Integration branches (building)

Each `build/*` branch is a running integration branch. Steps are merged/cherry-picked onto it from slot branches as they finish. It lands on main as **one squash commit** after:
1. `python scripts/verify.py` passes (including db and docker tests)
2. `necro-reviewer` returns PASS on the full plan diff
3. The step history is pushed as `archive/<plan>` first
4. CI is green on the PR

| Branch | Progress | Status |
|---|---|---|
| *(none — all feature plans landed)* | 274/274 steps | All 10 feature plans merged to `main` and archived on `archive/<plan>` |

---

## 4. Slot state at handoff

Each slot is a git worktree under `C:\Users\bilal\workspace\necro-wt\slot<N>`.

| Slot | Branch | Last commit | State |
|---|---|---|---|
| slot1 | `step/scheduler-events/t36-worker` | `a0beb1c` worker loop | DONE — cherry-picked onto `build/scheduler-events` as `773c1f0` |
| slot2 | `step/reports/t15-pdf` | `a6e0eb9` resurrection spec docs t13 | DONE — needs merge into `build/reports` |
| slot3 | `step/scheduler-events/t35-wiring-code-pulse` | `f082c31` t34 resolver wiring | In-progress (was running at handoff) |
| slot4 | `step/scheduler-events/fx07-after-rls` | `b30e170` **wip** | WIP pushed as `wip/scheduler-events-fx07` — fixes 7 test failures after main RLS rebase |
| slot5 | `step/repair-loop-1/fx06-tool-calls` | `83ffcbf` **wip** | WIP pushed as `wip/repair-loop-fx06` — fixes openai_provider multi-turn tool call shape |
| slot6 | `step/repair-loop-1/t32-guard-env` | `10cdb32` model facade t09 | Was running at handoff — builder may have been cut |
| slot7 | `step/link-pulse/t14-store-memory` | `77f5b1d` store t14 | DONE — already IS the `build/link-pulse` tip |
| slot8 | `step/reports/t16-messages` | `0674694` report builder t14 | DONE — needs merge into `build/reports` |

**Next ready steps per plan** (inferred from dag.json xdeps):

- scheduler-events: t35 (code-pulse wiring), rf01 (intake targets)
- repair-loop: t32 (guard env), t31 (loop), t26-t29 areas still pending
- reports: t15 (PDF), t16 (messages), t17+
- verifier: t17+ (needs scheduler-events on main first)
- link-pulse: t15+ (Postgres store)
- web-panel: t01 (foundation) — not started

---

## 5. Open problems

### 5a. .env.example (blocked by permissions rule)

The permissions rule `**/.env.*` blocks agents from writing `.env.example`. Settings from 6 plans are missing. See `docs/handoff/orch/env-example-pending.md` for the exact lines. `python scripts/verify.py` will fail `test_every_new_setting_has_a_comment_line` on the repair-loop branch until these are added.

**Fix:** manually apply lines from `env-example-pending.md` to `.env.example` and commit on main before landing repair-loop.

### 5b. fx07 — 7 test failures after main RLS rebase (scheduler-events)

After PR #11 landed and the scheduler branch was rebased, 7 tests fail:

1. `test_gap_*` in `test_scheduler_adapters.py` — tested that `necro_code_pulse` saw zero rows; now it does (policies exist). **Fix:** replace gap tests with behaviour tests on `migrated_db`.
2. 3 row-count tests in `test_scheduler_migration_queue.py` — `gap_admin` uses autocommit on `migrated_db`, leaving rows that pollute the counts. **Fix:** switch `gap_admin`/`gap_conn` fixtures to `fresh_database`.
3. 1 target_reader test — stale after RLS policy change.
4. 1 boundary test — `code_source.py` names the Software Heritage host directly; should come from `mcp_sources.hosts`.

The wip commit `b30e170` on `wip/scheduler-events-fx07` has partial work on this.

### 5c. fx06 — repair-loop openai_provider multi-turn tool calls

`openai_provider.py` builds next-turn messages but never echoes the model's `function_call` items alongside their results. The Responses API may reject a live multi-turn tool conversation.

The wip commit `83ffcbf` on `wip/repair-loop-fx06` has the in-progress fix.

### 5d. scheduler-events must-fixes before landing

Five issues must be resolved before `build/scheduler-events` lands:

1. **Confidential log leak** — executor writes a log file after cleanup deletes the prefix; skip log capture for `confidential_cleanup` jobs.
2. **Missing start_stage rows** — executor must call `store.start_stage` before the handler so interrupted stages are marked.
3. **Worker loop routing** — worker calls `route` for `queued`/`route` phase and `begin_stage` before `execute`.
4. **`parent_job_id` missing** — `EnqueueRequest` has no `parent_job_id`; target_check passes it via payload. Add the field, the migration column, and the store mapping.
5. **`PgTargetCatalog`/`PgScheduleStore` direct reads** — read `public.targets` directly with no RLS policies for `necro_scheduler`. Route through SECURITY DEFINER functions and add db tests.

### 5e. repair-loop must-fix before landing

`repair_runs` migration (20261204040100) is missing columns `error_class`, `not_before`, `fix_attempt_ids`. A failed/deferred run reads back with `outcome=None` from `PgRepairStore`. Add the columns in a review-fix step.

### 5f. verifier must-fix before landing

Cheat-check honesty gap: fx01 (`39f2b20`) added `rejected_fixes(run_id)` to `FixSource` and uses it in `stage.py` on resume. `PgVerifierStore` (t18, not yet built) must implement `rejected_fixes` and test durability before the results insert.

### 5g. Security — secret masking gap

`code_pulse/secret_patterns.json` does not mask Google API keys ending in `-` (trailing `\b` boundary). Fix before reports lands.

### 5h. Intake target Postgres functions missing

`PgSubmissionTargets` (scheduler-events intake) needs two SECURITY DEFINER SQL functions in a web-panel migration:
- `engine.is_space_editor(p_space uuid, p_user uuid) returns boolean`
- `engine.ensure_submission_target(p_owner uuid, p_identifier text, p_space uuid) returns uuid`

Check scheduler-events `rf01-intake-target` to see if it covers them.

### 5i. Open question for Bilal

A new version of a submission whose earlier job is still open returns `409 submission_in_progress` and its files are dropped. `design.md` does not list that response. Needs a decision before the intake step is considered done.

---

## 6. Rules in force

### Landing rule

Each plan lands on main as **one squash commit**:
```
feat(<plan>): <what it does> (<plan> plan, N steps)
```
Body lists steps and requirement IDs covered. Push `archive/<plan>` first, then squash-merge the PR. Never force-push main.

### Review rule (changed 2026-12-03)

- One review per plan, at landing only. No per-step reviews, no second rounds.
- **BLOCK only for:** sandbox escape / secrets / auth bypass, data loss or private data leak, verifier/critical-cell honesty rules, or tests/CI failing.
- Everything else goes in `docs/followups.md`. Never blocks.
- After blockers fixed: builder fixes, `verify.py` passes, land it. No re-review unless the fix touched sandbox security.
- Reviewer: `necro-reviewer` on Sonnet 5.5 (high), given only the plan diff and the relevant requirements.

### Builder model rules

| Step type | Model | Effort |
|---|---|---|
| Hard (sandbox, verifier, repair core, security, cross-spec wiring, DB migrations) | Sonnet 5.5 | high |
| Easy (config, types, docs, simple CRUD, test-only) | Sonnet 5.5 | medium |
| Lint fixes, CI triage, file moves | Haiku 5.5 | low |
| Reviewer | Sonnet 5.5 | high |

### Verify rule

- Up to 5 parallel verify databases, each on its own fresh copy.
- Web checks (Next.js lint + build) skipped for steps that don't touch `apps/web`; always run at landing.
- `python scripts/verify.py` is the single CI command.

### File ownership

- Product code: `services/worker/`, `services/sandbox/`, `apps/web/`, `packages/necromancer-mcp/`, `supabase/`, `recipes/`
- Orchestration: `C:\Users\bilal\workspace\necro-wt\_orch\` (not in this repo)
- `.env.example` blocked by permissions rule — only the user can edit it.
- Each plan's agents write only to their own plan's files.
- Deployment is claimed by another agent (Google Antigravity) from 2026-12-04: `scripts/deploy/`, `docs/deploy.md`, infra config (Vercel project, Supabase migrations applied to the hosted project, EC2 setup) and smoke tests against the live URLs, in its own worktree on `deploy/*` branches. Claude Code does not edit those paths; requests go under "For deploy" below. DAG plan `deployment`: `claimed: antigravity`.

---

## 7. Telegram status

Windows Task Scheduler job `NecroStatusTelegram` runs `_orch/scripts/status_telegram.py` every 15 minutes. It reads `dag.json` and git, posts to chat `7585904126` via `TELEGRAM_BOT_TOKEN`. No model used. Instant alerts (landings, BLOCKs, Senden bekleniyor) come from the orchestrator via `telegram.py`.

---

## 8. GitHub Actions

`.github/workflows/ci.yml` runs `python scripts/verify.py`. The `docker` CI job needs `NECRO_DOCKER_TESTS=1`. E2E (`.github/workflows/e2e.yml`) runs Playwright against the sandbox. Both green on main as of `361ffeb`.

---

## For deploy

Changes Claude Code needs in the deploy-owned paths are listed here for the deploy agent.

- Database (landed with `fix(worker): make the database and blob store settings work with Supavisor and Supabase Storage`): `NECRO_DB_URL_<ROLE>` may use the pooler user `necro_<x>.<project_ref>`. Use the Supavisor session-mode pooler (port 5432) or the direct connection, not transaction mode (6543): the worker sets `TimeZone` and `statement_timeout` with session `SET` after connecting, and server-side prepared statements are off.
- Blob stores (`main`, `paper_texts`, `reports`): each takes `NECRO_BLOB_<N>_BACKEND=s3`, `_S3_ENDPOINT` (`https://<ref>.storage.supabase.co/storage/v1/s3`), `_S3_REGION`, `_S3_BUCKET`, `_S3_ACCESS_KEY_ID`, `_S3_SECRET_ACCESS_KEY`. `paper_texts` needs its own private bucket and its own access key. `_S3_ADDRESSING_STYLE` defaults to `path`; set `virtual` only for real AWS S3.
- `docs/deploy.md` still describes AWS S3 for `paper_texts`: update it.
- `link-pulse` (PR #22, `f4a4f76`): apply new migration `supabase/migrations/20261204200000_link-pulse_link_checks.sql` (`engine.link_checks` table, immutability trigger, and role grants) on hosted Supabase; optional `LINK_PULSE_*` tuning vars were added to `.env.example` (defaults work without overrides; `NECRO_DB_URL_LINK_PULSE` is required by the general worker).
- `verifier` (PR #24, `74c31fd`): apply new migration `supabase/migrations/20261205010000_verifier_tables.sql` (`verifier_private` schema/tables, `engine.critical_cells`, `verifier_private.delete_confidential`, and role grants) on hosted Supabase; keep `verifier_private` excluded from PostgREST exposed schemas (`supabase/config.toml` `[api] schemas`). Worker now depends on `pillow==13.0.0` and `pypdfium2==5.15.2` (rebuild worker image).
- `repair-loop-2` (PR #25, `b05ce99`): no new migrations; registers `repairing`, `recipe_learning`, and confidential cleanup participant `repairer` in `Pool.REPAIRER` (unblocks live EC2 repairer/general worker startup; requires `NECRO_DB_URL_REPAIRER`, `OPENAI_API_KEY_PUBLIC`/`OPENAI_API_KEY_PRIVATE` per pool rules).
- `reports` (PR #30, `4eac01e`): apply new migrations `supabase/migrations/20261205020000_reports_tables.sql` (`reports`, `findings`, `notifications`, `necro_reporter` grants/RLS) and `supabase/migrations/20261205020100_reports_paper_status.sql` (`engine.paper_status` projection) on hosted Supabase. Worker now depends on `reportlab` and `jsonschema` (rebuild worker image). Registers `reported`, `render_pdf`, `notify`, `notify_digest`, `check_failed_notice`, and confidential cleanup participant `reports` in `Pool.VERIFIER` (live EC2 verifier worker is now unblocked; requires `NECRO_DB_URL_REPORTER` plus optional Resend/webhook env vars).
- `web-panel` (PR #33, `3d6236e`): apply 4 new migrations on hosted Supabase in order — `20261205030000_web-panel_tables.sql`, `20261205030100_web-panel_rls.sql`, `20261205030200_web-panel_public_api.sql`, and `20261205030300_web-panel_removals.sql` (panel tables, triggers, Realtime publication on `runs`/`run_stages`/`reports`/`badges`/`paper_status`, RLS & least-privilege engine grants, six `SECURITY DEFINER` public functions, and `removal_requests` + `service_role`-only `request_removal`). Ensure hosted Supabase Auth redirect URLs include `<NEXT_PUBLIC_SITE_URL>/auth/callback` and `<NEXT_PUBLIC_SITE_URL>/auth/confirm`, private buckets `main` and `reports` exist, and Vercel production env vars include `NEXT_PUBLIC_SITE_URL`, `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `REMOVAL_IP_SALT`, and `ORCID_CLIENT_ID`/`ORCID_CLIENT_SECRET`/`ORCID_BASE_URL` (placeholders documented in `.env.example`).
