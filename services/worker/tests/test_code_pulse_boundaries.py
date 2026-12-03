"""Static boundary tests for the code_pulse package (design.md, Test strategy)."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "necromancer_worker"
CODE_PULSE = PACKAGE_ROOT / "code_pulse"
SANDBOX = CODE_PULSE / "sandbox"
ROOT_NAME = "necromancer_worker"

FORBIDDEN_NAMES = ("GateEngine", "NECRO_GATE_URL")
DOCKER_ENDPOINT_MARKERS = ("/containers", "docker.sock", "/_ping", "/var/run/docker")
FORBIDDEN_FIELDS = frozenset(
    {
        "claim",
        "claims",
        "claim_value",
        "claim_values",
        "value",
        "values",
        "unit",
        "units",
        "tolerance",
        "target_value",
        "expected_value",
    }
)
GIT_WRITE_MARKERS = ("push", "set-url", "pushurl", "remote")


def _modules() -> Iterator[tuple[Path, ast.Module]]:
    for path in sorted(CODE_PULSE.rglob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _is_sandbox(path: Path) -> bool:
    return SANDBOX in path.parents


def _strings(tree: ast.AST) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


def _imported_modules(tree: ast.AST) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "import_module"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            yield node.args[0].value


def _is_dataclass(node: ast.ClassDef) -> bool:
    for deco in node.decorator_list:
        target = deco.func if isinstance(deco, ast.Call) else deco
        name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
        if name == "dataclass":
            return True
    return False


def _dataclass_fields(node: ast.ClassDef) -> list[str]:
    return [
        stmt.target.id
        for stmt in node.body
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
    ]


def test_package_is_found() -> None:
    """Covers code-pulse R12.1."""
    assert CODE_PULSE.is_dir()
    assert SANDBOX.is_dir()
    assert any(True for _ in _modules())


def test_only_sandbox_modules_name_the_gate_or_docker_endpoints() -> None:
    """Covers code-pulse R12.1."""
    offenders: list[str] = []
    for path, tree in _modules():
        if _is_sandbox(path):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
                offenders.append(f"{path.name}: name {node.id}")
            elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_NAMES:
                offenders.append(f"{path.name}: attribute {node.attr}")
            elif isinstance(node, ast.alias) and node.name in FORBIDDEN_NAMES:
                offenders.append(f"{path.name}: import {node.name}")
        for text in _strings(tree):
            if any(name in text for name in FORBIDDEN_NAMES):
                offenders.append(f"{path.name}: string {text[:40]!r}")
            if any(marker in text for marker in DOCKER_ENDPOINT_MARKERS):
                offenders.append(f"{path.name}: docker endpoint {text[:40]!r}")
    assert offenders == []


def test_code_pulse_imports_only_core_from_other_subpackages() -> None:
    """Covers code-pulse R12.1."""
    allowed_prefixes = (f"{ROOT_NAME}.code_pulse", f"{ROOT_NAME}.core")
    offenders: list[str] = []
    for path, tree in _modules():
        for module in _imported_modules(tree):
            if module == ROOT_NAME:
                continue
            if module.startswith(f"{ROOT_NAME}.") and not any(
                module == p or module.startswith(p + ".") for p in allowed_prefixes
            ):
                offenders.append(f"{path.name}: {module}")
    assert offenders == []


def test_no_dataclass_carries_claim_value_unit_or_tolerance() -> None:
    """Covers code-pulse R16.4."""
    offenders: list[str] = []
    seen = 0
    for path, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and _is_dataclass(node):
                seen += 1
                for name in _dataclass_fields(node):
                    if name.lower() in FORBIDDEN_FIELDS or "tolerance" in name.lower():
                        offenders.append(f"{path.name}:{node.name}.{name}")
    assert seen > 0
    assert offenders == []


def test_critical_cells_carries_identifiers_only() -> None:
    """Covers code-pulse R16.4."""
    from necromancer_worker.code_pulse.ports import CriticalCells

    assert set(CriticalCells.__dataclass_fields__) == {"cell_ids", "no_mapped_claims"}


def test_snapshot_code_never_configures_a_git_remote_for_writing() -> None:
    """Covers code-pulse R1.6."""
    offenders: list[str] = []
    for path, tree in _modules():
        if path.name not in {"snapshot.py", "notebook_links.py", "revision.py"}:
            continue
        for text in _strings(tree):
            lowered = text.lower()
            if any(marker in lowered.split() or marker == lowered for marker in GIT_WRITE_MARKERS):
                offenders.append(f"{path.name}: {text[:40]!r}")
            if "git push" in lowered or "remote add" in lowered or "remote set-url" in lowered:
                offenders.append(f"{path.name}: {text[:40]!r}")
    assert offenders == []
