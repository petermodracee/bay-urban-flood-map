"""Unit tests for v0.8 Phase 5d rescoring upgrades (ETS, Tier D filtering, NFIP norm, sfc_epa bootstrap)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import Point

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load(script_name: str, mod_name: str):
    spec = importlib.util.spec_from_file_location(
        mod_name, REPO_ROOT / "pipeline" / script_name
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


val_sfc = _load("03_validate_sfc_epa.py", "val_sfc_p5d_test")
boot_sfc = _load("10_bootstrap_sfc_epa.py", "boot_sfc_p5d_test")


def test_equitable_threat_score_bounds() -> None:
    assert val_sfc.compute_equitable_threat_score(100, 0, 0, 900) == pytest.approx(1.0)
    # Random forecast (10% wet, 10% obs -> 1% hits, 9% miss, 9% fa, 81% cn) -> ETS = 0.0
    assert val_sfc.compute_equitable_threat_score(10, 90, 90, 810) == pytest.approx(0.0)
    # All-wet trivial forecast -> ETS = 0.0
    assert val_sfc.compute_equitable_threat_score(100, 0, 900, 0) == pytest.approx(0.0)


def test_classify_and_filter_civic_311() -> None:
    assert val_sfc.classify_civic_311_summary("Flooding") == "flood"
    assert (
        val_sfc.classify_civic_311_summary("Sewer and Stormwater Issues")
        == "drain_stormwater"
    )
    assert val_sfc.classify_civic_311_summary("Street Sweeping") == "other"

    gdf = gpd.GeoDataFrame(
        {
            "created_at": [
                "2022-12-31T12:00:00Z",
                "2023-01-02T18:00:00Z",  # within 48h post-buffer of 2023-01-01T00:00Z
                "2023-06-15T00:00:00Z",  # outside
            ],
            "summary": ["Flooding", "Flooding", "Flooding"],
        },
        geometry=[Point(0, 0), Point(1, 1), Point(2, 2)],
        crs="EPSG:26910",
    )
    out = val_sfc.filter_civic_311_storm_window(
        gdf, "2022-12-31T00:00:00Z", "2023-01-01T00:00:00Z", post_buffer_hr=48.0
    )
    assert len(out) == 2


def test_area_matched_threshold_and_tier_b_bootstrap() -> None:
    rng = np.random.default_rng(7)
    h, w = 40, 40
    valid = np.ones((h, w), dtype=bool)
    null_d = rng.uniform(0.0, 1.0, size=(h, w)).astype(np.float32)
    thr = boot_sfc.find_area_matched_threshold(null_d, valid, 320)
    matched = int(np.count_nonzero(null_d >= thr))
    assert abs(matched - 320) <= 2

    ref = np.zeros((h, w), dtype=bool)
    ref[:20, :20] = True
    mod = ref.copy()
    mod[0:2, 20:25] = True  # tiny false alarm
    nul = null_d >= thr
    tr = from_origin(0.0, 400.0, 10.0, 10.0)
    res1 = boot_sfc.bootstrap_tier_b_paired(
        mod, nul, ref, valid, tr, block_size_m=100.0, n_replicates=100, seed=42
    )
    res2 = boot_sfc.bootstrap_tier_b_paired(
        mod, nul, ref, valid, tr, block_size_m=100.0, n_replicates=100, seed=42
    )
    assert res1 == res2
    assert res1["paired_delta"]["ets"]["point"] > 0.5
    assert res1["paired_delta"]["ets"]["excludes_zero"] is True


def test_apply_waterway_channel_manning_n_upward_only() -> None:
    from shapely.geometry import LineString

    prep = _load("01_prep_terrain.py", "prep_p5e_test")
    man = np.full((20, 20), 0.032, dtype=np.float32)
    man[10, 5] = 0.060  # denser riparian canopy should not be lowered
    bldg = np.zeros((20, 20), dtype=bool)
    bldg[10, 10] = True  # building footprint stays untouched
    man[10, 10] = 0.30
    ww = gpd.GeoDataFrame(
        {"waterway": ["stream", "ditch"]},
        geometry=[LineString([(0, 20), (40, 20)]), LineString([(0, 36), (40, 36)])],
        crs="EPSG:26910",
    )
    tr = from_origin(0.0, 40.0, 2.0, 2.0)
    out, raised = prep.apply_waterway_channel_manning_n(
        man, bldg, ww, tr, channel_manning_n=0.055, half_width_m=4.0
    )
    assert raised > 0
    assert out[10, 3] == pytest.approx(0.055)
    assert out[10, 5] == pytest.approx(0.060)  # upward-only
    assert out[10, 10] == pytest.approx(0.30)  # building untouched
    assert out[2, 3] == pytest.approx(0.032)  # ditch ignored
