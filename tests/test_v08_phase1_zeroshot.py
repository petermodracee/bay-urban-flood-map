"""Offline unit tests for v0.8 Phase 1 (sfc_epa validator and stream-gauge metrics)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_mod(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_compute_stream_gauge_metrics_exact_and_biased(tmp_path: Path) -> None:
    val_mod = _load_mod("val_sfc", "pipeline/03_validate_sfc_epa.py")
    obs_csv = tmp_path / "stream_obs.csv"
    pd.DataFrame(
        {
            "time_min": [0.0, 60.0, 120.0, 180.0],
            "discharge_m3_s": [1.0, 50.0, 166.5, 40.0],
            "gage_height_ft": [1.0, 6.0, 13.7, 5.0],
            "wse_navd88_m": [34.65, 36.18, 38.52, 35.87],
        }
    ).to_csv(obs_csv, index=False)

    mod_t = np.array([0.0, 60.0, 120.0, 180.0], dtype=np.float64)
    mod_wse = np.array([34.75, 36.28, 38.72, 35.97], dtype=np.float64)
    res = val_mod.compute_stream_gauge_metrics(obs_csv, mod_t, mod_wse)
    assert res["status"] == "evaluated"
    assert res["peak_error_m"] == pytest.approx(0.20, abs=1e-4)
    assert res["peak_timing_error_min"] == pytest.approx(0.0, abs=1e-4)
    assert res["bias_m"] > 0.0
    assert res["rmse_m"] > 0.0


def test_compute_stream_gauge_metrics_handles_dry_gauge(tmp_path: Path) -> None:
    val_mod = _load_mod("val_sfc", "pipeline/03_validate_sfc_epa.py")
    obs_csv = tmp_path / "stream_obs.csv"
    pd.DataFrame(
        {
            "time_min": [0.0, 60.0],
            "wse_navd88_m": [35.0, 38.5],
        }
    ).to_csv(obs_csv, index=False)
    res = val_mod.compute_stream_gauge_metrics(
        obs_csv, np.array([0.0, 60.0]), np.array([np.nan, np.nan])
    )
    assert res["status"] == "dry_at_gauge"
    assert res["obs_peak_navd88_m"] == pytest.approx(38.5)
    assert res["mod_peak_navd88_m"] is None
