"""Terrain-only depression-filling null baseline for benchmark/sf_v1.

Constructs a static terrain-only null baseline from the same 2 m hydro-enforced
simulation DEM used for SFINCS downscaling (``data/processed/sf_citywide/
sf_citywide_hydro_dem_2m.tif``, EPSG:26910, NAVD88, with building footprints
raised +3.0 m and underpasses carved as in ``pipeline/01_prep_terrain.py``).

Depression filling uses ``pyflwdir.dem.fill_depressions`` (Wang & Liu, 2006,
8-connectivity priority-flood with ``outlets="edge"``) on the full topobathy
DEM so coastal land drains naturally to Bay/Ocean bathymetry, then computes::

    depression_depth_m = max(0.0, filled_dem_m - dem_m)

restricted to the frozen ``benchmark/sf_v1/controls/valid_land_mask.tif``
(cells outside valid land are set to ``nodata_value = -9999.0``).

Outputs:
- ``data/processed/sf_citywide/null_fillsink_depth_2m.tif`` (EPSG:26910, gitignored)
- ``benchmark/sf_v1/scores/null_fillsink_v0.7.0.json`` (tracked score file)

Note on Tier B (SFPUC) comparison:
    Depression depth is topographic storage capacity, not simulated flood depth,
    so the primary fair comparison against SFINCS ``100yr_rain`` (>= 0.1524 m)
    uses an area-matched depression-depth threshold whose flooded valid-land
    area equals SFINCS ``100yr_rain`` flooded area. Native ``0.1524 m`` scores
    are also reported for transparency.

Usage:
    conda run -n bay-urban-flood-map python pipeline/07_null_baseline.py
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pyflwdir
import rasterio
import yaml
from rasterio.transform import Affine
from scipy import stats

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "configs" / "sf_citywide.yml"
DEFAULT_BENCHMARK = REPO_ROOT / "benchmark" / "sf_v1"
DEFAULT_OUTPUT_TIF = (
    REPO_ROOT / "data" / "processed" / "sf_citywide" / "null_fillsink_depth_2m.tif"
)
DEFAULT_OUTPUT_JSON = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "null_fillsink_v0.7.0.json"
)
HALF_BLOCK_AREA_M2 = 5574.0
DEFAULT_NODATA = -9999.0


def _load_validate_module() -> Any:
    """Load pipeline/03_validate_sf.py without duplicating scoring primitives."""
    script_path = Path(__file__).resolve().parent / "03_validate_sf.py"
    spec = importlib.util.spec_from_file_location("validate_sf_mod", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {script_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["validate_sf_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def compute_depression_depth_m(
    dem_m: np.ndarray,
    valid_land_mask: np.ndarray,
    *,
    nodata_value: float = DEFAULT_NODATA,
    outlets: str = "edge",
    connectivity: int = 8,
) -> np.ndarray:
    """Compute Wang & Liu (2006) depression depth (m) restricted to valid_land_mask.

    Parameters
    ----------
    dem_m : np.ndarray
        2D elevation array (m NAVD88), same hydro-enforced DEM used for downscaling.
    valid_land_mask : np.ndarray
        Boolean mask of valid urban land cells (same shape as ``dem_m``).
    nodata_value : float
        NoData sentinel value in ``dem_m`` and output outside ``valid_land_mask``.
    outlets : str
        Outlet mode passed to ``pyflwdir.dem.fill_depressions`` (default ``"edge"``).
    connectivity : int
        Flow connectivity (default 8, D8).

    Returns
    -------
    np.ndarray
        Float32 array of depression depths (m) on valid land (>= 0.0), with
        ``nodata_value`` outside valid land or on invalid DEM cells.
    """
    if dem_m.shape != valid_land_mask.shape:
        raise ValueError(
            f"DEM shape {dem_m.shape} != valid_land_mask shape {valid_land_mask.shape}"
        )
    dem_f32 = np.asarray(dem_m, dtype=np.float32)
    valid_dem = np.isfinite(dem_f32) & (dem_f32 != nodata_value)
    dem_clean = np.where(valid_dem, dem_f32, np.float32(nodata_value))

    filled_dem, _ = pyflwdir.dem.fill_depressions(
        dem_clean,
        outlets=outlets,
        nodata=float(nodata_value),
        connectivity=int(connectivity),
    )

    keep = np.asarray(valid_land_mask, dtype=bool) & valid_dem
    filled_f32 = np.asarray(filled_dem, dtype=np.float32)
    out = np.full(dem_f32.shape, np.float32(nodata_value), dtype=np.float32)
    out[keep] = np.maximum(np.float32(0.0), filled_f32[keep] - dem_clean[keep])
    return out


def select_area_matched_threshold_m(
    null_depth_m: np.ndarray,
    ref_depth_m: np.ndarray,
    valid_land_mask: np.ndarray,
    *,
    ref_threshold_m: float = 0.1524,
    cell_area_m2: float = 4.0,
    nodata_value: float = DEFAULT_NODATA,
) -> dict[str, Any]:
    """Select depression-depth threshold matching reference flooded valid-land area.

    Chooses the largest depression-depth threshold ``t`` such that the number of
    valid-land pixels with ``null_depth_m >= t`` matches the number of valid-land
    pixels with ``ref_depth_m >= ref_threshold_m`` (exact when values are unique).
    """
    valid = np.asarray(valid_land_mask, dtype=bool)
    ref_arr = np.asarray(ref_depth_m, dtype=np.float32)
    null_arr = np.asarray(null_depth_m, dtype=np.float32)

    ref_valid = valid & np.isfinite(ref_arr) & (ref_arr != nodata_value)
    target_cells = int(np.sum(ref_valid & (ref_arr >= ref_threshold_m)))

    null_valid = valid & np.isfinite(null_arr) & (null_arr != nodata_value)
    vals = null_arr[null_valid]
    n_valid = int(vals.size)

    if target_cells <= 0 or n_valid == 0:
        return {
            "matched_threshold_m": None,
            "ref_threshold_m": float(ref_threshold_m),
            "target_cells": target_cells,
            "achieved_cells": 0,
            "target_area_km2": round(target_cells * cell_area_m2 / 1e6, 6),
            "achieved_area_km2": 0.0,
        }

    if target_cells >= n_valid:
        thr = float(np.min(vals))
    else:
        idx = n_valid - target_cells
        thr = float(np.partition(vals, idx)[idx])

    achieved_cells = int(np.sum(vals >= thr))
    return {
        "matched_threshold_m": round(thr, 6),
        "ref_threshold_m": float(ref_threshold_m),
        "target_cells": target_cells,
        "achieved_cells": achieved_cells,
        "target_area_km2": round(target_cells * cell_area_m2 / 1e6, 6),
        "achieved_area_km2": round(achieved_cells * cell_area_m2 / 1e6, 6),
    }


def compute_partial_spearman(
    x: np.ndarray,
    y: np.ndarray,
    z: np.ndarray,
    *,
    min_n: int = 4,
) -> tuple[float | None, float | None]:
    """Compute partial Spearman correlation of x and y controlling for z.

    Uses rank-transformed values (average ranks via ``scipy.stats.rankdata``)
    and exact first-order partial correlation:
        r_{xy.z} = (r_xy - r_xz * r_yz) / sqrt((1 - r_xz^2) * (1 - r_yz^2))
    with two-sided Student-t p-value on ``df = n - 3``.
    """
    xa = np.asarray(x, dtype=float)
    ya = np.asarray(y, dtype=float)
    za = np.asarray(z, dtype=float)
    mask = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(za)
    xv, yv, zv = xa[mask], ya[mask], za[mask]
    n = int(xv.size)
    if n < min_n:
        return None, None
    if np.all(xv == xv[0]) or np.all(yv == yv[0]) or np.all(zv == zv[0]):
        return None, None

    rx = stats.rankdata(xv)
    ry = stats.rankdata(yv)
    rz = stats.rankdata(zv)

    r_xy = float(np.corrcoef(rx, ry)[0, 1])
    r_xz = float(np.corrcoef(rx, rz)[0, 1])
    r_yz = float(np.corrcoef(ry, rz)[0, 1])

    denom_sq = (1.0 - r_xz * r_xz) * (1.0 - r_yz * r_yz)
    if not math.isfinite(denom_sq) or denom_sq <= 1e-15:
        return None, None

    r_part = (r_xy - r_xz * r_yz) / math.sqrt(denom_sq)
    r_part = max(-1.0, min(1.0, r_part))
    if not math.isfinite(r_part):
        return None, None

    if abs(r_part) >= 1.0 - 1e-15:
        p_val = 0.0
    else:
        t_stat = r_part * math.sqrt((n - 3) / (1.0 - r_part * r_part))
        p_val = 2.0 * float(stats.t.sf(abs(t_stat), df=n - 3))
    return round(r_part, 6), round(p_val, 6)


def compute_nfip_normalized_metrics(
    tract_df: pd.DataFrame,
    val_mod: Any,
    *,
    min_tracts: int = 4,
) -> dict[str, Any]:
    """Compute area-normalized and partial-Spearman Tier E NFIP associations.

    Computes:
    1. ``claims_per_km2_vs_flooded_fraction``: claims per km^2 of tract valid
       land vs. flooded fraction of tract valid land (Spearman rho & Kendall
       tau-b with p-values), restricted to tracts with ``valid_land_area_m2 > 0``.
    2. ``partial_spearman_claims_vs_flooded_area_given_valid_land_area``:
       partial Spearman correlation of ``claim_count`` vs. ``flooded_land_area_m2``
       controlling for ``valid_land_area_m2``.
    """
    required = {"claim_count", "flooded_land_area_m2", "valid_land_area_m2"}
    missing = required - set(tract_df.columns)
    if missing:
        raise ValueError(f"tract_df missing required columns: {sorted(missing)}")

    valid_tracts = tract_df[tract_df["valid_land_area_m2"].astype(float) > 0.0].copy()
    n_pos_land = len(valid_tracts)
    n_zero_land = int(len(tract_df) - n_pos_land)

    valid_km2 = valid_tracts["valid_land_area_m2"].to_numpy(dtype=float) / 1e6
    claims = valid_tracts["claim_count"].to_numpy(dtype=float)
    flooded_m2 = valid_tracts["flooded_land_area_m2"].to_numpy(dtype=float)
    valid_m2 = valid_tracts["valid_land_area_m2"].to_numpy(dtype=float)

    claims_per_km2 = claims / valid_km2
    flooded_frac = flooded_m2 / valid_m2

    rho_norm, p_norm = val_mod._safe_spearman(
        claims_per_km2, flooded_frac, min_n=min_tracts
    )
    tau_norm, tau_p_norm = val_mod._safe_kendall(
        claims_per_km2, flooded_frac, min_n=min_tracts
    )

    rho_part, p_part = compute_partial_spearman(
        claims, flooded_m2, valid_m2, min_n=min_tracts
    )

    return {
        "n_tracts_valid_land_gt_0": n_pos_land,
        "n_tracts_zero_valid_land_excluded": n_zero_land,
        "claims_per_km2_vs_flooded_fraction": {
            "spearman_rho": rho_norm,
            "p_value": p_norm,
            "kendall_tau_b": tau_norm,
            "kendall_p_value": tau_p_norm,
        },
        "partial_spearman_claims_vs_flooded_area_given_valid_land_area": {
            "spearman_rho": rho_part,
            "p_value": p_part,
            "n_tracts": n_pos_land,
        },
    }


def _write_geotiff(
    path: Path,
    arr: np.ndarray,
    transform: Affine,
    crs: str,
    nodata: float = DEFAULT_NODATA,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp.tif")
    with rasterio.open(
        tmp_path,
        "w",
        driver="GTiff",
        height=arr.shape[0],
        width=arr.shape[1],
        count=1,
        dtype="float32",
        crs=crs,
        transform=transform,
        nodata=nodata,
        compress="deflate",
        tiled=True,
    ) as dst:
        dst.write(arr.astype(np.float32), 1)
    tmp_path.replace(path)


def score_null_baseline(
    cfg: Mapping[str, Any],
    benchmark_dir: Path,
    null_depth_m: np.ndarray,
    ref_rain100_depth_m: np.ndarray,
    land_valid_mask: np.ndarray,
    dst_transform: Affine,
    project_crs: str,
    nodata_value: float,
    val_mod: Any,
) -> dict[str, Any]:
    """Score the static terrain-only null raster through benchmark/sf_v1."""
    dem_shape = null_depth_m.shape
    cell_area_m2 = abs(float(dst_transform.a) * float(dst_transform.e))

    # --- Tier B (SFPUC) ---
    sfpuc_gdf = gpd.read_file(
        benchmark_dir / "tier_b_sfpuc" / "sfpuc_100yr_flood_risk.gpkg"
    ).to_crs(project_crs)
    sfpuc_mask = val_mod.rasterize_benchmark_polygons(
        sfpuc_gdf, dem_shape, dst_transform
    )

    # (i) Native 0.1524 m threshold
    native_raw = val_mod.compute_flood_metrics(
        null_depth_m, sfpuc_mask, land_valid_mask, 0.1524
    )
    native_filt_mask = val_mod.filter_deep_and_contiguous_mask(
        null_depth_m, land_valid_mask, cell_area_m2, 0.1524, HALF_BLOCK_AREA_M2
    )
    native_filt = val_mod.compute_flood_metrics_from_mask(
        native_filt_mask, sfpuc_mask, land_valid_mask
    )
    native_diag = val_mod.compute_benchmark_depth_diagnostics(
        null_depth_m, sfpuc_mask, land_valid_mask, nodata_value
    )

    # (ii) Area-matched to SFINCS 100yr_rain (>= 0.1524 m)
    area_match = select_area_matched_threshold_m(
        null_depth_m=null_depth_m,
        ref_depth_m=ref_rain100_depth_m,
        valid_land_mask=land_valid_mask,
        ref_threshold_m=0.1524,
        cell_area_m2=cell_area_m2,
        nodata_value=nodata_value,
    )
    matched_thr = float(area_match["matched_threshold_m"])
    matched_raw = val_mod.compute_flood_metrics(
        null_depth_m, sfpuc_mask, land_valid_mask, matched_thr
    )
    matched_filt_mask = val_mod.filter_deep_and_contiguous_mask(
        null_depth_m, land_valid_mask, cell_area_m2, matched_thr, HALF_BLOCK_AREA_M2
    )
    matched_filt = val_mod.compute_flood_metrics_from_mask(
        matched_filt_mask, sfpuc_mask, land_valid_mask
    )

    tier_b = {
        "comparison_note": (
            "Depression depth is topographic storage capacity, not simulated flood "
            "depth; area_matched_100yr_rain is the fair primary comparison against "
            "SFINCS 100yr_rain (>= 0.1524 m)."
        ),
        "native_0p1524m": {
            "depth_threshold_m": 0.1524,
            "raw": native_raw,
            "deep_and_contiguous_5574m2": native_filt,
            "depth_diagnostics": native_diag,
        },
        "area_matched_100yr_rain": {
            **area_match,
            "raw": matched_raw,
            "deep_and_contiguous_5574m2": matched_filt,
        },
    }

    # --- Tiers C and D (same static raster for every event) ---
    land_ctrl, row_ctrl = val_mod.load_benchmark_controls(benchmark_dir, project_crs)
    events_df = pd.read_csv(benchmark_dir / "storm_events.csv")
    radii = (0.0, 25.0, 50.0)
    thresholds = (0.05, 0.1524)

    tier_d_land_events: list[dict[str, Any]] = []
    tier_d_row_events: list[dict[str, Any]] = []
    tier_c_land_events: list[dict[str, Any]] = []
    tier_c_row_events: list[dict[str, Any]] = []

    for _, row in events_df.iterrows():
        ev_id = str(row["event_id"])
        ev_label = str(row["label"])
        ev_scen = str(row["scenario_id"])

        pts_311 = gpd.read_file(benchmark_dir / str(row["tier_d_file"])).to_crs(
            project_crs
        )
        m_d_land = val_mod.compute_point_capture_metrics(
            pts_311,
            null_depth_m,
            land_valid_mask,
            dst_transform,
            benchmark_mask=sfpuc_mask,
            nodata_value=nodata_value,
            radii_m=radii,
            thresholds_m=thresholds,
            subtype_col="category",
            group_col="event",
            control_coords=land_ctrl,
        )
        m_d_row = val_mod.compute_point_capture_metrics(
            pts_311,
            null_depth_m,
            land_valid_mask,
            dst_transform,
            benchmark_mask=sfpuc_mask,
            nodata_value=nodata_value,
            radii_m=radii,
            thresholds_m=thresholds,
            subtype_col="category",
            group_col="event",
            control_coords=row_ctrl,
        )
        tier_d_land_events.append(
            {"id": ev_id, "label": ev_label, "scenario": ev_scen, **m_d_land}
        )
        tier_d_row_events.append(
            {"id": ev_id, "label": ev_label, "scenario": ev_scen, **m_d_row}
        )

        pts_c = gpd.read_file(benchmark_dir / str(row["tier_c_file"])).to_crs(
            project_crs
        )
        m_c_land = val_mod.compute_point_capture_metrics(
            pts_c,
            null_depth_m,
            land_valid_mask,
            dst_transform,
            benchmark_mask=None,
            nodata_value=nodata_value,
            radii_m=radii,
            thresholds_m=thresholds,
            subtype_col="category",
            group_col="event",
            control_coords=land_ctrl,
        )
        m_c_row = val_mod.compute_point_capture_metrics(
            pts_c,
            null_depth_m,
            land_valid_mask,
            dst_transform,
            benchmark_mask=None,
            nodata_value=nodata_value,
            radii_m=radii,
            thresholds_m=thresholds,
            subtype_col="category",
            group_col="event",
            control_coords=row_ctrl,
        )
        tier_c_land_events.append(
            {"id": ev_id, "label": ev_label, "scenario": ev_scen, **m_c_land}
        )
        tier_c_row_events.append(
            {"id": ev_id, "label": ev_label, "scenario": ev_scen, **m_c_row}
        )

    tier_d = {
        "n_events": len(tier_d_row_events),
        "valid_land_controls": {
            "events": tier_d_land_events,
            "unweighted_mean": val_mod.aggregate_ensemble_311_metrics(
                tier_d_land_events
            )["ensemble_mean"],
            "pooled": val_mod.compute_pooled_ensemble_point_metrics(
                tier_d_land_events, radii_m=radii, thresholds_m=thresholds
            ),
        },
        "right_of_way_controls": {
            "events": tier_d_row_events,
            "unweighted_mean": val_mod.aggregate_ensemble_311_metrics(
                tier_d_row_events
            )["ensemble_mean"],
            "pooled": val_mod.compute_pooled_ensemble_point_metrics(
                tier_d_row_events, radii_m=radii, thresholds_m=thresholds
            ),
        },
    }

    tier_c = {
        "n_events": len(tier_c_row_events),
        "valid_land_controls": {
            "events": tier_c_land_events,
            "unweighted_mean": val_mod.aggregate_ensemble_311_metrics(
                tier_c_land_events
            )["ensemble_mean"],
            "pooled": val_mod.compute_pooled_ensemble_point_metrics(
                tier_c_land_events, radii_m=radii, thresholds_m=thresholds
            ),
        },
        "right_of_way_controls": {
            "events": tier_c_row_events,
            "unweighted_mean": val_mod.aggregate_ensemble_311_metrics(
                tier_c_row_events
            )["ensemble_mean"],
            "pooled": val_mod.compute_pooled_ensemble_point_metrics(
                tier_c_row_events, radii_m=radii, thresholds_m=thresholds
            ),
        },
    }

    # --- Tier E (NFIP) ---
    nfip_path = benchmark_dir / "tier_e_nfip" / "nfip_claims_tracts.gpkg"
    tracts_utm = gpd.read_file(nfip_path).to_crs(project_crs)
    buildings_raw = cfg["domain"].get("buildings_source")
    bldgs_utm = None
    if buildings_raw:
        bldg_path = REPO_ROOT / str(buildings_raw)
        if bldg_path.exists():
            bldgs_utm = gpd.read_file(bldg_path).to_crs(project_crs)

    tract_df = val_mod.compute_tract_building_exposure(
        tracts_gdf_utm=tracts_utm,
        buildings_gdf_utm=bldgs_utm,
        modeled_depth_m=null_depth_m,
        valid_land_mask=land_valid_mask,
        transform=dst_transform,
        depth_threshold_m=0.05,
        nodata_value=nodata_value,
    )
    tier_e = val_mod.compute_nfip_spearman_correlation(tract_df)
    tier_e["normalized_and_partial"] = compute_nfip_normalized_metrics(
        tract_df, val_mod
    )

    return {
        "tier_b_sfpuc": tier_b,
        "tier_d_311": tier_d,
        "tier_c_dispatches": tier_c,
        "tier_e_nfip": tier_e,
    }


def run_null_baseline(
    config_path: Path = DEFAULT_CONFIG,
    benchmark_dir: Path = DEFAULT_BENCHMARK,
    output_tif: Path = DEFAULT_OUTPUT_TIF,
    output_json: Path = DEFAULT_OUTPUT_JSON,
    *,
    force_dem_fill: bool = False,
) -> dict[str, Any]:
    """Compute (or load) the null fillsink raster and score it on benchmark/sf_v1."""
    t0 = time.perf_counter()
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    val_mod = _load_validate_module()
    project_crs = str(cfg["project"]["crs"])

    dem_path = (
        REPO_ROOT
        / cfg["paths"]["processed_dir"]
        / f"{cfg['project']['name']}_hydro_dem_2m.tif"
    )
    rain100_path = (
        REPO_ROOT
        / cfg["paths"]["processed_dir"]
        / f"{cfg['project']['name']}_100yr_rain_depth_2m.tif"
    )

    with rasterio.open(dem_path) as src:
        val_mod.assert_crs_equals(src.crs, project_crs, str(dem_path))
        dem_m = src.read(1)
        dst_transform = src.transform
        dem_nodata = float(src.nodata) if src.nodata is not None else DEFAULT_NODATA

    land_valid_mask = val_mod.load_benchmark_valid_land_mask(
        benchmark_dir, project_crs, dem_m.shape
    )

    if output_tif.exists() and not force_dem_fill:
        with rasterio.open(output_tif) as src:
            val_mod.assert_crs_equals(src.crs, project_crs, str(output_tif))
            null_depth_m = src.read(1)
            null_nodata = (
                float(src.nodata) if src.nodata is not None else DEFAULT_NODATA
            )
    else:
        null_depth_m = compute_depression_depth_m(
            dem_m,
            land_valid_mask,
            nodata_value=dem_nodata,
            outlets="edge",
            connectivity=8,
        )
        null_nodata = dem_nodata
        _write_geotiff(
            output_tif, null_depth_m, dst_transform, project_crs, nodata=null_nodata
        )

    with rasterio.open(rain100_path) as src:
        val_mod.assert_crs_equals(src.crs, project_crs, str(rain100_path))
        rain100_depth_m = src.read(1)

    rescore_metrics = score_null_baseline(
        cfg=cfg,
        benchmark_dir=benchmark_dir,
        null_depth_m=null_depth_m,
        ref_rain100_depth_m=rain100_depth_m,
        land_valid_mask=land_valid_mask,
        dst_transform=dst_transform,
        project_crs=project_crs,
        nodata_value=null_nodata,
        val_mod=val_mod,
    )

    payload: dict[str, Any] = {
        "benchmark_version": benchmark_dir.name,
        "model_version": "null_fillsink_v0.7.0",
        "generated_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "null_baseline_spec": {
            "method": "pyflwdir.dem.fill_depressions (Wang & Liu 2006, 8-connectivity, outlets='edge')",
            "dem_source": str(dem_path.relative_to(REPO_ROOT)),
            "output_raster": str(output_tif.relative_to(REPO_ROOT)),
            "crs": project_crs,
            "resolution_m": abs(float(dst_transform.a)),
            "valid_land_mask": str(
                (benchmark_dir / "controls" / "valid_land_mask.tif").relative_to(
                    REPO_ROOT
                )
            ),
            "hand_variant": "skipped (streamless piped urban peninsula lacks non-arbitrary stream initiation threshold)",
        },
        "rescore_metrics": rescore_metrics,
    }

    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    elapsed = time.perf_counter() - t0
    print(f"[07_null_baseline] Done in {elapsed:.1f}s -> {output_json}")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compute and score the terrain-only depression-filling null baseline."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--benchmark", type=Path, default=DEFAULT_BENCHMARK)
    parser.add_argument("--output-tif", type=Path, default=DEFAULT_OUTPUT_TIF)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_OUTPUT_JSON)
    parser.add_argument(
        "--force-fill",
        action="store_true",
        help="Recompute fill_depressions even if output GeoTIFF already exists.",
    )
    args = parser.parse_args()
    run_null_baseline(
        config_path=args.config,
        benchmark_dir=args.benchmark,
        output_tif=args.output_tif,
        output_json=args.output_json,
        force_dem_fill=args.force_fill,
    )


if __name__ == "__main__":
    main()
