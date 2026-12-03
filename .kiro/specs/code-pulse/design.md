# Design Document: code-pulse

## Overview

code-pulse implements the run stages `building_environment` and `running`: fetch the code snapshot at the right revision, scan it (level 0), extract dependencies, choose the Python version, build the environment with the time machine and the install chain, cache it by lock hash, pre-download data, and execute notebooks in a locked-down sandbox at levels 1-3. It also runs the current-version check (R21), offers the trial service the repairer uses (R18), and deletes a confidential run's files when `confidential_cleanup` runs (R19).

The design is deliberately boring: plain functions over small Protocols, stdlib parsing where it is enough, Docker as the only isolation layer, and one small allow-listing proxy in front of the Docker socket. Everything that touches the network, the container engine or another spec's tables sits behind a Protocol with an in-memory fake, so the whole stage logic is testable without Docker, Postgres or the internet (DC5, DC6, DC11).

Builds on worker-foundation (`necromancer_worker.core`: `settings`, `http`, `cache`, `db`, `migrate`, `blobstore`, `stage`, `clock`, `logging`, `ids`). Does not import `resolver`, `link_pulse`, `repair`, `verifier`, `reports` or `scheduler` (DC11); their data and functions are reached through the Protocols in `code_pulse.ports`.

## Architecture

### Module map

`services/worker/src/necromancer_worker/code_pulse/`

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | Frozen dataclasses and `StrEnum`s shared by the package (artifacts, revisions, cells, cell records, executions, environments, levels, install paths, reason codes) | all |
| `ports.py` | Protocols for everything outside code-pulse: `PaperStore`, `CodeSource`, `LinkChecker`, `CriticalCellSource`, `PackageIndex`, plus code-pulse's own `CodePulseStore` | R1, R4, R10, R16 |
| `testing.py` | In-memory fakes of every Protocol in `ports.py` and of `sandbox.engine.ContainerEngine` / `sandbox.runner.SandboxRunner` (importable by other specs' tests) | test support |
| `pg_store.py` | Postgres implementation of `CodePulseStore` (own tables only) on `core.db` with role `necro_code_pulse` | R2.5, R10, R14.3, R21.2 |
| `revision.py` | Choose the primary revision from commit history and the publication date | R1.10-R1.12 |
| `notebook_links.py` | Map GitHub blob/raw/nbviewer/Colab-GitHub URLs to repo + path | R1.13 |
| `snapshot.py` | Decide the fetch address from link state, fetch through `CodeSource`, record revision, forced fresh check on retry | R1 |
| `notebooks.py` | Select notebooks, read kernels, record `cells` rows (stdlib `json`) | R2 |
| `static_scan.py` | AST scan of notebooks and `.py` files for imports, data URLs and file paths | R3.1, R3.2, R3.6 |
| `level0.py` | Build the level-0 label | R3.3-R3.5 |
| `code_urls.py` | Add data URLs found in code as `code` artifacts and check them | R4 |
| `deps_requirements.py` | `requirements.txt` parser (with `packaging`) and printer | R5.2, R5.5, R5.6 |
| `deps_files.py` | File discovery order, `environment.yml` (PyYAML) and `pyproject.toml` (`tomllib`) | R5.1, R5.3, R5.4 |
| `deps_imports.py` | Import-derived package list, import-to-package table, versioned stdlib lists | R6 |
| `pyversion.py` | Python version from the publication date or a declared constraint | R7 |
| `timemachine.py` | Cutoff date, `uv` command lines, lock verification against upload times | R8 |
| `environment.py` | Install chain, lock hash, cache lookup, single build per lock hash, environment info | R9, R10 |
| `datafetch.py` | Network-on pre-download in the worker, budgets, `data_missing` decisions, forced fresh check | R11.1-R11.9, R16.6 |
| `datacert.py` | Per-run CA and leaf certificate for the in-sandbox data server | R11.10 |
| `sample.py` | Level-1 row-limited copies (CSV, TSV, JSON Lines in the worker; Parquet through a sandbox helper run) | R15.2, R15.3, R15.8 |
| `celldeps.py` | Def-use graph over cells and the dependency closure for level 2 | R16.1, R16.2 |
| `levels.py` | Level orchestration, `achieved_level`, resume at the first incomplete level, budgets | R15, R16, R17 |
| `current_version.py` | Default-branch head check at level 1, stored separately | R21 |
| `repair_service.py` | Trial service for the repairer: `try_fix`, `run_cell`, `request_predownload`, `environment_info` | R18, R10.6, R11.8 |
| `secrets_mask.py` | The shared secret-pattern list (`data/secret_patterns.json`), `mask()`, `truncate()`; registers the patterns through `core.logging.register_secret_patterns` | R13.2, R13.3 |
| `cleanup.py` | Confidential deletion of files and own rows | R19 |
| `stage.py` | `run_building_environment(ctx)`, `run_running(ctx)` | DC8, R14.6, R14.7 |
| `__main__.py` | CLI: `python -m necromancer_worker.code_pulse --paper-id ... [--run-id ...] [--level N]` | DC8 |
| `data/` | `import_to_package.json`, `stdlib_modules.json` (per Python minor), `python_releases.json`, `secret_patterns.json` | R6.6, R7.1, R13.2 |
| `sandbox/spec.py` | Build `ContainerSpec` for install, notebook, sample and probe containers | R9.7, R12.1, R12.2, R12.5, R13.1 |
| `sandbox/engine.py` | `ContainerEngine` Protocol (create, start, wait, logs, remove) and `GateEngine` (httpx over the gate's TCP endpoint) | R12.4, R12.6 |
| `sandbox/runner.py` | `SandboxRunner`: run install, notebook, cell prefix, sample; collect `/out`; limits; masking; image presence | R12.3, R13.4, R13.5, R14, R20.3, R20.4 |

`services/sandbox/` (not a uv project; stdlib-only at import time, checked by the root dev environment, DC2):

| Path | Responsibility | Requirements |
| --- | --- | --- |
| `Dockerfile` | One image per paper Python version (`ARG PAPER_PYTHON`), multi-arch | R20 |
| `gate.Dockerfile`, `gate/necro_gate.py`, `gate/policy.py` | The Docker socket gate (only container create, start, wait, logs, remove) | R12.4 |
| `egress/necro_egress.py` | Forward proxy that allows only package-index hosts (install containers) | R9.7 |
| `necro_sandbox/run.py` | In-container runner: papermill execution, per-cell records, outputs to `/out` | R14 |
| `necro_sandbox/dataserver.py` | Loopback HTTP/HTTPS server for pre-downloaded files | R11.10 |
| `necro_sandbox/checkpoint.py` | Level-3 checkpoints and resume | R17 |
| `necro_sandbox/sample_parquet.py` | Parquet head copy for level-1 samples | R15.8 |
| `tool-requirements.lock` | Full transitive lock with hashes of the in-image tool environment (papermill and its dependencies) | R14.1, R20 |
| `conftest.py` | Puts `services/sandbox` on `sys.path` so tests import `gate`, `egress` and `necro_sandbox` | test support |
| `../../docker-compose.test.yml` | Test override: publishes the gate on 127.0.0.1 for the CI docker step | R12.4 |
| `tests/` | Unit tests for policy, egress allow-list, runner record formatting, data-server routing | R9.7, R11.10, R12.4, R14 |

### Flow

```mermaid
flowchart LR
  A[building_environment] --> B[snapshot: link state, revision]
  B -->|lost / code_link_not_found| X[data_missing]
  B --> C[notebooks + cells]
  C --> D[static scan, level-0 label, code URLs]
  D --> E[deps + Python version]
  E --> F[time machine compile in install container]
  F --> G{lock hash cached?}
  G -->|no| H[install chain in install container]
  G -->|yes| I[reuse]
  H --> I
  I --> J[pre-download in worker]
  J --> K[running: level 1 sample, level 2 critical cells, level 3 full]
  K --> L[current-version check at level 1]
  K -->|environment/code error| R[repairing via repair_service]
```

Containers and networks (docker-compose):

| Name | Role | Network | Holds the Docker socket |
| --- | --- | --- | --- |
| `worker` | Engine | `necro_control` + default (internet for downloads, APIs) | No |
| `gate` | Allow-listing Docker API proxy | `necro_control` | Yes (read-write, the only holder) |
| `egress` | Package-index forward proxy | `necro_index` (internal) + default | No |
| install container (per build) | `uv pip compile` / `uv pip install` | `necro_index` only (internal: no route out except `egress`) | No |
| notebook / sample / probe container | Paper code | `none` | No |

## Components and interfaces

All functions are typed; dataclasses are frozen with `slots=True`. Times are timezone-aware (`core.clock`).

### `types.py` (selected)

```python
class RevisionSource(StrEnum):
    PUBLICATION_DATE = "publication_date"
    EARLIEST_COMMIT = "earliest_commit"
    CURRENT = "current"

class RevisionRole(StrEnum):
    PRIMARY = "primary"
    CURRENT_VERSION = "current_version"

class InstallPath(StrEnum):
    PINNED = "pinned_to_publication_date"
    UNPINNED = "unpinned"
    REPAIRED = "repaired"

class CellStatus(StrEnum):
    OK = "ok"; ERROR = "error"; TIMEOUT = "timeout"; NOT_RUN = "not_run"

class ReasonCode(StrEnum):          # subset owned by scheduler-events' list (R7.9 there)
    CODE_UNAVAILABLE = "code_unavailable"
    DATA_UNAVAILABLE = "data_unavailable"

@dataclass(frozen=True, slots=True)
class Commit:
    sha: str
    committed_at: datetime

@dataclass(frozen=True, slots=True)
class RevisionChoice:
    sha: str | None                  # None when revision_source is CURRENT
    committed_at: datetime | None
    source: RevisionSource
    reason: str | None               # "no_commit_before_publication" or None

@dataclass(frozen=True, slots=True)
class LinkResult:                    # mirror of link-pulse R10.1, filled by the LinkChecker port
    state: str                       # alive | dead | recovered | could_not_check
    overall_recovery: str | None     # found | not_found | could_not_check | no_archive_source
    lost: bool
    address: str                     # new address when recovered (downloadable URL), else the original
    recovery_source: str | None
    recovery_ref: str | None         # SWHID or archive record id of the recovered copy; never fetched

@dataclass(frozen=True, slots=True)
class Cell:
    cell_id: str                     # stable: sha256(notebook_path, index, source)[:16] or nbformat id
    notebook_path: str
    index: int
    source: str
    snapshot_id: str

@dataclass(frozen=True, slots=True)
class CellRecord:
    cell_id: str
    status: CellStatus
    duration_s: float | None
    error_type: str | None
    error_message: str | None        # masked and truncated
    traceback: str | None            # masked and truncated
    output_key: str | None           # blobstore key

@dataclass(frozen=True, slots=True)
class ExecutionResult:
    execution_id: str
    role: RevisionRole
    level: int
    records: tuple[CellRecord, ...]
    failing_cell: str | None
    error_class: str | None          # core.stage error class or None
    stopped_by: str | None           # "time_limit" | "budget_exceeded:<budget>" | None
```

`stopped_by` is the one place a budget overrun is recorded, including a level-2 download-budget overrun (`budget_exceeded:download`); `code_runs.level2_reason` only repeats it for display. The verifier's `level2_budget_exceeded` (verifier R8.7) reads `executions.stopped_by`.

### `ports.py`

```python
class PaperStore(Protocol):            # resolver-owned papers/artifacts; Postgres adapter is wired later
    def paper(self, paper_id: str) -> PaperInfo: ...                 # publication_date, _source, code_link_not_found
    def artifacts(self, paper_id: str) -> Sequence[Artifact]: ...     # kind code|data|supplementary|notebook
    def add_code_data_url(self, paper_id: str, url: str) -> Artifact: ...  # idempotent on normalized URL (R4)

class CodeSource(Protocol):            # resolver's git/Kaggle/Colab/Software Heritage adapters
    def fetch(self, artifact: Artifact, address: str, dest: Path) -> FetchedCode: ...
    # FetchedCode: root path, commits (newest first, may be empty), default_head sha | None, notebook version

    def checkout(self, fetched: FetchedCode, sha: str, dest: Path) -> Path: ...

class LinkChecker(Protocol):           # link-pulse R10 check-and-recover
    def check_and_recover(self, artifact: Artifact, run_id: str, *, force_fresh: bool = False) -> LinkResult: ...
    def latest(self, artifact: Artifact) -> LinkResult | None: ...

class CriticalCellSource(Protocol):    # verifier-owned critical_cells record
    def critical_cells(self, run_id: str) -> CriticalCells | None: ...
    # CriticalCells: cell_ids: tuple[str, ...] | None, no_mapped_claims: bool  (identifiers only)

class PackageIndex(Protocol):          # PyPI JSON API through core.http; faked in tests
    def upload_time(self, name: str, version: str) -> datetime | Unavailable: ...

class CodePulseStore(Protocol):        # own tables (Data model)
    def put_cells(self, run_id: str, cells: Sequence[Cell], notebooks: Sequence[str],
                  skipped_notebooks: Sequence[str]) -> None: ...  # one transaction
    def code_run(self, run_id: str) -> CodeRun: ...
    def update_code_run(self, run_id: str, **fields: object) -> None: ...
    def set_achieved_level(self, run_id: str, level: int | None) -> None: ...  # engine.code_runs only
    def find_environment(self, lock_hash: str) -> EnvironmentRecord | None: ...
    def claim_environment_build(self, lock_hash: str, run_id: str) -> bool: ...   # True = this run builds
    def save_environment(self, env: EnvironmentRecord) -> None: ...
    def put_execution(self, result: ExecutionResult, run_id: str) -> None: ...
    def delete_run_rows(self, run_id: str) -> int: ...

class RunLevelWriter(Protocol):        # mirrors achieved_level into scheduler-events' runs table
    def write_achieved_level(self, run_id: str, level: int | None) -> None: ...
```

`levels.record_achieved` is the single writer: it sets `engine.code_runs.achieved_level` (the code-pulse record of truth) and then calls `RunLevelWriter.write_achieved_level`. Until scheduler-events wires a Postgres implementation over `runs.achieved_level`, `testing.FakeRunLevelWriter` (records calls) and a no-op writer are used; code-pulse never references `runs` in its migration.

Deferral needs no port: a stage returns `StageResult(outcome="deferred", details={"not_before": <iso time>, "reason": ...})` and scheduler-events turns it into its defer operation (scheduler-events R13 and R19.4). There is no `JobControl` port. Code-pulse never blocks a worker (R16.3, R10.3).

### Revision and snapshot

```python
def choose_revision(commits: Sequence[Commit], publication_date: date) -> RevisionChoice
def map_notebook_url(url: str) -> GitHubNotebookRef | None      # owner, repo, ref | None, path
def decide_code_address(link: LinkResult | None, paper: PaperInfo) -> AddressDecision
def fetch_snapshot(ctx: StageContext, ports: Ports, *, retry_after_outage: bool) -> SnapshotOutcome
```

- `choose_revision`: commit dates are normalised to UTC first; last commit with `committed_at.astimezone(UTC).date() <= publication_date`; else the earliest commit with reason `no_commit_before_publication`; empty history -> `CURRENT`.
- A code artifact whose URL starts with `necro-intake://` is code uploaded through journal intake (resolver R11.3). It is not a public link: `fetch_snapshot` makes no link check for it and fetches it through `CodeSource` (scheduler-events' adapter reads the intake files), and `decide_code_address` returns its URL as-is.
- `fetch_snapshot` calls `LinkChecker.check_and_recover(..., force_fresh=True)` when the stage is a retry after `dead` + `could_not_check` (detected from the previous stage row's `details`). Snapshots are cloned with `git -c core.hooksPath=/dev/null` and no remote kept (`git remote remove origin` equivalent in the adapter contract); R1.6 is asserted on the fake host.

### Static scan and dependencies

```python
def scan(root: Path, notebooks: Sequence[Path]) -> ScanResult      # imports, data_urls, file_paths, pip_lines
def level0_label(scan: ScanResult, resolvable: Mapping[str, bool], links: Mapping[str, LinkResult],
                 data_files: set[str]) -> Level0
def find_dependency_file(root: Path, notebook_dir: Path) -> DependencyFile | None
def parse_requirements(text: str, *, include: Callable[[str], str | None]) -> ParsedDeps
def format_requirements(deps: ParsedDeps) -> str
def parse_environment_yml(text: str, mapping: ImportMap) -> ParsedDeps
def parse_pyproject(text: str) -> ParsedDeps
def derive_from_imports(scan: ScanResult, local_modules: set[str], stdlib: frozenset[str],
                        mapping: ImportMap) -> ParsedDeps
def choose_python(publication_date: date, declared: str | None, available: Sequence[str],
                  releases: Mapping[str, date]) -> PythonChoice
```

`scan` uses `ast.parse` on code cells (magics stripped line by line: `%`, `!` lines are recorded, not parsed) and never imports or executes anything (R3.6). Data URLs are string literals matching `https?://` whose path ends in a data suffix list or that are passed to known readers (`read_csv`, `open`, `urlretrieve`, `requests.get`, ...); file paths are string literals passed to readers.

### Time machine and environment

```python
def cutoff_date(paper: PaperInfo, revision: RevisionChoice, derived_from_imports: bool) -> date
def compile_command(cutoff: date | None, python: str, req_file: str) -> list[str]
    # ["uv", "pip", "compile", req_file, "--python", python, "--exclude-newer", "<cutoff>T23:59:59Z",
    #  "--index-url", <index>, "-o", "/out/lock.txt"]  (no --exclude-newer when cutoff is None)
def verify_cutoff(lock: Sequence[Pin], cutoff: date, index: PackageIndex) -> CutoffCheck
def lock_hash(lock_text: str, python: str, platform: str) -> str
def build_environment(ctx: StageContext, plan: EnvPlan, runner: SandboxRunner,
                      store: CodePulseStore, index: PackageIndex) -> EnvOutcome
def environment_info(env: EnvironmentRecord, log_excerpt: str | None) -> EnvironmentInfo
```

- Install chain (R9): compile+install with cutoff -> `pinned_to_publication_date`; else compile+install without cutoff, repo specifiers kept -> `unpinned`; else `StageResult(error_class="environment", details={"install_log": excerpt})`. A repairer-changed dependency list runs the same chain and records `repaired`.
- `verify_cutoff` is the gate behind R8.2: every pin's upload time from the index must be <= cutoff, else the pinned step fails with that pin as reason. An index outage returns `network_external`.
- Engine-added packages (`ipykernel`, and `dill` for level 3) are installed with the same cutoff and stored in `environments.engine_packages`, separate from the verified package list.
- Cache (R10.1-R10.3): compile first (cheap, network to index only), hash the lock, `find_environment`; on a miss `claim_environment_build` inserts a `building` row with `ON CONFLICT DO NOTHING`. A run that loses the claim returns `deferred` (re-check after 30 s, proposal) instead of waiting. Environments are directories in the named volume `necro_envs` under `<lock_hash>/`, mounted read-only into notebook containers.

### Data

```python
def predownload(ctx: StageContext, artifacts: Sequence[Artifact], checker: LinkChecker,
                http: core.http.HttpClient, blob: BlobStore, budget_bytes: int | None) -> DataOutcome
def make_run_certificates(hosts: Sequence[str], clock: Clock) -> RunCerts      # CA + leaf, 1-day validity
def build_sample(src: Path, dest: Path, n_records: int) -> SampleResult        # csv, tsv, jsonl
```

- Pre-download runs in the worker with `core.http` (timeouts, rate limits, backoff); it executes no snapshot code (R11.2). Files land in `necro_data/<run_id>/files/<sha256>` with a `manifest.json` (URL -> file, size, hash).
- Decisions: `lost = true` -> `data_missing` / `data_unavailable`; `could_not_check` anywhere -> `network_external`; retry after such a failure -> `force_fresh=True`.
- Download budget (R16.6) counts bytes of the files the critical cells read (from the static scan's per-cell paths and URLs); `Content-Length` is checked first, streaming stops at the budget.

### Sandbox

```python
class ContainerEngine(Protocol):
    def create(self, spec: ContainerSpec) -> str: ...
    def start(self, container_id: str) -> None: ...
    def wait(self, container_id: str, timeout_s: float) -> WaitResult: ...   # exit code | timed_out
    def logs(self, container_id: str, max_bytes: int) -> str: ...
    def remove(self, container_id: str) -> None: ...                         # force=true, v=true

def notebook_spec(image: str, mounts: RunMounts, limits: Limits, env: Mapping[str, str],
                  extra_hosts: Mapping[str, str]) -> ContainerSpec
def install_spec(image: str, mounts: RunMounts, limits: Limits, proxy_url: str) -> ContainerSpec

class SandboxRunner:
    def __init__(self, engine: ContainerEngine, blob: BlobStore, settings: SandboxSettings,
                 clock: Clock) -> None: ...
    def run_install(self, req: InstallRequest) -> InstallResult: ...
    def run_notebook(self, req: NotebookRequest) -> ExecutionResult: ...   # level, cells subset, checkpoint
    def run_until(self, req: NotebookRequest, cell_id: str) -> CellRecord: ...
    def run_sample_helper(self, req: SampleRequest) -> SampleResult: ...  # parquet
    def probe_images(self, images: Sequence[str]) -> Mapping[str, bool]: ...  # create + remove only
```

Every `ContainerSpec` the runner builds has: `User` = `10001:10001`, `ReadonlyRootfs` true, `CapDrop` `["ALL"]`, `SecurityOpt` `["no-new-privileges"]`, `Privileged` false, `NetworkMode` `none` (notebook, sample, probe) or `necro_index` (install), `PidsLimit`, `NanoCpus`, `Memory` = `MemorySwap`, tmpfs `/tmp` and `/work` with `size=` the disk limit, mounts only from the named volumes `necro_runs`, `necro_envs`, `necro_data` with `VolumeOptions.Subpath` under the run's or environment's prefix, `Env` built only from an explicit name list (`HOME`, `LANG`, `PYTHONHASHSEED`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `NECRO_CELL_TIMEOUT_S`, `NECRO_KERNEL_NAME`, `NECRO_LEVEL`, `NECRO_CELL_IDS`, `NECRO_UNTIL_CELL`, `NECRO_CHECKPOINT`, `NECRO_OUT_MAX_BYTES`, `NECRO_FILE_TYPES`; install only: `HTTPS_PROXY`, `HTTP_PROXY`, `UV_INDEX_URL`, `UV_EXCLUDE_NEWER`), label `necro.managed=true`. No name is accepted by prefix; any other name raises `SpecError`. Spec builders take every value as an argument and never read `os.environ`, so worker secrets (database URLs, S3 keys, API keys, `TELEGRAM_BOT_TOKEN`) cannot reach a container even by mistake; a value matching the shared secret patterns also raises.

The in-container runner (`necro_sandbox/run.py`, on the image's tool Python 3.12) copies the read-only workspace into tmpfs `/work`, starts the data server, executes with papermill (`execution_timeout` = per-cell limit, `kernel_name` = the paper environment's kernelspec), stops at the first error, and writes `/out/executed.ipynb`, `/out/cells.json` and allow-listed image files. The worker reads `/out` from the run volume after `wait`, enforces size limits (R13.3-R13.5), masks text (R13.2), uploads to the blobstore and deletes the execution directory. Stored outputs in the source notebook are cleared before execution (R14.5).

### Repair trial service

```python
def try_fix(run_id: str, fix: FixBundle, deps: TrialDeps) -> TrialResult
    # FixBundle: changed files {path: text} and/or a new dependency list; applied to a copy of the workspace
def run_cell(run_id: str, fix: FixBundle, cell_id: str, deps: TrialDeps) -> CellRecord
    # runs the notebook up to and including cell_id on a copy with the current fix applied (repair-loop R11.4)
def request_predownload(run_id: str, artifact_id: str, deps: TrialDeps) -> DataOutcome
def environment_info(run_id: str, deps: TrialDeps) -> EnvironmentInfo

@dataclass(frozen=True, slots=True)
class TrialDeps:                       # everything a trial needs; no other spec's credentials
    store: CodePulseStore              # Postgres store connected as necro_code_pulse
    blobs: BlobStore                   # store `main` only
    runner: SandboxRunner
    index: PackageIndex
    link_checker: LinkChecker
    sandbox: SandboxSettings           # limits from the CODE_PULSE_* settings

def trial_deps_from_env(env: Mapping[str, str], *, link_checker: LinkChecker) -> TrialDeps
    # database: NECRO_DB_URL_CODE_PULSE only; blob store: `main` only; sandbox limits and gate URL
    # from the CODE_PULSE_* and NECRO_GATE_URL settings. Every other database URL and store is ignored.
```

The repair process calls the trial service in-process with `trial_deps_from_env`, so trial rows are written as `necro_code_pulse` (repair-loop Decision 3). `trial_deps_from_env` never builds a link checker: the caller passes the `LinkChecker` it built from link-pulse's registered factory with its own link-pulse credentials, and code-pulse uses it only through the port. The import-to-package table is read with `deps_imports.load_import_map()`.

A trial runs at most level 1 (or up to one cell with `run_cell`). Levels 2 and 3 need the verifier's critical-cell record, which the repair process never reads, so they never run inside a trial; `achieved_level` from a trial is therefore at most 1.

`try_fix` returns `TrialResult(execution_id, records, failing_cell, achieved_level)`; when the trial completes the requested level, it calls `levels.record_achieved(...)` so code-pulse stays the only writer of `achieved_level` (R18.5).

### Stages

```python
def run_building_environment(ctx: StageContext) -> StageResult
def run_running(ctx: StageContext) -> StageResult
```

Both read their inputs from stores (the job input comes from `StageContext.target_id` and `StageContext.payload`), write their own rows, and return `StageResult(outcome, error_class, reason_code, details)`: outcome `"failed"` with error class `network_external`, `environment`, `code` or `infrastructure` for failures (never `None`), `"deferred"` for deferral, `"data_missing"` with a reason code for lost code or data, `"completed"` otherwise. `__main__.py` builds real ports from `core.settings` and hands both functions to `core.stage.run_cli` (DC8).

## Data model

Migration `supabase/migrations/20261204010000_code-pulse_tables.sql` (owner: code-pulse). Schema `engine`, not exposed through the Supabase API; reports and verifier read through grants. Grants: `necro_code_pulse` all DML; `SELECT` on `cells` to `necro_verifier`, `necro_repairer`, `necro_reporter`; `SELECT` on `environments`, `code_runs` to `necro_scheduler`, `necro_reporter`, `necro_repairer`; `SELECT` on `cell_runs`, `executions` to `necro_repairer`, `necro_reporter`; `SELECT` on `code_runs`, `executions`, `cell_runs` to `necro_verifier` (run outputs, `stopped_by`, level, sample use); `SELECT` on `downloads` to `necro_link_pulse` (checksum matching).

| Table | Columns (type) |
| --- | --- |
| `engine.code_runs` | `run_id uuid pk` (no foreign key: `runs` is created later by scheduler-events), `achieved_level int check between 0 and 3`, `revision_sha text`, `revision_date timestamptz`, `revision_source text check in (publication_date, earliest_commit, current)`, `revision_reason text`, `code_address text`, `code_address_source text`, `level0_label text`, `scan jsonb`, `notebooks text[]`, `skipped_notebooks text[]`, `environment_id uuid`, `lock_hash text`, `levels_completed int[]`, `level2_reason text`, `sample_applied jsonb`, `current_version_execution_id uuid`, `current_version_note text`, `deletion_state text check in (none, pending, done)`, `deleted_at timestamptz`, `deleted_objects int` |
| `engine.cells` | `cell_id text`, `run_id uuid`, `snapshot_id text`, `notebook_path text`, `cell_index int`, `source text`; pk (`run_id`, `cell_id`) |
| `engine.environments` | `id uuid pk`, `lock_hash text unique`, `status text check in (building, ready, failed)`, `python_chosen text`, `python_used text`, `python_declared text`, `platform text`, `install_path text check in (pinned_to_publication_date, unpinned, repaired)`, `cutoff date`, `packages jsonb` (name, version), `engine_packages jsonb`, `lock_key text` (blob key), `failure_reason text`, `log_key text`, `confidential boolean`, `built_by_run uuid`, `created_at timestamptz` |
| `engine.executions` | `id uuid pk`, `run_id uuid`, `role text check in (primary, current_version)`, `level int`, `kind text check in (level, trial, run_until)`, `revision_sha text`, `failing_cell text`, `error_class text`, `stopped_by text`, `resumed_from_checkpoint boolean`, `started_at`, `ended_at timestamptz` |
| `engine.cell_runs` | `execution_id uuid`, `cell_id text`, `status text`, `duration_s double precision`, `error_type text`, `error_message text`, `traceback text`, `output_key text`, `output_truncated boolean`, `original_size bigint`; pk (`execution_id`, `cell_id`) |
| `engine.downloads` | `run_id uuid`, `artifact_id uuid`, `url text`, `size bigint`, `sha256 text`, `file_key text`; pk (`run_id`, `artifact_id`) |

`runs.achieved_level` belongs to scheduler-events' `runs` table. Code-pulse writes its own copy in `engine.code_runs.achieved_level` and mirrors it through `RunLevelWriter`; scheduler-events provides the implementation and its grant (interface assumption). No code-pulse migration references a table of another spec. Everything else code-pulse records about a run lives in `engine.code_runs`, so no other spec's table is altered. Writes to resolver-owned `artifacts` (R4.1) go through `PaperStore.add_code_data_url`, whose Postgres adapter needs an `INSERT` grant from the resolver's migration (interface assumption).

Object storage keys (`core.blobstore`): `runs/<run_id>/snapshot.tar`, `runs/<run_id>/exec/<execution_id>/{executed.ipynb,cells.json,cells/<cell_id>.json,files/...}`, `envs/<lock_hash>/lock.txt`, `envs/<lock_hash>/install-<step>.log`, `data/<run_id>/<sha256>`. Confidential deletion removes exactly `runs/<run_id>/snapshot.tar`, the `runs/<run_id>/exec/` and `data/<run_id>/` prefixes and the confidential environment's `envs/<lock_hash>/` prefix. It never deletes other keys under `runs/<run_id>/` (repair bundles) or `logs/<run_id>/` (stage logs): their owners delete them.

`put_cells` writes the `cells` rows and `code_runs.notebooks` / `skipped_notebooks` in one transaction, so a reader that sees `notebooks` filled also sees every cell (scheduler-events triggers claim mapping on it).

## Error handling

| Situation | Result |
| --- | --- |
| Code or data link `could_not_check`, or `dead` with any `could_not_check` source; HTTP outage via `core.http.Unavailable`; git fetch network error; PyPI index outage | `StageResult(error_class="network_external")`; retry after `dead` + `could_not_check` uses `force_fresh` |
| `lost = true` code or `code_link_not_found` without a notebook artifact | outcome `data_missing`, reason `code_unavailable`, label "missing: code link" |
| `lost = true` required data | outcome `data_missing`, reason `data_unavailable` |
| Every install step fails | `error_class="environment"` with install log excerpt (goes to `repairing`) |
| A cell raises | `error_class="code"`, `failing_cell` set, later cells `not_run` |
| Container engine or gate unreachable, gate refusal, run volume or blobstore unavailable, worker restart mid-execution | outcome `"failed"`, `error_class="infrastructure"` (scheduler-events ends the job `check_failed`; no paper state) |
| Total time limit hit | container removed, execution `stopped_by="time_limit"`; at level 2 recorded as `budget_exceeded:time` |
| Download budget hit at level 2 | `stopped_by="budget_exceeded:download"`, level 2 not achieved |
| Environment build claimed by another run | outcome `deferred` |
| Mapping pending at level 2 | outcome `deferred` every `CODE_PULSE_MAPPING_RECHECK_S` (default 60) until `CODE_PULSE_MAPPING_TIMEOUT_S` (default 600) |

Every failure row above returns `StageResult(outcome="failed", error_class=...)`. Retries are never done inside code-pulse for environment or code errors; network retries inside a call are `core.http.HttpClient`'s backoff only.

Settings (`core.settings`, defaults are proposals from requirements): `CODE_PULSE_CELL_TIMEOUT_S` 600, `CODE_PULSE_CPUS` 2, `CODE_PULSE_MEMORY_MB` 4096, `CODE_PULSE_PIDS` 256, `CODE_PULSE_DISK_MB` 10240, `CODE_PULSE_WALL_S_L1` 900, `_L2` 1800, `_L3` 21600, `CODE_PULSE_DOWNLOAD_BUDGET_MB_L2` 5120, `CODE_PULSE_SAMPLE_RECORDS` 1000, `CODE_PULSE_OUTPUT_MAX_KB` 1024, `CODE_PULSE_FILE_MAX_MB` 20, `CODE_PULSE_OUT_MAX_MB` 512 (total size of a notebook container's `/out`, checked by the worker every `CODE_PULSE_OUT_POLL_S` 2.0 s; over it the container is removed with `stopped_by` `disk_limit`), `CODE_PULSE_FILE_TYPES` png,jpg,svg,pdf, `CODE_PULSE_NOTEBOOK_CAP` unset, `CODE_PULSE_PYTHON_IMAGES` 3.7..3.12, `CODE_PULSE_INDEX_HOSTS` pypi.org,files.pythonhosted.org, `NECRO_GATE_URL`, `NECRO_EGRESS_URL`.

## Testing strategy

- Unit tests use `code_pulse.testing`: `FakePaperStore`, `FakeCodeSource` (synthetic repos with scripted commit histories), `FakeLinkChecker` (scripted `LinkResult`s, records `force_fresh` calls), `FakeCriticalCells`, `FakePackageIndex` (generated release histories), `FakeCodePulseStore`, `FakeContainerEngine` (records specs and operations, scripted exits) and `FakeSandboxRunner` (scripted `ExecutionResult`s). All data is synthetic.
- Property-based (Hypothesis), required by the contract: time-machine cutoff (`verify_cutoff` + `cutoff_date` over generated histories and dates, R8); requirement parsing round trip (R5); import-to-package derivation (R6); masking (R13.2); sample is a prefix of the source (R15.8); level-2 dependency closure (R16.2); container-spec invariants for every generated request, including that every worker-foundation secret variable name and value (database URLs, S3 keys, API keys) is refused (R12.1, R12.2, R13.1); gate policy refuses every non-allow-listed endpoint and, per create key, every disallowed key or value (R12.4); revision choice (R1.10-R1.11).
- `db`-marked (`NECRO_TEST_DATABASE_URL`): migration applies with `core.migrate`, grants per role, `PgCodePulseStore` round trips, the single-build claim under two concurrent connections (R10.3).
- `docker`-marked (`NECRO_DOCKER_TESTS=1`, set only in CI's separate docker step, Decision 11): isolation (socket open fails, write to `/` fails, no secret in `env`), install egress allows only index hosts, data server answers pre-downloaded URLs and refuses others, papermill per-cell records and timeouts, level-3 checkpoint resume, image build for both platforms (CI `docker buildx`), image probe.
- Static tests: no module outside `code_pulse.sandbox` imports `httpx` against the gate or names Docker endpoints (R12.6); no code-pulse table has a claim value, unit or tolerance column and `CriticalCells` carries identifiers only (R16.4); `code_pulse` imports none of the other subpackages except `core` (DC11).

## Decisions

1. **Sandbox launch: an allow-listing gate in front of the Docker socket.** Choice: a small stdlib Python HTTP proxy (`services/sandbox/gate`) is the only container holding `/var/run/docker.sock`; the worker talks to it over the internal `necro_control` network. It forwards only `POST /containers/create`, `POST /containers/{id}/start`, `POST /containers/{id}/wait`, `GET /containers/{id}/logs`, `DELETE /containers/{id}` and `GET /_ping`; it refuses everything else (exec, pull, build, networks, volumes, images, swarm, archive, attach). On create it validates the body against an allow-list of keys, not a deny-list: any top-level key outside {`Image`, `User`, `Cmd`, `Entrypoint`, `Env`, `WorkingDir`, `Labels`, `HostConfig`, `NetworkDisabled`, `StopTimeout`} and any `HostConfig` key outside {`ReadonlyRootfs`, `CapDrop`, `SecurityOpt`, `NetworkMode`, `PidsLimit`, `NanoCpus`, `Memory`, `MemorySwap`, `Tmpfs`, `Mounts`, `ExtraHosts`, `Sysctls`, `Ulimits`, `AutoRemove`} is refused, so `Privileged`, `CapAdd`, `Devices`, `Binds`, `Runtime`, `CgroupParent`, `PidMode`, `IpcMode`, `UsernsMode`, `VolumesFrom`, `DeviceRequests`, `SecurityOpt` extras and every unknown future key are refused by construction. Values are checked too: image in the configured sandbox image list, `User` non-root numeric, `ReadonlyRootfs` true, `CapDrop` exactly `["ALL"]`, `SecurityOpt` exactly `["no-new-privileges"]`, `NetworkMode` `none` or the named `necro_index`, `Sysctls` only `net.ipv4.ip_unprivileged_port_start`, `Ulimits` only `nofile` and `nproc` within policy maxima, `Mounts` only `type: volume` of `necro_runs`/`necro_envs`/`necro_data` with a subpath and `type: tmpfs`, limits present and within configured maxima. It adds the label `necro.managed=true` and allows start, wait, logs and remove only on containers carrying that label. Alternatives: raw socket in the worker (root-equivalent on the host if the worker is compromised by a hostile repo; rejected by tech.md); `tecnativa/docker-socket-proxy` (filters by endpoint group only, cannot reject a privileged create or host binds, and adds a third-party image); rootless Docker, Sysbox or gVisor (not available on Docker Desktop for Windows, which is the dev host). Reason: the body validation is what makes create safe, it is about 300 lines of pure, property-tested policy, and it runs the same on Docker Desktop and the EC2 host.
2. **Install network: internal Docker network plus an allow-listing forward proxy.** Install containers join only `necro_index`, a Docker `internal` network with no route out; the only reachable host is `egress`, a stdlib CONNECT proxy that allows `CONNECT host:443` only for `CODE_PULSE_INDEX_HOSTS`. `uv` uses it through `HTTPS_PROXY`. Alternatives: iptables rules in a privileged sidecar (needs `NET_ADMIN`, host-specific); network on for installs (lets `setup.py` exfiltrate or fetch arbitrary code). Reason: no privileges, works on Docker Desktop, the allow-list is one tested function.
3. **Network-off data access: loopback data server with a per-run CA.** The notebook container has `NetworkMode=none`. The runner adds `ExtraHosts` entries mapping every pre-downloaded host to `127.0.0.1`, allows unprivileged low ports with the namespaced sysctl `net.ipv4.ip_unprivileged_port_start=0`, and starts `necro_sandbox/dataserver.py` on 127.0.0.1:80 and :443 serving only `manifest.json` entries from the read-only data mount. For HTTPS it uses a leaf certificate signed by a per-run CA generated in the worker (`datacert.py`, valid one day, private key never leaves the run directory and is deleted with it); the paper environment trusts it through `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE`. Unknown paths return a connection reset, recorded in the cell record. Local file reads use the original relative paths, mounted read-only. Alternatives: monkeypatching HTTP libraries via `sitecustomize` (changes runtime behaviour, misses libraries); rewriting URLs in code (that is a repair, not allowed outside `repairing`). Reason: no code change and no external network; clients that pin certificates fail visibly and go to the repair loop.
4. **Sandbox images: one Dockerfile, two interpreters.** `services/sandbox/Dockerfile` starts from `python:3.12-slim` pinned by digest (multi-arch index digest), copies `uv` from its image pinned by digest, installs the tool environment `/opt/necro` from `tool-requirements.lock` (a full transitive lock with `--hash` lines for papermill, nbclient, ipykernel, pyarrow, dill and every dependency, installed with `--require-hashes`), and installs the paper interpreter with `uv python install ${PAPER_PYTHON}` into `/opt/python`. Images are tagged `notebook-necromancer/sandbox:py<ver>` and built with `docker buildx build --platform linux/amd64,linux/arm64`; the operator pre-pulls them (R20.2); the worker never pulls (the gate refuses pulls). Paper environments are virtualenvs on the paper interpreter with `ipykernel` added; papermill (3.12) drives that kernel over the Jupyter protocol, so the runner code needs no old-Python compatibility. Image presence is probed with create-then-remove (R20.4), within the five allowed operations.
5. **Revision handling (O5).** The primary check is the last commit on or before the publication date (else the earliest commit); the default-branch head runs separately at level 1 (R21) with the same environment rules. Kaggle and Drive-hosted Colab use the current version. A GitHub notebook link is reduced to repo + path by `notebook_links.py` and runs at the same commit.
6. **Level-1 sample.** Row-limited copies (header plus the first `CODE_PULSE_SAMPLE_RECORDS` records) of CSV, TSV and JSON Lines files are written by the worker with the stdlib; Parquet heads are written by a sample helper container from the sandbox image (pyarrow lives there, not in the worker). Copies are mounted at the original paths. Other formats run on the full file with `sample_applied = false`. Level 2 and 3 never see the sample (O4).
7. **Level-3 checkpoints.** The in-container runner runs cells one by one through papermill's engine hooks and, after each cell, asks the kernel to `dill.dump_session` into the run volume; `dill` is an engine-added package installed with the paper's cutoff. Failure to serialize records `snapshot_unavailable` and resume restarts at cell 1. Reason: best-effort, no extra service, honest recording.
8. **Cache and confidentiality.** Environments are shared by lock hash. A confidential run may reuse a non-confidential environment; an environment a confidential run builds is stored with `confidential = true`, is never offered from the cache, and is deleted by `confidential_cleanup`.
9. **Own run table.** Run-level facts live in `engine.code_runs` (1:1 with `runs`) instead of new columns on scheduler-events' `runs`; only `runs.achieved_level` is written through a column grant.
10. **Dependencies needed from worker-foundation (DC7).** Runtime: `httpx`, `psycopg[binary]`, `packaging`, `PyYAML`, `cryptography` (per-run data CA; pinned by worker-foundation's attended t01). Dev: `pytest`, `hypothesis`, `mypy`, `types-pyyaml` (as listed by worker-foundation; ruff runs from the repo root environment). Night-shift steps add none. The sandbox and gate images (base digests, `uv` digest, the hashed `tool-requirements.lock`) are built in attended steps with a shell (t21, t23), because producing a hashed lock and resolving digests needs commands.
11. **Docker tests in CI: a separate opt-in job.** `docker`-marked tests run only with `NECRO_DOCKER_TESTS=1`. CI runs them in a separate `docker-tests` job in `.github/workflows/ci.yml` (added by step 39, actions pinned by commit SHA like the other jobs) that first builds the sandbox image for the runner's platform under the tag the gate allows (`docker compose build sandbox`, tag `notebook-necromancer/sandbox:py3.12`), then runs `docker compose -f docker-compose.yml -f docker-compose.test.yml up -d --build gate egress` (the override publishes the gate on `127.0.0.1:2376` and sets `NECRO_GATE_URL` for the test process) and `docker compose ... down -v` afterwards. The default `pytest` step (and `scripts/verify.py`) never sets the variable, so those tests skip there. Alternative rejected: a session fixture that builds images from inside pytest (slow, hides build failures in test output, and starts containers on every developer run that sets the variable by accident).
12. **Python scripts without a notebook** stay out of scope by default (R2.3 "missing: notebook"); see the requirements' open question.

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | `snapshot`, `revision`, `notebook_links` | `test_code_pulse_snapshot.py`, `test_code_pulse_revision.py` (Hypothesis), `test_code_pulse_notebook_links.py` |
| R2 | `notebooks` | `test_code_pulse_notebooks.py` |
| R3 | `static_scan`, `level0` | `test_code_pulse_static_scan.py`, `test_code_pulse_level0.py` |
| R4 | `code_urls` | `test_code_pulse_code_urls.py` |
| R5 | `deps_requirements`, `deps_files` | `test_code_pulse_deps_requirements.py` (Hypothesis), `test_code_pulse_deps_files.py` |
| R6 | `deps_imports`, `data/` | `test_code_pulse_deps_imports.py` (Hypothesis) |
| R7 | `pyversion` | `test_code_pulse_pyversion.py` |
| R8 | `timemachine` | `test_code_pulse_timemachine.py` (Hypothesis) |
| R9 | `environment`, `sandbox.spec`, `egress` | `test_code_pulse_environment.py`, `services/sandbox/tests/test_egress.py`, `test_code_pulse_docker_isolation.py` (docker) |
| R10 | `environment`, `pg_store` | `test_code_pulse_environment.py`, `test_code_pulse_pg_store.py` (db) |
| R11 | `datafetch`, `datacert`, `dataserver` | `test_code_pulse_datafetch.py`, `test_code_pulse_datacert.py`, `services/sandbox/tests/test_dataserver.py`, docker test |
| R12 | `sandbox.spec`, `sandbox.engine`, gate | `test_code_pulse_sandbox_spec.py` (Hypothesis), `services/sandbox/tests/test_gate_policy.py` (Hypothesis), `test_code_pulse_boundaries.py`, docker test |
| R13 | `secrets_mask`, `sandbox.runner` | `test_code_pulse_secrets_mask.py` (Hypothesis), `test_code_pulse_sandbox_runner.py` |
| R14 | `sandbox.runner`, `necro_sandbox.run`, `stage` | `test_code_pulse_sandbox_runner.py`, `services/sandbox/tests/test_run_records.py`, `test_code_pulse_stage.py`, docker test |
| R15 | `levels`, `sample` | `test_code_pulse_levels.py`, `test_code_pulse_sample.py` (Hypothesis) |
| R16 | `levels`, `celldeps` | `test_code_pulse_celldeps.py` (Hypothesis), `test_code_pulse_levels.py` |
| R17 | `levels`, `necro_sandbox.checkpoint` | `test_code_pulse_levels.py`, `services/sandbox/tests/test_checkpoint.py`, docker test |
| R18 | `repair_service` | `test_code_pulse_repair_service.py` |
| R19 | `cleanup` | `test_code_pulse_cleanup.py`, `test_code_pulse_pg_store.py` (db) |
| R20 | `Dockerfile`, `sandbox.runner.probe_images`, `pyversion` | `test_code_pulse_sandbox_runner.py`, `services/sandbox/tests/test_dockerfile.py`, CI buildx check |
| R21 | `current_version` | `test_code_pulse_current_version.py` |
