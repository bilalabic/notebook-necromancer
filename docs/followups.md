# Follow-ups

Non-blocking review notes and open questions from the build. Reviews block only for security
(sandbox escape, secrets, auth bypass), data loss or leaking private data, the verifier and
critical-cell honesty rule, or failing tests or CI; everything else is listed here.

## code-pulse

- `test_code_pulse_docker_isolation.py`: the isolation probes set `Entrypoint` themselves; only
  `test_real_install_spec_runs_uv_with_its_cache_on_tmp` runs a spec exactly as built. Add one
  for the notebook spec.
- Volume roots `/runs`, `/envs` and `/data` may be root-owned while the worker runs as uid
  10001, so `mkdir` under `/envs` can fail. Check in the docker job.
- `repair_service.DEFAULT_RUNS_ROOT` is `/var/necro/runs`, while `__main__` uses `/runs`.
- `cleanup.run_prefixes` leaves `installs/<run_id>/` install logs of confidential runs in object
  storage (code-pulse R19); add the prefix.
- `levels.py`: the parquet sample helper writes under `necro_runs`, the notebook reads `/data`
  from `necro_data`, so parquet samples are not seen.
- `timemachine.cutoff_date` ignores the commit date when dependencies come from imports
  (requirements.md R8); it never goes past the publication date.
- The container wall-time limit lives only in the worker's wait; a dead worker leaves
  containers running. Add a sweep of `necro.managed` containers.
- Install containers mount the workspace read-only although they need only `/out` and `/env`.
- `services/sandbox/gate.Dockerfile`: `DOCKER_GID` defaults to 999 and compose never passes it.
- Only the `py3.12` sandbox image is built; `DEFAULT_PYTHON_IMAGES` lists 3.7 to 3.12 (R20.2).
- `spec.py`: `DEFAULT_SAMPLE_CMD` and `DEFAULT_INSTALL_CMD` name modules that do not exist.
- `docker-compose.yml`: the gate service lacks `read_only`, `cap_drop: [ALL]` and
  `no-new-privileges`.
- `gate/policy.py`: `Mounts` accepts writable `necro_data`; require `ReadOnly: true` for it.
- Install containers have no `/out` size watch; consider the same cap as notebooks.
- `--allow-existing` reuses `/env` from an earlier failed build; clear it on retry.
- `run.py activate_kernelspec` only warns when `/env/bin/python` is missing; fail with an
  environment error instead.
- `tool-requirements.lock` pins and hashes were not reviewed.

## scheduler-events

- `registry.py` imports `code_pulse.ports` under `TYPE_CHECKING` with a `type: ignore`; drop it
  once code-pulse is on main. `_HANDLED_STAGES` can read `statemachine.RUN_STAGES` after t04.
- `Registry.bind_follow_ups` is new; the executor (t18) must bind it in the verifier pool.
- `EnqueueRequest.requested_level` defaults to 1, so the journal intake must send level 2.
- A submission `code_pulse` asking for level 3 is capped at 2 rather than refused.
- `log_store_for(Pool.ALL)` returns `main`; decide whether the dev-only `all` pool sends
  `verifying` logs to `reports`.

## repair-loop

- `openai==3.63.0` types `http_client` as `httpx2.Client`; check the step 6 test that injects an
  `httpx.Client`.
- `ModelCallStore.clear_text`, `RunTotals.cost = None` and `settle` raising on over-settle must
  match in the Postgres stores (t08).

## reports

- The public labels are "Reproducible", "Reproducible with a tested fix", "Code or data
  unavailable", "Not automatically repairable" and "Not checked yet" (owner decision).

## verifier

- The in-memory store refuses rows the database would refuse (data-missing runs never get
  `replicated` or `partial`); the Postgres store must raise the same errors.

## Build and CI

- GitGuardian's PR check flags `POSTGRES_PASSWORD: necro` and `NECRO_E2E_ROLE_PASSWORD: necro`
  in `.github/workflows/e2e.yml` although `.gitguardian.yaml` ignores the value `necro`. Plans
  land as one squash commit on top of main, so their PRs do not carry that file.
- `.env.example` is closed to agents by the local permission rule `**/.env.*`; new settings go
  through `C:/Users/bilal/projects/KiroWeen/.env-additions.txt` and one command the owner runs.
