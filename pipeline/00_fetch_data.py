"""Fetch and generate Phase 0 raw datasets and design-storm hyetographs."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import os
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
import requests
import shapely.wkt
import xarray as xr
import yaml
from pyproj import CRS, Transformer
from rasterio.transform import Affine, from_origin
from rasterio.warp import Resampling, reproject
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import linemerge, polygonize

TNM_PRODUCTS_URL = "https://tnmaccess.nationalmap.gov/api/v1/products"
TNM_DEM_DATASET = "Digital Elevation Model (DEM) 1 meter"
MRLC_WCS_URL = "https://www.mrlc.gov/geoserver/mrlc_download/wcs"
NLCD_LANDCOVER_COVERAGE = "mrlc_download__NLCD_2021_Land_Cover_L48"
NLCD_IMPERVIOUS_COVERAGE = "mrlc_download__NLCD_2021_Impervious_L48"
EPA_NLCD_2021_CA_NORTH_ZIP = (
    "https://gaftp.epa.gov/aqmg/nlcd/2011-2021_2021ed/2021/2021_R09_CA-North.zip"
)
EPA_NLCD_FALLBACK_MEMBERS = {
    NLCD_LANDCOVER_COVERAGE: "2021_R09_CA-North_Land_Cover.tif",
    NLCD_IMPERVIOUS_COVERAGE: "2021_R09_CA-North_Impervious.tif",
}
USDA_SDA_URL = "https://sdmdataaccess.sc.egov.usda.gov/Tabular/post.rest"
OVERPASS_MIRRORS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)
DATASF_100YR_URL = (
    "https://data.sf.gov/api/geospatial/jzu3-4yxp?method=export&format=GeoJSON"
)
DATASF_311_URL = "https://data.sfgov.org/resource/vw6y-z8j6.json"
NOAA_COOPS_URL = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
CALTRANS_D4_LCS_URL = "https://cwwp2.dot.ca.gov/data/d4/lcs/lcsStatusD04.json"
CALTRANS_D4_CHP_URL = "https://cwwp2.dot.ca.gov/data/d4/chp/chpIncidentsD04.json"
DATASF_DEM_CALLS_URL = "https://data.sf.gov/resource/2zdj-bwza.json"
DATASF_SFFD_CALLS_URL = "https://data.sf.gov/resource/nuek-vuh3.json"
OPENFEMA_NFIP_CLAIMS_URL = "https://www.fema.gov/api/open/v3/NfipClaims"
TIGERWEB_TRACTS_URL = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Tracts_Blocks/MapServer/0/query"
FEMA_NFHL_SFHA_URL = (
    "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28/query"
)
USGS_NWIS_IV_URL = "https://waterservices.usgs.gov/nwis/iv/"
CFS_TO_M3_S = 0.028316846592
FT_TO_M = 0.3048
GROUNDSOURCE_PARQUET_URL = (
    "https://zenodo.org/records/18647054/files/groundsource_2026.parquet?download=1"
)
FLOOD_ROAD_CLOSURE_KEYWORDS = (
    "flood",
    "flooding",
    "standing water",
    "high water",
    "ponding",
    "mudslide",
    "washout",
)
DEFAULT_HTTP_TIMEOUT_S = 180


def buffer_bbox_utm(
    bbox_utm: Sequence[float], buffer_m: float
) -> tuple[float, float, float, float]:
    """Expand a 4-element [xmin, ymin, xmax, ymax] bounding box by buffer_m."""
    if len(bbox_utm) != 4:
        raise ValueError(f"Expected 4 coordinates in bbox, got {len(bbox_utm)}")
    if buffer_m < 0:
        raise ValueError(f"buffer_m must be non-negative, got {buffer_m}")
    xmin, ymin, xmax, ymax = (float(v) for v in bbox_utm)
    if xmin >= xmax or ymin >= ymax:
        raise ValueError(f"Invalid bbox ordering: {bbox_utm}")
    return (xmin - buffer_m, ymin - buffer_m, xmax + buffer_m, ymax + buffer_m)


def transform_bbox(
    bbox: Sequence[float], src_crs: str, dst_crs: str
) -> tuple[float, float, float, float]:
    """Reproject a [xmin, ymin, xmax, ymax] bounding box between coordinate reference systems."""
    if len(bbox) != 4:
        raise ValueError(f"Expected 4 coordinates in bbox, got {len(bbox)}")
    transformer = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
    xmin, ymin, xmax, ymax = (float(v) for v in bbox)
    out = transformer.transform_bounds(xmin, ymin, xmax, ymax, densify_pts=21)
    return (float(out[0]), float(out[1]), float(out[2]), float(out[3]))


def interpolate_idf_depth_mm(
    duration_min: float, idf_depths_mm: Mapping[int | float | str, float]
) -> float:
    """Interpolate cumulative precipitation depth (mm) via piecewise log-log IDF knots."""
    if duration_min <= 0:
        raise ValueError(f"duration_min must be positive, got {duration_min}")
    if len(idf_depths_mm) < 2:
        raise ValueError("At least two IDF duration-depth knots are required.")

    knots = sorted((float(d), float(v)) for d, v in idf_depths_mm.items())
    for d_min, depth_mm in knots:
        if d_min <= 0 or depth_mm <= 0:
            raise ValueError(
                f"IDF knot duration and depth must be positive: {(d_min, depth_mm)}"
            )
        if math.isclose(duration_min, d_min, rel_tol=1e-12, abs_tol=1e-12):
            return depth_mm

    # Select bounding segment (or boundary segment if outside knot range).
    idx = 0
    for i in range(len(knots) - 1):
        if duration_min >= knots[i][0]:
            idx = i
    idx = min(idx, len(knots) - 2)

    d0, p0 = knots[idx]
    d1, p1 = knots[idx + 1]
    frac = (math.log(duration_min) - math.log(d0)) / (math.log(d1) - math.log(d0))
    log_depth = math.log(p0) + frac * (math.log(p1) - math.log(p0))
    return math.exp(log_depth)


def generate_alternating_block_hyetograph(
    idf_depths_mm: Mapping[int | float | str, float],
    duration_hr: float,
    timestep_min: float,
) -> list[tuple[float, float, float]]:
    """Build an alternating-block design hyetograph as (time_min, depth_mm, intensity_mm_hr)."""
    if duration_hr <= 0 or timestep_min <= 0:
        raise ValueError("duration_hr and timestep_min must be positive.")

    total_duration_min = duration_hr * 60.0
    n_steps_float = total_duration_min / timestep_min
    n_steps = round(n_steps_float)
    if (
        not math.isclose(n_steps_float, n_steps, rel_tol=1e-9, abs_tol=1e-9)
        or n_steps < 1
    ):
        raise ValueError(
            f"duration_hr*60 ({total_duration_min}) must be divisible by timestep_min ({timestep_min})."
        )

    cum_depths_mm = [
        interpolate_idf_depth_mm((step + 1) * timestep_min, idf_depths_mm)
        for step in range(n_steps)
    ]
    increments_mm: list[float] = []
    prev_depth_mm = 0.0
    for cum_depth_mm in cum_depths_mm:
        inc_mm = cum_depth_mm - prev_depth_mm
        if inc_mm < -1e-9:
            raise ValueError(
                f"Non-monotonic cumulative IDF depth encountered: {inc_mm}"
            )
        increments_mm.append(max(0.0, inc_mm))
        prev_depth_mm = cum_depth_mm

    # Sort descending so the peak block sits at center and smaller blocks alternate right/left.
    ranked_blocks_mm = sorted(increments_mm, reverse=True)
    ordered_depths_mm = [0.0] * n_steps
    center_idx = (n_steps - 1) // 2
    ordered_depths_mm[center_idx] = ranked_blocks_mm[0]

    right_offset = 1
    left_offset = 1
    place_right = True
    for block_depth_mm in ranked_blocks_mm[1:]:
        if place_right and center_idx + right_offset < n_steps:
            ordered_depths_mm[center_idx + right_offset] = block_depth_mm
            right_offset += 1
        elif center_idx - left_offset >= 0:
            ordered_depths_mm[center_idx - left_offset] = block_depth_mm
            left_offset += 1
        else:
            ordered_depths_mm[center_idx + right_offset] = block_depth_mm
            right_offset += 1
        place_right = not place_right

    target_total_mm = interpolate_idf_depth_mm(total_duration_min, idf_depths_mm)
    if abs(sum(ordered_depths_mm) - target_total_mm) > 1e-6:
        raise ValueError(
            f"Hyetograph sum {sum(ordered_depths_mm):.8f} mm != target {target_total_mm:.8f} mm"
        )

    rows: list[tuple[float, float, float]] = []
    rate_scale = 60.0 / timestep_min
    for idx, depth_mm in enumerate(ordered_depths_mm):
        time_min = idx * timestep_min
        intensity_mm_hr = depth_mm * rate_scale
        rows.append((time_min, depth_mm, intensity_mm_hr))
    return rows


def filter_tnm_items(
    items: Sequence[Mapping[str, Any]],
    project_substring: str | Sequence[str] | None = "CA_SanFrancisco_B23",
) -> list[str]:
    """Filter USGS TNM product items to unique GeoTIFF download URLs for target project(s)."""
    if isinstance(project_substring, str):
        substrings: list[str] = [project_substring] if project_substring else []
    elif project_substring is None:
        substrings = []
    else:
        substrings = [str(s) for s in project_substring if s]

    urls: list[str] = []
    seen: set[str] = set()
    for item in items:
        title = str(item.get("title") or "")
        download_url = str(
            item.get("downloadURL") or item.get("urls", {}).get("TIFF") or ""
        )
        fmt = str(item.get("format") or "")
        if not download_url:
            continue
        if substrings and not any(
            sub in title or sub in download_url for sub in substrings
        ):
            continue
        if (
            fmt
            and "geotiff" not in fmt.lower()
            and not download_url.lower().endswith((".tif", ".tiff"))
        ):
            continue
        if download_url not in seen:
            seen.add(download_url)
            urls.append(download_url)
    # Order by project priority when multiple substrings are provided (earlier first,
    # so later/newer projects overwrite earlier ones in gdalwarp).
    if len(substrings) > 1:

        def _rank(u: str) -> tuple[int, str]:
            for idx, sub in enumerate(substrings):
                if sub in u:
                    return (idx, u)
            return (len(substrings), u)

        return sorted(urls, key=_rank)
    return sorted(urls)


def parse_sda_hsg_response(payload: Mapping[str, Any]) -> gpd.GeoDataFrame:
    """Parse USDA Soil Data Access JSON+COLUMNNAME payload into an EPSG:4326 GeoDataFrame."""
    columns_expected = [
        "mupolygonkey",
        "mukey",
        "areasymbol",
        "musym",
        "muname",
        "hydgrpdcd",
    ]
    table = payload.get("Table")
    if not table or len(table) < 2:
        return gpd.GeoDataFrame(
            {col: [] for col in columns_expected},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )

    header = [str(col).lower() for col in table[0]]
    col_idx = {name: i for i, name in enumerate(header)}
    if "wkt" not in col_idx:
        raise ValueError(
            f"USDA SDA response missing 'wkt' column; got columns {header}"
        )

    records: list[dict[str, Any]] = []
    geometries: list[Any] = []
    for row in table[1:]:
        wkt_val = row[col_idx["wkt"]]
        if not wkt_val:
            continue
        geom = shapely.wkt.loads(str(wkt_val))
        if geom.is_empty:
            continue
        record = {
            col: (row[col_idx[col]] if col in col_idx else None)
            for col in columns_expected
        }
        records.append(record)
        geometries.append(geom)

    if not records:
        return gpd.GeoDataFrame(
            {col: [] for col in columns_expected},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")


def parse_overpass_lines(payload: Mapping[str, Any]) -> gpd.GeoDataFrame:
    """Parse Overpass `out geom;` JSON road/rail ways into an EPSG:4326 LineString GeoDataFrame."""
    columns = [
        "osm_id",
        "highway",
        "railway",
        "bridge",
        "tunnel",
        "covered",
        "lanes",
        "width",
        "layer",
        "name",
    ]
    records: list[dict[str, Any]] = []
    geometries: list[LineString] = []

    for element in payload.get("elements", []):
        if element.get("type") != "way":
            continue
        raw_geom = element.get("geometry") or []
        if len(raw_geom) < 2:
            continue
        coords = [(float(pt["lon"]), float(pt["lat"])) for pt in raw_geom]
        tags = element.get("tags") or {}
        records.append(
            {
                "osm_id": int(element["id"]),
                "highway": tags.get("highway"),
                "railway": tags.get("railway"),
                "bridge": tags.get("bridge"),
                "tunnel": tags.get("tunnel"),
                "covered": tags.get("covered"),
                "lanes": tags.get("lanes"),
                "width": tags.get("width"),
                "layer": tags.get("layer"),
                "name": tags.get("name"),
            }
        )
        geometries.append(LineString(coords))

    if not records:
        return gpd.GeoDataFrame(
            {col: [] for col in columns},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")


def _ring_coords_from_overpass(
    raw_geom: Sequence[Mapping[str, Any]],
) -> list[tuple[float, float]]:
    coords = [(float(pt["lon"]), float(pt["lat"])) for pt in raw_geom]
    if len(coords) >= 3 and coords[0] != coords[-1]:
        coords.append(coords[0])
    return coords


def _polygon_from_overpass_relation(
    element: Mapping[str, Any],
) -> Polygon | MultiPolygon | None:
    outer_lines: list[LineString] = []
    inner_lines: list[LineString] = []
    for member in element.get("members") or []:
        if member.get("type") != "way":
            continue
        raw_geom = member.get("geometry") or []
        if len(raw_geom) < 2:
            continue
        line = LineString([(float(pt["lon"]), float(pt["lat"])) for pt in raw_geom])
        role = member.get("role", "outer")
        if role == "inner":
            inner_lines.append(line)
        else:
            outer_lines.append(line)

    if not outer_lines:
        return None

    outer_merged = linemerge(outer_lines) if len(outer_lines) > 1 else outer_lines[0]
    outer_geom_list = (
        [outer_merged]
        if isinstance(outer_merged, LineString)
        else list(outer_merged.geoms)
    )
    outer_polys = list(polygonize(outer_geom_list))
    if not outer_polys:
        return None

    inner_polys = []
    if inner_lines:
        inner_merged = (
            linemerge(inner_lines) if len(inner_lines) > 1 else inner_lines[0]
        )
        inner_geom_list = (
            [inner_merged]
            if isinstance(inner_merged, LineString)
            else list(inner_merged.geoms)
        )
        inner_polys = list(polygonize(inner_geom_list))

    built: list[Polygon] = []
    for outer in outer_polys:
        holes = [
            list(inner.exterior.coords)
            for inner in inner_polys
            if outer.contains(inner)
        ]
        poly = Polygon(outer.exterior.coords, holes)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if not poly.is_empty and isinstance(poly, (Polygon, MultiPolygon)):
            if isinstance(poly, Polygon):
                built.append(poly)
            else:
                built.extend(poly.geoms)

    if not built:
        return None
    return built[0] if len(built) == 1 else MultiPolygon(built)


def parse_overpass_buildings(payload: Mapping[str, Any]) -> gpd.GeoDataFrame:
    """Parse Overpass `out geom;` building ways and multipolygon relations into EPSG:4326 polygons."""
    columns = ["osm_id", "building", "height", "building_levels", "name"]
    records: list[dict[str, Any]] = []
    geometries: list[Polygon | MultiPolygon] = []

    for element in payload.get("elements", []):
        el_type = element.get("type")
        tags = element.get("tags") or {}
        geom: Polygon | MultiPolygon | None = None

        if el_type == "way":
            raw_geom = element.get("geometry") or []
            if len(raw_geom) < 3:
                continue
            coords = _ring_coords_from_overpass(raw_geom)
            if len(coords) < 4:
                continue
            poly = Polygon(coords)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if not poly.is_empty and isinstance(poly, (Polygon, MultiPolygon)):
                geom = poly
        elif el_type == "relation" and tags.get("type") == "multipolygon":
            geom = _polygon_from_overpass_relation(element)

        if geom is None or geom.is_empty:
            continue

        records.append(
            {
                "osm_id": int(element["id"]),
                "building": tags.get("building"),
                "height": tags.get("height"),
                "building_levels": tags.get("building:levels"),
                "name": tags.get("name"),
            }
        )
        geometries.append(geom)

    if not records:
        return gpd.GeoDataFrame(
            {col: [] for col in columns},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")


def generate_constant_tidal_hydrograph(
    duration_hr: float,
    timestep_min: float,
    level_m: float,
) -> list[tuple[float, float]]:
    """Generate a constant NAVD88 water-level hydrograph (e.g., constant MSL for rain-only runs)."""
    if duration_hr <= 0 or timestep_min <= 0:
        raise ValueError("duration_hr and timestep_min must be positive.")
    total_min = duration_hr * 60.0
    n_steps = round(total_min / timestep_min)
    if not math.isclose(total_min / timestep_min, n_steps, abs_tol=1e-9):
        raise ValueError("duration_hr * 60 must be divisible by timestep_min.")
    return [(idx * timestep_min, float(level_m)) for idx in range(n_steps + 1)]


def generate_design_tidal_hydrograph(
    duration_hr: float,
    timestep_min: float,
    mhhw_m: float,
    surge_m: float,
    tidal_amp_m: float,
    slr_m: float,
    peak_time_hr: float = 12.0,
    phase_lag_min: float = 0.0,
) -> list[tuple[float, float]]:
    """Generate a semidiurnal (12.42 hr) NAVD88 tidal hydrograph peaking at MHHW + surge + SLR."""
    if duration_hr <= 0 or timestep_min <= 0:
        raise ValueError("duration_hr and timestep_min must be positive.")
    total_min = duration_hr * 60.0
    n_steps = round(total_min / timestep_min)
    if not math.isclose(total_min / timestep_min, n_steps, abs_tol=1e-9):
        raise ValueError("duration_hr * 60 must be divisible by timestep_min.")

    m2_period_hr = 12.42
    shifted_peak_hr = peak_time_hr + (phase_lag_min / 60.0)
    mean_level_m = mhhw_m + surge_m - tidal_amp_m + slr_m
    rows: list[tuple[float, float]] = []
    for idx in range(n_steps + 1):
        time_min = idx * timestep_min
        time_hr = time_min / 60.0
        wl_m = mean_level_m + tidal_amp_m * math.cos(
            2.0 * math.pi * (time_hr - shifted_peak_hr) / m2_period_hr
        )
        rows.append((time_min, wl_m))
    return rows


def merge_multi_station_tidal_series(
    station_series: Mapping[str, Sequence[tuple[float, float]]],
    station_order: Sequence[str],
) -> list[dict[str, float]]:
    """Align multi-station (time_min, water_level_m) series onto a common sorted time grid."""
    if not station_order:
        raise ValueError("station_order must not be empty.")
    missing = [st for st in station_order if st not in station_series]
    if missing:
        raise ValueError(f"Missing tidal series for stations: {missing}")

    all_times: set[float] = set()
    parsed: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for st in station_order:
        pts = sorted(station_series[st], key=lambda item: float(item[0]))
        if not pts:
            raise ValueError(f"Tidal series for station {st} is empty.")
        ts = np.array([float(p[0]) for p in pts], dtype=np.float64)
        vs = np.array([float(p[1]) for p in pts], dtype=np.float64)
        parsed[st] = (ts, vs)
        all_times.update(ts.tolist())

    grid = np.array(sorted(all_times), dtype=np.float64)
    interp_cols = {
        st: np.interp(grid, parsed[st][0], parsed[st][1]) for st in station_order
    }
    rows: list[dict[str, float]] = []
    for idx, t_val in enumerate(grid.tolist()):
        row: dict[str, float] = {"time_min": float(t_val)}
        for st in station_order:
            row[f"wl_{st}_m"] = float(interp_cols[st][idx])
        rows.append(row)
    return rows


def parse_noaa_coops_water_levels(
    payload: Mapping[str, Any], reference_time_utc: str
) -> list[tuple[float, float]]:
    """Parse NOAA CO-OPS water_level JSON payload into (time_min, water_level_m) tuples."""
    if "error" in payload:
        raise ValueError(f"NOAA CO-OPS API error: {payload['error']}")
    tref = datetime.fromisoformat(reference_time_utc).replace(tzinfo=None)
    rows: list[tuple[float, float]] = []
    for entry in payload.get("data") or []:
        raw_t = entry.get("t")
        raw_v = entry.get("v")
        if not raw_t or raw_v in (None, ""):
            continue
        dt = datetime.strptime(str(raw_t), "%Y-%m-%d %H:%M")
        time_min = (dt - tref).total_seconds() / 60.0
        rows.append((time_min, float(raw_v)))
    if not rows:
        raise ValueError(
            "NOAA CO-OPS payload returned no valid water-level observations."
        )
    rows.sort(key=lambda r: r[0])
    return rows


def parse_open_meteo_hourly_precip(
    payload: Mapping[str, Any],
) -> list[tuple[float, float, float]]:
    """Parse Open-Meteo hourly precipitation JSON into (time_min, depth_mm, intensity_mm_hr)."""
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    precip = hourly.get("precipitation") or []
    if not times or len(times) != len(precip):
        raise ValueError(
            "Open-Meteo hourly payload missing matching time/precipitation arrays."
        )
    t0 = datetime.fromisoformat(str(times[0]))
    rows: list[tuple[float, float, float]] = []
    for t_str, val in zip(times, precip, strict=True):
        dt = datetime.fromisoformat(str(t_str))
        time_min = (dt - t0).total_seconds() / 60.0
        depth_mm = float(val) if val is not None else 0.0
        rows.append((time_min, depth_mm, depth_mm))
    return rows


def parse_datasf_311_flood_reports(
    records: Sequence[Mapping[str, Any]],
) -> gpd.GeoDataFrame:
    """Parse DataSF 311 JSON records into an EPSG:4326 Point GeoDataFrame."""
    columns = [
        "service_request_id",
        "requested_datetime",
        "service_name",
        "service_subtype",
        "service_details",
        "address",
        "neighborhood",
    ]
    parsed_rows: list[dict[str, Any]] = []
    geometries: list[Point] = []
    for rec in records:
        try:
            lat = float(rec["lat"])
            lon = float(rec["long"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (math.isfinite(lat) and math.isfinite(lon)):
            continue
        parsed_rows.append(
            {
                "service_request_id": str(rec.get("service_request_id") or ""),
                "requested_datetime": str(rec.get("requested_datetime") or ""),
                "service_name": rec.get("service_name"),
                "service_subtype": rec.get("service_subtype"),
                "service_details": rec.get("service_details"),
                "address": rec.get("address"),
                "neighborhood": rec.get("neighborhoods_sffind_boundaries"),
            }
        )
        geometries.append(Point(lon, lat))

    if not parsed_rows:
        return gpd.GeoDataFrame(
            {col: [] for col in columns},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(parsed_rows, geometry=geometries, crs="EPSG:4326")


def is_flood_road_closure(
    text: str | None,
    keywords: Sequence[str] = FLOOD_ROAD_CLOSURE_KEYWORDS,
) -> bool:
    """Return True when a road-closure description/type matches flood keywords."""
    if not text:
        return False
    lowered = str(text).lower()
    return any(str(kw).lower() in lowered for kw in keywords)


def _within_wgs84_bbox(
    lon: float, lat: float, bbox_wgs84: Sequence[float] | None
) -> bool:
    if bbox_wgs84 is None:
        return True
    xmin, ymin, xmax, ymax = (float(v) for v in bbox_wgs84)
    return xmin <= lon <= xmax and ymin <= lat <= ymax


def parse_caltrans_lcs_json(
    payload: Mapping[str, Any],
    bbox_wgs84: Sequence[float] | None = None,
    flood_only: bool = True,
) -> gpd.GeoDataFrame:
    """Parse Caltrans QuickMap/CWWP2 LCS JSON into an EPSG:4326 Point GeoDataFrame."""
    columns = ["event_id", "source", "corridor", "description", "timestamp_utc"]
    parsed_rows: list[dict[str, Any]] = []
    geometries: list[Point] = []

    for item in payload.get("data", []):
        lcs = item.get("lcs", item) if isinstance(item, Mapping) else {}
        if not isinstance(lcs, Mapping):
            continue
        loc = lcs.get("location", {}) or {}
        begin = loc.get("begin", {}) or {}
        closure = lcs.get("closure", {}) or {}

        try:
            lat = float(begin["beginLatitude"])
            lon = float(begin["beginLongitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (math.isfinite(lat) and math.isfinite(lon)):
            continue
        if not _within_wgs84_bbox(lon, lat, bbox_wgs84):
            continue

        desc_parts = [
            str(closure.get("typeOfWork") or ""),
            str(closure.get("typeOfClosure") or ""),
            str(closure.get("closureComments") or ""),
            str(begin.get("beginLocationName") or ""),
        ]
        description = " | ".join(p for p in desc_parts if p.strip())
        if flood_only and not is_flood_road_closure(description):
            continue

        ts_info = closure.get("closureTimestamp", {}) or {}
        ts_val = (
            ts_info.get("closureStartDate") or ts_info.get("closureStartEpoch") or ""
        )
        corridor = str(
            begin.get("beginRoute") or begin.get("beginLocationName") or ""
        ).strip()

        parsed_rows.append(
            {
                "event_id": str(closure.get("closureID") or lcs.get("index") or ""),
                "source": "caltrans_lcs",
                "corridor": corridor,
                "description": description,
                "timestamp_utc": str(ts_val),
            }
        )
        geometries.append(Point(lon, lat))

    if not parsed_rows:
        return gpd.GeoDataFrame(
            {col: [] for col in columns},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(parsed_rows, geometry=geometries, crs="EPSG:4326")


def parse_511_events_json(
    payload: Mapping[str, Any],
    bbox_wgs84: Sequence[float] | None = None,
    flood_only: bool = True,
) -> gpd.GeoDataFrame:
    """Parse 511 SF Bay Open511 traffic events JSON into an EPSG:4326 GeoDataFrame."""
    columns = ["event_id", "source", "corridor", "description", "timestamp_utc"]
    parsed_rows: list[dict[str, Any]] = []
    geometries: list[Point | LineString] = []

    for ev in payload.get("events", []):
        if not isinstance(ev, Mapping):
            continue
        geom_obj = ev.get("geography") or {}
        gtype = str(geom_obj.get("type") or "")
        coords = geom_obj.get("coordinates")
        geom: Point | LineString | None = None
        try:
            if gtype == "Point" and isinstance(coords, Sequence) and len(coords) >= 2:
                lon, lat = float(coords[0]), float(coords[1])
                if math.isfinite(lon) and math.isfinite(lat):
                    geom = Point(lon, lat)
            elif (
                gtype == "LineString"
                and isinstance(coords, Sequence)
                and len(coords) >= 2
            ):
                pts = [(float(c[0]), float(c[1])) for c in coords]
                if all(math.isfinite(x) and math.isfinite(y) for x, y in pts):
                    geom = LineString(pts)
        except (TypeError, ValueError, IndexError):
            continue
        if geom is None:
            continue

        centroid = geom.centroid
        if not _within_wgs84_bbox(float(centroid.x), float(centroid.y), bbox_wgs84):
            continue

        headline = str(ev.get("headline") or "")
        desc = str(ev.get("description") or "")
        ev_type = str(ev.get("event_type") or "")
        combined = " | ".join(p for p in (headline, desc, ev_type) if p.strip())
        if flood_only and not is_flood_road_closure(combined):
            continue

        roads = ev.get("roads") or []
        corridor = ""
        if isinstance(roads, Sequence) and roads:
            first_road = roads[0]
            if isinstance(first_road, Mapping):
                corridor = str(first_road.get("name") or "")

        parsed_rows.append(
            {
                "event_id": str(ev.get("id") or ""),
                "source": "511_sf_bay",
                "corridor": corridor,
                "description": combined,
                "timestamp_utc": str(ev.get("updated") or ev.get("created") or ""),
            }
        )
        geometries.append(geom)

    if not parsed_rows:
        return gpd.GeoDataFrame(
            {col: [] for col in columns},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(parsed_rows, geometry=geometries, crs="EPSG:4326")


def _normalize_census_tract(value: Any) -> str | None:
    """Normalize a census tract identifier to an 11-digit FIPS/GEOID string."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "null", "na"}:
        return None
    text = text.removesuffix(".0")
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return None
    if len(digits) >= 12:
        return digits[:11]
    return digits.zfill(11)


def _safe_float(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        val = float(value)
        return val if math.isfinite(val) else 0.0
    except (TypeError, ValueError):
        return 0.0


def parse_openfema_nfip_claims(
    payload: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    county_fips: str | Sequence[str] | None = None,
    start_year: int | None = None,
) -> pd.DataFrame:
    """Parse OpenFEMA FimaNfipClaims JSON into tract-level aggregated claim totals."""
    columns = [
        "census_tract",
        "claim_count",
        "paid_claim_count",
        "paid_building_usd",
        "paid_contents_usd",
        "total_paid_usd",
    ]
    if isinstance(payload, Mapping):
        records = (
            payload.get("NfipClaims")
            or payload.get("FimaNfipClaims")
            or payload.get("data")
            or []
        )
    else:
        records = payload

    county_set: set[str] | None = None
    if isinstance(county_fips, str) and county_fips.strip():
        county_set = {county_fips.strip().zfill(5)}
    elif isinstance(county_fips, Sequence) and not isinstance(county_fips, str):
        normed = {str(c).strip().zfill(5) for c in county_fips if str(c).strip()}
        county_set = normed or None

    agg: dict[str, dict[str, float | int]] = {}
    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        tract = _normalize_census_tract(
            rec.get("censusTract") or rec.get("censusGeoid")
        )
        if tract is None:
            continue
        if county_set is not None:
            rec_county = str(rec.get("countyCode") or "").strip()
            rec_county_norm = rec_county.zfill(5) if rec_county.isdigit() else ""
            if rec_county_norm:
                if rec_county_norm not in county_set:
                    continue
            elif not any(tract.startswith(c) for c in county_set):
                continue
        if start_year is not None:
            year_val = rec.get("yearOfLoss")
            try:
                if year_val is None or int(year_val) < int(start_year):
                    continue
            except (TypeError, ValueError):
                continue

        paid_bldg = _safe_float(rec.get("amountPaidOnBuildingClaim"))
        paid_cont = _safe_float(rec.get("amountPaidOnContentsClaim"))
        paid_icc = _safe_float(rec.get("amountPaidOnIncreasedCostOfComplianceClaim"))
        total_paid = paid_bldg + paid_cont + paid_icc

        bucket = agg.setdefault(
            tract,
            {
                "claim_count": 0,
                "paid_claim_count": 0,
                "paid_building_usd": 0.0,
                "paid_contents_usd": 0.0,
                "total_paid_usd": 0.0,
            },
        )
        bucket["claim_count"] += 1
        if total_paid > 0.0:
            bucket["paid_claim_count"] += 1
        bucket["paid_building_usd"] += paid_bldg
        bucket["paid_contents_usd"] += paid_cont
        bucket["total_paid_usd"] += total_paid

    if not agg:
        return pd.DataFrame(columns=columns)

    rows = [
        {
            "census_tract": tract,
            "claim_count": int(vals["claim_count"]),
            "paid_claim_count": int(vals["paid_claim_count"]),
            "paid_building_usd": round(float(vals["paid_building_usd"]), 2),
            "paid_contents_usd": round(float(vals["paid_contents_usd"]), 2),
            "total_paid_usd": round(float(vals["total_paid_usd"]), 2),
        }
        for tract, vals in sorted(agg.items())
    ]
    return pd.DataFrame(rows, columns=columns)


def join_nfip_claims_to_tracts(
    claims_df: pd.DataFrame,
    tracts_gdf: gpd.GeoDataFrame,
    *,
    tract_id_col: str = "GEOID",
    target_crs: str = "EPSG:26910",
) -> gpd.GeoDataFrame:
    """Join tract-aggregated OpenFEMA NFIP claims onto census tract polygons."""
    if tracts_gdf.crs is None:
        raise ValueError("tracts_gdf is missing CRS.")
    tracts = tracts_gdf.copy()
    if tract_id_col not in tracts.columns:
        for alt in ("GEOID", "geoid", "GEOID20", "census_tract", "TRACTCE"):
            if alt in tracts.columns:
                tract_id_col = alt
                break
        else:
            raise ValueError(
                f"Tract ID column {tract_id_col!r} not found in tracts_gdf."
            )
    tracts["census_tract"] = tracts[tract_id_col].map(_normalize_census_tract)
    tracts = tracts[tracts["census_tract"].notna()].copy()

    merged = tracts[["census_tract", "geometry"]].merge(
        claims_df, on="census_tract", how="left"
    )
    for col in ("claim_count", "paid_claim_count"):
        merged[col] = merged[col].fillna(0).astype(int)
    for col in ("paid_building_usd", "paid_contents_usd", "total_paid_usd"):
        merged[col] = merged[col].fillna(0.0).astype(float)

    if CRS.from_user_input(merged.crs) != CRS.from_user_input(target_crs):
        merged = merged.to_crs(target_crs)
    return merged


def _assert_crs(actual_crs: Any, expected_epsg: str, label: str) -> None:
    if actual_crs is None:
        raise ValueError(f"{label} is missing CRS; expected {expected_epsg}")
    if CRS.from_user_input(actual_crs) != CRS.from_user_input(expected_epsg):
        raise ValueError(
            f"{label} CRS mismatch: got {actual_crs}, expected {expected_epsg}"
        )


def _write_hyetograph_csv(
    output_path: Path, rows: Sequence[tuple[float, float, float]]
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["time_min", "depth_mm", "intensity_mm_hr"])
        for time_min, depth_mm, intensity_mm_hr in rows:
            writer.writerow(
                [f"{time_min:.1f}", f"{depth_mm:.6f}", f"{intensity_mm_hr:.6f}"]
            )


def _write_tidal_csv(output_path: Path, rows: Sequence[tuple[float, float]]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["time_min", "water_level_m"])
        for time_min, wl_m in rows:
            writer.writerow([f"{time_min:.1f}", f"{wl_m:.4f}"])


def _write_multi_station_tidal_csv(
    output_path: Path,
    rows: Sequence[Mapping[str, float]],
    station_ids: Sequence[str],
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cols = [f"wl_{st}_m" for st in station_ids]
    with output_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["time_min", *cols])
        for row in rows:
            writer.writerow(
                [
                    f"{float(row['time_min']):.1f}",
                    *(f"{float(row[c]):.4f}" for c in cols),
                ]
            )


def build_mrms_hourly_urls(
    start_date: str,
    end_date: str,
    product: str = "MultiSensor_QPE_01H_Pass2",
) -> list[tuple[datetime, list[str]]]:
    """Build hourly MRMS QPE URLs (AWS S3 primary, IEM MTArchive fallback) for [start_date, end_date]."""
    t0 = datetime.fromisoformat(f"{start_date}T00:00:00")
    t1 = datetime.fromisoformat(f"{end_date}T23:00:00")
    if t1 < t0:
        raise ValueError(f"end_date {end_date} precedes start_date {start_date}")

    entries: list[tuple[datetime, list[str]]] = []
    cur = t0
    while cur <= t1:
        # 01H QPE file at valid_time covers [valid_time - 1h, valid_time]
        valid_t = cur + timedelta(hours=1)
        ymd = valid_t.strftime("%Y%m%d")
        hms = valid_t.strftime("%H%M%S")
        aws_url = (
            f"https://noaa-mrms-pds.s3.amazonaws.com/CONUS/{product}_00.00/"
            f"{ymd}/MRMS_{product}_00.00_{ymd}-{hms}.grib2.gz"
        )
        iem_url = (
            f"https://mtarchive.geol.iastate.edu/{valid_t:%Y}/{valid_t:%m}/{valid_t:%d}/"
            f"mrms/ncep/{product}/{product}_00.00_{ymd}-{hms}.grib2.gz"
        )
        entries.append((cur, [aws_url, iem_url]))
        cur += timedelta(hours=1)
    return entries


def clip_mrms_grib2_to_utm_grid(
    grib_bytes: bytes,
    bbox_utm: Sequence[float],
    grid_res_m: float = 1000.0,
    pad_m: float = 1000.0,
    project_crs: str = "EPSG:26910",
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Read MRMS GRIB2 bytes and reproject/clip to a y-ascending EPSG:26910 grid."""
    _assert_crs(project_crs, "EPSG:26910", "config.project.crs")
    xmin, ymin, xmax, ymax = (float(v) for v in bbox_utm)
    x0 = xmin - float(pad_m)
    y0 = ymin - float(pad_m)
    x1 = xmax + float(pad_m)
    y1 = ymax + float(pad_m)
    ncols = max(1, math.ceil((x1 - x0) / grid_res_m))
    nrows = max(1, math.ceil((y1 - y0) / grid_res_m))
    north_up_transform = from_origin(
        x0, y0 + nrows * grid_res_m, grid_res_m, grid_res_m
    )

    with tempfile.NamedTemporaryFile(suffix=".grib2") as tmp:
        tmp.write(grib_bytes)
        tmp.flush()
        with rasterio.open(tmp.name) as src:
            src_arr = src.read(1).astype(np.float32)
            src_transform = src.transform
            if src.bounds.left > 180.0:
                src_transform = Affine.translation(-360.0, 0.0) * src_transform
            src_crs = src.crs or CRS.from_epsg(4326)

    dst = np.full((nrows, ncols), np.nan, dtype=np.float32)
    reproject(
        source=src_arr,
        destination=dst,
        src_transform=src_transform,
        src_crs=src_crs,
        dst_transform=north_up_transform,
        dst_crs=project_crs,
        resampling=Resampling.bilinear,
    )
    dst = np.where(np.isfinite(dst) & (dst >= 0.0) & (dst <= 500.0), dst, 0.0).astype(
        np.float32
    )
    dst = np.flipud(dst)
    x_coords = x0 + (np.arange(ncols, dtype=np.float64) + 0.5) * grid_res_m
    y_coords = y0 + (np.arange(nrows, dtype=np.float64) + 0.5) * grid_res_m
    return dst, x_coords, y_coords


def _fetch_mrms_qpe_stacks(cfg: Mapping[str, Any], force: bool) -> None:
    project_crs = str(cfg["project"]["crs"])
    bbox_utm = cfg["domain"]["bbox_epsg26910"]
    for event_key, event_cfg in cfg.get("rain_events", {}).items():
        mrms_file = event_cfg.get("mrms_qpe_file")
        if not mrms_file:
            continue
        out_path = Path(mrms_file)
        if out_path.exists() and not force:
            print(f"[00_fetch_data] Skipping existing {out_path}")
            continue

        product = str(event_cfg.get("mrms_product", "MultiSensor_QPE_01H_Pass2"))
        url_entries = build_mrms_hourly_urls(
            start_date=str(event_cfg["start_date"]),
            end_date=str(event_cfg["end_date"]),
            product=product,
        )
        frames: list[np.ndarray] = []
        times: list[datetime] = []
        x_coords: np.ndarray | None = None
        y_coords: np.ndarray | None = None
        missing_hours = 0

        for ts, urls in url_entries:
            raw_bytes: bytes | None = None
            for url in urls:
                try:
                    resp = requests.get(url, timeout=30)
                    if resp.status_code == 200:
                        raw_bytes = gzip.decompress(resp.content)
                        break
                except (requests.RequestException, OSError) as exc:
                    print(f"[00_fetch_data] MRMS fetch retry ({url}): {exc}")
            if raw_bytes is None:
                missing_hours += 1
                if frames:
                    frames.append(np.zeros_like(frames[0]))
                else:
                    raise RuntimeError(
                        f"MRMS {event_key} failed on first hour {ts.isoformat()}"
                    )
            else:
                arr, x_c, y_c = clip_mrms_grib2_to_utm_grid(
                    grib_bytes=raw_bytes,
                    bbox_utm=bbox_utm,
                    project_crs=project_crs,
                )
                x_coords, y_coords = x_c, y_c
                frames.append(arr)
            times.append(ts)

        stack = np.stack(frames, axis=0).astype(np.float32)
        da = xr.DataArray(
            stack,
            dims=("time", "y", "x"),
            coords={
                "time": pd.DatetimeIndex(times, name="time"),
                "y": y_coords,
                "x": x_coords,
            },
            name="precip_mm_hr",
            attrs={"units": "mm/hr", "crs": project_crs, "product": product},
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        da.to_dataset(name="precip_mm_hr").to_netcdf(out_path)
        mean_tot = float(stack.sum(axis=0).mean())
        max_tot = float(stack.sum(axis=0).max())
        print(
            f"[00_fetch_data] Wrote {event_key} MRMS QPE ({len(times)} hrs, "
            f"missing={missing_hours}, mean={mean_tot:.1f} mm, max={max_tot:.1f} mm) -> {out_path}"
        )


def compute_antecedent_precip_window(
    start_date: str,
    lookback_days: int = 5,
) -> tuple[str, str]:
    """Return inclusive [prior_start_date, prior_end_date] for lookback_days before start_date."""
    if lookback_days < 1:
        raise ValueError(f"lookback_days must be >= 1, got {lookback_days}")
    t_start = datetime.fromisoformat(f"{start_date}T00:00:00")
    prior_start = t_start - timedelta(days=lookback_days)
    prior_end = t_start - timedelta(days=1)
    return prior_start.strftime("%Y-%m-%d"), prior_end.strftime("%Y-%m-%d")


def _download_and_clip_mrms_hour(
    url_entry: tuple[datetime, list[str]],
    bbox_utm: Sequence[float],
    project_crs: str,
) -> tuple[datetime, np.ndarray | None]:
    ts, urls = url_entry
    for url in urls:
        try:
            resp = requests.get(url, timeout=30)
            if resp.status_code == 200:
                raw_bytes = gzip.decompress(resp.content)
                arr, _, _ = clip_mrms_grib2_to_utm_grid(
                    grib_bytes=raw_bytes,
                    bbox_utm=bbox_utm,
                    project_crs=project_crs,
                )
                return ts, arr
        except (requests.RequestException, OSError):
            continue
    return ts, None


def _fetch_mrms_antecedent_5day(cfg: Mapping[str, Any], force: bool) -> None:
    sfincs_cfg = cfg.get("sfincs_model", {})
    out_raw = sfincs_cfg.get("antecedent_5day_file")
    if not out_raw:
        return
    out_path = Path(str(out_raw))
    existing: dict[str, Any] = {}
    if out_path.exists() and not force:
        existing = json.loads(out_path.read_text(encoding="utf-8"))

    project_crs = str(cfg["project"]["crs"])
    bbox_utm = cfg["domain"]["bbox_epsg26910"]
    threshold_mm = float(sfincs_cfg.get("antecedent_amc3_threshold_mm", 28.0))
    updated = False

    for event_key, event_cfg in cfg.get("rain_events", {}).items():
        if not event_cfg.get("mrms_qpe_file") or not event_cfg.get("start_date"):
            continue
        if event_key in existing and not force:
            print(
                f"[00_fetch_data] Cached 5-day antecedent MRMS for {event_key}: "
                f"{existing[event_key]['mean_5day_mm']:.2f} mm ({existing[event_key]['amc_condition']})"
            )
            continue

        prior_start, prior_end = compute_antecedent_precip_window(
            str(event_cfg["start_date"]), lookback_days=5
        )
        product = str(event_cfg.get("mrms_product", "MultiSensor_QPE_01H_Pass2"))
        url_entries = build_mrms_hourly_urls(
            start_date=prior_start,
            end_date=prior_end,
            product=product,
        )
        frames_by_ts: dict[datetime, np.ndarray | None] = {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [
                pool.submit(_download_and_clip_mrms_hour, entry, bbox_utm, project_crs)
                for entry in url_entries
            ]
            for fut in as_completed(futures):
                ts, arr = fut.result()
                frames_by_ts[ts] = arr

        valid_frames = [arr for arr in frames_by_ts.values() if arr is not None]
        missing_hours = len(url_entries) - len(valid_frames)
        if not valid_frames:
            raise RuntimeError(
                f"Failed to fetch any 5-day antecedent MRMS frames for {event_key} ({prior_start}..{prior_end})"
            )
        total_grid = np.sum(np.stack(valid_frames, axis=0), axis=0)
        mean_5day_mm = float(np.mean(total_grid))
        max_5day_mm = float(np.max(total_grid))
        amc_condition = "AMC-III" if mean_5day_mm > threshold_mm else "AMC-II"
        existing[event_key] = {
            "prior_start_date": prior_start,
            "prior_end_date": prior_end,
            "hours_expected": len(url_entries),
            "hours_missing": missing_hours,
            "mean_5day_mm": round(mean_5day_mm, 3),
            "max_5day_mm": round(max_5day_mm, 3),
            "threshold_mm": threshold_mm,
            "amc_condition": amc_condition,
        }
        updated = True
        print(
            f"[00_fetch_data] Antecedent 5-day MRMS {event_key} ({prior_start}..{prior_end}): "
            f"mean={mean_5day_mm:.2f} mm, max={max_5day_mm:.2f} mm, missing={missing_hours} -> {amc_condition}"
        )

    if updated or not out_path.exists():
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        print(f"[00_fetch_data] Wrote 5-day antecedent MRMS summary -> {out_path}")


def _fetch_hyetographs(cfg: Mapping[str, Any], force: bool) -> None:
    for event_key, event_cfg in cfg.get("rain_events", {}).items():
        hyetograph_file = event_cfg.get("hyetograph_file")
        if not hyetograph_file:
            continue
        out_path = Path(hyetograph_file)
        if out_path.exists() and not force:
            print(f"[00_fetch_data] Skipping existing {out_path}")
            continue
        if event_cfg.get("source") == "open_meteo_archive":
            resp = requests.get(
                OPEN_METEO_ARCHIVE_URL,
                params={
                    "latitude": float(event_cfg["lat"]),
                    "longitude": float(event_cfg["lon"]),
                    "start_date": str(event_cfg["start_date"]),
                    "end_date": str(event_cfg["end_date"]),
                    "hourly": "precipitation",
                    "timezone": "UTC",
                },
                timeout=DEFAULT_HTTP_TIMEOUT_S,
            )
            resp.raise_for_status()
            rows = parse_open_meteo_hourly_precip(resp.json())
        else:
            method = event_cfg.get("hyetograph_method", "alternating_block")
            if method != "alternating_block":
                raise ValueError(
                    f"Unsupported hyetograph_method for {event_key}: {method}"
                )
            rows = generate_alternating_block_hyetograph(
                idf_depths_mm=event_cfg["idf_depths_mm"],
                duration_hr=float(event_cfg["duration_hr"]),
                timestep_min=float(event_cfg["timestep_min"]),
            )
        _write_hyetograph_csv(out_path, rows)
        total_mm = sum(r[1] for r in rows)
        print(
            f"[00_fetch_data] Wrote {event_key} hyetograph ({len(rows)} steps, "
            f"sum={total_mm:.3f} mm) -> {out_path}"
        )


def _fetch_noaa_coops_series(
    station: str,
    begin_date: str,
    end_date: str,
    reference_time_utc: str,
) -> list[tuple[float, float]]:
    resp = requests.get(
        NOAA_COOPS_URL,
        params={
            "begin_date": begin_date,
            "end_date": end_date,
            "station": station,
            "product": "water_level",
            "datum": "NAVD",
            "time_zone": "gmt",
            "units": "metric",
            "format": "json",
        },
        timeout=DEFAULT_HTTP_TIMEOUT_S,
    )
    resp.raise_for_status()
    return parse_noaa_coops_water_levels(
        resp.json(), reference_time_utc=reference_time_utc
    )


def _fetch_tidal_hydrographs(cfg: Mapping[str, Any], force: bool) -> None:
    project_cfg = cfg.get("project", {})
    station = str(project_cfg.get("tide_gauge", "9414290"))
    tide_gauges = list(project_cfg.get("tide_gauges") or [])

    for slr_key, slr_cfg in cfg.get("slr_increments", {}).items():
        tide_file = slr_cfg.get("tidal_hydrograph_file")
        if not tide_file:
            continue
        out_path = Path(tide_file)
        if out_path.exists() and not force:
            print(f"[00_fetch_data] Skipping existing {out_path}")
            continue

        tide_method = slr_cfg.get("tide_method")
        if tide_gauges:
            station_order = [str(g["id"]) for g in tide_gauges]
            station_series: dict[str, list[tuple[float, float]]] = {}
            for gauge in tide_gauges:
                gid = str(gauge["id"])
                if tide_method == "synthetic_semidiurnal":
                    station_series[gid] = generate_design_tidal_hydrograph(
                        duration_hr=float(slr_cfg["duration_hr"]),
                        timestep_min=float(slr_cfg["timestep_min"]),
                        mhhw_m=float(gauge.get("mhhw_m", slr_cfg["mhhw_m"])),
                        surge_m=float(slr_cfg["surge_m"]),
                        tidal_amp_m=float(
                            gauge.get("tidal_amp_m", slr_cfg["tidal_amp_m"])
                        ),
                        slr_m=float(slr_cfg["slr_m"]),
                        peak_time_hr=float(slr_cfg.get("peak_time_hr", 12.0)),
                        phase_lag_min=float(gauge.get("phase_lag_min", 0.0)),
                    )
                elif tide_method == "surge_100yr":
                    station_series[gid] = generate_design_tidal_hydrograph(
                        duration_hr=float(slr_cfg["duration_hr"]),
                        timestep_min=float(slr_cfg["timestep_min"]),
                        mhhw_m=float(gauge.get("mhhw_m", slr_cfg["mhhw_m"])),
                        surge_m=float(gauge.get("surge_100yr_m", slr_cfg["surge_m"])),
                        tidal_amp_m=float(
                            gauge.get("tidal_amp_m", slr_cfg["tidal_amp_m"])
                        ),
                        slr_m=float(slr_cfg["slr_m"]),
                        peak_time_hr=float(slr_cfg.get("peak_time_hr", 12.0)),
                        phase_lag_min=float(gauge.get("phase_lag_min", 0.0)),
                    )
                elif tide_method == "constant_msl":
                    station_series[gid] = generate_constant_tidal_hydrograph(
                        duration_hr=float(slr_cfg["duration_hr"]),
                        timestep_min=float(slr_cfg["timestep_min"]),
                        level_m=float(gauge.get("msl_m", slr_cfg["msl_m"])),
                    )
                elif tide_method == "noaa_coops":
                    station_series[gid] = _fetch_noaa_coops_series(
                        station=gid,
                        begin_date=str(slr_cfg["begin_date"]),
                        end_date=str(slr_cfg["end_date"]),
                        reference_time_utc=str(slr_cfg["reference_time_utc"]),
                    )
                else:
                    raise ValueError(
                        f"Unsupported tide_method for {slr_key}: {tide_method}"
                    )
            merged_rows = merge_multi_station_tidal_series(
                station_series=station_series,
                station_order=station_order,
            )
            _write_multi_station_tidal_csv(out_path, merged_rows, station_order)
            peak_m = max(
                float(row[f"wl_{st}_m"]) for row in merged_rows for st in station_order
            )
            print(
                f"[00_fetch_data] Wrote {slr_key} multi-gauge tidal hydrograph "
                f"({len(merged_rows)} pts, {len(station_order)} stations, "
                f"peak={peak_m:.3f} m NAVD88) -> {out_path}"
            )
            continue

        if tide_method == "synthetic_semidiurnal":
            rows = generate_design_tidal_hydrograph(
                duration_hr=float(slr_cfg["duration_hr"]),
                timestep_min=float(slr_cfg["timestep_min"]),
                mhhw_m=float(slr_cfg["mhhw_m"]),
                surge_m=float(slr_cfg["surge_m"]),
                tidal_amp_m=float(slr_cfg["tidal_amp_m"]),
                slr_m=float(slr_cfg["slr_m"]),
                peak_time_hr=float(slr_cfg.get("peak_time_hr", 12.0)),
            )
        elif tide_method == "surge_100yr":
            rows = generate_design_tidal_hydrograph(
                duration_hr=float(slr_cfg["duration_hr"]),
                timestep_min=float(slr_cfg["timestep_min"]),
                mhhw_m=float(slr_cfg["mhhw_m"]),
                surge_m=float(slr_cfg.get("surge_100yr_m", slr_cfg["surge_m"])),
                tidal_amp_m=float(slr_cfg["tidal_amp_m"]),
                slr_m=float(slr_cfg["slr_m"]),
                peak_time_hr=float(slr_cfg.get("peak_time_hr", 12.0)),
            )
        elif tide_method == "constant_msl":
            rows = generate_constant_tidal_hydrograph(
                duration_hr=float(slr_cfg["duration_hr"]),
                timestep_min=float(slr_cfg["timestep_min"]),
                level_m=float(slr_cfg["msl_m"]),
            )
        elif tide_method == "noaa_coops":
            rows = _fetch_noaa_coops_series(
                station=station,
                begin_date=str(slr_cfg["begin_date"]),
                end_date=str(slr_cfg["end_date"]),
                reference_time_utc=str(slr_cfg["reference_time_utc"]),
            )
        else:
            raise ValueError(f"Unsupported tide_method for {slr_key}: {tide_method}")

        _write_tidal_csv(out_path, rows)
        peak_m = max(r[1] for r in rows)
        print(
            f"[00_fetch_data] Wrote {slr_key} tidal hydrograph ({len(rows)} pts, "
            f"peak={peak_m:.3f} m NAVD88) -> {out_path}"
        )


def parse_usgs_nwis_iv_json(
    payload: Mapping[str, Any],
    reference_time_utc: str,
    gage_datum_navd88_ft: float | None = None,
) -> list[dict[str, float | None]]:
    """Parse USGS NWIS IV JSON (00060 cfs, 00065 ft) into sorted metric hydrograph rows."""
    tref = datetime.fromisoformat(reference_time_utc).replace(tzinfo=None)
    ts_list = payload.get("value", {}).get("timeSeries") or []
    by_time: dict[float, dict[str, float | None]] = {}

    for series in ts_list:
        var_codes = series.get("variable", {}).get("variableCode") or []
        param_cd = str(var_codes[0].get("value") or "") if var_codes else ""
        if param_cd not in {"00060", "00065"}:
            continue
        nodata_val = series.get("variable", {}).get("noDataValue")
        for val_block in series.get("values") or []:
            for pt in val_block.get("value") or []:
                raw_dt = pt.get("dateTime")
                raw_v = pt.get("value")
                if not raw_dt or raw_v in (None, ""):
                    continue
                try:
                    val = float(raw_v)
                except (TypeError, ValueError):
                    continue
                if nodata_val is not None and math.isclose(
                    val, float(nodata_val), rel_tol=0.0, abs_tol=1e-6
                ):
                    continue
                dt_obj = datetime.fromisoformat(str(raw_dt))
                if dt_obj.tzinfo is not None:
                    dt_utc = dt_obj.utctimetuple()
                    dt_naive = datetime(*dt_utc[:6])
                else:
                    dt_naive = dt_obj
                time_min = round((dt_naive - tref).total_seconds() / 60.0, 2)
                row = by_time.setdefault(
                    time_min,
                    {
                        "time_min": time_min,
                        "discharge_m3_s": None,
                        "gage_height_ft": None,
                        "wse_navd88_m": None,
                    },
                )
                if param_cd == "00060":
                    row["discharge_m3_s"] = max(0.0, val * CFS_TO_M3_S)
                elif param_cd == "00065":
                    row["gage_height_ft"] = val
                    if gage_datum_navd88_ft is not None:
                        row["wse_navd88_m"] = (
                            float(gage_datum_navd88_ft) + val
                        ) * FT_TO_M

    rows = [by_time[t] for t in sorted(by_time)]
    if not rows:
        raise ValueError("USGS NWIS IV payload returned no valid 00060/00065 records.")
    return rows


def generate_design_fluvial_hydrograph(
    duration_hr: float,
    timestep_min: float,
    peak_discharge_m3_s: float,
    baseflow_m3_s: float = 0.5,
    peak_time_hr: float = 13.0,
    rise_hr: float = 4.0,
    recession_hr: float = 8.0,
) -> list[dict[str, float | None]]:
    """Generate a smooth asymmetric gamma-like synthetic design fluvial hydrograph (m^3/s)."""
    if duration_hr <= 0 or timestep_min <= 0:
        raise ValueError("duration_hr and timestep_min must be positive.")
    if peak_discharge_m3_s < baseflow_m3_s:
        raise ValueError("peak_discharge_m3_s must be >= baseflow_m3_s.")
    total_min = duration_hr * 60.0
    n_steps = round(total_min / timestep_min)
    if not math.isclose(total_min / timestep_min, n_steps, abs_tol=1e-9):
        raise ValueError("duration_hr * 60 must be divisible by timestep_min.")

    rows: list[dict[str, float | None]] = []
    amp = peak_discharge_m3_s - baseflow_m3_s
    for idx in range(n_steps + 1):
        t_min = idx * timestep_min
        t_hr = t_min / 60.0
        dt = t_hr - peak_time_hr
        sigma = rise_hr / 2.0 if dt <= 0.0 else recession_hr / 2.0
        q_val = baseflow_m3_s + amp * math.exp(-0.5 * (dt / max(sigma, 0.25)) ** 2)
        rows.append(
            {
                "time_min": float(t_min),
                "discharge_m3_s": round(float(q_val), 4),
                "gage_height_ft": None,
                "wse_navd88_m": None,
            }
        )
    return rows


def _write_fluvial_csv(
    output_path: Path, rows: Sequence[Mapping[str, float | None]]
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["time_min", "discharge_m3_s", "gage_height_ft", "wse_navd88_m"]
        )
        for row in rows:
            writer.writerow(
                [
                    f"{float(row['time_min']):.2f}",
                    ""
                    if row.get("discharge_m3_s") is None
                    else f"{float(row['discharge_m3_s']):.4f}",
                    ""
                    if row.get("gage_height_ft") is None
                    else f"{float(row['gage_height_ft']):.4f}",
                    ""
                    if row.get("wse_navd88_m") is None
                    else f"{float(row['wse_navd88_m']):.4f}",
                ]
            )


def _fetch_usgs_stream_gauges(cfg: Mapping[str, Any], force: bool) -> None:
    """Fetch USGS NWIS 15-min stream-gauge hydrographs and generate design fluvial CSVs."""
    fluvial_cfg = cfg.get("fluvial_events") or {}
    if not fluvial_cfg:
        return
    gauges_by_id = {
        str(g["id"]): g for g in (cfg.get("project", {}).get("stream_gauges") or [])
    }

    for ev_key, ev_cfg in fluvial_cfg.items():
        out_raw = ev_cfg.get("hydrograph_file")
        if not out_raw:
            continue
        out_path = Path(str(out_raw))
        if out_path.exists() and not force:
            print(f"[00_fetch_data] Skipping existing {out_path}")
            continue

        method = str(ev_cfg.get("method", "usgs_nwis_iv")).strip().lower()
        if method == "synthetic_design":
            rows = generate_design_fluvial_hydrograph(
                duration_hr=float(ev_cfg["duration_hr"]),
                timestep_min=float(ev_cfg.get("timestep_min", 15.0)),
                peak_discharge_m3_s=float(ev_cfg["peak_discharge_m3_s"]),
                baseflow_m3_s=float(ev_cfg.get("baseflow_m3_s", 0.5)),
                peak_time_hr=float(ev_cfg.get("peak_time_hr", 13.0)),
                rise_hr=float(ev_cfg.get("rise_hr", 4.0)),
                recession_hr=float(ev_cfg.get("recession_hr", 8.0)),
            )
            _write_fluvial_csv(out_path, rows)
            q_peak = max(
                float(r["discharge_m3_s"])
                for r in rows
                if r.get("discharge_m3_s") is not None
            )
            print(
                f"[00_fetch_data] Wrote synthetic fluvial hydrograph {ev_key} "
                f"({len(rows)} pts, Q_peak={q_peak:.2f} m^3/s) -> {out_path}"
            )
            continue

        site_id = str(ev_cfg["site_id"])
        gauge_meta = gauges_by_id.get(site_id, {})
        datum_ft = ev_cfg.get(
            "gage_datum_navd88_ft", gauge_meta.get("gage_datum_navd88_ft")
        )
        start_dt = str(ev_cfg["start_utc"])
        end_dt = str(ev_cfg["end_utc"])
        ref_utc = str(ev_cfg.get("reference_time_utc", start_dt))

        payload: dict[str, Any] | None = None
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                resp = requests.get(
                    USGS_NWIS_IV_URL,
                    params={
                        "format": "json",
                        "sites": site_id,
                        "startDT": start_dt,
                        "endDT": end_dt,
                        "parameterCd": "00060,00065",
                    },
                    timeout=60,
                )
                resp.raise_for_status()
                payload = resp.json()
                break
            except (requests.RequestException, ValueError) as exc:
                last_err = exc
                time.sleep(min(15.0, 2.0**attempt))
        if payload is None:
            raise RuntimeError(
                f"USGS NWIS IV fetch failed for site {site_id} ({ev_key}): {last_err}"
            ) from last_err

        rows = parse_usgs_nwis_iv_json(
            payload,
            reference_time_utc=ref_utc,
            gage_datum_navd88_ft=float(datum_ft) if datum_ft is not None else None,
        )
        _write_fluvial_csv(out_path, rows)
        q_vals = [
            float(r["discharge_m3_s"])
            for r in rows
            if r.get("discharge_m3_s") is not None
        ]
        q_peak = max(q_vals) if q_vals else 0.0
        print(
            f"[00_fetch_data] Wrote USGS {site_id} fluvial hydrograph {ev_key} "
            f"({len(rows)} pts, Q_peak={q_peak:.2f} m^3/s) -> {out_path}"
        )


def _fetch_dem(
    output_path: Path,
    buffered_utm_bbox: tuple[float, float, float, float],
    buffered_wgs84_bbox: tuple[float, float, float, float],
    project_crs: str,
    subgrid_res_m: float,
    force: bool,
    tnm_projects: str | Sequence[str] | None = "CA_SanFrancisco_B23",
    required_tokens: Sequence[str] | None = (
        "x54y418",
        "x54y419",
        "x55y418",
        "x55y419",
    ),
) -> None:
    if output_path.exists() and not force:
        print(f"[00_fetch_data] Skipping existing {output_path}")
        return

    west, south, east, north = buffered_wgs84_bbox
    resp = requests.get(
        TNM_PRODUCTS_URL,
        params={
            "datasets": TNM_DEM_DATASET,
            "bbox": f"{west:.6f},{south:.6f},{east:.6f},{north:.6f}",
            "prodFormats": "GeoTIFF",
            "outputFormat": "JSON",
            "max": 100,
        },
        timeout=DEFAULT_HTTP_TIMEOUT_S,
    )
    resp.raise_for_status()
    items = resp.json().get("items") or []
    tile_urls = filter_tnm_items(items, project_substring=tnm_projects)
    if not tile_urls:
        raise RuntimeError(
            f"No 3DEP 1m tiles (projects={tnm_projects!r}) returned by TNM for bbox {buffered_wgs84_bbox}"
        )

    if required_tokens:
        missing_tokens = [
            tok for tok in required_tokens if not any(tok in u for u in tile_urls)
        ]
        if missing_tokens:
            raise RuntimeError(
                f"Missing expected 3DEP tile(s) {missing_tokens}; found {tile_urls}"
            )

    print(f"[00_fetch_data] Streaming {len(tile_urls)} 3DEP 1m tiles via /vsicurl/:")
    for url in tile_urls:
        print(f"  - {url}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.tif")
    xmin, ymin, xmax, ymax = buffered_utm_bbox
    cmd = [
        "gdalwarp",
        "-t_srs",
        project_crs,
        "-te",
        str(xmin),
        str(ymin),
        str(xmax),
        str(ymax),
        "-tr",
        str(subgrid_res_m),
        str(subgrid_res_m),
        "-r",
        "bilinear",
        "-dstnodata",
        "-9999.0",
        "-co",
        "COMPRESS=DEFLATE",
        "-co",
        "TILED=YES",
        "-co",
        "BIGTIFF=IF_SAFER",
        "-overwrite",
        *[f"/vsicurl/{url}" for url in tile_urls],
        str(tmp_path),
    ]
    env = os.environ.copy()
    env.update(
        {
            "GDAL_HTTP_MULTIRANGE": "YES",
            "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
            "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
        }
    )
    subprocess.run(cmd, env=env, check=True)
    tmp_path.replace(output_path)

    with rasterio.open(output_path) as src:
        _assert_crs(src.crs, project_crs, str(output_path))
        print(
            f"[00_fetch_data] Wrote DEM {src.width}x{src.height} ({src.crs}) -> {output_path}"
        )


def _fetch_nlcd_wcs(
    output_path: Path,
    coverage_id: str,
    bbox_5070: tuple[float, float, float, float],
    force: bool,
) -> None:
    if output_path.exists() and not force:
        print(f"[00_fetch_data] Skipping existing {output_path}")
        return

    # Pad 100 m in EPSG:5070 so 30 m grid edges cleanly enclose the buffered study bbox.
    xmin_5070, ymin_5070, xmax_5070, ymax_5070 = buffer_bbox_utm(bbox_5070, 100.0)
    params = [
        ("SERVICE", "WCS"),
        ("VERSION", "2.0.1"),
        ("REQUEST", "GetCoverage"),
        ("COVERAGEID", coverage_id),
        ("FORMAT", "image/tiff"),
        ("SUBSET", f"X({xmin_5070:.3f},{xmax_5070:.3f})"),
        ("SUBSET", f"Y({ymin_5070:.3f},{ymax_5070:.3f})"),
    ]
    resp = None
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            r = requests.get(
                MRLC_WCS_URL, params=params, timeout=DEFAULT_HTTP_TIMEOUT_S
            )
            if r.status_code in {429, 500, 502, 503, 504}:
                raise requests.HTTPError(
                    f"HTTP {r.status_code} from MRLC WCS", response=r
                )
            r.raise_for_status()
            resp = r
            break
        except requests.RequestException as exc:
            last_err = exc
            backoff_s = min(20.0, 2.0**attempt)
            print(
                f"[00_fetch_data] MRLC WCS attempt {attempt + 1}/4 failed for {coverage_id}: "
                f"{exc}. Retrying in {backoff_s:.0f}s..."
            )
            time.sleep(backoff_s)
    if resp is None:
        member = EPA_NLCD_FALLBACK_MEMBERS.get(coverage_id)
        if member:
            vsipath = f"/vsizip//vsicurl/{EPA_NLCD_2021_CA_NORTH_ZIP}/{member}"
            print(
                f"[00_fetch_data] Falling back to EPA NLCD 2021 mirror via /vsizip//vsicurl/: {member}"
            )
            output_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = output_path.with_suffix(".tmp.tif")
            cmd = [
                "gdalwarp",
                "-t_srs",
                "EPSG:5070",
                "-te",
                f"{xmin_5070:.3f}",
                f"{ymin_5070:.3f}",
                f"{xmax_5070:.3f}",
                f"{ymax_5070:.3f}",
                "-tr",
                "30",
                "30",
                "-r",
                "near",
                "-co",
                "COMPRESS=DEFLATE",
                "-overwrite",
                vsipath,
                str(tmp_path),
            ]
            env = os.environ.copy()
            env.update(
                {
                    "GDAL_HTTP_MULTIRANGE": "YES",
                    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
                }
            )
            subprocess.run(cmd, env=env, check=True)
            with rasterio.open(tmp_path) as src:
                _assert_crs(src.crs, "EPSG:5070", str(output_path))
                shape_info = f"{src.width}x{src.height} ({src.crs})"
            tmp_path.replace(output_path)
            print(
                f"[00_fetch_data] Wrote NLCD (EPA fallback) {coverage_id} {shape_info} -> {output_path}"
            )
            return
        raise RuntimeError(
            f"MRLC WCS fetch failed for {coverage_id}: {last_err}"
        ) from last_err
    content_type = resp.headers.get("Content-Type", "").lower()
    if "xml" in content_type or "html" in content_type:
        raise RuntimeError(
            f"MRLC WCS returned unexpected content type {content_type} for {coverage_id}: "
            f"{resp.text[:400]}"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.tif")
    tmp_path.write_bytes(resp.content)
    with rasterio.open(tmp_path) as src:
        if src.crs is None:
            raise ValueError(f"NLCD raster {coverage_id} has no CRS")
        _assert_crs(src.crs, "EPSG:5070", str(output_path))
        shape_info = f"{src.width}x{src.height} ({src.crs})"
    tmp_path.replace(output_path)
    print(f"[00_fetch_data] Wrote NLCD {coverage_id} {shape_info} -> {output_path}")


def _fetch_usda_hsg(
    output_path: Path,
    buffered_wgs84_bbox: tuple[float, float, float, float],
    force: bool,
) -> None:
    if output_path.exists() and not force:
        print(f"[00_fetch_data] Skipping existing {output_path}")
        return

    west, south, east, north = buffered_wgs84_bbox
    aoi_wkt = (
        f"POLYGON(({west:.6f} {south:.6f}, {east:.6f} {south:.6f}, "
        f"{east:.6f} {north:.6f}, {west:.6f} {north:.6f}, {west:.6f} {south:.6f}))"
    )
    sql = (
        "SELECT mp.mupolygonkey, mp.mukey, mp.areasymbol, mp.musym, mu.muname, "
        "ag.hydgrpdcd, mp.mupolygongeo.STAsText() AS wkt "
        "FROM mupolygon mp "
        f"INNER JOIN SDA_Get_Mupolygonkey_from_intersection_with_WktWgs84('{aoi_wkt}') k "
        "ON mp.mupolygonkey = k.mupolygonkey "
        "INNER JOIN mapunit mu ON mp.mukey = mu.mukey "
        "LEFT JOIN muaggatt ag ON mp.mukey = ag.mukey"
    )
    resp = requests.post(
        USDA_SDA_URL,
        json={"query": sql, "format": "JSON+COLUMNNAME"},
        timeout=DEFAULT_HTTP_TIMEOUT_S,
    )
    resp.raise_for_status()
    gdf = parse_sda_hsg_response(resp.json())
    if gdf.empty:
        raise RuntimeError(
            f"USDA SDA returned zero soil polygons for bbox {buffered_wgs84_bbox}"
        )
    _assert_crs(gdf.crs, "EPSG:4326", str(output_path))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(output_path, driver="GPKG")
    areas = sorted({str(a) for a in gdf["areasymbol"].dropna()})
    print(
        f"[00_fetch_data] Wrote USDA HSG ({len(gdf)} polygons, areasymbols={areas}) -> {output_path}"
    )


def _query_overpass_with_retry(query: str, max_attempts: int = 6) -> dict[str, Any]:
    last_err: Exception | None = None
    for attempt in range(max_attempts):
        mirror = OVERPASS_MIRRORS[attempt % len(OVERPASS_MIRRORS)]
        try:
            resp = requests.post(
                mirror,
                data={"data": query},
                headers={"User-Agent": "bay-urban-flood-map/0.1 (phase0-fetch)"},
                timeout=DEFAULT_HTTP_TIMEOUT_S,
            )
            if resp.status_code in {429, 502, 503, 504}:
                raise requests.HTTPError(
                    f"HTTP {resp.status_code} from {mirror}", response=resp
                )
            resp.raise_for_status()
            payload = resp.json()
            if "elements" not in payload:
                raise ValueError(f"Unexpected Overpass response from {mirror}")
            return payload
        except (requests.RequestException, ValueError) as exc:
            last_err = exc
            backoff_s = min(30.0, 2.0**attempt)
            print(
                f"[00_fetch_data] Overpass attempt {attempt + 1}/{max_attempts} failed "
                f"on {mirror}: {exc}. Retrying in {backoff_s:.0f}s..."
            )
            time.sleep(backoff_s)
    raise RuntimeError(f"All Overpass attempts failed: {last_err}") from last_err


def _split_wgs84_bbox_for_overpass(
    buffered_wgs84_bbox: tuple[float, float, float, float], max_span_deg: float = 0.08
) -> list[tuple[float, float, float, float]]:
    west, south, east, north = buffered_wgs84_bbox
    if (east - west) <= max_span_deg and (north - south) <= max_span_deg:
        return [buffered_wgs84_bbox]
    mid_lon = 0.5 * (west + east)
    mid_lat = 0.5 * (south + north)
    return [
        (west, south, mid_lon, mid_lat),
        (mid_lon, south, east, mid_lat),
        (west, mid_lat, mid_lon, north),
        (mid_lon, mid_lat, east, north),
    ]


def _fetch_osm_layers(
    roads_output_path: Path,
    buildings_output_path: Path,
    buffered_wgs84_bbox: tuple[float, float, float, float],
    force: bool,
    fetch_buildings: bool = True,
) -> None:
    tiles = _split_wgs84_bbox_for_overpass(buffered_wgs84_bbox)

    if roads_output_path.exists() and not force:
        print(f"[00_fetch_data] Skipping existing {roads_output_path}")
    else:
        road_frames: list[gpd.GeoDataFrame] = []
        for w, s, e, n in tiles:
            overpass_bbox = f"{s:.6f},{w:.6f},{n:.6f},{e:.6f}"
            roads_query = (
                "[out:json][timeout:180];\n"
                "(\n"
                f'  way["highway"]({overpass_bbox});\n'
                f'  way["railway"]({overpass_bbox});\n'
                ");\n"
                "out geom;\n"
            )
            roads_payload = _query_overpass_with_retry(roads_query)
            road_frames.append(parse_overpass_lines(roads_payload))
        roads_gdf = gpd.GeoDataFrame(
            pd.concat(road_frames, ignore_index=True).drop_duplicates(
                subset=["osm_id"]
            ),
            geometry="geometry",
            crs="EPSG:4326",
        )
        if roads_gdf.empty:
            raise RuntimeError("Overpass returned zero road/rail lines.")
        _assert_crs(roads_gdf.crs, "EPSG:4326", str(roads_output_path))
        roads_output_path.parent.mkdir(parents=True, exist_ok=True)
        roads_gdf.to_file(roads_output_path, driver="GPKG")
        print(
            f"[00_fetch_data] Wrote OSM roads/rail ({len(roads_gdf)} features) -> "
            f"{roads_output_path}"
        )

    if not fetch_buildings:
        return
    if buildings_output_path.exists() and not force:
        print(f"[00_fetch_data] Skipping existing {buildings_output_path}")
    else:
        bldg_frames: list[gpd.GeoDataFrame] = []
        for w, s, e, n in tiles:
            overpass_bbox = f"{s:.6f},{w:.6f},{n:.6f},{e:.6f}"
            buildings_query = (
                "[out:json][timeout:180];\n"
                "(\n"
                f'  way["building"]({overpass_bbox});\n'
                f'  relation["building"]["type"="multipolygon"]({overpass_bbox});\n'
                ");\n"
                "out geom;\n"
            )
            buildings_payload = _query_overpass_with_retry(buildings_query)
            bldg_frames.append(parse_overpass_buildings(buildings_payload))
        buildings_gdf = gpd.GeoDataFrame(
            pd.concat(bldg_frames, ignore_index=True).drop_duplicates(
                subset=["osm_id"]
            ),
            geometry="geometry",
            crs="EPSG:4326",
        )
        if buildings_gdf.empty:
            raise RuntimeError("Overpass returned zero building polygons.")
        _assert_crs(buildings_gdf.crs, "EPSG:4326", str(buildings_output_path))
        buildings_output_path.parent.mkdir(parents=True, exist_ok=True)
        buildings_gdf.to_file(buildings_output_path, driver="GPKG")
        print(
            f"[00_fetch_data] Wrote OSM buildings ({len(buildings_gdf)} features) -> "
            f"{buildings_output_path}"
        )


def parse_overpass_waterways(payload: Mapping[str, Any]) -> gpd.GeoDataFrame:
    """Parse Overpass `out geom;` waterway ways into an EPSG:4326 LineString GeoDataFrame."""
    columns = ["osm_id", "waterway", "name", "tunnel", "culvert"]
    records: list[dict[str, Any]] = []
    geometries: list[LineString] = []
    for element in payload.get("elements", []):
        if element.get("type") != "way":
            continue
        raw_geom = element.get("geometry") or []
        if len(raw_geom) < 2:
            continue
        coords = [(float(pt["lon"]), float(pt["lat"])) for pt in raw_geom]
        tags = element.get("tags") or {}
        records.append(
            {
                "osm_id": int(element["id"]),
                "waterway": tags.get("waterway"),
                "name": tags.get("name"),
                "tunnel": tags.get("tunnel"),
                "culvert": tags.get("culvert"),
            }
        )
        geometries.append(LineString(coords))
    if not records:
        return gpd.GeoDataFrame(
            {col: [] for col in columns},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")


def parse_overpass_water_wetlands(payload: Mapping[str, Any]) -> gpd.GeoDataFrame:
    """Parse Overpass `out geom;` water/wetland polygons into an EPSG:4326 GeoDataFrame."""
    columns = ["osm_id", "natural", "water", "wetland", "landuse", "name"]
    records: list[dict[str, Any]] = []
    geometries: list[Polygon | MultiPolygon] = []
    for element in payload.get("elements", []):
        el_type = element.get("type")
        tags = element.get("tags") or {}
        geom: Polygon | MultiPolygon | None = None
        if el_type == "way":
            raw_geom = element.get("geometry") or []
            if len(raw_geom) < 3:
                continue
            coords = _ring_coords_from_overpass(raw_geom)
            if len(coords) < 4:
                continue
            poly = Polygon(coords)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if not poly.is_empty and isinstance(poly, (Polygon, MultiPolygon)):
                geom = poly
        elif el_type == "relation" and tags.get("type") == "multipolygon":
            geom = _polygon_from_overpass_relation(element)
        if geom is None or geom.is_empty:
            continue
        records.append(
            {
                "osm_id": int(element["id"]),
                "natural": tags.get("natural"),
                "water": tags.get("water"),
                "wetland": tags.get("wetland"),
                "landuse": tags.get("landuse"),
                "name": tags.get("name"),
            }
        )
        geometries.append(geom)
    if not records:
        return gpd.GeoDataFrame(
            {col: [] for col in columns},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")


def _fetch_osm_water_layers(
    domain: Mapping[str, Any],
    buffered_wgs84_bbox: tuple[float, float, float, float],
    force: bool,
) -> None:
    w, s, e, n = buffered_wgs84_bbox
    obbox = f"{s:.6f},{w:.6f},{n:.6f},{e:.6f}"

    waterways_raw = domain.get("osm_waterways_source")
    if waterways_raw:
        out_path = Path(str(waterways_raw))
        if out_path.exists() and not force:
            print(f"[00_fetch_data] Skipping existing {out_path}")
        else:
            query = (
                "[out:json][timeout:180];\n"
                "(\n"
                f'  way["waterway"~"^(river|stream|canal|drain)$"]({obbox});\n'
                ");\n"
                "out geom;\n"
            )
            gdf = parse_overpass_waterways(_query_overpass_with_retry(query))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            gdf.to_file(out_path, driver="GPKG")
            print(
                f"[00_fetch_data] Wrote OSM waterways ({len(gdf)} features) -> {out_path}"
            )

    wetlands_raw = domain.get("osm_water_wetlands_source")
    if wetlands_raw:
        out_path = Path(str(wetlands_raw))
        if out_path.exists() and not force:
            print(f"[00_fetch_data] Skipping existing {out_path}")
        else:
            query = (
                "[out:json][timeout:180];\n"
                "(\n"
                f'  way["natural"~"^(water|wetland)$"]({obbox});\n'
                f'  relation["natural"~"^(water|wetland)$"]["type"="multipolygon"]({obbox});\n'
                f'  way["landuse"="reservoir"]({obbox});\n'
                f'  relation["landuse"="reservoir"]["type"="multipolygon"]({obbox});\n'
                ");\n"
                "out geom;\n"
            )
            gdf = parse_overpass_water_wetlands(_query_overpass_with_retry(query))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            gdf.to_file(out_path, driver="GPKG")
            print(
                f"[00_fetch_data] Wrote OSM water/wetlands ({len(gdf)} features) -> {out_path}"
            )


def _fetch_fema_nfhl_sfha(
    output_path: Path,
    buffered_wgs84_bbox: tuple[float, float, float, float],
    force: bool,
) -> None:
    """Fetch public FEMA NFHL SFHA flood hazard polygons (Layer 28) clipped to bbox."""
    if output_path.exists() and not force:
        print(f"[00_fetch_data] Skipping existing {output_path}")
        return
    west, south, east, north = buffered_wgs84_bbox
    resp = requests.get(
        FEMA_NFHL_SFHA_URL,
        params={
            "where": "FLD_ZONE IN ('AE','AH','AO','VE','A','V')",
            "geometry": f"{west:.6f},{south:.6f},{east:.6f},{north:.6f}",
            "geometryType": "esriGeometryEnvelope",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": "FLD_ZONE,ZONE_SUBTY,SFHA_TF,STATIC_BFE",
            "outSR": "4326",
            "f": "geojson",
        },
        timeout=DEFAULT_HTTP_TIMEOUT_S,
    )
    resp.raise_for_status()
    features = resp.json().get("features") or []
    gdf = gpd.GeoDataFrame.from_features(features, crs="EPSG:4326")
    if gdf.empty:
        raise RuntimeError(
            f"FEMA NFHL returned zero SFHA features for bbox {buffered_wgs84_bbox}"
        )
    gdf = gpd.clip(gdf, box(*buffered_wgs84_bbox)).copy()
    _assert_crs(gdf.crs, "EPSG:4326", str(output_path))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(output_path, driver="GPKG")
    print(
        f"[00_fetch_data] Wrote FEMA NFHL SFHA polygons ({len(gdf)} features) -> {output_path}"
    )


def _fetch_geojson_to_gpkg(
    url: str,
    output_path: Path,
    label: str,
    force: bool,
    bbox_wgs84: tuple[float, float, float, float] | None = None,
) -> None:
    if output_path.exists() and not force:
        print(f"[00_fetch_data] Skipping existing {output_path}")
        return

    resp = requests.get(url, stream=True, timeout=DEFAULT_HTTP_TIMEOUT_S)
    resp.raise_for_status()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".geojson", delete=False) as tmp:
        for chunk in resp.iter_content(chunk_size=1024 * 1024):
            if chunk:
                tmp.write(chunk)
        tmp_geojson = Path(tmp.name)

    try:
        gdf = gpd.read_file(tmp_geojson)
    finally:
        tmp_geojson.unlink(missing_ok=True)

    if gdf.empty:
        raise RuntimeError(f"{label} export returned zero features.")
    _assert_crs(gdf.crs, "EPSG:4326", str(output_path))
    if bbox_wgs84 is not None:
        gdf = gpd.clip(gdf, box(*bbox_wgs84)).copy()
        if gdf.empty:
            raise RuntimeError(f"{label} returned zero features inside buffered bbox.")
    gdf.to_file(output_path, driver="GPKG")
    print(f"[00_fetch_data] Wrote {label} ({len(gdf)} features) -> {output_path}")


def _fetch_sfei_shoreline_structures(
    domain: Mapping[str, Any],
    buffered_utm_bbox: tuple[float, float, float, float],
    project_crs: str,
    force: bool,
) -> None:
    out_raw = domain.get("shoreline_structures_source")
    gdb_raw = domain.get("sfei_raw_gdb_path")
    if not out_raw or not gdb_raw:
        return
    out_path = Path(out_raw)
    if out_path.exists() and not force:
        print(f"[00_fetch_data] Skipping existing {out_path}")
        return
    gdb_path = Path(gdb_raw)
    if not gdb_path.exists():
        raise FileNotFoundError(
            f"SFEI Shore Inventory GDB not found at {gdb_path}. "
            "See docs/DATA_SOURCES.md for manual download instructions."
        )
    layer = domain.get("sfei_raw_layer")
    gdf = gpd.read_file(gdb_path, layer=layer) if layer else gpd.read_file(gdb_path)
    if gdf.crs is None:
        raise ValueError(f"SFEI layer in {gdb_path} has no CRS")
    gdf_utm = gdf.to_crs(project_crs)
    clipped = gpd.clip(gdf_utm, box(*buffered_utm_bbox)).copy()
    if clipped.empty:
        raise RuntimeError("No SFEI shoreline structures intersect buffered domain.")
    gdf_wgs84 = clipped.to_crs("EPSG:4326")
    _assert_crs(gdf_wgs84.crs, "EPSG:4326", str(out_path))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    gdf_wgs84.to_file(out_path, driver="GPKG")
    print(
        f"[00_fetch_data] Extracted SFEI shoreline structures ({len(gdf_wgs84)} features) -> {out_path}"
    )


def _fetch_datasf_311_window(
    out_path: Path,
    start_utc: str,
    end_utc: str,
    buffered_wgs84_bbox: tuple[float, float, float, float],
    force: bool,
) -> None:
    if out_path.exists() and not force:
        print(f"[00_fetch_data] Skipping existing {out_path}")
        return
    where_clause = (
        f"requested_datetime >= '{start_utc}' AND requested_datetime < '{end_utc}' "
        "AND (lower(service_name) like '%flood%' OR lower(service_subtype) like '%flood%' "
        "OR lower(service_details) like '%flood%' OR lower(service_name) like '%sewer%' "
        "OR lower(service_subtype) like '%catch%')"
    )
    resp = requests.get(
        DATASF_311_URL,
        params={"$where": where_clause, "$limit": 5000},
        timeout=DEFAULT_HTTP_TIMEOUT_S,
    )
    resp.raise_for_status()
    gdf = parse_datasf_311_flood_reports(resp.json())
    if gdf.empty:
        raise RuntimeError(
            f"DataSF 311 returned zero flood records for {start_utc}..{end_utc}"
        )
    gdf = gpd.clip(gdf, box(*buffered_wgs84_bbox)).copy()
    _assert_crs(gdf.crs, "EPSG:4326", str(out_path))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(out_path, driver="GPKG")
    print(
        f"[00_fetch_data] Wrote DataSF 311 flood reports ({len(gdf)} features) -> {out_path}"
    )


def _fetch_datasf_311(
    domain: Mapping[str, Any],
    buffered_wgs84_bbox: tuple[float, float, float, float],
    force: bool,
) -> None:
    out_raw = domain.get("validation_311_reference")
    if not out_raw:
        return
    _fetch_datasf_311_window(
        out_path=Path(out_raw),
        start_utc=str(domain["validation_311_start_utc"]),
        end_utc=str(domain["validation_311_end_utc"]),
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        force=force,
    )


def _fetch_ensemble_311(
    cfg: Mapping[str, Any],
    buffered_wgs84_bbox: tuple[float, float, float, float],
    force: bool,
) -> None:
    for ev in cfg.get("validation", {}).get("hindcast_ensemble") or []:
        out_raw = ev.get("validation_311_reference")
        if not out_raw:
            continue
        _fetch_datasf_311_window(
            out_path=Path(out_raw),
            start_utc=str(ev["validation_311_start_utc"]),
            end_utc=str(ev["validation_311_end_utc"]),
            buffered_wgs84_bbox=buffered_wgs84_bbox,
            force=force,
        )


def _extract_geojson_point_lonlat(geom_obj: Any) -> tuple[float, float] | None:
    """Extract (lon, lat) from a GeoJSON Point dict."""
    if not isinstance(geom_obj, Mapping):
        return None
    coords = geom_obj.get("coordinates")
    if not isinstance(coords, Sequence) or len(coords) < 2:
        return None
    try:
        lon, lat = float(coords[0]), float(coords[1])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lon) and math.isfinite(lat)):
        return None
    return lon, lat


def _parse_datasf_point_records(
    records: Sequence[Mapping[str, Any]],
    *,
    id_field: str,
    timestamp_field: str,
    category_field: str,
    default_category: str,
    geom_field: str,
    source_name: str,
    bbox_wgs84: Sequence[float] | None = None,
) -> gpd.GeoDataFrame:
    """Parse DataSF Socrata point records into standardized Tier C schema, deduped by id_field."""
    parsed_rows: list[dict[str, Any]] = []
    geometries: list[Point] = []
    seen_ids: set[str] = set()
    xmin = ymin = xmax = ymax = 0.0
    if bbox_wgs84 is not None:
        xmin, ymin, xmax, ymax = (float(v) for v in bbox_wgs84)

    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        rec_id = str(rec.get(id_field) or "").strip()
        if rec_id:
            if rec_id in seen_ids:
                continue
            seen_ids.add(rec_id)
        lonlat = _extract_geojson_point_lonlat(rec.get(geom_field))
        if lonlat is None:
            continue
        lon, lat = lonlat
        if bbox_wgs84 is not None and not (xmin <= lon <= xmax and ymin <= lat <= ymax):
            continue
        parsed_rows.append(
            {
                "record_id": rec_id or None,
                "timestamp": str(rec.get(timestamp_field) or "").strip(),
                "category": str(rec.get(category_field) or default_category).strip(),
                "source": source_name,
            }
        )
        geometries.append(Point(lon, lat))

    cols = ["record_id", "timestamp", "category", "source"]
    if not parsed_rows:
        return gpd.GeoDataFrame(
            {c: [] for c in cols},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(parsed_rows, geometry=geometries, crs="EPSG:4326")


def parse_datasf_dem_traffic_hazards(
    records: Sequence[Mapping[str, Any]],
    bbox_wgs84: Sequence[float] | None = None,
) -> gpd.GeoDataFrame:
    """Parse SF DEM Dispatched Calls (2zdj-bwza) TRAFFIC HAZARD records."""
    return _parse_datasf_point_records(
        records,
        id_field="cad_number",
        timestamp_field="received_datetime",
        category_field="call_type_final_desc",
        default_category="TRAFFIC HAZARD",
        geom_field="intersection_point",
        source_name="datasf_dem_2zdj",
        bbox_wgs84=bbox_wgs84,
    )


def parse_datasf_sffd_water_rescues(
    records: Sequence[Mapping[str, Any]],
    bbox_wgs84: Sequence[float] | None = None,
) -> gpd.GeoDataFrame:
    """Parse SFFD Fire Calls (nuek-vuh3) Water Rescue records, deduplicated by incident_number."""
    return _parse_datasf_point_records(
        records,
        id_field="incident_number",
        timestamp_field="received_dttm",
        category_field="call_type",
        default_category="Water Rescue",
        geom_field="case_location",
        source_name="datasf_sffd_nuek",
        bbox_wgs84=bbox_wgs84,
    )


def merge_standardized_tier_c_records(
    frames: Sequence[gpd.GeoDataFrame],
    target_crs: str = "EPSG:26910",
) -> gpd.GeoDataFrame:
    """Concatenate standardized Tier C point GeoDataFrames and project to target_crs."""
    cols = ["record_id", "timestamp", "category", "source"]
    non_empty: list[gpd.GeoDataFrame] = []
    for frame in frames:
        if frame is None or frame.empty:
            continue
        f_copy = frame.copy()
        if f_copy.crs is None:
            f_copy = f_copy.set_crs("EPSG:4326")
        if str(f_copy.crs) != "EPSG:4326":
            f_copy = f_copy.to_crs("EPSG:4326")
        for col in cols:
            if col not in f_copy.columns:
                f_copy[col] = None
        non_empty.append(f_copy[[*cols, "geometry"]])

    if not non_empty:
        return gpd.GeoDataFrame(
            {c: [] for c in cols},
            geometry=gpd.GeoSeries([], crs=target_crs),
            crs=target_crs,
        )
    merged = gpd.GeoDataFrame(
        pd.concat(non_empty, ignore_index=True), geometry="geometry", crs="EPSG:4326"
    )
    return (
        merged.to_crs(target_crs)
        if CRS.from_user_input(merged.crs) != CRS.from_user_input(target_crs)
        else merged
    )


def _fetch_socrata_pages(
    base_url: str,
    where_clause: str,
    page_size: int = 5000,
) -> list[dict[str, Any]]:
    """Paginate a DataSF Socrata JSON endpoint with $where, $limit, and $offset."""
    all_rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        resp = requests.get(
            base_url,
            params={"$where": where_clause, "$limit": page_size, "$offset": offset},
            timeout=DEFAULT_HTTP_TIMEOUT_S,
        )
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        all_rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return all_rows


def _fetch_ensemble_road_closures(
    cfg: Mapping[str, Any],
    buffered_wgs84_bbox: Sequence[float],
    project_crs: str = "EPSG:26910",
    force: bool = False,
) -> None:
    """Fetch optional Tier C roadway/emergency disruption feeds per ensemble event."""
    ensemble_cfg = cfg.get("validation", {}).get("hindcast_ensemble") or []
    for ev in ensemble_cfg:
        out_raw = ev.get("road_closures_file")
        if not out_raw:
            continue
        provider = str(ev.get("road_closures_provider") or "").strip().lower()
        url = ev.get("road_closures_url")
        if not provider and not url:
            continue

        out_path = Path(out_raw)
        if out_path.exists() and not force:
            print(f"[00_fetch_data] Cached Tier C road closures -> {out_path}")
            continue

        if provider == "datasf_emergency":
            start_utc = str(
                ev.get("road_closures_start_utc") or ev["validation_311_start_utc"]
            )
            end_utc = str(
                ev.get("road_closures_end_utc") or ev["validation_311_end_utc"]
            )
            dem_rows = _fetch_socrata_pages(
                DATASF_DEM_CALLS_URL,
                (
                    "call_type_final_desc = 'TRAFFIC HAZARD' "
                    f"AND received_datetime between '{start_utc}' and '{end_utc}'"
                ),
            )
            sffd_rows = _fetch_socrata_pages(
                DATASF_SFFD_CALLS_URL,
                (
                    "call_type = 'Water Rescue' "
                    f"AND received_dttm between '{start_utc}' and '{end_utc}'"
                ),
            )
            dem_gdf = parse_datasf_dem_traffic_hazards(
                dem_rows, bbox_wgs84=buffered_wgs84_bbox
            )
            sffd_gdf = parse_datasf_sffd_water_rescues(
                sffd_rows, bbox_wgs84=buffered_wgs84_bbox
            )
            gdf = merge_standardized_tier_c_records(
                [dem_gdf, sffd_gdf], target_crs=project_crs
            )
        else:
            resp = requests.get(str(url), timeout=DEFAULT_HTTP_TIMEOUT_S)
            resp.raise_for_status()
            payload = resp.json()
            fmt = str(ev.get("road_closures_format") or "").lower()
            if fmt == "511" or ("events" in payload and "data" not in payload):
                raw_gdf = parse_511_events_json(
                    payload, bbox_wgs84=buffered_wgs84_bbox, flood_only=True
                )
            else:
                raw_gdf = parse_caltrans_lcs_json(
                    payload, bbox_wgs84=buffered_wgs84_bbox, flood_only=True
                )
            if "event_id" in raw_gdf.columns and "record_id" not in raw_gdf.columns:
                raw_gdf = raw_gdf.rename(columns={"event_id": "record_id"})
            if "description" in raw_gdf.columns and "category" not in raw_gdf.columns:
                raw_gdf = raw_gdf.rename(columns={"description": "category"})
            gdf = merge_standardized_tier_c_records([raw_gdf], target_crs=project_crs)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        gdf.to_file(out_path, driver="GPKG")
        print(f"[00_fetch_data] Saved {len(gdf)} Tier C disruptions -> {out_path}")


def _read_parquet_clipped(
    source: str | Path, bbox_tuple: tuple[float, float, float, float]
) -> gpd.GeoDataFrame:
    """Read a GeoParquet file/URL and clip to (xmin, ymin, xmax, ymax) in WGS84."""
    xmin, ymin, xmax, ymax = bbox_tuple
    try:
        return gpd.read_parquet(source, bbox=bbox_tuple)
    except ValueError:
        gdf = gpd.read_parquet(source)
        if gdf.empty:
            return gdf
        return gdf.cx[xmin:xmax, ymin:ymax].copy()


def _fetch_groundsource(
    cfg: Mapping[str, Any],
    buffered_wgs84_bbox: Sequence[float],
    force: bool = False,
) -> None:
    """Fetch optional Tier D Groundsource GeoParquet clipped to the domain bbox."""
    sources_cfg = cfg.get("validation", {}).get("sources") or {}
    gs_raw = sources_cfg.get("groundsource_file")
    if not gs_raw:
        return
    out_path = Path(gs_raw)
    if out_path.exists() and not force:
        print(f"[00_fetch_data] Cached Tier D Groundsource -> {out_path}")
        return

    url = str(sources_cfg.get("groundsource_url") or GROUNDSOURCE_PARQUET_URL)
    bbox_tuple = tuple(float(v) for v in buffered_wgs84_bbox)

    gdf: gpd.GeoDataFrame | None = None
    if not url.startswith(("http://", "https://")):
        gdf = _read_parquet_clipped(url, bbox_tuple)
    else:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_parquet = Path(tmp_dir) / "groundsource_download.parquet"
            with requests.get(url, stream=True, timeout=120) as resp:
                resp.raise_for_status()
                with tmp_parquet.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            fh.write(chunk)
            gdf = _read_parquet_clipped(tmp_parquet, bbox_tuple)

    if gdf.crs is None:
        gdf = gdf.set_crs("EPSG:4326")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() in {".parquet", ".geoparquet"}:
        gdf.to_parquet(out_path)
    else:
        gdf.to_file(out_path, driver="GPKG")
    print(f"[00_fetch_data] Saved {len(gdf)} Tier D Groundsource records -> {out_path}")


def _fetch_nfip_claims(
    cfg: Mapping[str, Any],
    buffered_wgs84_bbox: Sequence[float],
    project_crs: str,
    force: bool = False,
) -> None:
    """Fetch optional Tier E OpenFEMA NFIP claims aggregated by census tract."""
    sources_cfg = cfg.get("validation", {}).get("sources") or {}
    nfip_raw = sources_cfg.get("nfip_claims_file")
    if not nfip_raw:
        return
    out_path = Path(nfip_raw)
    if out_path.exists() and not force:
        print(f"[00_fetch_data] Cached Tier E NFIP claims -> {out_path}")
        return

    county_fips = sources_cfg.get("nfip_county_fips")
    start_year = sources_cfg.get("nfip_start_year")
    api_url = str(sources_cfg.get("nfip_claims_url") or OPENFEMA_NFIP_CLAIMS_URL)
    if isinstance(county_fips, Sequence) and not isinstance(county_fips, str):
        fips_list = [str(c).strip().zfill(5) for c in county_fips if str(c).strip()]
        filter_expr = (
            " or ".join(f"countyCode eq '{c}'" for c in fips_list)
            if fips_list
            else "state eq 'CA'"
        )
    elif county_fips:
        filter_expr = f"countyCode eq '{str(county_fips).strip().zfill(5)}'"
    else:
        filter_expr = "state eq 'CA'"
    tract_field = "censusTract" if "/v2/" in api_url else "censusGeoid"
    select_fields = (
        f"{tract_field},countyCode,yearOfLoss,"
        "amountPaidOnBuildingClaim,amountPaidOnContentsClaim,"
        "amountPaidOnIncreasedCostOfComplianceClaim"
    )

    all_records: list[dict[str, Any]] = []
    page_size = 10000
    skip = 0
    while True:
        resp = requests.get(
            api_url,
            params={
                "$filter": filter_expr,
                "$select": select_fields,
                "$top": page_size,
                "$skip": skip,
            },
            timeout=DEFAULT_HTTP_TIMEOUT_S,
        )
        resp.raise_for_status()
        payload = resp.json()
        batch = payload.get("NfipClaims") or payload.get("FimaNfipClaims") or []
        if not batch:
            break
        all_records.extend(batch)
        if len(batch) < page_size:
            break
        skip += page_size

    claims_df = parse_openfema_nfip_claims(
        all_records,
        county_fips=county_fips if county_fips else None,
        start_year=int(start_year) if start_year is not None else None,
    )

    tracts_raw = sources_cfg.get("census_tracts_file")
    if tracts_raw and Path(tracts_raw).exists():
        tracts_gdf = gpd.read_file(Path(tracts_raw))
        if tracts_gdf.crs is None:
            tracts_gdf = tracts_gdf.set_crs("EPSG:4326")
    else:
        xmin, ymin, xmax, ymax = [float(v) for v in buffered_wgs84_bbox]
        tracts_resp = requests.get(
            TIGERWEB_TRACTS_URL,
            params={
                "where": "1=1",
                "geometry": f"{xmin},{ymin},{xmax},{ymax}",
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": "GEOID,STATE,COUNTY,TRACT",
                "outSR": "4326",
                "f": "geojson",
            },
            timeout=DEFAULT_HTTP_TIMEOUT_S,
        )
        tracts_resp.raise_for_status()
        tracts_gdf = gpd.GeoDataFrame.from_features(
            tracts_resp.json().get("features") or [], crs="EPSG:4326"
        )

    joined_gdf = join_nfip_claims_to_tracts(
        claims_df, tracts_gdf, target_crs=project_crs
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() in {".parquet", ".geoparquet"}:
        joined_gdf.to_parquet(out_path)
    else:
        joined_gdf.to_file(out_path, driver="GPKG")
    print(
        f"[00_fetch_data] Saved {len(joined_gdf)} Tier E NFIP tracts "
        f"({int(joined_gdf['claim_count'].sum())} claims) -> {out_path}"
    )


SEECLICKFIX_ISSUES_URL = "https://seeclickfix.com/api/v2/issues"
CIVIC_FLOOD_KEYWORDS: tuple[str, ...] = (
    "flood",
    "standing water",
    "storm drain",
    "stormwater",
    "catch basin",
    "clogged drain",
    "blocked drain",
    "ponding",
    "puddle",
    "water pooling",
    "water collects",
    "overflowing",
)


def _load_dotenv_values(dotenv_path: Path = Path(".env")) -> dict[str, str]:
    """Read KEY=VALUE pairs from a local .env file without mutating os.environ."""
    values: dict[str, str] = {}
    if not dotenv_path.exists():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def _is_civic_flood_text(summary: str, description: str) -> bool:
    s_low = (summary or "").lower()
    text = f"{s_low} {(description or '').lower()}"
    if any(tok in s_low for tok in ("stormwater", "storm drain", "flood")):
        return True
    return any(kw in text for kw in CIVIC_FLOOD_KEYWORDS)


def _infer_city_from_address(address: str, default_city: str = "Menlo Park") -> str:
    low = (address or "").lower()
    if "east palo alto" in low:
        return "East Palo Alto"
    if "menlo park" in low:
        return "Menlo Park"
    if "palo alto" in low:
        return "Palo Alto"
    return default_city


def parse_seeclickfix_flood_issues(
    issues: Sequence[Mapping[str, Any]],
    bbox_wgs84: tuple[float, float, float, float] | None = None,
) -> gpd.GeoDataFrame:
    """Filter SeeClickFix API v2 issues to verified flooding / storm-drain reports (EPSG:4326)."""
    columns = ["issue_id", "source", "city", "created_at", "summary", "address"]
    seen_ids: set[str] = set()
    rows: list[dict[str, Any]] = []
    geoms: list[Point] = []

    for item in issues:
        issue_id = str(item.get("id") or "").strip()
        if issue_id and issue_id in seen_ids:
            continue
        summary = str(item.get("summary") or "")
        desc = str(item.get("description") or "")
        if not _is_civic_flood_text(summary, desc):
            continue
        lat = item.get("lat")
        lng = item.get("lng")
        if lat is None or lng is None:
            continue
        lat_f, lng_f = float(lat), float(lng)
        if not (math.isfinite(lat_f) and math.isfinite(lng_f)):
            continue
        if bbox_wgs84 is not None:
            min_lon, min_lat, max_lon, max_lat = bbox_wgs84
            if not (min_lon <= lng_f <= max_lon and min_lat <= lat_f <= max_lat):
                continue
        if issue_id:
            seen_ids.add(issue_id)
        address = str(item.get("address") or "")
        rows.append(
            {
                "issue_id": issue_id,
                "source": "seeclickfix",
                "city": _infer_city_from_address(address, default_city="Menlo Park"),
                "created_at": str(item.get("created_at") or ""),
                "summary": summary[:120],
                "address": address[:160],
            }
        )
        geoms.append(Point(lng_f, lat_f))

    if not rows:
        return gpd.GeoDataFrame(
            {col: [] for col in columns},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")


def parse_paloalto_311_payload(
    payload: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    bbox_wgs84: tuple[float, float, float, float] | None = None,
) -> gpd.GeoDataFrame:
    """Parse PaloAlto311 Junar v2 table (result.fArray) or list-of-dicts JSON into EPSG:4326 GeoDataFrame."""
    columns = ["issue_id", "source", "city", "created_at", "summary", "address"]
    records: list[dict[str, Any]] = []

    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes)):
        records = [dict(r) for r in payload if isinstance(r, Mapping)]
    elif isinstance(payload, Mapping):
        result = payload.get("result")
        if isinstance(result, Mapping) and isinstance(result.get("fArray"), list):
            n_cols = int(result.get("fLength") or 0)
            arr = result["fArray"]
            if n_cols > 0 and len(arr) >= n_cols * 2:
                headers = [
                    str(arr[c].get("fStr") if isinstance(arr[c], Mapping) else arr[c])
                    .strip()
                    .lower()
                    for c in range(n_cols)
                ]
                for start in range(n_cols, len(arr), n_cols):
                    chunk = arr[start : start + n_cols]
                    if len(chunk) < n_cols:
                        break
                    row_dict = {
                        headers[c]: (
                            chunk[c].get("fStr")
                            if isinstance(chunk[c], Mapping)
                            else chunk[c]
                        )
                        for c in range(n_cols)
                    }
                    records.append(row_dict)
        elif isinstance(payload.get("data"), list):
            records = [dict(r) for r in payload["data"] if isinstance(r, Mapping)]

    rows: list[dict[str, Any]] = []
    geoms: list[Point] = []
    for idx, rec in enumerate(records):
        norm = {str(k).strip().lower(): v for k, v in rec.items()}
        summary = str(
            norm.get("request_type")
            or norm.get("service_name")
            or norm.get("category")
            or norm.get("summary")
            or ""
        )
        desc = str(norm.get("description") or norm.get("details") or "")
        if not _is_civic_flood_text(summary, desc):
            continue
        lat_raw = norm.get("latitude") or norm.get("lat")
        lng_raw = norm.get("longitude") or norm.get("lon") or norm.get("lng")
        if lat_raw is None or lng_raw is None:
            continue
        try:
            lat_f, lng_f = float(lat_raw), float(lng_raw)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(lat_f) and math.isfinite(lng_f)):
            continue
        if bbox_wgs84 is not None:
            min_lon, min_lat, max_lon, max_lat = bbox_wgs84
            if not (min_lon <= lng_f <= max_lon and min_lat <= lat_f <= max_lat):
                continue
        issue_id = str(
            norm.get("request_id") or norm.get("id") or f"pa311_{idx}"
        ).strip()
        rows.append(
            {
                "issue_id": issue_id,
                "source": "paloalto_311",
                "city": "Palo Alto",
                "created_at": str(
                    norm.get("requested_datetime")
                    or norm.get("created_at")
                    or norm.get("date")
                    or ""
                ),
                "summary": summary[:120],
                "address": str(norm.get("address") or norm.get("location") or "")[:160],
            }
        )
        geoms.append(Point(lng_f, lat_f))

    if not rows:
        return gpd.GeoDataFrame(
            {col: [] for col in columns},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )
    return gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")


def _fetch_civic_311_sources(
    cfg: Mapping[str, Any],
    buffered_wgs84_bbox: tuple[float, float, float, float],
    force: bool = False,
) -> None:
    """Fetch optional Tier D civic 311 flood reports (SeeClickFix + PaloAlto311)."""
    sources_cfg = cfg.get("validation", {}).get("sources") or {}
    min_lon, min_lat, max_lon, max_lat = buffered_wgs84_bbox

    # 1) SeeClickFix API v2 (Menlo Park ACT Menlo Park, unauthenticated)
    scf_raw = sources_cfg.get("civic_311_seeclickfix_file")
    if scf_raw:
        scf_path = Path(str(scf_raw))
        if scf_path.exists() and not force:
            print(f"[00_fetch_data] Cached Tier D SeeClickFix reports -> {scf_path}")
        else:
            after_utc = str(
                sources_cfg.get("civic_311_seeclickfix_after_utc")
                or "2020-01-01T00:00:00Z"
            )
            max_pages = int(sources_cfg.get("civic_311_seeclickfix_max_pages") or 20)
            all_issues: list[dict[str, Any]] = []

            # Fetch targeted AR storm windows first so all hindcast events are guaranteed covered
            storm_windows: list[tuple[str, str]] = []
            for ev in (cfg.get("validation") or {}).get("hindcast_ensemble") or []:
                ev_id = str(ev.get("id") or "")
                rain_cfg = (cfg.get("rain_events") or {}).get(f"rain_{ev_id}") or {}
                start_d = rain_cfg.get("start_date")
                end_d = rain_cfg.get("end_date")
                if start_d and end_d:
                    dt0 = datetime.strptime(str(start_d), "%Y-%m-%d") - timedelta(
                        days=1
                    )
                    dt1 = datetime.strptime(str(end_d), "%Y-%m-%d") + timedelta(days=5)
                    storm_windows.append(
                        (
                            dt0.strftime("%Y-%m-%dT00:00:00Z"),
                            dt1.strftime("%Y-%m-%dT23:59:59Z"),
                        )
                    )

            for win_after, win_before in storm_windows:
                try:
                    resp = requests.get(
                        SEECLICKFIX_ISSUES_URL,
                        params={
                            "min_lat": min_lat,
                            "max_lat": max_lat,
                            "min_lng": min_lon,
                            "max_lng": max_lon,
                            "status": "open,acknowledged,closed,archived",
                            "after": win_after,
                            "before": win_before,
                            "per_page": 100,
                        },
                        timeout=30,
                    )
                    if resp.ok:
                        all_issues.extend(resp.json().get("issues") or [])
                except requests.RequestException as exc:
                    print(
                        f"[00_fetch_data] SeeClickFix storm-window fetch warning "
                        f"({win_after}..{win_before}): {type(exc).__name__}"
                    )

            # Fetch broad recent archive pages for pooled pluvial hotspot validation
            for page in range(1, max_pages + 1):
                try:
                    resp = requests.get(
                        SEECLICKFIX_ISSUES_URL,
                        params={
                            "min_lat": min_lat,
                            "max_lat": max_lat,
                            "min_lng": min_lon,
                            "max_lng": max_lon,
                            "status": "open,acknowledged,closed,archived",
                            "after": after_utc,
                            "per_page": 100,
                            "page": page,
                        },
                        timeout=30,
                    )
                    if not resp.ok:
                        break
                    data = resp.json()
                    batch = data.get("issues") or []
                    if not batch:
                        break
                    all_issues.extend(batch)
                    if not (
                        data.get("metadata", {}).get("pagination", {}).get("next_page")
                    ):
                        break
                    time.sleep(0.1)
                except requests.RequestException as exc:
                    print(
                        f"[00_fetch_data] SeeClickFix page {page} warning: "
                        f"{type(exc).__name__}"
                    )
                    break

            gdf_scf = parse_seeclickfix_flood_issues(
                all_issues, bbox_wgs84=buffered_wgs84_bbox
            )
            scf_path.parent.mkdir(parents=True, exist_ok=True)
            gdf_scf.to_file(scf_path, driver="GeoJSON")
            print(
                f"[00_fetch_data] Saved {len(gdf_scf)} Tier D SeeClickFix flood/drain "
                f"reports (from {len(all_issues)} raw issues) -> {scf_path}"
            )

    # 2) PaloAlto311 API v2 (optional — requires PALOALTO_API_KEY + PALOALTO_311_GUID)
    pa_raw = sources_cfg.get("civic_311_paloalto_file")
    if pa_raw:
        pa_path = Path(str(pa_raw))
        if pa_path.exists() and not force:
            print(f"[00_fetch_data] Cached Tier D PaloAlto311 reports -> {pa_path}")
            return
        dotenv_vals = _load_dotenv_values()
        api_key = os.environ.get("PALOALTO_API_KEY") or dotenv_vals.get(
            "PALOALTO_API_KEY", ""
        )
        guid = os.environ.get("PALOALTO_311_GUID") or dotenv_vals.get(
            "PALOALTO_311_GUID", ""
        )
        api_base = str(
            sources_cfg.get("civic_311_paloalto_api_base")
            or "https://api.data.paloalto.gov"
        ).rstrip("/")
        if not api_key or not guid:
            print(
                "[00_fetch_data] Skipping PaloAlto311 API fetch "
                "(set PALOALTO_API_KEY and PALOALTO_311_GUID in .env to enable)."
            )
            return
        endpoint = f"{api_base}/api/v2/datastreams/{guid}/data.json/"
        try:
            resp = requests.get(
                endpoint,
                params={"auth_key": api_key, "limit": 50000},
                timeout=30,
            )
            if not resp.ok:
                print(
                    f"[00_fetch_data] PaloAlto311 API returned HTTP {resp.status_code} "
                    f"for GUID={guid}; skipping."
                )
                return
            gdf_pa = parse_paloalto_311_payload(
                resp.json(), bbox_wgs84=buffered_wgs84_bbox
            )
            pa_path.parent.mkdir(parents=True, exist_ok=True)
            gdf_pa.to_file(pa_path, driver="GeoJSON")
            print(
                f"[00_fetch_data] Saved {len(gdf_pa)} Tier D PaloAlto311 flood/drain "
                f"reports -> {pa_path}"
            )
        except requests.RequestException as exc:
            # Never log exc directly because urllib3 exception strings may embed auth_key
            print(
                f"[00_fetch_data] PaloAlto311 API unreachable ({type(exc).__name__} on "
                f"{api_base}); skipping."
            )


def fetch_data(config_path: Path, force: bool = False) -> None:
    """Fetch all Phase 0 raw datasets and generate design-storm hyetographs."""
    with config_path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    project = cfg["project"]
    domain = cfg["domain"]
    project_crs = str(project["crs"])
    _assert_crs(project_crs, "EPSG:26910", "config.project.crs")

    study_bbox_utm = domain["bbox_epsg26910"]
    buffer_m = float(domain.get("fetch_buffer_m", 0.0))
    buffered_utm_bbox = buffer_bbox_utm(study_bbox_utm, buffer_m)
    buffered_wgs84_bbox = transform_bbox(buffered_utm_bbox, project_crs, "EPSG:4326")
    buffered_albers_bbox = transform_bbox(buffered_utm_bbox, project_crs, "EPSG:5070")

    print(f"[00_fetch_data] Project: {project['name']} ({project_crs})")
    print(f"[00_fetch_data] Buffered UTM bbox (+{buffer_m} m): {buffered_utm_bbox}")
    print(f"[00_fetch_data] Buffered WGS84 bbox: {buffered_wgs84_bbox}")

    _fetch_hyetographs(cfg, force=force)
    _fetch_mrms_qpe_stacks(cfg, force=force)
    _fetch_mrms_antecedent_5day(cfg, force=force)
    _fetch_tidal_hydrographs(cfg, force=force)
    _fetch_usgs_stream_gauges(cfg, force=force)
    region_id = str(project.get("region_id") or project.get("name") or "")
    if "dem_tnm_projects" in domain:
        tnm_projects = domain["dem_tnm_projects"]
    else:
        tnm_projects = "CA_SanFrancisco_B23" if region_id.startswith("sf_") else None
    if "dem_required_tokens" in domain:
        dem_req_tokens = domain["dem_required_tokens"]
    else:
        dem_req_tokens = (
            ("x54y418", "x54y419", "x55y418", "x55y419")
            if region_id.startswith("sf_")
            else None
        )
    _fetch_dem(
        output_path=Path(domain["dem_source"]),
        buffered_utm_bbox=buffered_utm_bbox,
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        project_crs=project_crs,
        subgrid_res_m=float(domain["subgrid_resolution_m"]),
        force=force,
        tnm_projects=tnm_projects,
        required_tokens=dem_req_tokens,
    )
    _fetch_nlcd_wcs(
        output_path=Path(domain["nlcd_landcover_source"]),
        coverage_id=NLCD_LANDCOVER_COVERAGE,
        bbox_5070=buffered_albers_bbox,
        force=force,
    )
    _fetch_nlcd_wcs(
        output_path=Path(domain["nlcd_impervious_source"]),
        coverage_id=NLCD_IMPERVIOUS_COVERAGE,
        bbox_5070=buffered_albers_bbox,
        force=force,
    )
    _fetch_usda_hsg(
        output_path=Path(domain["hsg_soils_source"]),
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        force=force,
    )
    buildings_url = domain.get("buildings_url")
    _fetch_osm_layers(
        roads_output_path=Path(domain["roads_rail_source"]),
        buildings_output_path=Path(domain["buildings_source"]),
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        force=force,
        fetch_buildings=not bool(buildings_url),
    )
    _fetch_osm_water_layers(
        domain=domain,
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        force=force,
    )
    if buildings_url:
        _fetch_geojson_to_gpkg(
            url=str(buildings_url),
            output_path=Path(domain["buildings_source"]),
            label="DataSF building footprints",
            force=force,
            bbox_wgs84=buffered_wgs84_bbox,
        )
    _fetch_sfei_shoreline_structures(
        domain=domain,
        buffered_utm_bbox=buffered_utm_bbox,
        project_crs=project_crs,
        force=force,
    )
    val_ref_raw = domain.get("validation_reference")
    if val_ref_raw:
        val_ref_provider = (
            str(domain.get("validation_reference_provider") or "datasf").strip().lower()
        )
        if val_ref_provider == "fema_nfhl":
            _fetch_fema_nfhl_sfha(
                output_path=Path(str(val_ref_raw)),
                buffered_wgs84_bbox=buffered_wgs84_bbox,
                force=force,
            )
        elif val_ref_provider != "local":
            _fetch_geojson_to_gpkg(
                url=str(domain.get("validation_reference_url") or DATASF_100YR_URL),
                output_path=Path(str(val_ref_raw)),
                label="Tier B hydraulic flood benchmark",
                force=force,
            )
    _fetch_datasf_311(
        domain=domain,
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        force=force,
    )
    _fetch_ensemble_311(
        cfg=cfg,
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        force=force,
    )
    _fetch_ensemble_road_closures(
        cfg=cfg,
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        project_crs=project_crs,
        force=force,
    )
    _fetch_groundsource(
        cfg=cfg,
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        force=force,
    )
    _fetch_nfip_claims(
        cfg=cfg,
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        project_crs=project_crs,
        force=force,
    )
    _fetch_civic_311_sources(
        cfg=cfg,
        buffered_wgs84_bbox=buffered_wgs84_bbox,
        force=force,
    )
    print("[00_fetch_data] Phase 0 fetch complete.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fetch Phase 0 raw geospatial inputs and generate design-storm hyetographs."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/sf_benchmark.yml"),
        help="Path to scenario configuration YAML.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download and overwrite existing output files.",
    )
    args = parser.parse_args()
    fetch_data(args.config, force=args.force)


if __name__ == "__main__":
    main()
