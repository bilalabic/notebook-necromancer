"""Tests for the in-memory code_pulse fakes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from necromancer_worker.code_pulse import ports
from necromancer_worker.code_pulse import testing as fk
from necromancer_worker.code_pulse.types import Artifact, Commit


def _artifact(art_id: str = "a1") -> Artifact:
    return Artifact(art_id, "p1", "code", "https://example.org/r", "paper")


def test_fakes_satisfy_protocols() -> None:
    """Covers code-pulse R1.9, R2.5, R4.2, R10.3 and R16.3."""
    assert isinstance(fk.FakePaperStore(), ports.PaperStore)
    assert isinstance(fk.FakeCodeSource(), ports.CodeSource)
    assert isinstance(fk.FakeLinkChecker(), ports.LinkChecker)
    assert isinstance(fk.FakeCriticalCells(), ports.CriticalCellSource)
    assert isinstance(fk.FakePackageIndex(), ports.PackageIndex)
    assert isinstance(fk.FakeCodePulseStore(), ports.CodePulseStore)
    assert isinstance(fk.FakeRunLevelWriter(), ports.RunLevelWriter)
    assert isinstance(fk.NoopRunLevelWriter(), ports.RunLevelWriter)


def test_link_checker_records_force_fresh() -> None:
    """Covers code-pulse R10.3."""
    checker = fk.FakeLinkChecker()
    art = _artifact()
    checker.check_and_recover(art, "r1")
    checker.check_and_recover(art, "r1", force_fresh=True)
    assert [c[2] for c in checker.calls] == [False, True]


def test_second_build_claim_is_refused() -> None:
    """Covers code-pulse R16.3."""
    store = fk.FakeCodePulseStore()
    assert store.claim_environment_build("hash1", "r1") is True
    assert store.claim_environment_build("hash1", "r2") is False
    assert store.claim_environment_build("hash2", "r2") is True


def test_add_code_data_url_is_idempotent() -> None:
    """Covers code-pulse R4.2."""
    papers = fk.FakePaperStore()
    first = papers.add_code_data_url("p1", "https://example.org/d.csv")
    again = papers.add_code_data_url("p1", "https://example.org/D.csv/")
    assert first == again
    assert len(papers.artifacts("p1")) == 1


def test_code_source_writes_synthetic_tree(tmp_path: Path) -> None:
    """Covers code-pulse R1.9."""
    commit = Commit("c1", datetime(2020, 1, 1, tzinfo=UTC))
    repo = fk.FakeRepo(files={"nb/a.ipynb": "{}"}, commits=(commit,), default_head="c1")
    source = fk.FakeCodeSource({"addr": repo})
    fetched = source.fetch(_artifact(), "addr", tmp_path / "f")
    assert (fetched.root / "nb" / "a.ipynb").read_text(encoding="utf-8") == "{}"
    assert fetched.commits == (commit,)
    out = source.checkout(fetched, "c1", tmp_path / "c")
    assert (out / "nb" / "a.ipynb").exists()


def test_package_index_and_store_updates() -> None:
    """Covers code-pulse R2.5."""
    when = datetime(2019, 5, 1, tzinfo=UTC)
    index = fk.FakePackageIndex({"NumPy": {"1.0": when}})
    assert index.upload_time("numpy", "1.0") == when
    assert isinstance(index.upload_time("numpy", "9"), ports.Unavailable)
    store = fk.FakeCodePulseStore()
    store.set_achieved_level("r1", 1)
    assert store.code_run("r1").achieved_level == 1
