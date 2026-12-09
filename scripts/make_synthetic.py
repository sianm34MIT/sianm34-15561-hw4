"""Generate a SYNTHETIC (made-up) loan dataset in the Freddie Mac SFLLD sample layout.

Freddie Mac's terms do not allow sharing their loan-level data, so this script lets anyone run the whole
pipeline without it. Every value is drawn from random distributions; nothing is read, copied or sampled from
real Freddie Mac files. The only inputs are the public FRED series already committed in data/external/
(state house price index {ST}STHPI, state unemployment {ST}UR, 30-year mortgage rate MORTGAGE30US), used as
the economic background the synthetic loans live in. Results computed on this data mean nothing about real
mortgages; they only show that the code runs and that it finds relationships that were planted on purpose.

Output: one sample_YYYY.zip per vintage in --out, each holding headerless pipe-delimited
sample_orig_YYYY.txt (31 fields) and sample_perf_YYYY.txt (35 fields), field order from
docs/sfl_file_layout/schema.csv. Dates are yyyymm, codes are strings ("01" prepaid, "0"/"1"/.../"RA"
delinquency, ...). A few missing-value codes are planted (FICO 9999, DTI 999, LTV 999, ELTV 999, ...)
so load_sfl's sentinel recoding is exercised. Monthly performance runs from the first payment month until
payoff, a default exit, or 2026-06.

Planted relationships (the "truth" the pipeline should find):
  1. Missing a payment. Each month a current loan misses a payment with probability
         sigmoid(z - 4.3),   z = z0 + z_t
         z0  = 0.9 (LTV - 80)/10 + 1.0 (720 - FICO)/50 + 0.35 (DTI - 35)/10 + 0.3 [investor]
               - 0.2 [two borrowers] + frailty,   frailty ~ N(0, 0.6) (unobserved)
         z_t = -4 x (12-month change in the state house price index)
               + 0.8 x clip((mark-to-market LTV - 90)/20, 0, 2) + 0.12 x (state unemployment - 5.5)
               + 1.0 during Apr-Dec 2020 (COVID shock)
     So higher LTV, lower FICO and falling state house prices raise the chance of going 30, then 60+ days late.
  2. Rolling deeper / curing. A late loan (not in a relief plan) rolls one month deeper with probability
     (0.25 + 0.6 s) and cures to current with probability 0.22 (1 - s), s = sigmoid(1.5 (z - 1)); otherwise
     it stays at the same depth. At 6+ months late it exits through a default code (03 ~55%, 09 ~30% with
     status RA, 02 ~10%, 15 ~5%) with probability 0.10 a month. The same risk drivers therefore also raise default.
  3. Relief and selection. From Jan 2014 (when borrower assistance plans start being reported), a loan 60+
     days late in its first 4 months of distress (m = 0..3) is offered relief each month with probability
         sigmoid(-2.6 + 2.0 (risk_pct - 0.5) + 0.3 (months late - 2) + 0.3 frailty + servicer_noise)
     (+1.5 during Apr 2020 - Dec 2021), and with a quarter of that odds later (months 4..12).
     risk_pct = percentile of the OBSERVED part of z0 (FICO, LTV, DTI, occupancy, borrowers) among all loans;
     servicer_noise ~ N(0, 0.6) per loan. So relief goes disproportionately to riskier borrowers (selection on
     observed risk), plus a little selection on the unobserved frailty. Relief type: direct modification
     (flag Y) 4%, direct payment deferral (flag C) 4%, else trial plan T with probability 0.25 + 0.35
     risk_pct, repayment plan R (more likely at 2 months late), otherwise forbearance F (mostly F in 2020-21).
     Plan mechanics: F lasts 3-6 months (6-12 in 2020-21) with missed payments still accruing, then 60%
     resolve with a payment deferral (flag C, arrears moved to non-interest-bearing UPB, status back to 0);
     R lasts 3-6 months and the borrower catches up ~one payment a month; T lasts 3 months, then 60% become a
     modification (flag Y, rate cut by 2 points, status back to 0). Modification / deferral flags show Y/C in
     the month they happen and P afterwards. 2009-2013 loans can get direct modifications only (no plans
     reported then).
  4. PLANTED BENEFIT. From the month relief starts, the loan's roll-deeper probability is multiplied by
     (1 - b), its cure probability by (1 + b), and its later miss probability by (1 - b/2), where
         b = 0.15 + 0.45 risk_pct        (0.15 for the safest loans, 0.6 for the riskiest)
     So relief cuts default probability, and more for high-risk loans (both because b rises with risk and
     because their baseline default rate is higher). The plan mechanics above (arrears reset on deferral /
     modification) add to the benefit.
  The hazards are deliberately much higher than in real Freddie Mac data (about 28% of synthetic loans ever
  go 60+ days late), so a 2,000-loans-per-year sample still fills every model split and relief group.
  With the defaults (seed 561), src/relief_summary.py shows relief borrowers defaulting far less than
  same-risk no-relief borrowers, with the largest gap in the highest risk bands.
  Other exits: prepayment (code 01; refinance incentive vs the market rate + turnover), reperforming sale of
  modified current loans (16), a few defect settlements (96) among distressed loans.

Usage:
    python scripts/make_synthetic.py --out C:\\path\\to\\synth_raw                 # 2003-2024, 2,000 loans/year
    python scripts/make_synthetic.py --out DIR --years 2006 2016 --loans 300 --seed 1
"""

from __future__ import annotations

import argparse
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv

REPO = Path(__file__).resolve().parents[1]
EXT = REPO / "data" / "external"
SCHEMA = REPO / "docs" / "sfl_file_layout" / "schema.csv"
END_YYYYMM = (2026, 6)          # last performance month
PLAN_START = (2014, 1)          # borrower assistance plans reported from here
MOD_START = (2009, 1)           # direct modifications (HAMP era) from here
COVID = ((2020, 4), (2020, 12))
COVID_RELIEF = ((2020, 4), (2021, 12))

# planted-hazard constants (see the module docstring). Deliberately far more distress than real
# Freddie Mac loans, so a 2,000-loans-per-year sample still gives every model split enough cases.
MISS_SHIFT = 4.3          # monthly miss probability = sigmoid(z - MISS_SHIFT)
COVID_SHOCK = 1.0         # added to z in Apr-Dec 2020
ROLL_BASE, ROLL_SLOPE = 0.25, 0.6
CURE_BASE = 0.22
ROLL_SHIFT, ROLL_STEEP = 1.0, 1.5   # s = sigmoid(ROLL_STEEP (z - ROLL_SHIFT))
BENEFIT_MIN, BENEFIT_RISK = 0.15, 0.45   # b = BENEFIT_MIN + BENEFIT_RISK risk_pct
F_ACCRUE = 0.5            # chance a forbearance month adds a missed payment
PLAN_SUCCESS = 0.6        # share of F / T plans that end in a deferral / modification

# rough population weights; PR has no FHFA state index (its loans get missing house-price features)
STATE_WEIGHTS = {
    "CA": 39, "TX": 30, "FL": 22, "NY": 19.5, "PA": 13, "IL": 12.5, "OH": 11.8, "GA": 11, "NC": 10.8, "MI": 10,
    "NJ": 9.3, "VA": 8.7, "WA": 7.8, "AZ": 7.4, "TN": 7, "MA": 7, "IN": 6.8, "MO": 6.2, "MD": 6.2, "WI": 5.9,
    "CO": 5.8, "MN": 5.7, "SC": 5.3, "AL": 5.1, "LA": 4.6, "KY": 4.5, "OR": 4.2, "OK": 4, "CT": 3.6, "UT": 3.4,
    "IA": 3.2, "NV": 3.2, "AR": 3, "MS": 2.9, "KS": 2.9, "NM": 2.1, "NE": 2, "ID": 1.9, "WV": 1.8, "HI": 1.4,
    "NH": 1.4, "ME": 1.4, "MT": 1.1, "RI": 1.1, "DE": 1, "SD": 0.9, "ND": 0.8, "AK": 0.7, "DC": 0.7, "VT": 0.65,
    "WY": 0.58, "PR": 0.3,
}
SELLERS = ["Synthetic Bank A", "Synthetic Bank B", "Example Mortgage Co", "Placeholder Lending", "Other sellers"]
SERVICERS = ["Synthetic Servicing A", "Synthetic Servicing B", "Example Loan Services", "Other servicers"]
ZB_CODES = ["", "01", "02", "03", "09", "15", "16", "96"]   # index 0 = none
ZB_DEFAULT = [2, 3, 4, 5]                                      # 02, 03, 09, 15


def sigmoid(x):
    """Apply the logistic function elementwise.

    Args:
        x (float | np.ndarray): Log-odds.

    Returns:
        float | np.ndarray: 1 / (1 + exp(-x)), in (0, 1), same shape
        as x.
    """
    return 1.0 / (1.0 + np.exp(-x))


def month_index(year, month, base_year):
    """Convert calendar year and month to a month index.

    Args:
        year (int | np.ndarray): Calendar year(s).
        month (int | np.ndarray): Calendar month(s), 1-12.
        base_year (int): Year whose January is month index 0.

    Returns:
        np.ndarray: Months since January of base_year (0-d array for
        scalar inputs).
    """
    return (np.asarray(year) - base_year) * 12 + np.asarray(month) - 1


def schema_names(file_type: str) -> list[str]:
    """Read the field names of one file type from schema.csv.

    Args:
        file_type (str): Value of the schema's "file" column, "orig"
            or "perf".

    Returns:
        list[str]: Field names sorted by their "position" column.
    """
    s = pd.read_csv(SCHEMA, dtype=str)
    s = s[s["file"] == file_type].assign(position=lambda d: d["position"].astype(int)).sort_values("position")
    return s["name"].tolist()


# ---------------------------------------------------------------- economic background (public FRED series)
def _monthly(path: Path, months: pd.PeriodIndex) -> np.ndarray | None:
    """Load a FRED CSV as a monthly series aligned to `months`.

    Values in the same month are averaged (e.g. weekly mortgage
    rates); gaps are forward-filled, and months before the first
    observation are back-filled.

    Args:
        path (Path): FRED CSV with "date" and "value" columns;
            non-numeric values are treated as missing.
        months (pd.PeriodIndex): Monthly periods to return values for.

    Returns:
        np.ndarray | None: Float array of length len(months), or None
        if the file does not exist.
    """
    if not path.exists():
        return None
    df = pd.read_csv(path)
    s = pd.Series(pd.to_numeric(df["value"], errors="coerce").to_numpy(),
                  index=pd.to_datetime(df["date"]).dt.to_period("M")).dropna()
    s = s.groupby(level=0).mean()
    return s.reindex(s.index.union(months)).sort_index().ffill().bfill().reindex(months).to_numpy(float)


def load_econ(states: list[str], months: pd.PeriodIndex):
    """Load state house prices, unemployment and the mortgage rate.

    Reads {ST}STHPI.csv, {ST}UR.csv and MORTGAGE30US.csv from
    data/external/. A missing file gives a flat default series: house
    price index 1.0, unemployment 5.5, mortgage rate 6.0.

    Args:
        states (list[str]): Two-letter state codes; row order of the
            state arrays.
        months (pd.PeriodIndex): Monthly periods; column j is month
            index j.

    Returns:
        tuple: (hpi, ur, rate), where hpi (np.ndarray) is the house
        price index, shape (len(states), len(months)); ur
        (np.ndarray) is the unemployment rate in percent, same shape;
        and rate (np.ndarray) is the 30-year mortgage rate in percent,
        shape (len(months),).
    """
    hpi = np.ones((len(states), len(months)))
    ur = np.full((len(states), len(months)), 5.5)
    for i, st in enumerate(states):
        h = _monthly(EXT / f"{st}STHPI.csv", months)
        if h is not None:
            hpi[i] = h
        u = _monthly(EXT / f"{st}UR.csv", months)
        if u is not None:
            ur[i] = u
    rate = _monthly(EXT / "MORTGAGE30US.csv", months)
    if rate is None:
        rate = np.full(len(months), 6.0)
    return hpi, ur, rate


# ---------------------------------------------------------------- origination
def make_orig(rng, years, n_per_year, base_year, end_t, mkt_rate, n_states):
    """Draw synthetic loans and their origination-file fields.

    Each vintage year gets n_per_year loans with a first payment month
    in that year. Borrower and loan traits, the observed risk score,
    frailty and risk_pct follow the module docstring; risk_pct ranks
    the observed score across all loans of all vintages.

    Args:
        rng (np.random.Generator): Random number source.
        years (list[int]): Vintage years, sorted and unique.
        n_per_year (int): Loans per vintage year.
        base_year (int): Year whose January is month index 0.
        end_t (int): Last month index; first payment months are capped
            at it.
        mkt_rate (np.ndarray): Monthly 30-year mortgage rate in
            percent, indexed by month index.
        n_states (int): Number of states; must equal
            len(STATE_WEIGHTS).

    Returns:
        tuple: (orig, loans), where orig (dict) maps each orig-file
        field name to a length-n array of strings (None for blank),
        with planted missing-value codes; and loans (dict) maps
        vintage, fpd_t, orig_t (month indexes), fico, ltv, dti, term,
        upb, rate, state (index into STATE_WEIGHTS), frailty, z0
        (observed score + frailty), risk_pct (0-1), mi, loan_id and
        servicer to length-n arrays of the true, sentinel-free values.
    """
    n = len(years) * n_per_year
    vintage = np.repeat(np.asarray(years), n_per_year)
    fpd_month = rng.integers(1, 13, n)
    fpd_t = np.minimum(month_index(vintage, fpd_month, base_year), end_t)
    late = (vintage >= 2004) & (vintage <= 2007)

    fico = np.clip(rng.normal(745 - 20 * late, 48), 500, 840).round().astype(int)
    ltv_kind = rng.choice(5, n, p=[0.10, 0.30, 0.30, 0.15, 0.15])
    ltv = np.select([ltv_kind == 0, ltv_kind == 1, ltv_kind == 2, ltv_kind == 3],
                    [rng.integers(20, 60, n), rng.integers(40, 80, n), np.full(n, 80), rng.integers(81, 91, n)],
                    rng.integers(91, 98, n))
    cltv = np.minimum(ltv + (rng.random(n) < 0.12) * rng.integers(1, 15, n), 100)
    dti = np.clip(rng.normal(35 + 3 * late, 9), 5, 60).round().astype(int)
    term = rng.choice([360, 180, 240], n, p=[0.8, 0.15, 0.05])
    occ = rng.choice(["P", "I", "S"], n, p=[0.88, 0.08, 0.04])
    purpose = rng.choice(["P", "C", "N"], n, p=[0.45, 0.25, 0.30])
    borrowers = rng.choice([1, 2], n, p=[0.45, 0.55])
    st_names = list(STATE_WEIGHTS)
    w = np.array(list(STATE_WEIGHTS.values()))
    state = rng.choice(n_states, n, p=w / w.sum())
    upb = np.round(np.exp(rng.normal(np.log(150_000) + 0.025 * (vintage - 2000), 0.5)) / 1000) * 1000
    upb = np.clip(upb, 20_000, 1_000_000)
    orig_t = np.clip(fpd_t - 2, 0, None)
    rate = mkt_rate[orig_t] + 0.25 + 0.4 * (720 - fico) / 100 + rng.normal(0, 0.25, n)
    rate = np.clip(np.round(rate * 8) / 8, 1.75, 12.0)
    frailty = rng.normal(0, 0.6, n)
    obs_z = (0.9 * (ltv - 80) / 10 + 1.0 * (720 - fico) / 50 + 0.35 * (dti - 35) / 10
             + 0.3 * (occ == "I") - 0.2 * (borrowers == 2))
    risk_pct = (np.argsort(np.argsort(obs_z)) + 0.5) / n

    # ---- the orig file (strings with planted missing-value codes)
    def with_sentinel(values, code, p):
        """Replace random entries with a missing-value code.

        Args:
            values (np.ndarray): Length-n field values.
            code (str): Missing-value code to plant, e.g. "9999".
            p (float | np.ndarray): Probability of planting the code,
                overall or per loan.

        Returns:
            np.ndarray: Object-dtype copy of values with the code
            planted.
        """
        out = values.astype(object)
        out[rng.random(n) < p] = code
        return out

    yyyymm = lambda t: (base_year + t // 12) * 100 + t % 12 + 1  # noqa: E731
    maturity_t = fpd_t + term - 1
    mi = np.where(ltv > 80, rng.choice([12, 25, 30, 35], n), 0)
    fthb = np.where(purpose == "P", rng.choice(["Y", "N"], n, p=[0.3, 0.7]), "N")
    harp = np.where((vintage >= 2010) & (vintage <= 2017) & (purpose == "N") & (ltv > 80) & (rng.random(n) < 0.3),
                    "Y", None)
    seq = np.zeros(n, int)
    for y in years:
        m = vintage == y
        seq[m] = np.arange(m.sum()) + 1
    quarter = (fpd_month - 1) // 3 + 1
    loan_id = np.array([f"S{v % 100:02d}Q{q}{s:07d}" for v, q, s in zip(vintage, quarter, seq)])
    msa = np.where(rng.random(n) < 0.12, None, (rng.integers(1000, 4999, n) * 10).astype(str))

    orig = {
        "classic_fico": with_sentinel(fico.astype(str), "9999", 0.005),
        "first_payment_date": yyyymm(fpd_t).astype(str),
        "first_time_homebuyer": with_sentinel(fthb, "9", 0.01),
        "maturity_date": yyyymm(maturity_t).astype(str),
        "msa": msa,
        "mi_pct": with_sentinel(mi.astype(str), "999", 0.002),
        "num_units": with_sentinel(rng.choice(["1", "2", "3", "4"], n, p=[0.97, 0.02, 0.005, 0.005]), "99", 0.001),
        "occupancy_status": with_sentinel(occ, "9", 0.001),
        "orig_cltv": with_sentinel(cltv.astype(str), "999", 0.003),
        "orig_dti": with_sentinel(dti.astype(str), "999", np.where(vintage < 2008, 0.03, 0.005)),
        "orig_upb": upb.astype(int).astype(str),
        "orig_ltv": with_sentinel(ltv.astype(str), "999", 0.001),
        "orig_interest_rate": np.char.mod("%.3f", rate),
        "channel": with_sentinel(rng.choice(["R", "B", "C", "T"], n, p=[0.5, 0.15, 0.3, 0.05]), "9", 0.005),
        "prepayment_penalty": np.full(n, "N"),
        "amortization_type": np.full(n, "FRM"),
        "property_state": np.array(st_names)[state],
        "property_type": with_sentinel(rng.choice(["SF", "PU", "CO", "MH", "CP"], n, p=[0.65, 0.2, 0.12, 0.02, 0.01]),
                                       "99", 0.002),
        "postal_code": with_sentinel(np.char.add(rng.integers(100, 999, n).astype(str), "00"), "000", 0.002),
        "loan_id": loan_id,
        "loan_purpose": with_sentinel(purpose, "9", 0.001),
        "orig_loan_term": term.astype(str),
        "num_borrowers": with_sentinel(borrowers.astype(str), "99", 0.002),
        "seller_name": rng.choice(SELLERS, n),
        "super_conforming": np.where((vintage >= 2009) & (upb > 450_000), "Y", None),
        "pre_harp_loan_id": np.full(n, None),
        "special_eligibility_program": np.full(n, "9"),
        "harp_indicator": harp,
        "property_valuation_method": np.where(vintage >= 2017, rng.choice(["1", "2", "3"], n, p=[0.1, 0.85, 0.05]), "9"),
        "interest_only": np.full(n, "N"),
        "vantagescore_4": np.full(n, "9999"),
    }
    loans = dict(vintage=vintage, fpd_t=fpd_t, orig_t=orig_t, fico=fico, ltv=ltv, dti=dti, term=term, upb=upb,
                 rate=rate, state=state, frailty=frailty, z0=obs_z + frailty, risk_pct=risk_pct, mi=mi,
                 loan_id=loan_id, servicer=rng.choice(SERVICERS, n))
    return orig, loans


# ---------------------------------------------------------------- monthly performance simulation
def simulate(rng, L, base_year, end_t, hpi, ur, mkt_rate):
    """Simulate monthly performance of every loan.

    Runs month by month from the earliest first payment month to
    end_t, applying the planted miss, roll, cure, default-exit, relief
    and prepayment rules of the module docstring. Each loan has a row
    from its first payment month through its zero-balance month (or
    end_t); nothing happens in the first month (age 0).

    Args:
        rng (np.random.Generator): Random number source.
        L (dict): Loan arrays from make_orig (its second return value).
        base_year (int): Year whose January is month index 0.
        end_t (int): Last month index to simulate.
        hpi (np.ndarray): House price index, shape (states, months).
        ur (np.ndarray): Unemployment rate in percent, shape (states,
            months).
        mkt_rate (np.ndarray): 30-year mortgage rate in percent per
            month index.

    Returns:
        dict: Loan-month arrays sorted by loan then month: i (loan
        index into L), t (month index), upb, dq (months late; 99 =
        REO acquisition, written as RA), age, rem (months remaining),
        mod (0 none, 1 modified this month, 2 earlier), zb (index into
        ZB_CODES, 0 = none), rate (percent), nib (non-interest-bearing
        UPB), deferral (0/1/2 like mod), eltv (mark-to-market LTV,
        NaN before 2017), removal (UPB at exit, else NaN), plan (0
        none, 1 F, 2 R, 3 T), cum_mod and mod_cost (modification
        costs; mod_cost is NaN except in the modification month).
    """
    n = len(L["fpd_t"])
    t_plan = month_index(*PLAN_START, base_year)
    t_mod = month_index(*MOD_START, base_year)
    t_cv = [month_index(*m, base_year) for m in COVID]
    t_cvr = [month_index(*m, base_year) for m in COVID_RELIEF]
    t_eltv = month_index(2017, 1, base_year)

    active = np.zeros(n, bool)
    upb = L["upb"].astype(float).copy()
    rate = L["rate"].astype(float).copy()
    nib = np.zeros(n)
    dq = np.zeros(n, int)
    plan = np.zeros(n, int)          # 0 none, 1 F, 2 R, 3 T
    plan_left = np.zeros(n, int)
    relieved = np.zeros(n, bool)
    modded = np.zeros(n, bool)
    deferred = np.zeros(n, bool)
    entry_t = np.full(n, -1)
    cum_mod_cost = np.zeros(n)
    b = BENEFIT_MIN + BENEFIT_RISK * L["risk_pct"]
    offer_noise = rng.normal(0, 0.6, n) + 0.3 * L["frailty"]
    value0 = L["upb"] / (L["ltv"] / 100)
    hpi0 = hpi[L["state"], L["orig_t"]]
    rows = []

    for t in range(int(L["fpd_t"].min()), end_t + 1):
        new = L["fpd_t"] == t
        active |= new
        idx = np.flatnonzero(active)
        if not len(idx):
            continue
        k = len(idx)
        st = L["state"][idx]
        age = t - L["fpd_t"][idx]
        rem = L["term"][idx] - age
        first = age == 0
        d, p, pl = dq[idx].copy(), plan[idx].copy(), plan_left[idx].copy()
        prev_d = d.copy()
        zb = np.zeros(k, int)
        mod_now = np.zeros(k, bool)
        def_now = np.zeros(k, bool)
        u = rng.random(k)

        # risk this month
        hpi12 = hpi[st, t] / hpi[st, max(t - 12, 0)] - 1
        mtm = 100 * upb[idx] / (value0[idx] * hpi[st, t] / hpi0[idx])
        z = (L["z0"][idx] - 4.0 * hpi12 + 0.8 * np.clip((mtm - 90) / 20, 0, 2) + 0.12 * (ur[st, t] - 5.5)
             + COVID_SHOCK * (t_cv[0] <= t <= t_cv[1]))
        bb = np.where(relieved[idx], b[idx], 0.0)

        # A: current, not in a plan -> prepay, mature, reperforming sale, or miss a payment
        a = ~first & (p == 0) & (d == 0)
        incentive = rate[idx] - mkt_rate[t]
        smm = (0.004 + 0.04 * sigmoid(3 * (incentive - 0.8))) * np.minimum((age + 1) / 24, 1) * np.where(modded[idx], 0.3, 1)
        prepay = a & ((u < smm) | (rem <= 0))
        zb[prepay] = 1
        rps = a & ~prepay & modded[idx] & (rng.random(k) < 0.003)
        zb[rps] = 6
        miss = a & (zb == 0) & (rng.random(k) < sigmoid(z - MISS_SHIFT) * (1 - bb / 2))
        d[miss] = 1

        # B: late, not in a plan -> default exit, sale, roll deeper, cure, or stay
        lt = ~first & (p == 0) & (prev_d >= 1)
        s = sigmoid(ROLL_STEEP * (z - ROLL_SHIFT))
        roll = (ROLL_BASE + ROLL_SLOPE * s) * (1 - bb)
        cure = np.minimum(CURE_BASE * (1 - s) * (1 + bb), 0.95 - roll)
        fc = lt & (prev_d >= 6) & (rng.random(k) < 0.10)
        zb[fc] = rng.choice(ZB_DEFAULT, fc.sum(), p=[0.10, 0.55, 0.30, 0.05])
        sale = lt & ~fc & (rng.random(k) < 0.008)
        zb[sale] = 1
        go = lt & (zb == 0)
        d[go & (u < roll)] += 1
        d[go & (u >= roll) & (u < roll + cure * np.where(prev_d >= 6, 0.3, 1))] = 0

        # C: in a plan
        inp = ~first & (p > 0)
        pl[inp] -= 1
        f = inp & (p == 1)
        d[f & (u < F_ACCRUE)] += 1
        r = inp & (p == 2)
        d[r & (u < 0.6)] = np.maximum(d[r & (u < 0.6)] - 1, 0)
        tr = inp & (p == 3)
        d[tr & (u > 0.85)] += 1
        ending = inp & ((pl <= 0) | ((p == 2) & (d == 0)))
        success = ending & (rng.random(k) < PLAN_SUCCESS)
        def_now |= success & (p == 1)
        mod_now |= success & (p == 3)
        p[ending] = 0

        # defect settlements among distressed loans
        zb[(zb == 0) & (d >= 2) & (rng.random(k) < 0.0005)] = 7

        # distress entry and relief offers
        alive = zb == 0
        et = entry_t[idx]
        newly = alive & (d >= 2) & (et < 0)
        et[newly] = t
        entry_t[idx] = et
        m = t - et
        elig = alive & (d >= 2) & (p == 0) & ~relieved[idx] & (et >= 0) & (m <= 12) & ~mod_now & ~def_now
        covid_r = t_cvr[0] <= t <= t_cvr[1]
        if t >= t_mod:
            logit = (-2.6 + 2.0 * (L["risk_pct"][idx] - 0.5) + 0.3 * (d - 2) + offer_noise[idx] + 1.5 * covid_r
                     + np.where(m <= 3, 0, np.log(0.25)))
            offer = elig & (rng.random(k) < sigmoid(logit))
            if t < t_plan:   # 2009-2013: only (unreported-trial) modifications, at lower odds
                offer &= rng.random(k) < 0.4
                mod_now |= offer
            else:
                v = rng.random(k)
                rp = L["risk_pct"][idx]
                direct_mod = offer & (v < 0.04)
                direct_def = offer & (v >= 0.04) & (v < 0.08)
                rest = offer & (v >= 0.08)
                w = rng.random(k)
                p_t = np.where(covid_r, 0.05, 0.25 + 0.35 * rp)
                p_r = np.where(covid_r, 0.05, np.where(d == 2, 0.35, 0.15))
                new_t = rest & (w < p_t)
                new_r = rest & (w >= p_t) & (w < p_t + p_r)
                new_f = rest & ~new_t & ~new_r
                mod_now |= direct_mod
                def_now |= direct_def
                p[new_f], p[new_r], p[new_t] = 1, 2, 3
                pl[new_f] = np.where(covid_r, rng.integers(6, 13, k), rng.integers(3, 7, k))[new_f]
                pl[new_r] = rng.integers(3, 7, k)[new_r]
                pl[new_t] = 3
            relieved[idx[offer]] = True

        # relief events that reset the arrears
        sched = upb[idx] * (rate[idx] / 1200) / (1 - (1 + rate[idx] / 1200) ** -np.maximum(rem, 1))
        if def_now.any():
            j = idx[def_now]
            nib[j] += np.minimum(d[def_now], 12) * sched[def_now]
            d[def_now] = 0
            deferred[j] = True
            relieved[j] = True
        if mod_now.any():
            j = idx[mod_now]
            rate[j] = np.maximum(np.round((rate[j] - 2) * 8) / 8, 2.0)
            nib[j] += np.where(rng.random(len(j)) < 0.3, 0.15 * upb[j], 0)
            cost = np.round(0.02 * upb[j], 2)
            cum_mod_cost[j] += cost
            d[mod_now] = 0
            modded[j] = True
            relieved[j] = True

        # balance: scheduled principal when a payment was made
        paying = alive & ~first & (d <= prev_d)
        interest = upb[idx] * rate[idx] / 1200
        principal = np.clip(sched - interest, 0, upb[idx])
        upb[idx[paying]] -= principal[paying]
        nib[idx] = np.minimum(nib[idx], upb[idx])

        # record rows
        bal = np.round(upb[idx], 2)
        eltv = np.where(t >= t_eltv, np.round(mtm), np.nan)
        rows.append(dict(
            i=idx, t=np.full(k, t), upb=np.where(zb > 0, 0.0, bal), dq=np.where(zb == 4, 99, d), age=age, rem=rem,
            mod=np.where(mod_now, 1, np.where(modded[idx], 2, 0)), zb=zb, rate=rate[idx].copy(),
            nib=np.where(zb > 0, 0.0, np.round(nib[idx], 2)), deferral=np.where(def_now, 1, np.where(deferred[idx], 2, 0)),
            eltv=eltv, removal=np.where(zb > 0, bal, np.nan), plan=p.copy(), cum_mod=cum_mod_cost[idx].copy(),
            mod_cost=np.where(mod_now, cum_mod_cost[idx], np.nan),
        ))
        dq[idx], plan[idx], plan_left[idx] = d, p, pl
        active[idx[zb > 0]] = False

    out = {key: np.concatenate([r[key] for r in rows]) for key in rows[0]}
    order = np.lexsort((out["t"], out["i"]))
    return {key: v[order] for key, v in out.items()}


# ---------------------------------------------------------------- writing
def _take(labels: list[str], codes: np.ndarray) -> pa.Array:
    """Map integer codes to an Arrow string array of labels.

    Args:
        labels (list[str]): Label for each code; "" means null.
        codes (np.ndarray): Integer indexes into labels.

    Returns:
        pa.Array: labels[code] for each code, null where the label is
        "" (code 0 for every caller).
    """
    lab = pa.array([x if x else None for x in labels], pa.string())
    return pc.take(lab, pa.array(codes, pa.int32()))


def _num(values: np.ndarray, decimals: int | None = 2) -> pa.Array:
    """Convert numbers to an Arrow float64 array, NaN becoming null.

    Args:
        values (np.ndarray): Values to convert.
        decimals (int | None): Decimal places to round to; None skips
            rounding.

    Returns:
        pa.Array: Float64 array with nulls where values are NaN.
    """
    v = np.asarray(values, float)
    if decimals is not None:
        v = np.round(v, decimals)
    return pa.array(v, pa.float64(), mask=np.isnan(v))


def perf_table(rng, R, L, base_year, names) -> pa.Table:
    """Build the performance-file table from simulated loan-months.

    Fills the loss fields (proceeds, expenses, MI recoveries, actual
    loss) for default exits, plants ELTV 999 codes and random disaster
    flags, and converts codes to the SFLLD string values.

    Args:
        rng (np.random.Generator): Random number source.
        R (dict): Loan-month arrays from simulate.
        L (dict): Loan arrays from make_orig.
        base_year (int): Year whose January is month index 0.
        names (list[str]): Perf field names in file order.

    Returns:
        pa.Table: One row per loan-month, columns in `names` order.

    Raises:
        RuntimeError: If the built columns differ from `names`.
    """
    k = len(R["i"])
    i, t, zb, dq = R["i"], R["t"], R["zb"], R["dq"]
    yyyymm = (base_year + t // 12) * 100 + t % 12 + 1
    exits = zb > 0
    dflt = np.isin(zb, ZB_DEFAULT)
    removal = np.where(exits, R["removal"], np.nan)
    status = pc.cast(pa.array(dq, pa.int32()), pa.string())
    status = pc.if_else(pa.array(dq == 99), pa.scalar("RA"), status)
    ddlpi_t = t - np.minimum(np.where(dq == 99, 0, dq), t)
    ddlpi = (base_year + ddlpi_t // 12) * 100 + ddlpi_t % 12 + 1
    eltv = np.where(~np.isnan(R["eltv"]) & (rng.random(k) < 0.01), 999, R["eltv"])
    proceeds = np.where(dflt, removal * rng.uniform(0.5, 0.95, k), np.nan)
    legal, maint, taxes = (np.where(dflt, removal * f, np.nan) for f in (0.02, 0.01, 0.015))
    misc = np.where(dflt, removal * 0.005, np.nan)
    expenses = legal + maint + taxes + misc
    mi_rec = np.where(dflt & (L["mi"][i] > 0), removal * 0.1, np.where(dflt, 0.0, np.nan))
    loss = np.where(dflt, proceeds + mi_rec - removal - expenses, np.nan)
    accrued = np.where(exits & (dq > 0), removal * R["rate"] / 1200 * np.minimum(np.where(dq == 99, 6, dq), 24), np.nan)
    disaster = np.where((dq >= 1) & (dq < 99) & (rng.random(k) < 0.01), "Y", None)
    mi_cancel = np.where(L["mi"][i] > 0, np.where(rng.random(k) < 0.002, "7", "N"), None)

    cols = {
        "loan_id": pa.array(L["loan_id"][i]),
        "period": pa.array(yyyymm, pa.int32()),
        "current_upb": _num(R["upb"]),
        "delinquency_status": status,
        "loan_age": pa.array(R["age"], pa.int32()),
        "remaining_months": pa.array(np.maximum(R["rem"], 0), pa.int32()),
        "defect_settlement_date": pa.array(yyyymm, pa.int32(), mask=zb != 7),
        "modification_flag": _take(["", "Y", "P"], R["mod"]),
        "zero_balance_code": _take(ZB_CODES, zb),
        "zero_balance_date": pa.array(yyyymm, pa.int32(), mask=~exits),
        "current_interest_rate": _num(R["rate"], 3),
        "non_interest_bearing_upb": _num(R["nib"]),
        "ddlpi": pa.array(ddlpi, pa.int32()),
        "mi_recoveries": _num(mi_rec),
        "net_sales_proceeds": _num(proceeds),
        "non_mi_recoveries": _num(np.where(dflt, 0.0, np.nan)),
        "total_expenses": _num(expenses),
        "legal_costs": _num(legal),
        "maintenance_costs": _num(maint),
        "taxes_insurance": _num(taxes),
        "misc_expenses": _num(misc),
        "actual_loss": _num(loss),
        "cumulative_mod_costs": _num(np.where(R["cum_mod"] > 0, R["cum_mod"], np.nan)),
        "rate_step_indicator": pa.nulls(k, pa.string()),
        "payment_deferral_flag": _take(["", "C", "P"], R["deferral"]),
        "estimated_ltv": _num(eltv, 0),
        "zero_balance_removal_upb": _num(removal),
        "delinquent_accrued_interest": _num(accrued),
        "disaster_delinquency": pa.array(disaster, pa.string()),
        "borrower_assistance_plan": _take(["", "F", "R", "T"], R["plan"]),
        "current_period_mod_costs": _num(R["mod_cost"]),
        "interest_bearing_upb": _num(R["upb"] - R["nib"]),
        "mi_cancellation": pa.array(mi_cancel, pa.string()),
        "servicer_name": pa.array(L["servicer"][i]),
        "bankruptcy_cramdown_costs": pa.nulls(k, pa.float64()),
    }
    # ELTV is an integer field: write it without a decimal point
    cols["estimated_ltv"] = pc.cast(cols["estimated_ltv"], pa.int32())
    missing = set(names) ^ set(cols)
    if missing:
        raise RuntimeError(f"perf columns do not match schema.csv: {sorted(missing)}")
    return pa.table({n: cols[n] for n in names})


def _csv_bytes(table: pa.Table) -> bytes:
    """Serialize a table as headerless, unquoted pipe-delimited text.

    Args:
        table (pa.Table): Table to write.

    Returns:
        bytes: The CSV text, nulls as empty fields.
    """
    buf = pa.BufferOutputStream()
    pacsv.write_csv(table, buf, pacsv.WriteOptions(include_header=False, delimiter="|", quoting_style="none"))
    return buf.getvalue().to_pybytes()


def generate(out: Path, years: list[int], n_per_year: int = 2000, seed: int = 561, verbose: bool = True) -> list[Path]:
    """Write synthetic sample_YYYY.zip files for `years` into `out`.

    Creates `out` if needed, simulates all vintages together (month
    index 0 = January of min(years) - 2), and writes each zip through
    a .tmp file that then replaces any existing zip. Prints progress
    if verbose.

    Args:
        out (Path): Output folder.
        years (list[int]): Vintage years; duplicates are dropped.
        n_per_year (int): Loans per vintage year.
        seed (int): Random seed; same inputs give the same files.
        verbose (bool): Print progress to stdout.

    Returns:
        list[Path]: Paths of the written zips, in ascending year order.

    Raises:
        RuntimeError: If the orig or perf columns do not match
            schema.csv.
    """
    years = sorted(set(years))
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    base_year = min(years) - 2
    end_t = int(month_index(*END_YYYYMM, base_year))
    months = pd.period_range(f"{base_year}-01", periods=end_t + 1, freq="M")
    states = list(STATE_WEIGHTS)
    hpi, ur, mkt = load_econ(states, months)

    t0 = time.time()
    orig, L = make_orig(rng, years, n_per_year, base_year, end_t, mkt, len(states))
    R = simulate(rng, L, base_year, end_t, hpi, ur, mkt)
    if verbose:
        print(f"simulated {len(L['fpd_t']):,} loans, {len(R['i']):,} loan-months ({time.time() - t0:.0f}s)", flush=True)

    orig_names, perf_names = schema_names("orig"), schema_names("perf")
    if set(orig) ^ set(orig_names):
        raise RuntimeError(f"orig columns do not match schema.csv: {sorted(set(orig) ^ set(orig_names))}")
    perf_all = perf_table(rng, R, L, base_year, perf_names)
    loan_vintage = L["vintage"][R["i"]]
    paths = []
    for y in years:
        sel = L["vintage"] == y
        ot = pa.table({c: pa.array(np.asarray(orig[c], dtype=object)[sel], pa.string()) for c in orig_names})
        pt = perf_all.filter(pa.array(loan_vintage == y))
        path = out / f"sample_{y}.zip"
        tmp = path.with_suffix(".tmp")
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
            zf.writestr(f"sample_orig_{y}.txt", _csv_bytes(ot))
            zf.writestr(f"sample_perf_{y}.txt", _csv_bytes(pt))
        tmp.replace(path)
        paths.append(path)
        if verbose:
            print(f"{y}: {sel.sum():,} loans, {pt.num_rows:,} loan-months -> {path.name}", flush=True)
    return paths


def main(argv: list[str] | None = None) -> int:
    """Parse command-line options and generate the synthetic zips.

    Args:
        argv (list[str] | None): Command-line arguments; None uses
            sys.argv[1:].

    Returns:
        int: Exit status 0. Years outside 1999-2026 make argparse
        exit with status 2 instead.
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path, help="folder for the sample_YYYY.zip files")
    ap.add_argument("--years", nargs="+", type=int, default=list(range(2003, 2025)))
    ap.add_argument("--loans", type=int, default=2000, help="loans per vintage year")
    ap.add_argument("--seed", type=int, default=561)
    args = ap.parse_args(argv)
    if any(y < 1999 or y > 2026 for y in args.years):
        ap.error("years must be within 1999-2026")
    t = time.time()
    generate(args.out, args.years, args.loans, args.seed)
    print(f"done in {time.time() - t:.0f}s: SYNTHETIC data, not Freddie Mac data")
    return 0


if __name__ == "__main__":
    sys.exit(main())
