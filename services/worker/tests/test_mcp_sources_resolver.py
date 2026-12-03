"""Worker adapter for the resolver's sources, over the library with a mock transport.

Covers necromancer-mcp R1.1, R2.5, R7.4. Every response is synthetic and no request leaves the
process.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from necromancer_mcp import McpSettings, Necromancer

from necromancer_worker.mcp_sources.resolver import (
    McpArxivSource,
    McpOpenAlexSource,
    McpSoftwareHeritageSource,
    McpZenodoSource,
    ResolverMcpSources,
    resolver_sources,
    to_lookup,
)
from necromancer_worker.resolver.sources import (
    ArxivSource,
    NotFound,
    OpenAlexSource,
    OpenAlexWork,
    SoftwareHeritageSource,
    SourceUnavailable,
    SwhSnapshot,
    ZenodoSource,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
ORCID = "0000-0002-1825-0097"
ROR = "01abcde23"
ORIGIN = "https://example.org/synthetic/repo"
DIR_HEX = "d" * 40
SNAP_HEX = "a" * 40
REV_HEX = "b" * 40

Handler = Callable[[httpx.Request], httpx.Response]


def _client(tmp_path: Path, handler: Handler) -> Necromancer:
    return Necromancer(
        McpSettings(cache_dir=tmp_path / "cache", min_intervals_s={}),
        transport=httpx.MockTransport(handler),
        sleep=lambda _seconds: None,
        now=lambda: NOW,
    )


def _work_json(number: int, *, kind: str = "article") -> dict[str, object]:
    return {
        "id": f"https://openalex.org/W{number}",
        "doi": f"https://doi.org/10.1234/synthetic.{number}",
        "title": f"Synthetic work {number}",
        "publication_date": "2020-05-06",
        "publication_year": 2020,
        "type": kind,
        "primary_location": {"landing_page_url": "https://example.org/a", "pdf_url": None},
        "best_oa_location": {"landing_page_url": None, "pdf_url": "https://example.org/a.pdf"},
        "locations": [],
        "authorships": [
            {
                "author_position": "first",
                "author": {
                    "id": "https://openalex.org/A1",
                    "display_name": "Synthetic Person",
                    "orcid": f"https://orcid.org/{ORCID}",
                },
                "raw_affiliation_strings": ["Synthetic Lab"],
            },
            {
                "author_position": "last",
                "author": {"id": "https://openalex.org/A2", "display_name": "Other Person"},
                "raw_affiliation_strings": [],
            },
        ],
    }


def _json(body: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


# --- Protocol acceptance ---------------------------------------------------------------------


def test_adapters_are_accepted_where_the_protocols_are_expected(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1: each adapter satisfies its resolver Protocol.

    The Protocols are not ``runtime_checkable``, so mypy checks the typed assignments below and
    the loop checks that every Protocol method exists and is callable.
    """
    client = _client(tmp_path, lambda _request: _json({}))
    openalex: OpenAlexSource = McpOpenAlexSource(client.openalex)
    arxiv: ArxivSource = McpArxivSource(client.arxiv)
    zenodo: ZenodoSource = McpZenodoSource(client.zenodo)
    swh: SoftwareHeritageSource = McpSoftwareHeritageSource(client.swh)
    expected = {
        openalex: (
            "work",
            "author_by_orcid",
            "institution_by_ror",
            "works_of_author",
            "works_of_institution",
            "works_referencing_url",
        ),
        arxiv: ("metadata", "download_source"),
        zenodo: ("record",),
        swh: ("snapshot_at", "download_directory"),
    }
    for source, names in expected.items():
        for name in names:
            assert callable(getattr(source, name))
    client.close()


def test_resolver_sources_holds_the_four_sources(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1: the frozen holder has the field names of resolver's Sources."""
    client = _client(tmp_path, lambda _request: _json({}))
    sources = resolver_sources(client)
    assert isinstance(sources, ResolverMcpSources)
    assert [f.name for f in dataclasses.fields(sources)] == [
        "openalex",
        "arxiv",
        "zenodo",
        "software_heritage",
    ]
    assert isinstance(sources.openalex, McpOpenAlexSource)
    assert isinstance(sources.arxiv, McpArxivSource)
    assert isinstance(sources.zenodo, McpZenodoSource)
    assert isinstance(sources.software_heritage, McpSoftwareHeritageSource)
    with pytest.raises(dataclasses.FrozenInstanceError):
        sources.openalex = sources.openalex  # type: ignore[misc]
    client.close()


# --- The four result kinds -------------------------------------------------------------------


def test_ok_maps_to_the_resolver_record(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1: Ok becomes the resolver record, field by field."""
    client = _client(tmp_path, lambda _request: _json(_work_json(7)))
    result = McpOpenAlexSource(client.openalex).work(doi="10.1234/synthetic.7")
    assert isinstance(result, OpenAlexWork)
    assert result.doi == "10.1234/synthetic.7"
    assert result.arxiv_id is None
    assert result.openalex_id == "https://openalex.org/W7"
    assert result.title == "Synthetic work 7"
    assert result.publication_date == date(2020, 5, 6)
    assert result.is_journal_date is True
    assert result.open_access_pdf_url == "https://example.org/a.pdf"
    assert [(a.position, a.author_name, a.openalex_author_id) for a in result.authorships] == [
        (1, "Synthetic Person", "https://openalex.org/A1"),
        (2, "Other Person", "https://openalex.org/A2"),
    ]
    assert result.authorships[0].orcid == f"https://orcid.org/{ORCID}"
    assert result.authorships[0].raw_affiliations == ("Synthetic Lab",)
    assert "https://example.org/a" in result.referenced_urls
    client.close()


def test_preprint_has_no_journal_date(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1: a preprint's date is not offered as the journal date."""
    body = _work_json(8, kind="preprint")
    body["doi"] = "https://doi.org/10.48550/arXiv.2001.00001"
    client = _client(tmp_path, lambda _request: _json(body))
    result = McpOpenAlexSource(client.openalex).work(openalex_id="W8")
    assert isinstance(result, OpenAlexWork)
    assert result.arxiv_id == "2001.00001"
    assert result.is_journal_date is False
    client.close()


def test_not_found_maps_to_not_found(tmp_path: Path) -> None:
    """Covers necromancer-mcp R2.5: a 404 is NotFound(service)."""
    client = _client(tmp_path, lambda _request: httpx.Response(404))
    assert McpOpenAlexSource(client.openalex).author_by_orcid(ORCID) == NotFound("openalex")
    assert McpZenodoSource(client.zenodo).record("123") == NotFound("zenodo")
    client.close()


def test_unavailable_maps_to_source_unavailable_never_not_found(tmp_path: Path) -> None:
    """Covers necromancer-mcp R2.5: outages and odd answers are never "not found"."""
    for status, reason in ((503, "http_5xx"), (429, "rate_limited"), (418, "unexpected_response")):

        def answer(_request: httpx.Request, code: int = status) -> httpx.Response:
            return httpx.Response(code)

        client = _client(tmp_path / str(status), answer)
        result = McpOpenAlexSource(client.openalex).author_by_orcid(ORCID)
        assert result == SourceUnavailable("openalex", reason)
        client.close()


def test_transport_error_is_source_unavailable(tmp_path: Path) -> None:
    """Covers necromancer-mcp R2.5: a timeout is "could not be checked"."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("synthetic timeout", request=request)

    client = _client(tmp_path, handler)
    result = McpZenodoSource(client.zenodo).record("123")
    assert result == SourceUnavailable("zenodo", "timeout")
    client.close()


def test_invalid_input_maps_to_source_unavailable_and_logs_an_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers necromancer-mcp R2.5: InvalidInput is a resolver bug, not "not found"."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _json({})

    client = _client(tmp_path, handler)
    with caplog.at_level(logging.ERROR, logger="necromancer_worker.mcp_sources.resolver"):
        result = McpOpenAlexSource(client.openalex).author_by_orcid("not-an-orcid")
    assert isinstance(result, SourceUnavailable)
    assert result.service == "openalex"
    assert any(r.levelno == logging.ERROR for r in caplog.records)
    assert requests == []
    client.close()


def test_work_tries_the_next_identifier_only_after_not_found(tmp_path: Path) -> None:
    """Covers necromancer-mcp R2.5: DOI 404 falls back to the arXiv ID; an outage does not."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "10.1234" in str(request.url):
            return httpx.Response(404)
        return _json(_work_json(9))

    client = _client(tmp_path, handler)
    source = McpOpenAlexSource(client.openalex)
    found = source.work(doi="10.1234/missing", arxiv_id="2001.00001")
    assert isinstance(found, OpenAlexWork)
    assert len(seen) == 2
    assert "10.48550/arxiv.2001.00001" in seen[1]
    client.close()

    down = _client(tmp_path / "down", lambda _request: httpx.Response(503))
    result = McpOpenAlexSource(down.openalex).work(doi="10.1234/x", arxiv_id="2001.00001")
    assert result == SourceUnavailable("openalex", "http_5xx")
    down.close()


def test_to_lookup_maps_the_four_kinds_and_an_unreadable_value(
    tmp_path: Path,
) -> None:
    """Covers necromancer-mcp R2.5: to_lookup is total over the library's results."""
    from necromancer_mcp import InvalidInput, Ok, Provenance, Unavailable
    from necromancer_mcp import NotFound as McpNotFound

    prov = Provenance("openalex", "https://api.openalex.org/x", NOW, False)
    assert to_lookup(Ok(2, prov), lambda n: n * 2, "svc") == 4
    assert to_lookup(McpNotFound("openalex", "gone"), lambda n: n, "svc") == NotFound("svc")
    assert to_lookup(Unavailable("openalex", "timeout", 5), lambda n: n, "svc") == (
        SourceUnavailable("svc", "timeout")
    )
    assert to_lookup(InvalidInput("doi", "bad"), lambda n: n, "svc") == (
        SourceUnavailable("svc", "invalid_input")
    )


# --- Lists ------------------------------------------------------------------------------------


def _paged_author_handler(unavailable_cursor: str | None = None) -> Handler:
    pages = {
        "*": ([1, 2], "c2"),
        "c2": ([3], "c3"),
        "c3": ([4, 5], None),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.openalex.org"
        assert request.url.params["filter"] == "author.id:A1"
        cursor = request.url.params["cursor"]
        if cursor == unavailable_cursor:
            return httpx.Response(503)
        numbers, nxt = pages[cursor]
        return _json(
            {
                "results": [_work_json(n) for n in numbers],
                "meta": {"next_cursor": nxt},
            }
        )

    return handler


def test_three_page_author_work_list_is_complete(tmp_path: Path) -> None:
    """Covers necromancer-mcp R7.4: every page is read, in order."""
    client = _client(tmp_path, _paged_author_handler())
    result = McpOpenAlexSource(client.openalex).works_of_author("https://openalex.org/A1")
    assert isinstance(result, list)
    assert [w.openalex_id for w in result] == [f"https://openalex.org/W{n}" for n in range(1, 6)]
    client.close()


def test_one_unavailable_page_gives_source_unavailable(tmp_path: Path) -> None:
    """Covers necromancer-mcp R7.4: a later failing page never yields a partial list."""
    client = _client(tmp_path, _paged_author_handler(unavailable_cursor="c3"))
    result = McpOpenAlexSource(client.openalex).works_of_author("A1")
    assert result == SourceUnavailable("openalex", "http_5xx")
    client.close()


def test_empty_list_is_an_empty_list(tmp_path: Path) -> None:
    """Covers necromancer-mcp R7.4: an author with no works is [] and not "not found"."""
    client = _client(tmp_path, lambda _r: _json({"results": [], "meta": {"next_cursor": None}}))
    assert McpOpenAlexSource(client.openalex).works_of_institution("I9") == []
    client.close()


def test_malformed_list_id_is_unavailable_with_an_error_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers necromancer-mcp R2.5: InvalidInput on a list call is logged and not "not found"."""
    client = _client(tmp_path, lambda _r: _json({}))
    with caplog.at_level(logging.ERROR, logger="necromancer_worker.mcp_sources.resolver"):
        result = McpOpenAlexSource(client.openalex).works_of_author("not an id")
    assert result == SourceUnavailable("openalex", "invalid_input")
    assert any(r.levelno == logging.ERROR for r in caplog.records)
    client.close()


def test_works_referencing_url_keeps_only_confirmed_works(tmp_path: Path) -> None:
    """Covers necromancer-mcp R7.4: the library's URL filter still applies through the adapter."""
    hit = _work_json(1)
    hit["primary_location"] = {"landing_page_url": ORIGIN, "pdf_url": None}
    miss = _work_json(2)

    def handler(request: httpx.Request) -> httpx.Response:
        return _json({"results": [hit, miss], "meta": {"next_cursor": None}})

    client = _client(tmp_path, handler)
    result = McpOpenAlexSource(client.openalex).works_referencing_url(ORIGIN)
    assert isinstance(result, list)
    assert [w.openalex_id for w in result] == ["https://openalex.org/W1"]
    client.close()


def test_institution_by_ror_maps_ids(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1: the ROR ID is the bare one, the OpenAlex ID the full one."""
    body = {"id": "https://openalex.org/I5", "display_name": "Synthetic Institute"}
    client = _client(tmp_path, lambda _r: _json(body))
    result = McpOpenAlexSource(client.openalex).institution_by_ror(f"https://ror.org/{ROR}")
    assert not isinstance(result, NotFound | SourceUnavailable)
    assert result.openalex_id == "https://openalex.org/I5"
    assert result.display_name == "Synthetic Institute"
    assert result.ror_id == ROR
    client.close()


# --- arXiv, Zenodo, Software Heritage -------------------------------------------------------

ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2001.00001v2</id>
    <title>Synthetic title</title>
    <summary>Synthetic abstract.</summary>
    <published>2020-01-02T03:04:05Z</published>
    <updated>2020-02-03T04:05:06Z</updated>
    <author><name>Synthetic Person</name></author>
    <arxiv:doi>10.1234/synthetic.1</arxiv:doi>
  </entry>
</feed>
"""
EMPTY_ATOM = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'


def test_arxiv_metadata_and_download(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1: arXiv metadata maps to dates; the source lands in dest."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/query":
            return httpx.Response(200, text=ATOM)
        assert request.url.path == "/e-print/2001.00001"
        return httpx.Response(200, content=b"synthetic archive bytes")

    client = _client(tmp_path, handler)
    source = McpArxivSource(client.arxiv)
    record = source.metadata("2001.00001")
    assert not isinstance(record, NotFound | SourceUnavailable)
    assert record.title == "Synthetic title"
    assert record.doi == "10.1234/synthetic.1"
    assert [(v.version, v.submitted) for v in record.versions] == [
        (1, date(2020, 1, 2)),
        (2, date(2020, 2, 3)),
    ]
    dest = tmp_path / "out" / "source.tar.gz"
    assert source.download_source("2001.00001", dest) == dest
    assert dest.read_bytes() == b"synthetic archive bytes"
    client.close()


def test_arxiv_empty_feed_is_not_found_and_outage_is_unavailable(tmp_path: Path) -> None:
    """Covers necromancer-mcp R2.5: an empty feed is NotFound; a 5xx is SourceUnavailable."""
    client = _client(tmp_path, lambda _r: httpx.Response(200, text=EMPTY_ATOM))
    assert McpArxivSource(client.arxiv).metadata("2001.00001") == NotFound("arxiv")
    client.close()
    down = _client(tmp_path / "down", lambda _r: httpx.Response(500))
    source = McpArxivSource(down.arxiv)
    assert source.metadata("2001.00001") == SourceUnavailable("arxiv", "http_5xx")
    assert source.download_source("2001.00001", tmp_path / "x") == SourceUnavailable(
        "arxiv", "http_5xx"
    )
    down.close()


def test_zenodo_record_maps_files_and_related_ids(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1: Zenodo file links become file_urls."""
    body = {
        "id": 4242,
        "doi": "10.5281/zenodo.4242",
        "metadata": {
            "title": "Synthetic dataset",
            "publication_date": "2020-01-01",
            "related_identifiers": [{"identifier": ORIGIN}],
        },
        "files": [
            {
                "key": "data.csv",
                "size": 12,
                "checksum": "md5:00",
                "links": {"self": "https://zenodo.org/api/files/x/data.csv"},
            }
        ],
    }
    client = _client(tmp_path, lambda _r: _json(body))
    result = McpZenodoSource(client.zenodo).record("4242")
    assert not isinstance(result, NotFound | SourceUnavailable)
    assert result.record_id == "4242"
    assert result.doi == "10.5281/zenodo.4242"
    assert result.file_urls == ("https://zenodo.org/api/files/x/data.csv",)
    assert result.related_identifiers == (ORIGIN,)
    client.close()


def _swh_handler(vault_state: str = "done") -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/visits/" in path:
            return _json(
                [
                    {"date": "2020-03-01T00:00:00+00:00", "status": "full", "snapshot": SNAP_HEX},
                    {"date": "2021-03-01T00:00:00+00:00", "status": "partial", "snapshot": None},
                ]
            )
        if path.startswith("/api/1/snapshot/"):
            return _json(
                {
                    "branches": {
                        "HEAD": {"target_type": "alias", "target": "refs/heads/main"},
                        "refs/heads/main": {"target_type": "revision", "target": REV_HEX},
                    }
                }
            )
        if path.startswith("/api/1/revision/"):
            return _json({"directory": DIR_HEX})
        if path.endswith("/raw/"):
            return httpx.Response(200, content=b"synthetic directory archive")
        assert path.startswith("/api/1/vault/flat/")
        assert request.method == "POST"
        return _json(
            {
                "status": vault_state,
                "fetch_url": "https://archive.softwareheritage.org/api/1/vault/flat/x/raw/",
            }
        )

    return handler


def test_swh_snapshot_and_vault_download(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1: the snapshot's swhid is the directory the Vault cooks."""
    client = _client(tmp_path, _swh_handler())
    source = McpSoftwareHeritageSource(client.swh)
    snapshot = source.snapshot_at(ORIGIN, datetime(2021, 1, 1, tzinfo=UTC))
    assert isinstance(snapshot, SwhSnapshot)
    assert snapshot.swhid == f"swh:1:dir:{DIR_HEX}"
    assert snapshot.origin_url == ORIGIN
    assert snapshot.visit_date == datetime(2020, 3, 1, tzinfo=UTC)
    dest = tmp_path / "vault" / "dir.tar.gz"
    assert source.download_directory(snapshot.swhid, dest) == dest
    assert dest.read_bytes() == b"synthetic directory archive"
    client.close()


def test_swh_origin_without_a_visit_is_not_found(tmp_path: Path) -> None:
    """Covers necromancer-mcp R2.5: a 404 origin is NotFound; an outage is SourceUnavailable."""
    client = _client(tmp_path, lambda _r: httpx.Response(404))
    result = McpSoftwareHeritageSource(client.swh).snapshot_at(ORIGIN, None)
    assert result == NotFound("software_heritage")
    client.close()
    down = _client(tmp_path / "down", lambda _r: httpx.Response(502))
    source = McpSoftwareHeritageSource(down.swh)
    assert source.snapshot_at(ORIGIN, None) == SourceUnavailable("software_heritage", "http_5xx")
    down.close()


def test_swh_vault_failure_is_unavailable_and_wrong_swhid_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Covers necromancer-mcp R2.5: a failed cooking is "could not be checked"."""
    client = _client(tmp_path, _swh_handler(vault_state="failed"))
    source = McpSoftwareHeritageSource(client.swh)
    failed = source.download_directory(f"swh:1:dir:{DIR_HEX}", tmp_path / "f")
    assert failed == SourceUnavailable("software_heritage", "unexpected_response")
    with caplog.at_level(logging.ERROR, logger="necromancer_worker.mcp_sources.resolver"):
        bad = source.download_directory("swh:1:cnt:" + DIR_HEX, tmp_path / "g")
    assert bad == SourceUnavailable("software_heritage", "invalid_input")
    assert any(r.levelno == logging.ERROR for r in caplog.records)
    client.close()


def test_responses_stay_synthetic_json(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1: the mock transport sees the library's own request headers."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json(_work_json(3))

    client = _client(tmp_path, handler)
    McpOpenAlexSource(client.openalex).work(openalex_id="W3")
    assert seen[0].headers["User-Agent"].startswith("NotebookNecromancer/")
    assert json.loads(json.dumps(_work_json(3)))["id"] == "https://openalex.org/W3"
    client.close()
