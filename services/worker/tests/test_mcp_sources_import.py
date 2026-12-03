"""Worker side of the necromancer-mcp dependency. Covers necromancer-mcp R1.1, R10.5, R10.8."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

WORKER_DIR = Path(__file__).resolve().parents[1]
REPO = WORKER_DIR.parents[1]


def test_necromancer_mcp_imports_and_builds_client(tmp_path: Path) -> None:
    """Covers necromancer-mcp R1.1."""
    import necromancer_mcp

    from necromancer_worker.mcp_sources import client_from_env

    env = {
        "NECRO_MCP_CACHE_DIR": str(tmp_path / "cache"),
        "NECRO_MCP_DOWNLOAD_DIR": str(tmp_path / "dl"),
    }
    client = client_from_env(env)
    assert isinstance(client, necromancer_mcp.Necromancer)


def test_pyproject_pins_necromancer_mcp_exactly() -> None:
    """Covers necromancer-mcp R1.1."""
    data = tomllib.loads((WORKER_DIR / "pyproject.toml").read_text(encoding="utf-8"))
    assert "necromancer-mcp==0.1.0" in data["project"]["dependencies"]
    source = data["tool"]["uv"]["sources"]["necromancer-mcp"]
    assert source["path"] == "../../packages/necromancer-mcp"
    assert not source.get("editable", False)


def test_compose_worker_builds_list_additional_context() -> None:
    """Covers necromancer-mcp R1.1."""
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    found = 0
    for name, service in compose["services"].items():
        build = service.get("build")
        if isinstance(build, dict) and build.get("context") == "./services/worker":
            found += 1
            contexts = build.get("additional_contexts", {})
            assert contexts.get("necromancer_mcp") == "./packages/necromancer-mcp", name
    assert found >= 1


def test_dockerfile_sets_absolute_cache_dir() -> None:
    """Covers necromancer-mcp R10.5, R10.8."""
    text = (WORKER_DIR / "Dockerfile").read_text(encoding="utf-8")
    match = re.search(r"NECRO_MCP_CACHE_DIR=(\S+)", text)
    assert match is not None
    assert match.group(1).startswith("/")
    assert "/var/cache/necromancer-mcp" in text
