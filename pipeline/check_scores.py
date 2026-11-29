"""Compare benchmark validation JSONs against reference scores or across model versions.

Usage:
  1. Verify exact reproduction against frozen reference:
     python pipeline/check_scores.py \\
       --benchmark benchmark/sf_v1 \\
       --expected scores/model_v0.6.1.json \\
       --actual data/processed/sf_citywide/validation_benchmark_metrics.json

  2. Compare two model versions on the same benchmark as a readable table:
     python pipeline/check_scores.py \\
       --benchmark benchmark/sf_v1 \\
       --compare scores/model_v0.6.1.json scores/model_v0.6.2.json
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

SKIP_KEYS = frozenset(
    {
        "neighborhood_breakdown",
        "top_missed_clusters",
        "benchmark_dir",
        "benchmark_version",
        "model_version",
        "version",
        "half_block_area_m2",
        "half_block_source",
        "sfpuc_disclaimer_summary",
        "n_row_features",
        "datum_conversion",
        "bias_sign_convention",
        "dataset_id",
        "status",
        "holdout_storm_candidates",
        "matched_ensemble_events",
        "phase3_drainage_sweep",
    }
)


def resolve_benchmark_path(path: Path, benchmark_dir: Path | None) -> Path:
    """Resolve a path directly or relative to benchmark_dir."""
    if path.exists():
        return path
    if benchmark_dir is not None and (benchmark_dir / path).exists():
        return benchmark_dir / path
    return path


def normalize_score_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize either scores/model_*.json or validation_benchmark_metrics.json."""
    if "rescore_metrics" in payload:
        out = dict(payload["rescore_metrics"])
        if "tier_a_presidio_qa" in payload:
            out["tier_a_presidio_qa"] = payload["tier_a_presidio_qa"]
        return out
    return dict(payload)


def _flatten_numeric_leaves(
    obj: Any,
    prefix: str = "",
    *,
    skip_keys: frozenset[str] = SKIP_KEYS,
) -> dict[str, float]:
    """Recursively extract all numeric (int/float, non-bool) leaf paths."""
    out: dict[str, float] = {}
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if str(k) in skip_keys:
                continue
            key_path = f"{prefix}.{k}" if prefix else str(k)
            out.update(_flatten_numeric_leaves(v, key_path, skip_keys=skip_keys))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            if isinstance(item, Mapping):
                tag = item.get("id") or item.get("radius_m") or item.get("label") or idx
                key_path = f"{prefix}[{tag}]"
            else:
                key_path = f"{prefix}[{idx}]"
            out.update(_flatten_numeric_leaves(item, key_path, skip_keys=skip_keys))
    elif (
        isinstance(obj, (int, float))
        and not isinstance(obj, bool)
        and math.isfinite(float(obj))
    ):
        out[prefix] = float(obj)
    return out


def compare_score_payloads(
    expected_payload: Mapping[str, Any],
    actual_payload: Mapping[str, Any],
    *,
    tol: float = 1e-9,
) -> dict[str, Any]:
    """Compare all numeric leaves between expected and actual score payloads."""
    exp_leaves = _flatten_numeric_leaves(normalize_score_payload(expected_payload))
    act_leaves = _flatten_numeric_leaves(normalize_score_payload(actual_payload))

    common_keys = sorted(set(exp_leaves) & set(act_leaves))
    missing_in_actual = sorted(set(exp_leaves) - set(act_leaves))
    extra_in_actual = sorted(set(act_leaves) - set(exp_leaves))

    diffs: list[dict[str, Any]] = []
    for k in common_keys:
        v_exp = exp_leaves[k]
        v_act = act_leaves[k]
        if not math.isclose(v_act, v_exp, rel_tol=0.0, abs_tol=tol):
            diffs.append(
                {
                    "metric": k,
                    "expected": v_exp,
                    "actual": v_act,
                    "delta": v_act - v_exp,
                }
            )

    return {
        "leaves_compared": len(common_keys),
        "n_diffs": len(diffs),
        "diffs": diffs,
        "missing_in_actual": missing_in_actual,
        "extra_in_actual": extra_in_actual,
    }


def format_diff_table(diffs: list[dict[str, Any]], *, max_rows: int = 80) -> str:
    """Format numeric diffs as a readable table."""
    if not diffs:
        return "(no numeric differences)"
    lines = [
        f"{'Metric':<72} | {'Expected':>12} | {'Actual':>12} | {'Delta':>12}",
        f"{'-' * 72}-+-{'-' * 12}-+-{'-' * 12}-+-{'-' * 12}",
    ]
    for row in diffs[:max_rows]:
        lines.append(
            f"{row['metric']:<72} | {row['expected']:>12.6g} | "
            f"{row['actual']:>12.6g} | {row['delta']:>+12.6g}"
        )
    if len(diffs) > max_rows:
        lines.append(f"... and {len(diffs) - max_rows} more diffs")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify or compare benchmark scores against reference JSONs."
    )
    parser.add_argument(
        "--benchmark",
        type=Path,
        default=REPO_ROOT / "benchmark" / "sf_v1",
        help="Benchmark directory used to resolve relative score paths.",
    )
    parser.add_argument(
        "--expected",
        type=Path,
        default=None,
        help="Expected reference scores JSON (e.g., scores/model_v0.6.1.json).",
    )
    parser.add_argument(
        "--actual",
        type=Path,
        default=None,
        help="Actual run JSON (e.g., validation_benchmark_metrics.json).",
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        type=Path,
        metavar=("MODEL_A", "MODEL_B"),
        default=None,
        help="Compare two model score JSONs on the same benchmark as a diff table.",
    )
    parser.add_argument(
        "--tol",
        type=float,
        default=1e-9,
        help="Absolute numeric tolerance for exact verification (default: 1e-9).",
    )
    args = parser.parse_args()

    if args.compare is not None:
        p_a = resolve_benchmark_path(args.compare[0], args.benchmark)
        p_b = resolve_benchmark_path(args.compare[1], args.benchmark)
        res = compare_score_payloads(
            json.loads(p_a.read_text(encoding="utf-8")),
            json.loads(p_b.read_text(encoding="utf-8")),
            tol=args.tol,
        )
        print(
            f"[check_scores] Comparing {p_a.name} vs {p_b.name}: "
            f"leaves_compared={res['leaves_compared']}, diffs={res['n_diffs']}, "
            f"missing_keys={len(res['missing_in_actual'])}"
        )
        print(format_diff_table(res["diffs"]))
        return

    if args.expected is None or args.actual is None:
        parser.error("Provide --expected and --actual, or use --compare A B.")

    exp_path = resolve_benchmark_path(args.expected, args.benchmark)
    act_path = resolve_benchmark_path(args.actual, args.benchmark)
    res = compare_score_payloads(
        json.loads(exp_path.read_text(encoding="utf-8")),
        json.loads(act_path.read_text(encoding="utf-8")),
        tol=args.tol,
    )
    print(
        f"[check_scores] leaves_compared={res['leaves_compared']}, "
        f"diffs={res['n_diffs']}, missing_keys={len(res['missing_in_actual'])}"
    )
    if res["missing_in_actual"]:
        print(f"[check_scores] Missing keys ({len(res['missing_in_actual'])}):")
        for k in res["missing_in_actual"][:20]:
            print(f"  - {k}")
    if res["n_diffs"] > 0:
        print(format_diff_table(res["diffs"]))
        sys.exit(1)
    print(
        f"[check_scores] PASS: 0 numeric diffs against {exp_path.name} (tol={args.tol})"
    )


if __name__ == "__main__":
    main()
