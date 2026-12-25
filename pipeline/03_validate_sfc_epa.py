"""Validate SFINCS outputs for San Francisquito Creek / East Palo Alto (sfc_epa) against benchmark/sfc_epa_v1."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import rasterio  # must precede geopandas/pyogrio

# isort: split
import geopandas as gpd
import numpy as np
import pandas as pd
import xarray as xr
import yaml
from rasterio.transform import Affine, from_origin
from scipy import stats

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "configs" / "sfc_epa.yml"
DEFAULT_BENCHMARK = REPO_ROOT / "benchmark" / "sfc_epa_v1"
HALF_BLOCK_AREA_M2 = 5574.0


def _load_val_sf() -> Any:
    script_path = Path(__file__).resolve().parent / "03_validate_sf.py"
    spec = importlib.util.spec_from_file_location("validate_sf_shared", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["validate_sf_shared"] = mod
    spec.loader.exec_module(mod)
    return mod


def _sample_sfincs_wse_series(
    sfincs_map_nc: Path,
    x_utm: float,
    y_utm: float,
    search_radius_m: float = 80.0,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Extract (time_min, wse_navd88_m) from sfincs_his.nc (5-min) or sfincs_map.nc."""
    his_nc = sfincs_map_nc.parent / "sfincs_his.nc"
    if his_nc.exists():
        with xr.open_dataset(his_nc) as hds:
            if "point_zs" in hds and "time" in hds and hds["point_zs"].size > 0:
                px = np.asarray(hds["station_x"].values, dtype=np.float64)
                py = np.asarray(hds["station_y"].values, dtype=np.float64)
                if px.size > 0:
                    dist = np.hypot(px - x_utm, py - y_utm)
                    best = int(np.argmin(dist))
                    if float(dist[best]) <= search_radius_m:
                        times_raw = pd.to_datetime(hds["time"].values)
                        t0 = times_raw[0]
                        time_min = np.asarray(
                            [(t - t0).total_seconds() / 60.0 for t in times_raw],
                            dtype=np.float64,
                        )
                        series = np.asarray(
                            hds["point_zs"].values[:, best], dtype=np.float64
                        )
                        if np.any(np.isfinite(series)):
                            return time_min, series

    if not sfincs_map_nc.exists():
        return None
    with xr.open_dataset(sfincs_map_nc) as ds:
        if "zs" not in ds or "time" not in ds:
            return None
        zs = ds["zs"]
        # Coordinates can be 1D (x, y) or 2D (xc, yc)
        if "xc" in ds and "yc" in ds:
            xc = np.asarray(ds["xc"].values, dtype=np.float64)
            yc = np.asarray(ds["yc"].values, dtype=np.float64)
            dist = np.hypot(xc - x_utm, yc - y_utm)
        elif "x" in ds and "y" in ds:
            xs = np.asarray(ds["x"].values, dtype=np.float64)
            ys = np.asarray(ds["y"].values, dtype=np.float64)
            if xs.ndim == 2 and ys.ndim == 2:
                dist = np.hypot(xs - x_utm, ys - y_utm)
            else:
                xx, yy = np.meshgrid(xs, ys)
                dist = np.hypot(xx - x_utm, yy - y_utm)
        else:
            return None

        times_raw = pd.to_datetime(ds["time"].values)
        t0 = times_raw[0]
        time_min = np.asarray(
            [(t - t0).total_seconds() / 60.0 for t in times_raw], dtype=np.float64
        )
        vals = np.asarray(zs.values, dtype=np.float64)  # (t, m, n)
        if vals.ndim != 3:
            return None

        # Pick nearest cell within search_radius_m that has finite WSE values
        cand_mask = dist <= search_radius_m
        if not np.any(cand_mask):
            flat_idx = int(np.argmin(dist))
            r, c = np.unravel_index(flat_idx, dist.shape)
            series = vals[:, r, c]
        else:
            rs, cs = np.where(cand_mask)
            order = np.argsort(dist[rs, cs])
            series = None
            for idx in order:
                s = vals[:, rs[idx], cs[idx]]
                if np.any(np.isfinite(s)):
                    series = s
                    break
            if series is None:
                return None

        return time_min, series


def compute_stream_gauge_metrics(
    obs_csv: Path,
    mod_time_min: np.ndarray,
    mod_wse_m: np.ndarray,
) -> dict[str, Any]:
    """Compare modeled WSE time series against observed USGS stream-gauge NAVD88 WSE."""
    obs_df = pd.read_csv(obs_csv)
    valid_obs = obs_df.dropna(subset=["time_min", "wse_navd88_m"])
    if valid_obs.empty:
        return {"status": "no_valid_obs"}

    obs_t = valid_obs["time_min"].to_numpy(dtype=np.float64)
    obs_wse = valid_obs["wse_navd88_m"].to_numpy(dtype=np.float64)
    obs_peak_idx = int(np.argmax(obs_wse))
    obs_peak_m = float(obs_wse[obs_peak_idx])
    obs_peak_t = float(obs_t[obs_peak_idx])

    finite_mod = np.isfinite(mod_wse_m)
    if not np.any(finite_mod):
        return {
            "status": "dry_at_gauge",
            "obs_peak_navd88_m": round(obs_peak_m, 4),
            "obs_peak_time_min": round(obs_peak_t, 1),
            "mod_peak_navd88_m": None,
            "peak_error_m": None,
            "peak_timing_error_min": None,
        }

    mt = mod_time_min[finite_mod]
    mw = mod_wse_m[finite_mod]
    mod_peak_idx = int(np.argmax(mw))
    mod_peak_m = float(mw[mod_peak_idx])
    mod_peak_t = float(mt[mod_peak_idx])

    # Interpolate obs onto modeled timestamps within overlapping window
    lo = max(float(obs_t.min()), float(mt.min()))
    hi = min(float(obs_t.max()), float(mt.max()))
    overlap = (mt >= lo) & (mt <= hi)
    if np.count_nonzero(overlap) >= 2:
        obs_interp = np.interp(mt[overlap], obs_t, obs_wse)
        diff = mw[overlap] - obs_interp
        rmse = float(np.sqrt(np.mean(diff**2)))
        mae = float(np.mean(np.abs(diff)))
        bias = float(np.mean(diff))
    else:
        rmse = mae = bias = float("nan")

    return {
        "status": "evaluated",
        "obs_peak_navd88_m": round(obs_peak_m, 4),
        "obs_peak_time_min": round(obs_peak_t, 1),
        "mod_peak_navd88_m": round(mod_peak_m, 4),
        "mod_peak_time_min": round(mod_peak_t, 1),
        "peak_error_m": round(mod_peak_m - obs_peak_m, 4),
        "peak_timing_error_min": round(mod_peak_t - obs_peak_t, 1),
        "rmse_m": round(rmse, 4) if math.isfinite(rmse) else None,
        "mae_m": round(mae, 4) if math.isfinite(mae) else None,
        "bias_m": round(bias, 4) if math.isfinite(bias) else None,
    }


def compute_equitable_threat_score(
    hits: int,
    misses: int,
    false_alarms: int,
    correct_negatives: int,
) -> float:
    """Compute chance-corrected Equitable Threat Score (ETS / Gilbert Skill Score)."""
    total = hits + misses + false_alarms + correct_negatives
    if total <= 0:
        return 0.0
    hits_random = float((hits + misses) * (hits + false_alarms)) / float(total)
    denom = float(hits + misses + false_alarms) - hits_random
    if denom <= 0.0:
        return 0.0
    return float((hits - hits_random) / denom)


def _with_ets(metrics: dict[str, Any], valid_land_pixels: int) -> dict[str, Any]:
    """Return a copy of a Tier B metric dict augmented with chance-corrected ETS."""
    out = dict(metrics)
    hits = int(out.get("tp", out.get("hits", 0)))
    misses = int(out.get("fn", out.get("misses", 0)))
    false_alarms = int(out.get("fp", out.get("false_alarms", 0)))
    cn = max(0, int(valid_land_pixels) - hits - misses - false_alarms)
    out["ets"] = round(
        compute_equitable_threat_score(hits, misses, false_alarms, cn), 4
    )
    return out


def classify_civic_311_summary(summary: str | None) -> str:
    """Classify a SeeClickFix/311 summary string into 'flood', 'drain_stormwater', or 'other'."""
    text = str(summary or "").strip().lower()
    if any(k in text for k in ("flood", "ponding", "standing water")):
        return "flood"
    if any(
        k in text
        for k in ("stormwater", "storm drain", "sewer", "drain", "culvert", "inlet")
    ):
        return "drain_stormwater"
    return "other"


def filter_civic_311_storm_window(
    gdf: gpd.GeoDataFrame,
    start_iso: str,
    end_iso: str,
    post_buffer_hr: float = 48.0,
) -> gpd.GeoDataFrame:
    """Filter civic 311 reports whose created_at falls within [start_iso, end_iso + post_buffer_hr]."""
    if gdf.empty or "created_at" not in gdf.columns:
        return gdf.iloc[0:0].copy()
    ts = pd.to_datetime(gdf["created_at"], utc=True, errors="coerce")
    t0 = pd.Timestamp(start_iso)
    t1 = pd.Timestamp(end_iso) + pd.Timedelta(hours=post_buffer_hr)
    if t0.tzinfo is None:
        t0 = t0.tz_localize("UTC")
    if t1.tzinfo is None:
        t1 = t1.tz_localize("UTC")
    mask = ts.notna() & (ts >= t0) & (ts <= t1)
    return gdf.loc[mask].copy()


def _roc_auc_mann_whitney(pos: np.ndarray, neg: np.ndarray) -> float | None:
    """Compute ROC-AUC from positive and negative continuous scores via average ranks."""
    n_pos = int(pos.size)
    n_neg = int(neg.size)
    if n_pos == 0 or n_neg == 0:
        return None
    combined = np.concatenate([pos, neg])
    ranks = stats.rankdata(combined)
    u_pos = float(np.sum(ranks[:n_pos]) - n_pos * (n_pos + 1) / 2.0)
    return u_pos / float(n_pos * n_neg)


def score_civic_311_reports(
    depth_m: np.ndarray,
    valid_land_mask: np.ndarray,
    transform: Affine,
    points_utm_xy: np.ndarray,
    radii_m: tuple[int, ...] = (0, 25, 50),
    depth_threshold_m: float = 0.05,
    nodata_value: float = -9999.0,
    pad_m: float = 200.0,
    n_controls: int = 2000,
    seed: int = 42,
    control_mask: np.ndarray | None = None,
) -> dict[str, Any]:
    """Score modeled flood depth against geocoded Tier D civic 311 flood/drain reports.

    Controls are sampled deterministically from ``control_mask`` (defaults to
    ``valid_land_mask``) inside the reporting footprint bbox (+pad_m) so
    municipalities without public 311 feeds do not bias the control baseline.
    """
    h, w = valid_land_mask.shape
    pixel_m = abs(float(transform.a))
    clean_depth = np.where(
        np.isfinite(depth_m) & (depth_m != nodata_value) & (depth_m > 0.0),
        depth_m,
        0.0,
    )

    pts = np.asarray(points_utm_xy, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[0] == 0 or pts.shape[1] < 2:
        return {"n_points": 0, "n_controls": 0, "radii": {}}

    pt_r_list: list[int] = []
    pt_c_list: list[int] = []
    pt_x_list: list[float] = []
    pt_y_list: list[float] = []
    for x_val, y_val in pts[:, :2]:
        r_i, c_i = rasterio.transform.rowcol(transform, float(x_val), float(y_val))
        if 0 <= r_i < h and 0 <= c_i < w and valid_land_mask[r_i, c_i]:
            pt_r_list.append(int(r_i))
            pt_c_list.append(int(c_i))
            pt_x_list.append(float(x_val))
            pt_y_list.append(float(y_val))

    if not pt_r_list:
        return {"n_points": 0, "n_controls": 0, "radii": {}}

    pt_r = np.asarray(pt_r_list, dtype=np.int64)
    pt_c = np.asarray(pt_c_list, dtype=np.int64)
    xmin = min(pt_x_list) - pad_m
    xmax = max(pt_x_list) + pad_m
    ymin = min(pt_y_list) - pad_m
    ymax = max(pt_y_list) + pad_m

    ctrl_source_mask = (
        (valid_land_mask & control_mask)
        if control_mask is not None
        else valid_land_mask
    )
    rows_all, cols_all = np.where(ctrl_source_mask)
    cx_all, cy_all = rasterio.transform.xy(transform, rows_all, cols_all)
    cx_arr = np.asarray(cx_all, dtype=np.float64)
    cy_arr = np.asarray(cy_all, dtype=np.float64)
    in_footprint = (
        (cx_arr >= xmin) & (cx_arr <= xmax) & (cy_arr >= ymin) & (cy_arr <= ymax)
    )
    cand_idx = np.where(in_footprint)[0]
    if cand_idx.size == 0:
        return {"n_points": int(pt_r.size), "n_controls": 0, "radii": {}}

    rng = np.random.default_rng(seed)
    take = min(int(n_controls), int(cand_idx.size))
    chosen = rng.choice(cand_idx, size=take, replace=False)
    ctrl_r = rows_all[chosen]
    ctrl_c = cols_all[chosen]

    radii_out: dict[str, dict[str, Any]] = {}
    for rad_m in radii_m:
        if rad_m <= 0:
            pos = clean_depth[pt_r, pt_c]
            neg = clean_depth[ctrl_r, ctrl_c]
        else:
            rad_px = max(1, round(float(rad_m) / max(pixel_m, 1e-6)))
            yy, xx = np.ogrid[-rad_px : rad_px + 1, -rad_px : rad_px + 1]
            circle_fp = (yy * yy + xx * xx) <= (rad_px * rad_px)
            dr_off, dc_off = np.where(circle_fp)
            dr_off = dr_off - rad_px
            dc_off = dc_off - rad_px

            def _sample_disk_max(
                rr: np.ndarray,
                cc: np.ndarray,
                dr: np.ndarray = dr_off,
                dc: np.ndarray = dc_off,
            ) -> np.ndarray:
                out = np.zeros(rr.size, dtype=np.float64)
                for i, (r0, c0) in enumerate(
                    zip(rr.tolist(), cc.tolist(), strict=True)
                ):
                    rs = r0 + dr
                    cs = c0 + dc
                    ok = (rs >= 0) & (rs < h) & (cs >= 0) & (cs < w)
                    if np.any(ok):
                        out[i] = float(np.max(clean_depth[rs[ok], cs[ok]]))
                return out

            pos = _sample_disk_max(pt_r, pt_c)
            neg = _sample_disk_max(ctrl_r, ctrl_c)
        cap = float(np.mean(pos >= depth_threshold_m))
        base = float(np.mean(neg >= depth_threshold_m))
        lift = cap / base if base > 0.0 else 0.0
        auc = _roc_auc_mann_whitney(pos, neg)
        radii_out[f"{int(rad_m)}m"] = {
            "capture_pct": round(cap * 100.0, 2),
            "control_base_pct": round(base * 100.0, 2),
            "lift": round(lift, 3),
            "roc_auc": round(auc, 4) if auc is not None else None,
        }

    return {
        "n_points": int(pt_r.size),
        "n_controls": int(ctrl_r.size),
        "depth_threshold_m": float(depth_threshold_m),
        "radii": radii_out,
    }


def _load_civic_311_points_utm(
    cfg: dict[str, Any], project_crs: str
) -> dict[str, gpd.GeoDataFrame]:
    """Load any configured Tier D civic 311 GeoJSON files in project_crs."""
    sources_cfg = (cfg.get("validation") or {}).get("sources") or {}
    loaded: dict[str, gpd.GeoDataFrame] = {}
    for key, label in [
        ("civic_311_seeclickfix_file", "seeclickfix"),
        ("civic_311_paloalto_file", "paloalto_311"),
    ]:
        raw = sources_cfg.get(key)
        if not raw:
            continue
        p = Path(str(raw))
        if not p.is_absolute():
            p = REPO_ROOT / p
        if not p.exists():
            continue
        gdf = gpd.read_file(p)
        if gdf.empty:
            continue
        if gdf.crs is None:
            gdf = gdf.set_crs("EPSG:4326")
        loaded[label] = gdf.to_crs(project_crs)
    return loaded


def _downscale_and_save(
    val_sf: Any,
    sfincs_map_nc: Path,
    hydro_dem_m: np.ndarray,
    dst_transform: Affine,
    src_transform: Affine,
    project_crs: str,
    nodata_value: float,
    out_tif: Path | None = None,
) -> np.ndarray:
    """Downscale SFINCS zsmax onto the 2 m hydro-enforced DEM."""
    with xr.open_dataset(sfincs_map_nc) as ds:
        zsmax_da = ds["zsmax"]
        if "timemax" in zsmax_da.dims:
            zsmax_da = zsmax_da.max(dim="timemax", skipna=True)
        zsmax_south_up = zsmax_da.values.astype(np.float32)

    depth_m = val_sf.downscale_zsmax_to_depth_m(
        zsmax_south_up=zsmax_south_up,
        src_transform=src_transform,
        src_crs=project_crs,
        dem_m=hydro_dem_m,
        dst_transform=dst_transform,
        dst_crs=project_crs,
        dem_nodata=nodata_value,
    )
    if out_tif is not None:
        out_tif.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(
            out_tif,
            "w",
            driver="GTiff",
            height=depth_m.shape[0],
            width=depth_m.shape[1],
            count=1,
            dtype="float32",
            crs=project_crs,
            transform=dst_transform,
            nodata=nodata_value,
            compress="DEFLATE",
        ) as dst:
            dst.write(depth_m.astype(np.float32), 1)
    return depth_m


def _compute_nfip_extended(
    tract_df: pd.DataFrame,
    val_sf: Any,
    tract_valid_land_m2: np.ndarray | None = None,
) -> dict[str, Any]:
    """Compute raw and tract-area-normalized Spearman rho, Kendall tau_b, and binary AUC."""
    base = val_sf.compute_nfip_spearman_correlation(tract_df)
    area = tract_df["flooded_land_area_m2"].to_numpy(dtype=np.float64)
    claims = tract_df["claim_count"].to_numpy(dtype=np.float64)
    tau_b, tau_p = (
        stats.kendalltau(area, claims, variant="b")
        if len(area) >= 3 and np.std(area) > 0 and np.std(claims) > 0
        else (float("nan"), float("nan"))
    )
    pos = area[claims >= 1]
    neg = area[claims == 0]
    if len(pos) > 0 and len(neg) > 0:
        u_stat, _ = stats.mannwhitneyu(pos, neg, alternative="two-sided")
        auc = float(u_stat / (len(pos) * len(neg)))
    else:
        auc = float("nan")
    base["kendall_tau_b"] = round(float(tau_b), 4) if math.isfinite(tau_b) else None
    base["kendall_p_value"] = round(float(tau_p), 6) if math.isfinite(tau_p) else None
    base["binary_presence_auc"] = round(auc, 4) if math.isfinite(auc) else None

    if tract_valid_land_m2 is not None and len(tract_valid_land_m2) == len(area):
        vl = np.asarray(tract_valid_land_m2, dtype=np.float64)
        ok = vl > 0.0
        if np.count_nonzero(ok) >= 3:
            frac = area[ok] / vl[ok]
            claim_dens = claims[ok] / (vl[ok] / 1e6)
            rho_n, p_n = (
                stats.spearmanr(frac, claim_dens)
                if np.std(frac) > 0 and np.std(claim_dens) > 0
                else (float("nan"), float("nan"))
            )
            tau_n, tp_n = (
                stats.kendalltau(frac, claim_dens, variant="b")
                if np.std(frac) > 0 and np.std(claim_dens) > 0
                else (float("nan"), float("nan"))
            )
            pos_n = frac[claims[ok] >= 1]
            neg_n = frac[claims[ok] == 0]
            if len(pos_n) > 0 and len(neg_n) > 0:
                u_n, _ = stats.mannwhitneyu(pos_n, neg_n, alternative="two-sided")
                auc_n = float(u_n / (len(pos_n) * len(neg_n)))
            else:
                auc_n = float("nan")
            base["normalized_by_valid_land_area"] = {
                "n_tracts": int(np.count_nonzero(ok)),
                "spearman_rho": round(float(rho_n), 4)
                if math.isfinite(rho_n)
                else None,
                "spearman_p_value": round(float(p_n), 6)
                if math.isfinite(p_n)
                else None,
                "kendall_tau_b": round(float(tau_n), 4)
                if math.isfinite(tau_n)
                else None,
                "kendall_p_value": round(float(tp_n), 6)
                if math.isfinite(tp_n)
                else None,
                "binary_presence_auc": round(auc_n, 4)
                if math.isfinite(auc_n)
                else None,
            }
    return base


def validate_sfc_epa(
    config_path: Path = DEFAULT_CONFIG,
    benchmark_dir: Path = DEFAULT_BENCHMARK,
    runs_dir: Path | None = None,
    output_json: Path | None = None,
    label: str = "v0.8.0",
    write_downscaled: bool = True,
) -> dict[str, Any]:
    """Score sfc_epa SFINCS runs against frozen benchmark/sfc_epa_v1."""
    val_sf = _load_val_sf()
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    project_crs = str(cfg["project"]["crs"])
    nodata_value = float(cfg["terrain_prep"]["nodata_value"])
    processed_dir = REPO_ROOT / cfg["paths"]["processed_dir"]
    actual_runs_dir = (
        runs_dir if runs_dir is not None else REPO_ROOT / cfg["paths"]["runs_dir"]
    )

    dem_path = REPO_ROOT / cfg["terrain_prep"]["hydro_dem_file"]
    with rasterio.open(dem_path) as src:
        val_sf.assert_crs_equals(src.crs, project_crs, str(dem_path))
        hydro_dem_m = src.read(1).astype(np.float32)
        dst_transform = src.transform
        dem_shape = hydro_dem_m.shape
    cell_area_m2 = abs(float(dst_transform.a) * float(dst_transform.e))

    bbox_utm = cfg["domain"]["bbox_epsg26910"]
    grid_res_m = float(cfg["domain"]["grid_resolution_m"])
    src_transform = from_origin(
        float(bbox_utm[0]), float(bbox_utm[3]), grid_res_m, grid_res_m
    )

    valid_land_mask = val_sf.load_benchmark_valid_land_mask(
        benchmark_dir, project_crs, dem_shape
    )

    valid_land_n = int(np.count_nonzero(valid_land_mask))

    # --- Tier B: FEMA NFHL 100-yr SFHA ---
    fema_path = benchmark_dir / "tier_b_fema" / "fema_nfhl_sfha.gpkg"
    fema_gdf = gpd.read_file(fema_path).to_crs(project_crs)
    fema_mask = val_sf.rasterize_benchmark_polygons(fema_gdf, dem_shape, dst_transform)

    tier_b_results: dict[str, Any] = {}
    depth_by_scen: dict[str, np.ndarray] = {}
    for scen_id in ("sfc_epa_100yr_slr0ft", "sfc_epa_100yr_rain"):
        nc_path = actual_runs_dir / scen_id / "sfincs_map.nc"
        if not nc_path.exists():
            continue
        out_tif = (
            processed_dir / f"{scen_id}_depth_2m.tif" if write_downscaled else None
        )
        depth_m = _downscale_and_save(
            val_sf,
            nc_path,
            hydro_dem_m,
            dst_transform,
            src_transform,
            project_crs,
            nodata_value,
            out_tif,
        )
        depth_by_scen[scen_id] = depth_m
        raw_6in = _with_ets(
            val_sf.compute_flood_metrics(depth_m, fema_mask, valid_land_mask, 0.1524),
            valid_land_n,
        )
        raw_2in = _with_ets(
            val_sf.compute_flood_metrics(depth_m, fema_mask, valid_land_mask, 0.05),
            valid_land_n,
        )
        filt_mask = val_sf.filter_deep_and_contiguous_mask(
            depth_m, valid_land_mask, cell_area_m2, 0.1524, HALF_BLOCK_AREA_M2
        )
        filt_6in = _with_ets(
            val_sf.compute_flood_metrics_from_mask(
                filt_mask, fema_mask, valid_land_mask
            ),
            valid_land_n,
        )
        wet_6in_km2 = float(
            np.count_nonzero(valid_land_mask & (depth_m >= 0.1524)) * cell_area_m2 / 1e6
        )
        wet_2in_km2 = float(
            np.count_nonzero(valid_land_mask & (depth_m >= 0.05)) * cell_area_m2 / 1e6
        )
        tier_b_results[scen_id] = {
            "wet_area_0p05m_km2": round(wet_2in_km2, 4),
            "wet_area_0p1524m_km2": round(wet_6in_km2, 4),
            "raw_0p1524m": raw_6in,
            "raw_0p05m": raw_2in,
            "deep_and_contiguous_5574m2": filt_6in,
        }

    # --- Tier E: OpenFEMA NFIP Claims (46 tracts across 06081 + 06085) ---
    nfip_path = benchmark_dir / "tier_e_nfip" / "nfip_claims_tracts.gpkg"
    tracts_utm = gpd.read_file(nfip_path).to_crs(project_crs)
    bldgs_raw = cfg["domain"].get("buildings_source")
    bldgs_utm = (
        gpd.read_file(REPO_ROOT / str(bldgs_raw)).to_crs(project_crs)
        if bldgs_raw and (REPO_ROOT / str(bldgs_raw)).exists()
        else None
    )
    # Compute valid-land area (m^2) per tract for normalized Tier E NFIP metrics
    tract_vl_m2 = np.zeros(len(tracts_utm), dtype=np.float64)
    for t_i, geom in enumerate(tracts_utm.geometry):
        if geom is None or geom.is_empty:
            continue
        t_mask = val_sf.rasterize_benchmark_polygons(
            gpd.GeoDataFrame(geometry=[geom], crs=project_crs),
            dem_shape,
            dst_transform,
        )
        tract_vl_m2[t_i] = (
            float(np.count_nonzero(t_mask & valid_land_mask)) * cell_area_m2
        )

    tier_e_results: dict[str, Any] = {}
    for scen_id, depth_m in depth_by_scen.items():
        tract_df = val_sf.compute_tract_building_exposure(
            tracts_gdf_utm=tracts_utm,
            buildings_gdf_utm=bldgs_utm,
            modeled_depth_m=depth_m,
            valid_land_mask=valid_land_mask,
            transform=dst_transform,
            depth_threshold_m=0.05,
            nodata_value=nodata_value,
        )
        tier_e_results[scen_id] = _compute_nfip_extended(
            tract_df, val_sf, tract_valid_land_m2=tract_vl_m2
        )

    # --- 4-AR Hindcast Ensemble + Tier A Stream Gauge (USGS 11164500) ---
    stream_gauges = cfg["project"].get("stream_gauges") or []
    primary_sg = stream_gauges[0] if stream_gauges else None
    ar_events: list[dict[str, Any]] = []
    ar_depth_by_scen: dict[str, np.ndarray] = {}
    for ev in cfg["validation"]["hindcast_ensemble"]:
        ev_id = str(ev["id"])
        scen_id = str(ev["scenario"])
        nc_path = actual_runs_dir / scen_id / "sfincs_map.nc"
        if not nc_path.exists():
            continue
        out_tif = (
            processed_dir / f"{scen_id}_depth_2m.tif" if write_downscaled else None
        )
        depth_m = _downscale_and_save(
            val_sf,
            nc_path,
            hydro_dem_m,
            dst_transform,
            src_transform,
            project_crs,
            nodata_value,
            out_tif,
        )
        ar_depth_by_scen[scen_id] = depth_m
        valid_depths = depth_m[
            valid_land_mask & (depth_m != nodata_value) & np.isfinite(depth_m)
        ]
        wet_2in_km2 = float(np.count_nonzero(valid_depths >= 0.05) * cell_area_m2 / 1e6)
        wet_6in_km2 = float(
            np.count_nonzero(valid_depths >= 0.1524) * cell_area_m2 / 1e6
        )
        max_d = float(np.max(valid_depths)) if valid_depths.size > 0 else 0.0

        # Tier B overlap for Dec 31, 2022 / ARs (how much of FEMA floodplain activates)
        ar_fema_6in = val_sf.compute_flood_metrics(
            depth_m, fema_mask, valid_land_mask, 0.1524
        )

        # Tier A USGS 11164500 stream gauge validation
        stream_val: dict[str, Any] | None = None
        obs_stream_csv = benchmark_dir / "tier_a_gauges" / f"stream_obs_{ev_id}.csv"
        if primary_sg and obs_stream_csv.exists():
            sampled = _sample_sfincs_wse_series(
                nc_path,
                float(primary_sg["x_epsg26910"]),
                float(primary_sg["y_epsg26910"]),
            )
            if sampled is not None:
                stream_val = compute_stream_gauge_metrics(
                    obs_stream_csv, sampled[0], sampled[1]
                )
            else:
                stream_val = {"status": "sampling_failed"}

        ar_events.append(
            {
                "id": ev_id,
                "label": str(ev["label"]),
                "scenario": scen_id,
                "wet_area_0p05m_km2": round(wet_2in_km2, 4),
                "wet_area_0p1524m_km2": round(wet_6in_km2, 4),
                "max_depth_m": round(max_d, 4),
                "fema_sfha_0p1524m": ar_fema_6in,
                "tier_a_usgs_11164500": stream_val,
            }
        )

    # --- Tier D Civic 311 Street-Level Validation (SeeClickFix + PaloAlto311) ---
    civic_gdfs = _load_civic_311_points_utm(cfg, project_crs)
    # Build Right-of-Way (RoW) 15 m road-buffer control mask if roads_rail_source exists
    row_control_mask: np.ndarray | None = None
    roads_src = cfg["domain"].get("roads_rail_source")
    if roads_src and (REPO_ROOT / str(roads_src)).exists():
        roads_gdf = gpd.read_file(REPO_ROOT / str(roads_src)).to_crs(project_crs)
        if not roads_gdf.empty:
            row_buf = gpd.GeoDataFrame(
                geometry=roads_gdf.geometry.buffer(15.0), crs=project_crs
            )
            row_control_mask = val_sf.rasterize_benchmark_polygons(
                row_buf, dem_shape, dst_transform
            )

    # Load bare-earth null raster if present for direct Tier D comparison
    bare_null_path = processed_dir / "null_fillsink_bare_depth_2m.tif"
    bare_null_depth: np.ndarray | None = None
    if bare_null_path.exists():
        with rasterio.open(bare_null_path) as nsrc:
            bare_null_depth = nsrc.read(1).astype(np.float32)

    tier_d_civic: dict[str, Any] = {}
    if civic_gdfs:
        all_depth_by_scen = {**depth_by_scen, **ar_depth_by_scen}
        if bare_null_depth is not None:
            all_depth_by_scen["null_fillsink_bare"] = bare_null_depth

        combined_gdf = gpd.GeoDataFrame(
            pd.concat(list(civic_gdfs.values()), ignore_index=True),
            crs=project_crs,
        )
        sources_to_score: dict[str, gpd.GeoDataFrame] = {**civic_gdfs}
        if len(civic_gdfs) > 1:
            sources_to_score["combined"] = combined_gdf

        ar_window_map = {
            str(ev["scenario"]): (
                str(ev.get("start_utc", "")),
                str(ev.get("end_utc", "")),
            )
            for ev in cfg["validation"]["hindcast_ensemble"]
            if ev.get("start_utc") and ev.get("end_utc")
        }

        for src_name, gdf in sources_to_score.items():
            cats = (
                gdf["summary"].map(classify_civic_311_summary)
                if "summary" in gdf.columns
                else pd.Series(["other"] * len(gdf), index=gdf.index)
            )
            cat_counts = {
                "total": len(gdf),
                "flood": int((cats == "flood").sum()),
                "drain_stormwater": int((cats == "drain_stormwater").sum()),
                "other": int((cats == "other").sum()),
            }
            subsets: dict[str, gpd.GeoDataFrame] = {
                "all_raw": gdf,
                "flood_only": gdf.loc[cats == "flood"],
                "flood_and_stormwater": gdf.loc[
                    cats.isin(["flood", "drain_stormwater"])
                ],
            }
            src_out: dict[str, Any] = {"category_counts": cat_counts}
            for sub_name, sub_gdf in subsets.items():
                pts_xy = (
                    np.column_stack(
                        [sub_gdf.geometry.x.to_numpy(), sub_gdf.geometry.y.to_numpy()]
                    )
                    if not sub_gdf.empty
                    else np.empty((0, 2), dtype=np.float64)
                )
                sub_res: dict[str, Any] = {}
                for scen_id, d_arr in all_depth_by_scen.items():
                    entry: dict[str, Any] = {
                        "valid_land_controls": score_civic_311_reports(
                            depth_m=d_arr,
                            valid_land_mask=valid_land_mask,
                            transform=dst_transform,
                            points_utm_xy=pts_xy,
                            nodata_value=nodata_value,
                        )
                    }
                    if row_control_mask is not None:
                        entry["row_controls"] = score_civic_311_reports(
                            depth_m=d_arr,
                            valid_land_mask=valid_land_mask,
                            transform=dst_transform,
                            points_utm_xy=pts_xy,
                            nodata_value=nodata_value,
                            control_mask=row_control_mask,
                        )
                    # Also report storm-window filtered counts/scores for AR hindcasts
                    if scen_id in ar_window_map:
                        t_start, t_end = ar_window_map[scen_id]
                        sw_gdf = filter_civic_311_storm_window(sub_gdf, t_start, t_end)
                        sw_xy = (
                            np.column_stack(
                                [
                                    sw_gdf.geometry.x.to_numpy(),
                                    sw_gdf.geometry.y.to_numpy(),
                                ]
                            )
                            if not sw_gdf.empty
                            else np.empty((0, 2), dtype=np.float64)
                        )
                        entry["storm_window_row_controls"] = score_civic_311_reports(
                            depth_m=d_arr,
                            valid_land_mask=valid_land_mask,
                            transform=dst_transform,
                            points_utm_xy=sw_xy,
                            nodata_value=nodata_value,
                            control_mask=row_control_mask,
                        )
                    sub_res[scen_id] = entry
                src_out[sub_name] = sub_res
            tier_d_civic[src_name] = src_out

    payload: dict[str, Any] = {
        "benchmark_version": benchmark_dir.name,
        "region_id": str(cfg["project"].get("region_id", "sfc_epa")),
        "model_label": label,
        "runs_dir": str(actual_runs_dir),
        "generated_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tier_b_fema_nfhl": tier_b_results,
        "tier_d_civic_311": tier_d_civic,
        "tier_e_nfip": tier_e_results,
        "ar_events": ar_events,
    }

    if output_json is not None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"[03_validate_sfc_epa] Wrote validation metrics -> {output_json}")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Validate sfc_epa SFINCS runs against benchmark/sfc_epa_v1."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--benchmark", type=Path, default=DEFAULT_BENCHMARK)
    parser.add_argument("--runs-dir", type=Path, default=None)
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument("--label", type=str, default="v0.8.0")
    parser.add_argument("--no-write-downscaled", action="store_true")
    args = parser.parse_args()
    validate_sfc_epa(
        config_path=args.config,
        benchmark_dir=args.benchmark,
        runs_dir=args.runs_dir,
        output_json=args.output_json,
        label=args.label,
        write_downscaled=not args.no_write_downscaled,
    )


if __name__ == "__main__":
    main()
