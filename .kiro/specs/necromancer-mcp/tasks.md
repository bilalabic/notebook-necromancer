# Implementation Plan: necromancer-mcp

Runs in two parts cut verbatim from `tasks.yaml`: `tasks.part1.yaml` (steps 1-22) needs only worker-foundation; `tasks.part2.yaml` (steps 23-24) starts after resolver is merged, because step 23 implements the Protocols in `resolver/sources.py`. Both parts merge before scheduler-events starts. Steps 1 and 22 need a shell (dependencies, lock files); every other step edits files only and leaves `python scripts/verify.py` green. Package code lives in `packages/necromancer-mcp/src/necromancer_mcp/` (P), tests in `packages/necromancer-mcp/tests/` (T). Every test docstring cites `Covers necromancer-mcp R<n>.` All test data is synthetic.

- [ ] 1. Project skeleton, dependencies and lock (needs a shell)
  - Files: `packages/necromancer-mcp/pyproject.toml`, `uv.lock`, `README.md`, `P/__init__.py`, `P/py.typed`, `T/test_project.py`, `.env.example`
  - Pins: `httpx` at the version in `services/worker/uv.lock`; `mcp` at the newest release compatible with it
  - Tests: `test_project.py` (package imports, version string, console script declared)
  - _Requirements: R1.1, R11.1, R12.1_

- [ ] 2. Result model
  - Files: `P/results.py`, `T/test_results.py`
  - Tests: every result serializes to a JSON object whose `status` is one of the four values; `Ok` always carries provenance
  - _Requirements: R2.4, R1.2_

- [ ] 3. Input validators
  - Files: `P/validate.py`, `T/test_validate.py`
  - Tests: Hypothesis - generated valid DOIs, arXiv IDs, ORCID iDs, ROR IDs, http(s) URLs and SWHIDs pass; mutations fail with the field named
  - _Requirements: R2.3_

- [ ] 4. Settings
  - Files: `P/config.py`, `T/test_config.py`
  - Tests: defaults, overrides, per-source rate limits from configuration, `SWH_API_TOKEN` masked in repr
  - _Requirements: R8.1, R8.2, R8.5, R10.5, R11.5, R12.5_

- [ ] 5. Response classification
  - Files: `P/transport.py`, `T/test_transport_classify.py`
  - Tests: Hypothesis - no failure (timeout, transport error, 429, 5xx, other 4xx, bad body) ever classifies as `not_found`; 404 and 410 do
  - _Requirements: R2.1, R2.2, R2.5_

- [ ] 6. Rate limiter
  - Files: `P/transport.py`, `T/test_transport_limits.py`
  - Tests: Hypothesis - bursts per source are spaced by the configured interval; a reached limit delays, never fails; `push_back` honours `Retry-After` up to the cap
  - _Requirements: R8.2, R8.3, R8.4, R8.5_

- [ ] 7. Fetcher: timeouts, backoff, downloads
  - Files: `P/transport.py`, `T/test_transport_retry.py`
  - Tests: fake sleep - 503, 503, 200 succeeds after the configured waits; 404 one request; exhausted retries give `Unavailable` with the last reason; timeout gives `timeout`; oversize download deleted; only GET plus the Vault POST; `Retry-After` in seconds and as an HTTP date both honoured and capped (Hypothesis on `parse_retry_after`)
  - _Requirements: R8.1, R8.3, R9.1, R9.2, R9.3, R6.4, R12.2, R12.4_

- [ ] 8. Result cache
  - Files: `P/cache.py`, `T/test_cache.py`
  - Tests: fake clock - hit within TTL sends no request and keeps provenance; `not_found` TTL shorter; `Unavailable` and `InvalidInput` never stored; a new cache object on the same file serves the entry; `read=False` skips the read and stores the new result; an unusable cache path falls back to no cache with one warning
  - _Requirements: R10.1, R10.2, R10.3, R10.4, R10.5, R10.7, R10.8, R10.9_

- [ ] 9. Wayback client
  - Files: `P/wayback.py`, `T/test_wayback.py`
  - Tests: availability and CDX recordings give closest snapshot, filtered lists and the raw-content URL; empty answers are `not_found`
  - _Requirements: R3.1, R3.2, R3.3_

- [ ] 10. Software Heritage: origins, visits, snapshots
  - Files: `P/swh.py`, `T/test_swh.py`
  - Tests: origin with visit count, visits page, snapshot at or before a date with revision and root directory SWHIDs, unknown origin `not_found`
  - _Requirements: R4.1, R4.2, R4.3_

- [ ] 11. Software Heritage: path lookup and Vault download
  - Files: `P/swh.py`, `T/test_swh_vault.py`
  - Tests: path found and missing; Vault pending then done writes the archive; never-done Vault gives `Unavailable("timeout")`
  - _Requirements: R4.4, R4.5, R4.6_

- [ ] 12. Zenodo client
  - Files: `P/zenodo.py`, `T/test_zenodo.py`
  - Tests: record by ID and DOI with files and checksums; related-identifier search with cursor and full iteration
  - _Requirements: R5.1, R5.2, R5.3_

- [ ] 13. arXiv metadata
  - Files: `P/arxiv.py`, `T/test_arxiv.py`
  - Tests: Atom recording gives title, authors, abstract, DOI and versions; a body with DOCTYPE is `unexpected_response`; unknown ID `not_found`
  - _Requirements: R6.1_

- [ ] 14. arXiv downloads
  - Files: `P/arxiv.py`, `T/test_arxiv_download.py`
  - Tests: source and PDF downloads written with size and media type; oversize cut off and removed; downloads never cached (a second download sends a second request)
  - _Requirements: R6.2, R6.3, R6.4, R10.6_

- [ ] 15. OpenAlex: works, authors, institutions
  - Files: `P/openalex.py`, `T/test_openalex.py`
  - Tests: work by DOI, arXiv ID and OpenAlex ID with `location_urls` from `primary_location`, `best_oa_location` and `locations[]` and the abstract rebuilt from `abstract_inverted_index`; author by ORCID; institution by ROR; polite-pool `mailto` sent when configured and absent from provenance
  - _Requirements: R7.1, R7.2, R7.3, R7.6_

- [ ] 16. OpenAlex: paging and searches
  - Files: `P/openalex.py`, `T/test_openalex_search.py`
  - Tests: author and institution work lists over three pages; raw affiliation search; URL search keeps works with the URL in the DOI URL, a location URL or the abstract and drops the rest
  - _Requirements: R7.4, R7.5, R7.7_

- [ ] 17. Facade client and failure property
  - Files: `P/client.py`, `T/test_client.py`, `T/test_no_false_not_found.py`
  - Tests: one `Necromancer` builds the five clients sharing one fetcher, limiter and cache; `close()` closes the HTTP client; `uncached()` shares limiter and cache and skips cache reads; Hypothesis - every client operation answered with a generated failure returns `unavailable`, never `not_found`
  - _Requirements: R1.1, R2.2, R2.5, R8.5, R10.9_

- [ ] 18. MCP server tools
  - Files: `P/server.py`, `P/__main__.py`, `T/test_server.py`
  - Tests: every library operation has a tool with the same name, schema and description; tool results equal `to_json(library result)`; list paging cap; download outside the directory is `invalid_input` and writes nothing; logs go to stderr
  - _Requirements: R1.1, R1.2, R11.2, R11.3, R11.4, R11.5_

- [ ] 19. MCP server over stdio
  - Files: `T/test_server_stdio.py`
  - Tests: a client session over stdio pipes completes `initialize` and `tools/list`, calls one tool per source against a mock transport, and stdout carries only JSON-RPC frames
  - _Requirements: R1.2, R11.1, R11.2, R11.3_

- [ ] 20. Read-only and secrets
  - Files: `T/test_read_only.py`, `T/test_secrets.py`
  - Tests: recorded methods are GET plus the Vault POST; no tool name has a write verb; works without any token; with `SWH_API_TOKEN` only Software Heritage requests carry it and logs never contain it
  - _Requirements: R12.1, R12.2, R12.3, R12.4, R12.5_

- [ ] 21. Boundary test
  - Files: `T/test_boundaries.py`
  - Tests: no `necromancer_worker`, `apps` or `scripts` import; only `server.py`/`__main__.py` import `mcp`; only `transport.py` imports `httpx`
  - _Requirements: R1.3_

- [ ] 22. Worker dependency on the package (needs a shell)
  - Files: `services/worker/pyproject.toml`, `services/worker/uv.lock`, `services/worker/Dockerfile`, `docker-compose.yml`, `packages/necromancer-mcp/.dockerignore`, `services/worker/tests/test_core_image.py`, `services/worker/src/necromancer_worker/mcp_sources/__init__.py`, `services/worker/tests/test_mcp_sources_import.py`
  - Content: `necromancer-mcp==0.1.0` with a `[tool.uv.sources]` path entry; build context on every worker-image service; writable `NECRO_MCP_CACHE_DIR=/var/cache/necromancer-mcp`; `client_from_env(env)`
  - Tests: `necromancer_mcp` imports in the worker environment; the pin uses `==`; every worker-image compose service has the extra context; the docker-marked `test_core_image.py` build passes `--build-context necromancer_mcp=...`; the image sets an absolute cache path
  - _Requirements: R1.1, R10.5, R10.8 (Decision 3)_

- [ ] 23. Worker adapter for the resolver's sources
  - Files: `services/worker/src/necromancer_worker/mcp_sources/resolver.py`, `services/worker/tests/test_mcp_sources_resolver.py`
  - Tests: each adapter satisfies its resolver Protocol; `ResolverMcpSources` holds the four sources; `Ok`, `NotFound`, `Unavailable`, `InvalidInput` map to record, `NotFound`, `SourceUnavailable`, `SourceUnavailable`; multi-page lists read every page and one unavailable page gives `SourceUnavailable`
  - _Requirements: R1.1, R2.5, R7.4_

- [ ] 24. Worker adapter boundary test
  - Files: `services/worker/tests/test_mcp_sources_boundaries.py`
  - Tests: `mcp_sources` imports only `necromancer_mcp`, `necromancer_worker.core` and `necromancer_worker.resolver.sources`; no worker module except `mcp_sources` and `link_pulse.mcp_adapter` imports `necromancer_mcp`; scheduler and link-pulse wiring build the facade only through `client_from_env`
  - _Requirements: R1.3_
