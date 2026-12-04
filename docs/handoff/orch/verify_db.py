"""Run scripts/verify.py in the current repo with a clean CI-like test database.

Usage:
  python <this file> auto     take a free verify token (waits when all are busy); token k uses
                              the Postgres on 127.0.0.1:5545k (container necro-db-v<k>)
  python <this file> <slot>   legacy: slot 1 to 9, Postgres on 127.0.0.1:5544<slot>, no token

The token count is read from C:/Users/bilal/workspace/necro-wt/_orch/verify_tokens.txt (default
3); it bounds how many verify runs (each with a web build) use memory at once. Before the run, the
database is reset to the state of a fresh CI service: leftover necro_test_* databases and necro_*
roles are dropped, since roles are cluster-wide and a second run would otherwise see them. When
the database does not answer, a warning is printed and verify.py runs without it (db tests skip).
"""

from __future__ import annotations

import msvcrt
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import IO

ORCH = Path("C:/Users/bilal/workspace/necro-wt/_orch")
RESET_SQL = r"""
SELECT format('DROP DATABASE %I WITH (FORCE)', datname)
  FROM pg_database WHERE datname LIKE 'necro\_test\_%' \gexec
SELECT format('DROP ROLE %I', rolname) FROM pg_roles WHERE rolname LIKE 'necro\_%' \gexec
"""


def _reachable(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


def _container(port: int) -> str | None:
    out = subprocess.run(
        ["docker", "ps", "--filter", f"publish={port}", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    return out[0] if out else None


def _reset(port: int) -> None:
    name = _container(port)
    if name is None:
        print(f"verify_db: WARNING no container publishes {port}; database not reset", flush=True)
        return
    done = subprocess.run(
        ["docker", "exec", "-i", "-e", "PGPASSWORD=necro", name, "psql", "-q", "-h", "127.0.0.1",
         "-U", "supabase_admin", "-d", "postgres", "-v", "ON_ERROR_STOP=0", "-f", "-"],
        input=RESET_SQL,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0 or "ERROR" in done.stderr:
        print(f"verify_db: WARNING reset of {name} reported: {done.stderr.strip()[:300]}", flush=True)


# Step verifies skip the web lint, typecheck and build (about 1.5 GB and 90 s each) when the
# branch does not touch the web app. CI and the orchestrator's landing verify still run them.
NO_WEB_SHIM = r"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "scripts"))
import verify
def _no_web(root):
    return [verify.Check("apps/web: web checks", (),
                         skip_reason="branch does not touch apps/web; CI and landing run them")]
verify.web_checks = _no_web
sys.exit(verify.main())
"""
WEB_MARKERS = ("apps/web/", "package.json", "package-lock.json")


def _git_lines(repo: Path, *args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)
    return [line.strip() for line in out.stdout.splitlines() if line.strip()]


def _touches_web(repo: Path) -> bool:
    if os.environ.get("NECRO_VERIFY_FULL") == "1":
        return True
    branch = "".join(_git_lines(repo, "rev-parse", "--abbrev-ref", "HEAD"))
    if "web-panel" in branch:
        return True
    base = "".join(_git_lines(repo, "merge-base", "HEAD", "main"))
    if not base:
        return True
    changed = _git_lines(repo, "diff", "--name-only", base)
    changed += _git_lines(repo, "ls-files", "--others", "--exclude-standard")
    return any(path.startswith(WEB_MARKERS) or path in WEB_MARKERS for path in changed)


def _tokens() -> int:
    try:
        return max(1, int((ORCH / "verify_tokens.txt").read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        return 3


def _acquire() -> tuple[int, IO[bytes]]:
    locks = ORCH / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    waited = False
    while True:
        for k in range(1, _tokens() + 1):
            handle = open(locks / f"verify-{k}.lock", "a+b")  # noqa: SIM115
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                handle.close()
                continue
            return k, handle
        if not waited:
            print("verify_db: all verify tokens busy; waiting", flush=True)
            waited = True
        time.sleep(5)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    repo = Path.cwd()
    if not (repo / "scripts" / "verify.py").is_file():
        print(f"verify_db: run this from the repo root; {repo} has no scripts/verify.py")
        return 2
    held: IO[bytes] | None = None
    if sys.argv[1] == "auto":
        token, held = _acquire()
        port = 55450 + token
    else:
        slot = int(sys.argv[1])
        if not 1 <= slot <= 9:
            print("verify_db: slot must be 1 to 9")
            return 2
        port = 55440 + slot
    try:
        env = dict(os.environ)
        if _reachable(port):
            _reset(port)
            env["NECRO_TEST_DATABASE_URL"] = f"postgresql://postgres:necro@127.0.0.1:{port}/necro_test"
            print(f"verify_db: db tests use 127.0.0.1:{port} (reset first)", flush=True)
        else:
            env.pop("NECRO_TEST_DATABASE_URL", None)
            print(f"verify_db: WARNING 127.0.0.1:{port} not reachable; db tests skip", flush=True)
        if _touches_web(repo):
            command = [sys.executable, str(repo / "scripts" / "verify.py")]
        else:
            print("verify_db: no apps/web change on this branch; web checks skipped", flush=True)
            command = [sys.executable, "-c", NO_WEB_SHIM, str(repo)]
        completed = subprocess.run(command, cwd=repo, env=env, check=False)
        return completed.returncode
    finally:
        if held is not None:
            held.close()


if __name__ == "__main__":
    sys.exit(main())
