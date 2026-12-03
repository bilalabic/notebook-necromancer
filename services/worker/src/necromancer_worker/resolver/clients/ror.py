"""ROR client. Covers resolver R5.3, R5.6, R16.2, R16.5, R16.6."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from necromancer_worker.core.http import HttpClient, Unavailable
from necromancer_worker.resolver.clients import unavailable_to_source
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import (
    Lookup,
    NotFound,
    RorOrganization,
    SourceUnavailable,
)

logger = logging.getLogger(__name__)

SERVICE = "ror"
BASE_URL = "https://api.ror.org/v2/organizations"


def _bare_id(value: str) -> str:
    return value.rstrip("/").rsplit("/", 1)[-1]


def _names(item: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    display: str | None = None
    others: list[str] = []
    for entry in item.get("names") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("value"), str):
            continue
        types = entry.get("types") or []
        if "ror_display" in types and display is None:
            display = entry["value"]
        elif "ror_display" not in types:
            others.append(entry["value"])
    if display is None:
        display = others.pop(0) if others else ""
    return display, tuple(o for o in others if o != display)


def _children(item: dict[str, Any]) -> tuple[RorOrganization, ...]:
    out: list[RorOrganization] = []
    for rel in item.get("relationships") or []:
        if not isinstance(rel, dict) or rel.get("type") != "child":
            continue
        ident, label = rel.get("id"), rel.get("label")
        if isinstance(ident, str) and isinstance(label, str):
            out.append(RorOrganization(ror_id=_bare_id(ident), name=label))
    return tuple(out)


def parse_organization(item: dict[str, Any]) -> RorOrganization | None:
    """Map one ROR v2 record to ``RorOrganization``; None when it has no id."""
    ident = item.get("id")
    if not isinstance(ident, str):
        return None
    name, aliases = _names(item)
    return RorOrganization(
        ror_id=_bare_id(ident), name=name, aliases=aliases, children=_children(item)
    )


class RorClient:
    """``RorSource`` over the ROR REST API."""

    def __init__(self, http: HttpClient, settings: ResolverSettings) -> None:
        self._http = http
        self._settings = settings

    def _get(self, url: str) -> httpx.Response | SourceUnavailable:
        result = self._http.get(
            url,
            timeout_s=self._settings.http_timeout_s,
            cache_ttl=timedelta(seconds=self._settings.cache_ttl_s),
        )
        if isinstance(result, Unavailable):
            return unavailable_to_source(SERVICE, result)
        return result

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any] | SourceUnavailable:
        try:
            payload = response.json()
        except ValueError:
            return SourceUnavailable(SERVICE, "bad_response")
        if not isinstance(payload, dict):
            return SourceUnavailable(SERVICE, "bad_response")
        return payload

    def organization(self, ror_id: str) -> Lookup[RorOrganization]:
        """Fetch one organization with its child organizations."""
        got = self._get(f"{BASE_URL}/{quote(ror_id, safe='')}")
        if isinstance(got, SourceUnavailable):
            return got
        if got.status_code == 404:
            return NotFound(SERVICE)
        if got.status_code != 200:
            return SourceUnavailable(SERVICE, f"http_{got.status_code}")
        payload = self._json(got)
        if isinstance(payload, SourceUnavailable):
            return payload
        org = parse_organization(payload)
        return org if org is not None else SourceUnavailable(SERVICE, "bad_response")

    def search(self, name: str, limit: int) -> Lookup[list[RorOrganization]]:
        """Search organizations by name; at most ``limit`` results."""
        got = self._get(f"{BASE_URL}?{urlencode({'query': name})}")
        if isinstance(got, SourceUnavailable):
            return got
        if got.status_code == 404:
            return NotFound(SERVICE)
        if got.status_code != 200:
            return SourceUnavailable(SERVICE, f"http_{got.status_code}")
        payload = self._json(got)
        if isinstance(payload, SourceUnavailable):
            return payload
        found: list[RorOrganization] = []
        for item in payload.get("items") or []:
            if len(found) >= max(limit, 0):
                break
            org = parse_organization(item) if isinstance(item, dict) else None
            if org is not None:
                found.append(org)
        return found
