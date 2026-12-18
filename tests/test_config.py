"""Tests for :mod:`tender.config`."""

from __future__ import annotations

from pathlib import Path

import pytest

from tender.config import data_dir, gold_dir


@pytest.mark.parametrize("env_value", [None, ""])
def test_data_dir_default(
    monkeypatch: pytest.MonkeyPatch, env_value: str | None
) -> None:
    """Without TENDER_DATA_DIR the default ~/tender-data is used."""
    if env_value is None:
        monkeypatch.delenv("TENDER_DATA_DIR", raising=False)
    else:
        monkeypatch.setenv("TENDER_DATA_DIR", env_value)

    assert data_dir() == Path.home() / "tender-data"


def test_data_dir_and_gold_dir_from_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """TENDER_DATA_DIR overrides the default location for both helpers."""
    custom = tmp_path / "custom-data"
    monkeypatch.setenv("TENDER_DATA_DIR", str(custom))

    assert data_dir() == custom
    assert gold_dir() == custom / "gold"
