"""Credibility checks for the relief results (Phase 5).

1. Placebo: relief cannot change what happened before it started, so
   its "effect" on a pre-entry outcome (two or more late months in the
   year before entry), with that history left out of the adjustment,
   should be close to zero.
2. Sensitivity (E-value): how strongly a hidden factor would have to be
   linked to both relief and the outcome to explain the effect away.
3. Stability: the doubly robust effect re-estimated by entry period and
   by origination era.
4. Fairness slices: who a "riskiest first" policy would offer relief
   to, by credit-score band, first-time buyer status, origination era
   and region, compared with who gets relief today.

Same sample as src/relief_effects.py (2014-2019 entries, 2017 hurricane
cases excluded). Writes docs/relief_checks.md and docs/relief_checks.csv.

Usage: python src/relief_checks.py
"""

from __future__ import annotations

import math
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedKFold

import models_risk as R
import relief_effects as E
import relief_summary as S

REPO = Path(__file__).resolve().parents[1]
PLACEBO_DROP = ["months_dq30_prior12", "max_dq_prior12", "ever_dq30_before"]
REGIONS = {
    "Northeast": "CT ME MA NH RI VT NJ NY PA",
    "Midwest": "IL IN MI OH WI IA KS MN MO NE ND SD",
    "South": "DE DC FL GA MD NC SC VA WV AL KY MS TN AR LA OK TX",
    "West": "AZ CO ID MT NV NM UT WY AK CA HI OR WA",
}


def e_value(rr: float) -> float:
    """Return the E-value for a risk ratio.

    The minimum strength of association (as a risk ratio) a hidden
    factor would need with both relief and the outcome to fully explain
    away the observed risk ratio (VanderWeele and Ding, 2017).

    Args:
        rr (float): Observed risk ratio, treated vs counterfactual.

    Returns:
        float: E-value, 1.0 when rr is 1 (nothing to explain away).
    """
    r = 1 / rr if rr < 1 else rr
    return r + math.sqrt(r * (r - 1))


def att_aipw(s: pd.DataFrame, y: str, drop: list[str] | None = None,
             folds: int = E.FOLDS) -> dict:
    """Estimate the doubly robust effect of relief on relief customers.

    Propensity and outcome models are cross-fitted LightGBM models on
    the Phase 4 feature matrix, optionally without some features.

    Args:
        s (pd.DataFrame): Relief sample with T, sample_weight and y.
        y (str): Binary outcome column.
        drop (list[str] | None): Features to leave out of adjustment
            (with their missing-value flags).
        folds (int): Cross-fitting folds.

    Returns:
        dict: est, se, lo, hi (proportions; negative = lower with
            relief), naive (raw treated-control gap), treated_mean
            (weighted outcome rate among relief customers) and
            n_treated.
    """
    X, _ = E.design(s)
    if drop:
        X = X.drop(columns=[c for c in X.columns if c in drop or c.removesuffix("_missing") in drop])
    T = s["T"].to_numpy()
    Y = s[y].astype(float).to_numpy()
    w = s["sample_weight"].to_numpy(float)
    e, mu0, mu1 = np.zeros(len(s)), np.zeros(len(s)), np.zeros(len(s))
    for tr, te in StratifiedKFold(folds, shuffle=True, random_state=E.SEED).split(X, T):
        e[te] = E.clf().fit(X.iloc[tr], T[tr], sample_weight=w[tr]).predict_proba(X.iloc[te])[:, 1]
        for arm, mu in ((0, mu0), (1, mu1)):
            idx = tr[T[tr] == arm]
            mu[te] = E.clf().fit(X.iloc[idx], Y[idx], sample_weight=w[idx]).predict_proba(X.iloc[te])[:, 1]
    rows = E.estimates(Y, T, e, mu0, mu1, w)
    aipw = next(r for r in rows if r["method"] == "Doubly robust (AIPW)" and r["estimand"] == "ATT")
    naive = next(r for r in rows if r["method"] == "Naive difference")["est"]
    treated_mean = float(np.average(Y[T == 1], weights=w[T == 1]))
    return {**{k: aipw[k] for k in ("est", "se", "lo", "hi")}, "naive": naive,
            "treated_mean": treated_mean, "n_treated": int(T.sum())}


def e_values_for(r: dict) -> tuple[float, float]:
    """Return E-values for an effect estimate and its nearer CI limit.

    Args:
        r (dict): Output of att_aipw (proportions).

    Returns:
        tuple[float, float]: (E-value for the estimate, E-value for the
            95% interval limit closest to no effect; 1.0 if the interval
            includes zero).
    """
    def rr(effect: float) -> float:
        return r["treated_mean"] / (r["treated_mean"] - effect)
    near = r["hi"] if r["est"] < 0 else r["lo"]
    crosses = r["lo"] <= 0 <= r["hi"]
    return e_value(rr(r["est"])), 1.0 if crosses else e_value(rr(near))


def region(state: pd.Series) -> pd.Series:
    """Map state codes to Census regions.

    Args:
        state (pd.Series): Two-letter state codes.

    Returns:
        pd.Series: Region name, "Other" for territories or unknown.
    """
    lookup = {st: reg for reg, sts in REGIONS.items() for st in sts.split()}
    return state.astype("string").map(lookup).fillna("Other")


def allocation(s: pd.DataFrame, score: np.ndarray, share: float, by: pd.Series) -> pd.DataFrame:
    """Compare who gets relief today with a riskiest-first policy.

    Args:
        s (pd.DataFrame): Relief sample with T, sample_weight and
            default_4_24.
        score (np.ndarray): Risk score; higher = offered relief first.
        share (float): Weighted share of customers the policy offers
            relief to (today's rate keeps the comparison fair).
        by (pd.Series): Group label per row.

    Returns:
        pd.DataFrame: Per group: share of customers (%), relief rate
            today (%), share the policy would offer relief to (%), and
            default rate without relief today (%).
    """
    w = s["sample_weight"].to_numpy(float)
    order = np.argsort(-score, kind="stable")
    cum = np.cumsum(w[order]) / w.sum()
    pick = np.zeros(len(s), dtype=bool)
    pick[order[cum <= share]] = True
    d = pd.DataFrame({"g": by.to_numpy(), "w": w, "T": s["T"].to_numpy(), "pick": pick,
                      "y": s["default_4_24"].astype(float).to_numpy()})
    rows = []
    for g, x in d.groupby("g"):
        ctl = x[x["T"] == 0]
        rows.append({"group": g, "customers %": 100 * x["w"].sum() / w.sum(),
                     "relief today %": 100 * np.average(x["T"], weights=x["w"]),
                     "riskiest-first policy %": 100 * np.average(x["pick"], weights=x["w"]),
                     "default without relief %": 100 * np.average(ctl["y"], weights=ctl["w"]) if len(ctl) else np.nan,
                     "loans": len(x)})
    return pd.DataFrame(rows)


def fico_band(fico: pd.Series) -> pd.Series:
    """Band credit scores.

    Args:
        fico (pd.Series): Credit score at origination (NaN if missing).

    Returns:
        pd.Series: "<620", "620-679", "680-739", "740+" or "missing".
    """
    f = fico.astype(float)
    out = pd.cut(f, [0, 619, 679, 739, 900], labels=["<620", "620-679", "680-739", "740+"]).astype("string")
    return out.fillna("missing")


def main() -> int:
    """Run all four checks and write the report.

    Args:
        None.

    Returns:
        int: 0 on success, 1 if the cohort is missing. Writes
            docs/relief_checks.md and docs/relief_checks.csv.
    """
    warnings.filterwarnings("ignore")
    try:
        s, cohort = E.load_sample()
    except R.RiskModelError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    rows = []

    # 1. placebo: pre-entry outcome, its history left out of the adjustment
    s["placebo_repeat_late"] = (s["months_dq30_prior12"].astype(float) >= 2).astype(float)
    pl = att_aipw(s, "placebo_repeat_late", drop=PLACEBO_DROP)
    ref = att_aipw(s, "default_4_24", drop=PLACEBO_DROP)
    rows += [{"check": "Placebo", "item": "2+ late months in year before entry (cannot be caused by relief)", **pl},
             {"check": "Placebo", "item": "Default, same reduced adjustment (for comparison)", **ref}]
    print("placebo", {k: round(v, 4) for k, v in pl.items()})

    # 2. E-values on the main estimates
    main_rows = {}
    for y, name in (("default_4_24", "Default"), ("cure6_4_24", "Back on track")):
        r = att_aipw(s, y)
        ev, ev_ci = e_values_for(r)
        main_rows[name] = r
        rows.append({"check": "Sensitivity", "item": name, **r, "e_value": ev, "e_value_ci": ev_ci})
        print(name, round(r["est"], 4), "E-value", round(ev, 2), "CI", round(ev_ci, 2))

    # 3. stability by entry period and origination era
    orig_year = s["first_payment_date"].dt.year
    slices = {
        "Entered 2014-2015": s["entry_year"].between(2014, 2015),
        "Entered 2016-2017": s["entry_year"].between(2016, 2017),
        "Entered 2018-2019": s["entry_year"].between(2018, 2019),
        "Originated 1999-2008": orig_year <= 2008,
        "Originated 2009 or later": orig_year >= 2009,
    }
    for label, m in slices.items():
        sub = s[m.to_numpy()].reset_index(drop=True)
        for y, name in (("default_4_24", "Default"), ("cure6_4_24", "Back on track")):
            rows.append({"check": "Stability", "item": f"{label}: {name}", "loans": len(sub), **att_aipw(sub, y)})
    print("stability done")

    # 4. fairness slices for a riskiest-first policy at today's relief rate
    risk = R.logit_pipeline(0.01)
    fit = cohort[cohort["entry_year"] <= S.SCORE_TRAIN_MAX]
    risk.fit(fit, fit[R.LABEL], lr__sample_weight=R.norm_w(fit))
    score = risk.predict_proba(s)[:, 1]
    share = float(np.average(s["T"], weights=s["sample_weight"]))
    groups = {
        "Credit score": fico_band(s["classic_fico"]),
        "First-time buyer": s["first_time_homebuyer"].astype("string").fillna("missing"),
        "Origination era": pd.Series(np.where(orig_year <= 2008, "1999-2008", "2009+"), index=s.index),
        "Region": region(s["property_state"]),
    }
    fair = pd.concat([allocation(s, score, share, g).assign(slice=k) for k, g in groups.items()], ignore_index=True)

    # ---- report ----
    out = pd.DataFrame(rows)
    out.round(4).to_csv(REPO / "docs" / "relief_checks.csv", index=False)
    pct = out.copy()
    for col in ("est", "se", "lo", "hi", "naive", "treated_mean"):
        pct[col] = (100 * pct[col]).round(1)
    cols = ["check", "item", "naive", "est", "lo", "hi", "n_treated"]
    lines = [
        "# Relief credibility checks (generated by `src/relief_checks.py`)", "",
        f"Sample as in `docs/relief_effects.md`: {len(s):,} loans, {int(s['T'].sum()):,} with relief. Doubly robust "
        "effect on relief customers (ATT), cross-fitted LightGBM propensity and outcome models. Percentage points; "
        "`naive` = raw gap.", "",
        "## 1. Placebo", "",
        "Relief starts after entry, so it cannot change payment history in the year before entry. With that history "
        "left out of the adjustment, an estimate near zero means the remaining adjustment balances it.", "",
        pct[pct["check"] == "Placebo"][cols].to_markdown(index=False), "",
        "## 2. Sensitivity to a hidden factor (E-values)", "",
        "E-value: how strongly (as a risk ratio) a factor we cannot see would have to be linked to both getting relief "
        "and the outcome to explain the effect away. `e_value_ci`: the same for the 95% limit closest to no effect.", "",
        pct[pct["check"] == "Sensitivity"][cols[1:] + ["treated_mean", "e_value", "e_value_ci"]].round(2).to_markdown(index=False), "",
        "## 3. Stability", "",
        pct[pct["check"] == "Stability"][["item", "loans", "n_treated", "naive", "est", "lo", "hi"]].to_markdown(index=False), "",
        "## 4. Fairness slices: who a riskiest-first policy would reach", "",
        f"Policy offers relief to the same share as today ({100 * share:.1f}%), choosing the highest risk scores. "
        "The data have no race, ethnicity, income or age; these slices are not a disparate-impact analysis.", "",
        fair[["slice", "group", "loans", "customers %", "relief today %", "riskiest-first policy %",
              "default without relief %"]].round(1).to_markdown(index=False), "",
    ]
    (REPO / "docs" / "relief_checks.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
