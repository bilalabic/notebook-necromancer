# Design Document: necromancer-mcp

## Overview

`packages/necromancer-mcp` is one uv project (distribution `necromancer-mcp`, package `necromancer_mcp`, Python 3.12, src layout) with two entry points over one code path: a typed, synchronous library of read-only clients for the Wayback Machine, Software Heritage, Zenodo, arXiv and OpenAlex, and a local stdio MCP server that exposes each library operation as a tool with the same name (R1). The worker imports the library; Kiro, Crew and necro-scout start the server.

The package imports nothing from `services/worker` (R1.3), so it carries its own small HTTP layer (timeout, per-source rate limit, backoff with jitter, `Retry-After`) and its own SQLite cache instead of `necromancer_worker.core`. The worker-side mapping from library results to the resolver's source Protocols lives in a small worker subpackage `necromancer_worker.mcp_sources` that this spec's plan adds after the attended step that makes the package a worker dependency (Decision 2). link-pulse maps the library to its own Protocols in its own plan (W2).

## Architecture

```
packages/necromancer-mcp/
  pyproject.toml   uv.lock   README.md
  src/necromancer_mcp/
    __init__.py  py.typed
    results.py      # Ok / NotFound / Unavailable / InvalidInput, Provenance, Page
    config.py       # McpSettings from the environment
    validate.py     # DOI, arXiv ID, ORCID iD, ROR ID, URL, SWHID, cursor checks
    transport.py    # HttpPolicy, RateLimiter, Fetcher (httpx), classify_response
    cache.py        # SQLite TTL cache, result-status aware
    wayback.py  swh.py  zenodo.py  arxiv.py  openalex.py
    client.py       # Necromancer: one facade object holding the five clients
    server.py       # MCP tools (mcp SDK, stdio), paging cap, download directory check
    __main__.py     # console entry: necromancer-mcp
  tests/test_<module>.py

services/worker/src/necromancer_worker/mcp_sources/
  __init__.py      # client_from_env(env)
  resolver.py      # McpOpenAlexSource, McpArxivSource, McpZenodoSource, McpSoftwareHeritageSource, ResolverMcpSources
```

```mermaid
flowchart LR
  kiro[Kiro / Crew / scout] -->|stdio MCP| server[server.py]
  worker[necromancer_worker.mcp_sources / link_pulse.mcp_adapter] -->|import| client[client.py]
  server --> client
  client --> wb[wayback] & sh[swh] & zn[zenodo] & ax[arxiv] & oa[openalex]
  wb & sh & zn & ax & oa --> fetch[transport.Fetcher] --> cache[cache.py]
  fetch -->|httpx GET; Vault POST| ext[(external APIs)]
```

Import rules (test `test_boundaries.py`): `necromancer_mcp` imports no `necromancer_worker`, `apps`, `scripts` module (R1.3); only `server.py` and `__main__.py` import `mcp`; only `transport.py` imports `httpx`.

## Components and interfaces

### Results (`results.py`)

```python
@dataclass(frozen=True)
class Provenance:
    source: Literal["wayback", "software_heritage", "zenodo", "arxiv", "openalex"]
    request_url: str            # no credentials, no polite-pool e-mail
    retrieved_at: datetime      # tz-aware UTC
    from_cache: bool

@dataclass(frozen=True)
class Ok(Generic[T]):
    value: T
    provenance: Provenance

@dataclass(frozen=True)
class NotFound:
    source: str
    detail: str

UnavailableReason = Literal["timeout", "connection_error", "rate_limited", "http_5xx",
                            "unexpected_response"]

@dataclass(frozen=True)
class Unavailable:
    source: str
    reason: UnavailableReason
    attempts: int

@dataclass(frozen=True)
class InvalidInput:
    field: str
    detail: str

type Result[T] = Ok[T] | NotFound | Unavailable | InvalidInput

@dataclass(frozen=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    next_cursor: str | None

def to_json(result: Result[Any]) -> dict[str, JsonValue]: ...   # {"status": ..., ...} for MCP
```

`status` is always one of `ok`, `not_found`, `unavailable`, `invalid_input` (R2). Records are frozen dataclasses with tuples, so results are hashable and serialize with `dataclasses.asdict`.

### Transport (`transport.py`)

```python
@dataclass(frozen=True)
class HttpPolicy:
    timeout_s: float = 30.0
    download_timeout_s: float = 300.0
    max_attempts: int = 5
    backoff_base_s: float = 1.0
    backoff_factor: float = 2.0
    backoff_max_s: float = 120.0
    retry_after_max_s: float = 120.0

class RateLimiter:                 # per source, per process, thread-safe
    def __init__(self, min_interval_s: Mapping[str, float], clock: Callable[[], float],
                 sleep: Callable[[float], None]) -> None: ...
    def wait(self, source: str) -> None: ...
    def push_back(self, source: str, seconds: float) -> None: ...   # Retry-After

ResponseKind = Literal["ok", "not_found", "retry", "invalid", "unexpected"]

def classify_response(status: int | None, error: BaseException | None) -> ResponseKind: ...

class Fetcher:
    def __init__(self, policy: HttpPolicy, limiter: RateLimiter, *, transport: httpx.BaseTransport | None,
                 sleep: Callable[[float], None], rng: random.Random, user_agent: str,
                 now: Callable[[], datetime]) -> None: ...
    def get_json(self, source: str, url: str, params: Mapping[str, str] | None = None,
                 headers: Mapping[str, str] | None = None) -> FetchOutcome[JsonValue]: ...
    def get_text(self, source: str, url: str, params: Mapping[str, str] | None = None) -> FetchOutcome[str]: ...
    def download(self, source: str, url: str, dest: Path, max_bytes: int) -> FetchOutcome[Path]: ...
    def post_json(self, source: str, url: str) -> FetchOutcome[JsonValue]: ...   # Vault only (R12.2)
```

- `classify_response`: 2xx -> `ok`; 404 and 410 -> `not_found`; 429, 5xx, timeouts and transport errors -> `retry`; other 4xx -> `invalid` (returned as `Unavailable("unexpected_response")` by callers, never as `not_found`, R2.5); a 2xx body that fails to parse -> `unexpected`.
- Retry: `retry` kinds only, full jitter `rng.uniform(0, min(max, base * factor**attempt))`, at most `max_attempts`; a `Retry-After` header replaces the delay and pushes the source's limiter forward (R8.3, R9). `parse_retry_after(value, now) -> float | None` accepts delta-seconds (non-negative integer) and an HTTP date (`email.utils.parsedate_to_datetime`, seconds until that time, negative clamped to 0); anything else is ignored; the result is capped at `retry_after_max_s`.
- `download` streams to `dest.with_suffix(".part")`, stops and deletes the part file when `max_bytes` is exceeded (R6.4), renames on success. Downloads are never cached (R10.6).
- Only `GET` is sent, except `post_json`, which only the Software Heritage Vault cooking request uses (R12.2). No cookies are kept (`httpx.Client(cookies=None)` and a fresh cookie jar per request); request headers are never logged (R12.4).

### Cache (`cache.py`)

```python
class ResultCache:
    def __init__(self, path: Path, now: Callable[[], datetime]) -> None: ...
    def get(self, source: str, key: str) -> CachedEntry | None: ...       # status, payload JSON, provenance
    def put(self, source: str, key: str, entry: CachedEntry, ttl: timedelta) -> None: ...
    def purge_expired(self) -> int: ...

def cached_call(cache: ResultCache | None, ttls: CacheTtls, source: str, key: str,
                fn: Callable[[], Result[T]], decode: Callable[[JsonValue], T],
                encode: Callable[[T], JsonValue], *, read: bool = True) -> Result[T]: ...
```

One SQLite file (`<cache_dir>/necromancer-mcp.sqlite3`, WAL, `busy_timeout` 5000, one connection per call). `cached_call` stores `Ok` for the source's TTL (OpenAlex 24 h, Zenodo 24 h, Wayback 7 days; Software Heritage and arXiv metadata 24 h), `NotFound` for 1 h, and never `Unavailable` or `InvalidInput` (R10.1-R10.3). A hit returns the stored provenance with `from_cache = True` and the original `retrieved_at` (R10.4). With `read=False` the lookup skips `get` and still calls `put` (R10.9).

`ResultCache` catches `sqlite3.Error` and `OSError` in `get`, `put` and `purge_expired`, logs one warning per process with the exception type (never the payload), and behaves as a miss or a no-op, so a missing or unwritable cache directory never fails a call (R10.8).

### Clients

All methods validate inputs first (`validate.py`) and return `InvalidInput` without a request (R2.3).

```python
class WaybackClient:            # R3
    def closest(self, url: str, at: datetime, *, status_class: Literal["2xx"] | None = None) -> Result[WaybackSnapshot]: ...
    def snapshots(self, url: str, start: date, end: date, *, status_class: str | None = None,
                  cursor: str | None = None, limit: int = 50) -> Result[Page[WaybackSnapshot]]: ...
    def raw_url(self, snapshot: WaybackSnapshot) -> str: ...      # https://web.archive.org/web/<ts>id_/<url>

class SoftwareHeritageClient:   # R4
    def origin(self, url: str) -> Result[SwhOrigin]: ...                         # visit count
    def visits(self, url: str, *, cursor: str | None = None) -> Result[Page[SwhVisit]]: ...
    def snapshot_at(self, url: str, before: datetime | None) -> Result[SwhSnapshotRef]: ...
    def path_in_snapshot(self, url: str, path: str, before: datetime | None = None) -> Result[SwhPathHit]: ...  # R4.6
    def download_directory(self, directory_swhid: str, dest: Path) -> Result[Path]: ...

class ZenodoClient:             # R5
    def record(self, record_id_or_doi: str) -> Result[ZenodoRecord]: ...
    def search_related(self, identifier: str, *, cursor: str | None = None) -> Result[Page[ZenodoRecord]]: ...
    def iter_related(self, identifier: str) -> Iterator[Result[ZenodoRecord]]: ...

class ArxivClient:              # R6
    def metadata(self, arxiv_id: str) -> Result[ArxivEntry]: ...            # versions with dates
    def download_source(self, arxiv_id: str, dest: Path) -> Result[DownloadedFile]: ...
    def download_pdf(self, arxiv_id: str, dest: Path) -> Result[DownloadedFile]: ...

class OpenAlexClient:           # R7
    def work(self, *, doi: str | None = None, arxiv_id: str | None = None,
             openalex_id: str | None = None) -> Result[OpenAlexWork]: ...
    def author_by_orcid(self, orcid: str) -> Result[OpenAlexAuthor]: ...
    def institution_by_ror(self, ror_id: str) -> Result[OpenAlexInstitution]: ...
    def works_of_author(self, author_id: str, *, cursor: str | None = None) -> Result[Page[OpenAlexWork]]: ...
    def works_of_institution(self, institution_id: str, *, cursor: str | None = None) -> Result[Page[OpenAlexWork]]: ...
    def works_by_raw_affiliation(self, institution_id: str, text: str, *, cursor: str | None = None) -> Result[Page[OpenAlexWork]]: ...
    def works_referencing_url(self, url: str, *, cursor: str | None = None) -> Result[Page[OpenAlexWork]]: ...  # R7.7
    def iter_pages(self, first: Callable[[str | None], Result[Page[T]]]) -> Iterator[Result[T]]: ...

class Necromancer:              # facade used by the worker and the server
    def __init__(self, settings: McpSettings, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, now: Callable[[], datetime] = utc_now) -> None: ...
    wayback: WaybackClient; swh: SoftwareHeritageClient; zenodo: ZenodoClient
    arxiv: ArxivClient; openalex: OpenAlexClient
    def uncached(self) -> "Necromancer": ...   # view sharing fetcher, limiter and cache; reads skip the cache (R10.9)
    def close(self) -> None: ...
```

`uncached()` returns a second facade over the same `Fetcher`, `RateLimiter` and `ResultCache` whose clients call `cached_call(..., read=False)`, so a fresh lookup still respects rate limits and refreshes the cache. link-pulse's `force_fresh` path uses it (link-pulse R10.5). The MCP server never exposes it.

Endpoints: Wayback availability API and CDX server (`output=json`, `filter=statuscode:2..`); Software Heritage `/api/1/origin/<url>/get/`, `/visits/`, `/snapshot/<id>/`, `/revision/<id>/`, `/directory/<id>/<path>/`, Vault `/api/1/vault/flat/<swhid>/` (POST to cook, GET to poll every 10 s up to 30 min, then fetch, R4.4-R4.5); Zenodo `/api/records/<id>` and `/api/records?q=related.identifier:"<id>"`; arXiv `export.arxiv.org/api/query?id_list=` (Atom parsed with `xml.etree.ElementTree` after rejecting any `<!DOCTYPE` or `<!ENTITY` in the body) and `/e-print/<id>`, `/pdf/<id>`; OpenAlex `/works`, `/authors/orcid:<id>`, `/institutions/ror:<id>`, filters `author.id`, `institutions.id`, `raw_affiliation_strings.search`, `fulltext.search`, `cursor=*` paging, `mailto=` when configured (R7.6).

`path_in_snapshot` resolves the snapshot's default-branch revision, its root directory and then `/directory/<root>/<path>/`; any 404 on the way is `NotFound` (R4.6).

`OpenAlexWork` holds `location_urls: tuple[str, ...]` (the `landing_page_url` and `pdf_url` of `primary_location`, `best_oa_location` and every `locations[]` entry, deduplicated, nulls dropped), `open_access_pdf_url` (`best_oa_location.pdf_url`) and `abstract: str | None` (rebuilt from `abstract_inverted_index` by placing each word at its positions). OpenAlex's `referenced_works` holds work IDs, not URLs, so it is not used (R7.1). `works_referencing_url` sends `filter=fulltext.search:<url>` and keeps only works whose `https://doi.org/<doi>` landing URL, `location_urls` or `abstract` contain the URL's host and path (case-insensitive host, trailing slash and `.git` ignored), so false positives are dropped (R7.7).

### Settings (`config.py`)

| Variable | Default | Use |
| --- | --- | --- |
| `NECRO_MCP_CACHE_DIR` | `.cache/necromancer` (relative to the working directory; the worker image sets `/var/cache/necromancer-mcp`, owned by its non-root user) | SQLite cache location (R10.5, R10.8) |
| `NECRO_MCP_DOWNLOAD_DIR` | `.data/necromancer-mcp/downloads` | the only directory MCP download tools may write to (R11.5) |
| `NECRO_MCP_CONTACT_EMAIL` | empty | OpenAlex polite pool and User-Agent contact (R7.6) |
| `NECRO_MCP_TIMEOUT_S`, `NECRO_MCP_DOWNLOAD_TIMEOUT_S` | 30, 300 | R8.1 |
| `NECRO_MCP_RATE_<SOURCE>_PER_S` (`OPENALEX` 10, `ZENODO` 1, `WAYBACK` 1, `SWH` 0.0333, `ARXIV` 0.3333) | as listed | R8.2, R8.5 |
| `NECRO_MCP_MAX_DOWNLOAD_MB` | 100 | R6.4 |
| `NECRO_MCP_PAGE_LIMIT` | 50 | R11.4 |
| `SWH_API_TOKEN` | empty | optional bearer token for Software Heritage only (R12.5) |

The attended step 1 adds every variable to `.env.example` with an empty value. The token is held in a `_Secret` wrapper whose `repr`/`str` is `***` and is sent only to `archive.softwareheritage.org` (R12.5).

### MCP server (`server.py`, `__main__.py`)

```python
def build_server(client: Necromancer, settings: McpSettings) -> FastMCP: ...
def main(argv: Sequence[str] | None = None) -> int: ...     # console script "necromancer-mcp"
```

- Uses the `mcp` SDK's `FastMCP` with the stdio transport. One tool per library operation, same name joined by an underscore (`wayback_closest`, `swh_path_in_snapshot`, `openalex_works_of_author`, ...), input schema from the typed signature, one-line description (R11.2). Each tool calls the library and returns `to_json(result)` (R1.2).
- List tools return at most `NECRO_MCP_PAGE_LIMIT` items plus `next_cursor` (R11.4).
- Download tools take a relative target name; the resolved path must stay under `NECRO_MCP_DOWNLOAD_DIR` (checked with `Path.resolve()` and `is_relative_to`), otherwise `InvalidInput` and nothing is written (R11.5).
- `logging` is configured to stderr before the server starts; nothing but protocol messages reaches stdout (R11.3).
- No tool writes to a source (no Save Page Now, no deposit, R12.3).

### Worker adapter (`necromancer_worker.mcp_sources.resolver`)

```python
class McpOpenAlexSource:          # implements resolver.sources.OpenAlexSource
    def __init__(self, client: necromancer_mcp.OpenAlexClient) -> None: ...
class McpArxivSource: ...         # resolver.sources.ArxivSource
class McpZenodoSource: ...        # resolver.sources.ZenodoSource
class McpSoftwareHeritageSource: ...  # resolver.sources.SoftwareHeritageSource

def to_lookup(result: necromancer_mcp.Result[T], convert: Callable[[T], U], service: str) -> resolver.sources.Lookup[U]: ...

@dataclass(frozen=True)
class ResolverMcpSources:          # the four sources resolver's ResolverDeps takes
    openalex: resolver.sources.OpenAlexSource
    arxiv: resolver.sources.ArxivSource
    zenodo: resolver.sources.ZenodoSource
    software_heritage: resolver.sources.SoftwareHeritageSource

def resolver_sources(client: necromancer_mcp.Necromancer) -> ResolverMcpSources: ...
def client_from_env(env: Mapping[str, str]) -> necromancer_mcp.Necromancer: ...   # Necromancer(McpSettings.from_env(env))
```

`client_from_env` (in `mcp_sources/__init__.py`) is the one place a worker process builds the facade. scheduler-events' resolver wiring and link-pulse's wiring call it, so neither imports `necromancer_mcp`; the only worker modules that import the package are `mcp_sources.*` and `link_pulse.mcp_adapter` (test `test_mcp_sources_boundaries.py`).

`Ok` maps to the resolver record (field by field, only the fields resolver's dataclasses define), `NotFound` to `NotFound(service)`, `Unavailable` and `InvalidInput` to `SourceUnavailable(service, reason)` (an `InvalidInput` from the library is a resolver bug, logged at error level and never reported as "not found"). Iterating methods (`works_of_author`, ...) read every page with `iter_pages` and return `SourceUnavailable` if any page is unavailable. scheduler-events' wiring builds these from `resolver_sources(client_from_env(env))`.

## Data model

No database tables and no migration. On disk: the SQLite cache file and the MCP download directory, both from settings.

## Error handling

| Situation | Result |
| --- | --- |
| Malformed input | `InvalidInput(field, detail)`, no request |
| 404 / 410, empty availability answer, empty CDX list | `NotFound` |
| Timeout, connection error, 429, 5xx after the retry budget | `Unavailable(reason, attempts)` |
| Other 4xx, unparsable 2xx body, DOCTYPE in arXiv XML | `Unavailable("unexpected_response")` |
| Download over the size limit | `Unavailable("unexpected_response")`, partial file deleted |
| Vault not ready within the limit | `Unavailable("timeout")` |

Nothing is raised to callers for external failures; programming errors (wrong types) raise normally.

## Testing strategy

- Unit tests with `httpx.MockTransport` and recorded, synthetic JSON/XML bodies; a fake `sleep` and clock record every wait.
- Property-based (Hypothesis): `classify_response` and the status mapping over generated status codes, exceptions and bodies never give `not_found` for a failure (R2); one call of every client operation against a `MockTransport` that answers with a generated failure (timeout, transport error, 429, 5xx, other 4xx, unparsable 2xx) returns `unavailable` and never `not_found` (R2.2, R2.5, `test_no_false_not_found.py`); `parse_retry_after` over generated seconds and HTTP dates (R8.3); input validators accept generated valid identifiers and reject mutations (R2.3); rate limiter spacing for generated call bursts (R8); cache never stores `Unavailable` (R10.3).
- Server: an in-process MCP client over stdio pipes (`mcp` SDK client session) runs `initialize`, `tools/list` and one tool per source against a mock transport and checks that stdout carried only JSON-RPC frames (R11).
- Static tests: import graph (R1.3), the set of HTTP methods recorded across the suite (R12.2), tool names contain no write verbs (R12.3).
- Worker adapter tests live in `services/worker/tests/test_mcp_sources_resolver.py` and use the library with a mock transport.
- Each test docstring names its requirement: `Covers necromancer-mcp R<n>.`

## Decisions

1. **Library first, server as a thin wrapper; the worker imports the library.** Alternatives: the worker calls the MCP server over stdio. Reason: no extra process per worker, normal typed calls and errors, and R1 makes both paths run the same function. (Resolves the requirements' former open question.)
2. **Worker-side mapping in a new subpackage `necromancer_worker.mcp_sources`.** Alternatives: the library returns the resolver's dataclasses (impossible without importing the worker, R1.3); the mapping inside `resolver` (fixed spec) or inside `scheduler` (planned in parallel, would collide). Reason: one small owned module per consumer; link-pulse adds its own mapping in `link_pulse.mcp_adapter`.
3. **Path dependency from the worker, pinned.** `services/worker/pyproject.toml` declares `necromancer-mcp==0.1.0` (exact pin, as tech.md and worker-foundation's pinned-dependency test require) with `[tool.uv.sources] necromancer-mcp = { path = "../../packages/necromancer-mcp" }` (non-editable), and `uv.lock` records it. The package's own `httpx` pin equals the version in `services/worker/uv.lock`, so the worker resolves one `httpx`. The worker image's build context is `services/worker`, so the attended step also adds `additional_contexts: { necromancer_mcp: ./packages/necromancer-mcp }` to every compose service built from the worker image, one `COPY --from=necromancer_mcp` line to `services/worker/Dockerfile` before `uv sync --locked` (target path chosen so the lock's relative path resolves inside the image), `packages/necromancer-mcp/.dockerignore` (`.venv`, `.cache`, `.data`, `tests`, `__pycache__`), a writable `/var/cache/necromancer-mcp` owned by the image's non-root user with `ENV NECRO_MCP_CACHE_DIR=/var/cache/necromancer-mcp`, and makes the docker-marked build in `services/worker/tests/test_core_image.py` pass `--build-context necromancer_mcp=packages/necromancer-mcp`. Alternatives: publish to PyPI (public release of a hackathon package for an internal dependency), vendoring (two copies). Reason: one source of truth, locked, works on both platforms.
4. **Own transport instead of `core.http`.** Required by R1.3; the policy values match `core.http` so behaviour is the same.
5. **`fulltext.search` for `works_referencing_url`.** The resolver's `github_code_owner` rule needs works that mention a repository; OpenAlex has no URL index, and its full-text filter is the only server-side option. The full text itself is not returned, so the client keeps only works whose DOI landing URL, location URLs or rebuilt abstract contain the URL. False positives are dropped; a work that mentions the repository only in its body text is a miss and leads to `author_not_matched`, which is the honest result.

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | `client.py`, `server.py`, boundaries | `test_server.py`, `test_server_stdio.py`, `test_boundaries.py` |
| R2 | `results.py`, `transport.classify_response`, `validate.py`, every client | `test_transport_classify.py` (Hypothesis), `test_validate.py` (Hypothesis), `test_no_false_not_found.py` (Hypothesis) |
| R3 | `wayback.py` | `test_wayback.py` |
| R4 | `swh.py` | `test_swh.py`, `test_swh_vault.py` |
| R5 | `zenodo.py` | `test_zenodo.py` |
| R6 | `arxiv.py`, `transport.download` | `test_arxiv.py` |
| R7 | `openalex.py` | `test_openalex.py`, `test_openalex_search.py` |
| R8 | `transport.RateLimiter`, `HttpPolicy`, `config.py` | `test_transport_limits.py` (Hypothesis) |
| R9 | `transport.Fetcher` | `test_transport_retry.py` |
| R10 | `cache.py`, `Necromancer.uncached`, `transport.download` | `test_cache.py`, `test_arxiv_download.py`, `test_client.py` |
| R11 | `server.py`, `__main__.py` | `test_server.py`, `test_server_stdio.py` |
| R12 | `transport.py`, `config.py`, `server.py` | `test_read_only.py`, `test_secrets.py` |
| Worker mapping (W2) | `necromancer_worker.mcp_sources` (`client_from_env`, `resolver`) | `services/worker/tests/test_mcp_sources_resolver.py`, `test_mcp_sources_boundaries.py` |
