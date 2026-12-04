"""In-container runner: executes one notebook with papermill and writes per-cell records.

Imports with the standard library alone; papermill is loaded inside functions only.
Copies `/workspace` (the read-only snapshot mount) into the tmpfs `/work`, works there, writes
`/out/executed.ipynb`, `/out/cells.json` and `/out/files.json` plus allow-listed files under
`/out/files`.

The notebook runs in a kernel bound to the paper's environment: before papermill starts, the
runner writes a kernelspec for `/env/bin/python` into a directory it owns and puts that
directory on its own `JUPYTER_PATH`. The runner itself uses the tool venv (`/opt/necro`).
"""

from __future__ import annotations

import copy
import importlib
import json
import logging
import os
import re
import shutil
import stat
import sys
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

logger = logging.getLogger("necro_sandbox.run")

WORKSPACE_DIR = Path("/workspace")
WORK_DIR = Path("/work")
OUT_DIR = Path("/out")
ENV_PYTHON = "/env/bin/python"
KERNELSPEC_ROOT = Path("/tmp/necro-jupyter")
DEFAULT_KERNEL_NAME = "necro-env"
_KERNEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
EXECUTED_NAME = "executed.ipynb"
CELLS_NAME = "cells.json"
FILES_NAME = "files.json"
FILES_DIR = "files"

DEFAULT_CELL_TIMEOUT_S = 600
DEFAULT_FILE_TYPES = ("png", "jpg", "svg", "pdf")
DEFAULT_OUT_MAX_BYTES = 20 * 1024 * 1024

EXIT_OK = 0
EXIT_CELL_FAILED = 1
EXIT_RUNNER_FAILED = 2


def clear_outputs(nb_json: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of a notebook with stored outputs and papermill metadata removed."""
    nb: dict[str, Any] = copy.deepcopy(dict(nb_json))
    cells = nb.get("cells")
    if not isinstance(cells, list):
        return nb
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        meta = cell.get("metadata")
        if isinstance(meta, dict):
            meta.pop("papermill", None)
        if cell.get("cell_type") == "code":
            cell["outputs"] = []
            cell["execution_count"] = None
    return nb


def _cell_ids(nb_json: Mapping[str, Any], override: Sequence[str] | None) -> list[str]:
    ids: list[str] = []
    index = 0
    cells = nb_json.get("cells")
    for position, cell in enumerate(cells if isinstance(cells, list) else []):
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        if override is not None and index < len(override) and override[index]:
            cid = override[index]
        else:
            raw = cell.get("id")
            cid = raw if isinstance(raw, str) and raw else f"cell-{position}"
        ids.append(cid)
        index += 1
    return ids


def _text(value: Any) -> str:
    if isinstance(value, list):
        return "".join(str(part) for part in value)
    return "" if value is None else str(value)


def _duration(meta: Mapping[str, Any]) -> float | None:
    raw = meta.get("duration")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def _error_fields(cell: Mapping[str, Any]) -> tuple[str | None, str | None, str | None]:
    outputs = cell.get("outputs")
    for output in outputs if isinstance(outputs, list) else []:
        if isinstance(output, dict) and output.get("output_type") == "error":
            trace = output.get("traceback")
            lines = [str(x) for x in trace] if isinstance(trace, list) else []
            return (
                str(output.get("ename", "")) or None,
                str(output.get("evalue", "")) or None,
                "\n".join(lines) or None,
            )
    return None, None, None


def build_records(
    executed_nb_json: Mapping[str, Any],
    timeout_cells: Collection[str] = (),
    cell_ids: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """One record per code cell: id, status (ok|error|timeout|not_run) and error details.

    Cells after the first failed or timed-out cell are `not_run`.
    """
    ids = _cell_ids(executed_nb_json, cell_ids)
    code_cells = [
        c
        for c in (executed_nb_json.get("cells") or [])
        if isinstance(c, dict) and c.get("cell_type") == "code"
    ]
    records: list[dict[str, Any]] = []
    stopped = False
    for cid, cell in zip(ids, code_cells, strict=True):
        meta = cell.get("metadata")
        pm = meta.get("papermill") if isinstance(meta, dict) else None
        pm = pm if isinstance(pm, dict) else {}
        ename, evalue, trace = _error_fields(cell)
        status = str(pm.get("status", ""))
        failed = status == "failed" or bool(pm.get("exception")) or ename is not None
        record: dict[str, Any] = {
            "cell_id": cid,
            "status": "not_run",
            "duration_s": None,
            "error_type": None,
            "error_message": None,
            "traceback": None,
        }
        if stopped:
            records.append(record)
            continue
        if cid in timeout_cells:
            record.update(
                status="timeout",
                duration_s=_duration(pm),
                error_type=ename or "TimeoutError",
                error_message=evalue,
                traceback=trace,
            )
            stopped = True
        elif failed:
            record.update(
                status="error",
                duration_s=_duration(pm),
                error_type=ename,
                error_message=evalue,
                traceback=trace,
            )
            stopped = True
        elif status == "completed":
            record.update(status="ok", duration_s=_duration(pm))
        records.append(record)
    return records


def select_out_files(
    directory: Path,
    allowed_suffixes: Collection[str],
    max_bytes: int,
) -> tuple[list[Path], list[tuple[str, int]]]:
    """Pick allow-listed files under `directory`.

    Returns (files to keep, [(relative name, size)] for allow-listed files over the limit).
    """
    suffixes = {s.lower().lstrip(".") for s in allowed_suffixes}
    keep: list[Path] = []
    oversized: list[tuple[str, int]] = []
    if not directory.is_dir():
        return keep, oversized
    for path in sorted(directory.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower().lstrip(".") not in suffixes:
            continue
        size = path.stat().st_size
        if size > max_bytes:
            oversized.append((path.relative_to(directory).as_posix(), size))
        else:
            keep.append(path)
    return keep, oversized


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "")
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_list(name: str) -> list[str] | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    return [part.strip() for part in raw.split(",")]


def _find_notebook(root: Path, given: str | None) -> Path:
    if given:
        return root / given
    found = sorted(p for p in root.rglob("*.ipynb") if ".ipynb_checkpoints" not in p.parts)
    if not found:
        raise FileNotFoundError("no notebook in the work directory")
    return found[0]


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def _collect_files(work: Path, out: Path) -> None:
    suffixes = _env_list("NECRO_FILE_TYPES") or list(DEFAULT_FILE_TYPES)
    max_bytes = _env_int("NECRO_OUT_MAX_BYTES", DEFAULT_OUT_MAX_BYTES)
    keep, oversized = select_out_files(work, suffixes, max_bytes)
    names: list[str] = []
    for path in keep:
        rel = path.relative_to(work)
        target = out / FILES_DIR / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        names.append(rel.as_posix())
    _write_json(
        out / FILES_NAME,
        {
            "files": names,
            "truncated": [{"name": n, "size": s} for n, s in oversized],
        },
    )


def write_kernelspec(root: Path, name: str, python: str = ENV_PYTHON) -> Path:
    """Write `<root>/kernels/<name>/kernel.json` for the interpreter `python`.

    The kernel starts `python -m ipykernel_launcher` and sees the interpreter's `bin`
    directory first on `PATH`, so shell-outs and `!pip` in cells reach the paper's environment.
    Returns `root`, which is what `JUPYTER_PATH` needs.
    """
    if not _KERNEL_NAME.fullmatch(name):
        raise ValueError("kernel name not allowed")
    bin_dir = str(PurePosixPath(python).parent)
    path = os.environ.get("PATH", "")
    spec = {
        "argv": [python, "-m", "ipykernel_launcher", "-f", "{connection_file}"],
        "display_name": "Paper environment",
        "language": "python",
        "env": {
            "PATH": f"{bin_dir}{os.pathsep}{path}" if path else bin_dir,
            "VIRTUAL_ENV": str(PurePosixPath(python).parent.parent),
        },
    }
    target = root / "kernels" / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "kernel.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    return root


def activate_kernelspec(name: str, root: Path = KERNELSPEC_ROOT, python: str = ENV_PYTHON) -> None:
    """Write the kernelspec for `python` and put it first on this process's `JUPYTER_PATH`."""
    if not Path(python).exists():
        logger.warning("kernel interpreter %s does not exist", python)
    write_kernelspec(root, name, python)
    current = os.environ.get("JUPYTER_PATH", "")
    os.environ["JUPYTER_PATH"] = f"{root}{os.pathsep}{current}" if current else str(root)


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__


def run_notebook(
    notebook: Path,
    out: Path,
    kernel: str,
    cell_timeout_s: int,
    cell_ids: Sequence[str] | None,
) -> int:
    """Run `notebook` and write the executed copy and cell records; return an exit code."""
    raw = json.loads(notebook.read_text(encoding="utf-8"))
    cleared = clear_outputs(raw)
    clean_path = notebook.with_name(".necro-input.ipynb")
    clean_path.write_text(json.dumps(cleared), encoding="utf-8")
    executed_path = out / EXECUTED_NAME
    papermill = importlib.import_module("papermill")
    error: BaseException | None = None
    try:
        papermill.execute_notebook(
            str(clean_path),
            str(executed_path),
            kernel_name=kernel,
            execution_timeout=cell_timeout_s,
            cwd=str(notebook.parent),
            progress_bar=False,
            log_output=False,
            stdout_file=None,
            stderr_file=None,
        )
    except Exception as exc:
        error = exc
        logger.error("notebook execution failed: %s", type(exc).__name__)
    finally:
        clean_path.unlink(missing_ok=True)
    if not executed_path.is_file():
        _write_json(out / CELLS_NAME, build_records(cleared, (), cell_ids))
        return EXIT_RUNNER_FAILED
    executed = json.loads(executed_path.read_text(encoding="utf-8"))
    ids = _cell_ids(executed, cell_ids)
    timeouts: set[str] = set()
    if error is not None and _is_timeout(error):
        probe = build_records(executed, (), cell_ids)
        timeouts = {r["cell_id"] for r in probe if r["status"] == "error"}
    records = build_records(executed, timeouts, cell_ids)
    _write_json(out / CELLS_NAME, records)
    if error is None:
        return EXIT_OK
    failed = any(r["status"] in ("error", "timeout") for r in records)
    if not failed and ids:
        return EXIT_RUNNER_FAILED
    return EXIT_CELL_FAILED


def _copy_workspace(src: Path, dst: Path) -> None:
    """Copy workspace entries into `dst` without touching `dst`'s own metadata.

    In Linux containers `/work` is a root-owned `tmpfs` mount (`1777`), so calling
    `shutil.copytree(..., dst, dirs_exist_ok=True)` fails with `EPERM` when it runs
    `shutil.copystat(src, dst)` as uid 10001. Copying entries individually creates every
    child owned by the runner user and keeps copied directories and files writable.
    """
    dst.mkdir(parents=True, exist_ok=True)
    for entry in src.iterdir():
        target = dst / entry.name
        if entry.is_symlink():
            if target.is_symlink() or target.is_file():
                target.unlink()
            os.symlink(os.readlink(entry), target)
        elif entry.is_dir():
            _copy_workspace(entry, target)
        elif entry.is_file():
            shutil.copyfile(entry, target)
            mode = (stat.S_IMODE(entry.stat().st_mode) & 0o777) | stat.S_IRUSR | stat.S_IWUSR
            os.chmod(target, mode)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point: copy /workspace to /work, bind a kernel to /env, run, write /out."""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    args = list(sys.argv[1:] if argv is None else argv)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        kernel = os.environ.get("NECRO_KERNEL_NAME", DEFAULT_KERNEL_NAME)
        activate_kernelspec(kernel, KERNELSPEC_ROOT)
        _copy_workspace(WORKSPACE_DIR, WORK_DIR)
        notebook = _find_notebook(WORK_DIR, args[0] if args else None)
        code = run_notebook(
            notebook,
            OUT_DIR,
            kernel,
            _env_int("NECRO_CELL_TIMEOUT_S", DEFAULT_CELL_TIMEOUT_S),
            _env_list("NECRO_CELL_IDS"),
        )
        _collect_files(WORK_DIR, OUT_DIR)
        return code
    except Exception:
        logger.exception("runner failed")
        return EXIT_RUNNER_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
