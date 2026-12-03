"""Golden path of the two demo papers, asserted on structure and invariants only.

Never asserts a paper's result values, and never that a fix succeeded scientifically.
Requirement IDs refer to ``.kiro/specs/<spec>/requirements.md``.
"""

from __future__ import annotations

import importlib
import os
from urllib.parse import unquote

from . import invariants
from .conftest import GoldenRun
from .engine import Row, collect_texts, stage_summary

CODE_STAGES = ("link_check", "building_environment", "running", "verifying", "reported")
REPAIR_STAGES = ("link_check", "building_environment", "repairing", "verifying", "reported")
SECRET_ENV = (
    "OPENAI_API_KEY_PUBLIC",
    "OPENAI_API_KEY_PRIVATE",
    "TELEGRAM_BOT_TOKEN",
    "NECRO_E2E_ROLE_PASSWORD",
    "GITHUB_TOKEN",
)


def _report(g: GoldenRun) -> Row:
    row = g.conn.execute(
        "SELECT * FROM public.reports WHERE run_id = %s", (g.run["id"],)
    ).fetchone()
    assert row is not None, f"{g.case.key}: no report row for run {g.run['id']} (reports R1)"
    return row


def _where(g: GoldenRun) -> str:
    return f"{g.case.key}: stages {stage_summary(g.stages)}"


def test_run_is_reported(any_run: GoldenRun) -> None:
    """Covers scheduler-events R4, R7: the run reaches the reported state, not check_failed."""
    run = any_run.run
    assert run["closed_reason"] == "reported", (
        f"{_where(any_run)}; closed_reason={run['closed_reason']} "
        f"failed_stage={run.get('failed_stage')} failed_service={run.get('failed_service')}"
    )
    assert run["outcome"] in ("working", "repaired", "unrepairable", "data_missing")


def test_every_stage_wrote_its_record(any_run: GoldenRun) -> None:
    """Covers scheduler-events R4.3 and worker-foundation R13: one finished record per stage."""
    required = REPAIR_STAGES if any_run.case.expect == "fix_tried" else CODE_STAGES
    problems = invariants.stage_violations(any_run.stages, required)
    assert not problems, f"{_where(any_run)}: {problems}"


def test_resolver_found_the_notebook(any_run: GoldenRun) -> None:
    """Covers resolver R1, R5: the DOI resolves to the repo and the notebook of the demo list."""
    rows = any_run.conn.execute(
        "SELECT kind, url, repo_path FROM public.artifacts WHERE paper_id = %s",
        (any_run.paper_id,),
    ).fetchall()
    case = any_run.case
    notebooks = [r for r in rows if r["kind"] == "notebook"]
    assert any(unquote(str(r["repo_path"] or "")) == case.notebook for r in notebooks), (
        f"{case.key}: no notebook artifact with repo_path {case.notebook!r}; "
        f"found {[(r['kind'], r['repo_path']) for r in rows]}"
    )
    assert any(case.repo.lower() in str(r["url"]).lower() for r in rows), (
        f"{case.key}: no artifact URL points at {case.repo}"
    )


def test_report_exists_and_validates(any_run: GoldenRun) -> None:
    """Covers reports R1.2, R9.3, R9.4: the report validates against the reports schema."""
    # Loaded by name: the module belongs to the reports plan, which may not exist yet.
    validate = importlib.import_module("necromancer_worker.reports.schema").validate
    row = _report(any_run)
    errors = validate(row["report"])
    assert not errors, f"{_where(any_run)}: schema errors {errors}"
    verdicts = _verdicts(any_run)
    problems = invariants.report_violations(row["report"], row["overall_status"], verdicts)
    assert not problems, f"{_where(any_run)}: {problems}"


def test_data_missing_is_never_replicated(any_run: GoldenRun) -> None:
    """Covers necro-rules 6, verifier R11, reports R9.3: data missing never becomes replicated."""
    row = _report(any_run)
    status = "data_missing" if any_run.run["outcome"] == "data_missing" else row["overall_status"]
    problems = invariants.data_missing_violations(status, _verdicts(any_run))
    assert not problems, f"{_where(any_run)}: {problems}"


def test_no_secret_in_anything_the_run_wrote(any_run: GoldenRun) -> None:
    """Covers necro-rules 7, code-pulse sandbox masking, worker-foundation R9."""
    values = [os.environ[name] for name in SECRET_ENV if os.environ.get(name)]
    texts = collect_texts(any_run.conn, str(any_run.run["id"]))
    problems = invariants.find_secrets(texts, values)
    assert not problems, f"{any_run.case.key}: {problems}"


def test_public_run_used_only_the_public_key(any_run: GoldenRun) -> None:
    """Covers necro-rules 7, repair-loop R15: a public job never touches the private project."""
    rows = any_run.conn.execute(
        "SELECT DISTINCT key_project FROM engine.model_calls WHERE run_id = %s",
        (any_run.run["id"],),
    ).fetchall()
    assert not any(r["key_project"] == "private" for r in rows), _where(any_run)


def test_movie_scenes_notebook_runs(movie_run: GoldenRun) -> None:
    """Covers code-pulse R1 (levels): the notebook ran at the requested smoke-test level."""
    run = movie_run.run
    assert run["achieved_level"] is not None and run["achieved_level"] >= movie_run.case.level, (
        f"{_where(movie_run)}: achieved_level={run['achieved_level']} outcome={run['outcome']} "
        f"reason={run['reason_code']}"
    )
    assert run["outcome"] in ("working", "repaired"), (
        f"{_where(movie_run)}: outcome={run['outcome']} reason={run['reason_code']}"
    )


def test_emogi_first_execution_fails(emogi_run: GoldenRun) -> None:
    """Covers code-pulse R7 and scheduler-events R12.2: the first failure is environment or code."""
    ran = [
        r for r in emogi_run.stages
        if r["stage"] in ("building_environment", "running") and r["outcome"] != "completed"
    ]  # fmt: skip
    assert ran, f"{_where(emogi_run)}: neither building_environment nor running failed"
    assert ran[0]["outcome"] == "failed" and ran[0]["error_class"] in ("environment", "code"), (
        f"{_where(emogi_run)}: first non-completed stage is {ran[0]['stage']} "
        f"{ran[0]['outcome']}/{ran[0]['error_class']}"
    )


def _attempts(g: GoldenRun) -> list[Row]:
    return g.conn.execute(
        "SELECT a.fix_status, a.diff, a.execution_id, (e.id IS NOT NULL AND e.kind = 'trial') "
        "AS has_trial FROM engine.repair_attempts a "
        "LEFT JOIN engine.executions e ON e.id = a.execution_id WHERE a.run_id = %s",
        (g.run["id"],),
    ).fetchall()


def _report_fix_statuses(g: GoldenRun) -> list[str | None]:
    findings = _report(g)["report"].get("findings") or []
    return [f.get("fix_status") for f in findings if isinstance(f, dict)]


def test_emogi_report_lists_a_fix_tried_in_the_sandbox(emogi_run: GoldenRun) -> None:
    """Covers repair-loop R9, reports R4.2, necro-rules 5: a listed fix has a recorded trial."""
    statuses = _report_fix_statuses(emogi_run)
    tried = [s for s in statuses if s in invariants.SANDBOX_STATUSES]
    assert tried, f"{_where(emogi_run)}: report lists no fix tried in the sandbox ({statuses})"
    problems = invariants.fix_violations(statuses, _attempts(emogi_run))
    assert not problems, f"{_where(emogi_run)}: {problems}"


def test_emogi_no_scientific_cell_touched(emogi_run: GoldenRun) -> None:
    """Covers necro-rules 3, repair-loop R8: tried fixes do not change scientific cells."""
    sources = [
        str(r["source"])
        for r in emogi_run.conn.execute(
            "SELECT c.source FROM engine.cells c JOIN engine.cell_labels l "
            "ON l.run_id = c.run_id AND l.cell_id = c.cell_id "
            "WHERE c.run_id = %s AND l.label = 'scientific'",
            (emogi_run.run["id"],),
        ).fetchall()
    ]
    diffs = [
        str(a["diff"])
        for a in _attempts(emogi_run)
        if a["fix_status"] in invariants.SANDBOX_STATUSES
    ]
    problems = invariants.scientific_cell_violations(diffs, sources)
    assert not problems, f"{_where(emogi_run)}: {problems}"
    findings = _report(emogi_run)["report"].get("findings") or []
    assert all(
        f.get("after_snippet") is None for f in findings if f.get("class") == "scientific"
    ), "a scientific finding carries a fix (reports R5.2)"


def _verdicts(g: GoldenRun) -> list[str]:
    rows = g.conn.execute(
        "SELECT verdict FROM verifier_private.claim_results WHERE run_id = %s", (g.run["id"],)
    ).fetchall()
    return [str(r["verdict"]) for r in rows]
