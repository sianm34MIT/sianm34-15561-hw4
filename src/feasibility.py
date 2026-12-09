"""Phase 1 feasibility counts: are there enough distressed loans, relief events and credit events?

Draft design (PROJECT_BRIEF.md section 6):
  entry     = first month a loan is 60+ days delinquent (status >= 2, or RA)
  treatment = a relief episode STARTS in months 0..3 after entry
              (modification flag 'Y', or payment deferral / borrower assistance
              plan switching on from blank or changing type, e.g. R to T)
  outcome   = serious credit event in months 1..24 after entry:
              zero balance code 03 (short sale / charge-off) or 09 (REO),
              plus a broader version that adds 02 (third-party sale) and 180+ days late.

Usage:
    python src/feasibility.py 2007 2008 2009 2018 2019
Writes docs/feasibility_counts.csv (aggregates only, no loan-level data).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import load_sfl as L
from cache_parquet import read_cached

REPO = Path(__file__).resolve().parents[1]
PERF_COLS = [
    "loan_id", "period", "delinquency_status", "modification_flag", "zero_balance_code",
    "payment_deferral_flag", "borrower_assistance_plan", "current_interest_rate",
    "interest_bearing_upb", "remaining_months",
]
TREAT_WINDOW = (0, 3)
OUTCOME_HORIZON = 24
SERIOUS_ZB = {"03", "09"}
BROAD_ZB = {"02", "03", "09"}


def months_between(a: pd.Series, b: pd.Series) -> pd.Series:
    """Count whole calendar months from ``b`` to ``a``.

    Args:
        a (pd.Series): Later dates (datetime64).
        b (pd.Series): Earlier dates (datetime64), aligned with ``a``.

    Returns:
        pd.Series: ``a - b`` in months; negative if ``a`` is earlier.
    """
    return (a.dt.year - b.dt.year) * 12 + (a.dt.month - b.dt.month)


def dq_months(status: pd.Series) -> pd.Series:
    """Convert delinquency status codes to months behind.

    Args:
        status (pd.Series): Raw status strings ("0", "1", ..., "RA",
            "XX" or NaN).

    Returns:
        pd.Series: Months behind as float; "RA" (REO acquisition)
            becomes 99; "XX" and NaN become NaN.
    """
    out = pd.to_numeric(status, errors="coerce")
    return out.where(status != "RA", 99)


def flag_values(perf: pd.DataFrame) -> dict[str, str]:
    """List the distinct values and counts of relief and exit flags.

    Args:
        perf (pd.DataFrame): Performance records with the relief flag
            columns and ``zero_balance_code``.

    Returns:
        dict[str, str]: Column name to "value=count; ..." text, most
            common first, missing values excluded.
    """
    res = {}
    for col in ("modification_flag", "payment_deferral_flag", "borrower_assistance_plan", "zero_balance_code"):
        vc = perf[col].value_counts(dropna=True)
        res[col] = "; ".join(f"{k}={v}" for k, v in vc.items())
    return res


def loan_level(perf: pd.DataFrame) -> pd.DataFrame:
    """Summarise each loan that ever reaches 60+ days delinquent.

    Entry (m = 0) is the first month with status >= 2 or "RA".
    Treatment flags cover relief starts in TREAT_WINDOW; event flags
    cover months 1..OUTCOME_HORIZON.

    Args:
        perf (pd.DataFrame): Performance records with PERF_COLS,
            ``period`` as datetime and numeric rate/UPB/term columns.

    Returns:
        pd.DataFrame: One row per distressed loan, indexed by
            ``loan_id``, with entry and last period, treatment flags,
            relief before/at entry, serious and broad event flags,
            ``prepaid_24m``, ``full_followup``, ``entry_year`` and
            ``dose_computable`` (rate, UPB and term observed the
            month before and of a window modification).
    """
    perf = perf.sort_values(["loan_id", "period"]).reset_index(drop=True)
    perf["dq"] = dq_months(perf["delinquency_status"])

    entry = perf.loc[perf["dq"] >= 2].groupby("loan_id")["period"].min().rename("entry_period")
    p = perf.merge(entry, left_on="loan_id", right_index=True, how="inner")
    p["m"] = months_between(p["period"], p["entry_period"])

    # Relief episode starts: flag switches on (blank -> value) or modification in current period.
    # Verified values (2009 and 2019 samples): modification Y/P, deferral C/P, plan F/R/T.
    prev_bap = p.groupby("loan_id")["borrower_assistance_plan"].shift()
    p["start_mod"] = p["modification_flag"].eq("Y")
    p["start_deferral"] = p["payment_deferral_flag"].eq("C")
    p["start_bap"] = p["borrower_assistance_plan"].notna() & (prev_bap.isna() | prev_bap.ne(p["borrower_assistance_plan"]))
    p["start_any"] = p[["start_mod", "start_deferral", "start_bap"]].any(axis=1)
    # Relief already in place at entry (forbearance/plan active, or modified before).
    p["active_at_entry"] = (p["m"] == 0) & (
        p["borrower_assistance_plan"].notna() | p["modification_flag"].eq("P") | p["payment_deferral_flag"].eq("P")
    )

    lo, hi = TREAT_WINDOW
    in_treat = p["m"].between(lo, hi)
    in_out = p["m"].between(1, OUTCOME_HORIZON)

    g = p.groupby("loan_id")
    loans = pd.DataFrame({
        "entry_period": g["entry_period"].first(),
        "last_period": g["period"].max(),
        "treated": (p["start_any"] & in_treat).groupby(p["loan_id"]).any(),
        "treated_mod": (p["start_mod"] & in_treat).groupby(p["loan_id"]).any(),
        "treated_deferral": (p["start_deferral"] & in_treat).groupby(p["loan_id"]).any(),
        "treated_bap": (p["start_bap"] & in_treat).groupby(p["loan_id"]).any(),
        "relief_before_entry": (p["start_any"] & p["m"].lt(0)).groupby(p["loan_id"]).any(),
        "relief_active_at_entry": p["active_at_entry"].groupby(p["loan_id"]).any(),
        "event_serious": (p["zero_balance_code"].isin(SERIOUS_ZB) & in_out).groupby(p["loan_id"]).any(),
        "event_broad": ((p["zero_balance_code"].isin(BROAD_ZB) | p["dq"].ge(6)) & in_out).groupby(p["loan_id"]).any(),
        "prepaid_24m": (p["zero_balance_code"].eq("01") & in_out).groupby(p["loan_id"]).any(),
    })
    # Did we observe the full 24 months, or did the loan end (zero balance) inside it?
    zb_in = (p["zero_balance_code"].notna() & in_out).groupby(p["loan_id"]).any()
    loans["full_followup"] = (months_between(loans["last_period"], loans["entry_period"]) >= OUTCOME_HORIZON) | zb_in
    loans["entry_year"] = loans["entry_period"].dt.year

    # Dose proxy feasibility: for a modification in the treatment window, are rate/UPB/term
    # available both the month before and the month of modification?
    mods = p.loc[p["start_mod"] & in_treat, ["loan_id", "period"]].drop_duplicates("loan_id")
    if not mods.empty:
        before = p[["loan_id", "period", "current_interest_rate", "interest_bearing_upb", "remaining_months"]].copy()
        before["period"] = before["period"] + pd.offsets.MonthBegin(1)
        merged = mods.merge(before, on=["loan_id", "period"], how="left").merge(
            p[["loan_id", "period", "current_interest_rate", "interest_bearing_upb", "remaining_months"]],
            on=["loan_id", "period"], suffixes=("_pre", "_post"))
        ok = merged.filter(like="_pre").notna().all(axis=1) & merged.filter(like="_post").notna().all(axis=1)
        loans["dose_computable"] = loans.index.isin(merged.loc[ok, "loan_id"])
    else:
        loans["dose_computable"] = False
    return loans


def summarize(loans: pd.DataFrame, n_loans_total: int, vintage: int) -> pd.DataFrame:
    """Aggregate loan-level flags into counts by entry era.

    Treatment and event counts use only loans with full follow-up.

    Args:
        loans (pd.DataFrame): Output of ``loan_level``.
        n_loans_total (int): Distinct loans in the vintage sample.
        vintage (int): Origination year, stored in each row.

    Returns:
        pd.DataFrame: One row for "all" plus one per entry era, with
            unweighted counts and ``treated_share`` (treated / loans
            with full follow-up).
    """
    loans = loans.copy()
    loans["era"] = np.select(
        [loans["entry_year"] <= 2007, loans["entry_year"].between(2008, 2013),
         loans["entry_year"].between(2014, 2019), loans["entry_year"].between(2020, 2022)],
        ["1999-2007", "2008-2013", "2014-2019", "2020-2022"], default="2023+",
    )
    rows = []
    for era, d in [("all", loans)] + list(loans.groupby("era")):
        f = d[d["full_followup"]]
        t, c = f[f["treated"]], f[~f["treated"]]
        rows.append({
            "vintage": vintage, "entry_era": era, "loans_in_sample": n_loans_total,
            "distressed_60dpd": len(d), "full_24m_followup": len(f),
            "treated": len(t), "treated_share": round(len(t) / max(len(f), 1), 3),
            "treated_mod": int(f["treated_mod"].sum()), "treated_deferral": int(f["treated_deferral"].sum()),
            "treated_bap": int(f["treated_bap"].sum()),
            "relief_active_at_entry": int(f["relief_active_at_entry"].sum()),
            "serious_events_treated": int(t["event_serious"].sum()),
            "serious_events_control": int(c["event_serious"].sum()),
            "broad_events_treated": int(t["event_broad"].sum()),
            "broad_events_control": int(c["event_broad"].sum()),
            "prepaid_24m": int(f["prepaid_24m"].sum()),
            "dose_computable_mods": int(f["dose_computable"].sum()),
        })
    return pd.DataFrame(rows)


def main(argv: list[str] | None = None) -> int:
    """Run the feasibility counts for the given vintages and save them.

    Vintages that fail to load are skipped with a message on stderr.
    Writes the counts CSV (``--out``) and feasibility_flag_values.csv
    next to it, then prints the table.

    Args:
        argv (list[str] | None): Command-line arguments (years and
            optional ``--out``); None reads ``sys.argv``.

    Returns:
        int: Exit code, 0 on success, 1 if no vintage was loaded.
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("years", nargs="+", type=int)
    ap.add_argument("--out", default=str(REPO / "docs" / "feasibility_counts.csv"))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    tables, flags = [], []
    for year in args.years:
        try:
            perf = read_cached(year, "perf", PERF_COLS)
            perf = L.recode_sentinels(perf)
            perf["period"] = pd.to_datetime(perf["period"], format="%Y%m")
            for c in ("current_interest_rate", "interest_bearing_upb", "remaining_months"):
                perf[c] = pd.to_numeric(perf[c], errors="coerce")
        except (L.SFLLoadError, FileNotFoundError) as exc:
            print(f"[skip {year}] {exc}", file=sys.stderr)
            continue
        report = L.validate_perf(perf)
        n_total = perf["loan_id"].nunique()
        flags.append({"vintage": year, **flag_values(perf), **report})
        loans = loan_level(perf)
        tables.append(summarize(loans, n_total, year))
        print(f"{year}: {n_total:,} loans, {len(loans):,} ever 60+ dpd", flush=True)

    if not tables:
        print("No vintages loaded.", file=sys.stderr)
        return 1
    out = pd.concat(tables, ignore_index=True)
    out.to_csv(args.out, index=False)
    pd.DataFrame(flags).to_csv(Path(args.out).with_name("feasibility_flag_values.csv"), index=False)
    with pd.option_context("display.width", 250, "display.max_columns", 30):
        print(out.to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
