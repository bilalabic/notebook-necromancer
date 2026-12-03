"""figshare client of link-pulse on ``core.http``.

Covers link-pulse R4.3 (figshare records with their related identifiers, files, checksums and
publication date), R10.5 (a ``fresh`` lookup bypasses the cache) and R12.5 (timeout, request
spacing, backoff and a cache of record lookups).

``FigshareClient`` implements ``FigshareRecords``: ``POST /v2/articles/search`` finds the
candidate articles (``resource_doi`` for a DOI, a quoted ``search_for`` phrase for a URL or an
arXiv ID), then ``GET /v2/articles/<id>`` reads each article's related identifiers, files,
checksums and ``published_date`` (the record's ``version_date``). Matching stays exact in
``matching.py``. The search is an archive lookup, not a link check, so it is a ``POST``; no
credentials are sent. Only the article ``GET`` is cached (``figshare_cache_h`` hours); a
``fresh`` lookup sends it again. An outage is ``ArchiveUnavailable``, never ``Missing``.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from time import sleep as _sleep
from typing import Final

import httpx

from necromancer_worker.core.cache import DiskCache
from necromancer_worker.core.clock import Clock
from necromancer_worker.core.http import (
    DEFAULT_USER_AGENT,
    HttpClient,
    HttpPolicy,
    Unavailable,
)
from necromancer_worker.link_pulse.config import LinkPulseSettings
from necromancer_worker.link_pulse.sources import (
    ArchiveFile,
    ArchiveLookup,
    ArchiveRecord,
    ArchiveUnavailable,
    Found,
    Missing,
)
from necromancer_worker.link_pulse.types import SourceName

logger = logging.getLogger(__name__)

FIGSHARE_HOST: Final = "api.figshare.com"
API_BASE: Final = f"https://{FIGSHARE_HOST}/v2"
SEARCH_URL: Final = f"{API_BASE}/articles/search"
ARTICLE_URL: Final = f"{API_BASE}/articles/{{article_id}}"
PAGE_SIZE: Final = 100
MAX_PAGES: Final = 5  # a search lists at most PAGE_SIZE * MAX_PAGES candidates

_UNEXPECTED: Final = "unexpected_response"
_DOI_PREFIXES: Final = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi:",
)

type _Json = Mapping[str, object]


def figshare_policy(settings: LinkPulseSettings) -> HttpPolicy:
    """The ``core.http`` policy of the figshare client: timeout, spacing and backoff (R12.5)."""
    return HttpPolicy(
        timeout_s=settings.figshare_timeout_s,
        max_attempts=settings.retry_attempts,
        backoff_base_s=settings.retry_base_s,
        backoff_max_s=settings.retry_after_max_s,
        default_min_interval_s=1.0 / settings.figshare_per_s,
        host_min_interval_s={FIGSHARE_HOST: 1.0 / settings.figshare_per_s},
    )


class _Unreadable(Exception):
    """A response that is not the JSON shape figshare documents."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _bare_doi(identifier: str) -> str | None:
    """The DOI inside ``identifier`` when it is one, else ``None``."""
    value = identifier.strip()
    lowered = value.casefold()
    for prefix in _DOI_PREFIXES:
        if lowered.startswith(prefix):
            value = value[len(prefix) :].strip()
            lowered = value.casefold()
            break
    return value if lowered.startswith("10.") and "/" in value else None


def _search_body(identifier: str, page: int) -> dict[str, object]:
    body: dict[str, object] = {"page": page, "page_size": PAGE_SIZE}
    doi = _bare_doi(identifier)
    if doi is not None:
        body["resource_doi"] = doi
    else:
        phrase = identifier.strip().replace('"', "")
        body["search_for"] = f'"{phrase}"'
    return body


def _as_object(value: object, what: str) -> _Json:
    if not isinstance(value, dict):
        raise _Unreadable(f"{what} is not an object")
    return value


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _day(value: object) -> date | None:
    text = _text(value)
    if text is None:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _related_identifiers(article: _Json) -> tuple[str, ...]:
    found: list[str] = []
    references = article.get("references")
    if isinstance(references, list):
        found.extend(t for t in (_text(r) for r in references) if t)
    materials = article.get("related_materials")
    if isinstance(materials, list):
        for material in materials:
            if isinstance(material, dict):
                found.extend(
                    t for t in (_text(material.get("identifier")), _text(material.get("link"))) if t
                )
    return tuple(dict.fromkeys(found))  # first-seen order, no duplicates


def _archive_file(raw: object) -> ArchiveFile | None:
    if not isinstance(raw, dict):
        return None
    name = _text(raw.get("name"))
    url = _text(raw.get("download_url"))
    if name is None or url is None:
        return None
    digest = _text(raw.get("computed_md5")) or _text(raw.get("supplied_md5"))
    return ArchiveFile(
        name=name,
        checksum_algorithm="md5" if digest else None,  # figshare publishes MD5 only
        checksum_hex=digest.casefold() if digest else None,
        download_url=url,
    )


def _record(article: _Json) -> ArchiveRecord:
    raw_id = article.get("id")
    if isinstance(raw_id, bool) or not isinstance(raw_id, int | str) or not str(raw_id).strip():
        raise _Unreadable("article has no id")
    record_id = str(raw_id).strip()
    landing = (
        _text(article.get("url_public_html"))
        or _text(article.get("figshare_url"))
        or f"https://figshare.com/articles/{record_id}"
    )
    files = article.get("files")
    parsed = (_archive_file(f) for f in files) if isinstance(files, list) else ()
    return ArchiveRecord(
        source=SourceName.FIGSHARE,
        record_id=record_id,
        doi=_text(article.get("doi")),
        landing_url=landing,
        version_date=_day(article.get("published_date")),
        related_identifiers=_related_identifiers(article),
        files=tuple(f for f in parsed if f is not None),
    )


def _json(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError as exc:
        raise _Unreadable("body is not JSON") from exc


class FigshareClient:
    """``FigshareRecords`` over the figshare API. Covers link-pulse R4.3, R10.5 and R12.5.

    ``http`` is a ``core.http`` client; build it with ``figshare_policy`` (spacing of one
    request per ``figshare_per_s`` seconds, backoff) and a ``DiskCache`` so that the article
    lookups are cached. ``from_settings`` does both.
    """

    def __init__(self, http: HttpClient, settings: LinkPulseSettings) -> None:
        self._http = http
        self._timeout_s = settings.figshare_timeout_s
        hours = settings.figshare_cache_h
        self._cache_ttl = timedelta(hours=hours) if hours > 0 else None

    @classmethod
    def from_settings(
        cls,
        settings: LinkPulseSettings,
        *,
        clock: Clock,
        cache: DiskCache | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = _sleep,
        rng: random.Random | None = None,
    ) -> FigshareClient:
        """Build the client and its ``core.http`` client from the settings."""
        agent = DEFAULT_USER_AGENT
        if settings.contact:
            agent = f"{agent} contact: {settings.contact}"
        http = HttpClient(
            figshare_policy(settings),
            clock=clock,
            sleep=sleep,
            rng=rng,
            cache=cache,
            transport=transport,
            user_agent=agent,
        )
        return cls(http, settings)

    def records_with_identifier(
        self, identifier: str, *, fresh: bool
    ) -> ArchiveLookup[list[ArchiveRecord]]:
        """Records whose related identifiers may list ``identifier``; exact matching is later.

        No candidate is ``Missing``. Any page or article that cannot be read ends the lookup as
        ``ArchiveUnavailable``, because a partial list cannot say that nothing matches.
        """
        try:
            ids = self._search(identifier)
            if isinstance(ids, ArchiveUnavailable):
                return ids
            records: list[ArchiveRecord] = []
            for article_id in ids:
                outcome = self._article(article_id, fresh=fresh)
                if isinstance(outcome, ArchiveUnavailable):
                    return outcome
                if outcome is not None:
                    records.append(outcome)
        except _Unreadable as exc:
            logger.warning("figshare returned a value link-pulse cannot read: %s", exc.detail)
            return ArchiveUnavailable(SourceName.FIGSHARE, _UNEXPECTED)
        return Found(records) if records else Missing()

    def _search(self, identifier: str) -> list[str] | ArchiveUnavailable:
        ids: list[str] = []
        for page in range(1, MAX_PAGES + 1):
            response = self._http.post(
                SEARCH_URL, json=_search_body(identifier, page), timeout_s=self._timeout_s
            )
            failure = self._failure(response)
            if failure is not None:
                return failure
            assert isinstance(response, httpx.Response)
            payload = _json(response)
            if not isinstance(payload, list):
                raise _Unreadable("search result is not a list")
            for item in payload:
                raw_id = _as_object(item, "search item").get("id")
                if isinstance(raw_id, bool) or not isinstance(raw_id, int | str):
                    raise _Unreadable("search item has no id")
                ids.append(str(raw_id))
            if len(payload) < PAGE_SIZE:
                break
        return list(dict.fromkeys(ids))

    def _article(
        self, article_id: str, *, fresh: bool
    ) -> ArchiveRecord | ArchiveUnavailable | None:
        ttl = None if fresh else self._cache_ttl
        response = self._http.get(
            ARTICLE_URL.format(article_id=article_id),
            timeout_s=self._timeout_s,
            cache_ttl=ttl,
        )
        if isinstance(response, httpx.Response) and response.status_code == 404:
            logger.info("figshare article %s is gone; skipped", article_id)
            return None
        failure = self._failure(response)
        if failure is not None:
            return failure
        assert isinstance(response, httpx.Response)
        return _record(_as_object(_json(response), "article"))

    @staticmethod
    def _failure(response: httpx.Response | Unavailable) -> ArchiveUnavailable | None:
        if isinstance(response, Unavailable):
            return ArchiveUnavailable(SourceName.FIGSHARE, response.kind)
        if not 200 <= response.status_code < 300:
            return ArchiveUnavailable(SourceName.FIGSHARE, f"http_{response.status_code}")
        return None
