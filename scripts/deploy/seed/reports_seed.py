"""Seed the hosted database so the panel has something true to show while the engine is down.

A seed file holds only two kinds of content (necro-rules rule 1, never fabricate an outcome):

  reports-export  real rows exported from a database where the engine actually ran:
                  public papers that have a public report, with their runs, report, findings
                  and badge. Written by `export`, loaded by `import`.
  demo-papers     public metadata of the demo papers (title, DOI, date) and nothing else. They
                  have no run and no report, so the panel shows them as "Not checked yet".
                  A demo-papers file can only carry the `papers` table.

Nothing is ever edited between export and import: rows go in as exported, and rows that
already exist in the target are left untouched.

Connections come from environment variables only (never printed, never on a command line;
`psql` receives them as PG* variables):
  SEED_SOURCE_DB_URL  `export`: database the engine ran against (a read-only role is enough)
  SEED_TARGET_DB_URL  `import`: the hosted database, as the project's `postgres` user

Usage:
  python scripts/deploy/seed/reports_seed.py export --out reports-export.json
  python scripts/deploy/seed/reports_seed.py import --file reports-export.json [--apply]
  python scripts/deploy/seed/reports_seed.py import --demo-papers [--apply]

`import` is a dry run unless `--apply` is given. Needs the `psql` client on PATH.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

FORMAT = 1
DEMO_FILE = Path(__file__).resolve().parent / "demo_papers.json"
KIND_EXPORT = "reports-export"
KIND_DEMO = "demo-papers"
IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# Insert order (parents first). Tables of later specs may not exist yet: export skips a table
# that is missing in the source, import refuses a file that has rows for a table the target lacks.
TABLE_ORDER = (
    "papers",
    "artifacts",
    "authorships",
    "runs",
    "run_stages",
    "reports",
    "findings",
    "badges",
    "resurrection_specs",
)
REQUIRED_FOR_EXPORT = ("papers", "reports")
# Which migration creates each table, for the message when the target lacks it.
OWNER_SPEC = {
    "papers": "resolver",
    "artifacts": "resolver",
    "authorships": "resolver",
    "runs": "scheduler-events",
    "run_stages": "scheduler-events",
    "reports": "reports",
    "findings": "reports",
    "badges": "reports",
    "resurrection_specs": "reports",
}

# Papers that have at least one public report, are not confidential and, when the removal
# table exists, have no accepted removal request.
_PUBLIC_REPORT = "r.paper_id = p.id AND NOT r.confidential"
_NOT_REMOVED = (
    " AND NOT EXISTS (SELECT 1 FROM public.removal_requests q WHERE q.paper_id = p.id"
    " AND q.status IN ('accepted_author', 'accepted_operator'))"
)
# Columns that point at the source database's owners; they are left out of the export.
_DROP_COLUMNS = {
    "papers": ("submission_id",),
    "runs": ("target_id", "journal_space_id"),
}


class SeedError(Exception):
    """A precondition failed. The message never contains a connection string or secret."""


def public_paper_ids_sql(existing: set[str]) -> str:
    """SQL selecting the ids of the papers to export."""
    removed = _NOT_REMOVED if "removal_requests" in existing else ""
    return (
        "SELECT p.id FROM public.papers p WHERE NOT p.confidential"
        f" AND EXISTS (SELECT 1 FROM public.reports r WHERE {_PUBLIC_REPORT}){removed}"
    )


def export_query(table: str, existing: set[str]) -> str:
    """SQL returning one JSON object per line for `table`, restricted to the public papers."""
    papers = public_paper_ids_sql(existing)
    run_ids = (
        f"SELECT r.run_id FROM public.reports r WHERE r.paper_id IN ({papers})"
        " AND NOT r.confidential"
    )
    where = {
        "papers": f"t.id IN ({papers})",
        "artifacts": f"t.paper_id IN ({papers})",
        "authorships": f"t.paper_id IN ({papers})",
        "runs": f"t.id IN ({run_ids})",
        "run_stages": f"t.run_id IN ({run_ids})",
        "reports": f"t.paper_id IN ({papers}) AND NOT t.confidential",
        "findings": f"t.run_id IN ({run_ids})",
        "badges": f"t.paper_id IN ({papers})",
        "resurrection_specs": f"t.run_id IN ({run_ids})",
    }[table]
    expr = "to_jsonb(t)" + "".join(f" - '{c}'" for c in _DROP_COLUMNS.get(table, ()))
    return f"SELECT {expr} FROM public.{table} t WHERE {where} ORDER BY 1"


def psql_env(url: str, base: Mapping[str, str]) -> dict[str, str]:
    """PG* variables for a connection URL, so no secret goes on a command line."""
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql") or not parts.hostname:
        raise SeedError("the database URL must look like postgresql://user:password@host:5432/db")
    env = {k: v for k, v in base.items() if not k.startswith("PG")}
    env["PGHOST"] = parts.hostname
    env["PGPORT"] = str(parts.port or 5432)
    env["PGDATABASE"] = unquote(parts.path.lstrip("/")) or "postgres"
    if parts.username:
        env["PGUSER"] = unquote(parts.username)
    if parts.password:
        env["PGPASSWORD"] = unquote(parts.password)
    query = dict(p.split("=", 1) for p in parts.query.split("&") if "=" in p)
    default_ssl = "prefer" if parts.hostname in LOCAL_HOSTS else "require"
    env["PGSSLMODE"] = query.get("sslmode", default_ssl)
    return env


def run_psql(env: Mapping[str, str], args: Sequence[str], sql_input: str | None = None) -> str:
    """Run psql with ON_ERROR_STOP and return stdout. Errors carry psql's last line only."""
    exe = shutil.which("psql")
    if exe is None:
        raise SeedError("psql not found on PATH (install the PostgreSQL client)")
    result = subprocess.run(
        [exe, "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", *args],
        input=sql_input,
        env=dict(env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        raise SeedError("psql failed: " + (lines[-1] if lines else f"exit {result.returncode}"))
    return result.stdout


def existing_tables(env: Mapping[str, str]) -> set[str]:
    """Names of the tables of schema `public` that exist in the connected database."""
    out = run_psql(
        env,
        ["-c", "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"],
    )
    return {line.strip() for line in out.splitlines() if line.strip()}


def build_export(env: Mapping[str, str], now: datetime) -> dict[str, Any]:
    """Read the public reports and what they need from the source database."""
    existing = existing_tables(env)
    for table in REQUIRED_FOR_EXPORT:
        if table not in existing:
            raise SeedError(
                f"source has no public.{table}: run the {OWNER_SPEC[table]} migration there first"
            )
    tables: dict[str, list[dict[str, Any]]] = {}
    for table in TABLE_ORDER:
        if table not in existing:
            continue
        out = run_psql(env, ["-c", export_query(table, existing)])
        rows = [json.loads(line) for line in out.splitlines() if line.strip()]
        if rows:
            tables[table] = rows
    return {
        "format": FORMAT,
        "kind": KIND_EXPORT,
        "exported_at": now.isoformat(),
        "row_counts": {name: len(rows) for name, rows in tables.items()},
        "tables": tables,
    }


def validate_seed(seed: object) -> dict[str, list[dict[str, Any]]]:
    """Check a seed document and return its tables. Raises SeedError on anything unexpected."""
    if not isinstance(seed, dict) or seed.get("format") != FORMAT:
        raise SeedError(f"not a seed file (format {FORMAT} expected)")
    kind = seed.get("kind")
    tables = seed.get("tables")
    if kind not in (KIND_EXPORT, KIND_DEMO) or not isinstance(tables, dict):
        raise SeedError("seed kind must be 'reports-export' or 'demo-papers', with a tables map")
    unknown = sorted(set(tables) - set(TABLE_ORDER))
    if unknown:
        raise SeedError("unknown table in seed: " + ", ".join(unknown))
    if kind == KIND_DEMO and set(tables) != {"papers"}:
        # Rule 1: a metadata seed can never carry a run, a report or any other outcome.
        raise SeedError("a demo-papers seed may contain only the papers table")
    if kind == KIND_EXPORT:
        counts = seed.get("row_counts")
        if not tables.get("papers") or not tables.get("reports"):
            raise SeedError("a reports-export seed needs papers and reports rows")
        if counts != {name: len(rows) for name, rows in tables.items()}:
            raise SeedError("row_counts do not match the rows (file edited or truncated)")
    clean: dict[str, list[dict[str, Any]]] = {}
    for name, rows in tables.items():
        if not isinstance(rows, list) or not all(isinstance(r, dict) and r for r in rows):
            raise SeedError(f"rows of {name} must be a list of non-empty objects")
        for row in rows:
            if any(not IDENTIFIER.match(str(column)) for column in row):
                raise SeedError(f"invalid column name in {name}")
            if row.get("confidential") is True:
                raise SeedError(f"{name} holds a confidential row; seeds are public only")
        clean[name] = rows
    return clean


def insert_sql(table: str, rows: Sequence[Mapping[str, Any]], tag: str) -> str:
    """One INSERT per table. Columns absent from the rows keep their defaults."""
    columns = sorted({column for row in rows for column in row})
    names = ", ".join(f'"{c}"' for c in columns)
    payload = json.dumps(list(rows), ensure_ascii=False, separators=(",", ":"))
    return (
        f'INSERT INTO public."{table}" ({names})\n'
        f'SELECT {names} FROM jsonb_populate_recordset(NULL::public."{table}", '
        f"{tag}{payload}{tag}::jsonb)\nON CONFLICT DO NOTHING;"
    )


def build_import_sql(tables: Mapping[str, Sequence[Mapping[str, Any]]]) -> str:
    """The whole import as one transaction."""
    text = json.dumps(tables, ensure_ascii=False)
    while True:
        tag = f"$seed_{secrets.token_hex(6)}$"
        if tag not in text:
            break
    statements = [insert_sql(name, tables[name], tag) for name in TABLE_ORDER if name in tables]
    return "BEGIN;\n" + "\n".join(statements) + "\nCOMMIT;\n"


def missing_tables(env: Mapping[str, str], wanted: Sequence[str]) -> list[str]:
    existing = existing_tables(env)
    return [name for name in wanted if name not in existing]


def do_export(out: Path, env_vars: Mapping[str, str]) -> int:
    url = env_vars.get("SEED_SOURCE_DB_URL", "")
    if not url:
        raise SeedError("set SEED_SOURCE_DB_URL first")
    seed = build_export(psql_env(url, env_vars), datetime.now(UTC))
    out.write_text(json.dumps(seed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"export: wrote {out}")
    for name, count in seed["row_counts"].items():
        print(f"export:   {name}: {count} row(s)")
    return 0


def do_import(path: Path, env_vars: Mapping[str, str], *, apply: bool) -> int:
    url = env_vars.get("SEED_TARGET_DB_URL", "")
    if not url:
        raise SeedError("set SEED_TARGET_DB_URL first")
    try:
        seed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SeedError(f"cannot read {path}: {error.__class__.__name__}") from None
    tables = validate_seed(seed)
    env = psql_env(url, env_vars)
    missing = missing_tables(env, [name for name in TABLE_ORDER if name in tables])
    if missing:
        for name in missing:
            print(
                f"import: public.{name} does not exist in the target: apply the "
                f"{OWNER_SPEC[name]} migration first (python scripts/deploy/migrate.py)",
                file=sys.stderr,
            )
        return 3
    for name in TABLE_ORDER:
        if name in tables:
            print(f"import: {name}: {len(tables[name])} row(s)")
    if not apply:
        print("import: dry run, nothing written (use --apply)")
        return 0
    run_psql(env, [], build_import_sql(tables))
    print("import: done (rows that already existed were left as they were)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export")
    export.add_argument("--out", type=Path, required=True)
    imp = sub.add_parser("import")
    group = imp.add_mutually_exclusive_group(required=True)
    group.add_argument("--file", type=Path)
    group.add_argument("--demo-papers", action="store_true")
    imp.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            return do_export(args.out, os.environ)
        return do_import(DEMO_FILE if args.demo_papers else args.file, os.environ, apply=args.apply)
    except SeedError as error:
        print(f"seed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
