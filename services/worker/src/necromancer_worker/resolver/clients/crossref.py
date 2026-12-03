"""Crossref client. Covers resolver R2.2, R16.1, R16.3, R16.4, R16.5, R16.6."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

import httpx

from necromancer_worker.core.http import HttpClient, Unavailable
from necromancer_worker.resolver.clients import unavailable_to_source
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.models import DatePrecision
from necromancer_worker.resolver.sources import (
    CrossrefWork,
    Lookup,
    NotFound,
    SourceUnavailable,
)

logger = logging.getLogger(__name__)

SERVICE = "crossref"
BASE_URL = "https://api.crossref.org/works/"


def _date_parts(node: object) -> tuple[date | None, DatePrecision | None]:
    if not isinstance(node, dict):
        return None, None
    parts = node.get("date-parts")
    if not isinstance(parts, list) or not parts or not isinstance(parts[0], list):
        return None, None
    nums = [p for p in parts[0] if isinstance(p, int) and not isinstance(p, bool)]
    if not nums:
        return None, None
    try:
        if len(nums) >= 3:
            return date(nums[0], nums[1], nums[2]), DatePrecision.DAY
        if len(nums) == 2:
            return date(nums[0], nums[1], 1), DatePrecision.MONTH
        return date(nums[0], 1, 1), DatePrecision.YEAR
    except ValueError:
        return None, None


def _published(message: dict[str, Any]) -> tuple[date | None, DatePrecision | None]:
    for key in ("published", "issued", "published-print", "published-online"):
        value, precision = _date_parts(message.get(key))
        if value is not None:
            return value, precision
    return None, None


def _links(message: dict[str, Any]) -> tuple[str, ...]:
    out: list[str] = []
    for item in message.get("link") or []:
        if isinstance(item, dict) and isinstance(item.get("URL"), str):
            out.append(item["URL"])
    return tuple(out)


def _relations(message: dict[str, Any]) -> tuple[str, ...]:
    out: list[str] = []
    relation = message.get("relation")
    if not isinstance(relation, dict):
        return ()
    for items in relation.values():
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            ident = item["id"]
            if item.get("id-type") == "doi" and not ident.lower().startswith("http"):
                ident = f"https://doi.org/{ident}"
            out.append(ident)
    return tuple(out)


_DATASET_RELATIONS = frozenset({"has-dataset"})
_SUPPLEMENT_RELATIONS = frozenset({"is-supplemented-by", "has-supplement"})


def _relations_of(message: dict[str, Any], kinds: frozenset[str]) -> tuple[str, ...]:
    relation = message.get("relation")
    if not isinstance(relation, dict):
        return ()
    out: list[str] = []
    for name, items in relation.items():
        if name not in kinds or not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            ident = item["id"]
            if item.get("id-type") == "doi" and not ident.lower().startswith("http"):
                ident = f"https://doi.org/{ident}"
            out.append(ident)
    return tuple(out)


def parse_work(doi: str, message: dict[str, Any]) -> CrossrefWork:
    """Map a Crossref ``message`` object to ``CrossrefWork``."""
    titles = message.get("title")
    title = (
        titles[0] if isinstance(titles, list) and titles and isinstance(titles[0], str) else None
    )
    published, precision = _published(message)
    return CrossrefWork(
        doi=doi,
        title=title,
        published=published,
        published_precision=precision,
        link_urls=_links(message),
        relation_urls=_relations(message),
        dataset_urls=_relations_of(message, _DATASET_RELATIONS),
        supplementary_urls=_relations_of(message, _SUPPLEMENT_RELATIONS),
    )


class CrossrefClient:
    """``CrossrefSource`` over the Crossref REST API."""

    def __init__(self, http: HttpClient, settings: ResolverSettings) -> None:
        self._http = http
        self._settings = settings

    def work(self, doi: str) -> Lookup[CrossrefWork]:
        """Fetch one work by DOI; failures are never cached."""
        url = BASE_URL + quote(doi, safe="/")
        result = self._http.get(
            url,
            timeout_s=self._settings.http_timeout_s,
            cache_ttl=timedelta(seconds=self._settings.cache_ttl_s),
        )
        if isinstance(result, Unavailable):
            return unavailable_to_source(SERVICE, result)
        return self._interpret(doi, result)

    def _interpret(self, doi: str, response: httpx.Response) -> Lookup[CrossrefWork]:
        status = response.status_code
        if status == 404:
            return NotFound(SERVICE)
        if status != 200:
            return SourceUnavailable(SERVICE, f"http_{status}")
        try:
            payload = response.json()
            message = payload["message"]
        except (ValueError, KeyError, TypeError):
            return SourceUnavailable(SERVICE, "bad_response")
        if not isinstance(message, dict):
            return SourceUnavailable(SERVICE, "bad_response")
        return parse_work(doi, message)
