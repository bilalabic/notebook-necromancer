# Implementation Plan: link-pulse

Runs in the second wave (W5), after necromancer-mcp, code-pulse and scheduler-events are merged. No step adds a dependency. The migration step and the two steps that add deletion code carry `force_approval: true`. Code lives in `services/worker/src/necromancer_worker/link_pulse/` (L), tests in `services/worker/tests/` (T). Every test docstring cites `Covers link-pulse R<n>.` All test data is synthetic. The Crew Task Runner plan with the same steps in the same order is `tasks.yaml`.

- [ ] 1. Types
  - Files: `L/__init__.py`, `L/types.py`, `T/test_link_pulse_types.py`
  - Tests: enum values match the requirements; `CheckResult` is frozen
  - _Requirements: R2, R6.5, R8_

- [ ] 2. Settings
  - Files: `L/config.py`, `T/test_link_pulse_config.py`
  - Tests: defaults and overrides; `GITHUB_TOKEN` masked
  - _Requirements: R2.1, R3.1, R3.2, R12.1, R12.2, R12.4, R12.5_

- [ ] 3. Classification
  - Files: `L/classify.py`, `T/test_link_pulse_classify.py`
  - Tests: Hypothesis - `dead` only for GET 404, 410 and NXDOMAIN; every transient failure, `blocked_address` and 401/403 is `could_not_check`; redirect limit
  - _Requirements: R2.1, R2.2, R2.3, R2.4, R2.8_

- [ ] 4. Address guard
  - Files: `L/addresses.py`, `T/test_link_pulse_addresses.py`
  - Tests: Hypothesis - only global IPv4/IPv6 addresses pass (IPv4-mapped unwrapped); loopback, private, link-local incl. the metadata address, multicast, reserved, unspecified and shared addresses are refused
  - _Requirements: R12.7_

- [ ] 5. HTTP probe
  - Files: `L/probe.py`, `T/test_link_pulse_probe.py`, `T/test_link_pulse_probe_retry.py`
  - Tests: HEAD then GET on 405/501 and as confirmation on 404/410; redirects with the address check on every hop; requests pinned to the checked IP with the original `Host` and TLS name; body cap; NXDOMAIN only for `EAI_NONAME`; retries 503, 503, 200; 404 sends one HEAD and one GET and no retry; `Retry-After`; per-host spacing; headers without cookies or credentials
  - _Requirements: R2.2, R2.5, R2.8, R3.1, R3.2, R3.3, R3.4, R12.1, R12.2, R12.3, R12.4, R12.6, R12.7_

- [ ] 6. GitHub and DOI rules
  - Files: `L/special.py`, `T/test_link_pulse_special.py`
  - Tests: GitHub API 200 (also archived) alive, 404 dead, outage could_not_check; DOI 404 dead
  - _Requirements: R2.6, R2.7_

- [ ] 7. Archive Protocols and fakes
  - Files: `L/sources.py`, `L/fakes.py`, `T/test_link_pulse_sources.py`
  - Tests: fakes return found, missing and unavailable and record calls and the `fresh` flag
  - _Requirements: R4, R5_

- [ ] 8. Applicable sources, overall status, lost
  - Files: `L/applicability.py`, `T/test_link_pulse_applicability.py`
  - Tests: Hypothesis - applicable set per kind; overall status rules; `lost` never true with an unavailable or unsearched source; empty set gives `no_archive_source`
  - _Requirements: R5.5, R6.5, R6.6, R6.7_

- [ ] 9. Record matching
  - Files: `L/matching.py`, `T/test_link_pulse_matching.py`
  - Tests: URL match; checksum match; name-only match only without a known checksum and with a version dated on or before publication, evidence `match: name_only`; later-dated, undated or differing-checksum records rejected with evidence; checksum beats name-only; title similarity never a candidate; Hypothesis - the choice does not depend on record order
  - _Requirements: R4.3, R4.4, R4.7, R9.1_

- [ ] 10. figshare client
  - Files: `L/figshare.py`, `T/test_link_pulse_figshare.py`
  - Tests: MockTransport - search and record files with checksums and version dates; timeout, rate limit, backoff, cache hit, cache bypass with `fresh`
  - _Requirements: R4.3, R10.5, R12.5_

- [ ] 11. Recovery search for data links
  - Files: `L/recovery.py`, `T/test_link_pulse_recovery.py`
  - Tests: order and stop at first match; Wayback closest 2xx to the publication date with the raw snapshot URL; Zenodo/figshare matches with the file download URL and record ID; Software Heritage raw-content URL with the content SWHID as reference; per-source statuses; Wayback outage with no match gives overall `could_not_check`
  - _Requirements: R4.1, R4.2, R4.5, R4.6, R4.8, R6.1, R6.2_

- [ ] 12. Recovery for code and notebooks
  - Files: `L/recovery.py`, `T/test_link_pulse_recovery_code.py`
  - Tests: code origin found and not found; GitHub notebook path found (raw-content URL, content SWHID) and absent; Kaggle notebook `no_archive_source` with no request; non-code-host code via Wayback
  - _Requirements: R5.1, R5.2, R5.3, R5.4, R5.5, R5.6_

- [ ] 13. History and transitions
  - Files: `L/history.py`, `T/test_link_pulse_history.py`
  - Tests: Hypothesis against a reference function that skips `could_not_check` (alive, could_not_check, dead gives died)
  - _Requirements: R8.2, R8.3, R8.4, R8.5, R8.6_

- [ ] 14. Store Protocol and in-memory store
  - Files: `L/store.py`, `T/test_link_pulse_store.py`
  - Tests: one row per artifact and run; replace only when asked; a lost row cannot be replaced; earlier runs untouched; previous states newest first; counts; delete by run
  - _Requirements: R1.2, R8.1, R9.2, R10.5, R10.6, R13.1_

- [ ] 15. Migration: link_checks (approval)
  - Files: `supabase/migrations/20261204200000_link-pulse_link_checks.sql`, `T/test_link_pulse_migration.py`
  - Tests: db - table, unique key, `lost` check, lost-row trigger rejects updates, function execute revoked; grants (code-pulse, scheduler, reporter, repairer select only); `necro_link_pulse` has no privilege on `engine.paper_texts` and no USAGE on `verifier_private`
  - _Requirements: R1.2, R6.4, R9.2, R10.6_

- [ ] 16. Artifact reader Protocol
  - Files: `L/artifacts.py`, `T/test_link_pulse_artifacts.py`
  - Tests: fake returns the four kinds with the paper's DOI, arXiv ID and publication date; file name from the URL's last segment; known checksum only when all downloads agree
  - _Requirements: R1.1, R4.3_

- [ ] 17. Finding cards
  - Files: `L/findings.py`, `T/test_link_pulse_findings.py`
  - Tests: card per state and recovery status with exactly the `CARD_SCHEMA` keys; `could_not_check` never says dead; unavailable archives named; reports' `validate_card` passes when importable
  - _Requirements: R7.1, R7.2, R7.3_

- [ ] 18. check_and_recover
  - Files: `L/checker.py`, `T/test_link_pulse_checker.py`
  - Tests: same-run result returned without requests; same normalized URL shared; alive and could_not_check links never searched; `force_fresh` re-checks with `fresh` and replaces the row; a lost row is returned unchanged; Hypothesis - a lost row never changes; card handed to the sink; missing sink raises
  - _Requirements: R1.3, R6.3, R10.1, R10.3, R10.5, R10.6_

- [ ] 19. Idempotency property
  - Files: `T/test_link_pulse_idempotency.py`
  - Tests: Hypothesis - two independent checks on the same recorded responses give equal results; repeated calls keep one row
  - _Requirements: R9.1, R9.2, R9.3_

- [ ] 20. Stage function
  - Files: `L/stage.py`, `T/test_link_pulse_stage.py`
  - Tests: five artifacts give five rows and stage counts; resume writes only missing rows; no outcome set; store failure and missing sink are infrastructure
  - _Requirements: R1.1, R1.4, R1.5, R1.6, R6.4, R10.4_

- [ ] 21. Code-pulse adapter
  - Files: `L/code_pulse_port.py`, `T/test_link_pulse_code_pulse_port.py`
  - Tests: satisfies `code_pulse.ports.LinkChecker`; a `code` artifact writes the same row and result the stage writes; `force_fresh` and `recovery_ref` passed through; `latest`
  - _Requirements: R10.1, R10.2, R10.5_

- [ ] 22. necromancer-mcp archive adapter
  - Files: `L/mcp_adapter.py`, `T/test_link_pulse_mcp_adapter.py`
  - Tests: library on a MockTransport maps ok, not found and unavailable to found, missing and unavailable for Wayback, Zenodo and Software Heritage; `fresh` bypasses the cache
  - _Requirements: R4.2, R4.3, R4.8, R5.1, R5.4, R6.2, R10.5_

- [ ] 23. Postgres adapters (approval: deletion SQL)
  - Files: `L/adapters.py`, `T/test_link_pulse_adapters.py`
  - Tests: db - `PgLinkCheckStore` parity with the in-memory store; `PgArtifactReader` reads papers, artifacts and download checksums as `necro_link_pulse`; `RegistryFindingSink` resolves the sink at call time
  - _Requirements: R1.1, R1.2, R4.3, R7.1, R8.1, R9.2, R10.5, R10.6_

- [ ] 24. Confidential cleanup participant (approval: deletes data)
  - Files: `L/cleanup.py`, `T/test_link_pulse_cleanup.py`
  - Tests: a confidential cleanup target deletes every row of its run, whatever the rows say; a non-confidential target deletes nothing; other runs untouched
  - _Requirements: R13.1, R13.2, R13.3_

- [ ] 25. Wiring and CLI
  - Files: `L/wiring.py`, `L/__main__.py`, `T/test_link_pulse_wiring.py`
  - Tests: `wire` registers the `link_check` stage, the link checker factory and the cleanup participant, all in pool `general`; the CLI hands `make_run_link_check(deps)` to `core.stage.run_cli`
  - _Requirements: R10.4, R13.1 (X1, DC8)_

- [ ] 26. Boundary tests
  - Files: `T/test_link_pulse_boundaries.py`
  - Tests: no `openai`/`model` import; only `mcp_adapter.py` imports `necromancer_mcp`; only `code_pulse_port.py` imports `code_pulse`; only `wiring.py` imports `scheduler` or `mcp_sources`; no module reads response bodies for decisions outside `probe.py` and `figshare.py`
  - _Requirements: R11.1, R11.2_

- [ ] rf01. review-followup: skip uploaded submission code in link checks
  - Files: the artifact-selection and `check_and_recover` modules, their existing tests
  - Tests: a `necro-intake://` code artifact gets no HTTP call, no `link_checks` row and no finding; `check_and_recover` returns `alive` with the URL as address
  - _Requirements: R1, R10.1 (resolver R11.3 intake artifacts)_

- [ ] rf02. review-followup: get the finding sink through `registry.get_finding_sink(role)`
  - Files: `L/wiring.py` or the module holding `RegistryFindingSink`, its test, `design.md`
  - Tests: the sink is looked up per call with the link-pulse role; `RegistryError` takes the no-sink path
  - _Requirements: R7.1 (X2)_
