# Deployment Status

Live rollout tracker for Notebook Necromancer (`docs/deploy.md`). Every entry records observed state only; no step is marked done until verified against the live target.

- **Branch:** `deploy/live-rollout`
- **Base commit on `main`:** `3958441` (CI run `47296762439` and E2E run `47296762511` green; 0 open PRs)
- **Last updated:** 2026-12-04

## Live Targets

| Target | Scope | Status | Verification / Notes |
| --- | --- | --- | --- |
| Supabase DB (`gnwommlromhbsvigidej`) | Apply 7 migrations currently on `main` (`20261203000000`–`20261204040100`) | Pending | Preflight passed (`migrate.py` checks 7/7 files); awaiting `SUPABASE_ACCESS_TOKEN` and `SUPABASE_DB_PASSWORD` |
| Supabase DB roles & pooler | Set passwords for 7 `necro_*` roles; verify Supavisor session pooler (`:5432`) via `psql`/`psycopg` | Pending | Human SQL setup + pooler host required (`docs/deploy.md` §1a) |
| Supabase Storage & Auth | Private buckets `main` and `reports` (separate S3 keys); Auth URLs & OAuth/SMTP providers | Pending | Human dashboard setup required (`docs/deploy.md` §1b, §2) |
| AWS S3 (`paper_texts`) | Private bucket, SSE-S3, lifecycle (`intake/` 7d), dedicated IAM user (`aws_paper_texts.py`) | Pending | Awaiting AWS account ID, region, bucket name, and CloudShell/CLI execution (`docs/deploy.md` §1c) |
| Vercel Panel (`apps/web`) | Project config (`apps/web`, Next.js, Node `24.x`), env vars, production deploy | Pending | Preflight dry-runs passed; awaiting `VERCEL_TOKEN`, Vercel GitHub app link, and env values (`docs/deploy.md` §3) |
| AWS EC2 (`t4g.large`, arm64) | Docker Compose (`worker`, `sandbox`, `gate`, `egress`), `necromancer.service`, arm64 images, liveness checks | Pending | Instance launched on Ubuntu 26.04 LTS (`resolute`, arm64); Docker apt repo & `setup.sh` 26.04 support verified; awaiting EC2 public IPv4 and server `.env`/SSM (`docs/deploy.md` §4) |
| Demo Data Seed | Load public demo paper metadata (`scripts/deploy/seed/demo_papers.json`, 9 rows) after migrations | Pending | Seed validates offline; awaiting live Supabase target URL (`docs/deploy.md` §5) |

### Migrations Currently on `main` (`3958441`)

1. `20261203000000_worker-foundation_roles_schemas.sql`
2. `20261203200000_resolver_core.sql`
3. `20261203200100_resolver_private.sql`
4. `20261203200200_engine_rls_policies.sql`
5. `20261204010000_code-pulse_tables.sql`
6. `20261204040000_repair-loop_model_calls.sql`
7. `20261204040100_repair-loop_repair_tables.sql`

## Preflight Findings (2026-12-04, Offline / Read-Only)

- **Supabase & migrations:**
  - All 7 migration files pass `scripts/deploy/migrate.py` naming/order checks; `scripts/deploy/seed/demo_papers.json` validates (9 `public.papers` rows).
  - `supabase/config.toml` is absent; offline dry-run of `supabase@3.5.0 --workdir <repo> db push --remote=... --dry-run` does not fail pre-connect on missing `config.toml` (post-connect behavior and IPv4 pooler discovery via PAT will be verified on the first live dry-run).
  - Operator host is IPv4-only: `supabase@3.5.0 --remote=<ref>` relies on PAT access (`projects_read` + `database_pooling_config_read`) for Supavisor IPv4 discovery; if live dry-run still hits `DbConfigIpv6Error`, `migrate.py` will need a pooler-URL fallback.
  - `psql` is not installed locally on Windows; schema/role checks can run via `psycopg 3.3.9` (in worker `.venv`) or Docker `psql` (`reports_seed.py` requires `psql` on `PATH` if invoked directly).
- **Vercel & `apps/web`:**
  - `apps/web` on `main` (`f524523`) reads 0 `process.env.*` / `NEXT_PUBLIC_*` variables (fixture UI in `lib/demo/*`); `tsc --noEmit` and `eslint .` both exit 0 (Next 16.5.0, Node `24.x`).
  - `scripts/deploy/vercel_setup.py` `project` and `env` dry-runs both exit 0; all 8 configured variables match `.env.example`. Note `vercel_setup.py env --apply` fails fast if `ORCID_CLIENT_ID` / `ORCID_CLIENT_SECRET` are unset.
- **EC2, Docker Compose & Images:**
  - Production compose stack (`docker-compose.yml` + `docker-compose.prod.yml` + `docker-compose.prod.gate.yml`) validates cleanly (`docker compose ... config --quiet` exit 0).
  - Fixed three deploy-script issues on `deploy/live-rollout`:
    1. Added host `/var/run/docker.sock` GID auto-detection in `scripts/deploy/ec2/compose.sh` (`DOCKER_GID`) and supplementary `group_add: ["${DOCKER_GID:-999}"]` on `gate` in `docker-compose.prod.gate.yml` so Ubuntu 24.04/26.04 LTS EC2 dynamic `docker` group GIDs do not cause `gate` socket `PermissionError` (`502 upstream unavailable`), without risking build-time GID collisions in `gate.Dockerfile`.
    2. Removed redundant `sandbox.build.platforms: !override [linux/arm64]` from `docker-compose.prod.gate.yml` (root `docker-compose.yml` already builds natively for the host architecture since PR #9).
    3. Updated `scripts/deploy/ec2/setup.sh` (and `docs/deploy.md`) to accept Ubuntu 26.04 LTS (`resolute`, arm64) alongside 24.04 LTS after verifying Docker's official `resolute` arm64 apt repo (`docker-ce`, `docker-ce-cli`, `containerd.io`, `docker-buildx-plugin`, `docker-compose-plugin`) live.
  - Multi-arch images (`.github/workflows/release-images.yml`): 0 workflow runs and 0 `v*` git tags so far; no GHCR sandbox images published yet. `compose.sh build` on EC2 builds `worker`, `gate`, `egress`, and `sandbox:py3.12` natively on arm64; older sandbox tags (`py3.7`–`py3.11`) allow-listed by `gate` must be built locally on EC2, pulled/retagged from GHCR after running `release-images.yml`, or restricted via `CODE_PULSE_PYTHON_IMAGES=3.12`.
  - Health endpoint reality: no public HTTP `/health` endpoint exists on `main` or `build/scheduler-events`. Per `docs/deploy.md`, EC2 security group allows inbound TCP 22 (SSH) from operator `/32` only; liveness is verified via SSH (`systemctl status necromancer`, `compose.sh ps`, internal `gate` `GET /_ping` on `necro_control:2375`) and Supabase `public.worker_heartbeats` once `scheduler-events` lands.
  - Local operator host has Windows OpenSSH (`ssh.exe`), verified SSH key permissions and outbound IPv4 matching the EC2 security group, and no `aws` CLI installed yet.

## Known Blockers on `main`

These items live in product paths outside `scripts/deploy/` and are tracked here because they constrain live rollout until their owning plans land on `main`:

1. **`core/db.py` Supavisor session pooler compatibility (blocks live engine DB connection):** `services/worker/src/necromancer_worker/core/db.py` currently requires `params.get("user") == role.value` (line 62, rejecting `<role>.<project-ref>`) and sends `TimeZone=UTC` and `statement_timeout` via the `options` startup parameter (line 73) instead of post-connect `SET` statements (`docs/deploy.md` §1a, §8).
2. **`scheduler-events` not yet landed on `main`:** `python -m necromancer_worker` exits 2 ("no stage selected"), so `necromancer.service` would crash-loop until `scheduler-events` lands the long-running `worker` subcommand, pool services (`worker-verifier`, `worker-repairer`, `intake`), pool secret allow-lists, `jobs` queue, and `public.worker_heartbeats`. Once landed, `docker-compose.prod.yml` will also need resource caps for the new services.
3. **`web-panel`, `reports`, `verifier`, and `link-pulse` not yet landed on `main`:** `apps/web` currently serves static demo fixtures (Supabase client and auth callback routes arrive with `web-panel`); `reports_seed.py` report export/import requires `reports` and `scheduler-events` tables (`docs/deploy.md` §5).
4. **Supabase Storage key isolation (open decision):** Supabase Storage S3 keys reach all project buckets, so the `main` key can also read `reports` unless `reports` moves to a dedicated AWS S3 bucket (`docs/deploy.md` §1b, §8).

## Live Smoke Tests (Demo Papers)

Target papers from `docs/demo-papers.md` (not yet executed; no outcomes recorded):

| Paper | DOI | Repository | Notebook | Demo Role (`docs/demo-papers.md`) | Live Status | Observed Result |
| --- | --- | --- | --- | --- | --- | --- |
| EMOGI: multiomics GCN for cancer genes | `10.1038/s42256-021-00325-y` | `https://github.com/schulter/EMOGI` | `example/create_toy_example.ipynb` | Main "likely fails" candidate (`example/toy_example.h5` in repo) | Pending | Not yet run |
| Towards story-based classification of movie scenes | `10.1371/journal.pone.0228579` | `https://github.com/llafcode/The_FSD_dataset` | `Story Related Scene Classification in the Flintstones.ipynb` | Main "may run" candidate (data in repo) | Pending | Not yet run |

## Rollout Log

| Date (UTC) | Step | Target | Observed Outcome |
| --- | --- | --- | --- |
| 2026-12-04 | Initialize `deploy/live-rollout` worktree off `main` (`3958441`), update `docs/disclosure.md`, scaffold `docs/deploy-status.md` | Repo (`deploy/live-rollout`) | Verified PASS (LF OK, 71/71 `scripts` tests PASS); uncommitted |
| 2026-12-04 | Offline preflight (Supabase, Vercel, EC2/compose); apply `DOCKER_GID` `group_add` + remove stale `sandbox` platform override in `scripts/deploy/ec2/`; refresh `docs/deploy.md` and `docs/deploy-status.md` | Repo (`deploy/live-rollout`) | Verified PASS (compose config exit 0, LF OK, 71/71 `scripts` tests PASS); uncommitted |
| 2026-12-04 | Verify Ubuntu 26.04 LTS (`resolute`, arm64) Docker apt repo + SSH key/IP preflight; update `scripts/deploy/ec2/setup.sh`, `docs/deploy.md`, and `docs/deploy-status.md` to support Ubuntu 24.04 or 26.04 LTS | Repo (`deploy/live-rollout`) | Pending verifier re-check; awaiting EC2 public IPv4 before live provisioning |
