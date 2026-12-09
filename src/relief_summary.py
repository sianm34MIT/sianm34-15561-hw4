"""First look at relief outcomes, 2014-2019 entries (the era with a usable comparison group).

Sample: loans that first went 60+ days late in 2014-2019, had no relief before, were still active and not in
default at month 3 (landmark), with complete follow-up. Outcomes over months 4-24:
  default   = default_4_24          back on track = cure6_4_24 (current 6 months in a row)
  paid off early = prepaid_24 (sold or refinanced away before default; a rough sign the customer left)

Groups by the relief that STARTED in months 0-3:
  none, forbearance (F), repayment plan (R), trial plan (T, usually leads to a modification), other (mod/deferral)

Two comparisons:
  raw        weighted outcome rates per group
  same-risk  each relief group vs no-relief borrowers in the same risk band (quintile of a risk score from
             logistic regression trained only on entries up to 2011), re-weighted to the relief group's mix of
             risk bands. This adjusts for how risky borrowers were at entry - not for everything (job loss,
             servicer choice), so it is an association, not a causal effect.

Outputs: docs/relief_summary.md, docs/relief_summary.csv (aggregates only)

Usage:
    python src/relief_summary.py
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

import models_risk as R

REPO = Path(__file__).resolve().parents[1]
ERA = (2014, 2019)
SCORE_TRAIN_MAX = 2011     # risk score trained on entries up to 2011 (3-year gap before 2014)
N_BANDS = 5
GROUPS = {"none": "No relief", "F": "Forbearance", "R": "Repayment plan", "T": "Trial plan (to modification)",
          "other": "Modification or deferral only"}
OUTCOMES = {"default_4_24": "default", "cure6_4_24": "back_on_track", "prepaid_24": "paid_off"}
# 2017 hurricanes (Harvey, Irma, Maria): disaster forbearance was near-automatic in these areas, so these loans
# have almost no comparable no-relief customers. They are left out of the relief sample and reported separately.
DISASTER_STATES = ("FL", "TX", "PR")
DISASTER_WINDOW = ("2017-08-01", "2018-03-01")


def disaster_case(d: pd.DataFrame) -> pd.Series:
    """Flag loans that went 60+ days late in a 2017 hurricane area.

    Args:
        d (pd.DataFrame): Loans with entry_period (datetime) and
            property_state.

    Returns:
        pd.Series: True where the state is in DISASTER_STATES and
            entry_period is within DISASTER_WINDOW (both ends
            inclusive); missing state counts as False.
    """
    return (d["entry_period"].between(*pd.to_datetime(DISASTER_WINDOW))
            & d["property_state"].astype("string").isin(DISASTER_STATES).fillna(False)).astype(bool)


def relief_sample(c: pd.DataFrame, exclude_disaster: bool = True) -> pd.DataFrame:
    """Select the relief-analysis (landmark) sample.

    Keeps loans that entered 60+ days late in ERA, had no relief
    before entry, and were still active and not in default at month 3.

    Args:
        c (pd.DataFrame): Cohort from models_risk.load_cohort.
        exclude_disaster (bool): Drop 2017 hurricane cases (see
            disaster_case).

    Returns:
        pd.DataFrame: Copy of the selected rows.
    """
    keep = c["entry_year"].between(*ERA) & c["active_at_landmark"].astype(bool) & ~c["relief_prior"].astype(bool)
    if exclude_disaster:
        keep &= ~disaster_case(c)
    return c[keep].copy()


def relief_group(d: pd.DataFrame) -> pd.Series:
    """Assign each loan the relief that started in months 0-3.

    Args:
        d (pd.DataFrame): Loans with treated and treat_plan_type.

    Returns:
        pd.Series: GROUPS key per loan: the plan type "F", "R" or "T"
            when set, else "other" if treated, else "none".
    """
    g =pd.Series("none", index=d.index)
    g[d["treated"].astype(bool)] = "other"
    plan = d["treat_plan_type"].astype("string")
    g[plan.isin(["F", "R", "T"]).fillna(False).to_numpy()] = plan[plan.isin(["F", "R", "T"]).fillna(False)]
    return g


def wrate(d: pd.DataFrame, col: str) -> float:
    """Compute the sample-weighted mean of an outcome column.

    Args:
        d (pd.DataFrame): Loans with col and sample_weight.
        col (str): 0/1 outcome column.

    Returns:
        float: Weighted rate, 0-1; NaN if d is empty.
    """
    return float(np.average(d[col].astype(float), weights=d["sample_weight"])) if len(d) else np.nan


def same_risk_control_rate(treated: pd.DataFrame, control: pd.DataFrame, col: str) -> float:
    """Re-weight the control outcome rate to the treated risk mix.

    Args:
        treated (pd.DataFrame): Relief loans with band and
            sample_weight.
        control (pd.DataFrame): No-relief loans with band,
            sample_weight and col.
        col (str): 0/1 outcome column.

    Returns:
        float: Sum over bands of the treated weight share times the
            control's weighted rate in that band. Bands with no
            control loans add nothing.
    """
    mix = treated.groupby("band")["sample_weight"].sum()
    mix = mix / mix.sum()
    rates = control.groupby("band").apply(lambda b: wrate(b, col), include_groups=False)
    return float((mix * rates.reindex(mix.index)).sum())


def main() -> int:
    """Build the relief first-look tables and write them.

    Fits a risk score on entries up to SCORE_TRAIN_MAX, cuts the
    sample into N_BANDS equal-count risk bands, and compares raw and
    same-risk outcome rates per relief group.

    Args:
        None.

    Returns:
        int: Exit code: 0 on success, 1 if the cohort is missing or
            lacks treat_plan_type. Writes docs/relief_summary.csv and
            docs/relief_summary.md.
    """
    warnings.filterwarnings("ignore")
    try:
        c = R.load_cohort()
    except R.RiskModelError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if "treat_plan_type" not in c.columns:
        print("error: cohort has no treat_plan_type: rebuild it with src/build_cohort.py", file=sys.stderr)
        return 1

    fit = c[c["entry_year"] <= SCORE_TRAIN_MAX]
    score_model = R.logit_pipeline(0.01).fit(fit, fit[R.LABEL], lr__sample_weight=R.norm_w(fit))

    s = relief_sample(c)
    n_disaster = int(len(relief_sample(c, exclude_disaster=False)) - len(s))
    s["risk"] = score_model.predict_proba(s)[:, 1]
    s["band"] = pd.qcut(s["risk"].rank(method="first"), N_BANDS, labels=range(1, N_BANDS + 1)).astype(int)
    s["group"] = relief_group(s)
    control = s[s["group"] == "none"]

    rows = []
    for g, name in GROUPS.items():
        d = s[s["group"] == g]
        row = {"group": name, "loans": len(d), "share_of_sample": len(d) / len(s),
               "mean_risk_band": float(np.average(d["band"], weights=d["sample_weight"])) if len(d) else np.nan,
               "default": wrate(d, "default_4_24"), "back_on_track": wrate(d, "cure6_4_24"),
               "paid_off": wrate(d, "prepaid_24")}
        if g != "none" and len(d):
            for col, out in OUTCOMES.items():
                row[f"{out}_same_risk_no_relief"] = same_risk_control_rate(d, control, col)
        rows.append(row)
    any_relief = s[s["group"] != "none"]
    rows.append({"group": "Any relief", "loans": len(any_relief), "share_of_sample": len(any_relief) / len(s),
                 "mean_risk_band": float(np.average(any_relief["band"], weights=any_relief["sample_weight"])),
                 "default": wrate(any_relief, "default_4_24"), "back_on_track": wrate(any_relief, "cure6_4_24"),
                 "paid_off": wrate(any_relief, "prepaid_24"),
                 **{f"{out}_same_risk_no_relief": same_risk_control_rate(any_relief, control, col)
                    for col, out in OUTCOMES.items()}})
    tab = pd.DataFrame(rows)
    tab.round(4).to_csv(REPO / "docs" / "relief_summary.csv", index=False)

    by_band = s.assign(relief=np.where(s["group"] == "none", "No relief", "Any relief")).groupby(["band", "relief"]).apply(
        lambda d: pd.Series({"loans": len(d), "default %": 100 * wrate(d, "default_4_24"),
                             "back on track %": 100 * wrate(d, "cure6_4_24"),
                             "paid off %": 100 * wrate(d, "prepaid_24")}), include_groups=False).round(1)

    show = tab.copy()
    pct = ["share_of_sample"] + list(OUTCOMES.values()) + [f"{o}_same_risk_no_relief" for o in OUTCOMES.values()]
    for col in pct:
        show[col] = (100 * show[col]).round(1)
    show["mean_risk_band"] = show["mean_risk_band"].round(2)
    lines = [
        "# Relief: first look (generated by `src/relief_summary.py`)", "",
        f"Sample: {len(s):,} loans that first went 60+ days late in {ERA[0]}-{ERA[1]}, no earlier relief, still active at "
        "month 3. Outcomes over months 4-24, weighted to true loan counts. Relief = what started in months 0-3. "
        f"Excludes {n_disaster:,} loans that went late in FL, TX or PR between August 2017 and March 2018 (hurricane disaster forbearance).", "",
        "`*_same_risk_no_relief` = outcome of no-relief borrowers in the same risk bands, re-weighted to that group's mix "
        f"(risk score: logistic regression trained on entries up to {SCORE_TRAIN_MAX}; band 1 = lowest risk, {N_BANDS} = highest). "
        "Percentages. Association, not a causal effect.", "",
        show.to_markdown(index=False), "",
        "## Any relief vs none, by risk band", "", by_band.to_markdown(), "",
    ]
    (REPO / "docs" / "relief_summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(show.to_string(index=False))
    print(by_band.to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
