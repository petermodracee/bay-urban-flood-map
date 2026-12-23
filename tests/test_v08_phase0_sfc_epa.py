"""Offline unit tests for v0.8 Phase 0 generalizations (multi-county fetch, DEM audit, benchmark freeze)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString, Polygon

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_mod(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_parse_usgs_nwis_iv_json_converts_cfs_and_navd88() -> None:
    fetch_mod = _load_mod("fetch00", "pipeline/00_fetch_data.py")
    payload = {
        "value": {
            "timeSeries": [
                {
                    "variable": {
                        "variableCode": [{"value": "00060"}],
                        "noDataValue": -999999.0,
                    },
                    "values": [
                        {
                            "value": [
                                {
                                    "dateTime": "2022-12-31T00:00:00.000Z",
                                    "value": "100",
                                },
                                {
                                    "dateTime": "2022-12-31T00:15:00.000Z",
                                    "value": "5880",
                                },
                                {
                                    "dateTime": "2022-12-31T00:30:00.000Z",
                                    "value": "-999999",
                                },
                            ]
                        }
                    ],
                },
                {
                    "variable": {
                        "variableCode": [{"value": "00065"}],
                        "noDataValue": -999999.0,
                    },
                    "values": [
                        {
                            "value": [
                                {
                                    "dateTime": "2022-12-31T00:00:00.000Z",
                                    "value": "2.0",
                                },
                                {
                                    "dateTime": "2022-12-31T00:15:00.000Z",
                                    "value": "13.7",
                                },
                            ]
                        }
                    ],
                },
            ]
        }
    }
    rows = fetch_mod.parse_usgs_nwis_iv_json(
        payload,
        reference_time_utc="2022-12-31T00:00:00",
        gage_datum_navd88_ft=112.69,
    )
    assert len(rows) == 2
    assert rows[0]["time_min"] == 0.0
    assert rows[1]["time_min"] == 15.0
    assert rows[1]["discharge_m3_s"] == pytest.approx(5880.0 * 0.028316846592, rel=1e-5)
    assert rows[1]["wse_navd88_m"] == pytest.approx((112.69 + 13.7) * 0.3048, rel=1e-5)


def test_generate_design_fluvial_hydrograph_hits_peak_and_baseflow() -> None:
    fetch_mod = _load_mod("fetch00", "pipeline/00_fetch_data.py")
    rows = fetch_mod.generate_design_fluvial_hydrograph(
        duration_hr=24.0,
        timestep_min=15.0,
        peak_discharge_m3_s=254.9,
        baseflow_m3_s=1.0,
        peak_time_hr=13.0,
    )
    assert len(rows) == 97
    qs = [float(r["discharge_m3_s"]) for r in rows]
    assert max(qs) == pytest.approx(254.9, rel=1e-4)
    assert min(qs) >= 1.0
    peak_idx = int(np.argmax(qs))
    assert rows[peak_idx]["time_min"] == pytest.approx(13.0 * 60.0)


def test_parse_openfema_nfip_claims_multi_county() -> None:
    fetch_mod = _load_mod("fetch00", "pipeline/00_fetch_data.py")
    records = [
        {
            "censusGeoid": "06081611700",
            "countyCode": "06081",
            "yearOfLoss": 2022,
            "amountPaidOnBuildingClaim": 10000,
        },
        {
            "censusGeoid": "06085511000",
            "countyCode": "06085",
            "yearOfLoss": 2022,
            "amountPaidOnBuildingClaim": 20000,
        },
        {
            "censusGeoid": "06075010100",
            "countyCode": "06075",
            "yearOfLoss": 2022,
            "amountPaidOnBuildingClaim": 30000,
        },
    ]
    df = fetch_mod.parse_openfema_nfip_claims(records, county_fips=["06081", "06085"])
    assert set(df["census_tract"].tolist()) == {"06081611700", "06085511000"}
    assert int(df["claim_count"].sum()) == 2


def test_filter_tnm_items_multi_project_priority() -> None:
    fetch_mod = _load_mod("fetch00", "pipeline/00_fetch_data.py")
    items = [
        {
            "title": "CA_CaliforniaGaps_B23 x57y415",
            "downloadURL": "https://ex/CA_CaliforniaGaps_B23.tif",
            "format": "GeoTIFF",
        },
        {
            "title": "CA_SantaClaraCounty_2020_A20 x57y415",
            "downloadURL": "https://ex/CA_SantaClaraCounty_2020_A20.tif",
            "format": "GeoTIFF",
        },
        {
            "title": "CA_Other_2010",
            "downloadURL": "https://ex/CA_Other_2010.tif",
            "format": "GeoTIFF",
        },
    ]
    urls = fetch_mod.filter_tnm_items(
        items,
        project_substring=["CA_SantaClaraCounty_2020_A20", "CA_CaliforniaGaps_B23"],
    )
    assert urls == [
        "https://ex/CA_SantaClaraCounty_2020_A20.tif",
        "https://ex/CA_CaliforniaGaps_B23.tif",
    ]


def test_identify_waterway_bridge_corridors_and_audit_hydro_dem() -> None:
    prep_mod = _load_mod("prep01", "pipeline/01_prep_terrain.py")
    tf = from_origin(575000.0, 4146000.0, 2.0, 2.0)
    raw_dem = np.full((60, 60), 5.0, dtype=np.float32)
    # Creek channel along y=4145940 (row 30) at z=2.0 m, blocked by bridge deck at x=575060 (col 30) z=7.0 m
    raw_dem[28:33, :] = 2.0
    raw_dem[28:33, 28:33] = 7.0

    ww = gpd.GeoDataFrame(
        {"osm_id": [1], "waterway": ["stream"]},
        geometry=[LineString([(575010.0, 4145940.0), (575110.0, 4145940.0)])],
        crs="EPSG:26910",
    )
    roads = gpd.GeoDataFrame(
        {
            "osm_id": [2],
            "highway": ["primary"],
            "railway": [None],
            "bridge": ["yes"],
            "layer": ["1"],
        },
        geometry=[LineString([(575060.0, 4145900.0), (575060.0, 4145980.0)])],
        crs="EPSG:26910",
    )
    corridors = prep_mod.identify_waterway_bridge_corridors(
        ww, roads, bridge_buffer_m=10.0, approach_sample_m=10.0
    )
    assert len(corridors) == 1
    hydro_dem, burn_stats = prep_mod.burn_underpasses_into_dem(
        dem_m=raw_dem,
        transform=tf,
        nodata_value=-9999.0,
        corridors=corridors,
        carve_half_width_m=6.0,
        min_bump_m=0.15,
        max_bump_m=12.0,
        approach_min_search_m=0.0,
    )
    assert burn_stats["corridors_burned"] == 1
    assert float(hydro_dem[30, 30]) < 2.5

    # Audit passes when bridge is carved and no levee is breached
    levee = gpd.GeoDataFrame(
        {"Class": ["Embankment"], "Z_Mean": [6.0]},
        geometry=[LineString([(575010.0, 4145990.0), (575110.0, 4145990.0)])],
        crs="EPSG:26910",
    )
    report = prep_mod.audit_hydro_dem(
        raw_dem_m=raw_dem,
        hydro_dem_m=hydro_dem,
        transform=tf,
        nodata_value=-9999.0,
        burn_stats=burn_stats,
        shoreline_gdf_utm=levee,
        waterway_corridors=corridors,
    )
    assert report["status"] == "PASS"
    assert report["levee_breach_pixels"] == 0
    assert report["remaining_bridge_spikes_count"] == 0


def test_compute_wetland_and_mhhw_exclusion_mask_preserves_inland_polder() -> None:
    bench_mod = _load_mod("bench05", "pipeline/05_freeze_benchmark.py")
    tf = from_origin(576000.0, 4148000.0, 10.0, 10.0)
    dem = np.full((20, 20), 4.0, dtype=np.float32)
    nlcd = np.full((20, 20), 23, dtype=np.int16)
    # East edge (cols 15..19) is Bay below MHHW (1.0 m)
    dem[:, 15:] = 1.0
    nlcd[:, 17:] = 11
    # Inland polder (rows 5..9, cols 3..7) is also 1.0 m, protected by 4.0 m levee!
    dem[5:10, 3:8] = 1.0
    # OSM wetland polygon at rows 12..15, cols 5..9
    wetlands = gpd.GeoDataFrame(
        {"natural": ["wetland"]},
        geometry=[
            Polygon(
                [
                    (576050, 4147880),
                    (576100, 4147880),
                    (576100, 4147840),
                    (576050, 4147840),
                ]
            )
        ],
        crs="EPSG:26910",
    )
    excl = bench_mod.compute_wetland_and_mhhw_exclusion_mask(
        dem_m=dem,
        dem_nodata=-9999.0,
        nlcd_landcover=nlcd,
        transform=tf,
        mhhw_m=2.14,
        osm_wetlands_gdf_utm=wetlands,
    )
    assert bool(excl[10, 16]) is True  # Bay-connected below MHHW -> excluded
    assert bool(excl[7, 5]) is False  # Protected inland polder -> NOT excluded!
    assert bool(excl[13, 7]) is True  # OSM wetland -> excluded
