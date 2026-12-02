"""Hook: rule guard for necro-rules 4, "the repair agent cannot read the claims table".

Trigger: PostFileSave under services/worker. Scans all repair-agent code on every run, not only
the saved file. Repair-agent code is any file under services/worker whose path has a folder or
file name containing "repair", excluding tests. In that code it flags:
  - imports of verifier or claims modules,
  - identifiers with a "claim"/"claims" word (functions, classes, variables, attributes, args),
  - string literals naming claims (SQL, table names), docstrings and comments excepted,
  - in .sql files, any reference to claims outside comments.
The repairer has no reason to mention claims at all, so any hit is a violation.

Usage: python scripts/guard_claims.py
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from hooklib import REPO_ROOT, SKIP_PARTS

WORKER = REPO_ROOT / "services" / "worker"
CLAIMS_IN_TEXT = re.compile(r"\bclaims?\b", re.IGNORECASE)
SQL_COMMENT = re.compile(r"--.*$|/\*.*?\*/", re.MULTILINE | re.DOTALL)
TOKEN_SPLIT = re.compile(r"[._\W]+|(?<=[a-z0-9])(?=[A-Z])")
CLAIM_TOKENS = {"claim", "claims"}
MODULE_TOKENS = CLAIM_TOKENS | {"verifier", "verify", "verification"}


def tokens(name: str) -> set[str]:
    """Lowercase words of an identifier or dotted module name (snake_case and camelCase)."""
    return {t.lower() for t in TOKEN_SPLIT.split(name) if t}


def names_claims(name: str) -> bool:
    return bool(tokens(name) & CLAIM_TOKENS)


def names_forbidden_module(name: str) -> bool:
    return bool(tokens(name) & MODULE_TOKENS)


def is_repair_code(path: Path) -> bool:
    parts = path.relative_to(WORKER).parts
    if SKIP_PARTS.intersection(parts) or "tests" in parts or parts[-1].startswith("test_"):
        return False
    return any("repair" in part.lower() for part in parts)


def docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        is_scope = isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        )
        body = getattr(node, "body", None)
        if is_scope and body:
            first = body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def scan_python(path: Path) -> list[tuple[int, str]]:
    source = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        return [(exc.lineno or 0, f"cannot parse ({exc.msg}); guard could not check this file")]
    skip = docstring_nodes(tree)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            hits += [
                (line, f"imports {a.name}") for a in node.names if names_forbidden_module(a.name)
            ]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = [a.name for a in node.names]
            if names_forbidden_module(module) or any(names_forbidden_module(n) for n in names):
                hits.append((line, f"imports from {module or '.'}: {', '.join(names)}"))
        elif isinstance(node, ast.Name) and names_claims(node.id):
            hits.append((line, f"uses name '{node.id}'"))
        elif isinstance(node, ast.Attribute) and names_claims(node.attr):
            hits.append((line, f"uses attribute '.{node.attr}'"))
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if names_claims(node.name):
                hits.append((line, f"defines '{node.name}'"))
        elif isinstance(node, ast.arg) and names_claims(node.arg):
            hits.append((line, f"has parameter '{node.arg}'"))
        elif isinstance(node, ast.keyword) and node.arg and names_claims(node.arg):
            hits.append((line, f"passes keyword '{node.arg}'"))
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skip
            and CLAIMS_IN_TEXT.search(node.value)
        ):
            hits.append((line, f"string mentions claims: {node.value[:60]!r}"))
    return sorted(set(hits))


def scan_sql(path: Path) -> list[tuple[int, str]]:
    text = SQL_COMMENT.sub(
        lambda m: "\n" * m.group(0).count("\n"), path.read_text(encoding="utf-8")
    )
    return [
        (number, "SQL references claims")
        for number, line in enumerate(text.splitlines(), start=1)
        if CLAIMS_IN_TEXT.search(line)
    ]


def main() -> int:
    if not WORKER.is_dir():
        print("claims guard: services/worker does not exist yet")
        return 0
    files = sorted(
        p for p in WORKER.rglob("*") if p.suffix in {".py", ".sql"} and is_repair_code(p)
    )
    violations: list[str] = []
    for path in files:
        hits = scan_python(path) if path.suffix == ".py" else scan_sql(path)
        relative = path.relative_to(REPO_ROOT).as_posix()
        violations += [f"{relative}:{line}: {reason}" for line, reason in hits]

    if violations:
        print("\n".join(violations), file=sys.stderr)
        print(
            "claims guard: FAILED. Repair-agent code must not access the claims table "
            "(necro-rules 4). Only the verifier reads claims.",
            file=sys.stderr,
        )
        return 1
    print(f"claims guard: OK ({len(files)} repair-agent files scanned)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
