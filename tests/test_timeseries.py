"""Tests for the monthly chart counts: a loan is newly 60+ days late only once."""

import numpy as np
import pandas as pd

import timeseries as TS


def test_unknown_month_does_not_reset_delinquency_history():
    # loan A: 60+ late, then an unknown month, then 60+ late again -> new only the first time
    loan = pd.Series(["A"] * 5 + ["B"] * 2)
    dq = pd.Series([0, 2, np.nan, 2, 0, 0, 3], dtype=float)
    prev = TS.prior_max_dq(loan, dq)
    assert prev.tolist() == [0, 0, 2, 2, 2, 0, 0]
    new = (dq >= 2) & (prev < 2)
    assert new.tolist() == [False, True, False, False, False, False, True]
