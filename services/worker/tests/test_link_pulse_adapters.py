"""Tests for the Postgres adapters and RegistryFindingSink of link-pulse.

Covers link-pulse R1.1, R1.2, R4.3, R7.1, R8.1, R9.2, R10.5, R10.6 and R13.1.

The ``db``-marked tests run on a fresh migrated database of their own, with an admin connection
inserting synthetic fixtures and a separate ``necro_link_pulse`` connection driving the adapters
through the real grants, row-level-security policies and triggers.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, date, datetime
from typing import Any, cast

import psycopg
import pytest
from test_link_pulse_store import STORE_SCENARIOS

from necromancer_worker.core.db import DbRole
from necromancer_worker.core.migrate import allow_set_role, apply_migrations, fresh_database
from necromancer_worker.link_pulse import adapters
from necromancer_worker.link_pulse.adapters import (
    PgArtifactReader,
    PgLinkCheckStore,
    RegistryFindingSink,
)
from necromancer_worker.link_pulse.artifacts import ArtifactReader
from necromancer_worker.link_pulse.findings import FindingSink, InMemoryFindingSink
from necromancer_worker.link_pulse.store import (
    InMemoryLinkCheckStore,
    LinkCheckStore,
    LostRowImmutable,
)
from necromancer_worker.link_pulse.types import (
    CheckResult,
    LinkArtifact,
    LinkState,
    Reason,
    Transition,
)

Conn = psycopg.Connection[Any]
db = pytest.mark.db

SHA_A = "a" * 64
SHA_B = "b" * 64
T0 = datetime(2026, 2, 3, 12, 0, tzinfo=UTC)


def _uid() -> str:
    return str(uuid.uuid4())


class _StubRegistryError(Exception):
    """Stub error whose class is named ``RegistryError`` for unit tests."""


_StubRegistryError.__name__ = "RegistryError"


class _StubRegistry:
    """Minimal registry exposing ``get_finding_sink(role)`` for unit tests."""

    def __init__(self, sink: FindingSink | None = None) -> None:
        self.sink = sink
        self.roles: list[DbRole] = []
        self.error: Exception | None = None

    def get_finding_sink(self, role: DbRole) -> FindingSink:
        self.roles.append(role)
        if self.error is not None:
            raise self.error
        if self.sink is None:
            raise _StubRegistryError("no finding sink is registered")
        return self.sink


@pytest.fixture(scope="module")
def adapter_db() -> Iterator[str]:
    """A fresh migrated database used only by this test module."""
    admin_url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    with fresh_database(admin_url) as url, psycopg.connect(url) as conn:
        apply_migrations(conn)
        conn.commit()
        yield url


@pytest.fixture
def admin(adapter_db: str) -> Iterator[Conn]:
    """Autocommit admin connection for inserting fixtures and inspecting tables directly."""
    with psycopg.connect(adapter_db, autocommit=True) as conn:
        yield conn


@pytest.fixture
def link_pulse_conn(adapter_db: str) -> Iterator[Conn]:
    """Connection acting as role ``necro_link_pulse`` with UTC timezone, as in production."""
    with psycopg.connect(adapter_db) as conn:
        conn.execute("SET TimeZone TO 'UTC'")
        allow_set_role(conn, DbRole.LINK_PULSE.value)
        conn.execute("SET ROLE necro_link_pulse")
        conn.commit()
        yield conn


@pytest.fixture
def pg_store(link_pulse_conn: Conn) -> PgLinkCheckStore:
    return PgLinkCheckStore(link_pulse_conn)


@pytest.fixture
def pg_reader(link_pulse_conn: Conn) -> PgArtifactReader:
    return PgArtifactReader(link_pulse_conn)


def _insert_paper(
    admin: Conn,
    *,
    doi: str | None = None,
    arxiv_id: str | None = None,
    openalex_id: str | None = None,
    publication_date: date | None = None,
) -> str:
    row = admin.execute(
        "INSERT INTO public.papers (doi, arxiv_id, openalex_id, title, publication_date) "
        "VALUES (%s, %s, %s, 'Synthetic link-pulse study', %s) RETURNING id::text",
        (doi, arxiv_id, openalex_id, publication_date),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _insert_artifact(
    admin: Conn,
    paper_id: str,
    *,
    kind: str,
    source: str,
    url: str,
    normalized_url: str | None = None,
    repo_path: str | None = None,
) -> str:
    row = admin.execute(
        "INSERT INTO public.artifacts "
        "(paper_id, kind, source, url, normalized_url, repo_path, discovery_step) "
        "VALUES (%s::uuid, %s, %s, %s, %s, %s, 'synthetic') RETURNING id::text",
        (paper_id, kind, source, url, normalized_url or url, repo_path),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _insert_download(admin: Conn, artifact_id: str, url: str, sha256: str | None) -> None:
    admin.execute(
        "INSERT INTO engine.downloads (run_id, artifact_id, url, size, sha256) "
        "VALUES (%s::uuid, %s::uuid, %s, 128, %s)",
        (_uid(), artifact_id, url, sha256),
    )


def test_adapters_satisfy_protocols() -> None:
    """Covers link-pulse R1.1. Adapters satisfy their declared Protocols."""
    conn = cast("Conn", object())
    store: LinkCheckStore = PgLinkCheckStore(conn)
    reader: ArtifactReader = PgArtifactReader(conn)
    sink_getter: Callable[[], FindingSink | None] = RegistryFindingSink(_StubRegistry())
    assert isinstance(store, PgLinkCheckStore)
    assert isinstance(reader, PgArtifactReader)
    assert callable(sink_getter)


def test_registry_finding_sink_resolves_at_call_time() -> None:
    """Covers link-pulse R7.1. RegistryFindingSink calls get_finding_sink(LINK_PULSE) per call."""
    stub = _StubRegistry()
    lookup = RegistryFindingSink(stub)
    assert lookup() is None

    first = InMemoryFindingSink()
    stub.sink = first
    assert lookup() is first

    second = InMemoryFindingSink()
    stub.sink = second
    assert lookup() is second

    stub.sink = None
    assert lookup() is None
    assert stub.roles == [DbRole.LINK_PULSE] * 4

    stub.error = RuntimeError("unexpected provider failure")
    with pytest.raises(RuntimeError, match="unexpected provider failure"):
        lookup()

    assert RegistryFindingSink(None)() is None


def test_from_env_connects_as_link_pulse_role(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers link-pulse R1.2. Adapter from_env factories open connections as necro_link_pulse."""
    calls: list[tuple[DbRole, Mapping[str, str] | None]] = []
    fake_conn = cast("Conn", object())

    def fake_connect(role: DbRole, *, env: Mapping[str, str] | None = None) -> Conn:
        calls.append((role, env))
        return fake_conn

    monkeypatch.setattr(adapters, "connect", fake_connect)
    env = {"NECRO_DB_URL_LINK_PULSE": "postgresql://necro_link_pulse@localhost/synthetic"}
    store = PgLinkCheckStore.from_env(env)
    reader = PgArtifactReader.from_env(env)
    assert store._conn is fake_conn
    assert reader._conn is fake_conn
    assert calls == [(DbRole.LINK_PULSE, env), (DbRole.LINK_PULSE, env)]


@db
@pytest.mark.parametrize("name", sorted(STORE_SCENARIOS))
def test_pg_store_matches_in_memory_store(pg_store: PgLinkCheckStore, name: str) -> None:
    """Covers link-pulse R1.2. Every store scenario gives the same result on Postgres and memory."""
    scenario = STORE_SCENARIOS[name]
    expected = scenario(InMemoryLinkCheckStore())
    actual = scenario(pg_store)
    assert actual == expected


@db
def test_pg_store_lost_trigger_refuses_replace_and_keeps_connection_healthy(
    admin: Conn, pg_store: PgLinkCheckStore
) -> None:
    """Covers link-pulse R10.6. Replacing a lost row fires the trigger and raises cleanly."""
    run_id, artifact_id, paper_id = _uid(), _uid(), _uid()
    url = f"https://example.org/{_uid()}/missing.csv"
    admin.execute(
        "INSERT INTO engine.link_checks "
        "(run_id, artifact_id, paper_id, url, normalized_url, kind, source, state, reason, "
        "hops, checked_at, duration_ms, lost, transition) "
        "VALUES (%s::uuid, %s::uuid, %s::uuid, %s, %s, 'data', 'other', 'dead', 'http_404', "
        "'[]'::jsonb, %s, 10, true, 'first_check')",
        (run_id, artifact_id, paper_id, url, url, T0),
    )
    artifact = LinkArtifact(
        artifact_id=artifact_id,
        paper_id=paper_id,
        kind="data",
        source="other",
        url=url,
        normalized_url=url,
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=None,
        file_name="missing.csv",
        checksum=None,
    )
    replacement = CheckResult(
        state=LinkState.ALIVE,
        reason=Reason.HTTP_2XX,
        hops=(),
        final_url=url,
        per_source={},
        overall=None,
        unavailable_sources=(),
        lost=False,
        new_address=None,
        recovery_source=None,
        recovery_ref=None,
        evidence={},
        rejected_candidates=(),
        reference_state=None,
        transition=Transition.CAME_BACK,
        checked_at=T0,
        duration_ms=5,
    )
    with pytest.raises(LostRowImmutable):
        pg_store.put(run_id, artifact, replacement, replace=True)

    # Transaction rolled back cleanly, so subsequent reads succeed and the lost row is unchanged.
    stored = pg_store.row(run_id, artifact_id)
    assert stored is not None
    assert stored.result.state is LinkState.DEAD
    assert stored.result.lost is True
    assert stored.result.reason == "http_404"


@db
def test_pg_store_delete_run_removes_only_target_run_rows(
    admin: Conn, pg_store: PgLinkCheckStore
) -> None:
    """Covers link-pulse R13.1. delete_run deletes only the target run's rows, even if lost."""
    r1, r2, a1, a2, p1 = _uid(), _uid(), _uid(), _uid(), _uid()
    art1 = LinkArtifact(
        artifact_id=a1,
        paper_id=p1,
        kind="data",
        source="other",
        url="https://example.org/one.csv",
        normalized_url="https://example.org/one.csv",
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=None,
        file_name="one.csv",
        checksum=None,
    )
    art2 = LinkArtifact(
        artifact_id=a2,
        paper_id=p1,
        kind="code",
        source="github",
        url="https://github.com/example-org/example-repo",
        normalized_url="https://github.com/example-org/example-repo",
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=None,
        file_name="example-repo",
        checksum=None,
    )
    lost_result = CheckResult(
        state=LinkState.DEAD,
        reason=Reason.HTTP_404,
        hops=(),
        final_url=None,
        per_source={},
        overall=None,
        unavailable_sources=(),
        lost=True,
        new_address=None,
        recovery_source=None,
        recovery_ref=None,
        evidence={},
        rejected_candidates=(),
        reference_state=None,
        transition=Transition.FIRST_CHECK,
        checked_at=T0,
        duration_ms=1,
    )
    alive_result = CheckResult(
        state=LinkState.ALIVE,
        reason=Reason.HTTP_2XX,
        hops=(),
        final_url=None,
        per_source={},
        overall=None,
        unavailable_sources=(),
        lost=False,
        new_address=None,
        recovery_source=None,
        recovery_ref=None,
        evidence={},
        rejected_candidates=(),
        reference_state=None,
        transition=Transition.FIRST_CHECK,
        checked_at=T0,
        duration_ms=1,
    )
    pg_store.put(r1, art1, lost_result, replace=False)
    pg_store.put(r1, art2, alive_result, replace=False)
    pg_store.put(r2, art1, alive_result, replace=False)

    assert pg_store.delete_run(r1) == 2

    remaining_r1 = admin.execute(
        "SELECT count(*) FROM engine.link_checks WHERE run_id = %s::uuid", (r1,)
    ).fetchone()
    remaining_r2 = admin.execute(
        "SELECT count(*) FROM engine.link_checks WHERE run_id = %s::uuid", (r2,)
    ).fetchone()
    assert remaining_r1 == (0,)
    assert remaining_r2 == (1,)


@db
def test_pg_artifact_reader_reads_metadata_file_names_and_checksums(
    admin: Conn, pg_reader: PgArtifactReader
) -> None:
    """Covers link-pulse R1.1. Reader loads papers, artifacts, file names and download checksums."""
    doi = f"10.5555/synthetic-{_uid()}"
    arxiv_id = f"2501.{uuid.uuid4().int % 100000:05d}"
    pub_date = date(2023, 6, 15)
    paper_id = _insert_paper(admin, doi=doi, arxiv_id=arxiv_id, publication_date=pub_date)
    other_paper_id = _insert_paper(admin, openalex_id=f"https://openalex.org/W{uuid.uuid4().hex}")

    # 1. Code artifact with trailing slash (no file name) and no downloads.
    code_url = "https://github.com/example-org/example-repo/"
    code_id = _insert_artifact(
        admin,
        paper_id,
        kind="code",
        source="github",
        url=code_url,
        normalized_url="https://github.com/example-org/example-repo",
    )

    # 2. Data artifact with percent-encoded file name, query string, agreeing downloads + a NULL.
    agree_url = "https://example.org/files/table%20one.csv?download=1"
    agree_id = _insert_artifact(
        admin,
        paper_id,
        kind="data",
        source="zenodo",
        url=agree_url,
        normalized_url="https://example.org/files/table%20one.csv",
    )
    _insert_download(admin, agree_id, agree_url, SHA_A)
    _insert_download(admin, agree_id, agree_url, SHA_A)
    _insert_download(admin, agree_id, agree_url, None)

    # 3. Supplementary artifact with disagreeing download checksums -> checksum must be None (R4.3).
    disagree_url = "https://example.org/files/supplement.zip"
    disagree_id = _insert_artifact(
        admin,
        paper_id,
        kind="supplementary",
        source="other",
        url=disagree_url,
    )
    _insert_download(admin, disagree_id, disagree_url, SHA_A)
    _insert_download(admin, disagree_id, disagree_url, SHA_B)

    # 4. Notebook artifact with repo_path and only NULL sha256 downloads -> checksum is None.
    nb_url = "https://github.com/example-org/example-repo/blob/main/nb/run.ipynb"
    nb_id = _insert_artifact(
        admin,
        paper_id,
        kind="notebook",
        source="github",
        url=nb_url,
        repo_path="nb/run.ipynb",
    )
    _insert_download(admin, nb_id, nb_url, None)

    # 5. Another paper's artifact (no DOI/arXiv/date) must not bleed into paper_id's list.
    other_art_id = _insert_artifact(
        admin,
        other_paper_id,
        kind="data",
        source="code",
        url="https://example.org/other.tsv",
    )
    _insert_download(admin, other_art_id, "https://example.org/other.tsv", SHA_B)

    items = pg_reader.artifacts_for_paper(paper_id)
    by_id = {item.artifact_id: item for item in items}
    assert set(by_id) == {code_id, agree_id, disagree_id, nb_id}

    assert by_id[code_id] == LinkArtifact(
        artifact_id=code_id,
        paper_id=paper_id,
        kind="code",
        source="github",
        url=code_url,
        normalized_url="https://github.com/example-org/example-repo",
        repo_path=None,
        paper_doi=doi,
        paper_arxiv_id=arxiv_id,
        publication_date=pub_date,
        file_name=None,
        checksum=None,
    )
    assert by_id[agree_id].file_name == "table one.csv"
    assert by_id[agree_id].checksum == SHA_A
    assert by_id[disagree_id].file_name == "supplement.zip"
    assert by_id[disagree_id].checksum is None
    assert by_id[nb_id].repo_path == "nb/run.ipynb"
    assert by_id[nb_id].file_name == "run.ipynb"
    assert by_id[nb_id].checksum is None

    # Single-artifact lookup matches list output and handles nullable paper fields and unknown IDs.
    assert pg_reader.artifact(agree_id) == by_id[agree_id]
    other = pg_reader.artifact(other_art_id)
    assert other == LinkArtifact(
        artifact_id=other_art_id,
        paper_id=other_paper_id,
        kind="data",
        source="code",
        url="https://example.org/other.tsv",
        normalized_url="https://example.org/other.tsv",
        repo_path=None,
        paper_doi=None,
        paper_arxiv_id=None,
        publication_date=None,
        file_name="other.tsv",
        checksum=SHA_B,
    )
    assert pg_reader.artifacts_for_paper(_uid()) == []
    assert pg_reader.artifact(_uid()) is None


@db
def test_link_pulse_role_only_reads_papers_artifacts_and_downloads(
    admin: Conn, link_pulse_conn: Conn, pg_reader: PgArtifactReader
) -> None:
    """Covers link-pulse R4.3. Adapter connection runs as necro_link_pulse with read-only grants."""
    paper_id = _insert_paper(admin, doi=f"10.5555/ro-{_uid()}")
    artifact_id = _insert_artifact(
        admin,
        paper_id,
        kind="data",
        source="other",
        url="https://example.org/ro.csv",
    )
    _insert_download(admin, artifact_id, "https://example.org/ro.csv", SHA_A)

    loaded = pg_reader.artifact(artifact_id)
    assert loaded is not None and loaded.checksum == SHA_A

    for statement, params in (
        ("UPDATE public.papers SET title = 'changed' WHERE id = %s::uuid", (paper_id,)),
        ("DELETE FROM public.artifacts WHERE id = %s::uuid", (artifact_id,)),
        ("DELETE FROM engine.downloads WHERE artifact_id = %s::uuid", (artifact_id,)),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            link_pulse_conn.execute(statement, params)
        link_pulse_conn.rollback()
