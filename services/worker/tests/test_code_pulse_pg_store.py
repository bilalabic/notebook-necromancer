"""Tests for PgCodePulseStore (needs a Postgres test database for the `db` tests)."""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from necromancer_worker.code_pulse.cleanup import CleanupDeps, cleanup_confidential_run
from necromancer_worker.code_pulse.environment import EnvPlan, build_environment
from necromancer_worker.code_pulse.notebooks import record_notebooks, select_notebooks
from necromancer_worker.code_pulse.pg_store import PgCodePulseStore
from necromancer_worker.code_pulse.sandbox.runner import InstallResult
from necromancer_worker.code_pulse.sandbox.spec import RunMounts
from necromancer_worker.code_pulse.snapshot import (
    MISSING_CODE_LABEL,
    Ports,
    SnapshotContext,
    SnapshotStatus,
    fetch_snapshot,
)
from necromancer_worker.code_pulse.testing import (
    FakeCodeSource,
    FakeLinkChecker,
    FakePackageIndex,
    FakePaperStore,
    FakeRepo,
    FakeSandboxRunner,
)
from necromancer_worker.code_pulse.timemachine import lock_hash
from necromancer_worker.code_pulse.types import (
    Artifact,
    Cell,
    CellRecord,
    CellStatus,
    Commit,
    EnvironmentRecord,
    ExecutionResult,
    InstallPath,
    LinkResult,
    PaperInfo,
    ReasonCode,
    RevisionChoice,
    RevisionRole,
    RevisionSource,
)

db = pytest.mark.db


@pytest.fixture
def database_url() -> Iterator[str]:
    """Fresh database with every migration applied; skips without a test database."""
    url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    psycopg = pytest.importorskip("psycopg")
    migrate = pytest.importorskip("necromancer_worker.core.migrate")
    with (
        migrate.fresh_database(url) as database_url,
        psycopg.connect(database_url) as conn,
    ):
        migrate.apply_migrations(conn)
        conn.commit()
        yield database_url


def _open(database_url: str) -> PgCodePulseStore:
    """A store on its own connection, acting as the code-pulse role."""
    psycopg = pytest.importorskip("psycopg")
    migrate = pytest.importorskip("necromancer_worker.core.migrate")
    conn = psycopg.connect(database_url)
    migrate.allow_set_role(conn, "necro_code_pulse")
    conn.execute("set role necro_code_pulse")
    conn.commit()
    return PgCodePulseStore(conn)


@pytest.fixture
def store(database_url: str) -> Iterator[PgCodePulseStore]:
    opened = _open(database_url)
    try:
        yield opened
    finally:
        opened.close()


def _rid() -> str:
    return str(uuid.uuid4())


def _cells(snapshot: str = "snap-1") -> list[Cell]:
    return [Cell(f"c{i}", "nb/a.ipynb", i, f"x = {i}", snapshot) for i in range(3)]


def _count(store: PgCodePulseStore, table: str, column: str, value: str) -> int:
    conn: Any = store._conn
    row = conn.execute(
        f"select count(*) from engine.{table} where {column} = %s::uuid", [value]
    ).fetchone()
    conn.commit()
    return int(row[0])


def _execution(execution_id: str | None = None) -> ExecutionResult:
    return ExecutionResult(
        execution_id=execution_id or _rid(),
        role=RevisionRole.PRIMARY,
        level=1,
        records=(
            CellRecord("c0", CellStatus.OK, 0.5, None, None, None, None),
            CellRecord("c1", CellStatus.ERROR, 0.1, "ValueError", "bad", "tb", "k/c1"),
        ),
        failing_cell="c1",
        error_class="code",
        stopped_by=None,
    )


@db
def test_put_cells_round_trip(store: PgCodePulseStore) -> None:
    """Covers code-pulse R2.5 and R14.3."""
    run = _rid()
    store.put_cells(run, _cells(), ["nb/a.ipynb"], ["nb/b.ipynb"])
    conn: Any = store._conn
    notebooks, skipped = conn.execute(
        "select notebooks, skipped_notebooks from engine.code_runs where run_id = %s::uuid",
        [run],
    ).fetchone()
    assert notebooks == ["nb/a.ipynb"]
    assert skipped == ["nb/b.ipynb"]
    assert _count(store, "cells", "run_id", run) == 3
    assert store.code_run(run).snapshot_id == "snap-1"
    store.put_cells(run, _cells()[:1], [], [])  # a second put replaces the first
    assert _count(store, "cells", "run_id", run) == 1


@db
def test_put_cells_failure_leaves_previous_state(store: PgCodePulseStore) -> None:
    """Covers code-pulse R14.3: cells and notebooks change together or not at all."""
    run = _rid()
    store.put_cells(run, _cells(), ["nb/a.ipynb"], [])
    duplicate = [*_cells("snap-2")[:2], _cells("snap-2")[0]]  # primary key violation last
    with pytest.raises(Exception, match=r"duplicate key|unique"):
        store.put_cells(run, duplicate, ["nb/other.ipynb"], ["nb/x.ipynb"])
    conn: Any = store._conn
    notebooks, skipped = conn.execute(
        "select notebooks, skipped_notebooks from engine.code_runs where run_id = %s::uuid",
        [run],
    ).fetchone()
    assert notebooks == ["nb/a.ipynb"]
    assert skipped == []
    assert _count(store, "cells", "run_id", run) == 3
    assert store.code_run(run).snapshot_id == "snap-1"


@db
def test_failed_first_put_writes_nothing(store: PgCodePulseStore) -> None:
    """Covers code-pulse R14.3."""
    run = _rid()
    duplicate = [_cells()[0], _cells()[0]]
    with pytest.raises(Exception, match=r"duplicate key|unique"):
        store.put_cells(run, duplicate, ["nb/a.ipynb"], [])
    assert _count(store, "cells", "run_id", run) == 0
    assert _count(store, "code_runs", "run_id", run) == 0


@db
def test_code_run_update_and_achieved_level(store: PgCodePulseStore) -> None:
    """Covers code-pulse R2.5."""
    run = _rid()
    assert store.code_run(run).achieved_level is None
    assert _count(store, "code_runs", "run_id", run) == 0  # reading creates no row
    when = datetime(2020, 1, 2, 3, 4, tzinfo=UTC)
    choice = RevisionChoice("abc123", when, RevisionSource.PUBLICATION_DATE, None)
    store.update_code_run(run, revision=choice, lock_hash="h1", level2_reason="no_claims")
    store.set_achieved_level(run, 2)
    record = store.code_run(run)
    assert record.revision == choice
    assert record.lock_hash == "h1"
    assert record.level2_reason == "no_claims"
    assert record.achieved_level == 2
    store.set_achieved_level(run, None)
    assert store.code_run(run).achieved_level is None
    assert store.code_run(run).lock_hash == "h1"
    store.update_code_run(run, revision=None)
    assert store.code_run(run).revision is None


@db
def test_achieved_level_range_enforced(store: PgCodePulseStore) -> None:
    """Covers code-pulse R2.5."""
    with pytest.raises(Exception, match="achieved_level"):
        store.set_achieved_level(_rid(), 4)
    store.set_achieved_level(_rid(), 3)  # the connection is usable after the rollback


def test_unsupported_fields_are_refused() -> None:
    """Covers code-pulse R14.3: only known columns are ever written."""
    unused = PgCodePulseStore(None)
    for name in ("notebooks", "skipped_notebooks", "id", "x; drop table t"):
        with pytest.raises(ValueError, match="code_runs"):
            unused.update_code_run(_rid(), **{name: "v"})
    with pytest.raises(TypeError, match="snapshot_id"):
        unused.update_code_run(_rid(), snapshot_id=123)
    with pytest.raises(TypeError, match="reason_code"):
        unused.update_code_run(_rid(), reason_code=123)
    with pytest.raises(TypeError, match="revision"):
        unused.update_code_run(_rid(), revision="bad")


def test_update_code_run_accepts_snapshot_id_and_reason_code_without_sql_columns() -> None:
    """Covers code-pulse R1.1, R1.3, R14.3: non-column CodeRun fields never enter SQL."""
    executed: list[tuple[str, list[object]]] = []

    class _FakeConn:
        def __init__(self) -> None:
            self.commits = 0
            self.rollbacks = 0

        def execute(self, sql: str, params: list[object]) -> None:
            executed.append((sql, list(params)))

        def commit(self) -> None:
            self.commits += 1

        def rollback(self) -> None:
            self.rollbacks += 1

    conn = _FakeConn()
    store = PgCodePulseStore(conn)
    run = _rid()
    when = datetime(2020, 1, 2, tzinfo=UTC)
    choice = RevisionChoice("abc123", when, RevisionSource.PUBLICATION_DATE, None)

    store.update_code_run(run, snapshot_id="abc123", revision=choice)
    store.update_code_run(
        run, level0_label=MISSING_CODE_LABEL, reason_code=ReasonCode.CODE_UNAVAILABLE
    )
    store.update_code_run(run, reason_code=ReasonCode.CODE_UNAVAILABLE)

    assert conn.commits == 3
    assert conn.rollbacks == 0
    assert len(executed) == 3
    for sql_text, _ in executed:
        assert "snapshot_id" not in sql_text
        assert "reason_code" not in sql_text
    assert "revision_sha" in executed[0][0]
    assert "level0_label" in executed[1][0]
    assert "do nothing" in executed[2][0]


@db
def test_environment_round_trip(store: PgCodePulseStore) -> None:
    """Covers code-pulse R10.3 and R10.4."""
    assert store.find_environment("h-env") is None
    env = EnvironmentRecord(
        lock_hash="h-env",
        python_version="3.9.18",
        platform="linux/amd64",
        install_path=InstallPath.PINNED,
        packages=("numpy==1.19.5", "pandas==1.1.5"),
        engine_packages=("papermill==2.6.0",),
        lock_key="envs/h-env/lock.txt",
        status="ready",
        confidential=False,
    )
    assert store.claim_environment_build("h-env", _rid()) is True
    building = store.find_environment("h-env")
    assert building is not None
    assert building.status == "building"
    store.save_environment(env)
    assert store.find_environment("h-env") == env


@db
def test_save_environment_without_claim(store: PgCodePulseStore) -> None:
    """Covers code-pulse R10.4."""
    env = EnvironmentRecord("h2", "3.8", "linux/arm64", None, (), (), None, "failed", True)
    store.save_environment(env)
    assert store.find_environment("h2") == env


@db
def test_concurrent_claims_give_exactly_one_winner(database_url: str) -> None:
    """Covers code-pulse R10.3: two connections racing for one lock hash."""
    stores = [_open(database_url) for _ in range(2)]
    barrier = threading.Barrier(2)
    results: list[bool] = []

    def claim(candidate: PgCodePulseStore, run: str) -> None:
        barrier.wait()
        results.append(candidate.claim_environment_build("race-hash", run))

    threads = [threading.Thread(target=claim, args=(s, _rid())) for s in stores]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert sorted(results) == [False, True]
        assert stores[0].claim_environment_build("race-hash", _rid()) is False
    finally:
        for s in stores:
            s.close()


@db
def test_execution_round_trip(store: PgCodePulseStore) -> None:
    """Covers code-pulse R14.3."""
    run = _rid()
    result = _execution()
    store.put_execution(result, run)
    store.put_execution(result, run)  # idempotent: records are replaced, not duplicated
    conn: Any = store._conn
    row = conn.execute(
        "select role, level, kind, failing_cell, error_class from engine.executions "
        "where id = %s::uuid",
        [result.execution_id],
    ).fetchone()
    assert row == ("primary", 1, "level", "c1", "code")
    statuses = conn.execute(
        "select cell_id, status, error_type, output_key from engine.cell_runs "
        "where execution_id = %s::uuid order by cell_id",
        [result.execution_id],
    ).fetchall()
    conn.commit()
    assert statuses == [("c0", "ok", None, None), ("c1", "error", "ValueError", "k/c1")]
    with pytest.raises(ValueError, match="another run"):
        store.put_execution(result, _rid())
    assert _count(store, "executions", "run_id", run) == 1


@db
def test_delete_run_rows_leaves_other_runs(store: PgCodePulseStore) -> None:
    """Covers code-pulse R19.5."""
    mine, other = _rid(), _rid()
    conn: Any = store._conn
    for run in (mine, other):
        store.put_cells(run, _cells(), ["nb/a.ipynb"], [])
        store.put_execution(_execution(), run)
        store.set_achieved_level(run, 1)
        conn.execute(
            "insert into engine.downloads (run_id, artifact_id, url) "
            "values (%s::uuid, gen_random_uuid(), 'https://example.org/d')",
            [run],
        )
        conn.commit()
    secret = EnvironmentRecord("conf-h", "3.9", "linux/amd64", None, (), (), None, "ready", True)
    public = EnvironmentRecord("pub-h", "3.9", "linux/amd64", None, (), (), None, "ready", False)
    for env, builder in ((secret, mine), (public, mine)):
        assert store.claim_environment_build(env.lock_hash, builder) is True
        store.save_environment(env)
    assert store.claim_environment_build("other-h", other) is True
    store.save_environment(
        EnvironmentRecord("other-h", "3.9", "linux/amd64", None, (), (), None, "ready", True)
    )

    removed = store.delete_run_rows(mine)

    # 3 cells + 1 execution + 2 cell_runs + 1 download + 1 confidential environment
    assert removed == 8
    for table in ("cells", "executions", "downloads"):
        assert _count(store, table, "run_id", mine) == 0
        assert _count(store, table, "run_id", other) >= 1
    assert _count(store, "cells", "run_id", other) == 3
    assert store.find_environment("conf-h") is None
    assert store.find_environment("pub-h") is not None  # not confidential: kept
    assert store.find_environment("other-h") is not None
    assert store.code_run(mine).achieved_level == 1  # the run record stays for the report
    assert store.delete_run_rows(mine) == 0


class _KeepBlob:
    """Minimal blob store for the cleanup: one snapshot object, nothing else."""

    def __init__(self, keys: set[str]) -> None:
        self.keys = keys

    def exists(self, key: str) -> bool:
        return key in self.keys

    def delete(self, key: str) -> None:
        self.keys.discard(key)

    def delete_prefix(self, prefix: str) -> int:
        return 0


@db
def test_confidential_cleanup_final_state_passes_the_check(store: PgCodePulseStore) -> None:
    """Covers code-pulse R19: the final deletion state is one the migration allows."""
    run = _rid()
    store.put_cells(run, _cells(), ["nb/a.ipynb"], [])
    store.update_code_run(run, lock_hash="conf-h")
    env = EnvironmentRecord("conf-h", "3.9", "linux/amd64", None, (), (), None, "ready", True)
    assert store.claim_environment_build("conf-h", run) is True
    store.save_environment(env)
    when = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
    blob = _KeepBlob({f"runs/{run}/snapshot.tar"})
    deps = CleanupDeps(blob=blob, store=store, confidential=True, now=lambda: when)

    result = cleanup_confidential_run(run, deps)

    conn: Any = store._conn
    row = conn.execute(
        "select deletion_state, deleted_at, deleted_objects from engine.code_runs "
        "where run_id = %s::uuid",
        [run],
    ).fetchone()
    conn.commit()
    assert row == ("done", when, result.deleted_objects)
    assert result.deleted_objects == 1
    assert blob.keys == set()
    assert _count(store, "cells", "run_id", run) == 0


@db
def test_deletion_state_check_refuses_unknown_values(store: PgCodePulseStore) -> None:
    """Covers code-pulse R19: only none, pending and done are stored."""
    run = _rid()
    with pytest.raises(Exception, match="deletion_state"):
        store.update_code_run(run, deletion_state="deleted")
    store.update_code_run(run, deletion_state="done")  # the connection is usable afterwards


@db
def test_snapshot_fetch_and_notebooks_round_trip_with_pg_store(
    database_url: str, store: PgCodePulseStore, tmp_path: Path
) -> None:
    """Covers code-pulse R1.1, R1.5, R1.8, R2.5: fetch_snapshot works against PgCodePulseStore."""
    nb_json = (
        '{"nbformat": 4, "nbformat_minor": 5, "metadata": {}, '
        '"cells": [{"cell_type": "code", "source": ["x = 1"]}]}'
    )
    repo_url = "https://example.org/lab/project"
    git_run = _rid()
    git_art = Artifact("a1", "p1", "code", repo_url, "resolver")
    git_repo = FakeRepo(
        files={"analysis.ipynb": nb_json},
        commits=(
            Commit("newsha", datetime(2022, 1, 1, tzinfo=UTC)),
            Commit("oldsha", datetime(2020, 1, 1, tzinfo=UTC)),
        ),
        default_head="newsha",
    )
    git_ports = Ports(
        papers=FakePaperStore(
            {"p1": PaperInfo("p1", date(2021, 6, 1), "journal", False)}, {"p1": [git_art]}
        ),
        source=FakeCodeSource({repo_url: git_repo}),
        checker=FakeLinkChecker({"a1": LinkResult("alive", None, False, repo_url, None, None)}),
        store=store,
    )

    out = fetch_snapshot(SnapshotContext(git_run, "p1", tmp_path / "git"), git_ports)
    assert out.status is SnapshotStatus.FETCHED
    assert out.snapshot_id == "oldsha"
    assert out.root is not None
    # Before put_cells, code_run already reflects the revision and pending snapshot_id.
    record = store.code_run(git_run)
    assert record.revision == out.revision
    assert record.snapshot_id == "oldsha"

    # Persist notebooks/cells as building_environment does; a fresh connection reads it from DB.
    selection = select_notebooks(out.root, (git_art,))
    record_notebooks(git_run, out.root, selection, record.snapshot_id or "current", store)
    reader = _open(database_url)
    try:
        persisted = reader.code_run(git_run)
        assert persisted.revision == out.revision
        assert persisted.snapshot_id == "oldsha"
    finally:
        reader.close()

    # Notebook-only source (no git sha, notebook_version='v7') preserves snapshot_id into cells.
    nb_url = "https://www.kaggle.com/code/someone/synthetic-nb"
    nb_run = _rid()
    nb_art = Artifact("a2", "p2", "notebook", nb_url, "resolver")
    nb_ports = Ports(
        papers=FakePaperStore({"p2": PaperInfo("p2", None, None, True)}, {"p2": [nb_art]}),
        source=FakeCodeSource(
            {nb_url: FakeRepo(files={"run.ipynb": nb_json}, notebook_version="v7")}
        ),
        checker=FakeLinkChecker({"a2": LinkResult("alive", None, False, nb_url, None, None)}),
        store=store,
    )
    nb_out = fetch_snapshot(SnapshotContext(nb_run, "p2", tmp_path / "nb"), nb_ports)
    assert nb_out.status is SnapshotStatus.FETCHED
    assert nb_out.snapshot_id == "v7"
    assert nb_out.root is not None
    assert store.code_run(nb_run).snapshot_id == "v7"
    nb_sel = select_notebooks(nb_out.root, (nb_art,))
    record_notebooks(
        nb_run, nb_out.root, nb_sel, store.code_run(nb_run).snapshot_id or "current", store
    )
    reader2 = _open(database_url)
    try:
        assert reader2.code_run(nb_run).snapshot_id == "v7"
    finally:
        reader2.close()


@db
def test_snapshot_missing_code_persists_level0_label_with_pg_store(
    store: PgCodePulseStore, tmp_path: Path
) -> None:
    """Covers code-pulse R1.3, R1.7: missing code updates code_runs cleanly without ValueError."""
    dead_run = _rid()
    repo_url = "https://example.org/lab/gone"
    art = Artifact("a1", "p1", "code", repo_url, "resolver")
    dead_ports = Ports(
        papers=FakePaperStore(
            {"p1": PaperInfo("p1", date(2020, 6, 1), "journal", False)}, {"p1": [art]}
        ),
        source=FakeCodeSource({}),
        checker=FakeLinkChecker(
            {"a1": LinkResult("dead", "not_found", True, repo_url, None, None)}
        ),
        store=store,
    )
    out = fetch_snapshot(SnapshotContext(dead_run, "p1", tmp_path / "dead"), dead_ports)
    assert out.status is SnapshotStatus.DATA_MISSING
    assert out.reason_code is ReasonCode.CODE_UNAVAILABLE
    assert out.level0_label == MISSING_CODE_LABEL
    conn: Any = store._conn
    row = conn.execute(
        "select level0_label from engine.code_runs where run_id = %s::uuid", [dead_run]
    ).fetchone()
    conn.commit()
    assert row == (MISSING_CODE_LABEL,)

    # No artifact at all also succeeds against Postgres.
    empty_run = _rid()
    empty_ports = Ports(
        papers=FakePaperStore({"p2": PaperInfo("p2", None, None, True)}, {"p2": []}),
        source=FakeCodeSource({}),
        checker=FakeLinkChecker(),
        store=store,
    )
    empty_out = fetch_snapshot(SnapshotContext(empty_run, "p2", tmp_path / "empty"), empty_ports)
    assert empty_out.status is SnapshotStatus.DATA_MISSING
    assert empty_out.reason_code is ReasonCode.CODE_UNAVAILABLE
    row2 = conn.execute(
        "select level0_label from engine.code_runs where run_id = %s::uuid", [empty_run]
    ).fetchone()
    conn.commit()
    assert row2 == (MISSING_CODE_LABEL,)


@db
def test_rerun_with_existing_failed_lock_hash_links_code_run_in_pg(
    store: PgCodePulseStore, tmp_path: Path
) -> None:
    """Covers code-pulse R9.3, R10.4: rerun against a failed lock_hash joins to environments."""
    lock_text = "alpha==1.0\n"
    expected_key = lock_hash(lock_text, "3.9", "linux/amd64")
    out_dir = tmp_path / "install-out"
    out_dir.mkdir()
    (out_dir / "lock.txt").write_text(lock_text, encoding="utf-8")

    class _Clock:
        def now(self) -> datetime:
            return datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

    class _Blob:
        def __init__(self) -> None:
            self.items: dict[str, bytes] = {}

        def put(self, key: str, data: bytes) -> None:
            self.items[key] = data

    class _EnvCtx:
        def __init__(self, run_id: str) -> None:
            self.run_id = run_id
            self.confidential = False
            self.clock = _Clock()
            self.blob = _Blob()

    plan = EnvPlan(
        image="notebook-necromancer/sandbox:py39",
        python="3.9",
        python_path="/env/bin/python",
        platform="linux/amd64",
        requirements_text="alpha\n",
        cutoff=None,
        out_dir=out_dir,
        mounts=RunMounts(workspace_subpath="r/ws", out_subpath="r/out"),
    )
    ok = InstallResult(True, 0, None, None, "k", "ok")
    fail = InstallResult(False, 1, "environment", None, "k", "install boom")
    index = FakePackageIndex({"alpha": {"1.0": datetime(2020, 1, 1, tzinfo=UTC)}})

    first_run = _rid()
    first = build_environment(
        _EnvCtx(first_run),
        plan,
        FakeSandboxRunner(install_results=[ok, ok, fail]),
        store,
        index,
    )
    assert first.status == "failed" and first.error_class == "environment"
    assert store.code_run(first_run).lock_hash == expected_key

    second_run = _rid()
    second = build_environment(
        _EnvCtx(second_run),
        plan,
        FakeSandboxRunner(install_results=[ok, ok, fail]),
        store,
        index,
    )
    assert second.status == "failed" and second.error_class == "environment"
    assert store.code_run(second_run).lock_hash == expected_key

    conn: Any = store._conn
    row = conn.execute(
        "select e.lock_hash, e.status, e.built_by_run::text, r.run_id::text "
        "from engine.environments e "
        "left join engine.code_runs r "
        "  on r.lock_hash = e.lock_hash and r.run_id = %s::uuid "
        "where e.status = 'failed' "
        "  and (r.run_id is not null or e.built_by_run = %s::uuid)",
        [second_run, second_run],
    ).fetchone()
    conn.commit()
    assert row == (expected_key, "failed", first_run, second_run)
