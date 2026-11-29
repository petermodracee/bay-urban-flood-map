"""Offline unit tests for v0.7 Phase 4.5 QA fixes (culverts, open underpasses, water/shoreline masks)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import geopandas as gpd
import numpy as np
from rasterio.transform import from_origin
from shapely.geometry import LineString

REPO_ROOT = Path(__file__).resolve().parent.parent
PREP_SCRIPT_PATH = REPO_ROOT / "pipeline" / "01_prep_terrain.py"
BUILD_SCRIPT_PATH = REPO_ROOT / "pipeline" / "02_build_sfincs.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prep_mod = _load_module("phase1_prep_terrain_v07_p45", PREP_SCRIPT_PATH)
build_mod = _load_module("phase2_build_sfincs_v07_p45", BUILD_SCRIPT_PATH)


def test_covered_tunnels_are_not_carved_and_become_type2_culverts() -> None:
    """Covered OSM tunnels (tunnel=yes/covered=yes) leave DEM roof intact and produce type-2 culverts."""
    xmin, ymax = 550000.0, 4180200.0
    transform = from_origin(xmin, ymax, 2.0, 2.0)  # 100 x 100 cells (200 m x 200 m)
    dem = np.full((100, 100), 10.0, dtype=np.float32)

    # Gentle slope: west side 12 m, east side 8 m, 20 m tall ridge in the middle (cols 35..65).
    dem[:, :35] = 12.0
    dem[:, 35:65] = 30.0
    dem[:, 65:] = 8.0
    # Slight low pockets right at each portal approach so portal snapping finds them.
    dem[50, 32] = 11.2
    dem[50, 68] = 7.3

    y_mid = ymax - 50 * 2.0 - 1.0
    y_foot = ymax - 25 * 2.0 - 1.0
    roads = gpd.GeoDataFrame(
        [
            {
                "osm_id": 9001,
                "highway": "motorway",
                "railway": None,
                "bridge": None,
                "tunnel": "yes",
                "covered": None,
                "layer": "-1",
                "name": "Ridge Tunnel",
                "geometry": LineString([(xmin + 68.0, y_mid), (xmin + 132.0, y_mid)]),
            },
            {
                "osm_id": 9002,
                "highway": "footway",
                "railway": None,
                "bridge": None,
                "tunnel": None,
                "covered": "yes",
                "layer": "-1",
                "name": "Park Underpass",
                "geometry": LineString([(xmin + 68.0, y_foot), (xmin + 132.0, y_foot)]),
            },
        ],
        crs="EPSG:26910",
    )

    # 1. identify_crossing_corridors must NOT carve covered tunnels.
    corridors = prep_mod.identify_crossing_corridors(
        roads_gdf_utm=roads,
        bridge_buffer_m=12.0,
        approach_sample_m=10.0,
    )
    assert len(corridors) == 0

    burned, stats = prep_mod.burn_underpasses_into_dem(
        dem_m=dem,
        transform=transform,
        nodata_value=-9999.0,
        corridors=corridors,
        carve_half_width_m=5.0,
        min_bump_m=0.15,
        max_bump_m=6.0,
    )
    assert stats["corridors_burned"] == 0
    assert float(burned[50, 50]) == 30.0  # Roof stays intact!

    # 2. build_culvert_structures_gdf creates type-2 culverts ordered upstream -> downstream,
    # with geometry-based par1 = mu * A * sqrt(2g) and pure-terrain subgrid cell snapping.
    bbox = [xmin, ymax - 200.0, xmin + 200.0, ymax]
    culverts_gdf = build_mod.build_culvert_structures_gdf(
        roads_gdf_utm=roads,
        dem_m=dem,
        dem_transform=transform,
        dem_nodata=-9999.0,
        bbox_epsg26910=bbox,
        grid_resolution_m=20.0,
        culverts_cfg={
            "mu": 0.6,
            "road_default_lanes": 2,
            "road_lane_width_m": 3.7,
            "road_clearance_m": 4.5,
            "pedestrian_width_m": 4.0,
            "pedestrian_height_m": 3.0,
            "pedestrian_arch_factor": 0.7853981634,
            "manual_culverts": [
                {
                    "name": "lobos_test",
                    "diameter_m": 2.0,
                    "coords_epsg26910": [
                        [xmin + 150.0, ymax - 150.0],
                        [xmin + 50.0, ymax - 150.0],
                    ],
                }
            ],
        },
        capacity_scale=0.5,
    )
    assert len(culverts_gdf) == 3
    assert set(culverts_gdf["type"].tolist()) == {2}

    by_name = {row["name"]: row for _, row in culverts_gdf.iterrows()}
    # 0.5 * 0.6 * (2*3.7*4.5) * sqrt(2*9.81) = 44.250
    assert abs(by_name["tunnel:Ridge Tunnel"]["par1"] - 44.250) < 0.05
    # 0.5 * 0.6 * (pi/4 * 4 * 3) * sqrt(2*9.81) = 12.524
    assert abs(by_name["tunnel:Park Underpass"]["par1"] - 12.524) < 0.05
    # 0.5 * 0.6 * (pi * 1^2) * sqrt(2*9.81) = 4.175
    assert abs(by_name["manual:lobos_test"]["par1"] - 4.175) < 0.05

    # Upstream (west, z=11.2) -> downstream (east, z=7.3)
    ridge_coords = list(by_name["tunnel:Ridge Tunnel"].geometry.coords)
    assert len(ridge_coords) == 2
    assert ridge_coords[0][0] < ridge_coords[1][0]


def test_open_bridge_underpass_carves_motorway_under_street_bridge_with_min_approach() -> (
    None
):
    """Open bridge=yes street overpass (like Halleck St over Presidio Pkwy) is carved using min approach."""
    xmin, ymax = 550000.0, 4180120.0
    transform = from_origin(xmin, ymax, 2.0, 2.0)  # 60 x 60 cells (120 m x 120 m)
    dem = np.full((60, 60), 10.0, dtype=np.float32)
    # 3 m bridge deck across middle (cols 27..33), plus a 12 m abutment lip at col 24.
    dem[:, 27:33] = 13.0
    dem[:, 24:27] = 11.5

    y_mid = ymax - 30 * 2.0 - 1.0
    x_mid = xmin + 30 * 2.0 + 1.0
    roads = gpd.GeoDataFrame(
        [
            {
                "osm_id": 1001,
                "highway": "tertiary",
                "railway": None,
                "bridge": "yes",
                "tunnel": None,
                "covered": None,
                "layer": "1",
                "name": "Halleck Street",
                "geometry": LineString([(x_mid, ymax - 10.0), (x_mid, ymax - 110.0)]),
            },
            {
                "osm_id": 1002,
                "highway": "motorway",
                "railway": None,
                "bridge": None,
                "tunnel": None,
                "covered": None,
                "layer": None,
                "name": "Presidio Parkway",
                "geometry": LineString([(xmin + 10.0, y_mid), (xmin + 110.0, y_mid)]),
            },
        ],
        crs="EPSG:26910",
    )

    corridors = prep_mod.identify_crossing_corridors(
        roads_gdf_utm=roads,
        bridge_buffer_m=6.0,
        approach_sample_m=10.0,
    )
    assert len(corridors) == 1
    assert corridors[0][3] == "bridge_underpass"

    burned, stats = prep_mod.burn_underpasses_into_dem(
        dem_m=dem,
        transform=transform,
        nodata_value=-9999.0,
        corridors=corridors,
        carve_half_width_m=4.0,
        min_bump_m=0.15,
        max_bump_m=6.0,
        approach_min_search_m=25.0,
    )
    assert stats["corridors_burned"] == 1
    # Min-approach sampling finds 10.0 m outside the 11.5 m lip and carves the deck to ~10.0 m.
    assert float(burned[30, 30]) < 10.2


def test_wse_extension_connectivity_and_ocean_below_mhhw_mask() -> None:
    """Outward WSE fill smooths edge, connectivity drops pockets behind walls, and ocean < MHHW is hidden."""
    export_mod = _load_module(
        "phase4_export_cog_v07_p45", REPO_ROOT / "pipeline" / "04_export_cog.py"
    )

    # 1. WSE outward extension fills 2 NaN rings around finite cells.
    zs = np.full((6, 6), np.nan, dtype=np.float32)
    zs[2:4, 2:4] = 2.5
    ext = export_mod.extend_wse_outward(zs, iterations=2)
    assert np.isfinite(ext[0, 0]) and abs(float(ext[0, 0]) - 2.5) < 1e-5

    # 2. Connectivity check drops isolated extended pocket behind a dry seawall.
    base_d = np.zeros((10, 10), dtype=np.float32)
    base_d[:, :4] = 0.4
    ext_d = base_d.copy()
    ext_d[:, 4] = 0.2  # connected shoreline extension -> keep
    ext_d[5:7, 7:9] = 0.3  # isolated pocket behind dry seawall cols 5..6 -> drop
    filtered, n_dropped = export_mod.filter_disconnected_edge_fragments(
        extended_depth_m=ext_d, base_depth_m=base_d, min_depth_m=0.05
    )
    assert n_dropped == 4
    assert abs(float(filtered[5, 4]) - 0.2) < 1e-5
    assert float(filtered[5, 7]) == 0.0

    # 3. Ocean-connected < MHHW masks beach/bay below MHHW, but preserves inland depression < MHHW.
    dem = np.full((10, 10), 3.0, dtype=np.float32)
    dem[:, 0:2] = -1.0  # open ocean (< 0 m seed)
    dem[:, 2:4] = 1.2  # beach slope connected to ocean, below MHHW (1.8 m)
    dem[5:8, 7:9] = (
        1.0  # inland depression below MHHW, separated by 3.0 m ridge -> NOT ocean!
    )
    ocean_mask = export_mod.compute_ocean_below_mhhw_mask(
        dem_m=dem, nodata_value=-9999.0, local_mhhw_m=1.8
    )
    assert bool(ocean_mask[5, 0]) is True
    assert bool(ocean_mask[5, 3]) is True
    assert bool(ocean_mask[5, 5]) is False
    assert bool(ocean_mask[6, 8]) is False  # Inland depression preserved!
