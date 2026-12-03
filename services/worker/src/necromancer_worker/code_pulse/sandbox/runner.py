"""SandboxRunner: runs install, notebook, cell-prefix and sample containers.

This is the only module that starts containers (R12.6). It builds specs with
``sandbox.spec``, drives a ``ContainerEngine`` (create, start, wait, logs, remove only),
reads the run's ``/out`` directory, applies the size limits and the file allow-list
(R13.3-R13.5), masks all stored text (R13.2) and uploads to the blob store.

Failure classes (R14.6, R14.7): an unreachable engine or blob store gives
``infrastructure``; a failing cell gives ``code``; a runner crash or a failed install gives
``environment``; a wall-time overrun gives ``code`` with ``stopped_by="time_limit"``; a notebook
whose ``/out`` directory grows past ``SandboxSettings.out_max_mb`` is removed and gives ``code``
with ``stopped_by="disk_limit"``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from necromancer_worker.code_pulse.sample import SampleResult
from necromancer_worker.code_pulse.sandbox.engine import (
    ERROR_CLASS_INFRASTRUCTURE,
    ContainerEngine,
    EngineError,
    ImageMissing,
    WaitResult,
)
from necromancer_worker.code_pulse.sandbox.spec import (
    DEFAULT_NOTEBOOK_CMD,
    ContainerSpec,
    Limits,
    RunMounts,
    install_spec,
    notebook_spec,
    probe_spec,
    sample_spec,
)
from necromancer_worker.code_pulse.secrets_mask import mask, truncate
from necromancer_worker.code_pulse.types import (
    CellRecord,
    CellStatus,
    ExecutionResult,
    RevisionRole,
    StoredFile,
    TruncatedFile,
)

if TYPE_CHECKING:
    from necromancer_worker.core.blobstore import (  # type: ignore[import-not-found, unused-ignore]
        BlobStore,
    )

log = logging.getLogger(__name__)

ERROR_CLASS_CODE = "code"
ERROR_CLASS_ENVIRONMENT = "environment"
STOPPED_TIME_LIMIT = "time_limit"
STOPPED_DISK_LIMIT = "disk_limit"
STOPPED_ENGINE = "engine_unavailable"

EXECUTED_NAME = "executed.ipynb"
CELLS_NAME = "cells.json"
FILES_DIR = "files"
_SAMPLE_PARQUET_CMD = ("python", "-m", "necro_sandbox.sample_parquet")
_MAX_JSON_BYTES = 32 * 1024 * 1024
_KB = 1024
_MB = 1024 * 1024
_SAFE_SEGMENT = re.compile(r"[a-z0-9_-][a-z0-9._-]*")
_UNSAFE_RUN = re.compile(r"[^a-z0-9_-]+")
_MAX_SEGMENT = 100
_MAX_SLUG = 60
_MAX_SUFFIX = 16
_DIGEST_HEX = 12


def _slug(text: str, limit: int) -> str:
    return _UNSAFE_RUN.sub("-", text.lower()).strip("-")[:limit].strip("-")


def key_segment(name: str) -> str:
    """Return ``name`` as one object-storage key segment made of ``[a-z0-9._-]`` only.

    ``core.blobstore`` accepts no other characters, but cell ids and output file names are
    the author's (``Fig1.PNG``, ``a1B2``). A name already in that form is kept. Any other name
    becomes a lowercase slug of its stem, the first 12 hex digits of its SHA-256 and its
    lowercased suffix, so two names that differ only in case or punctuation keep apart.
    """
    if len(name) <= _MAX_SEGMENT and ".." not in name and _SAFE_SEGMENT.fullmatch(name):
        return name
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        stem, suffix = name, ""
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:_DIGEST_HEX]
    slug = _slug(stem, _MAX_SLUG)
    base = f"{slug}-{digest}" if slug else digest
    tail = _slug(suffix, _MAX_SUFFIX)
    return f"{base}.{tail}" if tail else base


def key_path(rel: str) -> str:
    """Return a ``/``-separated relative path with every segment passed through key_segment."""
    return "/".join(key_segment(part) for part in rel.split("/"))


_GB_NANO = 1_000_000_000


class Clock(Protocol):
    """The part of ``core.clock.Clock`` the runner uses."""

    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...


@dataclass(frozen=True, slots=True)
class SandboxSettings:
    """Limits and paths for the runner; defaults are the CODE_PULSE_* proposals."""

    cell_timeout_s: int = 600
    cpus: int = 2
    memory_mb: int = 4096
    pids: int = 256
    disk_mb: int = 10240
    wall_s_l1: int = 900
    wall_s_l2: int = 1800
    wall_s_l3: int = 21600
    install_wall_s: int = 1800
    helper_wall_s: int = 300
    probe_wall_s: int = 60
    output_max_kb: int = 1024
    file_max_mb: int = 20
    # Cap on the total size of a notebook container's /out directory, checked on the worker
    # side every `out_poll_s` seconds while the container runs (the /out volume mount has no
    # size limit of its own). Over the cap the container is removed: stopped_by "disk_limit".
    out_max_mb: int = 512
    # Cap on the number of entries (files, directories, links) under /out, so empty files and
    # directories cannot exhaust inodes and blocks below the byte cap.
    out_max_entries: int = 100_000
    out_poll_s: float = 2.0
    file_types: tuple[str, ...] = ("png", "jpg", "svg", "pdf")
    log_max_bytes: int = 4 * _MB
    proxy_url: str = "http://egress:3128"

    @property
    def limits(self) -> Limits:
        return Limits(
            pids=self.pids,
            nano_cpus=self.cpus * _GB_NANO,
            memory_bytes=self.memory_mb * _MB,
            disk_bytes=self.disk_mb * _MB,
        )

    @property
    def out_max_bytes(self) -> int:
        return self.out_max_mb * _MB

    def wall_s(self, level: int) -> int:
        """Total wall time of one container for a verification level (1, 2 or 3)."""
        return {1: self.wall_s_l1, 2: self.wall_s_l2, 3: self.wall_s_l3}.get(level, self.wall_s_l3)


@dataclass(frozen=True, slots=True)
class InstallRequest:
    run_id: str
    name: str
    image: str
    mounts: RunMounts
    env: Mapping[str, str] = field(default_factory=dict)
    cmd: Sequence[str] | None = None


@dataclass(frozen=True, slots=True)
class InstallResult:
    ok: bool
    exit_code: int | None
    error_class: str | None
    stopped_by: str | None
    log_key: str | None
    log_excerpt: str | None
    duration_s: float = 0.0


@dataclass(frozen=True, slots=True)
class NotebookRequest:
    """One notebook container. `out_dir` is the worker-side path of the container's /out."""

    run_id: str
    execution_id: str
    level: int
    image: str
    mounts: RunMounts
    out_dir: Path
    kernel_name: str = "python3"
    role: RevisionRole = RevisionRole.PRIMARY
    notebook: str | None = None
    cell_ids: tuple[str, ...] = ()
    until_cell: str | None = None
    checkpoint: str | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    extra_hosts: Mapping[str, str] = field(default_factory=dict)
    cell_timeout_s: int | None = None


@dataclass(frozen=True, slots=True)
class SampleRequest:
    """Parquet sample helper: container paths for source and destination."""

    run_id: str
    image: str
    mounts: RunMounts
    src: str
    dest: str
    n_records: int
    env: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Finished:
    exit_code: int | None
    timed_out: bool
    logs: str
    stopped_by: str | None = None


def _entry_bytes(entry: os.DirEntry[str]) -> int:
    """Disk use of one file or directory: allocated blocks where the platform reports them."""
    st = entry.stat(follow_symlinks=False)
    return max(
        st.st_size if entry.is_file(follow_symlinks=False) else 0, getattr(st, "st_blocks", 0) * 512
    )


def directory_usage(
    path: Path, stop_bytes: int | None = None, stop_entries: int | None = None
) -> tuple[int, int]:
    """Bytes and number of entries under `path`; symlinks are counted but never followed.

    Bytes are each file's size or allocated blocks, whichever is larger, plus the blocks of
    every directory, so empty files and directories still count. Unreadable or vanishing
    entries count as zero bytes. The walk ends as soon as either total passes its cap, which
    bounds the cost of checking a directory that keeps growing.
    """
    total = 0
    count = 0
    pending = [path]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    count += 1
                    try:
                        if not entry.is_symlink():
                            total += _entry_bytes(entry)
                            if entry.is_dir(follow_symlinks=False):
                                pending.append(Path(entry.path))
                    except OSError:
                        pass
                    if (stop_bytes is not None and total > stop_bytes) or (
                        stop_entries is not None and count > stop_entries
                    ):
                        return total, count
        except OSError:
            continue
    return total, count


def directory_size(path: Path, stop_above: int | None = None) -> int:
    """Bytes under `path` as `directory_usage` counts them."""
    return directory_usage(path, stop_bytes=stop_above)[0]


class _DiskWatch:
    """Removes a running container whose `/out` directory grows past a size cap.

    A thread polls the directory on the worker side while the runner blocks in ``wait``.
    Removing the container makes ``wait`` return; ``removed`` tells the runner why.
    """

    def __init__(
        self,
        engine: ContainerEngine,
        container_id: str,
        directory: Path,
        max_bytes: int,
        interval_s: float,
        log_max_bytes: int,
        max_entries: int | None = None,
    ) -> None:
        self._engine = engine
        self._container_id = container_id
        self._directory = directory
        self._max_bytes = max_bytes
        self._max_entries = max_entries
        self._interval_s = max(interval_s, 0.001)
        self._log_max_bytes = log_max_bytes
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="out-size-watch", daemon=True)
        self.exceeded = False
        self.removed = False
        self.logs = ""

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def _loop(self) -> None:
        while not self._stop.wait(self._interval_s):
            used, entries = directory_usage(self._directory, self._max_bytes, self._max_entries)
            if used <= self._max_bytes and (
                self._max_entries is None or entries <= self._max_entries
            ):
                continue
            self.exceeded = True
            try:  # the logs are gone once the container is removed
                self.logs = self._engine.logs(self._container_id, self._log_max_bytes)
            except EngineError:
                log.warning("reading logs before the disk-limit removal failed", exc_info=True)
            try:
                self._engine.remove(self._container_id)
            except EngineError:
                log.warning("container removal after the disk limit failed", exc_info=True)
                continue
            self.removed = True
            return


class SandboxRunner:
    """Runs containers through a ContainerEngine and collects what leaves them."""

    def __init__(
        self,
        engine: ContainerEngine,
        blob: BlobStore,
        settings: SandboxSettings,
        clock: Clock,
    ) -> None:
        self._engine = engine
        self._blob = blob
        self._settings = settings
        self._clock = clock

    # -- container lifecycle -------------------------------------------------

    def _run_container(
        self, spec: ContainerSpec, wall_s: float, out_dir: Path | None = None
    ) -> _Finished:
        """Create, start, wait and read logs; the container is always removed.

        With `out_dir` (the worker-side path of the container's /out) its size is checked
        while the container runs; over `out_max_mb` the container is removed.
        """
        container_id: str | None = None
        watch: _DiskWatch | None = None
        try:
            container_id = self._engine.create(spec)
            if out_dir is not None:
                watch = _DiskWatch(
                    self._engine,
                    container_id,
                    out_dir,
                    self._settings.out_max_bytes,
                    self._settings.out_poll_s,
                    self._settings.log_max_bytes,
                    self._settings.out_max_entries,
                )
                watch.start()
            self._engine.start(container_id)
            try:
                waited = self._engine.wait(container_id, wall_s)
            except EngineError:
                if watch is None or not watch.exceeded:
                    raise
                waited = WaitResult(exit_code=None)  # removed under the wait
            if watch is not None:
                watch.stop()
            if watch is not None and watch.removed:  # the container was removed by the watch
                stopped = None if waited.timed_out else STOPPED_DISK_LIMIT
                return _Finished(waited.exit_code, waited.timed_out, watch.logs, stopped)
            logs = self._engine.logs(container_id, self._settings.log_max_bytes)
            return _Finished(waited.exit_code, waited.timed_out, logs)
        finally:
            if watch is not None:
                watch.stop()
            if container_id is not None:
                try:
                    self._engine.remove(container_id)
                except EngineError:
                    log.warning("container removal failed", exc_info=True)

    def _store_log(self, key: str, text: str) -> tuple[str, str]:
        masked = truncate(mask(text), self._settings.log_max_bytes).text
        self._blob.put(key, masked.encode("utf-8"))
        return key, masked

    # -- install -------------------------------------------------------------

    def run_install(self, req: InstallRequest) -> InstallResult:
        started = self._clock.monotonic()
        extra: dict[str, Any] = {}
        if req.cmd is not None:
            extra["cmd"] = tuple(req.cmd)
        spec = install_spec(
            req.image,
            req.mounts,
            self._settings.limits,
            self._settings.proxy_url,
            req.env,
            **extra,
        )
        try:
            done = self._run_container(spec, self._settings.install_wall_s)
        except EngineError as exc:
            log.warning("install container failed: %s", type(exc).__name__)
            return InstallResult(
                ok=False,
                exit_code=None,
                error_class=exc.error_class,
                stopped_by=STOPPED_ENGINE,
                log_key=None,
                log_excerpt=None,
                duration_s=self._since(started),
            )
        key = f"installs/{req.run_id}/{key_segment(req.name)}.log"
        try:
            log_key, masked = self._store_log(key, done.logs)
        except Exception:
            log.exception("storing the install log failed")
            return InstallResult(
                ok=False,
                exit_code=done.exit_code,
                error_class=ERROR_CLASS_INFRASTRUCTURE,
                stopped_by=None,
                log_key=None,
                log_excerpt=None,
                duration_s=self._since(started),
            )
        excerpt = truncate(masked, 4 * _KB).text
        if done.timed_out:
            return InstallResult(
                ok=False,
                exit_code=None,
                error_class=ERROR_CLASS_ENVIRONMENT,
                stopped_by=STOPPED_TIME_LIMIT,
                log_key=log_key,
                log_excerpt=excerpt,
                duration_s=self._since(started),
            )
        ok = done.exit_code == 0
        return InstallResult(
            ok,
            done.exit_code,
            None if ok else ERROR_CLASS_ENVIRONMENT,
            None,
            log_key,
            excerpt,
            self._since(started),
        )

    def _since(self, started: float) -> float:
        return max(self._clock.monotonic() - started, 0.0)

    # -- notebook ------------------------------------------------------------

    def run_notebook(self, req: NotebookRequest) -> ExecutionResult:
        settings = self._settings
        spec = notebook_spec(
            req.image,
            req.mounts,
            settings.limits,
            self._notebook_env(req),
            req.extra_hosts,
            cmd=(*DEFAULT_NOTEBOOK_CMD, *((req.notebook,) if req.notebook else ())),
        )
        try:
            done = self._run_container(spec, settings.wall_s(req.level), req.out_dir)
        except EngineError as exc:
            log.warning("notebook container failed: %s", type(exc).__name__)
            return self._result(req, (), exc.error_class, STOPPED_ENGINE)
        stopped_by = STOPPED_TIME_LIMIT if done.timed_out else done.stopped_by
        try:
            return self._collect(req, done, stopped_by)
        except Exception:
            log.exception("collecting run output failed")
            return self._result(req, (), ERROR_CLASS_INFRASTRUCTURE, stopped_by)
        finally:
            shutil.rmtree(req.out_dir, ignore_errors=True)

    def run_until(self, req: NotebookRequest, cell_id: str) -> CellRecord:
        """Run the notebook up to and including `cell_id` and return that cell's record."""
        bounded = NotebookRequest(
            run_id=req.run_id,
            execution_id=req.execution_id,
            level=req.level,
            image=req.image,
            mounts=req.mounts,
            out_dir=req.out_dir,
            kernel_name=req.kernel_name,
            role=req.role,
            notebook=req.notebook,
            cell_ids=req.cell_ids,
            until_cell=cell_id,
            checkpoint=req.checkpoint,
            env=req.env,
            extra_hosts=req.extra_hosts,
            cell_timeout_s=req.cell_timeout_s,
        )
        result = self.run_notebook(bounded)
        for record in result.records:
            if record.cell_id == cell_id:
                return record
        return CellRecord(cell_id, CellStatus.NOT_RUN, None, None, None, None, None)

    def _notebook_env(self, req: NotebookRequest) -> dict[str, str]:
        s = self._settings
        env = {"HOME": "/tmp", "LANG": "C.UTF-8", "PYTHONHASHSEED": "0"}
        env.update(req.env)
        env["NECRO_CELL_TIMEOUT_S"] = str(req.cell_timeout_s or s.cell_timeout_s)
        env["NECRO_KERNEL_NAME"] = req.kernel_name
        env["NECRO_LEVEL"] = str(req.level)
        env["NECRO_OUT_MAX_BYTES"] = str(s.file_max_mb * _MB)
        env["NECRO_FILE_TYPES"] = ",".join(s.file_types)
        if req.cell_ids:
            env["NECRO_CELL_IDS"] = ",".join(req.cell_ids)
        if req.until_cell:
            env["NECRO_UNTIL_CELL"] = req.until_cell
        if req.checkpoint:
            env["NECRO_CHECKPOINT"] = req.checkpoint
        return env

    def _result(
        self,
        req: NotebookRequest,
        records: tuple[CellRecord, ...],
        error_class: str | None,
        stopped_by: str | None,
        **extra: Any,
    ) -> ExecutionResult:
        failing = next(
            (r.cell_id for r in records if r.status in (CellStatus.ERROR, CellStatus.TIMEOUT)),
            None,
        )
        return ExecutionResult(
            execution_id=req.execution_id,
            role=req.role,
            level=req.level,
            records=records,
            failing_cell=failing,
            error_class=error_class,
            stopped_by=stopped_by,
            **extra,
        )

    def _collect(
        self, req: NotebookRequest, done: _Finished, stopped_by: str | None
    ) -> ExecutionResult:
        out = req.out_dir
        prefix = f"executions/{req.run_id}/{req.execution_id}"
        log_key, _ = self._store_log(f"{prefix}/container.log", done.logs)
        executed = _read_json(out / EXECUTED_NAME)
        raw_records = _read_json(out / CELLS_NAME)
        texts = _cell_output_texts(executed)
        records = self._records(raw_records, texts, prefix)
        notebook_key, truncated = self._store_notebook(out / EXECUTED_NAME, prefix)
        files, over = self._store_files(out / FILES_DIR, prefix)
        failed = any(r.status in (CellStatus.ERROR, CellStatus.TIMEOUT) for r in records)
        if stopped_by in (STOPPED_TIME_LIMIT, STOPPED_DISK_LIMIT):
            error_class: str | None = ERROR_CLASS_CODE
        elif done.exit_code == 0:
            error_class = None
        elif failed:
            error_class = ERROR_CLASS_CODE
        else:
            error_class = ERROR_CLASS_ENVIRONMENT
        return self._result(
            req,
            records,
            error_class,
            stopped_by,
            notebook_key=notebook_key,
            log_key=log_key,
            files=tuple(files),
            truncated_files=tuple(truncated + over),
        )

    def _records(
        self, raw: Any, texts: Sequence[str | None], prefix: str
    ) -> tuple[CellRecord, ...]:
        if not isinstance(raw, list):
            return ()
        limit = self._settings.output_max_kb * _KB
        paired = len(texts) == len(raw)
        index: dict[str, dict[str, Any]] = {}
        records: list[CellRecord] = []
        for position, item in enumerate(raw):
            if not isinstance(item, dict) or not isinstance(item.get("cell_id"), str):
                continue
            cell_id: str = item["cell_id"]
            output_key: str | None = None
            text = texts[position] if paired else None
            if text:
                cut = truncate(mask(text), limit)
                output_key = f"{prefix}/outputs/{position:04d}-{key_segment(cell_id)}.txt"
                self._blob.put(output_key, cut.text.encode("utf-8"))
                index[cell_id] = {
                    "key": output_key,
                    "original_size": cut.original_size,
                    "truncated": cut.truncated,
                }
            records.append(
                CellRecord(
                    cell_id=cell_id,
                    status=_status(item.get("status")),
                    duration_s=_number(item.get("duration_s")),
                    error_type=_masked(item.get("error_type"), limit),
                    error_message=_masked(item.get("error_message"), limit),
                    traceback=_masked(item.get("traceback"), limit),
                    output_key=output_key,
                )
            )
        if index:
            body = json.dumps(index, sort_keys=True).encode("utf-8")
            self._blob.put(f"{prefix}/outputs/index.json", body)
        return tuple(records)

    def _store_notebook(self, path: Path, prefix: str) -> tuple[str | None, list[TruncatedFile]]:
        limit = self._settings.file_max_mb * _MB
        if not _is_regular(path, path.parent):
            return None, []
        size = path.stat().st_size
        if size > limit:
            return None, [TruncatedFile(path.name, size)]
        text = mask(path.read_text(encoding="utf-8", errors="replace"))
        key = f"{prefix}/{EXECUTED_NAME}"
        self._blob.put(key, text.encode("utf-8"))
        return key, []

    def _store_files(
        self, directory: Path, prefix: str
    ) -> tuple[list[StoredFile], list[TruncatedFile]]:
        s = self._settings
        allowed = {t.lower().lstrip(".") for t in s.file_types}
        limit = s.file_max_mb * _MB
        stored: list[StoredFile] = []
        over: list[TruncatedFile] = []
        if not directory.is_dir() or directory.is_symlink():
            return stored, over
        for path in sorted(directory.rglob("*")):
            if not _is_regular(path, directory):
                continue
            suffix = path.suffix.lower().lstrip(".")
            if suffix not in allowed:
                continue  # discarded with the container (R13.4)
            rel = path.relative_to(directory).as_posix()
            size = path.stat().st_size
            if size > limit:
                over.append(TruncatedFile(rel, size))
                continue
            data = path.read_bytes()
            if suffix == "svg":
                data = mask(data.decode("utf-8", errors="replace")).encode("utf-8")
            key = f"{prefix}/files/{key_path(rel)}"
            self._blob.put(key, data)
            stored.append(StoredFile(rel, key, len(data)))
        return stored, over

    # -- sample helper and probes -------------------------------------------

    def run_sample_helper(self, req: SampleRequest) -> SampleResult:
        """Run the Parquet sample helper; returns how many records were kept."""
        s = self._settings
        spec = sample_spec(
            req.image,
            req.mounts,
            s.limits,
            req.env,
            cmd=(*_SAMPLE_PARQUET_CMD, req.src, req.dest, str(max(req.n_records, 0))),
        )
        try:
            done = self._run_container(spec, s.helper_wall_s)
        except EngineError as exc:
            log.warning("sample helper failed: %s", type(exc).__name__)
            return SampleResult(False, 0)
        if done.timed_out or done.exit_code != 0:
            return SampleResult(False, 0)
        last = done.logs.strip().splitlines()[-1:] or [""]
        try:
            kept = int(last[0].strip())
        except ValueError:
            return SampleResult(False, 0)
        return SampleResult(kept >= 0, max(kept, 0))

    def probe_images(self, images: Sequence[str]) -> Mapping[str, bool]:
        """Report which images exist, using create and remove only; nothing is pulled."""
        present: dict[str, bool] = {}
        for image in images:
            try:
                container_id = self._engine.create(probe_spec(image, self._settings.limits))
            except ImageMissing:
                present[image] = False
                continue
            present[image] = True
            try:
                self._engine.remove(container_id)
            except EngineError:
                log.warning("probe container removal failed", exc_info=True)
        return present


def _is_regular(path: Path, root: Path) -> bool:
    """A regular file that is not a symlink and resolves inside `root`."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _read_json(path: Path) -> Any:
    if not _is_regular(path, path.parent) or path.stat().st_size > _MAX_JSON_BYTES:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _status(value: Any) -> CellStatus:
    try:
        return CellStatus(value)
    except ValueError:
        return CellStatus.ERROR


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _masked(value: Any, limit: int) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return truncate(mask(value), limit).text


def _join(value: Any) -> str:
    if isinstance(value, list):
        return "".join(str(part) for part in value)
    return "" if value is None else str(value)


def _cell_output_texts(executed: Any) -> list[str | None]:
    """Text output of every code cell of the executed notebook, in order."""
    cells = executed.get("cells") if isinstance(executed, dict) else None
    texts: list[str | None] = []
    for cell in cells if isinstance(cells, list) else []:
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        parts: list[str] = []
        outputs = cell.get("outputs")
        for output in outputs if isinstance(outputs, list) else []:
            if not isinstance(output, dict):
                continue
            kind = output.get("output_type")
            if kind == "stream":
                parts.append(_join(output.get("text")))
            elif kind in ("execute_result", "display_data"):
                data = output.get("data")
                if isinstance(data, dict) and "text/plain" in data:
                    parts.append(_join(data["text/plain"]))
        texts.append("".join(parts) or None)
    return texts
