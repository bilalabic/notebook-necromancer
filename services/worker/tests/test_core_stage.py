"""Tests for core.stage."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from necromancer_worker.core.stage import (
    RETRYABLE,
    TO_REPAIR,
    ErrorClass,
    StageContext,
    StageResult,
    run_cli,
)


def test_error_class_sets() -> None:
    """Covers worker-foundation R10."""
    assert set(RETRYABLE) == {ErrorClass.NETWORK_EXTERNAL, ErrorClass.INFRASTRUCTURE}
    assert set(TO_REPAIR) == {ErrorClass.ENVIRONMENT, ErrorClass.CODE}
    assert not RETRYABLE & TO_REPAIR


def test_failed_requires_error_class() -> None:
    """Covers worker-foundation R10."""
    with pytest.raises(ValueError):
        StageResult(outcome="failed")
    assert StageResult(outcome="failed", error_class=ErrorClass.CODE).error_class is ErrorClass.CODE


def test_other_outcome_rejects_error_class() -> None:
    """Covers worker-foundation R10."""
    with pytest.raises(ValueError):
        StageResult(outcome="done", error_class=ErrorClass.CODE)


def test_details_must_be_json() -> None:
    """Covers worker-foundation R10."""
    with pytest.raises(ValueError):
        StageResult(outcome="done", details={"x": object()})  # type: ignore[dict-item]
    with pytest.raises(ValueError):
        StageResult(outcome="done", details={"x": float("nan")})


def test_to_json_round_trip() -> None:
    """Covers worker-foundation R10."""
    result = StageResult(
        outcome="failed",
        error_class=ErrorClass.NETWORK_EXTERNAL,
        reason_code="timeout",
        details={"n": 1, "items": ["a", None]},
    )
    assert json.loads(result.to_json()) == {
        "outcome": "failed",
        "error_class": "network_external",
        "reason_code": "timeout",
        "details": {"n": 1, "items": ["a", None]},
    }


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NECRO_BLOB_STORES", "main")
    monkeypatch.setenv("NECRO_BLOB_MAIN_BACKEND", "fs")
    monkeypatch.setenv("NECRO_BLOB_MAIN_FS_ROOT", str(tmp_path / "blobs"))
    monkeypatch.setenv("NECRO_CACHE_DIR", str(tmp_path / "cache"))


def test_run_cli_paper_level(env: None, capsys: pytest.CaptureFixture[str]) -> None:
    """Covers worker-foundation R10."""
    seen: list[StageContext] = []

    def fn(ctx: StageContext) -> StageResult:
        seen.append(ctx)
        return StageResult(outcome="ok", details={"paper": ctx.paper_id})

    code = run_cli(
        "resolving",
        fn,
        ["--paper-id", "p1", "--run-id", "r1", "--job-id", "j1", "--confidential", "--level", "2"],
    )
    assert code == 0
    ctx = seen[0]
    assert (ctx.paper_id, ctx.run_id, ctx.job_id, ctx.stage) == ("p1", "r1", "j1", "resolving")
    assert ctx.confidential is True
    assert ctx.requested_level == 2
    assert ctx.target_id is None
    assert dict(ctx.payload) == {}
    assert "main" in ctx.blobs
    out = capsys.readouterr().out
    assert out.endswith("\n")
    assert json.loads(out)["outcome"] == "ok"


def test_run_cli_defaults(env: None) -> None:
    """Covers worker-foundation R10."""
    seen: list[StageContext] = []

    def fn(ctx: StageContext) -> StageResult:
        seen.append(ctx)
        return StageResult(outcome="ok")

    run_cli("running", fn, ["--paper-id", "p1"])
    ctx = seen[0]
    assert ctx.run_id and ctx.job_id and ctx.run_id != ctx.job_id
    assert ctx.requested_level == 1
    assert ctx.confidential is False


def test_run_cli_target_level(env: None, capsys: pytest.CaptureFixture[str]) -> None:
    """Covers worker-foundation R10."""
    seen: list[StageContext] = []

    def fn(ctx: StageContext) -> StageResult:
        seen.append(ctx)
        return StageResult(outcome="ok")

    code = run_cli("queued", fn, ["--target-id", "t1", "--payload-json", '{"a": [1, 2]}'])
    assert code == 0
    assert seen[0].target_id == "t1"
    assert seen[0].paper_id == ""
    assert dict(seen[0].payload) == {"a": [1, 2]}
    assert capsys.readouterr().out.strip()


def test_run_cli_failed_returns_one(env: None, capsys: pytest.CaptureFixture[str]) -> None:
    """Covers worker-foundation R10."""

    def fn(ctx: StageContext) -> StageResult:
        return StageResult(outcome="failed", error_class=ErrorClass.ENVIRONMENT)

    assert run_cli("running", fn, ["--paper-id", "p1"]) == 1
    assert json.loads(capsys.readouterr().out)["error_class"] == "environment"


def test_run_cli_non_object_payload_exits_2(env: None) -> None:
    """Covers worker-foundation R10."""
    called: list[int] = []

    def fn(ctx: StageContext) -> StageResult:
        called.append(1)
        return StageResult(outcome="ok")

    for bad in ("[1]", '"x"', "3", "not json"):
        with pytest.raises(SystemExit) as info:
            run_cli("running", fn, ["--paper-id", "p1", "--payload-json", bad])
        assert info.value.code == 2
    assert called == []


def test_run_cli_no_identifier_exits_2(env: None) -> None:
    """Covers worker-foundation R10."""
    called: list[int] = []

    def fn(ctx: StageContext) -> StageResult:
        called.append(1)
        return StageResult(outcome="ok")

    with pytest.raises(SystemExit) as info:
        run_cli("running", fn, [])
    assert info.value.code == 2
    assert called == []
