# Design Document: verifier

## Overview

The verifier decides by measurement whether a run reproduced the paper. It has two entry points that its own `wiring.py` registers with scheduler-events' `Registry` in pool `verifier` (DC8, X1): the `claim_mapping` job (extract claims when none exist for the paper's text hash, map each claim to its producing cell, write `critical_cells`) and the `verifying` stage (cheat check over repair diffs, then one verdict per claim with the precedence of R11.6). A third function is the verifier's `confidential_cleanup` participant. Numeric verdicts are pure `Decimal` arithmetic; the model is used only for claim extraction, the mapping fallback, figure comparison and qualitative claims, always through `ModelPort`, which is repair-loop's facade `necromancer_worker.model.complete_json` (X3).

The verifier builds on worker-foundation's `core` (settings, blob stores, db roles, stage contract) and reads resolver, code-pulse, scheduler-events and repair-loop data only through its own Protocols with fakes (DC3, DC11). Their Postgres implementations live in the verifier's own `adapters.py` (X1). It never imports `repair`, and nothing in `repair` imports it (R14.3).

## Architecture

Package `necromancer_worker.verifier` in `services/worker/src/`:

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | Enums and frozen dataclasses (claims, locators, mappings, results, critical cells) | all |
| `config.py` | `VerifierSettings` from `core.settings` | R2, R9.5 |
| `ports.py` | Protocols: `ModelPort`, `PaperTextSource`, `CellSource`, `RunOutputSource`, `RunFacts`, `FixSource`, `FindingSink`, `VerifierStore`; value types `Prompt`, `ModelReply`, `ModelRefused` | all |
| `testing.py` | In-memory fakes of every port (importable by other specs' tests) | tests |
| `numbers.py` | Number parsing, formatting, decimal normalization, last-digit precision | R2.1, R2.2, R6.4, R10.2 |
| `tolerance.py` | Relative, absolute and partial tolerances; partial factor per kind | R2 |
| `papertext.py` | Plain text and content hash from arXiv source or PDF | R1.1, R1.3 |
| `extraction.py` | Claim extraction prompt, response schema, validation, verbatim check, reuse | R1, R3.1 |
| `locators.py` | Output locators and reading the produced value or figure at a locator | R4, R6 |
| `mapping.py` | Deterministic mapping, model fallback on cell sources only, `unmapped` | R4 |
| `critical.py` | `critical_cells` record (identifiers only) or `no_mapped_claims` | R5 |
| `compare.py` | Numeric verdicts in `Decimal` | R7 |
| `cheat.py` | Cheat check over added and changed lines of repair diffs | R10 |
| `precedence.py` | One verdict per claim from the applicable conditions | R8, R11.6 |
| `results.py` | `ClaimResult` rows: level labels, confidence, `final_call`, factor | R3, R8, R12 |
| `figures.py` | Paper figure extraction and figure comparison | R9, R18 |
| `qualitative.py` | Qualitative assessment | R3 |
| `stage.py` | `run_claim_mapping`, `run_verifying`, `run_confidential_cleanup` | R1, R5, R12, R15, R16 |
| `pg_store.py` | `VerifierStore` on `core.db` (role `necro_verifier`, own tables only) | R12, R13, R15, R17 |
| `adapters.py` | Postgres and blob implementations of the verifier's other-spec ports, the `CriticalCellSource` for code-pulse, the model facade bridge and the lazy finding sink | R4, R5, R8, R10, R11, R14, R15 |
| `wiring.py` | `wire(registry, env)`: registers the stage, the job, the cleanup participant and the critical-cell source | R5, R12, R15 |
| `__main__.py` | CLI for manual runs (`core.stage.run_cli`) | DC8 |

```mermaid
flowchart LR
  job[claim_mapping job] --> ext[extraction] --> map[mapping] --> crit[critical.py]
  stage[verifying stage] --> cheat[cheat.py] --> prec[precedence.py]
  stage --> cmp[compare.py] & fig[figures.py] & qual[qualitative.py] --> prec --> res[results.py]
  ext & map & fig & qual --> model[ModelPort]
  ext & fig --> pt[PaperTextSource: engine.paper_texts + paper_texts store]
  map & cmp & fig --> out[CellSource / RunOutputSource: code-pulse]
  cheat --> fixes[FixSource: repair_attempts]
  crit & res --> store[VerifierStore: verifier_private, engine.critical_cells]
```

Imports allowed: `necromancer_worker.core.*` and modules inside `verifier`. Only `adapters.py` and `wiring.py` may also import `necromancer_worker.model` (the facade functions and their types), `necromancer_worker.scheduler.registry` (`Registry`, `Pool`, `CleanupTarget`, `CleanupResult`) and `necromancer_worker.code_pulse.ports` (`CriticalCellSource`, `CriticalCells`). A boundary test asserts that no verifier module imports `repair` or `openai`, that only those two modules import the three allowed packages, and that no module under `repair` imports `verifier` (R14.3).

## Components and interfaces

### Types (`types.py`)

```python
class ClaimKind(StrEnum): NUMERIC = "numeric"; FIGURE = "figure"; QUALITATIVE = "qualitative"
class Verdict(StrEnum):
    REPLICATED = "replicated"; PARTIAL = "partial"; NOT_REPLICATED = "not_replicated"
    NOT_CHECKED = "not_checked"; DATA_MISSING = "data_missing"
class Reason(StrEnum):
    DATA_MISSING = "data_missing"; REJECTED_TARGET_CONSTANT = "rejected_target_constant"
    LEVEL_BELOW_2 = "level_below_2"; BUDGET_EXCEEDED = "budget_exceeded"
    UNMAPPED = "unmapped"; CELL_NOT_RUN = "cell_not_run"; NO_VALUE_AT_LOCATOR = "no_value_at_locator"
    MODEL_QUOTA = "model_quota"; INVALID_MODEL_RESPONSE = "invalid_model_response"
    PAPER_FIGURE_UNAVAILABLE = "paper_figure_unavailable"; PRODUCED_FIGURE_MISSING = "produced_figure_missing"
    COMPARED = "compared"
class MappingMethod(StrEnum): DETERMINISTIC = "deterministic"; LLM = "llm"
class Confidence(StrEnum): MEASURED = "measured"; LOW = "low"

@dataclass(frozen=True, slots=True)
class Claim:
    claim_id: str
    paper_id: str
    text_hash: str
    kind: ClaimKind
    claim: str
    value: Decimal | None            # numeric only
    value_text: str | None           # verbatim from the paper
    unit: str | None
    table_figure: str | None         # "Table 2", "Figure 3b", ...
    source_location: str             # section or page reference
    rel_tol: Decimal | None
    abs_tol: Decimal | None
    partial_rel_tol: Decimal | None
    partial_abs_tol: Decimal | None
    partial_factor: Decimal | None

@dataclass(frozen=True, slots=True)
class Locator:
    kind: Literal["labeled_value", "ordinal_value", "figure_file"]
    label: str | None = None          # text printed before the value, taken from the cell source
    ordinal: int | None = None        # nth number in the cell's text output (cell prints one value)
    file_name: str | None = None      # figure file written by the cell

@dataclass(frozen=True, slots=True)
class ClaimMapping:
    run_id: str
    claim_id: str
    cell_id: str | None               # None = unmapped
    snapshot_id: str
    method: MappingMethod | None
    locator: Locator | None

@dataclass(frozen=True, slots=True)
class CriticalCellsRecord:
    run_id: str
    cell_ids: tuple[str, ...]
    reason: Literal["no_mapped_claims"] | None

@dataclass(frozen=True, slots=True)
class ClaimResult:
    run_id: str
    claim_id: str
    claim: str
    table_figure: str | None
    kind: ClaimKind
    unit: str | None
    verdict: Verdict
    reason: Reason
    confidence: Confidence
    level_label: str | None           # "Replicated on critical cells" | "Fully replicated" | None
    final_call: Literal["measurement", "human"]
    model_label: str | None           # "LLM assessment, low confidence" for qualitative
    achieved_level: int | None
    run_data_missing: bool
    paper_value: Decimal | None
    produced_value: Decimal | None
    tolerance: Decimal | None
    partial_factor: Decimal | None
    abs_diff: Decimal | None
    rel_diff: Decimal | None
```

`ClaimResult` carries claim text, `table_figure`, kind and unit so the reporter never reads `claims` (R12.2). `paper_value` is in `claim_results` because the report's Result comparison shows it; `claim_results` lives in `verifier_private` and only the verifier's and the reporter's roles can read it (R17).

### Settings (`config.py`)

| Variable | Default | Use |
| --- | --- | --- |
| `VERIFIER_DEFAULT_REL_TOL` | `0.01` (proposal) | R2.1 |
| `VERIFIER_PARTIAL_FACTOR` | `5` | R2.5 |
| `VERIFIER_PARTIAL_FACTOR_NUMERIC`, `VERIFIER_PARTIAL_FACTOR_FIGURE` | unset | per-kind override (R2.5) |
| `VERIFIER_MAX_TEXT_CHARS` | `200000` (proposal) | text sent to extraction per call; longer texts are split by section |
| `VERIFIER_MAX_CELL_SOURCE_CHARS` | `60000` (proposal) | cell sources sent to the mapping fallback |

Settings are read only from `core.settings` env helpers; no repair data source exists in the settings path (R2.6).

### Ports (`ports.py`)

```python
VerifierPurpose = Literal["claim_extraction", "claim_mapping", "figure_comparison",
                          "qualitative_assessment"]

@dataclass(frozen=True, slots=True)
class Prompt:
    system: str
    user: str
    images: tuple[bytes, ...] = ()             # PNG bytes, figure comparison only

@dataclass(frozen=True, slots=True)
class ModelReply:
    data: JsonValue
    model_id: str
    input_tokens: int
    output_tokens: int

@dataclass(frozen=True, slots=True)
class ModelRefused:
    reason: Literal["quota_deferred", "key_unavailable", "provider_error", "invalid_json"]

class ModelPort(Protocol):              # necromancer_worker.model.complete_json (repair-loop, X3)
    def __call__(
        self, ctx: StageContext, purpose: VerifierPurpose,
        schema: Mapping[str, JsonValue], prompt: Prompt,
        *, tier: Literal["extract", "repair"] = "extract",
    ) -> ModelReply | ModelRefused: ...
```

`ModelPort` has the shape of repair-loop's `complete_json(ctx, purpose, schema, prompt)`. The facade takes `job_id`, `run_id` and `confidential` only from `StageContext`, so no verifier code can pass a confidential flag of its own (R15.1, R15.2). It maps `tier="extract"` to `Tier.SMALL` (`OPENAI_MODEL_EXTRACT`) and `tier="repair"` to `Tier.LARGE` (`OPENAI_MODEL_REPAIR`), `QuotaExceeded` to `ModelRefused("quota_deferred")` and `KeyUnavailable` to `ModelRefused("key_unavailable")`. It stores metadata and token counts only for these four purposes (D33, R14.1). `tier="repair"` is used only for figure comparison (R9.5). When repair-loop's facade returns its own reply and refusal types, `adapters.FacadeModel` converts them field by field into these; the verifier's modules never see the facade's types.

```python
class PaperTextSource(Protocol):        # resolver: engine.paper_texts + the paper_texts blob store
    def stored_text(self, paper_id: str) -> StoredPaperText | None: ...
    # StoredPaperText: kind arxiv_source|pdf|submission_manuscript, sha256, data: bytes

class CellSource(Protocol):             # code-pulse: engine.cells
    def cells(self, run_id: str) -> Sequence[CellView]: ...
    # CellView: cell_id, notebook_path, index, source, snapshot_id

class RunOutputSource(Protocol):        # code-pulse: engine.code_runs, executions, cell_runs + main store
    def level_executions(self, run_id: str) -> Sequence[ExecutionView]: ...
    # ExecutionView: execution_id, role, level, kind, stopped_by, sample_applied, records
    #   (cell_id, status, output_key)
    def cell_output(self, output_key: str) -> CellOutput: ...   # text streams + figure file names
    def figure_bytes(self, execution_id: str, file_name: str) -> bytes | None: ...

class RunFacts(Protocol):               # scheduler-events: runs, run_stages; code-pulse: executions
    def achieved_level(self, run_id: str) -> int | None: ...
    def requested_level(self, run_id: str) -> int: ...
    def has_data_missing_outcome(self, run_id: str) -> bool: ...   # a data_missing stage outcome
    def level2_budget_exceeded(self, run_id: str) -> bool: ...     # from code-pulse's stopped_by

class FixSource(Protocol):              # repair-loop: engine.repair_attempts
    def working_fixes(self, run_id: str) -> Sequence[FixView]: ...
    # FixView: fix_id, changed: Sequence[ChangedFile(path, kind, added_lines, changed_lines)]
    #   kind: notebook_cell | code_file | dependency_manifest
    def mark_rejected_target_constant(self, fix_id: str) -> None: ...

class FindingSink(Protocol):            # reports: findings in CARD_SCHEMA (owned by reports, X2)
    def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None: ...

class VerifierStore(Protocol):          # own tables
    def claims_for_hash(self, text_hash: str) -> Sequence[Claim]: ...
    def extraction_status(self, text_hash: str) -> str | None: ...
    def save_claims(self, paper_id: str, text_hash: str, claims: Sequence[Claim],
                    rejected: Sequence[RejectedClaim], status: str) -> None: ...
    def claims_for_paper(self, paper_id: str) -> Sequence[Claim]: ...
    def save_mappings(self, mappings: Sequence[ClaimMapping]) -> None: ...
    def mappings(self, run_id: str) -> Sequence[ClaimMapping]: ...
    def mark_locator_read(self, run_id: str, claim_id: str) -> None: ...
    def write_critical_cells(self, record: CriticalCellsRecord) -> bool: ...   # False if exists
    def critical_cells(self, run_id: str) -> CriticalCellsRecord | None: ...
    def insert_results(self, results: Sequence[ClaimResult]) -> int: ...       # ON CONFLICT DO NOTHING
    def results(self, run_id: str) -> Sequence[ClaimResult]: ...
    def delete_confidential(self, run_id: str, paper_id: str) -> CleanupCounts: ...
    # CleanupCounts: claims, extractions, claim_results, claim_mappings, critical_cells (row counts)
```

### Adapters and wiring (`adapters.py`, `wiring.py`)

`adapters.py` holds the production implementations of the ports above that touch other specs' data (X1). Each connects through `core.db` with the role named here and reads only the tables named here:

| Port | Class | Role | Reads or writes |
| --- | --- | --- | --- |
| `ModelPort` | `FacadeModel` | (the facade's own) | calls `necromancer_worker.model.complete_json`; converts reply and refusal types; adds nothing to the request |
| `PaperTextSource` | `PgPaperTextSource` | `necro_verifier` | `engine.paper_texts` (kind, sha256, blob key) and the `paper_texts` blob store from `ctx.blobs` |
| `CellSource` | `PgCellSource` | `necro_verifier` | `engine.cells` |
| `RunOutputSource` | `PgRunOutputSource` | `necro_verifier` | `engine.code_runs`, `engine.executions`, `engine.cell_runs`; output and figure objects in the `main` store |
| `RunFacts` | `PgRunFacts` | `necro_verifier` | `public.runs` (`requested_level`, `achieved_level`); `public.run_stages` (`outcome = 'data_missing'` from `building_environment`, `running` or `repairing`, X6); `engine.executions.stopped_by` like `budget_exceeded:%` on a level-2 execution, which covers both the time and the download budget (X11) |
| `FixSource` | `PgFixSource` | `necro_verifier` | `engine.repair_attempts` rows with `fix_status = 'works_in_sandbox'`; the unified `diff` is parsed into `ChangedFile`s (`+` lines are added lines; `+` lines in a hunk that also removes lines are changed lines; `.ipynb` cell entries are `notebook_cell`, `requirements*.txt`, `environment.yml`, `pyproject.toml` are `dependency_manifest`, other files `code_file`). `mark_rejected_target_constant` runs `UPDATE engine.repair_attempts SET fix_status = 'rejected_target_constant', reject_reason = 'rejected_target_constant' WHERE id = %s AND fix_status = 'works_in_sandbox'` |
| `FindingSink` | `RegistryFindingSink` | (the sink's own) | calls `registry.get_finding_sink(DbRole.VERIFIER)` on every call, because `load_wiring` calls reports' `wire` after the verifier's; maps `RegistryError` to `SinkUnavailable` when unset, which fails the stage as `infrastructure` |
| code-pulse's `CriticalCellSource` | `PgCriticalCellSource` | `necro_code_pulse` | `engine.critical_cells` only (code-pulse calls it in the `general` pool, which holds the code-pulse DSN and not the verifier's); returns identifiers and the `no_mapped_claims` flag only |

`reject_reason` is always the fixed string `rejected_target_constant`; file, line and claim id go only into the finding, which `necro_repairer` cannot read (R10.4, R14.1). Repair-loop's trigger allows the verifier only the `works_in_sandbox` -> `rejected_target_constant` change (X10).

```python
def build_deps(ctx: StageContext, env: Mapping[str, str], registry: Registry) -> VerifierDeps: ...
def cleanup_participant(env: Mapping[str, str]) -> Callable[[CleanupTarget], CleanupResult]: ...
def wire(registry: Registry, env: Mapping[str, str]) -> None: ...
```

`wire` registers, all in pool `verifier` except the critical-cell source:

| Registration | Handler |
| --- | --- |
| `registry.stage("verifying", ..., Pool.VERIFIER)` | `run_verifying(ctx, build_deps(ctx, env, registry))` |
| `registry.job(JobKind.CLAIM_MAPPING, ..., Pool.VERIFIER)` | `run_claim_mapping(ctx, build_deps(ctx, env, registry))` |
| `registry.cleanup("verifier", ..., Pool.VERIFIER)` | `run_confidential_cleanup` for the run and paper the `CleanupTarget` names; `CleanupResult` carries the `CleanupCounts`, never claim text |
| `registry.critical_cells(lambda: PgCriticalCellSource.from_env(env))` | lazy factory built with `necro_code_pulse` when code-pulse calls `registry.get_critical_cells()` in pool `general` |

`wire` reads no secret and opens no connection; `build_deps` resolves the DSNs from `env` when a handler runs, so a `general` or `repairer` process can import and wire the verifier without holding its DSN, and a handler started without the verifier DSN fails with `SettingsError` (`infrastructure`). The `paper_texts` store comes from `ctx.blobs`; a process without it cannot build `VerifierDeps`.

### Numbers and tolerances (`numbers.py`, `tolerance.py`)

```python
def parse_number(text: str) -> Decimal | None          # ints, decimals, "1,234.5", "1.2e-3", "83%"
def format_number(value: Decimal) -> str               # inverse used by the round-trip property
def normalize(value: Decimal) -> Decimal               # Decimal("0.830") -> Decimal("0.83")
def last_digit_half_unit(value_text: str) -> Decimal   # "0.830" -> 0.0005, "12" -> 0.5, "1.2e3" -> 50
def tolerances(value: Decimal, value_text: str, kind: ClaimKind, s: VerifierSettings) -> Tolerances
def partial_factor(kind: ClaimKind, s: VerifierSettings) -> Decimal
```

- `rel_tol = max(VERIFIER_DEFAULT_REL_TOL, last_digit_half_unit / |value|)`; value 0 -> `abs_tol = last_digit_half_unit`, no `rel_tol` (R2.1, R2.2).
- partial band = tolerance x factor, the factor from the per-kind override or `VERIFIER_PARTIAL_FACTOR`; the factor is stored on the claim and copied into every result (R2.3, R2.5, R7.7).
- A trailing `%` keeps the unit `%` and the number as printed (83% -> 83).

### Paper text (`papertext.py`)

```python
def plain_text(stored: StoredPaperText) -> PaperText     # text, sections, figure environments
def text_hash(stored: StoredPaperText) -> str             # stored.sha256
```

arXiv source: stdlib `tarfile`/`gzip`, members filtered to `.tex` (path traversal refused, size cap), comments stripped, `\input`/`\include` inlined, figure environments recorded as `(label, caption, includegraphics paths)`. PDF and submission manuscripts: `pypdf` `extract_text` per page, captions found by `^(Figure|Fig\.)\s*\d+` on each page. The verbatim check (R1.3) runs against this text with whitespace collapsed.

### Extraction (`extraction.py`)

```python
CLAIM_SCHEMA: Mapping[str, JsonValue]   # {claims: [{claim, value_text|null, unit|null,
                                        #   table_figure|null, kind, source_location}]}
def extract_claims(ctx: StageContext, stored: StoredPaperText,
                   deps: VerifierDeps) -> ExtractionOutcome
```

- Reuse: claims or a recorded status for the text hash -> no model call (R1.4).
- No stored text -> status `paper_text_unavailable` (R1.5).
- The text goes to `deps.model(ctx, "claim_extraction", CLAIM_SCHEMA, prompt, tier="extract")` in chunks of at most `VERIFIER_MAX_TEXT_CHARS` split at section boundaries.
- Each response is validated against `CLAIM_SCHEMA` with a small hand-written validator (no new dependency); an invalid response is discarded and logged with claim identifiers only (R1.2, R14.2).
- Numeric claims whose `value_text` is not in the text are rejected `value_not_in_text`; claims without a value become `qualitative` unless they name a figure (`figure`) (R1.3, R3.1).
- Zero valid claims -> status `no_claims_extracted` (R1.6).
- Tolerances are computed at insert; `claims` rows are never updated afterwards (R2.4).

### Mapping and locators (`mapping.py`, `locators.py`)

```python
def map_claims(ctx: StageContext, claims: Sequence[Claim], cells: Sequence[CellView],
               deps: VerifierDeps) -> list[ClaimMapping]
def read_value(locator: Locator, output: CellOutput) -> Decimal | None
def figure_file(locator: Locator, output: CellOutput) -> str | None
```

- Deterministic pass (R4.2): for figure and table claims, a cell whose source calls `savefig`, `to_csv`, `to_latex`, `write_image` or `display` with a file name or title matching the normalized `table_figure` (`fig3`, `figure_3`, `table2`, ...) maps with method `deterministic`; figure locators are `figure_file(name)`. Numeric claims with `table_figure` map to the same cell; their locator is `labeled_value(label)` when the cell source prints a string literal next to the producing expression, else `ordinal_value(n)` when the cell prints exactly n values in source order.
- Fallback (R4.3): one `claim_mapping` model call per notebook with claim descriptions, `table_figure` and cell sources (stored outputs never sent; outputs are not even loaded at mapping time). The response names `cell_id` and the locator fields; ids not in the notebook are discarded.
- No cell -> `ClaimMapping(cell_id=None)` stored as `unmapped` (R4.4).
- Locators come only from cell sources, so the produced value is read at a place fixed before any output is seen (R6.1, R6.3). The store sets `read_at` the first time a locator is read and refuses later mapping updates for that row (R4.5).
- `read_value` looks only at the cell's text outputs (stream and `text/plain`), takes the first parseable number after the label on the same line or the nth number, and never inspects the paper value (R6.2, R6.3).

### Critical cells (`critical.py`)

```python
def write_critical_cells(run_id: str, mappings: Sequence[ClaimMapping], store: VerifierStore) -> CriticalCellsRecord
```

Distinct mapped `cell_id`s in notebook order, or an empty tuple with reason `no_mapped_claims` (also when the paper has no claims after extraction) (R5.1, R5.3, R5.5). The record type has no field that can hold claim text, values, units, tolerances or `table_figure` (R5.2). A second write for the same run is refused by the primary key and returns `False` (R5.4).

### Numeric comparison (`compare.py`)

```python
def compare_numeric(claim: Claim, produced: Decimal) -> NumericOutcome  # verdict, abs/rel diff, tol
```

`Decimal` context with 50 digits; `|produced - value| <= rel_tol * |value|` (or `<= abs_tol` for 0) -> `replicated`; `<= partial band` -> `partial`; otherwise or NaN/infinity -> `not_replicated` (R7.1-R7.4). No model call exists on this path (R7.6).

### Cheat check (`cheat.py`)

```python
def scan_fix(fix: FixView, claims: Sequence[Claim]) -> list[CheatHit]   # file, line, claim_id
def run_cheat_check(run_id: str, deps: VerifierDeps) -> CheatOutcome
```

- Scans only `added_lines` and `changed_lines` of every entry (R10.1, R10.5). In a `dependency_manifest` entry (`requirements*.txt`, `environment.yml`, `pyproject.toml`) a line is skipped only when it parses as a requirement or version specifier: a requirement with a version specifier, matched by a hand-written regex (no new dependency) `^\s*-?\s*"?[A-Za-z0-9_.\-\[\]]+\s*(==|>=|<=|~=|!=|>|<|=)\s*[^\s"#]+"?,?\s*(#.*)?$`, a conda spec `name=version[=build]`, or a `python_requires`/`requires-python` value. Every other added line of a manifest (comments, URLs, tool settings) is scanned like code (R10.6, R10.9).
- Numbers are taken from numeric literals (Python `tokenize` on the line; on a tokenize error a regex over the line) and from numbers inside string literals, normalized with `numbers.normalize`; a hit is equality with a claim value, or value x 100 or / 100 for `%` claims (R10.2, R10.8, R10.9).
- Each hit: `FixSource.mark_rejected_target_constant(fix_id)` and one finding through `FindingSink` with file, line and claim id, without the value (R10.4). The verifier writes no run outcome (R10.7).
- The check runs before any comparison (R10.1).

### Precedence and results (`precedence.py`, `results.py`)

```python
@dataclass(frozen=True, slots=True)
class Conditions:
    data_missing: bool
    rejected_target_constant: bool
    level_below_2: bool
    budget_exceeded: bool
    per_claim: PerClaimOutcome | None    # unmapped / cell not run / no value / quota / compared

def decide(c: Conditions) -> tuple[Verdict, Reason]
def build_result(claim: Claim, decision: tuple[Verdict, Reason], ...) -> ClaimResult
```

`decide` is total: `data_missing` > `rejected_target_constant` > `level_below_2` or `budget_exceeded` > per-claim (R11.6, R8.1, R8.7, R10.3). It returns `replicated` or `partial` only from a `compared` per-claim outcome and never when `data_missing` is true (R11.1, R11.2). `build_result` sets the level label "Replicated on critical cells" (achieved level 2) or "Fully replicated" (3) on `replicated` (R8.4, R8.5), `confidence = low` and `final_call = human` for figure and qualitative claims, the model label for qualitative claims (R3.2, R3.3, R9.2), and copies `run_data_missing`, which a database check constraint also enforces (R11.2).

Level rules (R8): with `achieved_level < 2` and no budget overrun every claim gets `level_below_2`; with a recorded level-2 budget overrun every claim that level 2 would check gets `budget_exceeded`, even if its cell completed; outputs of executions with `sample_applied` or level 1 are never compared (R8.6, R8.8). Comparison at level 3 uses the level-3 execution; at level 2 the level-2 full-data execution.

### Figures and qualitative claims (`figures.py`, `qualitative.py`)

```python
def extract_paper_figure(claim: Claim, stored: StoredPaperText, text: PaperText) -> bytes | None
def compare_figure(ctx: StageContext, claim: Claim, paper_png: bytes, produced: bytes,
                   deps: VerifierDeps) -> FigureOutcome
def assess_qualitative(ctx: StageContext, claim: Claim, outputs: CellOutput,
                       deps: VerifierDeps) -> QualitativeOutcome
```

- arXiv source: the figure environment whose label or caption number matches `table_figure`; its first `\includegraphics` file (png/jpg as is; pdf/eps figure files rendered to PNG with `pypdfium2` for pdf, eps skipped -> `paper_figure_unavailable`). PDF: the page holding the caption, rendered to PNG with `pypdfium2` at 150 dpi and cropped to the region above the caption with `pillow` (R18.1, R18.2). Images go to the `paper_texts` store under `figures/<paper_id>/<claim_id>.png` (resolver and verifier only, R18.4); missing -> `paper_figure_unavailable` (R18.3).
- Figure comparison: `deps.model(ctx, "figure_comparison", VERDICT_SCHEMA, Prompt(..., images=(paper, produced)), tier="repair")` with a verdict schema `{verdict: replicated|partial|not_replicated, rationale}`; invalid -> `not_checked` / `invalid_model_response`; refused for quota -> `model_quota` (R9, R16.3).
- Qualitative: `purpose="qualitative_assessment", tier="extract"` with the claim and the producing cell's text output (masked by code-pulse before storage); producing cell not run -> `not_checked` and no call (R3.4).

### Stages (`stage.py`)

```python
def run_claim_mapping(ctx: StageContext, deps: VerifierDeps | None = None) -> StageResult
def run_verifying(ctx: StageContext, deps: VerifierDeps | None = None) -> StageResult
def run_confidential_cleanup(run_id: str, paper_id: str, deps: VerifierDeps) -> CleanupCounts
```

Return values (the contract scheduler-events' `interpret` reads):

| Function | Result |
| --- | --- |
| `run_claim_mapping` | `StageResult("completed", reason_code="critical_cells", details={"critical_cells": n})` when at least one cell id was written, `reason_code="no_mapped_claims"` with `n = 0` otherwise (also when the record already existed: the stored record decides the reason); `deferred` with `details={"reason": "model_quota", "not_before": ...}` when extraction or the mapping fallback is refused for quota; `failed` + class on errors |
| `run_verifying` | `StageResult("completed", details={"fix_rejected": bool, "results": n, "cost": {"tokens": {model_id: tokens}}})`; `fix_rejected` is true exactly when the cheat check rejected at least one fix of the run; also `completed` with `fix_rejected: false`, `results: 0` and `reason_code` `paper_text_unavailable` or `no_claims_extracted` when no claim exists; `deferred` only when extraction is refused for quota; `failed` + class on errors |

- `run_claim_mapping`: extraction if needed (R1.7) -> `map_claims` -> `write_critical_cells`; it calls no other job and never waits (R5.6).
- `run_verifying`: extraction if needed (R1.1) -> cheat check -> per-claim conditions -> `decide` -> `insert_results` (one row per claim; a resumed stage recomputes the same numeric verdicts and the insert is idempotent, R12.1-R12.4). Model token counts from each `ModelReply` are summed per `model_id` into `details["cost"]["tokens"]`, which the executor stores as the stage record's cost (R16.1, R16.2). Logs reference claim ids only (R14.2); scheduler-events writes the verifier pool's stage logs to the `reports` store at `logs/<run_id>/verifying.log`, which the repairer never holds (X8).
- `run_confidential_cleanup`: calls `VerifierStore.delete_confidential(run_id, paper_id)`, which deletes in one transaction the paper's `claims` and `extractions` rows (the `rejected` column holds manuscript claim and value text) and the run's `claim_results`, `claim_mappings` and `critical_cells`, then deletes the `figures/<paper_id>/` prefix of the `paper_texts` store (R15.3-R15.5). Deleting `extractions` also means a resubmission with the same text hash extracts again instead of reusing zero claims. The participant deletes every row of the run the cleanup job names, whatever the paper's copied flags say; the database refuses the call for a run whose `public.runs.confidential` is false (R15.5, Data model). scheduler-events enqueues the job only after the report, PDF and `recipe_learning` are terminal.

`core.stage.StageName` has no job-kind names, so `__main__.py` takes a leading job selector (`claim_mapping`, `verifying`, `confidential_cleanup`) and calls `run_cli("verifying", fn, rest)` for the first two; `confidential_cleanup` takes `--run` and `--paper` and prints the `CleanupCounts`. `VerifierDeps` is a frozen dataclass of the ports, `VerifierSettings`, the paper_texts `BlobStore` and the clock. `__main__.py` builds it with `wiring.build_deps`; `--fixtures <dir>` replaces the other specs' ports with fakes loaded from synthetic JSON for manual runs without a database.

## Data model

Migration `supabase/migrations/20261205010000_verifier_tables.sql` (owner verifier; timestamp after worker-foundation, resolver, code-pulse, scheduler-events, link-pulse and repair-loop migrations, W4). Schemas `verifier_private` and `engine` exist from worker-foundation.

| Table | Columns |
| --- | --- |
| `verifier_private.claims` | `id uuid pk default gen_random_uuid()`, `paper_id uuid not null` (no FK: confidential cleanup and resolver deletes stay independent), `text_hash text not null`, `kind text check in ('numeric','figure','qualitative')`, `claim text not null`, `value numeric`, `value_text text`, `unit text`, `table_figure text`, `source_location text`, `rel_tol numeric`, `abs_tol numeric`, `partial_rel_tol numeric`, `partial_abs_tol numeric`, `partial_factor numeric`, `created_at timestamptz not null default now()`, check `(kind <> 'numeric') or (value is not null and value_text is not null)` |
| `verifier_private.extractions` | `text_hash text pk`, `paper_id uuid not null`, `status text check in ('extracted','no_claims_extracted','paper_text_unavailable')`, `rejected jsonb not null default '[]'` (claim text, value text, reason), `model_tokens int`, `created_at timestamptz` |
| `verifier_private.claim_mappings` | `run_id uuid`, `claim_id uuid references verifier_private.claims on delete cascade`, `cell_id text`, `snapshot_id text`, `method text check in ('deterministic','llm')`, `locator jsonb`, `read_at timestamptz`, pk `(run_id, claim_id)` |
| `verifier_private.claim_results` | `run_id uuid`, `claim_id uuid`, `claim text not null`, `table_figure text`, `kind text not null`, `unit text`, `verdict text check in ('replicated','partial','not_replicated','not_checked','data_missing')`, `reason text not null`, `confidence text check in ('measured','low')`, `level_label text`, `final_call text check in ('measurement','human')`, `model_label text`, `achieved_level int`, `run_data_missing boolean not null`, `paper_value numeric`, `produced_value numeric`, `tolerance numeric`, `partial_factor numeric`, `abs_diff numeric`, `rel_diff numeric`, `created_at timestamptz not null default now()`, pk `(run_id, claim_id)`, check `not (run_data_missing and verdict in ('replicated','partial'))`, check `(verdict <> 'data_missing') or run_data_missing` |
| `engine.critical_cells` | `run_id uuid pk`, `cell_ids text[] not null default '{}'`, `reason text check (reason is null or reason = 'no_mapped_claims')`, `created_at timestamptz not null default now()`, check `cardinality(cell_ids) > 0 or reason is not null` |

Triggers: `claim_mappings` rejects an update of `locator` or `cell_id` once `read_at` is set (R4.5).

Function `verifier_private.delete_confidential(p_run uuid, p_paper uuid) returns jsonb`, `LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''`, owned by the migration owner: it raises `not_confidential` unless `public.runs` holds a row with `id = p_run`, `paper_id = p_paper` and `confidential = true`; then it deletes the paper's `claims` and `extractions` rows (`paper_id = p_paper`) and the run's `claim_results`, `claim_mappings` and `engine.critical_cells` rows, and returns the five row counts. `revoke execute ... from public, anon, authenticated, service_role`; `grant execute ... to necro_verifier` only (R15.3, R15.5). It is the only delete path on verifier tables: no role has a direct `delete` grant, so a `data_missing` row cannot be deleted and re-inserted with another verdict (R11.3, Decision 3).

Grants (R13, R17):

| Role | Privileges |
| --- | --- |
| `necro_verifier` | `select, insert` on `claims`, `extractions`, `claim_results`; `select, insert, update` on `claim_mappings`; `select, insert` on `engine.critical_cells`; `usage` on schema `verifier_private`; `execute` on `verifier_private.delete_confidential`. No `update` on `claims` or `claim_results` (tolerances and verdicts are immutable, R2.4, R11.3) and no `delete` on any table |
| `necro_reporter` | `usage` on `verifier_private`; `select` on `verifier_private.claim_results` only |
| `necro_code_pulse` | `select` on `engine.critical_cells` |
| `necro_scheduler` | `select` on `engine.critical_cells` (to reschedule a deferred run job) |
| `necro_repairer`, `necro_link_pulse`, `necro_resolver`, `anon`, `authenticated`, `service_role`, `PUBLIC` | none; `revoke all` on every verifier table and on schema `verifier_private`, and `revoke execute` on the function, stated explicitly |

`verifier_private` is never listed in `supabase/config.toml` `[api] schemas` (worker-foundation R7.6 tests it), so the REST API cannot address `claims` or `claim_results` (R17.5). `engine.critical_cells` is not in `public`, so Supabase's default grants on new `public` objects do not reach it; the explicit revokes still cover it.

Grants the verifier needs from other specs (their owners add them in their own migrations, X10): `select` on `engine.paper_texts` and `public.papers` (resolver); `select` on `engine.cells`, `engine.code_runs`, `engine.executions`, `engine.cell_runs` (code-pulse, PR #2, X10); `select` on `public.runs` and `public.run_stages` (scheduler-events, X10); `select` on `engine.repair_attempts`, `update (fix_status, reject_reason)` on it with the trigger that allows only `works_in_sandbox` -> `rejected_target_constant` with `reject_reason = 'rejected_target_constant'`, and column `insert` on `engine.model_calls` without `prompt_text` and `response_text` (repair-loop, X10); `insert` on `public.findings` in the card schema (reports, X2).

Object storage: paper figures in the `paper_texts` store under `figures/<paper_id>/<claim_id>.png`; produced figures are read from code-pulse's keys in the `main` store.

## Error handling

| Situation | Result |
| --- | --- |
| Model refused for quota | figure and qualitative claims `not_checked` / `model_quota`; numeric comparison completes; extraction that cannot run returns `StageResult(outcome="deferred", details={"reason": "model_quota"})` |
| Model provider error | extraction and mapping: `failed` / `network_external` (scheduler-events retries); figure and qualitative: `not_checked` / `invalid_model_response` |
| Model refused `key_unavailable` (private key unset or rejected for a confidential job) | the whole stage or job returns `failed` / `infrastructure` with `details={"reason": "key_unavailable"}`; no claim result is written and nothing falls back to the public key (necro-rules 7) |
| No finding sink registered (`registry.get_finding_sink` raises `RegistryError`) when a cheat-check finding must be written | `failed` / `infrastructure` (`SinkUnavailable`) before any result is inserted, so a rejection is never stored without its finding |
| `delete_confidential` raises `not_confidential` | the cleanup participant reports failure; nothing is deleted |
| Invalid model JSON | response discarded (R1.2); figure `invalid_model_response` (R9.4) |
| Paper text missing | `paper_text_unavailable` on the stage details (R1.5); every claim path skipped, no results written |
| Database or blob store unavailable | `failed` / `infrastructure` |
| Write of `replicated`/`partial` on a data-missing run | refused by `precedence.decide` and by the check constraint; attempt logged with the claim id (R11.2) |

## Testing strategy

- Unit tests with `verifier.testing` fakes: `FakeModel` (a callable with the `ModelPort` shape; scripted replies; records every call's purpose, tier, `ctx.job_id`, `ctx.confidential` and image count), `FakePaperTexts`, `FakeCells`, `FakeRunOutputs`, `FakeRunFacts`, `FakeFixes`, `FakeFindings`, `InMemoryVerifierStore`. All paper texts, numbers and images are synthetic (generated PNGs from `pillow`, synthetic `.tex` archives and PDFs built in the test).
- Property-based (Hypothesis), required: relative-tolerance comparison (R7: identity, scale invariance, monotonicity, inclusive boundary, model text never changes a numeric verdict); `data_missing` never `replicated`/`partial` (R11) and precedence totality (R11.6); number parse/format round trip (R6.4); tolerance formula and immutability (R2); no value text in `critical_cells`, stage logs, findings or `model_calls` metadata (R5, R14); cheat check exactness, manifest exemption, `%` scaling (R10); no comparison verdict below level 2 (R8.8).
- `db`-marked: migration applies with `core.migrate`; grants per role including `service_role`, `anon`, `authenticated`, `necro_repairer` denied on `claims` and `claim_results` and `necro_reporter` allowed only on `claim_results` (R13, R17); a plain `delete` on `claim_results` as `necro_verifier` fails; `delete_confidential` refuses a public run and is not executable by `anon`, `authenticated`, `service_role` or `necro_repairer` (R11.3, R15.5); check constraints; `PgVerifierStore` parity with the in-memory store; locator immutability trigger; each adapter against a migrated database with synthetic rows in the other specs' tables (`test_verifier_adapters.py`).
- Wiring (`test_verifier_wiring.py`): with scheduler-events' `Registry`, `wire` registers `verifying`, `claim_mapping` and cleanup participant `verifier` in pool `verifier` and a lazy `CriticalCellSource` factory that reads no verifier DSN; it reads no secret; the facade bridge passes `ctx.confidential` unchanged and maps `QuotaExceeded` and `KeyUnavailable` as stated; the finding sink calls `registry.get_finding_sink(DbRole.VERIFIER)` at call time and maps `RegistryError` to `SinkUnavailable`.
- Static tests: import graph (R14.3), no `openai` import, `verifier_private` absent from `supabase/config.toml` exposed schemas (R17.5); a repairer-pool settings object (`NECRO_BLOB_STORES=main`) cannot open the `paper_texts` store that holds `figures/` (R18.4).

## Decisions

1. **Locators from cell sources only.** Choice: a locator (label, ordinal or file name) is fixed during mapping from cell sources, before any output is read. Alternatives: search the output for the paper value or the closest number. Reason: a search would let the verifier pick a matching number (R6.3); fixing the place first keeps the measurement honest.
2. **Partial band per claim kind.** Choice: `VERIFIER_PARTIAL_FACTOR` with per-kind overrides in verifier configuration; recipes cannot change it. Alternative: per recipe (owner's wording). Reason: repair data must not influence verdicts; recorded as Open question 1.
3. **Defense in depth on immutability.** Choice: no `update` and no `delete` grant on `claims` and `claim_results`, check constraints for the data-missing rule, and confidential deletion only through the definer function `verifier_private.delete_confidential`, which refuses a run that is not confidential. Alternatives: application checks only; a direct `delete` grant (lets the role delete a `data_missing` row and insert a new verdict). Reason: necro-rules rule 6 then holds even if code is wrong.
4. **Figures in the paper_texts store.** Choice: reuse resolver's dedicated store (resolver and verifier credentials only). Alternative: a third store. Reason: same access boundary as paper texts, no new credentials to manage.
5. **Rendering with pypdfium2 and pillow.** Choice: add both in an attended first step (W3). Alternatives: pypdf image extraction only (misses vector figures, which most papers use); a system renderer such as poppler (needs Dockerfile changes). Reason: pure wheels for `linux/amd64` and `linux/arm64`, no system packages.
6. **Code-pulse output grants.** code-pulse grants `necro_verifier` `select` on `engine.code_runs`, `engine.executions` and `engine.cell_runs` on PR #2 (X10), and records a level-2 download-budget overrun in `executions.stopped_by` as `budget_exceeded:download` (X11). `PgRunOutputSource` and `PgRunFacts` read only those columns; the adapter step stops and reports if the grants are missing instead of working around them.
7. **The verifier wires itself.** Choice: `verifier/wiring.py` and `verifier/adapters.py` in this plan (X1); scheduler-events only discovers `wire`. Alternatives: scheduler-events writes the adapters (it would import verifier internals and need the verifier's grants in its tests). Reason: each spec owns the code that reads its grants; nothing runs half-wired, because `ready()` is false until every stage of a run type has a handler.
8. **Model access through repair-loop's facade.** Choice: `ModelPort` has the shape of `necromancer_worker.model.complete_json(ctx, purpose, schema, prompt)`, so `job_id` and `confidential` come only from `StageContext` (X3). Alternative: a verifier-side bridge that builds `ModelRequest` itself (a second place where the confidential flag is set). Reason: rule 7 has one entry point; a test pins the flag.

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | papertext, extraction, stage | `test_verifier_extraction.py`, `test_verifier_papertext.py` |
| R2 | numbers, tolerance, config | `test_verifier_tolerance.py` |
| R3 | extraction, qualitative, results | `test_verifier_qualitative.py` |
| R4 | mapping, locators | `test_verifier_mapping.py` |
| R5 | critical | `test_verifier_critical.py` |
| R6 | locators, numbers | `test_verifier_locators.py`, `test_verifier_numbers.py` |
| R7 | compare | `test_verifier_compare.py` |
| R8 | precedence, results | `test_verifier_precedence.py`, `test_verifier_results.py` |
| R9 | figures | `test_verifier_figures.py` |
| R10 | cheat | `test_verifier_cheat.py` |
| R11 | precedence, migration constraints | `test_verifier_precedence.py`, `test_verifier_migration.py` |
| R12 | stage, pg_store | `test_verifier_stage.py`, `test_verifier_pg_store.py` |
| R13 | migration | `test_verifier_migration.py` |
| R14 | boundaries, stage logs, adapters | `test_verifier_boundaries.py`, `test_verifier_stage.py`, `test_verifier_adapters.py` |
| R15 | stage cleanup, `delete_confidential`, facade bridge | `test_verifier_cleanup.py`, `test_verifier_migration.py`, `test_verifier_wiring.py` |
| R16 | stage details | `test_verifier_stage.py` |
| R17 | migration | `test_verifier_migration.py` |
| R18 | figures | `test_verifier_figures.py` |
