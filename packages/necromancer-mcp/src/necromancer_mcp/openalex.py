"""OpenAlex client: works, authors and institutions by identifier (R7)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode, urlsplit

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
from necromancer_mcp.validate import (
    validate_arxiv_id,
    validate_doi,
    validate_orcid,
    validate_ror,
    validate_url,
)

SOURCE: Source = "openalex"
API_URL = "https://api.openalex.org"
_OPENALEX_ID_RE = re.compile(r"[WAIwai]\d{1,20}")
_OPENALEX_URL_PREFIX = "https://openalex.org/"
_DOI_URL_PREFIX = "https://doi.org/"


@dataclass(frozen=True)
class OpenAlexAuthorship:
    position: str
    author_id: str | None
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


def _valid_pdf_url(loc: JsonValue) -> str | None:
    if not isinstance(loc, dict):
        return None
    raw = _opt_str(loc.get("pdf_url"))
    if raw is None:
        return None
    checked = validate_url(raw)
    return checked if isinstance(checked, str) else None


def _open_access_pdf_url(data: dict[str, JsonValue]) -> str | None:
    """Best open-access HTTP(S) PDF URL, falling back from best_oa_location to locations[]."""
    best = data.get("best_oa_location")
    if isinstance(best, dict) and best.get("is_oa") is not False:
        pdf = _valid_pdf_url(best)
        if pdf is not None:
            return pdf

    candidates: list[dict[str, JsonValue]] = []
    primary = data.get("primary_location")
    if isinstance(primary, dict):
        candidates.append(primary)
    extra = data.get("locations")
    if isinstance(extra, list):
        candidates.extend(loc for loc in extra if isinstance(loc, dict))

    for loc in candidates:
        if loc.get("is_oa") is True:
            pdf = _valid_pdf_url(loc)
            if pdf is not None:
                return pdf

    oa_block = data.get("open_access")
    work_closed = isinstance(oa_block, dict) and oa_block.get("is_oa") is False
    if not work_closed:
        for loc in candidates:
            if loc.get("is_oa") is None:
                pdf = _valid_pdf_url(loc)
                if pdf is not None:
                    return pdf
    return None


def _parse_authorship(raw: JsonValue) -> OpenAlexAuthorship | None:
    if not isinstance(raw, dict):
        return None
    author = raw.get("author")
    if author is not None and not isinstance(author, dict):
        return None
    author_dict = author if isinstance(author, dict) else {}
    author_id = _opt_str(author_dict.get("id")) or None
    affil = raw.get("raw_affiliation_strings")
    if affil is None:
        affil_items: tuple[str, ...] = ()
    elif isinstance(affil, list):
        affil_items = tuple(a for a in affil if isinstance(a, str))
    else:
        return None
    name = _opt_str(author_dict.get("display_name")) or _opt_str(raw.get("raw_author_name")) or ""
    return OpenAlexAuthorship(
        _opt_str(raw.get("author_position")) or "",
        author_id,
        name,
        _opt_str(author_dict.get("orcid")),
        affil_items,
    )


def parse_work(data: JsonValue) -> OpenAlexWork | None:
    """Parse one OpenAlex work object; None means a malformed one. `referenced_works` is ignored."""
    if not isinstance(data, dict):
        return None
    openalex_id = _opt_str(data.get("id"))
    if openalex_id is None:
        return None
    raw_authorships = data.get("authorships", [])
    if raw_authorships is None:
        raw_authorships = []
    if not isinstance(raw_authorships, list):
        return None
    authorships: list[OpenAlexAuthorship] = []
    for raw in raw_authorships:
        parsed = _parse_authorship(raw)
        if parsed is not None:
            authorships.append(parsed)
    doi = _opt_str(data.get("doi"))
    if doi is not None and doi.lower().startswith(_DOI_URL_PREFIX):
        doi = doi[len(_DOI_URL_PREFIX) :]
    year = data.get("publication_year")
    pdf = _open_access_pdf_url(data)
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
                _opt_str(a.get("author_id")) or None,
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

    def _page(
        self,
        key_kind: str,
        filter_expr: str,
        cursor: str | None,
        per_page: int,
        keep: Callable[[OpenAlexWork], bool] | None = None,
    ) -> Result[Page[OpenAlexWork]]:
        """One cursor page of `works` for a filter; `keep` drops works after parsing."""
        if not 1 <= per_page <= 200:
            return InvalidInput("per_page", "must be between 1 and 200")
        start = cursor if cursor else "*"
        params = {"filter": filter_expr, "per-page": str(per_page), "cursor": start}

        def parse(data: JsonValue) -> Page[OpenAlexWork] | None:
            if not isinstance(data, dict):
                return None
            results = data.get("results")
            meta = data.get("meta")
            if not isinstance(results, list) or not isinstance(meta, dict):
                return None
            works: list[OpenAlexWork] = []
            for raw in results:
                work = parse_work(raw)
                if work is None:
                    return None
                if keep is None or keep(work):
                    works.append(work)
            return Page(tuple(works), _opt_str(meta.get("next_cursor")))

        key = f"{key_kind}|{filter_expr}|{per_page}|{start}"
        return self._get_one("works", params, key, parse, _decode_page, _encode_page, "no works")

    def works_of_author(
        self, author_id: str, cursor: str | None = None, per_page: int = 50
    ) -> Result[Page[OpenAlexWork]]:
        """One page of works by an OpenAlex author ID, filter `author.id` (R7.4)."""
        norm = _normalize_entity_id(author_id, "A", "author_id")
        if isinstance(norm, InvalidInput):
            return norm
        return self._page("works_author", f"author.id:{norm}", cursor, per_page)

    def works_of_institution(
        self, institution_id: str, cursor: str | None = None, per_page: int = 50
    ) -> Result[Page[OpenAlexWork]]:
        """One page of works of an OpenAlex institution, filter `institutions.id` (R7.4)."""
        norm = _normalize_entity_id(institution_id, "I", "institution_id")
        if isinstance(norm, InvalidInput):
            return norm
        return self._page("works_institution", f"institutions.id:{norm}", cursor, per_page)

    def works_by_raw_affiliation(
        self,
        institution_id: str,
        affiliation: str,
        cursor: str | None = None,
        per_page: int = 50,
    ) -> Result[Page[OpenAlexWork]]:
        """Works of an institution whose raw affiliation text matches (R7.5)."""
        norm = _normalize_entity_id(institution_id, "I", "institution_id")
        if isinstance(norm, InvalidInput):
            return norm
        text = " ".join(affiliation.replace(",", " ").replace("|", " ").split())
        if not text:
            return InvalidInput("affiliation", "must not be empty")
        expr = f"institutions.id:{norm},raw_affiliation_strings.search:{text}"
        return self._page("works_affiliation", expr, cursor, per_page)

    def works_referencing_url(
        self, url: str, cursor: str | None = None, per_page: int = 50
    ) -> Result[Page[OpenAlexWork]]:
        """Works whose full text matches a URL, kept only if the URL is in a DOI link,
        a location URL or the abstract (R7.7). Host is case-insensitive; a trailing
        slash and `.git` are ignored."""
        valid = validate_url(url)
        if isinstance(valid, InvalidInput):
            return valid
        target = _host_and_path(valid)
        if target is None:
            return InvalidInput("url", "expected an http(s) URL with a host")
        host, path = target

        def keep(work: OpenAlexWork) -> bool:
            texts = list(work.location_urls)
            if work.doi:
                texts.append(f"{_DOI_URL_PREFIX}{work.doi}")
            if work.abstract:
                texts.append(work.abstract)
            return any(_contains_url(t, host, path) for t in texts)

        query = " ".join(valid.replace(",", " ").split())
        return self._page("works_url", f"fulltext.search:{query}", cursor, per_page, keep)


def _normalize_entity_id(value: str, letter: str, field: str) -> str | InvalidInput:
    text = value.strip()
    if text.lower().startswith(_OPENALEX_URL_PREFIX):
        text = text[len(_OPENALEX_URL_PREFIX) :]
    if not re.fullmatch(rf"{letter}\d{{1,20}}", text, re.IGNORECASE):
        return InvalidInput(field, f"expected {letter}<digits> or an openalex.org URL")
    return text.upper()


def _encode_page(page: Page[OpenAlexWork]) -> JsonValue:
    return {"items": [_encode_work(w) for w in page.items], "next_cursor": page.next_cursor}


def _decode_page(data: JsonValue) -> Page[OpenAlexWork]:
    if not isinstance(data, dict) or not isinstance(data["items"], list):
        raise TypeError("page payload")
    return Page(tuple(_decode_work(w) for w in data["items"]), _opt_str(data["next_cursor"]))


def _host_and_path(url: str) -> tuple[str, str] | None:
    """Lowercase host and path without trailing slash and `.git`."""
    parts = urlsplit(url)
    if not parts.hostname:
        return None
    path = parts.path.rstrip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    return parts.hostname.lower(), path.rstrip("/")


def _contains_url(text: str, host: str, path: str) -> bool:
    """True if `text` holds `host` (any case) directly followed by `path` (exact case)."""
    lowered = text.lower()
    start = 0
    while (at := lowered.find(host, start)) != -1:
        end = at + len(host)
        if text.startswith(path, end):
            return True
        start = at + 1
    return False


def iter_pages[T](
    first: Callable[[str | None], Result[Page[T]]],
) -> Iterator[T | NotFound | Unavailable | InvalidInput]:
    """Yield every item of every page in order, following `next_cursor` (R7.4).

    `first` fetches the page for a cursor (None for the first page). The first
    page that is not `Ok` is yielded as it is, and iteration stops.
    """
    cursor: str | None = None
    while True:
        result = first(cursor)
        if not isinstance(result, Ok):
            yield result
            return
        yield from result.value.items
        if not result.value.next_cursor:
            return
        cursor = result.value.next_cursor
