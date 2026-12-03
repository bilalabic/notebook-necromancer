"""OpenAlex client: works, authors and institutions by identifier (R7)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode

from necromancer_mcp.cache import CacheTtls, ResultCache, cached_call
from necromancer_mcp.results import (
    InvalidInput,
    JsonValue,
    NotFound,
    Ok,
    Provenance,
    Result,
    Source,
    Unavailable,
)
from necromancer_mcp.transport import Fetcher, FetchOk
from necromancer_mcp.validate import (
    validate_arxiv_id,
    validate_doi,
    validate_orcid,
    validate_ror,
)

SOURCE: Source = "openalex"
API_URL = "https://api.openalex.org"
_OPENALEX_ID_RE = re.compile(r"[WAIwai]\d{1,20}")
_OPENALEX_URL_PREFIX = "https://openalex.org/"
_DOI_URL_PREFIX = "https://doi.org/"


@dataclass(frozen=True)
class OpenAlexAuthorship:
    position: str
    author_id: str
    name: str
    orcid: str | None
    raw_affiliation_strings: tuple[str, ...]


@dataclass(frozen=True)
class OpenAlexWork:
    openalex_id: str
    doi: str | None
    title: str | None
    publication_date: str | None
    publication_year: int | None
    type: str | None
    location_urls: tuple[str, ...]
    open_access_pdf_url: str | None
    abstract: str | None
    authorships: tuple[OpenAlexAuthorship, ...]


@dataclass(frozen=True)
class OpenAlexAuthor:
    author_id: str
    name: str
    orcid: str | None


@dataclass(frozen=True)
class OpenAlexInstitution:
    institution_id: str
    name: str


def _opt_str(value: JsonValue) -> str | None:
    return value if isinstance(value, str) else None


def _bad() -> Unavailable:
    return Unavailable(SOURCE, "unexpected_response", 1)


def rebuild_abstract(index: JsonValue) -> str | None:
    """Words of `abstract_inverted_index` joined in position order; None when absent (R7.1)."""
    if not isinstance(index, dict):
        return None
    placed: list[tuple[int, str]] = []
    for word, positions in index.items():
        if not isinstance(positions, list):
            return None
        for pos in positions:
            if not isinstance(pos, int) or isinstance(pos, bool):
                return None
            placed.append((pos, word))
    if not placed:
        return None
    placed.sort()
    return " ".join(word for _, word in placed)


def _location_urls(data: dict[str, JsonValue]) -> tuple[str, ...]:
    """Landing page and PDF URLs of primary, best OA and all locations, deduplicated (R7.1)."""
    locations: list[JsonValue] = [data.get("primary_location"), data.get("best_oa_location")]
    extra = data.get("locations")
    if isinstance(extra, list):
        locations.extend(extra)
    urls: list[str] = []
    for loc in locations:
        if not isinstance(loc, dict):
            continue
        for key in ("landing_page_url", "pdf_url"):
            url = loc.get(key)
            if isinstance(url, str) and url and url not in urls:
                urls.append(url)
    return tuple(urls)


def _parse_authorship(raw: JsonValue) -> OpenAlexAuthorship | None:
    if not isinstance(raw, dict):
        return None
    author = raw.get("author")
    if not isinstance(author, dict):
        return None
    author_id = _opt_str(author.get("id"))
    if author_id is None:
        return None
    affil = raw.get("raw_affiliation_strings", [])
    if not isinstance(affil, list):
        return None
    return OpenAlexAuthorship(
        _opt_str(raw.get("author_position")) or "",
        author_id,
        _opt_str(author.get("display_name")) or "",
        _opt_str(author.get("orcid")),
        tuple(a for a in affil if isinstance(a, str)),
    )


def parse_work(data: JsonValue) -> OpenAlexWork | None:
    """Parse one OpenAlex work object; None means a malformed one. `referenced_works` is ignored."""
    if not isinstance(data, dict):
        return None
    openalex_id = _opt_str(data.get("id"))
    if openalex_id is None:
        return None
    raw_authorships = data.get("authorships", [])
    if not isinstance(raw_authorships, list):
        return None
    authorships: list[OpenAlexAuthorship] = []
    for raw in raw_authorships:
        parsed = _parse_authorship(raw)
        if parsed is None:
            return None
        authorships.append(parsed)
    doi = _opt_str(data.get("doi"))
    if doi is not None and doi.lower().startswith(_DOI_URL_PREFIX):
        doi = doi[len(_DOI_URL_PREFIX) :]
    year = data.get("publication_year")
    best = data.get("best_oa_location")
    pdf = _opt_str(best.get("pdf_url")) if isinstance(best, dict) else None
    return OpenAlexWork(
        openalex_id,
        doi,
        _opt_str(data.get("title")),
        _opt_str(data.get("publication_date")),
        year if isinstance(year, int) and not isinstance(year, bool) else None,
        _opt_str(data.get("type")),
        _location_urls(data),
        pdf,
        rebuild_abstract(data.get("abstract_inverted_index")),
        tuple(authorships),
    )


def _encode_work(w: OpenAlexWork) -> dict[str, JsonValue]:
    return {
        "openalex_id": w.openalex_id,
        "doi": w.doi,
        "title": w.title,
        "publication_date": w.publication_date,
        "publication_year": w.publication_year,
        "type": w.type,
        "location_urls": list(w.location_urls),
        "open_access_pdf_url": w.open_access_pdf_url,
        "abstract": w.abstract,
        "authorships": [
            {
                "position": a.position,
                "author_id": a.author_id,
                "name": a.name,
                "orcid": a.orcid,
                "raw_affiliation_strings": list(a.raw_affiliation_strings),
            }
            for a in w.authorships
        ],
    }


def _decode_work(data: JsonValue) -> OpenAlexWork:
    if not isinstance(data, dict):
        raise TypeError("work payload")
    urls = data["location_urls"]
    auths = data["authorships"]
    year = data["publication_year"]
    if not isinstance(urls, list) or not isinstance(auths, list):
        raise TypeError("work payload")
    authorships: list[OpenAlexAuthorship] = []
    for a in auths:
        if not isinstance(a, dict) or not isinstance(a["raw_affiliation_strings"], list):
            raise TypeError("authorship payload")
        authorships.append(
            OpenAlexAuthorship(
                str(a["position"]),
                str(a["author_id"]),
                str(a["name"]),
                _opt_str(a["orcid"]),
                tuple(str(s) for s in a["raw_affiliation_strings"]),
            )
        )
    return OpenAlexWork(
        str(data["openalex_id"]),
        _opt_str(data["doi"]),
        _opt_str(data["title"]),
        _opt_str(data["publication_date"]),
        year if isinstance(year, int) else None,
        _opt_str(data["type"]),
        tuple(str(u) for u in urls),
        _opt_str(data["open_access_pdf_url"]),
        _opt_str(data["abstract"]),
        tuple(authorships),
    )


def _encode_author(a: OpenAlexAuthor) -> JsonValue:
    return {"author_id": a.author_id, "name": a.name, "orcid": a.orcid}


def _decode_author(data: JsonValue) -> OpenAlexAuthor:
    if not isinstance(data, dict):
        raise TypeError("author payload")
    return OpenAlexAuthor(str(data["author_id"]), str(data["name"]), _opt_str(data["orcid"]))


def _encode_institution(i: OpenAlexInstitution) -> JsonValue:
    return {"institution_id": i.institution_id, "name": i.name}


def _decode_institution(data: JsonValue) -> OpenAlexInstitution:
    if not isinstance(data, dict):
        raise TypeError("institution payload")
    return OpenAlexInstitution(str(data["institution_id"]), str(data["name"]))


def _normalize_openalex_id(value: str) -> str | InvalidInput:
    text = value.strip()
    if text.lower().startswith(_OPENALEX_URL_PREFIX):
        text = text[len(_OPENALEX_URL_PREFIX) :]
    if not _OPENALEX_ID_RE.fullmatch(text):
        return InvalidInput("openalex_id", "expected W<digits> or an openalex.org URL")
    return text.upper()


class OpenAlexClient:
    """Read-only OpenAlex lookups. Results are cached for the OpenAlex TTL (R10).

    `contact_email` is sent as the polite-pool `mailto` parameter and is never
    part of `Provenance.request_url` or of a cache key (R7.6).
    """

    def __init__(
        self,
        fetcher: Fetcher,
        cache: ResultCache | None,
        ttls: CacheTtls,
        now: Callable[[], datetime],
        contact_email: str = "",
    ) -> None:
        self._fetcher = fetcher
        self._cache = cache
        self._ttls = ttls
        self._now = now
        self._mailto = contact_email.strip()

    def _provenance(self, url: str, params: dict[str, str]) -> Provenance:
        query = f"?{urlencode(params)}" if params else ""
        return Provenance(SOURCE, f"{url}{query}", self._now(), False)

    def _get_one[T](
        self,
        path: str,
        params: dict[str, str],
        key: str,
        parse: Callable[[JsonValue], T | None],
        decode: Callable[[JsonValue], T],
        encode: Callable[[T], JsonValue],
        not_found: str,
    ) -> Result[T]:
        url = f"{API_URL}/{path}"
        sent = dict(params)
        if self._mailto:
            sent["mailto"] = self._mailto

        def fetch() -> Result[T]:
            outcome = self._fetcher.get_json(SOURCE, url, sent)
            if not isinstance(outcome, FetchOk):
                return outcome
            value = parse(outcome.value)
            if value is None:
                return _bad()
            return Ok(value, self._provenance(url, params))

        result = cached_call(self._cache, self._ttls, SOURCE, key, fetch, decode, encode)
        if isinstance(result, NotFound):
            return NotFound(SOURCE, not_found)
        return result

    def work(
        self,
        *,
        doi: str | None = None,
        arxiv_id: str | None = None,
        openalex_id: str | None = None,
    ) -> Result[OpenAlexWork]:
        """Work by DOI, arXiv ID or OpenAlex ID; exactly one must be given (R7.1)."""
        given = [v for v in (doi, arxiv_id, openalex_id) if v is not None]
        if len(given) != 1:
            return InvalidInput("work", "give exactly one of doi, arxiv_id, openalex_id")
        if doi is not None:
            valid = validate_doi(doi)
            if isinstance(valid, InvalidInput):
                return valid
            path, key = f"works/{_DOI_URL_PREFIX}{valid}", f"work|doi|{valid}"
        elif arxiv_id is not None:
            checked = validate_arxiv_id(arxiv_id)
            if isinstance(checked, InvalidInput):
                return checked
            bare = re.sub(r"v\d+$", "", checked)
            arxiv_doi = f"10.48550/arxiv.{bare.lower()}"
            path, key = f"works/{_DOI_URL_PREFIX}{arxiv_doi}", f"work|doi|{arxiv_doi}"
        else:
            assert openalex_id is not None
            norm = _normalize_openalex_id(openalex_id)
            if isinstance(norm, InvalidInput):
                return norm
            path, key = f"works/{norm}", f"work|id|{norm}"
        return self._get_one(
            path, {}, key, parse_work, _decode_work, _encode_work, "no OpenAlex work found"
        )

    def author_by_orcid(self, orcid: str) -> Result[OpenAlexAuthor]:
        """Author by ORCID iD (R7.2)."""
        valid = validate_orcid(orcid)
        if isinstance(valid, InvalidInput):
            return valid

        def parse(data: JsonValue) -> OpenAlexAuthor | None:
            if not isinstance(data, dict):
                return None
            author_id = _opt_str(data.get("id"))
            if author_id is None:
                return None
            return OpenAlexAuthor(
                author_id, _opt_str(data.get("display_name")) or "", _opt_str(data.get("orcid"))
            )

        return self._get_one(
            f"authors/https://orcid.org/{valid}",
            {},
            f"author|orcid|{valid}",
            parse,
            _decode_author,
            _encode_author,
            "no OpenAlex author for this ORCID iD",
        )

    def institution_by_ror(self, ror_id: str) -> Result[OpenAlexInstitution]:
        """Institution by ROR ID (R7.3)."""
        valid = validate_ror(ror_id)
        if isinstance(valid, InvalidInput):
            return valid

        def parse(data: JsonValue) -> OpenAlexInstitution | None:
            if not isinstance(data, dict):
                return None
            inst_id = _opt_str(data.get("id"))
            if inst_id is None:
                return None
            return OpenAlexInstitution(inst_id, _opt_str(data.get("display_name")) or "")

        return self._get_one(
            f"institutions/https://ror.org/{valid}",
            {},
            f"institution|ror|{valid}",
            parse,
            _decode_institution,
            _encode_institution,
            "no OpenAlex institution for this ROR ID",
        )
