"""Tests for the relief credibility-check helpers."""

import numpy as np
import pandas as pd
import pytest

import relief_checks as C


def test_e_value_known_values():
    # VanderWeele & Ding: RR 2 -> 2 + sqrt(2); protective effects use 1/RR
    assert C.e_value(2.0) == pytest.approx(2 + np.sqrt(2))
    assert C.e_value(0.5) == pytest.approx(2 + np.sqrt(2))
    assert C.e_value(1.0) == pytest.approx(1.0)


def test_e_value_for_interval_crossing_zero_is_one():
    r = {"est": -0.02, "lo": -0.05, "hi": 0.01, "treated_mean": 0.3}
    ev, ev_ci = C.e_values_for(r)
    assert ev > 1 and ev_ci == 1.0


def test_allocation_picks_highest_scores_up_to_share():
    s = pd.DataFrame({"sample_weight": 1.0, "T": [1, 0, 0, 0], "default_4_24": [0, 1, 0, 1]})
    score = np.array([0.1, 0.9, 0.8, 0.2])
    t = C.allocation(s, score, 0.5, pd.Series(["a", "a", "b", "b"])).set_index("group")
    # policy picks the two highest scores (one in each group); today's relief is only in group a
    assert t.loc["a", "riskiest-first policy %"] == 50 and t.loc["b", "riskiest-first policy %"] == 50
    assert t.loc["a", "relief today %"] == 50 and t.loc["b", "relief today %"] == 0


def test_region_and_fico_band():
    assert C.region(pd.Series(["CA", "NY", "PR"])).tolist() == ["West", "Northeast", "Other"]
    assert C.fico_band(pd.Series([600, 650, 700, 780, np.nan])).tolist() == ["<620", "620-679", "680-739", "740+", "missing"]
