"""Spatial block bootstrap confidence intervals & paired model comparisons.

Computes 95% percentile bootstrap confidence intervals (default 1,000 replicates,
fixed seed=42) for headline validation metrics on ``benchmark/sf_v1``:

1. **Point tiers (Tier D 311, Tier C Dispatches):** Spatial block bootstrap
   (default 500 m grid; sensitivity checks at 250 m and 1,000 m for pooled
   25 m right-of-way lift and ROC-AUC). Report blocks and control blocks are
   resampled with replacement separately within each event; paired deltas
   (SFINCS minus null baseline, and 5.0 vs. 2.5 mm/hr drainage where sweep
   outputs exist on disk) reuse the exact same resampled blocks for both arms.

2. **Tier B (SFPUC 100-Yr):** Spatial block bootstrap over 1 km tiles of the
   valid-land scoring domain for raw and deep-and-contiguous filtered
   HR/FAR/CSI (``100yr_rain``, ``100yr_slr0ft``, null area-matched, null
   native, and ``d2p5`` ``100yr_slr0ft`` if on disk), plus mutually-wet depth
   Pearson ``r``, Spearman ``rho``, ``RMSE``, and ``bias`` against
   ``wppz-u2hi``. Paired deltas reuse the exact same resampled 1 km tiles.

3. **Tier E (NFIP):** Area-normalized (claims/km^2 vs. flooded fraction) and
   partial Spearman (controlling for tract valid-land area) associations for
   both SFINCS (``100yr_slr0ft``) and the null baseline, plus paired
   tract-level bootstrap 95% CIs (same resampled tracts for both arms).

Outputs:
    ``benchmark/sf_v1/scores/model_v0.7.0_bootstrap.json``
    (never modifies ``model_v0.7.0.json``).

Usage:
    conda run -n bay-urban-flood-map python pipeline/08_bootstrap_ci.py
"""

from __future__ import annotations

import argparse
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
import xarray as xr
import yaml
from rasterio.features import rasterize
from rasterio.transform import Affine, from_origin
from scipy import stats

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "configs" / "sf_citywide.yml"
DEFAULT_BENCHMARK = REPO_ROOT / "benchmark" / "sf_v1"
DEFAULT_NULL_BARE_TIF = (
    REPO_ROOT / "data" / "processed" / "sf_citywide" / "null_fillsink_bare_depth_2m.tif"
)
DEFAULT_NULL_BARE_JSON = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "null_fillsink_bare_v0.7.0.json"
)
DEFAULT_NULL_TIF = (
    REPO_ROOT / "data" / "processed" / "sf_citywide" / "null_fillsink_depth_2m.tif"
)
DEFAULT_NULL_JSON = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "null_fillsink_v0.7.0.json"
)
DEFAULT_OUTPUT_JSON = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "model_v0.7.0_bootstrap.json"
)
DEFAULT_SWEEP_D2P5_DIR = REPO_ROOT / "data" / "runs_sweep_v061" / "d2p5"

DEFAULT_SEED = 42
DEFAULT_N_REPLICATES = 1000
DEFAULT_POINT_BLOCK_M = 500.0
DEFAULT_TIER_B_TILE_M = 1000.0
HALF_BLOCK_AREA_M2 = 5574.0
DEFAULT_NODATA = -9999.0


def _load_module(script_name: str, module_name: str) -> Any:
    script_path = Path(__file__).resolve().parent / script_name
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {script_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def summarize_bootstrap_samples(
    point_estimate: float | None,
    samples: np.ndarray,
    *,
    decimals: int = 6,
    check_zero: bool = False,
) -> dict[str, Any]:
    """Summarize bootstrap replicate array as point estimate + 95% percentile CI."""
    arr = np.asarray(samples, dtype=float)
    finite = arr[np.isfinite(arr)]
    if finite.size == 0:
        out: dict[str, Any] = {
            "point": round(float(point_estimate), decimals)
            if point_estimate is not None and math.isfinite(float(point_estimate))
            else None,
            "ci_low": None,
            "ci_high": None,
            "n_valid_replicates": 0,
        }
        if check_zero:
            out["excludes_zero"] = False
        return out

    lo, hi = np.percentile(finite, [2.5, 97.5])
    lo_r = round(float(lo), decimals)
    hi_r = round(float(hi), decimals)
    pt_r = (
        round(float(point_estimate), decimals)
        if point_estimate is not None and math.isfinite(float(point_estimate))
        else None
    )
    out = {
        "point": pt_r,
        "ci_low": lo_r,
        "ci_high": hi_r,
        "n_valid_replicates": int(finite.size),
    }
    if check_zero:
        out["excludes_zero"] = bool((float(lo) > 0.0) or (float(hi) < 0.0))
    return out


def assign_spatial_block_map(
    xs_m: np.ndarray,
    ys_m: np.ndarray,
    block_size_m: float,
) -> dict[tuple[int, int], np.ndarray]:
    """Group point indices into a mapping from (ix, iy) block key to index array."""
    if block_size_m <= 0.0:
        raise ValueError(f"block_size_m must be positive, got {block_size_m}")
    xa = np.asarray(xs_m, dtype=float)
    ya = np.asarray(ys_m, dtype=float)
    if xa.size == 0:
        return {}
    bx = np.floor(xa / block_size_m).astype(np.int64)
    by = np.floor(ya / block_size_m).astype(np.int64)
    buckets: dict[tuple[int, int], list[int]] = {}
    for idx, (ix, iy) in enumerate(zip(bx.tolist(), by.tolist(), strict=True)):
        buckets.setdefault((ix, iy), []).append(idx)
    return {k: np.asarray(buckets[k], dtype=np.int64) for k in sorted(buckets)}


def assign_spatial_blocks(
    xs_m: np.ndarray,
    ys_m: np.ndarray,
    block_size_m: float,
) -> list[np.ndarray]:
    """Group point indices into deterministic spatial grid blocks of size block_size_m."""
    bmap = assign_spatial_block_map(xs_m, ys_m, block_size_m)
    return [bmap[k] for k in sorted(bmap)]


def _fast_roc_auc(pos_scores: np.ndarray, neg_scores: np.ndarray) -> float:
    """Exact tie-aware Mann-Whitney ROC-AUC matching 03_validate_sf.compute_roc_auc."""
    n_pos = int(pos_scores.size)
    n_neg = int(neg_scores.size)
    if n_pos == 0 or n_neg == 0:
        return float("nan")
    combined = np.concatenate([pos_scores, neg_scores])
    ranks = stats.rankdata(combined)
    u_stat = float(np.sum(ranks[:n_pos])) - n_pos * (n_pos + 1) / 2.0
    return u_stat / float(n_pos * n_neg)


def _compute_point_metrics_arrays(
    pos_scores: np.ndarray,
    neg_scores: np.ndarray,
    depth_threshold_m: float = 0.05,
) -> tuple[int, int, float, float, float, float]:
    """Return (hits, n_pos, cap, ctrl, lift, auc) for one event and one radius."""
    n_pos = int(pos_scores.size)
    n_neg = int(neg_scores.size)
    if n_pos == 0 or n_neg == 0:
        return 0, n_pos, float("nan"), float("nan"), float("nan"), float("nan")
    hits = int(np.sum(pos_scores >= depth_threshold_m))
    cap = float(hits) / float(n_pos)
    ctrl = float(np.mean(neg_scores >= depth_threshold_m))
    lift = cap / ctrl if ctrl > 0.0 else float("nan")
    auc = _fast_roc_auc(pos_scores, neg_scores)
    return hits, n_pos, cap, ctrl, lift, auc


def bootstrap_point_ensemble(
    events_data: Sequence[Mapping[str, Any]],
    *,
    radii_m: Sequence[float] = (0.0, 25.0),
    block_size_m: float = DEFAULT_POINT_BLOCK_M,
    n_replicates: int = DEFAULT_N_REPLICATES,
    seed: int = DEFAULT_SEED,
    depth_threshold_m: float = 0.05,
    include_arm_b: bool = True,
    arm_a_key: str = "arm_a",
    arm_b_key: str = "arm_b",
    shared_blocks: bool = True,
) -> dict[str, Any]:
    """Spatial block bootstrap for a multi-event point tier (paired Arm A vs Arm B).

    Each item in ``events_data`` must contain:
      - ``id``: str
      - ``xs_pts``, ``ys_pts``: 1D float arrays of valid-land report coordinates
      - ``xs_ctrl``, ``ys_ctrl``: 1D float arrays of control coordinates
      - ``arm_a_pts``: dict[radius_m -> 1D float array]
      - ``arm_a_ctrl``: dict[radius_m -> 1D float array]
      - (optional if ``include_arm_b``) ``arm_b_pts``, ``arm_b_ctrl``

    When ``shared_blocks=True`` (default), report blocks and control blocks are
    drawn once per replicate from the union of spatial block keys across all
    events so that repeated storms in the same 500 m neighborhood share the
    exact same block multiplicities in every bootstrap replicate. Arm A and
    Arm B always share the exact same resampled blocks so paired deltas
    ``arm_a - arm_b`` are properly paired.
    """
    rng = np.random.default_rng(seed)
    radii = [float(r) for r in radii_m]
    n_ev = len(events_data)
    if n_ev == 0:
        raise ValueError("events_data must not be empty")

    # Pre-allocate pooled accumulators per radius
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
    pool_b = _empty_pool() if include_arm_b else {}

    # Point-estimate pooled accumulators
    pt_pool_a = {
        r: {"hits": 0, "n_pts": 0, "ctrl_w": 0.0, "auc_w": 0.0, "auc_den": 0}
        for r in radii
    }
    pt_pool_b = (
        {
            r: {"hits": 0, "n_pts": 0, "ctrl_w": 0.0, "auc_w": 0.0, "auc_den": 0}
            for r in radii
        }
        if include_arm_b
        else {}
    )

    events_out: list[dict[str, Any]] = []

    # Pre-assign spatial block maps for all events; when shared_blocks=True,
    # draw block indices once per replicate across the union of block keys so
    # cross-storm spatial dependence at repeated neighborhoods is preserved.
    ev_rep_maps = [
        assign_spatial_block_map(ev["xs_pts"], ev["ys_pts"], block_size_m)
        for ev in events_data
    ]
    ev_ctrl_maps = [
        assign_spatial_block_map(ev["xs_ctrl"], ev["ys_ctrl"], block_size_m)
        for ev in events_data
    ]
    shared_rep_keys: list[tuple[int, int]] = []
    shared_ctrl_keys: list[tuple[int, int]] = []
    shared_rep_draws: np.ndarray | None = None
    shared_ctrl_draws: np.ndarray | None = None
    if shared_blocks:
        shared_rep_keys = sorted({k for bm in ev_rep_maps for k in bm})
        shared_ctrl_keys = sorted({k for bm in ev_ctrl_maps for k in bm})
        shared_rep_draws = rng.integers(
            0, len(shared_rep_keys), size=(n_replicates, len(shared_rep_keys))
        )
        shared_ctrl_draws = rng.integers(
            0, len(shared_ctrl_keys), size=(n_replicates, len(shared_ctrl_keys))
        )

    _empty_idx = np.empty(0, dtype=np.int64)

    for ev_i, ev in enumerate(events_data):
        ev_id = str(ev["id"])
        rep_map = ev_rep_maps[ev_i]
        ctrl_map = ev_ctrl_maps[ev_i]
        n_rep_b = len(rep_map)
        n_ctrl_b = len(ctrl_map)
        if shared_blocks:
            assert shared_rep_draws is not None and shared_ctrl_draws is not None
            rep_idx_list = []
            for b in range(n_replicates):
                parts = [
                    rep_map[shared_rep_keys[j]]
                    for j in shared_rep_draws[b]
                    if shared_rep_keys[j] in rep_map
                ]
                rep_idx_list.append(np.concatenate(parts) if parts else _empty_idx)
            ctrl_idx_list = []
            for b in range(n_replicates):
                parts = [
                    ctrl_map[shared_ctrl_keys[j]]
                    for j in shared_ctrl_draws[b]
                    if shared_ctrl_keys[j] in ctrl_map
                ]
                ctrl_idx_list.append(np.concatenate(parts) if parts else _empty_idx)
        else:
            rep_blocks = [rep_map[k] for k in sorted(rep_map)]
            ctrl_blocks = [ctrl_map[k] for k in sorted(ctrl_map)]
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
            h_a0, n_a0, cap_a0, ctrl_a0, lift_a0, auc_a0 = (
                _compute_point_metrics_arrays(a_pts, a_ctrl, depth_threshold_m)
            )
            pt_pool_a[r]["hits"] += h_a0
            pt_pool_a[r]["n_pts"] += n_a0
            pt_pool_a[r]["ctrl_w"] += ctrl_a0 * n_a0
            if math.isfinite(auc_a0):
                pt_pool_a[r]["auc_w"] += auc_a0 * n_a0
                pt_pool_a[r]["auc_den"] += n_a0

            cap_a = np.empty(n_replicates, dtype=float)
            ctrl_a = np.empty(n_replicates, dtype=float)
            lift_a = np.empty(n_replicates, dtype=float)
            auc_a = np.empty(n_replicates, dtype=float)

            if include_arm_b:
                b_pts = np.asarray(ev["arm_b_pts"][r], dtype=float)
                b_ctrl = np.asarray(ev["arm_b_ctrl"][r], dtype=float)
                (
                    h_b0,
                    n_b0,
                    cap_b0,
                    ctrl_b0,
                    lift_b0,
                    auc_b0,
                ) = _compute_point_metrics_arrays(b_pts, b_ctrl, depth_threshold_m)
                pt_pool_b[r]["hits"] += h_b0
                pt_pool_b[r]["n_pts"] += n_b0
                pt_pool_b[r]["ctrl_w"] += ctrl_b0 * n_b0
                if math.isfinite(auc_b0):
                    pt_pool_b[r]["auc_w"] += auc_b0 * n_b0
                    pt_pool_b[r]["auc_den"] += n_b0

                cap_b = np.empty(n_replicates, dtype=float)
                ctrl_b = np.empty(n_replicates, dtype=float)
                lift_b = np.empty(n_replicates, dtype=float)
                auc_b = np.empty(n_replicates, dtype=float)

            for b in range(n_replicates):
                ri = rep_idx_list[b]
                ci = ctrl_idx_list[b]
                ha, na, ca, cta, la, aa = _compute_point_metrics_arrays(
                    a_pts[ri], a_ctrl[ci], depth_threshold_m
                )
                cap_a[b] = ca
                ctrl_a[b] = cta
                lift_a[b] = la
                auc_a[b] = aa
                pool_a[r]["hits"][b] += ha
                pool_a[r]["n_pts"][b] += na
                if na > 0 and math.isfinite(cta):
                    pool_a[r]["ctrl_weighted"][b] += cta * na
                if math.isfinite(aa):
                    pool_a[r]["auc_weighted"][b] += aa * na
                    pool_a[r]["auc_weight_den"][b] += na

                if include_arm_b:
                    hb, nb, cb, ctb, lb, ab = _compute_point_metrics_arrays(
                        b_pts[ri], b_ctrl[ci], depth_threshold_m
                    )
                    cap_b[b] = cb
                    ctrl_b[b] = ctb
                    lift_b[b] = lb
                    auc_b[b] = ab
                    pool_b[r]["hits"][b] += hb
                    pool_b[r]["n_pts"][b] += nb
                    if nb > 0 and math.isfinite(ctb):
                        pool_b[r]["ctrl_weighted"][b] += ctb * nb
                    if math.isfinite(ab):
                        pool_b[r]["auc_weighted"][b] += ab * nb
                        pool_b[r]["auc_weight_den"][b] += nb

            entry_r: dict[str, Any] = {
                arm_a_key: {
                    "capture_rate": summarize_bootstrap_samples(
                        cap_a0, cap_a, decimals=4
                    ),
                    "control_rate": summarize_bootstrap_samples(
                        ctrl_a0, ctrl_a, decimals=4
                    ),
                    "lift": summarize_bootstrap_samples(lift_a0, lift_a, decimals=3),
                    "roc_auc": summarize_bootstrap_samples(auc_a0, auc_a, decimals=4),
                }
            }
            if include_arm_b:
                entry_r[arm_b_key] = {
                    "capture_rate": summarize_bootstrap_samples(
                        cap_b0, cap_b, decimals=4
                    ),
                    "control_rate": summarize_bootstrap_samples(
                        ctrl_b0, ctrl_b, decimals=4
                    ),
                    "lift": summarize_bootstrap_samples(lift_b0, lift_b, decimals=3),
                    "roc_auc": summarize_bootstrap_samples(auc_b0, auc_b, decimals=4),
                }
                entry_r["paired_delta"] = {
                    "sign_convention": f"{arm_a_key} minus {arm_b_key}",
                    "lift": summarize_bootstrap_samples(
                        lift_a0 - lift_b0
                        if math.isfinite(lift_a0) and math.isfinite(lift_b0)
                        else None,
                        lift_a - lift_b,
                        decimals=3,
                        check_zero=True,
                    ),
                    "roc_auc": summarize_bootstrap_samples(
                        auc_a0 - auc_b0
                        if math.isfinite(auc_a0) and math.isfinite(auc_b0)
                        else None,
                        auc_a - auc_b,
                        decimals=4,
                        check_zero=True,
                    ),
                }
            ev_radii_out[r_key] = entry_r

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

    # Pooled summary across events
    pooled_out: dict[str, Any] = {}
    for r in radii:
        r_key = f"{r:g}m"

        def _finalize_pool(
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
            _finalize_pool(pool_a[r], pt_pool_a[r])
        )
        entry_p: dict[str, Any] = {
            arm_a_key: {
                "capture_rate": summarize_bootstrap_samples(cap_a0, cap_as, decimals=4),
                "control_rate": summarize_bootstrap_samples(
                    ctrl_a0, ctrl_as, decimals=4
                ),
                "lift": summarize_bootstrap_samples(lift_a0, lift_as, decimals=3),
                "roc_auc": summarize_bootstrap_samples(auc_a0, auc_as, decimals=4),
            }
        }
        if include_arm_b:
            (cap_b0, ctrl_b0, lift_b0, auc_b0), (cap_bs, ctrl_bs, lift_bs, auc_bs) = (
                _finalize_pool(pool_b[r], pt_pool_b[r])
            )
            entry_p[arm_b_key] = {
                "capture_rate": summarize_bootstrap_samples(cap_b0, cap_bs, decimals=4),
                "control_rate": summarize_bootstrap_samples(
                    ctrl_b0, ctrl_bs, decimals=4
                ),
                "lift": summarize_bootstrap_samples(lift_b0, lift_bs, decimals=3),
                "roc_auc": summarize_bootstrap_samples(auc_b0, auc_bs, decimals=4),
            }
            entry_p["paired_delta"] = {
                "sign_convention": f"{arm_a_key} minus {arm_b_key}",
                "lift": summarize_bootstrap_samples(
                    lift_a0 - lift_b0
                    if math.isfinite(lift_a0) and math.isfinite(lift_b0)
                    else None,
                    lift_as - lift_bs,
                    decimals=3,
                    check_zero=True,
                ),
                "roc_auc": summarize_bootstrap_samples(
                    auc_a0 - auc_b0
                    if math.isfinite(auc_a0) and math.isfinite(auc_b0)
                    else None,
                    auc_as - auc_bs,
                    decimals=4,
                    check_zero=True,
                ),
            }
        pooled_out[r_key] = entry_p

    return {
        "block_size_m": float(block_size_m),
        "n_replicates": int(n_replicates),
        "seed": int(seed),
        "events": events_out,
        "pooled": pooled_out,
    }


def build_tier_b_tile_index(
    valid_land_mask: np.ndarray,
    tile_px: int,
) -> tuple[np.ndarray, int]:
    """Assign each pixel to a contiguous tile ID [0..K-1] over tiles with valid land.

    Pixels outside valid land (or in empty tiles) receive tile ID ``-1``.
    """
    h, w = valid_land_mask.shape
    ty = np.arange(h, dtype=np.int32) // tile_px
    tx = np.arange(w, dtype=np.int32) // tile_px
    n_tx = int(tx[-1]) + 1
    raw_id = (ty[:, None] * n_tx + tx[None, :]).astype(np.int32)
    valid_tile_ids = np.unique(raw_id[valid_land_mask])
    remap = np.full(int(raw_id.max()) + 1, -1, dtype=np.int32)
    remap[valid_tile_ids] = np.arange(len(valid_tile_ids), dtype=np.int32)
    tile_grid = np.where(valid_land_mask, remap[raw_id], -1)
    return tile_grid, len(valid_tile_ids)


def compute_tile_contingency(
    mod_mask: np.ndarray,
    obs_mask: np.ndarray,
    tile_grid: np.ndarray,
    n_tiles: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute per-tile (tp, fp, fn) arrays of length n_tiles."""
    valid = tile_grid >= 0
    t_ids = tile_grid[valid]
    mod_v = mod_mask[valid]
    obs_v = obs_mask[valid]
    tp = np.bincount(t_ids[mod_v & obs_v], minlength=n_tiles).astype(float)
    fp = np.bincount(t_ids[mod_v & ~obs_v], minlength=n_tiles).astype(float)
    fn = np.bincount(t_ids[~mod_v & obs_v], minlength=n_tiles).astype(float)
    return tp, fp, fn


def bootstrap_tier_b_contingency(
    tile_weights: np.ndarray,
    tp_k: np.ndarray,
    fp_k: np.ndarray,
    fn_k: np.ndarray,
) -> tuple[dict[str, float], dict[str, np.ndarray]]:
    """Compute point estimates and replicate arrays for HR, FAR, CSI from tile counts."""
    tp0, fp0, fn0 = float(tp_k.sum()), float(fp_k.sum()), float(fn_k.sum())
    hr0 = tp0 / (tp0 + fn0) if (tp0 + fn0) > 0 else float("nan")
    far0 = fp0 / (tp0 + fp0) if (tp0 + fp0) > 0 else float("nan")
    csi0 = tp0 / (tp0 + fp0 + fn0) if (tp0 + fp0 + fn0) > 0 else float("nan")

    tp_s = tile_weights @ tp_k
    fp_s = tile_weights @ fp_k
    fn_s = tile_weights @ fn_k
    with np.errstate(divide="ignore", invalid="ignore"):
        hr_s = np.where((tp_s + fn_s) > 0, tp_s / (tp_s + fn_s), np.nan)
        far_s = np.where((tp_s + fp_s) > 0, fp_s / (tp_s + fp_s), np.nan)
        csi_s = np.where((tp_s + fp_s + fn_s) > 0, tp_s / (tp_s + fp_s + fn_s), np.nan)

    return (
        {"hit_rate": hr0, "false_alarm_ratio": far0, "csi": csi0},
        {"hit_rate": hr_s, "false_alarm_ratio": far_s, "csi": csi_s},
    )


def _weighted_spearman_from_tiles(
    tile_weights: np.ndarray,
    tile_mod: Sequence[np.ndarray],
    tile_obs: Sequence[np.ndarray],
    *,
    bin_step_m: float = 0.001,
) -> np.ndarray:
    """Fast tile-weighted Spearman rho using 1 mm quantized midranks (exact to <1e-5)."""
    # Quantize to 1 mm bins over observed range
    non_empty = [i for i, arr in enumerate(tile_mod) if arr.size > 0]
    n_rep = tile_weights.shape[0]
    if not non_empty:
        return np.full(n_rep, np.nan, dtype=float)

    all_m = np.concatenate([tile_mod[i] for i in non_empty])
    all_o = np.concatenate([tile_obs[i] for i in non_empty])
    max_m = float(np.max(all_m))
    max_o = float(np.max(all_o))
    n_bins_m = math.floor(max_m / bin_step_m) + 2
    n_bins_o = math.floor(max_o / bin_step_m) + 2

    # Precompute per-tile histograms of quantized m and o, plus integer bin indices
    n_tiles = len(tile_mod)
    hist_m = np.zeros((n_tiles, n_bins_m), dtype=np.float64)
    hist_o = np.zeros((n_tiles, n_bins_o), dtype=np.float64)
    q_m_list: list[np.ndarray] = []
    q_o_list: list[np.ndarray] = []

    for i in range(n_tiles):
        if tile_mod[i].size == 0:
            q_m_list.append(np.empty(0, dtype=np.int32))
            q_o_list.append(np.empty(0, dtype=np.int32))
            continue
        qm = np.clip(
            np.rint(tile_mod[i] / bin_step_m).astype(np.int32), 0, n_bins_m - 1
        )
        qo = np.clip(
            np.rint(tile_obs[i] / bin_step_m).astype(np.int32), 0, n_bins_o - 1
        )
        q_m_list.append(qm)
        q_o_list.append(qo)
        hist_m[i] = np.bincount(qm, minlength=n_bins_m)
        hist_o[i] = np.bincount(qo, minlength=n_bins_o)

    # Concatenate all pixels with their tile index for vectorized inner product
    pixel_tile = np.concatenate(
        [np.full(tile_mod[i].size, i, dtype=np.int32) for i in non_empty]
    )
    pixel_qm = np.concatenate([q_m_list[i] for i in non_empty])
    pixel_qo = np.concatenate([q_o_list[i] for i in non_empty])

    rhos = np.full(n_rep, np.nan, dtype=float)
    for b in range(n_rep):
        w = tile_weights[b]
        hm = w @ hist_m
        ho = w @ hist_o
        n_tot = float(hm.sum())
        if n_tot < 3.0:
            continue
        # Midranks per bin: cumsum(h) - 0.5 * h + 0.5
        cm = np.cumsum(hm)
        co = np.cumsum(ho)
        rm_bin = cm - 0.5 * hm + 0.5
        ro_bin = co - 0.5 * ho + 0.5

        pw = w[pixel_tile]
        rx = rm_bin[pixel_qm]
        ry = ro_bin[pixel_qo]

        mean_r = 0.5 * (n_tot + 1.0)
        dx = rx - mean_r
        dy = ry - mean_r
        cov = float(np.sum(pw * dx * dy))
        vx = float(np.sum(pw * dx * dx))
        vy = float(np.sum(pw * dy * dy))
        denom = math.sqrt(vx * vy)
        if denom > 0.0:
            rhos[b] = cov / denom
    return rhos


def bootstrap_tier_b_mutually_wet_depth(
    tile_weights: np.ndarray,
    model_depth_m: np.ndarray,
    dem_m: np.ndarray,
    sfpuc_wse_navd88_m: np.ndarray,
    valid_land_mask: np.ndarray,
    tile_grid: np.ndarray,
    n_tiles: int,
    *,
    min_model_depth_m: float = 0.05,
    nodata_value: float = DEFAULT_NODATA,
) -> dict[str, Any]:
    """1 km tile spatial block bootstrap for Tier B mutually-wet depth metrics."""
    finite_dem = np.isfinite(dem_m) & (dem_m != nodata_value)
    finite_mod = np.isfinite(model_depth_m) & (model_depth_m != nodata_value)
    finite_obs = np.isfinite(sfpuc_wse_navd88_m)
    obs_depth_m = np.maximum(0.0, sfpuc_wse_navd88_m - dem_m)

    mw_mask = (
        valid_land_mask
        & finite_dem
        & finite_mod
        & finite_obs
        & (obs_depth_m >= min_model_depth_m)
        & (model_depth_m >= min_model_depth_m)
        & (tile_grid >= 0)
    )

    mod_all = model_depth_m[mw_mask].astype(np.float64)
    obs_all = obs_depth_m[mw_mask].astype(np.float64)
    tid_all = tile_grid[mw_mask]

    # Point estimates matching 03_validate_sf.compute_sfpuc_elevation_metrics
    diff_all = mod_all - obs_all
    rmse0 = float(np.sqrt(np.mean(diff_all**2))) if mod_all.size > 0 else float("nan")
    bias0 = float(np.mean(diff_all)) if mod_all.size > 0 else float("nan")
    r0 = (
        float(stats.pearsonr(mod_all, obs_all).statistic)
        if mod_all.size >= 3
        else float("nan")
    )
    rho0 = (
        float(stats.spearmanr(mod_all, obs_all).statistic)
        if mod_all.size >= 3
        else float("nan")
    )

    # Exact additive per-tile sufficient stats for RMSE, bias, Pearson r
    n_k = np.bincount(tid_all, minlength=n_tiles).astype(np.float64)
    sm_k = np.bincount(tid_all, weights=mod_all, minlength=n_tiles)
    so_k = np.bincount(tid_all, weights=obs_all, minlength=n_tiles)
    sm2_k = np.bincount(tid_all, weights=mod_all * mod_all, minlength=n_tiles)
    so2_k = np.bincount(tid_all, weights=obs_all * obs_all, minlength=n_tiles)
    smo_k = np.bincount(tid_all, weights=mod_all * obs_all, minlength=n_tiles)
    sd_k = np.bincount(tid_all, weights=diff_all, minlength=n_tiles)
    sd2_k = np.bincount(tid_all, weights=diff_all * diff_all, minlength=n_tiles)

    n_s = tile_weights @ n_k
    sm_s = tile_weights @ sm_k
    so_s = tile_weights @ so_k
    sm2_s = tile_weights @ sm2_k
    so2_s = tile_weights @ so2_k
    smo_s = tile_weights @ smo_k
    sd_s = tile_weights @ sd_k
    sd2_s = tile_weights @ sd2_k

    with np.errstate(divide="ignore", invalid="ignore"):
        rmse_s = np.where(n_s > 0, np.sqrt(np.maximum(0.0, sd2_s / n_s)), np.nan)
        bias_s = np.where(n_s > 0, sd_s / n_s, np.nan)
        cov_s = smo_s - (sm_s * so_s) / n_s
        vm_s = np.maximum(0.0, sm2_s - (sm_s * sm_s) / n_s)
        vo_s = np.maximum(0.0, so2_s - (so_s * so_s) / n_s)
        denom_s = np.sqrt(vm_s * vo_s)
        r_s = np.where((n_s >= 3) & (denom_s > 0), cov_s / denom_s, np.nan)

    # Group per-tile arrays for fast weighted Spearman rho
    order = np.argsort(tid_all, kind="mergesort")
    tid_sorted = tid_all[order]
    mod_sorted = mod_all[order]
    obs_sorted = obs_all[order]
    starts = np.searchsorted(tid_sorted, np.arange(n_tiles), side="left")
    ends = np.searchsorted(tid_sorted, np.arange(n_tiles), side="right")
    tile_mod = [mod_sorted[s:e] for s, e in zip(starts, ends, strict=True)]
    tile_obs = [obs_sorted[s:e] for s, e in zip(starts, ends, strict=True)]
    rho_s = _weighted_spearman_from_tiles(tile_weights, tile_mod, tile_obs)

    return {
        "n_mutually_wet_cells": int(mod_all.size),
        "rmse_m": summarize_bootstrap_samples(rmse0, rmse_s, decimals=4),
        "bias_m": summarize_bootstrap_samples(bias0, bias_s, decimals=4),
        "pearson_r": summarize_bootstrap_samples(r0, r_s, decimals=4),
        "spearman_rho": summarize_bootstrap_samples(rho0, rho_s, decimals=4),
    }


def bootstrap_tier_e_paired(
    tract_df_a: pd.DataFrame,
    tract_df_b: pd.DataFrame,
    val_mod: Any,
    null_mod: Any,
    *,
    n_replicates: int = DEFAULT_N_REPLICATES,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Tract-level paired bootstrap for Tier E NFIP associations (SFINCS vs null)."""
    # Align tracts by census_tract
    df_a = tract_df_a.sort_values("census_tract").reset_index(drop=True)
    df_b = tract_df_b.sort_values("census_tract").reset_index(drop=True)
    if not (df_a["census_tract"].to_numpy() == df_b["census_tract"].to_numpy()).all():
        raise ValueError("Tract IDs do not match between Arm A and Arm B")

    n_all = len(df_a)
    claims_all = df_a["claim_count"].to_numpy(dtype=float)
    valid_m2_all = df_a["valid_land_area_m2"].to_numpy(dtype=float)
    flood_a_all = df_a["flooded_land_area_m2"].to_numpy(dtype=float)
    flood_b_all = df_b["flooded_land_area_m2"].to_numpy(dtype=float)

    # Point estimates (all tracts for raw area; valid_land_area_m2 > 0 for norm & partial)
    tau_a0, _ = val_mod._safe_kendall(claims_all, flood_a_all)
    rho_a0, _ = val_mod._safe_spearman(claims_all, flood_a_all)
    tau_b0, _ = val_mod._safe_kendall(claims_all, flood_b_all)
    rho_b0, _ = val_mod._safe_spearman(claims_all, flood_b_all)

    norm_a = null_mod.compute_nfip_normalized_metrics(df_a, val_mod)
    norm_b = null_mod.compute_nfip_normalized_metrics(df_b, val_mod)

    pos_mask = valid_m2_all > 0.0
    claims_pos = claims_all[pos_mask]
    valid_m2_pos = valid_m2_all[pos_mask]
    valid_km2_pos = valid_m2_pos / 1e6
    cpk_pos = claims_pos / valid_km2_pos
    frac_a_pos = flood_a_all[pos_mask] / valid_m2_pos
    frac_b_pos = flood_b_all[pos_mask] / valid_m2_pos
    flood_a_pos = flood_a_all[pos_mask]
    flood_b_pos = flood_b_all[pos_mask]
    n_pos = int(claims_pos.size)

    rng = np.random.default_rng(seed)
    idx_all = rng.integers(0, n_all, size=(n_replicates, n_all))
    idx_pos = rng.integers(0, n_pos, size=(n_replicates, n_pos))

    tau_a_s = np.full(n_replicates, np.nan)
    tau_b_s = np.full(n_replicates, np.nan)
    rho_a_s = np.full(n_replicates, np.nan)
    rho_b_s = np.full(n_replicates, np.nan)

    norm_tau_a_s = np.full(n_replicates, np.nan)
    norm_tau_b_s = np.full(n_replicates, np.nan)
    norm_rho_a_s = np.full(n_replicates, np.nan)
    norm_rho_b_s = np.full(n_replicates, np.nan)

    part_a_s = np.full(n_replicates, np.nan)
    part_b_s = np.full(n_replicates, np.nan)

    for b in range(n_replicates):
        ia = idx_all[b]
        ca = claims_all[ia]
        ta, _ = val_mod._safe_kendall(ca, flood_a_all[ia])
        tb, _ = val_mod._safe_kendall(ca, flood_b_all[ia])
        ra, _ = val_mod._safe_spearman(ca, flood_a_all[ia])
        rb, _ = val_mod._safe_spearman(ca, flood_b_all[ia])
        if ta is not None:
            tau_a_s[b] = ta
        if tb is not None:
            tau_b_s[b] = tb
        if ra is not None:
            rho_a_s[b] = ra
        if rb is not None:
            rho_b_s[b] = rb

        ip = idx_pos[b]
        cpk = cpk_pos[ip]
        nta, _ = val_mod._safe_kendall(cpk, frac_a_pos[ip])
        ntb, _ = val_mod._safe_kendall(cpk, frac_b_pos[ip])
        nra, _ = val_mod._safe_spearman(cpk, frac_a_pos[ip])
        nrb, _ = val_mod._safe_spearman(cpk, frac_b_pos[ip])
        if nta is not None:
            norm_tau_a_s[b] = nta
        if ntb is not None:
            norm_tau_b_s[b] = ntb
        if nra is not None:
            norm_rho_a_s[b] = nra
        if nrb is not None:
            norm_rho_b_s[b] = nrb

        pa, _ = null_mod.compute_partial_spearman(
            claims_pos[ip], flood_a_pos[ip], valid_m2_pos[ip]
        )
        pb, _ = null_mod.compute_partial_spearman(
            claims_pos[ip], flood_b_pos[ip], valid_m2_pos[ip]
        )
        if pa is not None:
            part_a_s[b] = pa
        if pb is not None:
            part_b_s[b] = pb

    n_tau_a0 = norm_a["claims_per_km2_vs_flooded_fraction"]["kendall_tau_b"]
    n_tau_b0 = norm_b["claims_per_km2_vs_flooded_fraction"]["kendall_tau_b"]
    n_rho_a0 = norm_a["claims_per_km2_vs_flooded_fraction"]["spearman_rho"]
    n_rho_b0 = norm_b["claims_per_km2_vs_flooded_fraction"]["spearman_rho"]
    p_a0 = norm_a["partial_spearman_claims_vs_flooded_area_given_valid_land_area"][
        "spearman_rho"
    ]
    p_b0 = norm_b["partial_spearman_claims_vs_flooded_area_given_valid_land_area"][
        "spearman_rho"
    ]

    return {
        "n_tracts": n_all,
        "n_tracts_valid_land_gt_0": n_pos,
        "sfincs_normalized_and_partial": norm_a,
        "null_normalized_and_partial": norm_b,
        "claim_count_vs_flooded_land_area_m2": {
            "sfincs": {
                "kendall_tau_b": summarize_bootstrap_samples(
                    tau_a0, tau_a_s, decimals=4
                ),
                "spearman_rho": summarize_bootstrap_samples(
                    rho_a0, rho_a_s, decimals=4
                ),
            },
            "null_fillsink": {
                "kendall_tau_b": summarize_bootstrap_samples(
                    tau_b0, tau_b_s, decimals=4
                ),
                "spearman_rho": summarize_bootstrap_samples(
                    rho_b0, rho_b_s, decimals=4
                ),
            },
            "paired_delta": {
                "sign_convention": "sfincs minus null_fillsink",
                "kendall_tau_b": summarize_bootstrap_samples(
                    tau_a0 - tau_b0
                    if tau_a0 is not None and tau_b0 is not None
                    else None,
                    tau_a_s - tau_b_s,
                    decimals=4,
                    check_zero=True,
                ),
                "spearman_rho": summarize_bootstrap_samples(
                    rho_a0 - rho_b0
                    if rho_a0 is not None and rho_b0 is not None
                    else None,
                    rho_a_s - rho_b_s,
                    decimals=4,
                    check_zero=True,
                ),
            },
        },
        "claims_per_km2_vs_flooded_fraction": {
            "sfincs": {
                "kendall_tau_b": summarize_bootstrap_samples(
                    n_tau_a0, norm_tau_a_s, decimals=4
                ),
                "spearman_rho": summarize_bootstrap_samples(
                    n_rho_a0, norm_rho_a_s, decimals=4
                ),
            },
            "null_fillsink": {
                "kendall_tau_b": summarize_bootstrap_samples(
                    n_tau_b0, norm_tau_b_s, decimals=4
                ),
                "spearman_rho": summarize_bootstrap_samples(
                    n_rho_b0, norm_rho_b_s, decimals=4
                ),
            },
            "paired_delta": {
                "sign_convention": "sfincs minus null_fillsink",
                "kendall_tau_b": summarize_bootstrap_samples(
                    n_tau_a0 - n_tau_b0
                    if n_tau_a0 is not None and n_tau_b0 is not None
                    else None,
                    norm_tau_a_s - norm_tau_b_s,
                    decimals=4,
                    check_zero=True,
                ),
                "spearman_rho": summarize_bootstrap_samples(
                    n_rho_a0 - n_rho_b0
                    if n_rho_a0 is not None and n_rho_b0 is not None
                    else None,
                    norm_rho_a_s - norm_rho_b_s,
                    decimals=4,
                    check_zero=True,
                ),
            },
        },
        "partial_spearman_claims_vs_flooded_area_given_valid_land_area": {
            "sfincs": summarize_bootstrap_samples(p_a0, part_a_s, decimals=4),
            "null_fillsink": summarize_bootstrap_samples(p_b0, part_b_s, decimals=4),
            "paired_delta": {
                "sign_convention": "sfincs minus null_fillsink",
                "spearman_rho": summarize_bootstrap_samples(
                    p_a0 - p_b0 if p_a0 is not None and p_b0 is not None else None,
                    part_a_s - part_b_s,
                    decimals=4,
                    check_zero=True,
                ),
            },
        },
    }


def _downscale_nc(
    nc_path: Path,
    src_transform: Affine,
    project_crs: str,
    dem_m: np.ndarray,
    dst_transform: Affine,
    dem_nodata: float,
    val_mod: Any,
) -> np.ndarray:
    with xr.open_dataset(nc_path) as ds:
        zsmax_da = ds["zsmax"]
        if "timemax" in zsmax_da.dims:
            zsmax_da = zsmax_da.isel(timemax=-1)
        zsmax = np.asarray(zsmax_da.values, dtype=np.float32)
    return val_mod.downscale_zsmax_to_depth_m(
        zsmax_south_up=zsmax,
        src_transform=src_transform,
        src_crs=project_crs,
        dem_m=dem_m,
        dst_transform=dst_transform,
        dst_crs=project_crs,
        dem_nodata=dem_nodata,
    )


def _load_scenario_depth(
    scenario_id: str,
    processed_dir: Path,
    runs_dir: Path,
    src_transform: Affine,
    project_crs: str,
    dem_m: np.ndarray,
    dst_transform: Affine,
    dem_nodata: float,
    val_mod: Any,
) -> np.ndarray:
    tif_path = processed_dir / f"{scenario_id}_depth_2m.tif"
    if tif_path.exists():
        with rasterio.open(tif_path) as src:
            val_mod.assert_crs_equals(src.crs, project_crs, str(tif_path))
            return src.read(1)
    nc_path = runs_dir / scenario_id / "sfincs_map.nc"
    if not nc_path.exists():
        raise FileNotFoundError(
            f"Neither {tif_path} nor {nc_path} found for {scenario_id}"
        )
    return _downscale_nc(
        nc_path, src_transform, project_crs, dem_m, dst_transform, dem_nodata, val_mod
    )


def run_bootstrap_ci(
    config_path: Path = DEFAULT_CONFIG,
    benchmark_dir: Path = DEFAULT_BENCHMARK,
    null_bare_tif: Path = DEFAULT_NULL_BARE_TIF,
    null_bare_json: Path = DEFAULT_NULL_BARE_JSON,
    null_tif: Path = DEFAULT_NULL_TIF,
    null_json: Path = DEFAULT_NULL_JSON,
    sweep_d2p5_dir: Path = DEFAULT_SWEEP_D2P5_DIR,
    output_json: Path = DEFAULT_OUTPUT_JSON,
    *,
    n_replicates: int = DEFAULT_N_REPLICATES,
    seed: int = DEFAULT_SEED,
    point_block_m: float = DEFAULT_POINT_BLOCK_M,
    tier_b_tile_m: float = DEFAULT_TIER_B_TILE_M,
) -> dict[str, Any]:
    """Run all spatial block bootstraps, paired comparisons, and Tier E normalization."""
    t0 = time.perf_counter()
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    val_mod = _load_module("03_validate_sf.py", "validate_sf_mod")
    null_mod = _load_module("07_null_baseline.py", "null_baseline_mod")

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
    null_bare_scores = json.loads(null_bare_json.read_text(encoding="utf-8"))
    null_bare_matched_thr = float(
        null_bare_scores["rescore_metrics"]["tier_b_sfpuc"]["area_matched_100yr_rain"][
            "matched_threshold_m"
        ]
    )

    with rasterio.open(null_tif) as src:
        val_mod.assert_crs_equals(src.crs, project_crs, str(null_tif))
        null_depth_m = src.read(1)
        null_nodata = float(src.nodata) if src.nodata is not None else DEFAULT_NODATA

    null_scores = json.loads(null_json.read_text(encoding="utf-8"))
    null_matched_thr = float(
        null_scores["rescore_metrics"]["tier_b_sfpuc"]["area_matched_100yr_rain"][
            "matched_threshold_m"
        ]
    )

    # ------------------------------------------------------------------
    # 1. Tier B (SFPUC) 1 km tile spatial block bootstrap
    # ------------------------------------------------------------------
    t_tb = time.perf_counter()
    rain100_depth_m = _load_scenario_depth(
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
    slr0_depth_m = _load_scenario_depth(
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

    sfpuc_gdf = gpd.read_file(
        benchmark_dir / "tier_b_sfpuc" / "sfpuc_100yr_flood_risk.gpkg"
    ).to_crs(project_crs)
    sfpuc_mask = val_mod.rasterize_benchmark_polygons(
        sfpuc_gdf, dem_m.shape, dst_transform
    )

    tile_px = max(1, round(tier_b_tile_m / cell_size_m))
    tile_grid, n_tiles = build_tier_b_tile_index(land_valid_mask, tile_px)
    rng_tb = np.random.default_rng(seed)
    tile_draws = rng_tb.integers(0, n_tiles, size=(n_replicates, n_tiles))
    tile_weights = np.zeros((n_replicates, n_tiles), dtype=np.float64)
    for b in range(n_replicates):
        tile_weights[b] = np.bincount(tile_draws[b], minlength=n_tiles)

    def _masks_for(depth_m: np.ndarray, thr: float) -> tuple[np.ndarray, np.ndarray]:
        raw_m = (depth_m != dem_nodata) & np.isfinite(depth_m) & (depth_m >= thr)
        filt_m = val_mod.filter_deep_and_contiguous_mask(
            depth_m, land_valid_mask, cell_area_m2, thr, HALF_BLOCK_AREA_M2
        )
        return raw_m, filt_m

    tb_arms_specs = [
        ("sfincs_100yr_rain", rain100_depth_m, 0.1524),
        ("sfincs_100yr_slr0ft", slr0_depth_m, 0.1524),
        ("null_bare_area_matched", null_bare_depth_m, null_bare_matched_thr),
        ("null_bare_native_0p1524m", null_bare_depth_m, 0.1524),
        ("null_area_matched", null_depth_m, null_matched_thr),
        ("null_native_0p1524m", null_depth_m, 0.1524),
    ]

    # Check whether d2p5 sweep outputs are on disk
    d2p5_100yr_nc = sweep_d2p5_dir / "sf_citywide_100yr_slr0ft" / "sfincs_map.nc"
    d2p5_cal_events = ("ar_20211024", "ar_20221231", "ar_20230109")
    d2p5_event_ncs = {
        ev_id: sweep_d2p5_dir / f"sf_citywide_{ev_id}" / "sfincs_map.nc"
        for ev_id in d2p5_cal_events
    }
    d2p5_available = d2p5_100yr_nc.exists() and all(
        p.exists() for p in d2p5_event_ncs.values()
    )
    if d2p5_available:
        d2p5_slr0_depth_m = _downscale_nc(
            d2p5_100yr_nc,
            src_transform,
            project_crs,
            dem_m,
            dst_transform,
            dem_nodata,
            val_mod,
        )
        tb_arms_specs.append(("sfincs_d2p5_100yr_slr0ft", d2p5_slr0_depth_m, 0.1524))

    tb_pts: dict[str, dict[str, dict[str, float]]] = {}
    tb_samps: dict[str, dict[str, dict[str, np.ndarray]]] = {}
    tb_summary: dict[str, Any] = {}
    for arm_name, arr, thr in tb_arms_specs:
        raw_m, filt_m = _masks_for(arr, thr)
        tp_r, fp_r, fn_r = compute_tile_contingency(
            raw_m, sfpuc_mask, tile_grid, n_tiles
        )
        tp_f, fp_f, fn_f = compute_tile_contingency(
            filt_m, sfpuc_mask, tile_grid, n_tiles
        )
        p_raw, s_raw = bootstrap_tier_b_contingency(tile_weights, tp_r, fp_r, fn_r)
        p_flt, s_flt = bootstrap_tier_b_contingency(tile_weights, tp_f, fp_f, fn_f)
        tb_pts[arm_name] = {"raw": p_raw, "filtered": p_flt}
        tb_samps[arm_name] = {"raw": s_raw, "filtered": s_flt}
        tb_summary[arm_name] = {
            "depth_threshold_m": round(float(thr), 6),
            "raw": {
                k: summarize_bootstrap_samples(p_raw[k], s_raw[k], decimals=4)
                for k in ("hit_rate", "false_alarm_ratio", "csi")
            },
            "deep_and_contiguous_5574m2": {
                k: summarize_bootstrap_samples(p_flt[k], s_flt[k], decimals=4)
                for k in ("hit_rate", "false_alarm_ratio", "csi")
            },
        }

    def _paired_tb(arm_a: str, arm_b: str) -> dict[str, Any]:
        out: dict[str, Any] = {"sign_convention": f"{arm_a} minus {arm_b}"}
        for mode_key, out_key in (
            ("raw", "raw"),
            ("filtered", "deep_and_contiguous_5574m2"),
        ):
            out[out_key] = {
                m: summarize_bootstrap_samples(
                    tb_pts[arm_a][mode_key][m] - tb_pts[arm_b][mode_key][m],
                    tb_samps[arm_a][mode_key][m] - tb_samps[arm_b][mode_key][m],
                    decimals=4,
                    check_zero=True,
                )
                for m in ("hit_rate", "false_alarm_ratio", "csi")
            }
        return out

    tb_paired: dict[str, Any] = {
        "sfincs_100yr_rain_vs_null_bare_area_matched": _paired_tb(
            "sfincs_100yr_rain", "null_bare_area_matched"
        ),
        "sfincs_100yr_slr0ft_vs_null_bare_area_matched": _paired_tb(
            "sfincs_100yr_slr0ft", "null_bare_area_matched"
        ),
        "sfincs_100yr_rain_vs_null_area_matched": _paired_tb(
            "sfincs_100yr_rain", "null_area_matched"
        ),
        "sfincs_100yr_slr0ft_vs_null_area_matched": _paired_tb(
            "sfincs_100yr_slr0ft", "null_area_matched"
        ),
    }
    if d2p5_available:
        tb_paired["sfincs_d5p0_vs_d2p5_100yr_slr0ft"] = _paired_tb(
            "sfincs_100yr_slr0ft", "sfincs_d2p5_100yr_slr0ft"
        )

    # Tier B mutually-wet depth bootstrap (wppz-u2hi)
    elev_path = benchmark_dir / "tier_b_sfpuc" / "sfpuc_flood_elevations_2024.gpkg"
    elev_utm = gpd.read_file(elev_path).to_crs(project_crs)
    cmin = elev_utm["contourmin"].astype(float)
    cmax = elev_utm["contourmax"].astype(float)
    offset_ft = (
        float(elev_utm["sfcd_to_navd88_ft"].iloc[0])
        if "sfcd_to_navd88_ft" in elev_utm.columns
        else val_mod.SFCD_TO_NAVD88_FT
    )
    elev_utm["wse_navd88_upper_m"] = (cmax + offset_ft) * val_mod.FT_TO_M
    elev_utm["wse_navd88_mid_m"] = (0.5 * (cmin + cmax) + offset_ft) * val_mod.FT_TO_M

    def _rasterize_wse(col: str) -> np.ndarray:
        shapes = [
            (geom, float(v))
            for geom, v in zip(elev_utm.geometry, elev_utm[col], strict=True)
            if geom is not None and not geom.is_empty and np.isfinite(v)
        ]
        return rasterize(
            shapes=shapes,
            out_shape=dem_m.shape,
            transform=dst_transform,
            fill=np.nan,
            dtype="float32",
        )

    wse_upper = _rasterize_wse("wse_navd88_upper_m")
    wse_mid = _rasterize_wse("wse_navd88_mid_m")

    tb_depth_ci = {
        "sfincs_100yr_rain": {
            "raw_rounded_up_contourmax": bootstrap_tier_b_mutually_wet_depth(
                tile_weights,
                rain100_depth_m,
                dem_m,
                wse_upper,
                land_valid_mask,
                tile_grid,
                n_tiles,
                nodata_value=dem_nodata,
            ),
            "approx_rounding_corrected_midpoint": bootstrap_tier_b_mutually_wet_depth(
                tile_weights,
                rain100_depth_m,
                dem_m,
                wse_mid,
                land_valid_mask,
                tile_grid,
                n_tiles,
                nodata_value=dem_nodata,
            ),
        },
        "sfincs_100yr_slr0ft": {
            "raw_rounded_up_contourmax": bootstrap_tier_b_mutually_wet_depth(
                tile_weights,
                slr0_depth_m,
                dem_m,
                wse_upper,
                land_valid_mask,
                tile_grid,
                n_tiles,
                nodata_value=dem_nodata,
            ),
            "approx_rounding_corrected_midpoint": bootstrap_tier_b_mutually_wet_depth(
                tile_weights,
                slr0_depth_m,
                dem_m,
                wse_mid,
                land_valid_mask,
                tile_grid,
                n_tiles,
                nodata_value=dem_nodata,
            ),
        },
    }
    print(f"[08_bootstrap_ci] Tier B done in {time.perf_counter() - t_tb:.1f}s")

    # ------------------------------------------------------------------
    # 2. Point tiers (Tier D 311, Tier C dispatches): SFINCS vs null
    # ------------------------------------------------------------------
    t_pt = time.perf_counter()
    land_ctrl, row_ctrl = val_mod.load_benchmark_controls(benchmark_dir, project_crs)
    events_df = pd.read_csv(benchmark_dir / "storm_events.csv")
    radii = (0.0, 25.0)

    # Pre-sample both null baselines at control points once (static rasters!)
    null_bare_ctrl_land = val_mod.sample_max_depth_within_buffers(
        null_bare_depth_m,
        dst_transform,
        null_bare_nodata,
        land_ctrl[0],
        land_ctrl[1],
        radii,
    )
    null_bare_ctrl_row = val_mod.sample_max_depth_within_buffers(
        null_bare_depth_m,
        dst_transform,
        null_bare_nodata,
        row_ctrl[0],
        row_ctrl[1],
        radii,
    )
    null_ctrl_land = val_mod.sample_max_depth_within_buffers(
        null_depth_m, dst_transform, null_nodata, land_ctrl[0], land_ctrl[1], radii
    )
    null_ctrl_row = val_mod.sample_max_depth_within_buffers(
        null_depth_m, dst_transform, null_nodata, row_ctrl[0], row_ctrl[1], radii
    )

    tier_d_row_bare_events: list[dict[str, Any]] = []
    tier_d_land_bare_events: list[dict[str, Any]] = []
    tier_c_row_bare_events: list[dict[str, Any]] = []
    tier_c_land_bare_events: list[dict[str, Any]] = []

    tier_d_row_events: list[dict[str, Any]] = []
    tier_d_land_events: list[dict[str, Any]] = []
    tier_c_row_events: list[dict[str, Any]] = []
    tier_c_land_events: list[dict[str, Any]] = []

    # Optional d2p5 paired 3-AR calibration lists
    d2p5_d_row_events: list[dict[str, Any]] = []
    d2p5_c_row_events: list[dict[str, Any]] = []

    for _, row in events_df.iterrows():
        ev_id = str(row["event_id"])
        scen_id = str(row["scenario_id"])
        ar_depth = _load_scenario_depth(
            scen_id,
            processed_dir,
            runs_dir,
            src_transform,
            project_crs,
            dem_m,
            dst_transform,
            dem_nodata,
            val_mod,
        )

        sf_ctrl_land = val_mod.sample_max_depth_within_buffers(
            ar_depth, dst_transform, dem_nodata, land_ctrl[0], land_ctrl[1], radii
        )
        sf_ctrl_row = val_mod.sample_max_depth_within_buffers(
            ar_depth, dst_transform, dem_nodata, row_ctrl[0], row_ctrl[1], radii
        )

        # Tier D (311)
        pts_311 = gpd.read_file(benchmark_dir / str(row["tier_d_file"])).to_crs(
            project_crs
        )
        _, xs_d, ys_d = val_mod.extract_valid_land_points(
            pts_311, land_valid_mask, dst_transform
        )
        sf_d_pts = val_mod.sample_max_depth_within_buffers(
            ar_depth, dst_transform, dem_nodata, xs_d, ys_d, radii
        )
        null_bare_d_pts = val_mod.sample_max_depth_within_buffers(
            null_bare_depth_m, dst_transform, null_bare_nodata, xs_d, ys_d, radii
        )
        null_d_pts = val_mod.sample_max_depth_within_buffers(
            null_depth_m, dst_transform, null_nodata, xs_d, ys_d, radii
        )
        tier_d_row_bare_events.append(
            {
                "id": ev_id,
                "xs_pts": xs_d,
                "ys_pts": ys_d,
                "xs_ctrl": row_ctrl[0],
                "ys_ctrl": row_ctrl[1],
                "arm_a_pts": sf_d_pts,
                "arm_a_ctrl": sf_ctrl_row,
                "arm_b_pts": null_bare_d_pts,
                "arm_b_ctrl": null_bare_ctrl_row,
            }
        )
        tier_d_land_bare_events.append(
            {
                "id": ev_id,
                "xs_pts": xs_d,
                "ys_pts": ys_d,
                "xs_ctrl": land_ctrl[0],
                "ys_ctrl": land_ctrl[1],
                "arm_a_pts": sf_d_pts,
                "arm_a_ctrl": sf_ctrl_land,
                "arm_b_pts": null_bare_d_pts,
                "arm_b_ctrl": null_bare_ctrl_land,
            }
        )
        tier_d_row_events.append(
            {
                "id": ev_id,
                "xs_pts": xs_d,
                "ys_pts": ys_d,
                "xs_ctrl": row_ctrl[0],
                "ys_ctrl": row_ctrl[1],
                "arm_a_pts": sf_d_pts,
                "arm_a_ctrl": sf_ctrl_row,
                "arm_b_pts": null_d_pts,
                "arm_b_ctrl": null_ctrl_row,
            }
        )
        tier_d_land_events.append(
            {
                "id": ev_id,
                "xs_pts": xs_d,
                "ys_pts": ys_d,
                "xs_ctrl": land_ctrl[0],
                "ys_ctrl": land_ctrl[1],
                "arm_a_pts": sf_d_pts,
                "arm_a_ctrl": sf_ctrl_land,
                "arm_b_pts": null_d_pts,
                "arm_b_ctrl": null_ctrl_land,
            }
        )

        # Tier C (Dispatches)
        pts_c = gpd.read_file(benchmark_dir / str(row["tier_c_file"])).to_crs(
            project_crs
        )
        _, xs_c, ys_c = val_mod.extract_valid_land_points(
            pts_c, land_valid_mask, dst_transform
        )
        sf_c_pts = val_mod.sample_max_depth_within_buffers(
            ar_depth, dst_transform, dem_nodata, xs_c, ys_c, radii
        )
        null_bare_c_pts = val_mod.sample_max_depth_within_buffers(
            null_bare_depth_m, dst_transform, null_bare_nodata, xs_c, ys_c, radii
        )
        null_c_pts = val_mod.sample_max_depth_within_buffers(
            null_depth_m, dst_transform, null_nodata, xs_c, ys_c, radii
        )
        tier_c_row_bare_events.append(
            {
                "id": ev_id,
                "xs_pts": xs_c,
                "ys_pts": ys_c,
                "xs_ctrl": row_ctrl[0],
                "ys_ctrl": row_ctrl[1],
                "arm_a_pts": sf_c_pts,
                "arm_a_ctrl": sf_ctrl_row,
                "arm_b_pts": null_bare_c_pts,
                "arm_b_ctrl": null_bare_ctrl_row,
            }
        )
        tier_c_land_bare_events.append(
            {
                "id": ev_id,
                "xs_pts": xs_c,
                "ys_pts": ys_c,
                "xs_ctrl": land_ctrl[0],
                "ys_ctrl": land_ctrl[1],
                "arm_a_pts": sf_c_pts,
                "arm_a_ctrl": sf_ctrl_land,
                "arm_b_pts": null_bare_c_pts,
                "arm_b_ctrl": null_bare_ctrl_land,
            }
        )
        tier_c_row_events.append(
            {
                "id": ev_id,
                "xs_pts": xs_c,
                "ys_pts": ys_c,
                "xs_ctrl": row_ctrl[0],
                "ys_ctrl": row_ctrl[1],
                "arm_a_pts": sf_c_pts,
                "arm_a_ctrl": sf_ctrl_row,
                "arm_b_pts": null_c_pts,
                "arm_b_ctrl": null_ctrl_row,
            }
        )
        tier_c_land_events.append(
            {
                "id": ev_id,
                "xs_pts": xs_c,
                "ys_pts": ys_c,
                "xs_ctrl": land_ctrl[0],
                "ys_ctrl": land_ctrl[1],
                "arm_a_pts": sf_c_pts,
                "arm_a_ctrl": sf_ctrl_land,
                "arm_b_pts": null_c_pts,
                "arm_b_ctrl": null_ctrl_land,
            }
        )

        # Optional d2p5 paired 3-AR calibration
        if d2p5_available and ev_id in d2p5_event_ncs:
            d2p5_ar_depth = _downscale_nc(
                d2p5_event_ncs[ev_id],
                src_transform,
                project_crs,
                dem_m,
                dst_transform,
                dem_nodata,
                val_mod,
            )
            d2p5_ctrl_row = val_mod.sample_max_depth_within_buffers(
                d2p5_ar_depth,
                dst_transform,
                dem_nodata,
                row_ctrl[0],
                row_ctrl[1],
                (25.0,),
            )
            d2p5_d_pts = val_mod.sample_max_depth_within_buffers(
                d2p5_ar_depth, dst_transform, dem_nodata, xs_d, ys_d, (25.0,)
            )
            d2p5_c_pts = val_mod.sample_max_depth_within_buffers(
                d2p5_ar_depth, dst_transform, dem_nodata, xs_c, ys_c, (25.0,)
            )
            d2p5_d_row_events.append(
                {
                    "id": ev_id,
                    "xs_pts": xs_d,
                    "ys_pts": ys_d,
                    "xs_ctrl": row_ctrl[0],
                    "ys_ctrl": row_ctrl[1],
                    "arm_a_pts": {25.0: sf_d_pts[25.0]},
                    "arm_a_ctrl": {25.0: sf_ctrl_row[25.0]},
                    "arm_b_pts": d2p5_d_pts,
                    "arm_b_ctrl": d2p5_ctrl_row,
                }
            )
            d2p5_c_row_events.append(
                {
                    "id": ev_id,
                    "xs_pts": xs_c,
                    "ys_pts": ys_c,
                    "xs_ctrl": row_ctrl[0],
                    "ys_ctrl": row_ctrl[1],
                    "arm_a_pts": {25.0: sf_c_pts[25.0]},
                    "arm_a_ctrl": {25.0: sf_ctrl_row[25.0]},
                    "arm_b_pts": d2p5_c_pts,
                    "arm_b_ctrl": d2p5_ctrl_row,
                }
            )

    tier_d_ci = {
        "right_of_way_controls": bootstrap_point_ensemble(
            tier_d_row_bare_events,
            radii_m=radii,
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_bare_earth",
        ),
        "valid_land_controls": bootstrap_point_ensemble(
            tier_d_land_bare_events,
            radii_m=radii,
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_bare_earth",
        ),
    }

    tier_d_raised_ci = {
        "right_of_way_controls": bootstrap_point_ensemble(
            tier_d_row_events,
            radii_m=radii,
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_fillsink",
        ),
        "valid_land_controls": bootstrap_point_ensemble(
            tier_d_land_events,
            radii_m=radii,
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_fillsink",
        ),
    }

    tier_c_ci = {
        "right_of_way_controls": bootstrap_point_ensemble(
            tier_c_row_bare_events,
            radii_m=radii,
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_bare_earth",
        ),
        "valid_land_controls": bootstrap_point_ensemble(
            tier_c_land_bare_events,
            radii_m=radii,
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_bare_earth",
        ),
    }

    tier_c_raised_ci = {
        "right_of_way_controls": bootstrap_point_ensemble(
            tier_c_row_events,
            radii_m=radii,
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_fillsink",
        ),
        "valid_land_controls": bootstrap_point_ensemble(
            tier_c_land_events,
            radii_m=radii,
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_fillsink",
        ),
    }

    # Block-size sensitivity check at 250 m and 1,000 m (pooled 25 m RoW lift & AUC only)
    block_sensitivity: dict[str, Any] = {}
    for b_m in (250.0, 1000.0):
        key = f"{int(b_m)}m"
        td_sens = bootstrap_point_ensemble(
            tier_d_row_bare_events,
            radii_m=(25.0,),
            block_size_m=b_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_bare_earth",
        )
        tc_sens = bootstrap_point_ensemble(
            tier_c_row_bare_events,
            radii_m=(25.0,),
            block_size_m=b_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="sfincs",
            arm_b_key="null_bare_earth",
        )
        block_sensitivity[key] = {
            "block_size_m": b_m,
            "tier_d_311_pooled_25m_row": td_sens["pooled"]["25m"],
            "tier_c_dispatches_pooled_25m_row": tc_sens["pooled"]["25m"],
        }

    # Drainage 5.0 vs 2.5 mm/hr paired comparison
    drainage_paired: dict[str, Any]
    if d2p5_available:
        d2p5_td_boot = bootstrap_point_ensemble(
            d2p5_d_row_events,
            radii_m=(25.0,),
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="d5p0",
            arm_b_key="d2p5",
        )
        d2p5_tc_boot = bootstrap_point_ensemble(
            d2p5_c_row_events,
            radii_m=(25.0,),
            block_size_m=point_block_m,
            n_replicates=n_replicates,
            seed=seed,
            arm_a_key="d5p0",
            arm_b_key="d2p5",
        )
        drainage_paired = {
            "status": "completed",
            "sign_convention": "d5p0 (5.0 mm/hr default) minus d2p5 (2.5 mm/hr)",
            "calibration_events": list(d2p5_cal_events),
            "tier_b_100yr_slr0ft": tb_paired["sfincs_d5p0_vs_d2p5_100yr_slr0ft"],
            "tier_d_311_3ar_25m_row": d2p5_td_boot,
            "tier_c_dispatches_3ar_25m_row": d2p5_tc_boot,
        }
    else:
        drainage_paired = {
            "status": "skipped",
            "reason": f"Required d2p5 sfincs_map.nc outputs not found in {sweep_d2p5_dir}",
        }
    print(f"[08_bootstrap_ci] Point tiers done in {time.perf_counter() - t_pt:.1f}s")

    # ------------------------------------------------------------------
    # 3. Tier E (NFIP) normalization + tract-level paired bootstrap
    # ------------------------------------------------------------------
    t_te = time.perf_counter()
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
    tract_df_null_bare = val_mod.compute_tract_building_exposure(
        tracts_gdf_utm=tracts_utm,
        buildings_gdf_utm=bldgs_utm,
        modeled_depth_m=null_bare_depth_m,
        valid_land_mask=land_valid_mask,
        transform=dst_transform,
        depth_threshold_m=0.05,
        nodata_value=null_bare_nodata,
    )
    tract_df_null = val_mod.compute_tract_building_exposure(
        tracts_gdf_utm=tracts_utm,
        buildings_gdf_utm=bldgs_utm,
        modeled_depth_m=null_depth_m,
        valid_land_mask=land_valid_mask,
        transform=dst_transform,
        depth_threshold_m=0.05,
        nodata_value=null_nodata,
    )
    tier_e_ci = bootstrap_tier_e_paired(
        tract_df_sf,
        tract_df_null_bare,
        val_mod,
        null_mod,
        n_replicates=n_replicates,
        seed=seed,
    )
    tier_e_raised_ci = bootstrap_tier_e_paired(
        tract_df_sf,
        tract_df_null,
        val_mod,
        null_mod,
        n_replicates=n_replicates,
        seed=seed,
    )
    print(f"[08_bootstrap_ci] Tier E done in {time.perf_counter() - t_te:.1f}s")

    total_elapsed = time.perf_counter() - t0
    payload: dict[str, Any] = {
        "benchmark_version": benchmark_dir.name,
        "model_version": "v0.7.0",
        "primary_null_baseline_version": "null_fillsink_bare_v0.7.0",
        "null_baseline_version": "null_fillsink_v0.7.0",
        "generated_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "runtime_seconds": round(total_elapsed, 2),
        "bootstrap_spec": {
            "n_replicates": int(n_replicates),
            "seed": int(seed),
            "ci_level": 0.95,
            "ci_method": "percentile (2.5th, 97.5th)",
            "point_block_size_m": float(point_block_m),
            "point_block_sensitivity_m": [250.0, 1000.0],
            "tier_b_tile_size_m": float(tier_b_tile_m),
            "tier_b_n_valid_tiles": int(n_tiles),
            "tier_e_unit": "census_tract (paired resampling with replacement)",
        },
        "tier_b_sfpuc": {
            "tile_size_m": float(tier_b_tile_m),
            "n_valid_tiles": int(n_tiles),
            "arms": tb_summary,
            "paired_deltas": tb_paired,
            "mutually_wet_depth_wppz_u2hi": tb_depth_ci,
        },
        "tier_d_311": tier_d_ci,
        "tier_d_311_building_raised": tier_d_raised_ci,
        "tier_c_dispatches": tier_c_ci,
        "tier_c_dispatches_building_raised": tier_c_raised_ci,
        "block_size_sensitivity": block_sensitivity,
        "tier_e_nfip": tier_e_ci,
        "tier_e_nfip_building_raised": tier_e_raised_ci,
        "drainage_5p0_vs_2p5_paired": drainage_paired,
    }

    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"[08_bootstrap_ci] Total runtime {total_elapsed:.1f}s -> {output_json}")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compute spatial block bootstrap CIs and paired deltas on benchmark/sf_v1."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--benchmark", type=Path, default=DEFAULT_BENCHMARK)
    parser.add_argument("--null-bare-tif", type=Path, default=DEFAULT_NULL_BARE_TIF)
    parser.add_argument("--null-bare-json", type=Path, default=DEFAULT_NULL_BARE_JSON)
    parser.add_argument("--null-tif", type=Path, default=DEFAULT_NULL_TIF)
    parser.add_argument("--null-json", type=Path, default=DEFAULT_NULL_JSON)
    parser.add_argument("--sweep-d2p5-dir", type=Path, default=DEFAULT_SWEEP_D2P5_DIR)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_OUTPUT_JSON)
    parser.add_argument("--n-replicates", type=int, default=DEFAULT_N_REPLICATES)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--point-block-m", type=float, default=DEFAULT_POINT_BLOCK_M)
    parser.add_argument("--tier-b-tile-m", type=float, default=DEFAULT_TIER_B_TILE_M)
    args = parser.parse_args()
    run_bootstrap_ci(
        config_path=args.config,
        benchmark_dir=args.benchmark,
        null_bare_tif=args.null_bare_tif,
        null_bare_json=args.null_bare_json,
        null_tif=args.null_tif,
        null_json=args.null_json,
        sweep_d2p5_dir=args.sweep_d2p5_dir,
        output_json=args.output_json,
        n_replicates=args.n_replicates,
        seed=args.seed,
        point_block_m=args.point_block_m,
        tier_b_tile_m=args.tier_b_tile_m,
    )


if __name__ == "__main__":
    main()
