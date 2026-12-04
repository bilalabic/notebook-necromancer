# Deployment Status

Live rollout tracker for Notebook Necromancer (`docs/deploy.md`). Every entry records observed state only; no step is marked done until verified against the live target.

- **Active branch:** `deploy/live-status` (PR #19 merged to `main` via rebase at `7811ec4`)
- **Base commit on `main`:** `7811ec4` (post-merge CI `47309081675` and E2E `47309081792` both green)
- **Last updated:** 2026-12-04

## Live Targets

| Target | Scope | Status | Verification / Notes |
| --- | --- | --- | --- |
| Vercel Panel (`apps/web`) | Project config (`apps/web`, Next.js, Node `24.x`, GitHub `main`), 7 prod env vars, live deploy | **Live** | `https://notebook-necromancer.vercel.app` (`dpl_DMwbFXbzXSXkRH9RPW2BxoYpraB4` READY): `GET /`, `/explore`, `/p/emogi` -> HTTP 200; `/p/nonexistent-id-check` -> HTTP 404; `vercel_setup.py verify` PASS; 7/7 prod env vars configured (3 public, 4 sensitive) |
| Supabase DB (`gnwommlromhbsvigidej`) | Apply 10 migrations on `main` (`20261203000000`–`20261204100200`) | **Live & Verified** | `migrate.py --apply` exit 0 (10/10 applied, idempotency dry-run `upToDate: true`, IPv4 Supavisor pooler without `config.toml`); `schema_migrations` 10/10, 11 `public` tables, 25 `engine` tables, `verifier_private` schema present |
| Supabase DB roles & pooler | Passwords for 7 `necro_*` roles; Supavisor session pooler (`:5432`) | **Live & Verified** | 7/7 `necro_*` `LOGIN NOINHERIT` roles verified via `necromancer_worker.core.db.connect` over `aws-0-eu-central-1.pooler.supabase.com:5432` (`current_user` bare role, `TimeZone=UTC`, `statement_timeout=30s`) both locally and from EC2 arm64 `worker:local` |
| Supabase Storage & Auth | Private buckets (`main`, `reports`, `paper_texts`), 3 distinct S3 keys, Auth URLs & OAuth/SMTP | **Live (Storage) / Partial (Auth)** | 3/3 private buckets (`main`, `reports`, `paper_texts`, `public=False`) with 3 distinct S3 keys (`path` addressing) verified `HeadBucket` & `ListObjectsV2` HTTP 200 locally and from EC2 `worker:local`; Auth `site_url` & `uri_allow_list` verified live. Pending before judging: GitHub/Google OAuth, custom SMTP, ORCID redirect URI |
| Demo Data Seed | Load public demo paper metadata (`scripts/deploy/seed/demo_papers.json`, 9 rows) | **Live & Verified** | Seeded via `reports_seed.py import --demo-papers --apply` over Supavisor `:5432` (dry-run + apply + idempotent re-apply all exit 0; `public.papers=9`, zero fabricated runs or reports) |
| AWS EC2 (`t4g.large`, arm64) | Ubuntu 26.04.1 LTS host, `setup.sh` / `update.sh`, `/opt/notebook-necromancer/.env`, `gate`/`egress`/`intake`/`sandbox`, `necromancer.service` | **Live (Infra, Intake & Smoke Verified)** | Updated via `update.sh origin/main` to `7811ec4`; `.env` installed (`600 necro:necro`, 40 server keys); `gate` (`DOCKER_GID=987`, `/_ping` 200, `/containers/json` 403), `egress` (403/200), and `intake` (`127.0.0.1:8085`, `GET /` 404, `GET /intake/submission` 405) running live; `py3.8`–`py3.12` arm64 images warm (`25%` disk, 0 leaked containers); `setup.sh` updated to `chown 10001:10001` engine volumes. `worker*` pools await upstream `recipe_learning` registration |
| GHCR Multi-Arch Images | `.github/workflows/release-images.yml` (`linux/amd64` + `linux/arm64`) | **Partial (5/6)** | Run `47306896463` on `213e929`: `py3.8`, `py3.9`, `py3.10`, `py3.11`, `py3.12` published; `py3.7` failed upstream (`uv python install "3.7"` unavailable for `cpython-3.7-linux-x86_64-gnu`, outside deploy scope) |

### Migrations Applied on Live Supabase (`7811ec4`)

1. `20261203000000_worker-foundation_roles_schemas.sql` — applied
2. `20261203200000_resolver_core.sql` — applied
3. `20261203200100_resolver_private.sql` — applied
4. `20261203200200_engine_rls_policies.sql` — applied
5. `20261204010000_code-pulse_tables.sql` — applied
6. `20261204040000_repair-loop_model_calls.sql` — applied
7. `20261204040100_repair-loop_repair_tables.sql` — applied
8. `20261204100000_scheduler-events_queue.sql` — applied
9. `20261204100100_scheduler-events_queue_functions.sql` — applied
10. `20261204100200_scheduler-events_enqueue.sql` — applied

## Verified Live Rollout Details (2026-12-04)

- **Vercel Panel (`https://notebook-necromancer.vercel.app`):**
  - Project `notebook-necromancer` linked to `bilalabic/notebook-necromancer` (`main`), `rootDirectory=apps/web`, `framework=nextjs`, `nodeVersion=24.x`; `scripts/deploy/vercel_setup.py verify` passes.
  - Fixed a live Vercel REST API issue in PR #19 (`7811ec4`): `POST /v11/projects` rejects `nodeVersion` with HTTP 400, so `vercel_setup.py` now sets `nodeVersion: "24.x"` via `PATCH /v9/projects/<name>` right after creation.
  - 7 production env vars configured (`NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `NEXT_PUBLIC_SITE_URL` public; `SUPABASE_SERVICE_ROLE_KEY`, `ORCID_CLIENT_ID`, `ORCID_CLIENT_SECRET`, `REMOVAL_IP_SALT` sensitive; optional `ORCID_BASE_URL` skipped).
  - Live deployment `dpl_DMwbFXbzXSXkRH9RPW2BxoYpraB4` (`READY`) verified by both deployment and independent verifier checks (`/` 200, `/explore` 200, `/p/emogi` 200, `/p/nonexistent-id-check` 404).
- **Supabase (`gnwommlromhbsvigidej`):**
  - Applied all 10 migrations via `scripts/deploy/migrate.py --apply` (`supabase@3.5.0`, IPv4 Supavisor discovery without `supabase/config.toml`) and confirmed idempotency (`upToDate: true`).
  - Verified live schema over Supavisor session pooler (`aws-0-eu-central-1.pooler.supabase.com:5432`): 10/10 rows in `supabase_migrations.schema_migrations`, 7/7 `necro_*` `LOGIN NOINHERIT` roles, 11 `public` tables, 25 `engine` tables, and `verifier_private` schema.
  - Configured passwords for all 7 `necro_*` roles (`necro_resolver`, `necro_link_pulse`, `necro_code_pulse`, `necro_repairer`, `necro_verifier`, `necro_reporter`, `necro_scheduler`) and verified `necromancer_worker.core.db.connect` (`current_user` bare role, `TimeZone=UTC`, `statement_timeout=30s`) 7/7 PASS locally and from EC2 arm64 `worker:local`.
  - Created and verified all 3 private Storage buckets (`main`, `reports`, `paper_texts`, `public=False`) on Supabase Storage (`https://gnwommlromhbsvigidej.storage.supabase.co/storage/v1/s3`, `eu-central-1`, `addressing_style=path`) with 3 distinct S3 access keys (`WorkerSettings.from_env()` aliasing check PASS; `HeadBucket` & `ListObjectsV2` HTTP 200 locally and from EC2 `worker:local`).
  - Seeded all 9 curated demo papers from `scripts/deploy/seed/demo_papers.json` (`reports_seed.py import --demo-papers --apply`, idempotent re-run verified).
  - Auth config updated and verified (`site_url=https://notebook-necromancer.vercel.app`, `uri_allow_list` set per `docs/deploy.md` §2). Manual Dashboard items still pending before judging: GitHub OAuth, Google OAuth, custom SMTP, and ORCID redirect URI (`https://notebook-necromancer.vercel.app/auth/orcid/callback`).
- **AWS EC2 (`t4g.large`, Ubuntu 26.04.1 LTS `resolute`, `aarch64`):**
  - Provisioned cleanly with `setup.sh` (Docker Engine `29.10.1`, Docker Compose `v5.8.1`, `/etc/docker/daemon.json` log rotation, `4.0 GiB` `/swapfile`, user `necro` in `docker` group GID `987`, `necromancer.service` enabled) and updated to `7811ec4` via `update.sh origin/main`.
  - `/opt/notebook-necromancer/.env` atomically updated (`600 necro:necro`, 40 server keys: 11 base/API/panel keys + 7 `NECRO_DB_URL_*` Supavisor `:5432` DSNs + 22 `NECRO_BLOB_*` keys; zero deploy-only tokens). Verified directly from EC2 arm64 `worker:local`: `compose.sh config --quiet` PASS, `WorkerSettings.from_env()` PASS, 7/7 Supavisor DB roles PASS, 3/3 S3 buckets HTTP 200 PASS.
  - Live running services (`compose.sh ps -a`, `3` containers total, `0` leaked sandbox containers, `12G / 48G` disk used = `25%`):
    - `gate` (auto-detected `DOCKER_GID=987`, `groups=999(dockersock),987`): `GET /_ping` -> `200 OK`, `GET /containers/json` -> `403`.
    - `egress`: `GET /` -> `403`, `CONNECT example.com:443` -> `403`, `CONNECT pypi.org:443` -> `200`.
    - `intake` (`127.0.0.1:8085->8085/tcp`): `GET /` -> `404 {"error":"not_found"}`, `GET /intake/submission` -> `405 {"error":"method_not_allowed"}` (`Allow: POST`).
  - Native & GHCR `linux/arm64` images warm on EC2: `worker:local`, `gate:local`, `sandbox:local`, plus all 5 `gate`-allowed `sandbox:py3.8`–`py3.12` tags verified offline (`--network none --read-only`: `3.8.20`, `3.9.25`, `3.10.22`, `3.11.18`, `3.12.16` on `aarch64`).
  - Fixed named Docker volume mountpoint ownership (`necro_runs`, `necro_envs`, `necro_data` -> `chown 10001:10001`) in `scripts/deploy/ec2/setup.sh` after first live `code-pulse` run hit `PermissionError` on fresh root-owned volumes.
  - Health endpoint reality: no public HTTP `/health` endpoint exists on `main`; EC2 security group remains SSH-only (TCP 22 from operator `/32`), with liveness verified via SSH (`systemctl`, `compose.sh ps`, internal `gate /_ping`, loopback `intake` `:8085`) and `public.worker_heartbeats` once workers run.

## Live Smoke Tests (Demo Papers, 2026-12-04 on `7811ec4`)

Executed live on EC2 `t4g.large` (`linux/arm64`) against live Supabase (`gnwommlromhbsvigidej`), live Supabase S3 (`main`, `paper_texts`), live `gate:2375`, live `egress:3128`, and warm arm64 `sandbox:py3.8`–`py3.12` containers. Every outcome below is the exact observed runtime result; unlanded specs (`link-pulse`, `repair-loop` part 2 / `recipe_learning`, `verifier`, `reports`, `web-panel`) were not run and no outcomes were fabricated.

- **Live `scheduler tick` (`necro_scheduler` over Supavisor `:5432`):** Connected cleanly and called `public.catalog_targets()`, which truthfully raised `UndefinedTable: relation "public.targets" does not exist` (unlanded `web-panel` migration).
- **Live `resolver` (`scheduler.wiring.resolver.build_runtime` + `run_resolving`, wired with `mcp_sources` + live Supabase + `paper_texts` S3):**
  - **EMOGI** (`10.1038/s42256-021-00325-y`, `1.12s`): `outcome=done`, `reason=resolved`; OpenAlex `200` (`W3156270925`, `oa_pdf=None`), Crossref `200`, DataCite `404`, `publication_date=2021-04-12`, `authorships=4`, `paper_text_status=unavailable`, `code_link_status=code_link_not_found`, `artifacts=0`, `S3 paper_texts=0`.
  - **movie-scene** (`10.1371/journal.pone.0228579`, `0.46s`): `outcome=done`, `reason=resolved`; OpenAlex `200` (`W3006623124`, OA PDF URL discovered), Crossref `200`, DataCite `404`, `publication_date=2020-02-11`, `authorships=3`, `paper_text_status=unavailable`, `code_link_status=code_link_not_found`, `artifacts=0`, `S3 paper_texts=0` (OA PDF not downloaded due to Upstream Finding #1 below).
- **Live `code-pulse` Level 1 (`building_environment` + `running`, through live `gate:2375` + `egress:3128` + arm64 `sandbox:py3.8`):**
  - Because `resolver` found 0 code artifacts (Upstream Finding #1), `PgCodePulseStore` rejected `snapshot_id`/`reason_code` (Upstream Finding #2), and `link-pulse` is unlanded, the live sandbox trials used transparent in-memory smoke adapters (supplying curated repos from `docs/demo-papers.md` without altering `public.artifacts`, direct HTTP HEAD link check without `link-pulse` recovery, and stripping the two non-persisted `code_runs` fields) while writing real outputs to Supabase `engine.*` and S3 `main`.
  - **Sandbox & artifact verification:** `7` ephemeral `linux/arm64` sandbox containers created, started, waited on, log-read, and deleted cleanly through `gate` + `egress` (`0` leaked); Supabase `engine.*` recorded `code_runs=2`, `cells=59` (`50` + `9`), `environments=1` (`linux/arm64`, `py3.8`, `status=failed`), `executions=0`, `cell_runs=0`; Supabase S3 `main` bucket stored `17` real objects (`4` `snapshot.tar` archives, `1` `lock.txt`, `12` compile/venv/install logs).

| Paper | DOI | Repository & Commit | Notebook | Stage Run | Observed Live Result |
| --- | --- | --- | --- | --- | --- |
| EMOGI: multiomics GCN for cancer genes | `10.1038/s42256-021-00325-y` | `schulter/EMOGI` @ `23ccd979` | `example/create_toy_example.ipynb` (`9` cells) | `resolver` (`1.12s`) + `code-pulse` L1 (`12.27s`) | `resolver`: OpenAlex/Crossref metadata + `4` authorships. `code-pulse`: `building_environment` -> `failed` (`compile_unpinned_failed`, `error_class=environment`: `deepexplain` not found on PyPI; matches `docs/demo-papers.md`; `level0_label` flagged 14 missing external data paths); `running` skipped. |
| Towards story-based classification of movie scenes | `10.1371/journal.pone.0228579` | `llafcode/The_FSD_dataset` @ `7a1af830` | `Story Related Scene Classification in the Flintstones.ipynb` (`50` cells) | `resolver` (`0.46s`) + `code-pulse` L1 (`19.88s`) | `resolver`: OpenAlex OA PDF URL found + `3` authorships (PDF download unconfigured). `code-pulse`: `level0_label="Ready to run"`; `py3.8` (`sandbox:py3.8`, `aarch64`) resolved 16 Feb-2020 PyPI packages via `egress:3128`; `building_environment` -> `failed` (`install-unpinned_failed`, `error_class=environment`: `xgboost==0.90` sdist has no `linux/arm64` wheel and slim sandbox lacks `make`/C++ build tools); `running` skipped. |

## Upstream Findings for `[DEV]` (Non-Deploy Paths)

Issues observed during live deployment and smoke testing that live outside `scripts/deploy/`:

1. **`resolver` OA PDF downloader not wired (`services/worker/src/necromancer_worker/scheduler/wiring/resolver.py`):** `build_runtime()` leaves `sources.downloader` as `NotConfiguredDownloader`, so OA PDFs returned by OpenAlex (such as movie-scene `10.1371/journal.pone.0228579`) are never downloaded and PDF code-availability extraction never runs.
2. **`PgCodePulseStore` field mismatch (`code_pulse/snapshot.py` vs `code_pulse/pg_store.py`):** `snapshot.py` (`:194`, `:232`) calls `update_code_run(..., snapshot_id=..., reason_code=...)`, but `pg_store.py` (`:206`) rejects both fields (`ValueError: code_runs does not store 'snapshot_id'`), causing unmodified live runs to fail right after uploading `snapshot.tar` to S3.
3. **Sandbox arm64 build tools & `py3.7` image (`services/sandbox/Dockerfile`, `.github/workflows/release-images.yml`):**
   - Slim arm64 sandbox images lack `make`/C/C++ build tools needed to compile older sdists without `linux/arm64` wheels (observed with `xgboost==0.90` on `py3.8`; `repair-loop` part 2 will also help by modernizing old pins).
   - `uv python install "3.7"` fails in `release-images.yml` run `47306896463` (`No download found for request: cpython-3.7-linux-x86_64-gnu`; `py3.8`–`py3.12` succeeded).
4. **Worker Dockerfile volume ownership & root compose `_S3_ADDRESSING_STYLE`:**
   - Fresh Docker volumes `necro_runs`, `necro_envs`, `necro_data` default to `root:root (0755)` while `worker` and `sandbox` run as `10001:10001`. Mitigated on EC2 in `scripts/deploy/ec2/setup.sh`, and also worth creating/chowning `/runs`, `/envs`, `/data` to `10001:10001` in `services/worker/Dockerfile`.
   - Root `docker-compose.yml` does not yet list `NECRO_BLOB_*_S3_ADDRESSING_STYLE` in service allow-lists (`scripts/deploy/ec2/docker-compose.prod.yml` forwards them per pool for EC2; Supabase Storage uses the `path` default).
5. **Unlanded product plans on `main` (`7811ec4`):**
   - `repair-loop` part 2 (`recipe_learning` handler registration — required before `worker`, `worker-verifier`, and `worker-repairer` pools start cleanly in `necromancer.service`).
   - `link-pulse` (`LinkChecker` port), `verifier`, `reports` (needed for `reports_seed.py` report export/import), and `web-panel` (`public.targets` for `scheduler tick`, Supabase client, and auth callback routes in `apps/web`).
6. **Manual Dashboard Auth setup (before judging):** Configure GitHub OAuth, Google OAuth, custom SMTP, and ORCID callback URI (`https://notebook-necromancer.vercel.app/auth/orcid/callback`). Note also Supabase Storage S3 keys are project-wide (`docs/deploy.md` §1b–1c).

## Rollout Log

| Date (UTC) | Step | Target | Observed Outcome |
| --- | --- | --- | --- |
| 2026-12-04 | Initialize `deploy/live-rollout` worktree, update `docs/disclosure.md`, scaffold `docs/deploy-status.md`, fix EC2 & Vercel deploy scripts | Repo (`PR #19`) | PR CI green (`47308082387`); rebase-merged into `main` at `7811ec4` (post-merge CI `47309081675` & E2E `47309081792` PASS) |
| 2026-12-04 | Deploy web panel to Vercel (`vercel_setup.py project`/`env`/`verify` + GitHub production deploy) | Vercel (`apps/web`) | **Live** at `https://notebook-necromancer.vercel.app` (`/` 200, `/explore` 200, `/p/emogi` 200, `/p/nonexistent-id-check` 404; 7/7 env vars) |
| 2026-12-04 | Trigger GHCR multi-arch sandbox image workflow (`release-images.yml`, `push=true`) | GHCR | Run `47306896463`: `py3.8`–`py3.12` (`amd64`+`arm64`) published; `py3.7` failed upstream (`uv python install "3.7"`) |
| 2026-12-04 | Provision EC2 `t4g.large` (`Ubuntu 26.04.1 LTS`, `arm64`), run `update.sh origin/main` (`7811ec4`), start `gate` & `egress`, pull `py3.8`–`py3.11` GHCR arm64 images | AWS EC2 | `gate` (`DOCKER_GID=987`, `/_ping` 200, `/containers/json` 403), `egress` (403/200), and all 5 `py3.8`–`py3.12` arm64 tags verified offline (`24%` disk) |
| 2026-12-04 | Apply 10 Supabase migrations, set 7 `necro_*` role passwords, verify 3 private Storage buckets (`main`, `reports`, `paper_texts`) + S3 keys, inject 40-key `.env` onto EC2 | Supabase & AWS EC2 | **Live & Verified**: 10/10 migrations (`upToDate`), 7/7 Supavisor `:5432` roles PASS, 3/3 S3 stores HTTP 200 PASS locally & from EC2 `worker:local`; EC2 `.env` `600 necro:necro` |
| 2026-12-04 | Seed 9 demo papers (`reports_seed.py --demo-papers`), start `intake` on EC2, run live `scheduler tick`, `resolver`, and `code-pulse` L1 smoke tests on EMOGI & movie-scene; fix `setup.sh` volume `chown 10001:10001` | Supabase, AWS EC2 & Repo (`deploy/live-status`) | `public.papers=9`; `intake` (`404`/`405`), `gate`, `egress` live; `7` arm64 sandboxes ran (`0` leaked, `25%` disk); DB `code_runs=2`/`cells=59`/`environments=1`, S3 `main` `17` objects; 4 upstream `[DEV]` findings documented |
