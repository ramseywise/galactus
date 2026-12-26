"""IngestSettings: nothing defaults to a DSN or path, and the secret never leaks."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ml.config import IngestSettings
from ml.ingest import IngestRefused


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no stray .env
    for key in list(__import__("os").environ):
        if key.upper().startswith("ML_INGEST_"):
            monkeypatch.delenv(key)


def test_unset_dsn_refuses():
    with pytest.raises(IngestRefused):
        IngestSettings().require_dsn()


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_dsn_refuses(monkeypatch, blank):
    monkeypatch.setenv("ML_INGEST_DATABASE_DSN", blank)
    with pytest.raises(IngestRefused):
        IngestSettings().require_dsn()


def test_unset_watermark_dir_refuses():
    with pytest.raises(IngestRefused):
        IngestSettings().require_watermark_dir()


def test_misspelled_key_stops(monkeypatch):
    monkeypatch.setenv("ML_INGEST_DSN", "postgres://u:hunter2@h/db")
    with pytest.raises(ValueError) as err:
        IngestSettings()
    assert "hunter2" not in str(err.value)
    assert "ML_INGEST_DSN" in str(err.value)


def test_secret_never_in_repr(monkeypatch):
    monkeypatch.setenv("ML_INGEST_DATABASE_DSN", "postgres://u:hunter2@h/db")
    s = IngestSettings()
    assert "hunter2" not in repr(s)
    assert "hunter2" not in str(s)
    assert s.require_dsn().endswith("/db")


@pytest.mark.parametrize("bad", [0, -1])
def test_non_positive_max_bytes_rejected(bad):
    with pytest.raises(ValidationError):
        IngestSettings(max_bytes=bad)
