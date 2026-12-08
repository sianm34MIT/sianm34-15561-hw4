"""Tests for build_cohort on synthetic loans: leakage, outcomes, treatment, exclusions."""

import numpy as np
import pandas as pd
import pytest

import build_cohort as B

FEATURE_COLS = [
    "entry_period", "entry_dq", "loan_age", "current_upb", "current_rate", "estimated_ltv", "disaster_flag",
    "months_dq30_prior12", "max_dq_prior12", "ever_dq30_before", "modified_before", "deferred_before",
    "plan_at_m_minus1", "relief_prior", "upb_paid_share", "rate_change",
]


def make_loan(loan_id, statuses, start="2015-01", **cols):
    """One loan's monthly rows. statuses: list of delinquency codes; cols: {column: {month_index: value}}."""
    n = len(statuses)
    periods = pd.period_range(start, periods=n, freq="M").to_timestamp()
    df = pd.DataFrame({
        "loan_id": loan_id,
        "period": periods,
        "delinquency_status": statuses,
        "loan_age": np.arange(n) + 10,
        "current_upb": 200000.0 - np.arange(n) * 100,
        "interest_bearing_upb": 200000.0 - np.arange(n) * 100,
        "non_interest_bearing_upb": 0.0,
        "current_interest_rate": 4.0,
        "remaining_months": 350 - np.arange(n),
        "modification_flag": pd.Series([None] * n, dtype="str"),
        "zero_balance_code": pd.Series([None] * n, dtype="str"),
        "payment_deferral_flag": pd.Series([None] * n, dtype="str"),
        "estimated_ltv": 80.0,
        "disaster_delinquency": pd.Series([None] * n, dtype="str"),
        "borrower_assistance_plan": pd.Series([None] * n, dtype="str"),
    })
    for col, values in cols.items():
        for i, v in values.items():
            df.loc[i, col] = v
    return df


def orig_for(*loan_ids):
    return pd.DataFrame({
        "loan_id": list(loan_ids), "classic_fico": 700, "orig_upb": 210000.0, "orig_interest_rate": 4.0,
        "orig_ltv": 80, "orig_dti": 35,
    })


def build(*loans):
    perf = pd.concat(loans, ignore_index=True)
    ids = perf["loan_id"].unique()
    return B.build_from_frames(perf, orig_for(*ids), vintage=2014).set_index("loan_id")


# statuses: index 3 is entry (first "02")
BASE = ["0", "0", "1", "2"] + ["0"] * 26


def test_entry_is_first_60_days_late():
    c = build(make_loan("A", BASE))
    assert c.loc["A", "entry_period"] == pd.Timestamp("2015-04-01")
    assert c.loc["A", "entry_dq"] == 2
    assert c.loc["A", "months_dq30_prior12"] == 1


def test_never_distressed_loans_are_excluded():
    c = build(make_loan("A", BASE), make_loan("OK", ["0"] * 30))
    assert list(c.index) == ["A"]


def test_no_leakage_post_entry_changes_do_not_move_features():
    a1 = make_loan("A", BASE)
    a2 = make_loan("A", BASE, current_interest_rate={i: 9.9 for i in range(4, 30)},
                   estimated_ltv={i: 150.0 for i in range(4, 30)},
                   modification_flag={5: "Y"}, borrower_assistance_plan={4: "F"},
                   disaster_delinquency={6: "Y"})
    f1, f2 = build(a1)[FEATURE_COLS], build(a2)[FEATURE_COLS]
    pd.testing.assert_frame_equal(f1, f2)


def test_default_via_180_days_late():
    s = ["0", "0", "1", "2", "3", "4", "5", "6"] + ["7"] * 22
    c = build(make_loan("A", s))
    assert c.loc["A", "default_24"] and c.loc["A", "m_default"] == 4


def test_180_days_late_inside_assistance_plan_is_not_default():
    s = ["0", "0", "1", "2", "3", "4", "5", "6", "7", "8"] + ["0"] * 20
    in_plan = make_loan("F", s, borrower_assistance_plan={i: "F" for i in range(4, 10)})
    c = build(in_plan)
    assert not c.loc["F", "default_24"]
    assert c.loc["F", "m_dq180_any"] == 4  # still recorded as 180+ late


def test_180_days_late_after_plan_ends_is_default():
    s = ["0", "0", "1", "2", "3", "4", "5", "6", "7", "8"] + ["9"] * 20
    plan_then_stop = make_loan("A", s, borrower_assistance_plan={i: "F" for i in range(4, 8)})
    c = build(plan_then_stop)
    assert c.loc["A", "default_24"] and c.loc["A", "m_default"] == 5  # first 180+ month outside the plan


def test_whole_loan_sale_counts_as_default_and_prepay_does_not():
    s = ["0", "0", "1", "2", "3", "4"]
    sold = make_loan("S", s, zero_balance_code={5: "15"})
    paid = make_loan("P", s, zero_balance_code={5: "01"})
    c = build(sold, paid)
    assert c.loc["S", "default_24"] and c.loc["S", "default_strict_24"]
    assert not c.loc["P", "default_24"] and c.loc["P", "prepaid_24"]
    assert c.loc["S", "followup_complete"] and c.loc["P", "followup_complete"]


def test_recovered_after_six_current_months():
    c = build(make_loan("A", BASE))
    assert c.loc["A", "recovered_24"] and c.loc["A", "m_recovered"] == 6
    assert not c.loc["A", "default_24"]


def test_reperforming_securitization_is_recovery():
    s = ["0", "0", "1", "2", "0"]
    c = build(make_loan("A", s, zero_balance_code={4: "16"}))
    assert c.loc["A", "recovered_24"]


def test_incomplete_followup_flagged():
    c = build(make_loan("A", ["0", "1", "2", "2", "2"]))
    assert not c.loc["A", "followup_complete"]


def test_treatment_window_and_types():
    inside = make_loan("IN", BASE, modification_flag={5: "Y"})        # m = 2
    outside = make_loan("OUT", BASE, modification_flag={8: "Y"})      # m = 5
    plan = make_loan("PL", BASE, borrower_assistance_plan={3: "T", 4: "T"})  # starts m = 0
    c = build(inside, outside, plan)
    assert c.loc["IN", "treated"] and c.loc["IN", "treated_mod"] and c.loc["IN", "treat_month"] == 2
    assert not c.loc["OUT", "treated"]
    assert c.loc["PL", "treated"] and c.loc["PL", "treated_plan"] and not c.loc["PL", "relief_prior"]
    assert c.loc["PL", "treat_plan_type"] == "T" and pd.isna(c.loc["IN", "treat_plan_type"])


def test_relief_prior_when_plan_already_running():
    c = build(make_loan("A", BASE, borrower_assistance_plan={2: "F", 3: "F"}))
    assert c.loc["A", "relief_prior"] and c.loc["A", "plan_at_m_minus1"]
    assert not c.loc["A", "treated"]  # continuing plan is not a new start


def test_landmark_outcome_excludes_early_defaults():
    s = ["0", "0", "1", "2", "3"]
    early = make_loan("E", s, zero_balance_code={4: "03"})  # default at m = 1
    c = build(early)
    assert c.loc["E", "default_24"] and not c.loc["E", "active_at_landmark"] and not c.loc["E", "default_4_24"]


def test_defect_loans_excluded():
    c = build(make_loan("A", BASE), make_loan("D", ["0", "1", "2", "3"], zero_balance_code={3: "96"}))
    assert "D" not in c.index
