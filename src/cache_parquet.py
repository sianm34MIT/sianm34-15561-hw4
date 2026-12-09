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
    """Return the Parquet cache folder, creating it if needed.

    Uses $SFLLD_CACHE_DIR if set, else <raw_dir>/cache.

    Args:
        None.

    Returns:
        Path: The cache folder.

    Raises:
        load_sfl.SFLLoadError: If $SFLLD_CACHE_DIR is unset and the
            raw data folder does not exist.
    """
    env = os.environ.get("SFLLD_CACHE_DIR")
    path = Path(env) if env else L.raw_dir() / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def convert(year: int, file_type: str, force: bool = False) -> Path:
    """Convert one file of a sample zip to cached Parquet.

    Checks the field count, reads <raw_dir>/sample_<year>.zip member
    sample_<file_type>_<year>.txt with every column as a string, and
    writes <cache>/<file_type>_<year>.parquet (zstd) via a temporary
    file, so an interrupted run leaves no partial cache.

    Args:
        year (int): Origination year of the sample, e.g. 2007.
        file_type (str): "orig" (origination) or "perf" (monthly
            performance).
        force (bool): Rebuild even if the Parquet file already exists.

    Returns:
        Path: Path of the Parquet file (existing or newly written).

    Raises:
        load_sfl.SFLLoadError: If the raw folder or schema is missing
            or the field count does not match the schema.
        FileNotFoundError: If the sample zip is missing.
    """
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
    """Read a cached Parquet file as raw strings.

    No sentinel recodes or type conversion are applied; use
    read_typed for that.

    Args:
        year (int): Origination year of the sample.
        file_type (str): "orig" or "perf".
        columns (list[str] | None): Columns to read; None reads all.

    Returns:
        pd.DataFrame: One row per record, string columns (empty fields
            are null).

    Raises:
        load_sfl.SFLLoadError: If the cached file does not exist.
    """
    path = cache_dir() / f"{file_type}_{year}.parquet"
    if not path.exists():
        raise L.SFLLoadError(f"{path} not found; run: python src/cache_parquet.py {year}")
    return pq.read_table(path, columns=columns).to_pandas()


def read_typed(year: int, file_type: str, columns: list[str] | None = None):
    """Read a cached Parquet file with load_sfl cleaning applied.

    Strips whitespace, replaces missing-value codes with NaN and
    converts columns to their schema dtypes.

    Args:
        year (int): Origination year of the sample.
        file_type (str): "orig" or "perf".
        columns (list[str] | None): Columns to read; None reads all.

    Returns:
        pd.DataFrame: The typed records.

    Raises:
        load_sfl.SFLLoadError: If the cached file does not exist.
    """
    df = read_cached(year, file_type, columns)
    for col in df.columns:
        df[col] = df[col].str.strip()
    df = L.recode_sentinels(df)
    return L._convert_types(df, L.load_schema(file_type))


def main(argv: list[str] | None = None) -> int:
    """Cache the orig and perf files for each requested year.

    Args:
        argv (list[str] | None): Command-line arguments (years, then
            optional "--force"); None reads sys.argv.

    Returns:
        int: Exit code, 0 if every file was cached, 1 if any was
            skipped. Writes Parquet files and prints row counts.
    """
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
