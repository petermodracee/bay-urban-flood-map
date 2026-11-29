"""Fast offline unit tests for v0.7 Phase 3 COG export, summary stats, and manifest.json."""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
from pathlib import Path

import numpy as np
import pytest
import rasterio
import xarray as xr
import yaml
from pyproj import CRS
from rasterio.transform import from_origin

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPORT_SCRIPT_PATH = REPO_ROOT / "pipeline" / "04_export_cog.py"


def _load_export_module():
    spec = importlib.util.spec_from_file_location(
        "v07_phase3_export_cog", EXPORT_SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


exp_mod = _load_export_module()


def _write_sfincs_map_nc(run_dir: Path, zsmax_north_up: np.ndarray) -> None:
    """Write a minimal SFINCS sfincs_map.nc with south-up zsmax."""
    run_dir.mkdir(parents=True, exist_ok=True)
    zsmax_south_up = np.flipud(zsmax_north_up).astype(np.float32)
    ds = xr.Dataset(
        {
            "zsmax": xr.DataArray(
                zsmax_south_up[np.newaxis, :, :],
                dims=("timemax", "n", "m"),
            )
        }
    )
    ds.to_netcdf(run_dir / "sfincs_map.nc")


def test_resolve_scenario_mode_and_coastal_tier() -> None:
    assert exp_mod.resolve_scenario_mode({"id": "a", "mode": "rain"}) == "rain"
    assert exp_mod.resolve_scenario_mode({"id": "b", "mode": "coast"}) == "coast"
    assert exp_mod.resolve_scenario_mode({"id": "c", "mode": "compound"}) == "compound"
    assert (
        exp_mod.resolve_scenario_mode({"id": "d", "rain": None, "slr": "slr_0ft"})
        == "coast"
    )
    assert (
        exp_mod.resolve_scenario_mode({"id": "e", "rain": "rain_100yr", "slr": None})
        == "rain"
    )
    assert (
        exp_mod.resolve_scenario_mode(
            {"id": "f", "rain": "rain_100yr", "slr": "constant_msl"}
        )
        == "rain"
    )
    assert (
        exp_mod.resolve_scenario_mode(
            {"id": "g", "rain": "rain_100yr", "slr": "slr_0ft"}
        )
        == "compound"
    )
    with pytest.raises(ValueError, match="Unsupported scenario mode"):
        exp_mod.resolve_scenario_mode({"id": "bad", "mode": "pluvial_xyz"})

    assert (
        exp_mod.resolve_coastal_tier(
            {"coastal_tier": "surge_100yr"}, {"coastal_tier": "winter_tide"}
        )
        == "surge_100yr"
    )
    assert (
        exp_mod.resolve_coastal_tier({}, {"coastal_tier": "winter_tide"})
        == "winter_tide"
    )
    assert exp_mod.resolve_coastal_tier({}, None) is None


def test_compute_raster_summary_stats_wet_and_all_nodata() -> None:
    tf_utm = from_origin(550000.0, 4180000.0, 10.0, 10.0)
    arr = np.full((10, 10), -9999.0, dtype=np.float32)
    arr[0:5, 0:2] = 0.25
    arr[0, 0] = 1.2345

    stats = exp_mod.compute_raster_summary_stats(
        arr, tf_utm, nodata_value=-9999.0, crs="EPSG:26910"
    )
    # 10 wet cells * 100 m^2 = 1000 m^2 = 0.001 km^2
    assert stats["wet_area_km2"] == pytest.approx(0.001, abs=1e-6)
    assert stats["max_depth_m"] == pytest.approx(1.235, abs=1e-3)

    # All-NoData raster gracefully returns 0.0 / 0.0
    empty = np.full((10, 10), -9999.0, dtype=np.float32)
    empty_stats = exp_mod.compute_raster_summary_stats(
        empty, tf_utm, nodata_value=-9999.0, crs="EPSG:26910"
    )
    assert empty_stats == {"wet_area_km2": 0.0, "max_depth_m": 0.0}

    # EPSG:3857 applies cos^2(lat) area correction (~0.625 at 37.75 deg N)
    tf_3857 = from_origin(-13630000.0, 4545000.0, 10.0, 10.0)
    stats_3857 = exp_mod.compute_raster_summary_stats(
        arr, tf_3857, nodata_value=-9999.0, crs="EPSG:3857"
    )
    assert 0.0005 < stats_3857["wet_area_km2"] < 0.0007
    assert stats_3857["max_depth_m"] == pytest.approx(1.235, abs=1e-3)


def test_build_manifest_entry_v07_all_modes_and_metrics() -> None:
    # 1. Rain-only coastal (constant MSL)
    rain_coastal = exp_mod.build_manifest_entry(
        scenario_cfg={
            "id": "sf_citywide_100yr_rain",
            "mode": "rain",
            "rain": "rain_100yr",
            "slr": "constant_msl",
        },
        rain_cfg={"label": "100-Year Design Storm", "return_period_yr": 100},
        slr_cfg={"slr_ft": 0.0, "tide_method": "constant_msl"},
        cog_filename="sf_citywide_100yr_rain_depth_3857.tif",
        metric="depth",
        url_prefix="/data/v0.7.0",
        wet_area_km2=14.25,
        max_depth_m=2.41,
    )
    assert rain_coastal["mode"] == "rain"
    assert rain_coastal["storm"] == "100yr"
    assert rain_coastal["slr_ft"] is None
    assert "Rain Only (Constant MSL)" in rain_coastal["label"]
    assert rain_coastal["wet_area_km2"] == 14.25
    assert rain_coastal["max_depth_m"] == 2.41
    assert rain_coastal["url"] == "/data/v0.7.0/sf_citywide_100yr_rain_depth_3857.tif"

    # 2. Rain-only inland (free outflow, slr: null)
    rain_inland = exp_mod.build_manifest_entry(
        scenario_cfg={
            "id": "sanjose_100yr_rain",
            "mode": "rain",
            "rain": "rain_100yr",
            "slr": None,
        },
        rain_cfg={"label": "100-Year Design Storm", "return_period_yr": 100},
        slr_cfg=None,
        cog_filename="sanjose_100yr_rain_depth_3857.tif",
        metric="depth",
        url_prefix="/data/v0.7.0",
        wet_area_km2=8.5,
        max_depth_m=1.1,
    )
    assert rain_inland["mode"] == "rain"
    assert rain_inland["slr_ft"] is None
    assert "Free Outflow" in rain_inland["label"]

    # 3. Coast-only design delta (surge_100yr)
    coast_delta = exp_mod.build_manifest_entry(
        scenario_cfg={
            "id": "sf_citywide_coast_surge_100yr_slr3ft",
            "mode": "coast",
            "coastal_tier": "surge_100yr",
            "rain": None,
            "slr": "surge_100yr_slr3ft",
        },
        rain_cfg=None,
        slr_cfg={
            "slr_ft": 3.0,
            "coastal_tier": "surge_100yr",
            "opc_2024_pathway": "2024 CA OPC Intermediate (~2100)",
            "opc_2024_horizon": "2080-2100",
        },
        cog_filename="sf_citywide_coast_surge_100yr_slr3ft_delta_3857.tif",
        metric="delta",
        url_prefix="/data/v0.7.0",
        wet_area_km2=5.82,
        max_depth_m=1.15,
    )
    assert coast_delta["mode"] == "coast"
    assert coast_delta["coastal_tier"] == "surge_100yr"
    assert coast_delta["storm"] is None
    assert coast_delta["slr_ft"] == 3
    assert coast_delta["metric"] == "delta"
    assert coast_delta["label"] == "100-Yr Coastal Surge — +3 ft SLR (Added Depth)"

    # 4. Coast-only observed AR
    coast_ar = exp_mod.build_manifest_entry(
        scenario_cfg={
            "id": "sf_citywide_ar_20221231_coast",
            "mode": "coast",
            "coastal_tier": "observed",
            "rain": None,
            "slr": "tide_ar_20221231",
        },
        rain_cfg=None,
        slr_cfg={"slr_ft": 0.0, "coastal_tier": "observed"},
        cog_filename="sf_citywide_ar_20221231_coast_depth_3857.tif",
        metric="depth",
        url_prefix="/data/v0.7.0",
        wet_area_km2=0.12,
        max_depth_m=0.45,
        ar_label="Dec 31, 2022 Atmospheric River",
    )
    assert coast_ar["mode"] == "coast"
    assert coast_ar["coastal_tier"] == "observed"
    assert coast_ar["storm"] == "ar_20221231"
    assert coast_ar["slr_ft"] == 0
    assert (
        coast_ar["label"]
        == "Dec 31, 2022 Atmospheric River — Coast Only (Observed Tide)"
    )

    # 5. Compound synergy
    comp_syn = exp_mod.build_manifest_entry(
        scenario_cfg={
            "id": "sf_citywide_100yr_slr0ft",
            "mode": "compound",
            "coastal_tier": "winter_tide",
            "rain": "rain_100yr",
            "slr": "slr_0ft",
        },
        rain_cfg={"label": "100-Year Design Storm", "return_period_yr": 100},
        slr_cfg={"slr_ft": 0.0, "coastal_tier": "winter_tide"},
        cog_filename="sf_citywide_100yr_slr0ft_synergy_3857.tif",
        metric="synergy",
        url_prefix="/data/v0.7.0",
        wet_area_km2=0.0,
        max_depth_m=0.0,
    )
    assert comp_syn["mode"] == "compound"
    assert comp_syn["coastal_tier"] == "winter_tide"
    assert comp_syn["metric"] == "synergy"
    assert "(Compound Synergy)" in comp_syn["label"]
    assert comp_syn["wet_area_km2"] == 0.0
    assert comp_syn["max_depth_m"] == 0.0


def test_export_cog_v07_full_matrix_deltas_synergy_and_all_nodata(
    tmp_path: Path,
) -> None:
    """End-to-end synthetic v0.7 export verifying all 3 modes, deltas, synergy, and all-NoData COGs."""
    # 32x32 fine DEM at 10 m (320 m x 320 m), 16x16 coarse SFINCS grid at 20 m
    xmin, ymin, xmax, ymax = 550000.0, 4175800.0, 550320.0, 4176120.0
    dem_tf = from_origin(xmin, ymax, 10.0, 10.0)
    dem = np.full((32, 32), 2.0, dtype=np.float32)

    dem_path = tmp_path / "hydro_dem.tif"
    with rasterio.open(
        dem_path,
        "w",
        driver="GTiff",
        height=32,
        width=32,
        count=1,
        dtype="float32",
        crs="EPSG:26910",
        transform=dem_tf,
        nodata=-9999.0,
    ) as dst:
        dst.write(dem, 1)

    runs_dir = tmp_path / "runs"

    # Build coarse 16x16 zsmax (terrain is 2.0 m everywhere so depth = zsmax - 2.0):
    # - 100yr_rain: 0.40 m in left half
    zs_rain = np.full((16, 16), 2.0, dtype=np.float32)
    zs_rain[:, 0:8] = 2.40
    _write_sfincs_map_nc(runs_dir / "synth_100yr_rain", zs_rain)

    # - coast_winter_tide_slr0ft: 0.30 m in right half
    zs_coast0 = np.full((16, 16), 2.0, dtype=np.float32)
    zs_coast0[:, 8:16] = 2.30
    _write_sfincs_map_nc(runs_dir / "synth_coast_winter_tide_slr0ft", zs_coast0)

    # - coast_winter_tide_slr3ft: 0.90 m in right half (delta = 0.60 m)
    zs_coast3 = np.full((16, 16), 2.0, dtype=np.float32)
    zs_coast3[:, 8:16] = 2.90
    _write_sfincs_map_nc(runs_dir / "synth_coast_winter_tide_slr3ft", zs_coast3)

    # - 100yr_slr0ft compound: identical to rain everywhere -> 0.0 synergy (all-NoData!)
    zs_comp0 = zs_rain.copy()
    _write_sfincs_map_nc(runs_dir / "synth_100yr_slr0ft", zs_comp0)

    # - 100yr_slr3ft compound: max(rain, coast3) + 0.25 m synergy in uniform right interior
    zs_comp3 = np.maximum(zs_rain, zs_coast3)
    zs_comp3[4:12, 10:14] += 0.25
    _write_sfincs_map_nc(runs_dir / "synth_100yr_slr3ft", zs_comp3)

    # - Observed AR: rain, coast, compound with positive synergy
    zs_ar_rain = np.full((16, 16), 2.0, dtype=np.float32)
    zs_ar_rain[2:6, 2:6] = 2.30
    _write_sfincs_map_nc(runs_dir / "synth_ar_20221231_rain", zs_ar_rain)

    zs_ar_coast = np.full((16, 16), 2.0, dtype=np.float32)
    zs_ar_coast[2:6, 2:6] = 2.20
    _write_sfincs_map_nc(runs_dir / "synth_ar_20221231_coast", zs_ar_coast)

    zs_ar_comp = np.full((16, 16), 2.0, dtype=np.float32)
    zs_ar_comp[2:6, 2:6] = 2.50  # synergy = 0.50 - 0.30 = 0.20 m
    _write_sfincs_map_nc(runs_dir / "synth_ar_20221231", zs_ar_comp)

    web_dir = tmp_path / "web_outputs"
    cfg = {
        "project": {
            "name": "synth",
            "region_id": "synth",
            "baseline_scenario": "synth_100yr_slr0ft",
            "crs": "EPSG:26910",
            "output_crs": "EPSG:3857",
            "tide_gauges": [],
        },
        "domain": {
            "bbox_epsg26910": [xmin, ymin, xmax, ymax],
            "grid_resolution_m": 20.0,
            "validation_reference": str(tmp_path / "missing_ref.gpkg"),
        },
        "terrain_prep": {"hydro_dem_file": str(dem_path)},
        "validation": {
            "min_land_elevation_m": 0.5,
            "downscaled_depth_file": str(tmp_path / "missing_downscaled.tif"),
            "hindcast_ensemble": [],
        },
        "rain_events": {
            "rain_100yr": {"label": "100-Year Design Storm", "return_period_yr": 100},
            "rain_ar_20221231": {
                "label": "Dec 31, 2022 Atmospheric River",
                "return_period_yr": None,
            },
        },
        "slr_increments": {
            "slr_0ft": {"slr_ft": 0.0, "coastal_tier": "winter_tide"},
            "slr_3ft": {"slr_ft": 3.0, "coastal_tier": "winter_tide"},
            "constant_msl": {"slr_ft": 0.0, "tide_method": "constant_msl"},
            "tide_ar_20221231": {"slr_ft": 0.0, "coastal_tier": "observed"},
        },
        "scenarios": [
            {
                "id": "synth_100yr_slr0ft",
                "mode": "compound",
                "coastal_tier": "winter_tide",
                "rain": "rain_100yr",
                "slr": "slr_0ft",
            },
            {
                "id": "synth_100yr_slr3ft",
                "mode": "compound",
                "coastal_tier": "winter_tide",
                "rain": "rain_100yr",
                "slr": "slr_3ft",
            },
            {
                "id": "synth_ar_20221231",
                "mode": "compound",
                "coastal_tier": "observed",
                "rain": "rain_ar_20221231",
                "slr": "tide_ar_20221231",
            },
            {
                "id": "synth_100yr_rain",
                "mode": "rain",
                "rain": "rain_100yr",
                "slr": "constant_msl",
            },
            {
                "id": "synth_ar_20221231_rain",
                "mode": "rain",
                "rain": "rain_ar_20221231",
                "slr": "constant_msl",
            },
            {
                "id": "synth_coast_winter_tide_slr0ft",
                "mode": "coast",
                "coastal_tier": "winter_tide",
                "rain": None,
                "slr": "slr_0ft",
            },
            {
                "id": "synth_coast_winter_tide_slr3ft",
                "mode": "coast",
                "coastal_tier": "winter_tide",
                "rain": None,
                "slr": "slr_3ft",
            },
            {
                "id": "synth_ar_20221231_coast",
                "mode": "coast",
                "coastal_tier": "observed",
                "rain": None,
                "slr": "tide_ar_20221231",
            },
        ],
        "paths": {"runs_dir": str(runs_dir), "web_output_dir": str(web_dir)},
        "export": {
            "min_depth_m": 0.05,
            "nodata_value": -9999.0,
            "mask_open_water": True,
            "cog_blocksize": 256,
            "benchmark_geojson_file": str(web_dir / "bench.geojson"),
            "manifest_file": str(web_dir / "manifest.json"),
            "manifest_version": "v0.7.0",
            "web_data_url_prefix": "/data",
        },
    }
    cfg_path = tmp_path / "cfg_v07.yml"
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")

    exp_mod.export_cog(cfg_path, export_all=True)

    manifest = json.loads((web_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "v0.7.0"

    by_id = {entry["id"]: entry for entry in manifest["scenarios"]}
    # 8 depth + 2 delta (100yr_slr3ft, coast_winter_tide_slr3ft) + 3 synergy = 13 entries
    assert len(by_id) == 13

    # Verify v0.7.0 URL prefix on every scenario
    for entry in manifest["scenarios"]:
        assert entry["url"].startswith("/data/v0.7.0/")
        assert "wet_area_km2" in entry
        assert "max_depth_m" in entry
        assert entry["mode"] in {"rain", "coast", "compound"}

    # Verify coast-only delta exported with positive stats
    coast_delta = by_id["synth_coast_winter_tide_slr3ft_delta"]
    assert coast_delta["mode"] == "coast"
    assert coast_delta["coastal_tier"] == "winter_tide"
    assert coast_delta["storm"] is None
    assert coast_delta["slr_ft"] == 3
    assert coast_delta["wet_area_km2"] > 0.0
    assert coast_delta["max_depth_m"] == pytest.approx(0.60, abs=0.05)

    # Verify all-NoData synergy raster is valid Float32 EPSG:3857 COG with 0.0 stats
    zero_syn = by_id["synth_100yr_slr0ft_synergy"]
    assert zero_syn["mode"] == "compound"
    assert zero_syn["metric"] == "synergy"
    assert zero_syn["wet_area_km2"] == 0.0
    assert zero_syn["max_depth_m"] == 0.0
    zero_syn_path = web_dir / "synth_100yr_slr0ft_synergy_3857.tif"
    assert zero_syn_path.exists()
    with rasterio.open(zero_syn_path) as ds:
        assert ds.crs == CRS.from_epsg(3857)
        assert ds.dtypes[0] == "float32"
        assert ds.nodata == -9999.0
        assert np.all(ds.read(1) == np.float32(-9999.0))
    info_text = subprocess.check_output(["gdalinfo", str(zero_syn_path)], text=True)
    assert "LAYOUT=COG" in info_text

    # Verify non-zero compound synergy (design + AR)
    pos_syn = by_id["synth_100yr_slr3ft_synergy"]
    assert pos_syn["wet_area_km2"] > 0.0
    assert pos_syn["max_depth_m"] == pytest.approx(0.25, abs=0.05)

    ar_syn = by_id["synth_ar_20221231_synergy"]
    assert ar_syn["wet_area_km2"] > 0.0
    assert ar_syn["max_depth_m"] == pytest.approx(0.20, abs=0.05)

    # Verify AR coast-only entry pairs with AR storm ID and label
    ar_coast = by_id["synth_ar_20221231_coast_depth"]
    assert ar_coast["storm"] == "ar_20221231"
    assert "Dec 31, 2022 Atmospheric River" in ar_coast["label"]

    # Verify export_overlays_only still populates stats from existing COGs on disk
    exp_mod.export_overlays_only(cfg_path)
    manifest_rebuilt = json.loads(
        (web_dir / "manifest.json").read_text(encoding="utf-8")
    )
    by_id_rebuilt = {e["id"]: e for e in manifest_rebuilt["scenarios"]}
    assert len(by_id_rebuilt) == 13
    assert by_id_rebuilt["synth_100yr_slr0ft_synergy"]["wet_area_km2"] == 0.0
    assert by_id_rebuilt["synth_100yr_slr3ft_synergy"]["wet_area_km2"] > 0.0
    assert math.isclose(
        by_id_rebuilt["synth_100yr_slr3ft_synergy"]["max_depth_m"],
        pos_syn["max_depth_m"],
        abs_tol=0.05,
    )
