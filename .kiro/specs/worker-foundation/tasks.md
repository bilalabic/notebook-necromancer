# Implementation Plan: worker-foundation

Read `requirements.md` and `design.md` in this folder first. Every step edits files only, ships its own tests (docstring `Covers worker-foundation R<n>.`), writes code formatted for ruff (line length 100) and mypy strict, and leaves `python scripts/verify.py` green. No step adds or changes a dependency except step 1.

Attended steps (`force_approval: true` in `tasks.yaml`): 1 (needs a shell: `uv add`, `uv lock`), 13 (new migration), 14 (CI image digest lookup), 15 (base image digest lookup). Run them from the dashboard with a human present.

- [ ] 1. Create the worker project, lock file and package skeleton (ATTENDED, needs shell)
  - Files: `services/worker/pyproject.toml`, `services/worker/uv.lock`, `services/worker/src/necromancer_worker/__init__.py`, `py.typed`, empty `__init__.py` for `core`, `resolver`, `link_pulse`, `code_pulse`, `code_pulse/sandbox`, `repair`, `model`, `verifier`, `reports`, `scheduler`; `services/worker/tests/conftest.py` (markers `db`, `docker`, skip rules); `services/worker/tests/test_core_boundaries.py`; `services/worker/tests/test_core_project.py`; append to `.env.example` (the attended step may read it; it holds placeholders only) every variable in design.md "core.settings" (both tables: worker-foundation, resolver and code-pulse) with an empty value, keeping the existing `KAGGLE_API_TOKEN` line and adding no `KAGGLE_USERNAME`/`KAGGLE_KEY`; delete `services/worker/.gitkeep`
  - Shell: `uv init`-free manual pyproject, then `uv add --directory services/worker` each runtime package (including `cryptography`) and `uv add --directory services/worker --group dev` each dev package from design.md "Dependencies" with an exact `==` pin; `uv lock --directory services/worker`; `python scripts/verify.py`
  - pyproject: `[tool.ruff] extend = "../../pyproject.toml"`, `[tool.mypy] strict = true`, `python_version = "3.12"`, `mypy_path = "src"`, overrides for `nbformat` and `kaggle`; `[tool.pytest.ini_options] testpaths = ["tests"]`, markers `db` and `docker`
  - Tests: boundary scan (R1.4, R1.5, R12.4) with a synthetic violating tree in `tmp_path`; every dependency pinned with `==` (R1.2); `db`/`docker` skip rules (R8.6)
  - _Requirements: R1.1, R1.2, R1.3, R1.4, R1.5, R1.6, R8.6, R12.4_

- [ ] 2. Add `core.clock` and `core.ids`
  - Files: `src/necromancer_worker/core/clock.py`, `core/ids.py`, `tests/test_core_clock.py`, `tests/test_core_ids.py`
  - Tests: fake clock monotonic under generated advances; naive datetimes rejected; `stable_key` deterministic and injective (Hypothesis)
  - _Requirements: R11.1, R11.2, R11.3, R11.4_

- [ ] 3. Add `core.logging` with the masking filter and registries
  - Files: `core/logging.py`, `tests/test_core_logging.py`
  - Tests: generated secrets in messages, args and exception text never reach the captured stream (Hypothesis); a registered pattern masks a synthetic token; short values are not registered
  - _Requirements: R12.1, R12.2, R12.3_

- [ ] 4. Add `core.settings` (`Secret`, `env_*` helpers, `BlobStoreSettings`, `WorkerSettings`)
  - Files: `core/settings.py`, `tests/test_core_settings.py`
  - Tests: `repr`/`str`/format and `SettingsError` text never contain a generated secret (Hypothesis); missing/malformed variables raise with the name only; defaults from design.md apply; loaded secrets are registered with `core.logging`; `NECRO_BLOB_STORES` loads only the listed named stores; aliased roots, buckets or access keys raise `SettingsError`
  - _Requirements: R2.1, R2.2, R2.3, R2.4, R2.5, R9.7, R9.8_

- [ ] 5. Add `core.cache` (SQLite, TTL, WAL)
  - Files: `core/cache.py`, `tests/test_core_cache.py`
  - Tests: freshness and expiry on a fake clock (Hypothesis); `purge_expired` count; two processes (`multiprocessing`) writing one temporary file both succeed
  - _Requirements: R5.1, R5.2, R5.3, R5.4_

- [ ] 6. Add `core.http` policy: timeout, per-host spacing, backoff with jitter, `Unavailable`
  - Files: `core/http.py`, `tests/test_core_http.py`
  - Tests: generated transport sequences on `httpx.MockTransport` with a fake clock, recorded sleeps and a seeded `random.Random` give the stated attempts, sleeps within jitter bounds, `Retry-After` handling, per-host spacing, 4xx returned at once, `Unavailable` after the last attempt, `User-Agent` sent (Hypothesis)
  - _Requirements: R3.1, R3.2, R3.3, R3.4, R3.5, R3.6_

- [ ] 7. Add the optional response cache to `core.http`
  - Files: `core/http.py`, `tests/test_core_http_cache.py`
  - Tests: second GET within TTL makes no transport call; expiry refetches; 429, 5xx and `Unavailable` not cached; `Authorization` requests skipped unless `cache_private`
  - _Requirements: R4.1, R4.2, R4.3, R4.4_

- [ ] 8. Add `core.blobstore`: Protocol, key validation, memory and filesystem stores
  - Files: `core/blobstore.py`, `tests/test_core_blobstore.py`
  - Tests: memory and filesystem stores behave identically for generated keys and data (round trip, size, SHA-256, prefix delete, list) and reject invalid keys (Hypothesis); missing key raises `BlobNotFound`; atomic write leaves no partial file
  - _Requirements: R9.1, R9.2, R9.3, R9.4, R9.5, R9.6_

- [ ] 9. Add the S3-compatible blob store and the named-store factory
  - Files: `core/blobstore.py`, `tests/test_core_blobstore_s3.py`
  - Tests: `botocore.stub.Stubber` expects `put_object`, `get_object`, `head_object`, `delete_object`, paged `list_objects_v2` and `delete_objects`; a missing object maps to `BlobNotFound`; `make_blobstore` picks fs or s3 per store and fails with `SettingsError` when s3 settings are missing; `make_blobstores` builds only the configured stores, each with its own client; a repairer configuration (`NECRO_BLOB_STORES=main`) gets `UnknownBlobStore` for `paper_texts`, and a blob written to `paper_texts` by a resolver configuration is unreadable through any key of `main`
  - _Requirements: R9.1, R9.3, R9.4, R9.5, R9.7, R9.8, R9.9_

- [ ] 10. Add `core.stage`: `StageContext`, `StageResult`, error classes, `run_cli`
  - Files: `core/stage.py`, `tests/test_core_stage.py`
  - Tests: result validation (failed needs an error class, others must not have one, details JSON-serializable); retry and repair sets; a synthetic stage run through `run_cli` with a temporary env writes one JSON line that parses to its result and returns exit codes 0/1; `--target-id` and `--payload-json` reach the context; a non-object payload or no identifier exits 2 without calling the stage
  - _Requirements: R10.1, R10.2, R10.3, R10.4, R10.5, R10.6, R10.7_

- [ ] 11. Add `core.migrate` and the `migrated_db` / `db_conn` fixtures
  - Files: `core/migrate.py`, `tests/conftest.py`, `tests/test_core_migrate.py`
  - Tests: name validation and ordering on a temporary folder; `db`-marked: Supabase roles created when absent, a failing synthetic migration names its file and stops, `fresh_database` drops the database after a failing body
  - _Requirements: R8.1, R8.2, R8.3, R8.4, R8.5_

- [ ] 12. Add `core.db`: roles, DSN per role, role check, session settings, `transaction`
  - Files: `core/db.py`, `tests/test_core_db.py`
  - Tests: mismatched DSN users raise `DbConfigError` without echoing the DSN; missing variables name the role; `db`-marked (inside a `fresh_database` from step 11): `application_name`, `TimeZone`, `statement_timeout` as set, rollback on exception
  - _Requirements: R6.1, R6.2, R6.3, R6.4_

- [ ] 13. Add the roles and schemas migration (ATTENDED, new migration)
  - Files: `supabase/migrations/20261203000000_worker-foundation_roles_schemas.sql`, `tests/test_core_migration_roles.py`
  - Tests: unit - the file sorts first, contains no `PASSWORD`; `supabase/config.toml`, when present, does not expose `engine` or `verifier_private`; `db`-marked - the seven roles exist, USAGE grants as in R7.3, `anon`/`authenticated`/`service_role`/`necro_repairer` denied on `verifier_private`, second application succeeds
  - _Requirements: R7.1, R7.2, R7.3, R7.4, R7.5, R7.6_

- [ ] 14. Switch the `verify` job's Postgres service to `supabase/postgres` (ATTENDED, image digest lookup)
  - Files: `.github/workflows/ci.yml`, `services/worker/tests/test_core_ci.py`
  - Change: in the single `verify` job only, replace the service image `postgres:17.6` with `supabase/postgres` pinned by digest, with that image's own superuser/password environment and health check, and update `NECRO_TEST_DATABASE_URL` to match; keep the job free of `NECRO_DOCKER_TESTS`, and keep the `python scripts/verify.py` step (which already runs mypy and pytest per project), `needs: repo-rules` and all action pins; add no per-project job
  - Tests: YAML parse finds the `verify` job, its `supabase/postgres@sha256:` service, `NECRO_TEST_DATABASE_URL`, no `NECRO_DOCKER_TESTS` there and the `python scripts/verify.py` step, and no other job running `scripts/verify.py` or pytest without `-m docker`
  - _Requirements: R13.3, R13.4_

- [ ] 15. Add the worker Dockerfile (ATTENDED, base image digest lookup)
  - Files: `services/worker/Dockerfile`, `services/worker/.dockerignore`, `services/worker/tests/test_core_image.py`
  - Content: `python:3.12-slim` pinned by digest, `git` and CA certificates, `uv` copied from its official image pinned by digest, `uv sync --locked --no-dev`, non-root user, `ENTRYPOINT ["python", "-m", "necromancer_worker"]` placeholder module added with a one-line `__main__.py` that logs "no stage selected" and exits 2
  - Tests: `docker`-marked - `docker build` succeeds and `docker image inspect` shows a non-root user; unit - the Dockerfile copies no `.env` and sets no secret variable
  - _Requirements: R13.1, R13.2_
