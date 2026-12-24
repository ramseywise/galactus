"""Frame preparation, on synthetic rows. The real files are checked only when present."""

from __future__ import annotations

import hashlib
import logging

import pandas as pd
import pytest

import credit_frame as cf
from credit_synthetic import N_DUPLICATES, N_UNIQUE

STANDIN_SHA256 = "ef4c290e21f37c4bb6aacd9462c1f024aec61b6bcf752b9f76090a6cf355342a"


def test_column_names_cover_x1_to_x23_and_skip_pay_1():
    assert list(cf.COLUMN_NAMES) == [f"X{i}" for i in range(1, 24)]
    assert "PAY_1" not in cf.COLUMN_NAMES.values()
    assert set(cf.PAY_COLUMNS) <= set(cf.COLUMN_NAMES.values())


def test_undocumented_codes_survive_preparation(raw):
    df = cf.prepare_frame(raw)
    unique = raw.drop_duplicates(subset=[c for c in raw.columns if c != "ID"])
    for source, name in cf.COLUMN_NAMES.items():
        if name in cf.PAY_COLUMNS:
            assert df[name].tolist() == unique[source].tolist()
            assert set(df[name]) >= cf.UNDOCUMENTED_PAY_CODES
    assert set(df["EDUCATION"]) >= {str(c) for c in cf.UNDOCUMENTED_EDUCATION_CODES}
    assert set(df["MARRIAGE"]) >= {str(c) for c in cf.UNDOCUMENTED_MARRIAGE_CODES}


def test_duplicates_dropped_with_a_logged_count(raw, caplog):
    with caplog.at_level(logging.INFO):
        df = cf.prepare_frame(raw)
    assert len(df) == N_UNIQUE
    assert f"dropped {N_DUPLICATES} duplicate rows" in caplog.text


def test_identifier_dropped_and_september_columns_kept(raw):
    df = cf.prepare_frame(raw)
    assert "ID" not in df.columns
    assert set(cf.CONSIDERED_AND_KEPT) <= set(df.columns)


def test_unlabelled_rows_dropped(raw):
    raw["Y"] = raw["Y"].astype(float)
    raw.loc[10, "Y"] = None
    assert len(cf.prepare_frame(raw)) == N_UNIQUE - 1


def test_wrong_file_is_refused():
    with pytest.raises(ValueError, match="not the UCI credit frame"):
        cf.prepare_frame(pd.DataFrame({"a": [1], "Y": [0]}))


def test_provenance_has_no_empty_field():
    assert all(cf.provenance().values())


def test_standin_is_read_as_semicolons_without_its_identifier(tmp_path, caplog):
    path = tmp_path / "s.csv"
    path.write_text("uuid;has_paid;default\na;1;0\nb;0;1\nc;1;\n")
    df = cf.load_standin(path)
    assert list(df.columns) == ["has_paid", "default"]
    assert len(df) == 2
    assert "leakage suspects" in caplog.text


def test_standin_flags_with_gaps_hold_no_bool(tmp_path):
    path = tmp_path / "s.csv"
    path.write_text("uuid;flag;default\na;True;0\nb;;1\nc;False;0\n")
    flag = cf.load_standin(path)["flag"]
    assert flag.dropna().tolist() == ["True", "False"]
    assert flag.isna().sum() == 1


@pytest.mark.skipif(not cf.UCI_DATA.exists(), reason="UCI file is gitignored and not present")
def test_real_uci_counts():
    raw = pd.read_csv(cf.UCI_DATA)
    assert (len(raw), int(raw["Y"].sum())) == (30_000, 6_636)
    df = cf.prepare_frame(raw)
    assert (len(df), int(df[cf.TARGET].sum())) == (29_965, 6_630)


@pytest.mark.skipif(not cf.STANDIN_DATA.exists(), reason="stand-in is gitignored and not present")
def test_standin_file_is_unchanged():
    assert hashlib.sha256(cf.STANDIN_DATA.read_bytes()).hexdigest() == STANDIN_SHA256
