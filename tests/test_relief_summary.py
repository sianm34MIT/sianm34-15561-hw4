"""Tests for the relief first-look helpers: group assignment and the same-risk comparison."""

import pandas as pd
import pytest

import relief_summary as S


def test_relief_group_assignment():
    d = pd.DataFrame({"treated": [False, True, True, True, True],
                      "treat_plan_type": pd.array([None, "F", "R", "T", None], dtype="string")})
    assert S.relief_group(d).tolist() == ["none", "F", "R", "T", "other"]


def test_same_risk_control_rate_reweights_to_treated_mix():
    # control: band 1 defaults 10%, band 2 defaults 50%; treated sit 100% in band 2 -> comparison is 50%
    control = pd.DataFrame({"band": [1] * 10 + [2] * 10, "sample_weight": 1.0,
                            "default_4_24": [1] + [0] * 9 + [1] * 5 + [0] * 5})
    treated = pd.DataFrame({"band": [2, 2], "sample_weight": 1.0, "default_4_24": [0, 0]})
    assert S.same_risk_control_rate(treated, control, "default_4_24") == pytest.approx(0.5)
    # raw control rate would be 30%: the re-weighting matters
    assert S.wrate(control, "default_4_24") == pytest.approx(0.3)


def test_disaster_cases_are_excluded_from_relief_sample():
    d = pd.DataFrame({
        "entry_period": pd.to_datetime(["2017-10-01", "2017-10-01", "2017-06-01", "2018-04-01", "2016-01-01"]),
        "property_state": pd.array(["FL", "CA", "TX", "PR", "FL"], dtype="string"),
        "entry_year": [2017, 2017, 2017, 2018, 2016],
        "active_at_landmark": True, "relief_prior": False,
    })
    # only the FL loan inside Aug 2017 - Mar 2018 is a disaster case; same state outside the window is kept
    assert S.disaster_case(d).tolist() == [True, False, False, False, False]
    assert len(S.relief_sample(d)) == 4
    assert len(S.relief_sample(d, exclude_disaster=False)) == 5
