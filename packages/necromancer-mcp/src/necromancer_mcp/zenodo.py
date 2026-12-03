"""Zenodo client: records by ID or DOI, related-identifier search, paging (R5)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode

from necromancer_mcp.cache import CacheTtls, ResultCache, cached_call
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
from necromancer_mcp.validate import validate_cursor, validate_doi

SOURCE: Source = "zenodo"
RECORDS_URL = "https://zenodo.org/api/records"
PAGE_SIZE = 25
MAX_PAGES = 1000
_RECORD_ID_RE = re.compile(r"\d{1,20}")
_ZENODO_DOI_RE = re.compile(r"10\.\d{4,9}/zenodo\.(\d+)")
_PAGE_RE = re.compile(r"\d{1,6}")


@dataclass(frozen=True)
class ZenodoFile:
    name: str
    size: int
    checksum: str
    download_url: str


@dataclass(frozen=True)
class ZenodoRecord:
    record_id: str
    doi: str
    title: str
    publication_date: str
    related_identifiers: tuple[str, ...]
    files: tuple[ZenodoFile, ...]


def _encode_record(r: ZenodoRecord) -> dict[str, JsonValue]:
    return {
        "record_id": r.record_id,
        "doi": r.doi,
        "title": r.title,
        "publication_date": r.publication_date,
        "related_identifiers": list(r.related_identifiers),
        "files": [
            {
                "name": f.name,
                "size": f.size,
                "checksum": f.checksum,
                "download_url": f.download_url,
            }
            for f in r.files
        ],
    }


def _decode_record(data: JsonValue) -> ZenodoRecord:
    if not isinstance(data, dict):
        raise TypeError("record payload")
    related = data["related_identifiers"]
    files = data["files"]
    if not isinstance(related, list) or not isinstance(files, list):
        raise TypeError("record payload")
    decoded: list[ZenodoFile] = []
    for f in files:
        if not isinstance(f, dict) or not isinstance(f["size"], int):
            raise TypeError("file payload")
        decoded.append(
            ZenodoFile(str(f["name"]), f["size"], str(f["checksum"]), str(f["download_url"]))
        )
    return ZenodoRecord(
        str(data["record_id"]),
        str(data["doi"]),
        str(data["title"]),
        str(data["publication_date"]),
        tuple(str(i) for i in related),
        tuple(decoded),
    )


def _encode_page(page: Page[ZenodoRecord]) -> JsonValue:
    return {"items": [_encode_record(r) for r in page.items], "next_cursor": page.next_cursor}


def _decode_page(data: JsonValue) -> Page[ZenodoRecord]:
    if not isinstance(data, dict) or not isinstance(data["items"], list):
        raise TypeError("page payload")
    cursor = data["next_cursor"]
    return Page(
        tuple(_decode_record(i) for i in data["items"]),
        None if cursor is None else str(cursor),
    )


def _bad() -> Unavailable:
    return Unavailable(SOURCE, "unexpected_response", 1)


def _parse_record(data: JsonValue) -> ZenodoRecord | None:
    """Parse one record object; None means a malformed one."""
    if not isinstance(data, dict):
        return None
    meta = data.get("metadata")
    raw_id = data.get("id")
    if not isinstance(meta, dict) or not isinstance(raw_id, (int, str)):
        return None
    related_raw = meta.get("related_identifiers", [])
    files_raw = data.get("files", [])
    if not isinstance(related_raw, list) or not isinstance(files_raw, list):
        return None
    related: list[str] = []
    for item in related_raw:
        if isinstance(item, dict) and isinstance(item.get("identifier"), str):
            related.append(str(item["identifier"]))
    files: list[ZenodoFile] = []
    for f in files_raw:
        if not isinstance(f, dict):
            return None
        links = f.get("links")
        name = f.get("key", f.get("filename"))
        size = f.get("size")
        url = links.get("self") if isinstance(links, dict) else None
        if not (isinstance(name, str) and isinstance(size, int) and isinstance(url, str)):
            return None
        files.append(ZenodoFile(name, size, str(f.get("checksum", "")), url))
    return ZenodoRecord(
        str(raw_id),
        str(data.get("doi", meta.get("doi", ""))),
        str(meta.get("title", "")),
        str(meta.get("publication_date", "")),
        tuple(related),
        tuple(files),
    )


def _parse_hits(data: JsonValue) -> list[ZenodoRecord] | None:
    if not isinstance(data, dict):
        return None
    hits = data.get("hits")
    if not isinstance(hits, dict):
        return None
    raw_hits = hits.get("hits")
    if not isinstance(raw_hits, list):
        return None
    records: list[ZenodoRecord] = []
    for raw in raw_hits:
        record = _parse_record(raw)
        if record is None:
            return None
        records.append(record)
    return records


class ZenodoClient:
    """Read-only Zenodo lookups. Results are cached for the Zenodo TTL (R10)."""

    def __init__(
        self,
        fetcher: Fetcher,
        cache: ResultCache | None,
        ttls: CacheTtls,
        now: Callable[[], datetime],
    ) -> None:
        self._fetcher = fetcher
        self._cache = cache
        self._ttls = ttls
        self._now = now

    def _provenance(self, request_url: str) -> Provenance:
        return Provenance(SOURCE, request_url, self._now(), False)

    def record(self, record_id_or_doi: str) -> Result[ZenodoRecord]:
        """Record by Zenodo record ID or DOI, with its files (R5.1)."""
        text = record_id_or_doi.strip()
        record_id: str | None = None
        doi: str | None = None
        if _RECORD_ID_RE.fullmatch(text):
            record_id = text
        else:
            valid = validate_doi(text)
            if isinstance(valid, InvalidInput):
                return InvalidInput("record_id_or_doi", "expected a record ID or a DOI")
            match = _ZENODO_DOI_RE.fullmatch(valid)
            if match is not None:
                record_id = match.group(1)
            else:
                doi = valid
        if record_id is not None:
            return self._by_id(record_id)
        return self._by_doi(text if doi is None else doi)

    def _by_id(self, record_id: str) -> Result[ZenodoRecord]:
        url = f"{RECORDS_URL}/{record_id}"

        def fetch() -> Result[ZenodoRecord]:
            outcome = self._fetcher.get_json(SOURCE, url)
            if not isinstance(outcome, FetchOk):
                return outcome
            record = _parse_record(outcome.value)
            if record is None:
                return _bad()
            return Ok(record, self._provenance(url))

        return cached_call(
            self._cache,
            self._ttls,
            SOURCE,
            f"record|{record_id}",
            fetch,
            _decode_record,
            _encode_record,
        )

    def _by_doi(self, doi: str) -> Result[ZenodoRecord]:
        params = {"q": f'doi:"{doi}"', "size": "1"}
        request_url = f"{RECORDS_URL}?{urlencode(params)}"

        def fetch() -> Result[ZenodoRecord]:
            outcome = self._fetcher.get_json(SOURCE, RECORDS_URL, params)
            if not isinstance(outcome, FetchOk):
                return outcome
            records = _parse_hits(outcome.value)
            if records is None:
                return _bad()
            if not records:
                return NotFound(SOURCE, "no record with this DOI")
            return Ok(records[0], self._provenance(request_url))

        return cached_call(
            self._cache, self._ttls, SOURCE, f"doi|{doi}", fetch, _decode_record, _encode_record
        )

    def search_related(
        self, identifier: str, cursor: str | None = None
    ) -> Result[Page[ZenodoRecord]]:
        """Records whose related identifiers contain `identifier`, one page (R5.2, R5.3).

        `cursor` is the page number returned as `next_cursor` by the previous page.
        """
        ident = identifier.strip()
        if not ident or '"' in ident or "\\" in ident or any(c.isspace() for c in ident):
            return InvalidInput("identifier", "expected a URL, DOI or arXiv ID")
        page_no = "1"
        if cursor is not None:
            checked = validate_cursor(cursor)
            if isinstance(checked, InvalidInput):
                return checked
            if not _PAGE_RE.fullmatch(cursor) or int(cursor) < 1:
                return InvalidInput("cursor", "expected a page number")
            page_no = cursor
        params = {
            "q": f'related.identifier:"{ident}"',
            "size": str(PAGE_SIZE),
            "page": page_no,
        }
        request_url = f"{RECORDS_URL}?{urlencode(params)}"

        def fetch() -> Result[Page[ZenodoRecord]]:
            outcome = self._fetcher.get_json(SOURCE, RECORDS_URL, params)
            if not isinstance(outcome, FetchOk):
                return outcome
            records = _parse_hits(outcome.value)
            if records is None:
                return _bad()
            if not records:
                return NotFound(SOURCE, "no record relates to this identifier")
            more = False
            body = outcome.value
            if isinstance(body, dict):
                links = body.get("links")
                more = isinstance(links, dict) and isinstance(links.get("next"), str)
                hits = body.get("hits")
                total = hits.get("total") if isinstance(hits, dict) else None
                if isinstance(total, int) and int(page_no) * PAGE_SIZE >= total:
                    more = False
            nxt = str(int(page_no) + 1) if more else None
            return Ok(Page(tuple(records), nxt), self._provenance(request_url))

        return cached_call(
            self._cache,
            self._ttls,
            SOURCE,
            f"related|{ident}|{page_no}",
            fetch,
            _decode_page,
            _encode_page,
        )

    def iter_related(self, identifier: str) -> Iterator[Result[ZenodoRecord]]:
        """Yield every related record across pages (R5.3).

        A non-ok page ends the iteration after yielding that outcome once
        (a `NotFound` on the first page is yielded as is).
        """
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            result = self.search_related(identifier, cursor)
            if not isinstance(result, Ok):
                yield result
                return
            for record in result.value.items:
                yield Ok(record, result.provenance)
            cursor = result.value.next_cursor
            if cursor is None:
                return
