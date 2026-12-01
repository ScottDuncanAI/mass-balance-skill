"""Discover the tags used to check a model against a new historian export."""

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "mass-balance" / "scripts"))

from massbal.data import history_tags  # noqa: E402


def test_grouped_csv_includes_tags_after_first_200000_samples(tmp_path):
    history = tmp_path / "history.csv"
    history.write_text("tag,ts,pv\n" + "FEED,2025-01-01,1\n" * 200_000
                       + "PRODUCT,2025-01-01,2\n", encoding="utf-8")
    assert history_tags(history) == {"FEED", "PRODUCT"}


@pytest.mark.parametrize("suffix", ["csv", "xlsx", "parquet"])
def test_long_export_accepts_historian_column_alias(tmp_path, suffix):
    history = tmp_path / f"history.{suffix}"
    frame = pd.DataFrame({"Point": ["FEED", "PRODUCT"], "ts": ["2025-01-01"] * 2, "pv": [1, 2]})
    if suffix == "parquet":
        frame.to_parquet(history, index=False)
    elif suffix == "xlsx":
        frame.to_excel(history, index=False)
    else:
        frame.to_csv(history, index=False)
    assert history_tags(history) == {"FEED", "PRODUCT"}
