"""Static AST boundary tests for the link-pulse package.

Covers link-pulse R11.1 (no model adapter or LLM provider SDK imports) and R11.2 (deterministic
classification without reading or comparing response page text), plus the package import boundaries
from design.md ("Overview" and "Testing strategy").

Every test parses ``services/worker/src/necromancer_worker/link_pulse`` with ``ast``; nothing in
the package is imported or executed. Docstrings are excluded when scanning string constants.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
ROOT_PACKAGE = "necromancer_worker"
LINK_PULSE_DIR = SRC_ROOT / ROOT_PACKAGE / "link_pulse"

BODY_READ_ATTRS = frozenset(
    {
        "text",
        "content",
        "json",
        "iter_text",
        "iter_bytes",
        "iter_raw",
        "iter_lines",
        "read",
        "aread",
    }
)
PROBE_ALLOWED_BODY_ATTRS = frozenset({"iter_raw"})
FIGSHARE_ALLOWED_BODY_ATTRS = frozenset({"json"})
CLEANUP_ALLOWED_SCHEDULER_MODULE = f"{ROOT_PACKAGE}.scheduler.registry"
CLEANUP_ALLOWED_SCHEDULER_NAMES = frozenset({"CleanupResult", "CleanupTarget"})


@dataclass(frozen=True)
class Source:
    """One parsed module of ``link_pulse`` with its path, dotted name and docstring node IDs."""

    path: Path
    module: str
    is_package: bool
    tree: ast.Module
    docstrings: frozenset[int]

    @property
    def rel(self) -> str:
        return self.path.relative_to(LINK_PULSE_DIR).as_posix()


@dataclass(frozen=True)
class ImportRef:
    """One static or dynamic import observed in a module."""

    module: str
    names: tuple[str, ...]
    lineno: int
    type_checking_only: bool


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
    for path in sorted(LINK_PULSE_DIR.rglob("*.py")):
        parts = list(path.relative_to(SRC_ROOT).with_suffix("").parts)
        is_package = parts[-1] == "__init__"
        if is_package:
            parts.pop()
        found.append(_parse(path, ".".join(parts), is_package, path.read_text(encoding="utf-8")))
    return found


def _snippet(text: str, rel: str = "sample.py") -> Source:
    """Parse ``text`` as a synthetic module inside ``link_pulse`` to test rule detection."""
    stem = rel.removesuffix(".py").replace("/", ".")
    is_pkg = rel.endswith("__init__.py")
    module = f"{ROOT_PACKAGE}.link_pulse" if is_pkg else f"{ROOT_PACKAGE}.link_pulse.{stem}"
    return _parse(LINK_PULSE_DIR / rel, module, is_pkg, text)


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _walk_with_tc(node: ast.AST, in_tc: bool = False) -> Iterator[tuple[ast.AST, bool]]:
    yield node, in_tc
    if isinstance(node, ast.If) and _is_type_checking(node.test):
        yield from _walk_with_tc(node.test, in_tc)
        for stmt in node.body:
            yield from _walk_with_tc(stmt, True)
        for stmt in node.orelse:
            yield from _walk_with_tc(stmt, in_tc)
        return
    for child in ast.iter_child_nodes(node):
        yield from _walk_with_tc(child, in_tc)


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


def _imports(src: Source) -> list[ImportRef]:
    """Return every static and literal dynamic import in ``src``."""
    constants = _module_string_names(src)
    found: list[ImportRef] = []
    for node, in_tc in _walk_with_tc(src.tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(ImportRef(alias.name, (), node.lineno, in_tc))
        elif isinstance(node, ast.ImportFrom):
            module = _resolve_from(src, node)
            if module is None:
                continue
            imported = tuple(alias.name for alias in node.names)
            found.append(ImportRef(module, imported, node.lineno, in_tc))
            if module == ROOT_PACKAGE:
                for alias in node.names:
                    found.append(ImportRef(f"{module}.{alias.name}", (), node.lineno, in_tc))
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name not in {"import_module", "__import__"}:
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append(ImportRef(arg.value, (), node.lineno, in_tc))
            elif isinstance(arg, ast.Name) and arg.id in constants:
                found.append(ImportRef(constants[arg.id], (), node.lineno, in_tc))
    return found


def _string_constants(src: Source) -> Iterator[tuple[str, int]]:
    for node in ast.walk(src.tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in src.docstrings
        ):
            yield node.value, node.lineno


def _under(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}


# --- Rule 1: No openai or necromancer_worker.model (R11.1) ----------------------------------


def _model_offenders(src: Source) -> list[str]:
    forbidden = ("openai", f"{ROOT_PACKAGE}.model")
    offenders = [
        f"{src.rel}:{ref.lineno}: imports {ref.module}"
        for ref in _imports(src)
        if any(_under(ref.module, prefix) for prefix in forbidden)
    ]
    offenders.extend(
        f"{src.rel}:{lineno}: names {text!r}"
        for text, lineno in _string_constants(src)
        if any(_under(text, prefix) for prefix in forbidden)
    )
    return offenders


def test_package_is_complete() -> None:
    """Covers link-pulse R11.1. The link-pulse package and its key modules are present."""
    sources = _sources()
    assert LINK_PULSE_DIR.is_dir()
    names = {src.rel for src in sources}
    assert {
        "probe.py",
        "figshare.py",
        "mcp_adapter.py",
        "code_pulse_port.py",
        "cleanup.py",
        "wiring.py",
        "__main__.py",
    } <= names


def test_no_module_imports_openai_or_model() -> None:
    """Covers link-pulse R11.1. No link-pulse module imports openai or necromancer_worker.model."""
    offenders = [line for src in _sources() for line in _model_offenders(src)]
    assert offenders == []


def test_model_rule_detects_violations() -> None:
    """Covers link-pulse R11.1. The model-ban rule catches static, relative and dynamic imports."""
    assert _model_offenders(_snippet("import openai\n"))
    assert _model_offenders(_snippet("from openai import OpenAI\n"))
    assert _model_offenders(_snippet("from necromancer_worker.model import adapter\n"))
    assert _model_offenders(_snippet("from necromancer_worker import model\n"))
    assert _model_offenders(_snippet("from ..model import keys\n"))
    assert _model_offenders(_snippet("import importlib\nimportlib.import_module('openai')\n"))
    assert not _model_offenders(_snippet("from necromancer_worker.core import http\n"))


# --- Rule 2: Only mcp_adapter.py imports necromancer_mcp ------------------------------------


def _mcp_offenders(src: Source) -> list[str]:
    if src.rel == "mcp_adapter.py":
        return []
    return [
        f"{src.rel}:{ref.lineno}: imports {ref.module}"
        for ref in _imports(src)
        if _under(ref.module, "necromancer_mcp")
    ]


def test_only_mcp_adapter_imports_necromancer_mcp() -> None:
    """Covers link-pulse R11.1. Only mcp_adapter.py imports necromancer_mcp."""
    sources = _sources()
    offenders = [line for src in sources for line in _mcp_offenders(src)]
    assert offenders == []
    adapter = next(src for src in sources if src.rel == "mcp_adapter.py")
    assert any(_under(ref.module, "necromancer_mcp") for ref in _imports(adapter))


def test_mcp_rule_detects_violations() -> None:
    """Covers link-pulse R11.1. Non-adapter imports of necromancer_mcp are caught."""
    assert _mcp_offenders(_snippet("import necromancer_mcp\n", "recovery.py"))
    assert _mcp_offenders(
        _snippet("from necromancer_mcp.wayback import WaybackClient\n", "wiring.py")
    )
    assert not _mcp_offenders(_snippet("import necromancer_mcp\n", "mcp_adapter.py"))


# --- Rule 3: Only code_pulse_port.py imports code_pulse (wiring.py type-only) ---------------


def _code_pulse_offenders(src: Source) -> list[str]:
    if src.rel == "code_pulse_port.py":
        return []
    offenders: list[str] = []
    for ref in _imports(src):
        if not _under(ref.module, f"{ROOT_PACKAGE}.code_pulse"):
            continue
        if src.rel == "wiring.py" and ref.type_checking_only:
            continue
        offenders.append(f"{src.rel}:{ref.lineno}: imports {ref.module}")
    return offenders


def test_only_code_pulse_port_imports_code_pulse() -> None:
    """Covers link-pulse R11.1. Only code_pulse_port.py imports code_pulse (wiring type-only)."""
    sources = _sources()
    offenders = [line for src in sources for line in _code_pulse_offenders(src)]
    assert offenders == []
    port = next(src for src in sources if src.rel == "code_pulse_port.py")
    assert any(_under(ref.module, f"{ROOT_PACKAGE}.code_pulse") for ref in _imports(port))


def test_code_pulse_rule_detects_violations() -> None:
    """Covers link-pulse R11.1. Runtime code_pulse imports outside code_pulse_port.py fail."""
    assert _code_pulse_offenders(
        _snippet("from necromancer_worker.code_pulse.types import Artifact\n", "checker.py")
    )
    assert _code_pulse_offenders(
        _snippet("from necromancer_worker.code_pulse.ports import LinkChecker\n", "wiring.py")
    )
    assert _code_pulse_offenders(_snippet("from ..code_pulse import ports\n", "stage.py"))
    wiring_type_only = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from necromancer_worker.code_pulse.ports import LinkChecker\n"
    )
    assert not _code_pulse_offenders(_snippet(wiring_type_only, "wiring.py"))
    assert _code_pulse_offenders(_snippet(wiring_type_only, "stage.py"))


# --- Rule 4: Only wiring.py imports scheduler or mcp_sources --------------------------------
# Note: cleanup.py imports only CleanupResult and CleanupTarget from scheduler.registry as
# required by tasks.md step 24 and design.md "Cleanup" so make_participant satisfies CleanupFn.


def _scheduler_and_mcp_sources_offenders(src: Source) -> list[str]:
    if src.rel == "wiring.py":
        return []
    offenders: list[str] = []
    for ref in _imports(src):
        if _under(ref.module, f"{ROOT_PACKAGE}.mcp_sources"):
            offenders.append(f"{src.rel}:{ref.lineno}: imports {ref.module}")
            continue
        if _under(ref.module, f"{ROOT_PACKAGE}.scheduler"):
            allowed_cleanup_types = (
                src.rel == "cleanup.py"
                and ref.module == CLEANUP_ALLOWED_SCHEDULER_MODULE
                and bool(ref.names)
                and set(ref.names) <= CLEANUP_ALLOWED_SCHEDULER_NAMES
            )
            if not allowed_cleanup_types:
                offenders.append(f"{src.rel}:{ref.lineno}: imports {ref.module}")
    return offenders


def test_only_wiring_imports_scheduler_or_mcp_sources() -> None:
    """Covers link-pulse R11.1. Only wiring.py imports scheduler/mcp_sources (cleanup types ok)."""
    sources = _sources()
    offenders = [line for src in sources for line in _scheduler_and_mcp_sources_offenders(src)]
    assert offenders == []
    wiring_src = next(src for src in sources if src.rel == "wiring.py")
    wiring_imports = _imports(wiring_src)
    assert any(_under(ref.module, f"{ROOT_PACKAGE}.scheduler") for ref in wiring_imports)
    assert any(_under(ref.module, f"{ROOT_PACKAGE}.mcp_sources") for ref in wiring_imports)


def test_scheduler_and_mcp_sources_rule_detects_violations() -> None:
    """Covers link-pulse R11.1. Disallowed scheduler and mcp_sources imports are flagged."""
    assert _scheduler_and_mcp_sources_offenders(
        _snippet("from necromancer_worker.mcp_sources import client_from_env\n", "recovery.py")
    )
    assert _scheduler_and_mcp_sources_offenders(
        _snippet("from necromancer_worker.scheduler.registry import Registry\n", "adapters.py")
    )
    assert _scheduler_and_mcp_sources_offenders(
        _snippet("from necromancer_worker.scheduler.registry import Registry\n", "cleanup.py")
    )
    assert _scheduler_and_mcp_sources_offenders(
        _snippet("from necromancer_worker.scheduler.cleanup import run_phase\n", "cleanup.py")
    )
    assert not _scheduler_and_mcp_sources_offenders(
        _snippet(
            "from necromancer_worker.scheduler.registry import CleanupResult, CleanupTarget\n",
            "cleanup.py",
        )
    )
    assert not _scheduler_and_mcp_sources_offenders(
        _snippet("from necromancer_worker.mcp_sources import client_from_env\n", "wiring.py")
    )


# --- Rule 5: Response bodies read only in probe.py and figshare.py, never compared with words


def _probe_chunk_offenders(src: Source) -> list[str]:
    """Verify every ``iter_raw`` loop in ``probe.py`` only counts bytes, never inspects text."""
    offenders: list[str] = []
    parents = _parents(src.tree)
    for node in ast.walk(src.tree):
        if not isinstance(node, ast.For):
            continue
        if not (
            isinstance(node.iter, ast.Call)
            and isinstance(node.iter.func, ast.Attribute)
            and node.iter.func.attr == "iter_raw"
        ):
            continue
        if not isinstance(node.target, ast.Name):
            offenders.append(f"{src.rel}:{node.lineno}: non-name target on iter_raw loop")
            continue
        chunk_var = node.target.id
        for stmt in node.body:
            for inner in ast.walk(stmt):
                if (
                    isinstance(inner, ast.Name)
                    and inner.id == chunk_var
                    and isinstance(inner.ctx, ast.Load)
                ):
                    parent = parents.get(inner)
                    is_len_call = (
                        isinstance(parent, ast.Call)
                        and isinstance(parent.func, ast.Name)
                        and parent.func.id == "len"
                        and parent.args == [inner]
                        and not parent.keywords
                    )
                    if not is_len_call:
                        offenders.append(
                            f"{src.rel}:{inner.lineno}: iter_raw chunk used beyond len()"
                        )
    return offenders


def _body_read_offenders(src: Source) -> list[str]:
    if src.rel == "probe.py":
        allowed = PROBE_ALLOWED_BODY_ATTRS
    elif src.rel == "figshare.py":
        allowed = FIGSHARE_ALLOWED_BODY_ATTRS
    else:
        allowed = frozenset()

    offenders: list[str] = []
    for node in ast.walk(src.tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in BODY_READ_ATTRS
            and node.attr not in allowed
        ):
            offenders.append(f"{src.rel}:{node.lineno}: reads response.{node.attr}")
    if src.rel == "probe.py":
        offenders.extend(_probe_chunk_offenders(src))
    return offenders


def test_response_bodies_read_only_in_probe_and_figshare_without_word_checks() -> None:
    """Covers link-pulse R11.2. Bodies are read only in probe.py/figshare.py, never word-matched."""
    sources = _sources()
    offenders = [line for src in sources for line in _body_read_offenders(src)]
    assert offenders == []

    probe_src = next(src for src in sources if src.rel == "probe.py")
    assert any(
        isinstance(n, ast.Attribute) and n.attr == "iter_raw" for n in ast.walk(probe_src.tree)
    )
    figshare_src = next(src for src in sources if src.rel == "figshare.py")
    assert any(
        isinstance(n, ast.Attribute) and n.attr == "json" for n in ast.walk(figshare_src.tree)
    )


def test_body_read_rule_detects_violations() -> None:
    """Covers link-pulse R11.2. Reading page text or comparing body chunks with words is caught."""
    assert _body_read_offenders(_snippet("body = response.text\n", "special.py"))
    assert _body_read_offenders(_snippet("raw = response.content\n", "classify.py"))
    assert _body_read_offenders(_snippet("if 'not found' in response.text: pass\n", "probe.py"))
    assert _body_read_offenders(_snippet("html = response.text\n", "figshare.py"))
    assert _body_read_offenders(
        _snippet(
            "def f(resp):\n"
            "    for chunk in resp.iter_raw():\n"
            "        if b'not found' in chunk:\n"
            "            return True\n",
            "probe.py",
        )
    )
    assert _body_read_offenders(
        _snippet(
            "def f(resp):\n    for chunk in resp.iter_raw():\n        chunk.decode('utf-8')\n",
            "probe.py",
        )
    )
    assert not _body_read_offenders(
        _snippet(
            "def f(resp):\n"
            "    total = 0\n"
            "    for chunk in resp.iter_raw():\n"
            "        total += len(chunk)\n",
            "probe.py",
        )
    )
    assert not _body_read_offenders(_snippet("data = response.json()\n", "figshare.py"))
