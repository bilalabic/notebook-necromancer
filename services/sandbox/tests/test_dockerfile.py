"""Dockerfile pinning checks. Covers code-pulse R12.4."""

from __future__ import annotations

import re
from pathlib import Path

SANDBOX = Path(__file__).resolve().parents[1]
_FROM = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)", re.IGNORECASE | re.MULTILINE)
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def _froms(path: Path) -> list[str]:
    return _FROM.findall(path.read_text(encoding="utf-8"))


def test_gate_dockerfile_from_lines_are_digest_pinned() -> None:
    """Covers code-pulse R12.4."""
    images = _froms(SANDBOX / "gate.Dockerfile")
    assert images, "gate.Dockerfile has no FROM"
    for image in images:
        assert _DIGEST.search(image), f"FROM {image} is not pinned by digest"


def test_gate_dockerfile_runs_non_root() -> None:
    """Covers code-pulse R12.4."""
    text = (SANDBOX / "gate.Dockerfile").read_text(encoding="utf-8")
    users = re.findall(r"^\s*USER\s+(\S+)", text, re.MULTILINE)
    assert users
    assert users[-1].split(":")[0] not in {"root", "0"}
