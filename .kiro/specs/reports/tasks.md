# Implementation Plan: reports

Read `requirements.md` and `design.md` in this folder first. Every step edits files only, ships its own tests (docstring `Covers reports R<n>.`), writes code formatted for ruff (line length 100) and mypy strict, uses synthetic data only and leaves `python scripts/verify.py` green. Code lives in `services/worker/src/necromancer_worker/reports/`, tests in `services/worker/tests/test_reports_<module>.py`. Allowed imports: `core`, `reports` modules and `necromancer_worker.code_pulse.secrets_mask`; `wiring.py` may also import `necromancer_worker.model` and `necromancer_worker.scheduler` (step 24 only).

Attended steps (`force_approval: true`): 1 (dependencies, needs a shell), 19 and 20 (migrations), 21 and 22 (confidential findings deletion code and its SQL), 24 (wiring registers that deletion against real rows). No step writes a corrective migration. Plan order (W5): with verifier, after scheduler-events, link-pulse and repair-loop are merged.

- [ ] 1. Add reportlab, jsonschema and types-jsonschema (ATTENDED, needs shell)
  - Files: `services/worker/pyproject.toml`, `services/worker/uv.lock`, `.env.example` (empty `REPORT_*`, `NOTIFY_*`, `NECRO_BLOB_REPORTS_*`, `NECRO_PANEL_URL`; keep an existing `TELEGRAM_BOT_TOKEN` line, add it empty if absent)
  - Shell: `uv add --directory services/worker "reportlab==<v>" "jsonschema==<v>"`, `uv add --directory services/worker --group dev "types-jsonschema==<v>"`; `python scripts/verify.py`
  - _Requirements: R1.2, R14.1_

- [ ] 2. Types, settings and labels
  - Files: `reports/__init__.py`, `reports/types.py`, `reports/config.py`, `reports/labels.py`, `tests/test_reports_labels.py`
  - Tests: each paper state maps to its label verbatim; level labels; banned-phrase match; aggregate templates are the two allowed wordings; reason code shown for every state but `working`
  - _Requirements: R2.2, R2.3, R13.1, R13.2, R13.3, R13.4, R13.5_

- [ ] 3. Ports and fakes
  - Files: `reports/ports.py`, `reports/testing.py`, `tests/test_reports_testing.py`
  - Tests: fakes satisfy the Protocols; `InMemoryOutboxStore.claim` gives a row to one job until its lease expires; `FakeTextModel` returns scripted text and refusals
  - _Requirements: R16.3_

- [ ] 4. Report JSON Schema and validation
  - Files: `reports/schema/report.schema.json`, `reports/schema.py`, `tests/test_reports_schema.py`
  - Tests: a complete synthetic report validates; missing sections fail; `data_missing` with a replicated verdict fails; "tried in sandbox, works" on a non-working fix fails
  - _Requirements: R1.2, R4.2, R9.4_

- [ ] 5. Finding cards
  - Files: `reports/findings.py`, `tests/test_reports_findings.py`
  - Tests: `CARD_SCHEMA` validation; evidence truncation; snippets with context; priority rules; ordering; scientific label and no after snippet; working-text count equals `works_in_sandbox` count (Hypothesis)
  - _Requirements: R3.1, R3.2, R3.3, R3.4, R3.5, R3.6, R4.1, R4.2, R4.3, R5.1, R5.2, R5.3_

- [ ] 6. Masking
  - Files: `reports/masking.py`, `tests/test_reports_masking.py`
  - Tests: keys generated from code-pulse's pattern list and registered engine secret values never survive `mask_document` (Hypothesis); a raising field is emptied and its path returned
  - _Requirements: R12.1, R12.2, R12.3_

- [ ] 7. Summary section
  - Files: `reports/sections.py`, `tests/test_reports_sections.py`
  - Tests: status and reason per outcome; level labels incl. "missing: ..."; repairable sentence; "Current version" block leaves the status unchanged; publication date source and revision reason; link-pulse summary repeats the latest code-pulse status
  - _Requirements: R1.5, R2.1, R2.2, R2.3, R2.4, R2.5, R2.7, R2.8_

- [ ] 8. Environment and Links sections
  - Files: `reports/sections.py`, `tests/test_reports_sections_env_links.py`
  - Tests: `name==version` block and install path; "no verified environment"; four link states, recovery source, separate dead and could_not_check groups, outage service and time, "code link not found"
  - _Requirements: R6.1, R6.2, R6.3, R7.1, R7.2, R7.3, R7.4, R7.5_

- [ ] 9. Result comparison and data-missing guards
  - Files: `reports/sections.py`, `tests/test_reports_data_missing.py`
  - Tests: rows with values, tolerance and factor; low-confidence and LLM labels; budget text; data-missing cards per lost item with archives; for generated `data_missing` runs no forbidden verdict or label appears (Hypothesis)
  - _Requirements: R8.1, R8.2, R8.3, R8.4, R8.5, R8.6, R9.1, R9.2, R9.3_

- [ ] 10. Report diff
  - Files: `reports/diff.py`, `tests/test_reports_diff.py`
  - Tests (Hypothesis): diff(r, r) empty; added in diff(a, b) equals resolved in diff(b, a); shuffling lists changes nothing; `first_report` when no previous
  - _Requirements: R10.1, R10.2, R10.3, R10.4, R10.5_

- [ ] 11. Guarded model text
  - Files: `reports/text.py`, `tests/test_reports_text.py`
  - Tests: calls go through `TextModelPort` with the `StageContext` and purpose `extract`; model text adding a number, verdict, version or URL, or holding a banned phrase, falls back to the template; refusals `quota_deferred`, `key_unavailable` and `provider_error` fall back; structured fields unchanged
  - _Requirements: R11.1, R11.2, R11.3, R11.4, R11.5, R11.6_

- [ ] 12. Badge data
  - Files: `reports/badge.py`, `tests/test_reports_badge.py`
  - Tests: "Necromancer: <label>" with the producing run's date; no badge data for confidential and `link_pulse` runs, so a paper without a code-pulse report has no badge row; `data_missing` never "Reproducible"
  - _Requirements: R17.2, R19.1, R19.2, R19.3, R19.4_

- [ ] 13. Resurrection spec documents
  - Files: `reports/resurrection.py`, `tests/test_reports_resurrection.py`
  - Tests: three documents from synthetic inputs; "no repairs"; masked text
  - _Requirements: R18.1, R18.4_

- [ ] 14. Report builder
  - Files: `reports/builder.py`, `tests/test_reports_builder.py`
  - Tests: `build_report` is deterministic for the same inputs, output validates, confidential reports carry no badge and no public label, the change set equals the diff, the resurrection spec id is in the JSON
  - _Requirements: R1.1, R17.1, R17.2, R18.6_

- [ ] 15. PDF rendering
  - Files: `reports/pdf.py`, `tests/test_reports_pdf.py`
  - Tests: text extracted with pypdf holds every section heading, label, reason code and level label; a `data_missing` PDF holds no forbidden label
  - _Requirements: R14.1, R9.3_

- [ ] 16. Notification messages
  - Files: `reports/messages.py`, `tests/test_reports_messages.py`
  - Tests (Hypothesis): only non-zero counts, none for empty diffs, length limit, deterministic; channel formats (Slack `<url|label>`, bare URL otherwise)
  - _Requirements: R15.2, R15.3, R15.4, R15.5, R16.2_

- [ ] 17. Outbox lifecycle
  - Files: `reports/outbox.py`, `tests/test_reports_outbox.py`
  - Tests: idempotency key; digest window grouping and `covers_until`; confidential immediate row to the space's channel with counts and a link only; "Check failed" row text; claim with lease; retry then failed; delivered key never resent
  - _Requirements: R15.1, R15.7, R15.8, R16.1, R16.3, R16.4, R16.5, R16.6, R17.3_

- [ ] 18. Delivery for Slack, Discord and Telegram
  - Files: `reports/delivery.py`, `tests/test_reports_delivery.py`
  - Tests: `httpx.MockTransport` asserts each channel's request shape; 429/5xx return `deferred` with backoff and end `failed` at the limit, other 4xx fail at once; empty token -> `telegram_token_missing` with no request; webhook URL and token are registered with `core.logging.register_secret_values` before the request; synthetic URLs and tokens never in rows, stored errors or captured logs including `core.http` retry records; two jobs on one row send once
  - _Requirements: R16.3, R16.4, R16.5, R16.6, R16.7, R16.8, R16.9_

- [ ] 19. Reports tables migration (ATTENDED, new migration)
  - Files: `supabase/migrations/20261205020000_reports_tables.sql`, `tests/test_reports_migration.py`
  - Tests: `db`-marked - tables, checks (`public_label` null exactly for confidential code-pulse rows; card constraints refuse invalid cards as each stage role), immutability triggers, RLS policies for engine roles, grants (repairer denied on reports, badges, notifications, resurrection_specs; stage roles insert-only on findings, and `necro_repairer` and `necro_link_pulse` get a permission error on `select` from `findings`; reporter has no privilege on `verifier_private.claims`; scheduler only `reports (id, run_id, pdf_state)` and nothing on `notifications` or `check_failures`; `anon` denied and `authenticated` select-only on the four tables; no `execute` on the trigger functions for `public`, `anon`, `authenticated`)
  - _Requirements: R1.4, R3.2, R15.8, R17.2, R18.2, R18.3, R18.5, R20.1, R20.2, R20.3, R20.4_

- [ ] 20. paper_status view migration (ATTENDED, new migration)
  - Files: `supabase/migrations/20261205020100_reports_paper_status.sql`, `tests/test_reports_paper_status.py`
  - Tests: `db`-marked, read as `authenticated` with stand-in policies - report then a later `check_failed` run sets `last_check_failed_at`; a `check_failed` run then a newer report clears it; no report gives "Not checked yet"; labels equal `PUBLIC_LABELS`; the view is `security_invoker` and references no `engine` relation; `anon` is denied
  - _Requirements: R13.1, R20.4, R21.1, R21.2, R21.3, R21.4, R21.5_

- [ ] 21. Stage and job handlers (ATTENDED: includes the confidential findings deletion)
  - Files: `reports/stage.py`, `tests/test_reports_stage.py`, `tests/test_reports_confidential.py`
  - Tests: `run_reported` stores one report, badge, resurrection spec, renders the PDF inline, is idempotent, lists `render_pdf` after an inline failure and `notify` for a confidential row in `details["follow_up_jobs"]`; no report for a `check_failed` run; `run_render_pdf` defers and ends `failed` after 3; `run_notify_digest` sends at most one row per window and none for empty diffs; `run_check_failed_notice` writes one `check_failures` row and, for confidential runs only, the single "Check failed" row, and nothing on a second run; `delete_confidential` deletes every findings row of the run, whichever stage wrote it, and keeps the report JSON and PDF
  - _Requirements: R1.1, R1.3, R2.6, R14.2, R14.3, R14.4, R14.5, R15.1, R15.6, R15.7, R15.8, R17.4, R17.5, R19.5_

- [ ] 22. Postgres stores and CLI (ATTENDED: deletion SQL)
  - Files: `reports/pg_store.py`, `reports/__main__.py`, `tests/test_reports_pg_store.py`, `tests/test_reports_boundaries.py`
  - Tests: `db`-marked parity with the in-memory stores, including `delete_findings` scoped to one run; outbox claim under two connections gives each row to one job; CLI runs one handler and prints one JSON line; import graph limited to core, reports and `code_pulse.secrets_mask` outside `wiring.py`, no `openai`, no `claims`
  - _Requirements: R1.3, R16.3, R17.5, R20.3_

- [ ] 23. Production finding sink
  - Files: `reports/finding_sink.py`, `tests/test_reports_finding_sink.py`
  - Tests: `db`-marked - each card stage inserts with its own role's DSN; a missing DSN raises and writes nothing; priority and finding key are filled; text is masked; `validate_card` and the table agree on generated cards (Hypothesis)
  - _Requirements: R3.1, R3.2, R3.6, R12.1, R12.2_

- [ ] 24. Adapters and wiring (ATTENDED: registers the deletion participant)
  - Files: `reports/adapters.py`, `reports/wiring.py`, `tests/test_reports_adapters.py`, `tests/test_reports_wiring.py`
  - Tests: `db`-marked adapters over stand-in tables return the port views, `ChannelDestinations.resolve` reads `channel_destinations` only at call time and `RunFacts.failed_run` reads `closed_reason`, `failed_at` and the job's `submission_ref`; `wire` registers `reported`, `render_pdf`, `notify`, `notify_digest`, `check_failed_notice` and cleanup participant `reports` in pool `verifier`, the `ReportStatusSource` and `finding_sink`; a `repairer` or `general` environment registers only the sink (and the status source) and never imports `reports.adapters` or `necromancer_worker.model`; the text port is `necromancer_worker.model.complete_text`
  - _Requirements: R1.1, R8.5, R11.1, R15.8, R16.7, R16.8, R17.5, R18.3_

- [ ] rf01. review-followup: use scheduler-events' follow-up and sink API and repair-loop's text facade
  - Files: the `reported` handler, `wiring.py`, `ports.py` (`TextModelPort`), their tests, `design.md`
  - Tests: no `follow_up_jobs`; `notify` goes through `registry.follow_ups()`; the sink factory inserts as the given role; `ModelRefused` gives template text
  - _Requirements: R11.4, R16.1 (X2, X3, X5)_
