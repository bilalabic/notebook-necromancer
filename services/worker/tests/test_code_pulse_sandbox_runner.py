"""Tests for the sandbox runner (code-pulse R12.3, R13.3-R13.5, R14.3, R14.6, R14.7, R20)."""

from __future__ import annotations

import json
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from necromancer_worker.code_pulse.sample import SampleResult
from necromancer_worker.code_pulse.sandbox.engine import EngineUnavailable, WaitResult
from necromancer_worker.code_pulse.sandbox.runner import (
    InstallRequest,
    NotebookRequest,
    SampleRequest,
    SandboxRunner,
    SandboxSettings,
    directory_size,
    directory_usage,
    key_path,
    key_segment,
)
from necromancer_worker.code_pulse.sandbox.spec import ContainerSpec, RunMounts, install_spec
from necromancer_worker.code_pulse.testing import FakeContainerEngine, FakeSandboxRunner
from necromancer_worker.code_pulse.types import CellStatus, RevisionRole
from necromancer_worker.core.blobstore import BlobRef, MemoryBlobStore, validate_key

IMAGE = "necro/sandbox:py3.12"
MOUNTS = RunMounts(workspace_subpath="r1/ws", out_subpath="r1/out")
SECRET = 'api_token = "abcd1234efgh5678"'
KEY = "sk-" + "a1B2c3D4" * 4


class MemoryBlob(MemoryBlobStore):
    """The foundation's in-memory blob store, with the stored bytes readable for assertions."""

    @property
    def items(self) -> dict[str, bytes]:
        return dict(self._blobs)

    def text(self) -> str:
        return "\n".join(v.decode("utf-8", errors="replace") for v in self.items.values())


class TickClock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        self.t += 1.0
        return self.t


SMALL = SandboxSettings(output_max_kb=1, file_max_mb=1, log_max_bytes=4096)


def _runner(
    engine: FakeContainerEngine, blob: MemoryBlob, cfg: SandboxSettings = SMALL
) -> SandboxRunner:
    return SandboxRunner(engine, blob, cfg, TickClock())


def _request(tmp_path: Path, **kw: object) -> NotebookRequest:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    return NotebookRequest(
        run_id="r1",
        execution_id="e1",
        level=1,
        image=IMAGE,
        mounts=MOUNTS,
        out_dir=out,
        **kw,  # type: ignore[arg-type]
    )


def _notebook(outputs: list[str]) -> dict[str, object]:
    cells = [
        {
            "cell_type": "code",
            "source": "x",
            "outputs": [{"output_type": "stream", "name": "stdout", "text": [text]}],
        }
        for text in outputs
    ]
    return {"cells": cells}


def _write_out(out: Path, records: list[dict[str, object]], notebook: dict[str, object]) -> None:
    (out / "cells.json").write_text(json.dumps(records), encoding="utf-8")
    (out / "executed.ipynb").write_text(json.dumps(notebook), encoding="utf-8")


def _rec(cell_id: str, status: str, **kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "cell_id": cell_id,
        "status": status,
        "duration_s": 0.5,
        "error_type": None,
        "error_message": None,
        "traceback": None,
    }
    base.update(kw)
    return base


def _engine_writing(
    out: Path,
    records: list[dict[str, object]],
    notebook: dict[str, object],
    **kw: object,
) -> FakeContainerEngine:
    engine = FakeContainerEngine(**kw)  # type: ignore[arg-type]

    def on_start(spec: ContainerSpec) -> None:
        _write_out(out, records, notebook)

    engine.on_start = on_start
    return engine


def test_passing_notebook_yields_one_record_per_cell(tmp_path: Path) -> None:
    """Covers code-pulse R14.3 and R12.3."""
    req = _request(tmp_path)
    engine = _engine_writing(
        req.out_dir,
        [_rec("a", "ok"), _rec("b", "ok")],
        _notebook(["one\n", "two\n"]),
    )
    blob = MemoryBlob()
    result = _runner(engine, blob).run_notebook(req)
    assert [r.cell_id for r in result.records] == ["a", "b"]
    assert all(r.status is CellStatus.OK for r in result.records)
    assert result.error_class is None and result.failing_cell is None
    assert result.role is RevisionRole.PRIMARY
    assert result.notebook_key in blob.items
    assert result.records[0].output_key in blob.items
    assert blob.items[result.records[0].output_key or ""] == b"one\n"
    assert not req.out_dir.exists()


def test_container_is_always_removed_and_spec_is_isolated(tmp_path: Path) -> None:
    """Covers code-pulse R12.3 and R14.3."""
    req = _request(tmp_path, cell_ids=("a", "b"), until_cell="b", checkpoint="ck")
    engine = _engine_writing(req.out_dir, [_rec("a", "ok")], _notebook(["x"]))
    _runner(engine, MemoryBlob()).run_notebook(req)
    kinds = [op for op, _ in engine.operations]
    assert kinds == ["create", "start", "wait", "logs", "remove"]
    spec = engine.specs[0]
    body = spec.to_api_body()
    assert body["HostConfig"]["NetworkMode"] == "none"
    env = dict(spec.env)
    assert env["NECRO_CELL_IDS"] == "a,b"
    assert env["NECRO_UNTIL_CELL"] == "b"
    assert env["NECRO_CHECKPOINT"] == "ck"
    assert env["NECRO_LEVEL"] == "1"
    assert env["NECRO_FILE_TYPES"] == "png,jpg,svg,pdf"


def test_failing_cell_stops_and_is_classified_code(tmp_path: Path) -> None:
    """Covers code-pulse R14.4 and R14.6."""
    req = _request(tmp_path)
    records = [
        _rec("a", "ok"),
        _rec("b", "error", error_type="ValueError", error_message="bad", traceback="tb"),
        _rec("c", "not_run", duration_s=None),
    ]
    engine = _engine_writing(
        req.out_dir, records, _notebook(["", "", ""]), wait_results=[WaitResult(1)]
    )
    result = _runner(engine, MemoryBlob()).run_notebook(req)
    assert [r.status for r in result.records] == [
        CellStatus.OK,
        CellStatus.ERROR,
        CellStatus.NOT_RUN,
    ]
    assert result.failing_cell == "b"
    assert result.error_class == "code"
    assert result.records[1].error_type == "ValueError"


def test_runner_crash_without_failing_cell_is_environment(tmp_path: Path) -> None:
    """Covers code-pulse R14.6."""
    req = _request(tmp_path)
    engine = _engine_writing(
        req.out_dir, [_rec("a", "not_run")], _notebook([""]), wait_results=[WaitResult(2)]
    )
    result = _runner(engine, MemoryBlob()).run_notebook(req)
    assert result.error_class == "environment"
    assert result.failing_cell is None


def test_time_limit_removes_container_and_records_stop(tmp_path: Path) -> None:
    """Covers code-pulse R12.3."""
    req = _request(tmp_path)
    engine = FakeContainerEngine(wait_results=[WaitResult(None, timed_out=True)])
    result = _runner(engine, MemoryBlob()).run_notebook(req)
    assert result.stopped_by == "time_limit"
    assert result.error_class == "code"
    assert ("remove", "fake-1") in engine.operations
    assert engine.wait_timeouts == [SMALL.wall_s(1)]


@pytest.mark.parametrize(("level", "expected"), [(1, 900), (2, 1800), (3, 21600)])
def test_wall_time_per_level(tmp_path: Path, level: int, expected: int) -> None:
    """Covers code-pulse R12.3."""
    req = _with_level(_request(tmp_path), level)
    engine = FakeContainerEngine()
    _runner(engine, MemoryBlob()).run_notebook(req)
    assert engine.wait_timeouts == [expected]


def _with_level(req: NotebookRequest, level: int) -> NotebookRequest:
    return NotebookRequest(
        run_id=req.run_id,
        execution_id=req.execution_id,
        level=level,
        image=req.image,
        mounts=req.mounts,
        out_dir=req.out_dir,
    )


@pytest.mark.parametrize("stage", ["create", "start", "wait"])
def test_engine_unavailable_is_infrastructure(tmp_path: Path, stage: str) -> None:
    """Covers code-pulse R14.7."""
    req = _request(tmp_path)
    engine = FakeContainerEngine()
    engine.errors[stage] = EngineUnavailable("down")
    blob = MemoryBlob()
    result = _runner(engine, blob).run_notebook(req)
    assert result.error_class == "infrastructure"
    assert result.records == ()
    assert blob.items == {}
    created = [cid for op, cid in engine.operations if op == "create"]
    removed = [cid for op, cid in engine.operations if op == "remove"]
    assert created == removed


def test_blob_failure_is_infrastructure(tmp_path: Path) -> None:
    """Covers code-pulse R14.7."""

    class BrokenBlob(MemoryBlob):
        def put(
            self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
        ) -> BlobRef:
            raise OSError("storage down")

    req = _request(tmp_path)
    engine = _engine_writing(req.out_dir, [_rec("a", "ok")], _notebook(["x"]))
    result = _runner(engine, BrokenBlob()).run_notebook(req)
    assert result.error_class == "infrastructure"


def test_secrets_are_masked_everywhere(tmp_path: Path) -> None:
    """Covers code-pulse R13.2."""
    req = _request(tmp_path)
    records = [_rec("a", "error", error_message=f"bad {KEY}", traceback=SECRET)]
    nb = _notebook([f"value {KEY}\n"])
    engine = _engine_writing(req.out_dir, records, nb, logs={"fake-1": f"log {SECRET}"})
    blob = MemoryBlob()
    result = _runner(engine, blob).run_notebook(req)
    stored = blob.text()
    assert KEY not in stored and "abcd1234efgh5678" not in stored
    rec = result.records[0]
    assert KEY not in (rec.error_message or "")
    assert "abcd1234efgh5678" not in (rec.traceback or "")


@settings(max_examples=40, deadline=None)
@given(
    prefix=st.text(alphabet="abc xyz\n", max_size=20),
    suffix=st.text(alphabet="abc xyz\n", max_size=20),
    body=st.text(alphabet="ABCDEFabcdef0123456789", min_size=24, max_size=40),
)
def test_generated_outputs_never_stored_unmasked(prefix: str, suffix: str, body: str) -> None:
    """Covers code-pulse R13.2."""
    secret = f"sk-{body}"
    with tempfile.TemporaryDirectory() as tmp:
        req = _request(Path(tmp))
        text = f"{prefix}{secret}{suffix}"
        engine = _engine_writing(req.out_dir, [_rec("a", "ok")], _notebook([text]))
        blob = MemoryBlob()
        _runner(engine, blob).run_notebook(req)
    assert secret not in blob.text()


def test_output_over_limit_is_truncated_with_original_size(tmp_path: Path) -> None:
    """Covers code-pulse R13.3."""
    req = _request(tmp_path)
    big = "x" * 5000
    engine = _engine_writing(req.out_dir, [_rec("a", "ok")], _notebook([big]))
    blob = MemoryBlob()
    result = _runner(engine, blob).run_notebook(req)
    stored = blob.items[result.records[0].output_key or ""]
    assert len(stored) <= 1024
    assert stored.endswith(b"[truncated]")
    index = json.loads(blob.items["executions/r1/e1/outputs/index.json"])
    assert index["a"]["original_size"] == 5000
    assert index["a"]["truncated"] is True


def test_only_allow_listed_files_under_limit_leave_the_sandbox(tmp_path: Path) -> None:
    """Covers code-pulse R13.4 and R13.5."""
    req = _request(tmp_path)
    engine = FakeContainerEngine()

    def on_start(spec: ContainerSpec) -> None:
        _write_out(req.out_dir, [_rec("a", "ok")], _notebook(["x"]))
        files = req.out_dir / "files"
        (files / "sub").mkdir(parents=True)
        (files / "fig.png").write_bytes(b"\x89PNG")
        (files / "sub" / "plot.SVG").write_text(f"<svg>{KEY}</svg>", encoding="utf-8")
        (files / "tool.exe").write_bytes(b"MZ")
        (files / "notes.txt").write_text("hi", encoding="utf-8")
        (files / "huge.pdf").write_bytes(b"0" * (1024 * 1024 + 1))

    engine.on_start = on_start
    blob = MemoryBlob()
    result = _runner(engine, blob).run_notebook(req)
    assert sorted(f.name for f in result.files) == ["fig.png", "sub/plot.SVG"]
    assert [(t.name, t.size) for t in result.truncated_files] == [("huge.pdf", 1024 * 1024 + 1)]
    assert not any(k.endswith(("tool.exe", "notes.txt", "huge.pdf")) for k in blob.items)
    assert KEY not in blob.text()


def test_file_names_differing_in_case_get_separate_keys(tmp_path: Path) -> None:
    """Covers code-pulse R13.4."""
    req = _request(tmp_path)
    engine = FakeContainerEngine()

    def on_start(spec: ContainerSpec) -> None:
        _write_out(req.out_dir, [_rec("a", "ok")], _notebook(["x"]))
        files = req.out_dir / "files"
        files.mkdir(parents=True)
        (files / "Fig 1.PNG").write_bytes(b"upper")
        (files / "fig-1.png").write_bytes(b"lower")

    engine.on_start = on_start
    result = _runner(engine, MemoryBlob()).run_notebook(req)
    assert sorted(f.name for f in result.files) == ["Fig 1.PNG", "fig-1.png"]
    assert len({f.key for f in result.files}) == 2
    assert key_path("Sub Dir/Plot.SVG").count("/") == 1


@given(a=st.text(max_size=300), b=st.text(max_size=300))
def test_key_segments_are_valid_and_distinct(a: str, b: str) -> None:
    """Covers code-pulse R13.4."""
    for name in (a, b):
        segment = key_segment(name)
        assert "/" not in segment
        assert len(segment) <= 100
        assert validate_key(f"executions/r1/e1/files/{segment}")
    if a != b:
        assert key_segment(a) != key_segment(b)


def test_symlinks_in_out_are_ignored(tmp_path: Path) -> None:
    """Covers code-pulse R13.4."""
    req = _request(tmp_path)
    secret_file = tmp_path / "outside.png"
    secret_file.write_bytes(b"host data")
    engine = FakeContainerEngine()

    def on_start(spec: ContainerSpec) -> None:
        _write_out(req.out_dir, [_rec("a", "ok")], _notebook(["x"]))
        files = req.out_dir / "files"
        files.mkdir()
        try:
            (files / "link.png").symlink_to(secret_file)
        except OSError:
            pytest.skip("symlinks not available")

    engine.on_start = on_start
    blob = MemoryBlob()
    result = _runner(engine, blob).run_notebook(req)
    assert result.files == ()
    assert b"host data" not in b"".join(blob.items.values())


def test_run_until_returns_the_cell_record(tmp_path: Path) -> None:
    """Covers code-pulse R14.3."""
    req = _request(tmp_path)
    engine = _engine_writing(req.out_dir, [_rec("a", "ok"), _rec("b", "ok")], _notebook(["", ""]))
    record = _runner(engine, MemoryBlob()).run_until(req, "b")
    assert record.cell_id == "b" and record.status is CellStatus.OK
    assert dict(engine.specs[0].env)["NECRO_UNTIL_CELL"] == "b"


def test_run_until_missing_cell_is_not_run(tmp_path: Path) -> None:
    """Covers code-pulse R14.4."""
    req = _request(tmp_path)
    engine = FakeContainerEngine()
    record = _runner(engine, MemoryBlob()).run_until(req, "zzz")
    assert record.status is CellStatus.NOT_RUN


def _install(name: str = "pinned") -> InstallRequest:
    return InstallRequest(
        run_id="r1", name=name, image=IMAGE, mounts=RunMounts(env_subpath="h1", env_read_only=False)
    )


def test_install_runs_on_index_network_and_stores_log() -> None:
    """Covers code-pulse R12.3 and R13.2."""
    engine = FakeContainerEngine(logs={"fake-1": f"installing\n{SECRET}"})
    blob = MemoryBlob()
    result = _runner(engine, blob).run_install(_install())
    assert result.ok and result.error_class is None
    assert engine.specs[0].network_mode == "necro_index"
    assert result.log_key in blob.items
    assert "abcd1234efgh5678" not in blob.text()
    assert "abcd1234efgh5678" not in (result.log_excerpt or "")
    assert ("remove", "fake-1") in engine.operations


def test_install_failure_is_environment_and_keeps_log() -> None:
    """Covers code-pulse R14.6."""
    engine = FakeContainerEngine(wait_results=[WaitResult(1)], logs={"fake-1": "no matching dist"})
    blob = MemoryBlob()
    result = _runner(engine, blob).run_install(_install())
    assert not result.ok
    assert result.error_class == "environment"
    assert blob.items[result.log_key or ""] == b"no matching dist"


def test_install_time_limit_and_engine_down() -> None:
    """Covers code-pulse R12.3 and R14.7."""
    timed = FakeContainerEngine(wait_results=[WaitResult(None, timed_out=True)])
    result = _runner(timed, MemoryBlob()).run_install(_install())
    assert result.stopped_by == "time_limit" and not result.ok
    down = FakeContainerEngine()
    down.errors["create"] = EngineUnavailable("down")
    result = _runner(down, MemoryBlob()).run_install(_install())
    assert result.error_class == "infrastructure"


def test_sample_helper_reads_kept_count() -> None:
    """Covers code-pulse R14.3."""
    engine = FakeContainerEngine(logs={"fake-1": "1000\n"})
    runner = _runner(engine, MemoryBlob())
    req = SampleRequest("r1", IMAGE, MOUNTS, "/data/a.parquet", "/out/a.parquet", 1000)
    assert runner.run_sample_helper(req) == SampleResult(True, 1000)
    assert engine.specs[0].cmd[-3:] == ("/data/a.parquet", "/out/a.parquet", "1000")
    failed = FakeContainerEngine(wait_results=[WaitResult(1)])
    assert _runner(failed, MemoryBlob()).run_sample_helper(req) == SampleResult(False, 0)


def test_probe_images_uses_create_and_remove_only() -> None:
    """Covers code-pulse R20.4."""
    engine = FakeContainerEngine()
    engine.missing_images.add("necro/sandbox:py3.5")
    found = _runner(engine, MemoryBlob()).probe_images([IMAGE, "necro/sandbox:py3.5"])
    assert found == {IMAGE: True, "necro/sandbox:py3.5": False}
    assert {op for op, _ in engine.operations} == {"create", "remove"}


def test_probe_images_engine_down_propagates() -> None:
    """Covers code-pulse R20.3 and R14.7."""
    engine = FakeContainerEngine()
    engine.errors["create"] = EngineUnavailable("down")
    with pytest.raises(EngineUnavailable):
        _runner(engine, MemoryBlob()).probe_images([IMAGE])


def test_fake_sandbox_runner_scripts_results(tmp_path: Path) -> None:
    """Covers code-pulse R14.7."""
    fake = FakeSandboxRunner()
    req = _request(tmp_path)
    assert fake.run_notebook(req).error_class is None
    assert fake.run_install(_install()).ok
    assert fake.probe_images([IMAGE]) == {IMAGE: True}
    down = FakeSandboxRunner(unavailable=True)
    assert down.run_notebook(req).error_class == "infrastructure"
    assert down.run_install(_install()).error_class == "infrastructure"
    assert down.probe_images([IMAGE]) == {IMAGE: False}


class _GrowingEngine(FakeContainerEngine):
    """Writes `size` bytes under /out at start and blocks in wait until the container is removed."""

    def __init__(
        self, out: Path, size: int, *, wait_fails: bool = False, logs: dict[str, str] | None = None
    ) -> None:
        super().__init__(logs=logs)
        self.removed = threading.Event()
        self.removed_during_wait = False
        self._out = out
        self._size = size
        self._wait_fails = wait_fails
        self.on_start = self._grow

    def _grow(self, spec: ContainerSpec) -> None:
        files = self._out / "files"
        files.mkdir(parents=True, exist_ok=True)
        (files / "big.bin").write_bytes(b"x" * self._size)

    def wait(self, container_id: str, timeout_s: float) -> WaitResult:
        self.wait_timeouts.append(timeout_s)
        self.operations.append(("wait", container_id))
        assert self.removed.wait(timeout=30), "the disk watch never removed the container"
        self.removed_during_wait = True
        if self._wait_fails:
            raise EngineUnavailable("container is gone")
        return WaitResult(exit_code=137)

    def remove(self, container_id: str) -> None:
        super().remove(container_id)
        self.removed.set()


DISK = SandboxSettings(
    output_max_kb=1, file_max_mb=1, log_max_bytes=4096, out_max_mb=1, out_poll_s=0.01
)


@pytest.mark.parametrize("wait_fails", [False, True])
def test_out_dir_over_the_cap_removes_the_container(tmp_path: Path, wait_fails: bool) -> None:
    """Covers code-pulse R12.3 (disk limit): /out is capped outside the container."""
    req = _request(tmp_path)
    engine = _GrowingEngine(
        req.out_dir, DISK.out_max_bytes + 1, wait_fails=wait_fails, logs={"fake-1": "partial log"}
    )
    blob = MemoryBlob()
    result = _runner(engine, blob, DISK).run_notebook(req)
    assert engine.removed_during_wait
    assert result.stopped_by == "disk_limit"
    assert result.error_class == "code"
    assert result.records == ()
    ops = [op for op, _ in engine.operations]
    assert ops.index("logs") < ops.index("remove")  # the log is read before the removal
    assert ("remove", "fake-1") in engine.operations
    assert "partial log" in blob.text()
    assert not req.out_dir.exists()


def test_disk_cap_is_a_setting_with_a_default() -> None:
    """Covers code-pulse R12.3."""
    defaults = SandboxSettings()
    assert defaults.out_max_mb == 512
    assert defaults.out_max_bytes == 512 * 1024 * 1024
    assert defaults.out_poll_s > 0


def test_directory_size_counts_files_and_directories(tmp_path: Path) -> None:
    """Covers code-pulse R12.3."""
    assert directory_usage(tmp_path / "missing") == (0, 0)
    (tmp_path / "a").write_bytes(b"x" * 10)
    (tmp_path / "sub" / "deeper").mkdir(parents=True)
    (tmp_path / "sub" / "b").write_bytes(b"x" * 20)
    (tmp_path / "sub" / "deeper" / "c").write_bytes(b"x" * 30)
    size, entries = directory_usage(tmp_path)
    assert size >= 60  # file sizes at least; allocated blocks where the platform reports them
    assert entries == 5  # a, sub, b, deeper, c
    assert directory_size(tmp_path) == size
    assert directory_size(tmp_path, stop_above=15) > 15
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "huge").write_bytes(b"x" * 100_000)
    try:
        (tmp_path / "link").symlink_to(outside, target_is_directory=True)
        (tmp_path / "filelink").symlink_to(outside / "huge")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    # Symlinks count as entries but are never followed, so the outside file adds no bytes.
    assert directory_usage(tmp_path) == (size, 7)


def test_directory_usage_stops_at_the_entry_cap(tmp_path: Path) -> None:
    """Covers code-pulse R12.3: empty files cannot hide below the byte cap."""
    for i in range(50):
        (tmp_path / f"e{i}").touch()
    _, entries = directory_usage(tmp_path, stop_entries=10)
    assert entries == 11
    assert directory_usage(tmp_path)[1] == 50


def test_install_containers_get_a_writable_home() -> None:
    """Covers code-pulse R12.1: uv's cache lives under $HOME, which must be the /tmp tmpfs."""
    limits = SandboxSettings().limits
    body = install_spec(IMAGE, RunMounts(), limits, "http://p:1").to_api_body()
    assert "HOME=/tmp" in body["Env"]
