"""Import boundary scan over the necromancer_worker source tree."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = "necromancer_worker"
SRC = Path(__file__).resolve().parent.parent / "src" / PACKAGE


def _module_name(root: Path, path: Path) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports(tree: ast.AST) -> list[str]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
            if node.module == PACKAGE:
                names.extend(f"{PACKAGE}.{alias.name}" for alias in node.names)
    return names


def _under(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def scan(root: Path) -> list[str]:
    """Return one message per boundary violation found under `root` (the package directory)."""
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        module = _module_name(root, path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for name in _imports(tree):
            top = name.split(".")[0]
            if _under(module, "core") and _under(name, PACKAGE):
                sub = name.split(".")[1:2]
                if sub and sub[0] != "core":
                    violations.append(f"{module}: core imports {name}")
            if _under(module, "repair") and _under(name, f"{PACKAGE}.verifier"):
                violations.append(f"{module}: repair imports {name}")
            if top == "openai" and not _under(module, "model"):
                violations.append(f"{module}: imports openai outside model")
            if top == "docker" and not _under(module, "code_pulse.sandbox"):
                violations.append(f"{module}: imports docker outside code_pulse.sandbox")
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "print"
            ):
                violations.append(f"{module}: calls print")
    return violations


def test_source_tree_respects_boundaries() -> None:
    """Covers worker-foundation R12."""
    assert scan(SRC) == []


def test_scan_detects_violations(tmp_path: Path) -> None:
    """Covers worker-foundation R12."""
    root = tmp_path / PACKAGE
    for sub in ("core", "repair", "verifier", "model", "reports"):
        (root / sub).mkdir(parents=True)
        (root / sub / "__init__.py").write_text("", encoding="utf-8")
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "core" / "bad.py").write_text(f"from {PACKAGE}.verifier import x\n", encoding="utf-8")
    (root / "repair" / "bad.py").write_text(f"import {PACKAGE}.verifier.claims\n", encoding="utf-8")
    (root / "reports" / "bad.py").write_text(
        "import openai\nimport docker\nprint('x')\n", encoding="utf-8"
    )
    (root / "model" / "ok.py").write_text("import openai\n", encoding="utf-8")
    found = scan(root)
    assert any("core imports" in v for v in found)
    assert any("repair imports" in v for v in found)
    assert any("openai outside model" in v for v in found)
    assert any("docker outside" in v for v in found)
    assert any("calls print" in v for v in found)
    assert not any(v.startswith("model") for v in found)
