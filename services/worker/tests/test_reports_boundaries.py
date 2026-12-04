"""Static import/claims boundary tests and CLI contract tests for the reports package.

Covers reports R1, R8.5, R16, R17, R20 (design.md, Architecture and DC8).

Every static boundary check parses ``services/worker/src/necromancer_worker/reports`` via ``ast``.
Docstrings are skipped so explanatory documentation is never confused with SQL or code strings.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from necromancer_worker.core.blobstore import MemoryBlobStore
from necromancer_worker.core.clock import FakeClock
from necromancer_worker.core.http import HttpClient, HttpPolicy
from necromancer_worker.core.settings import Secret
from necromancer_worker.core.stage import StageContext
from necromancer_worker.reports.__main__ import HANDLERS, main
from necromancer_worker.reports.config import ReportsSettings
from necromancer_worker.reports.diff import ReportDiff
from necromancer_worker.reports.ports import (
    ChangeSet,
    Destination,
    DestinationRef,
    FailedRunView,
    OutboxRow,
    ReportsDeps,
)
from necromancer_worker.reports.testing import (
    FakeChannelDestinations,
    FakeClaimResults,
    FakeCodeFacts,
    FakeFixFacts,
    FakeLinkFacts,
    FakePaperFacts,
    FakeRunFacts,
    FakeTextModel,
    FakeTextRefusal,
    InMemoryOutboxStore,
    InMemoryReportStore,
)
from necromancer_worker.reports.types import (
    Channel,
    NoticeKind,
    PaperView,
    RunOutcome,
    RunType,
    RunView,
)

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
REPORTS = SRC_ROOT / "necromancer_worker" / "reports"
ROOT_NAME = "necromancer_worker"

ALLOWED_GENERAL_PREFIXES = (
    f"{ROOT_NAME}.core",
    f"{ROOT_NAME}.reports",
    f"{ROOT_NAME}.code_pulse.secrets_mask",
)
ALLOWED_WIRING_PREFIXES = (
    *ALLOWED_GENERAL_PREFIXES,
    f"{ROOT_NAME}.model",
    f"{ROOT_NAME}.scheduler",
)

# Matches references to the ``claims`` table (never ``claim_results``).
_CLAIMS_QUALIFIED_RE = re.compile(
    r"""(?<![a-z0-9_])"?(?:verifier_private|public|engine)"?\s*\.\s*"?claims"?(?![a-z0-9_])""",
    re.IGNORECASE,
)
_CLAIMS_SQL_RE = re.compile(
    r"""\b(?:from|join|into|update|table)\s+(?:"?[a-z_][a-z0-9_]*"?\s*\.\s*)?"?claims"?(?![a-z0-9_])""",
    re.IGNORECASE,
)

START = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


@dataclass(frozen=True)
class Source:
    """One parsed Python module under ``necromancer_worker.reports``."""

    path: Path
    module: str
    is_package: bool
    tree: ast.Module
    docstrings: frozenset[int]

    @property
    def rel(self) -> str:
        return self.path.relative_to(REPORTS).as_posix()

    @property
    def is_wiring(self) -> bool:
        return self.rel == "wiring.py"


@dataclass(frozen=True)
class TextNode:
    """A non-docstring string constant in code."""

    value: str
    lineno: int


def _docstring_ids(tree: ast.Module) -> frozenset[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return frozenset(ids)


def _parse(path: Path, module: str, is_package: bool, text: str) -> Source:
    tree = ast.parse(text, filename=str(path))
    return Source(path, module, is_package, tree, _docstring_ids(tree))


def _sources() -> list[Source]:
    found: list[Source] = []
    for path in sorted(REPORTS.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        parts = list(path.relative_to(SRC_ROOT).with_suffix("").parts)
        is_package = parts[-1] == "__init__"
        if is_package:
            parts.pop()
        found.append(_parse(path, ".".join(parts), is_package, path.read_text(encoding="utf-8")))
    return found


def _snippet(text: str, name: str = "sample") -> Source:
    return _parse(REPORTS / f"{name}.py", f"{ROOT_NAME}.reports.{name}", False, text)


def _module_string_names(src: Source) -> dict[str, str]:
    names: dict[str, str] = {}
    for stmt in src.tree.body:
        target: ast.expr | None = None
        value: ast.expr | None = None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target, value = stmt.targets[0], stmt.value
        elif isinstance(stmt, ast.AnnAssign):
            target, value = stmt.target, stmt.value
        if (
            isinstance(target, ast.Name)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            names[target.id] = value.value
    return names


def _resolve_from(src: Source, node: ast.ImportFrom) -> str | None:
    if node.level == 0:
        return node.module
    package = src.module.split(".")
    if not src.is_package:
        package.pop()
    keep = len(package) - (node.level - 1)
    if keep <= 0:
        return None
    base = ".".join(package[:keep])
    return f"{base}.{node.module}" if node.module else base


def _imported_modules(src: Source) -> list[tuple[str, int]]:
    """Return every imported module (including relative and literal dynamic imports)."""
    constants = _module_string_names(src)
    found: list[tuple[str, int]] = []
    expand_bases = {ROOT_NAME, f"{ROOT_NAME}.code_pulse"}
    for node in ast.walk(src.tree):
        if isinstance(node, ast.Import):
            found.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = _resolve_from(src, node)
            if module is None:
                continue
            if module in expand_bases:
                found.extend((f"{module}.{alias.name}", node.lineno) for alias in node.names)
            else:
                found.append((module, node.lineno))
                if module == f"{ROOT_NAME}.verifier":
                    found.extend((f"{module}.{alias.name}", node.lineno) for alias in node.names)
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name not in {"import_module", "__import__"}:
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append((arg.value, node.lineno))
            elif isinstance(arg, ast.Name) and arg.id in constants:
                found.append((constants[arg.id], node.lineno))
    return found


def _string_constants(src: Source) -> Iterator[TextNode]:
    for node in ast.walk(src.tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in src.docstrings
        ):
            yield TextNode(node.value, node.lineno)


def _under(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def _import_offenders(src: Source) -> list[str]:
    allowed = ALLOWED_WIRING_PREFIXES if src.is_wiring else ALLOWED_GENERAL_PREFIXES
    offenders: list[str] = []
    for module, line in _imported_modules(src):
        if (module == ROOT_NAME or module.startswith(f"{ROOT_NAME}.")) and not any(
            _under(module, prefix) for prefix in allowed
        ):
            offenders.append(f"{src.rel}:{line}: disallowed import {module}")
    return offenders


def _openai_offenders(src: Source) -> list[str]:
    offenders = [
        f"{src.rel}:{line}: imports {module}"
        for module, line in _imported_modules(src)
        if _under(module, "openai")
    ]
    offenders.extend(
        f"{src.rel}:{node.lineno}: names {node.value!r}"
        for node in _string_constants(src)
        if _under(node.value, "openai")
    )
    return offenders


def _claims_offenders(src: Source) -> list[str]:
    offenders: list[str] = []
    for module, line in _imported_modules(src):
        segments = {part.lower() for part in module.split(".")}
        if _under(module, f"{ROOT_NAME}.verifier") or "claims" in segments:
            offenders.append(f"{src.rel}:{line}: imports {module}")
    for node in _string_constants(src):
        if _CLAIMS_QUALIFIED_RE.search(node.value) or _CLAIMS_SQL_RE.search(node.value):
            offenders.append(
                f"{src.rel}:{node.lineno}: references claims table: {node.value[:60]!r}"
            )
    return offenders


# ---------------------------------------------------------------------------
# Static boundary tests
# ---------------------------------------------------------------------------


def test_reports_package_walk_is_non_empty() -> None:
    """Covers reports R1, R20: ensure the AST walk inspects the reports package."""
    names = {src.rel for src in _sources()}
    assert {
        "__main__.py",
        "builder.py",
        "delivery.py",
        "finding_sink.py",
        "masking.py",
        "pg_store.py",
        "ports.py",
        "stage.py",
    } <= names


def test_imports_outside_wiring_are_limited_to_core_reports_and_secrets_mask() -> None:
    """Covers reports R1, R16, R17, R20: internal imports stay strictly within allowed modules."""
    offenders = [line for src in _sources() for line in _import_offenders(src)]
    assert offenders == []


def test_no_reports_module_imports_openai() -> None:
    """Covers reports R1, R20: no reports module imports or dynamically loads openai."""
    offenders = [line for src in _sources() for line in _openai_offenders(src)]
    assert offenders == []


def test_no_reports_module_references_claims_table_or_verifier() -> None:
    """Covers reports R8.5, R20.3: reports never imports verifier or references the claims table."""
    offenders = [line for src in _sources() for line in _claims_offenders(src)]
    assert offenders == []


def test_boundary_rules_detect_violations() -> None:
    """Covers reports R8.5, R20: prove each static boundary check catches real violations."""
    # Allowed outside wiring.py
    assert _import_offenders(_snippet("from necromancer_worker.core import db\n")) == []
    assert _import_offenders(_snippet("from necromancer_worker.reports import types\n")) == []
    assert (
        _import_offenders(_snippet("from necromancer_worker.code_pulse import secrets_mask\n"))
        == []
    )

    # Forbidden outside wiring.py
    assert _import_offenders(_snippet("from necromancer_worker.code_pulse import stage\n"))
    assert _import_offenders(_snippet("import necromancer_worker.code_pulse\n"))
    assert _import_offenders(_snippet("from necromancer_worker.model import complete_text\n"))
    assert _import_offenders(_snippet("from necromancer_worker.scheduler import queue\n"))
    assert _import_offenders(_snippet("from ..repair import loop\n"))
    assert _import_offenders(
        _snippet("import importlib\nimportlib.import_module('necromancer_worker.verifier')\n")
    )

    # Allowed inside wiring.py (model and scheduler), still forbidden for verifier/repair
    assert (
        _import_offenders(
            _snippet("from necromancer_worker.model import complete_text\n", name="wiring")
        )
        == []
    )
    assert (
        _import_offenders(
            _snippet("from necromancer_worker.scheduler.types import Pool\n", name="wiring")
        )
        == []
    )
    assert _import_offenders(
        _snippet("from necromancer_worker.verifier import stage\n", name="wiring")
    )

    # OpenAI rule
    assert _openai_offenders(_snippet("import openai\n"))
    assert _openai_offenders(_snippet("from openai import OpenAI\n"))
    assert _openai_offenders(_snippet("import importlib\nimportlib.import_module('openai')\n"))
    assert _openai_offenders(_snippet("from necromancer_worker.core import db\n")) == []

    # Claims table / verifier rule
    assert _claims_offenders(_snippet("Q = 'SELECT * FROM verifier_private.claims'\n"))
    assert _claims_offenders(_snippet("Q = 'SELECT id FROM claims WHERE paper_id = %s'\n"))
    assert _claims_offenders(_snippet("T = 'public.claims'\n"))
    assert _claims_offenders(_snippet("from necromancer_worker.verifier import claims\n"))
    assert _claims_offenders(_snippet("Q = 'SELECT * FROM verifier_private.claim_results'\n")) == []
    assert _claims_offenders(_snippet('"""Reports never reads claims."""\n')) == []
    assert _claims_offenders(_snippet("x = result_comparison.get('claims')\n")) == []


# ---------------------------------------------------------------------------
# CLI tests (reports/__main__.py)
# ---------------------------------------------------------------------------


def _build_cli_deps(
    *,
    paper_id: str,
    run_id: str,
    target_id: str,
    notification_id: str,
    failed_run_id: str,
) -> ReportsDeps:
    clock = FakeClock(START)
    store = InMemoryReportStore(clock)
    outbox = InMemoryOutboxStore(clock)
    dest_id = str(uuid.uuid4())
    slack_url = "https://hooks.example.org/services/SYNTH-CLI-SLACK"

    outbox.insert(
        OutboxRow(
            id=notification_id,
            kind=NoticeKind.CHANGE,
            channel=Channel.SLACK,
            destination_id=dest_id,
            body="Since yesterday, 1 link died.",
            idempotency_key=f"cli-key-{notification_id}",
            target_id=target_id,
            report_ids=(str(uuid.uuid4()),),
        )
    )
    outbox.add_change(
        target_id,
        ChangeSet(
            report_id=str(uuid.uuid4()),
            paper_id=paper_id,
            created_at=START,
            diff=ReportDiff(
                first_report=False,
                status=None,
                level=None,
                findings_added=frozenset(),
                findings_resolved=frozenset(),
                links_changed={"https://example.org/a": ("alive", "dead")},
                claims_changed={},
                packages_changed={},
            ).as_json(),
        ),
    )

    run = RunView(
        id=run_id,
        paper_id=paper_id,
        type=RunType.CODE_PULSE,
        confidential=False,
        requested_level=1,
        outcome=RunOutcome.WORKING,
        achieved_level=1,
        started_at=START - timedelta(minutes=2),
        ended_at=START,
    )
    failed = FailedRunView(
        run_id=failed_run_id,
        paper_id=paper_id,
        closed_reason="check_failed",
        confidential=False,
        failed_at=START,
        failed_stage="running",
        failed_service="sandbox",
    )
    paper = PaperView(
        id=paper_id,
        title="Synthetic CLI Paper",
        identifiers={"doi": "10.5555/synth-cli-unit"},
        publication_date=date(2024, 5, 1),
        publication_date_source="journal",
    )
    http = HttpClient(
        HttpPolicy(max_attempts=1),
        clock=clock,
        sleep=lambda _s: None,
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="ok")),
    )
    return ReportsDeps(
        runs=FakeRunFacts([run], failed=[failed]),
        links=FakeLinkFacts(),
        fixes=FakeFixFacts(),
        code=FakeCodeFacts(),
        papers=FakePaperFacts([paper], targets={target_id: [paper_id]}),
        claims=FakeClaimResults(),
        text_model=FakeTextModel(default=FakeTextRefusal("quota_deferred")),
        destinations=FakeChannelDestinations(
            targets={target_id: DestinationRef(Channel.SLACK, dest_id)},
            destinations={dest_id: Destination(Channel.SLACK, Secret(slack_url))},
        ),
        store=store,
        outbox=outbox,
        settings=ReportsSettings(panel_url="https://panel.example.org"),
        blobs=MemoryBlobStore(),
        http=http,
        clock=clock,
    )


def test_cli_runs_every_selector_and_prints_one_json_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Covers reports R1, R16: each selector runs one handler via core.stage.run_cli."""
    monkeypatch.setenv("NECRO_BLOB_MAIN_ROOT", str(tmp_path / "main"))
    paper_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    target_id = str(uuid.uuid4())
    notification_id = str(uuid.uuid4())
    failed_run_id = str(uuid.uuid4())

    deps = _build_cli_deps(
        paper_id=paper_id,
        run_id=run_id,
        target_id=target_id,
        notification_id=notification_id,
        failed_run_id=failed_run_id,
    )

    def factory(_ctx: StageContext) -> ReportsDeps:
        return deps

    # 1. reported
    rc = main(["reported", "--paper-id", paper_id, "--run-id", run_id], deps_factory=factory)
    assert rc == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["outcome"] == "completed"

    # 2. render_pdf (report already stored above)
    rc = main(["render_pdf", "--paper-id", paper_id, "--run-id", run_id], deps_factory=factory)
    assert rc == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["reason_code"] == "pdf_already_done"

    # 3. notify
    rc = main(
        [
            "notify",
            "--paper-id",
            paper_id,
            "--payload-json",
            json.dumps({"notification_id": notification_id}),
        ],
        deps_factory=factory,
    )
    assert rc == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["reason_code"] == "delivered"

    # 4. notify_digest
    rc = main(["notify_digest", "--target-id", target_id], deps_factory=factory)
    assert rc == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["reason_code"] == "delivered"

    # 5. check_failed_notice
    rc = main(
        ["check_failed_notice", "--paper-id", paper_id, "--run-id", failed_run_id],
        deps_factory=factory,
    )
    assert rc == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["outcome"] == "completed"

    # Failed handler outcome returns exit code 1.
    rc = main(
        ["render_pdf", "--paper-id", paper_id, "--run-id", str(uuid.uuid4())],
        deps_factory=factory,
    )
    assert rc == 1
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["outcome"] == "failed"


def test_cli_has_no_loop_subcommand_or_flag_and_rejects_bad_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers reports R16: no loop subcommand or --loop flag; invalid selectors exit 2."""
    monkeypatch.setenv("NECRO_BLOB_MAIN_ROOT", str(tmp_path / "main"))
    assert "loop" not in HANDLERS
    assert set(HANDLERS) == {
        "reported",
        "render_pdf",
        "notify",
        "notify_digest",
        "check_failed_notice",
    }
    assert main([]) == 2
    assert main(["loop"]) == 2
    assert main(["unknown", "--paper-id", str(uuid.uuid4())]) == 2
    with pytest.raises(SystemExit) as exc_info:
        main(["notify", "--loop", "--paper-id", str(uuid.uuid4())])
    assert exc_info.value.code == 2


def test_cli_subprocess_setup_failure_masks_dsn_and_exits_cleanly(tmp_path: Path) -> None:
    """Covers reports R1, R16, R20: subprocess invocation never leaks DSNs and rejects loop."""
    loop_proc = subprocess.run(
        [sys.executable, "-m", "necromancer_worker.reports", "loop"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert loop_proc.returncode == 2

    secret_pw = "SYNTH-NEVER-LEAK-DSN-PW-9988"
    env = dict(os.environ)
    env["NECRO_BLOB_STORES"] = "main,reports"
    env["NECRO_BLOB_MAIN_ROOT"] = str(tmp_path / "main")
    env["NECRO_BLOB_REPORTS_ROOT"] = str(tmp_path / "reports")
    # Deliberately wrong role in DSN so core.db.connect rejects it without connecting.
    env["NECRO_DB_URL_REPORTER"] = f"postgresql://necro_repairer:{secret_pw}@127.0.0.1:5432/db"

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "necromancer_worker.reports",
            "render_pdf",
            "--paper-id",
            str(uuid.uuid4()),
            "--run-id",
            str(uuid.uuid4()),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert secret_pw not in completed.stdout
    assert secret_pw not in completed.stderr
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["outcome"] == "failed"
    assert payload["error_class"] == "infrastructure"
    assert payload["reason_code"] == "cli_setup_failed"

    # Missing reports blob store also fails cleanly before touching the database.
    env_no_reports = dict(os.environ)
    env_no_reports["NECRO_BLOB_STORES"] = "main"
    env_no_reports["NECRO_BLOB_MAIN_ROOT"] = str(tmp_path / "main")
    env_no_reports.pop("NECRO_DB_URL_REPORTER", None)
    missing_store = subprocess.run(
        [
            sys.executable,
            "-m",
            "necromancer_worker.reports",
            "render_pdf",
            "--paper-id",
            str(uuid.uuid4()),
            "--run-id",
            str(uuid.uuid4()),
        ],
        env=env_no_reports,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_store.returncode == 1
    ms_lines = [line for line in missing_store.stdout.splitlines() if line.strip()]
    assert len(ms_lines) == 1
    assert json.loads(ms_lines[0])["reason_code"] == "cli_setup_failed"
