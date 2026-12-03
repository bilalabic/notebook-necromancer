"""Boundary tests for the worker side of necromancer-mcp. Covers necromancer-mcp R1.3."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
PACKAGE = "necromancer_worker"
PACKAGE_DIR = SRC / PACKAGE

MCP = "necromancer_mcp"
MCP_SOURCES = f"{PACKAGE}.mcp_sources"
ALLOWED_MCP_IMPORTERS = (MCP_SOURCES, f"{PACKAGE}.link_pulse.mcp_adapter")
ALLOWED_FROM_MCP_SOURCES = (
    MCP,
    f"{PACKAGE}.core",
    f"{PACKAGE}.resolver.sources",
    f"{PACKAGE}.mcp_sources",
)
WIRING_PREFIXES = (f"{PACKAGE}.scheduler.wiring", f"{PACKAGE}.link_pulse.wiring")
FACADE_NAMES = {"Necromancer", "McpSettings"}
EXTERNAL_HOSTS = (
    "archive.org",
    "softwareheritage.org",
    "zenodo.org/api",
    "export.arxiv.org",
    "api.openalex.org",
)
STDLIB = set(__import__("sys").stdlib_module_names)


def _module_name(path: Path) -> str:
    parts = path.relative_to(SRC).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _modules() -> list[tuple[str, Path]]:
    return [(_module_name(p), p) for p in sorted(PACKAGE_DIR.rglob("*.py"))]


def _in(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == p or name.startswith(p + ".") for p in prefixes)


def _imports(path: Path, module: str) -> list[tuple[int, str]]:
    """Absolute module names imported by a file, with the line of each import."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    is_package = path.name == "__init__.py"
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = module.split(".")
                drop = node.level - 1 if is_package else node.level
                parent = parent[: len(parent) - drop] if drop else parent
                base = ".".join([*parent, base] if base else parent)
            found.append((node.lineno, base))
            # "from pkg import submodule" may name a module
            found.extend((node.lineno, f"{base}.{alias.name}") for alias in node.names)
    return found


def _mcp_sources_files() -> list[tuple[str, Path]]:
    return [(m, p) for m, p in _modules() if _in(m, (MCP_SOURCES,))]


def test_mcp_sources_exists() -> None:
    """Covers necromancer-mcp R1.3."""
    assert _mcp_sources_files()


@pytest.mark.parametrize(("module", "path"), _mcp_sources_files())
def test_mcp_sources_imports_only_allowed_packages(module: str, path: Path) -> None:
    """Covers necromancer-mcp R1.3."""
    bad = []
    for line, name in _imports(path, module):
        top = name.split(".")[0]
        if top in STDLIB or top == "__future__":
            continue
        if top == PACKAGE and not _in(name, ALLOWED_FROM_MCP_SOURCES):
            # "from pkg import x" adds pkg.x; accept it only when its parent is allowed
            parent = name.rsplit(".", 1)[0]
            if _in(parent, ALLOWED_FROM_MCP_SOURCES) or parent == PACKAGE:
                continue
            bad.append(f"{path}:{line}: {name}")
        elif top != PACKAGE and top != MCP:
            bad.append(f"{path}:{line}: {name}")
    assert not bad, bad


def test_only_adapters_import_necromancer_mcp() -> None:
    """Covers necromancer-mcp R1.3."""
    bad: list[str] = []
    for module, path in _modules():
        if _in(module, ALLOWED_MCP_IMPORTERS):
            continue
        bad.extend(
            f"{path}:{line}: {name}"
            for line, name in _imports(path, module)
            if name == MCP or name.startswith(MCP + ".")
        )
    assert not bad, bad


def test_no_module_outside_adapters_names_external_source_hosts() -> None:
    """External sources are implemented once; no other module holds their hosts. Covers R1.3."""
    bad = []
    for module, path in _modules():
        if _in(module, ALLOWED_MCP_IMPORTERS):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                lowered = node.value.lower()
                if any(host in lowered for host in EXTERNAL_HOSTS):
                    bad.append(f"{path}:{node.lineno}: {node.value[:60]}")
    assert not bad, bad


def _wiring_files() -> list[tuple[str, Path]]:
    return [(m, p) for m, p in _modules() if _in(m, WIRING_PREFIXES)]


def test_wiring_modules_build_facade_only_through_client_from_env() -> None:
    """Covers necromancer-mcp R1.3."""
    bad = []
    for _, path in _wiring_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name in FACADE_NAMES:
                bad.append(f"{path}:{node.lineno}: {name}(...)")
    assert not bad, bad


def test_only_mcp_sources_defines_client_from_env() -> None:
    """Covers necromancer-mcp R1.3."""
    defined = []
    for module, path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "client_from_env":
                defined.append(module)
    assert defined == [MCP_SOURCES]
