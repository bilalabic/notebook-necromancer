"""DataCite client. Covers resolver R8.3, R9.1, R16.5, R16.6."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import httpx

from necromancer_worker.core.http import HttpClient, Unavailable
from necromancer_worker.resolver.clients import unavailable_to_source
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.sources import (
    DataCiteRelation,
    Lookup,
    NotFound,
    SourceUnavailable,
)

logger = logging.getLogger(__name__)

SERVICE = "datacite"
BASE_URL = "https://api.datacite.org/dois"


def parse_relations(payload: dict[str, Any]) -> list[DataCiteRelation]:
    """Map the ``relatedIdentifiers`` of one DataCite DOI record.

    ``resource_type`` is the related item's ``resourceTypeGeneral`` in lower case (for example
    ``software`` or ``dataset``). When the related item names none, a ``software`` or
    ``dataset`` record type is not guessed; the field stays None.
    """
    data = payload.get("data")
    attributes = data.get("attributes") if isinstance(data, dict) else None
    items = attributes.get("relatedIdentifiers") if isinstance(attributes, dict) else None
    out: list[DataCiteRelation] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        ident = item.get("relatedIdentifier")
        relation = item.get("relationType")
        if not isinstance(ident, str) or not ident or not isinstance(relation, str):
            continue
        id_type = item.get("relatedIdentifierType")
        resource = item.get("resourceTypeGeneral")
        out.append(
            DataCiteRelation(
                relation_type=relation,
                related_identifier=ident,
                related_identifier_type=id_type if isinstance(id_type, str) else "",
                resource_type=resource.lower() if isinstance(resource, str) else None,
            )
        )
    return out


class DataCiteClient:
    """``DataCiteSource`` over the DataCite REST API."""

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

    def relations(self, doi: str) -> Lookup[list[DataCiteRelation]]:
        """Related identifiers of a DOI record; NotFound on 404."""
        got = self._get(f"{BASE_URL}/{quote(doi, safe='/')}")
        if isinstance(got, SourceUnavailable):
            return got
        if got.status_code == 404:
            return NotFound(SERVICE)
        if got.status_code != 200:
            return SourceUnavailable(SERVICE, f"http_{got.status_code}")
        try:
            payload = got.json()
        except ValueError:
            return SourceUnavailable(SERVICE, "bad_response")
        if not isinstance(payload, dict):
            return SourceUnavailable(SERVICE, "bad_response")
        return parse_relations(payload)
