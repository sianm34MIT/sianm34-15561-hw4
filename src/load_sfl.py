"""Load Freddie Mac SFLLD sample files (headerless, pipe-delimited) with validation.

Column names, positions and types come from ``docs/sfl_file_layout/schema.csv``,
built from Freddie Mac's official File Layout. Nothing about the layout is
hard-coded here, because Release 47 (July 2026) moved and renamed fields.

schema.csv columns:
    file      "orig" or "perf"
    position  1-based field position in the file
    name      snake_case column name used in this project
    dtype     "str", "int", "float" or "yyyymm"

Every recode of a missing-value code is listed in ``SENTINELS`` and logged in
``docs/decisions.md``.
"""

from __future__ import annotations

import io
import logging
import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "docs" / "sfl_file_layout" / "schema.csv"
VALID_FILE_TYPES = ("orig", "perf")
VALID_DTYPES = ("str", "int", "float", "yyyymm")

# Missing-value ("Not Available") codes, keyed by project column name. Applied
# only to columns present in the loaded frame. Source: SFLLD General User Guide,
# October 2026 (Release 48), Glossary. Note MI % = 0 means "no MI" and is kept.
SENTINELS: dict[str, tuple[str, ...]] = {
    "classic_fico": ("9999",),
    "vantagescore_4": ("9999",),
    "first_time_homebuyer": ("9",),
    "mi_pct": ("999",),
    "num_units": ("99",),
    "occupancy_status": ("9",),
    "orig_cltv": ("999",),
    "orig_dti": ("999",),
    "orig_ltv": ("999",),
    "channel": ("9",),
    "property_type": ("99",),
    "postal_code": ("000",),
    "loan_purpose": ("9",),
    "num_borrowers": ("99",),
    "estimated_ltv": ("999",),
    "delinquency_status": ("XX",),
    "mi_cancellation": ("7",),
}

# Current Loan Delinquency Status: 0, 1, 2, ... months behind, "RA" (REO
# acquisition) or "XX" (unknown). Leading zeros allowed.
DELINQUENCY_PATTERN = re.compile(r"^(\d{1,3}|RA|XX)$")


class SFLLoadError(Exception):
    """Base error for SFLLD loading problems. Messages say how to fix them."""


class SchemaError(SFLLoadError):
    """schema.csv is missing or malformed."""


class LayoutMismatchError(SFLLoadError):
    """A data file has a different number of fields than the schema expects."""


@dataclass(frozen=True)
class Schema:
    """Ordered column names and dtypes for one file type."""

    names: tuple[str, ...]
    dtypes: dict[str, str]

    def __len__(self) -> int:
        """Return the number of fields in the file layout.

        Args:
            None.

        Returns:
            int: Number of columns in ``names``.
        """
        return len(self.names)


def raw_dir() -> Path:
    """Return the folder holding the downloaded sample zips.

    Uses ``$SFLLD_RAW_DIR`` if set, else ``data/raw/`` in the repo.

    Args:
        None.

    Returns:
        Path: Existing directory expected to hold sample_YYYY.zip.

    Raises:
        SFLLoadError: If the folder does not exist.
    """
    env = os.environ.get("SFLLD_RAW_DIR")
    path = Path(env) if env else REPO_ROOT / "data" / "raw"
    if not path.is_dir():
        raise SFLLoadError(
            f"Raw data folder not found: {path}. Set SFLLD_RAW_DIR to the folder "
            "holding the sample_YYYY.zip files (see README)."
        )
    return path


def load_schema(file_type: str, schema_path: Path | str = SCHEMA_PATH) -> Schema:
    """Read and validate the column layout for one file type.

    Checks that positions run 1..n without gaps, names are non-blank
    and unique, and dtypes are in ``VALID_DTYPES``.

    Args:
        file_type (str): "orig" or "perf".
        schema_path (Path | str): Path to schema.csv; defaults to
            ``docs/sfl_file_layout/schema.csv``.

    Returns:
        Schema: Column names in file order and their dtypes.

    Raises:
        ValueError: If ``file_type`` is not "orig" or "perf".
        SchemaError: If schema.csv is missing or malformed.
    """
    if file_type not in VALID_FILE_TYPES:
        raise ValueError(f"file_type must be one of {VALID_FILE_TYPES}, got {file_type!r}")
    schema_path = Path(schema_path)
    if not schema_path.exists():
        raise SchemaError(
            f"{schema_path} not found. Build it from Freddie Mac's File Layout "
            "(docs/sfl_file_layout/) before loading data."
        )
    table = pd.read_csv(schema_path, dtype=str).fillna("")
    missing = {"file", "position", "name", "dtype"} - set(table.columns)
    if missing:
        raise SchemaError(f"{schema_path} is missing columns: {sorted(missing)}")

    rows = table[table["file"].str.strip() == file_type].copy()
    if rows.empty:
        raise SchemaError(f"{schema_path} has no rows for file type {file_type!r}")
    try:
        rows["position"] = rows["position"].astype(int)
    except ValueError as exc:
        raise SchemaError(f"Non-integer position in {schema_path} ({file_type})") from exc
    rows = rows.sort_values("position")

    expected = list(range(1, len(rows) + 1))
    if rows["position"].tolist() != expected:
        raise SchemaError(f"Positions for {file_type!r} must run 1..{len(rows)} with no gaps or repeats")
    names = [n.strip() for n in rows["name"]]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes or "" in names:
        raise SchemaError(f"Blank or duplicate column names for {file_type!r}: {dupes}")
    bad = sorted(set(rows["dtype"].str.strip()) - set(VALID_DTYPES))
    if bad:
        raise SchemaError(f"Unknown dtypes {bad} for {file_type!r}; allowed: {VALID_DTYPES}")

    return Schema(tuple(names), dict(zip(names, rows["dtype"].str.strip())))


def _open_text(path: Path, member: str | None) -> io.TextIOBase:
    """Open a plain text file, or one member of a zip, as Latin-1 text.

    Args:
        path (Path): Text file, or a ``.zip`` archive.
        member (str | None): File name inside the zip; required for
            zips, ignored otherwise.

    Returns:
        io.TextIOBase: Open text handle; the caller must close it.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        SFLLoadError: If ``path`` is a zip and ``member`` is None or
            not in the archive.
    """
    if not path.exists():
        raise FileNotFoundError(f"Data file not found: {path}")
    if path.suffix.lower() != ".zip":
        return open(path, encoding="latin-1", newline="")
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
    if member is None:
        raise SFLLoadError(f"{path.name} is a zip; pass member= one of {names}")
    if member not in names:
        raise SFLLoadError(f"{member!r} not in {path.name}; it contains {names}")
    zf = zipfile.ZipFile(path)
    return io.TextIOWrapper(zf.open(member), encoding="latin-1", newline="")


def check_field_count(path: Path | str, schema: Schema, member: str | None = None, n_lines: int = 1000) -> None:
    """Check that early lines have exactly ``len(schema)`` fields.

    Counts "|"-separated fields on the first ``n_lines`` lines,
    skipping blank lines.

    Args:
        path (Path | str): Text file or zip archive to check.
        schema (Schema): Expected layout.
        member (str | None): File name inside the zip, if ``path`` is
            a zip.
        n_lines (int): Number of lines to inspect.

    Returns:
        None. Raises if the layout does not match.

    Raises:
        SFLLoadError: If the inspected lines are all empty.
        LayoutMismatchError: If any inspected line has a different
            field count than the schema.
    """
    path = Path(path)
    counts: dict[int, int] = {}
    with _open_text(path, member) as fh:
        for i, line in enumerate(fh):
            if i >= n_lines:
                break
            line = line.rstrip("\r\n")
            if not line:
                continue
            k = line.count("|") + 1
            counts[k] = counts.get(k, 0) + 1
    if not counts:
        raise SFLLoadError(f"{path.name}{'/' + member if member else ''} is empty")
    if set(counts) != {len(schema)}:
        raise LayoutMismatchError(
            f"{path.name}{'/' + member if member else ''}: expected {len(schema)} fields per row, "
            f"found {counts} (fields: rows) in the first {n_lines} lines. "
            "The file layout probably differs from schema.csv; check the release's File Layout."
        )


def recode_sentinels(df: pd.DataFrame, sentinels: dict[str, tuple[str, ...]] = SENTINELS) -> pd.DataFrame:
    """Replace missing-value codes with NaN and log how many were hit.

    Must run on string columns, before type conversion. Columns not in
    ``df`` are skipped. Modifies ``df`` in place.

    Args:
        df (pd.DataFrame): Frame with raw string columns.
        sentinels (dict[str, tuple[str, ...]]): Column name to the
            string codes that mean "not available".

    Returns:
        pd.DataFrame: The same frame, with codes set to NaN.
    """
    for col, codes in sentinels.items():
        if col in df.columns:
            hits = df[col].isin(codes)
            if hits.any():
                log.info("%s: recoded %d sentinel values %s to NaN", col, int(hits.sum()), codes)
                df.loc[hits, col] = np.nan
    return df


def _convert_types(df: pd.DataFrame, schema: Schema) -> pd.DataFrame:
    """Convert string columns to their schema dtypes.

    "yyyymm" becomes datetime (first of month); "int" becomes nullable
    Int64, or stays float if any value is fractional; "float" becomes
    float; "str" is left as is. Unparseable values become NaN and are
    logged as a warning. Modifies ``df`` in place.

    Args:
        df (pd.DataFrame): Frame whose columns are all in ``schema``.
        schema (Schema): Layout giving each column's dtype.

    Returns:
        pd.DataFrame: The same frame with converted columns.
    """
    for col in df.columns:
        dtype = schema.dtypes[col]
        if dtype == "str":
            continue
        raw = df[col]
        if dtype == "yyyymm":
            conv = pd.to_datetime(raw, format="%Y%m", errors="coerce")
        else:
            conv = pd.to_numeric(raw, errors="coerce")
            if dtype == "int":
                conv = conv.astype("Int64") if conv.dropna().mod(1).eq(0).all() else conv
        bad = raw.notna() & conv.isna()
        if bad.any():
            examples = raw[bad].unique()[:5].tolist()
            log.warning("%s: %d values could not be parsed as %s, set to NaN (e.g. %s)", col, int(bad.sum()), dtype, examples)
        df[col] = conv
    return df


def read_sfl(
    path: Path | str,
    file_type: str,
    member: str | None = None,
    usecols: list[str] | None = None,
    nrows: int | None = None,
    schema: Schema | None = None,
) -> pd.DataFrame:
    """Read one SFLLD origination or performance file into a typed frame.

    Steps: check field count against the schema, read all fields as
    strings, strip whitespace, turn blanks and missing-value codes into
    NaN, then convert types.

    Args:
        path (Path | str): Text file or zip archive.
        file_type (str): "orig" or "perf".
        member (str | None): File name inside the zip, if ``path`` is
            a zip.
        usecols (list[str] | None): Project column names to keep; None
            keeps all.
        nrows (int | None): Maximum rows to read; None reads all.
        schema (Schema | None): Layout to use; None loads it for
            ``file_type`` from schema.csv.

    Returns:
        pd.DataFrame: One row per record, typed per the schema.

    Raises:
        SFLLoadError: If ``usecols`` names unknown columns, or (via
            subclasses) the schema or file layout is bad.
    """
    path = Path(path)
    schema = schema or load_schema(file_type)
    if usecols:
        unknown = sorted(set(usecols) - set(schema.names))
        if unknown:
            raise SFLLoadError(f"Unknown columns requested for {file_type!r}: {unknown}")
    check_field_count(path, schema, member)

    with _open_text(path, member) as fh:
        df = pd.read_csv(
            fh,
            sep="|",
            header=None,
            names=list(schema.names),
            usecols=usecols,
            dtype=str,
            nrows=nrows,
            keep_default_na=False,
            na_values=[""],
        )
    for col in df.columns:
        df[col] = df[col].str.strip().replace("", np.nan)
    df = recode_sentinels(df)
    df = _convert_types(df, schema)
    log.info("Loaded %s rows x %s cols from %s%s", len(df), df.shape[1], path.name, f"/{member}" if member else "")
    return df


def read_sample_year(year: int, file_type: str, **kwargs) -> pd.DataFrame:
    """Read one vintage's sample file from its zip in ``raw_dir()``.

    Reads ``sample_<file_type>_<year>.txt`` from ``sample_<year>.zip``.

    Args:
        year (int): Origination year (vintage), e.g. 2019.
        file_type (str): "orig" or "perf".
        **kwargs (Any): Passed to ``read_sfl`` (``usecols``,
            ``nrows``, ``schema``).

    Returns:
        pd.DataFrame: Typed frame as returned by ``read_sfl``.

    Raises:
        ValueError: If ``file_type`` is not "orig" or "perf".
        SFLLoadError: If the raw folder, zip member or layout is bad.
    """
    if file_type not in VALID_FILE_TYPES:
        raise ValueError(f"file_type must be one of {VALID_FILE_TYPES}, got {file_type!r}")
    zpath = raw_dir() / f"sample_{year}.zip"
    return read_sfl(zpath, file_type, member=f"sample_{file_type}_{year}.txt", **kwargs)


def validate_perf(df: pd.DataFrame, loan_col: str = "loan_id", period_col: str = "period", status_col: str = "delinquency_status") -> dict[str, int]:
    """Count basic data problems in a performance frame.

    Checks are skipped when their columns are absent. Nonzero counts
    are logged as warnings.

    Args:
        df (pd.DataFrame): Performance records.
        loan_col (str): Loan identifier column.
        period_col (str): Reporting month column.
        status_col (str): Delinquency status column.

    Returns:
        dict[str, int]: Problem name to count (0 = clean):
            "duplicate_loan_months", "missing_period" and
            "invalid_delinquency_status" (non-missing values not
            matching digits, "RA" or "XX").
    """
    report: dict[str, int] = {}
    if {loan_col, period_col} <= set(df.columns):
        report["duplicate_loan_months"] = int(df.duplicated([loan_col, period_col]).sum())
        report["missing_period"] = int(df[period_col].isna().sum())
    if status_col in df.columns:
        s = df[status_col].dropna().astype(str)
        report["invalid_delinquency_status"] = int((~s.str.match(DELINQUENCY_PATTERN)).sum())
    for name, n in report.items():
        if n:
            log.warning("validate_perf: %s = %d", name, n)
    return report
