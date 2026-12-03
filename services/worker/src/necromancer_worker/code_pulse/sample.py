"""Level-1 row-limited copies of data files (R15.2, R15.3, R15.8).

CSV, TSV and JSON Lines are sampled here. Parquet needs pyarrow, so it is only
reported back as a request for the sandbox helper run. Other formats are never
sampled and nothing is copied.
"""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_DELIMITERS = {".csv": ",", ".tsv": "\t"}


@dataclass(frozen=True, slots=True)
class SampleResult:
    """Outcome of a sampling attempt.

    `needs_parquet_helper` is True when the caller must run the sandbox helper
    (`necro_sandbox/sample_parquet.py`) to produce the sample.
    """

    sample_applied: bool
    records_kept: int
    needs_parquet_helper: bool = False


def build_sample(src: Path, dest: Path, n_records: int) -> SampleResult:
    """Copy the header and the first `n_records` records of `src` to `dest`."""
    suffix = src.suffix.lower()
    limit = max(n_records, 0)
    if suffix in _DELIMITERS:
        return _sample_delimited(src, dest, limit, _DELIMITERS[suffix])
    if suffix == ".jsonl":
        return _sample_jsonl(src, dest, limit)
    if suffix == ".parquet":
        return SampleResult(False, 0, needs_parquet_helper=True)
    logger.info("no sampler for suffix %r; nothing copied", suffix)
    return SampleResult(False, 0)


def _sample_delimited(src: Path, dest: Path, limit: int, delimiter: str) -> SampleResult:
    kept = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        src.open("r", encoding="utf-8", newline="") as fin,
        dest.open("w", encoding="utf-8", newline="") as fout,
    ):
        reader = csv.reader(fin, delimiter=delimiter)
        writer = csv.writer(fout, delimiter=delimiter, lineterminator="\n")
        header = next(reader, None)
        if header is not None:
            writer.writerow(header)
        for row in reader:
            if kept >= limit:
                break
            writer.writerow(row)
            kept += 1
    return SampleResult(True, kept)


def _sample_jsonl(src: Path, dest: Path, limit: int) -> SampleResult:
    kept = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        src.open("r", encoding="utf-8", newline="") as fin,
        dest.open("w", encoding="utf-8", newline="") as fout,
    ):
        for line in fin:
            if kept >= limit:
                break
            fout.write(line if line.endswith("\n") else line + "\n")
            kept += 1
    return SampleResult(True, kept)
