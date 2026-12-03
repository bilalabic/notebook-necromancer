"""Tests for level-1 row-limited samples."""

from __future__ import annotations

import csv
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from necromancer_worker.code_pulse.sample import SampleResult, build_sample

_CELL = st.text(alphabet=st.sampled_from('ab Z9,;"\n\té'), max_size=8)
_ROWS = st.lists(st.lists(_CELL, min_size=2, max_size=2), max_size=15)
_FS = settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])


def _write_csv(path: Path, header: list[str], rows: list[list[str]], delim: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter=delim, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def _read_csv(path: Path, delim: str) -> list[list[str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.reader(fh, delimiter=delim))


@_FS
@given(rows=_ROWS, n=st.integers(min_value=0, max_value=20), tsv=st.booleans())
def test_delimited_sample_is_header_plus_prefix(
    tmp_path: Path, rows: list[list[str]], n: int, tsv: bool
) -> None:
    """Covers code-pulse R15.2, R15.3."""
    delim = "\t" if tsv else ","
    src = tmp_path / ("a.tsv" if tsv else "a.csv")
    dest = tmp_path / "out" / src.name
    header = ["h1", "h2"]
    _write_csv(src, header, rows, delim)
    result = build_sample(src, dest, n)
    source_rows = _read_csv(src, delim)
    sample_rows = _read_csv(dest, delim)
    assert result.sample_applied
    assert sample_rows[0] == header
    assert sample_rows[1:] == source_rows[1:][:n]
    assert result.records_kept == len(sample_rows) - 1 <= n
    assert all(r in source_rows for r in sample_rows)


@_FS
@given(
    lines=st.lists(st.text(alphabet='abc{}:" 0123', max_size=10), max_size=15),
    n=st.integers(min_value=0, max_value=20),
)
def test_jsonl_sample_is_first_n_lines(tmp_path: Path, lines: list[str], n: int) -> None:
    """Covers code-pulse R15.2, R15.3."""
    src = tmp_path / "a.jsonl"
    dest = tmp_path / "b.jsonl"
    src.write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="")
    result = build_sample(src, dest, n)
    out = dest.read_text(encoding="utf-8").splitlines()
    assert out == lines[:n]
    assert result == SampleResult(True, len(out))


def test_unknown_format_not_sampled(tmp_path: Path) -> None:
    """Covers code-pulse R15.3."""
    src = tmp_path / "a.xlsx"
    src.write_bytes(b"data")
    dest = tmp_path / "b.xlsx"
    result = build_sample(src, dest, 5)
    assert not result.sample_applied
    assert result.records_kept == 0
    assert not result.needs_parquet_helper
    assert not dest.exists()


def test_parquet_requests_helper(tmp_path: Path) -> None:
    """Covers code-pulse R15.8."""
    src = tmp_path / "a.parquet"
    src.write_bytes(b"PAR1")
    dest = tmp_path / "b.parquet"
    result = build_sample(src, dest, 5)
    assert not result.sample_applied
    assert result.needs_parquet_helper
    assert not dest.exists()
