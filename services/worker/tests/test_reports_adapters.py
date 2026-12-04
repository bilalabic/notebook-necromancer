"""Database tests for Postgres adapters of reports' cross-spec ports.

Covers reports R1, R4.3, R7, R8.5, R15.8, R16.7, R16.8 (design.md, Adapters and wiring).

Runs against a migrated fresh database using the real ``necro_reporter`` and ``necro_scheduler``
roles. Web-panel's ``channel_destinations``, ``journal_spaces`` and ``targets`` tables are created
as stand-ins (with web-panel's exact column grants and RLS policies) only when absent.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from necromancer_worker.core.db import DbRole
from necromancer_worker.core.migrate import apply_migrations, fresh_database
from necromancer_worker.reports.adapters import (
    PgChannelDestinations,
    PgClaimResultsSource,
    PgCodeFacts,
    PgFixFacts,
    PgLinkFacts,
    PgPaperFacts,
    PgReportStatusSource,
    PgRunFacts,
)
from necromancer_worker.reports.ports import DestinationRef, LogLocation
from necromancer_worker.reports.types import (
    Channel,
    FixStatus,
    LinkState,
    RunOutcome,
    RunType,
)

Conn = psycopg.Connection[Any]

_TEST_PASSWORD = "synthetic-adapters-test-pw"

# Exact stand-in DDL, RLS policies and column grants from web-panel/design.md (lines 275-302).
_STANDIN_WEB_PANEL_DDL = """
CREATE TABLE public.channel_destinations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id uuid NOT NULL,
    channel text NOT NULL CHECK (channel IN ('slack', 'telegram', 'discord')),
    value text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.journal_spaces (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    channel text CHECK (channel IN ('slack', 'telegram', 'discord')),
    destination_id uuid REFERENCES public.channel_destinations (id),
    destination_last4 text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.targets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id uuid NOT NULL,
    type text NOT NULL,
    identifier text NOT NULL,
    channel text CHECK (channel IN ('slack', 'telegram', 'discord')),
    destination_id uuid REFERENCES public.channel_destinations (id),
    destination_last4 text,
    journal_space_id uuid REFERENCES public.journal_spaces (id),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.channel_destinations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.journal_spaces ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.targets ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.channel_destinations, public.journal_spaces, public.targets
    FROM PUBLIC, anon, authenticated;

GRANT SELECT (id, channel, destination_id, journal_space_id) ON public.targets TO necro_reporter;
GRANT SELECT (id, name, channel, destination_id) ON public.journal_spaces TO necro_reporter;
GRANT SELECT ON public.channel_destinations TO necro_reporter;

CREATE POLICY engine_necro_reporter_select ON public.targets
    FOR SELECT TO necro_reporter USING (true);
CREATE POLICY engine_necro_reporter_select ON public.journal_spaces
    FOR SELECT TO necro_reporter USING (true);
CREATE POLICY engine_necro_reporter_select ON public.channel_destinations
    FOR SELECT TO necro_reporter USING (true);
"""


def _uuid() -> str:
    return str(uuid.uuid4())


def _dsn_for(db_url: str, role: DbRole, password: str = _TEST_PASSWORD) -> str:
    params = conninfo_to_dict(db_url)
    params["user"] = role.value
    params["password"] = password
    return make_conninfo(**params)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def adapter_db() -> Iterator[tuple[str, str, str]]:
    """Migrated database with role passwords and stand-in web-panel tables when absent."""
    admin_url = os.environ.get("NECRO_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("NECRO_TEST_DATABASE_URL is not set")
    roles = (DbRole.REPORTER, DbRole.SCHEDULER)
    with fresh_database(admin_url) as url:
        with psycopg.connect(url) as conn:
            apply_migrations(conn)
            exists = conn.execute("SELECT to_regclass('public.channel_destinations')").fetchone()
            if exists is None or exists[0] is None:
                conn.execute(_STANDIN_WEB_PANEL_DDL)
            for role in roles:
                conn.execute(
                    sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                        sql.Identifier(role.value),
                        sql.Literal(_TEST_PASSWORD),
                    )
                )
            conn.commit()
        reporter_dsn = _dsn_for(url, DbRole.REPORTER)
        scheduler_dsn = _dsn_for(url, DbRole.SCHEDULER)
        try:
            yield url, reporter_dsn, scheduler_dsn
        finally:
            with psycopg.connect(admin_url, autocommit=True) as admin:
                for role in roles:
                    admin.execute(
                        sql.SQL("ALTER ROLE {} WITH PASSWORD NULL").format(
                            sql.Identifier(role.value)
                        )
                    )


@pytest.mark.db
def test_run_facts_reads_run_stage_logs_and_failed_run(
    adapter_db: tuple[str, str, str],
) -> None:
    """Covers reports R1, R15.8: RunFacts reads runs, stage_logs and failed_run submission_ref."""
    admin_url, reporter_dsn, _scheduler_dsn = adapter_db
    run_id, paper_id, job_id, cur_exec_id = _uuid(), _uuid(), _uuid(), _uuid()
    failed_run_id, failed_paper_id, failed_job_id, space_id = (
        _uuid(),
        _uuid(),
        _uuid(),
        _uuid(),
    )
    created_at = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    closed_at = datetime(2026, 12, 1, 9, 15, tzinfo=UTC)
    failed_at = datetime(2026, 12, 2, 14, 30, tzinfo=UTC)

    with psycopg.connect(admin_url) as admin:
        admin.execute(
            "INSERT INTO public.runs"
            " (id, paper_id, job_id, run_type, requested_level, achieved_level, stage,"
            "  confidential, outcome, reason_code, closed_reason, created_at, closed_at)"
            " VALUES (%s, %s, %s, 'code_pulse', 2, 1, 'reported', false,"
            "  'repaired', 'plumbing_fixed', 'reported', %s, %s)",
            (run_id, paper_id, job_id, created_at, closed_at),
        )
        admin.execute(
            "INSERT INTO engine.executions"
            " (id, run_id, role, level, kind, revision_sha, started_at, ended_at)"
            " VALUES (%s, %s, 'current_version', 1, 'level', 'abc1234deadbeef', %s, %s)",
            (cur_exec_id, run_id, created_at, closed_at),
        )
        admin.execute(
            "INSERT INTO engine.code_runs"
            " (run_id, achieved_level, revision_reason, current_version_execution_id)"
            " VALUES (%s, 1, 'checked_at_publication_date', %s)",
            (run_id, cur_exec_id),
        )
        admin.execute(
            "INSERT INTO public.run_stages (run_id, stage, started_at, log_store, log_key)"
            " VALUES"
            "  (%s, 'resolving', %s, 'main', %s),"
            "  (%s, 'verifying', %s, 'reports', %s),"
            "  (%s, 'reported', %s, NULL, NULL)",
            (
                run_id,
                created_at,
                f"logs/{run_id}/resolving.log",
                run_id,
                closed_at,
                f"logs/{run_id}/verifying.log",
                run_id,
                closed_at,
            ),
        )
        # Failed run linked to a submission job carrying submission_ref in payload.
        admin.execute(
            "INSERT INTO public.jobs"
            " (id, kind, phase, status, paper_id, run_id, journal_space_id,"
            "  confidential, priority, payload)"
            " VALUES (%s, 'code_pulse', 'running', 'check_failed', %s, %s, %s, true, 10, %s)",
            (
                failed_job_id,
                failed_paper_id,
                failed_run_id,
                space_id,
                Jsonb({"submission_ref": "SUB-2026-042"}),
            ),
        )
        admin.execute(
            "INSERT INTO public.runs"
            " (id, paper_id, job_id, journal_space_id, run_type, requested_level, stage,"
            "  confidential, closed_reason, failed_at, failed_stage, failed_service)"
            " VALUES (%s, %s, %s, %s, 'code_pulse', 2, 'running', true,"
            "  'check_failed', %s, 'running', 'sandbox')",
            (failed_run_id, failed_paper_id, failed_job_id, space_id, failed_at),
        )
        admin.commit()

    facts = PgRunFacts.from_env({"NECRO_DB_URL_REPORTER": reporter_dsn})
    try:
        view = facts.run(run_id)
        assert view.id == run_id
        assert view.paper_id == paper_id
        assert view.job_id == job_id
        assert view.type is RunType.CODE_PULSE
        assert view.requested_level == 2
        assert view.achieved_level == 1
        assert view.confidential is False
        assert view.outcome is RunOutcome.REPAIRED
        assert view.reason_code == "plumbing_fixed"
        assert view.started_at == created_at
        assert view.ended_at == closed_at
        assert view.revision_reason == "checked_at_publication_date"
        assert view.current_version == "abc1234deadbeef"

        with pytest.raises(KeyError):
            facts.run(_uuid())

        logs = facts.stage_logs(run_id)
        assert logs == {
            "resolving": LogLocation(store="main", key=f"logs/{run_id}/resolving.log"),
            "verifying": LogLocation(store="reports", key=f"logs/{run_id}/verifying.log"),
            "reported": None,
        }

        failed = facts.failed_run(failed_run_id)
        assert failed.run_id == failed_run_id
        assert failed.paper_id == failed_paper_id
        assert failed.closed_reason == "check_failed"
        assert failed.confidential is True
        assert failed.failed_at == failed_at
        assert failed.failed_stage == "running"
        assert failed.failed_service == "sandbox"
        assert failed.journal_space_id == space_id
        assert failed.submission_ref == "SUB-2026-042"

        with pytest.raises(KeyError):
            facts.failed_run(_uuid())
    finally:
        facts._conn.close()


@pytest.mark.db
def test_link_facts_maps_all_four_link_states(adapter_db: tuple[str, str, str]) -> None:
    """Covers reports R7: PgLinkFacts maps alive, dead, recovered and could_not_check rows."""
    admin_url, reporter_dsn, _scheduler_dsn = adapter_db
    run_id, paper_id = _uuid(), _uuid()
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 1, 10, 1, tzinfo=UTC)
    t2 = datetime(2026, 12, 1, 10, 2, tzinfo=UTC)
    t3 = datetime(2026, 12, 1, 10, 3, tzinfo=UTC)
    t4 = datetime(2026, 12, 1, 10, 4, tzinfo=UTC)

    with psycopg.connect(admin_url) as admin:
        rows = [
            (
                run_id,
                _uuid(),
                paper_id,
                "https://example.org/code",
                "https://example.org/code",
                "code",
                "github",
                "alive",
                "ok_200",
                Jsonb([]),
                t0,
                [],
                None,
                None,
            ),
            (
                run_id,
                _uuid(),
                paper_id,
                "https://example.org/lost.csv",
                "https://example.org/lost.csv",
                "data",
                "other",
                "dead",
                "http_404",
                Jsonb([]),
                t1,
                [],
                None,
                None,
            ),
            (
                run_id,
                _uuid(),
                paper_id,
                "https://example.org/old.csv",
                "https://example.org/old.csv",
                "data",
                "other",
                "recovered",
                "http_404",
                Jsonb([]),
                t2,
                [],
                "https://archive.example.org/old.csv",
                "wayback",
            ),
            (
                run_id,
                _uuid(),
                paper_id,
                "https://example.org/down1.csv",
                "https://example.org/down1.csv",
                "data",
                "zenodo",
                "could_not_check",
                "archive_timeout",
                Jsonb([]),
                t3,
                ["zenodo", "wayback"],
                None,
                None,
            ),
            (
                run_id,
                _uuid(),
                paper_id,
                "https://example.org/down2.csv",
                "https://example.org/down2.csv",
                "supplementary",
                "other",
                "could_not_check",
                "dns_timeout",
                Jsonb([]),
                t4,
                [],
                None,
                None,
            ),
        ]
        for row in rows:
            admin.execute(
                "INSERT INTO engine.link_checks"
                " (run_id, artifact_id, paper_id, url, normalized_url, kind, source,"
                "  state, reason, hops, checked_at, unavailable_sources, new_address,"
                "  recovery_source)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                row,
            )
        admin.commit()

    facts = PgLinkFacts.from_env({"NECRO_DB_URL_REPORTER": reporter_dsn})
    try:
        links = facts.links(run_id)
        assert len(links) == 5
        assert links[0].state is LinkState.ALIVE
        assert links[0].recovered_url is None
        assert links[0].outage_service is None

        assert links[1].state is LinkState.DEAD
        assert links[1].url == "https://example.org/lost.csv"

        assert links[2].state is LinkState.RECOVERED
        assert links[2].recovered_url == "https://archive.example.org/old.csv"
        assert links[2].recovery_source == "wayback"

        assert links[3].state is LinkState.COULD_NOT_CHECK
        assert links[3].outage_service == "zenodo, wayback"
        assert links[3].outage_at == t3

        assert links[4].state is LinkState.COULD_NOT_CHECK
        assert links[4].outage_service == "dns_timeout"
        assert links[4].outage_at == t4
    finally:
        facts._conn.close()


@pytest.mark.db
def test_fix_facts_filters_untried_rows_and_joins_cell_metadata(
    adapter_db: tuple[str, str, str],
) -> None:
    """Covers reports R4.3: PgFixFacts excludes null fix_status rows and maps class/cell data."""
    admin_url, reporter_dsn, _scheduler_dsn = adapter_db
    run_id = _uuid()
    exec_work, exec_sci = _uuid(), _uuid()
    att_work, att_sci, att_untried = _uuid(), _uuid(), _uuid()

    with psycopg.connect(admin_url) as admin:
        admin.execute(
            "INSERT INTO engine.cells (cell_id, run_id, notebook_path, cell_index, source)"
            " VALUES (%s, %s, 'nb/a.ipynb', 1, 'import foo'),"
            "        (%s, %s, 'nb/b.ipynb', 2, 'beta = 0.5')",
            ("c-plumb", run_id, "c-sci", run_id),
        )
        admin.execute(
            "INSERT INTO engine.cell_labels (run_id, cell_id, source_hash, label, model_id)"
            " VALUES (%s, 'c-plumb', 'h1', 'plumbing', 'synth-m'),"
            "        (%s, 'c-sci', 'h2', 'scientific', 'synth-m')",
            (run_id, run_id),
        )
        admin.execute(
            "INSERT INTO engine.cell_runs"
            " (execution_id, cell_id, status, traceback, output_key)"
            " VALUES (%s, 'c-plumb', 'ok', NULL, 'logs/exec1/c-plumb'),"
            "        (%s, 'c-sci', 'error', 'ValueError: bad param', 'logs/exec2/c-sci')",
            (exec_work, exec_sci),
        )
        admin.execute(
            "INSERT INTO engine.repair_attempts"
            " (id, run_id, round, sig_exception, sig_message, sig_package, source, fix_kind,"
            "  diff, changed_lines, bundle_key, fix_status, execution_id, explanation)"
            " VALUES"
            "  (%s, %s, 1, 'ModuleNotFoundError', 'no foo', 'foo', 'recipe', 'import_alias',"
            "   '-import foo\n+import foo2 as foo', 2, 'bundles/1', 'works_in_sandbox', %s,"
            "   'Replaced deprecated foo import.'),"
            "  (%s, %s, 2, 'ValueError', 'bad param', 'scipy', 'model', 'code_edit',"
            "   '-beta = 0.5\n+beta = 0.6', 2, 'bundles/2', 'rejected_scientific_cell', %s, ''),"
            "  (%s, %s, 3, 'RuntimeError', 'untried draft', 'numpy', 'model', 'code_edit',"
            "   '-x=1\n+x=2', 2, 'bundles/3', NULL, NULL, 'never ran in sandbox')",
            (att_work, run_id, exec_work, att_sci, run_id, exec_sci, att_untried, run_id),
        )
        admin.commit()

    facts = PgFixFacts.from_env({"NECRO_DB_URL_REPORTER": reporter_dsn})
    try:
        fixes = facts.fixes(run_id)
        assert [f.attempt_id for f in fixes] == [att_work, att_sci]
        assert fixes[0].status is FixStatus.WORKS
        assert fixes[0].cell_class == "plumbing"
        assert fixes[0].summary == "Replaced deprecated foo import."
        assert fixes[0].cell_id == "c-plumb"
        assert fixes[0].notebook_path == "nb/a.ipynb"
        assert fixes[0].log_location == "logs/exec1/c-plumb"

        assert fixes[1].status is FixStatus.REJECTED_SCIENTIFIC
        assert fixes[1].cell_class == "scientific"
        assert fixes[1].summary == "ValueError: bad param"
        assert fixes[1].cell_id == "c-sci"
        assert fixes[1].notebook_path == "nb/b.ipynb"
        assert fixes[1].error_output == "ValueError: bad param"
    finally:
        facts._conn.close()


@pytest.mark.db
def test_code_facts_reads_code_run_and_environment(adapter_db: tuple[str, str, str]) -> None:
    """Covers reports R1, R6: PgCodeFacts reads code_runs, failing primary cell and environment."""
    admin_url, reporter_dsn, _scheduler_dsn = adapter_db
    run1, paper1, job1, env1, exec1 = _uuid(), _uuid(), _uuid(), _uuid(), _uuid()
    run2, paper2, job2, env2 = _uuid(), _uuid(), _uuid(), _uuid()
    lock_hash_2 = f"lock-{run2}"
    t0 = datetime(2026, 12, 1, 11, 0, tzinfo=UTC)

    with psycopg.connect(admin_url) as admin:
        admin.execute(
            "INSERT INTO public.runs"
            " (id, paper_id, job_id, run_type, requested_level, stage, confidential, closed_reason)"
            " VALUES (%s, %s, %s, 'code_pulse', 2, 'reported', false, 'reported'),"
            "        (%s, %s, %s, 'code_pulse', 1, 'reported', false, 'reported')",
            (run1, paper1, job1, run2, paper2, job2),
        )
        admin.execute(
            "INSERT INTO engine.environments"
            " (id, lock_hash, status, python_declared, python_chosen, python_used,"
            "  install_path, packages)"
            " VALUES"
            "  (%s, %s, 'ready', '3.10', '3.11', '3.11.8', 'pinned_to_publication_date', %s),"
            "  (%s, %s, 'ready', '3.12', NULL, NULL, 'unpinned', %s)",
            (
                env1,
                f"lock-{run1}",
                Jsonb({"numpy": "1.26.4", "scipy": "1.12.0"}),
                env2,
                lock_hash_2,
                Jsonb(["pandas==2.2.0", {"name": "matplotlib", "version": "3.8.2"}]),
            ),
        )
        admin.execute(
            "INSERT INTO engine.code_runs"
            " (run_id, achieved_level, scan, level0_label, environment_id, lock_hash)"
            " VALUES (%s, 1, %s, NULL, %s, %s),"
            "        (%s, 0, NULL, 'missing: readme, license', NULL, %s)",
            (
                run1,
                Jsonb({"missing": ["requirements.txt", "data_manifest"]}),
                env1,
                f"lock-{run1}",
                run2,
                lock_hash_2,
            ),
        )
        admin.execute(
            "INSERT INTO engine.executions"
            " (id, run_id, role, level, kind, failing_cell, started_at, ended_at)"
            " VALUES (%s, %s, 'primary', 1, 'level', 'cell-9', %s, %s)",
            (exec1, run1, t0, t0),
        )
        admin.execute(
            "INSERT INTO engine.cell_runs"
            " (execution_id, cell_id, status, error_type, error_message, traceback, output_key)"
            " VALUES (%s, 'cell-9', 'error', 'KeyError', 'missing_col', NULL, 'logs/cell-9.txt')",
            (exec1,),
        )
        admin.commit()

    facts = PgCodeFacts.from_env({"NECRO_DB_URL_REPORTER": reporter_dsn})
    try:
        cr1 = facts.code_run(run1)
        assert cr1 is not None
        assert cr1.requested_level == 2
        assert cr1.achieved_level == 1
        assert cr1.level0_missing == ("requirements.txt", "data_manifest")
        assert cr1.failed_cell_id == "cell-9"
        assert cr1.error_output == "KeyError: missing_col"
        assert cr1.log_location == "logs/cell-9.txt"

        e1 = facts.environment(run1)
        assert e1 is not None
        assert e1.python_version == "3.11.8"
        assert e1.install_path == "pinned_to_publication_date"
        assert dict(e1.packages) == {"numpy": "1.26.4", "scipy": "1.12.0"}

        cr2 = facts.code_run(run2)
        assert cr2 is not None
        assert cr2.level0_missing == ("readme", "license")

        e2 = facts.environment(run2)
        assert e2 is not None
        assert e2.python_version == "3.12"
        assert e2.install_path == "unpinned"
        assert dict(e2.packages) == {"pandas": "2.2.0", "matplotlib": "3.8.2"}

        assert facts.code_run(_uuid()) is None
        assert facts.environment(_uuid()) is None
    finally:
        facts._conn.close()


@pytest.mark.db
def test_paper_facts_reads_paper_and_target_links(adapter_db: tuple[str, str, str]) -> None:
    """Covers reports R1: PgPaperFacts reads papers and target_papers mappings."""
    admin_url, reporter_dsn, _scheduler_dsn = adapter_db
    p1, p2, t1, t2 = _uuid(), _uuid(), _uuid(), _uuid()
    pub_date = date(2024, 6, 15)

    with psycopg.connect(admin_url) as admin:
        admin.execute(
            "INSERT INTO public.papers"
            " (id, doi, arxiv_id, title, publication_date, publication_date_source)"
            " VALUES (%s, %s, %s, 'Synthetic Paper One', %s, 'journal'),"
            "        (%s, %s, NULL, 'Synthetic Paper Two', NULL, NULL)",
            (p1, f"10.5555/{p1}", f"2406.{p1[:5]}", pub_date, p2, f"10.5555/{p2}"),
        )
        admin.execute(
            "INSERT INTO public.target_papers (target_id, paper_id)"
            " VALUES (%s, %s), (%s, %s), (%s, %s)",
            (t1, p1, t2, p1, t1, p2),
        )
        admin.commit()

    facts = PgPaperFacts.from_env({"NECRO_DB_URL_REPORTER": reporter_dsn})
    try:
        view = facts.paper(p1)
        assert view.id == p1
        assert view.title == "Synthetic Paper One"
        assert view.identifiers == {"doi": f"10.5555/{p1}", "arxiv_id": f"2406.{p1[:5]}"}
        assert view.publication_date == pub_date
        assert view.publication_date_source == "journal"

        assert set(facts.targets_of(p1)) == {t1, t2}
        assert set(facts.papers_of(t1)) == {p1, p2}
        with pytest.raises(KeyError):
            facts.paper(_uuid())
    finally:
        facts._conn.close()


@pytest.mark.db
def test_claim_results_source_reads_claim_results_only_never_claims(
    adapter_db: tuple[str, str, str],
) -> None:
    """Covers reports R8.5: PgClaimResultsSource reads verifier_private.claim_results only."""
    admin_url, reporter_dsn, _scheduler_dsn = adapter_db
    run_id, claim_id = _uuid(), _uuid()

    with psycopg.connect(admin_url) as admin:
        admin.execute(
            "INSERT INTO verifier_private.claim_results"
            " (run_id, claim_id, claim, table_figure, kind, unit, verdict, reason,"
            "  confidence, level_label, final_call, model_label, achieved_level,"
            "  run_data_missing, paper_value, produced_value, tolerance,"
            "  partial_factor, abs_diff, rel_diff)"
            " VALUES (%s, %s, 'Accuracy is 0.91', 'Table 2', 'numeric', 'ratio',"
            "  'replicated', 'within_tolerance', 'measured', 'Level 2', 'measurement',"
            "  NULL, 2, false, 0.91, 0.909, 0.01, 2.0, 0.001, 0.0011)",
            (run_id, claim_id),
        )
        admin.commit()

    source = PgClaimResultsSource.from_env({"NECRO_DB_URL_REPORTER": reporter_dsn})
    try:
        rows = source.results(run_id)
        assert len(rows) == 1
        item = rows[0]
        assert item.run_id == run_id
        assert item.claim_id == claim_id
        assert item.claim == "Accuracy is 0.91"
        assert item.table_figure == "Table 2"
        assert item.verdict == "replicated"
        assert item.run_data_missing is False
        assert item.paper_value == Decimal("0.91")
        assert item.produced_value == Decimal("0.909")
        assert item.tolerance == Decimal("0.01")
        assert item.abs_diff == Decimal("0.001")
        assert item.rel_diff == Decimal("0.0011")

        # Confirm rule 4 at the database layer: necro_reporter has zero privilege on claims.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            source._conn.execute("SELECT id FROM verifier_private.claims LIMIT 1")
        source._conn.rollback()
    finally:
        source._conn.close()


@pytest.mark.db
def test_channel_destinations_resolves_at_call_time_without_caching(
    adapter_db: tuple[str, str, str],
) -> None:
    """Covers reports R16.7, R16.8: resolve reads channel_destinations on demand, never caches."""
    admin_url, reporter_dsn, _scheduler_dsn = adapter_db
    owner_id, dest_slack, dest_tg, space_id, target_id, empty_target = (
        _uuid(),
        _uuid(),
        _uuid(),
        _uuid(),
        _uuid(),
        _uuid(),
    )
    url_v1 = "https://hooks.example.org/services/SYNTH-V1-SECRET"
    url_v2 = "https://hooks.example.org/services/SYNTH-V2-ROTATED"
    chat_id = "SYNTH-CHAT-99001"

    with psycopg.connect(admin_url) as admin:
        if admin.execute("SELECT to_regclass('auth.users')").fetchone() not in (None, (None,)):
            admin.execute(
                "INSERT INTO auth.users (id) VALUES (%s) ON CONFLICT (id) DO NOTHING",
                (owner_id,),
            )
        admin.execute(
            "INSERT INTO public.channel_destinations (id, owner_id, channel, value)"
            " VALUES (%s, %s, 'slack', %s), (%s, %s, 'telegram', %s)",
            (dest_slack, owner_id, url_v1, dest_tg, owner_id, chat_id),
        )
        admin.execute(
            "INSERT INTO public.journal_spaces (id, name, channel, destination_id)"
            " VALUES (%s, 'Synthetic Journal', 'telegram', %s)",
            (space_id, dest_tg),
        )
        admin.execute(
            "INSERT INTO public.targets"
            " (id, owner_id, type, identifier, channel, destination_id, journal_space_id)"
            " VALUES (%s, %s, 'person', 'orcid:0000-0001-2345-6789', 'slack', %s, NULL),"
            "        (%s, %s, 'paper', 'doi:10.5555/none', NULL, NULL, NULL)",
            (target_id, owner_id, dest_slack, empty_target, owner_id),
        )
        admin.commit()

    adapter = PgChannelDestinations.from_env({"NECRO_DB_URL_REPORTER": reporter_dsn})
    try:
        # Column-level grant check: necro_reporter cannot read ungranted owner_id on targets.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            adapter._conn.execute("SELECT owner_id FROM public.targets LIMIT 1")
        adapter._conn.rollback()

        assert adapter.of_target(target_id) == DestinationRef(Channel.SLACK, dest_slack)
        assert adapter.of_target(empty_target) is None
        assert adapter.of_target(_uuid()) is None
        assert adapter.of_space(space_id) == DestinationRef(Channel.TELEGRAM, dest_tg)
        assert adapter.of_space(_uuid()) is None

        first = adapter.resolve(dest_slack)
        assert first is not None
        assert first.channel is Channel.SLACK
        assert first.address.reveal() == url_v1
        assert url_v1 not in repr(first)
        assert url_v1 not in str(first)

        # Rotate the stored webhook in Postgres; the same adapter instance must read the new value.
        with psycopg.connect(admin_url) as admin:
            admin.execute(
                "UPDATE public.channel_destinations SET value = %s WHERE id = %s",
                (url_v2, dest_slack),
            )
            admin.commit()

        second = adapter.resolve(dest_slack)
        assert second is not None
        assert second.address.reveal() == url_v2

        tg_dest = adapter.resolve(dest_tg)
        assert tg_dest is not None
        assert tg_dest.channel is Channel.TELEGRAM
        assert tg_dest.address.reveal() == chat_id
        assert adapter.resolve(_uuid()) is None
    finally:
        adapter._conn.close()


@pytest.mark.db
def test_report_status_source_runs_as_necro_scheduler_on_three_columns(
    adapter_db: tuple[str, str, str],
) -> None:
    """Covers reports R15.8: PgReportStatusSource reads reports (id, run_id, pdf_state) only."""
    admin_url, _reporter_dsn, scheduler_dsn = adapter_db
    run_id, paper_id = _uuid(), _uuid()
    checked_at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    source = PgReportStatusSource.from_env({"NECRO_DB_URL_SCHEDULER": scheduler_dsn})
    try:
        assert source.report_ready(run_id) is False
        assert source.pdf_terminal(run_id) is False

        with psycopg.connect(admin_url) as admin:
            admin.execute(
                "INSERT INTO public.reports"
                " (run_id, paper_id, run_type, schema_version, report, overall_status,"
                "  public_label, confidential, checked_at, pdf_state)"
                " VALUES (%s, %s, 'code_pulse', 1, %s, 'working', 'Working', false, %s, 'pending')",
                (run_id, paper_id, Jsonb({"summary": {}}), checked_at),
            )
            admin.commit()

        assert source.report_ready(run_id) is True
        assert source.pdf_terminal(run_id) is False

        for state in ("done", "failed"):
            with psycopg.connect(admin_url) as admin:
                admin.execute(
                    "UPDATE public.reports SET pdf_state = %s WHERE run_id = %s",
                    (state, run_id),
                )
                admin.commit()
            assert source.pdf_terminal(run_id) is True

        # Confirm column-level privilege: necro_scheduler cannot read report JSON or paper_id.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            source._conn.execute("SELECT report FROM public.reports LIMIT 1")
        source._conn.rollback()
    finally:
        source._conn.close()
