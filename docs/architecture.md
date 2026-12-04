# Architecture

This document is rebuilt from the `design.md` file of each spec under `.kiro/specs/`
by `python scripts/update_architecture_doc.py` (the docs updater hook).
Edit the spec designs, not this file.

Product context: [docs/product.md](product.md).

## resolver

Full design: [resolver/design.md](../.kiro/specs/resolver/design.md)

### Overview

The resolver turns a target input (paper, person, institution, sub-unit, notebook, journal submission) into `papers` rows with metadata, authorships, artifacts (code, data, supplementary, notebook) and a stored paper text. It also provides the source adapters (git, Software Heritage, Kaggle, Colab) that code-pulse calls. It is deterministic code: no model call, no import of `necromancer_worker.model` or `openai` (R16.7).

It is built on worker-foundation's `core` package (DC4) and runs before necromancer-mcp exists. External sources are reached through Protocols named after the necromancer-mcp tools, implemented in tests by in-memory fakes, and filled with the necromancer-mcp library later by dependency injection (DC3). Stages are plain functions that scheduler-events wires into the queue later (DC8).

### Architecture

Package `necromancer_worker.resolver` in `services/worker/src/`:

| Module | Purpose | Requirements |
| --- | --- | --- |
| `models.py` | Enums and frozen dataclasses shared by the package | all |
| `config.py` | `ResolverSettings` (defaults below), read through `core.settings` | R4.6, R5.6, R6.2, R16 |
| `deps.py` | `Sources` and `ResolverDeps` dataclasses (dependency injection) | all |
| `inputs.py` | Classify and normalize target inputs | R1 |
| `sources.py` | Protocols for every external source and result types | R16 |
| `fakes.py` | In-memory fakes of every Protocol in `sources.py` and `store.py` | tests |
| `store.py` | `ResolverStore` Protocol, identity merge, `InMemoryResolverStore` | R3, R6, R7, R17 |
| `pg_store.py` | `PostgresResolverStore` on `core.db` (role `necro_resolver`) | R3, R10 |
| `clients/crossref.py`, `clients/ror.py`, `clients/datacite.py`, `clients/github.py` | Worker-side HTTP clients on `core.http` | R2.2, R4.3, R5, R8.3, R9.1, R16 |
| `metadata.py` | Paper metadata merge, dates, authorships | R2 |
| `code_links.py` | GitHub URL extraction and the code link discovery order | R8 |
| `data_links.py` | Data and supplementary links | R9 |
| `paper_text.py` | Download and store arXiv source or open PDF in the dedicated paper-text store; extract PDF text with `pypdf` | R8.7, R10 |
| `paper.py` | `resolve_paper`: metadata, upsert, text, code links, data links | R2, R3, R8, R9, R10 |
| `person.py` | ORCID and GitHub person targets | R4 |
| `institution.py` | ROR institution targets and `institution_search` | R5 |
| `subunit.py` | Affiliation scan, approval, monitoring | R6 |
| `refresh.py` | Re-list a target's works and add new papers | R7 |
| `notebook.py` | Notebook targets | R12 |
| `submission.py` | Journal submission papers and confidential text deletion | R11 |
| `adapters/git.py` | git CLI: head, commit for a date, snapshot, file at path | R15 |
| `adapters/swh.py` | Software Heritage snapshot download | R15.4 |
| `adapters/kaggle.py` | Kaggle CLI notebook and data pulls | R13 |
| `adapters/colab.py` | Drive-hosted Colab download | R14 |
| `targets.py` | `TargetReader` Protocol, `resolve_target` dispatcher | R6.4, R17 |
| `stage.py` | `run_resolving`, `run_resolve_target`, `run_institution_search` | R16.6, R17 |
| `__main__.py` | CLI for manual runs | DC8 |

```mermaid
flowchart LR
  stage[stage.py] --> targets[targets.py]
  targets --> paper[paper.py] & person[person.py] & inst[institution.py] & sub[subunit.py] & nb[notebook.py] & subm[submission.py]
  person & inst & sub --> refresh[refresh.py] --> paper
  paper --> meta[metadata.py] & code[code_links.py] & data[data_links.py] & text[paper_text.py]
  meta & code & data & text & person & inst --> sources[sources.py Protocols]
  sources -.fakes / necromancer-mcp / clients.-> ext[(external)]
  paper & targets --> store[store.py / pg_store.py] --> db[(Postgres)]
  text & subm --> blob[core.blobstore]
  codepulse[code-pulse] --> adapters[adapters/*]
```

Imports allowed: `necromancer_worker.core.*` and modules inside `resolver`. Nothing else in the worker (DC2, DC11).

## link-pulse

Full design: [link-pulse/design.md](../.kiro/specs/link-pulse/design.md)

### Overview

link-pulse checks every link of a paper, classifies it as `alive`, `dead`, `recovered` or `could_not_check`, searches the archives for dead links, records one `link_checks` row per artifact and run with history and transitions, and exposes the same logic to code-pulse as an implementation of `code_pulse.ports.LinkChecker` (W2). It is deterministic code: no model call, no page-text heuristics (R11).

Package: `services/worker/src/necromancer_worker/link_pulse/`. It imports `core`, `code_pulse.types` and `code_pulse.ports` (only in the code-pulse adapter), `necromancer_mcp` (only in the archive adapter), and `scheduler.registry` and `mcp_sources` (only in `wiring.py`). The `link_check` stage runs in the `general` pool as database role `necro_link_pulse`. The repairer pool also holds the `necro_link_pulse` DSN, because repair-loop calls the check-and-recover function through the registered link checker (scheduler-events pool table). link-pulse plugs into the engine through `link_pulse/wiring.py` and keeps its Postgres adapters in `link_pulse/adapters.py` (X1).

### Architecture

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | `LinkState`, `Reason`, `SourceName`, `SourceStatus`, `OverallRecovery`, `Transition`, `LinkArtifact`, `Hop`, `ProbeResult`, `RecoveryResult`, `CheckResult` | all |
| `config.py` | `LinkPulseSettings.from_env` | R2.1, R3, R12 |
| `classify.py` | Pure: hop chain -> state and reason | R2 |
| `addresses.py` | Pure: is an IP address global; host resolution result -> allowed or `blocked_address` | R12.7 |
| `probe.py` | HTTP probing: HEAD then GET confirmation, manual redirects, address guard and pinning per hop, body cap, retries, per-host rate limit, DNS check | R2, R3, R12.1-R12.4, R12.7 |
| `special.py` | GitHub repository lookup and DOI resolution rules | R2.6, R2.7 |
| `sources.py` | Archive Protocols and result types; `fakes.py` implements them | R4, R5 |
| `figshare.py` | figshare client on `core.http` | R4, R12.5 |
| `mcp_adapter.py` | necromancer-mcp library -> Wayback, Zenodo, Software Heritage Protocols | R4, R5 (W2) |
| `applicability.py` | Pure: applicable sources per link kind; overall status; `lost` | R6 |
| `matching.py` | Pure: Zenodo and figshare record matching and rejected candidates | R4.3, R4.4, R4.7 |
| `recovery.py` | Recovery search in order, stop at the first match | R4, R5, R6.1-R6.3 |
| `history.py` | Pure: reference state and transition | R8 |
| `store.py` | `LinkCheckStore` Protocol and in-memory store | R1.2, R8.1, R9.2, R10, R13 |
| `findings.py` | Cards in reports' `CARD_SCHEMA` shape; `FindingSink` Protocol and fake | R7 |
| `checker.py` | `check_and_recover(...)`: the one library function | R1.3, R6.3, R9, R10 |
| `artifacts.py` | `ArtifactReader` Protocol and in-memory fake | R1.1, R4.3 |
| `adapters.py` | `PgLinkCheckStore`, `PgArtifactReader` (incl. known checksums from `engine.downloads`), `RegistryFindingSink` | R1.1, R1.2, R4.3, R7, R10, R13 |
| `stage.py` | `make_run_link_check(deps)` -> `run_link_check(ctx)` | R1, R10.4 |
| `code_pulse_port.py` | `LinkPulseChecker` implementing `code_pulse.ports.LinkChecker` | R10.2 (W2) |
| `cleanup.py` | Cleanup participant `link_pulse` | R13 |
| `wiring.py` | `wire(registry, env)` for scheduler-events | X1 |
| `__main__.py` | `core.stage.run_cli("link_check", make_run_link_check(build_deps(env)))` | DC8 |

```mermaid
flowchart LR
  stage[stage.run_link_check] --> checker
  cp[code-pulse / repair-loop via LinkPulseChecker] --> checker[checker.check_and_recover]
  checker --> store[(engine.link_checks)]
  checker --> probe[probe + addresses + classify + special]
  checker -->|dead| recovery
  recovery --> app[applicability] & match[matching]
  recovery --> wb[Wayback] & zn[Zenodo] & fs[figshare] & sh[Software Heritage]
  checker --> history
  checker --> sink["registry.get_finding_sink(DbRole.LINK_PULSE) -> findings"]
```

## code-pulse

Full design: [code-pulse/design.md](../.kiro/specs/code-pulse/design.md)

### Overview

code-pulse implements the run stages `building_environment` and `running`: fetch the code snapshot at the right revision, scan it (level 0), extract dependencies, choose the Python version, build the environment with the time machine and the install chain, cache it by lock hash, pre-download data, and execute notebooks in a locked-down sandbox at levels 1-3. It also runs the current-version check (R21), offers the trial service the repairer uses (R18), and deletes a confidential run's files when `confidential_cleanup` runs (R19).

The design is deliberately boring: plain functions over small Protocols, stdlib parsing where it is enough, Docker as the only isolation layer, and one small allow-listing proxy in front of the Docker socket. Everything that touches the network, the container engine or another spec's tables sits behind a Protocol with an in-memory fake, so the whole stage logic is testable without Docker, Postgres or the internet (DC5, DC6, DC11).

Builds on worker-foundation (`necromancer_worker.core`: `settings`, `http`, `cache`, `db`, `migrate`, `blobstore`, `stage`, `clock`, `logging`, `ids`). Does not import `resolver`, `link_pulse`, `repair`, `verifier`, `reports` or `scheduler` (DC11); their data and functions are reached through the Protocols in `code_pulse.ports`.

### Architecture

#### Module map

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

#### Flow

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

## repair-loop

Full design: [repair-loop/design.md](../.kiro/specs/repair-loop/design.md)

### Overview

repair-loop implements the `repairing` stage, the `recipe_learning` job, the repair part of `confidential_cleanup`, and the model package `necromancer_worker.model`: the adapter every LLM caller in the engine uses and the `complete_json` / `complete_text` facade that the verifier and reports call (X3).

A repair works through one failing signature at a time in a fixed order: recipes first (no model call), then deterministic engine rules per breakage type, then the repair agent (large model, two tools only), then a diagnosis report. Every candidate fix, whatever its source (`recipe`, `rule` or `model`), passes the cell-protection and literal guards in `try_proposal` before it reaches the working copy or the sandbox (X15), and it is tried through code-pulse's trial service before its status can be `works_in_sandbox`. The repairer never sees the paper's target numbers. Its process has no credentials for `claims`, `claim_results` or the `paper_texts` blob store, and its prompt builder reads only cell sources, masked error text and environment information.

The design builds on fixed interfaces:
- worker-foundation's `core`: `settings`, `http.HttpClient`, `db.connect(DbRole.REPAIRER)`, `migrate`, `blobstore`, `stage.StageContext/StageResult/run_cli`, `clock`, `logging`, `ids`.
- code-pulse's trial service (`code_pulse.repair_service`: `try_fix(run_id, fix, deps)`, `run_cell(run_id, fix, cell_id, deps)`, `request_predownload`, `environment_info`, all with `TrialDeps` connecting as `necro_code_pulse`, X11), its tables `engine.cells`, `engine.cell_runs`, `engine.executions`, `engine.environments`, `engine.code_runs`, and its import-to-package table.
- link-pulse's check-and-recover function, reached through the `code_pulse.ports.LinkChecker` factory that link-pulse registers in the scheduler `Registry` (`check_and_recover(artifact, run_id, *, force_fresh=False) -> LinkResult`, with `recovery_ref`).
- scheduler-events' `Registry` (stage, job and cleanup registrations, the `link_checker` factory and the `finding_sink` slot) and its `CleanupTarget` / `CleanupResult` types (X1).
- reports' production `FindingSink` (`add_finding(run_id, card)`, cards in `CARD_SCHEMA`), reached through `registry.finding_sink` (X2).

All of these are reached through Protocols in `repair.ports` with fakes in `repair.testing`. Only `repair.adapters` imports `code_pulse`, and only `repair.wiring` imports `scheduler`.

### Architecture

#### Module map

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

#### Flow of one repair stage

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

## verifier

Full design: [verifier/design.md](../.kiro/specs/verifier/design.md)

### Overview

The verifier decides by measurement whether a run reproduced the paper. It has two entry points that its own `wiring.py` registers with scheduler-events' `Registry` in pool `verifier` (DC8, X1): the `claim_mapping` job (extract claims when none exist for the paper's text hash, map each claim to its producing cell, write `critical_cells`) and the `verifying` stage (cheat check over repair diffs, then one verdict per claim with the precedence of R11.6). A third function is the verifier's `confidential_cleanup` participant. Numeric verdicts are pure `Decimal` arithmetic; the model is used only for claim extraction, the mapping fallback, figure comparison and qualitative claims, always through `ModelPort`, which is repair-loop's facade `necromancer_worker.model.complete_json` (X3).

The verifier builds on worker-foundation's `core` (settings, blob stores, db roles, stage contract) and reads resolver, code-pulse, scheduler-events and repair-loop data only through its own Protocols with fakes (DC3, DC11). Their Postgres implementations live in the verifier's own `adapters.py` (X1). It never imports `repair`, and nothing in `repair` imports it (R14.3).

### Architecture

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

## reports

Full design: [reports/design.md](../.kiro/specs/reports/design.md)

### Overview

The reporter turns a finished run into an immutable report: a report JSON validated against a versioned JSON Schema, its diff against the previous report, finding cards, a PDF, badge data, a resurrection spec and, when something changed, a `notifications` outbox row that reports' delivery jobs send to Slack (incoming webhook), Discord (webhook) or Telegram (Bot API `sendMessage`). It also owns the public labels, the `paper_status` view the panel reads, the `findings` table with its card schema and production `FindingSink`, the `check_failures` record and secret masking of every report output, using code-pulse's shared pattern list.

Facts come in through Protocols with fakes (scheduler-events' runs, stages and jobs, link-pulse's link checks, repair-loop's fixes, code-pulse's environments and executions, resolver's papers and artifacts, verifier's `claim_results`, web-panel's channel destinations); the builder is a pure function from those facts to the report JSON. Model text (summary prose and the "why" of findings) goes through repair-loop's facade `necromancer_worker.model.complete_text` and is discarded whenever it adds a fact. Stages and job handlers are plain functions (DC8); reports' own `wiring.py` registers them with scheduler-events' `Registry`, and `adapters.py` holds the Postgres implementations of every port (X1).

### Architecture

Package `necromancer_worker.reports` in `services/worker/src/`:

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | Enums and frozen dataclasses of report inputs and outputs | all |
| `config.py` | `ReportsSettings` from `core.settings` | R3, R14, R15, R16 |
| `labels.py` | Public labels, level labels, reason-code text, banned phrases, aggregate templates | R2.2, R13 |
| `ports.py` | Protocols: `RunFacts`, `LinkFacts`, `FixFacts`, `CodeFacts`, `PaperFacts`, `ClaimResultsSource`, `TextModelPort`, `FollowUpEnqueuer`, `ReportStore`, `OutboxStore`, `ChannelDestinations` | all |
| `testing.py` | In-memory fakes of every port | tests |
| `schema/report.schema.json` | Report JSON Schema (draft 2020-12), version `1` | R1.2, R9.4 |
| `schema.py` | Load and validate the schema, plus semantic checks | R1.2, R9.4 |
| `findings.py` | `CARD_SCHEMA`, validation, priority, ordering, evidence and snippet extraction | R3, R4, R5 |
| `masking.py` | Masking of every text field with code-pulse's list and engine secret values | R12 |
| `sections.py` | Summary, Findings, Environment, Links, Result comparison builders | R2, R6, R7, R8, R9 |
| `text.py` | Small-model prose with the fact guard and template fallback | R11 |
| `diff.py` | Report diff | R10 |
| `builder.py` | `build_report` (pure): sections, diff, masking, badge data, resurrection spec input | R1, R17, R19 |
| `badge.py` | Badge data | R19 |
| `resurrection.py` | Resurrection spec documents | R18 |
| `pdf.py` | PDF rendering with reportlab | R14 |
| `messages.py` | Notification text, digest grouping, channel formatting | R15, R16.2 |
| `outbox.py` | Outbox lifecycle on `OutboxStore` | R15.1, R15.7, R16.1, R16.3-R16.6 |
| `delivery.py` | Slack, Discord and Telegram senders and `deliver(notification_id)` used by the three delivery job kinds | R16.5, R16.7-R16.9 |
| `stage.py` | `run_reported`, `run_render_pdf`, `run_notify`, `run_notify_digest`, `run_check_failed_notice`, `delete_confidential` | R1, R14, R15, R16, R17, R19 |
| `pg_store.py` | Postgres `ReportStore` and `OutboxStore` over reports' own tables (role `necro_reporter`) | R1, R16, R20 |
| `finding_sink.py` | `PgFindingSink`: the production `FindingSink` for every stage (X2) | R3.1, R3.2, R12 |
| `adapters.py` | Postgres implementations of the ports over other specs' tables (X1) | R1, R7, R8, R15.8, R16.7 |
| `wiring.py` | `wire(registry, env)`: stage, job kinds, `ReportStatusSource`, cleanup participant, `finding_sink` | X1, X4 |
| `__main__.py` | CLI running one handler for one job (`core.stage.run_cli`) | DC8 |

```mermaid
flowchart LR
  facts[adapters: runs, links, fixes, env, paper, claim_results] --> builder[builder.build_report]
  builder --> sections & diff & badge & resurrection
  builder --> mask[masking] --> schema[schema.validate] --> store[(reports, badges, resurrection_specs)]
  stages[link_check, repairing, verifying, reported] --> sink[PgFindingSink] --> findings[(findings)]
  store --> pdf[pdf.render] --> blob[(reports store)]
  store --> msg[messages] --> outbox[(engine.notifications)] --> delivery[notify / notify_digest / check_failed_notice jobs] --> slack & discord & telegram
  text[text.py via model.complete_text] --> builder
```

Imports allowed: `necromancer_worker.core.*`, modules inside `reports`, and `necromancer_worker.code_pulse.secrets_mask` (the shared pattern list, D16). `wiring.py` may also import `necromancer_worker.model` (the text facade) and `necromancer_worker.scheduler.types` / `registry` (the `Registry` API, `Pool`, `JobKind`, `CleanupTarget`, `CleanupResult`). No module imports `openai`. `wiring.py` imports `adapters.py` and the model facade inside `wire()` and only when the process runs pool `verifier` or `all`, so a repairer or general process that loads reports' wiring for the finding sink never imports the module that reads `claim_results` (rule 4 stays physical).

#### Pools, roles and stores (X4)

| Pool | What reports runs there | Credentials it uses |
| --- | --- | --- |
| `verifier` | stage `reported`; job kinds `render_pdf`, `notify`, `notify_digest`, `check_failed_notice`; cleanup participant `reports` | `NECRO_DB_URL_REPORTER`; blob store `reports`; `OPENAI_API_KEY_*` through the model facade; `TELEGRAM_BOT_TOKEN` |
| `general` | `PgFindingSink` for `link_check` cards; the `ReportStatusSource` read by the cleanup sweep | `NECRO_DB_URL_LINK_PULSE`; `NECRO_DB_URL_SCHEDULER` (select on `reports (id, run_id, pdf_state)`) |
| `repairer` | `PgFindingSink` for `repairing` cards | `NECRO_DB_URL_REPAIRER` (insert on `findings` only) |

The general pool holds no reporter DSN, no `reports` store and no model key. The `reports` store lives only in the verifier pool, so the repairer process has neither the store nor its credentials (R18.3). Stage logs of every reports handler are written by scheduler-events' executor to `logs/<run_id>/<stage>.log` in store `reports`, since they run in pool `verifier` (X8); reports never deletes them.

## web-panel

Full design: [web-panel/design.md](../.kiro/specs/web-panel/design.md)

### Overview

The panel is a Next.js App Router application in `apps/web` (React, TypeScript strict, Tailwind CSS, shadcn/ui), deployed on Vercel, on top of Supabase (Postgres with RLS, Auth, Storage, Realtime). It reads Supabase, writes the panel's own tables and enqueues jobs only through scheduler-events' `public.enqueue_job`; it never runs engine code (R17). Server Components render every page; Client Components are used only for interactive parts (tabs, forms, copy buttons, live timeline, counter).

Built state (2026-12-03): the scaffold, the design system and every screen's markup already exist in `apps/web` and are documented in `DESIGN.md` (repo root), which wins on any visual detail. The pages `/explore`, `/p/[paperId]`, `/targets/[id]`, `/targets/new`, `/design`, `not-found` and `error` read typed fixtures from `lib/demo/` (real metadata of the demo papers, synthetic histories and reports, always shown with `IllustrativeNote`), `/targets/new` has a stub Server Action, and `/` redirects to `/explore`. The plan builds on this: each step swaps a page's fixtures for a typed read in `lib/queries/*` (or an enqueue call) and keeps the components and their props, and it never restyles. Next.js runs with Cache Components on and Partial Prefetching off (`next.config.ts`): with it on, an unknown dynamic id was answered with a 200 fallback shell before `notFound()` ran, so non-public papers would not return 404 (R15.3, R14.3). That setting stays off, and pages that read `searchParams` stream behind a `loading.tsx` boundary.

Security model in one paragraph: the browser holds only the Supabase URL and anon key (R5). Signed-in reads go through RLS policies this spec adds to its own tables and to the resolver, scheduler-events and reports tables the panel reads. Anonymous reads go only through security-definer functions owned by this spec that expose public papers (not confidential, no accepted removal request); `anon` has no privilege on any table. Supabase's default privileges are revoked explicitly on every object this spec creates (X10). The service role key is used only in `server-only` modules for five things: issuing a session after ORCID sign-in and writing `users.orcid` and `users.sign_in_method`, writing channel destinations, calling `request_removal`, and signing private Storage URLs (PDF, resurrection spec, stage logs) after an RLS-checked read. The panel holds no model provider key and never decides whether a confidential job may run (X14).

### Architecture

```
apps/web/                                   # [built] = exists today (on fixtures); an untagged path is [new]
  package.json, package-lock.json         # [built] exact pins: Next.js 16.5.0, React 19, Tailwind CSS 4,
                                          #   shadcn 4.24.0 (Radix), motion, lucide-react, sonner;
                                          #   scripts dev, build, start, lint, typecheck
  next.config.ts                          # [built] cacheComponents: true, partialPrefetching: false
  tsconfig.json, eslint.config.mjs        # [built] eslint.config.mjs holds the import boundary rule
  components.json, postcss.config.mjs     # [built] shadcn; Tailwind 4 through @tailwindcss/turbopack
  playwright.config.ts                    # [new] step 1 (projects unit and e2e)
  app/
    layout.tsx, template.tsx, globals.css # [built] Archive after hours tokens, fonts (Literata,
                                          #   Spline Sans Mono), page transition; EngineBanner joins in t28
    not-found.tsx, error.tsx, icon.svg    # [built]
    page.tsx                              # [built] redirects to /explore; t19 replaces it with the landing (R1)
    design/                               # [built] /design: every component and state, motion spec
    explore/page.tsx, explore/loading.tsx # [built] public board on fixtures; t19 reads public_board()
    p/[paperId]/                          # [built] public health page on fixtures (R10, R14, R15); unknown id -> 404
    targets/new/                          # [built] add-target form, stub Server Action (R6, R7)
    targets/[id]/                         # [built] person and institution register on fixtures; t16 adds settings
    sign-in/page.tsx, auth/callback/route.ts, auth/confirm/route.ts            # [new]
    auth/orcid/start/route.ts, auth/orcid/callback/route.ts                    # [new]
    settings/account/page.tsx               # [new] ORCID linking (R3)
    targets/page.tsx, targets/[id]/approval/page.tsx                           # [new]
    board/page.tsx                          # [new] own pulse board (R9)
    papers/[paperId]/reports/page.tsx       # history (R12)
    reports/[reportId]/page.tsx, reports/[reportId]/pdf/route.ts, reports/[reportId]/spec/page.tsx
    runs/[runId]/page.tsx, runs/[runId]/logs/[stageId]/route.ts   # timeline and log link (R13)
    badge/[paperId]/route.ts, badge/criteria/page.tsx   # [new] badge (R14)
    spaces/page.tsx, spaces/[spaceId]/page.tsx          # [new] journal spaces (R16)
    operator/removals/page.tsx              # [new] removal review (R10.6)
  components/                               # all [built] unless marked [new]; props are kept when data is wired
    ui/                                     # shadcn/ui on Radix: button, badge, card, table, tabs, input, label,
                                            #   select, radio-group, skeleton, tooltip, dialog, toggle-group, toggle,
                                            #   scroll-area, collapsible, alert, separator, sonner, textarea
    status/StatusBadge.tsx (+ LabelGlyph), status/EcgTrace.tsx, status/PulseLine.tsx,
    status/PulseHistory.tsx, status/FailedCheckNote.tsx
    common/AccessionTag.tsx, SpecimenFields.tsx, BreakableText.tsx, CopyButton.tsx, EmptyState.tsx,
    common/ErrorState.tsx, IllustrativeNote.tsx, PaperSkeleton.tsx, SiteHeader.tsx, SiteNav.tsx,
    common/SiteFooter.tsx, MotionProvider.tsx
    common/EngineBanner.tsx, common/QueuedNotice.tsx                           # [new]
    report/FindingCard.tsx, DiffView.tsx, ClaimTable.tsx, EnvironmentList.tsx, LinksSection.tsx,
    report/CurrentVersion.tsx, BadgePreview.tsx, RemovalRequest.tsx
    targets/AddTargetTabs.tsx, targets/IntakeSlip.tsx, targets/detect-format.ts
    targets/ApprovalScreen.tsx, targets/TargetSettingsForm.tsx                 # [new]
    board/BoardTable.tsx, board/BoardFilters.tsx, board/board-filter.ts
    landing/LiveCounter.tsx                 # landing/LinkBox.tsx is [new]
    timeline/Timeline.tsx
  lib/
    demo/index.ts, papers.ts, synthetic.ts, emogi-report.ts   # [built] fixtures the pages read until a step swaps them
    types.ts, labels.ts, format.ts, motion.ts, utils.ts      # [built] shared types; label-to-glyph map (labels come
                                                             #   from data); dates, accessionNumber, SPECIMEN_TERMS; motion tokens
    supabase/server.ts, supabase/browser.ts, supabase/admin.ts (server-only), env.ts   # [new]
    inputs.ts           # [new] classify DOI, arXiv, ORCID (checksum), GitHub profile, notebook URLs, ROR
    enqueue.ts          # [new] typed wrapper of public.enqueue_job
    orcid.ts            # [new] ORCID OAuth client (server-only)
    destinations.ts     # channel destination validation and masking
    removal.ts          # IP hashing and request submission (server-only)
    signed-urls.ts      # key-prefix checks and signed Storage URLs (server-only)
    live.ts             # Realtime subscription with polling fallback
    queries/*.ts        # typed reads per page
  tests/
    unit/*.spec.ts      # Playwright runner, no browser (pure lib tests)
    e2e/*.spec.ts       # Playwright against the local Supabase stack
    e2e/global-setup.ts, e2e/seed.ts, e2e/helpers.ts, e2e/fakes/orcid-server.ts
supabase/
  config.toml           # owned by web-panel (Auth providers, exposed schemas, local buckets)
  migrations/20261205030000_web-panel_tables.sql
  migrations/20261205030100_web-panel_rls.sql
  migrations/20261205030200_web-panel_public_api.sql   # six public functions, incl. public_counters()
  migrations/20261205030300_web-panel_removals.sql
```

```mermaid
flowchart LR
  browser[Browser: anon key only] --> rsc[Server Components / Route Handlers]
  rsc -->|user session, RLS| db[(Supabase Postgres)]
  rsc -->|anon| fns[public definer functions]
  rsc -->|server-only service role| admin[ORCID session and link, destinations, removals, signed URLs]
  rsc -->|rpc, user session| enqueue[public.enqueue_job]
  browser -->|Realtime / polling| live[run_stages, paper counter]
```

Boundary: an ESLint `no-restricted-imports` rule forbids any import resolving into `services/`, `packages/` or `scripts/`, and `lib/supabase/admin.ts`, `lib/orcid.ts`, `lib/removal.ts`, `lib/signed-urls.ts` start with `import "server-only"` (R5.3, R17.1).

## scheduler-events

Full design: [scheduler-events/design.md](../.kiro/specs/scheduler-events/design.md)

### Overview

scheduler-events turns the stage functions of the other specs into a running engine: a Postgres job table consumed with `FOR UPDATE SKIP LOCKED`, the run state machine with one record per stage, the outcome rule with reason codes, infrastructure retries that end in `check_failed`, per-target schedules and missed-job catch-up, the ecosystem event trigger, journal submission intake, the daily run limit, the run-derived jobs (`claim_mapping`, `recipe_learning`, `confidential_cleanup`, `render_pdf`, `notify`, `check_failed_notice`), the `notify_digest` tick, and the wiring of every stage function. It provides the Postgres adapters of the two specs it imports directly: code-pulse's `RunLevelWriter`, `PaperStore` and `CodeSource`, and the resolver's `TargetReader` (W2). It writes no adapter for the ports of link-pulse, repair-loop, verifier or reports; each of those ships `necromancer_worker.<sub>.wiring` and `<sub>.adapters` (X1, Decision 3).

The design keeps the decisions in pure Python (state machine, outcome rule, retry budget, claimability, levels, confidential flag) and the shared state in Postgres. Every decision function has an in-memory twin used by unit and property tests; the Postgres store is checked against the in-memory store on generated cases (parity tests).

Package: `services/worker/src/necromancer_worker/scheduler/`. It imports `core`, and in its `wiring` and `adapters` modules only, `resolver`, `code_pulse` and `mcp_sources`; `registry.py` names `code_pulse.ports` types under `typing.TYPE_CHECKING` only. It never imports `openai` or `model`.

### Architecture

#### Worker pools and database roles

Each worker process runs one pool, chosen by `NECRO_WORKER_POOL`, and connects to the queue with that pool's database role. The pool is derived in SQL from `current_user` (`engine.role_pools`), never from an argument.

| Pool | Queue role | Handles | Process holds |
| --- | --- | --- | --- |
| `general` | `necro_scheduler` | run stages `resolving`, `link_check`, `building_environment`, `running` and phase `route`; jobs `resolve_target`, `institution_search`, `target_check`, `ecosystem_scan`, `confidential_cleanup` phase `general`; schedule ticks and sweeps | DSNs of scheduler, resolver, link-pulse, code-pulse; blob stores `main`, `paper_texts`; no `OPENAI_*`, no reporter DSN, no `reports` store, no notification secrets |
| `verifier` | `necro_verifier` | run stages `verifying`, `reported`; jobs `claim_mapping`, `render_pdf`, `notify`, `notify_digest`, `check_failed_notice`, `confidential_cleanup` phase `verifier` | DSNs of verifier and reporter; stores `main`, `paper_texts`, `reports`; `OPENAI_API_KEY_PUBLIC`, `OPENAI_API_KEY_PRIVATE`; notification secrets (`TELEGRAM_BOT_TOKEN` and reports' other channel variables) |
| `repairer` | `necro_repairer` | run stage `repairing`; jobs `recipe_learning`, `confidential_cleanup` phase `repairer` | DSNs of repairer, code-pulse, link-pulse (repair-loop Decision 3); store `main` only (`NECRO_BLOB_STORES=main`); `OPENAI_API_KEY_PUBLIC`, `OPENAI_API_KEY_PRIVATE` |
| `all` | none | everything, on `InMemorySchedulerStore` only | tests and local dry runs; refuses a Postgres store and `NECRO_ENV=production` |

A run job carries its current stage in `jobs.phase`. When a stage of another pool is next, the job is re-queued with that phase, and only that pool can claim it. This keeps necro-rules 2 and 4 physical: the repairer process never has the paper-text store, the `reports` store, the verifier's role or a claim (Decision 1). Each pool is one compose service with an explicit environment allow-list; only `worker-verifier` and `worker-repairer` receive model keys (Decision 9).

Pools other than `general` never write run state. They run their stage and call `engine.complete_phase`, which stores the `StageResult` on a new `run_stages` row and moves the job to phase `route`; a `general` worker then applies the state machine (Decision 2).

#### Module map

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | `JobKind`, `JobStatus`, `RequestSource`, `RunType`, `Pool`, `Phase`, `Outcome`, `ReasonCode`, `ClosedReason`; dataclasses `Job`, `Run`, `StageRow`, `EnqueueRequest`, `EnqueueResult`, `CleanupTarget`, `CleanupResult`; Protocols `CardSink`, `FollowUpEnqueuer` | all |
| `config.py` | `SchedulerSettings.from_env` (defaults below); `config_row()` mirrored into `engine.scheduler_config` (`necro_scheduler` only reads that table and rewrites it through the definer function `engine.set_scheduler_config`) | R2, R8, R9, R14, R17, R20.8, R23.3 |
| `statemachine.py` | Pure stage order per run type, `next_step(run, event) -> Step` | R4, R12.2, R12.3, R12.5 |
| `outcome.py` | Pure outcome and reason-code rule over a run's stage results | R7 |
| `retry.py` | Pure backoff and shared retry budget | R8.1, R8.7, R12.1, R12.4, R20.5 |
| `claimability.py` | Pure claim rules: pool, priority, night window, one open run per paper, daily limit, `earliest_run_at` | R2, R6, R13.2, R17 |
| `levels.py` | Requested level, job-kind and caller rules; enqueue validation; `dedupe_key`; `derive_confidential` | R3.3, R3.5, R3.9, R18, R22.1 |
| `store.py` | `SchedulerStore` Protocol; `InMemorySchedulerStore` using the pure rules | R1, R5, R6, R13, R22 |
| `queue.py` | `QueueClient` over the SQL queue functions; `PgFollowUpEnqueuer` | R1, R13, R14, R23.5 |
| `pg_store.py` | `PgSchedulerStore` (role `necro_scheduler`) | R1, R3-R10, R15-R22 |
| `enqueue.py` | `enqueue(req)` over `public.enqueue_job` and the same Python rules for the in-memory store | R3, R16.9, R17.4, R18, R22.1 |
| `interpret.py` | Map each stage's `StageResult` to a state-machine event; reads `engine.code_runs` for level facts | R4.7, R4.9, R7.1 |
| `router.py` | Apply an event: transitions, retries, deferral, outcome, closing, run-derived jobs | R4-R8, R12, R13, R19, R20, R23.2, R23.4 |
| `executor.py` | Run one claimed job phase: build `StageContext` from the job, call the handler, capture logs and cost, record the result | R4.3, R5.2, R15.3, R20.2 |
| `logs.py` | Per-stage log capture into the pool's log store | R4.3, R21.5 |
| `costs.py` | Cost from `StageResult.details["cost"]`; run totals | R15 |
| `registry.py` | `Registry`: stage, job and cleanup factories per pool, providers (`finding_sink`, `link_checker`, `critical_cells`, `report_status`), follow-up enqueuer; readiness | R14.1, X1 |
| `wiring/__init__.py`, `wiring/resolver.py`, `wiring/code_pulse.py` | Discovery of `<subpackage>.wiring`; resolver and code-pulse wiring | W2 |
| `adapters/target_reader.py` | `PgTargetReader` (resolver's `TargetReader`) | R9.3, W2 |
| `adapters/paper_store.py`, `adapters/code_source.py`, `adapters/run_level_writer.py` | code-pulse ports (the `CriticalCellSource` is the verifier's, registered through `registry.critical_cells`; the scheduler ships none, X1) | R4.6, R16.3, W2 |
| `worker.py` | Worker loop, lease renewal thread, stop signal, heartbeat | R1.3, R14 |
| `schedules.py` | `target_schedules` due computation, tick, first due after `resolve_target`, catch-up, `notify_digest` tick | R3.8, R9, R10, R22.4, R23.3 |
| `target_check.py` | `target_check` handler | R3.6, R22.4 |
| `clients/pypi.py`, `clients/eol.py` | PyPI JSON and Python end-of-life clients on `core.http` | R11.6 |
| `ecosystem.py` | `ecosystem_scan` handler | R11, R22.4 |
| `intake/signature.py`, `intake/payload.py`, `intake/service.py`, `intake/http.py` | Webhook verification, payload schema, intake logic, WSGI app | R16 |
| `cleanup.py` | `confidential_cleanup` eligibility, sweep, phases, re-sweep and operator alert; intake payload and stage log deletion | R16.8, R20.4, R20.6-R20.9, R21 |
| `__main__.py` | `worker`, `tick`, `enqueue`, `serve-intake` subcommands | DC8 |

```mermaid
flowchart LR
  panel[panel / Crew] -->|public.enqueue_job| jobs[(public.jobs)]
  ojs[OJS / Crew bridge] -->|HMAC POST| intake[intake service] -->|public.enqueue_job| jobs
  tick[ticks, catch-up, digests, cleanup sweep] --> jobs
  jobs -->|engine.claim_job SKIP LOCKED| g[general worker] & v[verifier worker] & r[repairer worker]
  g & v & r -->|engine.complete_phase| route[phase route]
  route -->|general: router.py| runs[(runs, run_stages)]
  route -->|engine.enqueue_follow_up| jobs
  v -->|notify via engine.enqueue_follow_up| jobs
```

## necromancer-mcp

Full design: [necromancer-mcp/design.md](../.kiro/specs/necromancer-mcp/design.md)

### Overview

`packages/necromancer-mcp` is one uv project (distribution `necromancer-mcp`, package `necromancer_mcp`, Python 3.12, src layout) with two entry points over one code path: a typed, synchronous library of read-only clients for the Wayback Machine, Software Heritage, Zenodo, arXiv and OpenAlex, and a local stdio MCP server that exposes each library operation as a tool with the same name (R1). The worker imports the library; Kiro, Crew and necro-scout start the server.

The package imports nothing from `services/worker` (R1.3), so it carries its own small HTTP layer (timeout, per-source rate limit, backoff with jitter, `Retry-After`) and its own SQLite cache instead of `necromancer_worker.core`. The worker-side mapping from library results to the resolver's source Protocols lives in a small worker subpackage `necromancer_worker.mcp_sources` that this spec's plan adds after the attended step that makes the package a worker dependency (Decision 2). link-pulse maps the library to its own Protocols in its own plan (W2).

### Architecture

```
packages/necromancer-mcp/
  pyproject.toml   uv.lock   README.md
  src/necromancer_mcp/
    __init__.py  py.typed
    results.py      # Ok / NotFound / Unavailable / InvalidInput, Provenance, Page
    config.py       # McpSettings from the environment
    validate.py     # DOI, arXiv ID, ORCID iD, ROR ID, URL, SWHID, cursor checks
    transport.py    # HttpPolicy, RateLimiter, Fetcher (httpx), classify_response
    cache.py        # SQLite TTL cache, result-status aware
    wayback.py  swh.py  zenodo.py  arxiv.py  openalex.py
    client.py       # Necromancer: one facade object holding the five clients
    server.py       # MCP tools (mcp SDK, stdio), paging cap, download directory check
    __main__.py     # console entry: necromancer-mcp
  tests/test_<module>.py

services/worker/src/necromancer_worker/mcp_sources/
  __init__.py      # client_from_env(env)
  resolver.py      # McpOpenAlexSource, McpArxivSource, McpZenodoSource, McpSoftwareHeritageSource, ResolverMcpSources
```

```mermaid
flowchart LR
  kiro[Kiro / Crew / scout] -->|stdio MCP| server[server.py]
  worker[necromancer_worker.mcp_sources / link_pulse.mcp_adapter] -->|import| client[client.py]
  server --> client
  client --> wb[wayback] & sh[swh] & zn[zenodo] & ax[arxiv] & oa[openalex]
  wb & sh & zn & ax & oa --> fetch[transport.Fetcher] --> cache[cache.py]
  fetch -->|httpx GET; Vault POST| ext[(external APIs)]
```

Import rules (test `test_boundaries.py`): `necromancer_mcp` imports no `necromancer_worker`, `apps`, `scripts` module (R1.3); only `server.py` and `__main__.py` import `mcp`; only `transport.py` imports `httpx`.

## worker-foundation

Full design: [worker-foundation/design.md](../.kiro/specs/worker-foundation/design.md)

### Overview

worker-foundation creates the `services/worker` uv project and its `core` subpackage, the first migration (roles and private schemas), the worker image and the CI wiring. Every later engine spec (resolver, link-pulse, code-pulse, repair-loop, verifier, reports, scheduler-events) imports `core` and nothing else from this spec. `core` is small, synchronous and dependency-light: httpx for HTTP, psycopg 3 for Postgres, boto3 for S3-compatible storage, stdlib for the rest.

Step 1 (project file and lock file) and the migration step are attended; every other step only edits files and passes `python scripts/verify.py`.

### Architecture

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
