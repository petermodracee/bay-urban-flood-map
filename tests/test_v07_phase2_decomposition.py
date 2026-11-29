"""Offline unit tests for v0.7 Phase 2 hazard decomposition and report rendering."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_v07_decomp_mod() -> Any:
    spec = importlib.util.spec_from_file_location(
        "val_v07_decomp",
        REPO_ROOT / "pipeline" / "03_validate_v07_decomposition.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_compute_hazard_decomposition_areas_exact_partition_and_synergy() -> None:
    """Driver partition sums exactly to compound area and isolates nonlinear synergy."""
    mod = _load_v07_decomp_mod()

    # 2x3 grid of 100 m x 100 m cells -> 0.01 km^2 per cell
    # Cell (0,0): rain-only driver (rain=0.20, coast=0.00, comp=0.20)
    # Cell (0,1): coast-only driver (rain=0.00, coast=0.30, comp=0.30)
    # Cell (0,2): both drivers overlap + synergy (rain=0.20, coast=0.25, comp=0.45 -> syn=0.20)
    # Cell (1,0): synergy-only new inundation (rain=0.03, coast=0.02, comp=0.10 -> syn=0.07)
    # Cell (1,1): dry valid land (0, 0, 0)
    # Cell (1,2): masked open water (valid_land_mask=False; must be excluded)
    rain_m = np.array([[0.20, 0.00, 0.20], [0.03, 0.00, 1.50]], dtype=np.float32)
    coast_m = np.array([[0.00, 0.30, 0.25], [0.02, 0.00, 2.00]], dtype=np.float32)
    comp_m = np.array([[0.20, 0.30, 0.45], [0.10, 0.00, 3.00]], dtype=np.float32)
    valid_land = np.array([[True, True, True], [True, True, False]], dtype=bool)

    res = mod.compute_hazard_decomposition_areas(
        rain_depth_m=rain_m,
        coast_depth_m=coast_m,
        compound_depth_m=comp_m,
        valid_land_mask=valid_land,
        pixel_area_m2=10_000.0,
        thresholds_m=(0.05, 0.1524),
    )

    assert res["valid_land_area_km2"] == pytest.approx(0.05)
    assert res["max_rain_depth_m"] == pytest.approx(0.20)
    assert res["max_coast_depth_m"] == pytest.approx(0.30)
    assert res["max_compound_depth_m"] == pytest.approx(0.45)
    assert res["max_synergy_depth_m"] == pytest.approx(0.20)

    t05 = res["by_threshold"]["0.05m"]
    assert t05["rain_area_km2"] == pytest.approx(0.02)
    assert t05["coast_area_km2"] == pytest.approx(0.02)
    assert t05["compound_area_km2"] == pytest.approx(0.04)
    assert t05["rain_only_driver_km2"] == pytest.approx(0.01)
    assert t05["coast_only_driver_km2"] == pytest.approx(0.01)
    assert t05["overlap_both_drivers_km2"] == pytest.approx(0.01)
    assert t05["synergy_only_new_area_km2"] == pytest.approx(0.01)
    assert t05["synergy_depth_area_km2"] == pytest.approx(0.02)
    assert (
        t05["rain_only_driver_km2"]
        + t05["coast_only_driver_km2"]
        + t05["overlap_both_drivers_km2"]
        + t05["synergy_only_new_area_km2"]
    ) == pytest.approx(t05["compound_area_km2"])
    assert (
        t05["rain_only_share_pct"]
        + t05["coast_only_share_pct"]
        + t05["overlap_share_pct"]
        + t05["synergy_only_share_pct"]
    ) == pytest.approx(100.0)

    t15 = res["by_threshold"]["0.1524m"]
    assert t15["compound_area_km2"] == pytest.approx(0.03)
    assert t15["synergy_depth_area_km2"] == pytest.approx(0.01)
    assert t15["synergy_only_new_area_km2"] == pytest.approx(0.0)


def test_compute_hazard_decomposition_areas_handles_nodata_and_zero_flood() -> None:
    """NoData cells map to 0 depth and zero-flood domains return clean 0% shares."""
    mod = _load_v07_decomp_mod()
    nd = np.float32(-9999.0)
    rain_m = np.array([[nd, 0.0]], dtype=np.float32)
    coast_m = np.array([[0.0, np.nan]], dtype=np.float32)
    comp_m = np.array([[nd, 0.0]], dtype=np.float32)
    valid_land = np.array([[True, True]], dtype=bool)

    res = mod.compute_hazard_decomposition_areas(
        rain_depth_m=rain_m,
        coast_depth_m=coast_m,
        compound_depth_m=comp_m,
        valid_land_mask=valid_land,
        pixel_area_m2=4.0,
    )
    t05 = res["by_threshold"]["0.05m"]
    assert t05["compound_area_km2"] == 0.0
    assert t05["rain_only_share_pct"] == 0.0
    assert res["max_synergy_depth_m"] == 0.0


def test_compute_single_mode_area_summary() -> None:
    """Single-mode summary computes wet areas and max depth on valid land only."""
    mod = _load_v07_decomp_mod()
    depth_m = np.array([[0.0, 0.08], [0.25, 5.0]], dtype=np.float32)
    valid_land = np.array([[True, True], [True, False]], dtype=bool)

    res = mod.compute_single_mode_area_summary(
        depth_m=depth_m,
        valid_land_mask=valid_land,
        pixel_area_m2=1000.0,
    )
    assert res["valid_land_area_km2"] == pytest.approx(0.003)
    assert res["max_depth_m"] == pytest.approx(0.25)
    assert res["by_threshold"]["0.05m"]["wet_cells"] == 2
    assert res["by_threshold"]["0.1524m"]["wet_cells"] == 1


def test_render_v07_decomposition_report_smoke() -> None:
    """Markdown report renderer formats all required v0.7 Phase 2 sections."""
    mod = _load_v07_decomp_mod()

    def _tb_entry() -> dict[str, Any]:
        return {
            "raw": {"hit_rate": 0.39, "false_alarm_ratio": 0.71, "csi": 0.20},
            "deep_and_contiguous_5574m2": {
                "hit_rate": 0.36,
                "false_alarm_ratio": 0.59,
                "csi": 0.24,
            },
            "wppz_u2hi_elevation_comparison": {
                "raw_rounded_up_contourmax": {
                    "all_zone_cells": {
                        "depth_rmse_m": 0.30,
                        "depth_mae_m": 0.09,
                        "depth_bias_m": 0.04,
                        "depth_spearman_rho": 0.85,
                    },
                    "mutually_wet_cells": {
                        "n_cells": 1000,
                        "depth_rmse_m": 0.41,
                        "depth_mae_m": 0.22,
                        "depth_bias_m": 0.13,
                        "depth_pearson_r": 0.74,
                        "depth_spearman_rho": 0.77,
                    },
                },
                "approx_rounding_corrected_midpoint": {
                    "all_zone_cells": {
                        "depth_rmse_m": 0.32,
                        "depth_mae_m": 0.11,
                        "depth_bias_m": 0.08,
                        "depth_spearman_rho": 0.80,
                    },
                    "mutually_wet_cells": {
                        "n_cells": 900,
                        "depth_rmse_m": 0.48,
                        "depth_mae_m": 0.32,
                        "depth_bias_m": 0.27,
                        "depth_pearson_r": 0.73,
                        "depth_spearman_rho": 0.76,
                    },
                },
            },
        }

    def _buf_list() -> list[dict[str, Any]]:
        return [
            {
                "radius_m": r,
                "ar_roc_auc": 0.60,
                "thresholds": {
                    "0.05m": {"capture_rate": 0.5, "control_rate": 0.3, "lift": 1.667}
                },
            }
            for r in (0.0, 25.0, 50.0)
        ]

    def _mode_block() -> dict[str, Any]:
        return {
            "events": [
                {
                    "id": "ar_20221231",
                    "label": "Dec 31, 2022 AR",
                    "valid_land_points": 424,
                    "by_buffer": _buf_list(),
                }
            ],
            "unweighted_mean": {"ensemble_mean": {"by_buffer": _buf_list()}},
            "pooled": {"total_points": 424, "by_buffer": _buf_list()},
        }

    area_block = {
        "max_synergy_depth_m": 0.12,
        "by_threshold": {
            "0.05m": {
                "rain_area_km2": 5.0,
                "coast_area_km2": 0.2,
                "compound_area_km2": 5.3,
                "synergy_depth_area_km2": 0.05,
                "rain_only_driver_km2": 4.9,
                "coast_only_driver_km2": 0.1,
                "overlap_both_drivers_km2": 0.2,
                "synergy_only_new_area_km2": 0.1,
                "rain_only_share_pct": 92.5,
                "coast_only_share_pct": 1.9,
                "overlap_share_pct": 3.8,
                "synergy_only_share_pct": 1.9,
            },
            "0.1524m": {
                "rain_area_km2": 2.0,
                "coast_area_km2": 0.1,
                "compound_area_km2": 2.1,
                "synergy_depth_area_km2": 0.01,
                "rain_only_driver_km2": 1.9,
                "coast_only_driver_km2": 0.1,
                "overlap_both_drivers_km2": 0.1,
                "synergy_only_new_area_km2": 0.0,
                "rain_only_share_pct": 90.5,
                "coast_only_share_pct": 4.8,
                "overlap_share_pct": 4.8,
                "synergy_only_share_pct": 0.0,
            },
        },
    }

    metrics = {
        "tier_b_sfpuc_100yr": {
            "100yr_rain": _tb_entry(),
            "100yr_slr0ft_compound": _tb_entry(),
        },
        "ar_4event_decomposition": {
            "events": [
                {
                    "id": "ar_20221231",
                    "label": "Dec 31, 2022 AR",
                    "area_decomposition": area_block,
                    "tier_a_presidio": {
                        "rain": {"rmse_m": 0.5, "mae_m": 0.4, "bias_m": -0.2},
                        "coast": {"rmse_m": 0.02, "mae_m": 0.01, "bias_m": 0.00},
                        "compound": {"rmse_m": 0.02, "mae_m": 0.01, "bias_m": 0.00},
                    },
                }
            ],
            "tier_d_311_row": {m: _mode_block() for m in ("rain", "coast", "compound")},
            "tier_c_dispatches_row": {
                m: _mode_block() for m in ("rain", "coast", "compound")
            },
        },
        "design_storm_decomposition": [
            {"id": "sf_citywide_100yr_slr0ft", "area_decomposition": area_block}
        ],
        "coast_only_matrix": [
            {
                "id": "sf_citywide_coast_winter_tide_slr0ft",
                "coastal_tier": "winter_tide",
                "slr": "0ft",
                "area_summary": {
                    "max_depth_m": 0.5,
                    "by_threshold": {
                        "0.05m": {"wet_area_km2": 0.2},
                        "0.1524m": {"wet_area_km2": 0.1},
                    },
                },
            }
        ],
    }

    md = mod.render_v07_decomposition_report(metrics)
    assert "Tier B — SFPUC 100-Yr Benchmark" in md
    assert "4-AR Historical Hazard Decomposition" in md
    assert "Design Storm Hazard Decomposition" in md
    assert "Coast-Only Inundation Matrix" in md
    assert "`100yr_rain`" in md


def test_resolve_reference_time_utc_uses_rain_start_date_for_ar_rain_only() -> None:
    """Historical AR rain-only runs with constant_msl or slr=None must use rain start_date."""
    spec = importlib.util.spec_from_file_location(
        "build02", REPO_ROOT / "pipeline" / "02_build_sfincs.py"
    )
    assert spec is not None and spec.loader is not None
    build_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_mod)

    sfincs_cfg = {"reference_time_utc": "2020-01-01T00:00:00"}
    rain_cfg = {"start_date": "2022-12-31", "duration_hr": 48}
    const_msl_cfg = {"tide_method": "constant_msl", "duration_hr": 48}

    tref_coastal = build_mod.resolve_reference_time_utc(
        sfincs_cfg, rain_cfg, const_msl_cfg
    )
    tref_inland = build_mod.resolve_reference_time_utc(sfincs_cfg, rain_cfg, None)
    assert tref_coastal.isoformat() == "2022-12-31T00:00:00"
    assert tref_inland.isoformat() == "2022-12-31T00:00:00"
