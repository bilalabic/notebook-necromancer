# Implementation Plan: scheduler-events

Runs in the first wave of the next night (W5), on top of worker-foundation, resolver and code-pulse. No step adds a dependency (everything used is pinned by worker-foundation). Migration steps (9-11), the step that adds deletion code (22) and the compose edit (37) carry `force_approval: true`; no step needs a shell, and no step writes a migration other than steps 9-11. Code lives in `services/worker/src/necromancer_worker/scheduler/` (S), tests in `services/worker/tests/` (T). Every test docstring cites `Covers scheduler-events R<n>.` All test data is synthetic.

- [ ] 1. Types and constants
  - Files: `S/__init__.py`, `S/types.py`, `T/test_scheduler_types.py`
  - Tests: enum values (fourteen job kinds); `REASON_CODES` matches R7.9 in order; priority ranks match R2.1; `RUN_DERIVED` and `CLIENT_KINDS` membership
  - _Requirements: R2.1, R7.9, R23.1_

- [ ] 2. Settings and config row
  - Files: `S/config.py`, `T/test_scheduler_config.py`
  - Tests: defaults (intake bind `0.0.0.0:8085`, re-sweep wait, digest window), overrides, `all` pool refused in production, secrets masked, private-key flag only in verifier and repairer pools, frequency text mapping
  - _Requirements: R8.1, R9.1, R14.3, R16.10, R17.2, R20.8, R23.3_

- [ ] 3. Retry budget and backoff
  - Files: `S/retry.py`, `T/test_scheduler_retry.py`
  - Tests: Hypothesis - mixed failure sequences never exceed `check_retry_limit` retries in total; backoff doubles
  - _Requirements: R8.1, R8.7, R12.1, R12.4, R20.5_

- [ ] 4. State machine
  - Files: `S/statemachine.py`, `T/test_scheduler_statemachine.py`
  - Tests: Hypothesis - accepted histories follow the stage order; environment/code errors go to `repairing`; terminal results and the repair outcomes `repaired`, `unrepairable`, `data_missing` go to `verifying` then `reported`; repair `network_external` retries `repairing`; the only other close is `check_failed`; invalid transitions rejected
  - _Requirements: R4.1, R4.2, R4.4, R4.5, R4.7, R4.8, R4.9, R4.10, R12.2, R12.3, R12.5_

- [ ] 5. Outcome rule
  - Files: `S/outcome.py`, `T/test_scheduler_outcome.py`
  - Tests: Hypothesis - precedence, `data_missing` from lost data, repair-loop `data_missing` or missing code, `fix_rejected`, one reason code per outcome, unknown codes rejected
  - _Requirements: R7.1, R7.2, R7.5, R7.6, R7.7, R7.8, R7.9, R7.10, R7.11_

- [ ] 6. Claimability rules
  - Files: `S/claimability.py`, `T/test_scheduler_claimability.py`
  - Tests: Hypothesis with `FakeClock` - priority, night window, one open run per paper, daily limit on first claim only, exempt accounts, `earliest_run_at`; report kinds only in the verifier pool
  - _Requirements: R2.1, R2.2, R2.3, R2.4, R6.2, R13.2, R13.5, R17.1, R17.2, R17.3, R17.4, R17.5, R23.1_

- [ ] 7. Level, caller and confidential rules
  - Files: `S/levels.py`, `T/test_scheduler_levels.py`
  - Tests: levels per source; signed-in caller limits; Hypothesis - `derive_confidential` is the OR of its inputs; `dedupe_key` never merges two runs of a paper or a target's link and code checks
  - _Requirements: R2.5, R3.3, R3.5, R3.9, R18.1, R18.2, R18.3, R18.4, R18.5, R22.1_

- [ ] 8. Store Protocol and in-memory store
  - Files: `S/store.py`, `T/test_scheduler_store.py`
  - Tests: enqueue dedupe, follow-up jobs copy the run's flag, private-key readiness, claim with leases, renew, expiry, release, defer, complete phase, runs without a paper, `set_run_paper`, one open run per paper, outcome once, flag never changed
  - _Requirements: R1.1, R1.2, R1.4, R1.5, R3.3, R3.4, R5.5, R6.1, R6.3, R6.5, R13.1, R13.4, R22.2, R22.3, R22.5, R23.5_

- [ ] 9. Migration: queue tables (approval)
  - Files: `supabase/migrations/20261204100000_scheduler-events_queue.sql`, `T/test_scheduler_migration_queue.py`
  - Tests: db - tables, dedupe indexes, outcome and confidential triggers, open-run index, seeded config row, grants (X10), `anon` has nothing, `authenticated` select only, `worker_status` is `security_invoker`
  - _Requirements: R1.1, R3.3, R4.6, R6.1, R7.3, R9.1, R19.5, R22.5, R24.1, R24.2_

- [ ] 10. Migration: queue functions (approval)
  - Files: `supabase/migrations/20261204100100_scheduler-events_queue_functions.sql`, `T/test_scheduler_migration_functions.py`
  - Tests: db - each pool role claims only its kinds and phases; heartbeat pool from role and only the three pool roles may call it; `private_key_ready` freshness; `enqueue_follow_up` copies the flag and keeps one queued `notify`
  - _Requirements: R1.2, R1.3, R1.4, R14.2, R16.9, R19.5, R22.2, R23.1, R23.5, R24.3_

- [ ] 11. Migration: enqueue function (approval)
  - Files: `supabase/migrations/20261204100200_scheduler-events_enqueue.sql`, `T/test_scheduler_migration_enqueue.py`
  - Tests: db - `plpgsql` body, validation, signed-in caller limits, ownership, levels, dedupe, daily limit, derived confidential flag, `private_key_missing`
  - _Requirements: R3.1, R3.2, R3.3, R3.5, R3.9, R16.9, R17.4, R18.1-R18.5, R22.1_

- [ ] 12. Queue client and Postgres store
  - Files: `S/queue.py`, `S/pg_store.py`, `T/test_scheduler_pg_store.py`
  - Tests: db - store round trips; parity with the in-memory store on scripted scenarios
  - _Requirements: R1.2, R1.3, R5.1, R6.3, R6.5, R13.1, R23.5_

- [ ] 13. Claim parity and concurrency
  - Files: `T/test_scheduler_pg_claim.py` (test only; a failing parity case is marked xfail and reported, no SQL change)
  - Tests: db + Hypothesis - `engine.claim_job` picks what `claimability.pick` picks; concurrent connections never share a job and lose none; daily limit counts first claims only
  - _Requirements: R1.5, R2.1, R2.2, R2.3, R6.2, R17.1_

- [ ] 14. Enqueue API
  - Files: `S/enqueue.py`, `T/test_scheduler_enqueue.py`, `T/test_scheduler_pg_enqueue.py`
  - Tests: in-memory and db parity; enqueue with no worker stays `queued`; refused confidential jobs create nothing; caller limits; derived flag
  - _Requirements: R3.1, R3.4, R3.7, R3.9, R16.9, R17.4, R22.1_

- [ ] 15. Stage result interpretation
  - Files: `S/interpret.py`, `T/test_scheduler_interpret.py`
  - Tests: every row of the design table, including repair `data_missing` and mismatched reason codes failing closed
  - _Requirements: R4.4, R4.7, R4.9, R4.10, R7.1, R7.10_

- [ ] 16. Registry and wiring discovery
  - Files: `S/registry.py`, `S/wiring/__init__.py`, `T/test_scheduler_registry.py`
  - Tests: phases per pool; readiness needs every stage and a finding sink; lazy factories only in their pool; discovery; `code_pulse` names only under `TYPE_CHECKING`
  - _Requirements: R14.1, R23.1_

- [ ] 17. Stage logs and cost
  - Files: `S/logs.py`, `S/costs.py`, `T/test_scheduler_logs.py`, `T/test_scheduler_costs.py`
  - Tests: keys under `logs/<run_id>/`; verifier pool writes to `reports`, others to `main`; append on repeat; masking; cost totals
  - _Requirements: R4.3, R15.1, R15.2, R15.3, R21.5_

- [ ] 18. Executor
  - Files: `S/executor.py`, `T/test_scheduler_executor.py`
  - Tests: context built from the job; `recipe_learning` sees stage `reported`; exception becomes infrastructure; stage row with log store and key; follow-up enqueuer only in the verifier pool
  - _Requirements: R4.3, R5.2, R15.3, R20.2, R21.5_

- [ ] 19. Router: transitions, resume, deferral
  - Files: `S/router.py`, `T/test_scheduler_router.py`, `T/test_scheduler_resume.py`, `T/test_scheduler_defer.py`
  - Tests: full runs with fake handlers; submission run gets its paper after `resolving`; held paper re-queues; resume; interrupted rows; deferral
  - _Requirements: R4.1, R4.2, R4.3, R4.4, R4.8, R5.1, R5.2, R5.3, R5.5, R5.6, R6.5, R13.3, R13.4, R13.5_

- [ ] 20. Router: outcome, retries and check_failed
  - Files: `S/router.py`, `T/test_scheduler_check_failed.py`
  - Tests: outcome stored once; shared retry budget; interrupt limit ends `check_failed`; a `check_failed` run does not block the paper; previous state kept
  - _Requirements: R5.4, R6.4, R7.1, R7.3, R7.4, R7.5, R8.1-R8.5, R8.7, R12.1, R12.4_

- [ ] 21. Router: run-derived jobs
  - Files: `S/router.py`, `T/test_scheduler_follow_up.py`
  - Tests: `recipe_learning` with its five payload fields on every close; `render_pdf` while the PDF is not terminal; `check_failed_notice` on `check_failed`; `claim_mapping` once at level >= 2; every run-derived job carries the run's flag; schedule updated
  - _Requirements: R8.6, R9.6, R19.1, R19.2, R19.3, R19.4, R19.5, R20.1, R20.2, R20.3, R20.5, R22.2, R23.2, R23.4_

- [ ] 22. Confidential cleanup (approval: deletes data)
  - Files: `S/cleanup.py`, `T/test_scheduler_cleanup.py`
  - Tests: eligibility; three phases call each pool's participants with the named run; payload and logs deleted from both stores; timings kept; public runs get no job; failing participant gives an operator alert and a later re-sweep
  - _Requirements: R16.8, R20.4, R20.6, R20.7, R20.8, R20.9, R21.1, R21.2, R21.3, R21.4_

- [ ] 23. Schedules, first due times and digest tick
  - Files: `S/schedules.py`, `T/test_scheduler_schedules.py`
  - Tests: due rows; inactive, awaiting-approval and submission targets skipped; frequency text mapping; first due times; advisory lock; one `notify_digest` per eligible target per window
  - _Requirements: R3.8, R9.1, R9.2, R9.3, R9.4, R9.5, R22.4, R23.3_

- [ ] 24. Missed-job catch-up
  - Files: `S/schedules.py`, `T/test_scheduler_catch_up.py`
  - Tests: three missed intervals give one job; a second tick none; inactive and submission targets none
  - _Requirements: R10.1, R10.2, R10.3, R10.4, R22.4_

- [ ] 25. Target check handler
  - Files: `S/target_check.py`, `T/test_scheduler_target_check.py`
  - Tests: refresh called; one run job per public paper with `parent_job_id`; none for a confidential paper
  - _Requirements: R3.6, R22.4_

- [ ] 26. PyPI and end-of-life clients
  - Files: `S/clients/__init__.py`, `S/clients/pypi.py`, `S/clients/eol.py`, `T/test_scheduler_clients.py`
  - Tests: MockTransport - yanked flag, upload time, EOL cycles; outage is `Unavailable`; cache hit
  - _Requirements: R11.1, R11.6_

- [ ] 27. Ecosystem scan
  - Files: `S/ecosystem.py`, `T/test_scheduler_ecosystem.py`
  - Tests: exactly affected public papers get one job; confidential papers none; rerun none; outage records `source_unavailable`
  - _Requirements: R11.1, R11.2, R11.3, R11.4, R11.5, R11.6, R22.4_

- [ ] 28. Intake signature and payload
  - Files: `S/intake/__init__.py`, `S/intake/signature.py`, `S/intake/payload.py`, `T/test_scheduler_intake_signature.py`
  - Tests: Hypothesis - only correct signatures within the skew pass; payload validation names the missing field; size limit
  - _Requirements: R16.2, R16.3, R16.6, R16.10_

- [ ] 29. Intake service
  - Files: `S/intake/service.py`, `T/test_scheduler_intake.py`
  - Tests: valid submission stores metadata and references only; editor outside the space gets 422; stale heartbeat gives 503 with nothing stored; job and run carry the journal space; no `OPENAI_*` read
  - _Requirements: R16.4, R16.5, R16.6, R16.7, R16.9, R18.4, R22.1_

- [ ] 30. Intake HTTP app
  - Files: `S/intake/http.py`, `T/test_scheduler_intake_http.py`
  - Tests: WSGI calls return 202, 200, 401, 413, 422, 503; secret never logged; default bind `0.0.0.0:8085`
  - _Requirements: R16.1, R16.2, R16.3, R16.6_

- [ ] 31. Postgres target reader
  - Files: `S/adapters/__init__.py`, `S/adapters/target_reader.py`, `T/test_scheduler_target_reader.py`
  - Tests: db with web-panel stand-in tables (web-panel's column names) - target and approval mapped to resolver's types; missing target
  - _Requirements: R9.3 (W2)_

- [ ] 32. Code-pulse ports: run level writer, paper store, critical cells
  - Files: `S/adapters/run_level_writer.py`, `S/adapters/paper_store.py`, `S/adapters/critical_cells.py`, `T/test_scheduler_adapters.py`
  - Tests: db - `PgRunLevelWriter` updates only `achieved_level`; `PgPaperStore` reads and adds idempotently; `NoCriticalCells` returns None
  - _Requirements: R4.6, R19.4 (W2)_

- [ ] 33. Code-pulse port: code source
  - Files: `S/adapters/code_source.py`, `T/test_scheduler_code_source.py`
  - Tests: local git repository; Software Heritage, Kaggle and Colab dispatch; intake code files copied from `main`; `../` names refused
  - _Requirements: R4.2, R16.3 (W2)_

- [ ] 34. Resolver wiring
  - Files: `S/wiring/resolver.py`, `T/test_scheduler_wiring_resolver.py`
  - Tests: registrations in `general`; lazy factories; mcp sources through `client_from_env`, `NotConfigured` otherwise
  - _Requirements: R3.7, R3.8 (W2)_

- [ ] 35. Code-pulse wiring
  - Files: `S/wiring/code_pulse.py`, `T/test_scheduler_wiring_code_pulse.py`
  - Tests: registrations; link checker, critical cells and finding sink taken from the registry
  - _Requirements: R19.4 (W2)_

- [ ] 36. Worker loop and heartbeats
  - Files: `S/worker.py`, `T/test_scheduler_worker.py`
  - Tests: two workers drain a shared queue; stop signal; stale worker; general heartbeat never reports the key
  - _Requirements: R1.3, R14.1, R14.2, R14.3, R14.4_

- [ ] 37. CLI and compose services per pool (approval: compose edit)
  - Files: `S/__main__.py`, `docker-compose.yml`, `T/test_scheduler_cli.py`, `T/test_scheduler_compose.py`
  - Tests: subcommands dispatch; `worker`, `worker-verifier`, `worker-repairer`, `intake` with environment allow-lists; model keys only in verifier and repairer; intake on 127.0.0.1 outside and 0.0.0.0 inside, no socket
  - _Requirements: R3.1, R16.1, R16.9, R21.5 (DC8)_

- [ ] 38. End-to-end with fakes
  - Files: `T/test_scheduler_end_to_end.py`
  - Tests: level-2 run with `claim_mapping` on one worker; link pulse run; `check_failed` with notice; confidential submission run through cleanup with every run-derived job confidential
  - _Requirements: R4.2, R8.2, R19.6, R20.6, R22.2, R23.4_

- [ ] 39. Boundary tests
  - Files: `T/test_scheduler_boundaries.py`
  - Tests: no `openai`/`model` import; only `adapters/run_level_writer.py` writes `achieved_level`; only `cleanup.py` deletes `logs/` keys; only adapters and wiring import `resolver` and `code_pulse` at runtime; no `necromancer_mcp` import; no OpenAI key value read
  - _Requirements: R4.6, R16.9, R21.4_

- [ ] rf01. review-followup: store submission targets the way web-panel's `targets` table requires
  - Files: the intake module, its tests, `design.md` "Journal submission intake"
  - Tests: the row satisfies `(submission_id is null) = (journal_space_id is null)`; identifier = `submission_id`; owner = `journal_spaces.intake_owner_id`; a replay reuses the row
  - _Requirements: R16.7 (X9)_

- [ ] rf02. review-followup: align `CardSink` and the critical-cell source with the other specs
  - Files: `S/registry.py`, its callers, remove `S/adapters/critical_cells.py`, `T/test_scheduler_registry.py`, `design.md`
  - Tests: the sink factory gets the caller's role and `add_finding(run_id, card)` is called; no scheduler module implements `CriticalCellSource`
  - _Requirements: R14.1, R23.1 (X1, X2)_
