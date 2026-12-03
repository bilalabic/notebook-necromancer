"""Tests for scripts/deploy/seed/reports_seed.py. Covers the deploy brief, part d (seed).

All data here is synthetic. Covers necro-rules rule 1 (no fabricated outcome) for the seed.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy" / "seed"))

import reports_seed as rs

OUTCOME_WORDS = (
    "outcome",
    "overall_status",
    "public_label",
    "reason_code",
    "verdict",
    "replicated",
    "likely fails",
    "broken",
    "dead",
)


def export_doc() -> dict[str, Any]:
    tables: dict[str, list[dict[str, Any]]] = {
        "papers": [{"id": "p1", "title": "Synthetic paper", "confidential": False}],
        "reports": [{"id": "r1", "paper_id": "p1", "run_id": "u1", "confidential": False}],
    }
    return {
        "format": 1,
        "kind": "reports-export",
        "exported_at": "2026-12-03T00:00:00+00:00",
        "row_counts": {k: len(v) for k, v in tables.items()},
        "tables": tables,
    }


def test_demo_file_is_metadata_only() -> None:
    """The shipped demo seed has only the papers table, with no outcome-like column or value."""
    seed = json.loads(rs.DEMO_FILE.read_text(encoding="utf-8"))
    tables = rs.validate_seed(seed)
    assert set(tables) == {"papers"}
    assert len(tables["papers"]) == 9
    allowed = {
        "title",
        "doi",
        "arxiv_id",
        "publication_date",
        "publication_date_precision",
        "publication_date_source",
    }
    for row in tables["papers"]:
        assert set(row) <= allowed
        assert row["doi"] == row["doi"].lower()
    text = json.dumps(tables).lower()
    assert not any(word in text for word in OUTCOME_WORDS)


def test_demo_seed_cannot_carry_a_report() -> None:
    """A demo-papers file with a reports table is refused, so metadata never becomes a result."""
    seed = json.loads(rs.DEMO_FILE.read_text(encoding="utf-8"))
    seed["tables"]["reports"] = [{"id": "r1", "paper_id": "p1"}]
    with pytest.raises(rs.SeedError, match="only the papers table"):
        rs.validate_seed(seed)


def test_export_document_validates() -> None:
    """A well-formed export passes."""
    assert set(rs.validate_seed(export_doc())) == {"papers", "reports"}


def test_edited_row_counts_are_refused() -> None:
    """A file whose counts no longer match its rows was edited or truncated."""
    doc = export_doc()
    doc["tables"]["reports"].append({"id": "r2", "paper_id": "p1", "run_id": "u2"})
    with pytest.raises(rs.SeedError, match="row_counts"):
        rs.validate_seed(doc)


def test_export_without_reports_is_refused() -> None:
    """An export with no report rows is not a report seed."""
    doc = export_doc()
    del doc["tables"]["reports"]
    doc["row_counts"] = {"papers": 1}
    with pytest.raises(rs.SeedError, match="papers and reports"):
        rs.validate_seed(doc)


def test_confidential_rows_are_refused() -> None:
    """Confidential material never enters a public seed."""
    doc = export_doc()
    doc["tables"]["papers"][0]["confidential"] = True
    with pytest.raises(rs.SeedError, match="confidential"):
        rs.validate_seed(doc)


def test_unknown_table_and_bad_column_are_refused() -> None:
    """Only the listed tables and plain column names are accepted (no SQL smuggling)."""
    doc = export_doc()
    doc["tables"]["claims"] = [{"id": "c1"}]
    with pytest.raises(rs.SeedError, match="unknown table"):
        rs.validate_seed(doc)
    doc = export_doc()
    doc["tables"]["papers"][0]['x"; drop table papers; --'] = 1
    with pytest.raises(rs.SeedError, match="invalid column"):
        rs.validate_seed(doc)


def test_claims_are_never_a_seed_table() -> None:
    """The claims table (verifier only) is not in the exportable list."""
    assert "claims" not in rs.TABLE_ORDER


def test_export_queries_are_public_only_and_drop_owner_columns() -> None:
    """Every export query filters on non-confidential reports; owner references are dropped."""
    existing = set(rs.TABLE_ORDER)
    for table in rs.TABLE_ORDER:
        query = rs.export_query(table, existing)
        assert "NOT" in query
        assert "confidential" in query
    assert "- 'target_id'" in rs.export_query("runs", existing)
    assert "- 'submission_id'" in rs.export_query("papers", existing)
    assert "removal_requests" not in rs.export_query("papers", existing)
    with_removals = rs.export_query("papers", existing | {"removal_requests"})
    assert "accepted_author" in with_removals


def test_import_sql_is_one_transaction_in_parent_first_order() -> None:
    """Parents come before children, inside BEGIN/COMMIT, with conflicts left untouched."""
    tables = rs.validate_seed(export_doc())
    sql = rs.build_import_sql(tables)
    assert sql.startswith("BEGIN;")
    assert sql.rstrip().endswith("COMMIT;")
    assert sql.index('public."papers"') < sql.index('public."reports"')
    assert "ON CONFLICT DO NOTHING" in sql


@given(st.text())
def test_dollar_quote_tag_never_collides_with_payload(text: str) -> None:
    """Any string value, even one containing $ tags, stays inside the dollar-quoted literal."""
    rows = [{"title": text}]
    sql = rs.build_import_sql({"papers": rows})
    match = re.search(r"\$seed_[0-9a-f]{12}\$", sql)
    assert match is not None
    assert sql.count(match.group(0)) == 2


def test_psql_env_uses_variables_not_arguments() -> None:
    """The URL is split into PG* variables; sslmode is required except for localhost."""
    url = "postgresql://postgres:p%40ss@db.example.com:5432/postgres"
    env = rs.psql_env(url, {"PATH": "/bin", "PGPASSWORD": "stale"})
    assert env["PGPASSWORD"] == "p@ss"
    assert env["PGHOST"] == "db.example.com"
    assert env["PGSSLMODE"] == "require"
    assert env["PATH"] == "/bin"
    local = rs.psql_env("postgresql://u:p@localhost/db", {})
    assert local["PGSSLMODE"] == "prefer"
    assert (
        rs.psql_env("postgresql://u:p@h/db?sslmode=verify-full", {})["PGSSLMODE"] == "verify-full"
    )


def test_psql_env_rejects_other_schemes() -> None:
    """Only postgres URLs are accepted."""
    with pytest.raises(rs.SeedError):
        rs.psql_env("mysql://u:p@h/db", {})


def test_import_stops_when_a_table_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Missing target tables stop the import with a message naming the migration owner."""
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(export_doc()), encoding="utf-8")
    monkeypatch.setattr(rs, "existing_tables", lambda _env: {"papers"})
    wrote: list[str] = []

    def fake_psql(*_args: object, **_kwargs: object) -> str:
        wrote.append("x")
        return ""

    monkeypatch.setattr(rs, "run_psql", fake_psql)
    code = rs.do_import(seed, {"SEED_TARGET_DB_URL": "postgresql://u:p@h/db"}, apply=True)
    assert code == 3
    assert wrote == []
    assert "reports migration" in capsys.readouterr().err


def test_import_dry_run_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without --apply the import only counts rows."""
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(export_doc()), encoding="utf-8")
    monkeypatch.setattr(rs, "existing_tables", lambda _env: set(rs.TABLE_ORDER))
    wrote: list[str] = []

    def fake_psql(*_args: object, **_kwargs: object) -> str:
        wrote.append("x")
        return ""

    monkeypatch.setattr(rs, "run_psql", fake_psql)
    assert rs.do_import(seed, {"SEED_TARGET_DB_URL": "postgresql://u:p@h/db"}, apply=False) == 0
    assert wrote == []
    assert "dry run" in capsys.readouterr().out


def test_import_needs_the_target_variable(tmp_path: Path) -> None:
    """No SEED_TARGET_DB_URL, no import."""
    with pytest.raises(rs.SeedError, match="SEED_TARGET_DB_URL"):
        rs.do_import(tmp_path / "x.json", {}, apply=False)
