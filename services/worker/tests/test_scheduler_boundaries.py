"""Static boundary tests for the scheduler package (design.md, Test strategy).

Covers scheduler-events R4.6, R16.9, R21.4.

Every test parses the sources under ``necromancer_worker/scheduler`` with ``ast``; nothing is
imported or run. Docstrings and comments are never code: only real string constants count.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
SCHEDULER = SRC_ROOT / "necromancer_worker" / "scheduler"
ROOT_NAME = "necromancer_worker"

RUN_LEVEL_WRITER = SCHEDULER / "adapters" / "run_level_writer.py"
CLEANUP = SCHEDULER / "cleanup.py"
LOGS = SCHEDULER / "logs.py"
CONFIG = SCHEDULER / "config.py"
REGISTRY = SCHEDULER / "registry.py"

PRIVATE_KEY_NAME = "OPENAI_API_KEY_PRIVATE"
PUBLIC_KEY_NAME = "OPENAI_API_KEY_PUBLIC"
BLOB_DELETE_METHODS = frozenset({"delete", "delete_prefix"})
LOG_KEY_HELPERS = frozenset({"LOG_PREFIX", "log_key", "job_log_key"})
RUNTIME_ONLY_PREFIXES = (f"{ROOT_NAME}.resolver", f"{ROOT_NAME}.code_pulse")
REGISTRY_TYPE_ONLY_MODULE = f"{ROOT_NAME}.code_pulse.ports"


@dataclass(frozen=True)
class Source:
    """One parsed module: its path, dotted name, tree and docstring constants."""

    path: Path
    module: str
    is_package: bool
    tree: ast.Module
    docstrings: frozenset[int]

    @property
    def rel(self) -> str:
        return self.path.relative_to(SCHEDULER).as_posix()

    @property
    def in_adapters_or_wiring(self) -> bool:
        parts = self.path.relative_to(SCHEDULER).parts
        return len(parts) > 1 and parts[0] in {"adapters", "wiring"}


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
    for path in sorted(SCHEDULER.rglob("*.py")):
        parts = list(path.relative_to(SRC_ROOT).with_suffix("").parts)
        is_package = parts[-1] == "__init__"
        if is_package:
            parts.pop()
        found.append(_parse(path, ".".join(parts), is_package, path.read_text(encoding="utf-8")))
    return found


def _snippet(text: str, name: str = "sample") -> Source:
    """Parse ``text`` as the scheduler module ``name`` (used to prove each rule can fail)."""
    return _parse(SCHEDULER / f"{name}.py", f"{ROOT_NAME}.scheduler.{name}", False, text)


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _walk(node: ast.AST, *, type_checking: bool) -> Iterator[ast.AST]:
    """Yield nodes; skip the body of ``if TYPE_CHECKING:`` unless ``type_checking`` is set."""
    yield node
    skip = not type_checking and isinstance(node, ast.If) and _is_type_checking(node.test)
    for child in ast.iter_child_nodes(node):
        if skip and isinstance(node, ast.If) and child in node.body:
            continue
        yield from _walk(child, type_checking=type_checking)


@dataclass(frozen=True)
class Text:
    """A string constant that is code, not a docstring."""

    value: str
    lineno: int


def _string_constants(src: Source) -> Iterator[Text]:
    for node in ast.walk(src.tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in src.docstrings
        ):
            yield Text(node.value, node.lineno)


def _module_string_names(src: Source) -> dict[str, str]:
    """Return module-level ``NAME = "text"`` and ``NAME: Final = "text"`` assignments."""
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


def _imported_modules(src: Source, *, type_checking: bool) -> list[tuple[str, int]]:
    """Return (dotted module, line) for every import, including literal dynamic imports."""
    constants = _module_string_names(src)
    found: list[tuple[str, int]] = []
    for node in _walk(src.tree, type_checking=type_checking):
        if isinstance(node, ast.Import):
            found.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = _resolve_from(src, node)
            if module is None:
                continue
            found.append((module, node.lineno))
            if module == ROOT_NAME:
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


def _under(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}


# --- rule: no openai, no model package ------------------------------------------------------


def _openai_or_model_offenders(src: Source) -> list[str]:
    forbidden = ("openai", f"{ROOT_NAME}.model")
    offenders = [
        f"{src.rel}:{line}: imports {module}"
        for module, line in _imported_modules(src, type_checking=True)
        if any(_under(module, prefix) for prefix in forbidden)
    ]
    offenders.extend(
        f"{src.rel}:{node.lineno}: names {node.value!r}"
        for node in _string_constants(src)
        if any(_under(node.value, prefix) for prefix in forbidden)
    )
    return offenders


def test_package_is_found() -> None:
    """Covers scheduler-events R4.6."""
    sources = _sources()
    assert SCHEDULER.is_dir()
    assert {s.rel for s in sources} >= {"cleanup.py", "config.py", "registry.py", "logs.py"}
    assert any(s.in_adapters_or_wiring for s in sources)


def test_scheduler_never_imports_openai_or_the_model_package() -> None:
    """Covers scheduler-events R4.6."""
    offenders = [line for src in _sources() for line in _openai_or_model_offenders(src)]
    assert offenders == []


def test_openai_rule_detects_violations() -> None:
    """Covers scheduler-events R4.6."""
    assert _openai_or_model_offenders(_snippet("import openai\n"))
    assert _openai_or_model_offenders(_snippet("from openai import OpenAI\n"))
    assert _openai_or_model_offenders(_snippet("from necromancer_worker.model import x\n"))
    assert _openai_or_model_offenders(_snippet("from necromancer_worker import model\n"))
    assert _openai_or_model_offenders(
        _snippet("import importlib\nimportlib.import_module('openai')\n")
    )
    assert _openai_or_model_offenders(_snippet("from ..model import x\n"))
    assert not _openai_or_model_offenders(_snippet("from necromancer_worker.core import db\n"))


# --- rule: achieved_level only in the run level writer ---------------------------------------


def _achieved_level_offenders(src: Source) -> list[str]:
    return [
        f"{src.rel}:{node.lineno}"
        for node in _string_constants(src)
        if "achieved_level" in node.value
    ]


def test_only_the_run_level_writer_names_achieved_level_in_sql() -> None:
    """Covers scheduler-events R16.9."""
    offenders = [
        line
        for src in _sources()
        if src.path != RUN_LEVEL_WRITER
        for line in _achieved_level_offenders(src)
    ]
    assert offenders == []
    writer = next(s for s in _sources() if s.path == RUN_LEVEL_WRITER)
    assert _achieved_level_offenders(writer)


def test_achieved_level_rule_detects_violations() -> None:
    """Covers scheduler-events R16.9."""
    assert _achieved_level_offenders(_snippet("Q = 'UPDATE runs SET achieved_level = 1'\n"))
    assert _achieved_level_offenders(_snippet("Q = f'SELECT achieved_level FROM {t}'\n"))
    assert not _achieved_level_offenders(_snippet('"""achieved_level in a docstring."""\n'))


# --- rule: only cleanup.py deletes keys under logs/ ------------------------------------------


def _mentions_logs(node: ast.AST) -> bool:
    for child in ast.walk(node):
        text = child.value if isinstance(child, ast.Constant) else None
        if isinstance(text, str) and (text == "logs" or text.startswith("logs/")):
            return True
        name = child.id if isinstance(child, ast.Name) else None
        attr = child.attr if isinstance(child, ast.Attribute) else None
        if name in LOG_KEY_HELPERS or attr in LOG_KEY_HELPERS:
            return True
    return False


def _log_deletion_offenders(src: Source) -> list[str]:
    offenders: list[str] = []
    for node in ast.walk(src.tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in BLOB_DELETE_METHODS and any(
            _mentions_logs(arg) for arg in [*node.args, *(kw.value for kw in node.keywords)]
        ):
            offenders.append(f"{src.rel}:{node.lineno}: {name} on a logs/ key")
    return offenders


def _logs_prefix_offenders(src: Source) -> list[str]:
    """Return string constants naming the logs/ prefix in a module that may not."""
    return [
        f"{src.rel}:{node.lineno}: {node.value[:40]!r}"
        for node in _string_constants(src)
        if node.value == "logs" or node.value.startswith("logs/")
    ]


def test_only_cleanup_deletes_keys_under_logs() -> None:
    """Covers scheduler-events R21.4."""
    offenders: list[str] = []
    for src in _sources():
        if src.path == CLEANUP:
            continue
        offenders.extend(_log_deletion_offenders(src))
        if src.path != LOGS:
            offenders.extend(_logs_prefix_offenders(src))
        else:
            offenders.extend(
                f"{src.rel}:{n.lineno}: logs module deletes"
                for n in ast.walk(src.tree)
                if isinstance(n, ast.Attribute) and n.attr in BLOB_DELETE_METHODS
            )
    assert offenders == []
    cleanup = next(s for s in _sources() if s.path == CLEANUP)
    assert any(
        isinstance(n, ast.Attribute) and n.attr in BLOB_DELETE_METHODS
        for n in ast.walk(cleanup.tree)
    )
    assert any(node.value.startswith("logs/") for node in _string_constants(cleanup))


def test_logs_deletion_rule_detects_violations() -> None:
    """Covers scheduler-events R21.4."""
    assert _log_deletion_offenders(_snippet("blobs.delete_prefix(f'logs/{run}/')\n"))
    assert _log_deletion_offenders(_snippet("blobs.delete(log_key(run, 'x'))\n"))
    assert _log_deletion_offenders(_snippet("blobs.delete_prefix(prefix=LOG_PREFIX)\n"))
    assert not _log_deletion_offenders(_snippet("blobs.delete_prefix(f'intake/{i}/code/')\n"))
    assert _logs_prefix_offenders(_snippet("K = 'logs/x'\n"))


# --- rule: resolver and code_pulse only below adapters and wiring ----------------------------


def _runtime_module_offenders(src: Source) -> list[str]:
    """Return imports of resolver or code_pulse that are not allowed in ``src``."""
    if src.in_adapters_or_wiring:
        return []
    runtime = _imported_modules(src, type_checking=False)
    offenders = [
        f"{src.rel}:{line}: runtime import of {module}"
        for module, line in runtime
        if any(_under(module, prefix) for prefix in RUNTIME_ONLY_PREFIXES)
    ]
    offenders.extend(
        f"{src.rel}:{line}: type-only import of {module}"
        for module, line in _imported_modules(src, type_checking=True)
        if any(_under(module, prefix) for prefix in RUNTIME_ONLY_PREFIXES)
        and (module, line) not in runtime
        and not (src.path == REGISTRY and module == REGISTRY_TYPE_ONLY_MODULE)
    )
    offenders.extend(
        f"{src.rel}:{node.lineno}: names {node.value!r}"
        for node in _string_constants(src)
        if any(_under(node.value, prefix) for prefix in RUNTIME_ONLY_PREFIXES)
    )
    return offenders


def test_only_adapters_and_wiring_import_resolver_or_code_pulse() -> None:
    """Covers scheduler-events R4.6."""
    offenders = [line for src in _sources() for line in _runtime_module_offenders(src)]
    assert offenders == []


def test_registry_names_code_pulse_ports_only_under_type_checking() -> None:
    """Covers scheduler-events R4.6."""
    registry = next(s for s in _sources() if s.path == REGISTRY)
    runtime = [m for m, _ in _imported_modules(registry, type_checking=False)]
    assert not any(any(_under(m, p) for p in RUNTIME_ONLY_PREFIXES) for m in runtime)
    declared = [m for m, _ in _imported_modules(registry, type_checking=True)]
    code_pulse = [m for m in declared if _under(m, f"{ROOT_NAME}.code_pulse")]
    assert set(code_pulse) <= {REGISTRY_TYPE_ONLY_MODULE}


def test_adapters_and_wiring_do_use_the_other_specs() -> None:
    """Covers scheduler-events R4.6."""
    used = {
        src.rel
        for src in _sources()
        if src.in_adapters_or_wiring
        and any(
            any(_under(m, p) for p in RUNTIME_ONLY_PREFIXES)
            for m, _ in _imported_modules(src, type_checking=False)
        )
    }
    assert {"wiring/resolver.py", "wiring/code_pulse.py"} <= used


def test_resolver_rule_detects_violations() -> None:
    """Covers scheduler-events R4.6."""
    assert _runtime_module_offenders(_snippet("from necromancer_worker.resolver import x\n"))
    assert _runtime_module_offenders(_snippet("from necromancer_worker import code_pulse\n"))
    assert _runtime_module_offenders(_snippet("from ..code_pulse.ports import P\n"))
    assert _runtime_module_offenders(
        _snippet("import importlib\nimportlib.import_module('necromancer_worker.resolver.x')\n")
    )
    type_only = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from necromancer_worker.code_pulse.ports import x\n"
    )
    assert _runtime_module_offenders(_snippet(type_only))  # only registry.py may do this
    assert not _runtime_module_offenders(_snippet(type_only, name="registry"))
    assert _runtime_module_offenders(
        _snippet(
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n    from necromancer_worker.resolver import x\n",
            name="registry",
        )
    )
    assert not _runtime_module_offenders(_snippet("from necromancer_worker.core import db\n"))


# --- rule: no necromancer_mcp ----------------------------------------------------------------


def _mcp_offenders(src: Source) -> list[str]:
    offenders = [
        f"{src.rel}:{line}: imports {module}"
        for module, line in _imported_modules(src, type_checking=True)
        if _under(module, "necromancer_mcp")
    ]
    offenders.extend(
        f"{src.rel}:{node.lineno}: names {node.value!r}"
        for node in _string_constants(src)
        if "necromancer_mcp" in node.value
    )
    return offenders


def test_no_scheduler_module_imports_necromancer_mcp() -> None:
    """Covers scheduler-events R4.6."""
    offenders = [line for src in _sources() for line in _mcp_offenders(src)]
    assert offenders == []


def test_mcp_rule_detects_violations() -> None:
    """Covers scheduler-events R4.6."""
    assert _mcp_offenders(_snippet("import necromancer_mcp\n"))
    assert _mcp_offenders(_snippet("from necromancer_mcp.resolver import x\n"))
    assert _mcp_offenders(
        _snippet("import importlib\nimportlib.import_module('necromancer_mcp')\n")
    )
    assert not _mcp_offenders(_snippet("from necromancer_worker.mcp_sources import x\n"))


# --- rule: the OpenAI keys ---------------------------------------------------------------------


def _key_string_offenders(src: Source) -> list[str]:
    """Strings naming an OPENAI_API_KEY variable; only config.py may name the private one."""
    offenders: list[str] = []
    for node in _string_constants(src):
        text = node.value
        if PUBLIC_KEY_NAME in text:
            offenders.append(f"{src.rel}:{node.lineno}: reads {PUBLIC_KEY_NAME}")
        elif "OPENAI_API_KEY" in text and not (src.path == CONFIG and text == PRIVATE_KEY_NAME):
            offenders.append(f"{src.rel}:{node.lineno}: names {text[:40]!r}")
    return offenders


def _private_key_value_offenders(src: Source) -> list[str]:
    """Check that ``PRIVATE_KEY_VARIABLE`` is only used to test emptiness inside config.py."""
    offenders: list[str] = []
    parents = _parents(src.tree)

    def enclosing_function(node: ast.AST) -> ast.FunctionDef | None:
        current: ast.AST | None = parents.get(node)
        while current is not None:
            if isinstance(current, ast.FunctionDef):
                return current
            current = parents.get(current)
        return None

    for node in ast.walk(src.tree):
        if isinstance(node, ast.ImportFrom) and any(
            alias.name == "PRIVATE_KEY_VARIABLE" for alias in node.names
        ):
            offenders.append(f"{src.rel}:{node.lineno}: imports PRIVATE_KEY_VARIABLE")
        if isinstance(node, ast.Name) and node.id == "PRIVATE_KEY_VARIABLE":
            if isinstance(node.ctx, ast.Store):
                continue
            func = enclosing_function(node)
            if func is None or func.name != "_private_key_configured":
                offenders.append(
                    f"{src.rel}:{node.lineno}: PRIVATE_KEY_VARIABLE read outside the test"
                )
    if src.path != CONFIG:
        return offenders
    for func in (n for n in ast.walk(src.tree) if isinstance(n, ast.FunctionDef)):
        if func.name != "_private_key_configured":
            continue
        for node in ast.walk(func):
            if isinstance(node, ast.Name) and node.id == "value" and isinstance(node.ctx, ast.Load):
                parent = parents.get(node)
                emptiness_test = isinstance(parent, ast.Compare) or (
                    isinstance(parent, ast.Attribute) and parent.attr == "strip"
                )
                if not emptiness_test:
                    offenders.append(f"{src.rel}:{node.lineno}: key value used beyond emptiness")
        for node in ast.walk(func):
            if isinstance(node, ast.Return) and not (
                isinstance(node.value, ast.Constant | ast.BoolOp | ast.Compare)
            ):
                offenders.append(f"{src.rel}:{node.lineno}: returns more than a bool test")
    return offenders


def test_no_module_reads_the_public_key_or_the_private_key_value() -> None:
    """Covers scheduler-events R4.6."""
    sources = _sources()
    offenders = [
        line
        for src in sources
        for line in (*_key_string_offenders(src), *_private_key_value_offenders(src))
    ]
    assert offenders == []
    config = next(s for s in sources if s.path == CONFIG)
    assert any(n.value == PRIVATE_KEY_NAME for n in _string_constants(config))
    assert any(
        isinstance(n, ast.FunctionDef) and n.name == "_private_key_configured"
        for n in ast.walk(config.tree)
    )


def test_key_rules_detect_violations() -> None:
    """Covers scheduler-events R4.6."""
    assert _key_string_offenders(_snippet("K = 'OPENAI_API_KEY_PUBLIC'\n"))
    assert _key_string_offenders(_snippet("K = 'OPENAI_API_KEY_PRIVATE'\n"))
    assert _key_string_offenders(_snippet("K = 'OPENAI_API_KEY'\n"))
    assert not _key_string_offenders(_snippet('"""Mentions OPENAI_API_KEY_PRIVATE."""\n'))
    leak = "def other(env):\n    return env.get(PRIVATE_KEY_VARIABLE)\n"
    assert _private_key_value_offenders(_snippet(leak))
    assert _private_key_value_offenders(_snippet("from x import PRIVATE_KEY_VARIABLE\n"))
    assert not _private_key_value_offenders(_snippet("PRIVATE_KEY_VARIABLE = 'x'\n"))
