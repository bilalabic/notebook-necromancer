"""Tests for level-3 checkpoints in the sandbox."""

from __future__ import annotations

from pathlib import Path

from necro_sandbox.checkpoint import CheckpointStore, resume_plan


def _ok_serializer(path: Path) -> None:
    path.write_bytes(b"state")


def _failing_serializer(path: Path) -> None:
    raise RuntimeError("cannot pickle open file")


def _records(n: int) -> list[dict[str, object]]:
    return [{"cell_id": f"c{i}", "status": "ok"} for i in range(n)]


def test_resume_after_checkpoint_with_state(tmp_path: Path) -> None:
    """Covers code-pulse R17.2, R17.3."""
    store = CheckpointStore(tmp_path, _ok_serializer)
    for k in range(1, 4):
        assert store.write_checkpoint(_records(k)) is True
    plan = resume_plan(store, 6)
    assert plan.start_index == 3
    assert plan.restore_state is True
    assert plan.resumed_from_checkpoint is True
    assert len(store.records()) == 3


def test_resume_from_start_without_state(tmp_path: Path) -> None:
    """Covers code-pulse R17.4."""
    store = CheckpointStore(tmp_path)
    store.write_checkpoint(_records(2))
    plan = resume_plan(store, 5)
    assert plan.start_index == 0
    assert plan.restore_state is False
    assert plan.resumed_from_checkpoint is False
    assert len(store.records()) == 2


def test_resume_with_empty_store(tmp_path: Path) -> None:
    """Covers code-pulse R17.4."""
    plan = resume_plan(CheckpointStore(tmp_path), 3)
    assert (plan.start_index, plan.restore_state, plan.resumed_from_checkpoint) == (0, False, False)


def test_snapshot_failure_recorded_and_records_kept(tmp_path: Path) -> None:
    """Covers code-pulse R17.6."""
    store = CheckpointStore(tmp_path, _failing_serializer)
    assert store.write_checkpoint(_records(2)) is False
    assert store.snapshot_unavailable() == [1]
    assert len(store.records()) == 2
    plan = resume_plan(store, 4)
    assert plan.start_index == 0
    assert plan.resumed_from_checkpoint is False


def test_failure_drops_stale_state(tmp_path: Path) -> None:
    """Covers code-pulse R17.3, R17.6: an older state never matches a newer checkpoint."""
    calls = {"n": 0}

    def flaky(path: Path) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("fail")
        path.write_bytes(b"state")

    store = CheckpointStore(tmp_path, flaky)
    assert store.write_checkpoint(_records(1)) is True
    assert store.write_checkpoint(_records(2)) is False
    assert not store.state_path.exists()
    assert resume_plan(store, 5).resumed_from_checkpoint is False
    assert store.write_checkpoint(_records(3)) is True
    assert resume_plan(store, 5).start_index == 3
    assert store.snapshot_unavailable() == [1]


def test_corrupt_checkpoint_is_empty(tmp_path: Path) -> None:
    """Covers code-pulse R17.4."""
    store = CheckpointStore(tmp_path, _ok_serializer)
    store.checkpoint_path.write_text("{not json", encoding="utf-8")
    assert store.completed_cells() == 0
    assert resume_plan(store, 3).start_index == 0
