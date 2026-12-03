"""Tests for the confidential cleanup."""

from __future__ import annotations

from pathlib import Path

import pytest

from necromancer_worker.code_pulse.cleanup import (
    CleanupDeps,
    NotConfidentialError,
    cleanup_confidential_run,
)
from necromancer_worker.code_pulse.testing import FakeCodePulseStore
from necromancer_worker.code_pulse.types import (
    EnvironmentRecord,
    ExecutionResult,
    InstallPath,
    RevisionRole,
)

RUN = "run1"
OTHER = "run10"
LOCK = "a" * 64


class MemBlob:
    """Minimal in-memory blob store."""

    def __init__(self) -> None:
        self.items: dict[str, bytes] = {}
        self.fail_prefix: str | None = None

    def put(self, key: str, data: bytes) -> None:
        self.items[key] = data

    def exists(self, key: str) -> bool:
        return key in self.items

    def delete(self, key: str) -> None:
        self.items.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        if self.fail_prefix == prefix:
            raise OSError("storage down")
        keys = [k for k in self.items if k.startswith(prefix)]
        for key in keys:
            del self.items[key]
        return len(keys)


def _env(lock: str, confidential: bool) -> EnvironmentRecord:
    return EnvironmentRecord(
        lock_hash=lock,
        python_version="3.11",
        platform="linux/amd64",
        install_path=InstallPath.PINNED,
        packages=(),
        engine_packages=(),
        lock_key=f"envs/{lock}/lock.txt",
        status="ready",
        confidential=confidential,
    )


def _fill(blob: MemBlob) -> None:
    for run in (RUN, OTHER):
        blob.put(f"runs/{run}/snapshot.tar", b"x")
        blob.put(f"runs/{run}/exec/e1/executed.ipynb", b"x")
        blob.put(f"runs/{run}/bundle/fix.json", b"x")
        blob.put(f"logs/{run}/stage.log", b"x")
        blob.put(f"data/{run}/abc", b"x")
        blob.put(f"necro_data/{run}/files/abc", b"x")
        blob.put(f"executions/{run}/e1/container.log", b"x")
    blob.put(f"envs/{LOCK}/lock.txt", b"x")
    blob.put(f"envs/{LOCK}/install.log", b"x")


def _store(confidential_env: bool) -> FakeCodePulseStore:
    store = FakeCodePulseStore()
    store.cells[RUN] = ()
    store.put_execution(ExecutionResult("e1", RevisionRole.PRIMARY, 1, (), None, None, None), RUN)
    store.save_environment(_env(LOCK, confidential_env))
    store.update_code_run(RUN, lock_hash=LOCK)
    return store


def test_refuses_non_confidential_run(tmp_path: Path) -> None:
    """Covers code-pulse R19.1: a non-confidential run is never cleaned and nothing changes."""
    blob = MemBlob()
    _fill(blob)
    before = dict(blob.items)
    store = _store(False)
    with pytest.raises(NotConfidentialError):
        cleanup_confidential_run(RUN, CleanupDeps(blob, store, confidential=False))
    assert blob.items == before
    assert RUN in store.cells


def test_deletes_owned_files_and_rows(tmp_path: Path) -> None:
    """Covers code-pulse R19.1, R19.2, R19.4, R19.5: owned data is gone, others are kept."""
    blob = MemBlob()
    _fill(blob)
    store = _store(True)
    workspace = tmp_path / "ws" / RUN
    workspace.mkdir(parents=True)
    (workspace / "a.txt").write_text("x")
    env_dir = tmp_path / "envs" / LOCK
    env_dir.mkdir(parents=True)
    other_env = tmp_path / "envs" / "other"
    other_env.mkdir()
    deps = CleanupDeps(
        blob, store, confidential=True, directories=[workspace], envs_root=tmp_path / "envs"
    )
    assert RUN in store.cells  # nothing is deleted before the job runs
    result = cleanup_confidential_run(RUN, deps)
    remaining = set(blob.items)
    assert f"runs/{RUN}/snapshot.tar" not in remaining
    assert not any(k.startswith(f"runs/{RUN}/exec/") for k in remaining)
    assert not any(k.startswith((f"data/{RUN}/", f"necro_data/{RUN}/")) for k in remaining)
    assert not any(k.startswith(f"executions/{RUN}/") for k in remaining)
    assert not any(k.startswith("envs/") for k in remaining)
    assert f"runs/{RUN}/bundle/fix.json" in remaining
    assert f"logs/{RUN}/stage.log" in remaining
    assert f"runs/{OTHER}/snapshot.tar" in remaining
    assert f"data/{OTHER}/abc" in remaining
    assert not workspace.exists()
    assert not env_dir.exists()
    assert other_env.exists()
    assert RUN not in store.cells
    assert RUN not in store.executions
    assert LOCK not in store.environments
    assert result.environment_deleted
    assert result.deleted_objects == 7
    extras = store.extras[RUN]
    assert extras["deletion_state"] == "deleted"
    assert extras["deleted_objects"] == 7
    assert extras["deleted_at"] == result.deleted_at


def test_shared_environment_survives(tmp_path: Path) -> None:
    """Covers code-pulse R19.7: a non-confidential environment the run reused is kept."""
    blob = MemBlob()
    _fill(blob)
    store = _store(False)
    result = cleanup_confidential_run(RUN, CleanupDeps(blob, store, confidential=True))
    assert LOCK in store.environments
    assert f"envs/{LOCK}/lock.txt" in blob.items
    assert not result.environment_deleted


def test_failure_keeps_pending_and_retry_succeeds(tmp_path: Path) -> None:
    """Covers code-pulse R19.3: a failure stays pending, re-raises and a retry completes."""
    blob = MemBlob()
    _fill(blob)
    store = _store(True)
    blob.fail_prefix = f"data/{RUN}/"
    deps = CleanupDeps(blob, store, confidential=True)
    with pytest.raises(OSError, match="storage down"):
        cleanup_confidential_run(RUN, deps)
    assert store.extras[RUN]["deletion_state"] == "pending"
    assert RUN in store.cells
    blob.fail_prefix = None
    cleanup_confidential_run(RUN, deps)
    assert store.extras[RUN]["deletion_state"] == "deleted"
    assert RUN not in store.cells


@pytest.mark.parametrize("bad", ["", "..", "a/b", "a\\b"])
def test_unsafe_run_id_rejected(bad: str) -> None:
    """Covers code-pulse R19.1: a run id cannot widen the deleted prefixes."""
    with pytest.raises(ValueError, match="unsafe"):
        cleanup_confidential_run(bad, CleanupDeps(MemBlob(), FakeCodePulseStore(), True))
