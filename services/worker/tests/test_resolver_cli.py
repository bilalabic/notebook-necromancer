"""Tests for the resolver manual-run CLI, with injected fakes. Data is synthetic."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.resolver.__main__ import CliRuntime, main
from necromancer_worker.resolver.config import ResolverSettings
from necromancer_worker.resolver.deps import ResolverDeps
from necromancer_worker.resolver.fakes import (
    FakeRor,
    InMemoryResolverStore,
    InMemoryTargetReader,
    not_configured_sources,
)
from necromancer_worker.resolver.sources import RorOrganization
from necromancer_worker.resolver.targets import TargetRef


def _runtime(reader: InMemoryTargetReader | None = None, ror: FakeRor | None = None) -> CliRuntime:
    sources = not_configured_sources()
    if ror is not None:
        sources = replace(sources, ror=ror)
    deps = ResolverDeps(
        sources=sources,
        store=InMemoryResolverStore(),
        paper_text_store=MemoryBlobStore(),
        settings=ResolverSettings(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        target_reader=reader,
    )
    return CliRuntime(deps)


def test_classify_prints_normalized_identifier(capsys: pytest.CaptureFixture[str]) -> None:
    """Covers resolver R1.1."""
    code = main(["classify", "https://doi.org/10.1234/ABC.1"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["type"] == "PaperInput"
    assert out["doi"].startswith("10.1234/")


def test_unsupported_input_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    """Covers resolver R1.1."""
    code = main(["classify", "not an identifier"])
    assert code == 2
    assert json.loads(capsys.readouterr().out)["error"] == "unsupported_input"


def test_resolve_target_dry_run_prints_result(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    """Covers resolver R17.1."""
    monkeypatch.setenv("NECRO_CACHE_DIR", str(tmp_path))
    reader = InMemoryTargetReader()
    target_id = uuid4()
    reader.targets[target_id] = TargetRef(
        target_id=target_id, type="institution", identifier="Synthetic U", ror_id=None
    )
    code = main(
        ["resolve-target", "--target-id", str(target_id), "--dry-run"],
        lambda dry: _runtime(reader) if dry else pytest.fail("expected dry run"),
    )
    out = json.loads(capsys.readouterr().out)
    assert out["outcome"] in {"done", "failed"}
    assert code in {0, 1, 2, 3}
    assert out["outcome"] == "done" or out["reason_code"] is not None


def test_unknown_target_exits_2(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    """Covers resolver R17.1."""
    monkeypatch.setenv("NECRO_CACHE_DIR", str(tmp_path))
    code = main(
        ["resolve-target", "--target-id", str(uuid4()), "--dry-run"],
        lambda dry: _runtime(InMemoryTargetReader()),
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 2
    assert out["reason_code"] == "invalid_job_input"


def test_institution_search_prints_candidates(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    """Covers resolver R17.1."""
    monkeypatch.setenv("NECRO_CACHE_DIR", str(tmp_path))
    ror = FakeRor(
        searches={
            "Synthetic U": [RorOrganization(ror_id="https://ror.org/0abc12345", name="Synthetic U")]
        }
    )
    code = main(
        ["institution-search", "--payload-json", '{"name": "Synthetic U"}', "--dry-run"],
        lambda dry: _runtime(ror=ror),
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["details"]["candidates"][0]["name"] == "Synthetic U"


def test_source_unavailable_exits_3(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    """Covers resolver R17.1."""
    monkeypatch.setenv("NECRO_CACHE_DIR", str(tmp_path))
    code = main(
        ["institution-search", "--payload-json", '{"name": "X"}', "--dry-run"],
        lambda dry: _runtime(),
    )
    assert code == 3
    assert json.loads(capsys.readouterr().out)["reason_code"] == "source_unavailable"
