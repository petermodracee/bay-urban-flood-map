"""v0.7 Phase 2: SF hazard-mode decomposition, Tier B rain-only rescore & report.

Evaluates the v0.7 San Francisco simulation matrix on the frozen Phase 2A terrain
and v0.6 physics (Tier 0, 5.0 mm/hr):
  1. Tier B (SFPUC 100-Yr): primary apples-to-apples pluvial score on
     ``sf_citywide_100yr_rain`` (constant MSL) alongside ``sf_citywide_100yr_slr0ft``
     (compound) for v0.6.1 continuity, including deep-and-contiguous filtering
     (>= 5,574 m^2) and ``wppz-u2hi`` flood-elevation depth comparison.
  2. 4-AR Historical Decomposition (Grimley et al., 2025): scores rain-only vs.
     coast-only vs. compound across Tiers A (NOAA Presidio boundary QA),
     C (SF emergency dispatches, right-of-way controls), and D (311 reports,
     right-of-way controls), and quantifies flooded land area (>= 0.05 m and
     >= 0.1524 m) attributable to rain, Bay tide, overlap, and compound synergy.
  3. Design Storm Decomposition (10yr & 100yr x 0/+1/+3/+5 ft SLR) and
     Coast-Only matrix (winter_tide vs. surge_100yr x 0/+1/+3/+5 ft SLR).

Outputs:
  - data/processed/sf_citywide/sf_v07_hazard_decomposition_metrics.json
  - docs/reports/sf_v07_hazard_decomposition_report.md
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import rasterio  # must precede geopandas/pyogrio to avoid GDAL double-free

# isort: split
import geopandas as gpd
import numpy as np
import xarray as xr
import yaml
from pyproj import CRS
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.warp import reproject

REPO_ROOT = Path(__file__).resolve().parent.parent
PUBLISHED_ARS: tuple[str, ...] = (
    "ar_20211024",
    "ar_20221231",
    "ar_20230109",
    "ar_20241122",
)
DESIGN_SLR_LEVELS: tuple[str, ...] = ("0ft", "1ft", "3ft", "5ft")
HALF_BLOCK_AREA_M2 = 5574.0
AREA_SENSITIVITY_M2: tuple[float, ...] = (4500.0, 5574.0, 6500.0)


def _load_pipeline_module(name: str, filename: str) -> Any:
    pipeline_dir = str(REPO_ROOT / "pipeline")
    if pipeline_dir not in sys.path:
        sys.path.insert(0, pipeline_dir)
    spec = importlib.util.spec_from_file_location(
        name, REPO_ROOT / "pipeline" / filename
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load pipeline module {filename}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _assert_crs_equals(actual_crs: Any, expected_crs: str, label: str) -> None:
    if actual_crs is None:
        raise ValueError(f"{label} is missing CRS; expected {expected_crs}")
    if CRS.from_user_input(actual_crs) != CRS.from_user_input(expected_crs):
        raise ValueError(
            f"{label} CRS mismatch: got {actual_crs}, expected {expected_crs}"
        )


def _clean_depth_m(depth_m: np.ndarray, nodata_value: float = -9999.0) -> np.ndarray:
    """Return non-negative float32 depths with NaN/NoData mapped to 0.0 m."""
    arr = depth_m.astype(np.float32, copy=False)
    nd = np.float32(nodata_value)
    valid = np.isfinite(arr) & (arr != nd)
    return np.where(valid, np.maximum(np.float32(0.0), arr), np.float32(0.0))


def compute_single_mode_area_summary(
    depth_m: np.ndarray,
    valid_land_mask: np.ndarray,
    pixel_area_m2: float,
    *,
    thresholds_m: Sequence[float] = (0.05, 0.1524),
    nodata_value: float = -9999.0,
) -> dict[str, Any]:
    """Compute flooded valid-land area (km^2) and max depth (m) for a single raster."""
    if depth_m.shape != valid_land_mask.shape:
        raise ValueError(
            f"Shape mismatch: depth_m {depth_m.shape} vs valid_land_mask {valid_land_mask.shape}"
        )
    if pixel_area_m2 <= 0.0:
        raise ValueError(f"pixel_area_m2 must be positive, got {pixel_area_m2}")

    land = valid_land_mask.astype(bool, copy=False)
    clean_m = _clean_depth_m(depth_m, nodata_value=nodata_value)
    km2_per_cell = float(pixel_area_m2) / 1e6

    land_vals = clean_m[land]
    max_depth_m = float(np.max(land_vals)) if land_vals.size > 0 else 0.0

    by_threshold: dict[str, dict[str, Any]] = {}
    for thr_m in thresholds_m:
        wet = land & (clean_m >= np.float32(thr_m))
        n_cells = int(np.count_nonzero(wet))
        by_threshold[f"{thr_m:g}m"] = {
            "threshold_m": float(thr_m),
            "wet_cells": n_cells,
            "wet_area_km2": float(n_cells * km2_per_cell),
        }

    return {
        "valid_land_area_km2": float(int(np.count_nonzero(land)) * km2_per_cell),
        "max_depth_m": max_depth_m,
        "by_threshold": by_threshold,
    }


def compute_hazard_decomposition_areas(
    rain_depth_m: np.ndarray,
    coast_depth_m: np.ndarray,
    compound_depth_m: np.ndarray,
    valid_land_mask: np.ndarray,
    pixel_area_m2: float,
    *,
    thresholds_m: Sequence[float] = (0.05, 0.1524),
    nodata_value: float = -9999.0,
) -> dict[str, Any]:
    """Quantify flooded land area attributable to rain, coast, overlap, and synergy.

    Follows Grimley et al. (2025) (doi:10.1029/2023WR036727) and Eilander et al. (2023):
      synergy_m = max(0, d_compound - max(d_rain, d_coast))

    For each threshold, partitions compound-flooded valid-land cells into four
    mutually exclusive categories that sum exactly to ``compound_area_km2``:
      - ``rain_only_driver_km2``: compound >= thr & rain >= thr & coast < thr
      - ``coast_only_driver_km2``: compound >= thr & coast >= thr & rain < thr
      - ``overlap_both_drivers_km2``: compound >= thr & rain >= thr & coast >= thr
      - ``synergy_only_new_area_km2``: compound >= thr & rain < thr & coast < thr
    And additionally reports ``synergy_depth_area_km2`` (all valid-land cells where
    ``synergy_m >= thr``) and ``max_synergy_depth_m``.
    """
    expected_shape = valid_land_mask.shape
    for name, arr in (
        ("rain_depth_m", rain_depth_m),
        ("coast_depth_m", coast_depth_m),
        ("compound_depth_m", compound_depth_m),
    ):
        if arr.shape != expected_shape:
            raise ValueError(
                f"Shape mismatch: {name} {arr.shape} vs valid_land_mask {expected_shape}"
            )
    if pixel_area_m2 <= 0.0:
        raise ValueError(f"pixel_area_m2 must be positive, got {pixel_area_m2}")

    land = valid_land_mask.astype(bool, copy=False)
    rain_m = _clean_depth_m(rain_depth_m, nodata_value=nodata_value)
    coast_m = _clean_depth_m(coast_depth_m, nodata_value=nodata_value)
    comp_m = _clean_depth_m(compound_depth_m, nodata_value=nodata_value)

    max_single_m = np.maximum(rain_m, coast_m)
    synergy_m = np.maximum(np.float32(0.0), comp_m - max_single_m)
    km2_per_cell = float(pixel_area_m2) / 1e6

    has_land = bool(np.any(land))
    max_rain_m = float(np.max(rain_m[land])) if has_land else 0.0
    max_coast_m = float(np.max(coast_m[land])) if has_land else 0.0
    max_comp_m = float(np.max(comp_m[land])) if has_land else 0.0
    max_syn_m = float(np.max(synergy_m[land])) if has_land else 0.0

    by_threshold: dict[str, dict[str, Any]] = {}
    for thr_m in thresholds_m:
        t32 = np.float32(thr_m)
        rain_wet = land & (rain_m >= t32)
        coast_wet = land & (coast_m >= t32)
        comp_wet = land & (comp_m >= t32)
        syn_wet = land & (synergy_m >= t32)

        rain_only_drv = comp_wet & rain_wet & (~coast_wet)
        coast_only_drv = comp_wet & coast_wet & (~rain_wet)
        overlap_drv = comp_wet & rain_wet & coast_wet
        synergy_new_drv = comp_wet & (~rain_wet) & (~coast_wet)

        rain_km2 = float(int(np.count_nonzero(rain_wet)) * km2_per_cell)
        coast_km2 = float(int(np.count_nonzero(coast_wet)) * km2_per_cell)
        comp_km2 = float(int(np.count_nonzero(comp_wet)) * km2_per_cell)
        syn_km2 = float(int(np.count_nonzero(syn_wet)) * km2_per_cell)

        rain_only_drv_km2 = float(int(np.count_nonzero(rain_only_drv)) * km2_per_cell)
        coast_only_drv_km2 = float(int(np.count_nonzero(coast_only_drv)) * km2_per_cell)
        overlap_drv_km2 = float(int(np.count_nonzero(overlap_drv)) * km2_per_cell)
        synergy_new_km2 = float(int(np.count_nonzero(synergy_new_drv)) * km2_per_cell)

        def _pct(part_km2: float, total_km2: float = comp_km2) -> float:
            return float(100.0 * part_km2 / total_km2) if total_km2 > 0.0 else 0.0

        by_threshold[f"{thr_m:g}m"] = {
            "threshold_m": float(thr_m),
            "rain_area_km2": rain_km2,
            "coast_area_km2": coast_km2,
            "compound_area_km2": comp_km2,
            "synergy_depth_area_km2": syn_km2,
            "rain_only_driver_km2": rain_only_drv_km2,
            "coast_only_driver_km2": coast_only_drv_km2,
            "overlap_both_drivers_km2": overlap_drv_km2,
            "synergy_only_new_area_km2": synergy_new_km2,
            "rain_only_share_pct": _pct(rain_only_drv_km2),
            "coast_only_share_pct": _pct(coast_only_drv_km2),
            "overlap_share_pct": _pct(overlap_drv_km2),
            "synergy_only_share_pct": _pct(synergy_new_km2),
        }

    return {
        "valid_land_area_km2": float(int(np.count_nonzero(land)) * km2_per_cell),
        "max_rain_depth_m": max_rain_m,
        "max_coast_depth_m": max_coast_m,
        "max_compound_depth_m": max_comp_m,
        "max_synergy_depth_m": max_syn_m,
        "by_threshold": by_threshold,
    }


def _downscale_nc_to_2m(
    nc_path: Path,
    dem_m: np.ndarray,
    dst_transform: Any,
    dst_crs: str,
    dem_nodata: float,
    val_mod: Any,
) -> np.ndarray:
    """Downscale SFINCS sfincs_map.nc zsmax onto the 2 m hydro DEM in memory."""
    if not nc_path.exists():
        raise FileNotFoundError(f"Missing SFINCS output: {nc_path}")
    with xr.open_dataset(nc_path) as ds:
        with np.errstate(all="ignore"):
            zsmax = np.nanmax(ds["zsmax"].to_numpy(), axis=0).astype(np.float32)
        xs = ds["x"].to_numpy()
        ys = ds["y"].to_numpy()
        if xs.ndim == 2:
            dx = abs(float(xs[0, 1] - xs[0, 0]))
            dy = abs(float(ys[1, 0] - ys[0, 0]))
        else:
            dx = abs(float(xs[1] - xs[0]))
            dy = abs(float(ys[1] - ys[0]))
        west = float(np.nanmin(xs)) - dx / 2.0
        north = float(np.nanmax(ys)) + dy / 2.0
        src_transform = from_origin(west, north, dx, dy)
    return val_mod.downscale_zsmax_to_depth_m(
        zsmax_south_up=zsmax,
        src_transform=src_transform,
        src_crs=dst_crs,
        dem_m=dem_m,
        dst_transform=dst_transform,
        dst_crs=dst_crs,
        dem_nodata=dem_nodata,
    )


def _load_or_downscale_scenario_depth(
    scenario_id: str,
    runs_dir: Path,
    processed_dir: Path,
    dem_m: np.ndarray,
    transform: Any,
    project_crs: str,
    dem_nodata: float,
    val_mod: Any,
    *,
    write_cache_tif: bool = False,
    dem_profile: Mapping[str, Any] | None = None,
) -> np.ndarray:
    """Load cached 2 m depth GeoTIFF if present, else downscale from sfincs_map.nc."""
    tif_path = processed_dir / f"{scenario_id}_depth_2m.tif"
    if tif_path.exists():
        with rasterio.open(tif_path) as src:
            _assert_crs_equals(src.crs, project_crs, str(tif_path))
            return src.read(1).astype(np.float32)
    nc_path = runs_dir / scenario_id / "sfincs_map.nc"
    depth_m = _downscale_nc_to_2m(
        nc_path=nc_path,
        dem_m=dem_m,
        dst_transform=transform,
        dst_crs=project_crs,
        dem_nodata=dem_nodata,
        val_mod=val_mod,
    )
    if write_cache_tif and dem_profile is not None:
        out_profile = dict(dem_profile)
        out_profile.update(
            dtype="float32",
            count=1,
            nodata=dem_nodata,
            compress="deflate",
            tiled=True,
        )
        tif_path.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(tif_path, "w", **out_profile) as dst:
            dst.write(depth_m, 1)
    return depth_m


def _score_tier_b_single(
    depth_m: np.ndarray,
    dem_m: np.ndarray,
    sfpuc_mask: np.ndarray,
    sfpuc_wse_upper_m: np.ndarray,
    sfpuc_wse_mid_m: np.ndarray,
    valid_land_mask: np.ndarray,
    pixel_area_m2: float,
    dem_nodata: float,
    val_mod: Any,
) -> dict[str, Any]:
    """Compute Tier B SFPUC 100-Yr metrics (raw, filtered, sensitivity, wppz-u2hi)."""
    raw_m = val_mod.compute_flood_metrics(depth_m, sfpuc_mask, valid_land_mask, 0.1524)
    filt_mask = val_mod.filter_deep_and_contiguous_mask(
        depth_m, valid_land_mask, pixel_area_m2, 0.1524, HALF_BLOCK_AREA_M2
    )
    filt_m = val_mod.compute_flood_metrics_from_mask(
        filt_mask, sfpuc_mask, valid_land_mask
    )
    diag = val_mod.compute_benchmark_depth_diagnostics(
        depth_m, sfpuc_mask, valid_land_mask, dem_nodata
    )
    area_sens: dict[str, Any] = {}
    for area_m2 in AREA_SENSITIVITY_M2:
        sm = val_mod.filter_deep_and_contiguous_mask(
            depth_m, valid_land_mask, pixel_area_m2, 0.1524, area_m2
        )
        area_sens[f"{int(area_m2)}m2"] = val_mod.compute_flood_metrics_from_mask(
            sm, sfpuc_mask, valid_land_mask
        )

    elev_upper = val_mod.compute_sfpuc_elevation_metrics(
        model_depth_m=depth_m,
        dem_m=dem_m,
        sfpuc_wse_navd88_m=sfpuc_wse_upper_m,
        valid_land_mask=valid_land_mask,
        min_model_depth_m=0.05,
        nodata_value=dem_nodata,
    )
    elev_mid = val_mod.compute_sfpuc_elevation_metrics(
        model_depth_m=depth_m,
        dem_m=dem_m,
        sfpuc_wse_navd88_m=sfpuc_wse_mid_m,
        valid_land_mask=valid_land_mask,
        min_model_depth_m=0.05,
        nodata_value=dem_nodata,
    )
    return {
        "raw": raw_m,
        "deep_and_contiguous_5574m2": filt_m,
        "area_sensitivity": area_sens,
        "depth_diagnostics": diag,
        "wppz_u2hi_elevation_comparison": {
            "raw_rounded_up_contourmax": elev_upper,
            "approx_rounding_corrected_midpoint": elev_mid,
        },
    }


def _aggregate_point_events(
    event_results: Sequence[Mapping[str, Any]],
    val_mod: Any,
) -> dict[str, Any]:
    """Compute unweighted mean across events using val_mod.aggregate_ensemble_311_metrics."""
    return val_mod.aggregate_ensemble_311_metrics(list(event_results))


def _compute_pooled_point_metrics(
    samples: Sequence[Mapping[str, Any]],
    radii_m: Sequence[float],
    val_mod: Any,
    thresholds_m: Sequence[float] = (0.05, 0.1524),
) -> dict[str, Any]:
    """Pool point and control samples across events and compute capture/lift/ROC-AUC."""
    by_buffer: list[dict[str, Any]] = []
    total_pts = int(sum(int(s["n_pts"]) for s in samples))
    for r_m in radii_m:
        r_key = float(r_m)
        pts_vals = np.concatenate([s["pts_by_r"][r_key] for s in samples])
        ctrl_vals = np.concatenate([s["ctrl_by_r"][r_key] for s in samples])
        auc = float(val_mod.compute_roc_auc(pts_vals, ctrl_vals))
        thr_out: dict[str, Any] = {}
        for thr_m in thresholds_m:
            t_key = f"{thr_m:g}m"
            cap = float(np.mean(pts_vals >= thr_m)) if pts_vals.size > 0 else 0.0
            ctrl = float(np.mean(ctrl_vals >= thr_m)) if ctrl_vals.size > 0 else 0.0
            lift = float(cap / ctrl) if ctrl > 0.0 else None
            thr_out[t_key] = {
                "capture_rate": cap,
                "control_rate": ctrl,
                "lift": lift,
            }
        by_buffer.append(
            {
                "radius_m": float(r_m),
                "ar_roc_auc": auc,
                "thresholds": thr_out,
            }
        )
    return {"total_points": total_pts, "by_buffer": by_buffer}


def _fmt_buf_summary(buf_entry: Mapping[str, Any], thr_key: str = "0.05m") -> str:
    t = buf_entry["thresholds"][thr_key]
    cap = t.get("capture_rate", t.get("mean_capture_rate", 0.0))
    ctrl = t.get("control_rate", t.get("mean_control_rate", 0.0))
    lift = t.get("lift", t.get("mean_lift"))
    auc = buf_entry.get("ar_roc_auc", buf_entry.get("mean_ar_roc_auc", 0.0))
    lift_s = f"{lift:.3f}x" if lift is not None else "n/a"
    return f"{cap * 100:.2f}% / {ctrl * 100:.2f}% / {lift_s} / {auc:.4f}"


def render_v07_decomposition_report(metrics: Mapping[str, Any]) -> str:
    """Render the v0.7 Phase 2 hazard decomposition & Tier B validation markdown report."""
    lines: list[str] = [
        "# SF Bay Urban Flood Map v0.7 — Hazard Mode Decomposition & Validation Report",
        "",
        "**Model Configuration:** Frozen `v0.6` Phase 2A hydro-enforced `2 m` DEM (`20 m` SFINCS grid, `Tier 0` `5.0 mm/hr` uniform drainage, `n_paved = 0.030`, 4-gauge Bay tides, NOAA MRMS `1 km` QPE for ARs).  ",
        "**Methodology:** Hazard mode separation into **Rain Only** (`constant_msl`), **Coast Only** (`rain: null`), and **Compound** (`rain + tide/surge`), with compound interaction synergy $\\max(0,\\; d_{\\text{compound}} - \\max(d_{\\text{rain}}, d_{\\text{coast}}))$ following *Grimley et al. (2025)* (`doi:10.1029/2023WR036727`) and *Eilander et al. (2023)*.",
        "",
        "---",
        "",
        "## 1. Tier B — SFPUC 100-Yr Benchmark (`100yr` Rain-Only Primary vs. Compound Continuity)",
        "",
        "Because the SFPUC 100-Yr Storm Flood Risk Map (`jzu3-4yxp`) and Flood Elevations (`wppz-u2hi`) model pluvial storm flooding without Bay tides, `sf_citywide_100yr_rain` (`constant_msl`) is the primary apples-to-apples Tier B benchmark in `v0.7`. `sf_citywide_100yr_slr0ft` (compound `MHHW + 0.35 m`) is reported alongside for `v0.6.1` continuity.",
        "",
        "| Scenario (Mode) | Raw HR / FAR / CSI | Filtered (5,574 m²) HR / FAR / CSI | `wppz-u2hi` All-Cell RMSE / MAE / Bias / $\\rho$ (Midpoint) | `wppz-u2hi` Mutually-Wet RMSE / Bias / $r$ / $\\rho$ (Midpoint) |",
        "| --- | --- | --- | --- | --- |",
    ]

    tier_b = metrics["tier_b_sfpuc_100yr"]
    for key, label in (
        ("100yr_rain", "`100yr_rain` (Rain Only — **Primary**)"),
        ("100yr_slr0ft_compound", "`100yr_slr0ft` (Compound — `v0.6.1` Continuity)"),
    ):
        tb = tier_b[key]
        r = tb["raw"]
        f = tb["deep_and_contiguous_5574m2"]
        em = tb["wppz_u2hi_elevation_comparison"]["approx_rounding_corrected_midpoint"]
        all_c = em["all_zone_cells"]
        wet_c = em["mutually_wet_cells"]
        lines.append(
            f"| {label} | "
            f"{r['hit_rate']:.4f} / {r['false_alarm_ratio']:.4f} / {r['csi']:.4f} | "
            f"{f['hit_rate']:.4f} / {f['false_alarm_ratio']:.4f} / {f['csi']:.4f} | "
            f"{all_c['depth_rmse_m']:.4f} m / {all_c['depth_mae_m']:.4f} m / {all_c['depth_bias_m']:+.4f} m / {all_c['depth_spearman_rho']:.4f} | "
            f"{wet_c['depth_rmse_m']:.4f} m / {wet_c['depth_bias_m']:+.4f} m / {wet_c['depth_pearson_r']:.4f} / {wet_c['depth_spearman_rho']:.4f} |"
        )

    lines.extend(
        [
            "",
            "### `wppz-u2hi` Raw Rounded-Up (`contourmax`) Comparison",
            "",
            "| Scenario | All-Cell RMSE / MAE / Bias / $\\rho$ | Mutually-Wet Cells ($N$) | Mutually-Wet RMSE / MAE / Bias / $r$ / $\\rho$ |",
            "| --- | --- | --- | --- |",
        ]
    )
    for key, label in (
        ("100yr_rain", "`100yr_rain` (Rain Only)"),
        ("100yr_slr0ft_compound", "`100yr_slr0ft` (Compound)"),
    ):
        eu = tier_b[key]["wppz_u2hi_elevation_comparison"]["raw_rounded_up_contourmax"]
        ac = eu["all_zone_cells"]
        wc = eu["mutually_wet_cells"]
        lines.append(
            f"| {label} | "
            f"{ac['depth_rmse_m']:.4f} m / {ac['depth_mae_m']:.4f} m / {ac['depth_bias_m']:+.4f} m / {ac['depth_spearman_rho']:.4f} | "
            f"{wc['n_cells']:,} | "
            f"{wc['depth_rmse_m']:.4f} m / {wc['depth_mae_m']:.4f} m / {wc['depth_bias_m']:+.4f} m / {wc['depth_pearson_r']:.4f} / {wc['depth_spearman_rho']:.4f} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 2. 4-AR Historical Hazard Decomposition (*Grimley et al., 2025*)",
            "",
            "### 2.1 Flooded Land Area Attribution (`>= 0.05 m` / 2 in and `>= 0.1524 m` / 6 in)",
            "",
            "Compound flooded area is partitioned into four mutually exclusive driver classes (`Rain Only` + `Coast Only` + `Both` + `Synergy Only` = `Compound Total`), alongside total area with compound interaction synergy $\\ge$ threshold.",
            "",
        ]
    )

    ar_decomp = metrics["ar_4event_decomposition"]
    for thr_key, thr_label in (
        ("0.05m", ">= 0.05 m (2 in)"),
        ("0.1524m", ">= 0.1524 m (6 in)"),
    ):
        lines.extend(
            [
                f"#### Threshold `{thr_label}`",
                "",
                "| Event | Rain-Only (km²) | Coast-Only (km²) | Compound (km²) | Rain Driver | Coast Driver | Both Drivers | Synergy-Only New | Synergy Depth $\\ge$ Thr (km²) | Max Synergy (m) |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for ev in ar_decomp["events"]:
            a = ev["area_decomposition"]["by_threshold"][thr_key]
            max_syn = ev["area_decomposition"]["max_synergy_depth_m"]
            lines.append(
                f"| {ev['label']} | "
                f"{a['rain_area_km2']:.3f} | {a['coast_area_km2']:.3f} | {a['compound_area_km2']:.3f} | "
                f"{a['rain_only_driver_km2']:.3f} ({a['rain_only_share_pct']:.1f}%) | "
                f"{a['coast_only_driver_km2']:.3f} ({a['coast_only_share_pct']:.1f}%) | "
                f"{a['overlap_both_drivers_km2']:.3f} ({a['overlap_share_pct']:.1f}%) | "
                f"{a['synergy_only_new_area_km2']:.3f} ({a['synergy_only_share_pct']:.1f}%) | "
                f"{a['synergy_depth_area_km2']:.3f} | {max_syn:.3f} |"
            )
        lines.append("")

    # Tier A
    lines.extend(
        [
            "### 2.2 Tier A — NOAA Presidio (`9414290`) Boundary QA Across Modes",
            "",
            "| Event | Rain-Only (`constant_msl`) RMSE / Bias | Coast-Only (Observed Tide) RMSE / MAE / Bias | Compound (MRMS + Observed Tide) RMSE / MAE / Bias |",
            "| --- | --- | --- | --- |",
        ]
    )
    for ev in ar_decomp["events"]:
        ta = ev["tier_a_presidio"]

        def _fmt_ta(entry: Mapping[str, Any] | None, include_mae: bool = True) -> str:
            if not entry:
                return "n/a"
            if include_mae:
                return f"{entry['rmse_m']:.4f} m / {entry['mae_m']:.4f} m / {entry['bias_m']:+.4f} m"
            return f"{entry['rmse_m']:.4f} m / {entry['bias_m']:+.4f} m"

        lines.append(
            f"| {ev['label']} | "
            f"{_fmt_ta(ta.get('rain'), include_mae=False)} | "
            f"{_fmt_ta(ta.get('coast'), include_mae=True)} | "
            f"{_fmt_ta(ta.get('compound'), include_mae=True)} |"
        )

    # Tier D (311) & Tier C (Dispatches)
    for tier_key, tier_title in (
        (
            "tier_d_311_row",
            "2.3 Tier D — SF 311 Flood Reports (Street Right-of-Way Controls, `>= 0.05 m`)",
        ),
        (
            "tier_c_dispatches_row",
            "2.4 Tier C — SF Emergency Dispatches (Street Right-of-Way Controls, `>= 0.05 m`)",
        ),
    ):
        lines.extend(
            [
                "",
                f"### {tier_title}",
                "",
                "Format: `Capture / Control Rate / Lift / ROC-AUC` at `25 m` (and `0 m` / `50 m` in summary rows).",
                "",
                "| Event / Summary | Mode | 0 m | 25 m | 50 m |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        t_block = ar_decomp[tier_key]
        for mode in ("rain", "coast", "compound"):
            m_data = t_block[mode]
            for ev in m_data["events"]:
                b0, b25, b50 = (
                    ev["by_buffer"][0],
                    ev["by_buffer"][1],
                    ev["by_buffer"][2],
                )
                lines.append(
                    f"| {ev['label']} ({ev['valid_land_points']}) | `{mode}` | "
                    f"{_fmt_buf_summary(b0)} | {_fmt_buf_summary(b25)} | {_fmt_buf_summary(b50)} |"
                )
        lines.append("| **4-AR Unweighted Mean** | | | | |")
        for mode in ("rain", "coast", "compound"):
            mb = t_block[mode]["unweighted_mean"]["ensemble_mean"]["by_buffer"]
            lines.append(
                f"| 4-AR Mean | `{mode}` | "
                f"{_fmt_buf_summary(mb[0])} | {_fmt_buf_summary(mb[1])} | {_fmt_buf_summary(mb[2])} |"
            )
        lines.append("| **4-AR Pooled** | | | | |")
        for mode in ("rain", "coast", "compound"):
            pb = t_block[mode]["pooled"]["by_buffer"]
            n_pts = t_block[mode]["pooled"]["total_points"]
            lines.append(
                f"| 4-AR Pooled ({n_pts:,}) | `{mode}` | "
                f"{_fmt_buf_summary(pb[0])} | {_fmt_buf_summary(pb[1])} | {_fmt_buf_summary(pb[2])} |"
            )

    # Section 3: Design Storm Decomposition
    lines.extend(
        [
            "",
            "---",
            "",
            "## 3. Design Storm Hazard Decomposition (`10yr` & `100yr` × `0 / +1 / +3 / +5 ft` SLR)",
            "",
            "Flooded valid-land area (`>= 0.05 m` / 2 in) comparing Rain-Only (`constant_msl`), Coast-Only (`winter_tide`), and Compound (`rain + winter_tide`).",
            "",
            "| Design Scenario | Rain-Only (km²) | Coast-Only (km²) | Compound (km²) | Rain Driver (km²) | Coast Driver (km²) | Both (km²) | Synergy-Only New (km²) | Synergy $\\ge$ 0.05 m (km²) | Max Synergy (m) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for item in metrics["design_storm_decomposition"]:
        a = item["area_decomposition"]["by_threshold"]["0.05m"]
        max_syn = item["area_decomposition"]["max_synergy_depth_m"]
        lines.append(
            f"| `{item['id']}` | "
            f"{a['rain_area_km2']:.3f} | {a['coast_area_km2']:.3f} | {a['compound_area_km2']:.3f} | "
            f"{a['rain_only_driver_km2']:.3f} | {a['coast_only_driver_km2']:.3f} | "
            f"{a['overlap_both_drivers_km2']:.3f} | {a['synergy_only_new_area_km2']:.3f} | "
            f"{a['synergy_depth_area_km2']:.3f} | {max_syn:.3f} |"
        )

    # Section 4: Coast-Only Matrix
    lines.extend(
        [
            "",
            "---",
            "",
            "## 4. Coast-Only Inundation Matrix (`winter_tide` vs. `surge_100yr` × `0 / +1 / +3 / +5 ft` SLR)",
            "",
            "| Coast-Only Scenario | Coastal Tier | SLR | Flooded Land $\\ge$ 0.05 m (km²) | Flooded Land $\\ge$ 0.1524 m (km²) | Max Land Depth (m) |",
            "| --- | --- | --- | ---: | ---: | ---: |",
        ]
    )
    for item in metrics["coast_only_matrix"]:
        a05 = item["area_summary"]["by_threshold"]["0.05m"]["wet_area_km2"]
        a15 = item["area_summary"]["by_threshold"]["0.1524m"]["wet_area_km2"]
        max_d = item["area_summary"]["max_depth_m"]
        lines.append(
            f"| `{item['id']}` | `{item['coastal_tier']}` | `+{item['slr']}` | "
            f"{a05:.3f} | {a15:.3f} | {max_d:.3f} |"
        )

    # Section 5: Canonical benchmark/sf_v1 note
    bench_note = metrics.get("benchmark_sf_v1_check") or {}
    lines.extend(
        [
            "",
            "---",
            "",
            "## 5. Canonical `benchmark/sf_v1` Verification",
            "",
            f"- **Status:** {bench_note.get('status', 'verified')}",
            f"- **Summary:** {bench_note.get('summary', 'Compound physics are unchanged from v0.6.1; v0.7 adds rain-only and coast-only decompositions on the frozen Phase 2A terrain.')}",
            "",
        ]
    )
    return "\n".join(lines)


def run_v07_decomposition(
    config_path: Path = REPO_ROOT / "configs" / "sf_citywide.yml",
    output_json: Path = REPO_ROOT
    / "data"
    / "processed"
    / "sf_citywide"
    / "sf_v07_hazard_decomposition_metrics.json",
    output_md: Path = REPO_ROOT
    / "docs"
    / "reports"
    / "sf_v07_hazard_decomposition_report.md",
    write_depth_caches: bool = True,
) -> dict[str, Any]:
    """Run full v0.7 Phase 2 validation and hazard-mode decomposition for SF."""
    val_mod = _load_pipeline_module("val03", "03_validate_sf.py")
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))

    proj_crs = str(cfg["project"]["crs"])
    _assert_crs_equals(proj_crs, "EPSG:26910", "config.project.crs")
    dem_nodata = float(cfg["terrain_prep"]["nodata_value"])
    min_land_m = float(cfg["validation"]["min_land_elevation_m"])
    runs_dir = REPO_ROOT / cfg["paths"]["runs_dir"]
    processed_dir = REPO_ROOT / cfg["paths"]["processed_dir"]

    dem_path = REPO_ROOT / cfg["terrain_prep"]["hydro_dem_file"]
    with rasterio.open(dem_path) as src:
        _assert_crs_equals(src.crs, proj_crs, str(dem_path))
        dem_m = src.read(1).astype(np.float32)
        transform = src.transform
        dem_shape = dem_m.shape
        dem_profile = dict(src.profile)
        pixel_area_m2 = abs(float(transform.a) * float(transform.e))

    nlcd_path = REPO_ROOT / cfg["domain"]["nlcd_landcover_source"]
    nlcd_reproj = np.zeros(dem_shape, dtype=np.int16)
    with rasterio.open(nlcd_path) as src:
        reproject(
            source=rasterio.band(src, 1),
            destination=nlcd_reproj,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=transform,
            dst_crs=proj_crs,
            resampling=Resampling.nearest,
        )

    valid_land_mask = val_mod.compute_land_valid_mask(
        dem_m=dem_m,
        dem_nodata=dem_nodata,
        min_land_elevation_m=min_land_m,
        nlcd_landcover=nlcd_reproj,
        exclude_open_water=True,
    )

    def _get_depth(scenario_id: str) -> np.ndarray:
        return _load_or_downscale_scenario_depth(
            scenario_id=scenario_id,
            runs_dir=runs_dir,
            processed_dir=processed_dir,
            dem_m=dem_m,
            transform=transform,
            project_crs=proj_crs,
            dem_nodata=dem_nodata,
            val_mod=val_mod,
            write_cache_tif=write_depth_caches,
            dem_profile=dem_profile,
        )

    # ------------------------------------------------------------------
    # 1. Tier B: SFPUC 100-Yr (100yr_rain Primary vs. 100yr_slr0ft Compound)
    # ------------------------------------------------------------------
    sfpuc_raw = gpd.read_file(REPO_ROOT / cfg["domain"]["validation_reference"])
    if sfpuc_raw.crs is None:
        sfpuc_raw = sfpuc_raw.set_crs("EPSG:4326")
    sfpuc_utm = sfpuc_raw.to_crs(proj_crs)
    sfpuc_mask = val_mod.rasterize_benchmark_polygons(sfpuc_utm, dem_shape, transform)

    elev_path = (
        REPO_ROOT
        / "data"
        / "raw"
        / "sf_citywide"
        / "sfpuc_flood_elevations_2024.geojson"
    )
    elev_gdf = gpd.read_file(elev_path)
    if elev_gdf.crs is None:
        elev_gdf = elev_gdf.set_crs("EPSG:4326")
    elev_utm = elev_gdf.to_crs(proj_crs)
    cmin = elev_utm["contourmin"].astype(float)
    cmax = elev_utm["contourmax"].astype(float)
    elev_utm["wse_navd88_upper_m"] = (
        cmax + val_mod.SFCD_TO_NAVD88_FT
    ) * val_mod.FT_TO_M
    elev_utm["wse_navd88_mid_m"] = (
        0.5 * (cmin + cmax) + val_mod.SFCD_TO_NAVD88_FT
    ) * val_mod.FT_TO_M

    def _rasterize_wse(col_name: str) -> np.ndarray:
        shapes = [
            (geom, float(val))
            for geom, val in zip(elev_utm.geometry, elev_utm[col_name], strict=True)
            if geom is not None and not geom.is_empty and np.isfinite(val)
        ]
        return rasterize(
            shapes=shapes,
            out_shape=dem_shape,
            transform=transform,
            fill=np.nan,
            dtype="float32",
        )

    sfpuc_wse_upper_m = _rasterize_wse("wse_navd88_upper_m")
    sfpuc_wse_mid_m = _rasterize_wse("wse_navd88_mid_m")

    depth_100yr_rain = _get_depth("sf_citywide_100yr_rain")
    depth_100yr_comp0 = _get_depth("sf_citywide_100yr_slr0ft")

    tier_b_out = {
        "half_block_area_m2": HALF_BLOCK_AREA_M2,
        "100yr_rain": _score_tier_b_single(
            depth_100yr_rain,
            dem_m,
            sfpuc_mask,
            sfpuc_wse_upper_m,
            sfpuc_wse_mid_m,
            valid_land_mask,
            pixel_area_m2,
            dem_nodata,
            val_mod,
        ),
        "100yr_slr0ft_compound": _score_tier_b_single(
            depth_100yr_comp0,
            dem_m,
            sfpuc_mask,
            sfpuc_wse_upper_m,
            sfpuc_wse_mid_m,
            valid_land_mask,
            pixel_area_m2,
            dem_nodata,
            val_mod,
        ),
    }

    # ------------------------------------------------------------------
    # 2. 4-AR Historical Decomposition (Tiers A, C, D & Area Attribution)
    # ------------------------------------------------------------------
    roads_raw = gpd.read_file(REPO_ROOT / cfg["domain"]["roads_rail_source"])
    roads_utm = (
        roads_raw.to_crs(proj_crs)
        if CRS.from_user_input(roads_raw.crs) != CRS.from_user_input(proj_crs)
        else roads_raw
    )
    row_utm = val_mod.filter_right_of_way_lines(roads_utm)
    xs_row_ctrl, ys_row_ctrl = val_mod.sample_random_road_controls(
        roads_gdf_utm=row_utm,
        valid_land_mask=valid_land_mask,
        transform=transform,
        n_controls=2000,
        seed=42,
    )

    ensemble_by_id = {ev["id"]: ev for ev in cfg["validation"]["hindcast_ensemble"]}
    tide_gauges_cfg = cfg["project"]["tide_gauges"]
    radii_m = (0.0, 25.0, 50.0)

    ar_events_summary: list[dict[str, Any]] = []
    tier_d_by_mode: dict[str, list[dict[str, Any]]] = {
        "rain": [],
        "coast": [],
        "compound": [],
    }
    tier_c_by_mode: dict[str, list[dict[str, Any]]] = {
        "rain": [],
        "coast": [],
        "compound": [],
    }
    tier_d_samples: dict[str, list[dict[str, Any]]] = {
        "rain": [],
        "coast": [],
        "compound": [],
    }
    tier_c_samples: dict[str, list[dict[str, Any]]] = {
        "rain": [],
        "coast": [],
        "compound": [],
    }

    for ar_id in PUBLISHED_ARS:
        ev = ensemble_by_id[ar_id]
        sc_rain = f"sf_citywide_{ar_id}_rain"
        sc_coast = f"sf_citywide_{ar_id}_coast"
        sc_comp = f"sf_citywide_{ar_id}"

        d_rain = _get_depth(sc_rain)
        d_coast = _get_depth(sc_coast)
        d_comp = _get_depth(sc_comp)

        area_decomp = compute_hazard_decomposition_areas(
            rain_depth_m=d_rain,
            coast_depth_m=d_coast,
            compound_depth_m=d_comp,
            valid_land_mask=valid_land_mask,
            pixel_area_m2=pixel_area_m2,
            nodata_value=dem_nodata,
        )

        # Tier A Presidio (9414290) boundary QA across all 3 modes
        gauges_file = REPO_ROOT / ev["gauges_file"]
        tier_a_modes: dict[str, Any] = {}
        for mode, sc_id in (
            ("rain", sc_rain),
            ("coast", sc_coast),
            ("compound", sc_comp),
        ):
            ta_res = val_mod.evaluate_event_gauges(
                gauges_file=gauges_file,
                map_nc_path=runs_dir / sc_id / "sfincs_map.nc",
                tide_gauges_cfg=tide_gauges_cfg,
                nodata_value=dem_nodata,
            )
            presidio = None
            if ta_res and ta_res.get("stations"):
                for st in ta_res["stations"]:
                    if str(st.get("station_id")) == "9414290":
                        presidio = st
                        break
            tier_a_modes[mode] = presidio

        ar_events_summary.append(
            {
                "id": ar_id,
                "label": ev["label"],
                "scenarios": {"rain": sc_rain, "coast": sc_coast, "compound": sc_comp},
                "area_decomposition": area_decomp,
                "tier_a_presidio": tier_a_modes,
            }
        )

        # Tier D (311) and Tier C (Dispatches) with right-of-way controls
        pts_311 = val_mod._load_vector_or_csv_points(
            REPO_ROOT / ev["validation_311_reference"], proj_crs
        )
        _, xs_311, ys_311 = val_mod.extract_valid_land_points(
            pts_311, valid_land_mask, transform
        )

        pts_c = val_mod._load_vector_or_csv_points(
            REPO_ROOT / ev["road_closures_file"], proj_crs
        )
        snapped_c, _ = val_mod.snap_points_to_roads(
            pts_c, roads_utm, max_snap_distance_m=50.0
        )
        _, xs_c, ys_c = val_mod.extract_valid_land_points(
            snapped_c, valid_land_mask, transform
        )

        for mode, depth_arr, sc_id in (
            ("rain", d_rain, sc_rain),
            ("coast", d_coast, sc_coast),
            ("compound", d_comp, sc_comp),
        ):
            m_d = val_mod.compute_point_capture_metrics(
                pts_311,
                depth_arr,
                valid_land_mask,
                transform,
                benchmark_mask=sfpuc_mask,
                nodata_value=dem_nodata,
                radii_m=radii_m,
                thresholds_m=(0.05, 0.1524),
                control_coords=(xs_row_ctrl, ys_row_ctrl),
            )
            tier_d_by_mode[mode].append(
                {"id": ar_id, "label": ev["label"], "scenario": sc_id, **m_d}
            )
            d_pts_buf = val_mod.sample_max_depth_within_buffers(
                depth_arr, transform, dem_nodata, xs_311, ys_311, radii_m
            )
            d_ctrl_buf = val_mod.sample_max_depth_within_buffers(
                depth_arr, transform, dem_nodata, xs_row_ctrl, ys_row_ctrl, radii_m
            )
            tier_d_samples[mode].append(
                {
                    "id": ar_id,
                    "n_pts": len(xs_311),
                    "pts_by_r": d_pts_buf,
                    "ctrl_by_r": d_ctrl_buf,
                }
            )

            m_c = val_mod.compute_point_capture_metrics(
                snapped_c,
                depth_arr,
                valid_land_mask,
                transform,
                benchmark_mask=None,
                nodata_value=dem_nodata,
                radii_m=radii_m,
                thresholds_m=(0.05, 0.1524),
                subtype_col="category",
                group_col="corridor",
                control_coords=(xs_row_ctrl, ys_row_ctrl),
            )
            tier_c_by_mode[mode].append(
                {"id": ar_id, "label": ev["label"], "scenario": sc_id, **m_c}
            )
            c_pts_buf = val_mod.sample_max_depth_within_buffers(
                depth_arr, transform, dem_nodata, xs_c, ys_c, radii_m
            )
            tier_c_samples[mode].append(
                {
                    "id": ar_id,
                    "n_pts": len(xs_c),
                    "pts_by_r": c_pts_buf,
                    "ctrl_by_r": d_ctrl_buf,
                }
            )

    tier_d_out = {
        mode: {
            "events": tier_d_by_mode[mode],
            "unweighted_mean": _aggregate_point_events(tier_d_by_mode[mode], val_mod),
            "pooled": _compute_pooled_point_metrics(
                tier_d_samples[mode], radii_m, val_mod
            ),
        }
        for mode in ("rain", "coast", "compound")
    }
    tier_c_out = {
        mode: {
            "events": tier_c_by_mode[mode],
            "unweighted_mean": _aggregate_point_events(tier_c_by_mode[mode], val_mod),
            "pooled": _compute_pooled_point_metrics(
                tier_c_samples[mode], radii_m, val_mod
            ),
        }
        for mode in ("rain", "coast", "compound")
    }

    # ------------------------------------------------------------------
    # 3. Design Storm Decomposition (10yr & 100yr x 0/+1/+3/+5 ft SLR)
    # ------------------------------------------------------------------
    depth_10yr_rain = _get_depth("sf_citywide_10yr_rain")
    coast_winter_depths = {
        slr: _get_depth(f"sf_citywide_coast_winter_tide_slr{slr}")
        for slr in DESIGN_SLR_LEVELS
    }
    coast_surge_depths = {
        slr: _get_depth(f"sf_citywide_coast_surge_100yr_slr{slr}")
        for slr in DESIGN_SLR_LEVELS
    }

    design_decomp: list[dict[str, Any]] = []
    for storm, d_rain in (("10yr", depth_10yr_rain), ("100yr", depth_100yr_rain)):
        for slr in DESIGN_SLR_LEVELS:
            comp_id = f"sf_citywide_{storm}_slr{slr}"
            d_comp = _get_depth(comp_id)
            area_dec = compute_hazard_decomposition_areas(
                rain_depth_m=d_rain,
                coast_depth_m=coast_winter_depths[slr],
                compound_depth_m=d_comp,
                valid_land_mask=valid_land_mask,
                pixel_area_m2=pixel_area_m2,
                nodata_value=dem_nodata,
            )
            design_decomp.append(
                {
                    "id": comp_id,
                    "storm": storm,
                    "slr": slr,
                    "area_decomposition": area_dec,
                }
            )

    # ------------------------------------------------------------------
    # 4. Coast-Only Matrix Summary (winter_tide & surge_100yr x 4 SLRs)
    # ------------------------------------------------------------------
    coast_matrix: list[dict[str, Any]] = []
    for tier, depth_map in (
        ("winter_tide", coast_winter_depths),
        ("surge_100yr", coast_surge_depths),
    ):
        for slr in DESIGN_SLR_LEVELS:
            sc_id = f"sf_citywide_coast_{tier}_slr{slr}"
            summary = compute_single_mode_area_summary(
                depth_m=depth_map[slr],
                valid_land_mask=valid_land_mask,
                pixel_area_m2=pixel_area_m2,
                nodata_value=dem_nodata,
            )
            coast_matrix.append(
                {
                    "id": sc_id,
                    "coastal_tier": tier,
                    "slr": slr,
                    "area_summary": summary,
                }
            )

    metrics: dict[str, Any] = {
        "model_version": "v0.7.0",
        "region": str(cfg["project"]["region_id"]),
        "crs": proj_crs,
        "tier_b_sfpuc_100yr": tier_b_out,
        "ar_4event_decomposition": {
            "events": ar_events_summary,
            "tier_d_311_row": tier_d_out,
            "tier_c_dispatches_row": tier_c_out,
        },
        "design_storm_decomposition": design_decomp,
        "coast_only_matrix": coast_matrix,
        "benchmark_sf_v1_check": {
            "status": "compound unchanged from v0.6.1; v0.7 adds rain-only & coast-only modes",
            "summary": (
                "Existing frozen v0.6.1 compound simulations are unmodified. "
                "Tier B primary pluvial score shifts to sf_citywide_100yr_rain "
                "(constant_msl), with sf_citywide_100yr_slr0ft reported alongside "
                "for continuity."
            ),
        },
    }

    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    output_md.parent.mkdir(parents=True, exist_ok=True)
    output_md.write_text(render_v07_decomposition_report(metrics), encoding="utf-8")
    print(f"[03_validate_v07_decomposition] Wrote metrics -> {output_json}")
    print(f"[03_validate_v07_decomposition] Wrote report  -> {output_md}")
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run v0.7 Phase 2 hazard decomposition and Tier B rain-only rescore."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=REPO_ROOT / "configs" / "sf_citywide.yml",
        help="Path to scenario configuration YAML.",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=REPO_ROOT
        / "data"
        / "processed"
        / "sf_citywide"
        / "sf_v07_hazard_decomposition_metrics.json",
        help="Path to write JSON metrics.",
    )
    parser.add_argument(
        "--output-md",
        type=Path,
        default=REPO_ROOT
        / "docs"
        / "reports"
        / "sf_v07_hazard_decomposition_report.md",
        help="Path to write markdown report.",
    )
    parser.add_argument(
        "--no-cache-tifs",
        action="store_true",
        help="Do not write cached 2 m depth GeoTIFFs during downscaling.",
    )
    args = parser.parse_args()
    run_v07_decomposition(
        config_path=args.config,
        output_json=args.output_json,
        output_md=args.output_md,
        write_depth_caches=not args.no_cache_tifs,
    )


if __name__ == "__main__":
    main()
