"""OpenAlex client tests with MockTransport and synthetic JSON. Covers R7.1, R7.2, R7.3, R7.6."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx

from necromancer_mcp.cache import CacheTtls, ResultCache
from necromancer_mcp.config import McpSettings
from necromancer_mcp.openalex import OpenAlexClient, rebuild_abstract
from necromancer_mcp.results import InvalidInput, NotFound, Ok
from necromancer_mcp.transport import Fetcher, HttpPolicy, RateLimiter

NOW = datetime(2026, 1, 1, tzinfo=UTC)
ORCID = "0000-0002-1825-0097"
ROR = "01abcde23"


def _work() -> dict[str, object]:
    return {
        "id": "https://openalex.org/W111",
        "doi": "https://doi.org/10.1234/synthetic",
        "title": "Synthetic work",
        "publication_date": "2020-05-06",
        "publication_year": 2020,
        "type": "article",
        "primary_location": {"landing_page_url": "https://example.org/a", "pdf_url": None},
        "best_oa_location": {
            "landing_page_url": "https://example.org/a",
            "pdf_url": "https://example.org/a.pdf",
        },
        "locations": [
            {"landing_page_url": "https://example.org/b", "pdf_url": "https://example.org/b.pdf"},
            {"landing_page_url": None, "pdf_url": None},
        ],
        "abstract_inverted_index": {"world": [1], "hello": [0], "again": [2, 3]},
        "referenced_works": ["https://openalex.org/W9"],
        "authorships": [
            {
                "author_position": "first",
                "author": {
                    "id": "https://openalex.org/A1",
                    "display_name": "Synthetic Person",
                    "orcid": f"https://orcid.org/{ORCID}",
                },
                "raw_affiliation_strings": ["Synthetic Lab, Nowhere"],
            }
        ],
    }


class Router:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def make(router: Router, email: str = "") -> OpenAlexClient:
    limiter = RateLimiter(
        McpSettings(min_intervals_s={"openalex": 0.0}),
        clock=lambda: 0.0,
        sleep=lambda s: None,
    )
    fetcher = Fetcher(
        HttpPolicy(),
        limiter,
        transport=httpx.MockTransport(router),
        sleep=lambda s: None,
        now=lambda: NOW,
    )
    return OpenAlexClient(fetcher, None, CacheTtls(), lambda: NOW, email)


def test_work_by_doi_collects_locations_and_abstract() -> None:
    """Covers R7.1: location URLs from all three fields, abstract, authorships."""
    router = Router(lambda r: httpx.Response(200, json=_work()))
    result = make(router).work(doi="DOI:10.1234/Synthetic")
    assert isinstance(result, Ok)
    work = result.value
    assert "works/https://doi.org/10.1234/synthetic" in str(router.requests[0].url)
    assert work.openalex_id == "https://openalex.org/W111"
    assert work.doi == "10.1234/synthetic"
    assert work.location_urls == (
        "https://example.org/a",
        "https://example.org/a.pdf",
        "https://example.org/b",
        "https://example.org/b.pdf",
    )
    assert work.open_access_pdf_url == "https://example.org/a.pdf"
    assert work.abstract == "hello world again again"
    assert work.authorships[0].raw_affiliation_strings == ("Synthetic Lab, Nowhere",)
    assert work.authorships[0].orcid == f"https://orcid.org/{ORCID}"


def test_work_by_arxiv_id_uses_arxiv_doi() -> None:
    """Covers R7.1: an arXiv ID maps to the 10.48550/arxiv DOI, version dropped."""
    router = Router(lambda r: httpx.Response(200, json=_work()))
    result = make(router).work(arxiv_id="2101.01234v2")
    assert isinstance(result, Ok)
    assert "works/https://doi.org/10.48550/arxiv.2101.01234" in str(router.requests[0].url)


def test_work_by_openalex_id() -> None:
    """Covers R7.1: lookup by OpenAlex ID, URL form accepted."""
    router = Router(lambda r: httpx.Response(200, json=_work()))
    result = make(router).work(openalex_id="https://openalex.org/w111")
    assert isinstance(result, Ok)
    assert router.requests[0].url.path == "/works/W111"


def test_work_without_abstract_is_none() -> None:
    """Covers R7.1: no inverted index gives abstract None."""
    body = _work()
    del body["abstract_inverted_index"]
    result = make(Router(lambda r: httpx.Response(200, json=body))).work(doi="10.1234/x")
    assert isinstance(result, Ok)
    assert result.value.abstract is None


def test_abstract_rebuilt_in_word_order() -> None:
    """Covers R7.1: words are placed by position, not by dict order."""
    assert rebuild_abstract({"c": [2], "a": [0], "b": [1]}) == "a b c"
    assert rebuild_abstract({}) is None
    assert rebuild_abstract(None) is None


def test_work_not_found() -> None:
    """Covers R7.1: a 404 is not_found."""
    router = Router(lambda r: httpx.Response(404, json={}))
    assert isinstance(make(router).work(doi="10.1234/none"), NotFound)


def test_work_invalid_input_makes_no_request() -> None:
    """Covers R7.1: bad or ambiguous input is invalid_input without a request."""
    router = Router(lambda r: httpx.Response(200, json=_work()))
    client = make(router)
    assert isinstance(client.work(doi="nope"), InvalidInput)
    assert isinstance(client.work(openalex_id="X1"), InvalidInput)
    assert isinstance(client.work(), InvalidInput)
    assert isinstance(client.work(doi="10.1234/x", arxiv_id="2101.01234"), InvalidInput)
    assert router.requests == []


def test_author_by_orcid() -> None:
    """Covers R7.2: author ID, name and ORCID iD."""
    body = {
        "id": "https://openalex.org/A1",
        "display_name": "Synthetic Person",
        "orcid": f"https://orcid.org/{ORCID}",
    }
    router = Router(lambda r: httpx.Response(200, json=body))
    result = make(router).author_by_orcid(ORCID)
    assert isinstance(result, Ok)
    assert result.value.author_id == "https://openalex.org/A1"
    assert result.value.name == "Synthetic Person"
    assert result.value.orcid == f"https://orcid.org/{ORCID}"
    assert f"authors/https://orcid.org/{ORCID}" in str(router.requests[0].url)


def test_author_not_found_and_invalid() -> None:
    """Covers R7.2: not_found for an unknown ORCID iD; bad checksum is invalid_input."""
    router = Router(lambda r: httpx.Response(404, json={}))
    client = make(router)
    assert isinstance(client.author_by_orcid(ORCID), NotFound)
    count = len(router.requests)
    assert isinstance(client.author_by_orcid("0000-0002-1825-0098"), InvalidInput)
    assert len(router.requests) == count


def test_institution_by_ror() -> None:
    """Covers R7.3: institution ID and name, or not_found."""
    body = {"id": "https://openalex.org/I5", "display_name": "Synthetic University"}
    router = Router(lambda r: httpx.Response(200, json=body))
    result = make(router).institution_by_ror(f"https://ror.org/{ROR}")
    assert isinstance(result, Ok)
    assert result.value.institution_id == "https://openalex.org/I5"
    assert result.value.name == "Synthetic University"
    missing = Router(lambda r: httpx.Response(404, json={}))
    assert isinstance(make(missing).institution_by_ror(ROR), NotFound)


def test_mailto_sent_but_not_in_provenance() -> None:
    """Covers R7.6: mailto is a request parameter and absent from request_url."""
    router = Router(lambda r: httpx.Response(200, json=_work()))
    result = make(router, "lab@example.org").work(doi="10.1234/synthetic")
    assert isinstance(result, Ok)
    assert router.requests[0].url.params["mailto"] == "lab@example.org"
    assert "mailto" not in result.provenance.request_url
    assert "example.org" not in result.provenance.request_url.replace("doi.org", "")


def test_no_mailto_when_not_configured() -> None:
    """Covers R7.6: without a contact e-mail no mailto parameter is sent."""
    router = Router(lambda r: httpx.Response(200, json=_work()))
    make(router).work(doi="10.1234/synthetic")
    assert "mailto" not in router.requests[0].url.params


def test_work_with_null_or_missing_author_id_parses_cleanly(tmp_path: Path) -> None:
    """Covers R7.1: authorships with null/missing author.id do not reject the work."""
    body = _work()
    body["authorships"] = [
        {
            "author_position": "first",
            "author": {"id": None, "display_name": "Unlinked First", "orcid": None},
            "raw_affiliation_strings": ["Synthetic Dept"],
        },
        {
            "author_position": "middle",
            "author": {"display_name": "Missing Id"},
            "raw_affiliation_strings": None,
        },
        {
            "author_position": "middle",
            "author": None,
            "raw_author_name": "Raw Name Only",
            "raw_affiliation_strings": [],
        },
        "malformed-entry",
        {
            "author_position": "last",
            "author": {
                "id": "https://openalex.org/A2",
                "display_name": "Linked Last",
                "orcid": f"https://orcid.org/{ORCID}",
            },
            "raw_affiliation_strings": ["Synthetic Lab"],
        },
    ]
    router = Router(lambda r: httpx.Response(200, json=body))
    limiter = RateLimiter(
        McpSettings(min_intervals_s={"openalex": 0.0}),
        clock=lambda: 0.0,
        sleep=lambda s: None,
    )
    fetcher = Fetcher(
        HttpPolicy(),
        limiter,
        transport=httpx.MockTransport(router),
        sleep=lambda s: None,
        now=lambda: NOW,
    )
    cache = ResultCache(tmp_path / "cache", now=lambda: NOW)
    client = OpenAlexClient(fetcher, cache, CacheTtls(), lambda: NOW)

    first = client.work(doi="10.1234/synthetic")
    cached = client.work(doi="10.1234/synthetic")
    assert isinstance(first, Ok)
    assert isinstance(cached, Ok)
    assert cached.provenance.from_cache is True
    assert len(router.requests) == 1
    for work in (first.value, cached.value):
        got = [
            (a.position, a.author_id, a.name, a.raw_affiliation_strings) for a in work.authorships
        ]
        assert got == [
            ("first", None, "Unlinked First", ("Synthetic Dept",)),
            ("middle", None, "Missing Id", ()),
            ("middle", None, "Raw Name Only", ()),
            ("last", "https://openalex.org/A2", "Linked Last", ("Synthetic Lab",)),
        ]


def test_open_access_pdf_falls_back_to_oa_location_when_best_oa_has_no_pdf() -> None:
    """Covers R7.1: fallback from best_oa_location.pdf_url=None to is_oa=True locations[]."""
    body = _work()
    body["primary_location"] = {
        "is_oa": True,
        "landing_page_url": "https://journal.example.org/1",
        "pdf_url": None,
    }
    body["best_oa_location"] = {
        "is_oa": True,
        "landing_page_url": "https://journal.example.org/1",
        "pdf_url": None,
    }
    body["locations"] = [
        {"is_oa": False, "pdf_url": "https://closed.example.org/paywalled.pdf"},
        {"is_oa": True, "pdf_url": "ftp://invalid.example.org/not-http.pdf"},
        {"is_oa": True, "pdf_url": ""},
        {"is_oa": None, "pdf_url": "https://unknown.example.org/maybe.pdf"},
        {"is_oa": True, "pdf_url": "https://repo.example.org/oa-copy.pdf"},
    ]
    result = make(Router(lambda r: httpx.Response(200, json=body))).work(doi="10.1234/synthetic")
    assert isinstance(result, Ok)
    assert result.value.open_access_pdf_url == "https://repo.example.org/oa-copy.pdf"


def test_open_access_pdf_falls_back_to_primary_location_when_is_oa() -> None:
    """Covers R7.1: primary_location with is_oa=True and valid PDF URL is used."""
    body = _work()
    body["best_oa_location"] = None
    body["primary_location"] = {
        "is_oa": True,
        "landing_page_url": "https://journal.example.org/1",
        "pdf_url": "https://journal.example.org/1.pdf",
    }
    body["locations"] = []
    result = make(Router(lambda r: httpx.Response(200, json=body))).work(doi="10.1234/synthetic")
    assert isinstance(result, Ok)
    assert result.value.open_access_pdf_url == "https://journal.example.org/1.pdf"


def test_open_access_pdf_ignores_paywalled_locations() -> None:
    """Covers R7.1: closed/paywalled locations never populate open_access_pdf_url."""
    body = _work()
    body["best_oa_location"] = None
    body["open_access"] = {"is_oa": False}
    body["primary_location"] = {"is_oa": False, "pdf_url": "https://closed.example.org/a.pdf"}
    body["locations"] = [
        {"is_oa": False, "pdf_url": "https://closed.example.org/a.pdf"},
        {"pdf_url": "https://closed.example.org/missing-flag.pdf"},
    ]
    result = make(Router(lambda r: httpx.Response(200, json=body))).work(doi="10.1234/synthetic")
    assert isinstance(result, Ok)
    assert result.value.open_access_pdf_url is None
