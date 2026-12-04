# Deploy runbook

Ordered steps to put the panel (Vercel), the database (Supabase) and the engine (AWS EC2 t4g.large) online for the judging period in `docs/roadmap.md`. Everything under `scripts/deploy/` is prepared and tested offline. None of it has been run against the live Supabase project, Vercel or AWS. Each step says how to verify it and how to undo it.

Steps a person must do are marked **[HUMAN]**. Secrets are named here, never shown; they live in the shell environment, in `.env` on the server, or in SSM Parameter Store.

## What is ready and what waits

| Part | State on `main` (2026-12-04) | Effect on this runbook |
| --- | --- | --- |
| Migrations | 10 files on `main`: worker-foundation, resolver (core, private), engine RLS, code-pulse, repair-loop part 1, scheduler-events (3 files) | Step 1 applies these ten files. Later specs add files; rerun step 1 after each lands. |
| Reports, web-panel tables | not landed (`scheduler-events` tables landed) | `seed` import of reports stops with a message until the reports migrations are applied. |
| Web panel | screens read fixtures from `lib/demo/`; no Supabase client yet | The Vercel project builds and serves the fixtures. The variables in step 3 are unused until the web-panel plan wires Supabase. |
| Worker & pools | `scheduler-events` landed (`worker`, `worker-verifier`, `worker-repairer`, `intake` with per-pool allow-lists); Supavisor + Supabase Storage fixes landed | Workers intentionally refuse to start until `repair-loop` part 2 registers `recipe_learning`. Provision the host now (`--skip-env` or `.env`); start `necromancer.service` once `recipe_learning` lands. |
| Sandbox, gate, egress | landed on `main` (PR #7, PR #9) | `compose.sh` layers `docker-compose.prod.gate.yml` automatically and passes the host Docker socket GID (`DOCKER_GID`) into `gate`. |

## 0. Prerequisites

- Accounts: Supabase (project `gnwommlromhbsvigidej`), Vercel, AWS, GitHub (repository `bilalabic/notebook-necromancer`), an ORCID developer account.
- On the machine that runs the scripts: Python 3.12 (`python` resolves to it), Node.js 24 (the version CI uses; `npx` ships with it), and the PostgreSQL client `psql` (seed only). The scripts install nothing; the Supabase and Vercel CLIs run through pinned `npx` calls (`supabase@3.5.0`, `vercel@68.5.0`).
- Variables are set per shell, never in a tracked file. PowerShell: `$env:SUPABASE_ACCESS_TOKEN = Read-Host -MaskInput "token"`. bash: `read -rs SUPABASE_ACCESS_TOKEN; export SUPABASE_ACCESS_TOKEN`.

## 1. Database: Supabase migrations

**[HUMAN]** In the Supabase dashboard: Account, Access Tokens, create a token (`SUPABASE_ACCESS_TOKEN`). Project Settings, Database, reset or note the `postgres` password (`SUPABASE_DB_PASSWORD`).

```powershell
python scripts/deploy/migrate.py            # dry run: lists local files, then the CLI lists what is pending
python scripts/deploy/migrate.py --apply    # applies the pending files in order
```

The script checks every file name, then runs `npx supabase@3.5.0 db push --remote=<ref>` with `--dry-run` or `--yes`. The CLI records each file in `supabase_migrations.schema_migrations`, so a later `supabase db push` agrees with this script. Credentials reach the CLI through the environment only.

Verify: rerun without `--apply`; it lists nothing pending. In the SQL editor: `select version, name from supabase_migrations.schema_migrations order by version;` shows the ten files, and `select rolname from pg_roles where rolname like 'necro_%';` shows seven roles.

Roll back: migrations are forward-only. A mistake is fixed by a new migration file, never by editing an applied one.

Unverified: whether the CLI needs a `supabase/config.toml` for `--workdir` (web-panel's first attended step creates it with `supabase init`); the flags come from the CLI's own `--help`.

### 1a. Role passwords and the worker's connection strings

The first migration creates seven login roles without passwords (`necro_resolver`, `necro_link_pulse`, `necro_code_pulse`, `necro_repairer`, `necro_verifier`, `necro_reporter`, `necro_scheduler`).

**[HUMAN]** In the SQL editor, once per role, with a long random password you generate (keep them in a password manager, not in a file in the repo):

```sql
alter role necro_resolver password '<new password>';
```

The worker reads one connection string per role from `NECRO_DB_URL_RESOLVER`, `_LINK_PULSE`, `_CODE_PULSE`, `_REPAIRER`, `_VERIFIER`, `_REPORTER`, `_SCHEDULER`.

**Decision (2026-12-03): the engine connects through the Supavisor shared pooler in session mode.** It is reachable over IPv4 on the free plan, so the EC2 instance needs no IPv6 and the project needs no IPv4 add-on. Session mode (port 5432 on the pooler host) keeps one Postgres session per client connection, which the queue's `FOR UPDATE SKIP LOCKED` claims and per-session settings need. Never use transaction mode (port 6543). Form, with the user `<role>.<project-ref>` that the shared pooler requires for a custom role (percent-encode special characters in the password):

```
postgresql://necro_resolver.gnwommlromhbsvigidej:<password>@<pooler-host>:5432/postgres?sslmode=require
```

**[HUMAN]** Copy `<pooler-host>` (`aws-<index>-<region>.pooler.supabase.com`) from the dashboard: **Connect**, **Session pooler**. It cannot be derived from the region. Sources: Supabase docs, [Connect to your database](https://supabase.com/docs/guides/database/connecting-to-postgres) ("Shared pooler, session mode" and "Endpoints and IP versions").

**Supported on `main` (as of `eed0686`).** `core.db.connect` accepts `<role>` or `<role>.<project-ref>`, applies `TimeZone=UTC` and `statement_timeout` with post-connect `SET` statements instead of the `options` startup parameter, and disables server-side prepared statements. Always use session mode (port 5432) or a direct connection — never transaction mode (port 6543).

Test from the server: `psql` with one role's URL must connect and `select current_user;` must print the bare role name.

### 1b. Storage buckets

**[HUMAN]** Supabase Storage: create private buckets `main` and `reports` (plus `paper_texts` if hosting all three stores in Supabase Storage; see 1c). Under Storage, S3 connection, create a **separate** S3 access key for each store. `core.settings` refuses two stores that share an access key id, so reusing one key makes the worker stop at start. Set `NECRO_BLOB_<N>_BACKEND=s3`, `NECRO_BLOB_<N>_S3_ENDPOINT=https://gnwommlromhbsvigidej.storage.supabase.co/storage/v1/s3`, `NECRO_BLOB_<N>_S3_REGION`, `NECRO_BLOB_<N>_S3_BUCKET`, and the key pair for each store. `NECRO_BLOB_<N>_S3_ADDRESSING_STYLE` defaults to `path` (required by Supabase Storage and MinIO); leave it unset or set `path` for Supabase Storage, and set `virtual` only when pointing a store at real AWS S3.

Limit: every Supabase Storage S3 key reaches every bucket of the project. The `main` key, which the repairer holds, can therefore also read `reports` (and `paper_texts` if hosted in Supabase Storage), while the design keeps the repairer away from `reports` (R18.3) and `paper_texts` (resolver R10.4, R10.5). Hosting `paper_texts` (and optionally `reports`) in dedicated AWS S3 buckets with the 1c recipe closes that gap; see section 8.

### 1c. The `paper_texts` store: Supabase Storage or a separate AWS S3 bucket

The `paper_texts` store holds paper texts and confidential manuscripts, which can carry target numbers; only the general, verifier, and intake services receive its credentials in `docker-compose.yml`, never `worker-repairer` (resolver R10.4, R10.5).

- **Supabase Storage option (quickest, default `path` addressing):** create a private `paper_texts` bucket and a third distinct S3 access key in Supabase Storage, then set `NECRO_BLOB_PAPER_TEXTS_BACKEND=s3`, `NECRO_BLOB_PAPER_TEXTS_S3_ENDPOINT=https://gnwommlromhbsvigidej.storage.supabase.co/storage/v1/s3`, `NECRO_BLOB_PAPER_TEXTS_S3_REGION`, `NECRO_BLOB_PAPER_TEXTS_S3_BUCKET=paper_texts`, and the key pair (`NECRO_BLOB_PAPER_TEXTS_S3_ADDRESSING_STYLE` defaults to `path`). Trade-off: Supabase Storage S3 keys are project-wide (1b) and do not provide bucket-scoped IAM isolation or an S3 lifecycle expiry rule on `intake/`.
- **Dedicated AWS S3 bucket option (strict IAM isolation + lifecycle backstop):** put `paper_texts` in its own private AWS S3 bucket with its own IAM user, no versioning, SSE-S3 encryption, and a 7-day `intake/` expiry rule, and set `NECRO_BLOB_PAPER_TEXTS_S3_ADDRESSING_STYLE=virtual`. `scripts/deploy/aws_paper_texts.py` prints the three documents for one bucket without calling any AWS API:

```powershell
python scripts/deploy/aws_paper_texts.py --bucket <bucket-name> --account-id <12-digit id> --out-dir paper-texts-aws
```

| File | What it sets |
| --- | --- |
| `bucket-policy.json` | refuses any request that is not over TLS, and any `PutObject` that names a server-side encryption other than SSE-S3 |
| `lifecycle.json` | `intake/` objects (confidential manuscripts) expire after 7 days as a backstop: the confidential cleanup job deletes them right after the run (scheduler-events R16.8, R20), and this rule catches a cleanup that failed. Incomplete multipart uploads are aborted after 1 day. Paper texts under `<paper_id>/` do not expire: the verifier reads them again on a later check |
| `iam-policy.json` | the store's IAM user may list this bucket and get, put and delete its objects, nothing else |

Deletion policy: versioning stays **off**, so a delete removes the only copy. That is what makes the confidential deletion real; with versioning on, a deleted manuscript would survive as a noncurrent version. Default encryption is SSE-S3. Block Public Access is on for all four settings, and ACLs are disabled (bucket owner enforced).

**[HUMAN]** In AWS CloudShell (same region as the EC2 instance), after uploading the three files:

```bash
B=<bucket-name>; R=<region>
aws s3api create-bucket --bucket "$B" --region "$R" --create-bucket-configuration LocationConstraint="$R"
aws s3api put-public-access-block --bucket "$B" --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-ownership-controls --bucket "$B" --ownership-controls 'Rules=[{ObjectOwnership=BucketOwnerEnforced}]'
aws s3api put-bucket-encryption --bucket "$B" --server-side-encryption-configuration '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
aws s3api put-bucket-policy --bucket "$B" --policy file://bucket-policy.json
aws s3api put-bucket-lifecycle-configuration --bucket "$B" --lifecycle-configuration file://lifecycle.json
aws iam create-user --user-name necro-paper-texts
aws iam put-user-policy --user-name necro-paper-texts --policy-name necro-paper-texts-bucket --policy-document file://iam-policy.json
aws iam create-access-key --user-name necro-paper-texts
```

In `us-east-1`, leave out `--create-bucket-configuration`. Put the access key straight into the server's `.env` (or SSM) and nowhere else; CloudShell shows it once.

Worker settings for the AWS S3 option: `NECRO_BLOB_PAPER_TEXTS_BACKEND=s3`, `NECRO_BLOB_PAPER_TEXTS_S3_ADDRESSING_STYLE=virtual`, `NECRO_BLOB_PAPER_TEXTS_S3_ENDPOINT=https://s3.<region>.amazonaws.com`, `NECRO_BLOB_PAPER_TEXTS_S3_REGION=<region>`, `NECRO_BLOB_PAPER_TEXTS_S3_BUCKET=<bucket-name>`, `NECRO_BLOB_PAPER_TEXTS_S3_ACCESS_KEY_ID`, `NECRO_BLOB_PAPER_TEXTS_S3_SECRET_ACCESS_KEY`. `docker-compose.yml` sets each service's `NECRO_BLOB_STORES` (`worker` and `intake`: `main,paper_texts`; `worker-verifier`: `main,paper_texts,reports`; `worker-repairer`: `main` only), and `docker-compose.prod.yml` forwards `NECRO_BLOB_<N>_S3_ADDRESSING_STYLE` with the same per-pool scope.

Verify: `aws s3api get-bucket-versioning --bucket "$B"` prints nothing (never enabled); `aws s3api get-public-access-block --bucket "$B"` shows four `true`; an unsigned `curl https://$B.s3.$R.amazonaws.com/` returns `AccessDenied`.

Undo: `aws s3 rb s3://$B --force` deletes the bucket and every object in it, for good; `aws iam delete-access-key`, `delete-user-policy`, `delete-user` remove the user.

## 2. Supabase Auth

**[HUMAN]** Authentication, URL configuration: Site URL `https://<your-vercel-domain>`; redirect URLs `https://<your-vercel-domain>/auth/callback`, `https://<your-vercel-domain>/auth/confirm`, and `http://localhost:3000/**` for local work. The routes come from the web-panel design.

**[HUMAN]** Providers (web-panel design: GitHub, Google, email link, ORCID):

| Provider | Create | Callback URL to register |
| --- | --- | --- |
| GitHub | an OAuth App in GitHub developer settings | `https://gnwommlromhbsvigidej.supabase.co/auth/v1/callback`; put its client id and secret into Authentication, Providers, GitHub |
| Google | an OAuth client (web) in Google Cloud Console | the same Supabase callback; client id and secret into Providers, Google |
| Email link | nothing; Supabase's built-in mailer is rate limited, so add custom SMTP under Authentication for the judging period | none |
| ORCID | a public API client at orcid.org (Developer Tools) | `https://<your-vercel-domain>/auth/orcid/callback`; the id and secret go to Vercel (step 3) as `ORCID_CLIENT_ID` and `ORCID_CLIENT_SECRET`, not to Supabase (Supabase has no ORCID provider) |

Verify: the sign-in page shows four buttons and each completes a round trip. This needs the web-panel auth routes, which are not on `main` yet.

## 3. Panel: Vercel

**[HUMAN]** Create a Vercel token (Account Settings, Tokens): `VERCEL_TOKEN`; set `VERCEL_SCOPE` to the team slug if the project belongs to a team. **[HUMAN]** Install the Vercel GitHub app for `bilalabic/notebook-necromancer` (Vercel dashboard, Add New Project, Import Git Repository, or GitHub Settings, Applications). Project creation fails with a "GitHub integration" message until this is done.

```powershell
python scripts/deploy/vercel_setup.py project             # dry run: prints the settings
python scripts/deploy/vercel_setup.py project --apply     # creates or patches the project
python scripts/deploy/vercel_setup.py verify              # reads it back
```

Settings: root directory `apps/web`, framework Next.js, Node `24.x` (CI uses 24), repository `bilalabic/notebook-necromancer`. `verify` also compares the production branch with `main` (Vercel uses the repository's default branch; if it differs, set it under Settings, Git).

Set the variables from your shell (the Supabase values are the project's URL and anon key, the rest are yours):

```powershell
# Needs: SUPABASE_URL, SUPABASE_ANON_KEY, NEXT_PUBLIC_SITE_URL, SUPABASE_SERVICE_ROLE_KEY,
#        ORCID_CLIENT_ID, ORCID_CLIENT_SECRET, REMOVAL_IP_SALT   (ORCID_BASE_URL is optional)
python scripts/deploy/vercel_setup.py env             # dry run: names and kinds only
python scripts/deploy/vercel_setup.py env --apply
```

Only `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY` and `NEXT_PUBLIC_SITE_URL` are stored as plain variables; every other variable is stored as sensitive and has no `NEXT_PUBLIC_` prefix. The script refuses to run if the service role key sits in a public slot. Values travel on stdin to the CLI, never on a command line. `NEXT_PUBLIC_SITE_URL` is the production domain, so create the project first, read its domain, then run `env`. Generate `REMOVAL_IP_SALT` with `python -c "import secrets; print(secrets.token_urlsafe(32))"` and keep it: changing it resets the removal rate limit history.

**[HUMAN]** Deploy: merge to `main` (Vercel builds each push) or run `npx vercel@68.5.0 deploy --prod` from a linked checkout.

Verify: the production URL loads `/explore`; `/p/<unknown id>` returns 404. Roll back: Vercel dashboard, Deployments, promote the previous deployment (instant rollback), or `vercel rollback`.

## 4. Engine: AWS EC2 t4g.large

**[HUMAN]** In the EC2 console, launch:

| Setting | Value |
| --- | --- |
| AMI | Ubuntu Server 24.04 or 26.04 LTS, 64-bit (Arm), Canonical |
| Type | t4g.large (2 vCPU, 8 GB, arm64) |
| Root volume | 40 GiB gp3, encrypted (Docker images, the `necro_envs` and `necro_runs` volumes, and build cache; raise it if `df -h /` passes 70%) |
| Key pair | an ed25519 key pair you hold |
| Network | the default VPC and subnet, auto-assign public IPv4 on. No IPv6 is needed: the engine reaches Supabase through the session pooler over IPv4 (1a) |
| Security group | inbound: SSH (TCP 22) from your IP as `/32`, nothing else. Outbound: allow all |
| IAM instance profile | only when using SSM for the `.env`: the policy below |

Nothing else needs to be inbound. The panel never calls the worker: both talk through Supabase (`worker_heartbeats`, `jobs`), so the roadmap's "point the panel's worker address to the server" needs no address. The submission intake (`serve-intake`, scheduler-events) listens on `127.0.0.1:8085` only; opening it to a journal's server is a later decision. An Elastic IP is not needed: no allow-list depends on the address. Allocate one only if Supabase network restrictions are switched on, and release it with the instance, since an idle Elastic IP is billed.

**[HUMAN]** Cost guard: AWS Billing, Budgets, create a monthly cost budget of 150 USD with an alert at 100% of the budget (actual) to your e-mail. The roadmap plans about 100 USD of EC2 and a 100 USD buffer on a 200 USD credit. Budgets alert, they do not stop spending.

### 4a. Environment on the server

Two ways, pick one. Either way the file ends up at `/opt/notebook-necromancer/.env`, mode 600, owner `necro`.

- File: write the variables of `.env.example` (production values) on your machine, `scp` it to the server's home directory, pass `--env-file`. Delete the copy afterwards.
- SSM: one SecureString parameter per variable, the name's last segment being the variable name (`/necro/prod/NECRO_DB_URL_SCHEDULER`). Create each from a file so the value never appears on a command line: `aws ssm put-parameter --name /necro/prod/NAME --type SecureString --value file://value.txt --overwrite`. The instance role needs `ssm:GetParametersByPath` on `arn:aws:ssm:<region>:<account>:parameter/necro/prod*` and, only if the parameters use a customer managed key, `kms:Decrypt` on that key. Values with a line break are refused. Avoid `$` in values, because compose interpolates `.env`.

Production values to set beyond the placeholders: `NECRO_ENV=production`, the seven `NECRO_DB_URL_*` (step 1a), `NECRO_BLOB_*` (steps 1b–1c, including `NECRO_BLOB_<N>_S3_ADDRESSING_STYLE=virtual` only for real AWS S3 buckets; Supabase Storage uses the `path` default), `OPENAI_API_KEY_PUBLIC`, `OPENAI_API_KEY_PRIVATE`, `OPENAI_MODEL_REPAIR`, `OPENAI_MODEL_EXTRACT`, `GITHUB_TOKEN`, `KAGGLE_API_TOKEN`, `SUBMISSION_WEBHOOK_SECRET`, the notification secrets (`TELEGRAM_BOT_TOKEN`, `SLACK_WEBHOOK_URL`), and `CODE_PULSE_MEMORY_MB=3072` or less (see the memory plan in `docker-compose.prod.yml`). The root `docker-compose.yml` now defines all four pool/intake services (`worker`, `worker-verifier`, `worker-repairer`, `intake`) with explicit per-pool environment allow-lists and no shared `env_file`, so each container receives only its own secrets from the host `.env`.

### 4b. Install

```bash
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/bilalabic/notebook-necromancer.git /tmp/necro   # a private repo needs a token or deploy key
sudo bash /tmp/necro/scripts/deploy/ec2/setup.sh --ref origin/main --env-file ~/necro.env
# or: --ssm-prefix /necro/prod --region <region>
# or (provision host before .env is ready; cannot combine with --start): --skip-env
```

`setup.sh` is idempotent. It installs Docker Engine and the compose plugin from Docker's apt repository, writes Docker log rotation (10 MB x 5), creates the `necro` user (member of the `docker` group, which is root-equivalent on this host, so keep the box single-purpose), makes a 4 GB swap file, clones the repository to `/opt/notebook-necromancer` at `--ref` (a branch as `origin/<name>`, a tag or a commit), installs `.env` (or skips it with `--skip-env`), validates the compose files, and enables `necromancer.service`. Add `--start` to start it.

The service runs `scripts/deploy/ec2/compose.sh`, which layers `docker-compose.prod.yml` (log limits, stop grace periods, pool-scoped `_S3_ADDRESSING_STYLE` pass-through, and memory/CPU caps for `worker`, `worker-verifier`, `worker-repairer`, and `intake`) and `docker-compose.prod.gate.yml` (log limits, CPU/memory caps, and host Docker socket `group_add` for `gate` via auto-detected `DOCKER_GID`) on the root `docker-compose.yml`. Images are built on the box for the host architecture (arm64). The override does not touch the sandbox policy and does not mount the Docker socket into any worker; only the `gate` service mounts it. Note that `compose.sh build` only builds `notebook-necromancer/sandbox:py3.12` (and `sandbox:local` for `egress`); older sandbox tags (`py3.7`–`py3.11`) allow-listed by `gate` must be built locally on EC2 with `--build-arg PAPER_PYTHON=<ver>`, pulled and retagged from GHCR (`.github/workflows/release-images.yml`), or restricted via `CODE_PULSE_PYTHON_IMAGES=3.12`.

Verify:

```bash
systemctl status necromancer --no-pager
sudo -u necro /opt/notebook-necromancer/scripts/deploy/ec2/compose.sh ps
journalctl -u necromancer -n 100 --no-pager
```

and in the SQL editor `select worker_id, pool, state, last_seen_at from public.worker_heartbeats;` (created by the `scheduler-events` migration; workers start reporting heartbeats once `repair-loop` part 2 registers `recipe_learning`).

### 4c. Update and roll back

```bash
sudo bash /opt/notebook-necromancer/scripts/deploy/ec2/update.sh origin/main   # prints the commit it leaves and the one it reaches
sudo bash /opt/notebook-necromancer/scripts/deploy/ec2/update.sh <previous sha>   # rollback
```

Apply new migrations first (step 1) when the new commit has some; a migration is not undone by a code rollback. To change variables, rerun `setup.sh` with `--env-file` or `--ssm-prefix`, then `sudo systemctl restart necromancer`. Stop: `sudo systemctl stop necromancer` (30 s grace). Remove: `sudo systemctl disable --now necromancer`, then terminate the instance.

## 5. Demo data: the seed

The panel must work when the engine is down, without inventing any result (necro-rules rule 1). A seed holds only two things. Import them in this order: real reports first, then the demo paper metadata. The other order fails: the demo papers would take the DOIs first with new ids, the export's papers would then be skipped as existing, and its reports would point at paper ids the target does not have, so the whole import rolls back.

**1. Real reports exported from a database where the engine ran** (for example the local Docker database after the demo runs). The source must be a database the real engine ran against. Never export from a test or E2E database, or from any database seeded with synthetic rows: the export copies whatever reports it finds, and synthetic reports on the public board would be a fabricated result.

```powershell
# SEED_SOURCE_DB_URL: that database; a read-only role is enough
python scripts/deploy/seed/reports_seed.py export --out reports-export.json
python scripts/deploy/seed/reports_seed.py import --file reports-export.json            # dry run
python scripts/deploy/seed/reports_seed.py import --file reports-export.json --apply
```

**2. Demo paper metadata** (`scripts/deploy/seed/demo_papers.json`): title, DOI, arXiv id and publication date of the nine papers in `docs/demo-papers.md`. Papers already loaded by step 1 are left as they are. The others have no run and no report, so the panel's `paper_status` shows them as "Not checked yet" until the engine runs them. A file of this kind can only contain the `papers` table; the importer refuses anything else. Repositories and venues are kept in the file's `reference` list only, because `papers` has no such columns and the resolver discovers the code link itself. Decision (2026-12-03): the board starts with these nine curated papers; more are added only if time allows after the E2E pass.

```powershell
# SEED_TARGET_DB_URL: the session pooler URL as the postgres user, postgresql://postgres.gnwommlromhbsvigidej:<password>@<pooler-host>:5432/postgres (IPv4, works from your machine)
python scripts/deploy/seed/reports_seed.py import --demo-papers            # dry run
python scripts/deploy/seed/reports_seed.py import --demo-papers --apply
```

The export takes public papers (not confidential, no accepted removal request) that have a public report, with their artifacts, authorships, runs, run stages, report, findings and badge. It never reads `claims`. It leaves out `runs.target_id`, `runs.journal_space_id` and `papers.submission_id`, which point at the source database's owners. The file is written to the path you give; do not commit it unless you have checked it. The import checks the row counts, refuses confidential rows and unknown tables, stops with the name of the owning migration if a table is missing in the target, runs as one transaction, and leaves existing rows untouched (`ON CONFLICT DO NOTHING`). It is written against the resolver, scheduler-events and reports designs; the `reports` tables are not on `main` yet, so the import of reports is still untested against a real schema.

Undo: the demo papers are removable with `delete from public.papers where doi in (<the nine DOIs>);` (only while nothing references them). Imported reports are immutable by design; remove the paper's rows by hand if a wrong file was loaded.

## 6. Checklist of human actions

| # | Where | Action |
| --- | --- | --- |
| 1 | Supabase | access token, `postgres` password |
| 2 | Supabase SQL editor | `alter role ... password` for seven roles (1a) |
| 3 | Supabase Storage, AWS | buckets `main`, `reports` and two S3 keys (1b); the `paper_texts` bucket and IAM user in AWS CloudShell (1c); copy the session pooler host (1a) |
| 4 | Supabase Auth | site URL, redirect URLs, GitHub and Google OAuth apps, SMTP (2) |
| 5 | ORCID | public API client with the redirect URI (2) |
| 6 | Vercel | token; GitHub app for the repository; first production deploy (3) |
| 7 | AWS | launch the instance (default VPC, IPv4), security group, key pair; optional IAM role for SSM; the 150 USD budget alert (4) |
| 8 | Your shell | export the variables named in each step; nothing is stored in the repository |

None of these steps blocks tonight's work: the plans are built and tested against local databases, and the E2E job runs in GitHub Actions. They are needed only for the deploy itself.

## 7. Secrets and where each lives

| Variable | Used by | Lives in |
| --- | --- | --- |
| `SUPABASE_ACCESS_TOKEN`, `SUPABASE_DB_PASSWORD` | `migrate.py` | your shell |
| `VERCEL_TOKEN`, `VERCEL_SCOPE` | `vercel_setup.py` | your shell |
| `SUPABASE_SERVICE_ROLE_KEY`, `ORCID_CLIENT_SECRET`, `REMOVAL_IP_SALT` | panel, server only | Vercel (sensitive) |
| `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `NEXT_PUBLIC_SITE_URL` | panel, browser | Vercel (plain) |
| `NECRO_DB_URL_*`, `NECRO_BLOB_*`, `OPENAI_*`, `GITHUB_TOKEN`, `KAGGLE_API_TOKEN`, notification secrets | worker | server `.env` (mode 600) or SSM |
| `NECRO_BLOB_PAPER_TEXTS_S3_ACCESS_KEY_ID`, `NECRO_BLOB_PAPER_TEXTS_S3_SECRET_ACCESS_KEY` | general and verifier pools, never the repairer | server `.env` (mode 600) or SSM |
| `SEED_SOURCE_DB_URL`, `SEED_TARGET_DB_URL` | `reports_seed.py` | your shell |

## 8. Open items

- **Resolved (2026-12-04, `eed0686`):** `core.db.connect` now accepts `<role>.<project-ref>` for the Supavisor session pooler, sets `TimeZone=UTC` and `statement_timeout` with post-connect `SET` statements, disables server-side prepared statements, and `core.blobstore` defaults to `path` addressing for Supabase Storage (with `virtual` for AWS S3).
- **Storage bucket isolation:** Supabase Storage S3 keys reach every bucket of the project (1b, 1c). Decide whether `paper_texts` and/or `reports` stay in Supabase Storage (`path` addressing) or move to dedicated AWS S3 buckets (`virtual` addressing, 1c recipe) for strict IAM separation from `worker-repairer`.
- **Starting the engine on EC2:** `scheduler-events` (`b4ae96f`) landed all four worker/intake services and `docker-compose.prod.yml` sets their resource caps, but workers intentionally refuse to start until `repair-loop` part 2 registers the `recipe_learning` handler. Also note root `docker-compose.yml` does not yet list `NECRO_BLOB_*_S3_ADDRESSING_STYLE` (currently forwarded by `docker-compose.prod.yml` for EC2).
- Live verification of Supabase migrations, Vercel project/env setup, and EC2 runtime smoke tests is tracked in `docs/deploy-status.md`.
