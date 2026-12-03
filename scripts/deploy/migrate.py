"""Apply supabase/migrations to the hosted Supabase project through the pinned Supabase CLI.

Dry run by default: the CLI lists the migrations it would apply and changes nothing. `--apply`
applies them. The CLI records each applied file in `supabase_migrations.schema_migrations`, so
`supabase db push` and this script always agree on what is pending.

Credentials come from the environment only and are never printed or put on a command line:
  SUPABASE_ACCESS_TOKEN  personal access token (CLI login)
  SUPABASE_DB_PASSWORD   password of the project's `postgres` database user

Usage:
  python scripts/deploy/migrate.py            # dry run
  python scripts/deploy/migrate.py --apply    # apply
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_PROJECT_REF = "gnwommlromhbsvigidej"
SUPABASE_CLI = "supabase@3.5.0"
REQUIRED_ENV = ("SUPABASE_ACCESS_TOKEN", "SUPABASE_DB_PASSWORD")
MIGRATION_NAME = re.compile(r"^\d{14}_[a-z0-9-]+_[a-z0-9_]+\.sql$")
PROJECT_REF = re.compile(r"^[a-z]{20}$")


class DeployError(Exception):
    """A precondition failed. The message never contains a secret."""


def list_migrations(directory: Path) -> list[str]:
    """Return the migration file names in apply order; refuse a misnamed file or an empty folder."""
    if not directory.is_dir():
        raise DeployError(f"migrations folder not found: {directory}")
    names = sorted(p.name for p in directory.iterdir() if p.is_file() and p.suffix == ".sql")
    bad = [n for n in names if not MIGRATION_NAME.match(n)]
    if bad:
        raise DeployError("invalid migration file name: " + ", ".join(bad))
    if not names:
        raise DeployError(f"no .sql files in {directory}")
    return names


def missing_env(env: Mapping[str, str]) -> list[str]:
    """Names (never values) of the required variables that are unset or empty."""
    return [name for name in REQUIRED_ENV if not env.get(name)]


def build_command(npx: str, repo_root: Path, project_ref: str, *, apply: bool) -> list[str]:
    """The CLI call. Secrets are read by the CLI from the environment, not from arguments."""
    if not PROJECT_REF.match(project_ref):
        raise DeployError("project ref must be 20 lowercase letters")
    command = [
        npx,
        "--yes",
        SUPABASE_CLI,
        "--workdir",
        str(repo_root),
        "db",
        "push",
        f"--remote={project_ref}",
    ]
    command.append("--yes" if apply else "--dry-run")
    return command


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("--apply", action="store_true", help="apply (default is a dry run)")
    parser.add_argument("--project-ref", default=DEFAULT_PROJECT_REF)
    parser.add_argument(
        "--migrations-dir", type=Path, default=REPO_ROOT / "supabase" / "migrations"
    )
    args = parser.parse_args(argv)

    try:
        names = list_migrations(args.migrations_dir)
        missing = missing_env(os.environ)
        if missing:
            raise DeployError("set these environment variables first: " + ", ".join(missing))
        npx = shutil.which("npx")
        if npx is None:
            raise DeployError("npx not found on PATH (install Node.js 24)")
        command = build_command(npx, REPO_ROOT, args.project_ref, apply=args.apply)
    except DeployError as error:
        print(f"migrate: {error}", file=sys.stderr)
        return 2

    mode = "APPLY" if args.apply else "DRY RUN"
    print(f"migrate: {mode} against project {args.project_ref}")
    print(f"migrate: {len(names)} local migration file(s):")
    for name in names:
        print(f"  {name}")
    print(f"migrate: running {SUPABASE_CLI} db push", flush=True)
    return subprocess.run(command, cwd=REPO_ROOT, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
