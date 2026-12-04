"""Tests for the in-container runner's record building (synthetic notebooks, no papermill)."""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any

import pytest
from necro_sandbox import run


def _code(cid: str, status: str | None, **extra: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if status is not None:
        meta["papermill"] = {"status": status, "duration": 1.5, "exception": status == "failed"}
    cell: dict[str, Any] = {
        "cell_type": "code",
        "id": cid,
        "metadata": meta,
        "source": "x",
        "outputs": extra.get("outputs", []),
        "execution_count": 1,
    }
    return cell


def _error_output() -> list[dict[str, Any]]:
    return [
        {
            "output_type": "error",
            "ename": "ValueError",
            "evalue": "bad",
            "traceback": ["line1", "line2"],
        }
    ]


def test_one_record_per_code_cell_with_error_and_not_run() -> None:
    """Covers code-pulse R14.3, R14.4."""
    nb = {
        "cells": [
            {"cell_type": "markdown", "metadata": {}, "source": "t"},
            _code("a", "completed"),
            _code("b", "failed", outputs=_error_output()),
            _code("c", "pending"),
        ]
    }
    records = run.build_records(nb)
    assert [r["cell_id"] for r in records] == ["a", "b", "c"]
    assert [r["status"] for r in records] == ["ok", "error", "not_run"]
    assert records[0]["duration_s"] == 1.5
    assert records[1]["error_type"] == "ValueError"
    assert records[1]["error_message"] == "bad"
    assert records[1]["traceback"] == "line1\nline2"


def test_timeout_cell_recorded_and_later_cells_not_run() -> None:
    """Covers code-pulse R14.2, R14.4."""
    nb = {"cells": [_code("a", "completed"), _code("b", "failed"), _code("c", "completed")]}
    records = run.build_records(nb, {"b"})
    assert [r["status"] for r in records] == ["ok", "timeout", "not_run"]
    assert records[1]["error_type"] == "TimeoutError"


def test_cell_ids_override_and_fallback() -> None:
    """Covers code-pulse R14.3."""
    nb = {
        "cells": [
            {"cell_type": "code", "metadata": {}, "source": "", "outputs": []},
            _code("b", "completed"),
        ]
    }
    records = run.build_records(nb, (), ["x1", "x2"])
    assert [r["cell_id"] for r in records] == ["x1", "x2"]
    assert run.build_records(nb)[0]["cell_id"] == "cell-0"


def test_clear_outputs_removes_stored_outputs_and_metadata() -> None:
    """Covers code-pulse R14.5."""
    nb = {"cells": [_code("a", "completed", outputs=_error_output())]}
    cleared = run.clear_outputs(nb)
    cell = cleared["cells"][0]
    assert cell["outputs"] == []
    assert cell["execution_count"] is None
    assert "papermill" not in cell["metadata"]
    assert nb["cells"][0]["outputs"] != []


def test_select_out_files_allow_list_and_size(tmp_path: Path) -> None:
    """Covers code-pulse R13.4."""
    (tmp_path / "a.png").write_bytes(b"x" * 10)
    (tmp_path / "big.PDF").write_bytes(b"x" * 100)
    (tmp_path / "data.csv").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.svg").write_bytes(b"x")
    keep, oversized = run.select_out_files(tmp_path, ["png", ".pdf", "svg"], 50)
    assert [p.name for p in keep] == ["a.png", "b.svg"]
    assert oversized == [("big.PDF", 100)]


def test_kernelspec_binds_the_kernel_to_the_env_python(tmp_path: Path) -> None:
    """Covers code-pulse R9.1, R14.1: cells run in /env, not in the tool venv."""
    root = run.write_kernelspec(tmp_path, "necro-env", "/env/bin/python")
    assert root == tmp_path
    spec = json.loads((tmp_path / "kernels" / "necro-env" / "kernel.json").read_text("utf-8"))
    assert spec["argv"] == [
        "/env/bin/python",
        "-m",
        "ipykernel_launcher",
        "-f",
        "{connection_file}",
    ]
    assert spec["language"] == "python"
    assert spec["env"]["PATH"].split(os.pathsep)[0] == "/env/bin"
    assert spec["env"]["VIRTUAL_ENV"] == "/env"


def test_kernelspec_rejects_a_path_like_kernel_name(tmp_path: Path) -> None:
    """Covers code-pulse R12.1: the kernel name never leaves the kernelspec directory."""
    for name in ("../x", "a/b", "", ".hidden", "a b"):
        with pytest.raises(ValueError):
            run.write_kernelspec(tmp_path, name)
    assert list(tmp_path.rglob("kernel.json")) == []


def test_activate_kernelspec_puts_the_directory_first_on_jupyter_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers code-pulse R9.1, R14.1: the runner's own JUPYTER_PATH finds the kernel."""
    monkeypatch.setenv("JUPYTER_PATH", "/other")
    run.activate_kernelspec("necro-env", tmp_path, "/env/bin/python")
    assert os.environ["JUPYTER_PATH"].split(os.pathsep) == [str(tmp_path), "/other"]
    assert (tmp_path / "kernels" / "necro-env" / "kernel.json").is_file()
    monkeypatch.delenv("JUPYTER_PATH")
    run.activate_kernelspec("necro-env", tmp_path, "/env/bin/python")
    assert os.environ["JUPYTER_PATH"] == str(tmp_path)


def test_main_copies_the_workspace_mount_and_uses_the_named_kernel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers code-pulse R14.1: the snapshot mounted at /workspace is copied into /work."""
    assert run.WORKSPACE_DIR.as_posix() == "/workspace"
    workspace, work, out = tmp_path / "workspace", tmp_path / "work", tmp_path / "out"
    workspace.mkdir()
    (workspace / "nb.ipynb").write_text("{}", encoding="utf-8")
    (workspace / "data.csv").write_text("a,b\n", encoding="utf-8")
    seen: dict[str, Any] = {}

    def fake_run(notebook: Path, out_dir: Path, kernel: str, *rest: Any) -> int:
        seen.update(
            notebook=notebook, kernel=kernel, present=sorted(p.name for p in work.iterdir())
        )
        return run.EXIT_OK

    monkeypatch.setattr(run, "WORKSPACE_DIR", workspace)
    monkeypatch.setattr(run, "WORK_DIR", work)
    monkeypatch.setattr(run, "OUT_DIR", out)
    monkeypatch.setattr(run, "KERNELSPEC_ROOT", tmp_path / "jupyter")
    monkeypatch.setattr(run, "run_notebook", fake_run)
    monkeypatch.setenv("NECRO_KERNEL_NAME", "necro-env")
    monkeypatch.setenv("JUPYTER_PATH", "restored-after-test")
    monkeypatch.delenv("JUPYTER_PATH")
    assert run.main([]) == run.EXIT_OK
    assert seen["notebook"] == work / "nb.ipynb"
    assert seen["kernel"] == "necro-env"
    assert seen["present"] == ["data.csv", "nb.ipynb"]
    assert (tmp_path / "jupyter" / "kernels" / "necro-env" / "kernel.json").is_file()


def test_copy_workspace_copies_tree_without_copystat_on_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: copying into a root-owned tmpfs /work must not call copystat/chmod on dst."""
    src = tmp_path / "workspace"
    dst = tmp_path / "work"
    src.mkdir()
    dst.mkdir()

    (src / "nb.ipynb").write_text('{"cells": []}', encoding="utf-8")
    nested = src / "sub" / "nested"
    nested.mkdir(parents=True)
    (nested / "data.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (src / "empty_dir").mkdir()

    readonly_file = src / "readonly.txt"
    readonly_file.write_text("immutable in /workspace", encoding="utf-8")
    readonly_file.chmod(0o444)

    ro_dir: Path | None = None
    script_file: Path | None = None
    if os.name != "nt":
        ro_dir = src / "ro_dir"
        ro_dir.mkdir()
        (ro_dir / "inside.txt").write_text("inside ro dir", encoding="utf-8")
        ro_dir.chmod(0o555)
        script_file = src / "run.sh"
        script_file.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        script_file.chmod(0o755)

    def forbid_copystat(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(1, "Operation not permitted", str(dst))

    real_chmod = os.chmod

    def forbid_dst_chmod(path: Any, mode: int, *args: Any, **kwargs: Any) -> None:
        if isinstance(path, (str, os.PathLike)) and Path(path) == dst:
            raise PermissionError(1, "Operation not permitted", str(path))
        real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(shutil, "copystat", forbid_copystat)
    monkeypatch.setattr(os, "chmod", forbid_dst_chmod)

    try:
        run._copy_workspace(src, dst)
        assert (dst / "nb.ipynb").read_text(encoding="utf-8") == '{"cells": []}'
        assert (dst / "sub" / "nested" / "data.csv").read_text(encoding="utf-8") == "x,y\n1,2\n"
        assert (dst / "empty_dir").is_dir()

        copied_ro = dst / "readonly.txt"
        assert copied_ro.read_text(encoding="utf-8") == "immutable in /workspace"
        copied_ro.write_text("writable in /work", encoding="utf-8")
        assert copied_ro.read_text(encoding="utf-8") == "writable in /work"

        if ro_dir is not None and script_file is not None:
            copied_ro_dir = dst / "ro_dir"
            assert (copied_ro_dir / "inside.txt").read_text(encoding="utf-8") == "inside ro dir"
            (copied_ro_dir / ".necro-input.ipynb").write_text("{}", encoding="utf-8")
            copied_script = dst / "run.sh"
            assert bool(copied_script.stat().st_mode & stat.S_IXUSR)
    finally:
        real_chmod(readonly_file, 0o644)
        if ro_dir is not None:
            real_chmod(ro_dir, 0o755)


def test_copy_workspace_preserves_symlinks(tmp_path: Path) -> None:
    """Symlinks (files, directories, and dangling links) are preserved, not dereferenced."""
    src = tmp_path / "workspace"
    dst = tmp_path / "work"
    src.mkdir()
    dst.mkdir()
    (src / "real.txt").write_text("hello", encoding="utf-8")
    (src / "sub").mkdir()
    (src / "sub" / "item.txt").write_text("nested", encoding="utf-8")
    try:
        os.symlink("real.txt", src / "link.txt")
        os.symlink("sub", src / "sub_link")
        os.symlink("missing.txt", src / "dangling.txt")
    except OSError as exc:
        pytest.skip(f"symlinks unavailable in this environment: {exc}")

    run._copy_workspace(src, dst)
    assert (dst / "link.txt").is_symlink()
    assert os.readlink(dst / "link.txt") == "real.txt"
    assert (dst / "link.txt").read_text(encoding="utf-8") == "hello"
    assert (dst / "sub_link").is_symlink()
    assert os.readlink(dst / "sub_link") == "sub"
    assert (dst / "sub_link" / "item.txt").read_text(encoding="utf-8") == "nested"
    assert (dst / "dangling.txt").is_symlink()
    assert os.readlink(dst / "dangling.txt") == "missing.txt"


def test_main_succeeds_when_work_dir_rejects_copystat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: main() succeeds when /work already exists and rejects shutil.copystat."""
    workspace, work, out = tmp_path / "workspace", tmp_path / "work", tmp_path / "out"
    workspace.mkdir()
    work.mkdir()
    (workspace / "notebooks").mkdir()
    (workspace / "notebooks" / "demo.ipynb").write_text("{}", encoding="utf-8")
    seen: dict[str, Any] = {}

    def forbid_copystat(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(1, "Operation not permitted", str(work))

    def fake_run(notebook: Path, out_dir: Path, kernel: str, *rest: Any) -> int:
        seen["notebook"] = notebook
        return run.EXIT_OK

    monkeypatch.setattr(shutil, "copystat", forbid_copystat)
    monkeypatch.setattr(run, "WORKSPACE_DIR", workspace)
    monkeypatch.setattr(run, "WORK_DIR", work)
    monkeypatch.setattr(run, "OUT_DIR", out)
    monkeypatch.setattr(run, "KERNELSPEC_ROOT", tmp_path / "jupyter")
    monkeypatch.setattr(run, "run_notebook", fake_run)
    monkeypatch.setenv("NECRO_KERNEL_NAME", "necro-env")
    monkeypatch.delenv("JUPYTER_PATH", raising=False)

    assert run.main([]) == run.EXIT_OK
    assert seen["notebook"] == work / "notebooks" / "demo.ipynb"
