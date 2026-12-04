"""MCP server: one tool per library operation, named ``<client>_<method>``.

Every tool returns ``to_json(result)``. List tools cap the page size at
``settings.page_limit`` and return ``next_cursor`` (R11.3). Download tools take a relative
name and refuse any path that resolves outside ``settings.download_dir`` (R11.5).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from necromancer_mcp.client import Necromancer
from necromancer_mcp.config import McpSettings
from necromancer_mcp.results import InvalidInput, JsonValue, to_json
from necromancer_mcp.wayback import WaybackSnapshot

type ToolFn = Callable[..., dict[str, JsonValue]]

SERVER_NAME = "necromancer-mcp"


def _invalid(field: str, detail: str) -> dict[str, JsonValue]:
    return to_json(InvalidInput(field, detail))


def _parse_time(value: str) -> datetime | None:
    """ISO 8601 text to an aware UTC datetime; None if it does not parse."""
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _resolve_download(settings: McpSettings, name: str) -> Path | InvalidInput:
    """Map a relative ``name`` to a path inside the download directory (R11.5)."""
    if not name or name != name.strip() or "\x00" in name:
        return InvalidInput("name", "expected a non-empty relative file name")
    candidate = Path(name)
    if candidate.is_absolute() or candidate.drive or candidate.root:
        return InvalidInput("name", "must be relative to the download directory")
    root = settings.download_dir.resolve()
    target = (root / candidate).resolve()
    if target == root or not target.is_relative_to(root):
        return InvalidInput("name", "resolves outside the download directory")
    return target


def build_tools(client: Necromancer, settings: McpSettings) -> dict[str, ToolFn]:
    """The tool functions by name. Covers R1.1, R1.2, R11.2-R11.5."""

    def cap(requested: int | None) -> int:
        limit = settings.page_limit
        return limit if requested is None else max(1, min(requested, limit))

    def at_time(
        field: str, value: str | None
    ) -> tuple[datetime | None, dict[str, JsonValue] | None]:
        if value is None:
            return None, None
        parsed = _parse_time(value)
        if parsed is None:
            return None, _invalid(field, "expected an ISO 8601 date or date-time")
        return parsed, None

    def wayback_closest(url: str, at: str, status_class: str | None = None) -> dict[str, JsonValue]:
        """Closest Wayback snapshot of a URL to a date."""
        when, bad = at_time("at", at)
        if bad is not None or when is None:
            return bad or _invalid("at", "required")
        return to_json(client.wayback.closest(url, when, status_class))

    def wayback_snapshots(
        url: str,
        start: str | None = None,
        end: str | None = None,
        status_class: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict[str, JsonValue]:
        """List Wayback snapshots of a URL between two dates, one page."""
        first, bad = at_time("start", start)
        if bad is not None:
            return bad
        last, bad = at_time("end", end)
        if bad is not None:
            return bad
        return to_json(client.wayback.snapshots(url, first, last, status_class, cursor, cap(limit)))

    def wayback_raw_url(snapshot_url: str) -> dict[str, JsonValue]:
        """Raw-bytes URL (no Wayback page frame) for a snapshot URL."""
        snapshot = WaybackSnapshot("", "", "", "", snapshot_url)
        raw = client.wayback.raw_url(snapshot)
        if isinstance(raw, InvalidInput):
            return to_json(raw)
        return {"status": "ok", "value": raw}

    def swh_origin(url: str) -> dict[str, JsonValue]:
        """Software Heritage origin record for a repository URL."""
        return to_json(client.swh.origin(url))

    def swh_visits(
        url: str, cursor: str | None = None, limit: int | None = None
    ) -> dict[str, JsonValue]:
        """List Software Heritage visits of an origin, one page."""
        return to_json(client.swh.visits(url, cursor, cap(limit)))

    def swh_snapshot_at(url: str, before: str | None = None) -> dict[str, JsonValue]:
        """Software Heritage snapshot of an origin at or before a date."""
        when, bad = at_time("before", before)
        if bad is not None:
            return bad
        return to_json(client.swh.snapshot_at(url, when))

    def swh_path_in_snapshot(
        url: str, path: str, before: str | None = None
    ) -> dict[str, JsonValue]:
        """Find a file path in the Software Heritage snapshot of an origin."""
        when, bad = at_time("before", before)
        if bad is not None:
            return bad
        return to_json(client.swh.path_in_snapshot(url, path, when))

    def swh_download_directory(swhid: str, name: str) -> dict[str, JsonValue]:
        """Download a Software Heritage directory archive into the download directory."""
        dest = _resolve_download(settings, name)
        if isinstance(dest, InvalidInput):
            return to_json(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        return to_json(client.swh.download_directory(swhid, dest))

    def zenodo_record(record_id_or_doi: str) -> dict[str, JsonValue]:
        """Zenodo record by record ID or DOI, with its files."""
        return to_json(client.zenodo.record(record_id_or_doi))

    def zenodo_search_related(identifier: str, cursor: str | None = None) -> dict[str, JsonValue]:
        """List Zenodo records related to an identifier, one page."""
        return to_json(client.zenodo.search_related(identifier, cursor))

    def arxiv_metadata(arxiv_id: str) -> dict[str, JsonValue]:
        """arXiv metadata: title, authors, abstract, DOI and versions."""
        return to_json(client.arxiv.metadata(arxiv_id))

    def arxiv_download_source(arxiv_id: str, name: str) -> dict[str, JsonValue]:
        """Download the arXiv source archive into the download directory."""
        dest = _resolve_download(settings, name)
        if isinstance(dest, InvalidInput):
            return to_json(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        return to_json(client.arxiv.download_source(arxiv_id, dest))

    def arxiv_download_pdf(arxiv_id: str, name: str) -> dict[str, JsonValue]:
        """Download the arXiv PDF into the download directory."""
        dest = _resolve_download(settings, name)
        if isinstance(dest, InvalidInput):
            return to_json(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        return to_json(client.arxiv.download_pdf(arxiv_id, dest))

    def openalex_work(
        doi: str | None = None, arxiv_id: str | None = None, openalex_id: str | None = None
    ) -> dict[str, JsonValue]:
        """OpenAlex work by exactly one of DOI, arXiv ID or OpenAlex ID."""
        return to_json(client.openalex.work(doi=doi, arxiv_id=arxiv_id, openalex_id=openalex_id))

    def openalex_author_by_orcid(orcid: str) -> dict[str, JsonValue]:
        """OpenAlex author by ORCID iD."""
        return to_json(client.openalex.author_by_orcid(orcid))

    def openalex_institution_by_ror(ror_id: str) -> dict[str, JsonValue]:
        """OpenAlex institution by ROR ID."""
        return to_json(client.openalex.institution_by_ror(ror_id))

    def openalex_works_of_author(
        author_id: str, cursor: str | None = None, per_page: int | None = None
    ) -> dict[str, JsonValue]:
        """List works of an OpenAlex author, one page."""
        return to_json(client.openalex.works_of_author(author_id, cursor, cap(per_page)))

    def openalex_works_of_institution(
        institution_id: str, cursor: str | None = None, per_page: int | None = None
    ) -> dict[str, JsonValue]:
        """List works of an OpenAlex institution, one page."""
        return to_json(client.openalex.works_of_institution(institution_id, cursor, cap(per_page)))

    def openalex_works_by_raw_affiliation(
        institution_id: str,
        affiliation: str,
        cursor: str | None = None,
        per_page: int | None = None,
    ) -> dict[str, JsonValue]:
        """List works of an institution whose raw affiliation text matches, one page."""
        return to_json(
            client.openalex.works_by_raw_affiliation(
                institution_id, affiliation, cursor, cap(per_page)
            )
        )

    def openalex_works_referencing_url(
        url: str, cursor: str | None = None, per_page: int | None = None
    ) -> dict[str, JsonValue]:
        """List works that reference a URL, one page."""
        return to_json(client.openalex.works_referencing_url(url, cursor, cap(per_page)))

    functions: tuple[ToolFn, ...] = (
        wayback_closest,
        wayback_snapshots,
        wayback_raw_url,
        swh_origin,
        swh_visits,
        swh_snapshot_at,
        swh_path_in_snapshot,
        swh_download_directory,
        zenodo_record,
        zenodo_search_related,
        arxiv_metadata,
        arxiv_download_source,
        arxiv_download_pdf,
        openalex_work,
        openalex_author_by_orcid,
        openalex_institution_by_ror,
        openalex_works_of_author,
        openalex_works_of_institution,
        openalex_works_by_raw_affiliation,
        openalex_works_referencing_url,
    )
    return {fn.__name__: fn for fn in functions}


def build_server(client: Necromancer, settings: McpSettings) -> MCPServer:
    """Register every tool on one MCP server. Covers R1.1, R1.2, R11.2."""
    server = MCPServer(SERVER_NAME)
    for name, fn in build_tools(client, settings).items():
        description = (fn.__doc__ or name).strip().splitlines()[0]
        tool: Any = fn
        server.add_tool(tool, name=name, description=description, structured_output=False)
    return server
