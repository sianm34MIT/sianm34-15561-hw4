"""Convert SFLLD sample zips to Parquet once, so later steps read in seconds.

Reads each sample_YYYY.zip with pyarrow (all fields as strings, names from
schema.csv), checks the field count first, and writes
<cache>/orig_YYYY.parquet and <cache>/perf_YYYY.parquet.

Cache folder: $SFLLD_CACHE_DIR, else <raw_dir>/cache. Keep it outside the repo
(loan-level data must not be committed).

Usage:
    python src/cache_parquet.py 2007 2008 2009 2018 2019 [--force]
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import zipfile
from pathlib import Path

import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

import load_sfl as L


def cache_dir() -> Path:
    env = os.environ.get("SFLLD_CACHE_DIR")
    path = Path(env) if env else L.raw_dir() / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def convert(year: int, file_type: str, force: bool = False) -> Path:
    """Write <cache>/<file_type>_<year>.parquet from the sample zip; return its path."""
    out = cache_dir() / f"{file_type}_{year}.parquet"
    if out.exists() and not force:
        return out
    schema = L.load_schema(file_type)
    zpath = L.raw_dir() / f"sample_{year}.zip"
    member = f"sample_{file_type}_{year}.txt"
    L.check_field_count(zpath, schema, member)
    with zipfile.ZipFile(zpath) as zf, zf.open(member) as fh:
        table = pacsv.read_csv(
            fh,
            read_options=pacsv.ReadOptions(column_names=list(schema.names), block_size=64 << 20),
            parse_options=pacsv.ParseOptions(delimiter="|"),
            convert_options=pacsv.ConvertOptions(
                column_types={n: pa.string() for n in schema.names},
                strings_can_be_null=True,
                null_values=[""],
            ),
        )
    tmp = out.with_suffix(".tmp")
    pq.write_table(table, tmp, compression="zstd")
    tmp.replace(out)
    return out


def read_cached(year: int, file_type: str, columns: list[str] | None = None):
    """Read a cached Parquet file as pandas (strings; apply load_sfl recodes/types downstream)."""
    path = cache_dir() / f"{file_type}_{year}.parquet"
    if not path.exists():
        raise L.SFLLoadError(f"{path} not found; run: python src/cache_parquet.py {year}")
    return pq.read_table(path, columns=columns).to_pandas()


def read_typed(year: int, file_type: str, columns: list[str] | None = None):
    """Read cached Parquet with load_sfl's sentinel recodes and schema dtypes applied."""
    df = read_cached(year, file_type, columns)
    for col in df.columns:
        df[col] = df[col].str.strip()
    df = L.recode_sentinels(df)
    return L._convert_types(df, L.load_schema(file_type))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("years", nargs="+", type=int)
    ap.add_argument("--force", action="store_true", help="rebuild even if the cache exists")
    args = ap.parse_args(argv)
    status = 0
    for year in args.years:
        for ft in ("orig", "perf"):
            t = time.time()
            try:
                path = convert(year, ft, args.force)
            except (L.SFLLoadError, FileNotFoundError) as exc:
                print(f"[skip {year} {ft}] {exc}", file=sys.stderr)
                status = 1
                continue
            rows = pq.ParquetFile(path).metadata.num_rows
            print(f"{year} {ft}: {rows:,} rows -> {path.name} ({time.time() - t:.0f}s)", flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
