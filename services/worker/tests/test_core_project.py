"""Project file checks."""

from __future__ import annotations

import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def test_every_dependency_is_pinned_exactly() -> None:
    """Covers worker-foundation R1."""
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    specs = list(data["project"]["dependencies"])
    for group in data["dependency-groups"].values():
        specs.extend(item for item in group if isinstance(item, str))
    specs.extend(data["build-system"]["requires"])
    assert specs
    for spec in specs:
        assert "==" in spec, spec
        assert not any(op in spec for op in (">=", "<=", "~=", "!=", "*")), spec
