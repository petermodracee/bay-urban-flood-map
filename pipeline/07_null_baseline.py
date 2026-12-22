"""Terrain-only depression-filling null baselines for benchmark/sf_v1.

Supports two variants via ``--variant {bare_earth, building_raised}`` (default
``bare_earth``):

- **``bare_earth`` (primary):** Reconstructs the 2 m hydro-enforced DEM
  *without* the ``+3.0 m`` building elevation bump (reprojecting the raw
  topobathy DEM and applying the exact same SFEI shoreline crest enforcement
  and open-bridge underpass carving from ``pipeline/01_prep_terrain.py``),
  runs Wang & Liu (2006) 8-connectivity priority-flood depression filling
  (``pyflwdir.dem.fill_depressions``, ``outlets="edge"``), restricts to the
  frozen ``benchmark/sf_v1/controls/valid_land_mask.tif``, and sets depression
  depth to ``0.0`` inside building footprints so neither roofs nor artificial
  enclosed courtyards between raised buildings count as depressions.
  Outputs ``data/processed/sf_citywide/null_fillsink_bare_depth_2m.tif`` and
  ``benchmark/sf_v1/scores/null_fillsink_bare_v0.7.0.json``.

- **``building_raised`` (sensitivity):** Runs ``pyflwdir.dem.fill_depressions``
  directly on ``data/processed/sf_citywide/sf_citywide_hydro_dem_2m.tif``
  (which includes the ``+3.0 m`` building elevation bump used for SFINCS
  downscaling), restricted to ``valid_land_mask.tif``.
  Outputs ``data/processed/sf_citywide/null_fillsink_depth_2m.tif`` and
  ``benchmark/sf_v1/scores/null_fillsink_v0.7.0.json``.

Note on Tier B (SFPUC) comparison:
    Depression depth is topographic storage capacity, not simulated flood depth,
    so the primary fair comparison against SFINCS ``100yr_rain`` (>= 0.1524 m)
    uses an area-matched depression-depth threshold whose flooded valid-land
    area equals SFINCS ``100yr_rain`` flooded area. Native ``0.1524 m`` scores
    are also reported for transparency.

Usage:
    conda run -n bay-urban-flood-map python pipeline/07_null_baseline.py --variant bare_earth
    conda run -n bay-urban-flood-map python pipeline/07_null_baseline.py --variant building_raised
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import subprocess
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
import yaml
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import Affine
from scipy import stats
from shapely.geometry import box

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "configs" / "sf_citywide.yml"
DEFAULT_BENCHMARK = REPO_ROOT / "benchmark" / "sf_v1"
DEFAULT_OUTPUT_TIF_BARE = (
    REPO_ROOT / "data" / "processed" / "sf_citywide" / "null_fillsink_bare_depth_2m.tif"
)
DEFAULT_OUTPUT_JSON_BARE = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "null_fillsink_bare_v0.7.0.json"
)
DEFAULT_OUTPUT_TIF_RAISED = (
    REPO_ROOT / "data" / "processed" / "sf_citywide" / "null_fillsink_depth_2m.tif"
)
DEFAULT_OUTPUT_JSON_RAISED = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "null_fillsink_v0.7.0.json"
)
HALF_BLOCK_AREA_M2 = 5574.0
DEFAULT_NODATA = -9999.0
VALID_VARIANTS = ("bare_earth", "building_raised")


def _load_pipeline_module(script_name: str, module_name: str) -> Any:
    """Load a sibling pipeline script without duplicating logic."""
    script_path = Path(__file__).resolve().parent / script_name
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {script_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_validate_module() -> Any:
    return _load_pipeline_module("03_validate_sf.py", "validate_sf_mod")


def _load_prep_terrain_module() -> Any:
    return _load_pipeline_module("01_prep_terrain.py", "prep_terrain_mod")


def compute_depression_depth_m(
    dem_m: np.ndarray,
    valid_land_mask: np.ndarray,
    *,
    building_mask: np.ndarray | None = None,
    nodata_value: float = DEFAULT_NODATA,
    outlets: str = "edge",
    connectivity: int = 8,
) -> np.ndarray:
    """Compute Wang & Liu (2006) depression depth (m) restricted to valid_land_mask.

    Parameters
    ----------
    dem_m : np.ndarray
        2D elevation array (m NAVD88).
    valid_land_mask : np.ndarray
        Boolean mask of valid urban land cells (same shape as ``dem_m``).
    building_mask : np.ndarray | None
        Optional boolean mask of building footprints. When provided (``bare_earth``
        variant), depression depth is set to ``0.0`` inside building footprints
        on valid land so roofs cannot count as depressions.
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
    if building_mask is not None and building_mask.shape != dem_m.shape:
        raise ValueError(
            f"building_mask shape {building_mask.shape} != DEM shape {dem_m.shape}"
        )

    import pyflwdir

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
    if building_mask is not None:
        out[keep & np.asarray(building_mask, dtype=bool)] = np.float32(0.0)
    return out


def build_bare_earth_hydro_dem(
    cfg: Mapping[str, Any],
    dst_shape: tuple[int, int],
    dst_transform: Affine,
    project_crs: str,
    nodata_value: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Reconstruct the 2 m hydro-enforced DEM WITHOUT +3.0 m building raise.

    Applies the exact same reprojection, SFEI shoreline crest enforcement, and
    open-bridge underpass carving as ``pipeline/01_prep_terrain.py``, skipping
    ``apply_building_footprints``. Also returns the rasterized ``building_mask``.
    """
    prep_mod = _load_prep_terrain_module()
    domain = cfg["domain"]
    tprep = cfg.get("terrain_prep", {})
    bbox_utm = domain["bbox_epsg26910"]
    study_poly = box(*bbox_utm)
    roads_clip_poly = study_poly.buffer(50.0)

    dem_m = prep_mod._reproject_to_grid(
        src_path=REPO_ROOT / Path(domain["dem_source"]),
        dst_shape=dst_shape,
        dst_transform=dst_transform,
        dst_crs=project_crs,
        resampling=Resampling.bilinear,
        dst_dtype=np.dtype(np.float32),
        dst_nodata=nodata_value,
        expected_src_crs=project_crs,
    )

    bldgs_gdf = gpd.read_file(REPO_ROOT / Path(domain["buildings_source"]))
    if bldgs_gdf.crs is None:
        raise ValueError("buildings_source is missing CRS")
    bldgs_utm = bldgs_gdf.to_crs(project_crs)
    bldgs_utm = bldgs_utm[bldgs_utm.intersects(study_poly)]
    bldg_shapes = [
        (geom, 1)
        for geom in bldgs_utm.geometry
        if geom is not None and not geom.is_empty
    ]
    building_mask = (
        rasterize(
            bldg_shapes,
            out_shape=dst_shape,
            transform=dst_transform,
            fill=0,
            dtype=np.uint8,
        ).astype(bool)
        if bldg_shapes
        else np.zeros(dst_shape, dtype=bool)
    )

    shoreline_src = domain.get("shoreline_structures_source")
    if shoreline_src:
        shore_gdf = gpd.read_file(REPO_ROOT / Path(shoreline_src))
        if shore_gdf.crs is None:
            raise ValueError("shoreline_structures_source is missing CRS")
        shore_utm = shore_gdf.to_crs(project_crs)
        shore_utm = shore_utm[shore_utm.intersects(study_poly)].copy()
        dem_m, _ = prep_mod.enforce_shoreline_crests(
            dem_m=dem_m,
            transform=dst_transform,
            nodata_value=nodata_value,
            structures_gdf_utm=shore_utm,
            elevation_col=str(tprep.get("shoreline_elevation_col", "Z_Mean")),
            half_width_m=float(tprep.get("shoreline_crest_half_width_m", 2.0)),
        )

    roads_gdf = gpd.read_file(REPO_ROOT / Path(domain["roads_rail_source"]))
    if roads_gdf.crs is None:
        raise ValueError("roads_rail_source is missing CRS")
    roads_utm = roads_gdf.to_crs(project_crs)
    roads_utm = roads_utm[roads_utm.intersects(roads_clip_poly)].copy()

    corridors = prep_mod.identify_crossing_corridors(
        roads_gdf_utm=roads_utm,
        bridge_buffer_m=float(tprep.get("bridge_buffer_m", 12.0)),
        approach_sample_m=float(tprep.get("approach_sample_m", 10.0)),
        exclude_osm_ids=tprep.get("carve_exclude_osm_ids"),
    )
    manual_corridors = prep_mod.build_manual_underpass_corridors(
        tprep.get("manual_underpass_cuts"),
        target_crs=project_crs,
    )
    corridors.extend(manual_corridors)
    raw_max_bump = tprep.get("max_bump_m", 6.0)
    max_bump_m = float(raw_max_bump) if raw_max_bump is not None else None
    bare_hydro_dem_m, _ = prep_mod.burn_underpasses_into_dem(
        dem_m=dem_m,
        transform=dst_transform,
        nodata_value=nodata_value,
        corridors=corridors,
        carve_half_width_m=float(tprep.get("carve_half_width_m", 5.0)),
        min_bump_m=float(tprep.get("min_bump_m", 0.15)),
        max_bump_m=max_bump_m,
    )
    return bare_hydro_dem_m, building_mask


def _run_fill_depressions_isolated(
    dem_tif: Path,
    valid_mask_tif: Path,
    out_tif: Path,
    *,
    bldg_mask_tif: Path | None = None,
) -> None:
    """Run pyflwdir.dem.fill_depressions in a clean subprocess to avoid GDAL/numba heap clashes."""
    code = (
        "import numpy as np, rasterio, pyflwdir\n"
        "from pathlib import Path\n"
        f"with rasterio.open({str(dem_tif)!r}) as src:\n"
        "    dem = src.read(1); tr = src.transform; crs = src.crs; nd = float(src.nodata)\n"
        f"with rasterio.open({str(valid_mask_tif)!r}) as src:\n"
        "    valid = src.read(1).astype(bool)\n"
        "filled, _ = pyflwdir.dem.fill_depressions(dem, outlets='edge', nodata=nd, connectivity=8)\n"
        "keep = valid & np.isfinite(dem) & (dem != nd)\n"
        "out = np.full(dem.shape, np.float32(nd), dtype=np.float32)\n"
        "out[keep] = np.maximum(np.float32(0.0), np.asarray(filled, dtype=np.float32)[keep] - dem[keep])\n"
        "del filled, dem\n"
    )
    if bldg_mask_tif is not None:
        code += (
            f"with rasterio.open({str(bldg_mask_tif)!r}) as src:\n"
            "    bldg = src.read(1).astype(bool)\n"
            "out[keep & bldg] = np.float32(0.0)\n"
        )
    tmp_tif = out_tif.with_suffix(".tmp.tif")
    code += (
        f"with rasterio.open({str(tmp_tif)!r}, 'w', driver='GTiff', height=out.shape[0], "
        "width=out.shape[1], count=1, dtype='float32', crs=crs, transform=tr, "
        "nodata=nd, compress='LZW', tiled=True, blockxsize=256, blockysize=256, BIGTIFF='IF_SAFER') as dst:\n"
        "    dst.write(out, 1)\n"
        f"Path({str(tmp_tif)!r}).replace(Path({str(out_tif)!r}))\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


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
    """Compute area-normalized and partial-Spearman Tier E NFIP associations."""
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
    *,
    dtype: str = "float32",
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
        dtype=dtype,
        crs=crs,
        transform=transform,
        nodata=nodata,
        compress="LZW",
        tiled=True,
        blockxsize=256,
        blockysize=256,
        BIGTIFF="IF_SAFER",
    ) as dst:
        dst.write(arr.astype(dtype), 1)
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
    """Score a static terrain-only null raster through benchmark/sf_v1."""
    dem_shape = null_depth_m.shape
    cell_area_m2 = abs(float(dst_transform.a) * float(dst_transform.e))

    # --- Tier B (SFPUC or FEMA NFHL) ---
    sfpuc_path = benchmark_dir / "tier_b_sfpuc" / "sfpuc_100yr_flood_risk.gpkg"
    fema_path = benchmark_dir / "tier_b_fema" / "fema_nfhl_sfha.gpkg"
    tier_b_path = sfpuc_path if sfpuc_path.exists() else fema_path
    sfpuc_gdf = gpd.read_file(tier_b_path).to_crs(project_crs)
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

        raw_d = row.get("tier_d_file")
        if (
            pd.notna(raw_d)
            and str(raw_d).strip()
            and (benchmark_dir / str(raw_d)).exists()
        ):
            pts_311 = gpd.read_file(benchmark_dir / str(raw_d)).to_crs(project_crs)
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

        raw_c = row.get("tier_c_file")
        if (
            pd.notna(raw_c)
            and str(raw_c).strip()
            and (benchmark_dir / str(raw_c)).exists()
        ):
            pts_c = gpd.read_file(benchmark_dir / str(raw_c)).to_crs(project_crs)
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

    tier_d = (
        {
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
        if tier_d_row_events
        else {"n_events": 0}
    )

    tier_c = (
        {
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
        if tier_c_row_events
        else {"n_events": 0}
    )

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
    output_tif: Path | None = None,
    output_json: Path | None = None,
    *,
    variant: str = "bare_earth",
    force_dem_fill: bool = False,
) -> dict[str, Any]:
    """Compute (or load) the null fillsink raster and score it on benchmark/sf_v1."""
    if variant not in VALID_VARIANTS:
        raise ValueError(f"Unsupported variant {variant!r}; expected {VALID_VARIANTS}")

    if output_tif is None:
        output_tif = (
            DEFAULT_OUTPUT_TIF_BARE
            if variant == "bare_earth"
            else DEFAULT_OUTPUT_TIF_RAISED
        )
    if output_json is None:
        output_json = (
            DEFAULT_OUTPUT_JSON_BARE
            if variant == "bare_earth"
            else DEFAULT_OUTPUT_JSON_RAISED
        )

    t0 = time.perf_counter()
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    val_mod = _load_validate_module()
    project_crs = str(cfg["project"]["crs"])
    processed_dir = REPO_ROOT / cfg["paths"]["processed_dir"]

    dem_path = processed_dir / f"{cfg['project']['name']}_hydro_dem_2m.tif"
    rain100_path = processed_dir / f"{cfg['project']['name']}_100yr_rain_depth_2m.tif"
    valid_mask_tif = benchmark_dir / "controls" / "valid_land_mask.tif"

    with rasterio.open(dem_path) as src:
        val_mod.assert_crs_equals(src.crs, project_crs, str(dem_path))
        dst_shape = (src.height, src.width)
        dst_transform = src.transform
        dem_nodata = float(src.nodata) if src.nodata is not None else DEFAULT_NODATA

    land_valid_mask = val_mod.load_benchmark_valid_land_mask(
        benchmark_dir, project_crs, dst_shape
    )

    if output_tif.exists() and not force_dem_fill:
        with rasterio.open(output_tif) as src:
            val_mod.assert_crs_equals(src.crs, project_crs, str(output_tif))
            null_depth_m = src.read(1)
            null_nodata = (
                float(src.nodata) if src.nodata is not None else DEFAULT_NODATA
            )
    elif variant == "bare_earth":
        bare_dem_tif = processed_dir / f"{cfg['project']['name']}_bare_hydro_dem_2m.tif"
        bldg_mask_tif = processed_dir / f"{cfg['project']['name']}_building_mask_2m.tif"
        bare_hydro_dem_m, building_mask = build_bare_earth_hydro_dem(
            cfg, dst_shape, dst_transform, project_crs, dem_nodata
        )
        _write_geotiff(
            bare_dem_tif,
            bare_hydro_dem_m,
            dst_transform,
            project_crs,
            dtype="float32",
            nodata=dem_nodata,
        )
        _write_geotiff(
            bldg_mask_tif,
            building_mask.astype(np.uint8),
            dst_transform,
            project_crs,
            dtype="uint8",
            nodata=0,
        )
        del bare_hydro_dem_m, building_mask
        _run_fill_depressions_isolated(
            bare_dem_tif, valid_mask_tif, output_tif, bldg_mask_tif=bldg_mask_tif
        )
        with rasterio.open(output_tif) as src:
            null_depth_m = src.read(1)
            null_nodata = (
                float(src.nodata) if src.nodata is not None else DEFAULT_NODATA
            )
    else:
        _run_fill_depressions_isolated(dem_path, valid_mask_tif, output_tif)
        with rasterio.open(output_tif) as src:
            null_depth_m = src.read(1)
            null_nodata = (
                float(src.nodata) if src.nodata is not None else DEFAULT_NODATA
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

    model_version = (
        "null_fillsink_bare_v0.7.0"
        if variant == "bare_earth"
        else "null_fillsink_v0.7.0"
    )
    dem_desc = (
        "Reconstructed 2 m hydro-enforced DEM WITHOUT +3.0 m building raise "
        "(same SFEI shoreline crests and OSM/manual underpass carving as "
        "01_prep_terrain.py); depression depth zeroed inside building footprints"
        if variant == "bare_earth"
        else str(dem_path.relative_to(REPO_ROOT))
    )

    payload: dict[str, Any] = {
        "benchmark_version": benchmark_dir.name,
        "model_version": model_version,
        "variant": variant,
        "generated_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "null_baseline_spec": {
            "variant": variant,
            "method": "pyflwdir.dem.fill_depressions (Wang & Liu 2006, 8-connectivity, outlets='edge')",
            "dem_source": dem_desc,
            "buildings_zeroed": variant == "bare_earth",
            "output_raster": str(output_tif.resolve().relative_to(REPO_ROOT)),
            "crs": project_crs,
            "resolution_m": abs(float(dst_transform.a)),
            "valid_land_mask": str(valid_mask_tif.resolve().relative_to(REPO_ROOT)),
            "hand_variant": "skipped (streamless piped urban peninsula lacks non-arbitrary stream initiation threshold)",
        },
        "rescore_metrics": rescore_metrics,
    }

    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    elapsed = time.perf_counter() - t0
    print(f"[07_null_baseline:{variant}] Done in {elapsed:.1f}s -> {output_json}")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compute and score terrain-only depression-filling null baselines."
    )
    parser.add_argument(
        "--variant",
        choices=VALID_VARIANTS,
        default="bare_earth",
        help="Null baseline variant: bare_earth (default, primary) or building_raised.",
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--benchmark", type=Path, default=DEFAULT_BENCHMARK)
    parser.add_argument("--output-tif", type=Path, default=None)
    parser.add_argument("--output-json", type=Path, default=None)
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
        variant=args.variant,
        force_dem_fill=args.force_fill,
    )


if __name__ == "__main__":
    main()
