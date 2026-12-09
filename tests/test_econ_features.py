"""Tests for economic features: publication lags (no look-ahead) and the mark-to-market LTV arithmetic."""

import numpy as np
import pandas as pd
import pytest

import econ_data as E
import econ_features as F


def fake_reader(series):
    """CA only: HPI 100 in 2015, 110 from Q1 2016, 121 from Q1 2017; unemployment 5% then 8% from Jan 2016."""
    if series == "CASTHPI":
        q = pd.date_range("2015-01-01", "2018-10-01", freq="QS")
        v = [100.0 if d.year == 2015 else 110.0 if d.year == 2016 else 121.0 for d in q]
        return pd.Series(v, index=q)
    if series == "CAUR":
        m = pd.date_range("2014-01-01", "2018-12-01", freq="MS")
        return pd.Series([5.0 if d.year < 2016 else 8.0 for d in m], index=m)
    if series == "MORTGAGE30US":
        w = pd.date_range("2014-01-02", "2018-12-27", freq="7D")
        return pd.Series(4.0, index=w)
    raise E.EconDataError("missing")


def loan(entry, state="CA"):
    return pd.DataFrame({"property_state": [state], "entry_period": [pd.Timestamp(entry)],
                         "first_payment_date": [pd.Timestamp("2015-03-01")],  # originated Jan 2015 -> Q1 2015
                         "orig_upb": [180000.0], "orig_ltv": [90], "current_upb": [171600.0], "current_rate": [5.0]})


@pytest.fixture(scope="module")
def panels():
    return F.load_panels(read=fake_reader)


def test_house_price_index_not_used_before_publication(panels):
    # Q1 2016 index (110) is published ~June 2016: an April 2016 entry must still see 100
    early = F.add_econ_features(loan("2016-04-01"), panels).iloc[0]
    late = F.add_econ_features(loan("2016-07-01"), panels).iloc[0]
    assert early["hpi_change_since_orig"] == pytest.approx(0.0)
    assert late["hpi_change_since_orig"] == pytest.approx(0.10)


def test_mark_to_market_ltv(panels):
    r = F.add_econ_features(loan("2016-07-01"), panels).iloc[0]
    # original value 200,000 x 1.10 = 220,000; 171,600 / 220,000 = 78%
    assert r["mtm_ltv"] == pytest.approx(78.0)


def test_unemployment_lag_and_change(panels):
    jan = F.add_econ_features(loan("2016-01-01"), panels).iloc[0]   # Jan 2016 rate not yet published
    mar = F.add_econ_features(loan("2016-03-01"), panels).iloc[0]
    assert jan["unemp_rate"] == 5.0 and mar["unemp_rate"] == 8.0
    assert mar["unemp_change_12m"] == pytest.approx(3.0)


def test_rate_incentive_and_unknown_state(panels):
    r = F.add_econ_features(pd.concat([loan("2016-07-01"), loan("2016-07-01", state="ZZ")]), panels)
    assert r["rate_incentive"].tolist() == [1.0, 1.0]
    assert np.isnan(r["mtm_ltv"].iloc[1]) and np.isnan(r["unemp_rate"].iloc[1])


def test_origination_index_not_used_before_publication(panels):
    # originated Jan 2016 (Q1 2016 index 110, published ~June 2016); late by April 2016.
    # At entry only the 2015 index (100) is known, so the known change since origination is 0, not -9%.
    d = loan("2016-04-01").assign(first_payment_date=pd.Timestamp("2016-03-01"))
    r = F.add_econ_features(d, panels).iloc[0]
    assert r["hpi_change_since_orig"] == pytest.approx(0.0)
    assert r["mtm_ltv"] == pytest.approx(100 * 171600 / 200000)
