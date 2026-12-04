# Design Document: link-pulse

## Overview

link-pulse checks every link of a paper, classifies it as `alive`, `dead`, `recovered` or `could_not_check`, searches the archives for dead links, records one `link_checks` row per artifact and run with history and transitions, and exposes the same logic to code-pulse as an implementation of `code_pulse.ports.LinkChecker` (W2). It is deterministic code: no model call, no page-text heuristics (R11).

Package: `services/worker/src/necromancer_worker/link_pulse/`. It imports `core`, `code_pulse.types` and `code_pulse.ports` (only in the code-pulse adapter), `necromancer_mcp` (only in the archive adapter), and `scheduler.registry` and `mcp_sources` (only in `wiring.py`). The `link_check` stage runs in the `general` pool as database role `necro_link_pulse`. The repairer pool also holds the `necro_link_pulse` DSN, because repair-loop calls the check-and-recover function through the registered link checker (scheduler-events pool table). link-pulse plugs into the engine through `link_pulse/wiring.py` and keeps its Postgres adapters in `link_pulse/adapters.py` (X1).

## Architecture

| Module | Responsibility | Requirements |
| --- | --- | --- |
| `types.py` | `LinkState`, `Reason`, `SourceName`, `SourceStatus`, `OverallRecovery`, `Transition`, `LinkArtifact`, `Hop`, `ProbeResult`, `RecoveryResult`, `CheckResult` | all |
| `config.py` | `LinkPulseSettings.from_env` | R2.1, R3, R12 |
| `classify.py` | Pure: hop chain -> state and reason | R2 |
| `addresses.py` | Pure: is an IP address global; host resolution result -> allowed or `blocked_address` | R12.7 |
| `probe.py` | HTTP probing: HEAD then GET confirmation, manual redirects, address guard and pinning per hop, body cap, retries, per-host rate limit, DNS check | R2, R3, R12.1-R12.4, R12.7 |
| `special.py` | GitHub repository lookup and DOI resolution rules | R2.6, R2.7 |
| `sources.py` | Archive Protocols and result types; `fakes.py` implements them | R4, R5 |
| `figshare.py` | figshare client on `core.http` | R4, R12.5 |
| `mcp_adapter.py` | necromancer-mcp library -> Wayback, Zenodo, Software Heritage Protocols | R4, R5 (W2) |
| `applicability.py` | Pure: applicable sources per link kind; overall status; `lost` | R6 |
| `matching.py` | Pure: Zenodo and figshare record matching and rejected candidates | R4.3, R4.4, R4.7 |
| `recovery.py` | Recovery search in order, stop at the first match | R4, R5, R6.1-R6.3 |
| `history.py` | Pure: reference state and transition | R8 |
| `store.py` | `LinkCheckStore` Protocol and in-memory store | R1.2, R8.1, R9.2, R10, R13 |
| `findings.py` | Cards in reports' `CARD_SCHEMA` shape; `FindingSink` Protocol and fake | R7 |
| `checker.py` | `check_and_recover(...)`: the one library function | R1.3, R6.3, R9, R10 |
| `artifacts.py` | `ArtifactReader` Protocol and in-memory fake | R1.1, R4.3 |
| `adapters.py` | `PgLinkCheckStore`, `PgArtifactReader` (incl. known checksums from `engine.downloads`), `RegistryFindingSink` | R1.1, R1.2, R4.3, R7, R10, R13 |
| `stage.py` | `make_run_link_check(deps)` -> `run_link_check(ctx)` | R1, R10.4 |
| `code_pulse_port.py` | `LinkPulseChecker` implementing `code_pulse.ports.LinkChecker` | R10.2 (W2) |
| `cleanup.py` | Cleanup participant `link_pulse` | R13 |
| `wiring.py` | `wire(registry, env)` for scheduler-events | X1 |
| `__main__.py` | `core.stage.run_cli("link_check", make_run_link_check(build_deps(env)))` | DC8 |

```mermaid
flowchart LR
  stage[stage.run_link_check] --> checker
  cp[code-pulse / repair-loop via LinkPulseChecker] --> checker[checker.check_and_recover]
  checker --> store[(engine.link_checks)]
  checker --> probe[probe + addresses + classify + special]
  checker -->|dead| recovery
  recovery --> app[applicability] & match[matching]
  recovery --> wb[Wayback] & zn[Zenodo] & fs[figshare] & sh[Software Heritage]
  checker --> history
  checker --> sink["registry.get_finding_sink(DbRole.LINK_PULSE) -> findings"]
```

## Components and interfaces

### Types

```python
class LinkState(StrEnum): ALIVE, DEAD, RECOVERED, COULD_NOT_CHECK
class SourceName(StrEnum): WAYBACK, ZENODO, FIGSHARE, SOFTWARE_HERITAGE
class SourceStatus(StrEnum): FOUND, NOT_FOUND, COULD_NOT_CHECK
class OverallRecovery(StrEnum): FOUND, NOT_FOUND, COULD_NOT_CHECK, NO_ARCHIVE_SOURCE
class Transition(StrEnum): DIED, CAME_BACK, NOT_CHECKED, FIRST_CHECK, UNCHANGED

@dataclass(frozen=True)
class LinkArtifact:
    artifact_id: str; paper_id: str; kind: str        # code | data | supplementary | notebook
    source: str                                        # github | zenodo | kaggle | colab | code | other
    url: str; normalized_url: str; repo_path: str | None
    paper_doi: str | None; paper_arxiv_id: str | None; publication_date: date | None
    file_name: str | None      # last path segment of url, percent-decoded; None when empty
    checksum: str | None       # sha256 from engine.downloads when every recorded download agrees

@dataclass(frozen=True)
class Hop:
    url: str; method: str; status: int | None; error: str | None; address: str | None

@dataclass(frozen=True)
class CheckResult:
    state: LinkState; reason: str; hops: tuple[Hop, ...]; final_url: str | None
    per_source: Mapping[SourceName, SourceStatus]; overall: OverallRecovery | None
    unavailable_sources: tuple[SourceName, ...]; lost: bool
    new_address: str | None; recovery_source: SourceName | None; recovery_ref: str | None
    evidence: Mapping[str, JsonValue]; rejected_candidates: tuple[Mapping[str, JsonValue], ...]
    reference_state: LinkState | None; transition: Transition
    checked_at: datetime; duration_ms: int
```

`LinkArtifact` carries no confidential flag. Confidential deletion keys on the cleanup target that scheduler-events hands over (R13), so a row written before a paper was marked confidential is still deleted.

### Classification and probing

```python
def classify(hops: Sequence[Hop], redirect_limit: int) -> tuple[LinkState, str]: ...
```

| Last hop | State | Reason |
| --- | --- | --- |
| 2xx within the redirect limit | `alive` | `http_2xx` |
| 404, 410 (on GET; a HEAD 404/410 is always confirmed by GET first) | `dead` | `http_404`, `http_410` |
| DNS NXDOMAIN (`EAI_NONAME` only) | `dead` | `dns_nxdomain` |
| 401, 403 | `could_not_check` | `access_denied` |
| A resolved address that is not global | `could_not_check` | `blocked_address` |
| 429, 5xx, timeout, TLS error, connection error (incl. `EAI_NODATA` and other lookup failures), redirect limit exceeded, any other status | `could_not_check` | `http_429`, `http_5xx`, `timeout`, `tls_error`, `connection_error`, `redirect_limit`, `http_other` |

`dead` is produced nowhere else (R2.8); the GitHub and DOI rules in `special.py` produce `dead` only for a GitHub API 404 and a `doi.org` 404 (R2.6, R2.7).

```python
class DnsResolver(Protocol):
    def resolve(self, host: str) -> Sequence[IPAddress] | NxDomain | LookupFailed: ...

def is_global(address: IPAddress) -> bool: ...       # addresses.py; IPv4-mapped IPv6 unwrapped first

class LinkProbe:
    def __init__(self, settings: LinkPulseSettings, *, transport: httpx.BaseTransport | None,
                 dns: DnsResolver, clock: Clock, sleep: Callable[[float], None]) -> None: ...
    def probe(self, url: str) -> ProbeResult: ...     # hops, state, reason
```

- `probe.py` uses `httpx.Client(follow_redirects=False, cookies=None)` directly (Decision 1). Per hop: per-host minimum interval (default 1 s, R12.2), timeout (default 20 s, R12.1), `User-Agent: NotebookNecromancer/<version> (+<repo URL>; <contact>)`, no credentials and no cookies (R12.3). Only `HEAD` and `GET` are sent.
- Address guard and pinning on every hop, including each redirect target (R12.7, Decision 4): the host is resolved through `DnsResolver`. `NxDomain` is `dns_nxdomain`; `LookupFailed` is `connection_error`. If any resolved address fails `is_global` (loopback, RFC 1918, RFC 4193, link-local including `169.254.169.254`, multicast, reserved, unspecified, shared `100.64.0.0/10`), the hop is not sent and the link is `could_not_check` / `blocked_address`. Otherwise the request goes to the first checked address as an IP-literal URL, with the original host in the `Host` header and as the TLS server name (`extensions={"sni_hostname": host}`), so the certificate is still verified against the host name and no second resolution can swap the address. IP-literal URLs in paper links go through the same check.
- `HEAD` first; 405, 501, 404 or 410 -> the same hop once more with `GET` (R2.5). `GET` streams and reads at most 64 KiB, then closes (R12.4).
- Redirects followed manually up to 10 (R2.1); `Location` resolved against the current URL.
- `SocketDnsResolver` uses `socket.getaddrinfo`: `EAI_NONAME` -> `NxDomain`; `EAI_NODATA`, `EAI_AGAIN` and every other error -> `LookupFailed` (R2.8).
- Retries inside a check: timeout, connection error, 429 and 5xx, up to 3 attempts with 2 s base and factor 2; a `Retry-After` of at most 60 s replaces the wait; 2xx, 401, 403, 404, 410, NXDOMAIN and `blocked_address` are never retried (R3). The last attempt decides the state (R3.3).
- No result is cached between runs (R12.6).

`special.py`: GitHub repository URLs (`https://github.com/<owner>/<repo>`) are checked with `GET https://api.github.com/repos/<owner>/<repo>` through `core.http` (optional `GITHUB_TOKEN`, sent only to `api.github.com`): 200 (archived or not) -> `alive`, 404 -> `dead`, other failures -> `could_not_check` (R2.6). DOIs (`https://doi.org/...` or bare) are probed at `https://doi.org/<doi>` with `LinkProbe`, so an unregistered DOI's 404 is `dead` after the GET confirmation (R2.7).

### Archive sources

```python
@dataclass(frozen=True)
class Found(Generic[T]): value: T
@dataclass(frozen=True)
class Missing: pass
@dataclass(frozen=True)
class ArchiveUnavailable: source: SourceName; reason: str
type ArchiveLookup[T] = Found[T] | Missing | ArchiveUnavailable

class WaybackSource(Protocol):
    def closest_2xx(self, url: str, at: datetime, *, fresh: bool) -> ArchiveLookup[WaybackHit]: ...
class ZenodoRecords(Protocol):
    def records_with_identifier(self, identifier: str, *, fresh: bool) -> ArchiveLookup[list[ArchiveRecord]]: ...
class FigshareRecords(Protocol):
    def records_with_identifier(self, identifier: str, *, fresh: bool) -> ArchiveLookup[list[ArchiveRecord]]: ...
class SoftwareHeritageLinks(Protocol):
    def origin(self, url: str, *, fresh: bool) -> ArchiveLookup[SwhOriginHit]: ...          # latest snapshot SWHID, visit date
    def path(self, origin_url: str, path: str, *, fresh: bool) -> ArchiveLookup[SwhPathHit]: ...  # content + snapshot SWHID, raw URL

@dataclass(frozen=True)
class ArchiveRecord:
    source: SourceName; record_id: str; doi: str | None; landing_url: str
    version_date: date | None                  # Zenodo metadata.publication_date, figshare published_date
    related_identifiers: tuple[str, ...]; files: tuple[ArchiveFile, ...]   # name, checksum (algo, hex), download url
```

`fresh=True` is passed on a `force_fresh` check so cached archive answers are bypassed (R10.5).

`mcp_adapter.py` implements `WaybackSource`, `ZenodoRecords` and `SoftwareHeritageLinks` over the `necromancer_mcp.Necromancer` instance it is given (`wayback.closest(..., status_class="2xx")`, `zenodo.iter_related`, `swh.origin` + `swh.snapshot_at`, `swh.path_in_snapshot`, with the facade's cache-bypass flag for `fresh`); `Ok` -> `Found`, `NotFound` -> `Missing`, `Unavailable`/`InvalidInput` -> `ArchiveUnavailable`. `figshare.py` implements `FigshareRecords` over the figshare API (`POST https://api.figshare.com/v2/articles/search` with `{"resource_doi": "<doi>"}` for DOIs and `{"search_for": "\"<identifier>\""}` for URLs and arXiv IDs, then `GET /v2/articles/<id>` for related identifiers, files, checksums and `published_date`; matching stays exact in `matching.py`) on `core.http` with timeout 30 s, 1 request/s, backoff on network errors and a 24 h cache of record lookups, skipped when `fresh` (R12.5). figshare search uses `POST`; it is an archive lookup, not a link check, so R12.3's HEAD/GET rule (which covers link requests) is kept.

### Applicability, matching and recovery

```python
def applicable_sources(artifact: LinkArtifact) -> tuple[SourceName, ...]: ...      # R6.7, in search order
def overall_status(applicable: Sequence[SourceName], per_source: Mapping[SourceName, SourceStatus]) -> OverallRecovery: ...
def is_lost(state: LinkState, overall: OverallRecovery | None) -> bool: ...
def match_record(record: ArchiveRecord, artifact: LinkArtifact) -> Match | Rejected | NotCandidate: ...
def best_match(records: Sequence[ArchiveRecord], artifact: LinkArtifact) -> Match | None: ...
def recover(artifact: LinkArtifact, sources: ArchiveSources, now: datetime, *, fresh: bool) -> RecoveryResult: ...
```

| Link | Applicable sources, in order |
| --- | --- |
| `data`, `supplementary` | Wayback, Zenodo, figshare, plus Software Heritage when the host is `github.com`, `raw.githubusercontent.com`, `gitlab.com` or `bitbucket.org` |
| `code` on a code host | Software Heritage |
| `code` elsewhere | Wayback |
| `notebook` with source `github`, or a Colab URL pointing to GitHub | Software Heritage |
| `notebook` with source `kaggle`, or a Drive-hosted Colab notebook | none (`no_archive_source`) |

- Wayback: exact URL, 2xx archived status, closest to the paper's publication date (start of day UTC; now when unknown) (R4.2). New address = the raw snapshot URL `https://web.archive.org/web/<timestamp>id_/<url>`; recovery reference = the timestamp.
- Zenodo and figshare (R4.3, R4.4, R4.7, X12), `match_record`:
  - the original URL is a related identifier -> `Match(kind="url")`;
  - the paper's DOI or arXiv ID is a related identifier and a file's SHA-256 (or the algorithm the record states, compared only when the artifact checksum uses the same one) equals `artifact.checksum` -> `Match(kind="checksum")`;
  - the paper identifier is present, `artifact.checksum` is `None`, a file name equals `artifact.file_name`, and `record.version_date` is known and on or before `artifact.publication_date` -> `Match(kind="name_only")`, evidence `match: name_only`;
  - the paper identifier is present otherwise (no file match, name match dated after publication, unknown dates, or a checksum that differs) -> `Rejected` with record ID, version date and file list as evidence; that source gives `not_found`;
  - anything else -> `NotCandidate` (title or keyword similarity never counts).
  `best_match` over all records of a source prefers `url`, then `checksum`, then `name_only`, and within a kind the record with the oldest version date, then the smallest record ID, so the choice is deterministic (R9). New address = the matched file's download URL; recovery reference = the record ID.
- Software Heritage for data on a code host and GitHub notebooks: origin = `https://<host>/<owner>/<repo>`, path from the URL (`blob/<ref>/<path>` or `raw` form); match only when the path exists in an archived snapshot (R4.8, R5.4). New address = the raw-content URL `https://archive.softwareheritage.org/api/1/content/sha1_git:<hash>/raw/`, which code-pulse's HTTP data fetch can download; recovery reference = the content SWHID; the snapshot SWHID goes into the evidence. For code links: origin with at least one visit -> new address = the origin URL, recovery reference = the latest snapshot SWHID, visit date in the evidence (R5.1-R5.3).
- `recover` searches in order and stops at the first match; it records one status per searched source, the unavailable sources and the overall status (R6.1, R6.2, R6.5). `overall_status`: `found` if any source found; `no_archive_source` for an empty applicable set; `not_found` only if every applicable source answered `not_found`; otherwise `could_not_check`. `is_lost` is true only for `dead` with `not_found` or `no_archive_source` (R6.6). `alive` and `could_not_check` links are never searched (R6.3).

### History

```python
def reference_state(previous: Sequence[LinkState]) -> LinkState | None: ...   # newest non-could_not_check
def transition(reference: LinkState | None, new: LinkState) -> Transition: ...
```

`died`: `alive` -> `dead`/`recovered`, `recovered` -> `dead`; `came_back`: `dead` -> `recovered`/`alive`; `not_checked`: new `could_not_check`; else `first_check` (no reference) or `unchanged` (R8.2-R8.6). Earlier runs' rows are never changed (R8.1).

### Store

```python
class LinkCheckStore(Protocol):
    def row(self, run_id: str, artifact_id: str) -> StoredCheck | None: ...       # CheckResult + row id
    def row_by_url(self, run_id: str, normalized_url: str) -> StoredCheck | None: ...
    def previous_states(self, artifact_id: str, before_run: str) -> Sequence[LinkState]: ...  # newest first
    def latest(self, artifact_id: str) -> CheckResult | None: ...
    def put(self, run_id: str, artifact: LinkArtifact, result: CheckResult, *, replace: bool) -> StoredCheck: ...
    def counts(self, run_id: str) -> Mapping[LinkState, int]: ...
    def delete_run(self, run_id: str) -> int: ...

class LostRowImmutable(Exception): ...
```

`put` inserts with `ON CONFLICT (run_id, artifact_id) DO NOTHING`, or, with `replace=True` (forced fresh check only), updates that run's row (R9.2, R10.5). Both stores raise `LostRowImmutable` for a replace of a row whose `lost` is true; the Postgres table also rejects it with a trigger (R10.6).

### The library function

```python
def check_and_recover(artifact: LinkArtifact, run_id: str, deps: CheckerDeps, *,
                      force_fresh: bool = False) -> CheckResult: ...
```

1. The run's row for this artifact with `lost = true` is returned as is, with or without `force_fresh` (R10.6). Without `force_fresh`, any stored row for the artifact is returned as is (R10.3); else a row of the same run with the same normalized URL is copied to this artifact without requests (R1.3).
2. Probe (`special.py` for GitHub repos and DOIs, `probe.py` otherwise) and classify.
3. `dead` -> `recover(..., fresh=force_fresh)`; set `lost`. Other states never reach `recover` (R6.3).
4. Reference state and transition from `previous_states`.
5. Store (`replace=force_fresh`), then build the card (`findings.card_for`) and hand it to `deps.finding_sink()` with the stored row ID.

`CheckerDeps.finding_sink` is a callable resolved at call time, because reports registers the sink after link-pulse is wired. When it returns `None`, `check_and_recover` raises `FindingSinkMissing`; the stage turns that into `failed` + `infrastructure` with detail `finding_sink_missing` (cards are never dropped silently).

`run_link_check(ctx)` reads the paper's artifacts of kinds `code`, `data`, `supplementary`, `notebook` through `ArtifactReader`, skips artifacts that already have a row for the run (resume, R1.5), calls `check_and_recover` for each and returns `StageResult("completed", details={"counts": {...}})` (R1.4); it never sets an outcome (R1.6). A store, reader, sink or database failure returns `failed` + `infrastructure`; link states themselves are never stage failures.

`LinkPulseChecker` (in `code_pulse_port.py`) implements `code_pulse.ports.LinkChecker`: it maps `code_pulse.types.Artifact` to `LinkArtifact` (reading the paper's identifiers, publication date and the known checksum through `ArtifactReader`), calls `check_and_recover`, and maps `CheckResult` to `code_pulse.types.LinkResult(state, overall_recovery, lost, address, recovery_source, recovery_ref)` with `address = new_address or url`; `latest(artifact)` maps `store.latest` (R10.1, R10.2, X11).

### Findings

`findings.card_for(artifact, result, row_id, run_id) -> Card | None` returns a mapping with exactly the `CARD_SCHEMA` keys reports defines (X2):

| Key | Value |
| --- | --- |
| `what_broke` | "Link dead", "Link recovered from <source>" or "Link could not be checked", with the kind and the original URL |
| `why` | the reason in words; for `could_not_check` the failing host or service, never the word "dead" (R7.2); for `dead` with recovery `could_not_check` the sentence that the archive search could not be completed and the unavailable sources (R7.3) |
| `evidence` | `excerpt`: one line per hop (method, URL, status or error) and the per-source recovery statuses; `log_location`: `link_checks/<row id>` |
| `before` | the original URL |
| `after` | the new address when `recovered`, else `null` |
| `fix_status` | `null` (no fix was tried in the sandbox) |
| `class` | `plumbing` |
| `priority` | `high` when `lost`, else `low` (reports R3.6) |
| `stage` | `link_check` |
| `run_id` | the run |

`alive` links get no card. `FindingSink` here is the Protocol `add_finding(run_id, card) -> None`, which reports' production sink implements (registered through `registry.finding_sink(factory)` and resolved per call with `registry.get_finding_sink(DbRole.LINK_PULSE)`, treating `RegistryError` as no sink). The test checks the key set against a copy of the listed keys and, when `necromancer_worker.reports.findings` is importable, against `validate_card` (R7).

### Adapters

`adapters.py` holds the Postgres implementations of link-pulse's own ports, all as `necro_link_pulse` with parameterized SQL:
- `PgLinkCheckStore` over `engine.link_checks`.
- `PgArtifactReader` over `public.papers` and `public.artifacts` (resolver grants select) and `engine.downloads` (code-pulse grants select, X10): `checksum` is the single distinct non-null `sha256` of the artifact's downloads, else `None`.
- `RegistryFindingSink(registry)`: calls `registry.get_finding_sink(DbRole.LINK_PULSE)` on every call and treats `RegistryError` as `None` (no sink).

### Cleanup

```python
def make_participant(store: LinkCheckStore) -> Callable[[CleanupTarget], CleanupResult]: ...
```

The participant deletes every `link_checks` row of `target.run_id` when `target.confidential` is true (the run's flag, `runs.confidential`) and returns the deleted count; for a non-confidential target it deletes nothing and returns a result with zero rows and note `not_confidential` (R13.3). It never consults a per-row value. A database error propagates, so scheduler-events keeps the phase pending and retries (R13).

### Wiring

```python
def build_deps(env: Mapping[str, str], registry: Registry | None) -> CheckerDeps: ...
def wire(registry: Registry, env: Mapping[str, str]) -> None: ...
```

`build_deps` creates `LinkProbe` with `SocketDnsResolver`, a `core.http` client, the `mcp_adapter` sources over `necromancer_worker.mcp_sources.client_from_env(env)`, `FigshareClient`, `PgLinkCheckStore`, `PgArtifactReader` and `RegistryFindingSink`. `wire` registers `make_run_link_check(deps)` for stage `link_check` in pool `general`, the `LinkPulseChecker` factory as `registry.link_checker`, and `make_participant(...)` as cleanup participant `link_pulse` in pool `general`. `__main__.py` builds the deps with `registry=None` (the CLI finding sink is reports' sink when importable, else the CLI fails with `finding_sink_missing`) and calls `core.stage.run_cli("link_check", make_run_link_check(deps))`.

### Settings

`LINK_PULSE_TIMEOUT_S` 20, `LINK_PULSE_HOST_INTERVAL_S` 1, `LINK_PULSE_REDIRECT_LIMIT` 10, `LINK_PULSE_RETRY_ATTEMPTS` 3, `LINK_PULSE_RETRY_BASE_S` 2, `LINK_PULSE_RETRY_AFTER_MAX_S` 60, `LINK_PULSE_BODY_MAX_BYTES` 65536, `LINK_PULSE_CONTACT` (empty), `LINK_PULSE_FIGSHARE_TIMEOUT_S` 30, `LINK_PULSE_FIGSHARE_PER_S` 1, `LINK_PULSE_FIGSHARE_CACHE_H` 24; `GITHUB_TOKEN` (optional, already used by the resolver). The variables must be in `.env.example`; tasks step 2 lists them for the human because night steps do not edit `.env.example`.

## Data model

`supabase/migrations/20261204200000_link-pulse_link_checks.sql` (owner link-pulse; it references only worker-foundation's roles and schema, so it does not depend on the order of other specs' migrations):

| Column | Type |
| --- | --- |
| `id` | `uuid pk default gen_random_uuid()` |
| `run_id`, `artifact_id`, `paper_id` | `uuid not null` (no foreign keys across specs) |
| `url`, `normalized_url` | `text not null` |
| `kind`, `source` | `text not null` |
| `state` | `text check in (alive, dead, recovered, could_not_check)` |
| `reason` | `text not null` |
| `hops` | `jsonb not null` |
| `final_url` | `text` |
| `checked_at` | `timestamptz not null` |
| `duration_ms` | `int` |
| `per_source` | `jsonb` (source -> found / not_found / could_not_check) |
| `overall_recovery` | `text check in (found, not_found, could_not_check, no_archive_source)` |
| `unavailable_sources` | `text[] not null default '{}'` |
| `lost` | `boolean not null default false` |
| `new_address`, `recovery_source`, `recovery_ref` | `text` |
| `evidence`, `rejected_candidates` | `jsonb` |
| `reference_state` | `text` |
| `transition` | `text check in (died, came_back, not_checked, first_check, unchanged)` |

Table `engine.link_checks`; unique (`run_id`, `artifact_id`); index (`artifact_id`, `checked_at desc`); index (`run_id`, `normalized_url`); check (`lost` implies `state = 'dead'`). Trigger `link_checks_lost_immutable` (`BEFORE UPDATE`, function `engine.link_checks_lost_immutable()`) raises when `OLD.lost` is true (R10.6, X12); `revoke execute on function engine.link_checks_lost_immutable() from public, anon, authenticated` (X10). Grants: `necro_link_pulse` select, insert, update, delete; select to `necro_code_pulse`, `necro_scheduler`, `necro_reporter`, `necro_repairer` (link records carry no target numbers; repair-loop keys on `lost`). The table is in schema `engine`, which the API does not expose; `anon` and `authenticated` get nothing.

## Error handling

| Situation | Result |
| --- | --- |
| Host down, timeout, 429, 5xx, TLS, redirect loop, 401/403 | link `could_not_check` with the reason; never `dead` |
| Host or redirect target resolves to a non-global address | link `could_not_check` / `blocked_address`; no request sent to it |
| Archive source unavailable | that source `could_not_check`; overall `could_not_check` unless another source matched; `lost = false` |
| Replace of a lost row | refused (`LostRowImmutable`, trigger); the stored lost result is returned |
| Database, store or finding-sink failure in the stage | `StageResult("failed", INFRASTRUCTURE)` (scheduler-events retries) |
| Malformed artifact URL | `could_not_check` with reason `invalid_url` (logged; a resolver bug, not a dead link) |

## Testing strategy

- Property-based (Hypothesis): `classify` over generated hop chains (R2); `is_global` and the probe's address guard over generated IPv4/IPv6 addresses and redirect chains (R12.7); `applicable_sources`, `overall_status` and `is_lost` over generated kinds, sources and per-source outcomes (R6); `reference_state`/`transition` against a reference function over generated state sequences (R8); idempotency: two independent `check_and_recover` runs on the same recorded responses give equal results and repeated calls keep one row (R9); a lost row never changes under generated same-run and forced checks (R10.6).
- Unit tests with `httpx.MockTransport`, a fake `DnsResolver`, `FakeClock` and a recording sleep for probing, retries, per-host spacing, headers, pinning and the body cap (R3, R12); archive fakes from `fakes.py` for recovery and matching (R4, R5).
- `db`-marked: migration, grants and the lost-row trigger; `necro_link_pulse` has no privilege on `engine.paper_texts` and no USAGE on schema `verifier_private` (each checked when the object exists); `PgLinkCheckStore` and `PgArtifactReader` parity with the in-memory versions; the cleanup participant (R13).
- Code-pulse adapter: `LinkPulseChecker` is accepted where `code_pulse.ports.LinkChecker` is expected and returns the same row and result the stage writes (R10.2).
- Wiring: `test_link_pulse_wiring.py` checks the three registrations, their pools and the CLI entry (X1).
- Static: no `openai`/`model` import; only `mcp_adapter.py` imports `necromancer_mcp`; only `code_pulse_port.py` imports `code_pulse`; only `wiring.py` imports `scheduler` or `mcp_sources` (R11).
- Each test docstring names its requirement: `Covers link-pulse R<n>.`

## Decisions

1. **Own probe on httpx instead of `core.http` for link requests.** `core.http.HttpClient` reads whole bodies, follows no manual redirect chain and folds DNS, TLS and connection failures into one `connect_error`; R2 needs NXDOMAIN as `dead`, TLS and connection errors as `could_not_check`, per-hop statuses, a 64 KiB body cap and the per-hop address guard. `probe.py` uses httpx (pinned by worker-foundation) with the same timeout, per-host spacing and backoff rules; figshare and the GitHub API use `core.http`. Alternative: extend `core.http` (fixed spec).
2. **Cards go through reports' sink.** reports owns `CARD_SCHEMA`, the `findings` table and the production `FindingSink` (X2). link-pulse builds cards in that shape and hands them to `registry.get_finding_sink(DbRole.LINK_PULSE)`, resolved at call time (treating `RegistryError` as no sink). Alternative (previous design): store cards on the link row and let reports convert them, which kept two card formats. A missing sink fails the stage instead of dropping cards.
3. **figshare search with POST.** figshare's search endpoint is POST-only; R12.3 limits link checks to HEAD/GET, and archive lookups are a different request class. No credentials are sent.
4. **Resolve, check and pin per hop.** Paper-supplied URLs are untrusted input, and the worker runs on EC2 next to the compose services. Each hop is resolved once, every address must be global, and the request is sent to that IP with the original host as `Host` and TLS server name. Alternatives: an egress proxy with an address policy (another service to run), or checking the address without pinning (a second resolution can return a private address). Reason: closes the metadata, loopback and internal-network paths with stdlib `ipaddress` and httpx's `sni_hostname` extension, no new dependency.
5. **Checksum first, dated name match second.** A record that carries the paper's DOI may hold a later, revised dataset. The checksum from code-pulse's earlier download proves identity; without one, a same-name file counts only from a record version dated on or before publication, and the evidence says `match: name_only` so the report can show the weaker basis (X12, necro-rules rule 1).

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | `stage.py`, `checker.py`, `artifacts.py`, `adapters.py` | `test_link_pulse_stage.py`, `test_link_pulse_artifacts.py` |
| R2 | `classify.py`, `probe.py`, `special.py` | `test_link_pulse_classify.py` (Hypothesis), `test_link_pulse_probe.py`, `test_link_pulse_special.py` |
| R3 | `probe.py` | `test_link_pulse_probe_retry.py` |
| R4 | `recovery.py`, `matching.py`, `figshare.py`, `mcp_adapter.py`, `adapters.py` | `test_link_pulse_matching.py`, `test_link_pulse_recovery.py`, `test_link_pulse_figshare.py` |
| R5 | `recovery.py` | `test_link_pulse_recovery_code.py` |
| R6 | `applicability.py`, `recovery.py`, `checker.py` | `test_link_pulse_applicability.py` (Hypothesis), `test_link_pulse_recovery.py`, `test_link_pulse_checker.py` |
| R7 | `findings.py`, `adapters.py` | `test_link_pulse_findings.py` |
| R8 | `history.py`, `store.py` | `test_link_pulse_history.py` (Hypothesis) |
| R9 | `checker.py` | `test_link_pulse_idempotency.py` (Hypothesis) |
| R10 | `checker.py`, `store.py`, `code_pulse_port.py`, migration | `test_link_pulse_checker.py`, `test_link_pulse_code_pulse_port.py`, `test_link_pulse_migration.py` (db) |
| R11 | whole package | `test_link_pulse_boundaries.py` |
| R12 | `addresses.py`, `probe.py`, `figshare.py`, `config.py` | `test_link_pulse_addresses.py` (Hypothesis), `test_link_pulse_probe.py`, `test_link_pulse_figshare.py` |
| R13 | `cleanup.py`, `adapters.py` | `test_link_pulse_cleanup.py` |
