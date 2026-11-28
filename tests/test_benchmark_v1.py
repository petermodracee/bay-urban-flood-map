"""Offline unit tests for benchmark/sf_v1 freezing and --benchmark scoring mode."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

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

    sums_path = freeze_mod.write_sha256sums(tmp_path)
    content = sums_path.read_text(encoding="utf-8")
    assert "acs.json" in content
    assert "SHA256SUMS" not in content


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
