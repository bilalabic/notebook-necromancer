"""Tests for verifier wiring into the scheduler registry."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from necromancer_worker.code_pulse.ports import CriticalCells, CriticalCellSource
from necromancer_worker.core.blobstore import BlobStore, MemoryBlobStore, UnknownBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.db import DbConfigError, DbRole
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import ErrorClass, StageContext, StageFn, StageName, StageResult
from necromancer_worker.scheduler.registry import Registry, RegistryError
from necromancer_worker.scheduler.types import CleanupTarget, JobKind, Pool
from necromancer_worker.scheduler.wiring import load_wiring
from necromancer_worker.verifier import wiring as verifier_wiring
from necromancer_worker.verifier.adapters import RegistryFindingSink, SinkUnavailable
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.ports import StoredPaperText, VerifierDeps
from necromancer_worker.verifier.stage import figures_prefix
from necromancer_worker.verifier.testing import (
    FakeCells,
    FakeFindings,
    FakeFixes,
    FakeModel,
    FakePaperTexts,
    FakeRunFacts,
    FakeRunOutputs,
    InMemoryVerifierStore,
    model_reply,
)
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimMapping,
    ClaimResult,
    Confidence,
    CriticalCellsRecord,
    MappingMethod,
    Reason,
    Verdict,
)
from necromancer_worker.verifier.wiring import (
    CLEANUP_PARTICIPANT,
    VerifierProviders,
    build_deps,
    cleanup_participant,
    wire,
)

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def _uuid() -> str:
    return str(uuid.uuid4())


def _ctx(
    *,
    run_id: str | None = None,
    paper_id: str | None = None,
    job_id: str = "job-1",
    confidential: bool = False,
    blobs: Mapping[str, BlobStore] | None = None,
) -> StageContext:
    default_blobs: dict[str, BlobStore] = {
        "main": MemoryBlobStore(),
        "paper_texts": MemoryBlobStore(),
    }
    return StageContext(
        run_id=run_id or _uuid(),
        paper_id=paper_id or _uuid(),
        job_id=job_id,
        stage="verifying",
        confidential=confidential,
        requested_level=2,
        settings=WorkerSettings(
            environment="test",
            log_level="INFO",
            cache_dir=Path(".cache/test"),
            http_timeout_s=10.0,
            db_statement_timeout_ms=1000,
            blob_stores={},
        ),
        clock=FakeClock(NOW),
        logger=logging.getLogger("test.verifier.wiring"),
        blobs=default_blobs if blobs is None else blobs,
    )


def _noop_stage() -> StageFn:
    return lambda ctx: StageResult("completed")


class _StubSink:
    def add_finding(self, run_id: str, card: Mapping[str, object]) -> None:
        return None


def _register_other_specs(registry: Registry) -> None:
    """Register the non-verifier stages/sink/closers so run kinds become ready in the registry."""
    other_stages: tuple[tuple[StageName, Pool], ...] = (
        ("resolving", Pool.GENERAL),
        ("link_check", Pool.GENERAL),
        ("building_environment", Pool.GENERAL),
        ("running", Pool.GENERAL),
        ("repairing", Pool.REPAIRER),
        ("reported", Pool.VERIFIER),
    )
    for stage, pool in other_stages:
        registry.stage(stage, _noop_stage, pool)
    registry.finding_sink(lambda _role: _StubSink())
    registry.job(JobKind.RECIPE_LEARNING, _noop_stage, Pool.REPAIRER)
    for pool in (Pool.GENERAL, Pool.VERIFIER, Pool.REPAIRER):
        registry.job(JobKind.CONFIDENTIAL_CLEANUP, _noop_stage, pool)


class _DummyConn:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


# -- registrations and pool isolation ----------------------------------------------------------


def test_wire_registers_four_entries_in_expected_pools_without_touching_env() -> None:
    """Covers verifier R5, R12, R15: four registrations, pool isolation, lazy factories."""
    calls: list[str] = []

    class _StubCritical:
        def critical_cells(self, run_id: str) -> CriticalCells | None:
            return CriticalCells(cell_ids=("cell-1",), no_mapped_claims=False)

    def fake_connect(_env: Mapping[str, str]) -> Any:
        calls.append("connect")
        return _DummyConn()

    def fake_critical(_env: Mapping[str, str]) -> CriticalCellSource:
        calls.append("critical")
        return _StubCritical()

    providers = VerifierProviders(connect_verifier=fake_connect, critical_cells=fake_critical)
    registry = Registry()

    # wire succeeds with an empty env and calls zero providers.
    wire(registry, {}, providers=providers)
    assert calls == []

    # Verifier pool owns verifying, claim_mapping and cleanup participant "verifier".
    _register_other_specs(registry)
    verifier_phases = registry.phases_for(Pool.VERIFIER)
    assert (JobKind.CODE_PULSE, "verifying") in verifier_phases
    assert (JobKind.FULL_REPLICATION, "verifying") in verifier_phases
    assert (JobKind.CLAIM_MAPPING, "verifier") in verifier_phases

    # Neither general nor repairer lists any verifier handler or cleanup participant.
    for other_pool in (Pool.GENERAL, Pool.REPAIRER):
        other_phases = registry.phases_for(other_pool)
        assert not any(phase == "verifying" for _, phase in other_phases)
        assert not any(kind is JobKind.CLAIM_MAPPING for kind, _ in other_phases)
        assert CLEANUP_PARTICIPANT not in registry.cleanups_for(other_pool)

    assert CLEANUP_PARTICIPANT in registry.cleanups_for(Pool.VERIFIER)
    # Critical cell source is built lazily only on first get_critical_cells call.
    assert calls == []
    source = registry.get_critical_cells()
    assert calls == ["critical"]
    assert source.critical_cells("run-1") == CriticalCells(
        cell_ids=("cell-1",), no_mapped_claims=False
    )


def test_wire_with_no_verifier_dsn_succeeds_and_handler_fails_as_infrastructure() -> None:
    """Covers verifier R12, R15: wiring needs no DSN; handler fails as infrastructure without it."""
    registry = Registry()
    wire(registry, {})

    verifying_handler = registry.handler(Pool.VERIFIER, JobKind.CODE_PULSE, "verifying")
    mapping_handler = registry.handler(Pool.VERIFIER, JobKind.CLAIM_MAPPING, "verifier")
    assert verifying_handler is not None
    assert mapping_handler is not None

    for handler in (verifying_handler, mapping_handler):
        result = handler(_ctx())
        assert result.outcome == "failed"
        assert result.error_class is ErrorClass.INFRASTRUCTURE
        assert result.details["reason"] == "DbConfigError"


def test_critical_cells_factory_reads_code_pulse_dsn_not_verifier_dsn() -> None:
    """Covers verifier R5.1. critical_cells receives a lazy callable and reads no verifier DSN."""
    registered: list[object] = []

    class _SpyRegistry(Registry):
        def critical_cells(self, factory: Any) -> None:
            registered.append(factory)
            super().critical_cells(factory)

    keys_read: list[str] = []

    class _TrackingEnv(dict[str, str]):
        def get(self, key: str, default: Any = None) -> Any:
            keys_read.append(key)
            return super().get(key, default)

    registry = _SpyRegistry()
    wire(registry, _TrackingEnv())

    assert len(registered) == 1
    assert callable(registered[0])
    assert not isinstance(registered[0], CriticalCellSource)
    assert keys_read == []

    with pytest.raises(DbConfigError, match="NECRO_DB_URL_CODE_PULSE"):
        registry.get_critical_cells()
    assert "NECRO_DB_URL_VERIFIER" not in keys_read
    assert "NECRO_DB_URL_CODE_PULSE" in keys_read


def test_build_deps_without_paper_texts_store_fails() -> None:
    """Covers verifier R15, R18: repairer-like context without paper_texts cannot build deps."""
    registry = Registry()
    ctx = _ctx(blobs={"main": MemoryBlobStore()})
    with pytest.raises(UnknownBlobStore, match="paper_texts"):
        build_deps(ctx, {}, registry)


def test_load_wiring_discovers_verifier_module(tmp_path: Path) -> None:
    """Covers verifier R5, R12: scheduler load_wiring loads verifier.wiring with no secrets."""
    registry = Registry()
    wired = load_wiring(registry, {"NECRO_BLOB_MAIN_ROOT": str(tmp_path)})
    assert "verifier" in wired
    assert CLEANUP_PARTICIPANT in registry.cleanups_for(Pool.VERIFIER)


# -- cleanup participant -----------------------------------------------------------------------


def test_cleanup_participant_deletes_rows_and_figures_and_reports_counts_only() -> None:
    """Covers verifier R15.3-R15.5: CleanupResult carries CleanupCounts only, never claim text."""
    run_id, paper_id = _uuid(), _uuid()
    secret_text = "CONFIDENTIAL_MANUSCRIPT_CLAIM_VALUE_98765"
    store = InMemoryVerifierStore(confidential_runs={run_id})
    claim = Claim(
        claim_id=_uuid(),
        paper_id=paper_id,
        text_hash="h-1",
        kind=ClaimKind.QUALITATIVE,
        claim=secret_text,
        value=None,
        value_text=None,
        unit=None,
        table_figure=None,
        source_location="Section 1",
        rel_tol=None,
        abs_tol=None,
        partial_rel_tol=None,
        partial_abs_tol=None,
        partial_factor=None,
    )
    store.save_claims(paper_id, "h-1", [claim], [], "extracted")
    store.save_mappings(
        [ClaimMapping(run_id, claim.claim_id, "c1", "s1", MappingMethod.DETERMINISTIC, None)]
    )
    store.write_critical_cells(CriticalCellsRecord(run_id, ("c1",), None))
    store.insert_results(
        [
            ClaimResult(
                run_id=run_id,
                claim_id=claim.claim_id,
                claim=secret_text,
                table_figure=None,
                kind=ClaimKind.QUALITATIVE,
                unit=None,
                verdict=Verdict.NOT_CHECKED,
                reason=Reason.UNMAPPED,
                confidence=Confidence.LOW,
                level_label=None,
                final_call="human",
                model_label=None,
                achieved_level=2,
                run_data_missing=False,
                paper_value=None,
                produced_value=None,
                tolerance=None,
                partial_factor=None,
                abs_diff=None,
                rel_diff=None,
            )
        ]
    )
    paper_texts = MemoryBlobStore()
    paper_texts.put(f"{figures_prefix(paper_id)}fig1.png", b"png-bytes", content_type="image/png")

    providers = VerifierProviders(
        cleanup_store=lambda _env: store,
        cleanup_blobs=lambda _env: {"paper_texts": paper_texts},
        clock=lambda: FakeClock(NOW),
    )
    participant = cleanup_participant({}, providers=providers)
    target = CleanupTarget(
        run_id=run_id,
        paper_id=paper_id,
        job_id="job-clean",
        intake_id=None,
        journal_space_id="space-1",
    )
    result = participant(target)

    assert result.participant == CLEANUP_PARTICIPANT
    assert result.state == "done"
    assert result.deleted == 5
    assert result.detail is not None
    assert secret_text not in result.detail
    assert json.loads(result.detail) == {
        "claims": 1,
        "extractions": 1,
        "claim_results": 1,
        "claim_mappings": 1,
        "critical_cells": 1,
    }
    assert paper_texts.list_prefix(figures_prefix(paper_id)) == []

    # A public run returns failed (NotConfidential) without leaking data.
    public_target = CleanupTarget(
        run_id=_uuid(), paper_id=paper_id, job_id="job-pub", intake_id=None, journal_space_id=None
    )
    refused = participant(public_target)
    assert refused.participant == CLEANUP_PARTICIPANT
    assert refused.state == "failed"
    assert refused.deleted == 0
    assert refused.detail == "NotConfidential"

    # A target with no paper_id yet completes cleanly with zero counts.
    no_paper = participant(
        CleanupTarget(
            run_id=_uuid(), paper_id=None, job_id="job-np", intake_id=None, journal_space_id=None
        )
    )
    assert no_paper.state == "done"
    assert no_paper.deleted == 0


# -- confidential flag propagation through wired handlers --------------------------------------


@pytest.mark.parametrize("confidential", [False, True])
def test_wired_handler_passes_ctx_confidential_unchanged_to_model(
    monkeypatch: pytest.MonkeyPatch, confidential: bool
) -> None:
    """Covers verifier R15.1, R15.2: every model call from a wired handler keeps confidentiality."""
    run_id, paper_id = _uuid(), _uuid()
    model = FakeModel()
    model.script(
        "claim_extraction",
        model_reply(
            {
                "claims": [
                    {
                        "claim": "synthetic metric is 0.83",
                        "value_text": "0.83",
                        "unit": None,
                        "table_figure": "Table 1",
                        "kind": "numeric",
                        "source_location": "Section 2",
                    }
                ]
            },
            model_id="fake-small",
            input_tokens=10,
            output_tokens=5,
        ),
    )
    store = InMemoryVerifierStore()
    paper_texts = MemoryBlobStore()
    deps = VerifierDeps(
        model=model,
        texts=FakePaperTexts({paper_id: StoredPaperText("pdf", "sha-1", b"")}),
        cells=FakeCells(),
        outputs=FakeRunOutputs(),
        facts=FakeRunFacts().set_run(run_id, achieved_level=1, requested_level=2),
        fixes=FakeFixes(),
        findings=FakeFindings(),
        store=store,
        settings=VerifierSettings(),
        paper_texts=paper_texts,
        clock=FakeClock(NOW),
    )

    # Provide synthetic text via plain_text patch so extraction reaches FakeModel cleanly.
    from necromancer_worker.verifier import extraction as extraction_module
    from necromancer_worker.verifier.papertext import PaperText

    monkeypatch.setattr(
        extraction_module,
        "plain_text",
        lambda _stored: PaperText(
            text="The synthetic metric is 0.83 in Table 1.", sections=(), figures=()
        ),
    )
    monkeypatch.setattr(verifier_wiring, "build_deps", lambda *args, **kwargs: deps)

    registry = Registry()
    wire(registry, {})
    handler = registry.handler(Pool.VERIFIER, JobKind.CODE_PULSE, "verifying")
    assert handler is not None

    ctx = _ctx(
        run_id=run_id,
        paper_id=paper_id,
        job_id=f"job-{confidential}",
        confidential=confidential,
        blobs={"main": MemoryBlobStore(), "paper_texts": paper_texts},
    )
    result = handler(ctx)

    assert result.outcome == "completed"
    assert len(model.calls) == 1
    assert model.calls[0].confidential is confidential
    assert model.calls[0].job_id == f"job-{confidential}"


def test_build_deps_closes_connection_when_model_init_fails() -> None:
    """Covers verifier R12: a setup failure in model init does not leak the DB connection."""
    dummy = _DummyConn()

    def failing_model(_env: Mapping[str, str]) -> Any:
        raise DbConfigError("missing model config")

    providers = VerifierProviders(
        connect_verifier=lambda _env: cast(Any, dummy),
        model=failing_model,
    )
    with pytest.raises(DbConfigError):
        build_deps(_ctx(), {}, Registry(), providers=providers)
    assert dummy.closed is True


def test_cleanup_participant_missing_dsn_returns_failed_result() -> None:
    """Covers verifier R15: missing credentials fail the cleanup participant explicitly."""
    participant = cleanup_participant({})
    result = participant(
        CleanupTarget(
            run_id=_uuid(),
            paper_id=_uuid(),
            job_id="job-1",
            intake_id=None,
            journal_space_id=None,
        )
    )
    assert result.participant == CLEANUP_PARTICIPANT
    assert result.state == "failed"
    assert result.deleted == 0
    assert result.detail in {"DbConfigError", "UnknownBlobStore", "SettingsError"}


def test_build_deps_wires_registry_finding_sink_with_verifier_role() -> None:
    """Covers verifier R10.1. Finding sink is looked up per call with DbRole.VERIFIER."""
    dummy = _DummyConn()
    lookups: list[DbRole] = []
    cards: list[tuple[str, Mapping[str, object]]] = []

    class _RecordingSink:
        def add_finding(self, run_id: str, card: Mapping[str, object]) -> None:
            cards.append((run_id, dict(card)))

    class _SpyRegistry(Registry):
        def get_finding_sink(self, role: DbRole) -> Any:
            lookups.append(role)
            return super().get_finding_sink(role)

    registry = _SpyRegistry()
    providers = VerifierProviders(
        connect_verifier=lambda _env: cast(Any, dummy),
        model=lambda _env: FakeModel(),
    )
    deps = build_deps(_ctx(), {}, registry, providers=providers)
    assert isinstance(deps.findings, RegistryFindingSink)

    # Unregistered sink maps RegistryError -> SinkUnavailable on each attempt.
    with pytest.raises(SinkUnavailable):
        deps.findings.add_finding("run-0", {"what_broke": "synthetic"})
    assert lookups == [DbRole.VERIFIER]

    # Once registered, every add_finding call looks up the sink for DbRole.VERIFIER.
    registry.finding_sink(lambda _role: _RecordingSink())
    deps.findings.add_finding("run-1", {"what_broke": "first"})
    deps.findings.add_finding("run-2", {"what_broke": "second"})
    assert lookups == [DbRole.VERIFIER, DbRole.VERIFIER, DbRole.VERIFIER]
    assert cards == [
        ("run-1", {"what_broke": "first"}),
        ("run-2", {"what_broke": "second"}),
    ]
    verifier_wiring.close_deps(deps)
    assert dummy.closed is True


def test_close_deps_closes_model_port_connection() -> None:
    """Covers verifier R12: close_deps closes a model port that owns a DB connection."""
    dummy = _DummyConn()
    model_closed = False

    class _ClosableModel(FakeModel):
        def close(self) -> None:
            nonlocal model_closed
            model_closed = True

    registry = Registry()
    providers = VerifierProviders(
        connect_verifier=lambda _env: cast(Any, dummy),
        model=lambda _env: _ClosableModel(),
    )
    deps = build_deps(_ctx(), {}, registry, providers=providers)
    verifier_wiring.close_deps(deps)
    assert dummy.closed is True
    assert model_closed is True

    # Confirm RegistryError directly propagates as SinkUnavailable.
    empty = Registry()
    with pytest.raises(RegistryError):
        empty.get_finding_sink(DbRole.VERIFIER)
    with pytest.raises(SinkUnavailable):
        RegistryFindingSink(empty).add_finding("run-3", {"what_broke": "missing"})
