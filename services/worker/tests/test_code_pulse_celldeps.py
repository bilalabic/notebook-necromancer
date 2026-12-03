"""Tests for the cell def-use graph and level-2 closure."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.code_pulse.celldeps import closure, defs_uses
from necromancer_worker.code_pulse.types import Cell


def _cell(i: int, source: str) -> Cell:
    return Cell(cell_id=f"c{i}", notebook_path="nb.ipynb", index=i, source=source, snapshot_id="s")


def test_defs_uses_basic() -> None:
    """Covers code-pulse R16.1."""
    src = (
        "import numpy as np\nfrom os import path\n"
        "x = np.zeros(3)\ndef f(a):\n    return a + y\n"
        "open('out.txt', 'w')\nopen('in.txt')\ndf.to_csv('t.csv')\npd.read_csv('d.csv')\n"
    )
    r = defs_uses(src)
    assert {"x", "f"} <= r.defined
    assert {"np", "y", "df", "pd"} <= r.used
    assert r.imports == {"np", "path"}
    assert r.files_written == {"out.txt", "t.csv"}
    assert r.files_read == {"in.txt", "d.csv"}


def test_defs_uses_syntax_error_and_magics() -> None:
    """Covers code-pulse R16.1."""
    assert defs_uses("def (:").defined == frozenset()
    assert "a" in defs_uses("%matplotlib inline\n!ls\na = 1").defined


def test_closure_files_and_order() -> None:
    """Covers code-pulse R16.2."""
    cells = [
        _cell(0, "import pandas as pd"),
        _cell(1, "unrelated = 1"),
        _cell(2, "pd.DataFrame().to_csv('t.csv')"),
        _cell(3, "df = pd.read_csv('t.csv')"),
        _cell(4, "later = 2"),
    ]
    assert closure(cells, ["c3"]) == ["c0", "c2", "c3"]
    assert closure(cells, ["missing"]) == []


@given(
    st.lists(
        st.tuples(st.sets(st.integers(0, 5)), st.sets(st.integers(0, 5))),
        min_size=1,
        max_size=8,
    ),
    st.sets(st.integers(0, 7)),
)
def test_closure_properties(spec: list[tuple[set[int], set[int]]], crit: set[int]) -> None:
    """Covers code-pulse R16.1, R16.2."""
    cells = []
    for i, (defs, uses) in enumerate(spec):
        lines = [f"v{d} = 1" for d in sorted(defs)] + [f"_ = v{u}" for u in sorted(uses)]
        cells.append(_cell(i, "\n".join(lines) or "pass"))
    critical = {f"c{i}" for i in crit if i < len(cells)}
    result = closure(cells, critical)
    ids = [c.cell_id for c in cells]
    assert critical <= set(result)
    assert result == [i for i in ids if i in set(result)]
    pos = {cid: n for n, cid in enumerate(ids)}
    chosen = set(result)
    for cid in result:
        used = defs_uses(cells[pos[cid]].source).used
        for j in range(pos[cid]):
            provides = defs_uses(cells[j].source).defined
            if provides & used:
                assert ids[j] in chosen
    assert max((pos[c] for c in result), default=-1) <= max((pos[c] for c in critical), default=-1)
