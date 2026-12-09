"""Phase 2: build the analysis table, one row per loan at its first 60+ days-delinquent month.

Design (see docs/decisions.md and docs/data_dictionary.md):
  entry (m = 0)   first month delinquency status >= 2 (60+ days late)
  features        ONLY rows with m <= 0 (origination, status at entry, prior 12 months;
                  "ever before" flags use all months before entry)
  outcomes        months 1..24 after entry:
                    default   = zero balance 02/03/09/15, or 180+ days delinquent (status >= 6)
                                in a month with NO borrower assistance plan (F/R/T) active
                    strict    = zero balance 02/03/09/15 only
                    recovered = zero balance 16, or current 6 consecutive months
                    prepaid   = zero balance 01
                  relief analysis uses a landmark at month 3: loans still active and not in
                  default at m = 3, outcome over months 4..24.
  treatment       relief STARTS in months 0..3: modification 'Y', payment deferral 'C',
                  or a borrower assistance plan (F/R/T) switching on.
  exclusions      code 96 (defect) in months 0..24; loans already terminated at entry.

Writes <cache>/cohort.parquet (outside the repo: loan-level data).

Usage:
    python src/build_cohort.py 1999 2000 ... 2026
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

import load_sfl as L
from cache_parquet import cache_dir, read_typed

REPO = Path(__file__).resolve().parents[1]
HORIZON = 24
TREAT_WINDOW = (0, 3)
LANDMARK = 3
CURE_RUN = 6
DEFAULT_ZB = {"02", "03", "09", "15"}

PERF_COLS = [
    "loan_id", "period", "delinquency_status", "loan_age", "current_upb", "interest_bearing_upb",
    "non_interest_bearing_upb", "current_interest_rate", "remaining_months", "modification_flag",
    "zero_balance_code", "payment_deferral_flag", "estimated_ltv", "disaster_delinquency",
    "borrower_assistance_plan",
]
ORIG_COLS = [
    "loan_id", "classic_fico", "first_time_homebuyer", "msa", "mi_pct", "num_units", "occupancy_status",
    "orig_cltv", "orig_dti", "orig_upb", "orig_ltv", "orig_interest_rate", "channel", "property_state",
    "property_type", "postal_code", "loan_purpose", "orig_loan_term", "num_borrowers", "seller_name",
    "super_conforming", "harp_indicator", "first_payment_date",
]


def _months(a: pd.Series, b: pd.Series) -> pd.Series:
    """Count whole calendar months from ``b`` to ``a``.

    Args:
        a (pd.Series): Later dates (datetime64).
        b (pd.Series): Earlier dates (datetime64), aligned with ``a``.

    Returns:
        pd.Series: ``a - b`` in months; negative if ``a`` is earlier.
    """
    return (a.dt.year - b.dt.year) * 12 + (a.dt.month - b.dt.month)


def _first_m(mask: pd.Series, m: pd.Series, loan: pd.Series) -> pd.Series:
    """Find, per loan, the first month offset where ``mask`` is True.

    Args:
        mask (pd.Series): Boolean condition per loan-month row.
        m (pd.Series): Months since entry per row, aligned with
            ``mask``.
        loan (pd.Series): Loan ID per row, aligned with ``mask``.

    Returns:
        pd.Series: Smallest ``m`` per loan, indexed by loan ID; NaN if
            the condition never holds.
    """
    return m.where(mask).groupby(loan).min()


def build_from_frames(perf: pd.DataFrame, orig: pd.DataFrame, vintage: int, weight: float = 1.0) -> pd.DataFrame:
    """Build cohort rows for one vintage from typed perf and orig frames.

    Keeps loans that ever reach 60+ days late (status >= 2, or "RA").
    Entry (m = 0) is the first such month. Features use m <= 0 only;
    outcomes use months 1..HORIZON; treatment is a relief start in
    TREAT_WINDOW. Loans terminated at entry or with zero balance code
    96 in months 1..HORIZON are dropped.

    Args:
        perf (pd.DataFrame): Typed performance records (``period`` as
            datetime, codes as strings) with at least PERF_COLS.
        orig (pd.DataFrame): Typed origination records, one row per
            ``loan_id``.
        vintage (int): Origination year stored in ``vintage``.
        weight (float): Real loans each sampled loan stands for,
            stored in ``sample_weight``.

    Returns:
        pd.DataFrame: One row per kept loan with ``loan_id``, entry
            features, outcome months and flags, treatment flags,
            landmark outcomes and origination fields.
    """
    p = perf.copy()
    p["dq"] = pd.to_numeric(p["delinquency_status"], errors="coerce")
    p.loc[p["delinquency_status"].eq("RA"), "dq"] = 99

    distressed = p.loc[p["dq"] >= 2, "loan_id"].unique()
    p = p[p["loan_id"].isin(distressed)].sort_values(["loan_id", "period"]).reset_index(drop=True)
    entry = p.loc[p["dq"] >= 2].groupby("loan_id")["period"].min().rename("entry_period")
    p = p.join(entry, on="loan_id")
    p["m"] = _months(p["period"], p["entry_period"])
    loan = p["loan_id"]

    # ---------------- relief start flags (row level) ----------------
    bap = p["borrower_assistance_plan"]
    prev_bap = bap.groupby(loan).shift()
    p["start_mod"] = p["modification_flag"].eq("Y")
    p["start_deferral"] = p["payment_deferral_flag"].eq("C")
    p["start_plan"] = bap.notna() & (prev_bap.isna() | prev_bap.ne(bap))
    p["start_forbearance"] = p["start_plan"] & bap.eq("F")
    p["start_any"] = p["start_mod"] | p["start_deferral"] | p["start_plan"]

    # ---------------- features: m <= 0 only ----------------
    pre = p[p["m"] <= 0]
    at0 = pre[pre["m"] == 0].set_index("loan_id")
    prior = pre[(pre["m"] < 0) & (pre["m"] >= -12)]
    before = pre[pre["m"] < 0]
    at_m1 = pre[pre["m"] == -1].set_index("loan_id")

    f = pd.DataFrame(index=at0.index)
    f["entry_period"] = at0["entry_period"]
    f["entry_dq"] = at0["dq"]
    f["loan_age"] = at0["loan_age"]
    f["current_upb"] = at0["current_upb"]
    f["interest_bearing_upb"] = at0["interest_bearing_upb"]
    f["deferred_upb"] = at0["non_interest_bearing_upb"]
    f["current_rate"] = at0["current_interest_rate"]
    f["remaining_months"] = at0["remaining_months"]
    f["estimated_ltv"] = at0["estimated_ltv"]
    f["disaster_flag"] = at0["disaster_delinquency"].eq("Y")
    f["months_dq30_prior12"] = (prior["dq"] >= 1).groupby(prior["loan_id"]).sum()
    f["max_dq_prior12"] = prior.groupby("loan_id")["dq"].max()
    f["months_observed_prior12"] = prior.groupby("loan_id").size()
    f["ever_dq30_before"] = (before["dq"] >= 1).groupby(before["loan_id"]).any()
    f["modified_before"] = before["start_mod"].groupby(before["loan_id"]).any()
    f["deferred_before"] = before["start_deferral"].groupby(before["loan_id"]).any()
    f["plan_at_m_minus1"] = at_m1["borrower_assistance_plan"].notna()
    f["relief_prior"] = f[["modified_before", "deferred_before", "plan_at_m_minus1"]].fillna(False).any(axis=1)
    f["terminated_at_entry"] = at0["zero_balance_code"].notna() | at0["dq"].ge(99)
    for c in ["months_dq30_prior12", "months_observed_prior12"]:
        f[c] = f[c].fillna(0).astype(int)
    for c in ["ever_dq30_before", "modified_before", "deferred_before", "plan_at_m_minus1"]:
        f[c] = f[c].fillna(False).astype(bool)

    # ---------------- outcomes: m >= 1 ----------------
    post = p[(p["m"] >= 1) & (p["m"] <= HORIZON)].copy()
    pl, pm = post["loan_id"], post["m"]
    zb = post["zero_balance_code"]
    cur = post["dq"].eq(0)
    # length of the current run of consecutive "current" months
    run_id = (~cur).groupby(pl).cumsum()
    post["cur_run"] = cur.groupby([pl, run_id]).cumsum().where(cur, 0)

    o = pd.DataFrame(index=f.index)
    # 180+ days late counts only outside assistance-plan months: missed payments during
    # forbearance / repayment / trial plans still accrue as delinquency (mechanical, not default).
    in_plan = post["borrower_assistance_plan"].notna()
    o["m_default"] = _first_m(zb.isin(DEFAULT_ZB) | (post["dq"].ge(6) & ~in_plan), pm, pl)
    o["m_dq180_any"] = _first_m(post["dq"].ge(6), pm, pl)
    o["m_default_strict"] = _first_m(zb.isin(DEFAULT_ZB), pm, pl)
    o["m_prepaid"] = _first_m(zb.eq("01"), pm, pl)
    o["m_recovered"] = _first_m(zb.eq("16") | post["cur_run"].ge(CURE_RUN), pm, pl)
    o["m_cure6"] = _first_m(post["cur_run"].ge(CURE_RUN), pm, pl)
    o["m_exit"] = _first_m(zb.notna(), pm, pl)
    o["defect_96"] = zb.eq("96").groupby(pl).any()
    o["last_m"] = p.groupby("loan_id")["m"].max()
    o["defect_96"] = o["defect_96"].fillna(False).astype(bool)
    o["followup_complete"] = o["last_m"].ge(HORIZON) | o["m_exit"].notna()

    def before_other(a, *others):
        """Flag loans whose event ``a`` happens no later than the others.

        Args:
            a (str): Column of ``o`` holding the event month.
            *others (str): Columns of ``o`` holding competing event
                months.

        Returns:
            pd.Series: Boolean per loan; True if ``a`` is observed and
                each other event is missing or not earlier (ties go
                to ``a``).
        """
        ok = o[a].notna()
        for b in others:
            ok &= o[b].isna() | (o[a] <= o[b])
        return ok

    o["default_24"] = before_other("m_default", "m_prepaid")
    o["default_strict_24"] = before_other("m_default_strict", "m_prepaid")
    o["recovered_24"] = before_other("m_recovered", "m_default", "m_prepaid")
    o["prepaid_24"] = before_other("m_prepaid", "m_default")

    # ---------------- treatment: starts in months 0..3 ----------------
    lo, hi = TREAT_WINDOW
    win = p[p["m"].between(lo, hi)]
    t = pd.DataFrame(index=f.index)
    for name, col in [("treated", "start_any"), ("treated_mod", "start_mod"), ("treated_deferral", "start_deferral"),
                      ("treated_plan", "start_plan"), ("treated_forbearance", "start_forbearance")]:
        t[name] = win[col].groupby(win["loan_id"]).any()
    t = t.fillna(False).astype(bool)
    t["treat_month"] = _first_m(win["start_any"], win["m"], win["loan_id"])
    # which plan started first in the window: F forbearance, R repayment, T trial (path to modification)
    starts = win[win["start_plan"]]
    t["treat_plan_type"] = starts.groupby("loan_id")["borrower_assistance_plan"].first().reindex(t.index)
    # landmark: still active and not in default at month 3
    t["active_at_landmark"] = (o["last_m"] >= LANDMARK) & (o["m_exit"].isna() | (o["m_exit"] > LANDMARK)) & (
        o["m_default"].isna() | (o["m_default"] > LANDMARK))
    t["default_4_24"] = t["active_at_landmark"] & o["m_default"].between(LANDMARK + 1, HORIZON) & before_other("m_default", "m_prepaid")
    t["default_strict_4_24"] = t["active_at_landmark"] & o["m_default_strict"].between(LANDMARK + 1, HORIZON) & before_other("m_default_strict", "m_prepaid")
    t["cure6_4_24"] = t["active_at_landmark"] & o["m_cure6"].between(LANDMARK + 1, HORIZON) & before_other("m_cure6", "m_default", "m_prepaid")

    out = f.join(o).join(t)

    # ---------------- origination features ----------------
    og = orig.set_index("loan_id")
    out = out.join(og, how="left")
    out["vintage"] = vintage
    out["sample_weight"] = weight
    out["entry_year"] = out["entry_period"].dt.year
    out["upb_paid_share"] = 1 - out["current_upb"] / out["orig_upb"]
    out["rate_change"] = out["current_rate"] - out["orig_interest_rate"]
    out["era"] = pd.cut(out["entry_year"], [1998, 2007, 2013, 2019, 2022, 2100],
                        labels=["1999-2007", "2008-2013", "2014-2019", "2020-2022", "2023+"]).astype(str)

    keep = ~out["terminated_at_entry"] & ~out["defect_96"]
    return out[keep].reset_index().rename(columns={"index": "loan_id"})


def build_vintage(year: int) -> pd.DataFrame:
    """Build cohort rows for one vintage from the cached Parquet files.

    The sample weight is the vintage's true loan count (from
    docs/vintage_loan_counts.csv) divided by the number of distinct
    loans in the origination sample.

    Args:
        year (int): Origination year (vintage).

    Returns:
        pd.DataFrame: Cohort rows as returned by ``build_from_frames``.
    """
    counts = pd.read_csv(REPO / "docs" / "vintage_loan_counts.csv", index_col="vintage")["loan_count"]
    perf = read_typed(year, "perf", PERF_COLS)
    orig = read_typed(year, "orig", ORIG_COLS)
    weight = counts.loc[year] / orig["loan_id"].nunique()
    return build_from_frames(perf, orig, year, weight)


def main(argv: list[str] | None = None) -> int:
    """Build the cohort for the given vintages and write it to Parquet.

    Vintages that fail to load are skipped with a message on stderr.
    Writes <cache>/cohort.parquet.

    Args:
        argv (list[str] | None): Vintage years as strings; None reads
            ``sys.argv``.

    Returns:
        int: Exit code, 0 on success, 1 if no vintage was loaded.
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("years", nargs="+", type=int)
    args = ap.parse_args(argv)
    parts = []
    for y in args.years:
        t0 = time.time()
        try:
            part = build_vintage(y)
        except (L.SFLLoadError, FileNotFoundError) as exc:
            print(f"[skip {y}] {exc}", file=sys.stderr)
            continue
        parts.append(part)
        print(f"{y}: {len(part):,} distressed loans ({time.time() - t0:.0f}s)", flush=True)
    if not parts:
        return 1
    cohort = pd.concat(parts, ignore_index=True)
    out = cache_dir() / "cohort.parquet"
    cohort.to_parquet(out, index=False)
    print(f"wrote {out}: {len(cohort):,} rows x {cohort.shape[1]} cols")
    return 0


if __name__ == "__main__":
    sys.exit(main())
