# Implementation Plan: verifier

Read `requirements.md` and `design.md` in this folder first. Every step edits files only, ships its own tests (docstring `Covers verifier R<n>.`), writes code formatted for ruff (line length 100) and mypy strict, uses synthetic data only (never a real paper's numbers) and leaves `python scripts/verify.py` green. Code lives in `services/worker/src/necromancer_worker/verifier/`, tests in `services/worker/tests/test_verifier_<module>.py`. Only `core` and modules inside `verifier` may be imported; `verifier/adapters.py` and `verifier/wiring.py` may also import `necromancer_worker.model`, `necromancer_worker.scheduler.registry` and `necromancer_worker.code_pulse.ports`. Nothing imports `repair` or `openai`. No step writes a migration other than the one step 17 names.

Attended steps (`force_approval: true`): 1 (adds dependencies, needs a shell), 16 (confidential data-deletion code), 17 (migration), 18 (store with the deletion call), 20 (wires the cleanup participant). Plan order (W5): after scheduler-events, link-pulse and repair-loop are merged, and after code-pulse's PR #2 grants (`necro_verifier` select on `code_runs`, `executions`, `cell_runs`); every port is a Protocol with a fake, so steps 2-18 wait for no other spec's code. Steps 19-20 use scheduler-events' `Registry`, repair-loop's model facade and the other specs' tables.

- [ ] 1. Add `pillow` and `pypdfium2` to the worker (ATTENDED, needs shell)
  - Files: `services/worker/pyproject.toml`, `services/worker/uv.lock`, `.env.example` (append empty `VERIFIER_*` placeholders from design.md "Settings")
  - Shell: `uv add --directory services/worker "pillow==<v>" "pypdfium2==<v>"` (newest stable with Python 3.12 wheels for linux/amd64 and linux/arm64), `python scripts/verify.py`
  - Tests: none new; existing pin check (worker-foundation R1.2) still passes
  - _Requirements: R9.1, R18.1, R18.2_

- [ ] 2. Types and settings
  - Files: `verifier/__init__.py`, `verifier/types.py`, `verifier/config.py`, `tests/test_verifier_config.py`
  - Tests: defaults, per-kind partial factor override, invalid values raise `SettingsError`
  - _Requirements: R2.5, R2.6_

- [ ] 3. Number parsing, normalization and tolerances
  - Files: `verifier/numbers.py`, `verifier/tolerance.py`, `tests/test_verifier_numbers.py`, `tests/test_verifier_tolerance.py`
  - Tests: format/parse round trip (Hypothesis); `normalize` equalities; tolerance formula, never below the default, value 0 uses the absolute tolerance, partial band = tolerance x factor (Hypothesis); a synthetic recipe carrying a factor field leaves the factor and tolerances unchanged
  - _Requirements: R2.1, R2.2, R2.3, R2.5, R2.6, R6.4_

- [ ] 4. Ports and fakes
  - Files: `verifier/ports.py`, `verifier/testing.py`, `tests/test_verifier_testing.py`
  - Tests: each fake satisfies its Protocol (`isinstance` with `runtime_checkable` or structural assignment under mypy); `FakeModel` records purpose, tier, `ctx.job_id` and `ctx.confidential`; `InMemoryVerifierStore` refuses a second critical-cells record and duplicate results, and its `delete_confidential` removes the five tables' rows
  - _Requirements: R5.4, R12.3, R15.1_

- [ ] 5. Paper text from arXiv source and PDF
  - Files: `verifier/papertext.py`, `tests/test_verifier_papertext.py`
  - Tests: synthetic `.tex` tarball with `\input` and comments yields the expected text and figure environments; path traversal member refused; synthetic PDF text extracted with captions found
  - _Requirements: R1.1, R1.3_

- [ ] 6. Claim extraction
  - Files: `verifier/extraction.py`, `tests/test_verifier_extraction.py`
  - Tests: valid claims stored with tolerances; malformed responses discarded; non-verbatim value rejected `value_not_in_text`; claims without value become qualitative; reuse by text hash makes zero calls; missing text gives `paper_text_unavailable`; zero claims gives `no_claims_extracted`; the stage context reaches the model unchanged; quota and key refusals give the outcomes in design.md
  - _Requirements: R1.1, R1.2, R1.3, R1.4, R1.5, R1.6, R3.1, R15.2_

- [ ] 7. Locators and reading the produced value
  - Files: `verifier/locators.py`, `tests/test_verifier_locators.py`
  - Tests: labeled and ordinal reads; no number -> `None`; an output with two numbers where only the non-located one equals the claim value yields the located one (Hypothesis)
  - _Requirements: R6.1, R6.2, R6.3_

- [ ] 8. Deterministic mapping
  - Files: `verifier/mapping.py`, `tests/test_verifier_mapping.py`
  - Tests: synthetic notebooks with `savefig("fig3.png")` and `to_latex` map deterministically without a model call; locator kinds chosen as in design.md; unmatched claims left for the fallback
  - _Requirements: R4.1, R4.2_

- [ ] 9. Mapping fallback and unmapped claims
  - Files: `verifier/mapping.py`, `tests/test_verifier_mapping_llm.py`
  - Tests: the model request contains cell sources and no outputs; unknown cell ids discarded; no cell -> unmapped; locator immutable after `mark_locator_read`
  - _Requirements: R4.3, R4.4, R4.5_

- [ ] 10. Critical cells
  - Files: `verifier/critical.py`, `tests/test_verifier_critical.py`
  - Tests: identifiers only, in notebook order; `no_mapped_claims` for no mapping and no claims; second write refused; no serialized record contains any value text (Hypothesis)
  - _Requirements: R5.1, R5.2, R5.3, R5.4, R5.5_

- [ ] 11. Numeric comparison
  - Files: `verifier/compare.py`, `tests/test_verifier_compare.py`
  - Tests (Hypothesis): equal -> replicated; scale invariance; monotonic in the difference; inclusive boundaries; NaN/inf -> not_replicated; diffs and factor recorded
  - _Requirements: R7.1, R7.2, R7.3, R7.4, R7.5, R7.6, R7.7_

- [ ] 12. Verdict precedence and result rows
  - Files: `verifier/precedence.py`, `verifier/results.py`, `tests/test_verifier_precedence.py`, `tests/test_verifier_results.py`
  - Tests (Hypothesis): `decide` total with the stated order; `data_missing` never yields replicated/partial; below level 2 never yields a comparison verdict; budget overrun marks every level-2 claim; level labels and `final_call` per kind
  - _Requirements: R3.2, R3.3, R8.1, R8.2, R8.3, R8.4, R8.5, R8.6, R8.7, R8.8, R11.1, R11.2, R11.5, R11.6, R12.2_

- [ ] 13. Cheat check
  - Files: `verifier/cheat.py`, `tests/test_verifier_cheat.py`
  - Tests (Hypothesis): rejected exactly when an added or changed line holds a claim value (or x100 / /100 for `%`); unchanged lines and manifest version-specifier lines never reject, while other added manifest lines (comments, URLs) are scanned; one finding per hit without the value, written before the status change; no run outcome written
  - _Requirements: R10.1, R10.2, R10.3, R10.4, R10.5, R10.6, R10.7, R10.8, R10.9_

- [ ] 14. Paper figure extraction
  - Files: `verifier/figures.py`, `tests/test_verifier_figures.py`
  - Tests: synthetic arXiv source with a PNG and a PDF figure; synthetic PDF page with a caption rendered and cropped; missing image -> `paper_figure_unavailable`; stored under `figures/<paper_id>/` in a `MemoryBlobStore`; repairer-pool settings (`NECRO_BLOB_STORES=main`) cannot open the `paper_texts` store
  - _Requirements: R18.1, R18.2, R18.3, R18.4_

- [ ] 15. Figure comparison and qualitative claims
  - Files: `verifier/figures.py`, `verifier/qualitative.py`, `tests/test_verifier_qualitative.py`, `tests/test_verifier_figures_compare.py`
  - Tests: figure verdicts with confidence low and `final_call = human`, tier `repair`; missing images and invalid responses -> not_checked without/with a call as stated; quota -> `model_quota`; qualitative label and no call when the cell did not run
  - _Requirements: R3.2, R3.3, R3.4, R9.1, R9.2, R9.3, R9.4, R9.5, R16.3_

- [ ] 16. Stage functions (ATTENDED, data deletion)
  - Files: `verifier/stage.py`, `tests/test_verifier_stage.py`, `tests/test_verifier_cleanup.py`
  - Tests: one `claim_mapping` run extracts, maps and writes critical cells on a first level-2 run and returns reason `critical_cells` or `no_mapped_claims`; `run_verifying` writes one result per claim, is idempotent on resume, returns `details["fix_rejected"]` true exactly when a fix was rejected, sums tokens per model, logs ids only; every model call carries the stage context unchanged; cleanup deletes the five tables' rows (including the extraction record with its rejected claims) and the figures prefix, and a resubmission with the same text hash extracts again
  - _Requirements: R1.7, R5.6, R12.1, R12.3, R12.4, R14.2, R15.1, R15.2, R15.3, R15.4, R16.1, R16.2_

- [ ] 17. Verifier migration (ATTENDED, new migration)
  - Files: `supabase/migrations/20261205010000_verifier_tables.sql`, `tests/test_verifier_migration.py`
  - Tests: `db`-marked - tables and constraints exist; grants exactly as in design.md (service_role, anon, authenticated, necro_repairer denied on claims and claim_results; reporter only claim_results; code-pulse select on critical_cells; no delete grant anywhere); a plain delete on `claim_results` as `necro_verifier` fails; `delete_confidential` refuses a public run, deletes a confidential run's rows and is executable by `necro_verifier` only; locator trigger; unit - file sorts after every existing migration
  - _Requirements: R11.2, R11.3, R13.1, R13.2, R13.3, R13.4, R13.5, R15.3, R15.5, R17.1, R17.2, R17.3, R17.4, R17.5_

- [ ] 18. Postgres verifier store (ATTENDED, data deletion)
  - Files: `verifier/pg_store.py`, `tests/test_verifier_pg_store.py`
  - Tests: `db`-marked parity with `InMemoryVerifierStore` on a fresh migrated database using role `necro_verifier`, including `delete_confidential` through the definer function; a later run's results leave the earlier run's rows unchanged; no `DELETE` statement in the module
  - _Requirements: R2.4, R4.5, R11.4, R12.1, R12.3, R15.3, R15.5_

- [ ] 19. Production adapters
  - Files: `verifier/adapters.py`, `tests/test_verifier_adapters.py`
  - Tests: unit - diff parsing into file kinds and added/changed lines; `FacadeModel` passes `ctx.confidential` and `ctx.job_id` unchanged and maps `QuotaExceeded` and `KeyUnavailable`; `RegistryFindingSink` resolves late and raises when unset; `db`-marked - each Pg adapter on synthetic rows in the other specs' tables, `mark_rejected_target_constant` changes only a `works_in_sandbox` row and sets `reject_reason` to the fixed string, `PgCriticalCellSource` returns identifiers only
  - _Requirements: R4.1, R5.2, R8.7, R10.2, R11.1, R14.1, R15.1, R15.2_

- [ ] 20. Wiring (ATTENDED, wires data deletion)
  - Files: `verifier/wiring.py`, `tests/test_verifier_wiring.py`
  - Tests: with scheduler-events' `Registry`, `wire` registers `verifying`, `claim_mapping` and cleanup participant `verifier` in pool `verifier` and a `CriticalCellSource`; reads no secret; a handler without the verifier DSN fails as infrastructure; `build_deps` without the `paper_texts` store fails; every model call carries `ctx.confidential` unchanged
  - _Requirements: R5.1, R12.1, R15.1, R15.3_

- [ ] 21. CLI and boundary tests
  - Files: `verifier/__main__.py`, `tests/test_verifier_boundaries.py`
  - Tests: CLI with `--fixtures` synthetic JSON writes one JSON result line; no verifier module imports `repair` or `openai`, and only `adapters.py` and `wiring.py` import `model`, `scheduler` or `code_pulse`; no `repair` module imports `verifier`; `verifier_private` is absent from `supabase/config.toml` exposed schemas
  - _Requirements: R14.3, R16.1, R17.5_

- [ ] rf01. review-followup: register and read through scheduler-events' `Registry` API
  - Files: `V/wiring.py`, `V/adapters.py`, `T/test_verifier_wiring.py`, `design.md`
  - Tests: `critical_cells` gets a factory that reads no verifier DSN; the sink comes from `get_finding_sink(role)` per call
  - _Requirements: R5.1, R10.1 (X1, X2)_
