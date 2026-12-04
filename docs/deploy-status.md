# Deployment Status

Live rollout tracker for Notebook Necromancer (`docs/deploy.md`). Every entry records observed state only; no step is marked done until verified against the live target. No result value from any paper is copied here.

- **Merged rollout PRs:** PR #19 (`7811ec4`), PR #21 (`cebb701`), PR #28 (`fffb08f`), PR #27 (`932264c`), PR #29 (`1fe608f`), PR #32 (`625bce9`), PR #34 (`1d56f5a`), PR #35 (`9ffed72`)
- **Base commit on `main`:** `9ffed72` (post-merge CI `47348900736` and E2E `47348900665` both green)
- **Last updated:** 2026-12-04

## Live Targets

| Target | Scope | Status | Verification / Notes |
| --- | --- | --- | --- |
| Vercel Panel (`apps/web`) | Project config (`apps/web`, Next.js, Node `24.x`, GitHub `main`), 7 prod env vars, live deploy | **Live** | `https://notebook-necromancer.vercel.app` (`dpl_DMwbFXbzXSXkRH9RPW2BxoYpraB4` READY): `GET /`, `/explore`, `/p/emogi` -> HTTP 200; `/p/nonexistent-id-check` -> HTTP 404; `vercel_setup.py verify` PASS; 7/7 prod env vars configured (3 public, 4 sensitive) |
| Supabase DB (`gnwommlromhbsvigidej`) | Apply 14 migrations on `main` (`20261203000000`–`20261205020100`) | **Live & Verified** | `migrate.py --apply` exit 0 (14/14 applied, idempotency dry-run `upToDate: true`); `schema_migrations` 14/14, 15 `public` tables + `public.paper_status` view (`9` rows, `security_invoker=true`), 29 `engine` tables, 4 `verifier_private` tables (`154` claims, `154` claim_results); RLS + immutability triggers verified; PostgREST `verifier_private`/`engine` -> `HTTP 406`, `anon` on `public.reports`/`public.paper_status` -> `HTTP 401` |
| Supabase DB roles & pooler | Passwords for 7 `necro_*` roles; Supavisor session pooler (`:5432`) | **Live & Verified** | 7/7 `necro_*` `LOGIN NOINHERIT` roles verified via `necromancer_worker.core.db.connect` over `aws-0-eu-central-1.pooler.supabase.com:5432` (`current_user` bare role, `TimeZone=UTC`, `statement_timeout=30s`) locally and from EC2; isolation verified (`necro_repairer` denied `InsufficientPrivilege` on `verifier_private.claims`) |
| Supabase Storage & Auth | Private buckets (`main`, `reports`, `paper_texts`), 3 distinct S3 keys, Auth URLs & OAuth/SMTP | **Live (Storage) / Partial (Auth)** | 3/3 private buckets (`public=False`, 3 distinct S3 keys, `path` addressing) verified HTTP 200 locally and from EC2 (`paper_texts=6` stored texts / `11.6 MB`, `reports=98` objects / `16` total PDFs incl. `9` clean rerun PDFs); Auth `site_url` & `uri_allow_list` verified live. Pending before judging: GitHub/Google OAuth, custom SMTP, ORCID redirect URI |
| Demo Data Seed | Load public demo paper metadata (`scripts/deploy/seed/demo_papers.json`, 9 rows) | **Live & Verified** | Seeded via `reports_seed.py import --demo-papers --apply` over Supavisor `:5432`; exact `9` rows in `public.papers` and `9` rows in `public.paper_status` (`0` duplicates after PR #34 fix + pre-rerun cleanup) |
| AWS EC2 (`t4g.large`, arm64) | Ubuntu 26.04.1 LTS host, `setup.sh` / `update.sh`, `/opt/notebook-necromancer/.env`, full `necromancer.service` (6/6 services + 3/3 pools + 7/7 wiring) | **Live (`6/6` Services, `3/3` Pools, `7/7` Wiring)** | Updated via `update.sh origin/main` to `9ffed72`; `systemctl is-active necromancer` = `active`, `enabled`; **all 6/6 permanent services `Up`** (`worker`, `worker-verifier`, `worker-repairer`, `intake`, `gate`, `egress`, 0 crash-loops, 0 stray containers, `6.2/7.6 GiB` RAM free, `29/48 GiB` disk free / `41%` used); `7/7` wiring modules loaded (`registry.ready()=True`); `CODE_PULSE_PYTHON_IMAGES=3.8,3.9,3.10,3.11,3.12`; live `public.worker_heartbeats` shows **all 3/3 pools `state=running`** |
| GHCR Multi-Arch Images | `.github/workflows/release-images.yml` (`linux/amd64` + `linux/arm64`) | **Live & Green (`5/5`)** | Run `47331696237` on `932264c`: `completed / success` (`3m42s`) — all `5/5` multi-arch `amd64+arm64` sandbox images (`py3.8`–`py3.12`) with native sdist build toolchain (`gcc 14.2.0`, `GNU Make 4.4.1`) published to GHCR and warmed offline on EC2 |

### Migrations Applied on Live Supabase (`9ffed72`)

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
13. `20261205020000_reports_tables.sql` — applied
14. `20261205020100_reports_paper_status.sql` — applied

## Verified Live Rollout Details (2026-12-04)

- **Vercel Panel (`https://notebook-necromancer.vercel.app`):**
  - Project `notebook-necromancer` linked to `bilalabic/notebook-necromancer` (`main`), `rootDirectory=apps/web`, `framework=nextjs`, `nodeVersion=24.x`; `scripts/deploy/vercel_setup.py verify` passes.
  - 7 production env vars configured (`NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `NEXT_PUBLIC_SITE_URL` public; `SUPABASE_SERVICE_ROLE_KEY`, `ORCID_CLIENT_ID`, `ORCID_CLIENT_SECRET`, `REMOVAL_IP_SALT` sensitive; optional `ORCID_BASE_URL` skipped).
  - Live deployment `dpl_DMwbFXbzXSXkRH9RPW2BxoYpraB4` (`READY`) verified (`/` 200, `/explore` 200, `/p/emogi` 200, `/p/nonexistent-id-check` 404).
- **Supabase (`gnwommlromhbsvigidej`):**
  - Applied all 14 migrations (`upToDate: true`), verified schema (`public=15` tables + `public.paper_status`, `engine=29`, `verifier_private=4`), RLS policies, and immutability triggers over Supavisor `:5432`.
  - PostgREST exposure verified (`db_schema=public,graphql_public`; `verifier_private` & `engine` return `HTTP 406`; `anon` on `public.reports` & `public.paper_status` returns `HTTP 401`). Role isolation verified (`necro_repairer` denied `InsufficientPrivilege` on `verifier_private.claims`).
  - Pre-rerun cleanup (before `9ffed72` M5 rerun, leaving all immutable `public.reports` rows intact): deleted 2 orphaned Bug 2b duplicate Zenodo concept-DOI rows (`public.papers` restored to exact `9` curated papers), cleared 2 pre-PR #35 stuck `claimed` `recipe_learning` jobs, deleted 2 pre-PR #32 `no_claims_extracted` cache rows, and deleted 1 pre-PR #34 malformed `https://github` artifact row.
  - Auth URLs configured (`site_url=https://notebook-necromancer.vercel.app`, `uri_allow_list` per `docs/deploy.md` §2). Manual Dashboard items pending before judging: GitHub OAuth, Google OAuth, custom SMTP, and ORCID redirect URI (`https://notebook-necromancer.vercel.app/auth/orcid/callback`).
- **AWS EC2 (`t4g.large`, Ubuntu 26.04.1 LTS `resolute`, `aarch64`):**
  - Updated cleanly to `9ffed72` via `update.sh origin/main` and restarted `necromancer.service` (`active`, `enabled`).
  - All `6/6` permanent services `Up` (`worker`, `worker-verifier`, `worker-repairer`, `intake` `127.0.0.1:8085` HTTP `404`, `gate` `/_ping` `200`, `egress`), `sandbox` `Exited (0)`, `0` stray containers, `3/3` active pools (`general`, `repairer`, `verifier`) `running` in `public.worker_heartbeats`.
  - Observed resource headroom during and after arm64 `sandbox:py3.8` native C-extension build: peak `198.8%` CPU and `1.16 / 3 GiB` container RAM (`5.0 GiB` host RAM free); post-run `6.2 / 7.6 GiB` RAM free (`4.0 GiB` swap free) and `29 / 48 GiB` disk free (`41%` used).
  - Health endpoint reality: no public HTTP `/health` endpoint exists on `main`; EC2 security group remains SSH-only (TCP 22 from operator `/32`), with liveness verified via SSH (`systemctl status necromancer`, `compose.sh ps`, internal `gate /_ping`, loopback `intake` `:8085`) and live `public.worker_heartbeats`.

## M5 Clean Live End-to-End Rerun (9 Curated Papers on `9ffed72`, 2026-12-04)

After landing PR #32 (Bug 4), PR #34 (Bugs 1, 2a, 2b, 5, 6), and PR #35 (Bugs 3 & 7) on `9ffed72` (post-merge CI `47348900736` and E2E `47348900665` green), all 9 curated demo papers from `docs/demo-papers.md` ran cleanly end-to-end through the live `6/6` worker queue on EC2 in **`8m 53s`** with **ZERO `check_failed`**, **ZERO `RouterError`**, **ZERO `invalid_json`**, **ZERO stray containers**, and **ZERO false `"Reproducible"` badges**.

- **Aggregate observed outputs (clean rerun):**
  - **Queue & Reports:** **`9/9` `closed_reason=reported`**, **`18/18` jobs `done`** (`9 code_pulse` + `9 recipe_learning`), **`9/9` `pdf_state=done`** (`3,205`–`10,867 B` PDFs in S3 `reports`), **`9/9` `public.badges`** updated, **`9/9` `public.resurrection_specs`**, **`3` new `public.findings`** (`ff2f2dff` high on `2005.03692`, plus `2` `link_check` findings on `peerj.4568`).
  - **Claims & Paper Texts:** **`154` claims extracted** (`154` `verifier_private.claim_results`, `0` `claim_mappings`, `0` refusals) across all **`6/6` papers with stored text** (`6` files, `11.6 MB` in S3 `paper_texts`).
  - **Real OpenAI token usage (rolled up live into `9/9` `public.runs.tokens`):** `63` API calls (`0` refusals) = `17` `claim_extraction` (`82,737` in / `13,582` out) + `32` `cell_labeling` (`11,527` in / `416` out) + `12` `report_text` (`7,152` in / `379` out) + `2` `repair` (`2,384` in / `339` out) = **`103,800` input / `14,716` output (`118,516` total tokens)** (`gpt-5.4-mini-2026-03-17`: `115,793`; `gpt-5.4-2026-03-05`: `2,723`). Note: `public.runs.cost_usd` remained `0.0000` only because `MODEL_PRICES_JSON` is not yet configured/forwarded in compose.

| # | Paper | DOI | Run ID | Outcome / Reason | PDF Size (S3) | Stored Text & Claims | Tokens (`runs.tokens`) | Badge & Live Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | EMOGI: multiomics GCN for cancer genes | `10.1038/s42256-021-00325-y` | `73d5bd6b` | `reported` / `data_missing` (`code_unavailable`) | `3,345 B` | Unavailable (paywalled) / `0` claims | `232` (`gpt-5.4-mini`) | `Code or data unavailable` (`missing: code link`) |
| 2 | Towards story-based classification of movie scenes | `10.1371/journal.pone.0228579` | `0e56288c` | `reported` / `data_missing` (`code_unavailable`) | `9,343 B` | `1.97 MB` PLOS PDF / **`43` claims** | `23,112` (`gpt-5.4-mini`) | `Code or data unavailable` (`missing: code link`); PR #34 rejoined `github.com/llafcode/The_FSD_dataset` (`alive=1`, classified `kind=data`) |
| 3 | Learning under Model Misspecification (PAC2BAYES) | `10.48550/arxiv.1912.08335` | `67b36833` | `reported` / **`data_missing`** (`code_unavailable`) | `10,867 B` | `4.01 MB` arXiv src / **`36` claims** | `19,562` (`gpt-5.4-mini`) | `Code or data unavailable` (`missing: notebook`); PR #35 honesty fix verified (`pgm-lab/pac2bayes`, `0` `.ipynb` at R1.10 cutoff) |
| 4 | Syntactic Generalization in Neural Language Models | `10.48550/arxiv.2005.03692` | `9b5f2bd1` | `reported` / **`unrepairable`** (`environment_not_installable`) | `9,859 B` | `272 KB` arXiv src / **`36` claims** | `32,877` (`gpt-5.4`: `2,723`, `gpt-5.4-mini`: `30,154`) | **`Not automatically repairable`**; full 6-stage run: `building_environment` (`457.3s`, `sandbox:py3.8`, 2020 `numpy==1.18.4` bit-rot) -> `repairing` (`35.5s`, 32x `cell_labeling` + 2x `repair` large) -> `verifying` (`12.7s`) -> `reported` (`2.5s`); `1` high finding (`ff2f2dff`) |
| 5 | [Re] Fairness and Bias in Online Selection | `10.5281/zenodo.6574689` | `ac866404` | `reported` / `data_missing` (`code_unavailable`) | `6,223 B` | `3.06 MB` Zenodo PDF / **`16` claims** | `11,727` (`gpt-5.4-mini`) | `Code or data unavailable` (`missing: code link`); PR #34 Zenodo `Content-Type` + in-place upsert verified (`0` duplicate papers) |
| 6 | [Re] Cluster-based Approach for Improving Isotropy | `10.5281/zenodo.6574649` | `f06e7954` | `reported` / `data_missing` (`code_unavailable`) | `5,982 B` | `134 KB` Zenodo PDF / **`10` claims** | `13,683` (`gpt-5.4-mini`) | `Code or data unavailable` (`missing: code link`); PR #34 Zenodo `Content-Type` + in-place upsert verified (`0` duplicate papers) |
| 7 | Multimodal Emotion Recognition | `10.7717/peerj-cs.804` | `b1c7ff95` | `reported` / `data_missing` (`code_unavailable`) | `3,205 B` | Unavailable (PMC returned `text/html`) / `0` claims | `221` (`gpt-5.4-mini`) | `Code or data unavailable` (`missing: code link`) |
| 8 | Pre-trained CNNs for Malaria Parasite Detection | `10.7717/peerj.4568` | `16c13570` | `reported` / `data_missing` (`code_unavailable`) | `7,679 B` | `2.17 MB` Oxford ORA PDF / **`13` claims** | `16,882` (`gpt-5.4-mini`) | `Code or data unavailable` (`missing: code link`); PR #34 OA location fallback verified; `2` `link_check` findings (HTTP `401`/`403` on `peerj.com`) |
| 9 | ML to Predict Properties of Energetic Materials | `10.1038/s41598-018-27344-x` | `344dd8ae` | `reported` / `data_missing` (`code_unavailable`) | `3,205 B` | Unavailable (Nature returned `text/html`) / `0` claims | `220` (`gpt-5.4-mini`) | `Code or data unavailable` (`missing: code link`); PR #34 null `author.id` fix verified (`0` `check_failed`) |

## All 7 M5 Bugs Verified Fixed Live (`9ffed72`)

1. **Bug 1 (`openalex.py` null `author.id`, PR #34):** `0/9` `check_failed` (down from `2/9`).
2. **Bug 2a/2b (Zenodo duplicate `Content-Type` + concept-DOI duplication, PR #34):** Both Zenodo PDFs downloaded & stored (`3.06 MB`, `134 KB`), and `public.papers` stayed exact `9` rows (`0` duplicates).
3. **Bug 3 (CRITICAL zero-notebook honesty invariant, PR #35):** `1912.08335` (`0` `.ipynb` at R1.10 cutoff) honestly classified `data_missing`/`code_unavailable` (`missing: notebook`) with `0` false `"Reproducible"` badges.
4. **Bug 4 (`claim_extraction` 2048-token truncation, PR #32):** `154` claims extracted across `6/6` papers with stored text (`0` `invalid_json` refusals, up from `0` claims).
5. **Bug 5 (PLOS ONE 2-column PDF URL line-wrap, PR #34):** `movie-scene` cleanly rejoined `https://github.com/llafcode/The_FSD_dataset` (`alive=1`, `0` malformed `https://github` errors).
6. **Bug 6 (OpenAlex `locations[].pdf_url` fallback, PR #34):** `peerj.4568` fetched `2.17 MB` Oxford ORA PDF and extracted `13` claims.
7. **Bug 7 (Derived-job routing + model token/cost rollup, PR #35):** `18/18` jobs `done` (`0` `RouterError`), and `9/9` `public.runs.tokens` populated live (`118,516` tokens).

## Remaining Waits & Backlog Notes

1. **Unlanded `web-panel` plan:** Adds `public.targets` (clearing periodic `UndefinedTable` tick notices), live Supabase queries, and auth callback routes in `apps/web`.
2. **Non-blocking backlog observations from clean M5 rerun:**
   - `MODEL_PRICES_JSON` is not yet configured or forwarded in `docker-compose.yml` to `worker-verifier`/`worker-repairer` (needed for non-zero `public.runs.cost_usd`; token counts already roll up).
   - `movie-scene`'s `github.com/llafcode/The_FSD_dataset` link was classified `kind=data` (from the Data Availability section), and Zenodo ReScience code links in metadata were not mapped as `kind=code`.
   - ReScience PDFs emit optional `pypdf` Type1 font warnings (`fontTools` optional); PMC/Nature HTML interstitials are safely rejected by the media-type allow-list.
   - `repair/labeling.py:41` uses `_MAX_OUTPUT_TOKENS=32` without `reasoning_effort="low"` (noted during PR #32 review).
3. **Manual Dashboard Auth setup (before judging):** Configure GitHub OAuth, Google OAuth, custom SMTP, and ORCID callback URI (`https://notebook-necromancer.vercel.app/auth/orcid/callback`).

## Rollout Log

| Date (UTC) | Step | Target | Observed Outcome |
| --- | --- | --- | --- |
| 2026-12-04 | Initialize `deploy/live-rollout`, update `docs/disclosure.md`, scaffold `docs/deploy-status.md`, fix EC2 & Vercel deploy scripts | Repo (`PR #19`) | PR CI green (`47308082387`); rebase-merged at `7811ec4` (CI `47309081675` & E2E `47309081792` PASS) |
| 2026-12-04 | Deploy web panel to Vercel (`vercel_setup.py project`/`env`/`verify` + GitHub production deploy) | Vercel (`apps/web`) | **Live** at `https://notebook-necromancer.vercel.app` (`/` 200, `/explore` 200, `/p/emogi` 200, `/p/nonexistent-id-check` 404; 7/7 env vars) |
| 2026-12-04 | Provision EC2 `t4g.large` (`Ubuntu 26.04.1 LTS`, `arm64`), apply 10 Supabase migrations, set 7 `necro_*` roles, create 3 private S3 buckets, inject 40-key EC2 `.env`, seed 9 demo papers, fix `setup.sh` volume ownership | Supabase, AWS EC2 & Repo (`PR #21`) | PR #21 merged at `cebb701` (CI & E2E PASS); 10/10 migrations, 7/7 roles, 3/3 S3 buckets, 9 seeded papers, `gate`/`egress`/`intake` live |
| 2026-12-04 | Roll out PR #22 (`link-pulse`), PR #24 (`verifier`), PR #25 (`repair-loop-2`), PR #28 (`fix-worker-py`), PR #27 (`fix-containers`), and PR #29 (`docs`) | Repo, GHCR, Supabase & AWS EC2 | Triple-green `main` (`CI`, `E2E`, `Release images` `5/5` GHCR); `12/12` migrations, PostgREST `406`, `6/6` systemd services `Up`, `3/3` live `worker_heartbeats`, `5/5` warm arm64 sandbox tags |
| 2026-12-04 | Roll out PR #30 (`reports`, `4eac01e`; EC2 at `1fe608f`): apply migrations #13–#14, run initial 9-paper M5 pass, root-cause 7 live engine bugs | Supabase & AWS EC2 | `14/14` migrations (`upToDate`), `public=15` + `paper_status`, `engine=29`, `verifier_private=4`, PostgREST `406`/`401`, `reports` S3 verified; 7 live engine bugs root-caused |
| 2026-12-04 | Land M5 engine fixes (PR #32, PR #34, PR #35 -> `9ffed72`), clean pre-fix DB artifacts, update EC2, and execute clean 9/9 live M5 rerun | Repo, Supabase & AWS EC2 | Post-merge `9ffed72` CI (`47348900736`) & E2E (`47348900665`) green; **`9/9` `reported`**, **`18/18` jobs `done`**, `0` `check_failed`, `0` `RouterError`, `0` `invalid_json`, `0` false `Reproducible` badges, `154` claims extracted across `6/6` texts, `118,516` OpenAI tokens rolled up live into `public.runs.tokens`, full 6-stage `repairing` path verified on `2005.03692` |
