"""Tests for the in-container runner's record building (synthetic notebooks, no papermill)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from necro_sandbox import run


def _code(cid: str, status: str | None, **extra: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if status is not None:
        meta["papermill"] = {"status": status, "duration": 1.5, "exception": status == "failed"}
    cell: dict[str, Any] = {
        "cell_type": "code",
        "id": cid,
        "metadata": meta,
        "source": "x",
        "outputs": extra.get("outputs", []),
        "execution_count": 1,
    }
    return cell


def _error_output() -> list[dict[str, Any]]:
    return [
        {
            "output_type": "error",
            "ename": "ValueError",
            "evalue": "bad",
            "traceback": ["line1", "line2"],
        }
    ]


def test_one_record_per_code_cell_with_error_and_not_run() -> None:
    """Covers code-pulse R14.3, R14.4."""
    nb = {
        "cells": [
            {"cell_type": "markdown", "metadata": {}, "source": "t"},
            _code("a", "completed"),
            _code("b", "failed", outputs=_error_output()),
            _code("c", "pending"),
        ]
    }
    records = run.build_records(nb)
    assert [r["cell_id"] for r in records] == ["a", "b", "c"]
    assert [r["status"] for r in records] == ["ok", "error", "not_run"]
    assert records[0]["duration_s"] == 1.5
    assert records[1]["error_type"] == "ValueError"
    assert records[1]["error_message"] == "bad"
    assert records[1]["traceback"] == "line1\nline2"


def test_timeout_cell_recorded_and_later_cells_not_run() -> None:
    """Covers code-pulse R14.2, R14.4."""
    nb = {"cells": [_code("a", "completed"), _code("b", "failed"), _code("c", "completed")]}
    records = run.build_records(nb, {"b"})
    assert [r["status"] for r in records] == ["ok", "timeout", "not_run"]
    assert records[1]["error_type"] == "TimeoutError"


def test_cell_ids_override_and_fallback() -> None:
    """Covers code-pulse R14.3."""
    nb = {
        "cells": [
            {"cell_type": "code", "metadata": {}, "source": "", "outputs": []},
            _code("b", "completed"),
        ]
    }
    records = run.build_records(nb, (), ["x1", "x2"])
    assert [r["cell_id"] for r in records] == ["x1", "x2"]
    assert run.build_records(nb)[0]["cell_id"] == "cell-0"


def test_clear_outputs_removes_stored_outputs_and_metadata() -> None:
    """Covers code-pulse R14.5."""
    nb = {"cells": [_code("a", "completed", outputs=_error_output())]}
    cleared = run.clear_outputs(nb)
    cell = cleared["cells"][0]
    assert cell["outputs"] == []
    assert cell["execution_count"] is None
    assert "papermill" not in cell["metadata"]
    assert nb["cells"][0]["outputs"] != []


def test_select_out_files_allow_list_and_size(tmp_path: Path) -> None:
    """Covers code-pulse R13.4."""
    (tmp_path / "a.png").write_bytes(b"x" * 10)
    (tmp_path / "big.PDF").write_bytes(b"x" * 100)
    (tmp_path / "data.csv").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.svg").write_bytes(b"x")
    keep, oversized = run.select_out_files(tmp_path, ["png", ".pdf", "svg"], 50)
    assert [p.name for p in keep] == ["a.png", "b.svg"]
    assert oversized == [("big.PDF", 100)]
