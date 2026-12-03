"""Software Heritage client: origins, visits, snapshots, paths, Vault (R4.1 to R4.6)."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

from necromancer_mcp.cache import CacheTtls, ResultCache, cached_call
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import (
    InvalidInput,
    JsonValue,
    NotFound,
    Ok,
    Page,
    Provenance,
    Result,
    Source,
    Unavailable,
)
from necromancer_mcp.transport import Fetcher, FetchOk
from necromancer_mcp.validate import validate_cursor, validate_swhid, validate_url

SOURCE: Source = "software_heritage"
RATE_KEY = "swh"  # key of the rate limiter and of McpSettings.min_intervals_s
API_HOST = "archive.softwareheritage.org"
API_BASE = f"https://{API_HOST}/api/1"
PER_PAGE = 500
MAX_PAGES = 20
VAULT_POLL_INTERVAL_S = 10.0
VAULT_MAX_WAIT_S = 1800.0
_HEX40 = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class SwhOrigin:
    """An archived origin. `visit_count` counts at most MAX_PAGES pages of visits."""

    url: str
    visit_count: int


@dataclass(frozen=True)
class SwhVisit:
    """One crawl of an origin. `snapshot_swhid` is None when the visit made no snapshot."""

    date: str
    status: str
    snapshot_swhid: str | None


@dataclass(frozen=True)
class SwhSnapshotRef:
    """Default-branch (HEAD) content of the snapshot chosen for a date."""

    snapshot_swhid: str
    revision_swhid: str
    directory_swhid: str
    visit_date: str


@dataclass(frozen=True)
class SwhPathHit:
    """A path found in an archived snapshot (R4.6)."""

    content_swhid: str
    snapshot_swhid: str
    visit_date: str


def _bad() -> Unavailable:
    return Unavailable(SOURCE, "unexpected_response", 1)


def _relabel(outcome: NotFound | Unavailable) -> NotFound | Unavailable:
    """Report under the public source name, not the rate-limiter key."""
    if isinstance(outcome, NotFound):
        return NotFound(SOURCE, outcome.detail)
    return Unavailable(SOURCE, outcome.reason, outcome.attempts)


def _parse_date(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _parse_visits(data: JsonValue) -> list[SwhVisit] | None:
    if not isinstance(data, list):
        return None
    visits: list[SwhVisit] = []
    for row in data:
        if not isinstance(row, dict):
            return None
        date = row.get("date")
        status = row.get("status")
        snap = row.get("snapshot")
        if not (isinstance(date, str) and isinstance(status, str)):
            return None
        if snap is not None and not (isinstance(snap, str) and _HEX40.fullmatch(snap)):
            return None
        visits.append(SwhVisit(date, status, f"swh:1:snp:{snap}" if snap else None))
    return visits


def _encode_visit(v: SwhVisit) -> dict[str, JsonValue]:
    return {"date": v.date, "status": v.status, "snapshot_swhid": v.snapshot_swhid}


def _decode_visit(data: JsonValue) -> SwhVisit:
    if not isinstance(data, dict):
        raise TypeError("visit payload")
    snap = data["snapshot_swhid"]
    return SwhVisit(str(data["date"]), str(data["status"]), None if snap is None else str(snap))


def _encode_page(page: Page[SwhVisit]) -> JsonValue:
    return {"items": [_encode_visit(v) for v in page.items], "next_cursor": page.next_cursor}


def _decode_page(data: JsonValue) -> Page[SwhVisit]:
    if not isinstance(data, dict) or not isinstance(data["items"], list):
        raise TypeError("page payload")
    cursor = data["next_cursor"]
    return Page(
        tuple(_decode_visit(i) for i in data["items"]),
        None if cursor is None else str(cursor),
    )


def _encode_origin(o: SwhOrigin) -> JsonValue:
    return {"url": o.url, "visit_count": o.visit_count}


def _decode_origin(data: JsonValue) -> SwhOrigin:
    if not isinstance(data, dict):
        raise TypeError("origin payload")
    return SwhOrigin(str(data["url"]), int(str(data["visit_count"])))


def _encode_ref(r: SwhSnapshotRef) -> JsonValue:
    return {
        "snapshot_swhid": r.snapshot_swhid,
        "revision_swhid": r.revision_swhid,
        "directory_swhid": r.directory_swhid,
        "visit_date": r.visit_date,
    }


def _decode_ref(data: JsonValue) -> SwhSnapshotRef:
    if not isinstance(data, dict):
        raise TypeError("snapshot ref payload")
    return SwhSnapshotRef(
        str(data["snapshot_swhid"]),
        str(data["revision_swhid"]),
        str(data["directory_swhid"]),
        str(data["visit_date"]),
    )


def _is_api_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.hostname == API_HOST
    except ValueError:
        return False


class SoftwareHeritageClient:
    """Read-only Software Heritage archive lookups, cached for the source TTL (R10)."""

    def __init__(
        self,
        fetcher: Fetcher,
        cache: ResultCache | None,
        ttls: CacheTtls,
        settings: McpSettings,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        sleep: Callable[[float], None] = time.sleep,
        vault_poll_interval_s: float = VAULT_POLL_INTERVAL_S,
        vault_max_wait_s: float = VAULT_MAX_WAIT_S,
    ) -> None:
        self._sleep = sleep
        self._poll_interval_s = vault_poll_interval_s
        self._max_polls = max(1, int(vault_max_wait_s / vault_poll_interval_s))
        self._fetcher = fetcher
        self._cache = cache
        self._ttls = ttls
        self._settings = settings
        self._now = now

    def _provenance(self, request_url: str) -> Provenance:
        return Provenance(SOURCE, request_url, self._now(), False)

    def _auth(self, url: str) -> dict[str, str] | None:
        """Bearer header for Software Heritage API URLs only; None otherwise (R12.5)."""
        token = self._settings.swh_api_token
        if token and _is_api_url(url):
            return {"Authorization": f"Bearer {token.get()}"}
        return None

    def _get(
        self, url: str, params: dict[str, str] | None = None
    ) -> FetchOk[tuple[JsonValue, str | None]] | NotFound | Unavailable:
        """GET one API URL. The bearer token goes only to the Software Heritage host (R12.5)."""
        outcome = self._fetcher.get_json_linked(RATE_KEY, url, params, self._auth(url))
        if isinstance(outcome, FetchOk):
            return outcome
        return _relabel(outcome)

    @staticmethod
    def _origin_base(url: str) -> str:
        return f"{API_BASE}/origin/{quote(url, safe=':/@')}"

    def visits(
        self, url: str, cursor: str | None = None, limit: int = PER_PAGE
    ) -> Result[Page[SwhVisit]]:
        """One page of visits; `cursor` is the next-page URL from the Link header (R4.2)."""
        valid = validate_url(url)
        if isinstance(valid, InvalidInput):
            return valid
        if not 1 <= limit <= PER_PAGE:
            return InvalidInput("limit", f"expected 1 to {PER_PAGE}")
        first = f"{self._origin_base(valid)}/visits/"
        target = first
        params: dict[str, str] | None = {"per_page": str(limit)}
        if cursor is not None:
            checked = validate_cursor(cursor)
            if isinstance(checked, InvalidInput):
                return checked
            if not _is_api_url(cursor):
                return InvalidInput("cursor", "not a Software Heritage page cursor")
            target, params = cursor, None

        def fetch() -> Result[Page[SwhVisit]]:
            outcome = self._get(target, params)
            if not isinstance(outcome, FetchOk):
                return outcome
            data, next_url = outcome.value
            visits = _parse_visits(data)
            if visits is None:
                return _bad()
            if next_url is not None and not (_is_api_url(next_url) and len(next_url) <= 512):
                return _bad()
            return Ok(Page(tuple(visits), next_url), self._provenance(target))

        return cached_call(
            self._cache,
            self._ttls,
            SOURCE,
            f"visits|{valid}|{target}|{limit}",
            fetch,
            _decode_page,
            _encode_page,
        )

    def origin(self, url: str) -> Result[SwhOrigin]:
        """Origin record and its visit count; unknown origin is `not_found` (R4.1)."""
        valid = validate_url(url)
        if isinstance(valid, InvalidInput):
            return valid
        base = self._origin_base(valid)

        def fetch() -> Result[SwhOrigin]:
            got = self._get(f"{base}/get/")
            if not isinstance(got, FetchOk):
                return got
            data, _ = got.value
            if not isinstance(data, dict) or not isinstance(data.get("url"), str):
                return _bad()
            count = 0
            next_url: str | None = f"{base}/visits/"
            params: dict[str, str] | None = {"per_page": str(PER_PAGE)}
            for _ in range(MAX_PAGES):
                if next_url is None:
                    break
                page = self._get(next_url, params)
                if not isinstance(page, FetchOk):
                    return page
                rows, next_url = page.value
                visits = _parse_visits(rows)
                if visits is None or (next_url is not None and not _is_api_url(next_url)):
                    return _bad()
                count += len(visits)
                params = None
            return Ok(SwhOrigin(str(data["url"]), count), self._provenance(f"{base}/get/"))

        return cached_call(
            self._cache,
            self._ttls,
            SOURCE,
            f"origin|{valid}",
            fetch,
            _decode_origin,
            _encode_origin,
        )

    def snapshot_at(self, url: str, before: datetime | None = None) -> Result[SwhSnapshotRef]:
        """Newest full visit at or before `before`, resolved HEAD -> revision -> root (R4.3).

        With no `before` the newest full visit is used. No full visit is `not_found`.
        """
        valid = validate_url(url)
        if isinstance(valid, InvalidInput):
            return valid
        limit = None
        if before is not None:
            limit = before if before.tzinfo else before.replace(tzinfo=UTC)
        base = self._origin_base(valid)
        stamp = "latest" if limit is None else limit.astimezone(UTC).isoformat()

        def fetch() -> Result[SwhSnapshotRef]:
            best: tuple[datetime, SwhVisit] | None = None
            next_url: str | None = f"{base}/visits/"
            params: dict[str, str] | None = {"per_page": str(PER_PAGE)}
            for _ in range(MAX_PAGES):
                if next_url is None:
                    break
                page = self._get(next_url, params)
                if not isinstance(page, FetchOk):
                    return page
                rows, next_url = page.value
                visits = _parse_visits(rows)
                if visits is None or (next_url is not None and not _is_api_url(next_url)):
                    return _bad()
                params = None
                for visit in visits:
                    moment = _parse_date(visit.date)
                    if moment is None:
                        return _bad()
                    if visit.status != "full" or visit.snapshot_swhid is None:
                        continue
                    if limit is not None and moment > limit:
                        continue
                    if best is None or moment > best[0]:
                        best = (moment, visit)
            if best is None:
                return NotFound(SOURCE, "no full visit at or before that date")
            visit = best[1]
            assert visit.snapshot_swhid is not None
            snap_hex = visit.snapshot_swhid.rsplit(":", 1)[1]
            snap = self._get(f"{API_BASE}/snapshot/{snap_hex}/", {"branches_count": "1000"})
            if not isinstance(snap, FetchOk):
                return snap
            revision_hex = _head_revision(snap.value[0])
            if revision_hex is None:
                return NotFound(SOURCE, "snapshot has no default branch (HEAD) revision")
            rev = self._get(f"{API_BASE}/revision/{revision_hex}/")
            if not isinstance(rev, FetchOk):
                return rev
            body = rev.value[0]
            directory = body.get("directory") if isinstance(body, dict) else None
            if not (isinstance(directory, str) and _HEX40.fullmatch(directory)):
                return _bad()
            ref = SwhSnapshotRef(
                visit.snapshot_swhid,
                f"swh:1:rev:{revision_hex}",
                f"swh:1:dir:{directory}",
                visit.date,
            )
            return Ok(ref, self._provenance(f"{base}/visits/"))

        return cached_call(
            self._cache,
            self._ttls,
            SOURCE,
            f"snapshot_at|{valid}|{stamp}",
            fetch,
            _decode_ref,
            _encode_ref,
        )

    def path_in_snapshot(
        self, url: str, path: str, before: datetime | None = None
    ) -> Result[SwhPathHit]:
        """Resolve `path` from the root of the chosen snapshot's default branch (R4.6).

        Any 404 on the way (origin, snapshot, revision, directory, path) is `not_found`.
        """
        valid = validate_url(url)
        if isinstance(valid, InvalidInput):
            return valid
        parts = [p for p in path.strip().split("/") if p]
        if not parts or any(p in (".", "..") for p in parts) or "\\" in path:
            return InvalidInput("path", "expected a relative file path without . or ..")
        ref = self.snapshot_at(valid, before)
        if not isinstance(ref, Ok):
            return ref
        root_hex = ref.value.directory_swhid.rsplit(":", 1)[1]
        endpoint = f"{API_BASE}/directory/{root_hex}/{quote('/'.join(parts), safe='/')}/"
        got = self._get(endpoint)
        if not isinstance(got, FetchOk):
            return got
        entry = got.value[0]
        if not isinstance(entry, dict):
            return _bad()
        target = entry.get("target")
        prefix = {"file": "cnt", "dir": "dir", "rev": "rev"}.get(str(entry.get("type")))
        if prefix is None or not (isinstance(target, str) and _HEX40.fullmatch(target)):
            return _bad()
        hit = SwhPathHit(f"swh:1:{prefix}:{target}", ref.value.snapshot_swhid, ref.value.visit_date)
        return Ok(hit, self._provenance(endpoint))

    def download_directory(self, swhid: str, dest: Path) -> Result[Path]:
        """Cook a directory through the Vault, poll it, then download the archive (R4.4, R4.5).

        Polls every `vault_poll_interval_s` for at most `vault_max_wait_s`; a Vault that is not
        ready by then is `Unavailable("timeout")` (R4.5).
        """
        valid = validate_swhid(swhid)
        if isinstance(valid, InvalidInput):
            return valid
        if not valid.startswith("swh:1:dir:"):
            return InvalidInput("swhid", "expected a directory SWHID (swh:1:dir:...)")
        endpoint = f"{API_BASE}/vault/flat/{valid}/"
        cooked = self._fetcher.post_json(RATE_KEY, endpoint, self._auth(endpoint))
        if not isinstance(cooked, FetchOk):
            return _relabel(cooked)
        status: JsonValue = cooked.value
        for poll in range(self._max_polls):
            if poll > 0:
                self._sleep(self._poll_interval_s)
                got = self._get(endpoint)
                if not isinstance(got, FetchOk):
                    return got
                status = got.value[0]
            if not isinstance(status, dict):
                return _bad()
            state = status.get("status")
            if state == "done":
                fetch_url = status.get("fetch_url")
                if not (isinstance(fetch_url, str) and _is_api_url(fetch_url)):
                    return _bad()
                saved = self._fetcher.download(
                    RATE_KEY,
                    fetch_url,
                    dest,
                    self._settings.max_download_bytes,
                    self._auth(fetch_url),
                )
                if not isinstance(saved, FetchOk):
                    return _relabel(saved)
                return Ok(saved.value, self._provenance(fetch_url))
            if state == "failed":
                return Unavailable(SOURCE, "unexpected_response", 1)
            if state not in ("new", "pending"):
                return _bad()
        return Unavailable(SOURCE, "timeout", self._max_polls)


def _head_revision(data: JsonValue) -> str | None:
    """Follow the HEAD alias to a revision id; None if there is none."""
    if not isinstance(data, dict):
        return None
    branches = data.get("branches")
    if not isinstance(branches, dict):
        return None
    branch = branches.get("HEAD")
    for _ in range(3):
        if not isinstance(branch, dict):
            return None
        kind = branch.get("target_type")
        target = branch.get("target")
        if not isinstance(target, str):
            return None
        if kind == "alias":
            branch = branches.get(target)
            continue
        if kind == "revision" and _HEX40.fullmatch(target):
            return target
        return None
    return None
