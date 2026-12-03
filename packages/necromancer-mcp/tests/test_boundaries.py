"""Import boundaries of the package. Covers necromancer-mcp R1.3."""

from __future__ import annotations

import ast
from pathlib import Path

import necromancer_mcp

PACKAGE_DIR = Path(necromancer_mcp.__file__).parent
FORBIDDEN = {"necromancer_worker", "apps", "scripts"}
MCP_MODULES = {"server.py", "__main__.py"}
HTTPX_MODULES = {"transport.py"}


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def _modules() -> list[Path]:
    modules = sorted(PACKAGE_DIR.rglob("*.py"))
    assert modules
    return modules


def test_no_import_of_worker_apps_or_scripts() -> None:
    """Covers necromancer-mcp R1.3."""
    for path in _modules():
        assert not _imported_roots(path) & FORBIDDEN, path.name


def test_only_server_and_main_import_mcp() -> None:
    """Covers necromancer-mcp R1.3."""
    for path in _modules():
        if path.name not in MCP_MODULES:
            assert "mcp" not in _imported_roots(path), path.name


def test_only_transport_imports_httpx() -> None:
    """Covers necromancer-mcp R1.3."""
    for path in _modules():
        if path.name not in HTTPX_MODULES:
            assert "httpx" not in _imported_roots(path), path.name
