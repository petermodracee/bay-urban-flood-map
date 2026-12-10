"""Test combined SFINCS + bare-earth terrain ranking on benchmark/sf_v1 (Issue #95).

Pre-registers three percentile-rank / gating combinations (plus reverse-gate
sensitivity) from cached v0.7.0 SFINCS depth rasters and the bare-earth
Wang & Liu (2006) depression-depth null raster:

- ``max_rank``: ``max(rank_sfincs, rank_null)``
- ``mean_rank``: ``0.5 * (rank_sfincs + rank_null)``
- ``gated``: bare-earth depression depth where SFINCS depth >= 0.05 m, else 0
- ``reverse_gated`` (sensitivity): SFINCS depth where bare-earth >= 0.05 m, else 0

Scores each variant across Tiers B (area-matched to SFINCS ``100yr_rain`` >= 0.1524 m,
raw + filtered), C, D (0/25/50 m, RoW + valid-land controls), and E (raw +
normalized + partial Spearman), computes paired 1,000-replicate block bootstrap
95% CIs (``seed=42``) against both SFINCS and bare-earth, evaluates the #95
decision rule, and writes ``benchmark/sf_v1/scores/combined_rank_v0.7.1.json``.

Usage:
    conda run -n bay-urban-flood-map python pipeline/09_combined_ranking.py
"""

from __future__ import annotations

import argparse
import gc
import importlib.util
import json
import math
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
import yaml
from rasterio.transform import from_origin
from scipy import stats

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "configs" / "sf_citywide.yml"
DEFAULT_BENCHMARK = REPO_ROOT / "benchmark" / "sf_v1"
DEFAULT_NULL_BARE_TIF = (
    REPO_ROOT / "data" / "processed" / "sf_citywide" / "null_fillsink_bare_depth_2m.tif"
)
DEFAULT_OUTPUT_JSON = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "combined_rank_v0.7.1.json"
)

DEFAULT_SEED = 42
DEFAULT_N_REPLICATES = 1000
DEFAULT_POINT_BLOCK_M = 500.0
DEFAULT_TIER_B_TILE_M = 1000.0
HALF_BLOCK_AREA_M2 = 5574.0
DEFAULT_NODATA = -9999.0
DEFAULT_GATE_THRESHOLD_M = 0.05
VARIANTS = ("max_rank", "mean_rank", "gated", "reverse_gated")


def _load_module(script_name: str, module_name: str) -> Any:
    """Load a sibling pipeline script without duplicating logic."""
    script_path = Path(__file__).resolve().parent / script_name
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {script_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def compute_valid_land_percentile_rank(
    arr: np.ndarray,
    valid_land_mask: np.ndarray,
    *,
    nodata_value: float = DEFAULT_NODATA,
) -> np.ndarray:
    """Compute zero-preserving empirical percentile ranks in [0, 1] over valid land.

    Dry valid-land cells (``arr <= 0``) map to ``0.0`` so dry cells in one
    layer never mask wet cells in the other under ``max_rank``. Positive cells
    map monotonically to ``(0, 1]`` using average midranks for ties:
    ``(n_zero + rank_pos - 0.5) / n_valid``. Cells outside ``valid_land_mask``
    or with invalid/NoData values receive ``nodata_value``.
    """
    arr_f32 = np.asarray(arr, dtype=np.float32)
    valid_mask = np.asarray(valid_land_mask, dtype=bool)
    if arr_f32.shape != valid_mask.shape:
        raise ValueError(
            f"Array shape {arr_f32.shape} != valid_land_mask shape {valid_mask.shape}"
        )

    valid = valid_mask & np.isfinite(arr_f32) & (arr_f32 != nodata_value)
    out = np.full(arr_f32.shape, np.float32(nodata_value), dtype=np.float32)
    n_valid = int(np.sum(valid))
    if n_valid == 0:
        return out

    out[valid] = np.float32(0.0)
    pos = valid & (arr_f32 > np.float32(0.0))
    n_pos = int(np.sum(pos))
    if n_pos == 0:
        return out

    n_zero = n_valid - n_pos
    pos_ranks = stats.rankdata(arr_f32[pos], method="average")
    out[pos] = ((float(n_zero) + pos_ranks - 0.5) / float(n_valid)).astype(np.float32)
    return out


def _valid_pair_mask(
    a: np.ndarray,
    b: np.ndarray,
    valid_land_mask: np.ndarray,
    nodata_value: float,
) -> np.ndarray:
    valid = np.asarray(valid_land_mask, dtype=bool)
    if a.shape != valid.shape or b.shape != valid.shape:
        raise ValueError(
            f"Shape mismatch: a={a.shape}, b={b.shape}, mask={valid.shape}"
        )
    return (
        valid
        & np.isfinite(a)
        & (a != nodata_value)
        & np.isfinite(b)
        & (b != nodata_value)
    )


def combine_max_rank(
    rank_sfincs: np.ndarray,
    rank_null: np.ndarray,
    valid_land_mask: np.ndarray,
    *,
    nodata_value: float = DEFAULT_NODATA,
) -> np.ndarray:
    """Combine two rank rasters via elementwise maximum over valid land."""
    a = np.asarray(rank_sfincs, dtype=np.float32)
    b = np.asarray(rank_null, dtype=np.float32)
    keep = _valid_pair_mask(a, b, valid_land_mask, nodata_value)
    out = np.full(a.shape, np.float32(nodata_value), dtype=np.float32)
    out[keep] = np.maximum(a[keep], b[keep])
    return out


def combine_mean_rank(
    rank_sfincs: np.ndarray,
    rank_null: np.ndarray,
    valid_land_mask: np.ndarray,
    *,
    nodata_value: float = DEFAULT_NODATA,
) -> np.ndarray:
    """Combine two rank rasters via equal-weight arithmetic mean over valid land."""
    a = np.asarray(rank_sfincs, dtype=np.float32)
    b = np.asarray(rank_null, dtype=np.float32)
    keep = _valid_pair_mask(a, b, valid_land_mask, nodata_value)
    out = np.full(a.shape, np.float32(nodata_value), dtype=np.float32)
    out[keep] = np.float32(0.5) * (a[keep] + b[keep])
    return out


def combine_gated(
    primary_depth_m: np.ndarray,
    gate_depth_m: np.ndarray,
    valid_land_mask: np.ndarray,
    *,
    gate_threshold_m: float = DEFAULT_GATE_THRESHOLD_M,
    nodata_value: float = DEFAULT_NODATA,
) -> np.ndarray:
    """Gate primary depth by ``gate_depth_m >= gate_threshold_m`` over valid land."""
    prim = np.asarray(primary_depth_m, dtype=np.float32)
    gate = np.asarray(gate_depth_m, dtype=np.float32)
    keep = _valid_pair_mask(prim, gate, valid_land_mask, nodata_value)
    out = np.full(prim.shape, np.float32(nodata_value), dtype=np.float32)
    out[keep] = np.where(
        gate[keep] >= np.float32(gate_threshold_m),
        np.maximum(np.float32(0.0), prim[keep]),
        np.float32(0.0),
    )
    return out


def select_positive_area_matched_threshold(
    score_arr: np.ndarray,
    ref_depth_m: np.ndarray,
    valid_land_mask: np.ndarray,
    *,
    ref_threshold_m: float = 0.1524,
    cell_area_m2: float = 4.0,
    nodata_value: float = DEFAULT_NODATA,
    null_mod: Any | None = None,
) -> dict[str, Any]:
    """Select area-matched threshold, clamping away from zero if positives < target."""
    if null_mod is None:
        null_mod = _load_module("07_null_baseline.py", "null_baseline_mod")

    res = null_mod.select_area_matched_threshold_m(
        null_depth_m=score_arr,
        ref_depth_m=ref_depth_m,
        valid_land_mask=valid_land_mask,
        ref_threshold_m=ref_threshold_m,
        cell_area_m2=cell_area_m2,
        nodata_value=nodata_value,
    )
    thr = res.get("matched_threshold_m")
    if thr is None or float(thr) > 0.0:
        return res

    valid = (
        np.asarray(valid_land_mask, dtype=bool)
        & np.isfinite(score_arr)
        & (score_arr != nodata_value)
    )
    vals = np.asarray(score_arr, dtype=np.float32)[valid]
    pos_vals = vals[vals > 0.0]
    target_cells = int(res["target_cells"])
    if pos_vals.size == 0:
        pos_thr = 1e-9
    elif pos_vals.size >= target_cells > 0:
        idx = int(pos_vals.size) - target_cells
        pos_thr = float(np.partition(pos_vals, idx)[idx])
    else:
        pos_thr = float(np.min(pos_vals))

    pos_thr_rounded = round(pos_thr, 6)
    pos_thr_out = pos_thr_rounded if pos_thr_rounded > 0.0 else float(pos_thr)
    achieved_cells = int(np.sum(vals >= pos_thr_out))
    return {
        "matched_threshold_m": pos_thr_out,
        "ref_threshold_m": float(ref_threshold_m),
        "target_cells": target_cells,
        "achieved_cells": achieved_cells,
        "target_area_km2": float(res["target_area_km2"]),
        "achieved_area_km2": round(achieved_cells * cell_area_m2 / 1e6, 6),
    }


def evaluate_decision_rule(
    paired_vs_sfincs_tier_b_filt_csi: Mapping[str, Any],
    paired_vs_bare_tier_d_pooled_auc: Mapping[str, Any],
    paired_vs_bare_nov2024_auc: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply Issue #95 decision rule using paired 95% CIs.

    A combined ranking is recommended for the viewer only if its 95% paired CI
    is not significantly worse than SFINCS on Tier B filtered CSI (``ci_high >= 0``)
    AND not significantly worse than bare-earth on Tier D pooled 25 m RoW AUC
    (``ci_high >= 0``) AND not significantly worse than bare-earth on Nov 2024
    holdout 25 m RoW AUC (``ci_high >= 0``).
    """
    tb_hi = float(paired_vs_sfincs_tier_b_filt_csi["ci_high"])
    td_hi = float(paired_vs_bare_tier_d_pooled_auc["ci_high"])
    nov_hi = float(paired_vs_bare_nov2024_auc["ci_high"])

    ok_tb = tb_hi >= 0.0
    ok_td = td_hi >= 0.0
    ok_nov = nov_hi >= 0.0
    return {
        "not_worse_than_sfincs_tier_b_filtered_csi": ok_tb,
        "not_worse_than_bare_earth_tier_d_pooled_25m_row_auc": ok_td,
        "not_worse_than_bare_earth_nov2024_25m_row_auc": ok_nov,
        "recommended_for_viewer": bool(ok_tb and ok_td and ok_nov),
    }


def _bootstrap_point_ensemble_per_event_thr(
    events_data: Sequence[Mapping[str, Any]],
    boot_mod: Any,
    *,
    radii_m: Sequence[float] = (25.0,),
    block_size_m: float = DEFAULT_POINT_BLOCK_M,
    n_replicates: int = DEFAULT_N_REPLICATES,
    seed: int = DEFAULT_SEED,
    arm_a_key: str = "arm_a",
    arm_b_key: str = "arm_b",
) -> dict[str, Any]:
    """Paired spatial block bootstrap supporting per-event classification thresholds.

    Matches ``08_bootstrap_ci.bootstrap_point_ensemble`` block assignment and RNG
    draws identically, while allowing ``ev["arm_a_threshold"]`` and
    ``ev["arm_b_threshold"]`` to vary by event (needed for rank-based variants).
    """
    rng = np.random.default_rng(seed)
    radii = [float(r) for r in radii_m]
    if not events_data:
        raise ValueError("events_data must not be empty")

    def _empty_pool() -> dict[float, dict[str, np.ndarray]]:
        return {
            r: {
                "hits": np.zeros(n_replicates, dtype=float),
                "n_pts": np.zeros(n_replicates, dtype=float),
                "ctrl_weighted": np.zeros(n_replicates, dtype=float),
                "auc_weighted": np.zeros(n_replicates, dtype=float),
                "auc_weight_den": np.zeros(n_replicates, dtype=float),
            }
            for r in radii
        }

    pool_a = _empty_pool()
    pool_b = _empty_pool()
    pt_pool_a = {
        r: {"hits": 0, "n_pts": 0, "ctrl_w": 0.0, "auc_w": 0.0, "auc_den": 0}
        for r in radii
    }
    pt_pool_b = {
        r: {"hits": 0, "n_pts": 0, "ctrl_w": 0.0, "auc_w": 0.0, "auc_den": 0}
        for r in radii
    }
    events_out: list[dict[str, Any]] = []

    for ev in events_data:
        ev_id = str(ev["id"])
        thr_a = float(ev.get("arm_a_threshold", 0.05))
        thr_b = float(ev.get("arm_b_threshold", 0.05))

        rep_blocks = boot_mod.assign_spatial_blocks(
            ev["xs_pts"], ev["ys_pts"], block_size_m
        )
        ctrl_blocks = boot_mod.assign_spatial_blocks(
            ev["xs_ctrl"], ev["ys_ctrl"], block_size_m
        )
        n_rep_b = len(rep_blocks)
        n_ctrl_b = len(ctrl_blocks)

        rep_draws = rng.integers(0, n_rep_b, size=(n_replicates, n_rep_b))
        ctrl_draws = rng.integers(0, n_ctrl_b, size=(n_replicates, n_ctrl_b))

        rep_idx_list = [
            np.concatenate([rep_blocks[j] for j in rep_draws[b]])
            for b in range(n_replicates)
        ]
        ctrl_idx_list = [
            np.concatenate([ctrl_blocks[j] for j in ctrl_draws[b]])
            for b in range(n_replicates)
        ]

        ev_radii_out: dict[str, Any] = {}
        for r in radii:
            r_key = f"{r:g}m"
            a_pts = np.asarray(ev["arm_a_pts"][r], dtype=float)
            a_ctrl = np.asarray(ev["arm_a_ctrl"][r], dtype=float)
            b_pts = np.asarray(ev["arm_b_pts"][r], dtype=float)
            b_ctrl = np.asarray(ev["arm_b_ctrl"][r], dtype=float)

            h_a0, n_a0, cap_a0, ctrl_a0, lift_a0, auc_a0 = (
                boot_mod._compute_point_metrics_arrays(a_pts, a_ctrl, thr_a)
            )
            h_b0, n_b0, cap_b0, ctrl_b0, lift_b0, auc_b0 = (
                boot_mod._compute_point_metrics_arrays(b_pts, b_ctrl, thr_b)
            )
            pt_pool_a[r]["hits"] += h_a0
            pt_pool_a[r]["n_pts"] += n_a0
            pt_pool_a[r]["ctrl_w"] += ctrl_a0 * n_a0
            if math.isfinite(auc_a0):
                pt_pool_a[r]["auc_w"] += auc_a0 * n_a0
                pt_pool_a[r]["auc_den"] += n_a0

            pt_pool_b[r]["hits"] += h_b0
            pt_pool_b[r]["n_pts"] += n_b0
            pt_pool_b[r]["ctrl_w"] += ctrl_b0 * n_b0
            if math.isfinite(auc_b0):
                pt_pool_b[r]["auc_w"] += auc_b0 * n_b0
                pt_pool_b[r]["auc_den"] += n_b0

            cap_a = np.empty(n_replicates, dtype=float)
            ctrl_a = np.empty(n_replicates, dtype=float)
            lift_a = np.empty(n_replicates, dtype=float)
            auc_a = np.empty(n_replicates, dtype=float)
            cap_b = np.empty(n_replicates, dtype=float)
            ctrl_b = np.empty(n_replicates, dtype=float)
            lift_b = np.empty(n_replicates, dtype=float)
            auc_b = np.empty(n_replicates, dtype=float)

            for b in range(n_replicates):
                ri = rep_idx_list[b]
                ci = ctrl_idx_list[b]
                ha, na, ca, cta, la, aa = boot_mod._compute_point_metrics_arrays(
                    a_pts[ri], a_ctrl[ci], thr_a
                )
                hb, nb, cb, ctb, lb, ab = boot_mod._compute_point_metrics_arrays(
                    b_pts[ri], b_ctrl[ci], thr_b
                )
                cap_a[b], ctrl_a[b], lift_a[b], auc_a[b] = ca, cta, la, aa
                cap_b[b], ctrl_b[b], lift_b[b], auc_b[b] = cb, ctb, lb, ab

                pool_a[r]["hits"][b] += ha
                pool_a[r]["n_pts"][b] += na
                pool_a[r]["ctrl_weighted"][b] += cta * na
                if math.isfinite(aa):
                    pool_a[r]["auc_weighted"][b] += aa * na
                    pool_a[r]["auc_weight_den"][b] += na

                pool_b[r]["hits"][b] += hb
                pool_b[r]["n_pts"][b] += nb
                pool_b[r]["ctrl_weighted"][b] += ctb * nb
                if math.isfinite(ab):
                    pool_b[r]["auc_weighted"][b] += ab * nb
                    pool_b[r]["auc_weight_den"][b] += nb

            ev_radii_out[r_key] = {
                arm_a_key: {
                    "capture_rate": boot_mod.summarize_bootstrap_samples(
                        cap_a0, cap_a, decimals=4
                    ),
                    "control_rate": boot_mod.summarize_bootstrap_samples(
                        ctrl_a0, ctrl_a, decimals=4
                    ),
                    "lift": boot_mod.summarize_bootstrap_samples(
                        lift_a0, lift_a, decimals=3
                    ),
                    "roc_auc": boot_mod.summarize_bootstrap_samples(
                        auc_a0, auc_a, decimals=4
                    ),
                },
                arm_b_key: {
                    "capture_rate": boot_mod.summarize_bootstrap_samples(
                        cap_b0, cap_b, decimals=4
                    ),
                    "control_rate": boot_mod.summarize_bootstrap_samples(
                        ctrl_b0, ctrl_b, decimals=4
                    ),
                    "lift": boot_mod.summarize_bootstrap_samples(
                        lift_b0, lift_b, decimals=3
                    ),
                    "roc_auc": boot_mod.summarize_bootstrap_samples(
                        auc_b0, auc_b, decimals=4
                    ),
                },
                "paired_delta": {
                    "sign_convention": f"{arm_a_key} minus {arm_b_key}",
                    "lift": boot_mod.summarize_bootstrap_samples(
                        lift_a0 - lift_b0
                        if math.isfinite(lift_a0) and math.isfinite(lift_b0)
                        else None,
                        lift_a - lift_b,
                        decimals=3,
                        check_zero=True,
                    ),
                    "roc_auc": boot_mod.summarize_bootstrap_samples(
                        auc_a0 - auc_b0
                        if math.isfinite(auc_a0) and math.isfinite(auc_b0)
                        else None,
                        auc_a - auc_b,
                        decimals=4,
                        check_zero=True,
                    ),
                },
            }

        events_out.append(
            {
                "id": ev_id,
                "n_report_points": len(ev["xs_pts"]),
                "n_report_blocks": n_rep_b,
                "n_control_points": len(ev["xs_ctrl"]),
                "n_control_blocks": n_ctrl_b,
                "by_radius": ev_radii_out,
            }
        )

    pooled_out: dict[str, Any] = {}
    for r in radii:
        r_key = f"{r:g}m"

        def _finalize(
            pa: Mapping[str, np.ndarray], p0: Mapping[str, Any]
        ) -> tuple[
            tuple[float, float, float, float],
            tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
        ]:
            cap0 = (
                float(p0["hits"]) / float(p0["n_pts"])
                if p0["n_pts"] > 0
                else float("nan")
            )
            ctrl0 = (
                float(p0["ctrl_w"]) / float(p0["n_pts"])
                if p0["n_pts"] > 0
                else float("nan")
            )
            lift0 = cap0 / ctrl0 if ctrl0 > 0 else float("nan")
            auc0 = (
                float(p0["auc_w"]) / float(p0["auc_den"])
                if p0["auc_den"] > 0
                else float("nan")
            )
            with np.errstate(divide="ignore", invalid="ignore"):
                cap_s = np.where(pa["n_pts"] > 0, pa["hits"] / pa["n_pts"], np.nan)
                ctrl_s = np.where(
                    pa["n_pts"] > 0, pa["ctrl_weighted"] / pa["n_pts"], np.nan
                )
                lift_s = np.where(ctrl_s > 0, cap_s / ctrl_s, np.nan)
                auc_s = np.where(
                    pa["auc_weight_den"] > 0,
                    pa["auc_weighted"] / pa["auc_weight_den"],
                    np.nan,
                )
            return (cap0, ctrl0, lift0, auc0), (cap_s, ctrl_s, lift_s, auc_s)

        (cap_a0, ctrl_a0, lift_a0, auc_a0), (cap_as, ctrl_as, lift_as, auc_as) = (
            _finalize(pool_a[r], pt_pool_a[r])
        )
        (cap_b0, ctrl_b0, lift_b0, auc_b0), (cap_bs, ctrl_bs, lift_bs, auc_bs) = (
            _finalize(pool_b[r], pt_pool_b[r])
        )
        pooled_out[r_key] = {
            arm_a_key: {
                "capture_rate": boot_mod.summarize_bootstrap_samples(
                    cap_a0, cap_as, decimals=4
                ),
                "control_rate": boot_mod.summarize_bootstrap_samples(
                    ctrl_a0, ctrl_as, decimals=4
                ),
                "lift": boot_mod.summarize_bootstrap_samples(
                    lift_a0, lift_as, decimals=3
                ),
                "roc_auc": boot_mod.summarize_bootstrap_samples(
                    auc_a0, auc_as, decimals=4
                ),
            },
            arm_b_key: {
                "capture_rate": boot_mod.summarize_bootstrap_samples(
                    cap_b0, cap_bs, decimals=4
                ),
                "control_rate": boot_mod.summarize_bootstrap_samples(
                    ctrl_b0, ctrl_bs, decimals=4
                ),
                "lift": boot_mod.summarize_bootstrap_samples(
                    lift_b0, lift_bs, decimals=3
                ),
                "roc_auc": boot_mod.summarize_bootstrap_samples(
                    auc_b0, auc_bs, decimals=4
                ),
            },
            "paired_delta": {
                "sign_convention": f"{arm_a_key} minus {arm_b_key}",
                "lift": boot_mod.summarize_bootstrap_samples(
                    lift_a0 - lift_b0
                    if math.isfinite(lift_a0) and math.isfinite(lift_b0)
                    else None,
                    lift_as - lift_bs,
                    decimals=3,
                    check_zero=True,
                ),
                "roc_auc": boot_mod.summarize_bootstrap_samples(
                    auc_a0 - auc_b0
                    if math.isfinite(auc_a0) and math.isfinite(auc_b0)
                    else None,
                    auc_as - auc_bs,
                    decimals=4,
                    check_zero=True,
                ),
            },
        }

    return {
        "block_size_m": float(block_size_m),
        "n_replicates": int(n_replicates),
        "seed": int(seed),
        "events": events_out,
        "pooled": pooled_out,
    }


def _build_variant_raster(
    variant: str,
    sfincs_depth_m: np.ndarray,
    null_bare_depth_m: np.ndarray,
    rank_sfincs: np.ndarray,
    rank_null_bare: np.ndarray,
    valid_land_mask: np.ndarray,
    *,
    nodata_value: float = DEFAULT_NODATA,
) -> np.ndarray:
    if variant == "max_rank":
        return combine_max_rank(
            rank_sfincs, rank_null_bare, valid_land_mask, nodata_value=nodata_value
        )
    if variant == "mean_rank":
        return combine_mean_rank(
            rank_sfincs, rank_null_bare, valid_land_mask, nodata_value=nodata_value
        )
    if variant == "gated":
        return combine_gated(
            null_bare_depth_m,
            sfincs_depth_m,
            valid_land_mask,
            gate_threshold_m=DEFAULT_GATE_THRESHOLD_M,
            nodata_value=nodata_value,
        )
    if variant == "reverse_gated":
        return combine_gated(
            sfincs_depth_m,
            null_bare_depth_m,
            valid_land_mask,
            gate_threshold_m=DEFAULT_GATE_THRESHOLD_M,
            nodata_value=nodata_value,
        )
    raise ValueError(f"Unknown variant: {variant}")


def _normalize_primary_threshold_event(
    ev_res: dict[str, Any], primary_thr: float
) -> dict[str, Any]:
    """Attach a ``primary`` threshold key alias for uniform ensemble aggregation."""
    thr_key = f"{primary_thr:g}m"
    out = dict(ev_res)
    new_bufs: list[dict[str, Any]] = []
    for buf in ev_res["by_buffer"]:
        b_copy = dict(buf)
        thrs = dict(buf["thresholds"])
        if thr_key in thrs:
            thrs["primary"] = {
                **thrs[thr_key],
                "threshold_value": float(primary_thr),
            }
        b_copy["thresholds"] = thrs
        new_bufs.append(b_copy)
    out["by_buffer"] = new_bufs
    return out


def _aggregate_point_tier(
    events: list[dict[str, Any]],
    val_mod: Any,
    radii: tuple[float, ...],
) -> dict[str, Any]:
    """Aggregate per-event point metrics using the normalized ``primary`` threshold."""
    norm_events = [
        _normalize_primary_threshold_event(ev, float(ev["primary_threshold"]))
        for ev in events
    ]
    # Use a temporary copy whose thresholds only have "primary" so
    # aggregate_ensemble_311_metrics and compute_pooled_ensemble_point_metrics
    # align across per-event rank thresholds.
    prim_only_events = []
    for ev in norm_events:
        ev_c = dict(ev)
        ev_c["by_buffer"] = [
            {**b, "thresholds": {"primary": b["thresholds"]["primary"]}}
            for b in ev["by_buffer"]
        ]
        prim_only_events.append(ev_c)

    unweighted = val_mod.aggregate_ensemble_311_metrics(prim_only_events)[
        "ensemble_mean"
    ]

    total_pts = sum(int(ev["valid_land_points"]) for ev in prim_only_events)
    pooled_bufs: list[dict[str, Any]] = []
    for r_m in sorted(radii):
        w_auc_num = 0.0
        w_auc_den = 0
        tot_hits = 0
        tot_pts_thr = 0
        w_ctrl_num = 0.0
        for ev in prim_only_events:
            n_ev = int(ev["valid_land_points"])
            buf = next(
                b for b in ev["by_buffer"] if math.isclose(float(b["radius_m"]), r_m)
            )
            t_info = buf["thresholds"]["primary"]
            tot_hits += int(t_info["hit_count"])
            tot_pts_thr += n_ev
            w_ctrl_num += float(t_info["control_rate"]) * n_ev
            if buf.get("ar_roc_auc") is not None:
                w_auc_num += float(buf["ar_roc_auc"]) * n_ev
                w_auc_den += n_ev
        cap = tot_hits / tot_pts_thr if tot_pts_thr > 0 else 0.0
        ctrl = w_ctrl_num / tot_pts_thr if tot_pts_thr > 0 else 0.0
        lift = round(cap / ctrl, 3) if ctrl > 0.0 else None
        pooled_bufs.append(
            {
                "radius_m": r_m,
                "ar_roc_auc_weighted": (
                    round(w_auc_num / w_auc_den, 6) if w_auc_den > 0 else None
                ),
                "thresholds": {
                    "primary": {
                        "hit_count": int(tot_hits),
                        "total_points": int(tot_pts_thr),
                        "capture_rate": round(cap, 4),
                        "control_rate": round(ctrl, 4),
                        "lift": lift,
                    }
                },
            }
        )

    return {
        "events": events,
        "unweighted_mean": unweighted,
        "pooled": {"total_points": int(total_pts), "by_buffer": pooled_bufs},
    }


def run_combined_ranking(
    config_path: Path = DEFAULT_CONFIG,
    benchmark_dir: Path = DEFAULT_BENCHMARK,
    null_bare_tif: Path = DEFAULT_NULL_BARE_TIF,
    output_json: Path = DEFAULT_OUTPUT_JSON,
    *,
    n_replicates: int = DEFAULT_N_REPLICATES,
    seed: int = DEFAULT_SEED,
    point_block_m: float = DEFAULT_POINT_BLOCK_M,
    tier_b_tile_m: float = DEFAULT_TIER_B_TILE_M,
) -> dict[str, Any]:
    """Run Issue #95 combined SFINCS + bare-earth terrain ranking & bootstrap."""
    t0 = time.perf_counter()
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    val_mod = _load_module("03_validate_sf.py", "validate_sf_mod")
    null_mod = _load_module("07_null_baseline.py", "null_baseline_mod")
    boot_mod = _load_module("08_bootstrap_ci.py", "bootstrap_ci_mod")

    project_crs = str(cfg["project"]["crs"])
    processed_dir = REPO_ROOT / cfg["paths"]["processed_dir"]
    runs_dir = REPO_ROOT / cfg["paths"]["runs_dir"]
    dem_path = processed_dir / f"{cfg['project']['name']}_hydro_dem_2m.tif"

    src_transform = from_origin(
        float(cfg["domain"]["bbox_epsg26910"][0]),
        float(cfg["domain"]["bbox_epsg26910"][3]),
        float(cfg["domain"]["grid_resolution_m"]),
        float(cfg["domain"]["grid_resolution_m"]),
    )

    with rasterio.open(dem_path) as src:
        val_mod.assert_crs_equals(src.crs, project_crs, str(dem_path))
        dem_m = src.read(1)
        dst_transform = src.transform
        dem_nodata = float(src.nodata) if src.nodata is not None else DEFAULT_NODATA

    land_valid_mask = val_mod.load_benchmark_valid_land_mask(
        benchmark_dir, project_crs, dem_m.shape
    )
    cell_size_m = abs(float(dst_transform.a))
    cell_area_m2 = abs(float(dst_transform.a) * float(dst_transform.e))

    with rasterio.open(null_bare_tif) as src:
        val_mod.assert_crs_equals(src.crs, project_crs, str(null_bare_tif))
        null_bare_depth_m = src.read(1)
        null_bare_nodata = (
            float(src.nodata) if src.nodata is not None else DEFAULT_NODATA
        )

    rank_null_bare = compute_valid_land_percentile_rank(
        null_bare_depth_m, land_valid_mask, nodata_value=null_bare_nodata
    )

    # ------------------------------------------------------------------
    # 1. Tier B (SFPUC 100-yr)
    # ------------------------------------------------------------------
    t_tb = time.perf_counter()
    rain100_depth_m = boot_mod._load_scenario_depth(
        "sf_citywide_100yr_rain",
        processed_dir,
        runs_dir,
        src_transform,
        project_crs,
        dem_m,
        dst_transform,
        dem_nodata,
        val_mod,
    )
    rank_rain100 = compute_valid_land_percentile_rank(
        rain100_depth_m, land_valid_mask, nodata_value=dem_nodata
    )

    sfpuc_gdf = gpd.read_file(
        benchmark_dir / "tier_b_sfpuc" / "sfpuc_100yr_flood_risk.gpkg"
    ).to_crs(project_crs)
    sfpuc_mask = val_mod.rasterize_benchmark_polygons(
        sfpuc_gdf, dem_m.shape, dst_transform
    )

    tile_px = max(1, round(tier_b_tile_m / cell_size_m))
    tile_grid, n_tiles = boot_mod.build_tier_b_tile_index(land_valid_mask, tile_px)
    rng_tb = np.random.default_rng(seed)
    tile_draws = rng_tb.integers(0, n_tiles, size=(n_replicates, n_tiles))
    tile_weights = np.zeros((n_replicates, n_tiles), dtype=np.float64)
    for b in range(n_replicates):
        tile_weights[b] = np.bincount(tile_draws[b], minlength=n_tiles)

    def _score_tb_arm(
        arr: np.ndarray, thr: float, arm_nodata: float
    ) -> tuple[
        dict[str, Any], dict[str, dict[str, float]], dict[str, dict[str, np.ndarray]]
    ]:
        raw_m = (arr != arm_nodata) & np.isfinite(arr) & (arr >= thr)
        filt_m = val_mod.filter_deep_and_contiguous_mask(
            arr, land_valid_mask, cell_area_m2, thr, HALF_BLOCK_AREA_M2
        )
        raw_full = val_mod.compute_flood_metrics(arr, sfpuc_mask, land_valid_mask, thr)
        filt_full = val_mod.compute_flood_metrics_from_mask(
            filt_m, sfpuc_mask, land_valid_mask
        )
        tp_r, fp_r, fn_r = boot_mod.compute_tile_contingency(
            raw_m, sfpuc_mask, tile_grid, n_tiles
        )
        tp_f, fp_f, fn_f = boot_mod.compute_tile_contingency(
            filt_m, sfpuc_mask, tile_grid, n_tiles
        )
        p_raw, s_raw = boot_mod.bootstrap_tier_b_contingency(
            tile_weights, tp_r, fp_r, fn_r
        )
        p_flt, s_flt = boot_mod.bootstrap_tier_b_contingency(
            tile_weights, tp_f, fp_f, fn_f
        )
        summary = {
            "depth_or_score_threshold": round(float(thr), 6),
            "raw_full": raw_full,
            "deep_and_contiguous_5574m2_full": filt_full,
            "raw": {
                k: boot_mod.summarize_bootstrap_samples(p_raw[k], s_raw[k], decimals=4)
                for k in ("hit_rate", "false_alarm_ratio", "csi")
            },
            "deep_and_contiguous_5574m2": {
                k: boot_mod.summarize_bootstrap_samples(p_flt[k], s_flt[k], decimals=4)
                for k in ("hit_rate", "false_alarm_ratio", "csi")
            },
        }
        return (
            summary,
            {"raw": p_raw, "filtered": p_flt},
            {"raw": s_raw, "filtered": s_flt},
        )

    bare_area_match = select_positive_area_matched_threshold(
        null_bare_depth_m,
        rain100_depth_m,
        land_valid_mask,
        ref_threshold_m=0.1524,
        cell_area_m2=cell_area_m2,
        nodata_value=null_bare_nodata,
        null_mod=null_mod,
    )
    bare_thr = float(bare_area_match["matched_threshold_m"])

    tb_pts: dict[str, dict[str, dict[str, float]]] = {}
    tb_samps: dict[str, dict[str, dict[str, np.ndarray]]] = {}
    tb_arms: dict[str, Any] = {}

    tb_arms["sfincs_100yr_rain"], tb_pts["sfincs"], tb_samps["sfincs"] = _score_tb_arm(
        rain100_depth_m, 0.1524, dem_nodata
    )
    tb_arms["null_bare_earth"], tb_pts["bare"], tb_samps["bare"] = _score_tb_arm(
        null_bare_depth_m, bare_thr, null_bare_nodata
    )

    tb_paired: dict[str, dict[str, Any]] = {}
    for var in VARIANTS:
        comb_arr = _build_variant_raster(
            var,
            rain100_depth_m,
            null_bare_depth_m,
            rank_rain100,
            rank_null_bare,
            land_valid_mask,
            nodata_value=DEFAULT_NODATA,
        )
        am = select_positive_area_matched_threshold(
            comb_arr,
            rain100_depth_m,
            land_valid_mask,
            ref_threshold_m=0.1524,
            cell_area_m2=cell_area_m2,
            nodata_value=DEFAULT_NODATA,
            null_mod=null_mod,
        )
        thr = float(am["matched_threshold_m"])
        var_sum, vp, vs = _score_tb_arm(comb_arr, thr, DEFAULT_NODATA)
        var_sum["area_matched_100yr_rain"] = am
        tb_arms[var] = var_sum
        tb_pts[var] = vp
        tb_samps[var] = vs

        def _delta_tb(arm_a: str, arm_b: str, label: str) -> dict[str, Any]:
            out: dict[str, Any] = {"sign_convention": label}
            for mk, ok in (("raw", "raw"), ("filtered", "deep_and_contiguous_5574m2")):
                out[ok] = {
                    m: boot_mod.summarize_bootstrap_samples(
                        tb_pts[arm_a][mk][m] - tb_pts[arm_b][mk][m],
                        tb_samps[arm_a][mk][m] - tb_samps[arm_b][mk][m],
                        decimals=4,
                        check_zero=True,
                    )
                    for m in ("hit_rate", "false_alarm_ratio", "csi")
                }
            return out

        tb_paired[var] = {
            "vs_sfincs": _delta_tb(var, "sfincs", f"{var} minus sfincs_100yr_rain"),
            "vs_bare_earth": _delta_tb(var, "bare", f"{var} minus null_bare_earth"),
        }
        del comb_arr

    del rain100_depth_m, rank_rain100
    gc.collect()
    print(f"[09_combined_ranking] Tier B done in {time.perf_counter() - t_tb:.1f}s")

    # ------------------------------------------------------------------
    # 2. Tiers C & D (0, 25, 50 m; RoW + valid-land; 25 m RoW bootstrap)
    # ------------------------------------------------------------------
    t_pt = time.perf_counter()
    land_ctrl, row_ctrl = val_mod.load_benchmark_controls(benchmark_dir, project_crs)
    events_df = pd.read_csv(benchmark_dir / "storm_events.csv")
    all_radii = (0.0, 25.0, 50.0)

    null_bare_ctrl_row_25 = val_mod.sample_max_depth_within_buffers(
        null_bare_depth_m,
        dst_transform,
        null_bare_nodata,
        row_ctrl[0],
        row_ctrl[1],
        (25.0,),
    )

    # Per-variant event score lists for full (0, 25, 50 m) scoring
    td_row_scores: dict[str, list[dict[str, Any]]] = {v: [] for v in VARIANTS}
    td_land_scores: dict[str, list[dict[str, Any]]] = {v: [] for v in VARIANTS}
    tc_row_scores: dict[str, list[dict[str, Any]]] = {v: [] for v in VARIANTS}
    tc_land_scores: dict[str, list[dict[str, Any]]] = {v: [] for v in VARIANTS}

    # Bootstrap event lists (25 m RoW): {var: {"vs_sfincs": [...], "vs_bare": [...]}}
    td_boot_events: dict[str, dict[str, list[dict[str, Any]]]] = {
        v: {"vs_sfincs": [], "vs_bare": []} for v in VARIANTS
    }
    tc_boot_events: dict[str, dict[str, list[dict[str, Any]]]] = {
        v: {"vs_sfincs": [], "vs_bare": []} for v in VARIANTS
    }

    for _, row in events_df.iterrows():
        ev_id = str(row["event_id"])
        ev_label = str(row["label"])
        ev_scen = str(row["scenario_id"])
        ar_depth = boot_mod._load_scenario_depth(
            ev_scen,
            processed_dir,
            runs_dir,
            src_transform,
            project_crs,
            dem_m,
            dst_transform,
            dem_nodata,
            val_mod,
        )
        rank_ar = compute_valid_land_percentile_rank(
            ar_depth, land_valid_mask, nodata_value=dem_nodata
        )

        pts_311 = gpd.read_file(benchmark_dir / str(row["tier_d_file"])).to_crs(
            project_crs
        )
        _, xs_d, ys_d = val_mod.extract_valid_land_points(
            pts_311, land_valid_mask, dst_transform
        )
        pts_c = gpd.read_file(benchmark_dir / str(row["tier_c_file"])).to_crs(
            project_crs
        )
        _, xs_c, ys_c = val_mod.extract_valid_land_points(
            pts_c, land_valid_mask, dst_transform
        )

        sf_ctrl_row_25 = val_mod.sample_max_depth_within_buffers(
            ar_depth, dst_transform, dem_nodata, row_ctrl[0], row_ctrl[1], (25.0,)
        )
        sf_d_pts_25 = val_mod.sample_max_depth_within_buffers(
            ar_depth, dst_transform, dem_nodata, xs_d, ys_d, (25.0,)
        )
        sf_c_pts_25 = val_mod.sample_max_depth_within_buffers(
            ar_depth, dst_transform, dem_nodata, xs_c, ys_c, (25.0,)
        )
        bare_d_pts_25 = val_mod.sample_max_depth_within_buffers(
            null_bare_depth_m, dst_transform, null_bare_nodata, xs_d, ys_d, (25.0,)
        )
        bare_c_pts_25 = val_mod.sample_max_depth_within_buffers(
            null_bare_depth_m, dst_transform, null_bare_nodata, xs_c, ys_c, (25.0,)
        )

        for var in VARIANTS:
            comb_arr = _build_variant_raster(
                var,
                ar_depth,
                null_bare_depth_m,
                rank_ar,
                rank_null_bare,
                land_valid_mask,
                nodata_value=DEFAULT_NODATA,
            )
            if var in ("max_rank", "mean_rank"):
                am_ev = select_positive_area_matched_threshold(
                    comb_arr,
                    ar_depth,
                    land_valid_mask,
                    ref_threshold_m=0.05,
                    cell_area_m2=cell_area_m2,
                    nodata_value=DEFAULT_NODATA,
                    null_mod=null_mod,
                )
                ev_thr = float(am_ev["matched_threshold_m"])
            else:
                ev_thr = 0.05

            m_d_row = val_mod.compute_point_capture_metrics(
                pts_311,
                comb_arr,
                land_valid_mask,
                dst_transform,
                benchmark_mask=sfpuc_mask,
                nodata_value=DEFAULT_NODATA,
                radii_m=all_radii,
                thresholds_m=(ev_thr,),
                subtype_col="category",
                group_col="event",
                control_coords=row_ctrl,
            )
            m_d_land = val_mod.compute_point_capture_metrics(
                pts_311,
                comb_arr,
                land_valid_mask,
                dst_transform,
                benchmark_mask=sfpuc_mask,
                nodata_value=DEFAULT_NODATA,
                radii_m=all_radii,
                thresholds_m=(ev_thr,),
                subtype_col="category",
                group_col="event",
                control_coords=land_ctrl,
            )
            td_row_scores[var].append(
                {
                    "id": ev_id,
                    "label": ev_label,
                    "scenario": ev_scen,
                    "primary_threshold": ev_thr,
                    **m_d_row,
                }
            )
            td_land_scores[var].append(
                {
                    "id": ev_id,
                    "label": ev_label,
                    "scenario": ev_scen,
                    "primary_threshold": ev_thr,
                    **m_d_land,
                }
            )

            m_c_row = val_mod.compute_point_capture_metrics(
                pts_c,
                comb_arr,
                land_valid_mask,
                dst_transform,
                benchmark_mask=None,
                nodata_value=DEFAULT_NODATA,
                radii_m=all_radii,
                thresholds_m=(ev_thr,),
                subtype_col="category",
                group_col="event",
                control_coords=row_ctrl,
            )
            m_c_land = val_mod.compute_point_capture_metrics(
                pts_c,
                comb_arr,
                land_valid_mask,
                dst_transform,
                benchmark_mask=None,
                nodata_value=DEFAULT_NODATA,
                radii_m=all_radii,
                thresholds_m=(ev_thr,),
                subtype_col="category",
                group_col="event",
                control_coords=land_ctrl,
            )
            tc_row_scores[var].append(
                {
                    "id": ev_id,
                    "label": ev_label,
                    "scenario": ev_scen,
                    "primary_threshold": ev_thr,
                    **m_c_row,
                }
            )
            tc_land_scores[var].append(
                {
                    "id": ev_id,
                    "label": ev_label,
                    "scenario": ev_scen,
                    "primary_threshold": ev_thr,
                    **m_c_land,
                }
            )

            comb_ctrl_row_25 = val_mod.sample_max_depth_within_buffers(
                comb_arr,
                dst_transform,
                DEFAULT_NODATA,
                row_ctrl[0],
                row_ctrl[1],
                (25.0,),
            )
            comb_d_pts_25 = val_mod.sample_max_depth_within_buffers(
                comb_arr, dst_transform, DEFAULT_NODATA, xs_d, ys_d, (25.0,)
            )
            comb_c_pts_25 = val_mod.sample_max_depth_within_buffers(
                comb_arr, dst_transform, DEFAULT_NODATA, xs_c, ys_c, (25.0,)
            )

            td_boot_events[var]["vs_sfincs"].append(
                {
                    "id": ev_id,
                    "xs_pts": xs_d,
                    "ys_pts": ys_d,
                    "xs_ctrl": row_ctrl[0],
                    "ys_ctrl": row_ctrl[1],
                    "arm_a_pts": comb_d_pts_25,
                    "arm_a_ctrl": comb_ctrl_row_25,
                    "arm_a_threshold": ev_thr,
                    "arm_b_pts": sf_d_pts_25,
                    "arm_b_ctrl": sf_ctrl_row_25,
                    "arm_b_threshold": 0.05,
                }
            )
            td_boot_events[var]["vs_bare"].append(
                {
                    "id": ev_id,
                    "xs_pts": xs_d,
                    "ys_pts": ys_d,
                    "xs_ctrl": row_ctrl[0],
                    "ys_ctrl": row_ctrl[1],
                    "arm_a_pts": comb_d_pts_25,
                    "arm_a_ctrl": comb_ctrl_row_25,
                    "arm_a_threshold": ev_thr,
                    "arm_b_pts": bare_d_pts_25,
                    "arm_b_ctrl": null_bare_ctrl_row_25,
                    "arm_b_threshold": 0.05,
                }
            )
            tc_boot_events[var]["vs_sfincs"].append(
                {
                    "id": ev_id,
                    "xs_pts": xs_c,
                    "ys_pts": ys_c,
                    "xs_ctrl": row_ctrl[0],
                    "ys_ctrl": row_ctrl[1],
                    "arm_a_pts": comb_c_pts_25,
                    "arm_a_ctrl": comb_ctrl_row_25,
                    "arm_a_threshold": ev_thr,
                    "arm_b_pts": sf_c_pts_25,
                    "arm_b_ctrl": sf_ctrl_row_25,
                    "arm_b_threshold": 0.05,
                }
            )
            tc_boot_events[var]["vs_bare"].append(
                {
                    "id": ev_id,
                    "xs_pts": xs_c,
                    "ys_pts": ys_c,
                    "xs_ctrl": row_ctrl[0],
                    "ys_ctrl": row_ctrl[1],
                    "arm_a_pts": comb_c_pts_25,
                    "arm_a_ctrl": comb_ctrl_row_25,
                    "arm_a_threshold": ev_thr,
                    "arm_b_pts": bare_c_pts_25,
                    "arm_b_ctrl": null_bare_ctrl_row_25,
                    "arm_b_threshold": 0.05,
                }
            )
            del comb_arr

        del ar_depth, rank_ar
        gc.collect()

    tier_d_scores: dict[str, Any] = {}
    tier_c_scores: dict[str, Any] = {}
    point_boot_ci: dict[str, Any] = {}
    for var in VARIANTS:
        tier_d_scores[var] = {
            "right_of_way_controls": _aggregate_point_tier(
                td_row_scores[var], val_mod, all_radii
            ),
            "valid_land_controls": _aggregate_point_tier(
                td_land_scores[var], val_mod, all_radii
            ),
        }
        tier_c_scores[var] = {
            "right_of_way_controls": _aggregate_point_tier(
                tc_row_scores[var], val_mod, all_radii
            ),
            "valid_land_controls": _aggregate_point_tier(
                tc_land_scores[var], val_mod, all_radii
            ),
        }
        point_boot_ci[var] = {
            "tier_d_311_25m_row": {
                "vs_sfincs": _bootstrap_point_ensemble_per_event_thr(
                    td_boot_events[var]["vs_sfincs"],
                    boot_mod,
                    radii_m=(25.0,),
                    block_size_m=point_block_m,
                    n_replicates=n_replicates,
                    seed=seed,
                    arm_a_key=var,
                    arm_b_key="sfincs",
                ),
                "vs_bare_earth": _bootstrap_point_ensemble_per_event_thr(
                    td_boot_events[var]["vs_bare"],
                    boot_mod,
                    radii_m=(25.0,),
                    block_size_m=point_block_m,
                    n_replicates=n_replicates,
                    seed=seed,
                    arm_a_key=var,
                    arm_b_key="null_bare_earth",
                ),
            },
            "tier_c_dispatches_25m_row": {
                "vs_sfincs": _bootstrap_point_ensemble_per_event_thr(
                    tc_boot_events[var]["vs_sfincs"],
                    boot_mod,
                    radii_m=(25.0,),
                    block_size_m=point_block_m,
                    n_replicates=n_replicates,
                    seed=seed,
                    arm_a_key=var,
                    arm_b_key="sfincs",
                ),
                "vs_bare_earth": _bootstrap_point_ensemble_per_event_thr(
                    tc_boot_events[var]["vs_bare"],
                    boot_mod,
                    radii_m=(25.0,),
                    block_size_m=point_block_m,
                    n_replicates=n_replicates,
                    seed=seed,
                    arm_a_key=var,
                    arm_b_key="null_bare_earth",
                ),
            },
        }
    print(
        f"[09_combined_ranking] Point tiers done in {time.perf_counter() - t_pt:.1f}s"
    )

    # ------------------------------------------------------------------
    # 3. Tier E (NFIP) + paired tract-level bootstrap
    # ------------------------------------------------------------------
    t_te = time.perf_counter()
    slr0_depth_m = boot_mod._load_scenario_depth(
        "sf_citywide_100yr_slr0ft",
        processed_dir,
        runs_dir,
        src_transform,
        project_crs,
        dem_m,
        dst_transform,
        dem_nodata,
        val_mod,
    )
    rank_slr0 = compute_valid_land_percentile_rank(
        slr0_depth_m, land_valid_mask, nodata_value=dem_nodata
    )

    nfip_path = benchmark_dir / "tier_e_nfip" / "nfip_claims_tracts.gpkg"
    tracts_utm = gpd.read_file(nfip_path).to_crs(project_crs)
    buildings_raw = cfg["domain"].get("buildings_source")
    bldgs_utm = None
    if buildings_raw:
        bldg_path = REPO_ROOT / str(buildings_raw)
        if bldg_path.exists():
            bldgs_utm = gpd.read_file(bldg_path).to_crs(project_crs)

    tract_df_sf = val_mod.compute_tract_building_exposure(
        tracts_gdf_utm=tracts_utm,
        buildings_gdf_utm=bldgs_utm,
        modeled_depth_m=slr0_depth_m,
        valid_land_mask=land_valid_mask,
        transform=dst_transform,
        depth_threshold_m=0.05,
        nodata_value=dem_nodata,
    )
    tract_df_bare = val_mod.compute_tract_building_exposure(
        tracts_gdf_utm=tracts_utm,
        buildings_gdf_utm=bldgs_utm,
        modeled_depth_m=null_bare_depth_m,
        valid_land_mask=land_valid_mask,
        transform=dst_transform,
        depth_threshold_m=0.05,
        nodata_value=null_bare_nodata,
    )

    tier_e_results: dict[str, Any] = {}
    for var in VARIANTS:
        comb_arr = _build_variant_raster(
            var,
            slr0_depth_m,
            null_bare_depth_m,
            rank_slr0,
            rank_null_bare,
            land_valid_mask,
            nodata_value=DEFAULT_NODATA,
        )
        if var in ("max_rank", "mean_rank"):
            am_e = select_positive_area_matched_threshold(
                comb_arr,
                slr0_depth_m,
                land_valid_mask,
                ref_threshold_m=0.05,
                cell_area_m2=cell_area_m2,
                nodata_value=DEFAULT_NODATA,
                null_mod=null_mod,
            )
            thr_e = float(am_e["matched_threshold_m"])
        else:
            thr_e = 0.05

        tract_df_comb = val_mod.compute_tract_building_exposure(
            tracts_gdf_utm=tracts_utm,
            buildings_gdf_utm=bldgs_utm,
            modeled_depth_m=comb_arr,
            valid_land_mask=land_valid_mask,
            transform=dst_transform,
            depth_threshold_m=thr_e,
            nodata_value=DEFAULT_NODATA,
        )
        te_raw = val_mod.compute_nfip_spearman_correlation(tract_df_comb)
        te_norm = null_mod.compute_nfip_normalized_metrics(tract_df_comb, val_mod)
        boot_vs_sf = boot_mod.bootstrap_tier_e_paired(
            tract_df_comb,
            tract_df_sf,
            val_mod,
            null_mod,
            n_replicates=n_replicates,
            seed=seed,
        )
        boot_vs_bare = boot_mod.bootstrap_tier_e_paired(
            tract_df_comb,
            tract_df_bare,
            val_mod,
            null_mod,
            n_replicates=n_replicates,
            seed=seed,
        )
        tier_e_results[var] = {
            "threshold_used": round(float(thr_e), 6),
            "spearman_and_mwu": te_raw,
            "normalized_and_partial": te_norm,
            "bootstrap_vs_sfincs": boot_vs_sf,
            "bootstrap_vs_bare_earth": boot_vs_bare,
        }
        del comb_arr

    del slr0_depth_m, rank_slr0
    gc.collect()
    print(f"[09_combined_ranking] Tier E done in {time.perf_counter() - t_te:.1f}s")

    # ------------------------------------------------------------------
    # 4. Evaluate #95 decision rule & summarize best variant
    # ------------------------------------------------------------------
    decision_by_variant: dict[str, Any] = {}
    for var in VARIANTS:
        td_boot = point_boot_ci[var]["tier_d_311_25m_row"]
        nov_vs_bare = next(
            e for e in td_boot["vs_bare_earth"]["events"] if e["id"] == "ar_20241122"
        )
        decision_by_variant[var] = evaluate_decision_rule(
            paired_vs_sfincs_tier_b_filt_csi=tb_paired[var]["vs_sfincs"][
                "deep_and_contiguous_5574m2"
            ]["csi"],
            paired_vs_bare_tier_d_pooled_auc=td_boot["vs_bare_earth"]["pooled"]["25m"][
                "paired_delta"
            ]["roc_auc"],
            paired_vs_bare_nov2024_auc=nov_vs_bare["by_radius"]["25m"]["paired_delta"][
                "roc_auc"
            ],
        )

    # Best primary pre-registered variant: any passing decision rule, else highest
    # mean rank across Tier B filtered CSI + Tier D pooled 25 m RoW AUC.
    primary_vars = ("max_rank", "mean_rank", "gated")
    passing_vars = [
        v for v in primary_vars if decision_by_variant[v]["recommended_for_viewer"]
    ]
    if passing_vars:
        best_variant = max(
            passing_vars,
            key=lambda v: (
                tb_arms[v]["deep_and_contiguous_5574m2"]["csi"]["point"]
                + point_boot_ci[v]["tier_d_311_25m_row"]["vs_bare_earth"]["pooled"][
                    "25m"
                ][v]["roc_auc"]["point"]
            ),
        )
    else:
        best_variant = max(
            primary_vars,
            key=lambda v: (
                tb_arms[v]["deep_and_contiguous_5574m2"]["csi"]["point"]
                + point_boot_ci[v]["tier_d_311_25m_row"]["vs_bare_earth"]["pooled"][
                    "25m"
                ][v]["roc_auc"]["point"]
            ),
        )

    total_elapsed = time.perf_counter() - t0
    payload: dict[str, Any] = {
        "benchmark_version": benchmark_dir.name,
        "experiment": "issue_95_combined_sfincs_bare_earth_ranking",
        "version": "v0.7.1",
        "generated_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "runtime_seconds": round(total_elapsed, 2),
        "spec": {
            "pre_registered_variants": list(primary_vars),
            "sensitivity_variants": ["reverse_gated"],
            "gate_threshold_m": DEFAULT_GATE_THRESHOLD_M,
            "percentile_rank_method": (
                "zero-preserving empirical CDF over valid land: "
                "dry (<=0) -> 0.0; positive -> (n_zero + midrank - 0.5) / n_valid"
            ),
            "n_replicates": int(n_replicates),
            "seed": int(seed),
            "point_block_size_m": float(point_block_m),
            "tier_b_tile_size_m": float(tier_b_tile_m),
            "tier_b_n_valid_tiles": int(n_tiles),
        },
        "tier_b_sfpuc": {
            "arms": tb_arms,
            "paired_deltas": tb_paired,
        },
        "tier_d_311": tier_d_scores,
        "tier_c_dispatches": tier_c_scores,
        "point_bootstrap_ci": point_boot_ci,
        "tier_e_nfip": tier_e_results,
        "decision_rule": {
            "by_variant": decision_by_variant,
            "best_primary_variant": best_variant,
            "any_recommended_for_viewer": bool(passing_vars),
            "recommendation": (
                f"Use {best_variant}"
                if passing_vars
                else "Ship SFINCS and bare-earth terrain layers separately "
                "(no pre-registered combination clears all three non-inferiority criteria)."
            ),
        },
    }

    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"[09_combined_ranking] Done in {total_elapsed:.1f}s -> {output_json}")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--benchmark", type=Path, default=DEFAULT_BENCHMARK)
    parser.add_argument("--null-bare-tif", type=Path, default=DEFAULT_NULL_BARE_TIF)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_OUTPUT_JSON)
    parser.add_argument("--n-replicates", type=int, default=DEFAULT_N_REPLICATES)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--point-block-m", type=float, default=DEFAULT_POINT_BLOCK_M)
    parser.add_argument("--tier-b-tile-m", type=float, default=DEFAULT_TIER_B_TILE_M)
    args = parser.parse_args()
    run_combined_ranking(
        config_path=args.config,
        benchmark_dir=args.benchmark,
        null_bare_tif=args.null_bare_tif,
        output_json=args.output_json,
        n_replicates=args.n_replicates,
        seed=args.seed,
        point_block_m=args.point_block_m,
        tier_b_tile_m=args.tier_b_tile_m,
    )


if __name__ == "__main__":
    main()
