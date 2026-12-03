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
| `ports.py` | Protocols for everything outside code-pulse: `PaperStore`, `CodeSource`, `LinkChecker`, `CriticalCellSource`, `JobControl`, `PackageIndex`, plus code-pulse's own `CodePulseStore` | R1, R4, R10, R16 |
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
