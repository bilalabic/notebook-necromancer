# Requirements Document: necromancer-mcp

## Introduction

necromancer-mcp gathers the external scholarly and archive sources in one place: the Wayback Machine, Software Heritage, Zenodo, arXiv and OpenAlex. It is one implementation offered two ways: an importable Python library and a local stdio MCP server that Kiro, Kiro Crew and agents such as necro-scout register. The worker uses the same implementation; whether the worker imports the library or calls the server is decided in this spec's `design.md`, and every requirement below holds for both. It lives in `packages/necromancer-mcp` with its own `pyproject.toml` and `uv.lock`.

Not covered here: deciding what a lookup result means for a paper (resolver, link-pulse, code-pulse); the Crossref, ROR, DataCite, figshare, GitHub, Kaggle, PyPI and Python end-of-life clients, which live in `services/worker` with their owning specs under the same timeout, rate-limit and backoff rules; adding the server entry to `.kiro/settings/mcp.json` and to Crew (a human step listed in `docs/roadmap.md` → Pending). The package implements no run stage.

Tables: none. The package has no database access. Tests cite these requirements as `Covers necromancer-mcp R<n>`; a single criterion is cited as `R<n>.<m>`.

## Glossary

- **Source:** one of `wayback`, `software_heritage`, `zenodo`, `arxiv`, `openalex`.
- **Result status:** every operation returns exactly one of `ok`, `not_found`, `unavailable`, `invalid_input`.
- **Unavailable reason:** `timeout`, `connection_error`, `rate_limited`, `http_5xx`, `unexpected_response`.
- **Provenance:** the source, the request URL and the retrieval time attached to every `ok` result.

## Requirements

### R1: One implementation, two entry points

**User Story:** As a maintainer, I want the MCP tools and the library to share one code path, so that Kiro, Crew and the worker always get the same answer for the same question.

#### Acceptance Criteria

1. THE package SHALL expose every source operation as a typed library function and as an MCP tool with the same name, inputs and result fields.
2. WHEN an MCP tool is called THEN the server SHALL call the matching library function and return its result serialized as JSON.
3. THE package SHALL NOT import anything from `services/worker`, `apps/web` or `scripts/`.

**Test:** integration - for each operation, calling the MCP tool over stdio and calling the library function against the same stubbed responses return equal results; an import-graph test finds no forbidden import.

### R2: Result model: unavailable is never "not found"

**User Story:** As a journal editor, I want an archive outage reported as an outage, so that a lost link is only called lost when the archive actually said so.

#### Acceptance Criteria

1. WHEN a source answers that the requested item does not exist (for example HTTP 404 or an empty availability answer) THEN the operation SHALL return `not_found`.
2. WHEN a source cannot be reached, times out, rate-limits beyond the retry budget, returns HTTP 5xx or returns a body that cannot be parsed THEN the operation SHALL return `unavailable` with the matching reason.
3. IF an input is malformed (for example a non-http(s) URL, an invalid DOI, arXiv ID, ORCID iD or ROR ID) THEN the operation SHALL return `invalid_input` without sending a request.
4. WHEN an operation returns `ok` THEN the result SHALL carry its provenance.
5. THE package SHALL NOT map any failure to `not_found` other than the source's explicit "does not exist" answer.

**Test:** property-based (Hypothesis) - for generated stubbed responses (status codes, network errors, malformed bodies) every operation returns `unavailable` for every failure and `not_found` only for the explicit not-exists answers.

### R3: Wayback Machine operations

**User Story:** As a researcher, I want to find archived copies of a dead data link, so that the original file can be recovered instead of replaced.

#### Acceptance Criteria

1. WHEN asked for the snapshot of a URL closest to a given time THEN the package SHALL return the snapshot time, its archived HTTP status and its snapshot URL, or `not_found`.
2. WHEN asked to list the snapshots of a URL between two dates THEN the package SHALL return each snapshot's time, archived HTTP status, MIME type and content digest, filtered by status class when the caller asks.
3. WHEN asked for the raw-content address of a snapshot THEN the package SHALL return the Wayback URL that serves the archived bytes without the Wayback page frame.

**Test:** integration - recorded Wayback availability and CDX responses yield the expected snapshot lists, closest snapshot and raw-content URL.

### R4: Software Heritage operations

**User Story:** As a researcher, I want to find a vanished repository in Software Heritage and download its archived files, so that the code can still run.

#### Acceptance Criteria

1. WHEN asked whether an origin URL is archived THEN the package SHALL return the origin and its number of visits, or `not_found`.
2. WHEN asked for the visits of an origin THEN the package SHALL return each visit's date, status and snapshot SWHID.
3. WHEN asked for the snapshot of an origin at or before a given date THEN the package SHALL return the newest matching visit's snapshot SWHID and the SWHID of its default branch's revision and root directory.
4. WHEN asked to download a directory SWHID THEN the package SHALL request the archive from the Software Heritage Vault, poll it at a configurable interval (default 10 s, proposal) up to a configurable limit (default 30 min, proposal), and write the archive to the path the caller names.
5. IF the Vault does not finish within the limit THEN the download SHALL return `unavailable` with reason `timeout`.
6. WHEN asked whether a file path exists in the newest archived snapshot of an origin (optionally at or before a given date) THEN the package SHALL resolve the path from that snapshot's default-branch root directory and return the content SWHID, the snapshot SWHID and the visit date, or `not_found` when the origin, the snapshot or the path does not exist.

**Test:** integration - recorded Software Heritage API and Vault responses (pending, then done) yield the expected SWHIDs and a written archive; a never-finishing Vault stub yields `unavailable`; a recorded directory walk returns the content SWHID for an existing path and `not_found` for a missing one.

### R5: Zenodo operations

**User Story:** As a university repository librarian, I want to look up Zenodo records by identifier, so that a dataset moved to Zenodo can be found.

#### Acceptance Criteria

1. WHEN asked for a record by Zenodo record ID or DOI THEN the package SHALL return its title, DOI, publication date, related identifiers and the list of files with name, size, checksum and download URL.
2. WHEN asked to search records by a related identifier (a URL, DOI or arXiv ID) THEN the package SHALL return the records whose metadata contains that identifier, with the fields of criterion 1.
3. WHEN a search has more results than one page THEN the package SHALL return a page with a cursor for the next page, and the library SHALL also offer iteration over all pages.

**Test:** integration - recorded Zenodo responses yield the expected record fields, search hits and pagination.

### R6: arXiv operations

**User Story:** As a maintainer, I want arXiv metadata and source files available through one client, so that the resolver can find code links and store the paper text.

#### Acceptance Criteria

1. WHEN asked for an arXiv ID THEN the package SHALL return the title, authors, abstract, DOI if present, and every version with its date.
2. WHEN asked for an arXiv ID's source THEN the package SHALL download the e-print source to the path the caller names and return its size and media type.
3. WHEN asked for an arXiv ID's PDF THEN the package SHALL download the PDF to the path the caller names.
4. IF a download exceeds a configurable size limit (default 100 MiB, proposal) THEN the package SHALL stop it, delete the partial file and return `unavailable` with reason `unexpected_response`.

**Test:** integration - recorded arXiv API and file responses yield the expected metadata and files; an oversized stub is cut off and leaves no file.

### R7: OpenAlex operations

**User Story:** As a lab team member, I want people, institutions and their papers looked up in OpenAlex, so that a whole lab can be monitored from one ORCID iD or ROR ID.

#### Acceptance Criteria

1. WHEN asked for a work by DOI, arXiv ID or OpenAlex ID THEN the package SHALL return its OpenAlex ID, DOI, title, publication date, locations (the landing page URL and PDF URL of `primary_location`, `best_oa_location` and every entry of `locations`), the abstract text rebuilt from `abstract_inverted_index`, and authorships with raw affiliation strings.
2. WHEN asked for an author by ORCID iD THEN the package SHALL return the OpenAlex author ID, name and ORCID iD, or `not_found`.
3. WHEN asked for an institution by ROR ID THEN the package SHALL return the OpenAlex institution ID and name, or `not_found`.
4. WHEN asked for the works of an author or of an institution THEN the package SHALL return them page by page with a cursor, and the library SHALL also offer iteration over all pages.
5. WHEN asked for the works of an institution whose raw affiliation strings contain a given text THEN the package SHALL return them using OpenAlex's raw affiliation string search, page by page with a cursor.
6. WHERE a contact e-mail is configured the package SHALL send it with every OpenAlex request as OpenAlex's polite-pool parameter.
7. WHEN asked for the works that reference a URL THEN the package SHALL query OpenAlex's `fulltext.search` filter with the URL and return the matching works page by page with a cursor, keeping only works whose DOI landing URL, location URLs (criterion 1) or rebuilt abstract contain the URL's host and path.

**Test:** integration - recorded OpenAlex responses yield the expected work, author, institution and multi-page work lists, and a URL query keeps a work whose location URL or abstract contains that URL and drops a returned work that contains it nowhere in those fields.

### R8: Timeouts and per-source rate limits

**User Story:** As an operator, I want every external call bounded and within each source's published limits, so that the engine never hangs or gets banned.

#### Acceptance Criteria

1. THE package SHALL apply a configurable timeout to every request (default 30 s, proposal; downloads: default 300 s, proposal).
2. THE package SHALL apply a configurable rate limit per source (defaults, proposal: OpenAlex 10 requests/s, Zenodo 1 request/s, Wayback 1 request/s, Software Heritage 1 request/30 s, arXiv 1 request/3 s).
3. WHEN a source answers HTTP 429 with a `Retry-After` header, given in seconds or as an HTTP date, THEN the package SHALL wait that long, up to a configurable limit (default 120 s, proposal), before the next request to that source.
4. WHILE a source's rate limit is reached the package SHALL delay the next request to that source and SHALL NOT fail the call.
5. THE package SHALL apply rate limits per process and SHALL read each source's limit from configuration, so that an operator running N workers sets each to the source's published limit divided by N; THE package SHALL NOT need a shared limiter service.

**Test:** unit - with a faked clock, a burst of calls per source is spaced by the configured limits, a limit set from configuration is applied, a `Retry-After` in seconds and one as an HTTP date both delay the next request (capped at the limit), and a timeout stub returns `unavailable` with reason `timeout`.

### R9: Exponential backoff on network errors only

**User Story:** As an operator, I want transient failures retried and real answers not retried, so that outages are ridden out without hiding "not found".

#### Acceptance Criteria

1. WHEN a request fails with a network error, a timeout, HTTP 429 or HTTP 5xx THEN the package SHALL retry it with exponential backoff and jitter (default, proposal: 1 s base, factor 2, at most 5 attempts).
2. IF a request ends in HTTP 4xx other than 429 THEN the package SHALL NOT retry it.
3. WHEN all attempts fail THEN the operation SHALL return `unavailable` with the last attempt's reason.

**Test:** unit - with a faked clock, stub sequences produce the configured number of attempts and waits; a 404 produces exactly one request.

### R10: Caching

**User Story:** As an operator, I want repeated lookups served from a cache, so that periodic pulses stay cheap and within rate limits.

#### Acceptance Criteria

1. THE package SHALL cache `ok` results of Wayback, OpenAlex and Zenodo operations for a configurable time per source (defaults, proposal: OpenAlex 24 h, Zenodo 24 h, Wayback 7 days).
2. THE package SHALL cache `not_found` results for a configurable shorter time (default 1 h, proposal).
3. THE package SHALL NOT cache `unavailable` or `invalid_input` results.
4. WHEN a cached result is served THEN it SHALL carry the provenance of the original retrieval.
5. THE cache SHALL persist across calls and process restarts in a configurable location.
6. THE package SHALL NOT cache file downloads (arXiv files, Software Heritage archives).
7. THE cache SHALL be a single SQLite file in the configured location, needing no separate service.
8. IF the cache file cannot be opened, read or written THEN the package SHALL log a warning and answer the call without the cache, never failing the call for a cache error.
9. WHEN a library caller asks for a fresh lookup THEN the package SHALL skip the cache read for that call, send the request, and store the new result under the rules of criteria 1-3.

**Test:** unit - with a faked clock, a second identical call within the TTL sends no request and returns the original provenance; an `unavailable` result is never served from the cache; a new package instance on the same cache file serves the earlier result; a cache file in an unwritable directory still gives correct answers with a logged warning; a fresh lookup after a cached `not_found` sends a request and stores the new result.

### R11: Local stdio MCP server

**User Story:** As a maintainer, I want to register the server in Kiro and Crew with one command, so that agents can query the same sources the engine uses.

#### Acceptance Criteria

1. THE server SHALL run as a local process speaking MCP over stdio, started by one console entry point declared in the package's `pyproject.toml`.
2. WHEN a client sends `initialize` followed by `tools/list` THEN the server SHALL return every tool of R3-R7 with a JSON Schema for its inputs and a one-line description.
3. THE server SHALL write logs only to stderr, never to stdout.
4. WHEN a tool returns a list THEN the server SHALL return at most a configurable number of items per call (default 50, proposal) with a cursor for the rest.
5. IF an MCP client calls a download tool with a target path outside a configurable download directory THEN the server SHALL return `invalid_input` and write nothing.

**Test:** integration - a test client starts the entry point, completes `initialize` and `tools/list`, calls one tool per source against stubs, and finds nothing but protocol messages on stdout.

### R12: Read-only and secret-free

**User Story:** As an operator, I want the server to need no secrets and change nothing in the outside world, so that any agent can be given it safely.

#### Acceptance Criteria

1. THE package SHALL work without any API key, token or password.
2. THE package SHALL send only GET requests, except the Software Heritage Vault request in R4.4, which only asks the Vault to prepare an archive.
3. THE package SHALL offer no operation that creates, edits or deletes anything at a source (for example no Wayback "Save Page Now", no Zenodo deposit).
4. THE package SHALL NOT log request headers or cookies.
5. WHERE the environment variable `SWH_API_TOKEN` is set the package SHALL send it as a bearer token to the Software Heritage API only, SHALL NOT log it, and SHALL keep working without it per criterion 1; the variable SHALL be listed with an empty placeholder in `.env.example`.

**Test:** unit - an HTTP stub records every request across the test suite and finds only GET requests plus the Vault request; a review test lists the tool names and finds no write operation; with `SWH_API_TOKEN` set only Software Heritage requests carry it and captured logs never contain it; without it every operation still works.

## Open questions

None. Every earlier question is settled: the worker imports the library (a design decision in this spec's `design.md`; R1 makes both paths equal), the Crossref, ROR, DataCite and figshare clients stay in `services/worker` (contract ownership matrix), per-process rate limits (R8.5), the optional Software Heritage token (R12.5) and the SQLite cache (R10.7) are criteria.
