# Design Document: worker-foundation

## Overview

worker-foundation creates the `services/worker` uv project and its `core` subpackage, the first migration (roles and private schemas), the worker image and the CI wiring. Every later engine spec (resolver, link-pulse, code-pulse, repair-loop, verifier, reports, scheduler-events) imports `core` and nothing else from this spec. `core` is small, synchronous and dependency-light: httpx for HTTP, psycopg 3 for Postgres, boto3 for S3-compatible storage, stdlib for the rest.

Step 1 (project file and lock file) and the migration step are attended; every other step only edits files and passes `python scripts/verify.py`.

## Architecture

```
services/worker/
  pyproject.toml            # necromancer-worker, Python 3.12, src layout, exact pins
  uv.lock
  Dockerfile
  src/necromancer_worker/
    __init__.py  py.typed
    core/        settings.py http.py cache.py db.py migrate.py blobstore.py
                 stage.py clock.py logging.py ids.py
    resolver/ link_pulse/ code_pulse/ code_pulse/sandbox/ repair/ model/
    verifier/ reports/ scheduler/          # empty packages, filled by their specs
  tests/
    conftest.py                            # markers db, docker; fixtures
    test_core_<module>.py
    test_core_boundaries.py
supabase/migrations/20261203000000_worker-foundation_roles_schemas.sql
```

```mermaid
flowchart LR
  stage[stage functions in other subpackages] --> ctx[core.stage StageContext]
  ctx --> settings[core.settings]
  ctx --> clock[core.clock]
  ctx --> blob[core.blobstore]
  ctx --> log[core.logging]
  stage --> http[core.http] --> cache[core.cache]
  stage --> db[core.db]
  tests[db-marked tests] --> migrate[core.migrate] --> pg[(test Postgres)]
  settings --> log
```

Import rules (enforced by `test_core_boundaries.py`): `core` imports no other `necromancer_worker` subpackage; `repair` never imports `verifier`; only `model` imports `openai`; only `code_pulse.sandbox` talks to the container engine. Inside `core`, `settings` may import `logging` (to register secrets) and `clock`; nothing in `core` imports `stage` except `stage` itself.

## Components and interfaces

### core.settings

```python
class Secret:
    __slots__ = ("_value",)
    def __init__(self, value: str) -> None: ...
    def reveal(self) -> str: ...
    def __repr__(self) -> str: ...   # "Secret('***')"
    def __str__(self) -> str: ...    # "***"
    def __format__(self, spec: str) -> str: ...  # "***"
    def __bool__(self) -> bool: ...  # value is non-empty

class SettingsError(Exception): ...  # message names the variable, never the value

def env_str(env: Mapping[str, str], name: str, default: str | None = None) -> str: ...
def env_int(env: Mapping[str, str], name: str, default: int | None = None) -> int: ...
def env_float(env: Mapping[str, str], name: str, default: float | None = None) -> float: ...
def env_bool(env: Mapping[str, str], name: str, default: bool | None = None) -> bool: ...
def env_secret(env: Mapping[str, str], name: str, *, required: bool = True) -> Secret | None: ...

@dataclass(frozen=True)
class BlobStoreSettings:
    name: str                          # "main", "paper_texts", ...
    backend: Literal["fs", "s3"]
    root: Path                         # fs backend
    s3_endpoint: str | None
    s3_bucket: str | None
    s3_region: str | None
    s3_access_key_id: Secret | None
    s3_secret_access_key: Secret | None

    @classmethod
    def from_env(cls, name: str, env: Mapping[str, str]) -> "BlobStoreSettings": ...
    # reads NECRO_BLOB_<NAME>_BACKEND, _ROOT, _S3_ENDPOINT, _S3_BUCKET, _S3_REGION,
    # _S3_ACCESS_KEY_ID, _S3_SECRET_ACCESS_KEY (NAME upper-cased)

@dataclass(frozen=True)
class WorkerSettings:
    environment: str
    log_level: str
    cache_dir: Path
    http_timeout_s: float
    db_statement_timeout_ms: int
    blob_stores: Mapping[str, BlobStoreSettings]   # only the stores configured in this env

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "WorkerSettings": ...
```

Blob stores are named. `from_env` loads one `BlobStoreSettings` for each name listed in `NECRO_BLOB_STORES` (comma-separated, default `main`). Three names are defined by this spec:

- `main`: code snapshots, executions, figures, lock files, downloaded data, and logs of stages outside the verifier pool. Every engine process gets it.
- `paper_texts`: stored paper texts and manuscripts, which carry target numbers (necro-rules 2 and 4, resolver R10.5). Its root or bucket and its credentials differ from `main`; only the resolver and verifier processes list it in `NECRO_BLOB_STORES` and receive its variables.
- `reports`: report PDFs, resurrection specs and the logs of verifier-pool stages (`verifying`, `claim_mapping`, `reported`), which can carry claim values. Its root or bucket and its credentials differ from the other two; only the verifier-pool process (which runs the verifier and reports stages) lists it, and the repairer never does.

The repairer's environment lists `main` only. In production `main` and `reports` are private Supabase Storage buckets reached through the S3-compatible endpoint; the panel signs short-lived links to them and never to `paper_texts`. Store names are generic, so a new store needs no code change here.

`from_env` raises `SettingsError` when two configured stores share an fs root, or an S3 endpoint + bucket, or an S3 access key id, so a store cannot be aliased under another name.

Variables (all added to `.env.example` with empty values in step 1):

| Variable | Default | Notes |
| --- | --- | --- |
| `NECRO_ENV` | `development` | free text |
| `NECRO_LOG_LEVEL` | `INFO` | |
| `NECRO_CACHE_DIR` | `.cache/necromancer` | relative to the working directory |
| `NECRO_HTTP_TIMEOUT_S` | `10` | |
| `NECRO_DB_STATEMENT_TIMEOUT_MS` | `30000` | |
| `NECRO_BLOB_STORES` | `main` | comma-separated store names this process may use |
| `NECRO_BLOB_MAIN_BACKEND`, `NECRO_BLOB_PAPER_TEXTS_BACKEND`, `NECRO_BLOB_REPORTS_BACKEND` | `fs` | `fs` or `s3` |
| `NECRO_BLOB_MAIN_ROOT`, `NECRO_BLOB_PAPER_TEXTS_ROOT`, `NECRO_BLOB_REPORTS_ROOT` | `.data/blobs/main`, `.data/blobs/paper_texts`, `.data/blobs/reports` | fs backend |
| `NECRO_BLOB_<NAME>_S3_ENDPOINT`, `_S3_BUCKET`, `_S3_REGION` (for `MAIN`, `PAPER_TEXTS` and `REPORTS`) | none | required when that store's backend is `s3` |
| `NECRO_BLOB_<NAME>_S3_ACCESS_KEY_ID`, `_S3_SECRET_ACCESS_KEY` (for `MAIN`, `PAPER_TEXTS` and `REPORTS`) | none | secrets; distinct per store |
| `NECRO_DB_URL_RESOLVER`, `_LINK_PULSE`, `_CODE_PULSE`, `_REPAIRER`, `_VERIFIER`, `_REPORTER`, `_SCHEDULER` | none | secrets, read by `core.db` |
| `NECRO_TEST_DATABASE_URL` | none | tests only |
| `NECRO_DOCKER_TESTS` | unset | tests only, `1` enables |

Other specs define their own settings with the `env_*` helpers in their own subpackage; they never add fields to `WorkerSettings`.

Variables of resolver and code-pulse that step 1 also adds to `.env.example` (empty placeholders, so the night-shift resolver and code-pulse runs never edit `.env.example`):

| Owner | Variables |
| --- | --- |
| resolver (`ResolverSettings`, names are `RESOLVER_` + the upper-cased field) | `RESOLVER_HTTP_TIMEOUT_S`, `RESOLVER_CACHE_TTL_S`, `RESOLVER_SUBUNIT_EVIDENCE_COUNT`, `RESOLVER_INSTITUTION_CANDIDATE_LIMIT`, `RESOLVER_GITHUB_CODE_OWNER_SHARE`, `RESOLVER_GIT_TIMEOUT_S`, `RESOLVER_KAGGLE_EXECUTABLE`, `RESOLVER_MAX_DOWNLOAD_BYTES`, `RESOLVER_RATE_CROSSREF_PER_S`, `RESOLVER_RATE_ROR_PER_S`, `RESOLVER_RATE_DATACITE_PER_S`, `RESOLVER_RATE_GITHUB_PER_S` |
| resolver Kaggle adapter (secret) | `KAGGLE_API_TOKEN` (already in `.env.example`; kept, not duplicated; no `KAGGLE_USERNAME` / `KAGGLE_KEY`) |
| code-pulse (design.md "Settings") | `CODE_PULSE_CELL_TIMEOUT_S`, `CODE_PULSE_CPUS`, `CODE_PULSE_MEMORY_MB`, `CODE_PULSE_PIDS`, `CODE_PULSE_DISK_MB`, `CODE_PULSE_WALL_S_L1`, `CODE_PULSE_WALL_S_L2`, `CODE_PULSE_WALL_S_L3`, `CODE_PULSE_DOWNLOAD_BUDGET_MB_L2`, `CODE_PULSE_SAMPLE_RECORDS`, `CODE_PULSE_OUTPUT_MAX_KB`, `CODE_PULSE_FILE_MAX_MB`, `CODE_PULSE_FILE_TYPES`, `CODE_PULSE_NOTEBOOK_CAP`, `CODE_PULSE_PYTHON_IMAGES`, `CODE_PULSE_INDEX_HOSTS`, `CODE_PULSE_MAPPING_RECHECK_S`, `CODE_PULSE_MAPPING_TIMEOUT_S`, `NECRO_GATE_URL`, `NECRO_EGRESS_URL` |

If the resolver or code-pulse design renames a variable later, the attended step that changes it also updates `.env.example`.

### core.clock and core.ids

```python
class Clock(Protocol):
    def now(self) -> datetime: ...      # tz-aware UTC
    def monotonic(self) -> float: ...

class SystemClock: ...
class FakeClock:
    def __init__(self, start: datetime) -> None: ...   # start must be aware
    def advance(self, delta: timedelta) -> None: ...

class NaiveDatetimeError(ValueError): ...
def ensure_aware(value: datetime) -> datetime: ...

def new_id() -> str: ...                     # str(uuid.uuid4())
def content_hash(data: bytes) -> str: ...    # sha256 hex
def stable_key(*parts: str) -> str: ...      # sha256 of length-prefixed parts
```

`stable_key` length-prefixes each part (`f"{len(p)}:{p}"`) so no separator choice can collide.

### core.logging

```python
def configure_logging(level: str = "INFO", *, stream: TextIO | None = None) -> None: ...
def get_logger(name: str) -> logging.Logger: ...
def register_secret_values(values: Iterable[Revealable]) -> None: ...   # Revealable: Protocol with reveal() -> str
def register_secret_patterns(patterns: Iterable[re.Pattern[str]]) -> None: ...
def mask(text: str) -> str: ...

class MaskingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool: ...  # rewrites msg, args, exc_text
```

The filter formats the message once (`record.getMessage()`), masks it, stores it in `record.msg`, clears `record.args`, and masks `exc_text` after formatting the exception. Registered values and patterns live in a module-level registry guarded by a lock; values shorter than 4 characters are not registered (they would mask ordinary text). code-pulse calls `register_secret_patterns` with its shared list at worker start.

### core.cache

```python
class DiskCache:
    def __init__(self, path: Path, clock: Clock) -> None: ...
    def get(self, namespace: str, key: str) -> bytes | None: ...
    def set(self, namespace: str, key: str, value: bytes, ttl: timedelta) -> None: ...
    def delete(self, namespace: str, key: str) -> None: ...
    def purge_expired(self) -> int: ...
```

One SQLite file (`<cache_dir>/cache.sqlite3`), table `entries(namespace TEXT, key TEXT, value BLOB, expires_at REAL, PRIMARY KEY(namespace, key))`, `PRAGMA journal_mode=WAL`, `busy_timeout=5000`. Expiry uses `clock.now().timestamp()`. A new connection per call keeps it safe across threads and processes.

### core.http

```python
@dataclass(frozen=True)
class Unavailable:
    url: str
    kind: Literal["timeout", "connect_error", "rate_limited", "server_error"]
    attempts: int
    last_status: int | None

@dataclass(frozen=True)
class HttpPolicy:
    timeout_s: float = 10.0
    max_attempts: int = 4
    backoff_base_s: float = 0.5
    backoff_max_s: float = 30.0
    default_min_interval_s: float = 0.2
    host_min_interval_s: Mapping[str, float] = field(default_factory=dict)

class HttpClient:
    def __init__(
        self,
        policy: HttpPolicy,
        *,
        clock: Clock,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        cache: DiskCache | None = None,
        transport: httpx.BaseTransport | None = None,
        user_agent: str = "NotebookNecromancer/0.1 (+https://github.com/bilalabic/notebook-necromancer)",
    ) -> None: ...
    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        content: bytes | None = None,
        json: object | None = None,
        timeout_s: float | None = None,
        cache_ttl: timedelta | None = None,
        cache_private: bool = False,
    ) -> httpx.Response | Unavailable: ...
    def get(self, url: str, **kwargs: Any) -> httpx.Response | Unavailable: ...
    def post(self, url: str, **kwargs: Any) -> httpx.Response | Unavailable: ...
    def close(self) -> None: ...
```

- Retry set: `httpx.TimeoutException`, `httpx.TransportError`, status 429 and 500-599. Everything else returns at once.
- Backoff: `sleep(min(cap, rng.uniform(0, base * 2**attempt)))` (full jitter); a numeric `Retry-After` replaces the computed delay, capped at `backoff_max_s`.
- Rate limit: per host, the next request waits until `last_start + min_interval` on `clock.monotonic()`; a lock per host makes it thread-safe. Per process only; horizontal workers multiply the rate, which owner specs account for in their intervals.
- Cache: GET only; key `stable_key(method, url, sorted params, Accept header)`; stored value is status, headers and body serialized as JSON with base64 body; only 2xx stored; requests with `Authorization` skip the cache unless `cache_private=True`.
- The client never logs request headers or bodies.

### core.db

```python
class DbRole(StrEnum):
    RESOLVER = "necro_resolver"
    LINK_PULSE = "necro_link_pulse"
    CODE_PULSE = "necro_code_pulse"
    REPAIRER = "necro_repairer"
    VERIFIER = "necro_verifier"
    REPORTER = "necro_reporter"
    SCHEDULER = "necro_scheduler"

class DbConfigError(Exception): ...

def dsn_for(role: DbRole, env: Mapping[str, str] | None = None) -> Secret: ...
def connect(
    role: DbRole,
    *,
    env: Mapping[str, str] | None = None,
    statement_timeout_ms: int | None = None,
) -> psycopg.Connection[tuple[Any, ...]]: ...

@contextmanager
def transaction(conn: psycopg.Connection[Any]) -> Iterator[psycopg.Connection[Any]]: ...
```

`connect` parses the DSN with `psycopg.conninfo.conninfo_to_dict`, refuses a user that differs from the role value, and passes `application_name`, `options='-c TimeZone=UTC -c statement_timeout=<ms>'`. A process that holds only `NECRO_DB_URL_REPAIRER` therefore cannot open a connection as any other role. Connection pooling is not added; stages open one connection per stage run.

### core.migrate

```python
MIGRATION_NAME = re.compile(r"^\d{14}_[a-z0-9-]+_[a-z0-9_]+\.sql$")

class MigrationError(Exception): ...

def default_migrations_dir() -> Path: ...   # repo_root / "supabase" / "migrations"
def migration_files(directory: Path) -> list[Path]: ...
def ensure_supabase_roles(conn: psycopg.Connection[Any]) -> None: ...
def apply_migrations(conn: psycopg.Connection[Any], directory: Path | None = None) -> list[str]: ...

@contextmanager
def fresh_database(admin_url: str) -> Iterator[str]: ...

@contextmanager
def as_role(conn: psycopg.Connection[Any], role: str) -> Iterator[None]: ...   # SET LOCAL ROLE
```

`default_migrations_dir` walks up from the package to the first folder holding `supabase/migrations` (override `NECRO_MIGRATIONS_DIR`). `fresh_database` creates `necro_test_<new_id hex>` with the admin URL, yields its URL, and drops it with `WITH (FORCE)` in a `finally`. `as_role` is for tests: the test server's admin user switches to a role inside one transaction, so grants are tested without passwords. Production migrations are applied by the Supabase CLI, not by this module.

`tests/conftest.py` provides the fixtures `migrated_db` (session scope: fresh database with all migrations) and `db_conn` (function scope: transaction rolled back after the test), and skips `db` and `docker` tests per R8.6.

### core.blobstore

```python
class InvalidBlobKey(ValueError): ...
class BlobNotFound(KeyError): ...

@dataclass(frozen=True)
class BlobRef:
    key: str
    size: int
    sha256: str

class BlobStore(Protocol):
    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> BlobRef: ...
    def get(self, key: str) -> bytes: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...
    def delete_prefix(self, prefix: str) -> int: ...
    def list_prefix(self, prefix: str) -> list[str]: ...

def validate_key(key: str) -> str: ...
class MemoryBlobStore: ...
class FilesystemBlobStore:
    def __init__(self, root: Path) -> None: ...
class S3BlobStore:
    def __init__(self, bucket: str, client: "S3Client") -> None: ...

class UnknownBlobStore(KeyError): ...   # name not configured in this process

def make_blobstore(store: BlobStoreSettings) -> BlobStore: ...
def make_blobstores(settings: WorkerSettings) -> Mapping[str, BlobStore]: ...
def blobstore_named(stores: Mapping[str, BlobStore], name: str) -> BlobStore: ...  # raises UnknownBlobStore
```

Keys are POSIX-style paths (`logs/<run_id>/<stage>.log`); owner specs choose their prefixes. The filesystem store writes `<root>/<key>.tmp-<id>` then `os.replace`. The S3 store uses `put_object`, `get_object`, `head_object`, `delete_object`, and `list_objects_v2` + `delete_objects` in pages of 1000; the boto3 client is built in `make_blobstore` with `endpoint_url`, region and that store's two secrets, so it works with AWS S3, MinIO and Supabase Storage's S3 endpoint. Each store gets its own client and credentials. `make_blobstores` builds only the stores in `settings.blob_stores`; a process without `paper_texts` in `NECRO_BLOB_STORES` has no object, no root and no credentials for it, and `blobstore_named(..., "paper_texts")` raises `UnknownBlobStore`. The filesystem store resolves every key under its own root and refuses a path that escapes it, so `main` cannot read files of `paper_texts` even on one disk.

### core.stage

```python
StageName = Literal[
    "queued", "resolving", "link_check", "building_environment",
    "running", "repairing", "verifying", "reported",
]

class ErrorClass(StrEnum):
    NETWORK_EXTERNAL = "network_external"
    ENVIRONMENT = "environment"
    CODE = "code"
    INFRASTRUCTURE = "infrastructure"

RETRYABLE: frozenset[ErrorClass]      # network_external, infrastructure
TO_REPAIR: frozenset[ErrorClass]      # environment, code

JsonValue = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]

@dataclass(frozen=True)
class StageResult:
    outcome: str                      # owner specs define their outcome values; "failed" is shared
    error_class: ErrorClass | None = None
    reason_code: str | None = None
    details: Mapping[str, JsonValue] = field(default_factory=dict)
    def to_json(self) -> str: ...

@dataclass(frozen=True)
class StageContext:
    run_id: str
    paper_id: str
    job_id: str
    stage: StageName
    confidential: bool
    requested_level: int
    settings: WorkerSettings
    clock: Clock
    logger: logging.Logger
    blobs: Mapping[str, BlobStore]          # only the stores configured for this process
    target_id: str | None = None            # resolve_target, institution_search, intake jobs
    payload: Mapping[str, JsonValue] = field(default_factory=dict)   # the job's input

StageFn = Callable[[StageContext], StageResult]

def run_cli(stage: StageName, fn: StageFn, argv: Sequence[str] | None = None) -> int: ...
```

`run_cli` parses `--paper-id`, `--run-id` and `--job-id` (default `new_id()`), `--target-id`, `--payload-json` (a JSON object; default `{}`; anything other than an object is rejected with exit code 2), `--confidential`, `--level` (default 1); at least one of `--paper-id` and `--target-id` is required (`paper_id` defaults to `""` for target-level jobs). It builds the context from `WorkerSettings.from_env()`, `SystemClock`, `make_blobstores` and `get_logger`, writes `result.to_json()` plus a newline to `sys.stdout`, and returns 0 unless the outcome is `failed` (then 1). Each subpackage's `__main__.py` calls it with its own stage function (DC8). scheduler-events later builds the same `StageContext` from a `jobs` row (`target_id`, `payload`).

## Data model

No tables. One migration, owner worker-foundation:

`supabase/migrations/20261203000000_worker-foundation_roles_schemas.sql`

```sql
-- Roles: login, no password (set out of band with ALTER ROLE ... PASSWORD by the operator).
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['necro_resolver','necro_link_pulse','necro_code_pulse',
                           'necro_repairer','necro_verifier','necro_reporter','necro_scheduler']
  LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I LOGIN NOINHERIT', r);
    END IF;
  END LOOP;
END $$;

CREATE SCHEMA IF NOT EXISTS engine;
CREATE SCHEMA IF NOT EXISTS verifier_private;
REVOKE ALL ON SCHEMA engine, verifier_private FROM PUBLIC, anon, authenticated, service_role;
GRANT USAGE ON SCHEMA engine TO necro_resolver, necro_link_pulse, necro_code_pulse,
  necro_repairer, necro_verifier, necro_reporter, necro_scheduler;
GRANT USAGE ON SCHEMA verifier_private TO necro_verifier, necro_reporter;
ALTER DEFAULT PRIVILEGES IN SCHEMA engine, verifier_private
  REVOKE ALL ON TABLES FROM PUBLIC, anon, authenticated, service_role;
```

Roles get USAGE on `public` through Postgres' default `PUBLIC` grant; each owner spec grants table privileges explicitly. On Supabase, new objects in `public` are granted to `anon` and `authenticated` by default, so every spec that creates a `public` table, view or function revokes those grants in its own migration and grants back only what clients need (`revoke execute ... from public, anon, authenticated` for functions clients must not call), with a `db` test. The two private schemas are never listed in `supabase/config.toml` `[api] schemas` (web-panel owns that file; R7.6 tests it).

## Error handling

| Situation | Behaviour |
| --- | --- |
| External service down, timeout, 429, 5xx | `core.http` retries with backoff, then returns `Unavailable`; the caller records "could not be checked" / `source_unavailable` and its stage returns `StageResult(outcome="failed", error_class=NETWORK_EXTERNAL)` when the stage cannot continue. |
| Database or blob store unreachable, worker crash | stage returns or is recorded with `INFRASTRUCTURE`; scheduler-events retries, then `check_failed` (O6). |
| Package install or notebook error | `ENVIRONMENT` or `CODE`; never retried, routed to repair (scheduler-events). |
| Bad configuration | `SettingsError` / `DbConfigError` at start, naming the variable or role only. |
| Bad blob key, missing blob | `InvalidBlobKey`, `BlobNotFound`. |
| Bad migration | `MigrationError` with file name and database message. |

## Testing strategy

- Unit tests for every module with in-memory fakes: `FakeClock`, recorded `sleep` calls, `httpx.MockTransport`, `MemoryBlobStore`, `botocore.stub.Stubber` for S3, temporary directories for cache and filesystem store.
- Property-based tests (Hypothesis): `Secret` masking (R2.2), retry/backoff policy over generated transport sequences (R3), cache freshness (R5.2), blob store equivalence of the fs and memory implementations (R9), `stable_key` injectivity (R11.4), log masking (R12.2).
- `db`-marked tests run against `NECRO_TEST_DATABASE_URL` (CI: the `verify` job's Postgres service, switched to the `supabase/postgres` image in step 14; locally they skip). `docker`-marked tests (the worker image build among them) run only where `NECRO_DOCKER_TESTS=1`, which is CI's separate `docker-tests` job added by code-pulse.
- `test_core_boundaries.py` scans imports with `ast` (R1.4, R1.5) and `print` calls (R12.4).
- Each test docstring names its requirement: `Covers worker-foundation R<n>.`

## Dependencies

Exact versions are not written here: step 1 (attended, with shell) adds each package with `uv add --directory services/worker '<name>==<version>'` choosing the newest stable release that supports Python 3.12 on `linux/amd64` and `linux/arm64`, then commits `pyproject.toml` and `uv.lock`. Night-shift steps never change either file (DC7).

Runtime (`[project.dependencies]`):

| Package | Used by | Why |
| --- | --- | --- |
| `httpx` | core.http (all external clients), code-pulse's socket-proxy client | timeouts, transports, `MockTransport` for tests |
| `psycopg[binary]` | core.db, all store implementations | Postgres driver, typed |
| `boto3` | core.blobstore S3 | S3-compatible storage (AWS, MinIO, Supabase Storage) |
| `pyyaml` | code-pulse (`environment.yml`), recipes | YAML parsing |
| `packaging` | code-pulse (requirement specifiers, versions, markers) | PEP 440/508 parsing |
| `nbformat` | code-pulse (reading notebooks, `cells`), resolver (notebook targets) | notebook schema |
| `pypdf` | resolver (code availability section from open PDFs) | PDF text extraction, pure Python |
| `cryptography` | code-pulse per-run CA and leaf certificate for the loopback data server (`datacert.py`) | X.509 generation |
| `kaggle` | resolver Kaggle adapter | official Kaggle CLI, invoked with argument lists |
| `uv` | code-pulse time machine (`uv pip compile --exclude-newer`) | ships the `uv` binary into the worker environment |

Dev (`[dependency-groups] dev`): `pytest`, `hypothesis`, `mypy`, `types-pyyaml`, `boto3-stubs[s3]`. ruff runs from the repo root environment (`scripts/verify.py`).

Build system: `hatchling`, pinned exactly in `[build-system] requires`, so the src-layout package installs into the project environment.

mypy overrides: `ignore_missing_imports = true` only for `nbformat` and `kaggle` (no type information).

Not dependencies: `docker` SDK (code-pulse talks to the socket proxy's HTTP API with httpx), `openai` (added by repair-loop to the `model` subpackage in its own attended step), `papermill` (installed in the sandbox image, not the worker). System tools in the image: `git` (git adapter) and the CA bundle.

## Decisions

1. **Synchronous core.** Choice: sync httpx and psycopg. Alternatives: asyncio. Reason: stages are short sequential jobs behind a queue with `SKIP LOCKED`; concurrency comes from more workers, and sync code is simpler to test on Windows.
2. **Role check in `connect`.** Choice: refuse a DSN whose user differs from the role. Alternatives: trust the environment. Reason: a misconfigured repairer DSN pointing at an owner or `service_role` user would silently defeat necro-rules rule 4; the check makes D17 testable in code.
3. **Roles without passwords in the migration.** Choice: `CREATE ROLE ... LOGIN` with no password; the operator sets passwords out of band; tests use `SET ROLE`. Alternatives: passwords from variables in migrations. Reason: no secret ever enters a tracked file (kiroween.md).
4. **CI database image.** Choice: the single `verify` job in `.github/workflows/ci.yml` keeps its one Postgres service; attended step 14 swaps only its image from `postgres:17.6` to `supabase/postgres` pinned by digest, with that image's own superuser, password variable and health check, and updates `NECRO_TEST_DATABASE_URL` to match. `scripts/verify.py` already runs mypy and pytest per project, so no per-project job is added. `ensure_supabase_roles` stays as the fallback for plain Postgres (local runs). Alternatives: keep `postgres:17.6`. Reason: RLS and grant tests then run against the same roles and extensions as production.
5. **Named blob stores.** Choice: `WorkerSettings.blob_stores` holds one configuration per name with its own root or bucket and credentials; a process builds only the stores listed in `NECRO_BLOB_STORES`; `paper_texts` is given only to the resolver and verifier processes. Alternatives: one store with key prefixes (one credential reads everything); a second schema-like prefix ACL in S3 only (does not cover the fs backend). Reason: paper texts carry target numbers, so the repairer must lack the credentials, not just the habit (necro-rules 2 and 4, resolver R10.5).
6. **No Docker SDK.** Choice: the worker reaches the restricted socket proxy over HTTP with httpx (code-pulse owns the calls). Alternatives: `docker` Python SDK. Reason: the proxy exposes only create/start/wait/logs/remove; a thin client keeps that allowlist visible and avoids a large dependency.
7. **Per-process rate limit.** Choice: in-memory per-host spacing. Alternatives: a shared limiter in Postgres. Reason: enough for the hackathon scale (one or two workers); owner specs set intervals with that in mind.

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | pyproject, package layout | `test_core_boundaries.py`, `test_core_project.py`, `scripts/verify.py` |
| R2 | core.settings | `test_core_settings.py` |
| R3 | core.http | `test_core_http.py` |
| R4 | core.http + core.cache | `test_core_http_cache.py` |
| R5 | core.cache | `test_core_cache.py` |
| R6 | core.db | `test_core_db.py` |
| R7 | roles/schemas migration | `test_core_migration_roles.py` |
| R8 | core.migrate, conftest | `test_core_migrate.py` |
| R9 | core.blobstore | `test_core_blobstore.py`, `test_core_blobstore_s3.py` |
| R10 | core.stage | `test_core_stage.py` |
| R11 | core.clock, core.ids | `test_core_clock.py`, `test_core_ids.py` |
| R12 | core.logging | `test_core_logging.py`, `test_core_boundaries.py` |
| R13 | Dockerfile, ci.yml | `test_core_image.py`, `test_core_ci.py` |
