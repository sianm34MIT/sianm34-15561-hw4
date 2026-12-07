"""Tests for load_sfl on small synthetic files (no Freddie Mac data needed)."""

import zipfile

import numpy as np
import pandas as pd
import pytest

import load_sfl as L

SCHEMA_CSV = """file,position,name,dtype
orig,1,classic_fico,int
orig,2,first_payment_date,yyyymm
orig,3,orig_dti,int
orig,4,postal_code,str
orig,5,loan_id,str
perf,1,loan_id,str
perf,2,period,yyyymm
perf,3,delinquency_status,str
perf,4,current_interest_rate,float
"""


@pytest.fixture
def schema_path(tmp_path):
    p = tmp_path / "schema.csv"
    p.write_text(SCHEMA_CSV)
    return p


@pytest.fixture
def orig_schema(schema_path):
    return L.load_schema("orig", schema_path)


@pytest.fixture
def perf_schema(schema_path):
    return L.load_schema("perf", schema_path)


def write(tmp_path, name, lines):
    p = tmp_path / name
    p.write_text("\n".join(lines) + "\n", encoding="latin-1")
    return p


def test_load_schema_orders_columns(orig_schema):
    assert orig_schema.names == ("classic_fico", "first_payment_date", "orig_dti", "postal_code", "loan_id")


def test_missing_schema_file_gives_fix_message(tmp_path):
    with pytest.raises(L.SchemaError, match="Build it from Freddie Mac"):
        L.load_schema("orig", tmp_path / "nope.csv")


@pytest.mark.parametrize(
    "bad_csv, msg",
    [
        ("file,position,name,dtype\norig,1,a,str\norig,3,b,str\n", "no gaps"),
        ("file,position,name,dtype\norig,1,a,str\norig,2,a,str\n", "duplicate"),
        ("file,position,name,dtype\norig,1,a,decimal\n", "Unknown dtypes"),
        ("file,position,name\norig,1,a\n", "missing columns"),
    ],
)
def test_bad_schema_rejected(tmp_path, bad_csv, msg):
    p = tmp_path / "schema.csv"
    p.write_text(bad_csv)
    with pytest.raises(L.SchemaError, match=msg):
        L.load_schema("orig", p)


def test_bad_file_type():
    with pytest.raises(ValueError):
        L.load_schema("origination")


def test_read_orig_recodes_sentinels_and_types(tmp_path, orig_schema):
    p = write(tmp_path, "orig.txt", [
        "720|201901|35|021|F19Q10000001",
        "9999|201902|999|000|F19Q10000002",
        "  680 |201903||100|F19Q10000003",
    ])
    df = L.read_sfl(p, "orig", schema=orig_schema)
    assert df["classic_fico"].tolist()[0] == 720
    assert pd.isna(df.loc[1, "classic_fico"]) and pd.isna(df.loc[1, "orig_dti"])
    assert pd.isna(df.loc[1, "postal_code"])
    assert df.loc[2, "classic_fico"] == 680  # whitespace stripped
    assert pd.isna(df.loc[2, "orig_dti"])  # blank -> NaN
    assert df.loc[0, "first_payment_date"] == pd.Timestamp("2019-01-01")
    assert df.loc[0, "postal_code"] == "021"  # leading zero kept


def test_wrong_field_count_fails_fast(tmp_path, orig_schema):
    p = write(tmp_path, "orig.txt", ["720|201901|35|021|F19Q10000001|EXTRA"])
    with pytest.raises(L.LayoutMismatchError, match="expected 5 fields"):
        L.read_sfl(p, "orig", schema=orig_schema)


def test_empty_file(tmp_path, orig_schema):
    p = tmp_path / "empty.txt"
    p.write_text("")
    with pytest.raises(L.SFLLoadError, match="empty"):
        L.read_sfl(p, "orig", schema=orig_schema)


def test_missing_file(tmp_path, orig_schema):
    with pytest.raises(FileNotFoundError):
        L.read_sfl(tmp_path / "missing.txt", "orig", schema=orig_schema)


def test_unparseable_value_becomes_nan_and_warns(tmp_path, orig_schema, caplog):
    p = write(tmp_path, "orig.txt", ["abc|201901|35|021|F19Q10000001"])
    df = L.read_sfl(p, "orig", schema=orig_schema)
    assert pd.isna(df.loc[0, "classic_fico"])
    assert "could not be parsed" in caplog.text


def test_unknown_usecols(tmp_path, orig_schema):
    p = write(tmp_path, "orig.txt", ["720|201901|35|021|F19Q10000001"])
    with pytest.raises(L.SFLLoadError, match="Unknown columns"):
        L.read_sfl(p, "orig", usecols=["fico"], schema=orig_schema)


def test_read_from_zip(tmp_path, perf_schema):
    zpath = tmp_path / "sample_2019.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("sample_perf_2019.txt", "F19Q10000001|201901|0|4.5\nF19Q10000001|201902|1|4.5\n")
    df = L.read_sfl(zpath, "perf", member="sample_perf_2019.txt", schema=perf_schema)
    assert len(df) == 2 and df["current_interest_rate"].dtype == float
    with pytest.raises(L.SFLLoadError, match="not in"):
        L.read_sfl(zpath, "perf", member="wrong.txt", schema=perf_schema)


def test_validate_perf_flags_problems():
    df = pd.DataFrame({
        "loan_id": ["A", "A", "B"],
        "period": pd.to_datetime(["2020-01-01", "2020-01-01", "2020-02-01"]),
        "delinquency_status": ["0", "RA", "Q"],
    })
    report = L.validate_perf(df)
    assert report == {"duplicate_loan_months": 1, "missing_period": 0, "invalid_delinquency_status": 1}


def test_real_schema_matches_release_48_layout():
    orig = L.load_schema("orig")
    perf = L.load_schema("perf")
    assert len(orig) == 31 and len(perf) == 35
    assert orig.names[0] == "classic_fico" and orig.names[19] == "loan_id"
    assert perf.names[:2] == ("loan_id", "period")


def test_every_sentinel_rule_targets_a_real_column():
    cols = set(L.load_schema("orig").names) | set(L.load_schema("perf").names)
    assert set(L.SENTINELS) <= cols, set(L.SENTINELS) - cols


def test_raw_dir_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SFLLD_RAW_DIR", str(tmp_path))
    assert L.raw_dir() == tmp_path
    monkeypatch.setenv("SFLLD_RAW_DIR", str(tmp_path / "nope"))
    with pytest.raises(L.SFLLoadError, match="SFLLD_RAW_DIR"):
        L.raw_dir()
