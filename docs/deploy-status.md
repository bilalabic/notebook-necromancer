# Deployment Status

Live rollout tracker for Notebook Necromancer (`docs/deploy.md`). Every entry records observed state only; no step is marked done until verified against the live target.

- **Branch:** `deploy/live-rollout`
- **Base commit on `main`:** `b4ae96f` (`eed0686` CI/E2E green; `b4ae96f` E2E `47302353521` green, CI `47302353549` running/verified separately; 0 open PRs)
- **Last updated:** 2026-12-04

## Live Targets

| Target | Scope | Status | Verification / Notes |
| --- | --- | --- | --- |
| Supabase DB (`gnwommlromhbsvigidej`) | Apply 10 migrations currently on `main` (`20261203000000`–`20261204100200`) | Pending | `migrate.py` checks 10/10 files offline; awaiting `SUPABASE_ACCESS_TOKEN` and `SUPABASE_DB_PASSWORD` |
| Supabase DB roles & pooler | Set passwords for 7 `necro_*` roles; verify Supavisor session pooler (`:5432`) via `psql`/`psycopg` | Pending | Supavisor worker compatibility landed in `eed0686`; human SQL setup + pooler host required (`docs/deploy.md` §1a) |
| Supabase Storage & Auth | Private buckets `main`, `reports` (and `paper_texts` if on Supabase Storage) with distinct S3 keys; Auth URLs & OAuth/SMTP providers | Pending | `path` addressing default landed in `eed0686`; human dashboard setup required (`docs/deploy.md` §1b–2) |
| AWS S3 (`paper_texts`, optional) | Dedicated private bucket, SSE-S3, lifecycle (`intake/` 7d), dedicated IAM user (`aws_paper_texts.py`, `virtual` addressing) | Pending | Optional vs Supabase Storage bucket (`docs/deploy.md` §1c); awaiting decision/AWS inputs if AWS S3 is chosen |
| Vercel Panel (`apps/web`) | Project config (`apps/web`, Next.js, Node `24.x`), env vars, production deploy | Pending | Preflight dry-runs passed; awaiting `VERCEL_TOKEN`, Vercel GitHub app link, and env values (`docs/deploy.md` §3) |
| AWS EC2 (`t4g.large`, arm64) | Ubuntu 26.04 LTS host, Docker Compose (`worker`, `worker-verifier`, `worker-repairer`, `intake`, `gate`, `egress`, `sandbox`), `necromancer.service`, arm64 images | In Progress | Live host reachable via SSH; host provisioning & arm64 builds underway (`--skip-env`); real `/var/run/docker.sock` GID observed = `987`; awaiting production `.env` and `recipe_learning` registration before starting workers |
| Demo Data Seed | Load public demo paper metadata (`scripts/deploy/seed/demo_papers.json`, 9 rows) after migrations | Pending | Seed validates offline; awaiting live Supabase target URL (`docs/deploy.md` §5) |

### Migrations Currently on `main` (`b4ae96f`)

1. `20261203000000_worker-foundation_roles_schemas.sql`
2. `20261203200000_resolver_core.sql`
3. `20261203200100_resolver_private.sql`
4. `20261203200200_engine_rls_policies.sql`
5. `20261204010000_code-pulse_tables.sql`
6. `20261204040000_repair-loop_model_calls.sql`
7. `20261204040100_repair-loop_repair_tables.sql`
8. `20261204100000_scheduler-events_queue.sql`
9. `20261204100100_scheduler-events_queue_functions.sql`
10. `20261204100200_scheduler-events_enqueue.sql`

## Preflight & EC2 Provisioning Findings (2026-12-04)

- **Supabase & migrations:**
  - All 10 migration files pass `scripts/deploy/migrate.py` naming/order checks; `scripts/deploy/seed/demo_papers.json` validates (9 `public.papers` rows).
  - `supabase/config.toml` is absent; offline dry-run of `supabase@3.5.0 --workdir <repo> db push --remote=... --dry-run` does not fail pre-connect on missing `config.toml` (post-connect behavior and IPv4 pooler discovery via PAT will be verified on the first live dry-run).
  - Operator host is IPv4-only: `supabase@3.5.0 --remote=<ref>` relies on PAT access (`projects_read` + `database_pooling_config_read`) for Supavisor IPv4 discovery; if live dry-run still hits `DbConfigIpv6Error`, `migrate.py` will need a pooler-URL fallback.
  - `psql` is not installed locally on Windows; schema/role checks can run via `psycopg 3.3.9` (in worker `.venv`) or Docker `psql` (`reports_seed.py` requires `psql` on `PATH` if invoked directly).
- **Vercel & `apps/web`:**
  - `apps/web` on `main` (`f524523`) reads 0 `process.env.*` / `NEXT_PUBLIC_*` variables (fixture UI in `lib/demo/*`); `tsc --noEmit` and `eslint .` both exit 0 (Next 16.5.0, Node `24.x`).
  - `scripts/deploy/vercel_setup.py` `project` and `env` dry-runs both exit 0; all 8 configured variables match `.env.example`. Note `vercel_setup.py env --apply` fails fast if `ORCID_CLIENT_ID` / `ORCID_CLIENT_SECRET` are unset.
- **EC2, Docker Compose & Images:**
  - Live EC2 host confirmed Ubuntu 26.04 LTS (`resolute`, arm64); Docker's official `resolute` arm64 apt repo verified live (`docker-ce`, `docker-ce-cli`, `containerd.io`, `docker-buildx-plugin`, `docker-compose-plugin`).
  - Live EC2 `/var/run/docker.sock` GID observed as `987` (`uid=999` is `necro`, not `docker`), confirming the `DOCKER_GID` `group_add` fix is required in production.
  - Deploy-script fixes applied on `deploy/live-rollout`:
    1. Added host `/var/run/docker.sock` GID auto-detection in `scripts/deploy/ec2/compose.sh` (`DOCKER_GID`) and supplementary `group_add: ["${DOCKER_GID:-999}"]` on `gate` in `docker-compose.prod.gate.yml` without risking build-time GID collisions in `gate.Dockerfile`.
    2. Removed redundant `sandbox.build.platforms: !override [linux/arm64]` from `docker-compose.prod.gate.yml` (root `docker-compose.yml` builds natively for the host architecture since PR #9).
    3. Updated `scripts/deploy/ec2/setup.sh` (and `docs/deploy.md`) to accept Ubuntu 24.04 or 26.04 LTS and added `--skip-env` for pre-secret host provisioning.
    4. Fixed `stat .: permission denied` when invoking `compose.sh` via `sudo -u necro` from a `0750` home directory (`/home/ubuntu`): added `cd "$root"` in `compose.sh` and `(cd "$APP_DIR" && sudo -u ...)` in `setup.sh` and `update.sh`.
    5. Updated `scripts/deploy/ec2/docker-compose.prod.yml` for the 4 `scheduler-events` services (`worker` `1024m`, `worker-verifier` `1024m`, `worker-repairer` `768m`, `intake` `384m` = `3200m` max + `512m` `gate`/`egress` + `~1024m` OS = `~4.6 GB` worst-case permanent cap within 8 GB RAM + 4 GB swap) and added pool-scoped `NECRO_BLOB_*_S3_ADDRESSING_STYLE` forwarding.
  - Multi-arch images (`.github/workflows/release-images.yml`): 0 workflow runs and 0 `v*` git tags so far; no GHCR sandbox images published yet. `compose.sh build` on EC2 builds `worker`, `gate`, `egress`, and `sandbox:py3.12` natively on arm64; older sandbox tags (`py3.7`–`py3.11`) allow-listed by `gate` must be built locally on EC2, pulled/retagged from GHCR after running `release-images.yml`, or restricted via `CODE_PULSE_PYTHON_IMAGES=3.12`.
  - Health endpoint reality: no public HTTP `/health` endpoint exists on `main`. Per `docs/deploy.md`, EC2 security group allows inbound TCP 22 (SSH) from operator `/32` only; liveness is verified via SSH (`systemctl status necromancer`, `compose.sh ps`, internal `gate` `GET /_ping` on `necro_control:2375`) and Supabase `public.worker_heartbeats`.
  - Local operator host has Windows OpenSSH (`ssh.exe`), verified SSH key permissions and outbound IPv4 matching the EC2 security group, and no `aws` CLI installed yet.

## Resolved & Remaining Upstream Items on `main`

### Resolved on `main`

- **`core/db.py` Supavisor session pooler & Supabase Storage addressing (resolved in `eed0686`):** `core.db.connect` now accepts `<role>.<project-ref>`, applies `TimeZone=UTC` and `statement_timeout` via post-connect `SET` statements, and disables server-side prepared statements; `core.blobstore` defaults `NECRO_BLOB_<N>_S3_ADDRESSING_STYLE` to `path` (Supabase Storage / MinIO) with `virtual` for AWS S3.
- **`scheduler-events` job queue, worker pools & intake (landed in `b4ae96f`):** Adds 3 migrations (`20261204100000`–`20261204100200`), `public.worker_heartbeats`, and the 4 pool/intake services (`worker`, `worker-verifier`, `worker-repairer`, `intake`) with explicit per-pool environment allow-lists.

### Remaining Upstream Waits (Non-Deploy Paths)

1. **`repair-loop` part 2 (`recipe_learning` handler registration):** Workers on `b4ae96f` intentionally refuse to start until `recipe_learning` is registered in the scheduler registry.
2. **`reports`, `verifier`, `link-pulse`, and `web-panel` not yet landed on `main`:** `apps/web` currently serves static demo fixtures (Supabase client and auth callback routes arrive with `web-panel`); `reports_seed.py` report export/import requires `reports` tables (`docs/deploy.md` §5).
3. **Root `docker-compose.yml` `_S3_ADDRESSING_STYLE` forwarding:** Root `docker-compose.yml` does not yet include `NECRO_BLOB_*_S3_ADDRESSING_STYLE` in service allow-lists (`scripts/deploy/ec2/docker-compose.prod.yml` forwards them with identical per-pool isolation for EC2; Supabase Storage uses the `path` default regardless).
4. **Storage key isolation (open decision):** Supabase Storage S3 keys reach all project buckets, so deciding whether `paper_texts` and/or `reports` stay on Supabase Storage or move to dedicated AWS S3 buckets remains an operator decision (`docs/deploy.md` §1b–1c, §8).

## Live Smoke Tests (Demo Papers)

Target papers from `docs/demo-papers.md` (not yet executed; no outcomes recorded):

| Paper | DOI | Repository | Notebook | Demo Role (`docs/demo-papers.md`) | Live Status | Observed Result |
| --- | --- | --- | --- | --- | --- | --- |
| EMOGI: multiomics GCN for cancer genes | `10.1038/s42256-021-00325-y` | `https://github.com/schulter/EMOGI` | `example/create_toy_example.ipynb` | Main "likely fails" candidate (`example/toy_example.h5` in repo) | Pending | Not yet run |
| Towards story-based classification of movie scenes | `10.1371/journal.pone.0228579` | `https://github.com/llafcode/The_FSD_dataset` | `Story Related Scene Classification in the Flintstones.ipynb` | Main "may run" candidate (data in repo) | Pending | Not yet run |

## Rollout Log

| Date (UTC) | Step | Target | Observed Outcome |
| --- | --- | --- | --- |
| 2026-12-04 | Initialize `deploy/live-rollout` worktree off `main` (`3958441`), update `docs/disclosure.md`, scaffold `docs/deploy-status.md` | Repo (`deploy/live-rollout`) | Verified PASS (LF OK, 71/71 `scripts` tests PASS) |
| 2026-12-04 | Offline preflight (Supabase, Vercel, EC2/compose); apply `DOCKER_GID` `group_add`, remove stale `sandbox` platform override, add Ubuntu 26.04 LTS & `--skip-env` support | Repo (`deploy/live-rollout`) | Verified PASS (`compose config` exit 0, `bash -n` exit 0, LF OK); committed as 3 Conventional Commits |
| 2026-12-04 | Rebase `deploy/live-rollout` onto `origin/main` (`b4ae96f`); add `scheduler-events` prod resource caps + `_S3_ADDRESSING_STYLE` forwarding; fix `compose.sh`/`setup.sh`/`update.sh` cwd permission issue found on live Ubuntu 26.04 EC2 (`docker` GID `987`); update `docs/deploy.md` ("For deploy") and `docs/deploy-status.md` | Repo (`deploy/live-rollout`) | Pending verifier check; EC2 Phase 2A host provisioning in progress |
