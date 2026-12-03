"""Write the first n rows of a Parquet file (level-1 sample, R15.8).

Runs inside the sandbox image, where pyarrow is installed. Usage:
    python -m necro_sandbox.sample_parquet SRC DEST N
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        sys.stderr.write("usage: sample_parquet SRC DEST N\n")
        return 2
    src, dest, n_text = Path(argv[0]), Path(argv[1]), argv[2]
    limit = max(int(n_text), 0)
    pq = importlib.import_module("pyarrow.parquet")
    pa = importlib.import_module("pyarrow")
    parquet_file = pq.ParquetFile(str(src))
    schema = parquet_file.schema_arrow
    batches = []
    kept = 0
    if limit > 0:
        for batch in parquet_file.iter_batches(batch_size=min(limit, 65536)):
            take = min(batch.num_rows, limit - kept)
            batches.append(batch.slice(0, take))
            kept += take
            if kept >= limit:
                break
    table = pa.Table.from_batches(batches, schema=schema)
    dest.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, str(dest))
    sys.stdout.write(f"{kept}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
