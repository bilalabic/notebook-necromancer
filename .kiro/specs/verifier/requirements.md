# Requirements Document: verifier

## Introduction

The verifier decides, by measurement, whether a run reproduced what the paper claims. It extracts claims from the stored paper text, maps each claim to the notebook cell that produces it, hands the level-2 critical-cell set to code-pulse as cell identifiers only, compares produced numbers with the paper's numbers in code with a relative tolerance, compares figures with a vision model at low confidence, labels qualitative claims as an LLM assessment, and runs the cheat check on every repair. It implements the `verifying` run stage (every terminal stage result reaches it, so verdicts are always written) and the `claim_mapping` job (which first extracts claims when none exist for the paper's text hash, then maps) that scheduler-events schedules for runs with `requested_level` >= 2 after code-pulse has recorded the notebook's cells. It extracts the paper's figure images from the stored arXiv source or PDF. Code lives in `services/worker` (verifier stage; exact package names in `design.md`).

Not covered here: storing the paper text (resolver); executing cells and recording the `cells` table, cell outputs and figure files (code-pulse); `achieved_level` (code-pulse); repair diffs and fix records (repair-loop); the model adapter, key selection and token accounting (repair-loop); the final run outcome, including `unrepairable` after a cheat-check rejection (scheduler-events); how verdicts are shown in reports, PDF and notifications (reports); the panel (web-panel). Out of scope: reading data points from figures, statistical equivalence tests across seeds and claim extraction with two independent models (post-hackathon items in product.md).

Tables owned: `claims` (extracted claims and tolerances), `claim_mappings` (claim -> producing cell and output locator), `critical_cells` (per run, cell identifiers only, or a `no_mapped_claims` reason), `claim_results` (per run, per claim verdicts); `claims` and `claim_results` live in a schema not exposed through the Supabase API. Files: extracted paper figure images in a verifier-only object-storage location. Reads: the stored paper text and `papers` (resolver), `cells` and cell output records (code-pulse), stage outcomes in `run_stages`, fix records and their diffs (repair-loop), `runs` and `run_stages` (scheduler-events). Writes: the fix status `rejected_target_constant` on repair-loop's fix records and findings in the card schema owned by reports. Tests cite these requirements as `Covers verifier R<n>`; a single criterion is cited as `R<n>.<m>`.

## Glossary

- **Claim:** one statement from the paper, stored as `{claim, value, unit, table/figure}` plus a kind: `numeric`, `figure` or `qualitative`.
- **Value text:** the claim's value exactly as printed in the paper (for example `0.830`), kept next to the parsed number.
- **Producing cell:** the notebook cell whose output contains the produced value or figure for a claim.
- **Output locator:** a stored pointer into a producing cell's output (output index plus a position, table coordinate or figure file name) that says which produced value or figure is compared.
- **Critical-cell set:** the producing cells of a run's mapped claims, as cell identifiers only.
- **Verifier role:** the database role the verifier stage connects with.

## Requirements

### R1: Claim extraction from the stored paper text

**User Story:** As a journal editor, I want the paper's claims extracted automatically, so that a run can be compared with what the paper reports.

#### Acceptance Criteria

1. WHEN a `claim_mapping` job or a `verifying` stage starts for a paper whose text (arXiv source or PDF) the resolver has stored and no claims exist for that text's content hash THEN the verifier SHALL send the text to the small model (`OPENAI_MODEL_EXTRACT`) through the model adapter and store each returned claim in `claims` with `claim`, `value`, `value_text`, `unit`, `table_figure`, `kind`, the source location and the text hash.
2. IF a model response does not validate against the claim schema THEN the verifier SHALL discard that response, store no claim from it and record the validation error in the stage log.
3. IF the `value_text` of an extracted numeric claim does not occur verbatim in the stored paper text THEN the verifier SHALL discard that claim and record it as rejected with reason `value_not_in_text`.
4. WHEN claims already exist for a paper text's content hash THEN the verifier SHALL reuse them and make no model call for extraction.
5. IF the paper text is not stored for a paper THEN the verifier SHALL store no claims and record the reason `paper_text_unavailable` on the run's verifying stage record.
6. IF extraction returns no valid claims THEN the verifier SHALL record `no_claims_extracted` for the paper text and write no claim results for it.
7. WHEN a `claim_mapping` job finds no claims for the paper's text hash THEN the verifier SHALL run this extraction before mapping (R4) in the same job.

**Test:** integration - with a faked model adapter and synthetic paper texts, valid claims are stored, malformed and non-verbatim ones are rejected, and a second run with the same text hash makes zero extraction calls; on a paper's first level-2 run, one `claim_mapping` job extracts, maps and writes `critical_cells`.

### R2: Tolerances

**User Story:** As a reviewer, I want each numeric claim to carry a stated tolerance, so that I know what "matched" means for that number.

#### Acceptance Criteria

1. WHEN a numeric claim is stored THEN the verifier SHALL set its relative tolerance to the larger of the configurable default relative tolerance `VERIFIER_DEFAULT_REL_TOL` (default 0.01, proposal) and half a unit of the last printed digit of `value_text` divided by the absolute value.
2. IF a numeric claim's value is 0 THEN the verifier SHALL store an absolute tolerance of half a unit of the last printed digit of `value_text` and no relative tolerance.
3. WHEN a numeric claim is stored THEN the verifier SHALL also store a partial tolerance equal to the relative tolerance multiplied by the partial factor that applies to the claim's kind (R2.5).
4. IF any write tries to change the tolerance of a claim that already has a claim result THEN the verifier SHALL reject the write and leave the stored tolerance unchanged.
5. THE partial factor SHALL be `VERIFIER_PARTIAL_FACTOR` (default 5) unless the verifier configuration sets an override for the claim's kind (`VERIFIER_PARTIAL_FACTOR_NUMERIC`, `VERIFIER_PARTIAL_FACTOR_FIGURE`), in which case the override applies.
6. THE verifier SHALL read the partial factor and the tolerances only from its own configuration and the claim; no repair recipe, fix record or other repair data SHALL change them.

**Test:** property-based (Hypothesis) - for generated value texts the stored tolerance equals the formula, is never below the default, and is immutable once a result exists; unit - a per-kind override replaces the default factor for that kind only, and a synthetic recipe carrying a factor field leaves the factor unchanged.

### R3: Qualitative claims

**User Story:** As a reviewer, I want claims that cannot be reduced to a number marked separately, so that I make the final call on them myself.

#### Acceptance Criteria

1. WHEN extraction returns a claim without a numeric value THEN the verifier SHALL store it with kind `qualitative`.
2. WHEN a qualitative claim is assessed THEN the verifier SHALL store a verdict from the small model through the model adapter with the label "LLM assessment, low confidence" and confidence `low`.
3. THE verifier SHALL store `final_call` as `human` on every qualitative claim result.
4. IF a qualitative claim's producing cell did not run THEN the verifier SHALL store the verdict `not_checked` and make no model call for that claim.

**Test:** unit - with a faked adapter, every qualitative claim result carries the label, confidence `low` and `final_call = human`.

### R4: Claim to producing-cell mapping

**User Story:** As a maintainer, I want each claim tied to the cell that produces it, so that level 2 runs only the cells that matter and comparison reads the right output.

#### Acceptance Criteria

1. WHEN the `claim_mapping` job runs for a run whose notebook cells code-pulse has recorded in its `cells` table and claims exist for the paper (extracted earlier or by R1.7 in the same job) THEN the verifier SHALL store, for each claim, a row in `claim_mappings` with the producing cell identifier, the output locator, the mapping method (`deterministic` or `llm`) and the snapshot identifier.
2. WHEN a cell's source saves or displays a figure or table whose name matches a claim's `table_figure` THEN the verifier SHALL map that claim with method `deterministic` and make no model call for it.
3. WHEN no deterministic match exists THEN the verifier SHALL ask the small model through the model adapter, sending the claim description, its `table_figure` and the cell sources, and SHALL NOT send stored cell outputs.
4. IF no producing cell is found for a claim THEN the verifier SHALL store the mapping as `unmapped`.
5. WHEN a mapping is stored THEN the verifier SHALL NOT change its output locator after any output of that cell has been read for comparison.

**Test:** integration - synthetic notebooks with named figure files map deterministically without model calls; unmapped claims are stored as `unmapped`; the model request contains no cell outputs.

### R5: Critical-cell handover to code-pulse

**User Story:** As a maintainer, I want level 2 to run only the critical cells without exposing any target value, so that blind repair holds.

#### Acceptance Criteria

1. WHEN the `claim_mapping` job scheduled by scheduler-events for a run with `requested_level` 2 or 3 has stored the run's mappings THEN the verifier SHALL write one `critical_cells` record holding the run identifier and the cell identifiers (from `cells`) of the mapped producing cells.
2. THE verifier SHALL write no claim text, value, unit, tolerance or `table_figure` into `critical_cells`.
3. IF no claim of the run's paper is mapped THEN the verifier SHALL write a `critical_cells` record with no cell identifiers and the reason `no_mapped_claims`.
4. IF the critical-cell record for a run is already written THEN the verifier SHALL NOT write a second record for the same run.
5. IF the paper still has no claims after the `claim_mapping` job ran extraction (R1.7) THEN the verifier SHALL write a `critical_cells` record with the reason `no_mapped_claims`.
6. THE `claim_mapping` job SHALL complete without waiting on any other job, so that a single worker can finish it and then the deferred run job.

**Test:** property-based (Hypothesis) - for generated claims and mappings, no serialized `critical_cells` record contains any claim's value text or parsed value; integration - a `claim_mapping` job with no mapped claims, or with no claims after extraction, writes exactly one `no_mapped_claims` record; with one worker, a first level-2 run's `claim_mapping` job and its deferred run job both finish.

### R6: Reading the produced value

**User Story:** As a reviewer, I want the produced number taken from a fixed place in the output, so that the verifier cannot pick whichever number happens to match.

#### Acceptance Criteria

1. WHEN a numeric claim is compared THEN the verifier SHALL read the produced value only at the claim's output locator in the recorded output of its producing cell.
2. IF the output at the locator holds no parseable number THEN the verifier SHALL store the verdict `not_checked` with reason `no_value_at_locator`.
3. THE verifier SHALL NOT select a produced value by its distance to the paper's value.
4. WHEN the verifier parses a number from output text THEN it SHALL accept integers, decimals, thousands separators, scientific notation and a trailing `%` and SHALL return the same number that a formatter of that number printed.

**Test:** property-based (Hypothesis) - format-then-parse round-trips; an output with two numbers where only the non-located one equals the paper value yields `not_replicated`.

### R7: Numeric comparison by measurement

**User Story:** As a journal editor, I want "replicated" to come from a measured comparison, so that the verdict does not depend on a language model.

#### Acceptance Criteria

1. WHEN a numeric claim with a produced value is compared THEN the verifier SHALL compute the verdict in code with exact decimal arithmetic.
2. IF |produced - value| <= relative tolerance x |value| (or <= the absolute tolerance when the value is 0) THEN the verifier SHALL store the verdict `replicated`.
3. IF the difference exceeds the tolerance and is <= the partial tolerance x |value| THEN the verifier SHALL store the verdict `partial`.
4. IF the difference exceeds the partial tolerance, or the produced value is NaN or infinite THEN the verifier SHALL store the verdict `not_replicated`.
5. WHEN a numeric claim result is stored THEN it SHALL record the produced value, the paper value, the tolerance used and the absolute and relative difference.
6. THE verifier SHALL compute numeric verdicts without any model call, and no model response SHALL change a numeric verdict.
7. WHEN a numeric claim result is stored THEN it SHALL record the partial factor used, so that reports show it.

**Test:** property-based (Hypothesis) - produced == value gives `replicated`; every numeric result records the factor that produced its partial band; the verdict is unchanged when produced and value are scaled by the same non-zero factor; verdicts are monotonic in the difference; the boundary is inclusive; a faked adapter returning arbitrary text never changes a numeric verdict.

### R8: Verdicts by achieved level

**User Story:** As a researcher, I want verdicts tied to the level that was actually reached, so that a critical-cell run is not presented as a full replication and a smoke test is never presented as a replication.

#### Acceptance Criteria

1. IF a run's `achieved_level` is below 2 and code-pulse recorded no budget overrun for level 2 THEN the verifier SHALL store `not_checked` with reason `level_below_2` for every claim of the paper.
2. IF a claim is `unmapped` or its producing cell did not run THEN the verifier SHALL store `not_checked`.
3. WHEN a claim result is stored THEN it SHALL record the run's `achieved_level`.
4. WHEN a `replicated` verdict is stored at achieved level 2 THEN the verifier SHALL set its level label to "Replicated on critical cells".
5. WHEN a `replicated` verdict is stored at achieved level 3 THEN the verifier SHALL set its level label to "Fully replicated".
6. THE verifier SHALL compare level-2 claims only against outputs that code-pulse recorded from a full-data execution of the critical cells, and SHALL store no verdict other than `not_checked` for outputs recorded from the level-1 data sample.
7. IF code-pulse recorded that level 2 exceeded its time budget or its download budget THEN level 2 is not achieved and the verifier SHALL store `not_checked` with reason `budget_exceeded` for EVERY claim of that run that level 2 would check, including claims whose producing cell completed before the budget ran out, which reports show as "could not be checked".
8. WHEN a run's `achieved_level` is below 2 THEN the verifier SHALL issue no comparison verdict (`replicated`, `partial`, `not_replicated`) for any claim of that run.

**Test:** unit - synthetic runs at levels 0 to 3 produce the expected verdicts and level labels; level-1 sample outputs never produce `replicated`, `partial` or `not_replicated`; a run with a recorded level-2 budget overrun yields `budget_exceeded` for every level-2 claim, including those whose cells finished; property-based (Hypothesis) - for generated runs with `achieved_level` below 2 and arbitrary recorded outputs, no claim result holds a comparison verdict.

### R9: Figure comparison

**User Story:** As a reviewer, I want produced figures compared with the paper's figures, with the uncertainty stated, so that I can judge them myself.

#### Acceptance Criteria

1. WHEN a figure claim's producing cell has produced the figure file at its output locator THEN the verifier SHALL send the paper's figure image and the produced image to a vision model through the model adapter and store a verdict `replicated`, `partial` or `not_replicated`.
2. WHEN a figure verdict is stored THEN the verifier SHALL set its confidence to `low` and `final_call` to `human`.
3. IF the paper's figure image or the produced figure file is missing THEN the verifier SHALL store `not_checked` and make no model call.
4. IF the vision model's response does not validate against the verdict schema THEN the verifier SHALL store `not_checked` with reason `invalid_model_response`.
5. WHEN the verifier compares a figure THEN it SHALL request the large model (`OPENAI_MODEL_REPAIR`) through the model adapter.

**Test:** integration - with a faked adapter and synthetic images, verdicts carry confidence `low` and every figure call names the `OPENAI_MODEL_REPAIR` model; missing images and malformed responses yield `not_checked`.

### R10: Cheat check

**User Story:** As a journal editor, I want repairs that write the paper's numbers into the code rejected, so that a "replicated" verdict cannot be faked.

#### Acceptance Criteria

1. WHEN a run has one or more fixes with status `works_in_sandbox` THEN the verifier SHALL scan the added and changed lines of their diffs in notebook cells and code files for numeric literals and numbers inside string literals before any comparison.
2. IF a scanned number equals any claim value of the paper after decimal normalization (for example `0.83` and `0.830`) THEN the verifier SHALL set that fix's status to `rejected_target_constant`.
3. WHEN a fix is rejected by the cheat check THEN the verifier SHALL store `not_checked` with reason `rejected_target_constant` for every claim of that run and store no `replicated` or `partial` verdict for the run.
4. WHEN a fix is rejected by the cheat check THEN the verifier SHALL write a finding in the reports card schema stating that the fix was rejected because it introduced a constant equal to a paper value, with the file, line and claim identifier and without the matched value.
5. THE verifier SHALL NOT flag numbers on lines of the author's code that no fix added or changed.
6. IF an added or changed line is a package version specifier in a dependency manifest (`requirements.txt`, `environment.yml`, `pyproject.toml`) THEN the verifier SHALL NOT flag it (a claim value 2.0 does not reject `pandas==2.0`).
7. WHEN a fix is rejected by the cheat check THEN the verifier SHALL write no run outcome; the outcome is decided by scheduler-events.
8. IF a claim's unit is `%` THEN the verifier SHALL also treat a scanned number equal to the claim value divided by 100 or multiplied by 100 as a match.
9. THE cheat check SHALL apply exact matching after decimal normalization with no exemption other than R10.6, including for small integers.

**Test:** property-based (Hypothesis) - for generated diffs, a fix is rejected exactly when an added or changed line in a notebook cell or code file contains a number equal to a claim value (or its x100 / /100 form for `%` claims); unchanged lines and manifest version specifiers never trigger a rejection; a rejection writes one finding and no `runs` outcome.

### R11: Data missing never becomes replicated or partial

**User Story:** As a journal editor, I want lost data reported as lost, so that no claim is shown as replicated when its data never existed in the run.

#### Acceptance Criteria

1. WHEN a run's `run_stages` hold a `data_missing` stage outcome recorded by code-pulse or repair-loop THEN the verifier SHALL store the verdict `data_missing` for every claim of the paper in that run.
2. IF any write tries to store `replicated` or `partial` for a claim result of a run with a `data_missing` stage outcome THEN the verifier SHALL reject the write and record the attempt in the stage log.
3. IF a claim result has the verdict `data_missing` THEN no retry, recipe or manual update SHALL change it.
4. WHEN a later run of the same paper has recovered data THEN the verifier SHALL write new claim results for the new run and leave the earlier run's results unchanged.
5. IF a run has no `data_missing` stage outcome THEN the verifier SHALL store no `data_missing` verdict for it, even when link-pulse recorded a `dead` link for the paper (for example a dead supplementary link on a `working` run).
6. WHEN several conditions apply to one claim THEN the verifier SHALL store exactly one `claim_results` row for it with the verdict and reason of the highest condition in the order `data_missing` > `rejected_target_constant` (R10.3) > `level_below_2` (R8.1) or `budget_exceeded` (R8.7) > per-claim reasons (unmapped, cell did not run, no value at locator, model quota, comparison result).

**Test:** property-based (Hypothesis) - for generated sequences of comparisons, retries and update attempts on runs with a `data_missing` stage outcome, no stored result is ever `replicated` or `partial`; for generated combinations of the conditions in R11.6, each claim has exactly one result row carrying the highest-precedence verdict and reason; unit - a `working` run with a `dead` supplementary link gets no `data_missing` verdict.

### R12: Claim results storage

**User Story:** As a researcher, I want each run's verdicts kept as a separate record, so that history shows how a paper's results changed.

#### Acceptance Criteria

1. WHEN the verifying stage completes THEN the verifier SHALL have stored exactly one claim result per claim of the paper for that run.
2. WHEN a claim result is stored THEN it SHALL hold the run identifier, claim identifier, claim text, `table_figure`, kind, unit, verdict, reason, confidence, level label, `final_call` and comparison details, so that the reporter needs no read of `claims`.
3. IF a claim result for the same run and claim already exists THEN the verifier SHALL NOT insert a second one.
4. IF the verifying stage is re-executed for a run after resume THEN the verifier SHALL produce the same numeric verdicts as the first execution.

**Test:** integration - a run interrupted and resumed in the verifying stage ends with one result per claim and identical numeric verdicts; each result row holds the claim text, `table_figure`, kind and unit.

### R13: Database access to claim mappings and critical cells

**User Story:** As a maintainer, I want blind repair enforced by database permissions, so that a bug in repair code cannot read target numbers.

#### Acceptance Criteria

1. THE migration SHALL grant privileges on `claim_mappings` to the verifier role only; the grants on `claims` and `claim_results` are defined in R17.
2. THE migration SHALL place `claim_mappings` in the same unexposed schema as `claims` (R17.1).
3. IF the repairer's role queries `claims`, `claim_mappings` or `claim_results` THEN the database SHALL return a permission error.
4. IF the `anon` or `authenticated` role queries `claim_mappings` THEN the database SHALL return a permission error.
5. THE migration SHALL grant SELECT on `critical_cells` to code-pulse's role.

**Test:** migration/RLS test - against a local Supabase, each role's SELECT on `claim_mappings` and `critical_cells` succeeds or fails exactly as listed, and the repairer's role is denied on all three claim tables.

### R14: Target values never reach the repairer

**User Story:** As a journal editor, I want no path from the paper's numbers to the repair agent, so that repairs stay blind.

#### Acceptance Criteria

1. THE verifier SHALL write no claim value or value text into any table or object-storage location readable by the repairer's role; its model calls (claim extraction, mapping, figure, qualitative) store metadata and token counts only in `model_calls`, never prompt or response text (D33, repair-loop owns `model_calls`).
2. WHEN the verifier writes a stage log THEN the log SHALL reference claims by identifier and SHALL contain no claim value or value text.
3. THE verifier code SHALL expose no function that repair-loop code imports.

**Test:** property-based (Hypothesis) - for generated claims, the verifier's stage logs, findings and `critical_cells` rows contain no value text; with a faked adapter, every `model_calls` row of a verifier call has empty prompt and response text; an import-graph test shows no repair-loop module imports verifier modules.

### R15: Confidential jobs

**User Story:** As a journal editor, I want confidential submissions processed only through the private model project and not kept longer than the report, so that unpublished work stays private.

#### Acceptance Criteria

1. WHEN the verifier makes a model call for a job with `confidential` = true THEN it SHALL pass the job's `confidential` flag to the model adapter, which selects `OPENAI_API_KEY_PRIVATE` (key selection owned by repair-loop).
2. THE verifier SHALL make no model call without passing the job's `confidential` flag.
3. WHEN the `confidential_cleanup` job runs for a confidential run (enqueued by scheduler-events once the report JSON is stored, PDF rendering is terminal and `recipe_learning` is terminal) THEN the verifier SHALL delete the paper's rows in `claims` and in the extraction record (including the rejected claims' text), and that run's rows in `claim_results`, `claim_mappings` and `critical_cells`.
4. WHEN the `confidential_cleanup` job runs for a confidential run THEN the verifier SHALL delete the paper figure images it extracted for that run.
5. IF any role tries to delete a claim result, claim, extraction record, claim mapping or critical-cell record other than through the confidential cleanup of a run whose `runs.confidential` is true THEN the database SHALL refuse the deletion.

**Test:** integration - a faked adapter records the flag on every call; before `confidential_cleanup` runs the rows remain; after it runs, the five tables hold no rows for that run or its paper and its extracted figure images are gone; migration/grants test - a plain `delete` on `claim_results` as the verifier's role fails, and the cleanup function refuses a run that is not confidential.

### R16: Verifying stage record and cost

**User Story:** As an operator, I want the verifying stage to record its timing and cost, so that run timelines and cost totals are complete.

#### Acceptance Criteria

1. WHEN the verifying stage starts and ends THEN the verifier SHALL write its stage record with start, end, duration, outcome, log location and cost.
2. WHEN the verifier makes a model call THEN it SHALL add the call's token count, as reported by the model adapter, to the verifying stage's cost.
3. IF the model adapter defers or refuses a call because of the daily quota THEN the verifier SHALL store `not_checked` with reason `model_quota` for the affected figure and qualitative claims and still complete numeric comparisons.

**Test:** integration - with a faked adapter, the stage record holds the summed tokens; a quota refusal leaves numeric verdicts intact and marks figure and qualitative claims `not_checked`.

### R17: Unexposed schema and role privileges for claim data

**User Story:** As a maintainer, I want the claim tables outside the Supabase API and reachable only by the verifier and the reporter, so that no API key or default role can read target numbers.

#### Acceptance Criteria

1. THE migration SHALL create `claims` and `claim_results` in a schema that is not listed in the Supabase API's exposed schemas.
2. THE migration SHALL grant privileges on `claims` to the verifier's role only.
3. THE migration SHALL grant privileges on `claim_results` to the verifier's role and the reporter's role only.
4. IF the `service_role`, `anon` or `authenticated` role queries `claims` or `claim_results` THEN the database SHALL return a permission error.
5. IF a request to the Supabase REST API names `claims` or `claim_results` THEN the API SHALL return an error and no rows.

**Test:** migration/grants test - against a local Supabase, `service_role`, `anon`, `authenticated` and the repairer's role are denied on both tables, the verifier's role and (for `claim_results`) the reporter's role succeed, and a REST request for either table returns no rows.

### R18: Paper figure extraction

**User Story:** As a reviewer, I want the paper's own figures taken from the paper file, so that figure comparison has a reference image.

#### Acceptance Criteria

1. WHEN a figure claim exists and the stored paper text is an arXiv source THEN the verifier SHALL extract the image file that the claim's figure environment includes and store it in the verifier-only object-storage location with the claim identifier.
2. WHEN a figure claim exists and the stored paper text is a PDF THEN the verifier SHALL extract the image embedded on the page of the figure's caption and store it in the verifier-only object-storage location with the claim identifier.
3. IF no image can be extracted for a figure claim THEN the verifier SHALL record the reason `paper_figure_unavailable` and the figure claim SHALL get `not_checked` (R9.3).
4. THE verifier-only object-storage location SHALL deny reads with the repairer's credentials.

**Test:** integration - synthetic arXiv sources and PDFs yield one stored image per figure claim; a paper without the image records `paper_figure_unavailable`; the repairer's credentials are denied on the location.

## Open questions

1. The owner wrote that the `partial` factor is overridable "per recipe"; this spec reads it as per claim kind in verifier configuration (R2.5, R2.6), because repair data must not influence verdicts. Default applied: per claim kind, never per recipe. - Recommendation: confirm the per-claim-kind reading.
2. The cheat check scans only the lines a repair added or changed (R10.1, R10.5), not the author's original code. necro-rules rule 2 says the verifier "scans repaired code for constants"; this narrows it to the repair's own changes. Default applied: diff-only. - Recommendation: confirm; scanning the author's code would reject papers whose own code prints or hardcodes a reported value, which the repair did not introduce.
3. Whether a human confirms figure and qualitative verdicts in a panel screen. product.md says a human makes the final call but names no screen. Default applied: the verifier stores `final_call = human` (R3.3, R9.2) and the report shows it; no confirmation screen. - Recommendation: keep the default for the hackathon; add a confirmation screen only by product decision.
