# Implementation Plan: code-pulse

Prerequisite: worker-foundation is merged (`services/worker` uv project, `necromancer_worker.core`, pytest markers `db` and `docker`, pinned dependencies listed in design.md Decision 10). The Crew Task Runner plan with the same steps in the same order is `tasks.yaml`. Every step edits files only; the runner runs `python scripts/verify.py` and commits. Steps marked (approval) carry `force_approval: true`.

Paths below are relative to the repo root; `W` = `services/worker/src/necromancer_worker/code_pulse`, `T` = `services/worker/tests`. Steps 21 and 23 are attended (a human approves them and the builder has a shell to resolve image digests and generate a hashed lock).

- [ ] 1. Shared types
  - Files: `W/__init__.py`, `W/types.py`, `T/test_code_pulse_types.py`
  - Test: enum values match the contract vocabulary (install paths, revision sources, cell statuses, reason codes); dataclasses are frozen
  - _Requirements: R9.6, R1.10, R14.3_

- [ ] 2. Ports and in-memory fakes
  - Files: `W/ports.py`, `W/testing.py`, `T/test_code_pulse_testing.py`
  - Test: each fake satisfies its Protocol (static `isinstance` with `runtime_checkable`), `FakeLinkChecker` records `force_fresh`, `FakeCodePulseStore.claim_environment_build` grants one claim per lock hash, `FakeRunLevelWriter` records `achieved_level` writes
  - _Requirements: R1.9, R2.5, R4.2, R10.3, R16.3_

- [ ] 3. Migration for code-pulse tables (approval)
  - Files: `supabase/migrations/20261204010000_code-pulse_tables.sql`, `T/test_code_pulse_migration.py` (`db`)
  - Test: the migration applies with `core.migrate`; tables and checks exist in schema `engine`; no foreign key to a table of another spec (no `runs`, `papers` or `artifacts`); `necro_code_pulse` can write; `necro_verifier` can only read `cells`, `code_runs`, `executions` and `cell_runs`; `necro_link_pulse` can only read `downloads`; no column holds claim values
  - _Requirements: R2.5, R9.6, R10.4, R10.7, R14.3, R16.4, R19.2, R21.2_

- [ ] 4. Postgres store for own tables
  - Files: `W/pg_store.py`, `T/test_code_pulse_pg_store.py` (`db`)
  - Test: round trips for cells, environments, executions, cell runs, code runs; a failed `put_cells` writes neither cells nor `notebooks`; two connections racing `claim_environment_build` give exactly one winner; `delete_run_rows` removes only the given run's rows
  - _Requirements: R2.5, R10.3, R10.4, R10.7, R14.3, R19.5_

- [ ] 5. Shared secret patterns, masking and truncation
  - Files: `W/secrets_mask.py`, `W/data/secret_patterns.json`, `T/test_code_pulse_secrets_mask.py`
  - Test: Hypothesis - generated text with embedded key-shaped strings is never returned unmasked; masking is idempotent; truncation records original size and marker; the `core.logging` hook masks log records
  - _Requirements: R13.2, R13.3_

- [ ] 6. Revision choice
  - Files: `W/revision.py`, `T/test_code_pulse_revision.py`
  - Test: Hypothesis - for generated commit histories (mixed UTC offsets, normalised to UTC) and dates, the chosen commit is the last one on or before the date, else the earliest with `no_commit_before_publication`; empty history gives `current`
  - _Requirements: R1.10, R1.11, R1.12_

- [ ] 7. GitHub notebook URL mapping
  - Files: `W/notebook_links.py`, `T/test_code_pulse_notebook_links.py`
  - Test: blob, raw, nbviewer and `colab.research.google.com/github/...` forms of the same synthetic notebook map to one repo + path; Drive Colab and Kaggle URLs return None
  - _Requirements: R1.13_

- [ ] 8. Snapshot fetch decision and fetch
  - Files: `W/snapshot.py`, `T/test_code_pulse_snapshot.py`
  - Test: every link-state combination gives the stated address or result (`lost` -> `data_missing`/`code_unavailable` + "missing: code link"; any `could_not_check` -> `network_external`); retry after outage calls `force_fresh`; notebook targets use the notebook artifact; revision recorded; infrastructure failure gives class `infrastructure`; fake host gets no write
  - _Requirements: R1.1-R1.9, R1.14_

- [ ] 9. Notebook selection and cells
  - Files: `W/notebooks.py`, `T/test_code_pulse_notebooks.py`
  - Test: artifacts win; fallback selects all notebooks in lexical order and honours a cap; checkpoints folders skipped; no notebook gives "missing: notebook"; non-Python kernels labelled; stable cell ids across two recordings; one `put_cells` call records the cells and the selected and skipped notebooks
  - _Requirements: R2.1-R2.5_

- [ ] 10. Static scan
  - Files: `W/static_scan.py`, `T/test_code_pulse_static_scan.py`
  - Test: imports, data URLs, file paths and pip lines found in synthetic notebooks and `.py` files; magics do not break parsing; a module that would write a marker on import leaves no marker
  - _Requirements: R3.1, R3.2, R3.6, R6.4_

- [ ] 11. Level-0 label
  - Files: `W/level0.py`, `T/test_code_pulse_level0.py`
  - Test: "Ready to run" only when nothing is missing; exact "missing: ..." text grouped as packages, data links, files; duration recorded; level 0 achieved only when ready
  - _Requirements: R3.3, R3.4, R3.5_

- [ ] 12. Data URLs found in code
  - Files: `W/code_urls.py`, `T/test_code_pulse_code_urls.py`
  - Test: new URLs become `code` artifacts once, existing ones are not duplicated, each is checked through `LinkChecker`, a second scan leaves the set unchanged
  - _Requirements: R4.1-R4.4_

- [ ] 13. requirements.txt parser
  - Files: `W/deps_requirements.py`, `T/test_code_pulse_deps_requirements.py`
  - Test: Hypothesis - generated files with specifiers, extras, markers, comments and `-r` includes parse to the generated set and survive print-and-reparse; unparseable, local-path and VCS lines become missing packages
  - _Requirements: R5.2, R5.5, R5.6_

- [ ] 14. Dependency file order, environment.yml and pyproject.toml
  - Files: `W/deps_files.py`, `T/test_code_pulse_deps_files.py`
  - Test: nearest-first discovery in the stated file order; conda names mapped, unmapped ones missing; PEP 621 and Poetry dependencies read; deterministic results
  - _Requirements: R5.1, R5.3, R5.4, R5.6_

- [ ] 15. Import-derived dependencies and data tables
  - Files: `W/deps_imports.py`, `W/data/import_to_package.json`, `W/data/stdlib_modules.json`, `T/test_code_pulse_deps_imports.py`
  - Test: Hypothesis - derived set = mapped top-level imports minus stdlib minus local modules, order and duplicates irrelevant; table has the five required entries; pip lines added; cutoff uses the earlier of publication and commit date
  - _Requirements: R6.1-R6.6_

- [ ] 16. Python version choice
  - Files: `W/pyversion.py`, `W/data/python_releases.json`, `T/test_code_pulse_pyversion.py`
  - Test: synthetic release table maps dates to versions; missing image falls forward with both versions; declared versions win when satisfiable, else `declared_python_unavailable`
  - _Requirements: R7.1-R7.3, R7.5, R7.6, R20.3_

- [ ] 17. Time machine: cutoff, commands and lock verification
  - Files: `W/timemachine.py`, `T/test_code_pulse_timemachine.py`
  - Test: Hypothesis - with `FakePackageIndex` histories, any lock accepted by `verify_cutoff` has every upload time at or before the cutoff and the cutoff never exceeds the publication date; a newer-only requirement fails with that requirement as reason; command lines carry `--exclude-newer`
  - _Requirements: R8.1-R8.4_

- [ ] 18. Container specs
  - Files: `W/sandbox/__init__.py`, `W/sandbox/spec.py`, `T/test_code_pulse_sandbox_spec.py`
  - Test: Hypothesis - every generated notebook spec has network none, non-root user, read-only root, CapDrop ALL, no-new-privileges, all limits, only allowed volume mounts; env comes only from the exact name list (no prefix match, no `os.environ` read) and every worker-foundation secret name or secret-shaped value is refused; install specs use `necro_index` and the proxy
  - _Requirements: R9.7, R12.1, R12.2, R12.5, R13.1_

- [ ] 19. Container engine Protocol and gate client
  - Files: `W/sandbox/engine.py`, `T/test_code_pulse_sandbox_engine.py`
  - Test: `GateEngine` sends exactly the five operations to a fake HTTP transport; a refused request raises the infrastructure error; the fake engine records operations
  - _Requirements: R12.4, R12.6_

- [ ] 20. Gate policy and sandbox test setup
  - Files: `services/sandbox/conftest.py`, `services/sandbox/gate/__init__.py`, `services/sandbox/gate/policy.py`, `services/sandbox/tests/test_gate_policy.py`
  - Test: Hypothesis - every request outside the five allowed endpoints is refused; create bodies are checked against key allow-lists (unknown top-level and `HostConfig` keys, `Privileged`, `CapAdd`, `Devices`, `Binds`, `Runtime`, `CgroupParent` refused), one property test per allowed key with a disallowed value (`SecurityOpt` other than `no-new-privileges`, `Sysctls` other than `net.ipv4.ip_unprivileged_port_start`, `Ulimits` beyond policy, ...); valid creates get the managed label; start/wait/logs/remove need the label
  - _Requirements: R12.4_

- [ ] 21. Gate server and image pinned by digest (attended, approval)
  - Files: `services/sandbox/gate/necro_gate.py`, `services/sandbox/gate.Dockerfile`, `services/sandbox/tests/test_gate_server.py`, `services/sandbox/tests/test_dockerfile.py`
  - Test: with a fake upstream, allowed requests are forwarded byte for byte and refused ones return 403 without reaching upstream; every `FROM` in `gate.Dockerfile` carries an `@sha256:` digest
  - _Requirements: R12.4_

- [ ] 22. Egress proxy for installs
  - Files: `services/sandbox/egress/__init__.py`, `services/sandbox/egress/necro_egress.py`, `services/sandbox/tests/test_egress.py`
  - Test: CONNECT to configured index hosts on 443 is allowed, every other host, port or method is refused
  - _Requirements: R9.7_

- [ ] 23. Sandbox image pinned by digest and hashed tool lock (attended, approval)
  - Files: `services/sandbox/Dockerfile`, `services/sandbox/tool-requirements.in`, `services/sandbox/tool-requirements.lock`, `services/sandbox/tests/test_dockerfile.py`
  - Test: Dockerfile has `ARG PAPER_PYTHON`, every `FROM` and `COPY --from` (base image, `uv`) pinned by `@sha256:` digest, a non-root user 10001, no secrets, installs with `--require-hashes`; every `.in` line is an exact `==` pin; every package in the full transitive `.lock` carries `--hash`; the image builds for both platforms (checked by the attended builder)
  - _Requirements: R20.1, R20.2, R14.1_

- [ ] 24. In-container runner
  - Files: `services/sandbox/necro_sandbox/__init__.py`, `services/sandbox/necro_sandbox/run.py`, `services/sandbox/tests/test_run_records.py`
  - Test: record building from a synthetic executed notebook gives one record per cell, `timeout`, `error`, `not_run`; stored outputs are cleared before execution; only allow-listed files are written to the out directory
  - _Requirements: R14.1-R14.5, R13.4_

- [ ] 25. In-sandbox data server
  - Files: `services/sandbox/necro_sandbox/dataserver.py`, `services/sandbox/tests/test_dataserver.py`
  - Test: manifest URLs are served from the data directory, unknown URLs are refused, the server binds to loopback only
  - _Requirements: R11.3, R11.10_

- [ ] 26. Per-run data certificates
  - Files: `W/datacert.py`, `T/test_code_pulse_datacert.py`
  - Test: the CA signs a leaf with exactly the given host names, validity is one day from the injected clock, the private key is written only under the run directory
  - _Requirements: R11.10_

- [ ] 27. Level-3 checkpoints in the sandbox
  - Files: `services/sandbox/necro_sandbox/checkpoint.py`, `services/sandbox/tests/test_checkpoint.py`
  - Test: checkpoint plan resumes at cell k+1 when a snapshot exists, at cell 1 otherwise with `resumed_from_checkpoint = false`, and records `snapshot_unavailable` when serialization fails (fake serializer)
  - _Requirements: R17.2, R17.3, R17.4, R17.6_

- [ ] 28. Level-1 sample
  - Files: `W/sample.py`, `services/sandbox/necro_sandbox/sample_parquet.py`, `T/test_code_pulse_sample.py`
  - Test: Hypothesis - CSV, TSV and JSON Lines samples are header plus a prefix of source records, never a record absent from the source; unknown formats return `sample_applied = false`
  - _Requirements: R15.2, R15.3, R15.8_

- [ ] 29. Sandbox runner
  - Files: `W/sandbox/runner.py`, `T/test_code_pulse_sandbox_runner.py`
  - Test: with `FakeContainerEngine`, a time-limit overrun removes the container and records `time_limit`; oversize outputs and files are truncated or dropped and recorded; text is masked; engine outages give `infrastructure`; image probe uses only create and remove; no pull
  - _Requirements: R12.3, R13.3-R13.5, R14.3, R14.6, R14.7, R20.3, R20.4_

- [ ] 30. Environment builder and cache
  - Files: `W/environment.py`, `T/test_code_pulse_environment.py`
  - Test: with `FakeSandboxRunner`, the chain records `pinned_to_publication_date`, `unpinned` or an environment error; a cached lock hash causes zero installs; a lost build claim returns `deferred`; repaired dependency lists record `repaired`; logs stored; environment info complete; run gets environment id and lock hash; confidential builds are never offered
  - _Requirements: R7.4, R9.1-R9.6, R10.1-R10.7, R19.4, R19.7_

- [ ] 31. Data pre-download
  - Files: `W/datafetch.py`, `T/test_code_pulse_datafetch.py`
  - Test: downloads only in the worker step, size and hash recorded; `lost` gives `data_missing`/`data_unavailable`; `could_not_check` gives `network_external`; retry uses `force_fresh`; repairer request downloads the `link_checks` address; download budget stops at the limit
  - _Requirements: R11.1, R11.2, R11.4-R11.9, R16.6_

- [ ] 32. Cell dependency closure
  - Files: `W/celldeps.py`, `T/test_code_pulse_celldeps.py`
  - Test: Hypothesis - for generated def-use graphs, the selected set contains the critical cells, is closed under dependencies, contains no later cell and keeps notebook order
  - _Requirements: R16.1, R16.2_

- [ ] 33. Level orchestration
  - Files: `W/levels.py`, `T/test_code_pulse_levels.py`
  - Test: with fakes, levels run in order and stop at the first failure; `achieved_level` never exceeds requested or completed and is written only by `record_achieved` (own table, then `RunLevelWriter`); resume starts at the first incomplete level; level 2 defers while mapping is pending, skips on `no_mapped_claims` or timeout, runs full data only, records `budget_exceeded:<budget>` in `stopped_by` (`budget_exceeded:download` for the download budget); only identifiers reach the runner; verified package list stored
  - _Requirements: R10.5, R15.1, R15.4-R15.7, R16.1, R16.3-R16.7, R17.1, R17.5_

- [ ] 34. Current-version check
  - Files: `W/current_version.py`, `T/test_code_pulse_current_version.py`
  - Test: a differing head runs once more at level 1 and is stored with role `current_version`; it never changes outcome, reason or `achieved_level` and never starts repair; same commit or `current` source runs once; outage records "current version could not be checked"
  - _Requirements: R21.1-R21.5_

- [ ] 35. Repair trial service
  - Files: `W/repair_service.py`, `T/test_code_pulse_repair_service.py`
  - Test: a fix is applied to a copy (original snapshot byte-identical), rebuilds the environment when dependencies change, returns execution id and records; `run_cell(run_id, fix, cell_id, deps)` runs with the fix applied and returns that cell's record; `trial_deps_from_env` ignores every database URL other than `NECRO_DB_URL_CODE_PULSE` and every blob store other than `main`, and uses the link checker it is given; a level-2 trial request is refused; a trial completing the level updates `achieved_level` through `levels`
  - _Requirements: R10.6, R11.8, R18.1-R18.5_

- [ ] 36. Stage functions and CLI
  - Files: `W/stage.py`, `W/__main__.py`, `T/test_code_pulse_stage.py`
  - Test: with all fakes, `run_building_environment` and `run_running` return the stated `StageResult` for success, `data_missing`, `deferred` and outcome `failed` with error class `network_external`, `environment`, `code` or `infrastructure` (never outcome `None`); input comes from `StageContext.target_id` / `payload`; `__main__` hands both functions to `core.stage.run_cli`
  - _Requirements: R1.14, R14.6, R14.7, R15.1_

- [ ] 37. Confidential cleanup (approval)
  - Files: `W/cleanup.py`, `T/test_code_pulse_cleanup.py`
  - Test: nothing is deleted before the job runs; after it, `runs/<run_id>/snapshot.tar`, the `runs/<run_id>/exec/` and `data/<run_id>/` prefixes, the confidential environment and own rows are gone; repair bundles under `runs/<run_id>/` and logs under `logs/<run_id>/` are left to their owners; a shared public environment survives, failures keep "deletion pending" and are retried
  - _Requirements: R19.1-R19.7_

- [ ] 38. Compose wiring for gate, egress, networks and volumes
  - Files: `docker-compose.yml`, `docker-compose.test.yml`, `T/test_code_pulse_compose.py`
  - Test: parsed compose has `gate` as the only service mounting the Docker socket, `necro_index` is internal, `worker` has no socket and no `necro_index`, the sandbox build has the platform list, every network and volume (`necro_control`, `necro_index`, `necro_runs`, `necro_envs`, `necro_data`) has an explicit `name:` equal to its key, and the test override publishes the gate on 127.0.0.1 only
  - _Requirements: R9.7, R12.4, R20.1_

- [ ] 39. Boundary checks, Docker integration tests and the CI docker job (ATTENDED: edits `.github/workflows/ci.yml`, outside necro-builder's write scope)
  - Files: `T/test_code_pulse_boundaries.py`, `T/test_code_pulse_docker_isolation.py` (`docker`), `services/worker/tests/README.md`, `.github/workflows/ci.yml` (new `docker-tests` job only)
  - Test: static - only `code_pulse.sandbox` talks to the container engine, `code_pulse` imports only `core` among subpackages, no claim value fields; docker (separate CI job: compose up gate and egress with the test override, `pytest -m docker` with `NECRO_DOCKER_TESTS=1`, compose down; skips elsewhere) - socket open and write to `/` fail, no engine secret in the container env, install reaches only index hosts, data server serves pre-downloaded URLs, papermill records and timeouts, level-3 resume
  - _Requirements: R1.6, R9.7, R11.10, R12.1, R12.6, R13.1, R14.2, R16.4, R17.3_
