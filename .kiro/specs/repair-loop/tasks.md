# Implementation Plan: repair-loop

Prerequisites: worker-foundation merged; scheduler-events merged before step 36; code-pulse merged before step 37 (link-pulse is reached only through the scheduler registry at run time, so it need not be merged; only `repair/adapters.py` imports `code_pulse`; only `repair/wiring.py` imports `scheduler`). Every other step uses Protocols with fakes. The Crew Task Runner plan with the same steps in the same order is `tasks.yaml`. It also comes in two parts cut verbatim from it: `tasks.part1.yaml` (steps 1-35, Protocols with fakes only, needs only worker-foundation) and `tasks.part2.yaml` (steps 36-39 and rf01, after part 1, scheduler-events and code-pulse are merged). Night steps edit files only; the runner runs `python scripts/verify.py` and commits. Steps marked (approval) carry `force_approval: true`: the two steps that add deletion code. Step 1 needs a shell.

`M` = `services/worker/src/necromancer_worker/model`, `R` = `services/worker/src/necromancer_worker/repair`, `T` = `services/worker/tests`.

- [ ] 1. Dependencies and settings placeholders (needs a shell)
  - Files: `services/worker/pyproject.toml`, `services/worker/uv.lock`, `.env.example`, `T/test_model_dependencies.py`
  - Test: `openai`, `jsonschema` and `libcst` are pinned with `==`; `.env.example` lists every model and repair variable from design.md with an empty value
  - _Requirements: R16.1, R16.2, R17.1, R17.2_

- [ ] 2. Model types and settings
  - Files: `M/__init__.py`, `M/types.py`, `M/settings.py`, `T/test_model_settings.py`
  - Test: unset `OPENAI_MODEL_REPAIR` or `OPENAI_MODEL_EXTRACT` raises `ModelConfigError` naming the variable; quota, boundary and price defaults; `TEXT_STORED_PURPOSES` is exactly repair and cell_labeling
  - _Requirements: R16.2, R16.5, R18.1, R18.3, R18.4_

- [ ] 3. Key selection
  - Files: `M/keys.py`, `T/test_model_keys.py`
  - Test: Hypothesis - for generated flags and key environments, confidential never yields the public key, an empty private key raises `KeyUnavailable`, `None` is refused; returned values are masked `Secret`s
  - _Requirements: R17.1-R17.5_

- [ ] 4. Model ports and fakes
  - Files: `M/ports.py`, `M/testing.py`, `T/test_model_testing.py`
  - Test: fakes satisfy their Protocols; `MemoryTokenCounterStore.reserve` refuses above quota, also on an empty day; `FakeProvider` records the key project of each request
  - _Requirements: R16.4, R18.3, R18.6_

- [ ] 5. Model adapter
  - Files: `M/adapter.py`, `T/test_model_adapter.py`
  - Test: reserve, call, settle and one `model_calls` row per call; text stored only for repair and cell_labeling; cost from prices or empty; over-quota call refused unsent; quota state and next day boundary; second provider receives calls after a config change; no key in logs or rows; a private key failure never retries with the public key
  - _Requirements: R16.4, R16.5, R17.3, R17.6, R18.1-R18.4, R18.6, R18.7, R18.9_

- [ ] 6. OpenAI provider
  - Files: `M/openai_provider.py`, `T/test_model_openai_provider.py`
  - Test: with an injected `httpx.MockTransport`, a Responses API reply maps to text, tool calls and token usage; 401 raises `KeyUnavailable`; 5xx after retries raises `ModelError`
  - _Requirements: R16.1, R16.4, R17.3_

- [ ] 7. Migration: model calls and token counters
  - Files: `supabase/migrations/20261204040000_repair-loop_model_calls.sql`, `T/test_model_migration.py` (`db`)
  - Test: tables exist in `engine`; the text check constraint rejects text on a non-repair row; verifier and reporter cannot insert the text columns; grants per role (verifier and reporter cannot select text columns; scheduler column SELECT); no foreign keys outside the file
  - _Requirements: R15.6, R15.7, R18.1, R18.3, R18.7_

- [ ] 8. Postgres model stores
  - Files: `M/pg_store.py`, `T/test_model_pg_store.py` (`db`)
  - Test: rows round trip; run totals equal the sum of rows; `clear_text` keeps tokens; an estimate above the quota on an empty day is refused; two connections reserving the last tokens: only one succeeds
  - _Requirements: R18.1-R18.3, R18.6, R19.2_

- [ ] 9. Model facade
  - Files: `M/facade.py`, `T/test_model_facade.py`
  - Test: Hypothesis - the request carries exactly the context's `confidential`, job ID and run ID; `extract`/`repair` map to small/large; quota, key, provider and JSON errors map to `quota_deferred`, `key_unavailable`, `provider_error`, `invalid_json`
  - _Requirements: R16.5, R16.6, R17.1, R17.2, R17.3_

- [ ] 10. Repair types and settings
  - Files: `R/__init__.py`, `R/types.py`, `R/settings.py`, `T/test_repair_types.py`
  - Test: enum values equal the contract strings (fix statuses, sources recipe/rule/model, reason codes, recipe statuses); setting defaults
  - _Requirements: R1.8, R7.5, R9.2, R10.1-R10.3, R13.4_

- [ ] 11. Repair ports and fakes
  - Files: `R/ports.py`, `R/testing.py`, `T/test_repair_testing.py`
  - Test: every fake satisfies its Protocol; `FakeTrialRunner` returns scripted results per bundle; `MemoryRecipeStore.lookup` orders library, candidate, proposed and never changes `origin`
  - _Requirements: R4.1, R9.1, R12.1, R13.12_

- [ ] 12. Migration: repair tables
  - Files: `supabase/migrations/20261204040100_repair-loop_repair_tables.sql`, `T/test_repair_migration.py` (`db`)
  - Test: tables and checks exist; `works_in_sandbox` without `execution_id` is rejected; a learned recipe cannot be stored as `library`; `origin` cannot change; the verifier can make only the `works_in_sandbox` -> `rejected_target_constant` change with the fixed `reject_reason`; function execute revoked; grants per role
  - _Requirements: R9.3, R13.4, R13.12, R14.4, R15.1, R15.8_

- [ ] 13. Postgres repair stores (approval: deletion SQL)
  - Files: `R/pg_store.py`, `T/test_repair_pg_store.py` (`db`)
  - Test: labels, attempts, runs, recipes, uses and learning state round trip; distinct-paper count; `delete_run_records` touches only the given run
  - _Requirements: R3.4, R7.4, R13.3, R13.4, R19.1_

- [ ] 14. Error signature
  - Files: `R/signature.py`, `T/test_repair_signature.py`
  - Test: Hypothesis - normalisation is idempotent; messages differing only in paths, numbers, addresses or user names give one signature; attribute or exception name changes give different ones; no input digit survives outside placeholders; package rule for import errors and frames; version stored beside the signature
  - _Requirements: R2.1-R2.5_

- [ ] 15. Recipe schema and validator folder rule (CI and hook gate)
  - Files: `recipes/recipe.schema.json`, `recipes/proposed/.gitkeep`, `scripts/validate_recipe.py`, `scripts/tests/test_validate_recipe.py`
  - Test: status enum is candidate, proposed, library; a `proposed` file in `recipes/` and a `library` file in `recipes/proposed/` both fail; both folders are scanned
  - _Requirements: R14.8, R14.9_

- [ ] 16. Recipe loader, lookup and matching
  - Files: `R/recipes.py`, `T/test_repair_recipes.py`
  - Test: only `recipes/*.yaml` load, invalid files are skipped with a logged error, `proposed/` is never loaded, a non-`library` status in `recipes/` is refused; version ranges match; order library, candidate, proposed with environment kinds first; YAML round trip; static scan finds no literal other than schema keys
  - _Requirements: R4.1, R4.2, R4.6, R14.1-R14.5, R14.7, R14.9_

- [ ] 17. Recipe rewrite
  - Files: `R/rewrite.py`, `T/test_repair_rewrite.py`
  - Test: a synthetic `df.append(x)` -> `pd.concat([df, x])` pattern rewrites only the call, keeps comments and other formatting, output parses; no match returns None; dependency files use a line replacement
  - _Requirements: R4.7_

- [ ] 18. Shipped platform recipes
  - Files: `recipes/colab-drive-mount.yaml`, `recipes/kaggle-input-path.yaml`, `T/test_repair_shipped_recipes.py`
  - Test: both files pass the schema with status `library` and kind `platform-lock-in`, contain no paper values, and match a synthetic `drive.mount` error and a synthetic `/kaggle/input` path error
  - _Requirements: R14.6_

- [ ] 19. Cell and `.py` unit labeling
  - Files: `R/units.py`, `R/labeling.py`, `T/test_repair_units.py`, `T/test_repair_labeling.py`
  - Test: `.py` files split into import, function, class and statement-run units; every cell labeled before round 1; prompts carry source and position only; invalid, failed or quota-refused answers give `scientific`; changed source relabels; import units need no call; small tier and cell_labeling purpose
  - _Requirements: R3.1-R3.5, R8.7_

- [ ] 20. Working copy and diffs
  - Files: `R/working_copy.py`, `T/test_repair_working_copy.py`
  - Test: cell and file edits on an overlay; scratch copies and rollback; the snapshot listing is unchanged; unified diff and changed-line count; dependency list edits produce a bundle
  - _Requirements: R7.3, R7.4, R9.5_

- [ ] 21. Cell and unit protection
  - Files: `R/protection.py`, `T/test_repair_protection.py`
  - Test: Hypothesis - for generated notebooks with random and missing labels, edits and moves, every accepted change leaves scientific and unlabeled sources and their relative order unchanged; for generated `.py` files, an identifier-only change in a scientific unit is rejected and an import change passes
  - _Requirements: R8.1, R8.4, R8.5, R8.6, R8.7_

- [ ] 22. Literal and operator guard
  - Files: `R/guard.py`, `T/test_repair_guard.py`
  - Test: Hypothesis - added, removed or changed numeric literals and arithmetic or comparison operators in `.py` files and notebook cells are rejected; import lines, path strings, device strings and dependency files are exempt
  - _Requirements: R8.2_

- [ ] 23. Breakage classification
  - Files: `R/breakage.py`, `T/test_repair_breakage.py`
  - Test: synthetic errors map to each breakage kind (package version, missing dependency, dead data link, author path, platform, cell order, hardware, external service, install)
  - _Requirements: R6.1-R6.8_

- [ ] 24. Environment rules
  - Files: `R/rules_env.py`, `T/test_repair_rules_env.py`
  - Test: a missing module adds the mapped package; version pins never exceed the cutoff while an in-cutoff release installs; otherwise oldest later release first; every proposal has source `rule` and no code change
  - _Requirements: R6.1, R6.2, R7.1, R7.5_

- [ ] 25. Code rules
  - Files: `R/rules_code.py`, `T/test_repair_rules_code.py`
  - Test: author path to a unique match, longest suffix wins, a tie gives no change and candidates for diagnosis; Colab and Kaggle platform calls get the local equivalent; cell order reorders plumbing cells only; CUDA errors are handed to the agent with a hint
  - _Requirements: R6.4-R6.7, R7.5_

- [ ] 26. Data link, external service and lost data
  - Files: `R/rules_data.py`, `T/test_repair_rules_data.py`
  - Test: Hypothesis decision table - `data_missing` only for `dead` with `lost = true`, never with any `could_not_check`; `recovered` requests a pre-download and no `artifacts` write; discontinued service gives unrepairable with `external_service_discontinued`; no data file is ever written
  - _Requirements: R6.3, R6.8, R12.1-R12.4_

- [ ] 27. Prompt builder
  - Files: `R/prompt.py`, `T/test_repair_prompt.py`
  - Test: Hypothesis - marker values placed in stored outputs, paper text, claims, claim results and report content never appear in any built prompt; repository text sits in the data block with the data-not-instructions sentence
  - _Requirements: R5.1-R5.3_

- [ ] 28. Tool allowlist
  - Files: `R/tools.py`, `T/test_repair_tools.py`
  - Test: only `edit_file` and `run_cell` execute; other tools, paths outside the working copy, data files, scientific cells and scientific `.py` units are refused and recorded; `run_cell` runs the current bundle and returns only that cell's fresh record
  - _Requirements: R11.1-R11.4, R8.1, R8.2_

- [ ] 29. Repair agent round
  - Files: `R/agent.py`, `T/test_repair_agent.py`
  - Test: with `FakeProvider` obeying injected repository text, refusals match the clean run; free text is stored as explanation; the per-round token budget stops before an over-budget call; large tier and `OPENAI_MODEL_REPAIR`
  - _Requirements: R5.4, R5.5, R10.2, R11.5_

- [ ] 30. Single gate, trial, fix status and diagnosis
  - Files: `R/protection.py` (`check_proposal`), `R/trial.py`, `R/diagnosis.py`, `T/test_repair_trial.py`, `T/test_repair_diagnosis.py`
  - Test: recipe, rule and model proposals touching a scientific cell or unit are rejected with no trial call; fixes go through `TrialRunner`; status set from the trial; execution ID stored; oversized diffs rejected untried; smallest working fix kept; findings present only `works_in_sandbox` as working; the diagnosis names the limit, last signature, failing cell and every attempt
  - _Requirements: R7.2, R7.3, R8.1, R8.2, R8.8, R9.1, R9.2, R9.4, R10.5_

- [ ] 31. Repair loop
  - Files: `R/loop.py`, `T/test_repair_loop.py`
  - Test: order recipes, rules, agent with environment before code; round, time and token limits give `limits_reached`; a new error at a later cell starts the next round; 90% before start defers to the next boundary; crossing 90% mid-run finishes the round only; scientific-only path gives `scientific_change_needed`; install never succeeding gives `environment_not_installable`; Hypothesis - a lost-data decision anywhere ends `data_missing`, never repaired
  - _Requirements: R1.3, R1.4, R4.3-R4.5, R7.1, R8.3, R10.1, R10.3, R10.4, R12.5, R18.5, R18.8_

- [ ] 32. Environment guard
  - Files: `R/guard_env.py`, `T/test_repair_guard_env.py`
  - Test: Hypothesis - environments with `SUPABASE_SERVICE_ROLE_KEY`, a foreign `NECRO_DB_URL_*`, a DSN of the wrong role, `NECRO_BLOB_STORES` other than `main` or any non-`MAIN` blob variable are refused; the allowed set passes
  - _Requirements: R15.2, R15.5_

- [ ] 33. Stage function
  - Files: `R/stage.py`, `T/test_repair_stage.py`
  - Test: Hypothesis - every written outcome carries exactly one allowed reason code; `network_external` and `infrastructure` give `failed` with no outcome; quota deferral returns `deferred` with `not_before`
  - _Requirements: R1.1, R1.2, R1.5-R1.10, R18.5_

- [ ] 34. Recipe learning job
  - Files: `R/learning.py`, `T/test_repair_learning.py`
  - Test: payload facts drive the job; candidates only from uncontested model fixes after `verifying`; `rejected_target_constant` creates, counts and promotes nothing; non-version numeric literals and repo paths are refused; three distinct papers give `proposed`, never `library`; confidential (payload or context) and never-verified runs change nothing and record `done`; `failed` only on `final_attempt`
  - _Requirements: R13.1-R13.9, R13.11_

- [ ] 35. Export command
  - Files: `R/export.py`, `R/export_main.py`, `T/test_repair_export.py`
  - Test: on a temporary tree, proposed recipes are written as schema-valid YAML only under `recipes/proposed/`; an output directory not named `proposed` is refused; `recipes/*.yaml` byte-identical before and after
  - _Requirements: R13.10_

- [ ] 36. Confidential cleanup participant (approval: deletes data)
  - Files: `R/cleanup.py`, `T/test_repair_cleanup.py`
  - Test: nothing is deleted before the job runs; a confidential target removes attempts, labels, runs, uses and fix bundles of the run whatever the rows say, `model_calls` text is NULL with tokens unchanged; a non-confidential target deletes nothing; failures keep "deletion pending"
  - _Requirements: R19.1-R19.5_

- [ ] 37. Production adapters over code-pulse and the link checker
  - Files: `R/adapters.py`, `T/test_repair_adapters.py`
  - Test: `CodePulseTrials` forwards to `code_pulse.repair_service` with code-pulse's fakes; `PgCellSource` reads cells and masked failing records without output columns; `CodePulseImportMap` maps a synthetic module; `LinkCheckerRecovery` maps `LinkResult` incl. `recovery_ref`
  - _Requirements: R5.1, R6.2, R6.3, R9.1, R11.4, R12.1, R12.3_

- [ ] 38. PyPI and finding-sink adapters
  - Files: `R/adapters.py`, `T/test_repair_adapters_external.py`
  - Test: PyPI releases with upload times, outage and cache; cards carry exactly the `CARD_SCHEMA` keys, scientific cards say "needs the author's attention" with no after snippet; empty sink raises; reports' `validate_card` passes when importable
  - _Requirements: R6.1, R8.1, R9.4, R12.1, R12.3_

- [ ] 39. Wiring, CLI entries and boundary tests
  - Files: `R/wiring.py`, `R/__main__.py`, `R/learning_main.py`, `T/test_repair_wiring.py`, `T/test_repair_boundaries.py`, `T/test_repair_roles.py` (`db`)
  - Test: `wire` registers stage `repairing`, job `recipe_learning` and cleanup participant `repairer` in pool `repairer`, after the environment guard; static - only `M/openai_provider.py` imports `openai`; `repair` never imports `verifier`, `link_pulse` or `reports`; `model` imports neither; no model-ID literal; no `claims`, `claim_results`, `paper_texts` strings in `repair/`; only `M/keys.py` names the key variables; only `R/adapters.py` imports `code_pulse` and only `R/wiring.py` imports `scheduler`; db - the three repair-process roles have no USAGE on `verifier_private` and no privilege on claims or paper texts; `necro_repairer` reads no text of non-repair purposes
  - _Requirements: R15.1-R15.6, R16.1, R16.3, R17.5_

- [ ] rf01. review-followup: get the finding sink through `registry.get_finding_sink(role)`
  - Files: `R/adapters.py`, `T/test_repair_wiring.py`, `design.md`
  - Tests: the sink is looked up per call with the repairer role; `RegistryError` gives the infrastructure failure
  - _Requirements: R10.1 (X2)_
