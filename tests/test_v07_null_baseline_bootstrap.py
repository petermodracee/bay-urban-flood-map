"""Offline unit tests for terrain-only null baseline, bootstrap CIs, and NFIP partial correlation."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_pipeline_module(script_name: str, module_name: str):
    path = REPO_ROOT / "pipeline" / script_name
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


null_mod = _load_pipeline_module("07_null_baseline.py", "null_baseline_test_mod")
boot_mod = _load_pipeline_module("08_bootstrap_ci.py", "bootstrap_ci_test_mod")
val_mod = _load_pipeline_module("03_validate_sf.py", "validate_sf_test_mod")


def test_compute_depression_depth_known_pit() -> None:
    """Synthetic DEM with a closed pit of exact known depth (1.5 m) and rim (10.0 m)."""
    dem = np.full((9, 9), 10.0, dtype=np.float32)
    # Create a 3x3 depression in the center: outer ring 9.2 m, center cell 8.5 m
    dem[3:6, 3:6] = 9.2
    dem[4, 4] = 8.5
    # Mark top row as non-valid land (e.g. ocean)
    valid = np.ones((9, 9), dtype=bool)
    valid[0, :] = False

    dep = null_mod.compute_depression_depth_m(
        dem, valid, nodata_value=-9999.0, outlets="edge", connectivity=8
    )

    assert dep.dtype == np.float32
    assert np.all(dep[0, :] == -9999.0)
    assert dep[4, 4] == pytest.approx(1.5, abs=1e-5)
    assert dep[3, 3] == pytest.approx(0.8, abs=1e-5)
    # Rim cells outside the pit should have 0 depression depth
    assert dep[2, 2] == pytest.approx(0.0, abs=1e-5)
    assert np.all(dep[valid] >= 0.0)

    # With building_mask covering the center cell, roof depression is zeroed while
    # surrounding bare-earth pit cells retain their exact depression depth.
    bldg = np.zeros((9, 9), dtype=bool)
    bldg[4, 4] = True
    dep_bare = null_mod.compute_depression_depth_m(
        dem,
        valid,
        building_mask=bldg,
        nodata_value=-9999.0,
        outlets="edge",
        connectivity=8,
    )
    assert dep_bare[4, 4] == pytest.approx(0.0, abs=1e-5)
    assert dep_bare[3, 3] == pytest.approx(0.8, abs=1e-5)
    assert np.all(dep_bare[0, :] == -9999.0)


def test_select_area_matched_threshold_exact() -> None:
    """Area-matched threshold selects exact depression cutoff matching reference cell count."""
    valid = np.ones((4, 5), dtype=bool)
    valid[0, 0] = False  # 19 valid cells

    # Reference model floods exactly 5 valid cells (>= 0.1524 m)
    ref = np.zeros((4, 5), dtype=np.float32)
    ref[1, :5] = 0.25

    # Null baseline has strictly increasing values on valid cells
    null_arr = np.arange(20, dtype=np.float32).reshape(4, 5) * 0.1
    null_arr[0, 0] = -9999.0  # outside valid land

    res = null_mod.select_area_matched_threshold_m(
        null_depth_m=null_arr,
        ref_depth_m=ref,
        valid_land_mask=valid,
        ref_threshold_m=0.1524,
        cell_area_m2=4.0,
    )

    assert res["target_cells"] == 5
    assert res["achieved_cells"] == 5
    # Top 5 values are 1.9, 1.8, 1.7, 1.6, 1.5 -> matched threshold is 1.5 m
    assert res["matched_threshold_m"] == pytest.approx(1.5, abs=1e-5)
    assert res["achieved_area_km2"] == pytest.approx(res["target_area_km2"], abs=1e-9)


def test_block_bootstrap_determinism_and_paired_delta_sign() -> None:
    """Same seed produces identical CIs, and paired delta follows arm_a minus arm_b."""
    rng = np.random.default_rng(123)
    # 60 report points and 120 control points spread across 4x4 500 m blocks
    xs_p = rng.uniform(0.0, 2000.0, size=60)
    ys_p = rng.uniform(0.0, 2000.0, size=60)
    xs_c = rng.uniform(0.0, 2000.0, size=120)
    ys_c = rng.uniform(0.0, 2000.0, size=120)

    # Arm A has strong signal (high scores on reports, low on controls)
    a_pts = rng.uniform(0.20, 0.50, size=60)
    a_ctrl = rng.uniform(0.00, 0.04, size=120)
    # Arm B is weaker (random noise)
    b_pts = rng.uniform(0.00, 0.10, size=60)
    b_ctrl = rng.uniform(0.00, 0.10, size=120)

    events = [
        {
            "id": "ev1",
            "xs_pts": xs_p,
            "ys_pts": ys_p,
            "xs_ctrl": xs_c,
            "ys_ctrl": ys_c,
            "arm_a_pts": {25.0: a_pts},
            "arm_a_ctrl": {25.0: a_ctrl},
            "arm_b_pts": {25.0: b_pts},
            "arm_b_ctrl": {25.0: b_ctrl},
        }
    ]

    r1 = boot_mod.bootstrap_point_ensemble(
        events,
        radii_m=(25.0,),
        block_size_m=500.0,
        n_replicates=100,
        seed=42,
        arm_a_key="sfincs",
        arm_b_key="null_fillsink",
    )
    r2 = boot_mod.bootstrap_point_ensemble(
        events,
        radii_m=(25.0,),
        block_size_m=500.0,
        n_replicates=100,
        seed=42,
        arm_a_key="sfincs",
        arm_b_key="null_fillsink",
    )
    assert r1 == r2

    # Paired delta sign convention: sfincs minus null_fillsink > 0 when sfincs is stronger
    delta_auc = r1["pooled"]["25m"]["paired_delta"]["roc_auc"]
    assert delta_auc["point"] > 0.3
    assert delta_auc["ci_low"] > 0.0
    assert delta_auc["excludes_zero"] is True

    # Swapping Arm A and Arm B must negate the point delta
    events_swapped = [
        {
            **events[0],
            "arm_a_pts": {25.0: b_pts},
            "arm_a_ctrl": {25.0: b_ctrl},
            "arm_b_pts": {25.0: a_pts},
            "arm_b_ctrl": {25.0: a_ctrl},
        }
    ]
    r_swap = boot_mod.bootstrap_point_ensemble(
        events_swapped,
        radii_m=(25.0,),
        block_size_m=500.0,
        n_replicates=100,
        seed=42,
        arm_a_key="null_fillsink",
        arm_b_key="sfincs",
    )
    delta_swap = r_swap["pooled"]["25m"]["paired_delta"]["roc_auc"]
    assert delta_swap["point"] == pytest.approx(-delta_auc["point"], abs=1e-4)
    assert delta_swap["ci_high"] < 0.0
    assert delta_swap["excludes_zero"] is True


def test_shared_cross_storm_blocks_widen_or_preserve_pooled_ci() -> None:
    """When two identical storms share the same spatial blocks, shared_blocks=True
    produces wider pooled CIs than assuming independent events (shared_blocks=False)."""
    rng = np.random.default_rng(77)
    xs_p = rng.uniform(0.0, 2000.0, size=60)
    ys_p = rng.uniform(0.0, 2000.0, size=60)
    xs_c = rng.uniform(0.0, 2000.0, size=120)
    ys_c = rng.uniform(0.0, 2000.0, size=120)
    # Create strong spatial clustering so block variance is substantial
    a_pts = np.where(xs_p < 1000.0, 0.35, 0.01)
    a_ctrl = np.where(xs_c < 1000.0, 0.10, 0.01)
    b_pts = np.full(60, 0.02)
    b_ctrl = np.full(120, 0.02)
    ev1 = {
        "id": "ev1",
        "xs_pts": xs_p,
        "ys_pts": ys_p,
        "xs_ctrl": xs_c,
        "ys_ctrl": ys_c,
        "arm_a_pts": {25.0: a_pts},
        "arm_a_ctrl": {25.0: a_ctrl},
        "arm_b_pts": {25.0: b_pts},
        "arm_b_ctrl": {25.0: b_ctrl},
    }
    ev2 = {**ev1, "id": "ev2"}
    r_shared = boot_mod.bootstrap_point_ensemble(
        [ev1, ev2],
        radii_m=(25.0,),
        block_size_m=500.0,
        n_replicates=300,
        seed=42,
        shared_blocks=True,
    )
    r_indep = boot_mod.bootstrap_point_ensemble(
        [ev1, ev2],
        radii_m=(25.0,),
        block_size_m=500.0,
        n_replicates=300,
        seed=42,
        shared_blocks=False,
    )
    w_shared = (
        r_shared["pooled"]["25m"]["arm_a"]["capture_rate"]["ci_high"]
        - r_shared["pooled"]["25m"]["arm_a"]["capture_rate"]["ci_low"]
    )
    w_indep = (
        r_indep["pooled"]["25m"]["arm_a"]["capture_rate"]["ci_high"]
        - r_indep["pooled"]["25m"]["arm_a"]["capture_rate"]["ci_low"]
    )
    assert w_shared > w_indep


def test_partial_spearman_removes_confounder() -> None:
    """Partial Spearman removes spurious association driven purely by a shared confounder Z."""
    rng = np.random.default_rng(7)
    n = 400
    z = rng.uniform(1.0, 100.0, size=n)
    # X and Y both depend strongly on Z, with independent noise
    x = 2.0 * z + rng.normal(0.0, 5.0, size=n)
    y = 3.0 * z + rng.normal(0.0, 5.0, size=n)

    raw_rho, _ = val_mod._safe_spearman(x, y)
    part_rho, part_p = null_mod.compute_partial_spearman(x, y, z)
    assert raw_rho is not None and raw_rho > 0.90
    assert part_rho is not None and abs(part_rho) < 0.15
    assert part_p is not None and part_p > 0.05

    # Now add genuine direct coupling between X and Y independent of Z
    signal = rng.normal(0.0, 10.0, size=n)
    x_sig = z + signal
    y_sig = z + signal + rng.normal(0.0, 2.0, size=n)
    part_rho_sig, part_p_sig = null_mod.compute_partial_spearman(x_sig, y_sig, z)
    assert part_rho_sig is not None and part_rho_sig > 0.85
    assert part_p_sig is not None and part_p_sig < 1e-6


def test_compute_nfip_normalized_metrics_excludes_zero_land() -> None:
    """Normalized NFIP metrics exclude zero-valid-land tracts and return valid stats."""
    df = pd.DataFrame(
        {
            "census_tract": [f"t{i}" for i in range(10)],
            "claim_count": [0, 0, 1, 2, 3, 4, 5, 6, 8, 0],
            "flooded_land_area_m2": [10, 20, 40, 80, 120, 160, 200, 240, 300, 0],
            "valid_land_area_m2": [1000] * 9 + [0],
        }
    )
    res = null_mod.compute_nfip_normalized_metrics(df, val_mod)
    assert res["n_tracts_valid_land_gt_0"] == 9
    assert res["n_tracts_zero_valid_land_excluded"] == 1
    norm = res["claims_per_km2_vs_flooded_fraction"]
    assert norm["spearman_rho"] is not None and norm["spearman_rho"] > 0.95
    assert norm["kendall_tau_b"] is not None and norm["kendall_tau_b"] > 0.90
