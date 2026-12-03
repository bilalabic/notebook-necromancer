"""Tests for the level-0 static scan."""

from __future__ import annotations

import json
from pathlib import Path

from necromancer_worker.code_pulse.static_scan import scan


def _nb(path: Path, sources: list[str]) -> Path:
    cells = [{"cell_type": "code", "source": s, "metadata": {}, "outputs": []} for s in sources]
    cells.insert(0, {"cell_type": "markdown", "source": "import notamodule", "metadata": {}})
    path.write_text(json.dumps({"cells": cells, "metadata": {}}), encoding="utf-8")
    return path


def test_notebook_findings(tmp_path: Path) -> None:
    """Covers code-pulse R3.1, R3.2."""
    nb = _nb(
        tmp_path / "a.ipynb",
        [
            "%matplotlib inline\nimport numpy as np\nfrom sklearn.model import X\n",
            "!pip install foo==1.0\n%pip install bar\n"
            "import pandas as pd\n"
            "df = pd.read_csv('data/x.csv')\n"
            "u = 'https://example.org/files/d.csv'\n"
            "other = 'https://example.org/page'\n"
            "pd.read_json('https://example.org/api')\n",
        ],
    )
    res = scan(tmp_path, [nb])
    assert res.imports == {"numpy", "sklearn", "pandas"}
    assert "data/x.csv" in res.file_paths
    assert "https://example.org/files/d.csv" in res.data_urls
    assert "https://example.org/api" in res.data_urls
    assert "https://example.org/page" not in res.data_urls
    assert len(res.pip_lines) == 2
    assert len(res.cells) == 2


def test_python_file_and_relative_import(tmp_path: Path) -> None:
    """Covers code-pulse R3.1."""
    (tmp_path / "m.py").write_text("import os.path\nfrom . import sib\nopen('f.txt')\n")
    res = scan(tmp_path, [])
    assert res.imports == {"os"}
    assert res.file_paths == ("f.txt",)


def test_syntax_error_is_recorded(tmp_path: Path) -> None:
    """Covers code-pulse R3.1."""
    nb = _nb(tmp_path / "b.ipynb", ["def (:\n", "import json\n"])
    res = scan(tmp_path, [nb])
    assert res.imports == {"json"}
    assert len(res.unparsable) == 1


def test_scan_never_imports(tmp_path: Path) -> None:
    """Covers code-pulse R6.4."""
    marker = tmp_path / "marker.txt"
    (tmp_path / "evil.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('x')\n"
    )
    res = scan(tmp_path, [])
    assert "pathlib" in res.imports
    assert not marker.exists()


def test_checkpoint_dirs_skipped(tmp_path: Path) -> None:
    """Covers code-pulse R3.6."""
    d = tmp_path / ".ipynb_checkpoints"
    d.mkdir()
    (d / "c.py").write_text("import hidden\n")
    assert "hidden" not in scan(tmp_path, []).imports
