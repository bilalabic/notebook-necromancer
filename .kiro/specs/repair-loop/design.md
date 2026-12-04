# Design Document: repair-loop

## Overview

repair-loop implements the `repairing` stage, the `recipe_learning` job, the repair part of `confidential_cleanup`, and the model package `necromancer_worker.model`: the adapter every LLM caller in the engine uses and the `complete_json` / `complete_text` facade that the verifier and reports call (X3).

A repair works through one failing signature at a time in a fixed order: recipes first (no model call), then deterministic engine rules per breakage type, then the repair agent (large model, two tools only), then a diagnosis report. Every candidate fix, whatever its source (`recipe`, `rule` or `model`), passes the cell-protection and literal guards in `try_proposal` before it reaches the working copy or the sandbox (X15), and it is tried through code-pulse's trial service before its status can be `works_in_sandbox`. The repairer never sees the paper's target numbers. Its process has no credentials for `claims`, `claim_results` or the `paper_texts` blob store, and its prompt builder reads only cell sources, masked error text and environment information.

The design builds on fixed interfaces:
- worker-foundation's `core`: `settings`, `http.HttpClient`, `db.connect(DbRole.REPAIRER)`, `migrate`, `blobstore`, `stage.StageContext/StageResult/run_cli`, `clock`, `logging`, `ids`.
- code-pulse's trial service (`code_pulse.repair_service`: `try_fix(run_id, fix, deps)`, `run_cell(run_id, fix, cell_id, deps)`, `request_predownload`, `environment_info`, all with `TrialDeps` connecting as `necro_code_pulse`, X11), its tables `engine.cells`, `engine.cell_runs`, `engine.executions`, `engine.environments`, `engine.code_runs`, and its import-to-package table.
- link-pulse's check-and-recover function, reached through the `code_pulse.ports.LinkChecker` factory that link-pulse registers in the scheduler `Registry` (`check_and_recover(artifact, run_id, *, force_fresh=False) -> LinkResult`, with `recovery_ref`).
- scheduler-events' `Registry` (stage, job and cleanup registrations, the `link_checker` factory and the `finding_sink` slot) and its `CleanupTarget` / `CleanupResult` types (X1).
- reports' production `FindingSink` (`add_finding(run_id, card)`, cards in `CARD_SCHEMA`), reached through `registry.finding_sink` (X2).

All of these are reached through Protocols in `repair.ports` with fakes in `repair.testing`. Only `repair.adapters` imports `code_pulse`, and only `repair.wiring` imports `scheduler`.

## Architecture

### Module map

`services/worker/src/necromancer_worker/model/` (the only importer of `openai`):

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | `Tier`, `Purpose`, `KeyProject`, message and tool types, `ModelRequest`, `ModelResponse`, `QuotaExceeded`, `QuotaState` | R16.5 |
| `settings.py` | `ModelSettings.from_env`: model IDs, provider name, quotas, day boundary, prices | R16.2, R18.1, R18.3, R18.4 |
| `keys.py` | `select_key`: the one function that reads the two key variables | R17 |
| `ports.py` | `ModelProvider`, `ModelCallStore`, `TokenCounterStore` Protocols | R16.4, R18 |
| `testing.py` | `FakeProvider`, `MemoryModelCallStore`, `MemoryTokenCounterStore` | tests |
| `adapter.py` | `ModelAdapter.call`, `quota_state`, reserve and settle, text policy, cost | R16, R18 |
| `openai_provider.py` | `OpenAIProvider` on the `openai` SDK (Responses API) | R16.1, R16.4 |
| `pg_store.py` | Postgres stores for `model_calls` and `token_counters` | R18 |
| `facade.py` | `ModelFacade.complete_json`, `ModelFacade.complete_text`, `JsonReply`, `TextReply`, `ModelRefused`; `facade_from_env(env, role)` | R16.6, R17 |

`services/worker/src/necromancer_worker/repair/`:

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | `Signature`, `RepairError`, `CellLabel`, `FixKind`, `FixSource`, `FixStatus`, `Edit`, `FixProposal`, `Attempt`, `RepairOutcome`, `ReasonCode` | all |
| `ports.py` | `RepairStore`, `RecipeStore`, `CellSource`, `TrialRunner`, `RecoveryChecker`, `PackageVersions`, `FindingSink`, `JobVerdicts` | R1, R9, R12, R13 |
| `testing.py` | Fakes of every port | tests |
| `pg_store.py` | Postgres `RepairStore` and `RecipeStore` (own tables), `CellSource` over code-pulse's tables | R3.4, R7.4, R9.3, R13 |
| `signature.py` | Message normalisation, related package, signature | R2 |
| `recipes.py` | Load `recipes/*.yaml`, schema validation, lookup order, matching | R4.1-R4.6, R14 |
| `rewrite.py` | Apply `before`/`after` patterns as a libcst rewrite or a line replacement | R4.7 |
| `units.py` | Split a `.py` file into top-level units (functions, classes, imports, statement runs) with stable IDs | R8.7 |
| `labeling.py` | Labels for cells and `.py` units with the small model, `scientific` on doubt, relabel on source change | R3, R8.7 |
| `working_copy.py` | In-memory overlay of the run's workspace, notebook cell edits, unified diff, changed-line count | R7.2-R7.4, R9.5 |
| `protection.py` | Cell and unit protection: scientific or unlabeled cell and `.py` unit edits, moves | R8.1, R8.4-R8.7 |
| `guard.py` | Numeric-literal and operator guard on `.py` files and notebook cells | R8.2 |
| `breakage.py` | Classify an error into a breakage type | R6 |
| `rules_env.py` | Environment-only rules: missing dependency, version pin | R6.1, R6.2, R7.1 |
| `rules_code.py` | Code rules: author path, platform lock-in, cell order, CPU fallback hand-off | R6.4-R6.7 |
| `rules_data.py` | Dead data link, discontinued service, lost data | R6.3, R6.8, R12 |
| `prompt.py` | Build the repair agent prompt from allowed inputs only | R5 |
| `tools.py` | The two-tool allowlist: `edit_file`, `run_cell` | R11 |
| `agent.py` | Repair agent conversation, per-round token budget | R5, R10.2, R11 |
| `trial.py` | `try_proposal`: protection, literal guard and size check for every source, then the trial; fix status; smallest working fix | R7.2, R7.3, R8.8, R9 |
| `diagnosis.py` | Diagnosis report finding | R10.5 |
| `loop.py` | Rounds, order, limits, outcome and reason code, quota deferral | R1, R7.1, R10, R18.5, R18.8 |
| `guard_env.py` | Checks the repair process environment (allow-listed DB URLs, blob store `main` only) | R15.2, R15.5 |
| `stage.py` | `make_run_repairing(deps)` -> `run_repairing(ctx)` | R1, DC8 |
| `learning.py` | `run_recipe_learning(ctx)`: candidates, counting, promotion to `proposed`; `PayloadJobVerdicts` | R13 |
| `export.py` | Export command for `proposed` recipes to `recipes/proposed/` | R13.10 |
| `cleanup.py` | Cleanup participant `repairer` | R19 |
| `adapters.py` | Production adapters: `CodePulseTrials`, `PgCellSource`, `CodePulseImportMap`, `LinkCheckerRecovery` (over code-pulse's types and tables); `PyPiPackageVersions`; `RegistryFindingSink` with the card mapping | R5.1, R6, R9.1, R11.4, R12 |
| `wiring.py` | `wire(registry, env)`: stage `repairing`, job `recipe_learning`, cleanup participant `repairer`, all in pool `repairer` | X1 |
| `__main__.py`, `learning_main.py`, `export_main.py` | CLI entries through `core.stage.run_cli` (export uses its own argparse) | DC8 |

Repository files: `recipes/recipe.schema.json` (status `proposed` added, `rule` not part of recipes), `recipes/colab-drive-mount.yaml`, `recipes/kaggle-input-path.yaml`, `recipes/proposed/.gitkeep`, `scripts/validate_recipe.py` (folder-status rule).

### Flow of one repair stage

```mermaid
flowchart TD
  A[run_repairing] --> Q{large quota >= 90%?}
  Q -->|yes| D[deferred to next day boundary]
  Q -->|no| L[label cells]
  L --> S[signature of failing step]
  S --> R1[recipes: library, candidate, proposed]
  R1 -->|none works| R2[engine rules: env first, then code]
  R2 -->|none works| R3[repair agent: edit_file, run_cell]
  R3 -->|none works or limit| X[diagnosis, unrepairable]
  R1 & R2 & R3 --> G[protection + literal guard + diff size]
  G -->|rejected| N[rejected_scientific_cell finding]
  G -->|ok| T[TrialRunner.try_fix in sandbox]
  T -->|level completed| OK[repaired / fix_tested]
  T -->|same signature| S
  T -->|new error at later cell| S
```

## Components and interfaces

### Model adapter (`necromancer_worker.model`)

```python
class Tier(StrEnum):
    LARGE = "large"
    SMALL = "small"

class Purpose(StrEnum):
    REPAIR = "repair"
    CELL_LABELING = "cell_labeling"
    CLAIM_EXTRACTION = "claim_extraction"
    CLAIM_MAPPING = "claim_mapping"
    FIGURE_COMPARISON = "figure_comparison"
    QUALITATIVE_ASSESSMENT = "qualitative_assessment"
    ERROR_SUMMARY = "error_summary"
    REPORT_TEXT = "report_text"

TEXT_STORED_PURPOSES: frozenset[Purpose] = frozenset({Purpose.REPAIR, Purpose.CELL_LABELING})

class KeyProject(StrEnum):
    PUBLIC = "public"
    PRIVATE = "private"

@dataclass(frozen=True, slots=True)
class TextPart:
    text: str

@dataclass(frozen=True, slots=True)
class ImagePart:
    data: bytes
    media_type: str                    # image/png, image/jpeg

@dataclass(frozen=True, slots=True)
class Message:
    role: Literal["system", "user", "assistant", "tool"]
    parts: tuple[TextPart | ImagePart, ...]
    tool_call_id: str | None = None

@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: Mapping[str, JsonValue]        # JSON Schema

@dataclass(frozen=True, slots=True)
class ToolCall:
    call_id: str
    name: str
    arguments: Mapping[str, JsonValue]

@dataclass(frozen=True, slots=True)
class ModelRequest:
    purpose: Purpose
    tier: Tier
    confidential: bool | None          # None is refused (R17.4)
    run_id: str | None
    job_id: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    max_output_tokens: int = 2048
    json_schema: Mapping[str, JsonValue] | None = None   # structured output

@dataclass(frozen=True, slots=True)
class ModelResponse:
    text: str
    tool_calls: tuple[ToolCall, ...]
    input_tokens: int
    output_tokens: int
    model_id: str
    call_id: str

@dataclass(frozen=True, slots=True)
class QuotaState:
    tier: Tier
    key_project: KeyProject
    used: int
    quota: int
    resets_at: datetime
    @property
    def fraction(self) -> float: ...

class ModelError(Exception): ...           # provider failure after its retries
class QuotaExceeded(ModelError): ...       # R18.6, carries QuotaState
class KeyUnavailable(ModelError): ...      # private key unset or rejected; never falls back
class ModelConfigError(Exception): ...     # unset OPENAI_MODEL_* (R16.2)
```

```python
@dataclass(frozen=True)
class ModelSettings:
    provider: str                       # MODEL_PROVIDER, default "openai"
    model_large: str                    # OPENAI_MODEL_REPAIR (required)
    model_small: str                    # OPENAI_MODEL_EXTRACT (required)
    quotas: Mapping[tuple[Tier, KeyProject], int]
    day_boundary: time                  # MODEL_DAY_BOUNDARY_UTC, default 00:00
    prices: Mapping[str, tuple[Decimal, Decimal]]   # MODEL_PRICES_JSON: {model_id: [in, out] per 1M}
    request_timeout_s: float            # MODEL_REQUEST_TIMEOUT_S, default 120
    max_retries: int                    # MODEL_MAX_RETRIES, default 2
    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ModelSettings": ...

def select_key(confidential: bool | None, env: Mapping[str, str]) -> tuple[KeyProject, Secret]: ...
```

`select_key` is the only code that names `OPENAI_API_KEY_PUBLIC` or `OPENAI_API_KEY_PRIVATE`. It raises `KeyUnavailable` when the confidential flag is `None`, or when `confidential` is true and the private key is empty. It never returns the public key for `confidential=True`. Both returned values are `Secret`s, so their `repr` and `str` are masked. `ModelAdapter` also calls `core.logging.register_secret_values` with them.

```python
class ModelProvider(Protocol):
    name: str
    def complete(self, request: ModelRequest, *, model_id: str, api_key: Secret,
                 timeout_s: float, max_retries: int) -> ProviderResult: ...
    # ProviderResult(text, tool_calls, input_tokens, output_tokens); raises ModelError,
    # KeyUnavailable on 401/403 for the private project

class ModelCallStore(Protocol):
    def record(self, row: ModelCallRow) -> None: ...
    def run_totals(self, run_id: str) -> RunTotals: ...         # tokens, cost (R18.2)

class TokenCounterStore(Protocol):
    def reserve(self, day: date, tier: Tier, project: KeyProject, tokens: int, quota: int) -> bool: ...
    def settle(self, day: date, tier: Tier, project: KeyProject, reserved: int, actual: int) -> None: ...
    def used(self, day: date, tier: Tier, project: KeyProject) -> int: ...

class ModelAdapter:
    def __init__(self, settings: ModelSettings, providers: Mapping[str, ModelProvider],
                 calls: ModelCallStore, counters: TokenCounterStore, clock: Clock,
                 env: Mapping[str, str] | None = None) -> None: ...
    def call(self, request: ModelRequest) -> ModelResponse: ...
    def quota_state(self, tier: Tier, confidential: bool) -> QuotaState: ...
    def next_day_boundary(self) -> datetime: ...
```

`call` works in this order:
1. Choose the key (`select_key`), the model ID from the tier, and the provider from `settings.provider`.
2. Estimate the cost of the call: input characters divided by 4, plus `max_output_tokens`.
3. Reserve that estimate atomically. The reservation succeeds only if `used + reserved + estimate <= quota`, also for the first call of a day (the insert branch checks `estimate <= quota`); otherwise it raises `QuotaExceeded` without sending anything (R18.6).
4. Call the provider.
5. Settle the reservation to the actual tokens.
6. Write one `model_calls` row. Prompt and response text are stored only for `TEXT_STORED_PURPOSES` (R18.7); for every other purpose those columns are `NULL`. Cost comes from `prices`, or stays empty when no price is set (R18.1).

If the provider call fails, the reservation is released. The adapter imports nothing from `repair` or `verifier` (R15.4).

`OpenAIProvider` builds one `openai.OpenAI(api_key=..., timeout=..., max_retries=...)` client per call and calls `client.responses.create(model=..., input=..., tools=..., max_output_tokens=...)`. It maps `usage.input_tokens` and `usage.output_tokens` and `function_call` output items to `ToolCall`. The SDK's own retries handle connection errors, 429 and 5xx with exponential backoff. 401 and 403 raise `KeyUnavailable` and are not retried. Tests inject `http_client=httpx.Client(transport=httpx.MockTransport(...))`.

### Model facade (`necromancer_worker.model.facade`)

```python
ModelTierName = Literal["extract", "repair"]          # extract -> Tier.SMALL, repair -> Tier.LARGE

@dataclass(frozen=True, slots=True)
class Prompt:
    system: str
    user: str
    images: tuple[ImagePart, ...] = ()
    max_output_tokens: int = 2048

@dataclass(frozen=True, slots=True)
class JsonReply:
    data: JsonValue; input_tokens: int; output_tokens: int

@dataclass(frozen=True, slots=True)
class TextReply:
    text: str; input_tokens: int; output_tokens: int

@dataclass(frozen=True, slots=True)
class ModelRefused:
    reason: Literal["quota_deferred", "key_unavailable", "provider_error", "invalid_json"]

class ModelFacade:
    def __init__(self, adapter: ModelAdapter) -> None: ...
    def complete_json(self, ctx: StageContext, purpose: Purpose, schema: Mapping[str, JsonValue],
                      prompt: Prompt, *, tier: ModelTierName = "extract") -> JsonReply | ModelRefused: ...
    def complete_text(self, ctx: StageContext, purpose: Purpose, prompt: Prompt,
                      *, tier: ModelTierName = "extract") -> TextReply | ModelRefused: ...

def facade_from_env(env: Mapping[str, str], role: DbRole) -> ModelFacade: ...
```

Both methods build one `ModelRequest` with `job_id = ctx.job_id`, `run_id = ctx.run_id or None` and `confidential = ctx.confidential`, exactly as the context holds them; no parameter lets a caller pass another flag (R16.6, R17, X3). Error mapping: `QuotaExceeded` -> `quota_deferred`, `KeyUnavailable` -> `key_unavailable`, other `ModelError` -> `provider_error`, a reply that does not parse as JSON or fails `schema` -> `invalid_json`. `facade_from_env` builds the adapter with `OpenAIProvider` and the Postgres model stores on `core.db.connect(role)`, so the verifier pool records calls as `necro_verifier` and reports as `necro_reporter`. Verifier's `ModelPort` and reports' `TextModelPort` are these two methods.

### Ports (`repair.ports`)

```python
class CellSource(Protocol):            # code-pulse tables, read-only
    def cells(self, run_id: str) -> Sequence[RepairCell]: ...          # id, notebook path, index, source
    def failing(self, run_id: str) -> FailingStep: ...                  # cell id or install step, error type,
                                                                        # masked message and traceback, level
    def environment(self, run_id: str) -> EnvironmentInfo: ...         # python versions, platform, install path,
                                                                        # packages, install log excerpt, cutoff

class TrialRunner(Protocol):           # code-pulse R18, implemented by adapters.CodePulseTrials
    def try_fix(self, run_id: str, fix: FixBundle) -> TrialResult: ...
    def run_cell(self, run_id: str, fix: FixBundle, cell_id: str) -> CellOutcome: ...
    def request_predownload(self, run_id: str, artifact_id: str) -> PredownloadOutcome: ...

class RecoveryChecker(Protocol):       # link-pulse R10 through the registered LinkChecker
    def check_and_recover(self, artifact: ArtifactRef, run_id: str, *,
                          force_fresh: bool = False) -> RecoveryResult: ...
    # RecoveryResult: state, overall_recovery, lost, address, recovery_source, recovery_ref
    def artifact_for_url(self, paper_id: str, url: str) -> ArtifactRef | None: ...

class ImportMap(Protocol):             # code-pulse's import-to-package table
    def package_for(self, module: str) -> str | None: ...

class PackageVersions(Protocol):       # PyPI JSON API through core.http.HttpClient
    def releases(self, name: str) -> Sequence[Release] | Unavailable: ...   # version, upload time

class FindingSink(Protocol):           # reports-owned findings table, via registry.finding_sink
    def write(self, finding: RepairFinding) -> None: ...

class RecipeStore(Protocol):
    def upsert_shipped(self, recipes: Sequence[Recipe]) -> None: ...
    def lookup(self, signature: Signature) -> Sequence[Recipe]: ...   # library first, then candidate, proposed
    def get(self, recipe_id: str) -> Recipe | None: ...
    def create_candidate(self, recipe: Recipe) -> None: ...
    def record_use(self, use: RecipeUse) -> None: ...
    def count_verified(self, recipe_id: str, run_id: str, paper_id: str) -> int: ...  # distinct papers
    def set_status(self, recipe_id: str, status: RecipeStatus) -> None: ...
    def proposed(self) -> Sequence[Recipe]: ...

class RepairStore(Protocol):
    def labels(self, run_id: str) -> Mapping[str, CellLabelRow]: ...
    def put_label(self, run_id: str, row: CellLabelRow) -> None: ...
    def add_attempt(self, attempt: Attempt) -> str: ...
    def set_fix_status(self, attempt_id: str, status: FixStatus, *, execution_id: str | None,
                       reason: str | None) -> None: ...
    def attempts(self, run_id: str) -> Sequence[Attempt]: ...
    def start_run(self, run_id: str, started_at: datetime) -> RepairRunRow: ...
    def finish_run(self, run_id: str, outcome: RepairOutcome) -> None: ...
    def learning_state(self, run_id: str) -> LearningState | None: ...
    def set_learning_state(self, run_id: str, state: LearningState) -> None: ...
    def delete_run_records(self, run_id: str) -> int: ...

class JobVerdicts(Protocol):           # what recipe_learning needs to know about the closed run
    def run_closure(self, ctx: StageContext) -> RunClosure: ...
    # run_id, paper_id, final_attempt, reached_verifying, confidential
```

`learning.PayloadJobVerdicts` is the production `JobVerdicts`: it reads `run_id`, `paper_id`, `final_attempt`, `reached_verifying` and `confidential` from `ctx.payload` (the payload scheduler-events writes, X13) and sets `confidential = payload["confidential"] or ctx.confidential`. A missing or mistyped key raises, and the job fails instead of guessing. The repairer needs no grant on `runs`.

Fix statuses after `verifying` are read from `repair_attempts.fix_status`. The verifier sets that column itself through a column grant (Data model), so the repairer never reads verifier tables.

### Signature (`repair.signature`)

```python
PLACEHOLDERS = ("<path>", "<user>", "<line>", "<addr>", "<id>", "<tmp>", "<uuid>", "<hash>", "<num>")

def normalize_message(message: str) -> str: ...
def related_package(error: FailingStep, working_copy_root: str) -> str: ...
def build_signature(error: FailingStep, env: EnvironmentInfo) -> tuple[Signature, str | None]: ...
# returns the signature and the package version stored next to it (R2.4)
```

Substitutions run in a fixed order, each a compiled regex:
1. UUIDs.
2. Hex hashes of 7 or more characters, and `0x...` addresses.
3. Absolute and home paths, POSIX and Windows. A path inside quotes keeps its quotes.
4. Temp names (`tmp*`, `/tmp/...`).
5. `line N`.
6. `object at <addr>` and `id=N`.
7. Remaining numeric literals.

Placeholders contain no digits, path separators or hex runs, so a second pass changes nothing (idempotence, R2.5). Names made of identifier characters are kept.

### Recipes (`repair.recipes`, `repair.rewrite`)

```python
class RecipeStatus(StrEnum):
    CANDIDATE = "candidate"
    PROPOSED = "proposed"
    LIBRARY = "library"

def load_shipped(recipes_dir: Path, schema_path: Path) -> LoadResult: ...
# recipes_dir/*.yaml only (never recipes_dir/proposed/); each validated with jsonschema
# Draft202012Validator; status must be "library"; failures logged and skipped (R14.2, R14.7, R14.9)
def matches(recipe: Recipe, sig: Signature, version: str | None) -> bool: ...
def order(recipes: Sequence[Recipe]) -> list[Recipe]: ...   # library, candidate, proposed; env kinds first
def apply_recipe(recipe: Recipe, wc: WorkingCopy, target: FailingStep) -> FixProposal | None: ...
def to_yaml(recipe: Recipe) -> str: ...
def from_yaml(text: str) -> Recipe: ...
```

`rewrite.apply_pattern(source, before, after) -> str | None` parses `before` and `after` as Python expressions or statements with metavariables (`$x`). It matches `before` with libcst against the cell or file. It replaces only the matched nodes, keeping comments and the formatting of everything else, and returns `None` when nothing matches (R4.7). For dependency files it does an exact line replacement. The recipe module contains no literal except schema keys (R14.5). The test scans it with `ast`.

### Cell labeling (`repair.labeling`)

```python
def label_cells(run_id: str, cells: Sequence[RepairCell], store: RepairStore,
                adapter: ModelAdapter, ctx: StageContext) -> Mapping[str, CellLabel]: ...
```

Each cell whose stored source hash is missing or different gets one small-model call (`Purpose.CELL_LABELING`, `Tier.SMALL`). The call sends only the cell source, its index and the label definitions, and asks for structured output `{"label": "plumbing" | "scientific"}`. Any `ModelError`, invalid JSON or other value gives `scientific` (R3.3). A `QuotaExceeded` during labeling also gives `scientific` for that cell, so protection never weakens.

`.py` files are labeled the same way, per unit (R8.7). `units.split(path, source) -> Sequence[PyUnit]` uses libcst to cut a module into top-level units: each import statement, each function, each class, and each run of other consecutive module-level statements. A unit's ID is `<path>::<kind>:<name>` for functions and classes and `<path>::<kind>:<ordinal>` for imports and statement runs, and its hash is the hash of its source; a changed source therefore always gets a new label before use (R3.5). Import units are `plumbing` without a model call; every other unit is labeled like a cell and stored in `cell_labels` under its unit ID. `label_units(path, ...)` runs when a proposal first edits that file, before the proposal is checked.

### Working copy, protection and guards

```python
class WorkingCopy:                     # overlay over the read-only snapshot listing from CellSource
    def edit_cell(self, cell_id: str, new_source: str) -> None: ...
    def edit_file(self, path: str, old: str, new: str) -> None: ...
    def move_cell(self, cell_id: str, new_index: int) -> None: ...
    def set_dependencies(self, text: str, file: str) -> None: ...
    def bundle(self) -> FixBundle: ...            # changed files {path: text}, dependency list
    def diff(self) -> str: ...                    # unified diff vs. the state before the round
    def changed_lines(self) -> int: ...

def label_of(unit_id: str, source_hash: str, labels: Mapping[str, CellLabelRow]) -> CellLabel: ...
# the stored label when its hash equals source_hash, else SCIENTIFIC (R8.6)
def check_protection(before: Sequence[RepairCell], after: Sequence[RepairCell],
                     labels: Mapping[str, CellLabelRow]) -> ProtectionResult: ...
# rejects: any scientific or unlabeled cell whose source changed, was deleted, or whose order
# relative to other scientific cells changed; new code inserted into such a cell (R8.1, R8.5, R8.6)
def check_py_protection(path: str, before: str, after: str,
                        labels: Mapping[str, CellLabelRow]) -> ProtectionResult: ...
# splits both versions with units.split; rejects when a changed, deleted or newly inserted line
# lies inside a scientific or unlabeled non-import unit of the old version (R8.6, R8.7);
# new import statements and edits inside plumbing units pass
def check_literals(path: str, before: str, after: str) -> GuardResult: ...
# token-level diff with tokenize; rejects added, removed or changed NUMBER tokens and
# arithmetic or comparison OP tokens outside import lines, path strings, device strings
# ("cpu", "cuda", "cuda:N", "mps") and dependency files (R8.2); runs on .py files and cells
def check_proposal(proposal: FixProposal, wc: WorkingCopy,
                   labels: Mapping[str, CellLabelRow]) -> ProtectionResult: ...
# applies the proposal to a scratch copy of the working copy and runs check_protection,
# check_py_protection for every edited .py file and check_literals for every edited file
```

`check_proposal` is the single gate. `trial.try_proposal` calls it for every proposal from every source (`recipe`, `rule`, `model`), before the proposal is applied to the working copy and before any trial (R8.8, X15). The agent's `edit_file` tool calls it as well, so the model gets an immediate refusal. A rejected proposal is recorded as an attempt with `rejected_scientific_cell` and its reason, and it never reaches the trial runner. The overlay therefore never contains a scientific change, which is the invariant R8.4. Dependency-file edits (version pins, added packages) pass `check_py_protection` by construction because they are not `.py` files.

### Breakage rules

```python
class BreakageKind(StrEnum):
    PACKAGE_VERSION = "package-version"; MISSING_DEPENDENCY = "missing-dependency"
    DEAD_DATA_LINK = "dead-data-link"; AUTHOR_PATH = "author-path"
    PLATFORM_LOCK_IN = "platform-lock-in"; CELL_ORDER = "cell-order"
    HARDWARE = "hardware-fallback"; EXTERNAL_SERVICE = "external-service"
    INSTALL = "install"; UNKNOWN = "unknown"

def classify(step: FailingStep, sig: Signature, cells: Sequence[RepairCell]) -> BreakageKind: ...
def env_rules(kind, step, env, versions: PackageVersions, imports: ImportMap) -> list[FixProposal]: ...
def code_rules(kind, step, wc: WorkingCopy, data_files: Sequence[str]) -> list[FixProposal]: ...
def data_rules(kind, step, ctx, recovery: RecoveryChecker, trials: TrialRunner) -> DataDecision: ...
```

- Missing dependency: the package from the import-to-package table goes into the dependency list (install path `repaired` is set by code-pulse).
- Package version: pins no newer than the cutoff, newest first. If none installs, the oldest release after the cutoff whose trial removes the signature, tried in ascending order and bounded by the round limit (R6.1).
- Author path: matched by file name, longest path-suffix match, ties go to diagnosis (R6.4).
- Platform lock-in: the shipped recipes first; the rule handles `google.colab` imports and `/kaggle/input/<x>` with the run's data directory (R6.5).
- Cell order: a stable topological reorder of plumbing cells only (R6.6).
- Hardware: no rule. CPU fallback goes to the agent with a hint, since a correct fallback depends on the code (R6.7).
- Dead data link: `check_and_recover`, then `request_predownload` on `recovered`; `lost` gives `data_missing`/`data_unavailable`; any `could_not_check` gives `network_external` (R6.3, R12).
- External service: `dead` gives `unrepairable`/`external_service_discontinued` (R6.8).

Every rule fix is stored with source `rule` (R7.5).

### Repair agent (`repair.prompt`, `repair.tools`, `repair.agent`)

```python
def build_prompt(step: FailingStep, cells: Sequence[RepairCell], deps: Sequence[str],
                 labels: Mapping[str, CellLabel], env: EnvironmentInfo,
                 attempts: Sequence[Attempt]) -> tuple[Message, ...]: ...

TOOLS: tuple[ToolSpec, ToolSpec]       # edit_file, run_cell

def execute_tool(call: ToolCall, wc: WorkingCopy, labels, trials: TrialRunner,
                 run_id: str) -> ToolOutcome: ...

def run_agent_round(ctx: StageContext, adapter: ModelAdapter, state: RoundState,
                    budget_tokens: int, max_turns: int) -> AgentRoundResult: ...
```

- `build_prompt` takes only typed values and has no parameter through which paper text, claims, outputs or report content could enter (R5.1, R5.2):
  - `RepairCell` has no output field.
  - `FailingStep` carries the masked message and traceback from `cell_runs`, never cell outputs.
- Repository text goes inside a `<repository_data>` block. The system message states that this block is data and never instructions (R5.3).
- `edit_file(path, old, new, cell_id?)`: `cell_id` is required for `.ipynb`. Only code and dependency files inside the working copy are allowed. Anything else is refused, as is any path under the data directory (R11.2, R11.3).
- `run_cell(cell_id)` executes through `TrialRunner.run_cell` with the current bundle. It returns only that cell's status, duration, masked error and a truncated stdout excerpt from this execution (R11.4).
- Any other tool name is refused and recorded on the attempt (R11.1). Free text is stored as the explanation (R5.5).
- Before each turn `run_agent_round` checks the per-round budget: it estimates the next call and stops if `used + estimate > budget` (R10.2). It also stops after `REPAIR_MAX_AGENT_TURNS` (default 8, proposal) turns.

### Trial, loop and stage

```python
def try_proposal(run_id: str, proposal: FixProposal, wc: WorkingCopy,
                 labels: Mapping[str, CellLabelRow], trials: TrialRunner,
                 store: RepairStore, settings: RepairSettings) -> Attempt: ...
def run_loop(ctx: StageContext, deps: RepairDeps) -> RepairOutcome: ...
def make_run_repairing(deps: RepairDeps) -> Callable[[StageContext], StageResult]: ...
```

- `try_proposal(run_id, proposal, wc, labels, trials, store, settings)`:
  1. Runs `protection.check_proposal` (cell and unit protection, literal guard) for every source. A rejection is stored as an attempt with `rejected_scientific_cell` and its reason, and nothing is tried (R8.1, R8.2, R8.8).
  2. Checks the diff size (`REPAIR_MAX_CHANGED_LINES`, default 30). An oversized diff is rejected untried with reason `diff too large`.
  3. Applies the proposal to the working copy (agent edits are already there through `edit_file` and are checked again in step 1 as one proposal) and writes the attempt.
  4. Calls `try_fix`.
  5. Sets `works_in_sandbox` when the previously failing cell or step ran without the same signature, and stores the execution ID. Otherwise it sets `failed_in_sandbox` (R9.1, R9.2). A failed trial's edits are rolled back from the working copy.
- `run_loop`:
  - Before starting, it checks `adapter.quota_state(Tier.LARGE, ctx.confidential).fraction >= 0.9`. If so, it returns `deferred` with `not_before = adapter.next_day_boundary()` (R18.5).
  - Rounds are limited to `REPAIR_MAX_ROUNDS` (default 5) and time to `REPAIR_TOTAL_TIME_S` (default 1800) (R10).
  - Once 90% is crossed mid-run, the current round finishes and no new round starts (R18.8).
  - A trial that completes the requested level gives "repaired"/`fix_tested`.
  - If `works_in_sandbox` is followed by a new error at a later cell, the next round starts with that error (R1.3).
  - A lost-data decision from `rules_data` ends the loop at once with `data_missing`/`data_unavailable`; no later round runs, so nothing can turn it into "repaired" (R12.5, necro-rules rule 6).
- Outcome mapping to `StageResult` (R1.5-R1.10):

| RepairOutcome | StageResult |
| --- | --- |
| repaired | `outcome="repaired", reason_code="fix_tested"` |
| limit hit | `outcome="unrepairable", reason_code="limits_reached"` + diagnosis |
| only a scientific change remains | `outcome="unrepairable", reason_code="scientific_change_needed"` |
| discontinued service | `outcome="unrepairable", reason_code="external_service_discontinued"` |
| install never succeeds | `outcome="unrepairable", reason_code="environment_not_installable"` |
| lost data | `outcome="data_missing", reason_code="data_unavailable"` |
| `could_not_check` / provider down / index down | `outcome="failed", error_class=network_external` |
| gate, blobstore or database down | `outcome="failed", error_class=infrastructure` |
| quota at 90% before start | `outcome="deferred", details={"not_before": ..., "reason": "quota_deferred"}` |

`fix_rejected` is never written here; it follows the verifier's cheat check (scheduler-events decides).

`__main__.py` calls `guard_env.check(os.environ)` and then `run_cli("repairing", make_run_repairing(build_deps(os.environ)))`; `wiring.wire` runs the same guard before it registers anything, so a repairer-pool worker with a wrong environment refuses to start. The guard is an allow-list and refuses to start when the environment holds any of these (R15.2, R15.5, X4):
- `SUPABASE_SERVICE_ROLE_KEY`, or a DSN in an allowed variable whose user is `postgres`, `supabase_admin` or not the variable's own role;
- any `NECRO_DB_URL_*` other than `NECRO_DB_URL_REPAIRER`, `NECRO_DB_URL_CODE_PULSE` and `NECRO_DB_URL_LINK_PULSE`;
- `NECRO_BLOB_STORES` with any value other than exactly `main`;
- any `NECRO_BLOB_<X>_*` variable whose `<X>` is not `MAIN`.

Because the guard names only the allowed stores, `guard_env.py` contains no other store name, and the static scan of `repair/` needs no exemption.

### Learning, export and cleanup

```python
def run_recipe_learning(ctx: StageContext) -> StageResult: ...
def export_proposed(store: RecipeStore, out_dir: Path) -> list[Path]: ...
def cleanup_confidential_run(run_id: str, deps: CleanupDeps) -> int: ...
def make_participant(deps: CleanupDeps) -> Callable[[CleanupTarget], CleanupResult]: ...
```

`run_recipe_learning` is called with `ctx.stage = "reported"`, which scheduler-events' executor sets for this job (X13): the run is closed, and core's `StageName` has no job-kind value. It reads `PayloadJobVerdicts.run_closure(ctx)` (R13.11):
- A run that never reached `verifying`, or a confidential run, changes no recipe and records `done` (R13.5, R13.9).
- Otherwise every `works_in_sandbox` attempt whose status the verifier left unchanged (not `rejected_target_constant`) does one of two things:
  - A model fix with no recipe for its signature becomes a `candidate`, after the paper-value filter: no numeric literal except version specifiers, and no path, URL or file name from the working copy (R13.1, R13.2).
  - A recipe fix gets a `recipe_uses` row. Its `verified_count` rises by one, once per run.

A candidate that worked on `REPAIR_PROMOTE_PAPERS` (default 3) distinct papers becomes `proposed` (R13.4). The job state is `done`. When the work raises and the payload says `final_attempt`, the handler records `failed` (terminal) and returns `failed`; without `final_attempt` it records nothing and returns `failed` so scheduler-events retries (R13.8). `export_main.py` (`python -m necromancer_worker.repair.export_main --out recipes/proposed`) writes each `proposed` recipe as `<id>.yaml`. It refuses any output directory other than one named `proposed`, so it never writes `recipes/*.yaml` and never runs git (R13.10).

`make_participant(deps) -> Callable[[CleanupTarget], CleanupResult]` is the cleanup participant `repairer`, registered in pool `repairer`. When `target.confidential` (the run's flag) is true, it calls `cleanup_confidential_run(target.run_id, deps)`, which deletes every `repair_attempts`, `cell_labels`, `repair_runs` and `recipe_uses` row of the run and its fix bundles under `runs/<run_id>/repair/` in blob store `main`, without consulting any per-row value (X7). It sets `prompt_text` and `response_text` to NULL on the run's `model_calls` rows and keeps tokens and cost. A non-confidential target deletes nothing and returns zero rows with note `not_confidential`. A failure keeps `deletion_state = pending` and re-raises for the job's backoff (R19).

### Adapters and wiring (`repair.adapters`, `repair.wiring`)

Production implementations of the ports that reach other specs (X1):

| Port | Implementation |
| --- | --- |
| `TrialRunner` | `CodePulseTrials`: calls `code_pulse.repair_service.try_fix`, `run_cell(run_id, fix, cell_id, deps)`, `request_predownload` with code-pulse's `TrialDeps` (connects as `necro_code_pulse`) |
| `CellSource` | `PgCellSource`: read-only queries on `engine.cells`, `engine.cell_runs` (masked error type, message and traceback, never output keys) and `engine.environments` as `necro_repairer`; `environment()` through `repair_service.environment_info` |
| `ImportMap` | `CodePulseImportMap`: code-pulse's `import_to_package.json` through code-pulse's loader |
| `RecoveryChecker` | `LinkCheckerRecovery`: `artifact_for_url` reads `public.artifacts` as `necro_code_pulse` (resolver's grant) and returns a `code_pulse.types.Artifact`; `check_and_recover` calls the `LinkChecker` built from the factory link-pulse registered and maps `LinkResult` to `RecoveryResult` (incl. `recovery_ref`) |
| `PackageVersions` | `PyPiPackageVersions`: `GET https://pypi.org/pypi/<name>/json` through `core.http` (timeout, rate limit, backoff on network errors, 24 h cache); releases with their earliest file `upload_time`; `Unavailable` passes through |
| `FindingSink` | `RegistryFindingSink`: maps a `RepairFinding` to a `CARD_SCHEMA` card (`what_broke`, `why`, `evidence{excerpt, log_location}`, `before`, `after`, `fix_status`, `class`, `priority`, `stage = repairing`, `run_id`; `scientific` cards carry "needs the author's attention" and no `after`) and calls `registry.get_finding_sink(DbRole.REPAIRER).add_finding(run_id, card)`, resolved on every call; `RegistryError` (when unset) maps to `FindingSinkMissing`, which the stage reports as `failed`/`infrastructure` |
| `JobVerdicts` | `learning.PayloadJobVerdicts` (job payload, no database) |

```python
def build_deps(env: Mapping[str, str], registry: Registry | None) -> RepairDeps: ...
def wire(registry: Registry, env: Mapping[str, str]) -> None: ...
```

`wire` runs `guard_env.check(env)`, builds `RepairDeps` once (model adapter as `necro_repairer`, the Postgres repair stores, the adapters above) and registers:
- `make_run_repairing(deps)` for stage `repairing`, pool `repairer`;
- `run_recipe_learning` (bound to its deps) for job kind `recipe_learning`, pool `repairer`;
- `make_participant(...)` as cleanup participant `repairer`, pool `repairer`.

scheduler-events' `load_wiring` wires `link_pulse` before `repair`, so the link-checker factory exists when `wire` runs; `LinkCheckerRecovery` still resolves it at call time and fails with `infrastructure` when it is missing.

## Data model

Two migrations, both owned by repair-loop. They reference only worker-foundation's roles and schema `engine`, have no foreign keys to other specs' tables, and so apply in any order relative to code-pulse, scheduler-events and link-pulse; their timestamps (`20261204040000`, `20261204040100`) sort before scheduler-events' and link-pulse's, which is fine for that reason. Every table is in schema `engine`, which the Supabase API does not expose; trigger functions also live in `engine`, and each migration revokes `execute` on them from `public`, `anon` and `authenticated` (X10).

`supabase/migrations/20261204040000_repair-loop_model_calls.sql`:

| Table | Columns (type) |
| --- | --- |
| `engine.model_calls` | `id uuid pk`, `run_id uuid null`, `job_id text`, `purpose text check in (8 Purpose values)`, `tier text check in (large, small)`, `model_id text`, `key_project text check in (public, private)`, `input_tokens int`, `output_tokens int`, `cost numeric(12,6) null`, `prompt_text text null`, `response_text text null`, `created_at timestamptz`; `CHECK (purpose IN ('repair','cell_labeling') OR (prompt_text IS NULL AND response_text IS NULL))` |
| `engine.token_counters` | `day date`, `tier text`, `key_project text`, `used bigint default 0`, `reserved bigint default 0`; pk (`day`, `tier`, `key_project`) |

Grants:
- `necro_repairer`: SELECT, INSERT and UPDATE(`prompt_text`, `response_text`) on `model_calls`; all on `token_counters`.
- `necro_verifier`, `necro_reporter`: column INSERT on `model_calls` for every column except `prompt_text` and `response_text` (X10); column SELECT without the text columns; SELECT, INSERT and UPDATE on `token_counters`.
- `necro_scheduler`: column SELECT on `model_calls` without the text columns (run cost totals).

Because of the check constraint, rows of other purposes hold no text at all, so the repairer cannot read verifier or reporter text (R15.6). Because the verifier and reporter cannot insert the text columns, neither can plant text in a `repair` or `cell_labeling` row that the repairer reads (R15.7).

`supabase/migrations/20261204040100_repair-loop_repair_tables.sql`:

| Table | Columns (type) |
| --- | --- |
| `engine.recipes` | `id text pk`, `sig_exception text`, `sig_message text`, `sig_package text`, `versions text null`, `fix_kind text`, `description text`, `before text null`, `after text null`, `verified_count int default 0`, `status text check in (candidate, proposed, library)`, `origin text check in (shipped, learned)`, `created_at`, `updated_at timestamptz`; `CHECK (origin = 'shipped' OR status <> 'library')` |
| `engine.recipe_uses` | `recipe_id text`, `run_id uuid`, `paper_id uuid`, `result text check in (works_in_sandbox, failed_in_sandbox)`, `counted boolean`; pk (`recipe_id`, `run_id`) |
| `engine.cell_labels` | `run_id uuid`, `cell_id text`, `source_hash text`, `label text check in (plumbing, scientific)`, `model_id text`, `labeled_at timestamptz`; pk (`run_id`, `cell_id`) |
| `engine.repair_runs` | `run_id uuid pk`, `started_at`, `ended_at timestamptz`, `rounds_used int`, `outcome text`, `reason_code text`, `limit_hit text null`, `deletion_state text check in (none, pending, done)`, `deleted_at timestamptz` |
| `engine.repair_attempts` | `id uuid pk`, `run_id uuid`, `round int`, `sig_exception`, `sig_message`, `sig_package text`, `package_version text null`, `source text check in (recipe, rule, model)`, `recipe_id text null`, `fix_kind text`, `diff text`, `changed_lines int`, `bundle_key text` (blob key in `main`), `fix_status text null check in (works_in_sandbox, failed_in_sandbox, rejected_scientific_cell, rejected_target_constant)`, `reject_reason text null`, `execution_id uuid null`, `refused_tool_calls jsonb`, `tokens int`, `explanation text`, `created_at timestamptz`; `CHECK (fix_status IS DISTINCT FROM 'works_in_sandbox' OR execution_id IS NOT NULL)` (R9.3) |
| `engine.recipe_learning_runs` | `run_id uuid pk`, `state text check in (pending, done, failed)`, `finished_at timestamptz` |

Grants:
- `necro_repairer`: SELECT, INSERT and DELETE on all six tables; UPDATE on all of them except that on `recipes` the column UPDATE grant leaves out `origin` and `id`.
- `necro_verifier`: SELECT on `repair_attempts` (diffs for the cheat check) and UPDATE(`fix_status`, `reject_reason`) on `repair_attempts`.
- `necro_reporter`: SELECT on all six.
- `necro_scheduler`: SELECT on `repair_runs` and `recipe_learning_runs`.

Triggers:
- `engine.recipes_origin_immutable()` (`BEFORE UPDATE` on `recipes`) raises when `NEW.origin IS DISTINCT FROM OLD.origin`, for every role (R13.12).
- `engine.repair_attempts_verifier_guard()` (`BEFORE UPDATE` on `repair_attempts`) applies when `current_user = 'necro_verifier'`: it raises unless `OLD.fix_status = 'works_in_sandbox'`, `NEW.fix_status = 'rejected_target_constant'` and `NEW.reject_reason = 'rejected_target_constant'` (R15.8, X10). The fixed string gives the repairer no file, line or claim to learn from; the verifier's own finding carries those details.

The `origin = shipped` rule plus the immutable `origin` keep the engine from ever setting `library` (R13.4, R13.12). Fix bundles are stored in blob store `main` under `runs/<run_id>/repair/<attempt_id>.json` and deleted by cleanup; code-pulse's own deletion prefix no longer covers them (X8).

Repository file changes: `recipes/recipe.schema.json` gets `status` enum `["candidate", "proposed", "library"]`. `scripts/validate_recipe.py` accepts only `library` in `recipes/*.yaml` and only `proposed` in `recipes/proposed/*.yaml` (R14.8, R14.9).

## Error handling

| Situation | Behaviour |
| --- | --- |
| Model provider network error, 429, 5xx | SDK retries (`MODEL_MAX_RETRIES`), then `ModelError` → stage `failed`/`network_external` |
| Private key empty or rejected | `KeyUnavailable`, never a public-key retry; stage `failed`/`infrastructure` with detail `private_key_unavailable` |
| Call over the daily quota | `QuotaExceeded` unsent; in the agent the round ends; before a new repair `deferred` |
| Label call fails | label `scientific` |
| Trial runner reports `network_external` / `infrastructure` | the stage returns the same class; no fix status written |
| Recovery `could_not_check` | `failed`/`network_external`, never `data_missing` |
| Recipe file invalid | skipped and logged with file name and error |
| Learning or cleanup DB error | exception → job retry with backoff (scheduler-events) |

Settings (repair: `env_*` helpers in `repair/settings.py`): `REPAIR_MAX_ROUNDS` 5, `REPAIR_ROUND_TOKEN_BUDGET` 20000, `REPAIR_TOTAL_TIME_S` 1800, `REPAIR_MAX_CHANGED_LINES` 30, `REPAIR_MAX_AGENT_TURNS` 8, `REPAIR_PROMOTE_PAPERS` 3, `REPAIR_RECIPES_DIR` (default repo `recipes`).

Settings (model): `MODEL_PROVIDER` openai, `OPENAI_MODEL_REPAIR`, `OPENAI_MODEL_EXTRACT`, `OPENAI_API_KEY_PUBLIC`, `OPENAI_API_KEY_PRIVATE`, `MODEL_QUOTA_LARGE_PUBLIC` 250000, `MODEL_QUOTA_SMALL_PUBLIC` 2500000, `MODEL_QUOTA_LARGE_PRIVATE` 250000, `MODEL_QUOTA_SMALL_PRIVATE` 2500000, `MODEL_DAY_BOUNDARY_UTC` 00:00, `MODEL_PRICES_JSON` empty, `MODEL_REQUEST_TIMEOUT_S` 120, `MODEL_MAX_RETRIES` 2. Step 1 adds all of them to `.env.example`.

## Testing strategy

- Fakes: `FakeProvider` (scripted responses and tool calls, records every request and the key project), in-memory model stores, and `repair.testing`'s `FakeCellSource`, `FakeTrialRunner` (scripted per-bundle results), `FakeRecoveryChecker`, `FakePackageVersions`, `FakeImportMap`, `FakeFindingSink`, `MemoryRepairStore`, `MemoryRecipeStore` and `FakeJobVerdicts`. `core.clock.FakeClock` is used for limits and day boundaries.
- Property-based (Hypothesis):
  - cell protection: generated notebooks with random labels (including missing ones), random edits and random moves; every accepted change leaves scientific and unlabeled sources and their relative order unchanged (R8); generated `.py` files with labeled units, where edits inside scientific units (also identifier-only changes) are rejected and import edits pass (R8.7);
  - every proposal source: a recipe, a rule and a model proposal touching a scientific cell are all rejected before any trial call (R8.8);
  - rule 6 in the loop: generated round sequences with a lost-data decision anywhere end `data_missing`, never "repaired" (R12.5);
  - the facade passes `confidential` through unchanged (R16.6);
  - no target numbers in prompts: synthetic cells, outputs, paper text, claims and claim results carry generated marker values; no marker appears in any captured prompt (R5);
  - signature normalisation: idempotence, invariance to paths, numbers, addresses and user names, and sensitivity to attribute and exception names (R2);
  - key separation: generated flags and key environments; a confidential call never uses the public key and never falls back (R17);
  - the literal guard on generated numeric edits (R8.2);
  - outcome and reason-code pairs (R1.8);
  - the paper-value filter on candidates (R13.2);
  - the `lost`/`could_not_check` decision table (R12).
- `db`-marked:
  - migrations apply;
  - the check constraints hold (text only for two purposes, `works_in_sandbox` needs an execution ID, the engine cannot store `library`);
  - per-role grants, including the verifier's and reporter's missing INSERT on the text columns;
  - the two triggers (`origin` immutable; the verifier's single allowed transition);
  - `reserve` refuses an estimate above the quota on an empty day;
  - `necro_repairer`, `necro_code_pulse` and `necro_link_pulse` have no USAGE on `verifier_private` and no privilege on `claims`, `claim_results` or resolver's `engine.paper_texts` (each checked when the object exists);
  - the stores round trip;
  - `reserve` is atomic under two connections.
- Static (`test_repair_boundaries.py`):
  - only `model/openai_provider.py` imports `openai`;
  - no `repair` module imports `verifier`;
  - `model` imports neither `repair` nor `verifier`;
  - no source file contains a model-ID literal;
  - no module under `repair/` contains the strings `claims`, `claim_results` or `paper_texts` (no exemption; `guard_env.py` is an allow-list);
  - only `model/keys.py` names the key variables;
  - only `repair/adapters.py` imports `code_pulse`; only `repair/wiring.py` imports `scheduler`; no `repair` module imports `link_pulse` or `reports`.
- Wiring: `test_repair_wiring.py` checks the three registrations and their pool, and that `wire` runs the environment guard first.
- Facade: `test_model_facade.py` pins that `confidential`, job ID and run ID pass through from the context unchanged and that each error maps to its refusal.

## Decisions

1. **One adapter, reserve-then-settle quota.** The adapter reserves an estimate before each call and settles afterwards in `engine.token_counters` with a single conditional `UPDATE`. Alternatives: counting after the call (concurrent workers can overshoot 100%), or a counter per process. Reason: the R18.6 refusal is exact across workers with no extra service.
2. **Text storage enforced by the schema.** A check constraint keeps prompt and response text off every row except `repair` and `cell_labeling`, on top of the adapter's own rule. Alternatives: row-level security on `model_calls` (worker roles bypass the panel's RLS model), or a view for the repairer. Reason: the guarantee holds at the database layer, and R15.6 needs no row filter.
3. **The repair process may hold three DSNs.** A repair worker holds `NECRO_DB_URL_REPAIRER`, `NECRO_DB_URL_CODE_PULSE` (code-pulse's trial service writes executions, cell runs and environments as `necro_code_pulse`) and `NECRO_DB_URL_LINK_PULSE` (check-and-recover writes `link_checks`), blob store `main` only and `OPENAI_API_KEY_*` (X4, R15.5). It holds no owner, `postgres` or `service_role` credential and no other blob store; `guard_env` enforces this as an allow-list. Alternative: route trials and link checks through queued jobs, which costs one round-trip per tool call and would make `run_cell` unusable. Reason: none of the three roles can read `claims`, `claim_results` or paper texts (worker-foundation's schema grants and resolver's `paper_texts` grants), so the run stays blind, and `core.db` already refuses a DSN whose user does not match its role.
4. **Verifier marks cheat-check rejections in place.** `necro_verifier` gets UPDATE on `repair_attempts.fix_status` and `reject_reason` only. Alternative: a verifier-owned verdict table that the repairer reads (another table to grant, and it sits close to claim data). Reason: learning needs exactly this status, and the repairer never touches a verifier table.
5. **Order inside a signature: recipes, rules, agent.** Within each group, environment-only fixes come before code fixes. Reason: the product's "recipe first, model second" combined with the least-intervention order of R7.1.
6. **libcst for recipe rewrites.** Alternative: `ast` with unparse, which drops comments and formatting, so the reported diff would not be the smallest change. Reason: R4.7 and R7 (smallest diff).
7. **Learning job context.** `run_recipe_learning` uses core's `StageContext` with `stage="reported"`, because `core.stage.StageName` has no job-kind values; scheduler-events' executor sets that value for this job and writes the payload `run_id`, `paper_id`, `final_attempt`, `reached_verifying`, `confidential` (X13). Reading the payload avoids a repairer grant on `runs`.
8. **`.py` files are protected per top-level unit.** A `.py` file is cut into units that are labeled like cells; imports are plumbing by definition (X15). Alternatives: treat every non-import `.py` edit as scientific (blocks platform-call and API-rename fixes that live in helper modules), or rely on the literal guard (misses identifier-only formula changes such as `mean` to `median`). Reason: the same labeling rule for cells and code files, and unlabeled units fail closed.
9. **One gate in `try_proposal`.** Protection and the literal guard run in `try_proposal` for recipe, rule and model proposals alike, and again in the agent's `edit_file` tool for early refusal (X15). Alternative: check only in the tools (recipes and rules bypassed it). Reason: one place that every path to the sandbox passes.
10. **Model facade over the adapter.** The verifier and reports call `ModelFacade.complete_json` / `complete_text`, which read `job_id`, `run_id` and `confidential` only from the `StageContext` and return refusals instead of raising (X3). Alternative: each caller builds `ModelRequest` itself (three places that could pass a wrong flag). Reason: rule 7 depends on one path from the job's flag to `select_key`.

Dependencies added by attended step 1 (W3), each with an exact pin and the lock:
- `openai` (provider SDK, imported only by `model/openai_provider.py`);
- `jsonschema` (recipe validation in the worker; the root dev environment already pins it for `scripts/`);
- `libcst` (Decision 6).

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | `loop`, `stage` | `test_repair_loop.py`, `test_repair_stage.py` (Hypothesis outcome pairs) |
| R2 | `signature` | `test_repair_signature.py` (Hypothesis) |
| R3 | `labeling` | `test_repair_labeling.py` |
| R4 | `recipes`, `rewrite` | `test_repair_recipes.py`, `test_repair_rewrite.py` |
| R5 | `prompt`, `agent` | `test_repair_prompt.py` (Hypothesis), `test_repair_agent.py` |
| R6 | `breakage`, `rules_env`, `rules_code`, `rules_data` | `test_repair_breakage.py`, `test_repair_rules_env.py`, `test_repair_rules_code.py`, `test_repair_rules_data.py` |
| R7 | `loop`, `trial`, `working_copy` | `test_repair_working_copy.py`, `test_repair_trial.py`, `test_repair_loop.py` |
| R8 | `protection`, `units`, `guard`, `trial` | `test_repair_protection.py` (Hypothesis), `test_repair_units.py`, `test_repair_guard.py` (Hypothesis), `test_repair_trial.py` |
| R9 | `trial`, migration | `test_repair_trial.py`, `test_repair_migration.py` (db) |
| R10 | `loop`, `agent`, `diagnosis` | `test_repair_loop.py`, `test_repair_diagnosis.py` |
| R11 | `tools`, `agent` | `test_repair_tools.py`, `test_repair_agent.py` |
| R12 | `rules_data`, `loop`, `adapters` | `test_repair_rules_data.py` (Hypothesis), `test_repair_loop.py` (Hypothesis), `test_repair_adapters.py` |
| R13 | `learning`, `export`, migration | `test_repair_learning.py`, `test_repair_export.py`, `test_repair_migration.py` (db) |
| R14 | `recipes`, schema, validator, shipped recipes | `test_repair_recipes.py`, `test_repair_shipped_recipes.py`, `scripts/tests/test_validate_recipe.py`, `test_repair_boundaries.py` |
| R15 | migrations, `guard_env`, `wiring`, boundaries | `test_repair_roles.py` (db), `test_model_migration.py` (db), `test_repair_migration.py` (db), `test_repair_guard_env.py`, `test_repair_wiring.py`, `test_repair_boundaries.py` |
| R16 | `model.settings`, `model.adapter`, `model.openai_provider`, `model.facade` | `test_model_settings.py`, `test_model_adapter.py`, `test_model_openai_provider.py`, `test_model_facade.py` (Hypothesis), `test_repair_boundaries.py` |
| R17 | `model.keys`, `model.adapter`, `model.facade` | `test_model_keys.py` (Hypothesis), `test_model_adapter.py`, `test_model_facade.py` |
| R18 | `model.adapter`, `model.pg_store`, `loop` | `test_model_adapter.py`, `test_model_pg_store.py` (db), `test_repair_loop.py` |
| R19 | `cleanup` | `test_repair_cleanup.py` |
| X1 wiring | `wiring`, `adapters` | `test_repair_wiring.py`, `test_repair_adapters.py` |
