"""Smoke test for scripts/make_synthetic.py: synthetic zips load, cache and build a cohort like the real files."""

import importlib.util
import zipfile
from pathlib import Path

import pytest

import build_cohort as B
import cache_parquet as C
import load_sfl as L

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "make_synthetic.py"
YEARS = (2006, 2016)


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    spec = importlib.util.spec_from_file_location("make_synthetic", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    raw = tmp_path_factory.mktemp("synth_raw")
    mod.generate(raw, list(YEARS), n_per_year=300, seed=1, verbose=False)
    return raw


@pytest.fixture
def env(synth, tmp_path, monkeypatch):
    monkeypatch.setenv("SFLLD_RAW_DIR", str(synth))
    monkeypatch.setenv("SFLLD_CACHE_DIR", str(tmp_path / "cache"))
    return synth


def test_zip_layout_and_field_counts(synth):
    for y in YEARS:
        path = synth / f"sample_{y}.zip"
        with zipfile.ZipFile(path) as zf:
            assert sorted(zf.namelist()) == [f"sample_orig_{y}.txt", f"sample_perf_{y}.txt"]
        for ft in ("orig", "perf"):
            L.check_field_count(path, L.load_schema(ft), f"sample_{ft}_{y}.txt", n_lines=10**7)


def test_loader_recodes_and_validates(env):
    orig = L.read_sample_year(2006, "orig")
    assert len(orig) == 300 and orig["loan_id"].is_unique
    assert orig["property_state"].str.fullmatch(r"[A-Z]{2}").all()
    assert orig["classic_fico"].dropna().between(300, 850).all()      # 9999 sentinels recoded to NaN
    assert orig["orig_dti"].isna().any()                              # some planted 999 DTI
    perf = L.read_sample_year(2006, "perf")
    assert L.validate_perf(perf) == {"duplicate_loan_months": 0, "missing_period": 0, "invalid_delinquency_status": 0}
    assert set(perf["loan_id"]) <= set(orig["loan_id"])
    zb = set(perf["zero_balance_code"].dropna())
    assert "01" in zb and zb & B.DEFAULT_ZB


def test_cache_and_cohort(env):
    cohorts = {}
    for y in YEARS:
        for ft in ("orig", "perf"):
            assert C.convert(y, ft).exists()
        cohorts[y] = B.build_vintage(y)
    for y, c in cohorts.items():
        assert len(c) >= 10, f"{y}: too few distressed loans ({len(c)})"
        assert c["default_24"].any()
    late = [c[c["entry_year"] >= 2014] for c in cohorts.values()]
    assert sum(int(c["treated"].sum()) for c in late) > 0
    assert sum(int(c["treat_plan_type"].notna().sum()) for c in late) > 0
    # no relief plans are reported before 2014
    early = [c[c["entry_year"] < 2013] for c in cohorts.values()]
    assert sum(int(c["treat_plan_type"].notna().sum()) for c in early) == 0
