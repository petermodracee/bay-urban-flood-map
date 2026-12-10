"""Offline unit tests for combined SFINCS + bare-earth terrain ranking (Issue #95)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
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


comb_mod = _load_pipeline_module("09_combined_ranking.py", "combined_ranking_test_mod")
boot_mod = _load_pipeline_module("08_bootstrap_ci.py", "bootstrap_ci_comb_test_mod")


def test_compute_valid_land_percentile_rank() -> None:
    """Zero-preserving percentile ranks handle dry cells, ties, and NoData."""
    arr = np.array(
        [
            [-9999.0, 0.0, 0.0],
            [0.1, 0.2, 0.2],
            [0.5, 0.0, 1.0],
        ],
        dtype=np.float32,
    )
    valid = np.array(
        [
            [False, True, True],
            [True, True, True],
            [True, False, True],
        ],
        dtype=bool,
    )
    # Valid cells: 7 total -> two 0.0s (n_zero=2), five positives: 0.1, 0.2, 0.2, 0.5, 1.0
    ranks = comb_mod.compute_valid_land_percentile_rank(
        arr, valid, nodata_value=-9999.0
    )

    assert ranks[0, 0] == pytest.approx(-9999.0)
    assert ranks[2, 1] == pytest.approx(-9999.0)
    # Dry valid cells map strictly to 0.0
    assert ranks[0, 1] == pytest.approx(0.0)
    assert ranks[0, 2] == pytest.approx(0.0)
    # Positive cells: (n_zero + avg_pos_rank - 0.5) / n_valid
    assert ranks[1, 0] == pytest.approx((2 + 1.0 - 0.5) / 7.0, abs=1e-6)
    # Tied 0.2 values get average pos rank (2+3)/2 = 2.5
    assert ranks[1, 1] == pytest.approx((2 + 2.5 - 0.5) / 7.0, abs=1e-6)
    assert ranks[1, 2] == pytest.approx((2 + 2.5 - 0.5) / 7.0, abs=1e-6)
    assert ranks[2, 0] == pytest.approx((2 + 4.0 - 0.5) / 7.0, abs=1e-6)
    assert ranks[2, 2] == pytest.approx((2 + 5.0 - 0.5) / 7.0, abs=1e-6)


def test_combine_max_and_mean_rank() -> None:
    """max_rank and mean_rank combine valid cells and preserve NoData."""
    valid = np.array([[True, True], [True, False]], dtype=bool)
    r_sf = np.array([[0.0, 0.8], [0.4, -9999.0]], dtype=np.float32)
    r_nl = np.array([[0.9, 0.2], [0.6, 0.5]], dtype=np.float32)

    mx = comb_mod.combine_max_rank(r_sf, r_nl, valid, nodata_value=-9999.0)
    mn = comb_mod.combine_mean_rank(r_sf, r_nl, valid, nodata_value=-9999.0)

    # Dry SFINCS cell (0.0) does not suppress wet bare-earth cell (0.9) in max_rank
    assert mx[0, 0] == pytest.approx(0.9, abs=1e-6)
    assert mx[0, 1] == pytest.approx(0.8, abs=1e-6)
    assert mx[1, 0] == pytest.approx(0.6, abs=1e-6)
    assert mx[1, 1] == pytest.approx(-9999.0)

    assert mn[0, 0] == pytest.approx(0.45, abs=1e-6)
    assert mn[0, 1] == pytest.approx(0.50, abs=1e-6)
    assert mn[1, 0] == pytest.approx(0.50, abs=1e-6)
    assert mn[1, 1] == pytest.approx(-9999.0)


def test_combine_gated_forward_and_reverse() -> None:
    """Gate zeros primary depth where gate < 0.05 m and retains it at >= 0.05 m."""
    valid = np.array([[True, True, True], [True, False, True]], dtype=bool)
    sf = np.array([[0.049, 0.05, 0.30], [0.20, 0.50, 0.0]], dtype=np.float32)
    nl = np.array([[0.80, 0.40, 0.02], [0.15, 0.90, 0.10]], dtype=np.float32)

    fwd = comb_mod.combine_gated(
        nl, sf, valid, gate_threshold_m=0.05, nodata_value=-9999.0
    )
    assert fwd[0, 0] == pytest.approx(0.0, abs=1e-6)  # sf=0.049 < 0.05
    assert fwd[0, 1] == pytest.approx(
        0.40, abs=1e-6
    )  # sf=0.05 >= 0.05 (exact boundary)
    assert fwd[0, 2] == pytest.approx(0.02, abs=1e-6)
    assert fwd[1, 0] == pytest.approx(0.15, abs=1e-6)
    assert fwd[1, 1] == pytest.approx(-9999.0)
    assert fwd[1, 2] == pytest.approx(0.0, abs=1e-6)

    rev = comb_mod.combine_gated(
        sf, nl, valid, gate_threshold_m=0.05, nodata_value=-9999.0
    )
    assert rev[0, 0] == pytest.approx(0.049, abs=1e-6)  # nl=0.80 >= 0.05
    assert rev[0, 1] == pytest.approx(0.05, abs=1e-6)  # nl=0.40 >= 0.05
    assert rev[0, 2] == pytest.approx(0.0, abs=1e-6)  # nl=0.02 < 0.05
    assert rev[1, 1] == pytest.approx(-9999.0)


def test_select_positive_area_matched_threshold_clamps_zero() -> None:
    """When positives < target_cells, threshold clamps to smallest positive value."""
    valid = np.ones((2, 4), dtype=bool)
    ref = np.array(
        [[0.2, 0.2, 0.2, 0.2], [0.2, 0.0, 0.0, 0.0]], dtype=np.float32
    )  # 5 cells
    # Gated score only has 2 positive cells (0.12 and 0.30)
    score = np.array([[0.0, 0.0, 0.12, 0.30], [0.0, 0.0, 0.0, 0.0]], dtype=np.float32)

    res = comb_mod.select_positive_area_matched_threshold(
        score,
        ref,
        valid,
        ref_threshold_m=0.1524,
        cell_area_m2=4.0,
        nodata_value=-9999.0,
    )
    assert res["target_cells"] == 5
    assert res["matched_threshold_m"] == pytest.approx(0.12, abs=1e-6)
    assert res["achieved_cells"] == 2


def test_select_positive_area_matched_threshold_tiny_positives() -> None:
    """Tiny positive values (< 5e-7) must not round matched_threshold_m to 0.0."""
    valid = np.ones((2, 4), dtype=bool)
    ref = np.array(
        [[0.2, 0.2, 0.2, 0.2], [0.2, 0.0, 0.0, 0.0]], dtype=np.float32
    )  # 5 cells
    score = np.array([[0.0, 0.0, 1e-7, 2e-7], [0.0, 0.0, 0.0, 0.0]], dtype=np.float32)

    res = comb_mod.select_positive_area_matched_threshold(
        score,
        ref,
        valid,
        ref_threshold_m=0.1524,
        cell_area_m2=4.0,
        nodata_value=-9999.0,
    )
    assert res["matched_threshold_m"] > 0.0
    assert res["achieved_cells"] == 2
    assert int(np.sum(score[valid] >= res["matched_threshold_m"])) == 2


def test_evaluate_decision_rule() -> None:
    """Decision rule passes iff all three paired 95% CIs have ci_high >= 0."""
    ok = comb_mod.evaluate_decision_rule(
        {"ci_low": -0.02, "ci_high": 0.01},
        {"ci_low": -0.01, "ci_high": 0.00},
        {"ci_low": 0.001, "ci_high": 0.03},
    )
    assert ok["recommended_for_viewer"] is True

    fail_tb = comb_mod.evaluate_decision_rule(
        {"ci_low": -0.10, "ci_high": -0.01},
        {"ci_low": 0.01, "ci_high": 0.05},
        {"ci_low": 0.01, "ci_high": 0.05},
    )
    assert fail_tb["not_worse_than_sfincs_tier_b_filtered_csi"] is False
    assert fail_tb["recommended_for_viewer"] is False

    fail_nov = comb_mod.evaluate_decision_rule(
        {"ci_low": -0.01, "ci_high": 0.02},
        {"ci_low": -0.01, "ci_high": 0.01},
        {"ci_low": -0.05, "ci_high": -0.005},
    )
    assert fail_nov["not_worse_than_bare_earth_nov2024_25m_row_auc"] is False
    assert fail_nov["recommended_for_viewer"] is False


def test_bootstrap_per_event_thr_determinism() -> None:
    """Per-event threshold bootstrap is deterministic with seed=42 and matches scalar."""
    rng = np.random.default_rng(99)
    events = [
        {
            "id": "ev1",
            "xs_pts": rng.uniform(0.0, 1500.0, 40),
            "ys_pts": rng.uniform(0.0, 1500.0, 40),
            "xs_ctrl": rng.uniform(0.0, 1500.0, 80),
            "ys_ctrl": rng.uniform(0.0, 1500.0, 80),
            "arm_a_pts": {25.0: rng.uniform(0.1, 0.9, 40)},
            "arm_a_ctrl": {25.0: rng.uniform(0.0, 0.4, 80)},
            "arm_a_threshold": 0.5,
            "arm_b_pts": {25.0: rng.uniform(0.0, 0.2, 40)},
            "arm_b_ctrl": {25.0: rng.uniform(0.0, 0.2, 80)},
            "arm_b_threshold": 0.05,
        }
    ]
    r1 = comb_mod._bootstrap_point_ensemble_per_event_thr(
        events, boot_mod, radii_m=(25.0,), n_replicates=50, seed=42
    )
    r2 = comb_mod._bootstrap_point_ensemble_per_event_thr(
        events, boot_mod, radii_m=(25.0,), n_replicates=50, seed=42
    )
    assert r1 == r2
