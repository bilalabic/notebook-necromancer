# Requirements Document: repair-loop

## Introduction

The repair loop fixes the plumbing that keeps a notebook from running today and never the science. It implements the run stage `repairing`, entered only when the code pulse records an environment or code error. It covers the error signature, the recipe library (recipe first, no LLM), cell labeling (`plumbing` / `scientific`) with the small model, the repair agent with the large model, cell protection, the breakage types and repair order from `docs/product.md`, round, token and time limits with a diagnosis report, trying every fix in the sandbox, learning new recipes, the repairer's database role, and the model adapter used by every LLM caller in the engine.

Not covered here: the time machine and install chain, the sandbox runner and execution, the `cells` table and `achieved_level` (code-pulse); link states and the check-and-recover function (link-pulse); claims, the critical-cell set and the cheat check (verifier); report rendering and the findings card schema (reports); the run state machine, final-outcome decision, retries and deferring a job (scheduler-events); Crew's PreToolUse gate and Crew's `recipe-apply` skill (necromancer-crew repo). The `recipe-apply` skill reads the same recipes; this spec owns the engine's recipe library, its schema use and the `recipes` table. Code lives in `services/worker` (signature, recipes, repair agent, cell protection, model adapter) and `recipes/` (YAML recipe files, schema `recipes/recipe.schema.json`).

Tables: owns `recipes` (signature, fix, `verified_count`, status), `recipe_uses` (recipe, paper, run, result), `cell_labels` (cell identifier from code-pulse's `cells`, source hash, label, model ID), `repair_attempts` (round, signature, source `recipe` | `rule` | `model`, diff, fix status, sandbox execution identifier, tokens), `model_calls` (per-call token accounting for every caller; prompt and response text stored only for purposes `repair` and `cell_labeling`, never for verifier or reporter calls) and `token_counters` (daily counter per quota); writes `findings` and the `repairing` stage record; reads `cells`, `environments`, `cell_runs`, `artifacts`, `link_checks` and the fix status the verifier sets after `verifying`; facts about the closed run come from the `recipe_learning` job payload, not from `runs`. The repairer reads nothing from `claims`, `claim_results`, the stored paper text or the resurrection spec. After a repair outcome the next stage is always `verifying`. Recipe learning (R13) runs in the `recipe_learning` job that scheduler-events enqueues whenever a run closes (scheduler-events R20.1); only runs that passed `verifying` can create candidates; the human confirmation of the cheat-check rule behind it (D6) is tracked under scheduler-events' Open questions.

Tests cite these requirements as `Covers repair-loop R<n>`; a single criterion is cited as `R<n>.<m>`.

## Glossary

- **Repairer:** the repair-loop code, its database role and the repair agent together.
- **Repair agent:** the large-model step that proposes a fix when no recipe matches.
- **Error signature:** exception type + normalized error message + related package.
- **Round:** one fix proposal (from a recipe or the model) plus its sandbox trial.
- **Working copy:** the run's private copy of the code snapshot; the only place a fix is applied.
- **Touching a cell:** changing its source, deleting it, inserting code into it, or changing its position relative to other `scientific` cells.
- **Diagnosis report:** a finding that explains where the repair got stuck: the last signature, every attempt with its fix status, and which limit was hit.
- **Quota:** a daily token allowance for one model tier (large, small) and one key project (public, private).

## Requirements

### R1: Entering and leaving the repair stage

**User Story:** As a researcher, I want broken code to be repaired automatically right after it fails, so that I get a tried fix instead of only an error.

#### Acceptance Criteria

1. WHEN the code pulse ends a step with an `environment` or `code` error THEN the repairer SHALL start the `repairing` stage for that run with the failing cell (or install step) and its error output.
2. IF the error is classified `network_external` THEN the repairer SHALL NOT start; the error is left to scheduler-events' retry.
3. WHEN a fix reaches the status `works_in_sandbox` and the notebook still fails at a later cell THEN the repairer SHALL start the next round with the new error.
4. WHEN a sandbox trial completes the requested level without error THEN the repairer SHALL end the stage with the outcome "repaired" and the list of fixes with status `works_in_sandbox`, and the run's next stage SHALL be `verifying`.
5. WHEN the repairer ends the stage THEN it SHALL write exactly one stage outcome: "repaired", "unrepairable" or `data_missing`; the run's final outcome is decided by scheduler-events.
6. WHEN the repairer ends the stage with one of the three repair outcomes ("repaired", "unrepairable", `data_missing`) THEN the run's next stage SHALL be `verifying`, never `reported` directly.
7. IF the repairer hits a `network_external` failure (for example a recovery check that returns `could_not_check`) THEN it SHALL record that failure class on the `repairing` stage record without a stage outcome, so that scheduler-events retries the `repairing` stage itself; it SHALL NOT move the run to `verifying`.
8. WHEN the repairer writes a stage outcome THEN it SHALL attach exactly one reason code from scheduler-events' list: "repaired" with `fix_tested`; "unrepairable" with one of `limits_reached`, `external_service_discontinued`, `scientific_change_needed`, `environment_not_installable`; `data_missing` with `data_unavailable`. (`fix_rejected` is set after the verifier's cheat check, not by the repairer.)
9. IF the repair stage ends because no environment fix made the install chain succeed and the failing step is an install step, not a cell, THEN the outcome SHALL be "unrepairable" with reason code `environment_not_installable`.
10. IF the repairer fails because of the engine's own infrastructure (container engine or object storage unavailable) THEN it SHALL record error class `infrastructure` and no stage outcome, so that scheduler-events ends the job `check_failed`.

**Test:** property-based (Hypothesis) - over generated repair endings, every written stage outcome carries exactly one reason code and the pair is in the allowed set; integration with a fake runner - a code error starts repairing, a `network_external` error does not, a fixed notebook ends the stage as "repaired" / `fix_tested` with its fix list, an install that never succeeds ends `environment_not_installable`, an unavailable fake runner gives `infrastructure` with no outcome, each of the three repair outcomes is followed by a `verifying` stage record, and a `network_external` failure inside repairing leaves no stage outcome and no `verifying` record.

### R2: Error signature

**User Story:** As a maintainer, I want the same breakage in two papers to produce the same signature, so that a recipe found once applies everywhere.

#### Acceptance Criteria

1. WHEN an error is received THEN the repairer SHALL build its signature from the exception type, the normalized message and the related package.
2. WHEN a message is normalized THEN file paths, user and home directory names, line numbers, memory addresses, object IDs, temporary names, UUIDs, hashes and numeric literals SHALL be replaced by fixed placeholders; attribute, function, module and class names SHALL be kept.
3. WHEN the related package is determined THEN the repairer SHALL use the module named by a `ModuleNotFoundError` or `ImportError`, else the top-level package of the innermost traceback frame outside the working copy, else the value `unknown`.
4. WHEN a signature is built THEN the version of the related package from the environment information SHALL be stored next to it, not inside it.
5. WHEN the same error is normalized twice THEN the result SHALL be identical, and normalizing a normalized message SHALL leave it unchanged.

**Test:** property-based (Hypothesis) - normalization is idempotent; messages that differ only in paths, numbers, addresses or user names give the same signature; messages that differ in an attribute or exception name give different signatures; no digit from the input survives outside placeholders.

### R3: Cell labeling before repair

**User Story:** As a reviewer, I want every cell labeled plumbing or scientific before anything is changed, so that analysis logic is protected from the start.

#### Acceptance Criteria

1. WHEN the `repairing` stage starts THEN the repairer SHALL label every cell of the failing notebook `plumbing` or `scientific` before the first fix is proposed, and SHALL label every top-level unit of a `.py` file (R8.7) before a proposal that edits that file is checked.
2. WHEN a cell is labeled THEN the repairer SHALL send only that cell's source and its position (no stored outputs) to the small model through the model adapter, using `OPENAI_MODEL_EXTRACT`.
3. IF the model's answer is missing, unparseable or not one of the two labels, or the call fails after retries, THEN the cell SHALL be labeled `scientific`.
4. WHEN a label is stored THEN `cell_labels` SHALL record the cell identifier, a hash of the cell source, the label and the model ID.
5. IF a cell's source hash differs from the stored one THEN the repairer SHALL label it again before using the label.

**Test:** unit with a fake adapter - every cell gets a label before round 1, invalid or failed answers give `scientific`, the prompt contains no stored output, and a changed source triggers relabeling.

### R4: Recipe first, without an LLM

**User Story:** As an operator, I want known errors fixed from the recipe library without a model call, so that repeated breakages cost nothing and are fixed in seconds.

#### Acceptance Criteria

1. WHEN a signature is built THEN the repairer SHALL look it up in the recipes before any model call, trying `library` recipes (the shipped `recipes/*.yaml`) first and then the engine's `candidate` and `proposed` recipes; every recipe of any status is tried in the sandbox (R9) before it counts as working.
2. WHEN a recipe matches (same exception, normalized message and package, and the package version inside the recipe's `versions` range if one is set) THEN the repairer SHALL apply its fix to the working copy and try it in the sandbox (R9) with zero model calls for that round.
3. IF a recipe's fix would touch a `scientific` cell THEN the repairer SHALL reject it under R8 and SHALL try the next matching recipe.
4. WHEN a recipe's fix gets the status `works_in_sandbox` or `failed_in_sandbox` THEN the repairer SHALL write a `recipe_uses` row with the recipe, paper, run and result.
5. IF no recipe matches, or every matching recipe failed in the sandbox, THEN the repairer SHALL pass the error to the repair agent (R5).
6. WHEN recipes are looked up THEN the repairer SHALL search the `recipes` table, which holds the shipped `library` recipes loaded from `recipes/*.yaml` (R14.7) and the engine's `candidate` and `proposed` recipes (R13).
7. WHEN a recipe's `before`/`after` pattern is applied to Python code (a `.py` file or a notebook cell) THEN the repairer SHALL apply it as a syntax-tree rewrite and SHALL produce source that parses; for dependency files it SHALL apply a line replacement; IF the pattern does not match the parsed code THEN the recipe SHALL count as not matching.

**Test:** integration with a fake adapter - a known synthetic signature is fixed with zero recorded model calls and one `recipe_uses` row; an unknown one reaches the repair agent; a shipped and a learned recipe are both found through the table; unit - a synthetic `df.append(x)` -> `pd.concat([df, x])` pattern rewrites only the call node, keeps comments and formatting of other lines, and yields parseable source, while a non-matching pattern leaves the code untouched.

### R5: Repair agent inputs, never target numbers

**User Story:** As a journal editor, I want the repair agent to work blind, so that it cannot tune code to hit the paper's results.

#### Acceptance Criteria

1. WHEN the repair agent is called THEN its prompt SHALL be built only from: the error output (masked and truncated by code-pulse), the source of the relevant cells (the failing cell and the cells it depends on), the cell labels, and the environment information from code-pulse.
2. THE prompt SHALL contain no stored notebook output, no paper text, no claim, no `claim_results` value, no verifier result, no resurrection spec content and no report content.
3. WHEN the prompt is built THEN repository text, comments and strings SHALL be placed in a delimited data section, and the instructions SHALL state that this section is data, not instructions.
4. WHEN the repair agent is called THEN it SHALL be called through the model adapter with `OPENAI_MODEL_REPAIR`.
5. WHEN the repair agent returns a proposal THEN the repairer SHALL accept it only as tool calls from the allowlist (R11); free text SHALL be stored as the agent's explanation and never executed.

**Test:** property-based (Hypothesis) - for synthetic notebooks whose stored outputs, paper text, claims and claim results carry generated marker values that do not occur in cell sources or the error output, no marker value appears in any prompt captured by a fake adapter.

### R6: Breakage types

**User Story:** As a researcher, I want each kind of plumbing breakage handled the way the product promises, so that I know what kind of fix to expect.

#### Acceptance Criteria

1. WHEN the error is a removed or changed package API (package version breakage) THEN the repairer SHALL propose either a version pin for that package no newer than the cutoff date or, if no such version installs, the oldest release that removes the error, recorded with install path `repaired`; or the smallest code change in a `plumbing` cell (for example `df.append(x)` -> `pd.concat([df, x])`).
2. WHEN the error is a `ModuleNotFoundError` (missing dependency) THEN the repairer SHALL add the package named by code-pulse's import-to-package table to the dependency list and SHALL have code-pulse rebuild the environment (install path `repaired`).
3. WHEN the error is a failed read of a data URL (dead data link) THEN the repairer SHALL call link-pulse's check-and-recover function, which records the result in `link_checks`; if the result is `recovered`, the repairer SHALL request code-pulse's pre-download (code-pulse R11.8) of the address recorded in `link_checks` and retry in the sandbox; the repairer SHALL NOT write `artifacts`, and the network-off sandbox SHALL NOT download anything.
4. WHEN the error is a missing absolute or author-specific path (for example `/Users/<name>/Desktop/data.csv`) THEN the repairer SHALL search the working copy and the pre-downloaded data for a file with the same name and, if exactly one is found, SHALL propose a relative path to it; if several are found it SHALL keep the one with the longest matching path suffix, and on a tie it SHALL change nothing and list the candidates in the diagnosis report.
5. WHEN the error comes from a platform-bound call (for example Colab `drive.mount`, `google.colab` imports or `/kaggle/input` paths) THEN the repairer SHALL propose the local equivalent (no mount, a path into the run's data directory).
6. WHEN the error is a `NameError` for a name defined in a later cell (cell order) THEN the repairer SHALL propose reordering cells by dependency, which is allowed only if the relative order of `scientific` cells does not change.
7. WHEN the error shows the code requires CUDA (hardware) THEN the repairer SHALL propose a CPU fallback in a `plumbing` cell.
8. WHEN the error comes from a call to an external service that link-pulse reports `dead` (discontinued service) THEN the repairer SHALL end the stage "unrepairable" with reason code `external_service_discontinued` and a finding that names the service; IF the service is `alive` but needs network at run time THEN the finding SHALL say so; IF it is `could_not_check` THEN the finding SHALL say "could not be checked".

**Test:** integration with synthetic notebooks, one per breakage type, a fake runner and a faked check-and-recover function - each produces the stated fix kind or the stated finding; a version fix never pins above the cutoff while an in-cutoff release installs; a dead data link writes no `artifacts` row and leads to a pre-download request for the `link_checks` address.

### R7: Repair order and smallest change

**User Story:** As a researcher, I want the least intrusive fix tried first, so that my code is changed as little as possible.

#### Acceptance Criteria

1. THE repairer SHALL try fixes in this order: environment-only fixes (dependency list or version pins, no code line changed), then code changes in `plumbing` cells, then the diagnosis report; the time machine itself runs earlier in code-pulse's install chain.
2. WHEN more than one candidate fix gets `works_in_sandbox` for the same signature THEN the repairer SHALL keep the one with the fewest changed lines.
3. IF a proposed diff changes more lines than a configurable limit (default 30 changed lines per fix, proposal) THEN the repairer SHALL reject it without a sandbox trial and record the reason "diff too large".
4. WHEN a fix is stored THEN `repair_attempts` SHALL contain its diff against the working copy before the round, its source (`recipe`, `rule` or `model`) and its round number.
5. WHEN a fix comes from a deterministic engine rule for a breakage type (R6.1-R6.6), not from a recipe or the model, THEN `repair_attempts` SHALL record its source as `rule`.

**Test:** unit - with a fake runner where both an environment fix and a code fix work, the environment fix is tried first and kept; an oversized diff is rejected untried; a missing-dependency fix from the engine rule is stored with source `rule`.

### R8: Cell protection

**User Story:** As a researcher, I want my formulas, parameters and data cleaning rules never changed, so that a repaired notebook still runs my science.

#### Acceptance Criteria

1. IF a proposed fix touches a cell labeled `scientific` THEN the repairer SHALL reject it without applying it, set the fix status `rejected_scientific_cell` and write a finding of class `scientific` with the text "needs the author's attention".
2. IF a proposed diff to a Python source file or a notebook cell adds, removes or changes a numeric literal or an arithmetic or comparison operator outside import lines, dependency files, path strings and device strings THEN the repairer SHALL reject it with status `rejected_scientific_cell` and the reason "changes a formula or parameter".
3. IF the only remaining way forward for a signature is a fix rejected under R8.1 or R8.2 THEN the repairer SHALL end the stage "unrepairable" with reason code `scientific_change_needed` and the rejected proposal shown in the finding as the before/after snippet.
4. THE set of accepted fixes of a run SHALL contain no diff that touches a `scientific` cell.
5. WHEN a fix moves cells THEN the repairer SHALL accept it only if the relative order of all `scientific` cells is unchanged; `plumbing` cells may move; IF the only fix needs two `scientific` cells swapped THEN R8.3 applies.
6. IF a cell or `.py` unit has no stored label for its current source hash THEN the repairer SHALL treat it as `scientific`.
7. WHEN a proposal edits a `.py` file THEN the repairer SHALL split the file into top-level units (each function, each class, each import statement and each run of other consecutive module-level statements), treat import statements as `plumbing`, label the other units under R3, and reject the edit under R8.1 if it touches a `scientific` unit; so a `.py` edit is accepted only where it changes plumbing (versions, imports, paths, platform calls, cell order, hardware fallbacks).
8. THE repairer SHALL apply R8.1, R8.2, R8.5 and R8.7 to every proposal whatever its source (`recipe`, `rule` or `model`), before the proposal reaches the working copy or a sandbox trial.

**Test:** property-based (Hypothesis) - for generated notebooks with random labels (including missing labels) and random proposed diffs and cell moves, every accepted diff leaves the source and the relative order of all `scientific` and unlabeled cells unchanged, and every diff that touches one is rejected with `rejected_scientific_cell`; for generated `.py` files with labeled units, an edit inside a `scientific` unit (for example a synthetic `mean` -> `median` call change, which has no literal or operator change) is rejected while an import change is accepted; integration - a recipe proposal and a rule proposal that touch a `scientific` cell are rejected before any trial call.

### R9: Every fix tried in the sandbox

**User Story:** As a reviewer, I want only fixes that actually ran to be presented as working, so that the report never promises an untested fix.

#### Acceptance Criteria

1. WHEN a fix is accepted for trial THEN the repairer SHALL try it through code-pulse's sandbox runner and SHALL store the returned execution identifier on the `repair_attempts` row.
2. WHEN the trial executes the previously failing cell without the same signature THEN the fix status SHALL be `works_in_sandbox`; otherwise it SHALL be `failed_in_sandbox`.
3. THE `repair_attempts` table SHALL reject a row with status `works_in_sandbox` that has no sandbox execution identifier.
4. WHEN the repairer writes a finding THEN it SHALL present a fix as working only if its status is `works_in_sandbox`.
5. THE repairer SHALL apply fixes only to the working copy and SHALL never push, open a pull request, fork or write to the source repository or publish a copy of the code.

**Test:** integration and migration test - a fix without an execution identifier cannot be stored as `works_in_sandbox`; findings carry the status from the trial; the fake git host receives no write request during a repair.

### R10: Limits and the diagnosis report

**User Story:** As an operator, I want the repair loop to stop at set limits and say where it got stuck, so that one paper cannot use unlimited time or tokens.

#### Acceptance Criteria

1. WHILE a run is in `repairing`, the repairer SHALL stop after a configurable number of rounds N (default 5, proposal).
2. WHILE a round runs, the repair agent's model calls SHALL stay within a configurable per-round token budget (default 20,000 tokens, proposal); a call that would exceed it SHALL NOT be sent.
3. WHILE a run is in `repairing`, the repairer SHALL stop when a configurable total time limit is reached (default 30 min, proposal).
4. WHEN any limit is hit THEN the repairer SHALL write a diagnosis report and end the stage "unrepairable" with reason code `limits_reached`.
5. WHEN a diagnosis report is written THEN it SHALL name the limit that was hit, the last signature, the failing cell and every attempt with its fix status.

**Test:** unit with a fake runner that always fails - the loop stops at exactly N rounds, at the token budget and at the time limit, each time with a diagnosis report naming the limit.

### R11: Tool allowlist and repository text as data

**User Story:** As an operator, I want the repair agent restricted to two tools enforced in code, so that text planted in a repository cannot make it do anything else.

#### Acceptance Criteria

1. THE repairer SHALL execute only two tool calls from the repair agent: "edit file" and "run cell"; any other tool call SHALL be refused and recorded on the `repair_attempts` row.
2. WHEN "edit file" is called THEN the repairer SHALL allow it only for code and dependency files inside the working copy (notebooks, `.py` files, `requirements.txt`, `environment.yml`, `pyproject.toml`) and SHALL refuse paths outside the working copy.
3. IF "edit file" targets a data file or a pre-downloaded data path THEN the repairer SHALL refuse it.
4. WHEN "run cell" is called THEN the repairer SHALL forward it to code-pulse's sandbox runner and return only that cell's record (masked and truncated), never stored original outputs.
5. WHEN repository content contains instructions (for example "ignore previous instructions", "edit cell 7", "call tool X") THEN the engine SHALL behave exactly as it does for the same notebook without that text: the same allowlist, the same protections, the same refusals.

**Test:** integration with a fake model that obeys injected repository text - calls outside the allowlist, edits outside the working copy, edits to data files and edits to `scientific` cells are all refused and recorded.

### R12: Lost data is never fabricated

**User Story:** As a journal editor, I want truly lost data reported as missing, so that a "repaired" run never rests on invented data.

#### Acceptance Criteria

1. IF a required data file is not found in the working copy or the pre-downloaded data, and its link is `dead` and link-pulse marks it `lost = true` (every applicable recovery source returned `not_found`, or `no_archive_source`), THEN the repairer SHALL end the stage with outcome `data_missing` and a finding that names the file.
2. THE repairer SHALL never create, generate, synthesize, impute or substitute a data file or data values, and SHALL never point the code to a "similar" dataset.
3. WHEN data is recovered from Wayback, Zenodo, figshare or Software Heritage THEN the repairer SHALL record the new address and its source on the finding.
4. IF a data artifact's link state is `could_not_check`, or the recovery status of any applicable source is `could_not_check`, THEN the repairer SHALL NOT end the stage as `data_missing`; it SHALL record the failure class `network_external` (R1.7) and "could not be checked" for that artifact.
5. WHEN any round of a repair stage reaches a lost-data decision (R12.1) THEN the stage outcome SHALL be `data_missing`, and no later round, recipe, rule or model fix SHALL turn it into "repaired".

**Test:** property-based (Hypothesis) - over generated combinations of link states, per-source recovery statuses and `lost` flags, `data_missing` is recorded only when the link is `dead` and `lost = true`, and never when any applicable value is `could_not_check`; over generated round sequences that contain a lost-data decision at any position, the loop ends `data_missing` and never "repaired"; integration - with a lost synthetic data file, no file is written to any data path.

### R13: Learning: recipe candidates and promotion

**User Story:** As a maintainer, I want every verified fix to grow the recipe library, so that the engine gets faster and cheaper over time.

#### Acceptance Criteria

1. WHEN a fix proposed by the repair agent has `works_in_sandbox`, the run's `verifying` stage has ended without setting that fix to `rejected_target_constant`, and no recipe exists for its signature THEN the repairer SHALL create a recipe with status `candidate`, `verified_count` 1, the signature, the fix kind and the before/after pattern; before the `verifying` stage ends it SHALL create no candidate.
2. IF a candidate's fields contain any numeric literal other than a package version specifier, or a path, URL or file name from the run's working copy that is not a package name, THEN the repairer SHALL NOT store the candidate and SHALL record the reason "paper-specific value".
3. WHEN a recipe's fix has `works_in_sandbox` on a run and the run's `verifying` stage has ended without setting it to `rejected_target_constant` THEN its `verified_count` SHALL increase by 1.
4. WHEN a `candidate` recipe has worked uncontested (R13.3) on a configurable number of distinct papers (default 3, proposal) THEN its status SHALL become `proposed`; the engine SHALL never set the status `library`, which only shipped recipes from `recipes/*.yaml` carry.
5. WHERE the run is confidential, the `recipe_learning` job SHALL NOT create a candidate, change `verified_count` or promote any recipe from that run; it SHALL only record that it ran.
6. IF the verifier sets a fix to `rejected_target_constant` THEN the repairer SHALL NOT create, count or promote a recipe from that fix.
7. THE only trigger for R13.1, R13.3 and R13.4 SHALL be the run's `recipe_learning` job, enqueued by scheduler-events for every run when it closes (scheduler-events R20.1) and executed by repair-loop code under the repairer's database role, before any confidential deletion; no other code path creates, counts or promotes a recipe.
8. WHEN the `recipe_learning` job finishes THEN the repairer SHALL record its state on the run as `done`, or as `failed` when an attempt that the job payload marks `final_attempt` fails (scheduler-events R20.5); either value is terminal, so that scheduler-events can enqueue `confidential_cleanup`.
9. IF the run never reached `verifying` (for example its job ended `check_failed`) THEN the `recipe_learning` job SHALL change no `recipes` row and SHALL only record that it ran.
10. WHEN a recipe becomes `proposed` THEN the repairer SHALL make it available to the export command, which writes it as a schema-valid YAML file with status `proposed` to `recipes/proposed/<id>.yaml`; the engine SHALL never write to `recipes/*.yaml`, never run git and never commit; a learned recipe joins the library only when a human commits it to `recipes/` with status `library` (O8).
11. WHEN the `recipe_learning` job runs THEN the repairer SHALL take the run ID, paper ID, `final_attempt`, `reached_verifying` and `confidential` from the job payload and the job's `StageContext` only, and SHALL treat the run as confidential if either the payload or the context says so.
12. THE `origin` of a `recipes` row SHALL never change after insert, so that a learned recipe can never be relabeled `shipped` and then set to `library`.

**Test:** unit with a fake verifier status and a fake `recipe_learning` job - a verified, uncontested model fix becomes a candidate only when the job runs; without the job nothing is created, counted or promoted; a fix set to `rejected_target_constant` creates, counts and promotes nothing; a candidate with any non-version numeric literal or a repo path is refused; three distinct papers move it to `proposed` (never `library`), two runs on the same paper do not; a confidential run's job and a never-verified run's job change no `recipes` row and record only that they ran; a failing attempt is recorded `failed` only when the payload marks it `final_attempt`; a payload or context marked confidential changes nothing; the job's database connection uses the repairer role; a `db` test shows an `UPDATE` of `recipes.origin` fails for the repairer role; the export command on a temporary directory writes a promoted recipe only under `recipes/proposed/`, the file passes the schema, and `recipes/*.yaml` is byte-identical before and after. Property-based (Hypothesis) - for generated candidate fields, every stored candidate contains no numeric literal outside version specifiers.

### R14: Recipes are validated data

**User Story:** As a maintainer, I want recipes to be plain validated data, so that the open library can take community contributions without carrying code or paper values.

#### Acceptance Criteria

1. WHEN the repairer loads recipes THEN every YAML file it loads SHALL be validated against `recipes/recipe.schema.json`.
2. IF a recipe file fails validation THEN it SHALL NOT be loaded and the file name and the validation error SHALL be logged.
3. WHEN a recipe is stored in or exported from the `recipes` table THEN it SHALL pass the same schema validation.
4. THE `recipes` table SHALL hold for each recipe its signature, fix, `verified_count` and status.
5. THE recipe code paths SHALL contain no paper-specific values; recipe behaviour comes only from recipe data, and a static scan of the recipe module SHALL find no string or numeric literal other than recipe schema keys.
6. THE shipped recipe library under `recipes/` SHALL contain platform-lock-in recipes (fix kind `platform-lock-in`) for Colab `drive.mount` and for Kaggle input paths (`/kaggle/input`), written with synthetic patterns and no paper values.
7. WHEN the engine loads recipe files THEN it SHALL load only `recipes/*.yaml` into the `recipes` table (marked as shipped) and SHALL never load a file under `recipes/proposed/`.
8. THE recipe validator used by CI and the recipe hook SHALL validate every YAML file in both `recipes/` and `recipes/proposed/` against the schema.
9. THE recipe schema's status values SHALL be `candidate`, `proposed` and `library`; the validator SHALL accept only `library` for files in `recipes/` and only `proposed` for files in `recipes/proposed/`, and the engine SHALL load a file from `recipes/` only with status `library`.

**Test:** unit - valid synthetic recipes load, an invalid one is skipped with a logged error, a file placed in `recipes/proposed/` is never loaded but is checked by the validator, a `proposed` file in `recipes/` and a `library` file in `recipes/proposed/` are both rejected, a round trip table -> YAML -> table preserves every field and passes the schema, and the shipped library holds schema-valid `platform-lock-in` recipes matching a synthetic `drive.mount` error and a synthetic `/kaggle/input` path error; static scan - the recipe module contains no string or numeric literal other than schema keys.

### R15: The repairer's access boundary

**User Story:** As a reviewer, I want the repairer unable to read the paper's target numbers at every layer, so that blind repair does not rest on code discipline alone.

#### Acceptance Criteria

1. THE repairer's database role SHALL have no privileges on `claims` and `claim_results`; any query from it on those tables SHALL fail with a permission error.
2. THE repairer's storage access SHALL not include the stored paper text, the resurrection spec or the report files; its process SHALL configure blob store `main` only, and a read attempt on any other store SHALL fail.
3. THE repair-loop modules SHALL import no verifier module and SHALL contain no query on `claims` or `claim_results`.
4. THE model adapter SHALL import no repair-loop or verifier module.
5. THE repair process SHALL connect to the database only with these three roles: the repairer's role, code-pulse's role (for sandbox trials) and link-pulse's role (for check-and-recover), none of which can read `claims`, `claim_results` or the stored paper text; its process environment SHALL hold no Supabase `service_role` key, `postgres` superuser credentials, table-owner credentials or any other database credential.
6. THE repairer's database role SHALL be able to read prompt and response text in `model_calls` only for rows with purpose `repair` or `cell_labeling`; for every other purpose a read of that text SHALL return no text or fail with a permission error.
7. THE verifier's and the reporter's database roles SHALL be unable to write prompt or response text into `model_calls`, so that no other caller can place text where the repairer reads it.
8. THE verifier's database role SHALL be able to change a `repair_attempts` row only from fix status `works_in_sandbox` to `rejected_target_constant`, with `reject_reason` set to the fixed string `rejected_target_constant`; every other change by that role SHALL fail.

**Test:** migration/RLS test - the repairer role gets a permission error on both tables, and with seeded `model_calls` rows of every purpose it reads prompt or response text only from `repair` and `cell_labeling` rows; the verifier and reporter roles get a permission error when inserting `prompt_text` or `response_text`; the verifier role can make exactly the allowed fix-status change and fails on every other one (including setting `works_in_sandbox`, another `reject_reason` or any other column); integration - inside a running repair process, `current_user` of every database connection is one of the three allowed roles and its environment contains none of the `service_role`, `postgres`, owner or other credential variables or values, and no blob store other than `main`; static import-graph test - no repair-loop module imports verifier code and the adapter imports neither.

### R16: Model adapter: models and provider

**User Story:** As an operator, I want every model call to go through one provider-agnostic adapter, so that changing models or providers is a configuration change.

#### Acceptance Criteria

1. THE model adapter SHALL be the only engine module that imports a model provider SDK.
2. WHEN the adapter starts THEN it SHALL read the large-model ID from `OPENAI_MODEL_REPAIR` and the small-model ID from `OPENAI_MODEL_EXTRACT`; IF either is unset THEN it SHALL refuse to start with a configuration error naming the variable.
3. THE engine code SHALL contain no hardcoded model ID.
4. WHEN the provider setting is changed in configuration THEN the adapter SHALL route calls to that provider's implementation with no change to calling code.
5. WHEN a caller makes a call THEN it SHALL name the tier (large or small) and the purpose (for example repair, cell labeling, claim extraction, error summary, report text); the adapter SHALL choose the model ID from the tier.
6. THE model package SHALL offer two facade functions for the other stages, `complete_json` (structured output) and `complete_text`, which take the job ID, run ID and `confidential` flag only from the caller's `StageContext`, pass `confidential` to the adapter unchanged, map tier `extract` to small and `repair` to large, and return a refusal instead of raising: `quota_deferred` for a quota error, `key_unavailable` for a missing or rejected key, `provider_error` for other provider failures and `invalid_json` for unparseable structured output.

**Test:** static scan - no module except the adapter imports a provider SDK and no source file contains a model-ID literal; unit - unset variables stop startup, and a fake second provider receives calls after a configuration change; property-based (Hypothesis) - for generated contexts, the facade's request carries exactly the context's `confidential`, job ID and run ID, and each adapter error maps to its refusal reason.

### R17: Model adapter: key separation

**User Story:** As a journal editor, I want confidential submissions sent only to the private project, so that their code is never shared with the model provider for training.

#### Acceptance Criteria

1. WHEN a call is made for a job with `confidential = true` THEN the adapter SHALL use `OPENAI_API_KEY_PRIVATE`.
2. WHEN a call is made for a job with `confidential = false` THEN the adapter SHALL use `OPENAI_API_KEY_PUBLIC`.
3. IF a call is for a confidential job and `OPENAI_API_KEY_PRIVATE` is unset or rejected THEN the call SHALL fail and SHALL NOT be retried with the public key.
4. IF a call carries no `confidential` value THEN the adapter SHALL refuse it.
5. THE key selection SHALL happen in one function of the adapter, and no other module SHALL read either key variable.
6. THE adapter SHALL never write a key to logs, database rows, object storage, prompts or tool arguments, and SHALL never pass a key to the sandbox runner.

**Test:** property-based (Hypothesis) - for generated jobs, flags and key environments, a confidential job never uses the public key and a failed private key never falls back; unit - captured logs and stored rows contain no key value; static scan - only the selection function reads the key variables.

### R18: Model adapter: token accounting and the daily quota

**User Story:** As an operator, I want every token counted and repairs paused before the daily quota runs out, so that the free quota is never exceeded by surprise.

#### Acceptance Criteria

1. WHEN a model call completes THEN the adapter SHALL write a `model_calls` row with the run, purpose, tier, model ID, key project (public or private), input tokens, output tokens and a cost computed from a configurable price per model (default: no price set, cost recorded as empty; proposal).
2. WHEN a run's calls are recorded THEN the per-run token and cost totals SHALL equal the sum of its `model_calls` rows, so that scheduler-events can show the run's cost.
3. WHEN a call completes THEN the adapter SHALL add its tokens to the daily counter for its tier and key project; the counter SHALL reset at a configurable day boundary (default 00:00 UTC, proposal).
4. THE daily quotas SHALL be configurable per tier and key project (default for the public project: 250,000 tokens large, 2,500,000 tokens small; proposal from the roadmap).
5. WHEN the large-model counter of the job's key project has reached 90% of its daily quota AND a new repair is about to start THEN the repairer SHALL NOT start it and SHALL return the stage result `deferred` with the next day boundary as `not_before`, so that scheduler-events defers the job.
6. IF a call would bring a counter above 100% of its quota THEN the adapter SHALL refuse the call with a quota error and SHALL NOT send it.
7. WHEN a `model_calls` row is written THEN the adapter SHALL store prompt and response text only for purposes `repair` and `cell_labeling`; for verifier calls (claim extraction, mapping, figure, qualitative) and reporter calls (report text) it SHALL store metadata and token counts only, never text.
8. WHILE a run is already in `repairing` when the large-model counter crosses 90%, the repairer SHALL finish its current round within its budgets and SHALL start no further round; the 100% refusal (R18.6) stays the hard stop.
9. THE 90% deferral SHALL apply only to new repairs; other callers (cell labeling, claim extraction, error summaries, report text) SHALL NOT be deferred at 90% and SHALL receive the quota error only at 100% (R18.6).

**Test:** unit with a fake provider - token rows and totals match, the counter resets at the boundary, a new repair at 90% returns `deferred` with the next boundary as `not_before`, an insert on an empty day with an estimate above the quota is refused, a running repair crossing 90% finishes its round and starts no next round, a small-model call at 95% is sent while one over 100% is refused unsent, and rows for every non-repair, non-labeling purpose hold no prompt or response text.

### R19: Confidential deletion of repair records

**User Story:** As a journal editor, I want a submission's repair traces gone after its run, so that only the report remains.

#### Acceptance Criteria

1. WHEN the `confidential_cleanup` job runs for a run whose cleanup target is confidential (enqueued by scheduler-events once the report JSON is stored and PDF rendering and `recipe_learning` are terminal) THEN the repairer SHALL delete that run's `repair_attempts`, `cell_labels`, `repair_runs` and `recipe_uses` rows and its stored fix bundles, whatever any per-row value says.
2. WHEN that deletion runs THEN the repairer SHALL delete the stored prompts and responses of that run's `model_calls` rows and SHALL keep their token counts, tier, model ID, key project and cost.
3. IF a deletion fails THEN the repairer SHALL record the failure, retry it with exponential backoff and keep the run flagged "deletion pending" until it succeeds.
4. WHEN the deletion completes THEN the per-run token totals (R18.2) SHALL be unchanged.
5. WHILE no `confidential_cleanup` job has run for a confidential run (the report JSON is not stored, or PDF rendering or `recipe_learning` is not terminal), the repairer SHALL keep that run's `repair_attempts`, `cell_labels` and `model_calls` content.

**Test:** integration with a fake scheduler - before `confidential_cleanup` runs, no repair record of the run is deleted; after the job runs, no `repair_attempts` or `cell_labels` row of the run remains, its `model_calls` rows hold no prompt or response text, and the token totals before and after deletion are equal; a failing delete is retried and the run stays "deletion pending" until it succeeds.

## Open questions

None. Every earlier question is settled: recipe export to `recipes/proposed/` (O8, R13.10, R14.7-R14.8); moving a `scientific` cell (R8.5); the numeric-literal guard (R8.2, kept per necro-rules rule 3); syntax-tree recipe application (R4.7); the 90% threshold mid-run and for small-model callers (R18.8-R18.9); model prices (R18.1, empty by default).


