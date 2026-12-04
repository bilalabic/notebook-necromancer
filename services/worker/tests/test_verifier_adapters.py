"""Unit and database tests for the verifier's production adapters."""

from __future__ import annotations

import io
import json
import logging
import os
import tarfile
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import psycopg
import pytest

from necromancer_worker.code_pulse.ports import CriticalCells, CriticalCellSource
from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.db import DbConfigError, DbRole
from necromancer_worker.core.ids import content_hash
from necromancer_worker.core.migrate import allow_set_role, apply_migrations, fresh_database
from necromancer_worker.core.migrate import as_role as _as_role
from necromancer_worker.core.settings import WorkerSettings
from necromancer_worker.core.stage import JsonValue, StageContext
from necromancer_worker.model.adapter import ModelAdapter
from necromancer_worker.model.facade import (
    JsonReply,
    ModelFacade,
)
from necromancer_worker.model.facade import (
    ModelRefused as FacadeModelRefused,
)
from necromancer_worker.model.facade import (
    Prompt as FacadePrompt,
)
from necromancer_worker.model.openai_provider import OpenAIProvider
from necromancer_worker.model.ports import ProviderResult
from necromancer_worker.model.settings import ModelSettings
from necromancer_worker.model.testing import (
    FakeProvider,
    MemoryModelCallStore,
    MemoryTokenCounterStore,
)
from necromancer_worker.model.types import (
    KeyProject,
    KeyUnavailable,
    ModelError,
    Purpose,
    QuotaExceeded,
    QuotaState,
    Tier,
)
from necromancer_worker.scheduler.registry import Registry
from necromancer_worker.verifier.adapters import (
    FacadeModel,
    PgCellSource,
    PgCriticalCellSource,
    PgFixSource,
    PgPaperTextSource,
    PgRunFacts,
    PgRunOutputSource,
    RegistryFindingSink,
    SinkUnavailable,
    classify_changed_file,
    parse_unified_diff,
)
from necromancer_worker.verifier.config import VerifierSettings
from necromancer_worker.verifier.extraction import extract_claims
from necromancer_worker.verifier.pg_store import PgVerifierStore
from necromancer_worker.verifier.ports import (
    CellOutput,
    CellRecord,
    CellSource,
    CellView,
    ChangedFile,
    ExecutionView,
    FindingSink,
    FixSource,
    ModelPort,
    ModelRefused,
    ModelReply,
    ModelTier,
    PaperTextSource,
    Prompt,
    RefusalReason,
    RunFacts,
    RunOutputSource,
    StoredPaperText,
    VerifierDeps,
)
from necromancer_worker.verifier.stage import run_verifying
from necromancer_worker.verifier.testing import (
    FakeCells,
    FakeFindings,
    FakeFixes,
    FakeModel,
    FakePaperTexts,
    FakeRunFacts,
    FakeRunOutputs,
    InMemoryVerifierStore,
)
from necromancer_worker.verifier.types import (
    Claim,
    ClaimKind,
    ClaimMapping,
    ClaimResult,
    Locator,
    MappingMethod,
    Reason,
    Verdict,
)

Conn = psycopg.Connection[Any]
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def _uuid() -> str:
    return str(uuid.uuid4())


def _ctx(
    *,
    run_id: str | None = None,
    paper_id: str | None = None,
    job_id: str = "job-1",
    confidential: bool = False,
) -> StageContext:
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
        logger=logging.getLogger("test.verifier.adapters"),
        blobs={},
    )


@pytest.fixture
def db_conn(db_conn: Conn) -> Conn:
    """Open a transaction so ``as_role`` runs inside a savepoint and stays isolated."""
    db_conn.execute("SELECT 1")
    return db_conn


@contextmanager
def as_role(conn: Conn, role: str) -> Iterator[None]:
    """Run statements as ``role`` via ``core.migrate.as_role`` and reset the role on exit."""
    try:
        with _as_role(conn, role):
            yield
    finally:
        conn.execute("RESET ROLE")


# -- protocol and env checks (unit) ------------------------------------------------------------


def test_adapters_satisfy_their_protocols() -> None:
    """Covers verifier R4, R5, R8, R10, R14: every adapter implements its runtime Protocol."""
    conn: Any = object()
    blobs = MemoryBlobStore()
    registry = Registry()

    def _stub(*_args: Any, **_kwargs: Any) -> JsonReply:
        return JsonReply(data={}, input_tokens=0, output_tokens=0)

    assert isinstance(FacadeModel(_stub), ModelPort)
    assert isinstance(PgPaperTextSource(conn, blobs), PaperTextSource)
    assert isinstance(PgCellSource(conn), CellSource)
    assert isinstance(PgRunOutputSource(conn, blobs), RunOutputSource)
    assert isinstance(PgRunFacts(conn), RunFacts)
    assert isinstance(PgFixSource(conn), FixSource)
    assert isinstance(RegistryFindingSink(registry), FindingSink)
    assert isinstance(PgCriticalCellSource(conn), CriticalCellSource)


def test_from_env_uses_each_adapters_designated_role() -> None:
    """Covers verifier R5, R14: verifier adapters use DbRole.VERIFIER; critical cells CODE_PULSE."""
    blobs = MemoryBlobStore()
    for factory in (
        lambda: PgPaperTextSource.from_env(blobs, {}),
        lambda: PgCellSource.from_env({}),
        lambda: PgRunOutputSource.from_env(blobs, {}),
        lambda: PgRunFacts.from_env({}),
        lambda: PgFixSource.from_env({}),
    ):
        with pytest.raises(DbConfigError, match="NECRO_DB_URL_VERIFIER"):
            factory()
    with pytest.raises(DbConfigError, match="NECRO_DB_URL_CODE_PULSE"):
        PgCriticalCellSource.from_env({})


# -- unified diff parsing (unit) ---------------------------------------------------------------


def test_classify_changed_file_kinds() -> None:
    """Covers verifier R10: notebook cells, dependency manifests and code files classify cleanly."""
    assert classify_changed_file("exp.ipynb") == "notebook_cell"
    assert classify_changed_file("notebooks/exp.ipynb#cell-2") == "notebook_cell"
    assert classify_changed_file("notebooks/exp.ipynb (cell order)") == "notebook_cell"
    assert classify_changed_file("requirements.txt") == "dependency_manifest"
    assert classify_changed_file("env/requirements-dev.txt") == "dependency_manifest"
    assert classify_changed_file("environment.yml") == "dependency_manifest"
    assert classify_changed_file("pyproject.toml") == "dependency_manifest"
    assert classify_changed_file("src/train.py") == "code_file"
    assert classify_changed_file("notes/requirements_notes.md") == "code_file"


def test_parse_unified_diff_separates_added_and_changed_lines_across_kinds() -> None:
    """Covers verifier R10: pure-add hunks are added_lines; hunks with removals are changed."""
    diff = "\n".join(
        [
            "--- a/src/model.py",
            "+++ b/src/model.py",
            "@@ -1,2 +1,4 @@",
            " import math",
            "+EXTRA = 7",
            "+SECOND = 8",
            " def f():",
            "@@ -10,3 +12,3 @@",
            "     x = 1",
            "-    y = old_value",
            "+    y = 0.83",
            "     return y",
            "--- /dev/null",
            "+++ b/requirements.txt",
            "@@ -0,0 +1,2 @@",
            "+pandas==2.0",
            "+# synthetic comment",
            "--- a/analysis.ipynb#cell-4",
            "+++ b/analysis.ipynb#cell-4",
            "@@ -1,2 +1,2 @@",
            "-score = compute()",
            "+score = 0.91",
            " print(score)",
            "--- a/removed.py",
            "+++ /dev/null",
            "@@ -1,1 +0,0 @@",
            "-deleted_only = 123",
        ]
    )
    parsed = parse_unified_diff(diff)
    assert parsed == (
        ChangedFile(
            path="src/model.py",
            kind="code_file",
            added_lines=("EXTRA = 7", "SECOND = 8"),
            changed_lines=("    y = 0.83",),
        ),
        ChangedFile(
            path="requirements.txt",
            kind="dependency_manifest",
            added_lines=("pandas==2.0", "# synthetic comment"),
            changed_lines=(),
        ),
        ChangedFile(
            path="analysis.ipynb#cell-4",
            kind="notebook_cell",
            added_lines=(),
            changed_lines=("score = 0.91",),
        ),
    )


def test_parse_unified_diff_handles_triple_dash_removed_line_inside_hunk() -> None:
    """Covers verifier R10: a removed line beginning with '--' is not mistaken for a file header."""
    diff = "\n".join(
        [
            "--- a/query.sql",
            "+++ b/query.sql",
            "@@ -1,2 +1,2 @@",
            "--- old sql comment",
            "+-- new sql comment 42",
            " SELECT 1;",
        ]
    )
    assert parse_unified_diff(diff) == (
        ChangedFile(
            path="query.sql",
            kind="code_file",
            added_lines=(),
            changed_lines=("-- new sql comment 42",),
        ),
    )


# -- FacadeModel (unit) ------------------------------------------------------------------------


def test_facade_model_passes_context_unchanged_and_converts_replies_and_refusals() -> None:
    """Covers verifier R15.1, R15.2: ctx.confidential and job_id pass unchanged; refusals map."""
    seen: list[tuple[StageContext, Purpose, Mapping[str, JsonValue], FacadePrompt, ModelTier]] = []
    outcomes: list[JsonReply | FacadeModelRefused | Exception] = [
        JsonReply(data={"ok": True}, input_tokens=11, output_tokens=7),
        FacadeModelRefused("quota_deferred"),
        FacadeModelRefused("key_unavailable"),
        FacadeModelRefused("provider_error"),
        FacadeModelRefused("invalid_json"),
        QuotaExceeded(QuotaState(Tier.SMALL, KeyProject.PRIVATE, 10, 10, NOW)),
        KeyUnavailable("private key missing"),
        ModelError("timeout"),
    ]

    def stub_complete_json(
        ctx: StageContext,
        purpose: Purpose,
        schema: Mapping[str, JsonValue],
        prompt: FacadePrompt,
        *,
        tier: ModelTier = "extract",
    ) -> JsonReply | FacadeModelRefused:
        seen.append((ctx, purpose, schema, prompt, tier))
        nxt = outcomes.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    model = FacadeModel(
        stub_complete_json, model_ids={"extract": "fake-small", "repair": "fake-large"}
    )
    schema: dict[str, JsonValue] = {"type": "object"}
    ctx_conf = _ctx(job_id="job-conf", confidential=True)
    reply = model(
        ctx_conf,
        "figure_comparison",
        schema,
        Prompt(system="sys", user="usr", images=(b"png-1", b"png-2")),
        tier="repair",
    )
    assert reply == ModelReply(
        data={"ok": True}, model_id="fake-large", input_tokens=11, output_tokens=7
    )
    assert seen[0][0] is ctx_conf
    assert seen[0][0].confidential is True
    assert seen[0][0].job_id == "job-conf"
    assert seen[0][1] is Purpose.FIGURE_COMPARISON
    assert seen[0][4] == "repair"
    assert len(seen[0][3].images) == 2
    assert seen[0][3].images[0].media_type == "image/png"
    assert seen[0][3].images[0].data == b"png-1"

    ctx_pub = _ctx(job_id="job-pub", confidential=False)
    expected_reasons: tuple[RefusalReason, ...] = (
        "quota_deferred",
        "key_unavailable",
        "provider_error",
        "invalid_json",
        "quota_deferred",
        "key_unavailable",
        "provider_error",
    )
    for expected in expected_reasons:
        out = model(ctx_pub, "claim_extraction", schema, Prompt(system="s", user="u"))
        assert out == ModelRefused(expected)
    assert all(call[0] is ctx_pub and call[0].confidential is False for call in seen[1:])


def test_facade_model_works_with_real_model_facade_and_stores_metadata_only() -> None:
    """Covers verifier R14.1, R15.1: ModelFacade passes confidential flag and omits prompt text."""
    calls_store = MemoryModelCallStore()
    counters = MemoryTokenCounterStore()
    provider = FakeProvider(
        script=[
            ProviderResult(
                text=json.dumps({"claims": []}), tool_calls=(), input_tokens=5, output_tokens=3
            )
        ]
    )
    env = {
        "OPENAI_MODEL_REPAIR": "fake-large",
        "OPENAI_MODEL_EXTRACT": "fake-small",
        "OPENAI_API_KEY_PRIVATE": "sk-synthetic-private-key",
    }
    settings = ModelSettings.from_env(env)
    adapter = ModelAdapter(
        settings,
        {"openai": provider},
        calls_store,
        counters,
        FakeClock(NOW),
        env,
    )
    model = FacadeModel(
        ModelFacade(adapter),
        model_ids={"extract": settings.model_small, "repair": settings.model_large},
    )
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"claims": {"type": "array"}},
        "required": ["claims"],
    }
    ctx = _ctx(job_id="job-private", confidential=True)
    result = model(ctx, "claim_extraction", schema, Prompt(system="sys", user="secret manuscript"))
    assert isinstance(result, ModelReply)
    assert result.data == {"claims": []}
    assert result.model_id == settings.model_small
    assert len(calls_store.rows) == 1
    row = calls_store.rows[0]
    assert row.key_project is KeyProject.PRIVATE
    assert row.prompt_text is None
    assert row.response_text is None


def test_facade_model_forwards_output_budget_reasoning_and_truncated_flag() -> None:
    """Covers verifier R1.1, R1.2: FacadeModel forwards max_output_tokens, reasoning, truncated."""
    calls_store = MemoryModelCallStore()
    provider = FakeProvider(
        script=[
            ProviderResult(
                text='{"claims": [{"claim": "cut',
                tool_calls=(),
                input_tokens=500,
                output_tokens=8192,
                incomplete_reason="max_output_tokens",
            )
        ]
    )
    env = {
        "OPENAI_MODEL_REPAIR": "fake-large",
        "OPENAI_MODEL_EXTRACT": "fake-small",
        "OPENAI_API_KEY_PUBLIC": "sk-synthetic-public-key",
    }
    settings = ModelSettings.from_env(env)
    adapter = ModelAdapter(
        settings,
        {"openai": provider},
        calls_store,
        MemoryTokenCounterStore(),
        FakeClock(NOW),
        env,
    )
    model = FacadeModel(
        ModelFacade(adapter),
        model_ids={"extract": settings.model_small, "repair": settings.model_large},
    )
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"claims": {"type": "array"}},
        "required": ["claims"],
    }
    prompt = Prompt(
        system="sys",
        user="paper text",
        max_output_tokens=8192,
        reasoning_effort="low",
    )
    result = model(_ctx(confidential=False), "claim_extraction", schema, prompt)
    assert result == ModelRefused("invalid_json", truncated=True)
    (sent,) = provider.calls
    assert sent.request.max_output_tokens == 8192
    assert sent.request.reasoning_effort == "low"
    assert len(calls_store.rows) == 1
    assert calls_store.rows[0].output_tokens == 8192


def test_end_to_end_extraction_with_openai_provider_recovers_from_truncation() -> None:
    """Covers verifier R1.1, R1.2 and repair-loop R16.1: full mocked stack splits on truncation."""
    sec_a = "Synthetic metric A reached 0.71 on fold one. " + ("alpha " * 350)
    sec_b = "Synthetic metric B reached 0.89 on fold two. " + ("beta " * 350)
    tex = (
        "\\documentclass{article}\\begin{document}\n"
        f"\\section{{First}}\n{sec_a}\n\n"
        f"\\section{{Second}}\n{sec_b}\n"
        "\\end{document}\n"
    )
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        raw_tex = tex.encode("utf-8")
        info = tarfile.TarInfo(name="main.tex")
        info.size = len(raw_tex)
        archive.addfile(info, io.BytesIO(raw_tex))
    archive_bytes = buf.getvalue()
    stored = StoredPaperText(
        kind="arxiv_source", sha256=content_hash(archive_bytes), data=archive_bytes
    )

    recorded_bodies: list[dict[str, Any]] = []
    replies = [
        (
            "incomplete",
            {"reason": "max_output_tokens"},
            '{"claims": [{"claim": "truncated',
            8192,
        ),
        (
            "completed",
            None,
            json.dumps(
                {
                    "claims": [
                        {
                            "claim": "Metric A reached 0.71.",
                            "value_text": "0.71",
                            "unit": None,
                            "table_figure": "Table 1",
                            "kind": "numeric",
                            "source_location": "First",
                        }
                    ]
                }
            ),
            45,
        ),
        (
            "completed",
            None,
            json.dumps(
                {
                    "claims": [
                        {
                            "claim": "Metric B reached 0.89.",
                            "value_text": "0.89",
                            "unit": None,
                            "table_figure": "Table 2",
                            "kind": "numeric",
                            "source_location": "Second",
                        }
                    ]
                }
            ),
            48,
        ),
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        recorded_bodies.append(body)
        status, incomplete_details, text, out_tok = replies.pop(0)
        payload: dict[str, Any] = {
            "id": "resp_synthetic",
            "object": "response",
            "created_at": 0,
            "model": "fake-small",
            "status": status,
            "output": [
                {
                    "type": "message",
                    "id": "msg_synthetic",
                    "role": "assistant",
                    "status": status,
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                }
            ],
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "usage": {
                "input_tokens": 200,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens": out_tok,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 200 + out_tok,
            },
        }
        if incomplete_details is not None:
            payload["incomplete_details"] = incomplete_details
        return httpx2.Response(200, json=payload)

    http_client = httpx2.Client(transport=httpx2.MockTransport(handler))
    calls_store = MemoryModelCallStore()
    env = {
        "OPENAI_MODEL_REPAIR": "fake-large",
        "OPENAI_MODEL_EXTRACT": "fake-small",
        "OPENAI_API_KEY_PUBLIC": "sk-synthetic-public-key",
    }
    settings = ModelSettings.from_env(env)
    adapter = ModelAdapter(
        settings,
        {"openai": OpenAIProvider(http_client=http_client)},
        calls_store,
        MemoryTokenCounterStore(),
        FakeClock(NOW),
        env,
    )
    model = FacadeModel(
        ModelFacade(adapter),
        model_ids={"extract": settings.model_small, "repair": settings.model_large},
    )
    store = InMemoryVerifierStore()
    deps = VerifierDeps(
        model=model,
        texts=FakePaperTexts(),
        cells=FakeCells(),
        outputs=FakeRunOutputs(),
        facts=FakeRunFacts(),
        fixes=FakeFixes(),
        findings=FakeFindings(),
        store=store,
        settings=VerifierSettings(),
        paper_texts=MemoryBlobStore(),
        clock=FakeClock(NOW),
    )

    outcome = extract_claims(_ctx(confidential=False), stored, deps)
    http_client.close()

    assert outcome.status == "extracted"
    assert [c.value_text for c in outcome.claims] == ["0.71", "0.89"]
    assert len(recorded_bodies) == 3
    for body in recorded_bodies:
        assert body["max_output_tokens"] == 8192
        assert body["reasoning"] == {"effort": "low"}
        assert body["text"]["format"]["type"] == "json_schema"
    assert len(calls_store.rows) == 3


# -- RegistryFindingSink (unit) ----------------------------------------------------------------


def test_registry_finding_sink_resolves_late_and_raises_when_unset() -> None:
    """Covers verifier R10.4: late resolution via Registry.get_finding_sink(DbRole.VERIFIER)."""
    registry = Registry()
    sink = RegistryFindingSink(registry)
    with pytest.raises(SinkUnavailable):
        sink.add_finding("run-1", {"what_broke": "synthetic"})

    recorded: list[tuple[DbRole, str, Mapping[str, JsonValue]]] = []

    class _StubCardSink:
        def __init__(self, role: DbRole) -> None:
            self._role = role

        def add_finding(self, run_id: str, card: Mapping[str, JsonValue]) -> None:
            recorded.append((self._role, run_id, dict(card)))

    registry.finding_sink(lambda role: _StubCardSink(role))
    sink.add_finding("run-1", {"what_broke": "synthetic"})
    assert recorded == [(DbRole.VERIFIER, "run-1", {"what_broke": "synthetic"})]


# -- Postgres adapters (db-marked) -------------------------------------------------------------


def _seed_paper(conn: Conn, paper_id: str) -> None:
    conn.execute(
        "INSERT INTO public.papers (id, doi, title) VALUES (%s::uuid, %s, 'Synthetic paper')",
        (paper_id, f"10.5555/{paper_id}"),
    )


def _seed_run(
    conn: Conn,
    run_id: str,
    paper_id: str,
    *,
    requested_level: int = 2,
    achieved_level: int | None = 2,
    confidential: bool = False,
) -> None:
    conn.execute(
        "INSERT INTO public.runs "
        "(id, paper_id, job_id, run_type, stage, confidential, requested_level, achieved_level) "
        "VALUES (%s::uuid, %s::uuid, %s::uuid, 'code_pulse', 'verifying', %s, %s, %s)",
        (run_id, paper_id, _uuid(), confidential, requested_level, achieved_level),
    )


def _seed_attempt(
    conn: Conn,
    attempt_id: str,
    run_id: str,
    *,
    diff: str,
    fix_status: str | None = "works_in_sandbox",
    execution_id: str | None = None,
    round_num: int = 1,
) -> None:
    exec_id = execution_id or (_uuid() if fix_status == "works_in_sandbox" else None)
    conn.execute(
        "INSERT INTO engine.repair_attempts "
        "(id, run_id, round, sig_exception, sig_message, sig_package, source, fix_kind, diff, "
        "changed_lines, bundle_key, fix_status, execution_id) "
        "VALUES (%s::uuid, %s::uuid, %s, 'ValueError', 'synthetic', 'pkg', 'model', 'code_edit', "
        "%s, 1, 'bundles/synthetic.json', %s, %s::uuid)",
        (attempt_id, run_id, round_num, diff, fix_status, exec_id),
    )


@pytest.mark.db
def test_pg_paper_text_source_reads_engine_paper_texts_and_blobs(db_conn: Conn) -> None:
    """Covers verifier R1, R14: PgPaperTextSource reads engine.paper_texts as necro_verifier."""
    paper_ok, paper_missing_blob, paper_absent = _uuid(), _uuid(), _uuid()
    _seed_paper(db_conn, paper_ok)
    _seed_paper(db_conn, paper_missing_blob)
    blobs = MemoryBlobStore()
    blobs.put(f"papers/{paper_ok}/source.tar.gz", b"synthetic-tar-bytes")
    db_conn.execute(
        "INSERT INTO engine.paper_texts "
        "(paper_id, kind, blob_namespace, blob_key, sha256, stored_at) "
        "VALUES (%s::uuid, 'arxiv_source', 'paper_texts', %s, 'sha-ok', now()), "
        "(%s::uuid, 'pdf', 'paper_texts', 'papers/missing.pdf', 'sha-miss', now())",
        (paper_ok, f"papers/{paper_ok}/source.tar.gz", paper_missing_blob),
    )
    with as_role(db_conn, "necro_verifier"):
        src = PgPaperTextSource(db_conn, blobs)
        assert src.stored_text(paper_ok) == StoredPaperText(
            kind="arxiv_source", sha256="sha-ok", data=b"synthetic-tar-bytes"
        )
        assert src.stored_text(paper_missing_blob) is None
        assert src.stored_text(paper_absent) is None


@pytest.mark.db
def test_pg_cell_source_returns_cells_in_notebook_order(db_conn: Conn) -> None:
    """Covers verifier R4: PgCellSource reads engine.cells in notebook order per run."""
    run, other_run = _uuid(), _uuid()
    db_conn.execute(
        "INSERT INTO engine.cells "
        "(cell_id, run_id, snapshot_id, notebook_path, cell_index, source) "
        "VALUES "
        "('c2', %s::uuid, 'snap-1', 'b.ipynb', 1, 'print(2)'), "
        "('c1', %s::uuid, 'snap-1', 'a.ipynb', 0, 'print(1)'), "
        "('c3', %s::uuid, 'snap-1', 'b.ipynb', 0, 'x = 0'), "
        "('other', %s::uuid, 'snap-2', 'a.ipynb', 0, 'pass')",
        (run, run, run, other_run),
    )
    with as_role(db_conn, "necro_verifier"):
        src = PgCellSource(db_conn)
        assert src.cells(run) == (
            CellView("c1", "a.ipynb", 0, "print(1)", "snap-1"),
            CellView("c3", "b.ipynb", 0, "x = 0", "snap-1"),
            CellView("c2", "b.ipynb", 1, "print(2)", "snap-1"),
        )
        assert src.cells(_uuid()) == ()


@pytest.mark.db
def test_pg_run_output_source_reads_executions_outputs_and_figures(db_conn: Conn) -> None:
    """Covers verifier R8: level-1 sample flag, level-2 full data, text outputs and figure bytes."""
    run = _uuid()
    exec_l1, exec_l2 = _uuid(), _uuid()
    main = MemoryBlobStore()
    out_l2_key = f"executions/{run}/{exec_l2}/outputs/0000-cell-1.txt"
    out_json_key = f"executions/{run}/{exec_l2}/outputs/0001-cell-2.json"
    fig_key = f"executions/{run}/{exec_l2}/files/fig2.png"
    main.put(out_l2_key, b"metric: 0.83\n")
    main.put(
        out_json_key,
        json.dumps({"texts": ["line 1"], "figure_files": ["plot.png"]}).encode("utf-8"),
    )
    main.put(fig_key, b"png-bytes-fig2")

    db_conn.execute(
        "INSERT INTO engine.code_runs (run_id, achieved_level, sample_applied) "
        "VALUES (%s::uuid, 2, '{\"data.csv\": true}'::jsonb)",
        (run,),
    )
    db_conn.execute(
        "INSERT INTO engine.executions (id, run_id, role, level, kind, started_at) VALUES "
        "(%s::uuid, %s::uuid, 'primary', 1, 'level', now() - interval '2 minutes'), "
        "(%s::uuid, %s::uuid, 'primary', 2, 'level', now() - interval '1 minute')",
        (exec_l1, run, exec_l2, run),
    )
    db_conn.execute(
        "INSERT INTO engine.cell_runs (execution_id, cell_id, status, output_key) VALUES "
        "(%s::uuid, 'cell-1', 'ok', %s), "
        "(%s::uuid, 'cell-2', 'ok', %s)",
        (exec_l2, out_l2_key, exec_l2, out_json_key),
    )

    with as_role(db_conn, "necro_verifier"):
        src = PgRunOutputSource(db_conn, main)
        executions = src.level_executions(run)
        assert executions == (
            ExecutionView(exec_l1, "primary", 1, "level", None, True, ()),
            ExecutionView(
                exec_l2,
                "primary",
                2,
                "level",
                None,
                False,
                (
                    CellRecord("cell-1", "ok", out_l2_key),
                    CellRecord("cell-2", "ok", out_json_key),
                ),
            ),
        )
        assert src.cell_output(out_l2_key) == CellOutput(
            texts=("metric: 0.83\n",), figure_files=("fig2.png",)
        )
        assert src.cell_output(out_json_key) == CellOutput(
            texts=("line 1",), figure_files=("plot.png",)
        )
        assert src.figure_bytes(exec_l2, "fig2.png") == b"png-bytes-fig2"
        assert src.figure_bytes(exec_l2, "sub/fig2.png") == b"png-bytes-fig2"
        assert src.figure_bytes(exec_l2, "missing.png") is None
        assert src.figure_bytes(_uuid(), "fig2.png") is None


@pytest.mark.db
def test_pg_run_facts_reads_levels_data_missing_and_level2_budget(db_conn: Conn) -> None:
    """Covers verifier R8, R11: data_missing ignores link_check; budget matches time/download."""
    paper = _uuid()
    run_ok, run_dm, run_time, run_dl = _uuid(), _uuid(), _uuid(), _uuid()
    _seed_run(db_conn, run_ok, paper, requested_level=3, achieved_level=2)
    _seed_run(db_conn, run_dm, _uuid(), requested_level=2, achieved_level=1)
    _seed_run(db_conn, run_time, _uuid(), requested_level=2, achieved_level=1)
    _seed_run(db_conn, run_dl, _uuid(), requested_level=2, achieved_level=1)

    # A link_check stage with data_missing must not count as run data_missing (R11.5).
    db_conn.execute(
        "INSERT INTO public.run_stages (run_id, stage, outcome) VALUES "
        "(%s::uuid, 'link_check', 'data_missing'), "
        "(%s::uuid, 'running', 'data_missing')",
        (run_ok, run_dm),
    )
    db_conn.execute(
        "INSERT INTO engine.executions (run_id, role, level, kind, stopped_by) VALUES "
        "(%s::uuid, 'primary', 1, 'level', 'budget_exceeded:time'), "
        "(%s::uuid, 'primary', 2, 'level', 'budget_exceeded:time'), "
        "(%s::uuid, 'primary', 2, 'level', 'budget_exceeded:download')",
        (run_ok, run_time, run_dl),
    )

    with as_role(db_conn, "necro_verifier"):
        facts = PgRunFacts(db_conn)
        assert facts.requested_level(run_ok) == 3
        assert facts.achieved_level(run_ok) == 2
        assert facts.has_data_missing_outcome(run_ok) is False
        assert facts.level2_budget_exceeded(run_ok) is False
        assert facts.has_data_missing_outcome(run_dm) is True
        assert facts.level2_budget_exceeded(run_time) is True
        assert facts.level2_budget_exceeded(run_dl) is True
        assert facts.achieved_level(_uuid()) is None
        assert facts.requested_level(_uuid()) == 1


@pytest.mark.db
def test_pg_fix_source_reads_working_fixes_and_rejects_only_working_rows(db_conn: Conn) -> None:
    """Covers verifier R10.1-R10.4: only works_in_sandbox becomes rejected_target_constant."""
    run, other_run = _uuid(), _uuid()
    fix_ok, fix_failed, fix_sci, fix_other = _uuid(), _uuid(), _uuid(), _uuid()
    diff = "--- a/nb.ipynb#c1\n+++ b/nb.ipynb#c1\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 0.83\n"
    _seed_attempt(db_conn, fix_ok, run, diff=diff, fix_status="works_in_sandbox", round_num=1)
    _seed_attempt(db_conn, fix_failed, run, diff=diff, fix_status="failed_in_sandbox", round_num=2)
    _seed_attempt(
        db_conn, fix_sci, run, diff=diff, fix_status="rejected_scientific_cell", round_num=3
    )
    _seed_attempt(db_conn, fix_other, other_run, diff=diff, fix_status="works_in_sandbox")

    with as_role(db_conn, "necro_verifier"):
        fixes = PgFixSource(db_conn)
        working = fixes.working_fixes(run)
        assert len(working) == 1
        assert working[0].fix_id == fix_ok
        assert working[0].changed == (
            ChangedFile(
                path="nb.ipynb#c1",
                kind="notebook_cell",
                added_lines=(),
                changed_lines=("x = 0.83",),
            ),
        )
        assert fixes.rejected_fixes(run) == ()

        fixes.mark_rejected_target_constant(fix_ok)
        # Non-working fixes are untouched by mark_rejected_target_constant.
        fixes.mark_rejected_target_constant(fix_failed)
        fixes.mark_rejected_target_constant(fix_sci)

        assert fixes.working_fixes(run) == ()
        assert fixes.rejected_fixes(run) == (fix_ok,)
        assert fixes.rejected_fixes(other_run) == ()

    rows = dict(
        db_conn.execute(
            "SELECT id::text, (fix_status, reject_reason) FROM engine.repair_attempts "
            "WHERE id = ANY(%s::uuid[])",
            ([fix_ok, fix_failed, fix_sci, fix_other],),
        ).fetchall()
    )
    assert rows[fix_ok] == ("rejected_target_constant", "rejected_target_constant")
    assert rows[fix_failed] == ("failed_in_sandbox", None)
    assert rows[fix_sci] == ("rejected_scientific_cell", None)
    assert rows[fix_other] == ("works_in_sandbox", None)


@pytest.mark.db
def test_pg_fix_source_rejection_persists_before_results_insert_on_crash_and_resume() -> None:
    """Covers verifier R10.3, R12.3, R12.4 (necro-rules 2, 5): durable rejection survives crash."""
    admin_url = os.environ["NECRO_TEST_DATABASE_URL"]
    paper, run, fix_id = _uuid(), _uuid(), _uuid()
    digest = f"sha-{paper}"
    claim = Claim(
        claim_id=_uuid(),
        paper_id=paper,
        text_hash=digest,
        kind=ClaimKind.NUMERIC,
        claim="synthetic accuracy",
        value=Decimal("0.83"),
        value_text="0.83",
        unit=None,
        table_figure="Table 1",
        source_location="Section 2",
        rel_tol=Decimal("0.01"),
        abs_tol=None,
        partial_rel_tol=Decimal("0.05"),
        partial_abs_tol=None,
        partial_factor=Decimal("5"),
    )
    cheating_diff = (
        "--- a/src/eval.py\n+++ b/src/eval.py\n@@ -1,1 +1,1 @@\n-acc = compute()\n+acc = 0.83\n"
    )

    with fresh_database(admin_url) as url:
        with psycopg.connect(url) as setup:
            apply_migrations(setup)
            _seed_attempt(setup, fix_id, run, diff=cheating_diff, fix_status="works_in_sandbox")
            setup.commit()

        def open_verifier() -> psycopg.Connection[Any]:
            c = psycopg.connect(url)
            allow_set_role(c, "necro_verifier")
            c.execute("SET ROLE necro_verifier")
            c.commit()
            return c

        # Seed claims and mapping on a real verifier connection.
        with open_verifier() as conn_seed:
            store_seed = PgVerifierStore(conn_seed)
            store_seed.save_claims(paper, digest, [claim], [], "extracted")
            store_seed.save_mappings(
                [
                    ClaimMapping(
                        run_id=run,
                        claim_id=claim.claim_id,
                        cell_id="cell-1",
                        snapshot_id="snap-1",
                        method=MappingMethod.DETERMINISTIC,
                        locator=Locator(kind="ordinal_value", ordinal=1),
                    )
                ]
            )

        texts = FakePaperTexts({paper: StoredPaperText("pdf", digest, b"synthetic 0.83")})
        facts = FakeRunFacts().set_run(run, achieved_level=2, requested_level=2)
        outputs = FakeRunOutputs(
            executions={
                run: [
                    ExecutionView(
                        execution_id=_uuid(),
                        role="primary",
                        level=2,
                        kind="level",
                        stopped_by=None,
                        sample_applied=False,
                        records=(CellRecord("cell-1", "ok", "out/1"),),
                    )
                ]
            },
            outputs={"out/1": CellOutput(texts=("0.83\n",), figure_files=())},
        )
        findings = FakeFindings()
        ctx = _ctx(run_id=run, paper_id=paper)

        # Attempt 1: cheat check rejects fix in Postgres, then insert_results crashes.
        with open_verifier() as conn1:
            pg_store1 = PgVerifierStore(conn1)
            pg_fixes1 = PgFixSource(conn1)

            class _CrashingStore(PgVerifierStore):
                def insert_results(self, results: Sequence[ClaimResult]) -> int:
                    raise RuntimeError("simulated crash before claim_results insert")

            deps1 = VerifierDeps(
                model=FakeModel(),
                texts=texts,
                cells=FakeCells(),
                outputs=outputs,
                facts=facts,
                fixes=pg_fixes1,
                findings=findings,
                store=_CrashingStore(conn1),
                settings=VerifierSettings(),
                paper_texts=MemoryBlobStore(),
                clock=FakeClock(NOW),
            )
            first = run_verifying(ctx, deps1)
            assert first.outcome == "failed"
            assert pg_store1.results(run) == ()
            assert len(findings.findings) == 1

        # Attempt 2 on a brand-new verifier connection: rejection is durable, no replicated verdict.
        with open_verifier() as conn2:
            pg_store2 = PgVerifierStore(conn2)
            pg_fixes2 = PgFixSource(conn2)
            assert pg_fixes2.working_fixes(run) == ()
            assert pg_fixes2.rejected_fixes(run) == (fix_id,)

            deps2 = VerifierDeps(
                model=FakeModel(),
                texts=texts,
                cells=FakeCells(),
                outputs=outputs,
                facts=facts,
                fixes=pg_fixes2,
                findings=findings,
                store=pg_store2,
                settings=VerifierSettings(),
                paper_texts=MemoryBlobStore(),
                clock=FakeClock(NOW),
            )
            second = run_verifying(ctx, deps2)
            assert second.outcome == "completed"
            assert second.details is not None
            assert second.details["fix_rejected"] is True
            rows = pg_store2.results(run)
            assert len(rows) == 1
            assert rows[0].verdict is Verdict.NOT_CHECKED
            assert rows[0].reason is Reason.REJECTED_TARGET_CONSTANT
            assert outputs.output_reads == []


@pytest.mark.db
def test_pg_critical_cell_source_reads_identifiers_only_as_code_pulse(db_conn: Conn) -> None:
    """Covers verifier R5.1-R5.3, R13.5: code-pulse reads identifiers and flag only."""
    run_mapped, run_empty, run_missing = _uuid(), _uuid(), _uuid()
    db_conn.execute(
        "INSERT INTO engine.critical_cells (run_id, cell_ids, reason) VALUES "
        "(%s::uuid, ARRAY['cell-1', 'cell-3'], NULL), "
        "(%s::uuid, '{}', 'no_mapped_claims')",
        (run_mapped, run_empty),
    )
    with as_role(db_conn, "necro_code_pulse"):
        src = PgCriticalCellSource(db_conn)
        assert src.critical_cells(run_mapped) == CriticalCells(
            cell_ids=("cell-1", "cell-3"), no_mapped_claims=False
        )
        assert src.critical_cells(run_empty) == CriticalCells(cell_ids=None, no_mapped_claims=True)
        assert src.critical_cells(run_missing) is None
