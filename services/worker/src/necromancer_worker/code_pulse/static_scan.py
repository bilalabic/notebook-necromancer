"""Level-0 static scan: imports, data URLs, file paths and pip lines. Uses ast.parse only."""

from __future__ import annotations

import ast
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DATA_SUFFIXES: tuple[str, ...] = (
    ".csv",
    ".tsv",
    ".txt",
    ".json",
    ".jsonl",
    ".xls",
    ".xlsx",
    ".parquet",
    ".feather",
    ".h5",
    ".hdf5",
    ".npy",
    ".npz",
    ".pkl",
    ".pickle",
    ".zip",
    ".gz",
    ".tar",
    ".tgz",
    ".bz2",
    ".xz",
    ".dat",
    ".mat",
    ".sav",
    ".dta",
    ".tif",
    ".tiff",
    ".png",
    ".jpg",
    ".jpeg",
)
READER_CALLS: frozenset[str] = frozenset(
    {
        "read_csv",
        "read_excel",
        "read_parquet",
        "read_json",
        "open",
        "urlretrieve",
        "get",
        "load",
    }
)
_SKIP_DIRS: frozenset[str] = frozenset({".ipynb_checkpoints", ".git", "__pycache__", ".venv"})


@dataclass(frozen=True, slots=True)
class CellScan:
    """Findings of one code cell (or one whole .py file with index 0)."""

    path: str
    index: int
    imports: tuple[str, ...]
    data_urls: tuple[str, ...]
    file_paths: tuple[str, ...]
    pip_lines: tuple[str, ...]
    parse_error: bool


@dataclass(frozen=True, slots=True)
class ScanResult:
    """Union of all findings plus per-cell lists for later budgets."""

    imports: frozenset[str]
    data_urls: tuple[str, ...]
    file_paths: tuple[str, ...]
    pip_lines: tuple[str, ...]
    cells: tuple[CellScan, ...]
    unparsable: tuple[str, ...]


def _is_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _strip_magics(source: str) -> tuple[str, list[str]]:
    """Blank out lines starting with % or ! (keeps line numbers) and return them."""
    kept: list[str] = []
    magics: list[str] = []
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith(("%", "!")):
            magics.append(stripped)
            kept.append("")
        else:
            kept.append(line)
    return "\n".join(kept), magics


def _is_pip_line(line: str) -> bool:
    body = line.lstrip("%!").strip()
    return body.startswith(("pip install", "pip3 install", "python -m pip install")) or (
        "pip install" in body and line.startswith("!")
    )


def _scan_source(path: str, index: int, source: str) -> CellScan:
    code, magics = _strip_magics(source)
    pip_lines = tuple(m for m in magics if _is_pip_line(m))
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return CellScan(path, index, (), (), (), pip_lines, True)

    imports: list[str] = []
    urls: list[str] = []
    paths: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                imports.append(node.module.split(".")[0])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            bare = value.split("?")[0].split("#")[0].lower()
            if _is_url(value) and bare.endswith(DATA_SUFFIXES):
                urls.append(value)
        elif isinstance(node, ast.Call) and _call_name(node.func) in READER_CALLS:
            for arg in node.args[:1]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    if _is_url(arg.value):
                        urls.append(arg.value)
                    elif arg.value:
                        paths.append(arg.value)
            for kw in node.keywords:
                if (
                    kw.arg in {"filepath_or_buffer", "path", "file", "fname", "url"}
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                ):
                    if _is_url(kw.value.value):
                        urls.append(kw.value.value)
                    elif kw.value.value:
                        paths.append(kw.value.value)
    return CellScan(
        path,
        index,
        tuple(dict.fromkeys(imports)),
        tuple(dict.fromkeys(urls)),
        tuple(dict.fromkeys(paths)),
        pip_lines,
        False,
    )


def _notebook_sources(path: Path) -> list[tuple[int, str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("static scan could not read notebook %s", path.name)
        return []
    cells = data.get("cells", []) if isinstance(data, dict) else []
    out: list[tuple[int, str]] = []
    for i, cell in enumerate(cells):
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        src = cell.get("source", "")
        text = "".join(src) if isinstance(src, list) else str(src)
        out.append((i, text))
    return out


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def scan(root: Path, notebooks: Sequence[Path]) -> ScanResult:
    """Statically scan notebooks and .py files under root. Nothing is imported or executed."""
    cells: list[CellScan] = []
    for nb in notebooks:
        rel = _rel(root, nb)
        for index, text in _notebook_sources(nb):
            cells.append(_scan_source(rel, index, text))
    for py in sorted(root.rglob("*.py")):
        if any(part in _SKIP_DIRS for part in py.relative_to(root).parts):
            continue
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            logger.warning("static scan could not read %s", py.name)
            continue
        cells.append(_scan_source(_rel(root, py), 0, text))

    imports: set[str] = set()
    urls: list[str] = []
    paths: list[str] = []
    pips: list[str] = []
    bad: list[str] = []
    for c in cells:
        imports.update(c.imports)
        urls.extend(c.data_urls)
        paths.extend(c.file_paths)
        pips.extend(c.pip_lines)
        if c.parse_error:
            bad.append(f"{c.path}#{c.index}")
    return ScanResult(
        imports=frozenset(imports),
        data_urls=tuple(dict.fromkeys(urls)),
        file_paths=tuple(dict.fromkeys(paths)),
        pip_lines=tuple(dict.fromkeys(pips)),
        cells=tuple(cells),
        unparsable=tuple(bad),
    )
