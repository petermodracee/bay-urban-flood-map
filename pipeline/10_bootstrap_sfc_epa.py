"""Reproducible spatial block bootstrap CIs for San Francisquito Creek / East Palo Alto (sfc_epa).

Computes paired 500 m spatial block bootstrap 95% confidence intervals (1,000 replicates,
seed = 42) comparing the adopted sfc_epa SFINCS configuration against the area-matched
bare-earth depression-filling null baseline across:
  - Tier B (FEMA NFHL 100-yr SFHA): CSI, chance-corrected ETS, HR, FAR on both
    100yr_slr0ft (compound) and 100yr_rain (rain + fluvial)
  - Tier D (Menlo Park SeeClickFix): flood-only and all-raw susceptibility sets with
    both Right-of-Way (RoW) and valid-land controls at 0 m, 25 m, and 50 m
  - Tier E (OpenFEMA NFIP tracts with valid land > 0, n = 42 of 46 intersecting):
    raw and valid-land-area-normalized Spearman rho, Kendall tau_b, and binary AUC
"""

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
import yaml
from scipy import stats

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "configs" / "sfc_epa.yml"
DEFAULT_BENCHMARK = REPO_ROOT / "benchmark" / "sfc_epa_v1"
DEFAULT_OUTPUT = (
    REPO_ROOT / "benchmark" / "sfc_epa_v1" / "scores" / "bootstrap_ci_v0.8.0.json"
)
DEFAULT_BLOCK_M = 500.0
DEFAULT_N_REPLICATES = 1000
DEFAULT_SEED = 42


def _load_module(script_name: str, mod_name: str) -> Any:
    script_path = Path(__file__).resolve().parent / script_name
    spec = importlib.util.spec_from_file_location(mod_name, script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def find_area_matched_threshold(
    null_depth_m: np.ndarray,
    valid_land_mask: np.ndarray,
    target_wet_pixels: int,
    nodata_value: float = -9999.0,
) -> float:
    """Return the depth threshold on null_depth_m whose wet pixel count matches target_wet_pixels."""
    clean = np.where(
        valid_land_mask
        & np.isfinite(null_depth_m)
        & (null_depth_m != nodata_value)
        & (null_depth_m > 0.0),
        null_depth_m,
        0.0,
    )
    pos = clean[clean > 0.0]
    if target_wet_pixels <= 0 or pos.size == 0:
        return float("inf")
    if target_wet_pixels >= pos.size:
        return float(np.min(pos))
    # k-th largest value
    idx = pos.size - target_wet_pixels
    return float(np.partition(pos, idx)[idx])


def bootstrap_tier_b_paired(
    mod_mask: np.ndarray,
    null_mask: np.ndarray,
    ref_mask: np.ndarray,
    valid_land_mask: np.ndarray,
    transform: Any,
    block_size_m: float = DEFAULT_BLOCK_M,
    n_replicates: int = DEFAULT_N_REPLICATES,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Paired 500 m spatial block bootstrap for Tier B CSI, ETS, HR, FAR."""
    boot = _load_module("08_bootstrap_ci.py", "boot_ci_shared")
    val_sfc = _load_module("03_validate_sfc_epa.py", "val_sfc_shared")

    pixel_m = abs(float(transform.a))
    step_px = max(1, round(block_size_m / max(pixel_m, 1e-6)))
    h, w = valid_land_mask.shape

    # Accumulate per-block contingency counts (H, M, FA, CN) for model and null
    m_h, m_m, m_fa, m_cn = [], [], [], []
    n_h, n_m, n_fa, n_cn = [], [], [], []
    for r0 in range(0, h, step_px):
        r1 = min(h, r0 + step_px)
        for c0 in range(0, w, step_px):
            c1 = min(w, c0 + step_px)
            vl = valid_land_mask[r0:r1, c0:c1]
            if not np.any(vl):
                continue
            ref = ref_mask[r0:r1, c0:c1] & vl
            mm = mod_mask[r0:r1, c0:c1] & vl
            nm = null_mask[r0:r1, c0:c1] & vl
            vl_n = int(np.count_nonzero(vl))

            h1 = int(np.count_nonzero(mm & ref))
            mi1 = int(np.count_nonzero((~mm) & ref))
            fa1 = int(np.count_nonzero(mm & (~ref)))
            cn1 = max(0, vl_n - h1 - mi1 - fa1)
            m_h.append(h1)
            m_m.append(mi1)
            m_fa.append(fa1)
            m_cn.append(cn1)

            h2 = int(np.count_nonzero(nm & ref))
            mi2 = int(np.count_nonzero((~nm) & ref))
            fa2 = int(np.count_nonzero(nm & (~ref)))
            cn2 = max(0, vl_n - h2 - mi2 - fa2)
            n_h.append(h2)
            n_m.append(mi2)
            n_fa.append(fa2)
            n_cn.append(cn2)

    m_h_a = np.asarray(m_h, dtype=np.int64)
    m_m_a = np.asarray(m_m, dtype=np.int64)
    m_fa_a = np.asarray(m_fa, dtype=np.int64)
    m_cn_a = np.asarray(m_cn, dtype=np.int64)
    n_h_a = np.asarray(n_h, dtype=np.int64)
    n_m_a = np.asarray(n_m, dtype=np.int64)
    n_fa_a = np.asarray(n_fa, dtype=np.int64)
    n_cn_a = np.asarray(n_cn, dtype=np.int64)
    n_blocks = int(m_h_a.size)

    def _metrics(
        hi: int, mi: int, fa: int, cn: int
    ) -> tuple[float, float, float, float]:
        csi = hi / (hi + mi + fa) if (hi + mi + fa) > 0 else 0.0
        hr = hi / (hi + mi) if (hi + mi) > 0 else 0.0
        far = fa / (hi + fa) if (hi + fa) > 0 else 0.0
        ets = val_sfc.compute_equitable_threat_score(hi, mi, fa, cn)
        return csi, ets, hr, far

    m0 = _metrics(
        int(m_h_a.sum()), int(m_m_a.sum()), int(m_fa_a.sum()), int(m_cn_a.sum())
    )
    n0 = _metrics(
        int(n_h_a.sum()), int(n_m_a.sum()), int(n_fa_a.sum()), int(n_cn_a.sum())
    )

    rng = np.random.default_rng(seed)
    draws = rng.integers(0, n_blocks, size=(n_replicates, n_blocks))

    s_mod = {
        k: np.empty(n_replicates, dtype=float) for k in ("csi", "ets", "hr", "far")
    }
    s_nul = {
        k: np.empty(n_replicates, dtype=float) for k in ("csi", "ets", "hr", "far")
    }
    for b in range(n_replicates):
        idx = draws[b]
        c1, e1, h1, f1 = _metrics(
            int(m_h_a[idx].sum()),
            int(m_m_a[idx].sum()),
            int(m_fa_a[idx].sum()),
            int(m_cn_a[idx].sum()),
        )
        c2, e2, h2, f2 = _metrics(
            int(n_h_a[idx].sum()),
            int(n_m_a[idx].sum()),
            int(n_fa_a[idx].sum()),
            int(n_cn_a[idx].sum()),
        )
        s_mod["csi"][b], s_mod["ets"][b], s_mod["hr"][b], s_mod["far"][b] = (
            c1,
            e1,
            h1,
            f1,
        )
        s_nul["csi"][b], s_nul["ets"][b], s_nul["hr"][b], s_nul["far"][b] = (
            c2,
            e2,
            h2,
            f2,
        )

    keys = ("csi", "ets", "hr", "far")
    return {
        "n_blocks": n_blocks,
        "sfincs": {
            k: boot.summarize_bootstrap_samples(m0[i], s_mod[k], decimals=4)
            for i, k in enumerate(keys)
        },
        "null_bare_area_matched": {
            k: boot.summarize_bootstrap_samples(n0[i], s_nul[k], decimals=4)
            for i, k in enumerate(keys)
        },
        "paired_delta": {
            "sign_convention": "sfincs minus null_bare_area_matched",
            **{
                k: boot.summarize_bootstrap_samples(
                    m0[i] - n0[i], s_mod[k] - s_nul[k], decimals=4, check_zero=True
                )
                for i, k in enumerate(keys)
            },
        },
    }


def bootstrap_tier_e_nfip_paired(
    mod_area_m2: np.ndarray,
    null_area_m2: np.ndarray,
    claims: np.ndarray,
    tract_valid_land_m2: np.ndarray,
    n_replicates: int = DEFAULT_N_REPLICATES,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Paired tract-level bootstrap for raw and valid-land-normalized NFIP correlations."""
    boot = _load_module("08_bootstrap_ci.py", "boot_ci_shared")
    ok = tract_valid_land_m2 > 0.0
    m_raw = mod_area_m2[ok].astype(float)
    n_raw = null_area_m2[ok].astype(float)
    c_raw = claims[ok].astype(float)
    vl = tract_valid_land_m2[ok].astype(float)
    m_norm = m_raw / vl
    n_norm = n_raw / vl
    c_norm = c_raw / (vl / 1e6)
    n_tr = int(m_raw.size)

    def _stats(
        x: np.ndarray, y: np.ndarray, c_bin: np.ndarray
    ) -> tuple[float, float, float]:
        rho = (
            float(stats.spearmanr(x, y).statistic)
            if np.std(x) > 0 and np.std(y) > 0
            else float("nan")
        )
        tau = (
            float(stats.kendalltau(x, y, variant="b").statistic)
            if np.std(x) > 0 and np.std(y) > 0
            else float("nan")
        )
        pos = x[c_bin >= 1]
        neg = x[c_bin == 0]
        if pos.size > 0 and neg.size > 0:
            u, _ = stats.mannwhitneyu(pos, neg, alternative="two-sided")
            auc = float(u / (pos.size * neg.size))
        else:
            auc = float("nan")
        return rho, tau, auc

    rng = np.random.default_rng(seed)
    draws = rng.integers(0, n_tr, size=(n_replicates, n_tr))

    out: dict[str, Any] = {"n_tracts": n_tr}
    for label, xm, xn, y in [
        ("raw", m_raw, n_raw, c_raw),
        ("normalized_by_valid_land_area", m_norm, n_norm, c_norm),
    ]:
        p_m = _stats(xm, y, c_raw)
        p_n = _stats(xn, y, c_raw)
        sm = {k: np.empty(n_replicates, dtype=float) for k in ("rho", "tau_b", "auc")}
        sn = {k: np.empty(n_replicates, dtype=float) for k in ("rho", "tau_b", "auc")}
        for b in range(n_replicates):
            idx = draws[b]
            r1, t1, a1 = _stats(xm[idx], y[idx], c_raw[idx])
            r2, t2, a2 = _stats(xn[idx], y[idx], c_raw[idx])
            sm["rho"][b], sm["tau_b"][b], sm["auc"][b] = r1, t1, a1
            sn["rho"][b], sn["tau_b"][b], sn["auc"][b] = r2, t2, a2
        keys = ("rho", "tau_b", "auc")
        out[label] = {
            "sfincs": {
                k: boot.summarize_bootstrap_samples(
                    p_m[i] if math.isfinite(p_m[i]) else None, sm[k], decimals=4
                )
                for i, k in enumerate(keys)
            },
            "null_bare": {
                k: boot.summarize_bootstrap_samples(
                    p_n[i] if math.isfinite(p_n[i]) else None, sn[k], decimals=4
                )
                for i, k in enumerate(keys)
            },
            "paired_delta": {
                "sign_convention": "sfincs minus null_bare",
                **{
                    k: boot.summarize_bootstrap_samples(
                        (p_m[i] - p_n[i])
                        if math.isfinite(p_m[i]) and math.isfinite(p_n[i])
                        else None,
                        sm[k] - sn[k],
                        decimals=4,
                        check_zero=True,
                    )
                    for i, k in enumerate(keys)
                },
            },
        }
    return out


def run_sfc_epa_bootstrap(
    config_path: Path = DEFAULT_CONFIG,
    benchmark_dir: Path = DEFAULT_BENCHMARK,
    output_json: Path = DEFAULT_OUTPUT,
    n_replicates: int = DEFAULT_N_REPLICATES,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Run all sfc_epa paired spatial block bootstraps and save JSON."""
    val_sf = _load_module("03_validate_sf.py", "val_sf_shared")
    val_sfc = _load_module("03_validate_sfc_epa.py", "val_sfc_shared")
    boot = _load_module("08_bootstrap_ci.py", "boot_ci_shared")

    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    project_crs = str(cfg["project"]["crs"])
    nodata = float(cfg["terrain_prep"]["nodata_value"])
    processed_dir = REPO_ROOT / cfg["paths"]["processed_dir"]

    dem_path = REPO_ROOT / cfg["terrain_prep"]["hydro_dem_file"]
    with rasterio.open(dem_path) as src:
        dem_shape = (src.height, src.width)
        transform = src.transform
    cell_area_m2 = abs(float(transform.a) * float(transform.e))
    valid_land = val_sf.load_benchmark_valid_land_mask(
        benchmark_dir, project_crs, dem_shape
    )

    null_path = processed_dir / "null_fillsink_bare_depth_2m.tif"
    with rasterio.open(null_path) as nsrc:
        null_depth = nsrc.read(1).astype(np.float32)

    fema_gdf = gpd.read_file(
        benchmark_dir / "tier_b_fema" / "fema_nfhl_sfha.gpkg"
    ).to_crs(project_crs)
    fema_mask = val_sf.rasterize_benchmark_polygons(fema_gdf, dem_shape, transform)

    # --- Tier B (FEMA SFHA) ---
    tier_b_out: dict[str, Any] = {}
    depth_cache: dict[str, np.ndarray] = {}
    for scen_id in ("sfc_epa_100yr_slr0ft", "sfc_epa_100yr_rain"):
        tif = processed_dir / f"{scen_id}_depth_2m.tif"
        if not tif.exists():
            continue
        with rasterio.open(tif) as dsrc:
            d_m = dsrc.read(1).astype(np.float32)
        depth_cache[scen_id] = d_m
        mod_raw = valid_land & np.isfinite(d_m) & (d_m != nodata) & (d_m >= 0.1524)
        thr_raw = find_area_matched_threshold(
            null_depth, valid_land, int(np.count_nonzero(mod_raw)), nodata
        )
        null_raw = (
            valid_land
            & np.isfinite(null_depth)
            & (null_depth != nodata)
            & (null_depth >= thr_raw)
        )

        mod_filt = val_sf.filter_deep_and_contiguous_mask(
            d_m, valid_land, cell_area_m2, 0.1524, val_sfc.HALF_BLOCK_AREA_M2
        )
        thr_filt = find_area_matched_threshold(
            null_depth, valid_land, int(np.count_nonzero(mod_filt)), nodata
        )
        null_filt = (
            valid_land
            & np.isfinite(null_depth)
            & (null_depth != nodata)
            & (null_depth >= thr_filt)
        )

        tier_b_out[scen_id] = {
            "raw_0p1524m": {
                "null_area_matched_threshold_m": round(thr_raw, 4)
                if math.isfinite(thr_raw)
                else None,
                **bootstrap_tier_b_paired(
                    mod_raw,
                    null_raw,
                    fema_mask,
                    valid_land,
                    transform,
                    DEFAULT_BLOCK_M,
                    n_replicates,
                    seed,
                ),
            },
            "deep_and_contiguous_5574m2": {
                "null_area_matched_threshold_m": round(thr_filt, 4)
                if math.isfinite(thr_filt)
                else None,
                **bootstrap_tier_b_paired(
                    mod_filt,
                    null_filt,
                    fema_mask,
                    valid_land,
                    transform,
                    DEFAULT_BLOCK_M,
                    n_replicates,
                    seed,
                ),
            },
        }

    # --- Tier E (NFIP 46 tracts) ---
    tracts_utm = gpd.read_file(
        benchmark_dir / "tier_e_nfip" / "nfip_claims_tracts.gpkg"
    ).to_crs(project_crs)
    tract_vl_m2 = np.zeros(len(tracts_utm), dtype=np.float64)
    for t_i, geom in enumerate(tracts_utm.geometry):
        if geom is None or geom.is_empty:
            continue
        t_mask = val_sf.rasterize_benchmark_polygons(
            gpd.GeoDataFrame(geometry=[geom], crs=project_crs), dem_shape, transform
        )
        tract_vl_m2[t_i] = float(np.count_nonzero(t_mask & valid_land)) * cell_area_m2

    null_df = val_sf.compute_tract_building_exposure(
        tracts_gdf_utm=tracts_utm,
        buildings_gdf_utm=None,
        modeled_depth_m=null_depth,
        valid_land_mask=valid_land,
        transform=transform,
        depth_threshold_m=0.05,
        nodata_value=nodata,
    )
    null_areas = null_df["flooded_land_area_m2"].to_numpy(dtype=np.float64)
    claims = null_df["claim_count"].to_numpy(dtype=np.float64)

    tier_e_out: dict[str, Any] = {}
    for scen_id, d_m in depth_cache.items():
        mod_df = val_sf.compute_tract_building_exposure(
            tracts_gdf_utm=tracts_utm,
            buildings_gdf_utm=None,
            modeled_depth_m=d_m,
            valid_land_mask=valid_land,
            transform=transform,
            depth_threshold_m=0.05,
            nodata_value=nodata,
        )
        tier_e_out[scen_id] = bootstrap_tier_e_nfip_paired(
            mod_area_m2=mod_df["flooded_land_area_m2"].to_numpy(dtype=np.float64),
            null_area_m2=null_areas,
            claims=claims,
            tract_valid_land_m2=tract_vl_m2,
            n_replicates=n_replicates,
            seed=seed,
        )

    # --- Tier D (Menlo Park SeeClickFix) ---
    tier_d_out: dict[str, Any] = {}
    civic_gdfs = val_sfc._load_civic_311_points_utm(cfg, project_crs)
    row_mask: np.ndarray | None = None
    roads_src = cfg["domain"].get("roads_rail_source")
    if roads_src and (REPO_ROOT / str(roads_src)).exists():
        roads_gdf = gpd.read_file(REPO_ROOT / str(roads_src)).to_crs(project_crs)
        if not roads_gdf.empty:
            row_mask = val_sf.rasterize_benchmark_polygons(
                gpd.GeoDataFrame(
                    geometry=roads_gdf.geometry.buffer(15.0), crs=project_crs
                ),
                dem_shape,
                transform,
            )

    if "seeclickfix" in civic_gdfs and "sfc_epa_100yr_slr0ft" in depth_cache:
        scf = civic_gdfs["seeclickfix"]
        cats = scf["summary"].map(val_sfc.classify_civic_311_summary)
        subsets = {
            "flood_only": scf.loc[cats == "flood"],
            "all_raw": scf,
        }
        pixel_m = abs(float(transform.a))
        d_mod = np.where(
            np.isfinite(depth_cache["sfc_epa_100yr_slr0ft"])
            & (depth_cache["sfc_epa_100yr_slr0ft"] != nodata)
            & (depth_cache["sfc_epa_100yr_slr0ft"] > 0.0),
            depth_cache["sfc_epa_100yr_slr0ft"],
            0.0,
        )
        d_nul = np.where(
            np.isfinite(null_depth) & (null_depth != nodata) & (null_depth > 0.0),
            null_depth,
            0.0,
        )

        def _sample_disk_max(
            arr: np.ndarray, rr: np.ndarray, cc: np.ndarray, rad_m: float
        ) -> np.ndarray:
            if rad_m <= 0.0:
                return arr[rr, cc].astype(np.float64)
            rad_px = max(1, round(rad_m / max(pixel_m, 1e-6)))
            yy, xx = np.ogrid[-rad_px : rad_px + 1, -rad_px : rad_px + 1]
            dr_off, dc_off = np.where((yy * yy + xx * xx) <= (rad_px * rad_px))
            dr_off = dr_off - rad_px
            dc_off = dc_off - rad_px
            hh, ww = arr.shape
            out = np.zeros(rr.size, dtype=np.float64)
            for i, (r0, c0) in enumerate(zip(rr.tolist(), cc.tolist(), strict=True)):
                rs = r0 + dr_off
                cs = c0 + dc_off
                ok = (rs >= 0) & (rs < hh) & (cs >= 0) & (cs < ww)
                if np.any(ok):
                    out[i] = float(np.max(arr[rs[ok], cs[ok]]))
            return out

        h, w = valid_land.shape
        for sub_name, sub_gdf in subsets.items():
            pts_r, pts_c, pts_x, pts_y = [], [], [], []
            for x_v, y_v in zip(sub_gdf.geometry.x, sub_gdf.geometry.y, strict=True):
                ri, ci = rasterio.transform.rowcol(transform, float(x_v), float(y_v))
                if 0 <= ri < h and 0 <= ci < w and valid_land[ri, ci]:
                    pts_r.append(int(ri))
                    pts_c.append(int(ci))
                    pts_x.append(float(x_v))
                    pts_y.append(float(y_v))
            if not pts_r:
                continue
            pr = np.asarray(pts_r, dtype=np.int64)
            pc = np.asarray(pts_c, dtype=np.int64)
            px = np.asarray(pts_x, dtype=np.float64)
            py = np.asarray(pts_y, dtype=np.float64)
            xmin, xmax = float(px.min()) - 200.0, float(px.max()) + 200.0
            ymin, ymax = float(py.min()) - 200.0, float(py.max()) + 200.0

            sub_out: dict[str, Any] = {
                "n_audited": len(sub_gdf),
                "n_scored_valid_land": int(pr.size),
            }
            for ctrl_label, cmask in [
                ("valid_land_controls", valid_land),
                (
                    "row_controls",
                    valid_land & row_mask if row_mask is not None else None,
                ),
            ]:
                if cmask is None:
                    continue
                ra, ca = np.where(cmask)
                cxa, cya = rasterio.transform.xy(transform, ra, ca)
                cxa = np.asarray(cxa, dtype=np.float64)
                cya = np.asarray(cya, dtype=np.float64)
                in_fp = (cxa >= xmin) & (cxa <= xmax) & (cya >= ymin) & (cya <= ymax)
                cand = np.where(in_fp)[0]
                rng_c = np.random.default_rng(seed)
                chosen = rng_c.choice(cand, size=min(2000, cand.size), replace=False)
                cr, cc = ra[chosen], ca[chosen]
                cx, cy = cxa[chosen], cya[chosen]

                ev = {
                    "id": f"seeclickfix_{sub_name}",
                    "xs_pts": px,
                    "ys_pts": py,
                    "xs_ctrl": cx,
                    "ys_ctrl": cy,
                    "arm_a_pts": {
                        r: _sample_disk_max(d_mod, pr, pc, r) for r in (0.0, 25.0, 50.0)
                    },
                    "arm_a_ctrl": {
                        r: _sample_disk_max(d_mod, cr, cc, r) for r in (0.0, 25.0, 50.0)
                    },
                    "arm_b_pts": {
                        r: _sample_disk_max(d_nul, pr, pc, r) for r in (0.0, 25.0, 50.0)
                    },
                    "arm_b_ctrl": {
                        r: _sample_disk_max(d_nul, cr, cc, r) for r in (0.0, 25.0, 50.0)
                    },
                }
                sub_out[ctrl_label] = boot.bootstrap_point_ensemble(
                    [ev],
                    radii_m=(0.0, 25.0, 50.0),
                    block_size_m=DEFAULT_BLOCK_M,
                    n_replicates=n_replicates,
                    seed=seed,
                    arm_a_key="sfincs_100yr_slr0ft",
                    arm_b_key="null_fillsink_bare",
                )["pooled"]
            tier_d_out[sub_name] = sub_out

    payload: dict[str, Any] = {
        "benchmark_version": benchmark_dir.name,
        "region_id": str(cfg["project"].get("region_id", "sfc_epa")),
        "generated_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "block_size_m": DEFAULT_BLOCK_M,
        "n_replicates": n_replicates,
        "seed": seed,
        "tier_b_fema_nfhl": tier_b_out,
        "tier_d_seeclickfix": tier_d_out,
        "tier_e_nfip": tier_e_out,
    }
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"[10_bootstrap_sfc_epa] Wrote bootstrap CIs -> {output_json}")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compute reproducible paired spatial block bootstrap CIs for sfc_epa."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--benchmark", type=Path, default=DEFAULT_BENCHMARK)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--n-replicates", type=int, default=DEFAULT_N_REPLICATES)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()
    run_sfc_epa_bootstrap(
        config_path=args.config,
        benchmark_dir=args.benchmark,
        output_json=args.output_json,
        n_replicates=args.n_replicates,
        seed=args.seed,
    )


if __name__ == "__main__":
    main()
