"""Prepare hydro-enforced DEM, Manning's n roughness, and Curve Number grids for SFINCS."""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
import yaml
from pyproj import CRS, Transformer
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import Affine, from_origin, rowcol, xy
from rasterio.warp import reproject
from rasterio.windows import Window
from rasterio.windows import transform as window_transform
from shapely.geometry import LineString, Point, box
from shapely.ops import linemerge

HSG_CODE_MAP: dict[str, int] = {"A": 1, "B": 2, "C": 3, "D": 4}

# Pervious TR-55 Curve Numbers indexed by (A, B, C, D) for NLCD land cover classes.
# Developed classes 21-24 use class 21 (urban open space) as the pervious end-member so
# blending with nlcd_impervious_pct does not double-count imperviousness.
PERVIOUS_CN_TABLE: dict[int, tuple[float, float, float, float]] = {
    21: (49.0, 69.0, 79.0, 84.0),
    31: (77.0, 86.0, 91.0, 94.0),
    41: (30.0, 55.0, 70.0, 77.0),
    42: (30.0, 55.0, 70.0, 77.0),
    43: (30.0, 55.0, 70.0, 77.0),
    52: (35.0, 56.0, 70.0, 77.0),
    71: (39.0, 61.0, 74.0, 80.0),
    81: (49.0, 69.0, 79.0, 84.0),
    82: (49.0, 69.0, 79.0, 84.0),
}

ELEVATED_LAYERS = frozenset({"1", "2", "3", "4"})
FREEWAY_HIGHWAYS = frozenset({"motorway", "motorway_link", "trunk", "trunk_link"})
BRIDGE_RAILWAYS = frozenset({"rail", "light_rail"})
TUNNEL_EXCLUDE_HIGHWAYS = frozenset({"steps", "corridor", "elevator", "platform"})
SURFACE_HIGHWAYS = frozenset(
    {
        "primary",
        "secondary",
        "tertiary",
        "residential",
        "unclassified",
        "service",
        "primary_link",
        "secondary_link",
        "tertiary_link",
    }
)
VEGETATION_NLCD_CLASSES = frozenset({41, 42, 43, 52, 71, 81, 82, 90, 95})
SHORELINE_DEFENSE_CLASSES = frozenset(
    {
        "Shoreline Protection Structure",
        "Embankment",
        "Berm",
        "Transportation Structure",
    }
)


def parse_hsg_code(hydgrpdcd: Any) -> int:
    """Convert a USDA HSG string (e.g. 'D', 'A/D') to 1=A, 2=B, 3=C, 4=D, or 0=unmapped."""
    if hydgrpdcd is None or (isinstance(hydgrpdcd, float) and math.isnan(hydgrpdcd)):
        return 0
    text = str(hydgrpdcd).strip().upper()
    if not text:
        return 0
    # Dual groups like A/D represent drained/undrained; take undrained class conservatively.
    if "/" in text:
        text = text.split("/")[-1].strip()
    return HSG_CODE_MAP.get(text, 0)


def assert_crs_equals(actual_crs: Any, expected_crs: str, label: str) -> None:
    """Assert that a dataset or configuration CRS matches the expected CRS."""
    if actual_crs is None:
        raise ValueError(f"{label} has no CRS; expected {expected_crs}")
    if CRS.from_user_input(actual_crs) != CRS.from_user_input(expected_crs):
        raise ValueError(
            f"{label} CRS mismatch: got {actual_crs}, expected {expected_crs}"
        )


def compute_target_grid(
    bbox_utm: Sequence[float], resolution_m: float
) -> tuple[int, int, Affine]:
    """Compute target raster (height, width, Affine transform) from EPSG:26910 bbox."""
    if len(bbox_utm) != 4:
        raise ValueError(f"Expected 4 coordinates in bbox, got {len(bbox_utm)}")
    if resolution_m <= 0:
        raise ValueError(f"resolution_m must be positive, got {resolution_m}")
    xmin, ymin, xmax, ymax = (float(v) for v in bbox_utm)
    if xmin >= xmax or ymin >= ymax:
        raise ValueError(f"Invalid bbox ordering: {bbox_utm}")

    width_f = (xmax - xmin) / resolution_m
    height_f = (ymax - ymin) / resolution_m
    width = round(width_f)
    height = round(height_f)
    if not (
        math.isclose(width_f, width, abs_tol=1e-6)
        and math.isclose(height_f, height, abs_tol=1e-6)
    ):
        raise ValueError(
            f"bbox {(xmin, ymin, xmax, ymax)} is not evenly divisible by resolution_m={resolution_m}"
        )
    transform = from_origin(xmin, ymax, resolution_m, resolution_m)
    return height, width, transform


def _extract_linestrings(geom: Any) -> list[LineString]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom]
    if hasattr(geom, "geoms"):
        lines: list[LineString] = []
        for part in geom.geoms:
            lines.extend(_extract_linestrings(part))
        return lines
    return []


PEDESTRIAN_TUNNEL_HIGHWAYS = frozenset(
    {"footway", "path", "cycleway", "pedestrian", "bridleway"}
)


def identify_tunnel_portals(
    roads_gdf_utm: gpd.GeoDataFrame,
    exclude_osm_ids: Sequence[int | str] | None = None,
    snap_tol_m: float = 1.0,
) -> list[dict[str, Any]]:
    """Identify portal-to-portal endpoints and approach lines for covered OSM highway tunnels.

    Covered tunnels (OSM tunnel=yes or covered=yes on highway=*, excluding indoor stairs/corridors)
    are represented as SFINCS type-2 drainage culverts rather than DEM carvings so tunnel roofs
    remain intact.
    """
    if roads_gdf_utm.empty:
        return []
    assert_crs_equals(roads_gdf_utm.crs, "EPSG:26910", "roads_gdf_utm")

    if exclude_osm_ids and "osm_id" in roads_gdf_utm.columns:
        excluded_set = {str(x).strip() for x in exclude_osm_ids if x is not None}
        if excluded_set:
            osm_series = roads_gdf_utm["osm_id"].astype(str).str.strip()
            roads_gdf_utm = roads_gdf_utm[~osm_series.isin(excluded_set)]
            if roads_gdf_utm.empty:
                return []

    has_hw = roads_gdf_utm["highway"].notna() & (
        ~roads_gdf_utm["highway"].isin(TUNNEL_EXCLUDE_HIGHWAYS)
    )
    is_tunnel = roads_gdf_utm["tunnel"].fillna("").astype(str).str.strip().eq("yes")
    if "covered" in roads_gdf_utm.columns:
        is_covered = (
            roads_gdf_utm["covered"].fillna("").astype(str).str.strip().eq("yes")
        )
    else:
        is_covered = False

    tunnel_rows = roads_gdf_utm[has_hw & (is_tunnel | is_covered)]
    if tunnel_rows.empty:
        return []

    non_tunnel_rows = roads_gdf_utm[has_hw & (~(is_tunnel | is_covered))]
    non_tunnel_lines: list[LineString] = []
    for geom in non_tunnel_rows.geometry:
        non_tunnel_lines.extend(_extract_linestrings(geom))

    edges: list[tuple[LineString, str, str, float | None, float | None]] = []
    has_lanes = "lanes" in tunnel_rows.columns
    has_width = "width" in tunnel_rows.columns

    def _parse_pos_float(val: Any) -> float | None:
        if val is None:
            return None
        txt = str(val).strip().split()[0].replace("m", "")
        if not txt or txt.lower() == "nan":
            return None
        try:
            f = float(txt)
            return f if f > 0.0 and math.isfinite(f) else None
        except ValueError:
            return None

    for _, row in tunnel_rows.iterrows():
        hw = str(row.get("highway") or "road").strip()
        raw_name = row.get("name")
        label = (
            str(raw_name).strip()
            if raw_name is not None and str(raw_name).strip() not in {"", "nan"}
            else hw
        )
        lanes_val = _parse_pos_float(row.get("lanes")) if has_lanes else None
        width_val = _parse_pos_float(row.get("width")) if has_width else None
        for line in _extract_linestrings(row.geometry):
            if line.length >= 1.0:
                edges.append((line, hw, label, lanes_val, width_val))

    if not edges:
        return []

    node_coords: list[tuple[float, float]] = []

    def _get_node(pt: tuple[float, float]) -> int:
        px, py = float(pt[0]), float(pt[1])
        for idx, (nx, ny) in enumerate(node_coords):
            if math.hypot(px - nx, py - ny) <= snap_tol_m:
                return idx
        node_coords.append((px, py))
        return len(node_coords) - 1

    edge_nodes: list[tuple[int, int]] = []
    adj: dict[int, list[tuple[int, int]]] = {}
    for e_idx, (line, _hw, _lbl, _ln, _wd) in enumerate(edges):
        u = _get_node(line.coords[0])
        v = _get_node(line.coords[-1])
        edge_nodes.append((u, v))
        adj.setdefault(u, []).append((v, e_idx))
        adj.setdefault(v, []).append((u, e_idx))

    visited_edges: set[int] = set()
    portals_out: list[dict[str, Any]] = []

    def _emit(
        line: LineString,
        hw: str,
        label: str,
        lanes_val: float | None,
        width_val: float | None,
    ) -> None:
        c0 = (float(line.coords[0][0]), float(line.coords[0][1]))
        c1 = (float(line.coords[-1][0]), float(line.coords[-1][1]))
        # Outward unit vectors pointing into the approach side (outside the covered tunnel).
        c0_in = (float(line.coords[1][0]), float(line.coords[1][1]))
        c1_in = (float(line.coords[-2][0]), float(line.coords[-2][1]))
        d0 = math.hypot(c0[0] - c0_in[0], c0[1] - c0_in[1]) or 1.0
        d1 = math.hypot(c1[0] - c1_in[0], c1[1] - c1_in[1]) or 1.0
        portals_out.append(
            {
                "name": label,
                "highway": hw,
                "is_pedestrian": hw in PEDESTRIAN_TUNNEL_HIGHWAYS,
                "lanes": lanes_val,
                "width_m": width_val,
                "line": line,
                "start_pt": Point(c0),
                "end_pt": Point(c1),
                "start_outward": ((c0[0] - c0_in[0]) / d0, (c0[1] - c0_in[1]) / d0),
                "end_outward": ((c1[0] - c1_in[0]) / d1, (c1[1] - c1_in[1]) / d1),
            }
        )

    for start_e in range(len(edges)):
        if start_e in visited_edges:
            continue
        comp_nodes: set[int] = set()
        comp_edges: list[int] = []
        queue = [edge_nodes[start_e][0]]
        comp_nodes.add(queue[0])
        while queue:
            cur = queue.pop(0)
            for nxt, e_idx in adj.get(cur, []):
                if e_idx not in visited_edges:
                    visited_edges.add(e_idx)
                    comp_edges.append(e_idx)
                if nxt not in comp_nodes:
                    comp_nodes.add(nxt)
                    queue.append(nxt)

        portals = [n for n in comp_nodes if len(adj.get(n, [])) == 1]
        comp_hw = edges[comp_edges[0]][1]
        comp_label = next(
            (edges[e][2] for e in comp_edges if edges[e][2] != edges[e][1]),
            edges[comp_edges[0]][2],
        )
        comp_lanes = next(
            (edges[e][3] for e in comp_edges if edges[e][3] is not None), None
        )
        comp_width = next(
            (edges[e][4] for e in comp_edges if edges[e][4] is not None), None
        )

        if len(comp_edges) == 1:
            line, hw, lbl, ln, wd = edges[comp_edges[0]]
            _emit(line, hw, lbl, ln, wd)
            continue

        if len(portals) < 2:
            for e_idx in comp_edges:
                line, hw, lbl, ln, wd = edges[e_idx]
                _emit(line, hw, lbl, ln, wd)
            continue

        covered_edges: set[int] = set()
        portal_pairs = [
            (portals[i], portals[j])
            for i in range(len(portals))
            for j in range(i + 1, len(portals))
        ]
        for p_start, p_end in portal_pairs:
            if len(covered_edges) == len(comp_edges):
                break
            parent: dict[int, tuple[int, int] | None] = {p_start: None}
            bfs_q = [p_start]
            found = False
            while bfs_q:
                cur = bfs_q.pop(0)
                if cur == p_end:
                    found = True
                    break
                for nxt, e_idx in adj.get(cur, []):
                    if nxt not in parent:
                        parent[nxt] = (cur, e_idx)
                        bfs_q.append(nxt)
            if not found:
                continue
            path_edges: list[tuple[int, int, int]] = []
            cur = p_end
            while parent[cur] is not None:
                prev_node, e_idx = parent[cur]  # type: ignore[misc]
                path_edges.append((prev_node, cur, e_idx))
                cur = prev_node
            path_edges.reverse()
            if not any(e_idx not in covered_edges for _, _, e_idx in path_edges):
                continue

            coords: list[tuple[float, float]] = []
            for prev_node, next_node, e_idx in path_edges:
                covered_edges.add(e_idx)
                seg_line = edges[e_idx][0]
                u, v = edge_nodes[e_idx]
                seg_coords = [(float(x), float(y)) for x, y in seg_line.coords]
                if prev_node == v and next_node == u:
                    seg_coords.reverse()
                if not coords:
                    coords.extend(seg_coords)
                else:
                    coords.extend(seg_coords[1:])
            _emit(LineString(coords), comp_hw, comp_label, comp_lanes, comp_width)

    return portals_out


def identify_crossing_corridors(
    roads_gdf_utm: gpd.GeoDataFrame,
    bridge_buffer_m: float,
    approach_sample_m: float,
    exclude_osm_ids: Sequence[int | str] | None = None,
) -> list[tuple[LineString, Point, Point, str]]:
    """Identify open-sky underpass corridors passing under elevated bridge=yes decks.

    Covered tunnels (tunnel=yes / covered=yes) are excluded here so their roofs remain
    intact in the DEM; they are modeled as SFINCS type-2 culverts in 02_build_sfincs.py.
    """
    if roads_gdf_utm.empty:
        return []
    assert_crs_equals(roads_gdf_utm.crs, "EPSG:26910", "roads_gdf_utm")

    if exclude_osm_ids and "osm_id" in roads_gdf_utm.columns:
        excluded_set = {str(x).strip() for x in exclude_osm_ids if x is not None}
        if excluded_set:
            osm_series = roads_gdf_utm["osm_id"].astype(str).str.strip()
            roads_gdf_utm = roads_gdf_utm[~osm_series.isin(excluded_set)]
            if roads_gdf_utm.empty:
                return []

    layer_str = roads_gdf_utm["layer"].fillna("").astype(str).str.strip()
    is_elevated = roads_gdf_utm["bridge"].notna() | layer_str.isin(ELEVATED_LAYERS)
    is_tunnel = roads_gdf_utm["tunnel"].fillna("").astype(str).str.strip().eq("yes")
    if "covered" in roads_gdf_utm.columns:
        is_covered = (
            roads_gdf_utm["covered"].fillna("").astype(str).str.strip().eq("yes")
        )
    else:
        is_covered = False

    # Elevated bridge decks: freeways, rail bridges, and surface-street overpasses
    # (e.g., Halleck St crossing over Presidio Parkway).
    elevated_bridges = roads_gdf_utm[
        is_elevated
        & (
            roads_gdf_utm["highway"].isin(FREEWAY_HIGHWAYS | SURFACE_HIGHWAYS)
            | roads_gdf_utm["railway"].isin(BRIDGE_RAILWAYS)
        )
    ]
    # Open-sky underpass roads: non-elevated surface streets and open depressed freeways,
    # explicitly excluding covered/tunnel segments.
    open_under_roads = roads_gdf_utm[
        roads_gdf_utm["highway"].isin(SURFACE_HIGHWAYS | FREEWAY_HIGHWAYS)
        & (~is_elevated)
        & (~(is_tunnel | is_covered))
    ]

    corridors: list[tuple[LineString, Point, Point, str]] = []
    if elevated_bridges.empty or open_under_roads.empty:
        return corridors

    bridge_union = elevated_bridges.geometry.union_all().buffer(bridge_buffer_m)
    surface_lines_raw: list[LineString] = []
    for geom in open_under_roads.geometry:
        surface_lines_raw.extend(_extract_linestrings(geom))
    if not surface_lines_raw:
        return corridors

    merged = linemerge(surface_lines_raw)
    merged_lines = _extract_linestrings(merged)

    for parent_line in merged_lines:
        if not parent_line.intersects(bridge_union):
            continue
        inter = parent_line.intersection(bridge_union)
        for seg in _extract_linestrings(inter):
            if seg.length < 1.0:
                continue
            d0 = parent_line.project(Point(seg.coords[0]))
            d1 = parent_line.project(Point(seg.coords[-1]))
            lo, hi = (d0, d1) if d0 <= d1 else (d1, d0)
            # Skip segments trapped completely inside the bridge buffer with no outside ground reference.
            if lo <= 0.5 and hi >= parent_line.length - 0.5:
                continue
            if d0 > d1:
                seg = LineString(list(seg.coords)[::-1])
            start_pt = parent_line.interpolate(max(0.0, lo - approach_sample_m))
            end_pt = parent_line.interpolate(
                min(parent_line.length, hi + approach_sample_m)
            )
            corridors.append((seg, start_pt, end_pt, "bridge_underpass"))

    return corridors


def identify_waterway_bridge_corridors(
    waterways_gdf_utm: gpd.GeoDataFrame,
    roads_gdf_utm: gpd.GeoDataFrame,
    bridge_buffer_m: float = 15.0,
    approach_sample_m: float = 15.0,
) -> list[tuple[LineString, Point, Point, str]]:
    """Identify creek/waterway segments crossing under road or rail bridges."""
    if waterways_gdf_utm.empty or roads_gdf_utm.empty:
        return []
    assert_crs_equals(waterways_gdf_utm.crs, "EPSG:26910", "waterways_gdf_utm")
    assert_crs_equals(roads_gdf_utm.crs, "EPSG:26910", "roads_gdf_utm")

    layer_str = roads_gdf_utm["layer"].fillna("").astype(str).str.strip()
    is_bridge = roads_gdf_utm["bridge"].notna() | layer_str.isin(ELEVATED_LAYERS)
    crossing_roads = roads_gdf_utm[
        is_bridge
        | roads_gdf_utm["highway"].isin(FREEWAY_HIGHWAYS | SURFACE_HIGHWAYS)
        | roads_gdf_utm["railway"].isin(BRIDGE_RAILWAYS)
    ]
    if crossing_roads.empty:
        return []

    road_union = crossing_roads.geometry.union_all().buffer(bridge_buffer_m)
    raw_water_lines: list[LineString] = []
    for geom in waterways_gdf_utm.geometry:
        raw_water_lines.extend(_extract_linestrings(geom))
    if not raw_water_lines:
        return []

    merged = linemerge(raw_water_lines)
    corridors: list[tuple[LineString, Point, Point, str]] = []
    for parent_line in _extract_linestrings(merged):
        if not parent_line.intersects(road_union):
            continue
        inter = parent_line.intersection(road_union)
        for seg in _extract_linestrings(inter):
            if seg.length < 1.0:
                continue
            d0 = parent_line.project(Point(seg.coords[0]))
            d1 = parent_line.project(Point(seg.coords[-1]))
            lo, hi = (d0, d1) if d0 <= d1 else (d1, d0)
            if lo <= 0.5 and hi >= parent_line.length - 0.5:
                continue
            if d0 > d1:
                seg = LineString(list(seg.coords)[::-1])
            start_pt = parent_line.interpolate(max(0.0, lo - approach_sample_m))
            end_pt = parent_line.interpolate(
                min(parent_line.length, hi + approach_sample_m)
            )
            corridors.append((seg, start_pt, end_pt, "creek_bridge"))
    return corridors


def audit_hydro_dem(
    raw_dem_m: np.ndarray,
    hydro_dem_m: np.ndarray,
    transform: Affine,
    nodata_value: float,
    burn_stats: dict[str, float | int],
    shoreline_stats: dict[str, int | float] | None = None,
    shoreline_gdf_utm: gpd.GeoDataFrame | None = None,
    waterway_corridors: Sequence[tuple[LineString, Point, Point, str]] = (),
    spike_threshold_m: float = 1.5,
    shoreline_half_width_m: float = 2.0,
) -> dict[str, Any]:
    """Pre-run hydro-DEM breach & bridge-carving QA audit (issue #91)."""
    valid = (
        (raw_dem_m != nodata_value)
        & (hydro_dem_m != nodata_value)
        & np.isfinite(raw_dem_m)
        & np.isfinite(hydro_dem_m)
    )
    diff = np.where(valid, hydro_dem_m - raw_dem_m, 0.0)
    carved_mask = valid & (diff < -1e-3)
    raised_mask = valid & (diff > 1e-3)

    levee_breach_pixels = 0
    levee_max_drop_m = 0.0
    if shoreline_gdf_utm is not None and not shoreline_gdf_utm.empty:
        if "Class" in shoreline_gdf_utm.columns:
            defenses = shoreline_gdf_utm[
                shoreline_gdf_utm["Class"].isin(SHORELINE_DEFENSE_CLASSES)
            ]
        else:
            defenses = shoreline_gdf_utm
        shapes = [
            (geom.buffer(shoreline_half_width_m), 1)
            for geom in defenses.geometry
            if geom is not None and not geom.is_empty
        ]
        if shapes:
            levee_mask = (
                rasterize(
                    shapes,
                    out_shape=raw_dem_m.shape,
                    transform=transform,
                    all_touched=True,
                    fill=0,
                    dtype=np.uint8,
                )
                == 1
            )
            breach = levee_mask & valid & (diff < -0.05)
            levee_breach_pixels = int(np.count_nonzero(breach))
            if levee_breach_pixels > 0:
                levee_max_drop_m = round(float(np.max(-diff[breach])), 4)

    remaining_bridge_spikes: list[dict[str, float | str]] = []
    for idx, (line, start_pt, end_pt, label) in enumerate(waterway_corridors):
        z_start = _sample_local_median(hydro_dem_m, transform, nodata_value, start_pt)
        z_end = _sample_local_median(hydro_dem_m, transform, nodata_value, end_pt)
        if z_start is None or z_end is None:
            continue
        bump = _max_bump_above_grade(
            hydro_dem_m, transform, nodata_value, line, z_start, z_end
        )
        if bump is not None and bump > spike_threshold_m:
            mid = line.interpolate(0.5, normalized=True)
            remaining_bridge_spikes.append(
                {
                    "index": idx,
                    "label": label,
                    "x_epsg26910": round(float(mid.x), 1),
                    "y_epsg26910": round(float(mid.y), 1),
                    "residual_bump_m": round(float(bump), 3),
                }
            )

    status = (
        "PASS"
        if levee_breach_pixels == 0 and len(remaining_bridge_spikes) == 0
        else "WARN"
    )
    return {
        "status": status,
        "valid_pixels": int(np.count_nonzero(valid)),
        "pixels_carved": int(np.count_nonzero(carved_mask)),
        "pixels_raised": int(np.count_nonzero(raised_mask)),
        "max_carve_depth_m": round(
            float(np.max(-diff[carved_mask])) if np.any(carved_mask) else 0.0, 4
        ),
        "levee_breach_pixels": levee_breach_pixels,
        "levee_max_drop_m": levee_max_drop_m,
        "waterway_corridors_checked": len(waterway_corridors),
        "remaining_bridge_spikes_count": len(remaining_bridge_spikes),
        "remaining_bridge_spikes": remaining_bridge_spikes[:25],
        "burn_stats": burn_stats,
        "shoreline_stats": shoreline_stats or {},
    }


def build_manual_underpass_corridors(
    manual_cuts_cfg: Sequence[dict[str, Any]] | None,
    target_crs: str = "EPSG:26910",
) -> list[tuple[LineString, Point, Point, str]]:
    """Build explicit manual underpass cut corridors from config entries."""
    if not manual_cuts_cfg:
        return []
    assert_crs_equals(target_crs, "EPSG:26910", "target_crs")
    to_utm = Transformer.from_crs("EPSG:4326", target_crs, always_xy=True)
    corridors: list[tuple[LineString, Point, Point, str]] = []
    for idx, entry in enumerate(manual_cuts_cfg):
        name = str(entry.get("name") or f"cut_{idx}")
        if entry.get("coords_epsg26910"):
            pts = [(float(p[0]), float(p[1])) for p in entry["coords_epsg26910"]]
        elif entry.get("coords_lonlat"):
            pts = [
                to_utm.transform(float(p[0]), float(p[1]))
                for p in entry["coords_lonlat"]
            ]
        else:
            raise ValueError(
                f"manual_underpass_cuts[{idx}] ('{name}') must specify "
                "'coords_epsg26910' or 'coords_lonlat'"
            )
        if len(pts) < 2:
            raise ValueError(
                f"manual_underpass_cuts[{idx}] ('{name}') needs at least 2 points"
            )
        line = LineString(pts)
        if line.length < 1.0:
            continue
        corridors.append((line, Point(pts[0]), Point(pts[-1]), f"manual:{name}"))
    return corridors


def _sample_local_median(
    dem_m: np.ndarray,
    transform: Affine,
    nodata_value: float,
    pt: Point,
) -> float | None:
    height, width = dem_m.shape
    r, c = rowcol(transform, pt.x, pt.y)
    if r < 0 or r >= height or c < 0 or c >= width:
        return None
    r0 = max(0, r - 1)
    r1 = min(height, r + 2)
    c0 = max(0, c - 1)
    c1 = min(width, c + 2)
    patch = dem_m[r0:r1, c0:c1]
    valid = patch[(patch != nodata_value) & np.isfinite(patch)]
    if valid.size == 0:
        return None
    return float(np.median(valid))


def _max_centerline_elevation(
    dem_m: np.ndarray,
    transform: Affine,
    nodata_value: float,
    line: LineString,
) -> float | None:
    height, width = dem_m.shape
    n_samples = max(5, math.ceil(line.length) + 1)
    vals: list[float] = []
    for frac in np.linspace(0.0, 1.0, n_samples):
        pt = line.interpolate(float(frac), normalized=True)
        r, c = rowcol(transform, pt.x, pt.y)
        if 0 <= r < height and 0 <= c < width:
            val = float(dem_m[r, c])
            if val != nodata_value and math.isfinite(val):
                vals.append(val)
    return max(vals) if vals else None


def _max_bump_above_grade(
    dem_m: np.ndarray,
    transform: Affine,
    nodata_value: float,
    line: LineString,
    z_start: float,
    z_end: float,
) -> float | None:
    height, width = dem_m.shape
    n_samples = max(5, math.ceil(line.length) + 1)
    bumps: list[float] = []
    for frac in np.linspace(0.0, 1.0, n_samples):
        pt = line.interpolate(float(frac), normalized=True)
        r, c = rowcol(transform, pt.x, pt.y)
        if 0 <= r < height and 0 <= c < width:
            val = float(dem_m[r, c])
            if val != nodata_value and math.isfinite(val):
                z_grade = (1.0 - float(frac)) * z_start + float(frac) * z_end
                bumps.append(val - z_grade)
    return max(bumps) if bumps else None


def _sample_approach_min_elevation(
    dem_m: np.ndarray,
    transform: Affine,
    nodata_value: float,
    anchor_pt: Point,
    portal_pt: Point,
    max_search_m: float = 25.0,
) -> float | None:
    """Sample the minimum valid DEM elevation along 0..max_search_m of an underpass approach."""
    dx = anchor_pt.x - portal_pt.x
    dy = anchor_pt.y - portal_pt.y
    dist = math.hypot(dx, dy)
    if dist < 1e-3:
        return _sample_local_median(dem_m, transform, nodata_value, anchor_pt)
    ux, uy = dx / dist, dy / dist
    search_len = max(dist, max_search_m)
    samples: list[float] = []
    n_steps = max(3, math.ceil(search_len / 4.0) + 1)
    for d in np.linspace(0.0, search_len, n_steps):
        pt = Point(portal_pt.x + float(d) * ux, portal_pt.y + float(d) * uy)
        z = _sample_local_median(dem_m, transform, nodata_value, pt)
        if z is not None:
            samples.append(z)
    if not samples:
        return _sample_local_median(dem_m, transform, nodata_value, anchor_pt)
    return float(min(samples))


def burn_underpasses_into_dem(
    dem_m: np.ndarray,
    transform: Affine,
    nodata_value: float,
    corridors: Sequence[tuple[LineString, Point, Point, str]],
    carve_half_width_m: float,
    min_bump_m: float,
    max_bump_m: float | None = 6.0,
    approach_min_search_m: float = 25.0,
) -> tuple[np.ndarray, dict[str, float | int]]:
    """Burn linear street grades downward through artificial bridge/dam spikes in the DEM."""
    out_dem = dem_m.astype(np.float32, copy=True)
    height, width = out_dem.shape
    corridors_burned = 0
    corridors_skipped_max_bump = 0
    corridors_bypassed_max_bump = 0
    pixels_modified = 0
    max_carve_depth_m = 0.0

    for line, start_pt, end_pt, label in corridors:
        if label == "bridge_underpass" and approach_min_search_m > 0.0:
            z_start = _sample_approach_min_elevation(
                out_dem,
                transform,
                nodata_value,
                start_pt,
                Point(line.coords[0]),
                max_search_m=approach_min_search_m,
            )
            z_end = _sample_approach_min_elevation(
                out_dem,
                transform,
                nodata_value,
                end_pt,
                Point(line.coords[-1]),
                max_search_m=approach_min_search_m,
            )
        else:
            z_start = _sample_local_median(out_dem, transform, nodata_value, start_pt)
            z_end = _sample_local_median(out_dem, transform, nodata_value, end_pt)
        if z_start is None or z_end is None:
            continue

        bypass_max_bump = label.startswith("manual:")
        if bypass_max_bump:
            bump_m = _max_bump_above_grade(
                out_dem, transform, nodata_value, line, z_start, z_end
            )
            if bump_m is None or bump_m < min_bump_m:
                continue
            if max_bump_m is not None and bump_m > max_bump_m:
                corridors_bypassed_max_bump += 1
        else:
            z_center_max = _max_centerline_elevation(
                out_dem, transform, nodata_value, line
            )
            if z_center_max is None:
                continue
            bump_m = z_center_max - max(z_start, z_end)
            if bump_m < min_bump_m:
                continue
            if max_bump_m is not None and bump_m > max_bump_m:
                corridors_skipped_max_bump += 1
                continue

        corridor_poly = line.buffer(carve_half_width_m)
        minx, miny, maxx, maxy = corridor_poly.bounds
        r_top, c_left = rowcol(transform, minx, maxy)
        r_bot, c_right = rowcol(transform, maxx, miny)

        r0 = max(0, min(r_top, r_bot) - 1)
        r1 = min(height, max(r_top, r_bot) + 2)
        c0 = max(0, min(c_left, c_right) - 1)
        c1 = min(width, max(c_left, c_right) + 2)
        if r0 >= r1 or c0 >= c1:
            continue

        win = Window(col_off=c0, row_off=r0, width=c1 - c0, height=r1 - r0)
        win_tf = window_transform(win, transform)
        mask = rasterize(
            [(corridor_poly, 1)],
            out_shape=(r1 - r0, c1 - c0),
            transform=win_tf,
            all_touched=True,
            fill=0,
            dtype=np.uint8,
        )
        local_rows, local_cols = np.where(mask == 1)
        if local_rows.size == 0:
            continue

        corridor_modified = False
        xs, ys = xy(win_tf, local_rows, local_cols, offset="center")
        for lr, lc, x_coord, y_coord in zip(
            local_rows, local_cols, xs, ys, strict=True
        ):
            gr = r0 + int(lr)
            gc = c0 + int(lc)
            current_z = float(out_dem[gr, gc])
            if current_z == nodata_value or not math.isfinite(current_z):
                continue
            t = float(
                line.project(Point(float(x_coord), float(y_coord)), normalized=True)
            )
            z_target = (1.0 - t) * z_start + t * z_end
            if z_target < current_z:
                carve_depth_m = current_z - z_target
                out_dem[gr, gc] = np.float32(z_target)
                pixels_modified += 1
                max_carve_depth_m = max(max_carve_depth_m, carve_depth_m)
                corridor_modified = True

        if corridor_modified:
            corridors_burned += 1

    stats: dict[str, float | int] = {
        "corridors_evaluated": len(corridors),
        "corridors_burned": corridors_burned,
        "corridors_skipped_max_bump": corridors_skipped_max_bump,
        "corridors_bypassed_max_bump": corridors_bypassed_max_bump,
        "pixels_modified": pixels_modified,
        "max_carve_depth_m": round(max_carve_depth_m, 4),
    }
    return out_dem, stats


def apply_building_footprints(
    dem_m: np.ndarray,
    manning_n: np.ndarray,
    building_mask: np.ndarray,
    handling: str,
    building_elevation_bump_m: float,
    building_manning_n: float,
    nodata_value: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Enforce building footprints via elevation bump and/or elevated Manning's n."""
    if handling not in {"elevation_bump", "high_manning"}:
        raise ValueError(f"Unsupported building_handling mode: {handling}")

    out_dem = dem_m.astype(np.float32, copy=True)
    out_manning = manning_n.astype(np.float32, copy=True)

    valid_bldg = (
        building_mask.astype(bool) & (out_dem != nodata_value) & np.isfinite(out_dem)
    )
    if handling == "elevation_bump":
        out_dem[valid_bldg] += np.float32(building_elevation_bump_m)
    out_manning[valid_bldg] = np.float32(building_manning_n)
    return out_dem, out_manning


def enforce_shoreline_crests(
    dem_m: np.ndarray,
    transform: Affine,
    nodata_value: float,
    structures_gdf_utm: gpd.GeoDataFrame,
    elevation_col: str = "Z_Mean",
    half_width_m: float = 2.0,
) -> tuple[np.ndarray, dict[str, int | float]]:
    """Enforce SFEI shoreline defense crest elevations upward onto valid DEM cells."""
    out_dem = dem_m.astype(np.float32, copy=True)
    if structures_gdf_utm.empty:
        return out_dem, {"structures_used": 0, "pixels_raised": 0, "max_raise_m": 0.0}
    assert_crs_equals(structures_gdf_utm.crs, "EPSG:26910", "structures_gdf_utm")

    if (
        "Class" not in structures_gdf_utm.columns
        or elevation_col not in structures_gdf_utm.columns
    ):
        raise ValueError(
            f"Shoreline structures layer missing required columns 'Class' or '{elevation_col}'"
        )

    valid_rows = structures_gdf_utm[
        structures_gdf_utm["Class"].isin(SHORELINE_DEFENSE_CLASSES)
    ].copy()
    valid_rows[elevation_col] = valid_rows[elevation_col].astype(float)
    valid_rows = valid_rows[
        np.isfinite(valid_rows[elevation_col]) & (valid_rows[elevation_col] > 0.0)
    ]
    if valid_rows.empty:
        return out_dem, {"structures_used": 0, "pixels_raised": 0, "max_raise_m": 0.0}

    # Sort ascending so higher crest elevations overwrite lower overlapping segments.
    valid_rows = valid_rows.sort_values(elevation_col, ascending=True)
    shapes = [
        (geom.buffer(half_width_m), float(elev))
        for geom, elev in zip(
            valid_rows.geometry, valid_rows[elevation_col], strict=True
        )
        if geom is not None and not geom.is_empty
    ]
    if not shapes:
        return out_dem, {"structures_used": 0, "pixels_raised": 0, "max_raise_m": 0.0}

    crest_grid = rasterize(
        shapes,
        out_shape=out_dem.shape,
        transform=transform,
        all_touched=True,
        fill=float(nodata_value),
        dtype="float32",
    )
    valid_dem = (out_dem != nodata_value) & np.isfinite(out_dem)
    raised = valid_dem & (crest_grid > out_dem)
    pixels_raised = int(np.sum(raised))
    max_raise_m = (
        float(np.max(crest_grid[raised] - out_dem[raised]))
        if pixels_raised > 0
        else 0.0
    )
    out_dem[raised] = crest_grid[raised]

    return out_dem, {
        "structures_used": len(shapes),
        "pixels_raised": pixels_raised,
        "max_raise_m": round(max_raise_m, 4),
    }


def compute_curve_number_grid(
    nlcd_landcover: np.ndarray,
    nlcd_impervious_pct: np.ndarray,
    hsg_code: np.ndarray,
    valid_mask: np.ndarray,
    default_urban_hsg: str = "D",
    nodata_value: float = -9999.0,
) -> np.ndarray:
    """Compute TR-55 composite Curve Number grid from NLCD land cover, impervious %, and HSG."""
    default_code = parse_hsg_code(default_urban_hsg)
    if default_code == 0:
        raise ValueError(f"Invalid default_urban_hsg: {default_urban_hsg}")

    hsg_idx = np.where((hsg_code >= 1) & (hsg_code <= 4), hsg_code, default_code) - 1
    f_imp = np.clip(nlcd_impervious_pct.astype(np.float32), 0.0, 100.0) / np.float32(
        100.0
    )

    urban_open_table = np.array(PERVIOUS_CN_TABLE[21], dtype=np.float32)
    pervious_cn = urban_open_table[hsg_idx]
    for nlcd_cls, cn_tuple in PERVIOUS_CN_TABLE.items():
        if nlcd_cls == 21:
            continue
        cls_mask = nlcd_landcover == nlcd_cls
        if np.any(cls_mask):
            cls_table = np.array(cn_tuple, dtype=np.float32)
            pervious_cn[cls_mask] = cls_table[hsg_idx[cls_mask]]

    cn = (np.float32(1.0) - f_imp) * pervious_cn + f_imp * np.float32(98.0)

    cn[nlcd_landcover == 11] = np.float32(100.0)
    wetland_mask = (nlcd_landcover == 90) | (nlcd_landcover == 95)
    cn[wetland_mask] = np.float32(98.0)

    cn = np.clip(cn, np.float32(30.0), np.float32(100.0)).astype(np.float32)
    cn[~valid_mask] = np.float32(nodata_value)
    return cn


def apply_waterway_channel_manning_n(
    manning_n: np.ndarray,
    building_mask: np.ndarray,
    waterways_gdf_utm: gpd.GeoDataFrame,
    transform: Affine,
    channel_manning_n: float,
    half_width_m: float = 12.0,
    waterway_types: Sequence[str] = ("stream", "river"),
    nodata_value: float = -9999.0,
) -> tuple[np.ndarray, int]:
    """Enforce vegetated natural-channel Manning's n along OSM stream/river corridors.

    Applies upward-only (never lowers denser riparian vegetation or buildings) so
    30 m NLCD urban pixels overlapping incised natural creeks do not under-estimate
    channel roughness (Chow, 1959; Arcement & Schneider, 1989).
    """
    out = manning_n.astype(np.float32, copy=True)
    if waterways_gdf_utm.empty or channel_manning_n <= 0.0 or half_width_m <= 0.0:
        return out, 0
    if "waterway" in waterways_gdf_utm.columns:
        allowed = {str(t).strip().lower() for t in waterway_types}
        sub = waterways_gdf_utm[
            waterways_gdf_utm["waterway"]
            .fillna("")
            .str.strip()
            .str.lower()
            .isin(allowed)
        ]
    else:
        sub = waterways_gdf_utm
    shapes = [
        (geom.buffer(float(half_width_m)), 1)
        for geom in sub.geometry
        if geom is not None and not geom.is_empty
    ]
    if not shapes:
        return out, 0
    ch_mask = rasterize(
        shapes,
        out_shape=out.shape,
        transform=transform,
        fill=0,
        dtype=np.uint8,
    ).astype(bool)
    valid = (out != nodata_value) & np.isfinite(out) & (~building_mask) & ch_mask
    raise_mask = valid & (out < np.float32(channel_manning_n))
    out[raise_mask] = np.float32(channel_manning_n)
    return out, int(np.count_nonzero(raise_mask))


def compute_manning_n_grid(
    nlcd_landcover: np.ndarray,
    nlcd_impervious_pct: np.ndarray,
    valid_mask: np.ndarray,
    manning_n_paved: float = 0.020,
    manning_n_water: float = 0.020,
    manning_n_open_space: float = 0.035,
    manning_n_vegetation: float = 0.060,
    nodata_value: float = -9999.0,
) -> np.ndarray:
    """Compute surface Manning's n roughness grid from NLCD land cover and imperviousness."""
    f_imp = np.clip(nlcd_impervious_pct.astype(np.float32), 0.0, 100.0) / np.float32(
        100.0
    )
    manning = np.full(
        nlcd_landcover.shape, np.float32(manning_n_open_space), dtype=np.float32
    )

    manning[nlcd_landcover == 11] = np.float32(manning_n_water)
    manning[nlcd_landcover == 31] = np.float32(0.030)

    developed_mask = (
        (nlcd_landcover == 22) | (nlcd_landcover == 23) | (nlcd_landcover == 24)
    )
    manning[developed_mask] = (np.float32(1.0) - f_imp[developed_mask]) * np.float32(
        manning_n_open_space
    ) + f_imp[developed_mask] * np.float32(manning_n_paved)

    veg_mask = np.isin(nlcd_landcover, list(VEGETATION_NLCD_CLASSES))
    manning[veg_mask] = np.float32(manning_n_vegetation)

    manning[~valid_mask] = np.float32(nodata_value)
    return manning


def _reproject_to_grid(
    src_path: Path,
    dst_shape: tuple[int, int],
    dst_transform: Affine,
    dst_crs: str,
    resampling: Resampling,
    dst_dtype: np.dtype[Any],
    dst_nodata: float | None,
    expected_src_crs: str | None = None,
    ignore_src_nodata: bool = False,
) -> np.ndarray:
    with rasterio.open(src_path) as src:
        if expected_src_crs is not None:
            assert_crs_equals(src.crs, expected_src_crs, str(src_path))
        elif src.crs is None:
            raise ValueError(f"{src_path} is missing CRS")

        src_data = src.read(1)
        src_nodata = None if ignore_src_nodata else src.nodata
        fill_val = 0 if dst_nodata is None else dst_nodata
        dst_data = np.full(dst_shape, fill_val, dtype=dst_dtype)

        reproject(
            source=src_data,
            destination=dst_data,
            src_transform=src.transform,
            src_crs=src.crs,
            src_nodata=src_nodata,
            dst_transform=dst_transform,
            dst_crs=dst_crs,
            dst_nodata=None if ignore_src_nodata else dst_nodata,
            resampling=resampling,
        )
    return dst_data


def _write_geotiff(
    output_path: Path,
    data: np.ndarray,
    transform: Affine,
    crs: str,
    nodata_value: float,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.tif")
    height, width = data.shape
    profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 1,
        "dtype": "float32",
        "crs": crs,
        "transform": transform,
        "nodata": nodata_value,
        "compress": "LZW",
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "BIGTIFF": "IF_SAFER",
    }
    with rasterio.open(tmp_path, "w", **profile) as dst:
        dst.write(data.astype(np.float32, copy=False), 1)
    tmp_path.replace(output_path)

    with rasterio.open(output_path) as verify_ds:
        assert_crs_equals(verify_ds.crs, crs, str(output_path))


def prep_terrain(config_path: Path, force: bool = False) -> None:
    """Load config and prepare hydro-enforced terrain, roughness, and Curve Number grids."""
    with config_path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    project = cfg["project"]
    domain = cfg["domain"]
    tprep = cfg["terrain_prep"]

    project_crs = str(project["crs"])
    assert_crs_equals(project_crs, "EPSG:26910", "config.project.crs")

    hydro_dem_path = Path(tprep["hydro_dem_file"])
    manning_n_path = Path(tprep["manning_n_file"])
    curve_number_path = Path(tprep["curve_number_file"])
    if (
        not force
        and hydro_dem_path.exists()
        and manning_n_path.exists()
        and curve_number_path.exists()
    ):
        print(
            "[01_prep_terrain] Skipping existing processed terrain grids (use --force to rebuild)."
        )
        return

    bbox_utm = domain["bbox_epsg26910"]
    subgrid_res_m = float(domain["subgrid_resolution_m"])
    nodata_value = float(tprep.get("nodata_value", -9999.0))
    height, width, dst_transform = compute_target_grid(bbox_utm, subgrid_res_m)
    dst_shape = (height, width)

    print(
        f"[01_prep_terrain] Project: {project['name']} ({project_crs}), "
        f"grid={width}x{height} @ {subgrid_res_m} m"
    )

    # 1. Reproject/clip rasters to target EPSG:26910 grid.
    dem_m = _reproject_to_grid(
        src_path=Path(domain["dem_source"]),
        dst_shape=dst_shape,
        dst_transform=dst_transform,
        dst_crs=project_crs,
        resampling=Resampling.bilinear,
        dst_dtype=np.dtype(np.float32),
        dst_nodata=nodata_value,
        expected_src_crs=project_crs,
    )
    nlcd_lc = _reproject_to_grid(
        src_path=Path(domain["nlcd_landcover_source"]),
        dst_shape=dst_shape,
        dst_transform=dst_transform,
        dst_crs=project_crs,
        resampling=Resampling.nearest,
        dst_dtype=np.dtype(np.uint8),
        dst_nodata=0,
    )
    # MRLC NLCD impervious uses 0 as NoData for 0% impervious; treat as 0% rather than missing.
    nlcd_imp = _reproject_to_grid(
        src_path=Path(domain["nlcd_impervious_source"]),
        dst_shape=dst_shape,
        dst_transform=dst_transform,
        dst_crs=project_crs,
        resampling=Resampling.nearest,
        dst_dtype=np.dtype(np.uint8),
        dst_nodata=None,
        ignore_src_nodata=True,
    )

    valid_mask = (dem_m != nodata_value) & np.isfinite(dem_m)

    # 2. Reproject/clip vector layers to EPSG:26910.
    study_poly = box(*bbox_utm)
    roads_clip_poly = study_poly.buffer(50.0)

    hsg_gdf = gpd.read_file(Path(domain["hsg_soils_source"]))
    if hsg_gdf.crs is None:
        raise ValueError("hsg_soils_source is missing CRS")
    hsg_utm = hsg_gdf.to_crs(project_crs)
    hsg_utm = hsg_utm[hsg_utm.intersects(study_poly)].copy()
    hsg_utm["hsg_code"] = hsg_utm["hydgrpdcd"].map(parse_hsg_code)
    hsg_shapes = [
        (geom, int(code))
        for geom, code in zip(hsg_utm.geometry, hsg_utm["hsg_code"], strict=True)
        if geom is not None and not geom.is_empty and int(code) > 0
    ]
    hsg_grid = (
        rasterize(
            hsg_shapes,
            out_shape=dst_shape,
            transform=dst_transform,
            fill=0,
            dtype=np.uint8,
        )
        if hsg_shapes
        else np.zeros(dst_shape, dtype=np.uint8)
    )

    bldgs_gdf = gpd.read_file(Path(domain["buildings_source"]))
    if bldgs_gdf.crs is None:
        raise ValueError("buildings_source is missing CRS")
    bldgs_utm = bldgs_gdf.to_crs(project_crs)
    bldgs_utm = bldgs_utm[bldgs_utm.intersects(study_poly)]
    bldg_shapes = [
        (geom, 1)
        for geom in bldgs_utm.geometry
        if geom is not None and not geom.is_empty
    ]
    building_mask = (
        rasterize(
            bldg_shapes,
            out_shape=dst_shape,
            transform=dst_transform,
            fill=0,
            dtype=np.uint8,
        ).astype(bool)
        if bldg_shapes
        else np.zeros(dst_shape, dtype=bool)
    )

    roads_gdf = gpd.read_file(Path(domain["roads_rail_source"]))
    if roads_gdf.crs is None:
        raise ValueError("roads_rail_source is missing CRS")
    roads_utm = roads_gdf.to_crs(project_crs)
    roads_utm = roads_utm[roads_utm.intersects(roads_clip_poly)].copy()

    # 3. Compute Curve Number & Manning's n grids, enforce buildings, then burn underpasses.
    cn_grid = compute_curve_number_grid(
        nlcd_landcover=nlcd_lc,
        nlcd_impervious_pct=nlcd_imp,
        hsg_code=hsg_grid,
        valid_mask=valid_mask,
        default_urban_hsg=str(tprep.get("default_urban_hsg", "D")),
        nodata_value=nodata_value,
    )
    manning_grid = compute_manning_n_grid(
        nlcd_landcover=nlcd_lc,
        nlcd_impervious_pct=nlcd_imp,
        valid_mask=valid_mask,
        manning_n_paved=float(tprep.get("manning_n_paved", 0.020)),
        manning_n_water=float(tprep.get("manning_n_water", 0.020)),
        manning_n_open_space=float(tprep.get("manning_n_open_space", 0.035)),
        manning_n_vegetation=float(tprep.get("manning_n_vegetation", 0.060)),
        nodata_value=nodata_value,
    )

    dem_bldg_m, manning_bldg = apply_building_footprints(
        dem_m=dem_m,
        manning_n=manning_grid,
        building_mask=building_mask,
        handling=str(tprep.get("building_handling", "elevation_bump")),
        building_elevation_bump_m=float(tprep.get("building_elevation_bump_m", 3.0)),
        building_manning_n=float(tprep.get("building_manning_n", 0.30)),
        nodata_value=nodata_value,
    )

    shoreline_src = domain.get("shoreline_structures_source")
    shore_utm: gpd.GeoDataFrame | None = None
    shore_stats: dict[str, int | float] | None = None
    if shoreline_src:
        shore_gdf = gpd.read_file(Path(shoreline_src))
        if shore_gdf.crs is None:
            raise ValueError("shoreline_structures_source is missing CRS")
        shore_utm = shore_gdf.to_crs(project_crs)
        shore_utm = shore_utm[shore_utm.intersects(study_poly)].copy()
        dem_bldg_m, shore_stats = enforce_shoreline_crests(
            dem_m=dem_bldg_m,
            transform=dst_transform,
            nodata_value=nodata_value,
            structures_gdf_utm=shore_utm,
            elevation_col=str(tprep.get("shoreline_elevation_col", "Z_Mean")),
            half_width_m=float(tprep.get("shoreline_crest_half_width_m", 2.0)),
        )
        print(
            "[01_prep_terrain] Shoreline crest enforcement: "
            f"structures={shore_stats['structures_used']}, "
            f"pixels_raised={shore_stats['pixels_raised']}, "
            f"max_raise_m={shore_stats['max_raise_m']}"
        )

    corridors = identify_crossing_corridors(
        roads_gdf_utm=roads_utm,
        bridge_buffer_m=float(tprep.get("bridge_buffer_m", 12.0)),
        approach_sample_m=float(tprep.get("approach_sample_m", 10.0)),
        exclude_osm_ids=tprep.get("carve_exclude_osm_ids"),
    )
    manual_corridors = build_manual_underpass_corridors(
        tprep.get("manual_underpass_cuts"),
        target_crs=project_crs,
    )
    corridors.extend(manual_corridors)
    raw_max_bump = tprep.get("max_bump_m", 6.0)
    max_bump_m = float(raw_max_bump) if raw_max_bump is not None else None
    hydro_dem_m, burn_stats = burn_underpasses_into_dem(
        dem_m=dem_bldg_m,
        transform=dst_transform,
        nodata_value=nodata_value,
        corridors=corridors,
        carve_half_width_m=float(tprep.get("carve_half_width_m", 5.0)),
        min_bump_m=float(tprep.get("min_bump_m", 0.15)),
        max_bump_m=max_bump_m,
    )

    waterway_corridors: list[tuple[LineString, Point, Point, str]] = []
    waterways_src = domain.get("osm_waterways_source")
    if waterways_src and Path(str(waterways_src)).exists():
        ww_gdf = gpd.read_file(Path(str(waterways_src)))
        if ww_gdf.crs is None:
            raise ValueError("osm_waterways_source is missing CRS")
        ww_utm = ww_gdf.to_crs(project_crs)
        ww_utm = ww_utm[ww_utm.intersects(roads_clip_poly)].copy()
        ww_ch_n_raw = tprep.get("waterway_channel_manning_n")
        if ww_ch_n_raw is not None:
            ww_ch_n = float(ww_ch_n_raw)
            ww_hw_m = float(tprep.get("waterway_channel_half_width_m", 12.0))
            manning_bldg, ch_n_px = apply_waterway_channel_manning_n(
                manning_n=manning_bldg,
                building_mask=building_mask,
                waterways_gdf_utm=ww_utm,
                transform=dst_transform,
                channel_manning_n=ww_ch_n,
                half_width_m=ww_hw_m,
                nodata_value=nodata_value,
            )
            burn_stats["waterway_channel_manning_n"] = ww_ch_n
            burn_stats["waterway_channel_manning_pixels_raised"] = ch_n_px
            print(
                f"[01_prep_terrain] Riparian channel Manning's n={ww_ch_n:.3f} "
                f"(half_width={ww_hw_m:.1f} m): pixels_raised={ch_n_px:,}"
            )
        waterway_corridors = identify_waterway_bridge_corridors(
            waterways_gdf_utm=ww_utm,
            roads_gdf_utm=roads_utm,
            bridge_buffer_m=float(tprep.get("creek_bridge_buffer_m", 15.0)),
            approach_sample_m=float(tprep.get("creek_approach_sample_m", 15.0)),
        )
        if waterway_corridors:
            creek_max_bump_raw = tprep.get("creek_max_bump_m", 12.0)
            creek_max_bump = (
                float(creek_max_bump_raw) if creek_max_bump_raw is not None else None
            )
            hydro_dem_m, creek_burn_stats = burn_underpasses_into_dem(
                dem_m=hydro_dem_m,
                transform=dst_transform,
                nodata_value=nodata_value,
                corridors=waterway_corridors,
                carve_half_width_m=float(tprep.get("creek_carve_half_width_m", 8.0)),
                min_bump_m=float(tprep.get("min_bump_m", 0.15)),
                max_bump_m=creek_max_bump,
                approach_min_search_m=0.0,
            )
            burn_stats["creek_corridors_evaluated"] = creek_burn_stats[
                "corridors_evaluated"
            ]
            burn_stats["creek_corridors_burned"] = creek_burn_stats["corridors_burned"]
            burn_stats["creek_pixels_modified"] = creek_burn_stats["pixels_modified"]
            print(
                "[01_prep_terrain] Creek bridge carving: "
                f"evaluated={creek_burn_stats['corridors_evaluated']}, "
                f"burned={creek_burn_stats['corridors_burned']}, "
                f"pixels={creek_burn_stats['pixels_modified']}, "
                f"max_carve_m={creek_burn_stats['max_carve_depth_m']}"
            )

    # Re-enforce shoreline crests upward-only after carving so bridge cuts never breach levees.
    if shore_utm is not None and not shore_utm.empty:
        hydro_dem_m, _ = enforce_shoreline_crests(
            dem_m=hydro_dem_m,
            transform=dst_transform,
            nodata_value=nodata_value,
            structures_gdf_utm=shore_utm,
            elevation_col=str(tprep.get("shoreline_elevation_col", "Z_Mean")),
            half_width_m=float(tprep.get("shoreline_crest_half_width_m", 2.0)),
        )

    audit_report = audit_hydro_dem(
        raw_dem_m=dem_m,
        hydro_dem_m=hydro_dem_m,
        transform=dst_transform,
        nodata_value=nodata_value,
        burn_stats=burn_stats,
        shoreline_stats=shore_stats,
        shoreline_gdf_utm=shore_utm,
        waterway_corridors=waterway_corridors,
        shoreline_half_width_m=float(tprep.get("shoreline_crest_half_width_m", 2.0)),
    )
    print(
        f"[01_prep_terrain] Pre-run DEM audit: status={audit_report['status']}, "
        f"levee_breach_pixels={audit_report['levee_breach_pixels']}, "
        f"remaining_bridge_spikes={audit_report['remaining_bridge_spikes_count']}"
    )
    audit_path_raw = tprep.get("audit_report_file")
    if audit_path_raw:
        audit_path = Path(str(audit_path_raw))
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        audit_path.write_text(
            json.dumps(audit_report, indent=2) + "\n", encoding="utf-8"
        )

    print(
        "[01_prep_terrain] Underpass burning stats: "
        f"evaluated={burn_stats['corridors_evaluated']}, "
        f"burned={burn_stats['corridors_burned']}, "
        f"skipped_max_bump={burn_stats['corridors_skipped_max_bump']}, "
        f"bypassed_max_bump={burn_stats['corridors_bypassed_max_bump']}, "
        f"pixels_modified={burn_stats['pixels_modified']}, "
        f"max_carve_depth_m={burn_stats['max_carve_depth_m']}"
    )

    _write_geotiff(
        hydro_dem_path, hydro_dem_m, dst_transform, project_crs, nodata_value
    )
    _write_geotiff(
        manning_n_path, manning_bldg, dst_transform, project_crs, nodata_value
    )
    _write_geotiff(curve_number_path, cn_grid, dst_transform, project_crs, nodata_value)

    print(
        f"[01_prep_terrain] Wrote processed outputs -> "
        f"{hydro_dem_path}, {manning_n_path}, {curve_number_path}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare terrain inputs for SFINCS.")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/sf_benchmark.yml"),
        help="Path to scenario configuration YAML.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Recompute and overwrite existing processed terrain grids.",
    )
    args = parser.parse_args()
    prep_terrain(args.config, force=args.force)


if __name__ == "__main__":
    main()
