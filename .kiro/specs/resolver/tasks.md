# Implementation Plan: resolver

Runs after worker-foundation is merged (DC11). Every step edits files only; the Task Runner runs `python scripts/verify.py` and commits. Code lives in `services/worker/src/necromancer_worker/resolver/`, tests in `services/worker/tests/`. Every test docstring cites `Covers resolver R<n>.` No step adds a dependency. Steps marked (approval) carry `force_approval: true` in `tasks.yaml`.

- [ ] 1. Shared models
  - Files: `resolver/__init__.py`, `resolver/models.py`
  - Tests: `test_resolver_models.py` (enum values, frozen dataclasses)
  - _Requirements: R2.4, R2.8, R12.6_

- [ ] 2. Resolver settings
  - Files: `resolver/config.py`
  - Tests: `test_resolver_config.py` (defaults, environment overrides through `core.settings`, `GITHUB_TOKEN` and `KAGGLE_API_TOKEN` masked)
  - _Requirements: R4.6, R5.6, R6.2, R13.7, R16.1, R16.2, R16.5_

- [ ] 3. Identifier normalization and input classification
  - Files: `resolver/inputs.py`
  - Tests: `test_resolver_inputs.py` (Hypothesis: idempotent normalization, ORCID checksum, `unsupported_input`)
  - _Requirements: R1.1, R1.2, R1.3, R1.4, R1.5, R1.6, R1.8_

- [ ] 4. Notebook URL classification
  - Files: `resolver/inputs.py`
  - Tests: `test_resolver_inputs_notebooks.py` (Hypothesis: blob, raw, nbviewer and Colab-GitHub URLs give the same repo, ref and path; Drive Colab gives `colab`)
  - _Requirements: R1.7, R1.9, R1.10_

- [ ] 5. GitHub URL extraction and normalization
  - Files: `resolver/code_links.py`
  - Tests: `test_resolver_github_urls.py` (Hypothesis: idempotent, never a non-repo URL)
  - _Requirements: R8.4_

- [ ] 6. Source Protocols, result types and fakes
  - Files: `resolver/sources.py` (`SourceUnavailable`, distinct from `core.http.Unavailable`), `resolver/deps.py` (`Sources`), `resolver/fakes.py`
  - Tests: `test_resolver_sources.py` (fakes return configured found, `NotFound`, `SourceUnavailable`)
  - _Requirements: R16.6_

- [ ] 7. Store Protocol, identity merge and in-memory store (after step 6, extends `fakes.py`)
  - Files: `resolver/store.py`, `resolver/fakes.py`
  - Tests: `test_resolver_store.py` (Hypothesis: one paper per identity, one link per pair, one authorship per position, idempotent repeats)
  - _Requirements: R2.7, R3.1, R3.2, R3.3, R3.5, R9.5_

- [ ] 8. Migration: core resolver tables (approval)
  - Files: `supabase/migrations/20261203200000_resolver_core.sql`
  - Tests: `test_resolver_migrations.py` (`db`: tables, unique constraints, grants incl. `authenticated` on `authorships`)
  - _Requirements: R2.9, R3.4_

- [ ] 9. Migration: paper texts, sub-unit matches, institution candidates (approval)
  - Files: `supabase/migrations/20261203200100_resolver_private.sql`
  - Tests: `test_resolver_migrations_private.py` (`db`: repairer denied on `engine.paper_texts`, verifier allowed)
  - _Requirements: R5.3, R6.2, R10.4_

- [ ] 10. Postgres store
  - Files: `resolver/pg_store.py`
  - Tests: `test_resolver_pg_store.py` (`db`: parity with the in-memory store, constraint-safe upsert)
  - _Requirements: R3.1, R3.3, R3.4, R3.5, R2.7_

- [ ] 11. Crossref client
  - Files: `resolver/clients/__init__.py`, `resolver/clients/crossref.py`
  - Tests: `test_resolver_client_crossref.py` (MockTransport: fields, 404 is `NotFound`, 503 retried then `Unavailable`, cache hit)
  - _Requirements: R2.2, R16.1, R16.3, R16.4, R16.5, R16.6_

- [ ] 12. ROR client
  - Files: `resolver/clients/ror.py`
  - Tests: `test_resolver_client_ror.py` (organization with children, name search with limit, outage)
  - _Requirements: R5.3, R5.6, R16.2, R16.5, R16.6_

- [ ] 13. DataCite client
  - Files: `resolver/clients/datacite.py`
  - Tests: `test_resolver_client_datacite.py` (software and dataset relations, Zenodo-GitHub release relation)
  - _Requirements: R8.3, R9.1, R16.5, R16.6_

- [ ] 14. GitHub client
  - Files: `resolver/clients/github.py`
  - Tests: `test_resolver_client_github.py` (ORCID from profile, non-fork repos, token sent only to the GitHub API, never logged)
  - _Requirements: R4.3, R4.6, R15.7, R16.2_

- [ ] 15. Paper metadata
  - Files: `resolver/metadata.py`
  - Tests: `test_resolver_metadata.py` (OpenAlex with Crossref fallback, precision, journal vs preprint date, authorships, `paper_not_found`, `source_unavailable`; Hypothesis for `choose_publication_date`)
  - _Requirements: R2.1, R2.2, R2.3, R2.4, R2.5, R2.6, R2.7, R2.8_

- [ ] 16. Code link discovery order
  - Files: `resolver/code_links.py`
  - Tests: `test_resolver_code_links.py` (each step, stop at first hit, Zenodo + GitHub pair, `code_link_not_found`, `source_unavailable`)
  - _Requirements: R8.1, R8.2, R8.3, R8.5, R8.6_

- [ ] 17. Data and supplementary links
  - Files: `resolver/data_links.py`
  - Tests: `test_resolver_data_links.py` (DataCite and Crossref datasets, supplementary links, data availability section, source mapping, no duplicates)
  - _Requirements: R9.1, R9.2, R9.3, R9.4, R9.5_

- [ ] 18. Paper text storage
  - Files: `resolver/paper_text.py`
  - Tests: `test_resolver_paper_text.py` (arXiv source, open PDF fallback, `unavailable`, dedicated paper-text store with its own root and credentials, repairer-configured store cannot read the key, checksum, `pypdf` text extraction, corrupt PDF skipped)
  - _Requirements: R8.7, R10.1, R10.2, R10.3, R10.5_

- [ ] 19. Resolve one paper
  - Files: `resolver/paper.py`, `resolver/deps.py` (`ResolverDeps`)
  - Tests: `test_resolver_paper.py` (full pipeline with fakes, text before links, repeated run keeps row counts)
  - _Requirements: R2.1, R3.5, R8.1, R9.3, R10.1_

- [ ] 20. Person targets by ORCID
  - Files: `resolver/person.py`
  - Tests: `test_resolver_person.py` (multi-page works, `author_not_matched`, linked ORCID path)
  - _Requirements: R4.1, R4.2, R4.4, R4.5_

- [ ] 21. Person targets by GitHub login
  - Files: `resolver/person.py`
  - Tests: `test_resolver_person_github.py` (`github_orcid`, `github_code_owner` threshold, result independent of stored data)
  - _Requirements: R4.3, R4.4, R4.6_

- [ ] 22. Institution targets
  - Files: `resolver/institution.py`
  - Tests: `test_resolver_institution.py` (ROR to works, `institution_not_found`, child ROR, ROR outage)
  - _Requirements: R5.1, R5.2, R5.4, R5.5_

- [ ] 23. Institution search job
  - Files: `resolver/institution.py`
  - Tests: `test_resolver_institution_search.py` (by ROR ID children, by name with limit, `found`, `no_match`, `source_unavailable`)
  - _Requirements: R5.3, R5.6, R5.7_

- [ ] 24. Sub-unit affiliation scan
  - Files: `resolver/subunit.py`
  - Tests: `test_resolver_subunit.py` (Hypothesis for `affiliation_matches`; evidence count; `awaiting_approval`, no papers)
  - _Requirements: R6.1, R6.2, R6.3_

- [ ] 25. Sub-unit approval and target reader
  - Files: `resolver/targets.py` (`TargetReader`, in-memory reader), `resolver/subunit.py`
  - Tests: `test_resolver_subunit_approval.py` (approved authors only, `resolved`, approval cleared, refresh keeps the list)
  - _Requirements: R6.4, R6.5_

- [ ] 26. Paper list refresh
  - Files: `resolver/refresh.py`
  - Tests: `test_resolver_refresh.py` (one added, none removed, added IDs recorded, outage leaves list unchanged)
  - _Requirements: R7.1, R7.2, R7.3, R7.4_

- [ ] 27. git adapter: heads, commit for a date, snapshots
  - Files: `resolver/adapters/__init__.py`, `resolver/adapters/git.py`
  - Tests: `test_resolver_adapter_git.py` (Hypothesis for `select_commit`; local repository: head, on-or-before, earliest with `no_commit_before_publication`, empty repo `not_found`; no write operation)
  - _Requirements: R15.1, R15.2, R15.3, R15.5, R15.6, R15.9, R15.10_

- [ ] 28. git adapter: notebook at a path, token handling
  - Files: `resolver/adapters/git.py`
  - Tests: `test_resolver_adapter_git_notebook.py` (file and newest touching commit, missing path, token only in env for github.com, not logged)
  - _Requirements: R15.7, R15.8_

- [ ] 29. Software Heritage adapter
  - Files: `resolver/adapters/swh.py`
  - Tests: `test_resolver_adapter_swh.py` (snapshot download and SWHID, `not_found`, `unavailable`)
  - _Requirements: R15.4, R15.5_

- [ ] 30. Kaggle adapter
  - Files: `resolver/adapters/kaggle.py`
  - Tests: `test_resolver_adapter_kaggle.py` (fake CLI: notebook and data sources, `KAGGLE_API_TOKEN` only in the CLI env, missing token after one call, `not_accessible`, no secret in logs or args)
  - _Requirements: R13.1, R13.2, R13.3, R13.4, R13.5, R13.6, R13.7_

- [ ] 31. Colab adapter (Drive-hosted only)
  - Files: `resolver/adapters/colab.py`
  - Tests: `test_resolver_adapter_colab.py` (Drive download byte-identical, `invalid_notebook`, `not_accessible`, Colab-GitHub URL returns `not_supported` with no request)
  - _Requirements: R14.1, R14.2, R14.3, R14.4, R14.5, R14.6_

- [ ] 32. Notebook targets
  - Files: `resolver/notebook.py`
  - Tests: `test_resolver_notebook.py` (Kaggle, Drive Colab and GitHub rows; publication dates; `revision_source` `current` or empty; date source `notebook_version` or `notebook_commit`)
  - _Requirements: R12.1, R12.2, R12.3, R12.4, R12.5, R12.6, R12.7_

- [ ] 33. Journal submission papers
  - Files: `resolver/submission.py`
  - Tests: `test_resolver_submission.py` (paper from payload, no external lookup, artifacts with step `submission`, manuscript stored, `confidential`)
  - _Requirements: R11.1, R11.2, R11.3, R11.4, R11.6_

- [ ] 34. Confidential manuscript deletion (approval: deletes data)
  - Files: `resolver/submission.py`
  - Tests: `test_resolver_submission_cleanup.py` (deletes blob and `paper_texts` row; idempotent; public paper untouched)
  - _Requirements: R11.5_

- [ ] 35. Resolve-target dispatcher
  - Files: `resolver/targets.py`
  - Tests: `test_resolver_resolve_target.py` (each target kind, result and paper count, failure results add no papers, repeat keeps row counts)
  - _Requirements: R17.1, R17.2, R17.3, R17.5_

- [ ] 36. Stage functions
  - Files: `resolver/stage.py`
  - Tests: `test_resolver_stage.py` (inputs from `StageContext.target_id` and `payload`; StageResult mapping table incl. `invalid_job_input`; `network_external` for `source_unavailable`; submission payload; resumed stage keeps row counts)
  - _Requirements: R3.5, R11.1, R16.6, R17.2, R17.4_

- [ ] 37. CLI for manual runs
  - Files: `resolver/__main__.py`
  - Tests: `test_resolver_cli.py` (`run_cli` options `--paper-id`, `--target-id`, `--payload-json`; `classify` and `--dry-run` with fakes print JSON; exit codes)
  - _Requirements: R1.1, R17.1_

- [ ] 38. Boundary and secret tests
  - Files: `services/worker/tests/test_resolver_boundaries.py`
  - Tests: import graph has no `openai`, `model`, `repair`, `verifier`, `code_pulse`, `link_pulse`; no resolver module calls a model; Kaggle and GitHub secrets never appear in captured logs; the repairer's store configuration never receives or reaches the paper-text store
  - _Requirements: R10.5, R13.4, R15.6, R15.7, R16.7_
