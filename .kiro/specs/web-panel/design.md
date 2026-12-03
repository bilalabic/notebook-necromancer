# Design Document: web-panel

## Overview

The panel is a Next.js App Router application in `apps/web` (React, TypeScript strict, Tailwind CSS, shadcn/ui), deployed on Vercel, on top of Supabase (Postgres with RLS, Auth, Storage, Realtime). It reads Supabase, writes the panel's own tables and enqueues jobs only through scheduler-events' `public.enqueue_job`; it never runs engine code (R17). Server Components render every page; Client Components are used only for interactive parts (tabs, forms, copy buttons, live timeline, counter).

Security model in one paragraph: the browser holds only the Supabase URL and anon key (R5). Signed-in reads go through RLS policies this spec adds to its own tables and to the resolver, scheduler-events and reports tables the panel reads. Anonymous reads go only through security-definer functions owned by this spec that expose public papers (not confidential, no accepted removal request); `anon` has no privilege on any table. Supabase's default privileges are revoked explicitly on every object this spec creates (X10). The service role key is used only in `server-only` modules for five things: issuing a session after ORCID sign-in and writing `users.orcid` and `users.sign_in_method`, writing channel destinations, calling `request_removal`, and signing private Storage URLs (PDF, resurrection spec, stage logs) after an RLS-checked read. The panel holds no model provider key and never decides whether a confidential job may run (X14).

## Architecture

```
apps/web/
  package.json, package-lock.json, next.config.ts, tsconfig.json, eslint.config.mjs,
  postcss.config.mjs, components.json (shadcn), playwright.config.ts
  app/
    layout.tsx, globals.css                 # dark-first theme, tokens, fonts
    page.tsx                                # landing (R1)
    sign-in/page.tsx, auth/callback/route.ts, auth/confirm/route.ts
    auth/orcid/start/route.ts, auth/orcid/callback/route.ts
    settings/account/page.tsx               # ORCID linking (R3)
    targets/page.tsx, targets/new/page.tsx, targets/[id]/page.tsx, targets/[id]/approval/page.tsx
    board/page.tsx                          # own pulse board (R9)
    explore/page.tsx                        # public board (R10)
    p/[paperId]/page.tsx                    # public health page + removal request (R10, R14, R15)
    papers/[paperId]/reports/page.tsx       # history (R12)
    reports/[reportId]/page.tsx, reports/[reportId]/pdf/route.ts, reports/[reportId]/spec/page.tsx
    runs/[runId]/page.tsx, runs/[runId]/logs/[stageId]/route.ts   # timeline and log link (R13)
    badge/[paperId]/route.ts, badge/criteria/page.tsx   # badge (R14)
    spaces/page.tsx, spaces/[spaceId]/page.tsx          # journal spaces (R16)
    operator/removals/page.tsx              # removal review (R10.6)
  components/
    ui/                                     # shadcn/ui generated components
    status/StatusBadge.tsx, status/PulseLine.tsx, status/FailedCheckNote.tsx
    report/FindingCard.tsx, report/ClaimTable.tsx, report/EnvironmentList.tsx,
    report/LinksSection.tsx, report/CurrentVersion.tsx
    targets/AddTargetTabs.tsx, targets/ApprovalScreen.tsx, targets/TargetSettingsForm.tsx
    board/BoardTable.tsx, board/BoardFilters.tsx, landing/LinkBox.tsx, landing/LiveCounter.tsx
    timeline/Timeline.tsx, common/EngineBanner.tsx, common/CopyButton.tsx, common/QueuedNotice.tsx
  lib/
    supabase/server.ts, supabase/browser.ts, supabase/admin.ts (server-only), env.ts
    inputs.ts           # classify DOI, arXiv, ORCID (checksum), GitHub profile, notebook URLs, ROR
    enqueue.ts          # typed wrapper of public.enqueue_job
    labels.ts           # status palette mapping by public label (labels come from data)
    orcid.ts            # ORCID OAuth client (server-only)
    destinations.ts     # channel destination validation and masking
    removal.ts          # IP hashing and request submission (server-only)
    signed-urls.ts      # key-prefix checks and signed Storage URLs (server-only)
    live.ts             # Realtime subscription with polling fallback
    queries/*.ts        # typed reads per page
  tests/
    unit/*.spec.ts      # Playwright runner, no browser (pure lib tests)
    e2e/*.spec.ts       # Playwright against the local Supabase stack
    e2e/global-setup.ts, e2e/seed.ts, e2e/helpers.ts, e2e/fakes/orcid-server.ts
supabase/
  config.toml           # owned by web-panel (Auth providers, exposed schemas, local buckets)
  migrations/20261205030000_web-panel_tables.sql
  migrations/20261205030100_web-panel_rls.sql
  migrations/20261205030200_web-panel_public_api.sql
  migrations/20261205030300_web-panel_removals.sql
```

```mermaid
flowchart LR
  browser[Browser: anon key only] --> rsc[Server Components / Route Handlers]
  rsc -->|user session, RLS| db[(Supabase Postgres)]
  rsc -->|anon| fns[public definer functions]
  rsc -->|server-only service role| admin[ORCID session and link, destinations, removals, signed URLs]
  rsc -->|rpc, user session| enqueue[public.enqueue_job]
  browser -->|Realtime / polling| live[run_stages, paper counter]
```

Boundary: an ESLint `no-restricted-imports` rule forbids any import resolving into `services/`, `packages/` or `scripts/`, and `lib/supabase/admin.ts`, `lib/orcid.ts`, `lib/removal.ts`, `lib/signed-urls.ts` start with `import "server-only"` (R5.3, R17.1).

## Components and interfaces

### Environment (`lib/env.ts`)

| Variable | Where | Notes |
| --- | --- | --- |
| `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY` | browser and server | the only Supabase values in the bundle (R5.1) |
| `SUPABASE_SERVICE_ROLE_KEY` | server only | admin client |
| `NEXT_PUBLIC_SITE_URL` | both | absolute links, badge snippet |
| `ORCID_CLIENT_ID`, `ORCID_CLIENT_SECRET`, `ORCID_BASE_URL` (default `https://orcid.org`) | server only | tests point `ORCID_BASE_URL` at the fake server |
| `REMOVAL_IP_SALT` | server only | HMAC key for IP hashing |
| `PANEL_LANDING_BOARD_ROWS` (10), `PANEL_LANDING_COUNTER_REFRESH_S` (30), `PANEL_BOARD_PULSE_POINTS` (12), `PANEL_TIMELINE_REFRESH_S` (5), `PANEL_TIMELINE_LOG_LINES` (500), `PANEL_PDF_LINK_TTL_S` (300), `PANEL_REMOVAL_REQUESTS_PER_DAY` (5) | server | defaults are proposals from requirements; the log link uses `PANEL_PDF_LINK_TTL_S` too |
| `PANEL_LINK_FREQUENCIES` (`daily,weekly,monthly`), `PANEL_CODE_FREQUENCIES` (`weekly,monthly,quarterly`) | server | allowed values (R8.2) |

`env.ts` exports `publicEnv` (two names) and `serverEnv()` (guarded by `server-only`); the attended first step adds every name to `.env.example` with empty values. No `OPENAI_*` variable exists in the panel (R17.6, X14).

### Input classification (`lib/inputs.ts`)

```ts
export type ClassifiedInput =
  | { kind: "doi"; value: string }
  | { kind: "arxiv"; value: string }
  | { kind: "orcid"; value: string }                       // checksum ISO 7064 11,2
  | { kind: "github_profile"; login: string }
  | { kind: "ror"; value: string }
  | { kind: "notebook"; source: "kaggle" | "colab" | "github"; url: string };
export function classify(input: string): ClassifiedInput | { kind: "invalid"; accepted: string[] };
```

It mirrors resolver R1's accepted forms (GitHub blob, raw, nbviewer and Colab-GitHub `.ipynb` URLs; Drive-hosted Colab; Kaggle `/code/`) only to give an inline error before enqueueing; the resolver remains the authority on normalization (R1.2, R1.3, R6.5).

### Supabase access

```ts
// lib/supabase/server.ts   createServerClient (@supabase/ssr) with Next cookies; user session; RLS applies
// lib/supabase/browser.ts  createBrowserClient with publicEnv; used only by live.ts and auth buttons
// lib/supabase/admin.ts    "server-only"; createClient(url, SUPABASE_SERVICE_ROLE_KEY, {auth:{persistSession:false}})
```

### Sign-in (R2, R3)

- GitHub and Google: `supabase.auth.signInWithOAuth({provider, options:{redirectTo: /auth/callback}})`; `/auth/callback` exchanges the code (`exchangeCodeForSession`) and redirects to the stored `next` path (R2.6).
- Email link: `signInWithOtp({email, options:{emailRedirectTo: /auth/confirm}})`; `/auth/confirm` calls `verifyOtp({token_hash, type:"email"})`; an expired or used token renders "This link has expired" and creates no session (R2.5).
- ORCID (R2.7, Supabase has no ORCID provider): `/auth/orcid/start` sets a `state` cookie (random, HttpOnly, 10 min) and redirects to `${ORCID_BASE_URL}/oauth/authorize?client_id&response_type=code&scope=/authenticate&redirect_uri&state`. `/auth/orcid/callback` checks `state`, POSTs the code to `${ORCID_BASE_URL}/oauth/token` (server-side, client secret never sent to the browser) and reads the verified `orcid` from the token response. Then, with the admin client: find `users` by `orcid`; if none, create an auth user with email `orcid-<iD>@orcid.invalid` (no mail is ever sent to it) and write `users.orcid` and `sign_in_method = 'orcid'`; issue a session with `auth.admin.generateLink({type:"magiclink", email})` and `verifyOtp({token_hash, type:"magiclink"})` on the server client, which sets the session cookies.
- Linking from `/settings/account` (R3): the same ORCID round trip with `mode=link` in the state; the callback reads the signed-in user id from the session and writes `users.orcid` for that id with the admin client; a unique violation renders "This ORCID iD is linked to another account" (R3.2, R3.3).
- `users.orcid` and `users.sign_in_method` are written only by these service-role callbacks and the `auth.users` insert trigger; `authenticated` has no UPDATE privilege on `users`, so a self-written ORCID cannot exist and `request_removal` can trust `users.orcid` as verified (R10.10).
- `public.users` rows are created by an `auth.users` insert trigger from this spec's migration, recording the provider from `raw_app_meta_data.provider` (R2.2).

### Targets and enqueue (R6, R7, R8, R17, R18)

The panel calls scheduler-events' `public.enqueue_job(p_kind text, p_target_id uuid, p_paper_id uuid, p_level int, p_source text, p_confidential boolean, p_payload jsonb) returns jsonb` through `rpc` with the user session (X9).

```ts
export type EnqueueResult =
  | { job_id: string; status: "queued"; reason: null; earliest_run_at: null }
  | { job_id: string; status: "queued"; reason: "daily_limit"; earliest_run_at: string }
  | { job_id: null; status: "refused"; reason: "forbidden" | "private_key_missing" | string; earliest_run_at: null }
  | { error: "validation"; field: string };
export async function enqueue(client: SupabaseClient, req: {
  kind: "resolve_target" | "institution_search" | "code_pulse" | "full_replication";
  target_id?: string; paper_id?: string; level?: 1 | 2 | 3; payload?: { query?: string; ror_id?: string };
}): Promise<EnqueueResult>;
```

- `enqueue` always passes `p_source = 'panel'` and `p_confidential = false`. `enqueue_job` raises the flag from `papers.confidential` or a submission target and never lets a JWT caller lower it (X7); a JWT caller cannot pass the `submission` source. Whether a confidential job may run (`private_key_missing`) is decided only inside `enqueue_job` from the pools' heartbeats; the panel only renders the result (X14, R17.6).
- Ownership, dedupe and the daily limit are applied by `enqueue_job` (scheduler-events R3, R17).

Server Actions create targets and enqueue in one action:

- Paper tab: DOI, arXiv ID or notebook URL -> `targets(type='paper')` + `resolve_target` (R6.2, R6.3); Person tab: ORCID or GitHub profile -> `type='person'` (R6.4); duplicates hit the unique key `(owner_id, type, identifier)` -> "Already monitored" (R6.6).
- Institution and Sub-unit tabs: `institution_search` with `payload = {query}` or `{ror_id}`, candidates read from `institution_candidates` for the returned `job_id` (polled every 2 s while the job is open); picking an institution on the Sub-unit tab enqueues a second `institution_search` by ROR ID for its children (R7.1-R7.3). ROR sub-unit -> `type='sub_unit'` with ROR; otherwise the approval screen lists `subunit_author_matches`; Approve inserts `subunit_approvals(decision='approved')` and enqueues `resolve_target`; Reject inserts `decision='rejected'`, and the insert trigger sets `targets.active = false` (R7.5-R7.8, R7.10).
- Settings form: frequencies from the allowed lists (defaults `weekly`/`monthly` from column defaults, R8.1, R8.2); "Run critical-cell check" -> `code_pulse` with `level = 2` (R8.7); "Request full replication" -> `full_replication` (R8.3); channel type and destination (R8.5, R8.8).
- Results: `reason = 'daily_limit'` renders `QueuedNotice` with "Daily run limit reached; your request is queued and will run on <date>." (R18); `refused`/`forbidden` and `refused`/`private_key_missing` render the inline messages of Error handling; `error = 'validation'` renders an inline error on the named field.

### Channel destinations (`lib/destinations.ts`)

```ts
export function validateDestination(channel: "slack" | "telegram" | "discord", value: string): string | null;
export function last4(value: string): string;
```

Slack: `https://hooks.slack.com/...`; Discord: `https://discord.com/api/webhooks/...` (also `discordapp.com`); Telegram: `^-?\d{1,20}$`. A Server Action first reads the target (owner) or journal space (editor) through the user session to prove access, then writes the value with the admin client into `channel_destinations` (`owner_id` = the user) and sets `channel`, `destination_id` and `destination_last4` on the target or journal space (R8.6, R8.8, R16.6). `anon` and `authenticated` have no privilege on `channel_destinations`. The engine's notifier reads `channel_destinations` with role `necro_reporter` (reports R16.8).

### Boards, labels and status (R9, R10, R19.2)

- Labels are never computed in the panel: the board, report page, public page and badge display `paper_status.public_label`, `reason_code` and `last_check_failed_at` and the report JSON's labels verbatim (O2, reports R13). `lib/labels.ts` maps a label to a palette token only:

| Public label | Token (`globals.css`) | design.md state |
| --- | --- | --- |
| Reproducible | `--status-revived` | Revived (green) |
| Reproducible with a tested fix | `--status-repairable` | Repairable (amber) |
| Not automatically repairable | `--status-dead` | Dead (gray) |
| Code or data unavailable | `--status-missing` | Data missing (muted red) |
| Not checked yet, Last check failed on <date> | `--status-neutral` (outline) | neutral, until Stitch defines it |

- `PulseLine` draws the last `PANEL_BOARD_PULSE_POINTS` report states as an SVG ECG line: pulse for the two reproducible labels, flatline for the other two, a gap for a failed check (R9.2).
- Own board (`/board`): papers of the user's targets via `target_papers`, with `paper_status` and the latest report's findings count; filters by status, target, level and open findings as URL search params (R9.1-R9.7).
- Public board (`/explore`) and landing slice call `public.public_board()` (R10.1, R1.6).

### Public functions and removal requests (R10, R14, R15)

```sql
-- owned by web-panel; security definer, set search_path = pg_catalog, public;
-- revoke execute ... from public; grant execute to anon, authenticated (first five only)
create function public.is_public_paper(p uuid) returns boolean   -- exists, not confidential, no accepted removal
create function public.public_board() returns table (            -- public papers only, filtered by is_public_paper
  paper_id uuid, title text, doi text, arxiv_id text, public_label text, reason_code text,
  checked_at timestamptz, last_check_failed_at timestamptz, badge_text text, pulse_points jsonb)
create function public.public_paper(p uuid) returns jsonb         -- page payload or null (404)
create function public.public_badge(p uuid) returns jsonb         -- {badge_text, checked_at} or null (404)
create function public.engine_status() returns jsonb              -- {paused boolean}
-- service_role only: revoke execute ... from public, anon, authenticated; grant execute to service_role
create function public.request_removal(p uuid, requester uuid, contact text, ip_hash text) returns text
```

- Anonymous reads use definer functions, not views: a function's body runs as its owner, so the nested `security_invoker` view `paper_status` and the RLS tables below it are read with one well-defined role, and each function filters by `is_public_paper` itself (Decision 2).
- `public_board()` and `public_badge(p)` return `public_label = 'Not checked yet'`, `badge_text = 'Necromancer: Not checked yet'` and `checked_at = null` for a public paper with no `badges` row; `public_badge` returns `null` only when `is_public_paper(p)` is false (R14.3, R14.5).
- `/p/[paperId]` calls `public_paper`; `null` -> `notFound()` (HTTP 404) (R15.3, R10.4).
- "Request removal": a Server Action computes `ip_hash = HMAC-SHA256(REMOVAL_IP_SALT, ip)` from the request headers and calls `request_removal` with the admin client and the signed-in user id from the server session (or null). The function returns `accepted_author` when the user's `users.orcid` (written only by the service role, so verified) appears in `authorships.orcid` for the paper (the paper is hidden at once), otherwise `pending` (contact e-mail required), or `rate_limited` when the hash already has `PANEL_REMOVAL_REQUESTS_PER_DAY` unsigned requests today (R10.4, R10.5, R10.9). `anon` and `authenticated` cannot execute it, so no client can pass a forged `requester` (R10.10).
- `/operator/removals`: only for `users.is_operator`; Accept -> `accepted_operator`, Reject -> `rejected` through a Server Action that rechecks `is_operator` and updates with the user session; the update policy and column grant allow only operators to change `status`, `decided_at`, `decided_by`, and a trigger allows only `pending` -> `accepted_operator` or `rejected`; other users get `notFound()` and the database rejects their updates (R10.6, R10.7).

### Report, history, PDF and resurrection spec (R11, R12)

- The report page renders the stored report JSON (reports' schema version 1) with `FindingCard` (before/after diff, evidence, status text, class, priority, "needs the author's attention"), `ClaimTable` (verdicts, confidence and LLM labels, partial factor, "could not be checked"), `EnvironmentList` with `CopyButton`, `LinksSection` (dead and could-not-check groups, outages), `CurrentVersion` block, publication date with its source and the revision note (R11.1-R11.12). It renders only what the JSON holds; it adds no verdict or label of its own, so a `data_missing` report cannot show a forbidden label (R11.8).
- `/reports/[id]/pdf`: the server reads `reports (id, run_id, pdf_state, pdf_key)` through RLS (403 when no row), checks with `lib/signed-urls.ts` that `pdf_key` starts with `reports/<run_id>/`, then redirects to `storage.from("reports").createSignedUrl(pdf_key, PANEL_PDF_LINK_TTL_S)` made with the admin client; `pdf_state <> 'done'` disables the button with "PDF not available" (R12.2-R12.4).
- `/reports/[id]/spec`: same access check on `resurrection_specs` through RLS; keys must start with `resurrection/<run_id>/`; renders the three Markdown documents from signed URLs as plain text (no HTML from the documents) (R11.9).

### Run timeline and stage logs (R13)

The page lists `run_stages` in state-machine order with `outcome`, `duration_s` and `cost_usd`, and per stage the last `PANEL_TIMELINE_LOG_LINES` lines of its log; a `null` `log_key` shows "log deleted"; a `check_failed` job shows "Check failed" with end time and retry count (R13.1-R13.7). `lib/live.ts` subscribes to Realtime `postgres_changes` on `run_stages` filtered by `run_id` and falls back to polling every `PANEL_TIMELINE_REFRESH_S` when the channel is not `SUBSCRIBED` (R13.2, R19.7). The landing counter uses the same helper's polling path on `public_board()` counts (R1.6).

Stage logs (X8): scheduler-events writes each stage log to `logs/<run_id>/<stage>.log` in store `main` (general and repairer pools) or `reports` (verifier pool) and records `run_stages.log_store` and `run_stages.log_key`. In production both stores are private Supabase Storage buckets named `main` and `reports`, which the engine reaches through the S3-compatible endpoint; locally `config.toml` declares both buckets private. `signLogUrl(runId, stageId)` in `lib/signed-urls.ts`:

1. reads `run_stages (id, run_id, log_store, log_key)` for `stageId` with the user session, so RLS decides access; no row -> 404;
2. `log_key` null -> "log deleted";
3. refuses unless `row.run_id = runId`, `log_store` is `main` or `reports`, and `log_key` starts with `logs/<run_id>/` and contains no `..` segment; a refusal is logged and shows "log unavailable";
4. signs only that key with the admin client for `PANEL_PDF_LINK_TTL_S`; the timeline fetches the signed URL server-side for the tail, and `/runs/[runId]/logs/[stageId]` redirects to it for the full log.

No other key of `main` (fix bundles, intake code, snapshots) is ever signed (R13.4, R13.8).

### Badge (R14)

`/badge/[paperId]` is a Route Handler returning `image/svg+xml` built from `public_badge(p)` (`badge_text`, and `checked_at` formatted as "Dec 3, 2026" when present), cache `max-age=3600`; `null` -> 404 (R14.1, R14.3, R14.5). The public page shows the Markdown snippet `[![<badge text>](<site>/badge/<id>)](<site>/p/<id>)` with `CopyButton` (R14.2). `/badge/criteria` states the criteria (labels and levels as defined by reports) and the issuer "Notebook Necromancer, Ilynt Labs" (R14.4).

### Journal spaces (R16)

`/spaces` lists spaces where the user is in `journal_space_editors`; `/spaces/[id]` lists confidential submissions (targets with that `journal_space_id`), run state, report link, "Check failed on <date>" for failed jobs, and the space's channel form. Editors are added only by migration or service role; no UI control exists (R16.7). Non-editors get `notFound()` (R16.2).

### Engine banner (R17)

`EngineBanner` calls `public.engine_status()`, a definer function over scheduler-events' `public.worker_status` view: `paused` is true when no row has `state = 'running'` and `stale = false`, `stale` being computed by scheduler-events with its single `worker_stale_after` setting. It shows "The engine is paused; new requests are queued." (R17.3). Pages never call the engine; everything they show is stored data, so they render with no worker running (R17.4, R17.5).

### Design system (R19)

`globals.css` defines the tokens as CSS variables: dark background as default (`<html class="dark">` unless a stored preference says otherwise), the single "life" green accent, the five status tokens, `--font-heading` (serif), `--font-ui` (sans), `--font-mono`; fonts via `next/font/google` (interim choices: Source Serif 4, Inter, JetBrains Mono) until the Stitch `DESIGN.md` replaces the tokens. Components use only tokens, so replacing `design.md` changes `globals.css` alone. Layout targets 1440 px with a tablet breakpoint at 768 px.

## Data model

Migrations (owner web-panel; timestamps after every engine spec's migrations, W4). Every migration ends with explicit revokes for the objects it creates, because Supabase's default privileges grant `anon` and `authenticated` all rights on new `public` tables and `EXECUTE` on new functions (X10).

`20261205030000_web-panel_tables.sql`

| Table | Columns |
| --- | --- |
| `public.users` | `id uuid pk references auth.users on delete cascade`, `sign_in_method text not null`, `orcid text unique check (orcid ~ '^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$')`, `is_operator boolean not null default false`, `created_at timestamptz not null default now()` |
| `public.journal_spaces` | `id uuid pk default gen_random_uuid()`, `name text not null`, `intake_owner_id uuid references public.users` (the editor recorded as owner and requesting account of intake targets), `channel text check in ('slack','telegram','discord')`, `destination_id uuid references channel_destinations`, `destination_last4 text`, `created_at timestamptz not null default now()` |
| `public.journal_space_editors` | `space_id uuid references journal_spaces on delete cascade`, `user_id uuid references public.users on delete cascade`, `added_at timestamptz not null default now()`, pk `(space_id, user_id)` |
| `public.channel_destinations` | `id uuid pk default gen_random_uuid()`, `owner_id uuid not null references public.users`, `channel text not null check in ('slack','telegram','discord')`, `value text not null`, `created_at timestamptz not null default now()` |
| `public.targets` | `id uuid pk default gen_random_uuid()`, `owner_id uuid not null references public.users`, `type text not null check in ('paper','person','institution','sub_unit')`, `identifier text not null`, `notebook_url text`, `ror_id text`, `subunit_selection jsonb`, `link_frequency text not null default 'weekly'`, `code_frequency text not null default 'monthly'`, `channel text check in ('slack','telegram','discord')`, `destination_id uuid references channel_destinations`, `destination_last4 text`, `journal_space_id uuid references journal_spaces`, `submission_id text`, `confidential boolean generated always as (journal_space_id is not null) stored`, `active boolean not null default true`, `created_at timestamptz not null default now()`; unique `(owner_id, type, identifier)`; unique `(journal_space_id, submission_id)`; check `(submission_id is null) = (journal_space_id is null)`; no due-time columns (R4.7) |
| `public.subunit_approvals` | `target_id uuid pk references targets on delete cascade`, `decision text not null check in ('approved','rejected')`, `decided_by uuid not null references public.users`, `decided_at timestamptz not null default now()` (one row per target, R7.8) |

Frequencies are stored as the names of `PANEL_LINK_FREQUENCIES` and `PANEL_CODE_FREQUENCIES` (`daily`, `weekly`, `monthly`, `quarterly`); scheduler-events maps the names to intervals. A submission target is a `targets` row with `journal_space_id` and `submission_id` set; scheduler-events' intake inserts it with `type = 'paper'`, `identifier = submission_id`, `owner_id = journal_spaces.intake_owner_id`, and `targets.confidential` is then true.

Functions and triggers (all `security definer`, `set search_path = pg_catalog, public`, `revoke execute ... from public, anon, authenticated`): `public.handle_new_auth_user()` inserts `public.users` on `auth.users` insert; `public.guard_is_operator()` refuses changes to `is_operator` unless `current_user` is `postgres` or `service_role` (R4.9, a second layer behind the missing UPDATE grant); `public.apply_subunit_decision()` sets `targets.active = false` after a `decision = 'rejected'` insert (R7.7).

Privileges in this migration (R4.10, R8.8, R10.10):

- `revoke all on users, journal_spaces, journal_space_editors, channel_destinations, targets, subunit_approvals from anon, authenticated`.
- `authenticated`: `select` on `users`, `journal_spaces`, `journal_space_editors`, `targets`, `subunit_approvals`; `insert (owner_id, type, identifier, notebook_url, ror_id, subunit_selection, link_frequency, code_frequency)` and `update (link_frequency, code_frequency)` and `delete` on `targets`; `insert (target_id, decision, decided_by)` on `subunit_approvals`. No `insert`, `update` or `delete` on `users` (so neither `orcid` nor `sign_in_method` can be self-written), and nothing on `channel_destinations`.
- `service_role` keeps its default rights (auth callbacks, destinations, `request_removal`).

`20261205030100_web-panel_rls.sql`: RLS is enabled on every panel table in the first migration; this migration adds the policies and the cross-spec grants. The resolver, scheduler-events and reports tables keep their owners' grants and RLS; this spec adds only `select` policies to them.

- helper `public.can_see_paper(p uuid) returns boolean` (security definer, `execute` to `authenticated` only): the user owns a target linked to `p` in `target_papers`, or `is_public_paper(p)`, or the user edits the journal space of a target linked to `p`. Helper `public.is_operator() returns boolean` (same grants).
- `targets`: select where `owner_id = auth.uid()` or the user edits `journal_space_id`; insert `with check (owner_id = auth.uid() and journal_space_id is null and submission_id is null and (destination_id is null or destination_id in (select id from channel_destinations where owner_id = auth.uid())))`; update and delete `using (owner_id = auth.uid() and journal_space_id is null)` (R4.2, R4.11, R16).
- `users`: select own row (R4.9). `journal_spaces`, `journal_space_editors`: select where the user is an editor of the space. `subunit_approvals`: select and insert where the target is owned and `decided_by = auth.uid()`.
- `channel_destinations`: no policy (R8.8).
- `papers`, `artifacts`, `authorships`: select where `can_see_paper(paper_id)` (R4.4).
- `runs`, `run_stages`: select where `can_see_paper(runs.paper_id)`. `jobs`: select where `requesting_account = auth.uid()`, or `can_see_paper(paper_id)`, or the job's target is owned or edited by the user (R4.4, R4.8).
- `reports`, `badges`: select where `can_see_paper(paper_id)`; `findings`, `resurrection_specs`: select where `can_see_paper` of the run's paper; confidential rows are therefore visible only to editors and owners (R4.4, R16.3).
- `institution_candidates`: select where the job's `requesting_account = auth.uid()`; `subunit_author_matches`: select where the target is owned (R7).
- No policy and no grant on `claims` or `claim_results` (they live in `verifier_private`, R4.5).
- Engine-role grants (X10, X9): `necro_reporter` `select (id, channel, destination_id, journal_space_id)` on `targets`, `select (id, name, channel, destination_id)` on `journal_spaces` (it has no `journal_space_id` column; its own `id` is the space id), and `select` on `channel_destinations`; `necro_scheduler` `select, insert` on `targets` and `select` on `journal_spaces`; `necro_resolver` `select` on `targets` and `subunit_approvals`.
- `alter publication supabase_realtime add table public.run_stages` (publication membership only).

`20261205030200_web-panel_public_api.sql`: `is_public_paper`, `public_board()`, `public_paper(uuid)`, `public_badge(uuid)`, `engine_status()` as above; `revoke execute ... from public`, then `grant execute` to `anon` and `authenticated` on these five only; `anon` has no privilege on any table (R10.1, R10.2, R14, R15, R17.3).

`20261205030300_web-panel_removals.sql`: `public.removal_requests` (`id uuid pk`, `paper_id uuid not null`, `requester_user_id uuid`, `contact_email text`, `ip_hash text not null`, `status text check in ('pending','accepted_author','accepted_operator','rejected')`, `created_at`, `decided_at`, `decided_by`), check `requester_user_id is not null or contact_email is not null`; `request_removal(...)` with `revoke execute ... from public, anon, authenticated` and `grant execute ... to service_role`; `revoke all on removal_requests from anon, authenticated`, then `authenticated` `select` and `update (status, decided_at, decided_by)`; RLS: operators select and update, requesters select their own; a trigger (definer, execute revoked) allows only `pending` -> `accepted_operator` or `rejected`; no direct insert (only the function) (R10.4-R10.10).

`supabase/config.toml` (attended step 1, `supabase init`): `[api] schemas = ["public", "graphql_public"]` (never `engine` or `verifier_private`), `[auth.external.github]`, `[auth.external.google]` with `env(...)` credentials, email OTP enabled with the local Mailpit for tests, `site_url` and redirect URLs for `localhost:3000`, and private buckets `[storage.buckets.main]` and `[storage.buckets.reports]` (`public = false`) for local runs; `storage.objects` gets no policy for them, so only the service role reads them.

Interfaces used from other specs (X9: the creating spec owns the names): scheduler-events' `public.enqueue_job` with the arguments and results above; `jobs (id, kind, status, target_id, paper_id, run_id, requesting_account, attempt_count, updated_at)`; `runs (id, paper_id, confidential, closed_reason, failed_at, cost_usd, elapsed_s)`; `run_stages (id, run_id, stage, outcome, started_at, ended_at, duration_s, cost_usd, log_store, log_key)`; `worker_heartbeats.state` (`running`, `stopped`) and `public.worker_status.stale`. reports' `paper_status`, `reports`, `findings`, `badges`, `resurrection_specs`. Resolver's `papers (id, confidential, ...)`, `target_papers`, `authorships`, `institution_candidates`, `subunit_author_matches`. If a merged migration names a column differently, step t08 (public functions, `engine_status`) and step t13 (`enqueue`) adapt their SQL and query modules after a stop-and-report; no other step depends on those names.

## Error handling

| Situation | Result |
| --- | --- |
| Invalid input | inline error naming accepted formats, nothing created (R1.3, R6.5) |
| Enqueue `error = 'validation'` | inline error on the named field |
| Enqueue over the daily limit | "queued" with the date; never an error page (R18.3) |
| Enqueue `refused` / `forbidden` | inline "You can only check your own targets." |
| Enqueue `refused` / `private_key_missing` | inline "Confidential checks are not available right now; nothing was queued." |
| Resource not visible | `notFound()` (404) for pages; 403 for the PDF route (R12.3) |
| Log key outside `logs/<run_id>/` or unknown store | "log unavailable", logged, nothing signed (R13.8) |
| ORCID state mismatch, token error | sign-in page with "ORCID sign-in failed"; no session |
| Realtime unavailable | polling fallback (R19.7) |
| Engine down | banner; stored pages render (R17) |

## Testing strategy

- `tests/unit` (Playwright runner, no browser): `classify` for every accepted and rejected form, ORCID checksum, destination validation and masking, label-to-token mapping, enqueue result handling (each result shape), badge SVG text, the key-prefix checks of `signed-urls.ts` (foreign run id, `..`, other store, other prefix).
- `tests/e2e` (Playwright, Chromium) against the local Supabase stack (`supabase start`, `supabase db reset` applies every migration). The harness step (t05) writes `global-setup.ts`, `helpers.ts`, the fake ORCID server and `seed.ts`; later steps add their synthetic rows to `seed.ts` (users of each role, targets, papers, reports, runs, stages with log objects, jobs, heartbeats, removal requests) through the admin client. Mailpit for email links; GitHub and Google checked up to the provider redirect URL (their real consent pages are not automated) and post-login behaviour with seeded sessions.
- Grant and RLS tests: helpers sign in as each seeded role and query through supabase-js, asserting rows or errors exactly as R4, R10, R15, R16 list, including `anon`: permission denied for `anon` on every panel table (including `channel_destinations`); `update users set orcid` and `sign_in_method` refused for `authenticated`; `rpc('request_removal')` refused for `anon` and `authenticated`; a `targets` insert with another owner, a journal space, a submission id or another user's destination refused.
- Build test: after `next build` with a synthetic service role key and ORCID secret, a unit test scans `.next/static` for the values and the variable names (R5.2, R2.7).
- Design compliance: `@axe-core/playwright` WCAG AA scan per screen; viewport checks at 1440x900 and 768x1024 for the primary actions listed in R19.4; computed colours compared with the CSS variables (not hard-coded values); keyboard traversal with visible focus (R19).
- CI: `scripts/verify.py` runs lint, typecheck and build in the `verify` job (W6); the attended step t05 adds a `web-e2e` job that starts the Supabase stack and runs `npx playwright test`.

## Decisions

1. **ORCID as a server-side OAuth flow that issues a Supabase session.** Choice: own `/auth/orcid/*` routes, admin `generateLink` + `verifyOtp` to create the session; ORCID-only accounts get a non-deliverable `orcid-<iD>@orcid.invalid` e-mail. Alternatives: a custom OIDC provider in Supabase (not available for ORCID in Supabase Auth); a separate session system (two auth models). Reason: one Supabase session model for every method; the placeholder e-mail is never used for mail.
2. **Anonymous reads only through definer functions.** Choice: `public_board()`, `public_paper`, `public_badge`, `is_public_paper`, `engine_status()`, executable by `anon`; no `anon` privilege on any table or view. Alternatives: `anon` policies on resolver and reports tables (a forgotten policy leaks confidential papers); a `security_barrier` view running as its owner (X10 asks for `security_invoker` views over RLS tables, and how a nested `security_invoker` view such as `paper_status` resolves its role inside a definer view is easy to get wrong). Reason: the public surface is one reviewed file, every function filters by `is_public_paper`, and a function body runs as one known role.
3. **Removal requests through one service-role-only function.** Choice: the Server Action passes the session's user id and an HMAC of the IP; `EXECUTE` is revoked from `public`, `anon` and `authenticated`, and `users.orcid` is writable only by the service role. Alternatives: direct inserts under RLS. Reason: status (`accepted_author` vs `pending`) and the rate limit must be computed with data the requester cannot forge.
4. **Playwright for unit and e2e tests.** Choice: one runner (`@playwright/test` projects `unit` and `e2e`) plus `@axe-core/playwright`. Alternatives: Vitest for units. Reason: tech.md names Playwright for the web; one fewer dependency.
5. **Private Storage buckets `main` and `reports` with signed URLs for checked keys only.** Choice: PDFs, resurrection documents and stage logs are served by short-lived signed URLs created after an RLS read returned the key, and only for keys under `reports/<run_id>/`, `resurrection/<run_id>/` or `logs/<run_id>/` of that run. Alternatives: proxying file bytes through the route; signing any key the engine recorded. Reason: no large responses through Vercel functions, links expire (R12.2), and the service role never signs fix bundles, snapshots or intake code that share `main`.

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | `app/page.tsx`, LinkBox, LiveCounter, inputs | `unit/inputs.spec.ts`, `e2e/landing.spec.ts` |
| R2 | sign-in, auth routes, orcid | `e2e/sign-in.spec.ts`, `e2e/orcid-sign-in.spec.ts`, `unit/bundle-scan.spec.ts` |
| R3 | settings/account | `e2e/orcid-link.spec.ts` |
| R4 | migrations tables, grants and RLS | `e2e/schema.spec.ts`, `e2e/rls-smoke.spec.ts`, `e2e/rls.spec.ts` |
| R5 | supabase clients, env | `unit/bundle-scan.spec.ts` |
| R6, R7 | targets pages, enqueue | `e2e/add-target.spec.ts`, `e2e/subunit.spec.ts` |
| R8 | TargetSettingsForm, destinations | `e2e/target-settings.spec.ts`, `unit/destinations.spec.ts` |
| R9 | board | `e2e/board.spec.ts` |
| R10 | explore, public page, removals | `e2e/public-board.spec.ts`, `e2e/removal-sql.spec.ts`, `e2e/removal.spec.ts`, `e2e/rls.spec.ts` |
| R11 | report page | `e2e/report.spec.ts`, `e2e/report-sections.spec.ts` |
| R12 | history, PDF route | `e2e/report-history.spec.ts` |
| R13 | timeline, live, signed-urls | `e2e/timeline.spec.ts`, `unit/signed-urls.spec.ts` |
| R14 | badge route, criteria, `public_badge` | `e2e/public-views.spec.ts`, `e2e/badge.spec.ts`, `unit/badge.spec.ts` |
| R15 | public page | `e2e/public-page.spec.ts` |
| R16 | spaces | `e2e/spaces.spec.ts` |
| R17 | EngineBanner, enqueue, ESLint rule | `e2e/engine-down.spec.ts`, `unit/enqueue.spec.ts`, lint |
| R18 | QueuedNotice | `e2e/daily-limit.spec.ts` |
| R19 | globals.css, components | `e2e/design.spec.ts` |
