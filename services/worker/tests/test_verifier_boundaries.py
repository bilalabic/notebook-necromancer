"""Static boundary tests for the verifier package and CLI fixture smoke tests."""

from __future__ import annotations

import ast
import base64
import json
import os
import subprocess
import sys
import tomllib
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from necromancer_worker.verifier.__main__ import main

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "necromancer_worker"
VERIFIER = PACKAGE_ROOT / "verifier"
REPAIR = PACKAGE_ROOT / "repair"
SUPABASE_CONFIG = REPO_ROOT / "supabase" / "config.toml"

ROOT_NAME = "necromancer_worker"
ADAPTER_ONLY_MODULES = frozenset({"adapters.py", "wiring.py"})
RESTRICTED_PACKAGES = (
    f"{ROOT_NAME}.model",
    f"{ROOT_NAME}.scheduler",
    f"{ROOT_NAME}.code_pulse",
)


def _python_modules(directory: Path) -> Iterator[tuple[Path, ast.Module]]:
    if not directory.is_dir():
        return
    for path in sorted(directory.rglob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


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


def _matches_prefix(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


# -- static import boundaries ------------------------------------------------------------------


def test_no_verifier_module_imports_repair_or_openai() -> None:
    """Covers verifier R14.3, R16: no verifier module imports repair or the openai SDK."""
    modules = list(_python_modules(VERIFIER))
    assert modules
    offenders: list[str] = []
    for path, tree in modules:
        for imported in _imported_modules(tree):
            if _matches_prefix(imported, f"{ROOT_NAME}.repair") or _matches_prefix(
                imported, "openai"
            ):
                offenders.append(f"{path.name}: {imported}")
    assert offenders == []


def test_only_adapters_and_wiring_import_model_scheduler_or_code_pulse() -> None:
    """Covers verifier R14.3: other-spec imports are confined strictly to adapters and wiring."""
    offenders: list[str] = []
    allowed_core = (f"{ROOT_NAME}.core", f"{ROOT_NAME}.verifier")
    for path, tree in _python_modules(VERIFIER):
        for imported in _imported_modules(tree):
            if imported == ROOT_NAME or not imported.startswith(f"{ROOT_NAME}."):
                continue
            if any(_matches_prefix(imported, prefix) for prefix in allowed_core):
                continue
            if path.name in ADAPTER_ONLY_MODULES and any(
                _matches_prefix(imported, prefix) for prefix in RESTRICTED_PACKAGES
            ):
                continue
            offenders.append(f"{path.name}: {imported}")
    assert offenders == []


def test_no_repair_module_imports_verifier() -> None:
    """Covers verifier R14.3: no module under repair imports any verifier module."""
    modules = list(_python_modules(REPAIR))
    if not modules:
        pytest.skip("repair package has no modules on this branch")
    offenders: list[str] = []
    for path, tree in modules:
        for imported in _imported_modules(tree):
            if _matches_prefix(imported, f"{ROOT_NAME}.verifier"):
                offenders.append(f"{path.name}: {imported}")
    assert offenders == []


def test_verifier_private_absent_from_supabase_api_schemas() -> None:
    """Covers verifier R17.5: verifier_private is absent from supabase/config.toml api schemas."""
    if not SUPABASE_CONFIG.is_file():
        pytest.skip("supabase/config.toml does not exist yet")
    data = tomllib.loads(SUPABASE_CONFIG.read_text(encoding="utf-8"))
    schemas = data.get("api", {}).get("schemas", [])
    assert "verifier_private" not in schemas


# -- CLI runs with synthetic fixtures ----------------------------------------------------------


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8", newline="\n")


def _build_fixture_dir(tmp_path: Path) -> tuple[Path, str, str]:
    """Create a synthetic JSON fixture directory for CLI runs without a database."""
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    paper_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    exec_id = str(uuid.uuid4())
    claim_id = str(uuid.uuid4())
    digest = "sha-synthetic-cli"

    _write_json(
        fixtures / "paper_texts.json",
        {
            paper_id: {
                "kind": "arxiv_source",
                "sha256": digest,
                "tex": {"main.tex": "\\section{Results}\nTable 1 reports accuracy 0.83.\n"},
            }
        },
    )
    _write_json(
        fixtures / "claims.json",
        [
            {
                "claim_id": claim_id,
                "paper_id": paper_id,
                "text_hash": digest,
                "kind": "numeric",
                "claim": "Table 1 accuracy",
                "value": "0.83",
                "value_text": "0.83",
                "unit": None,
                "table_figure": "Table 1",
                "source_location": "Results",
                "rel_tol": "0.01",
                "abs_tol": None,
                "partial_rel_tol": "0.05",
                "partial_abs_tol": None,
                "partial_factor": "5",
            }
        ],
    )
    _write_json(
        fixtures / "cells.json",
        {
            run_id: [
                {
                    "cell_id": "cell-1",
                    "notebook_path": "exp.ipynb",
                    "index": 0,
                    "source": "df.to_csv('table1.csv')\nprint('accuracy:', score)\n",
                    "snapshot_id": "snap-1",
                }
            ]
        },
    )
    _write_json(
        fixtures / "mappings.json",
        [
            {
                "run_id": run_id,
                "claim_id": claim_id,
                "cell_id": "cell-1",
                "snapshot_id": "snap-1",
                "method": "deterministic",
                "locator": {"kind": "labeled_value", "label": "accuracy:"},
            }
        ],
    )
    _write_json(
        fixtures / "executions.json",
        {
            run_id: [
                {
                    "execution_id": exec_id,
                    "role": "primary",
                    "level": 2,
                    "kind": "level",
                    "stopped_by": None,
                    "sample_applied": False,
                    "records": [{"cell_id": "cell-1", "status": "ok", "output_key": "out/c1.txt"}],
                }
            ]
        },
    )
    _write_json(
        fixtures / "outputs.json",
        {"out/c1.txt": {"texts": ["accuracy: 0.83\n"], "figure_files": []}},
    )
    _write_json(
        fixtures / "run_facts.json",
        {
            run_id: {
                "achieved_level": 2,
                "requested_level": 2,
                "data_missing": False,
                "level2_budget_exceeded": False,
            }
        },
    )
    _write_json(
        fixtures / "critical_cells.json",
        [{"run_id": run_id, "cell_ids": ["cell-1"], "reason": None}],
    )
    _write_json(fixtures / "confidential_runs.json", [run_id])
    _write_json(
        fixtures / "figures.json",
        {f"figures/{paper_id}/{claim_id}.png": base64.b64encode(b"synthetic-png").decode("ascii")},
    )
    return fixtures, paper_id, run_id


def test_cli_verifying_with_fixtures_prints_one_json_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers verifier R16: CLI verifying run with fixtures prints one JSON line."""
    fixtures, paper_id, run_id = _build_fixture_dir(tmp_path)
    monkeypatch.setenv("NECRO_BLOB_MAIN_ROOT", str(tmp_path / "blobs"))

    exit_code = main(
        [
            "verifying",
            "--fixtures",
            str(fixtures),
            "--paper-id",
            paper_id,
            "--run-id",
            run_id,
            "--level",
            "2",
        ]
    )
    assert exit_code == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["outcome"] == "completed"
    assert payload["details"]["fix_rejected"] is False
    assert payload["details"]["results"] == 1


def test_cli_claim_mapping_and_cleanup_with_fixtures_print_one_json_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers verifier R14, R16: claim_mapping and confidential_cleanup print one JSON line each."""
    fixtures, paper_id, run_id = _build_fixture_dir(tmp_path)
    (fixtures / "critical_cells.json").unlink()
    monkeypatch.setenv("NECRO_BLOB_MAIN_ROOT", str(tmp_path / "blobs"))

    rc_map = main(
        [
            "claim_mapping",
            "--fixtures",
            str(fixtures),
            "--paper-id",
            paper_id,
            "--run-id",
            run_id,
            "--level",
            "2",
        ]
    )
    assert rc_map == 0
    map_lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(map_lines) == 1
    map_payload = json.loads(map_lines[0])
    assert map_payload["outcome"] == "completed"
    assert map_payload["reason_code"] == "critical_cells"

    rc_clean = main(
        [
            "confidential_cleanup",
            "--fixtures",
            str(fixtures),
            "--run",
            run_id,
            "--paper",
            paper_id,
        ]
    )
    assert rc_clean == 0
    clean_lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(clean_lines) == 1
    clean_payload = json.loads(clean_lines[0])
    assert clean_payload == {
        "claim_mappings": 1,
        "claim_results": 0,
        "claims": 1,
        "critical_cells": 0,
        "extractions": 1,
    }


def test_cli_module_invocation_and_usage_errors(tmp_path: Path) -> None:
    """Covers verifier R16: python -m necromancer_worker.verifier works; bad selectors exit 2."""
    fixtures, paper_id, run_id = _build_fixture_dir(tmp_path)
    env = dict(os.environ)
    env["NECRO_BLOB_MAIN_ROOT"] = str(tmp_path / "blobs")
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "necromancer_worker.verifier",
            "verifying",
            "--fixtures",
            str(fixtures),
            "--paper-id",
            paper_id,
            "--run-id",
            run_id,
            "--level",
            "2",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["outcome"] == "completed"
    assert main([]) == 2
    assert main(["unknown"]) == 2
    assert main(["verifying", "--fixtures"]) == 2
