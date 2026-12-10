"""Tests for site_facts.py."""
import pandas as pd

import site_facts as F


def test_facts_split_and_weights():
    """Underwater split uses LTV > 100 and rates are weighted."""
    c = pd.DataFrame({
        "entry_year": [2015, 2015, 2016, 2018, 2010],
        "mtm_ltv": [120, 90, None, 80, 130],
        "default_24": [1, 0, 1, 1, 1],
        "default_strict_24": [0, 0, 0, 1, 1],
        "sample_weight": [1.0, 3.0, 1.0, 1.0, 1.0],
    })
    t = F.facts(c).set_index("item")["value"]
    assert t.iloc[0] == 100.0          # underwater 2014-19: one loan, defaulted
    assert t.iloc[1] == 25.0           # not underwater: weights 3 (no) and 1 (yes)
    assert t.iloc[2] == 100.0          # 2017+: one loan, strict default
    assert F.weighted_rate(c.iloc[:0], "default_24") != F.weighted_rate(c.iloc[:0], "default_24")  # NaN
