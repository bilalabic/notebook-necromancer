# Requirements Document: worker-foundation

## Introduction

worker-foundation sets up `services/worker` as one uv project (`necromancer-worker`, Python 3.12, src layout, package `necromancer_worker`) and its `core` subpackage, which every engine spec builds on: settings with masked secrets, the HTTP policy for every external call, an on-disk cache, database connections per role, the test migration runner, the blob store, the stage contract with its error classes, an injectable clock, identifiers and logging with a masking hook. It also owns the first migration (database roles and the `engine` and `verifier_private` schemas), the worker container image, and the CI wiring the worker's tests need. It adds no product scope: its sources are `.kiro/steering/tech.md`, `.kiro/steering/structure.md` and the cross-spec design contract (DC2, DC4-DC8).

Not covered here: any pipeline stage, table or queue logic (the nine product specs); grants on tables (each owner spec grants on its own tables); the shared secret-pattern list (code-pulse fills the logging hook); the model adapter (repair-loop, subpackage `model`); the sandbox image and runner (code-pulse); `supabase/config.toml` and Supabase Auth (web-panel). Module location: `services/worker/src/necromancer_worker/core`, tests in `services/worker/tests/test_core_<module>.py`; migration under `supabase/migrations/`.

Tables owned: none. Database objects owned: the roles `necro_resolver`, `necro_link_pulse`, `necro_code_pulse`, `necro_repairer`, `necro_verifier`, `necro_reporter`, `necro_scheduler` and the schemas `engine` and `verifier_private`. Tests cite these requirements as `Covers worker-foundation R<n>`; a single criterion is cited as `R<n>.<m>`.

## Glossary

- **Worker project:** the uv project in `services/worker` with its own `pyproject.toml` and `uv.lock`.
- **Subpackage:** one of `core`, `resolver`, `link_pulse`, `code_pulse` (with `code_pulse.sandbox`), `repair`, `model`, `verifier`, `reports`, `scheduler` under `necromancer_worker`.
- **Network error:** a connection failure, a timeout, HTTP 429 or an HTTP 5xx response.
- **Unavailable:** the value `core.http` returns instead of raising when an external service stays unreachable after its retries.
- **Test database:** the Postgres server named by `NECRO_TEST_DATABASE_URL`.

## Requirements

### R1: Project layout, boundaries and commands

**User Story:** As a maintainer, I want one worker project with fixed subpackages and import boundaries, so that every spec builds in the same place and the module rules of structure.md hold.

#### Acceptance Criteria

1. THE worker project SHALL be a uv project named `necromancer-worker` for Python 3.12 with a src layout, the package `necromancer_worker`, a `py.typed` marker, a committed `uv.lock` and an empty package for each subpackage.
2. THE worker project SHALL declare every runtime dependency with an exact `==` pin and SHALL declare its test and type-check tools (pytest, Hypothesis, mypy and the type stubs it needs) in a dev dependency group with exact pins.
3. WHEN `python scripts/verify.py` runs on a tree where the worker project holds only the foundation THEN its ruff check, ruff format, mypy (strict) and pytest checks for `services/worker` SHALL pass.
4. IF a module under `core` imports another `necromancer_worker` subpackage THEN the boundary test SHALL fail.
5. IF a module under `repair` imports from `verifier`, or a module outside `model` imports `openai`, or a module outside `code_pulse.sandbox` imports a container-engine client THEN the boundary test SHALL fail.
6. THE worker project SHALL use the root ruff settings (line length 100) and its own mypy settings with `strict = true`.

**Test:** unit - an AST import scan over `src/necromancer_worker` enforces R1.4 and R1.5 and fails on a synthetic violating module in a temporary tree; a pyproject check asserts every dependency is pinned with `==`.

### R2: Settings and masked secrets

**User Story:** As an operator, I want configuration read from the environment with secrets that never print, so that a log line or traceback cannot leak a key.

#### Acceptance Criteria

1. THE `core.settings` module SHALL load settings from an environment mapping passed in (default: the process environment) and SHALL NOT read `.env` files itself.
2. WHEN a value is loaded as a secret THEN `repr()`, `str()` and `format()` of the `Secret` SHALL return a masked text that contains no character of the value, and only `Secret.reveal()` SHALL return the value.
3. IF a required variable is missing or cannot be parsed as its type THEN loading SHALL raise `SettingsError` naming the variable and SHALL NOT include its value.
4. WHEN an optional variable is missing THEN loading SHALL use the default stated for it in `design.md`.
5. WHEN settings are loaded THEN every `Secret` value SHALL be registered with the logging mask (R12).

**Test:** property-based (Hypothesis) - for generated secret values, `repr`, `str`, f-strings and the text of a raised `SettingsError` never contain the value; unit - missing and malformed variables raise with the name only; defaults apply.

### R3: HTTP policy for external calls

**User Story:** As an operator, I want every external call to follow one timeout, rate-limit and retry policy, so that an outage is reported as unavailable and never as "not found".

#### Acceptance Criteria

1. WHEN a request is made through `core.http` without a timeout THEN the client SHALL apply a timeout of `NECRO_HTTP_TIMEOUT_S` (default 10 s).
2. WHEN two requests to the same host are made THEN the client SHALL space them by at least the host's minimum interval (default 0.2 s per host, proposal; overridable per host by the caller).
3. IF a request fails with a network error THEN the client SHALL retry it up to `max_attempts` (default 4, proposal) with exponential backoff and full jitter (base 0.5 s, cap 30 s), honouring a `Retry-After` header up to the cap.
4. IF a response is an HTTP 4xx other than 429 THEN the client SHALL return it after one attempt without retrying.
5. IF the last attempt still ends in a network error THEN the client SHALL return an `Unavailable` value holding the URL, the failure kind (`timeout`, `connect_error`, `rate_limited`, `server_error`), the number of attempts and the last status, and SHALL NOT raise.
6. THE client SHALL send a `User-Agent` header naming Notebook Necromancer and a contact URL.

**Test:** property-based (Hypothesis) - for generated sequences of transport results (success, 4xx, 429, 5xx, timeout, connect error) against `httpx.MockTransport` with a fake clock and sleep, the number of attempts, the sleeps (within the jitter bounds), the final return type and the per-host spacing match the policy.

### R4: Optional response cache

**User Story:** As an operator, I want repeated metadata lookups served from a cache, so that periodic checks stay within the external services' rate limits.

#### Acceptance Criteria

1. WHEN a GET request is made with a cache TTL and a fresh cached response exists for its method, URL, query parameters and the headers that vary the response THEN the client SHALL return the cached response without a network request.
2. WHEN a GET request with a cache TTL receives a 2xx response THEN the client SHALL store it in `core.cache` for that TTL.
3. THE client SHALL NOT cache an `Unavailable` value, a 429 or a 5xx response.
4. THE client SHALL cache no request that carries an `Authorization` header unless the caller passes `cache_private = True`.

**Test:** unit - with a counting `MockTransport` and a fake clock, a second request within the TTL makes no transport call, a request after expiry does, and errors and authorized requests are not cached.

### R5: On-disk cache

**User Story:** As a maintainer, I want one simple disk cache with expiry, so that every spec caches the same way and survives worker restarts.

#### Acceptance Criteria

1. THE `core.cache` module SHALL store values as bytes in one SQLite file under `NECRO_CACHE_DIR` (default `.cache/necromancer`), keyed by namespace and key.
2. WHEN a value is read after its TTL has passed on the injected clock THEN the cache SHALL return no value.
3. WHEN two processes write to the same cache file THEN both writes SHALL succeed (WAL mode with a busy timeout of 5 s).
4. WHEN `purge_expired()` runs THEN the cache SHALL delete every expired entry and return their count.

**Test:** property-based (Hypothesis) - for generated set/get sequences on a fake clock, `get` returns the last value set while fresh and nothing after expiry; integration - two processes writing to one temporary file both succeed.

### R6: Database connections per role

**User Story:** As a maintainer, I want each stage to connect only as its own database role, so that table grants, such as the repairer's lack of access to `claims`, actually apply.

#### Acceptance Criteria

1. THE `core.db` module SHALL define the roles `necro_resolver`, `necro_link_pulse`, `necro_code_pulse`, `necro_repairer`, `necro_verifier`, `necro_reporter` and `necro_scheduler` and read each role's connection string from its own variable (`NECRO_DB_URL_RESOLVER`, ..., `NECRO_DB_URL_SCHEDULER`) as a `Secret`.
2. IF the user in a role's connection string differs from the role name THEN `connect()` SHALL raise `DbConfigError` naming the role and SHALL NOT include the connection string.
3. WHEN a connection is opened THEN it SHALL set `application_name` to `necromancer-<role>`, the session time zone to UTC and `statement_timeout` to `NECRO_DB_STATEMENT_TIMEOUT_MS` (default 30000).
4. WHEN code leaves a `transaction()` block normally THEN the transaction SHALL commit; WHEN it leaves by an exception THEN it SHALL roll back and re-raise.

**Test:** unit - connection strings with a mismatched user are refused without echoing them; db-marked integration - against the test database, a connection reports the expected `application_name`, time zone and timeout, and an exception inside `transaction()` leaves no row behind.

### R7: Roles and schemas migration

**User Story:** As a maintainer, I want the engine's roles and private schemas created by one migration, so that every owner spec can grant on its own tables and nothing private is exposed through the Supabase API.

#### Acceptance Criteria

1. THE first migration SHALL be `supabase/migrations/20261203000000_worker-foundation_roles_schemas.sql` and SHALL sort before every other migration file.
2. WHEN the migration runs THEN it SHALL create each of the seven roles of R6.1 as a login role without a password if the role does not exist, and SHALL leave an existing role unchanged.
3. WHEN the migration runs THEN it SHALL create the schemas `engine` and `verifier_private`, grant USAGE on `engine` to the seven roles, grant USAGE on `verifier_private` to `necro_verifier` and `necro_reporter` only, and revoke all privileges on both schemas from `PUBLIC`, `anon`, `authenticated` and `service_role`.
4. WHEN the migration is applied twice to the same database THEN the second run SHALL succeed and change nothing.
5. THE migration file SHALL contain no password, key or connection string.
6. IF `supabase/config.toml` exists and lists `engine` or `verifier_private` among the API's exposed schemas THEN the foundation test SHALL fail.

**Test:** db-marked migration/grants test - after applying the migration, each role exists, `necro_repairer`, `anon`, `authenticated` and `service_role` get a permission error on `USAGE` of `verifier_private`, a second application succeeds; unit - a scan of the file finds no `PASSWORD` clause, and the config check runs when the file exists.

### R8: Test migration runner

**User Story:** As a maintainer, I want every spec's database tests to run against the real migrations, so that grants and RLS are tested as they will be deployed.

#### Acceptance Criteria

1. THE `core.migrate` module SHALL apply every `supabase/migrations/*.sql` file in file-name order, each in its own transaction, and return the applied names.
2. IF a migration file name does not match `<YYYYMMDDHHMMSS>_<spec>_<topic>.sql` THEN the runner SHALL raise `MigrationError` naming the file before applying anything.
3. IF a migration fails THEN the runner SHALL raise `MigrationError` naming the file and the database error and SHALL apply no later file.
4. WHEN the test database lacks the Supabase roles `anon`, `authenticated` and `service_role` THEN the runner SHALL create them as non-login roles before the first migration.
5. WHEN a test asks for a fresh database THEN the runner SHALL create a uniquely named database on the test server, yield its URL and drop it afterwards, also when the test fails.
6. WHEN `NECRO_TEST_DATABASE_URL` is not set THEN every test marked `db` SHALL be skipped, and WHEN `NECRO_DOCKER_TESTS` is not `1` THEN every test marked `docker` SHALL be skipped.

**Test:** unit - ordering and name validation on a temporary migrations folder; db-marked integration - a failing synthetic migration stops the run and names its file, a fresh database is dropped after a failing test; a pytest run without the variables reports `db` and `docker` tests as skipped.

### R9: Blob store

**User Story:** As a maintainer, I want one storage interface for logs, figures, lock files and PDFs, so that stages run against the filesystem in development and S3-compatible storage in deployment.

#### Acceptance Criteria

1. THE `core.blobstore` module SHALL define a `BlobStore` Protocol with `put`, `get`, `exists`, `delete`, `delete_prefix` and `list_prefix`, a filesystem implementation, an S3-compatible implementation and an in-memory implementation for tests.
2. IF a key is empty, longer than 512 characters, starts with `/`, contains `..`, a backslash or a character outside `[a-z0-9._/-]` THEN every operation SHALL raise `InvalidBlobKey` before touching storage.
3. WHEN `put` succeeds THEN it SHALL return a `BlobRef` with the key, the size and the SHA-256 of the data, and a following `get` SHALL return the same bytes.
4. IF `get` names a missing key THEN it SHALL raise `BlobNotFound`; `delete` of a missing key SHALL succeed.
5. WHEN `delete_prefix` runs THEN it SHALL delete every object under the prefix and return their count.
6. WHEN the filesystem implementation writes an object THEN a concurrent reader SHALL see either no object or the complete object (write to a temporary file, then rename).
7. THE settings SHALL configure blob stores by name, each with its own backend, root or bucket and credentials, and a process SHALL build only the stores listed in `NECRO_BLOB_STORES` (default `main`).
8. THE store named `paper_texts` (paper texts and manuscripts, which carry target numbers) SHALL have a root or bucket and credentials distinct from every other configured store; IF two configured stores share an fs root, an S3 endpoint and bucket, or an S3 access key id THEN loading the settings SHALL raise `SettingsError`.
9. IF a process whose `NECRO_BLOB_STORES` does not list `paper_texts` (the repairer's configuration) asks for that store THEN `blobstore_named` SHALL raise `UnknownBlobStore`, and no key of another store SHALL resolve to a path or object of `paper_texts`.

**Test:** property-based (Hypothesis) - for generated keys and data, the filesystem and in-memory stores satisfy put/get round-trips, size and hash, prefix deletion and key rejection identically; unit - the S3 implementation issues the expected requests against `botocore` Stubber responses; a repairer configuration (`NECRO_BLOB_STORES=main`) cannot address `paper_texts` (raises `UnknownBlobStore`) and a blob written to `paper_texts` by a resolver configuration is not readable through any key of `main`; aliased roots, buckets or access keys raise `SettingsError`.

### R10: Stage contract and error classes

**User Story:** As a maintainer, I want every stage to share one function shape and one error classification, so that the scheduler can route results without knowing stage internals.

#### Acceptance Criteria

1. THE `core.stage` module SHALL define `StageContext` (run, paper and job identifiers, stage name, `confidential`, `requested_level`, settings, clock, logger, the blob stores configured for the process) and `StageResult(outcome, error_class, reason_code, details)`.
2. THE `core.stage` module SHALL define the error classes `network_external`, `environment`, `code` and `infrastructure`, with `network_external` and `infrastructure` marked retryable and `environment` and `code` marked for repair and never retried.
3. IF a `StageResult` with outcome `failed` has no error class, or a result with another outcome has one THEN construction SHALL raise `ValueError`.
4. IF `details` holds a value that is not JSON-serializable THEN construction SHALL raise `ValueError`.
5. WHEN a stage's CLI entry runs as `python -m necromancer_worker.<subpackage> --paper-id <id>` THEN it SHALL build a `StageContext` from the environment, call the same `run_<stage>` function and write the `StageResult` as one JSON line to standard output.
6. THE `StageContext` SHALL also carry `target_id` (string or none) and `payload` (the job input as a JSON object), and the CLI SHALL accept `--target-id` and `--payload-json`, so that target-level jobs (`resolve_target`, `institution_search`, journal intake) run without a paper identifier.
7. IF `--payload-json` is not a JSON object, or neither `--paper-id` nor `--target-id` is given THEN the CLI SHALL exit with code 2 and call no stage function.

**Test:** unit - valid and invalid results, the retry and repair sets of each error class, and a synthetic stage run through the CLI helper whose output parses to the returned result; a target-level run with `--target-id` and `--payload-json` passes both to the stage; a non-object payload and a missing identifier exit with 2 without calling the stage.

### R11: Clock and identifiers

**User Story:** As a maintainer, I want time and identifiers injectable and timezone-aware, so that tests are deterministic and no naive datetime reaches the database.

#### Acceptance Criteria

1. THE `core.clock` module SHALL define a `Clock` Protocol with `now()` (timezone-aware UTC) and `monotonic()`, a system clock and a fake clock that only moves when advanced.
2. IF a naive datetime is passed to `ensure_aware()` THEN it SHALL raise `NaiveDatetimeError`.
3. THE `core.ids` module SHALL provide `new_id()` (a random UUID string), `content_hash(data)` (SHA-256 hex) and `stable_key(*parts)` (SHA-256 hex of the parts joined with a separator that cannot occur in them).
4. THE `stable_key` function SHALL return different keys for different part sequences, including sequences whose plain concatenations are equal.

**Test:** property-based (Hypothesis) - `stable_key` is deterministic and injective on generated part tuples; the fake clock is monotonic under generated advances; unit - naive datetimes are rejected.

### R12: Logging with a masking hook

**User Story:** As an operator, I want one logging setup that masks secrets before anything is written, so that keys never reach a log file.

#### Acceptance Criteria

1. THE `core.logging` module SHALL configure stdlib logging with one formatter writing UTC ISO timestamps, level, logger name and message to the configured stream.
2. WHEN a record is emitted THEN the masking filter SHALL replace, in the formatted message and in any exception text, every registered secret value and every match of a registered pattern with `***`.
3. WHEN code-pulse registers the shared secret-pattern list through `register_secret_patterns()` THEN every later record SHALL be masked with it.
4. THE worker code under `src/` SHALL contain no `print` call.

**Test:** property-based (Hypothesis) - generated secrets embedded in messages, format arguments and exception messages never appear in the captured output; unit - a registered pattern masks a matching synthetic token; an AST scan finds no `print` under `src/`.

### R13: Worker image and CI wiring

**User Story:** As an operator, I want the worker built as one image for both architectures and its database tests run in CI, so that the same engine runs on Docker Desktop and on the ARM server.

#### Acceptance Criteria

1. THE file `services/worker/Dockerfile` SHALL build the worker from `uv.lock` with `uv sync --locked --no-dev`, run as a non-root user and build for `linux/amd64` and `linux/arm64`.
2. THE worker image SHALL contain no secret and SHALL read configuration only from the environment at run time.
3. WHEN CI runs THEN the single `verify` job of `.github/workflows/ci.yml` SHALL run `python scripts/verify.py` (which runs mypy and pytest for `services/worker`) with one Postgres service using the `supabase/postgres` image pinned by digest, and SHALL set `NECRO_TEST_DATABASE_URL` to that service so that `db` tests execute.
4. WHEN CI runs THEN the `verify` job SHALL NOT set `NECRO_DOCKER_TESTS`; `docker`-marked tests SHALL run only in the separate `docker-tests` job that code-pulse adds (code-pulse design Decision 11), and no per-project job SHALL be added.

**Test:** docker-marked integration - `docker build` of `services/worker` succeeds and the image's user is not root; unit - a parse of `.github/workflows/ci.yml` finds the `verify` job, its `supabase/postgres@sha256:` service, `NECRO_TEST_DATABASE_URL`, no `NECRO_DOCKER_TESTS` in that job and the `python scripts/verify.py` step, and no other job that runs `scripts/verify.py` or pytest without `-m docker`.

## Open questions

None. Every choice here is an engineering detail taken from tech.md, structure.md and DC2-DC8; design-level choices are recorded in `design.md`.
