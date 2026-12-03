# E2E harness

For the orchestrator session and the builders of the remaining plans. The harness in `tests/e2e/` drives the golden path of two demo papers through the engine and skips cleanly until the plans it needs have landed. It is written against the `design.md` contracts, not against unmerged code, so every name below is a name a design promises. If a plan lands under a different name, change the probe in `tests/e2e/probes.py` (`PLANS`), not the plan.

## What it covers

| Paper (docs/demo-papers.md) | Target | Expected | Asserted |
| --- | --- | --- | --- |
| 6. EMOGI | DOI `10.1038/s42256-021-00325-y`, `schulter/EMOGI`, `example/create_toy_example.ipynb` | fails, then a fix tried in the sandbox | run reaches `reported`; stage records; report validates; first failure is `environment` or `code`; the report lists at least one fix tried in the sandbox and each has a recorded trial (rule 5); no scientific cell changed (rule 3); data missing never replicated (rule 6) |
| 9. Story-based classification of movie scenes | DOI `10.1371/journal.pone.0228579`, `llafcode/The_FSD_dataset`, `Story Related Scene Classification in the Flintstones.ipynb` | runs | run reaches `reported`; `achieved_level` at least the requested level 1; outcome `working` or `repaired`; same report and invariant checks |

Both: no key or token in the report, `run_stages`, `findings`, `jobs`, `repair_attempts` or `cell_runs` text (rule 7); no `private` row in `engine.model_calls`. Never asserted: any paper value, or that a fix is scientifically right. `tests/e2e/invariants.py` holds the pure checks; `test_invariants.py` has Hypothesis properties for them.

## Flow

1. Create a fresh database from `NECRO_TEST_DATABASE_URL` and apply `supabase/migrations`.
2. Probe each plan (below). Missing item: the test skips and the reason names the plan.
3. Start one worker per pool: `python -m necromancer_worker.scheduler worker` with `NECRO_WORKER_POOL` set to `general`, `verifier` and `repairer`. Only the verifier and repairer pools get `OPENAI_API_KEY_PUBLIC`; `OPENAI_API_KEY_PRIVATE` is never passed. Set `NECRO_E2E_WORKERS=external` to use an engine that is already running instead.
4. Insert an owner and a `public.targets` row (`type='paper'`, `identifier=<DOI>`), call `public.enqueue_job('resolve_target', ...)`, wait for `public.target_papers`, call `public.enqueue_job('code_pulse', p_paper_id, p_level => 1, p_source => 'panel')`, wait for the run of that job to get a `closed_reason`.
5. Read `public.runs`, `public.run_stages`, `public.reports`, `engine.*` and `verifier_private.claim_results` and assert.

## What each plan must expose

| Plan | Probed item (un-skips when all exist) |
| --- | --- |
| worker-foundation | `necromancer_worker.core.migrate.apply_migrations`; `NECRO_TEST_DATABASE_URL` |
| resolver | tables `public.papers`, `public.target_papers`, `public.target_resolutions`; `necromancer_worker.resolver.targets.resolve_target`. The resolver must link the DOI to a `public.artifacts` row of kind `notebook` whose `repo_path` is the notebook path above |
| necromancer-mcp | `mcp_sources.client_from_env`, `mcp_sources.resolver_sources` |
| web-panel | tables `public.users`, `public.targets` (insert needs only `owner_id`, `type`, `identifier`) |
| scheduler-events | tables `public.jobs`, `runs`, `run_stages`, `worker_heartbeats`; function `public.enqueue_job` (keyword arguments `p_kind`, `p_target_id`, `p_paper_id`, `p_level`, `p_source`, `p_confidential`, `p_payload`, `p_requesting_account`; jsonb result with `job_id`, `status`); `necromancer_worker.scheduler.worker.run_worker`; `scheduler/__main__.py` with the `worker` subcommand; `runs.job_id`, `closed_reason`, `outcome`, `achieved_level`; stage names `link_check`, `building_environment`, `running`, `repairing`, `verifying`, `reported` |
| link-pulse | table `engine.link_checks`; `necromancer_worker.link_pulse.wiring.wire` |
| code-pulse | tables `engine.code_runs`, `cells`, `cell_runs`, `executions` (`kind='trial'`), `environments`; `necromancer_worker.code_pulse.repair_service.try_fix`; file `docker-compose.test.yml` |
| repair-loop | tables `engine.repair_attempts` (`fix_status`, `diff`, `execution_id`), `cell_labels`, `model_calls` (`key_project`); `necromancer_worker.repair.wiring.wire` |
| verifier | table `verifier_private.claim_results` (`verdict`); `necromancer_worker.verifier.wiring.wire` |
| reports | tables `public.reports` (`report`, `overall_status`), `public.findings`; `necromancer_worker.reports.schema.validate(report) -> list[str]`; report `findings[]` items with `fix_status`, `class`, `after_snippet` |

Also needed, not plans: a reachable Docker daemon, network access to `api.github.com`, and for EMOGI `OPENAI_API_KEY_PUBLIC` plus the repair-loop plan.

## Run it

Locally, from the repo root in PowerShell (a Postgres from the pinned `supabase/postgres` image, as in `ci.yml`, must be reachable):

```powershell
$env:NECRO_E2E = "1"
$env:NECRO_TEST_DATABASE_URL = "postgresql://postgres:<password>@localhost:5432/necro_test"
$env:NECRO_E2E_ROLE_PASSWORD = "<password of the necro_* roles>"   # only if they have one
$env:OPENAI_API_KEY_PUBLIC = "<key>"                               # repair path only
uv run --directory services/worker pytest ../../tests/e2e -rs
```

Without `NECRO_E2E=1` everything skips. `NECRO_E2E_TIMEOUT_S` (default 2400) bounds each wait.

Lint, which `scripts/verify.py` does not cover for this folder:

```powershell
uv run ruff check tests/e2e
uv run ruff format --check tests/e2e
uv run --directory services/worker mypy --config-file ../../pyproject.toml ../../tests/e2e
```

In CI: `.github/workflows/e2e.yml`, on pushes to `main` and manual dispatch, runs the lint and then the harness with the same Postgres service as `ci.yml`. `OPENAI_API_KEY_PUBLIC` comes from the repository secret of that name; when it is empty the EMOGI tests skip.

## A failing golden path

A skip is not a failure: read the reason, it names the plan. A failure message names the paper, the stages with their outcome, error class and reason code, and the tail of each worker's output.

| Failure | Who acts |
| --- | --- |
| a probed name or column differs from the design | the plan's builder, or the orchestrator edits `PLANS` |
| run ends `check_failed`, or a stage stopped | the owner of the stage named in the message |
| an invariant check fails (secret, fix without trial, scientific cell, data missing replicated) | stop and treat as a rule breach (`necro-rules.md`); never relax the test |
| the demo paper changed upstream (notebook moved, repo gone) | a human decides about `docs/demo-papers.md` and `tests/e2e/papers.py` |
