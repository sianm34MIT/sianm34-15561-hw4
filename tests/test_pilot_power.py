"""Tests for the pilot sample-size calculation."""

import pytest

import pilot_power as P


def test_matches_textbook_value():
    # 50% vs 40%, alpha 5% two-sided, power 80%: standard answer is 388 per arm
    assert P.n_per_arm(0.50, 0.10) == 388


def test_smaller_effects_need_more_accounts():
    n = [P.n_per_arm(0.20, r) for r in (0.08, 0.05, 0.03)]
    assert n[0] < n[1] < n[2]


def test_rejects_impossible_rates():
    with pytest.raises(ValueError):
        P.n_per_arm(0.02, 0.03)
