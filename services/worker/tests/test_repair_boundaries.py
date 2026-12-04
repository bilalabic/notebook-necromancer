"""Static AST boundary tests for the model adapter and repair loop.

Walks ``services/worker/src/necromancer_worker`` with ``ast`` to enforce package isolation,
secret-variable confinement, absence of model-ID literals and blindness of the repair package.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "necromancer_worker"

_MODEL_ID_PATTERN = re.compile(r"\b(?:gpt-|claude-|o1-|o3-)[a-z0-9._-]*", re.IGNORECASE)
_FORBIDDEN_REPAIR_CODE_TOKENS = re.compile(r"claims|claim_results|paper_texts", re.IGNORECASE)
_PUBLIC_KEY_VAR = "OPENAI_API_KEY_PUBLIC"
_PRIVATE_KEY_VAR = "OPENAI_API_KEY_PRIVATE"
_CLEANUP_ALLOWED_SCHEDULER_IMPORTS = frozenset({"CleanupResult", "CleanupTarget"})


def _source_files(subpath: str = "") -> list[Path]:
    base = SRC_ROOT / subpath if subpath else SRC_ROOT
    return sorted(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)


def _rel(path: Path) -> str:
    return path.relative_to(SRC_ROOT).as_posix()


def _parse(path: Path) -> tuple[str, ast.Module]:
    text = path.read_text(encoding="utf-8")
    return text, ast.parse(text, filename=_rel(path))


def _resolve_import_from(path: Path, node: ast.ImportFrom) -> str:
    module = node.module or ""
    if node.level == 0:
        return module
    rel_parts = list(path.relative_to(SRC_ROOT).with_suffix("").parts)
    if rel_parts and rel_parts[-1] == "__init__":
        rel_parts.pop()
    pkg_parts = ["necromancer_worker", *rel_parts[: max(0, len(rel_parts) - node.level)]]
    if module:
        pkg_parts.extend(module.split("."))
    return ".".join(pkg_parts)


def _imported_modules(path: Path, tree: ast.Module) -> list[tuple[int, str, tuple[str, ...]]]:
    """Return ``(lineno, module_name, imported_names)`` for every import statement in ``tree``."""
    found: list[tuple[int, str, tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name, ()))
        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_import_from(path, node)
            names = tuple(alias.name for alias in node.names)
            found.append((node.lineno, resolved, names))
    return found


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def test_only_openai_provider_imports_openai() -> None:
    """Covers repair-loop R16.1: only model/openai_provider.py may import openai."""
    offenders: list[str] = []
    for path in _source_files():
        _, tree = _parse(path)
        rel = _rel(path)
        for lineno, module, _ in _imported_modules(path, tree):
            if (module == "openai" or module.startswith("openai.")) and (
                rel != "model/openai_provider.py"
            ):
                offenders.append(f"{rel}:{lineno}: imports {module}")
    assert offenders == []


def test_repair_never_imports_verifier_link_pulse_or_reports() -> None:
    """Covers repair-loop R15.1, R15.4: no verifier, link_pulse or reports imports in repair."""
    forbidden = {"verifier", "link_pulse", "reports"}
    offenders: list[str] = []
    for path in _source_files("repair"):
        _, tree = _parse(path)
        rel = _rel(path)
        for lineno, module, names in _imported_modules(path, tree):
            parts = set(module.split(".")) | set(names)
            hit = sorted(parts & forbidden)
            if hit:
                offenders.append(f"{rel}:{lineno}: imports {module} ({', '.join(hit)})")
    assert offenders == []


def test_model_imports_neither_repair_nor_verifier() -> None:
    """Covers repair-loop R16.3: model depends on neither repair nor verifier."""
    forbidden = {"repair", "verifier"}
    offenders: list[str] = []
    for path in _source_files("model"):
        _, tree = _parse(path)
        rel = _rel(path)
        for lineno, module, names in _imported_modules(path, tree):
            parts = set(module.split(".")) | set(names)
            hit = sorted(parts & forbidden)
            if hit:
                offenders.append(f"{rel}:{lineno}: imports {module} ({', '.join(hit)})")
    assert offenders == []


def test_no_source_file_contains_model_id_literal() -> None:
    """Covers repair-loop R16.2: no source module outside tests hard-codes a model ID literal."""
    offenders: list[str] = []
    for path in _source_files():
        _, tree = _parse(path)
        rel = _rel(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                match = _MODEL_ID_PATTERN.search(node.value)
                if match is not None:
                    offenders.append(f"{rel}:{node.lineno}: {match.group(0)!r}")
    assert offenders == []


def test_no_repair_module_references_claims_or_paper_texts() -> None:
    """Covers repair-loop R15.1, R15.5: repair code has no claims or paper_texts references."""
    # Non-docstring AST check (imports, identifiers, attributes, parameters and non-docstring
    # string literals, matching scripts/guard_claims.py) with zero module exemptions under repair/.
    offenders: list[str] = []
    for path in _source_files("repair"):
        _, tree = _parse(path)
        rel = _rel(path)
        docstrings = _docstring_node_ids(tree)
        for node in ast.walk(tree):
            lineno = getattr(node, "lineno", 0)
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _FORBIDDEN_REPAIR_CODE_TOKENS.search(alias.name):
                        offenders.append(f"{rel}:{lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                targets = [node.module or "", *(alias.name for alias in node.names)]
                for item in targets:
                    if _FORBIDDEN_REPAIR_CODE_TOKENS.search(item):
                        offenders.append(f"{rel}:{lineno}: import-from {item}")
            elif isinstance(node, ast.Name) and _FORBIDDEN_REPAIR_CODE_TOKENS.search(node.id):
                offenders.append(f"{rel}:{lineno}: name {node.id}")
            elif isinstance(node, ast.Attribute) and _FORBIDDEN_REPAIR_CODE_TOKENS.search(
                node.attr
            ):
                offenders.append(f"{rel}:{lineno}: attr .{node.attr}")
            elif isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
            ) and _FORBIDDEN_REPAIR_CODE_TOKENS.search(node.name):
                offenders.append(f"{rel}:{lineno}: def {node.name}")
            elif isinstance(node, ast.arg) and _FORBIDDEN_REPAIR_CODE_TOKENS.search(node.arg):
                offenders.append(f"{rel}:{lineno}: arg {node.arg}")
            elif (
                isinstance(node, ast.keyword)
                and node.arg
                and _FORBIDDEN_REPAIR_CODE_TOKENS.search(node.arg)
            ):
                offenders.append(f"{rel}:{lineno}: kw {node.arg}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and _FORBIDDEN_REPAIR_CODE_TOKENS.search(node.value)
            ):
                offenders.append(f"{rel}:{lineno}: literal {node.value[:60]!r}")
    assert offenders == []


def test_only_model_keys_names_key_variables() -> None:
    """Covers repair-loop R17.5: API key variable names are confined to model/keys.py.

    ``scheduler/config.py`` is the sole narrow allowance for ``OPENAI_API_KEY_PRIVATE`` because
    scheduler-events R14.2 checks boolean presence of the private key for worker heartbeats without
    keeping, logging or returning its value; ``OPENAI_API_KEY_PUBLIC`` appears only in
    ``model/keys.py``.
    """
    public_allowed = {"model/keys.py"}
    private_allowed = {"model/keys.py", "scheduler/config.py"}
    offenders: list[str] = []
    for path in _source_files():
        text, _ = _parse(path)
        rel = _rel(path)
        if _PUBLIC_KEY_VAR in text and rel not in public_allowed:
            offenders.append(f"{rel}: names {_PUBLIC_KEY_VAR}")
        if _PRIVATE_KEY_VAR in text and rel not in private_allowed:
            offenders.append(f"{rel}: names {_PRIVATE_KEY_VAR}")
    assert offenders == []


def test_only_repair_adapters_imports_code_pulse() -> None:
    """Covers repair-loop R15.1: only repair/adapters.py may import code_pulse."""
    offenders: list[str] = []
    for path in _source_files("repair"):
        _, tree = _parse(path)
        rel = _rel(path)
        for lineno, module, names in _imported_modules(path, tree):
            parts = set(module.split(".")) | set(names)
            if "code_pulse" in parts and rel != "repair/adapters.py":
                offenders.append(f"{rel}:{lineno}: imports {module}")
    assert offenders == []


def test_only_repair_wiring_and_cleanup_types_import_scheduler() -> None:
    """Covers repair-loop R15.1: only repair/wiring.py imports scheduler (plus cleanup types)."""
    offenders: list[str] = []
    for path in _source_files("repair"):
        _, tree = _parse(path)
        rel = _rel(path)
        for lineno, module, names in _imported_modules(path, tree):
            parts = set(module.split(".")) | set(names)
            if "scheduler" not in parts:
                continue
            if rel == "repair/wiring.py":
                continue
            if (
                rel == "repair/cleanup.py"
                and module == "necromancer_worker.scheduler.registry"
                and names
                and set(names) <= _CLEANUP_ALLOWED_SCHEDULER_IMPORTS
            ):
                continue
            offenders.append(f"{rel}:{lineno}: imports {module} ({', '.join(names)})")
    assert offenders == []
