# Deployment Status

Live rollout tracker for Notebook Necromancer (`docs/deploy.md`). Every entry records observed state only; no step is marked done until verified against the live target.

- **Merged rollout PRs:** PR #19 (`7811ec4`), PR #21 (`cebb701`), PR #28 (`fffb08f`), PR #27 (`932264c`)
- **Base commit on `main`:** `932264c` (CI `47331539841`, E2E `47331539764`, and Release images `47331696237` all green)
- **Last updated:** 2026-12-04

## Live Targets

| Target | Scope | Status | Verification / Notes |
| --- | --- | --- | --- |
| Vercel Panel (`apps/web`) | Project config (`apps/web`, Next.js, Node `24.x`, GitHub `main`), 7 prod env vars, live deploy | **Live** | `https://notebook-necromancer.vercel.app` (`dpl_DMwbFXbzXSXkRH9RPW2BxoYpraB4` READY): `GET /`, `/explore`, `/p/emogi` -> HTTP 200; `/p/nonexistent-id-check` -> HTTP 404; `vercel_setup.py verify` PASS; 7/7 prod env vars configured (3 public, 4 sensitive) |
| Supabase DB (`gnwommlromhbsvigidej`) | Apply 12 migrations on `main` (`20261203000000`–`20261205010000`) | **Live & Verified** | `migrate.py --apply` exit 0 (12/12 applied, idempotency dry-run `upToDate: true`); `schema_migrations` 12/12, 11 `public` tables, 27 `engine` tables, 4 `verifier_private` tables; PostgREST exposure verified (`db_schema=public,graphql_public`; `verifier_private` & `engine` return HTTP `406` for both `anon` and `service_role`) |
| Supabase DB roles & pooler | Passwords for 7 `necro_*` roles; Supavisor session pooler (`:5432`) | **Live & Verified** | 7/7 `necro_*` `LOGIN NOINHERIT` roles verified via `necromancer_worker.core.db.connect` over `aws-0-eu-central-1.pooler.supabase.com:5432` (`current_user` bare role, `TimeZone=UTC`, `statement_timeout=30s`) locally and from EC2; isolation verified (`necro_repairer` denied `InsufficientPrivilege` on `verifier_private.claims`) |
| Supabase Storage & Auth | Private buckets (`main`, `reports`, `paper_texts`), 3 distinct S3 keys, Auth URLs & OAuth/SMTP | **Live (Storage) / Partial (Auth)** | 3/3 private buckets (`public=False`, 3 distinct S3 keys, `path` addressing) verified HTTP 200 locally and from EC2 (`main=27` objects, `paper_texts=1` OA PDF object); Auth `site_url` & `uri_allow_list` verified live. Pending before judging: GitHub/Google OAuth, custom SMTP, ORCID redirect URI |
| Demo Data Seed | Load public demo paper metadata (`scripts/deploy/seed/demo_papers.json`, 9 rows) | **Live & Verified** | Seeded via `reports_seed.py import --demo-papers --apply` over Supavisor `:5432` (dry-run + apply + idempotent re-apply all exit 0; `public.papers=9`, zero fabricated runs or reports) |
| AWS EC2 (`t4g.large`, arm64) | Ubuntu 26.04.1 LTS host, `setup.sh` / `update.sh`, `/opt/notebook-necromancer/.env`, full `necromancer.service` (6/6 services + 3/3 pools) | **Live (`6/6` Services & `3/3` Heartbeats)** | Updated via `update.sh origin/main` to `932264c` (`138s`, `systemctl is-active necromancer` = `active`, `enabled`); **all 6/6 permanent services `Up`** (`worker`, `worker-verifier`, `worker-repairer`, `intake`, `gate`, `egress`, 0 crash-loops, 0 leaked containers, `6.4 GiB` RAM free, `36%` disk); live `public.worker_heartbeats` shows **all 3/3 pools (`general`, `repairer`, `verifier`) `state=running`** |
| GHCR Multi-Arch Images | `.github/workflows/release-images.yml` (`linux/amd64` + `linux/arm64`) | **Live & Green (`5/5`)** | Run `47331696237` on `932264c`: `completed / success` (`3m42s`) — all `5/5` multi-arch `amd64+arm64` sandbox images (`py3.8`–`py3.12`) with native sdist build toolchain published to GHCR (EOL `py3.7` excluded in PR #27) |

### Migrations Applied on Live Supabase (`932264c`)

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
11. `20261204200000_link-pulse_link_checks.sql` — applied
12. `20261205010000_verifier_tables.sql` — applied

## Verified Live Rollout Details (2026-12-04)

- **Vercel Panel (`https://notebook-necromancer.vercel.app`):**
  - Project `notebook-necromancer` linked to `bilalabic/notebook-necromancer` (`main`), `rootDirectory=apps/web`, `framework=nextjs`, `nodeVersion=24.x`; `scripts/deploy/vercel_setup.py verify` passes.
  - 7 production env vars configured (`NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `NEXT_PUBLIC_SITE_URL` public; `SUPABASE_SERVICE_ROLE_KEY`, `ORCID_CLIENT_ID`, `ORCID_CLIENT_SECRET`, `REMOVAL_IP_SALT` sensitive; optional `ORCID_BASE_URL` skipped).
  - Live deployment `dpl_DMwbFXbzXSXkRH9RPW2BxoYpraB4` (`READY`) verified (`/` 200, `/explore` 200, `/p/emogi` 200, `/p/nonexistent-id-check` 404).
- **Supabase (`gnwommlromhbsvigidej`):**
  - Applied all 12 migrations via `scripts/deploy/migrate.py --apply` (`supabase@3.5.0`, IPv4 Supavisor discovery without `supabase/config.toml`) and confirmed idempotency (`upToDate: true`).
  - Verified live schema over Supavisor session pooler (`aws-0-eu-central-1.pooler.supabase.com:5432`): 12/12 rows in `supabase_migrations.schema_migrations`, 7/7 `necro_*` `LOGIN NOINHERIT` roles, 11 `public` tables, 27 `engine` tables, and 4 `verifier_private` tables (`claims`, `extractions`, `claim_mappings`, `claim_results`) with trigger `claim_mappings_locator_immutable` and `verifier_private.delete_confidential(uuid, uuid)`.
  - PostgREST schema exposure verified via Management API (`db_schema=public,graphql_public`) and live HTTP probes (`Accept-Profile: verifier_private` and `Accept-Profile: engine` return `HTTP 406` / `PGRST106` for both `anon` and `service_role`). Role isolation verified live (`necro_repairer` denied `InsufficientPrivilege` on `verifier_private.claims`).
  - Configured passwords for all 7 `necro_*` roles and verified `necromancer_worker.core.db.connect` (`current_user` bare role, `TimeZone=UTC`, `statement_timeout=30s`) 7/7 PASS locally and from EC2 arm64 `worker:local`.
  - Created and verified all 3 private Storage buckets (`main`, `reports`, `paper_texts`, `public=False`, `path` addressing) with 3 distinct S3 access keys (`WorkerSettings.from_env()` aliasing check PASS; `HeadBucket` & `ListObjectsV2` HTTP 200 locally and from EC2).
  - Seeded all 9 curated demo papers (`scripts/deploy/seed/demo_papers.json`, idempotent re-run verified).
  - Auth config updated and verified (`site_url=https://notebook-necromancer.vercel.app`, `uri_allow_list` set per `docs/deploy.md` §2). Manual Dashboard items pending before judging: GitHub OAuth, Google OAuth, custom SMTP, and ORCID redirect URI (`https://notebook-necromancer.vercel.app/auth/orcid/callback`).
- **AWS EC2 (`t4g.large`, Ubuntu 26.04.1 LTS `resolute`, `aarch64`):**
  - Provisioned cleanly with `setup.sh` (Docker Engine `29.10.1`, Docker Compose `v5.8.1`, `/etc/docker/daemon.json` log rotation, `4.0 GiB` `/swapfile`, user `necro` in `docker` group GID `987`, `necromancer.service` enabled) and updated to `932264c` (`138s`, arm64 `worker:local` + `sandbox:py3.12` rebuilt cleanly) via `update.sh origin/main`.
  - `/opt/notebook-necromancer/.env` installed atomically (`600 necro:necro`, 40 server keys, zero deploy-only tokens).
  - **Full `necromancer.service` (`active`, `enabled`) — all `6/6` permanent containers `Up` (`0` crash-loops, `0` leaked sandbox containers, `6.4 GiB` RAM free, `4.0 GiB` swap free, `17G / 48G` disk used = `36%`):**
    - `worker` (`Pool.GENERAL`, `120.5 MiB / 1 GiB`): live `state=running` heartbeat in `public.worker_heartbeats` (`private_key_configured=false`).
    - `worker-verifier` (`Pool.VERIFIER`, `123.7 MiB / 1 GiB`): live `state=running` heartbeat in `public.worker_heartbeats` (`private_key_configured=true`).
    - `worker-repairer` (`Pool.REPAIRER`, `122 MiB / 768 MiB`, strict `NECRO_BLOB_STORES=['main']`): live `state=running` heartbeat in `public.worker_heartbeats` (`private_key_configured=true`), confirming PR #28 `repair/guard_env.py` Supavisor fix live.
    - `intake` (`127.0.0.1:8085->8085/tcp`, `60.7 MiB / 384 MiB`): `GET /` -> `404`, `GET /intake/submission` -> `405`.
    - `gate` (auto-detected `DOCKER_GID=987`, `17.9 MiB / 256 MiB`): `GET /_ping` -> `200 OK`, `GET /containers/json` -> `403`.
    - `egress` (`14.3 MiB / 256 MiB`): `GET /` -> `403`, `CONNECT example.com:443` -> `403`, `CONNECT pypi.org:443` -> `200`.
    - Build-only `sandbox` exited `0` as `depends_on` gate; arm64 `sandbox:py3.8` (`gcc 14.2.0`, `GNU Make 4.4.1`, `Python 3.8.20`) and `py3.8`–`py3.12` images verified offline.
  - Health endpoint reality: no public HTTP `/health` endpoint exists on `main`; EC2 security group remains SSH-only (TCP 22 from operator `/32`), with liveness verified via SSH (`systemctl status necromancer`, `compose.sh ps`, internal `gate /_ping`, loopback `intake` `:8085`) and live `public.worker_heartbeats` (`3/3` pools `running`).

## Live Smoke Tests (Demo Papers, 2026-12-04 on `932264c`)

Executed live on EC2 `t4g.large` (`linux/arm64`) against live Supabase (`gnwommlromhbsvigidej`), live Supabase S3 (`main`, `paper_texts`), live `gate:2375`, live `egress:3128`, and updated arm64 `sandbox:py3.8` (built with PR #27 native sdist toolchain: `gcc 14.2.0`, `GNU Make 4.4.1`, `Python 3.8.20`). Every outcome below is the exact observed runtime result; unlanded specs (`reports`, `web-panel`) were not run and no outcomes were fabricated.

- **Live `resolver` (`932264c`, with PR #28 `HttpDownloader` wired in `scheduler.wiring.resolver`):**
  - **movie-scene** (`10.1371/journal.pone.0228579`, `3.14s`): downloaded PLOS ONE OA PDF (**`1,968,764` bytes**, IP-pinned TLS `200 OK`) and stored it in live Supabase S3 `paper_texts` (`paper_text_status=stored`, `S3 paper_texts=1`). Note: PLOS ONE's 2-column PDF line-wrapped the GitHub URL after `https://github` in the Data Availability text, so PDF extraction recorded `url=https://github` as 1 `data` artifact and left `code_link_status=code_link_not_found`.
  - **EMOGI** (`10.1038/s42256-021-00325-y`, `0.56s`): `paper_text_status=unavailable` (OpenAlex `oa_pdf=None` on paywalled Nature article), `code_link_status=code_link_not_found`, `artifacts=0`.
- **Live unmodified `code-pulse` Level 1 (`932264c`, unmodified `PgCodePulseStore` — zero wrapper — + real `LinkPulseChecker` + real `PgCriticalCellSource`):**
  - Curated demo repo artifacts supplied in-memory (due to PDF line-wrap / paywall above) with `_NoopRunLevelWriter` (avoiding dangling `public.runs`), writing real rows and objects directly to live Supabase `engine.*` (`code_runs=4`, `cells=118`) and S3 `main` (`27` objects), with zero `PgCodePulseStore` `snapshot_id`/`reason_code` errors and `0` leaked sandbox containers.
- **Live `link-pulse` (`f4a4f76`+) & `verifier` (`74c31fd`+) checks:**
  - `link-pulse` CLI exited `0`; live `LinkPulseChecker` probed & persisted `3/3` real URLs (`schulter/EMOGI`, `llafcode/The_FSD_dataset`, `owww.molgen.mpg.de/~sasse/EMOGI/` — all `alive` `http_2xx`) into `engine.link_checks` (noting `FindingSinkMissing` until `reports` lands).
  - `worker-verifier` wiring, `PgCriticalCellSource`, and live DB/S3 readback (`50` movie-scene + `9` EMOGI cells, `main` + `paper_texts` S3) verified PASS.

| Paper | DOI | Repository & Commit | Notebook | Stage Run (`932264c`) | Observed Live Result |
| --- | --- | --- | --- | --- | --- |
| EMOGI: multiomics GCN for cancer genes | `10.1038/s42256-021-00325-y` | `schulter/EMOGI` @ `23ccd979` | `example/create_toy_example.ipynb` (`9` cells) | `resolver` (`0.56s`) + unmodified `code-pulse` L1 (`12.13s`) | `resolver`: `paper_text_status=unavailable` (paywalled, `oa_pdf=None`). `code-pulse`: persisted cleanly via unmodified `PgCodePulseStore`; `building_environment` -> `failed` (`compile_unpinned_failed`, `error_class=environment`: `deepexplain` not found on PyPI; matches `docs/demo-papers.md`); `running` skipped. |
| Towards story-based classification of movie scenes | `10.1371/journal.pone.0228579` | `llafcode/The_FSD_dataset` @ `7a1af830` | `Story Related Scene Classification in the Flintstones.ipynb` (`50` cells) | `resolver` (`3.14s`) + unmodified `code-pulse` L1 (`193.09s`) | `resolver`: downloaded `1,968,764`-byte PLOS ONE OA PDF into S3 `paper_texts` (`paper_text_status=stored`; 2-column PDF line-wrapped GitHub URL after `https://github`). `code-pulse`: persisted cleanly via unmodified `PgCodePulseStore`; `kiwisolver==1.1.0` & `shap==0.34.0` compiled from sdist on arm64 (GCC 14 + Make 4.4.1 verified live); `building_environment` -> `failed` (`install-unpinned_failed`, `error_class=environment`: genuine 2020 bit-rot — `numpy==1.18.1` sdist hit `ModuleNotFoundError: No module named 'distutils.msvccompiler'` under modern `setuptools`, target for `repair-loop`); `running` skipped. |

## Resolved Fixes & Remaining Items

### Resolved Production Findings (Landed in PR #27 & PR #28, Verified Live on `932264c`)

1. **`repair/guard_env.py` Supavisor pooler username support (PR #28, `7f90c04`):** Fixed and verified live — `worker-repairer` runs cleanly in `necromancer.service` and writes `state=running` heartbeats.
2. **`resolver` OA PDF HTTP downloader wiring (PR #28, `91fc7e7`):** Fixed and verified live — `HttpDownloader` downloaded PLOS ONE movie-scene OA PDF (`1,968,764` bytes) into S3 `paper_texts`.
3. **`PgCodePulseStore` `snapshot_id`/`reason_code` compatibility (PR #28, `fffb08f`):** Fixed and verified live — unmodified `PgCodePulseStore` persisted both demo runs cleanly.
4. **Sandbox arm64 sdist build toolchain & `release-images.yml` `py3.7` exclusion (PR #27, `982295c`, `8e267fd`):** Fixed and verified live — `release-images.yml` run `47331696237` published `5/5` multi-arch images green, and `kiwisolver==1.1.0`/`shap==0.34.0` compiled on arm64.
5. **Worker volume ownership & root `docker-compose.yml` `_S3_ADDRESSING_STYLE` (PR #27, `2822174`, `932264c`):** Fixed and verified live across fresh Docker volumes and pool-scoped compose configs.

### Remaining Upstream Waits & Manual Items

1. **Unlanded product plans on `main` (`932264c`):**
   - `reports`: needed so `registry.ready()` claims full end-to-end runs (`finding_sink` + `reported` stage) and `reports_seed.py` can export/import public reports.
   - `web-panel`: adds `public.targets` (clearing the `UndefinedTable` notice in `worker` periodic ticks), Supabase client queries, and auth callback routes in `apps/web`.
2. **Minor upstream observations (non-blocking):**
   - PLOS ONE 2-column PDF text extraction split the movie-scene GitHub URL across lines (`https://github`), so PDF URL joining across line breaks is a useful resolver enhancement.
   - 3 pre-existing `services/worker/tests/test_code_pulse_docker_isolation.py` test mismatches (`GPG_KEY` inherited from `python:3.12-slim` + `/input` vs `/workspace` mount path) were noted during local `NECRO_DOCKER_TESTS=1` verification.
3. **Manual Dashboard Auth setup (before judging):** Configure GitHub OAuth, Google OAuth, custom SMTP, and ORCID callback URI (`https://notebook-necromancer.vercel.app/auth/orcid/callback`).

## Rollout Log

| Date (UTC) | Step | Target | Observed Outcome |
| --- | --- | --- | --- |
| 2026-12-04 | Initialize `deploy/live-rollout` worktree, update `docs/disclosure.md`, scaffold `docs/deploy-status.md`, fix EC2 & Vercel deploy scripts | Repo (`PR #19`) | PR CI green (`47308082387`); rebase-merged at `7811ec4` (post-merge CI `47309081675` & E2E `47309081792` PASS) |
| 2026-12-04 | Deploy web panel to Vercel (`vercel_setup.py project`/`env`/`verify` + GitHub production deploy) | Vercel (`apps/web`) | **Live** at `https://notebook-necromancer.vercel.app` (`/` 200, `/explore` 200, `/p/emogi` 200, `/p/nonexistent-id-check` 404; 7/7 env vars) |
| 2026-12-04 | Provision EC2 `t4g.large` (`Ubuntu 26.04.1 LTS`, `arm64`), apply 10 Supabase migrations, set 7 `necro_*` roles, create 3 private S3 buckets, inject 40-key EC2 `.env`, seed 9 demo papers, run initial smoke tests & fix `setup.sh` volume ownership | Supabase, AWS EC2 & Repo (`PR #21`) | PR #21 merged at `cebb701` (CI `47317145325` & E2E `47317145218` PASS); 10/10 migrations, 7/7 roles, 3/3 S3 buckets, 9 seeded papers, `gate`/`egress`/`intake` live |
| 2026-12-04 | Roll out PR #22 (`link-pulse`, `f4a4f76`), PR #24 (`verifier`, `74c31fd`), and PR #25 (`repair-loop-2`, `b05ce99`); verify PostgREST schema exclusion | Supabase & AWS EC2 | `12/12` migrations (`upToDate`), `engine=27`, `verifier_private=4`, PostgREST `406` verified; `3/3` URLs persisted `alive` in `engine.link_checks`; `5/6` services live with `general` & `verifier` heartbeats |
| 2026-12-04 | Land scoped production fixes (PR #28 `fffb08f` & PR #27 `932264c`), publish 5/5 GHCR multi-arch images, update EC2 to `932264c`, start full `necromancer.service`, and re-run unmodified smoke tests | Repo, GHCR, Supabase & AWS EC2 | Triple-green `main` (`CI` `47331539841`, `E2E` `47331539764`, `Release images` `47331696237` `5/5`); **6/6 services `Up`** under systemd (`3/3` live `worker_heartbeats` `general`/`repairer`/`verifier`, `6.4 GiB` RAM free, `36%` disk); `1.97 MB` OA PDF stored in `paper_texts` S3; unmodified `PgCodePulseStore` & arm64 sdist compiles verified live |
