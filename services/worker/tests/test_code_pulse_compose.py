"""Tests for the compose files of the code-pulse sandbox wiring."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> dict[str, Any]:
    data = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return _load("docker-compose.yml")


def test_gate_is_only_service_with_socket(compose: dict[str, Any]) -> None:
    """Covers code-pulse R12.4."""
    for name, svc in compose["services"].items():
        mounts = [str(v) for v in svc.get("volumes", [])]
        has_socket = any("docker.sock" in m for m in mounts)
        assert has_socket == (name == "gate"), name
    assert compose["services"]["gate"]["networks"] == ["necro_control"]
    assert compose["services"]["gate"]["restart"] == "unless-stopped"


def test_gate_image_allow_list_matches_python_images(compose: dict[str, Any]) -> None:
    """Covers code-pulse R12.4: the production gate allows exactly the sandbox image tags."""
    from necromancer_worker.code_pulse.stage import (
        DEFAULT_IMAGE_REPOSITORY,
        DEFAULT_PYTHON_IMAGES,
    )

    raw = compose["services"]["gate"]["environment"]["NECRO_GATE_IMAGES"]
    listed = [part.strip() for part in raw.split(",")]
    expected = [f"{DEFAULT_IMAGE_REPOSITORY}:py{version}" for version in DEFAULT_PYTHON_IMAGES]
    assert listed == expected
    assert listed[0] == "notebook-necromancer/sandbox:py3.7"
    assert listed[-1] == "notebook-necromancer/sandbox:py3.12"


def test_egress_service(compose: dict[str, Any]) -> None:
    """Covers code-pulse R9.7."""
    egress = compose["services"]["egress"]
    assert set(egress["networks"]) == {"necro_index", "default"}
    hosts = egress["environment"]["NECRO_EGRESS_ALLOWED_HOSTS"]
    assert hosts == "pypi.org,files.pythonhosted.org"
    assert "necro_egress.py" in " ".join(egress["entrypoint"])


def test_networks_and_volumes_named(compose: dict[str, Any]) -> None:
    """Covers code-pulse R20.1."""
    for key in ("necro_control", "necro_index"):
        net = compose["networks"][key]
        assert net["name"] == key
        assert net["internal"] is True
    for key in ("necro_runs", "necro_envs", "necro_data"):
        assert compose["volumes"][key]["name"] == key


def test_worker_wiring(compose: dict[str, Any]) -> None:
    """Covers code-pulse R12.4."""
    worker = compose["services"]["worker"]
    assert set(worker["networks"]) == {"necro_control", "default"}
    env = worker["environment"]
    assert "NECRO_GATE_URL" in env
    assert "NECRO_EGRESS_URL" in env
    text = " ".join(str(v) for v in worker["volumes"])
    for key in ("necro_runs", "necro_envs", "necro_data"):
        assert key in text


def test_sandbox_build(compose: dict[str, Any]) -> None:
    """Covers code-pulse R9.7."""
    sandbox = compose["services"]["sandbox"]
    build = sandbox["build"]
    assert build["platforms"] == ["linux/amd64", "linux/arm64"]
    assert build["args"]["PAPER_PYTHON"] == "3.12"
    assert sandbox["image"] == "notebook-necromancer/sandbox:py3.12"
    assert sandbox["network_mode"] == "none"


def test_override_binds_loopback_only() -> None:
    """Covers code-pulse R12.4."""
    override = _load("docker-compose.test.yml")
    ports = override["services"]["gate"]["ports"]
    assert ports
    for port in ports:
        assert str(port).startswith("127.0.0.1:2376:")
    assert set(override["services"]) == {"gate"}
