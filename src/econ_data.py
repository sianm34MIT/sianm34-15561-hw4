"""Public economic context series, fetched from FRED (Federal Reserve Bank of St. Louis).

  {ST}STHPI     FHFA all-transactions house price index, by state, quarterly (source: FHFA)
  {ST}UR        unemployment rate, by state, monthly, seasonally adjusted (source: BLS LAUS)
  MORTGAGE30US  30-year fixed mortgage rate, weekly (source: Freddie Mac PMMS)

All are public-domain US government / Freddie Mac PMMS series, so the CSVs are saved in data/external/
and committed, so the analysis does not depend on FRED staying online.

Usage:
    python src/econ_data.py            # download any series not already saved
    python src/econ_data.py --force    # re-download everything
"""

from __future__ import annotations

import argparse
import http.client
import io
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
EXT = REPO / "data" / "external"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}"
STATES = [
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY",
    "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH",
    "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "PR",
]


class EconDataError(RuntimeError):
    """Raised when a series cannot be downloaded or a saved file is malformed."""


def series_ids() -> list[str]:
    # FRED has no FHFA state index for Puerto Rico; PR loans get missing house-price features
    return [f"{s}STHPI" for s in STATES if s != "PR"] + [f"{s}UR" for s in STATES] + ["MORTGAGE30US"]


def fetch(series: str, retries: int = 3) -> pd.DataFrame:
    """Download one FRED series as a two-column frame (date, value)."""
    req = urllib.request.Request(FRED_URL.format(series), headers={"User-Agent": "Mozilla/5.0 (compatible; academic-research-script)"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                text = r.read().decode("utf-8")
            break
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            if attempt == retries - 1:
                raise EconDataError(f"could not download {series}: {exc}") from exc
            time.sleep(2 * (attempt + 1))
    df = pd.read_csv(io.StringIO(text))
    if df.shape[1] != 2:
        raise EconDataError(f"{series}: expected 2 columns, got {list(df.columns)}")
    df.columns = ["date", "value"]
    return df


def read_series(series: str) -> pd.Series:
    """Saved series as a float Series indexed by date ('.' = missing in FRED files)."""
    path = EXT / f"{series}.csv"
    if not path.exists():
        raise EconDataError(f"{path} not found: run python src/econ_data.py")
    df = pd.read_csv(path)
    return pd.Series(pd.to_numeric(df["value"], errors="coerce").to_numpy(), index=pd.to_datetime(df["date"]),
                     name=series).dropna()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    EXT.mkdir(parents=True, exist_ok=True)
    failed = []
    for s in series_ids():
        out = EXT / f"{s}.csv"
        if out.exists() and not args.force:
            continue
        try:
            fetch(s).to_csv(out, index=False)
            print(f"saved {s}")
        except EconDataError as exc:
            print(f"[warn] {exc}", file=sys.stderr)
            failed.append(s)
        time.sleep(0.3)  # be polite to FRED
    print(f"{len(series_ids()) - len(failed)} of {len(series_ids())} series available in {EXT}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
