# Requirements Document: code-pulse

## Introduction

The code pulse fetches a paper's code, rebuilds the environment as of the publication date and runs the notebook inside an isolated sandbox. It implements the run stages `building_environment` and `running` of a `code_pulse` or `full_replication` run: code snapshot fetch, the level-0 static scan, dependency extraction, Python version choice, the time machine (`uv --exclude-newer`), the install chain, the environment cache, data pre-download, the sandbox runner (the only module that starts containers), papermill execution and verification levels 0-3. It also deletes confidential code after the run. Scope is CPU-only Python/Jupyter notebooks; repos that need GPUs and R, Stata or Julia notebooks are out of scope.

Not covered here: resolving targets, papers, artifacts and source adapters (resolver); link states and the check-and-recover function (link-pulse); repairing errors, error signatures, cell labels and the model adapter (repair-loop); claim extraction, the critical-cell set and comparison (verifier); report rendering, including the Environment section (reports); the job queue, run state machine, retries, final-outcome decision and the night queue (scheduler-events). Code lives in `services/worker` (environment, cache, execution, sandbox runner) and `services/sandbox` (images and execution policy).

Tables: owns `cells` (cell identifier, notebook path, source, snapshot id, order; cited by verifier, repair-loop and reports), `environments` (lock-file hash, Python version, platform, install path, package list, lock-file location) and `cell_runs` (per-cell status, duration, error, output location per execution); writes `artifacts` (data URLs found in code, source `code`), `findings` (cards in the reports schema), the run's `achieved_level`, environment id and lock-file hash on `runs` (code-pulse is the only writer of `achieved_level`), and stage records in `run_stages`; reads `papers`, `artifacts`, `link_checks`, `runs` and the verifier's `critical_cells` record or `no_mapped_claims` reason. Lock files, executed notebooks, cell outputs, figures and logs go to object storage. It also owns the shared secret-pattern list (R13.2) that reports cites for masking report outputs. Every terminal result of these stages goes on to `verifying` and then `reported` (routing by scheduler-events). A failure of the engine's own infrastructure is not a paper result: it carries error class `infrastructure` and no outcome, and scheduler-events ends the job `check_failed`. Reason codes (`code_unavailable`, `data_unavailable`) come from scheduler-events' list.

Tests cite these requirements as `Covers code-pulse R<n>`; a single criterion is cited as `R<n>.<m>`.

## Glossary

- **Code snapshot:** a copy of the paper's code repository (or Kaggle / Colab notebook) at one recorded revision, stored for the run.
- **Publication date:** the date stored on the paper in `papers` (resolver).
- **Cutoff date:** the date passed to `uv --exclude-newer`; never later than the publication date.
- **Lock file:** the fully resolved list of packages with exact versions for one environment.
- **Lock hash:** a hash of the lock file together with the Python version and the platform architecture.
- **Import-to-package table:** a data file that maps import names to package names (for example `sklearn` -> `scikit-learn`).
- **Sandbox runner:** the code-pulse component that creates, starts, waits for, reads logs from and removes sandbox containers.
- **Data sample:** row-limited copies of the original tabular input files, used for level 1 only. Never generated data, never used at level 2 or 3.
- **Critical cells:** the verifier's `critical_cells` record for level 2: identifiers of rows in `cells` only, no values.
- **Primary revision:** the commit checked for the paper state (R1.10-R1.12). **Current version:** the default-branch head, checked separately at level 1 (R21).

## Requirements

### R1: Fetch the code snapshot

**User Story:** As a researcher, I want the engine to fetch the paper's code from wherever it still lives, so that a vanished repository can still be run from its archived copy.

#### Acceptance Criteria

1. WHEN the `building_environment` stage starts AND the paper's code artifact has the latest link state `alive` THEN the system SHALL fetch the code snapshot from the original address through the resolver's adapter for that source (git/GitHub, Kaggle, Colab).
2. WHEN the code artifact's latest link state is `recovered` THEN the system SHALL fetch the code snapshot from the recovered address and SHALL record that address and its source (for example `software_heritage`) on the run.
3. IF the code artifact's latest link state is `dead` AND link-pulse marks it `lost = true` (every applicable recovery source returned `not_found`, or `no_archive_source`) THEN the system SHALL store the level-0 label "missing: code link", execute nothing, end the stage with outcome `data_missing` and reason code `code_unavailable`, and write a finding that names the original address.
4. IF the code artifact's latest link state is `could_not_check`, or it is `dead` and the recovery status of any searched source is `could_not_check`, or the fetch fails with a network or external-service error, THEN the system SHALL end the stage with the failure class `network_external` (retried by scheduler-events) and SHALL NOT record `data_missing`.
5. WHEN a code snapshot is fetched THEN the system SHALL record the revision identifier (commit SHA, Software Heritage SWHID or Kaggle notebook version) and the revision's commit date on the run.
6. THE system SHALL open no pull request, push, fork, issue or other write against the source repository; the snapshot is a private working copy with no write remote configured.
7. IF the resolver recorded `code_link_not_found` for the paper and the paper has no `notebook` artifact THEN the system SHALL store the level-0 label "missing: code link", execute nothing, end the stage with outcome `data_missing` and reason code `code_unavailable`.
8. WHERE the target is a Kaggle, Colab or GitHub notebook, the system SHALL use the paper's `notebook` artifact as the code source for R1.1-R1.4, and SHALL NOT apply R1.7 to it.
9. WHEN the stage is retried after a `network_external` failure caused by `dead` + `could_not_check` THEN the system SHALL request a forced fresh check of the code artifact from link-pulse before deciding again, so that the retry uses the new link state and recovery result.
10. WHEN a code snapshot with commit history is fetched THEN the system SHALL check out, as the primary revision, the last commit on or before the paper's publication date (journal date if known, else preprint date, as stored by the resolver with `publication_date_source`) and SHALL record `revision_source = publication_date`.
11. IF the repository has no commit on or before the publication date THEN the system SHALL check out the earliest commit and SHALL record `revision_source = earliest_commit` with reason `no_commit_before_publication`.
12. WHERE the code source has no commit history (a Kaggle notebook or a Drive-hosted Colab notebook), the system SHALL use the version current at check time and SHALL record `revision_source = current`.
13. WHEN a GitHub notebook link (blob, raw, nbviewer or `colab.research.google.com/github/...`) is the code source THEN the system SHALL fetch the repository it maps to and run the notebook at its path at the revision chosen by R1.10-R1.11.
14. IF the fetch fails because of the engine's own infrastructure (container engine unavailable, object storage unavailable, worker crash) THEN the system SHALL end the stage with error class `infrastructure` and no outcome, so that scheduler-events ends the job `check_failed` and the paper keeps its previous state.

**Test:** integration with faked adapters, link states and recovery statuses - each combination leads to the stated fetch address or stage outcome (`dead` + `lost = true` and `code_link_not_found` give `data_missing` / `code_unavailable`; a synthetic repository with commits before and after a publication date checks out the last commit before it, one with only later commits checks out the earliest with `no_commit_before_publication`, a Kaggle notebook records `revision_source = current`, and the four GitHub link forms map to the same repo and path; a faked unavailable object store yields error class `infrastructure` and no outcome; any `could_not_check` gives `network_external` and never `data_missing`); a Kaggle, Colab or GitHub notebook target with no code repo fetches its `notebook` artifact and never gets "missing: code link"; a retry after `dead` + `could_not_check` issues one forced fresh check and a changed result changes the outcome; the revision is recorded, and the fake git host receives no write request.

### R2: Choose the notebooks to run

**User Story:** As a lab team member, I want to know exactly which notebooks were run, so that the report covers the analysis the paper points to.

#### Acceptance Criteria

1. WHEN the resolver has recorded one or more notebook artifacts for the paper THEN the system SHALL run exactly those notebooks.
2. IF no notebook artifact is recorded THEN the system SHALL select every `.ipynb` file in the snapshot outside `.ipynb_checkpoints` directories, in lexical path order; WHERE an operator sets a configurable cap (default: no cap, proposal), the system SHALL select at most that many and SHALL record the skipped paths on the run.
3. IF the snapshot contains no `.ipynb` file THEN the system SHALL end the stage with the level-0 label "missing: notebook" and SHALL NOT build an environment.
4. IF a notebook's kernel language is not Python THEN the system SHALL label it "missing: Python kernel (<language>)" and SHALL NOT execute it.
5. WHEN the notebooks are selected during `building_environment` THEN the system SHALL write one `cells` row per cell of each selected notebook with a stable cell identifier, the notebook path, the cell source, the snapshot id and the cell's order.

**Test:** unit with synthetic snapshots - notebook artifacts win, the fallback selects all notebooks by default and respects a set cap, non-Python kernels are skipped with the stated label, and `cells` holds one row per cell with identical identifiers when the same snapshot is recorded twice.

### R3: Level-0 static scan

**User Story:** As a journal editor, I want a static check in seconds before anything runs, so that I see at once whether the submission is ready to run or what is missing.

#### Acceptance Criteria

1. WHEN a code snapshot is fetched THEN the system SHALL scan the selected notebooks and the repository's `.py` files without executing any code and SHALL record three lists on the run: referenced packages, data URLs and file paths.
2. WHEN the scan finds a file path that is opened or read by the code THEN the system SHALL record it as missing if it exists neither in the snapshot nor among the paper's data artifacts.
3. IF every referenced package is resolvable at the cutoff date (R8), no data URL has the link state `dead` and no file path is missing THEN the system SHALL store the level-0 label "Ready to run".
4. IF any item is missing THEN the system SHALL store the label "missing: " followed by the missing items grouped as packages, data links and files.
5. WHEN the scan completes THEN the system SHALL record its duration and SHALL mark level 0 achieved only when the label is "Ready to run".
6. THE scan SHALL treat repository text, comments and strings as data and SHALL never execute, import or evaluate them.

**Test:** unit with synthetic repos - known packages, URLs and paths are listed, missing items produce the exact "missing: ..." label, and a snapshot whose code would write a marker file on import leaves no marker after the scan.

### R4: Data URLs found in code

**User Story:** As a university repository librarian, I want data links hidden inside notebooks to be monitored like any other link, so that rot inside code is reported too.

#### Acceptance Criteria

1. WHEN the scan finds a data URL that is not yet an artifact of the paper THEN the system SHALL add it to `artifacts` with type data and source `code`.
2. WHEN the scan finds a data URL that is already an artifact of the paper THEN the system SHALL NOT add a second artifact for it.
3. WHEN a data URL is added from code THEN the system SHALL check it with link-pulse's check-and-recover function, so that its result is stored in the same `link_checks` records as every other link.
4. WHEN the same snapshot is scanned twice THEN the set of artifacts with source `code` SHALL be the same after the second scan as after the first.

**Test:** integration with a faked check-and-recover function - new URLs become `code` artifacts exactly once, existing ones are not duplicated, and each is checked through the link-pulse function.

### R5: Dependency extraction from dependency files

**User Story:** As a researcher, I want the engine to use the package list the authors published, so that the rebuilt environment is the one they meant.

#### Acceptance Criteria

1. WHEN dependency files exist THEN the system SHALL use the first one found in this order: `requirements.txt`, `environment.yml`, `pyproject.toml`, searching from the notebook's directory up to the repository root (nearest directory first, proposal), and SHALL record which file was used.
2. WHEN `requirements.txt` is parsed THEN the system SHALL honour version specifiers, extras, environment markers and `-r` includes, and SHALL ignore comments and blank lines.
3. WHEN `environment.yml` is parsed THEN the system SHALL read its pip section and its conda dependencies, map conda names to package-index names through the import-to-package table, and record conda packages that have no mapping as missing packages.
4. WHEN `pyproject.toml` is parsed THEN the system SHALL read PEP 621 `project.dependencies` and, if present, Poetry dependencies.
5. IF a requirement line cannot be parsed or points to a local path or VCS URL that is not in the snapshot THEN the system SHALL record that line as a missing package and SHALL continue with the other lines.
6. WHEN the same dependency file is parsed twice THEN the system SHALL return the same package list (parsing is deterministic).

**Test:** property-based (Hypothesis) - generated requirement files (specifiers, extras, markers, comments, includes) parse to the generated package set and survive a print-and-reparse round trip; unit tests cover the file order and the three formats.

### R6: Dependencies derived from imports

**User Story:** As a researcher, I want a usable package list even when the authors published none, so that old code without a requirements file can still run.

#### Acceptance Criteria

1. IF no dependency file is found THEN the system SHALL derive the package list from the top-level modules of `import` and `from ... import` statements in the selected notebooks and the repository's `.py` files.
2. WHEN the package list is derived THEN the system SHALL exclude standard-library modules of the chosen Python version and modules that are files or packages inside the snapshot.
3. WHEN an import name has an entry in the import-to-package table THEN the system SHALL use the mapped package name (for example `sklearn` -> `scikit-learn`); otherwise it SHALL use the import name.
4. WHEN a notebook cell contains a `%pip install` or `!pip install` line THEN the system SHALL add the named packages to the derived list and SHALL record the line for the repairer.
5. WHEN the package list is derived from imports THEN the cutoff date SHALL be the earlier of the publication date and the snapshot revision's commit date.
6. THE import-to-package table SHALL be a versioned data file in the repository with at least the entries `sklearn`, `cv2`, `PIL`, `yaml` and `bs4`, and SHALL contain no paper-specific values.

**Test:** property-based (Hypothesis) - for generated sets of import statements, local modules and stdlib names, the derived package set equals mapped(top-level imports) minus stdlib minus local modules, independent of statement order and duplicates.

### R7: Python version from the publication date

**User Story:** As a researcher, I want the Python version chosen to match when the paper was published, so that old packages have a compatible interpreter.

#### Acceptance Criteria

1. WHEN an environment is planned THEN the system SHALL choose the newest CPython minor version whose first stable release is on or before the publication date, from a versioned table of release dates.
2. IF no sandbox image exists for the chosen version THEN the system SHALL use the oldest available image newer than the chosen version and SHALL record both the chosen and the used version on the environment.
3. WHEN the Python version is chosen THEN the system SHALL record the rule result separately from the package cutoff, because `uv --exclude-newer` constrains packages only.
4. IF the chosen version fails the install chain at every step for interpreter-compatibility reasons THEN the system SHALL hand that failure to the repairer as an environment error with the chosen version in the environment information.
5. IF the repository declares a Python version (`python=` in `environment.yml`, `requires-python` in `pyproject.toml`, `runtime.txt` or `.python-version`) THEN the system SHALL use the newest available image version that satisfies the declaration instead of the publication-date rule, and SHALL record the declared constraint, the rule result and the used version.
6. IF no available image satisfies the declared version THEN the system SHALL fall back to R7.1-R7.2 and SHALL record the reason `declared_python_unavailable`.

**Test:** unit with a synthetic release-date table - each publication date maps to the expected version, a missing image falls forward to the next available one with both versions recorded, a declared `python=3.8` wins over the date rule when an image exists, and an unsatisfiable declaration falls back with `declared_python_unavailable`.

### R8: Time machine date cutoff

**User Story:** As a reviewer, I want packages installed exactly as they existed when the paper was published, so that the first attempt changes no line of code.

#### Acceptance Criteria

1. WHEN the time machine resolves an environment THEN the system SHALL run `uv` with `--exclude-newer` set to the cutoff date.
2. WHEN the time machine produces a lock file THEN no package in it SHALL have an upload time later than the cutoff date.
3. IF a requirement can only be satisfied by a release newer than the cutoff date THEN the time-machine step SHALL fail and SHALL record that requirement as the reason.
4. THE cutoff date SHALL never be later than the paper's publication date.

**Test:** property-based (Hypothesis) - against a faked package index with generated release histories and publication dates, every package in any lock produced by the time machine has an upload time at or before the cutoff, and the cutoff never exceeds the publication date.

### R9: Install chain

**User Story:** As a lab team member, I want to know how the environment was finally installed, so that I can judge how faithful the rebuilt environment is.

#### Acceptance Criteria

1. WHEN an environment is built THEN the system SHALL first try the time machine install and, if it succeeds, SHALL record the install path `pinned_to_publication_date`.
2. IF the time machine install fails THEN the system SHALL try an install without the date cutoff, keeping the repository's own version specifiers, and if it succeeds SHALL record the install path `unpinned`.
3. IF the unpinned install fails THEN the system SHALL end the step with an environment error that carries the install log excerpt, so that the run moves to `repairing`.
4. WHEN an environment is built after a repairer fix to the dependency list THEN the system SHALL record the install path `repaired`.
5. WHEN any install step fails THEN the system SHALL store its full log in object storage and its failure reason on the environment record.
6. THE install path value SHALL always be exactly one of `pinned_to_publication_date`, `unpinned`, `repaired`.
7. WHEN any install step runs (including building a repo-local package such as `setup.py` or `-e .`, which executes snapshot code) THEN the sandbox runner SHALL run it in a separate install container, never in the worker process, with an unprivileged user, none of the engine's secrets (R13.1) and network access limited to the configured package index hosts (mechanism decided in design.md); the network-off notebook run (R12.1) SHALL use a different container.

**Test:** integration with a faked package index - each failure pattern yields the expected next step and recorded install path, and a double failure produces an environment error that reaches `repairing`; a synthetic repo whose `setup.py` reads environment variables and opens a socket to a non-index host records no engine secret and a refused connection, and the install ran in a container other than the notebook container.

### R10: Environment cache, lock files and environment information

**User Story:** As an operator, I want an environment that was built once never to be built again, so that periodic checks stay cheap.

#### Acceptance Criteria

1. WHEN an environment is resolved THEN the system SHALL compute its lock hash and look it up in `environments` before installing anything.
2. IF an environment with the same lock hash exists THEN the system SHALL reuse it and SHALL NOT invoke a package install.
3. WHILE one worker is building an environment for a lock hash, another worker that needs the same lock hash SHALL wait for that build and SHALL NOT start a second build.
4. WHEN an environment is built THEN the system SHALL store its lock file in object storage and its package list (name and exact version) in `environments`, so that scheduler-events can find environments that use a given package or Python version.
5. WHEN a notebook run completes at its achieved level THEN the system SHALL store the verified working package list for that run as plain `name==version` text, for the report's Environment section.
6. WHEN the run moves to `repairing` THEN the system SHALL make the environment information available to the repairer: Python version (chosen and used), platform architecture, install path, package list and the install log excerpt.
7. WHEN an environment is built or reused for a run THEN the system SHALL store the environment id and the lock-file hash on the run, so that scheduler-events' event trigger can find the paper's latest stored lock file.

**Test:** integration - a second run with the same lock hash makes zero install calls, two concurrent workers produce exactly one build, the stored package list matches the lock file, and the run row carries the environment id and lock-file hash.

### R11: Data pre-download

**User Story:** As a researcher, I want the data fetched before the run and the run itself kept offline, so that the notebook cannot reach the network while it executes.

#### Acceptance Criteria

1. WHEN the environment is ready THEN the system SHALL download every data artifact of the paper (including Kaggle data sources pulled through the resolver's adapter and data URLs found in code) in a separate step with network access, from the original address if `alive` or from the recovered address if `recovered`.
2. THE pre-download step SHALL execute no code from the snapshot.
3. WHEN pre-download completes THEN the system SHALL make the downloaded files available to the sandbox read-only, and a request from the notebook to a pre-downloaded data URL SHALL receive the downloaded content while the sandbox has no external network access.
4. IF a data artifact the notebook needs has the link state `dead` AND link-pulse marks it `lost = true` THEN the system SHALL end the stage with outcome `data_missing` and reason code `data_unavailable`, and SHALL write a finding that names the lost artifact.
5. IF a data artifact has the link state `could_not_check`, or it is `dead` and the recovery status of any searched source is `could_not_check`, or the download fails with a network error, THEN the system SHALL end the stage with the failure class `network_external` for that artifact and SHALL NOT record `data_missing`.
6. THE system SHALL never generate, synthesize, impute or substitute a data file; a missing file stays missing.
7. WHEN a file is downloaded THEN the system SHALL record its size and content hash on the run.
8. WHEN the repairer requests a pre-download for an address that link-pulse's check-and-recover function recorded as `recovered` in `link_checks` THEN the system SHALL download it in this network-on step and make it available to the sandbox as in R11.3; the network-off sandbox SHALL never download it.
9. WHEN the stage is retried after a `network_external` failure caused by `dead` + `could_not_check` for a data artifact THEN the system SHALL request a forced fresh check of that artifact from link-pulse before deciding again.
10. WHILE a notebook runs, requests to pre-downloaded data URLs SHALL be answered from the read-only data mount by a file server inside the sandbox that listens on the loopback interface only; a request for any other URL SHALL fail with a connection error that is recorded in the cell's record.

**Test:** integration with faked servers, link states and recovery statuses - downloads happen only in the network-on step, `dead` + `lost = true` gives `data_missing`, any `could_not_check` gives `network_external` and never `data_missing`, a retry after `dead` + `could_not_check` issues a forced fresh check whose new result is used, a repairer request downloads the recovered address from `link_checks`, and the sandbox reads the pre-downloaded file with networking off; a `docker`-marked test fetches a pre-downloaded URL from a notebook and gets the file, and a not-downloaded URL gets a recorded connection error.

### R12: Sandbox isolation

**User Story:** As an operator, I want untrusted paper code to run in a locked-down container, so that it cannot reach the network, the host or our secrets.

#### Acceptance Criteria

1. WHEN the sandbox runner creates a notebook container THEN the container SHALL have networking disabled, run as an unprivileged non-root user, have a read-only root filesystem and have no added capabilities.
2. WHEN the sandbox runner creates a container THEN it SHALL set limits for CPU (default 2 CPUs, proposal), memory (default 4 GiB, proposal), process count (default 256, proposal), writable disk (default 10 GiB, proposal) and total wall time per level (default level 1: 15 min, level 2: 30 min, level 3: 6 h; proposal).
3. IF a container exceeds its total time limit THEN the sandbox runner SHALL stop and remove it and SHALL record the outcome "time limit reached" for the execution.
4. THE worker SHALL be able to perform only these container operations: create, start, wait, logs and remove; every other container-engine operation (for example exec, image pull, network or volume changes, privileged create) SHALL be refused.
5. THE sandbox runner SHALL mount only the run's workspace, the environment and the pre-downloaded data into a container, and no host path outside them.
6. THE sandbox runner SHALL be the only module in the engine that starts containers.

**Test:** integration - the container spec produced by the runner has all isolation settings and limits; a request for any operation outside the five allowed ones is refused by the container-engine access layer; a notebook that opens a socket or writes to `/` fails inside the sandbox; a static import check finds no other module that starts containers.

### R13: Secrets, masking and what leaves the sandbox

**User Story:** As a journal editor, I want keys and oversized outputs kept out of stored results, so that nothing secret or huge leaks through a run.

#### Acceptance Criteria

1. THE sandbox runner SHALL pass into a container only an allowlist of environment variables, none of which is an API key, token or other secret of the engine.
2. WHEN cell output, logs or error text are stored THEN the system SHALL mask every string that matches the shared secret-pattern list (one configurable list owned by this spec and cited by reports for report outputs; default: OpenAI, AWS, GitHub, Google, Kaggle and Hugging Face key formats and `key|token|secret|password = "<value>"` assignments, proposal) with a fixed mask text.
3. IF a cell's stored output exceeds a configurable size (default 1 MiB, proposal) THEN the system SHALL truncate it and SHALL record the original size and a truncation marker.
4. WHEN an execution ends THEN only these files SHALL leave the sandbox: the executed notebook, the per-cell records and image files produced by the notebook (configurable allowlist, default png, jpg, svg, pdf; proposal), each up to a configurable size (default 20 MiB, proposal); all other files SHALL be discarded with the container.
5. IF a file on the allowlist exceeds the size limit THEN the system SHALL NOT store it and SHALL record its name and size as truncated.

**Test:** property-based (Hypothesis) - generated outputs with embedded key-shaped strings are never stored unmasked; integration - the container environment contains none of the engine's secret variable names or values, and only allowlisted files under the size limits reach object storage.

### R14: Notebook execution with papermill

**User Story:** As a reviewer, I want each cell's result recorded, so that I can see exactly where a notebook broke and how long each step took.

#### Acceptance Criteria

1. WHEN a notebook is executed THEN the sandbox runner SHALL run it with papermill inside the sandbox using the environment's kernel.
2. WHILE a notebook executes, each cell SHALL have a configurable time limit (default 600 s, proposal), and a cell that exceeds it SHALL be recorded with status "timeout".
3. WHEN a cell finishes THEN the system SHALL write a `cell_runs` record with the stable cell identifier, status, duration, error type, error message, traceback (masked and truncated per R13) and the object-storage location of its output.
4. WHEN a cell fails THEN the system SHALL stop executing the notebook, record the remaining cells as "not run" and end the step with a code error that names the failing cell.
5. WHEN a notebook is executed THEN the system SHALL ignore outputs stored in the original notebook and SHALL store only outputs produced by this execution.
6. WHEN a failure happens THEN the stage record SHALL classify it as `network_external`, `environment` or `code`, so that scheduler-events retries only `network_external` errors and environment or code errors go to `repairing`.
7. IF an execution fails because of the engine's own infrastructure (container engine unavailable, socket proxy unreachable, object storage unavailable) THEN the system SHALL classify it `infrastructure`, SHALL write no outcome and SHALL NOT start `repairing`.

**Test:** integration with a local sandbox and synthetic notebooks - a passing notebook yields one record per cell; a failing cell and a sleeping cell produce "error" and "timeout" records, later cells "not run", and the correct failure class; with a fake runner that reports the container engine unavailable, the class is `infrastructure` and no outcome or repair is recorded.

### R15: Levels 0 and 1, requested and achieved level

**User Story:** As a lab team member, I want each run to state the level it was asked for and the level it reached, so that "Code runs" is never claimed for code that did not run.

#### Acceptance Criteria

1. WHEN a run starts THEN the system SHALL read `requested_level` from the run and SHALL execute the levels from 1 up to the requested level in ascending order, stopping at the first level that does not complete.
2. WHEN level 1 is executed THEN the system SHALL run every selected notebook end to end on a data sample made only of records from the original input files (default: first 1,000 records of each tabular file, proposal).
3. IF an input file cannot be sampled (unknown or non-tabular format) THEN the system SHALL use the full file and SHALL record `sample_applied = false` for it.
4. WHEN a level completes with every required cell executed without error THEN the system SHALL raise `achieved_level` to that level; level 0 counts as achieved only under R3.5.
5. IF no level completes THEN the system SHALL store `achieved_level` as empty (none) and SHALL keep the level-0 label.
6. THE system SHALL never write an `achieved_level` higher than `requested_level` or higher than the highest level that actually completed.
7. WHEN a run resumes after an interruption or a deferral THEN the system SHALL continue at the first verification level not yet completed and SHALL NOT re-execute levels already completed for the run.
8. WHEN the level-1 sample is built THEN the system SHALL build it outside the sandbox as row-limited copies of tabular input files (CSV, TSV, JSON Lines and Parquet; header kept, first N records) and SHALL mount each copy at the original file's path, so that no notebook code is changed.

**Test:** property-based (Hypothesis) - for generated tabular files, the sample is a prefix of the source records with the same header and never contains a record absent from the source; integration with synthetic notebooks and data - level 1 runs on the sampled records, `achieved_level` equals the highest completed level in every scenario, and a run resumed after level 1 completed starts at level 2 with no new level-1 execution.

### R16: Level 2 critical cells

**User Story:** As a journal editor, I want only the cells that produce the main figures and tables run at level 2, so that the paper's results are checked without the cost of a full run.

#### Acceptance Criteria

1. WHEN level 2 is executed THEN the system SHALL read the verifier's `critical_cells` record for the run (cell identifiers from `cells`) and SHALL run those cells together with every earlier cell they depend on, in notebook order.
2. WHEN dependencies are computed THEN the system SHALL include every earlier cell that defines a name, import or file a critical cell (or one of its dependencies) uses.
3. WHEN level 2 is about to start and neither the verifier's `critical_cells` record nor its `no_mapped_claims` reason exists THEN the system SHALL defer the run job through scheduler-events' defer operation (never blocking a worker) and re-check on resume at a configurable re-check interval (default 60 s, proposal), up to a configurable timeout from the first deferral (default 10 min, proposal); IF the reason `no_mapped_claims` arrives or the timeout passes THEN the system SHALL NOT execute level 2, SHALL keep `achieved_level` at most 1 and SHALL record the reason (`no_mapped_claims` or "critical cells timeout").
4. WHEN level 2 completes THEN the system SHALL have received cell identifiers only, and no claim value, unit or tolerance SHALL be stored in or passed to any code-pulse record or the sandbox.
5. WHEN level 2 is executed THEN the input data SHALL be the full data files; the system SHALL never use the level-1 data sample at level 2.
6. WHEN level 2 is executed THEN it SHALL run within a configurable time budget (the level-2 total wall time of R12.2, default 30 min, proposal) and a configurable download budget for the data the critical cells read (default 5 GiB, proposal).
7. IF the time budget or the download budget is exceeded THEN the system SHALL stop level 2, SHALL NOT raise `achieved_level` to 2 and SHALL record the reason `budget_exceeded` with the budget that was hit, so that the verifier labels the affected claims `not_checked` with reason `budget_exceeded`.

**Test:** unit (property-based, Hypothesis) for the dependency set on generated cell def-use graphs - the selected set is closed under dependencies and contains no later cell; integration with a fake verifier - a `no_mapped_claims` reason and a timeout each stop at level 1 with the recorded reason, and a `critical_cells` record arriving within the timeout runs level 2; integration with exactly one worker - a level-2 run defers itself, the same worker completes the verifier's `claim_mapping` job, and the run then resumes and finishes level 2; unit with a fake runner - level 2 reads only full data files, and a run over the time or download budget keeps `achieved_level` at 1 with `budget_exceeded` and the budget named.

### R17: Level 3 full replication with checkpoints

**User Story:** As a researcher, I want a full replication on request that survives an interruption, so that a long night run is not lost.

#### Acceptance Criteria

1. WHEN level 3 is executed THEN the system SHALL run every selected notebook end to end on the full data.
2. WHILE level 3 executes, the system SHALL write a checkpoint after each completed cell (configurable interval, default every cell, proposal): the cell records and outputs so far and, where the kernel state can be serialized, a state snapshot.
3. WHEN an interrupted level-3 execution resumes and a state snapshot exists THEN the system SHALL restore it and continue from the first cell after the checkpoint, without re-executing completed cells.
4. IF no state snapshot exists THEN the system SHALL re-execute from the first cell and SHALL record `resumed_from_checkpoint = false`.
5. WHEN level 3 completes THEN `achieved_level` SHALL be 3.
6. IF the kernel state cannot be serialized at a checkpoint (for example open files or objects of C extensions) THEN the system SHALL keep the cell records and outputs of that checkpoint, SHALL record `snapshot_unavailable` for it and SHALL resume under R17.4.

**Test:** integration with a local sandbox (`docker`) - an execution killed after cell k resumes at cell k+1 when a snapshot exists and from cell 1 otherwise, with the flag recorded; a notebook holding an open file handle records `snapshot_unavailable` and resumes from cell 1.

### R18: Runner service for repair attempts

**User Story:** As a maintainer, I want the repairer to try every fix through the same sandbox runner, so that no fix is reported without a real sandbox run.

#### Acceptance Criteria

1. WHEN the repairer submits a candidate fix (changed working-copy files or a changed dependency list) THEN the sandbox runner SHALL apply it to a copy of the run's workspace, rebuild the environment through R9-R10 if the dependency list changed, and execute the notebook under the same isolation and limits as R12-R14.
2. WHEN such an execution ends THEN the system SHALL return to the repairer an execution identifier, the per-cell records and the failing cell (if any), and SHALL store them like any other execution.
3. WHEN the repairer requests "run cell" for a cell THEN the sandbox runner SHALL execute the notebook up to and including that cell in the sandbox and SHALL return that cell's record.
4. THE sandbox runner SHALL never apply a candidate fix to the code snapshot's original copy or to the source repository.
5. WHEN a repair trial execution completes the requested level without error THEN code-pulse SHALL update the run's `achieved_level` from that execution under the rules of R15.4 and R15.6; no other module writes `achieved_level`.

**Test:** integration with a local sandbox - a submitted fix produces a stored execution with records, the original snapshot is byte-identical afterwards, "run cell" returns the requested cell's record, and a trial that completes level 1 raises `achieved_level` to 1 through code-pulse only.

### R19: Confidential code deletion

**User Story:** As a journal editor, I want a submission's code gone after its run, so that only the report remains.

#### Acceptance Criteria

1. WHEN the `confidential_cleanup` job for a run with `confidential = true` runs (enqueued by scheduler-events once the report JSON is stored and PDF rendering and `recipe_learning` are terminal) THEN the system SHALL delete the code snapshot, the workspaces, the executed notebooks, cell outputs, figures, lock files and downloaded data of that run from object storage and the worker's disk; stage log files are deleted by scheduler-events, not by this spec.
2. WHEN confidential deletion completes THEN the system SHALL record the deletion time and the number of deleted objects on the run.
3. IF a deletion fails THEN the system SHALL record the failure, SHALL retry it with exponential backoff and SHALL keep the run flagged "deletion pending" until it succeeds.
4. WHERE a run is confidential, an environment built for it SHALL NOT be offered to other runs from the cache and SHALL be deleted with the run.
5. WHEN the `confidential_cleanup` job runs THEN the system SHALL delete this spec's `cells`, `cell_runs` and `environments` rows for that run.
6. WHILE no `confidential_cleanup` job has run for a confidential run (the report JSON is not stored, or PDF rendering or `recipe_learning` is not terminal), the system SHALL keep the run's `cells`, `environments` rows, lock files and other files covered by R19.1.
7. WHEN a confidential run resolves a lock hash that a non-confidential environment already has THEN the system SHALL reuse that environment and SHALL NOT delete it with the confidential run.

**Test:** integration with a fake scheduler - before `confidential_cleanup` runs (report not stored, PDF rendering or `recipe_learning` not terminal), nothing of the run is deleted; after the job runs, none of the R19.1 files of the run remain in object storage or on the worker's disk, stage log files are left to scheduler-events, no `cells`, `cell_runs` or `environments` row of the run remains, and its environment is not found by a later cache lookup; a confidential run with the lock hash of an existing public environment reuses it and that environment survives the cleanup.

### R20: Sandbox images

**User Story:** As an operator, I want the sandbox images to build for both of our machines and to be ready before a run, so that runs work on Docker Desktop and on the ARM server without pulling at run time.

#### Acceptance Criteria

1. WHEN the sandbox images are built THEN each image SHALL be published for `linux/amd64` and `linux/arm64`.
2. THE engine SHALL provide one sandbox image per Python version in a configurable list (default 3.7 to 3.12, proposal), each pre-pulled on the host before the worker starts.
3. IF the image for a needed Python version is not present on the host THEN the sandbox runner SHALL apply R7.2 and SHALL NOT pull an image at run time.
4. WHEN the worker starts THEN it SHALL record which configured Python images are present, so that a missing image is visible in the worker heartbeat record.

**Test:** CI build check - the image manifests list both platforms; integration - with an image removed, the runner falls forward per R7.2 and makes no pull request.

### R21: Current-version check

**User Story:** As a researcher replicating a paper, I want to know whether the code as it is today still runs, so that I can tell it apart from the version the paper was published with.

#### Acceptance Criteria

1. WHEN a code pulse runs on a code source with commit history THEN the system SHALL, in the same run and after the primary check, also execute the default-branch head at level 1 on the level-1 sample, with the same install chain (R8-R10), isolation and limits.
2. WHEN the current-version execution ends THEN the system SHALL store it as a separate result with `revision_role = current_version`, the head commit SHA and date, its install path, its `cell_runs` and the failing cell if any.
3. THE current-version result SHALL NOT change the run's outcome, reason code, `achieved_level` or the paper state, and SHALL NOT start `repairing`.
4. IF the default-branch head is the same commit as the primary revision, or the source has no history (`revision_source = current`), THEN the system SHALL NOT execute it a second time and SHALL record that the current version equals the primary revision.
5. IF the current-version execution fails with error class `network_external` or `infrastructure` THEN the system SHALL record "current version could not be checked" and SHALL leave the primary result unchanged.

**Test:** integration with a fake runner and a synthetic repository whose head differs from the publication-date commit - two executions are stored, the current-version failure leaves outcome, reason and `achieved_level` of the primary result unchanged, no repair starts for it, and a repository whose head is the primary commit is executed once.

## Open questions

1. Which environment the current-version check (R21) installs: the publication-date environment (the default applied: same install chain as the primary check, so only the code differs) or today's newest packages (what a reader installing today would get). - Recommendation: keep the publication-date environment; it isolates code changes from package drift, and the event trigger already covers package drift.
2. Repositories that contain Python scripts but no notebook: product.md covers notebooks only. The default applied is the level-0 label "missing: notebook" with no execution (R2.3). - Recommendation: keep the default for the hackathon; supporting scripts needs an entry-point rule, which is a product scope choice.

