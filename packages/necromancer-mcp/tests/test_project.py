"""Project skeleton tests."""

import tomllib
from pathlib import Path

import necromancer_mcp


def test_package_imports_with_version() -> None:
    """Covers necromancer-mcp R1.1."""
    assert isinstance(necromancer_mcp.__version__, str)


def test_pyproject_declares_console_script() -> None:
    """Covers necromancer-mcp R1.1."""
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert data["project"]["scripts"]["necromancer-mcp"] == "necromancer_mcp.__main__:main"
