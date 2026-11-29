"""Verify a fresh benchmark scoring run against reference_scores_v0.6.1.json.

Diffs all headline metrics across Tiers A-E and Groundsource while skipping
known non-reproducible fields (e.g., neighborhood_breakdown, top_missed_clusters,
timestamps, and local file paths). Exits 0 on exact match, 1 on any diff.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent


def _compare_values(
    name: str,
    actual: Any,
    expected: Any,
    *,
    tol: float,
    diffs: list[str],
) -> None:
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        if not math.isclose(float(actual), float(expected), rel_tol=0.0, abs_tol=tol):
            diffs.append(f"{name}: got {actual}, expected {expected}")
    elif actual != expected:
        diffs.append(f"{name}: got {actual!r}, expected {expected!r}")


def _check_buffer_metrics(
    prefix: str,
    actual_bufs: list[dict[str, Any]],
    expected_bufs: list[dict[str, Any]],
    *,
    tol: float,
    diffs: list[str],
    flat_keys: tuple[str, ...] = (),
) -> None:
    if len(actual_bufs) != len(expected_bufs):
        diffs.append(
            f"{prefix}.len: got {len(actual_bufs)}, expected {len(expected_bufs)}"
        )
        return
    for b_act, b_exp in zip(actual_bufs, expected_bufs, strict=True):
        r = b_exp["radius_m"]
        if flat_keys:
            for k in flat_keys:
                _compare_values(
                    f"{prefix}.{r}m.{k}",
                    b_act.get(k),
                    b_exp.get(k),
                    tol=tol,
                    diffs=diffs,
                )
            continue
        for k_auc in ("ar_roc_auc", "ar_roc_auc_weighted"):
            if k_auc in b_exp:
                _compare_values(
                    f"{prefix}.{r}m.{k_auc}",
                    b_act.get(k_auc),
                    b_exp[k_auc],
                    tol=tol,
                    diffs=diffs,
                )
        for thr, thr_exp in b_exp.get("thresholds", {}).items():
            thr_act = b_act.get("thresholds", {}).get(thr, {})
            for k in ("capture_rate", "control_rate", "lift"):
                _compare_values(
                    f"{prefix}.{r}m.{thr}.{k}",
                    thr_act.get(k),
                    thr_exp.get(k),
                    tol=tol,
                    diffs=diffs,
                )


def compare_benchmark_to_reference(
    bm_metrics: Mapping[str, Any],
    ref_payload: Mapping[str, Any],
    *,
    tol: float = 1e-6,
) -> list[str]:
    """Compare benchmark validation JSON against reference_scores_v0.6.1.json."""
    diffs: list[str] = []
    ref = ref_payload["rescore_metrics"]
    ref_ta = ref_payload.get("tier_a_presidio_qa", {})

    # 1. Tier B: SFPUC 100-yr SLR 0/1/3/5 ft, area_sensitivity, and wppz-u2hi
    bm_tb = bm_metrics.get("tier_b_sfpuc", {})
    ref_tb = ref.get("tier_b_sfpuc", {})
    for slr in ("0ft", "1ft", "3ft", "5ft"):
        slr_act = bm_tb.get("slr_comparison", {}).get(slr, {})
        slr_exp = ref_tb.get("slr_comparison", {}).get(slr, {})
        for mode in ("raw", "deep_and_contiguous_5574m2"):
            for k in ("hit_rate", "false_alarm_ratio", "csi"):
                _compare_values(
                    f"TierB.{slr}.{mode}.{k}",
                    slr_act.get(mode, {}).get(k),
                    slr_exp.get(mode, {}).get(k),
                    tol=tol,
                    diffs=diffs,
                )
        for side in ("inside_benchmark", "outside_benchmark"):
            _compare_values(
                f"TierB.{slr}.{side}.mean_m",
                slr_act.get("depth_diagnostics", {}).get(side, {}).get("mean_m"),
                slr_exp.get("depth_diagnostics", {}).get(side, {}).get("mean_m"),
                tol=tol,
                diffs=diffs,
            )
        if "area_sensitivity" in slr_exp:
            for area_key, area_exp in slr_exp["area_sensitivity"].items():
                area_act = slr_act.get("area_sensitivity", {}).get(area_key, {})
                for k in ("hit_rate", "false_alarm_ratio", "csi"):
                    _compare_values(
                        f"TierB.{slr}.area_sens.{area_key}.{k}",
                        area_act.get(k),
                        area_exp.get(k),
                        tol=tol,
                        diffs=diffs,
                    )

    for mode in ("raw_rounded_up_contourmax", "approx_rounding_corrected_midpoint"):
        exp_m = ref_tb.get("flood_elevations_2024", {}).get(mode, {})
        act_m = bm_tb.get("flood_elevations_2024", {}).get(mode, {})
        for cell_grp in ("all_zone_cells", "mutually_wet_cells"):
            for k in (
                "n_cells",
                "rmse_m",
                "mae_m",
                "bias_m",
                "spearman_rho",
                "pearson_r",
            ):
                if k in exp_m.get(cell_grp, {}):
                    _compare_values(
                        f"TierB.wse.{mode}.{cell_grp}.{k}",
                        act_m.get(cell_grp, {}).get(k),
                        exp_m[cell_grp][k],
                        tol=tol,
                        diffs=diffs,
                    )

    # 2. Tier D (311) & Tier C (dispatches)
    for tier_key, tier_label in (
        ("tier_d_311", "TierD"),
        ("tier_c_dispatches", "TierC"),
    ):
        for ctrl_type in ("valid_land_controls", "right_of_way_controls"):
            act_sec = bm_metrics.get(tier_key, {}).get(ctrl_type, {})
            exp_sec = ref.get(tier_key, {}).get(ctrl_type, {})
            for ev_act, ev_exp in zip(
                act_sec.get("events", []), exp_sec.get("events", []), strict=True
            ):
                ev_id = ev_exp["id"]
                _compare_values(
                    f"{tier_label}.{ctrl_type}.{ev_id}.pts",
                    ev_act.get("valid_land_points"),
                    ev_exp.get("valid_land_points"),
                    tol=tol,
                    diffs=diffs,
                )
                _check_buffer_metrics(
                    f"{tier_label}.{ctrl_type}.{ev_id}",
                    ev_act.get("by_buffer", []),
                    ev_exp.get("by_buffer", []),
                    tol=tol,
                    diffs=diffs,
                )
            for agg in ("unweighted_mean", "pooled"):
                _check_buffer_metrics(
                    f"{tier_label}.{ctrl_type}.{agg}",
                    act_sec.get(agg, {}).get("by_buffer", []),
                    exp_sec.get(agg, {}).get("by_buffer", []),
                    tol=tol,
                    diffs=diffs,
                )

    # Tier D income terciles
    inc_act = bm_metrics.get("tier_d_311", {}).get("income_terciles_row_controls", {})
    inc_exp = ref.get("tier_d_311", {}).get("income_terciles_row_controls", {})
    for idx, (s_act, s_exp) in enumerate(
        zip(inc_act.get("strata", []), inc_exp.get("strata", []), strict=True)
    ):
        _compare_values(
            f"TierD.income.{idx}.n_points",
            s_act.get("n_points"),
            s_exp.get("n_points"),
            tol=tol,
            diffs=diffs,
        )
        _check_buffer_metrics(
            f"TierD.income.{idx}",
            s_act.get("by_buffer", []),
            s_exp.get("by_buffer", []),
            tol=tol,
            diffs=diffs,
            flat_keys=("ar_roc_auc", "capture_rate", "control_rate", "lift"),
        )

    # 3. Tier A Presidio QA
    bm_ta = bm_metrics.get("tier_a_presidio_qa", {})
    for ev_id, ta_exp in ref_ta.items():
        if not ta_exp or not ta_exp.get("stations"):
            continue
        st_exp = ta_exp["stations"][0]
        st_act = bm_ta.get(ev_id, {}).get("stations", [{}])[0]
        for k in ("rmse_m", "mae_m", "bias_m", "peak_error_m"):
            _compare_values(
                f"TierA.{ev_id}.{k}",
                st_act.get(k),
                st_exp.get(k),
                tol=tol,
                diffs=diffs,
            )

    # 4. Tier E NFIP & Groundsource
    bm_te = bm_metrics.get("tier_e_nfip", {})
    ref_te = ref.get("tier_e_nfip", {})
    for k in (
        "n_tracts",
        "n_zero_claim_tracts",
        "spearman_rho",
        "kendall_tau_b",
    ):
        _compare_values(f"TierE.{k}", bm_te.get(k), ref_te.get(k), tol=tol, diffs=diffs)
    _compare_values(
        "TierE.binary_presence_mwu.auc",
        bm_te.get("binary_presence_mwu", {}).get("auc"),
        ref_te.get("binary_presence_mwu", {}).get("auc"),
        tol=tol,
        diffs=diffs,
    )
    _compare_values(
        "TierE.area_spearman_rho",
        bm_te.get("additional_correlations", {})
        .get("flooded_land_area_m2_vs_claims", {})
        .get("spearman_rho"),
        ref_te.get("additional_correlations", {})
        .get("flooded_land_area_m2_vs_claims", {})
        .get("spearman_rho"),
        tol=tol,
        diffs=diffs,
    )
    _compare_values(
        "TierE.area_kendall_tau_b",
        bm_te.get("additional_correlations", {})
        .get("flooded_land_area_m2_vs_claims", {})
        .get("kendall_tau_b"),
        ref_te.get("additional_correlations", {})
        .get("flooded_land_area_m2_vs_claims", {})
        .get("kendall_tau_b"),
        tol=tol,
        diffs=diffs,
    )

    bm_gs = bm_metrics.get("groundsource", {})
    ref_gs = ref.get("groundsource", {})
    for k in (
        "n_subbasins",
        "n_gs_present",
        "n_model_present",
        "n_both_present",
        "specificity",
    ):
        _compare_values(
            f"Groundsource.{k}", bm_gs.get(k), ref_gs.get(k), tol=tol, diffs=diffs
        )

    return diffs


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify benchmark metrics JSON against reference_scores_v0.6.1.json."
    )
    parser.add_argument(
        "--metrics-json",
        type=Path,
        default=REPO_ROOT
        / "data"
        / "processed"
        / "sf_citywide"
        / "validation_benchmark_metrics.json",
        help="Path to validation_benchmark_metrics.json produced by 03_validate_sf.py.",
    )
    parser.add_argument(
        "--reference-json",
        type=Path,
        default=REPO_ROOT / "benchmark" / "sf_v1" / "reference_scores_v0.6.1.json",
        help="Path to reference_scores_v0.6.1.json.",
    )
    parser.add_argument(
        "--tol",
        type=float,
        default=1e-6,
        help="Absolute numeric tolerance (default: 1e-6).",
    )
    args = parser.parse_args()

    bm_metrics = json.loads(args.metrics_json.read_text(encoding="utf-8"))
    ref_payload = json.loads(args.reference_json.read_text(encoding="utf-8"))
    diffs = compare_benchmark_to_reference(bm_metrics, ref_payload, tol=args.tol)
    if diffs:
        print(f"[06_verify_benchmark] FAIL: {len(diffs)} differences found:")
        for d in diffs:
            print(f"  - {d}")
        sys.exit(1)
    print(
        f"[06_verify_benchmark] PASS: 0 diffs against {args.reference_json.name} (tol={args.tol})"
    )


if __name__ == "__main__":
    main()
