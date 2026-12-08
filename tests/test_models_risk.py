"""Tests for the risk-model helpers: rule score, capture metric, split checks, missing-cohort error."""

import numpy as np
import pandas as pd
import pytest

import models_risk as R


def frame(**cols):
    return pd.DataFrame(cols)


def test_rule_points_bands_and_missing():
    d = frame(classic_fico=[600, 650, 750, np.nan], orig_ltv=[95, 85, 70, np.nan],
              months_dq30_prior12=[3, 0, 0, 0], entry_dq=[3, 2, 2, 2])
    assert list(R.rule_points(d)) == [6, 2, 0, 2]  # missing score and LTV each score the middle (1)


def test_rule_points_accepts_nullable_ints():
    d = frame(classic_fico=pd.array([600, None], dtype="Int64"), orig_ltv=pd.array([95, None], dtype="Int64"),
              months_dq30_prior12=[0, 0], entry_dq=pd.array([2, 2], dtype="Int64"))
    assert list(R.rule_points(d)) == [4, 2]


def test_rule_score_maps_points_to_training_rate():
    d = frame(classic_fico=[600, 600, 750, 750], orig_ltv=[95, 95, 70, 70], months_dq30_prior12=[0] * 4,
              entry_dq=[2] * 4, sample_weight=[1.0] * 4, default_24=[1, 1, 0, 1])
    p = R.RuleScore().fit(d).predict(d)
    assert p.tolist() == [1.0, 1.0, 0.5, 0.5]


def test_capture_at_top_share():
    y = np.array([1, 1, 0, 0, 0, 0, 0, 0, 0, 1])
    p = np.linspace(1, 0, 10)          # first loans are riskiest
    w = np.ones(10)
    assert R.capture_at(y, p, w, 0.2) == pytest.approx(2 / 3)
    assert R.capture_at(y, p, w, 1.0) == pytest.approx(1.0)


def test_split_rejects_single_class():
    c = frame(entry_year=[2000, 2014, 2018], default_24=[1, 1, 1])
    with pytest.raises(R.RiskModelError):
        R.split(c)


def test_missing_cohort_file_gives_clear_error(tmp_path):
    with pytest.raises(R.RiskModelError, match="build_cohort"):
        R.load_cohort(tmp_path / "nope.parquet")


def test_rule_with_house_prices_uses_todays_ltv_and_falls_back():
    d = frame(classic_fico=[700, 700, 700], orig_ltv=[70, 70, 95], mtm_ltv=[105, 85, np.nan],
              months_dq30_prior12=[0] * 3, entry_dq=[2] * 3)
    assert list(R.rule_points(d, mark_to_market=True)) == [2, 1, 1]   # underwater, 80-100, fallback 95 -> 80-100
    assert list(R.rule_points(d)) == [0, 0, 2]                        # original-LTV rule ignores house prices
