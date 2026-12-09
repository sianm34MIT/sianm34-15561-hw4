"""Economic context features for each loan, as known in the month it first went 60+ days late.

Publication lags (so no feature uses data released after the entry month):
  state house price index (FHFA, quarterly)  usable 5 months after the quarter starts
                                              (Q1 = Jan-Mar is published in late May)
  state unemployment rate (BLS LAUS)          usable 2 months later
  30-year mortgage rate (Freddie Mac PMMS)    previous month's average

Features:
  hpi_change_since_orig   house prices in the state since origination (latest published index at entry
                          vs the index for the origination quarter)
  mtm_ltv                 mark-to-market loan-to-value: balance at entry / (original value x house price change)
  hpi_change_12m          latest published 12-month change in state house prices
  unemp_rate              latest published state unemployment rate
  unemp_change_12m        change in that rate over 12 months (percentage points)
  rate_incentive          loan rate at entry minus the market 30-year rate (refinancing incentive)
"""

from __future__ import annotations

import numpy as np
import pandas as pd

import econ_data as E

HPI_LAG_MONTHS = 5   # from quarter start to publication
UR_LAG_MONTHS = 2
RATE_LAG_MONTHS = 1
ECON_FEATURES = ["hpi_change_since_orig", "mtm_ltv", "hpi_change_12m", "unemp_rate", "unemp_change_12m",
                 "rate_incentive"]


def _month(s: pd.Series) -> pd.Series:
    """Convert dates to monthly periods.

    Args:
        s (pd.Series): Dates or date-like values.

    Returns:
        pd.Series: Monthly periods (freq "M"), same index as s.
    """
    return pd.to_datetime(s).dt.to_period("M")


def load_panels(read=E.read_series):
    """Build lagged lookup tables of the FRED series.

    States whose series is missing (e.g. Puerto Rico's house price
    index) are left out, so their features become NaN.

    Args:
        read (Callable[[str], pd.Series]): Reader returning a series
            indexed by date for a FRED ID; tests pass a fake.

    Returns:
        tuple: (hpi_quarter, hpi_known, unemp_known, rate_known):
            hpi_quarter (dict[str, pd.Series]): state -> index by
                quarter-start month, no lag (used for origination).
            hpi_known (dict[str, pd.Series]): state -> index keyed by
                first month it is usable (quarter start + 5 months);
                look up as-of.
            unemp_known (dict[str, pd.Series]): state -> unemployment
                rate (%) keyed by month usable (data month + 2).
            rate_known (pd.Series): monthly mean 30-year rate (%)
                keyed by the following month.

    Raises:
        econ_data.EconDataError: If the MORTGAGE30US file is missing.
    """
    hq, hk, uk = {}, {}, {}
    for st in E.STATES:
        try:
            h = read(f"{st}STHPI")
            h.index = h.index.to_period("M")
            hq[st] = h
            pub = h.copy()
            pub.index = pub.index + HPI_LAG_MONTHS
            hk[st] = pub  # looked up as-of, so the latest published quarter carries forward
        except E.EconDataError:
            pass
        try:
            u = read(f"{st}UR")
            u.index = u.index.to_period("M") + UR_LAG_MONTHS
            uk[st] = u
        except E.EconDataError:
            pass
    r = read("MORTGAGE30US")
    r = r.groupby(r.index.to_period("M")).mean()
    r.index = r.index + RATE_LAG_MONTHS
    return hq, hk, uk, r


def _lookup(table: dict, states: pd.Series, months: pd.Series, asof: bool) -> np.ndarray:
    """Look up each row's state series at its month.

    Args:
        table (dict): State code -> pd.Series indexed by monthly
            Period.
        states (pd.Series): State code per row.
        months (pd.Series): Monthly Period per row, positionally
            aligned with states.
        asof (bool): If True, take the latest value at or before the
            month; if False, require an exact month match.

    Returns:
        np.ndarray: Float array of len(states); NaN where the state is
            not in table or no value matches.
    """
    out = np.full(len(states), np.nan)
    st_arr, m_arr = states.to_numpy(), months
    for st, ser in table.items():
        idx = np.flatnonzero(st_arr == st)
        if not len(idx):
            continue
        m = pd.PeriodIndex(m_arr.iloc[idx], freq="M")
        if asof:
            pos = ser.index.searchsorted(m, side="right") - 1
            vals = np.where(pos >= 0, ser.to_numpy()[np.clip(pos, 0, None)], np.nan)
        else:
            vals = ser.reindex(m).to_numpy()
        out[idx] = vals
    return out


def add_econ_features(c: pd.DataFrame, panels=None) -> pd.DataFrame:
    """Add the ECON_FEATURES columns to a cohort, as known at entry.

    Origination month is taken as two months before the first payment.
    If the origination quarter's house price index was not yet
    published at entry, the change since origination is set to 0.
    House price changes are proportions (0.10 = +10%); mtm_ltv is in
    percent; unemp_rate is in percent and unemp_change_12m and
    rate_incentive in percentage points. Unknown states get NaN.

    Args:
        c (pd.DataFrame): Cohort with property_state, entry_period,
            first_payment_date, orig_upb, orig_ltv (%), current_upb
            and current_rate (%).
        panels (tuple | None): Output of load_panels; None loads it
            from the saved FRED files.

    Returns:
        pd.DataFrame: A copy of c with the six feature columns added.

    Raises:
        econ_data.EconDataError: If panels is None and the mortgage
            rate file is missing.
    """
    hq, hk, uk, rate = panels or load_panels()
    c = c.copy()
    st = c["property_state"].astype("string").fillna("")
    entry = _month(c["entry_period"])
    orig_m = _month(c["first_payment_date"]) - 2           # first payment is ~2 months after closing
    orig_q = orig_m.dt.asfreq("Q").dt.asfreq("M", how="start")  # first month of the origination quarter

    hpi_orig = _lookup(hq, st, orig_q, asof=False)
    hpi_now = _lookup(hk, st, entry, asof=True)
    # No look-ahead: if the origination quarter's index was not yet published at entry,
    # the latest published index is the best known value, so the change since origination is 0.
    orig_published = (orig_q + HPI_LAG_MONTHS <= entry).to_numpy(dtype=bool, na_value=False)
    hpi_orig = np.where(orig_published, hpi_orig, hpi_now)
    hpi_12 = _lookup(hk, st, entry - 12, asof=True)
    c["hpi_change_since_orig"] = hpi_now / hpi_orig - 1
    value_orig = c["orig_upb"].astype(float) / (c["orig_ltv"].astype(float) / 100)
    c["mtm_ltv"] = 100 * c["current_upb"].astype(float) / (value_orig * (1 + c["hpi_change_since_orig"]))
    c["hpi_change_12m"] = hpi_now / hpi_12 - 1
    u_now = _lookup(uk, st, entry, asof=True)
    u_12 = _lookup(uk, st, entry - 12, asof=True)
    c["unemp_rate"] = u_now
    c["unemp_change_12m"] = u_now - u_12
    pos = rate.index.searchsorted(pd.PeriodIndex(entry, freq="M"), side="right") - 1
    mkt = np.where(pos >= 0, rate.to_numpy()[np.clip(pos, 0, None)], np.nan)
    c["rate_incentive"] = c["current_rate"].astype(float) - mkt
    return c
