"""Offline unit tests for benchmark/sf_v1 freezing and --benchmark scoring mode."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import rasterio  # must precede geopandas/pyogrio

# isort: split
import geopandas as gpd
import numpy as np
from rasterio.transform import from_origin
from shapely.geometry import Point, box

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_mod(script_name: str, mod_name: str):
    spec = importlib.util.spec_from_file_location(
        mod_name, REPO_ROOT / "pipeline" / script_name
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_trim_point_observations_drops_free_text_and_sets_schema():
    freeze_mod = _load_mod("05_freeze_benchmark.py", "freeze05")
    gdf = gpd.GeoDataFrame(
        {
            "service_request_id": ["101"],
            "requested_datetime": ["2022-12-31T10:00:00"],
            "service_subtype": ["Flooding"],
            "service_details": ["free text secret"],
            "address": ["123 Market St"],
            "neighborhood": ["SOMA"],
        },
        geometry=[Point(552000.0, 4180000.0)],
        crs="EPSG:26910",
    )
    trimmed = freeze_mod.trim_point_observations(
        gdf,
        id_col="service_request_id",
        timestamp_col="requested_datetime",
        category_col="service_subtype",
        event_id="ar_20221231",
        split="calibration",
    )
    assert list(trimmed.columns) == [
        "id",
        "timestamp",
        "category",
        "lon",
        "lat",
        "event",
        "split",
        "geometry",
    ]
    assert trimmed.crs.to_string() == "EPSG:4326"
    assert trimmed.iloc[0]["event"] == "ar_20221231"
    assert trimmed.iloc[0]["split"] == "calibration"


def test_build_acs_income_and_nfip_tables_and_sha256(tmp_path: Path):
    freeze_mod = _load_mod("05_freeze_benchmark.py", "freeze05")
    acs_json = tmp_path / "acs.json"
    acs_json.write_text(
        json.dumps(
            {
                "data": {
                    "14000US06075010100": {
                        "B19013": {"estimate": {"B19013001": 50000}}
                    },
                    "14000US06075010200": {
                        "B19013": {"estimate": {"B19013001": 150000}}
                    },
                    "14000US06075010300": {
                        "B19013": {"estimate": {"B19013001": 250000}}
                    },
                    "14000US06075099900": {
                        "B19013": {"estimate": {"B19013001": -666666}}
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    acs_df = freeze_mod.build_acs_income_table(acs_json)
    assert len(acs_df) == 3
    assert set(acs_df["tercile"]) == {"Low Income", "Middle Income", "High Income"}

    nfip_gdf = gpd.GeoDataFrame(
        {
            "census_tract": ["06075010100", "06075010200"],
            "claim_count": [0, 3],
            "paid_claim_count": [0, 2],
            "paid_building_usd": [0.0, 10000.0],
            "paid_contents_usd": [0.0, 2000.0],
            "total_paid_usd": [0.0, 12000.0],
        },
        geometry=[box(0, 0, 1, 1), box(1, 0, 2, 1)],
        crs="EPSG:26910",
    )
    nfip_out = freeze_mod.build_nfip_tract_table(nfip_gdf)
    assert list(nfip_out["zero_claim"]) == [True, False]

    (tmp_path / "scores").mkdir()
    (tmp_path / "scores" / "model_v0.6.1.json").write_text("{}", encoding="utf-8")
    sums_path = freeze_mod.write_sha256sums(tmp_path)
    content = sums_path.read_text(encoding="utf-8")
    assert "acs.json" in content
    assert "SHA256SUMS" not in content
    assert "scores/" not in content

    with pytest.raises(FileExistsError):
        freeze_mod.freeze_benchmark(output_dir=tmp_path)


def test_load_benchmark_mask_controls_and_cli_default(tmp_path: Path, monkeypatch):
    val_mod = _load_mod("03_validate_sf.py", "val03")
    ctrl_dir = tmp_path / "controls"
    ctrl_dir.mkdir()

    mask = np.array([[1, 0], [1, 1]], dtype=np.uint8)
    transform = from_origin(550000.0, 4180000.0, 2.0, 2.0)
    with rasterio.open(
        ctrl_dir / "valid_land_mask.tif",
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype="uint8",
        crs="EPSG:26910",
        transform=transform,
    ) as dst:
        dst.write(mask, 1)

    loaded_mask = val_mod.load_benchmark_valid_land_mask(tmp_path, "EPSG:26910", (2, 2))
    assert loaded_mask.dtype == bool
    assert int(np.count_nonzero(loaded_mask)) == 3

    pts_gdf = gpd.GeoDataFrame(
        {"id": ["ctrl_0000"]},
        geometry=[Point(550001.0, 4179999.0)],
        crs="EPSG:26910",
    )
    pts_gdf.to_file(ctrl_dir / "control_points_valid_land.gpkg", driver="GPKG")
    pts_gdf.to_file(ctrl_dir / "control_points_row.gpkg", driver="GPKG")
    land_c, row_c = val_mod.load_benchmark_controls(tmp_path, "EPSG:26910")
    assert len(land_c[0]) == 1 and len(row_c[0]) == 1

    captured = {}

    def _fake_validate_sf(**kwargs):
        captured.update(kwargs)
        return {}

    monkeypatch.setattr(val_mod, "validate_sf", _fake_validate_sf)
    monkeypatch.setattr(sys, "argv", ["03_validate_sf.py"])
    val_mod.main()
    assert captured["benchmark_dir"] == Path("benchmark/sf_v1")

    captured.clear()
    monkeypatch.setattr(sys, "argv", ["03_validate_sf.py", "--live-data"])
    val_mod.main()
    assert captured["benchmark_dir"] is None


def test_strip_non_reproducible_fields_and_extra_cols():
    freeze_mod = _load_mod("05_freeze_benchmark.py", "freeze05")
    payload = {
        "a": 1,
        "neighborhood_breakdown": [{"x": 1}],
        "nested": {"top_missed_clusters": [1, 2], "keep": "ok"},
    }
    cleaned = freeze_mod.strip_non_reproducible_fields(payload)
    assert cleaned == {"a": 1, "nested": {"keep": "ok"}}

    gdf = gpd.GeoDataFrame(
        {
            "record_id": ["c1"],
            "timestamp": ["2022-12-31T08:00:00"],
            "category": ["TRAFFIC HAZARD"],
            "orig_lon": [-122.4194],
            "orig_lat": [37.7749],
        },
        geometry=[Point(552000.0, 4180000.0)],
        crs="EPSG:26910",
    )
    trimmed = freeze_mod.trim_point_observations(
        gdf,
        id_col="record_id",
        timestamp_col="timestamp",
        category_col="category",
        event_id="ar_20221231",
        split="calibration",
        extra_cols=("orig_lon", "orig_lat"),
    )
    assert list(trimmed.columns) == [
        "id",
        "timestamp",
        "category",
        "lon",
        "lat",
        "orig_lon",
        "orig_lat",
        "event",
        "split",
        "geometry",
    ]


def test_validator_scores_no_overwrite_and_gitignore(tmp_path: Path):
    val_mod = _load_mod("03_validate_sf.py", "val03")
    bm_dir = tmp_path / "sf_v1"
    bm_dir.mkdir()
    payload = {"tier_b_sfpuc": {"slr_comparison": {}}}
    out_path = val_mod.write_benchmark_scores_file(
        bm_dir, "v0.6.1", payload, overwrite=False
    )
    assert out_path == bm_dir / "scores" / "model_v0.6.1.json"
    assert out_path.exists()

    with pytest.raises(FileExistsError):
        val_mod.write_benchmark_scores_file(bm_dir, "v0.6.1", payload, overwrite=False)

    out_path2 = val_mod.write_benchmark_scores_file(
        bm_dir, "v0.6.1", payload, overwrite=True
    )
    assert out_path2 == out_path

    res_data = subprocess.run(
        ["git", "check-ignore", "benchmark/sf_v1/controls/valid_land_mask.tif"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_data.returncode == 0
    res_scores = subprocess.run(
        ["git", "check-ignore", "benchmark/sf_v1/scores/model_v0.6.1.json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_scores.returncode == 1


def test_check_scores_compare_and_diff_table():
    check_mod = _load_mod("check_scores.py", "check_scores")
    bm = {
        "tier_b_sfpuc": {
            "slr_comparison": {
                "0ft": {
                    "raw": {
                        "hit_rate": 0.3901,
                        "false_alarm_ratio": 0.7188,
                        "csi": 0.1953,
                    },
                    "deep_and_contiguous_5574m2": {
                        "hit_rate": 0.3582,
                        "false_alarm_ratio": 0.5961,
                        "csi": 0.2344,
                    },
                    "depth_diagnostics": {
                        "inside_benchmark": {"mean_m": 0.2817},
                        "outside_benchmark": {"mean_m": 0.0219},
                    },
                    "area_sensitivity": {
                        "4500m2": {
                            "hit_rate": 0.36,
                            "false_alarm_ratio": 0.60,
                            "csi": 0.2303,
                        }
                    },
                }
            },
            "flood_elevations_2024": {},
        },
        "tier_d_311": {
            "valid_land_controls": {},
            "right_of_way_controls": {},
            "income_terciles_row_controls": {},
        },
        "tier_c_dispatches": {"valid_land_controls": {}, "right_of_way_controls": {}},
        "tier_a_presidio_qa": {},
        "tier_e_nfip": {
            "n_tracts": 259,
            "n_zero_claim_tracts": 215,
            "spearman_rho": 0.0956,
            "kendall_tau_b": 0.0923,
            "binary_presence_mwu": {"auc": 0.6765},
            "additional_correlations": {
                "flooded_land_area_m2_vs_claims": {
                    "spearman_rho": 0.2289,
                    "kendall_tau_b": 0.1823,
                }
            },
        },
        "groundsource": {
            "n_subbasins": 41,
            "n_gs_present": 37,
            "n_model_present": 41,
            "n_both_present": 37,
            "specificity": 0.0,
        },
    }
    ref = {
        "rescore_metrics": bm,
        "tier_a_presidio_qa": {},
        "neighborhood_breakdown": [{"x": 1}],
    }
    res_ok = check_mod.compare_score_payloads(ref, bm)
    assert res_ok["n_diffs"] == 0
    assert res_ok["leaves_compared"] > 0

    bm_bad = json.loads(json.dumps(bm))
    bm_bad["tier_b_sfpuc"]["slr_comparison"]["0ft"]["raw"]["csi"] = 0.2000
    res_bad = check_mod.compare_score_payloads(ref, bm_bad)
    assert res_bad["n_diffs"] == 1
    assert "csi" in res_bad["diffs"][0]["metric"]
    table = check_mod.format_diff_table(res_bad["diffs"])
    assert "Expected" in table and "Actual" in table and "Delta" in table
