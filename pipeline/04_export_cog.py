"""Export SFINCS flood depth grids to EPSG:3857 Cloud Optimized GeoTIFFs (COGs)."""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import math
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import rasterio  # must precede geopandas/pyogrio to avoid GDAL 3.10 double-free

# isort: split
import geopandas as gpd
import numpy as np
import xarray as xr
import yaml
from pyproj import CRS, Transformer
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import Affine, from_origin
from rasterio.warp import reproject
from scipy import ndimage
from shapely.geometry import Point, box

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_pipeline_module(script_name: str, module_name: str) -> Any:
    script_path = REPO_ROOT / "pipeline" / script_name
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load module from {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.lru_cache(maxsize=1)
def _load_validate_module() -> Any:
    return _load_pipeline_module("03_validate_sf.py", "phase3_validate_sf")


TIER_D_KEEP_COLUMNS: tuple[str, ...] = (
    "service_request_id",
    "requested_datetime",
    "service_subtype",
    "neighborhood",
)
TIER_C_KEEP_COLUMNS: tuple[str, ...] = (
    "record_id",
    "timestamp",
    "category",
    "source",
    "neighborhood",
)


def assert_crs_equals(actual_crs: Any, expected_crs: str, label: str) -> None:
    """Assert that a dataset or config CRS matches the expected CRS."""
    if actual_crs is None:
        raise ValueError(f"{label} is missing CRS; expected {expected_crs}")
    if CRS.from_user_input(actual_crs) != CRS.from_user_input(expected_crs):
        raise ValueError(
            f"{label} CRS mismatch: got {actual_crs}, expected {expected_crs}"
        )


def mask_dry_cells(
    depth_m: np.ndarray,
    min_depth_m: float = 0.05,
    nodata_value: float = -9999.0,
    land_mask: np.ndarray | None = None,
) -> np.ndarray:
    """Mask dry, trace (< min_depth_m), invalid, or open-water cells to nodata_value."""
    if min_depth_m < 0:
        raise ValueError(f"min_depth_m must be non-negative, got {min_depth_m}")

    depth_f32 = depth_m.astype(np.float32, copy=True)
    valid = np.isfinite(depth_f32) & (depth_f32 != np.float32(nodata_value))
    wet = valid & (depth_f32 >= np.float32(min_depth_m))
    if land_mask is not None:
        wet &= land_mask.astype(bool)

    return np.where(wet, depth_f32, np.float32(nodata_value)).astype(np.float32)


def compute_slr_delta_m(
    depth_slr_m: np.ndarray,
    depth_baseline_m: np.ndarray,
    nodata_value: float = -9999.0,
) -> np.ndarray:
    """Compute non-negative added flood depth (SLR - 0 ft baseline) preserving nodata."""
    if depth_slr_m.shape != depth_baseline_m.shape:
        raise ValueError(
            f"Shape mismatch between SLR {depth_slr_m.shape} and baseline {depth_baseline_m.shape}"
        )
    nd = np.float32(nodata_value)
    slr_f32 = depth_slr_m.astype(np.float32, copy=False)
    base_f32 = depth_baseline_m.astype(np.float32, copy=False)
    slr_valid = np.isfinite(slr_f32) & (slr_f32 != nd)
    base_valid = np.isfinite(base_f32) & (base_f32 != nd)
    base_clean = np.where(
        base_valid, np.maximum(np.float32(0.0), base_f32), np.float32(0.0)
    )
    return np.where(
        slr_valid,
        np.maximum(np.float32(0.0), slr_f32 - base_clean),
        nd,
    ).astype(np.float32)


def compute_compound_synergy_m(
    depth_compound_m: np.ndarray,
    depth_rain_m: np.ndarray,
    depth_coast_m: np.ndarray,
    nodata_value: float = -9999.0,
) -> np.ndarray:
    """Compute non-negative compound interaction synergy: max(0, d_compound - max(d_rain, d_coast))."""
    if (
        depth_compound_m.shape != depth_rain_m.shape
        or depth_compound_m.shape != depth_coast_m.shape
    ):
        raise ValueError(
            "Shape mismatch among compound "
            f"{depth_compound_m.shape}, rain {depth_rain_m.shape}, and coast {depth_coast_m.shape}"
        )
    nd = np.float32(nodata_value)
    comp_f32 = depth_compound_m.astype(np.float32, copy=False)
    rain_f32 = depth_rain_m.astype(np.float32, copy=False)
    coast_f32 = depth_coast_m.astype(np.float32, copy=False)

    comp_valid = np.isfinite(comp_f32) & (comp_f32 != nd)
    rain_valid = np.isfinite(rain_f32) & (rain_f32 != nd)
    coast_valid = np.isfinite(coast_f32) & (coast_f32 != nd)

    rain_clean = np.where(
        rain_valid, np.maximum(np.float32(0.0), rain_f32), np.float32(0.0)
    )
    coast_clean = np.where(
        coast_valid, np.maximum(np.float32(0.0), coast_f32), np.float32(0.0)
    )
    max_single_m = np.maximum(rain_clean, coast_clean)
    return np.where(
        comp_valid,
        np.maximum(np.float32(0.0), comp_f32 - max_single_m),
        nd,
    ).astype(np.float32)


def resolve_scenario_mode(
    scenario_cfg: Mapping[str, Any],
    rain_cfg: Mapping[str, Any] | None = None,
    slr_cfg: Mapping[str, Any] | None = None,
) -> str:
    """Resolve scenario hazard mode ('rain', 'coast', or 'compound')."""
    raw_mode = scenario_cfg.get("mode")
    if raw_mode is not None:
        mode = str(raw_mode).strip().lower()
        if mode in {"rain", "coast", "compound"}:
            return mode
        raise ValueError(
            f"Unsupported scenario mode '{raw_mode}' for scenario '{scenario_cfg.get('id')}'"
        )
    if "rain" in scenario_cfg and scenario_cfg["rain"] is None:
        return "coast"
    if "slr" in scenario_cfg and (
        scenario_cfg["slr"] is None or str(scenario_cfg["slr"]) == "constant_msl"
    ):
        return "rain"
    if rain_cfg is None and slr_cfg is not None:
        return "coast"
    if slr_cfg is None and rain_cfg is not None:
        return "rain"
    return "compound"


def resolve_coastal_tier(
    scenario_cfg: Mapping[str, Any],
    slr_cfg: Mapping[str, Any] | None = None,
) -> str | None:
    """Resolve optional coastal tier ('winter_tide', 'surge_100yr', or 'observed')."""
    raw = scenario_cfg.get("coastal_tier")
    if raw is None and slr_cfg is not None:
        raw = slr_cfg.get("coastal_tier")
    return str(raw) if raw is not None else None


def _resolve_scenario_storm_key(
    scenario_cfg: Mapping[str, Any],
    slr_cfg: Mapping[str, Any] | None = None,
) -> str | None:
    """Resolve the storm key (e.g. '100yr' or 'ar_20221231') or None for design coast-only."""
    rain_key = scenario_cfg.get("rain")
    if rain_key is not None:
        return str(rain_key).removeprefix("rain_")
    coastal_tier = resolve_coastal_tier(scenario_cfg, slr_cfg)
    slr_key = scenario_cfg.get("slr")
    if coastal_tier == "observed" and slr_key is not None:
        return str(slr_key).removeprefix("tide_")
    return None


def compute_raster_summary_stats(
    masked_depth_m: np.ndarray,
    transform: Affine,
    nodata_value: float = -9999.0,
    crs: Any = "EPSG:26910",
) -> dict[str, float]:
    """Compute wet_area_km2 and max_depth_m from a masked depth raster.

    Returns 0.0 / 0.0 for all-NoData rasters (e.g. zero-synergy scenarios).
    Applies cos^2(center_lat) Web Mercator area correction when crs is EPSG:3857.
    """
    arr = masked_depth_m.astype(np.float32, copy=False)
    nd = np.float32(nodata_value)
    wet_mask = np.isfinite(arr) & (arr != nd) & (arr > np.float32(0.0))
    wet_cells = int(np.sum(wet_mask))
    if wet_cells == 0:
        return {"wet_area_km2": 0.0, "max_depth_m": 0.0}

    cell_area_m2 = abs(float(transform.a) * float(transform.e))
    if crs is not None and CRS.from_user_input(crs) == CRS.from_epsg(3857):
        center_y = float(transform.f) + (arr.shape[0] * 0.5) * float(transform.e)
        mercator_r = 6378137.0
        center_lat_rad = 2.0 * math.atan(math.exp(center_y / mercator_r)) - (
            math.pi / 2.0
        )
        cell_area_m2 *= math.cos(center_lat_rad) ** 2

    wet_area_km2 = round((wet_cells * cell_area_m2) / 1_000_000.0, 4)
    max_depth_m = round(float(np.max(arr[wet_mask])), 3)
    return {"wet_area_km2": wet_area_km2, "max_depth_m": max_depth_m}


def compute_cog_summary_stats(cog_path: Path) -> dict[str, float]:
    """Read an exported COG and compute wet_area_km2 and max_depth_m."""
    with rasterio.open(cog_path) as ds:
        arr = ds.read(1).astype(np.float32)
        nodata = float(ds.nodata if ds.nodata is not None else -9999.0)
        return compute_raster_summary_stats(
            masked_depth_m=arr,
            transform=ds.transform,
            nodata_value=nodata,
            crs=ds.crs,
        )


def _try_read_cog_summary_stats(cog_path: Path) -> dict[str, float] | None:
    """Best-effort summary stats read for existing COGs (returns None for stub files)."""
    if not cog_path.exists():
        return None
    try:
        return compute_cog_summary_stats(cog_path)
    except rasterio.errors.RasterioIOError:
        return None


COASTAL_TIER_LABELS: dict[str, str] = {
    "winter_tide": "Winter Storm Tide",
    "surge_100yr": "100-Yr Coastal Surge",
}


def build_manifest_entry(
    scenario_cfg: Mapping[str, Any],
    rain_cfg: Mapping[str, Any] | None,
    slr_cfg: Mapping[str, Any] | None,
    cog_filename: str,
    metric: str = "depth",
    url_prefix: str = "/data",
    wet_area_km2: float | None = None,
    max_depth_m: float | None = None,
    ar_label: str | None = None,
) -> dict[str, Any]:
    """Build a scenario manifest entry matching docs/DATA_CONTRACTS.md Section 5."""
    scenario_id = str(scenario_cfg["id"])
    mode = resolve_scenario_mode(scenario_cfg, rain_cfg=rain_cfg, slr_cfg=slr_cfg)
    coastal_tier = resolve_coastal_tier(scenario_cfg, slr_cfg)
    include_mode = (
        scenario_cfg.get("mode") is not None
        or rain_cfg is None
        or slr_cfg is None
        or coastal_tier is not None
        or metric == "synergy"
    )

    storm: str | None
    slr_ft: int | float | None

    if mode == "rain":
        if rain_cfg is None:
            raise ValueError(
                f"Rain-only scenario '{scenario_id}' requires rain_cfg metadata."
            )
        raw_rp = rain_cfg.get("return_period_yr")
        if raw_rp is not None:
            return_period_yr = int(raw_rp)
            storm = f"{return_period_yr}yr"
            storm_label = f"{return_period_yr}-Yr Storm"
        else:
            storm = str(scenario_cfg["rain"]).removeprefix("rain_")
            storm_label = str(rain_cfg.get("label", storm))
        boundary_label = "Constant MSL" if slr_cfg is not None else "Free Outflow"
        label = f"{storm_label} — Rain Only ({boundary_label})"
        slr_ft = None
    elif mode == "coast":
        if slr_cfg is None:
            raise ValueError(
                f"Coast-only scenario '{scenario_id}' requires slr_cfg metadata."
            )
        slr_ft_raw = float(slr_cfg["slr_ft"])
        slr_ft = (
            round(slr_ft_raw)
            if math.isclose(slr_ft_raw, round(slr_ft_raw))
            else slr_ft_raw
        )
        if coastal_tier == "observed":
            storm = _resolve_scenario_storm_key(scenario_cfg, slr_cfg)
            base_label = ar_label or str(slr_cfg.get("label") or storm or "Observed")
            label = f"{base_label} — Coast Only (Observed Tide)"
        else:
            storm = None
            tier_label = COASTAL_TIER_LABELS.get(
                coastal_tier or "", str(coastal_tier or "Coastal Tide")
            )
            if metric == "delta":
                label = f"{tier_label} — +{slr_ft} ft SLR (Added Depth)"
            elif slr_ft == 0:
                label = f"{tier_label} — Today (0 ft SLR)"
            else:
                label = f"{tier_label} — +{slr_ft} ft SLR"
    else:
        if rain_cfg is None or slr_cfg is None:
            raise ValueError(
                f"Compound scenario '{scenario_id}' requires both rain_cfg and slr_cfg."
            )
        raw_rp = rain_cfg.get("return_period_yr")
        if raw_rp is not None:
            return_period_yr = int(raw_rp)
            storm = f"{return_period_yr}yr"
            storm_label = f"{return_period_yr}-Yr Storm"
        else:
            storm = str(scenario_cfg["rain"]).removeprefix("rain_")
            storm_label = str(rain_cfg.get("label", storm))

        slr_ft_raw = float(slr_cfg["slr_ft"])
        slr_ft = (
            round(slr_ft_raw)
            if math.isclose(slr_ft_raw, round(slr_ft_raw))
            else slr_ft_raw
        )

        if metric == "delta":
            label = f"{storm_label} — +{slr_ft} ft SLR (Added Depth)"
        elif metric == "synergy":
            if raw_rp is None:
                label = f"{storm_label} (Compound Synergy)"
            elif slr_ft == 0:
                label = f"{storm_label} — Today (0 ft SLR) (Compound Synergy)"
            else:
                label = f"{storm_label} — +{slr_ft} ft SLR (Compound Synergy)"
        elif raw_rp is None:
            label = storm_label
        elif slr_ft == 0:
            label = f"{storm_label} — Today (0 ft SLR)"
        else:
            label = f"{storm_label} — +{slr_ft} ft SLR"

    entry: dict[str, Any] = {
        "id": f"{scenario_id}_{metric}",
        "label": label,
    }
    if include_mode:
        entry["mode"] = mode
    if coastal_tier is not None:
        entry["coastal_tier"] = coastal_tier
    entry["storm"] = storm
    entry["slr_ft"] = slr_ft
    entry["metric"] = metric
    if wet_area_km2 is not None:
        entry["wet_area_km2"] = float(wet_area_km2)
    if max_depth_m is not None:
        entry["max_depth_m"] = float(max_depth_m)
    entry["url"] = f"{url_prefix.rstrip('/')}/{cog_filename}"
    if slr_cfg is not None and slr_cfg.get("opc_2024_pathway") is not None:
        entry["opc_2024_pathway"] = str(slr_cfg["opc_2024_pathway"])
    if slr_cfg is not None and slr_cfg.get("opc_2024_horizon") is not None:
        entry["opc_2024_horizon"] = str(slr_cfg["opc_2024_horizon"])
    return entry


def resolve_asset_url_prefix(web_data_url_prefix: str, manifest_version: str) -> str:
    """Resolve the manifest asset URL prefix, appending version when prefixed with 'v'."""
    base_prefix = str(web_data_url_prefix).rstrip("/")
    version = str(manifest_version).strip().strip("/")
    if not version.startswith("v"):
        return base_prefix
    if base_prefix == version or base_prefix.endswith(f"/{version}"):
        return base_prefix
    return f"{base_prefix}/{version}" if base_prefix else version


DEFAULT_MANIFEST_LICENSE = "CC-BY-4.0"
DEFAULT_MANIFEST_ATTRIBUTION = (
    "SF Bay Urban Flood Map (Peter Modracee). "
    "Includes data © OpenStreetMap contributors (ODbL); see ATTRIBUTION.md."
)


def build_manifest(
    entries: Sequence[Mapping[str, Any]],
    version: str = "0.1",
    drainage_tier: str | None = None,
    rain_source: str | None = None,
    overlays: Mapping[str, Any] | None = None,
    license: str | None = DEFAULT_MANIFEST_LICENSE,
    attribution: str | None = DEFAULT_MANIFEST_ATTRIBUTION,
) -> dict[str, Any]:
    """Build the top-level manifest.json payload."""
    payload: dict[str, Any] = {"version": str(version)}
    if license is not None:
        payload["license"] = str(license)
    if attribution is not None:
        payload["attribution"] = str(attribution)
    if drainage_tier is not None:
        payload["drainage_tier"] = str(drainage_tier)
    if rain_source is not None:
        payload["rain_source"] = str(rain_source)
    payload["scenarios"] = [dict(entry) for entry in entries]
    if overlays is not None:
        payload["overlays"] = dict(overlays)
    return payload


def export_benchmark_geojson(
    validation_ref_path: Path,
    bbox_utm: Sequence[float],
    project_crs: str,
    output_path: Path,
    simplify_tolerance_m: float = 1.0,
    max_size_bytes: int = 2 * 1024 * 1024,
) -> Path:
    """Clip, simplify, reproject to EPSG:4326, and write the SFPUC benchmark GeoJSON."""
    if not validation_ref_path.exists():
        raise FileNotFoundError(
            f"Validation reference not found: {validation_ref_path}"
        )
    assert_crs_equals(project_crs, "EPSG:26910", "project_crs")

    gdf = gpd.read_file(validation_ref_path)
    if gdf.crs is None:
        raise ValueError(f"{validation_ref_path} is missing CRS")

    gdf_utm = gdf.to_crs(project_crs)
    clipped = gpd.clip(gdf_utm, box(*bbox_utm)).copy()
    if clipped.empty:
        raise RuntimeError(f"No benchmark geometries intersect bbox {bbox_utm}")

    if simplify_tolerance_m > 0:
        clipped["geometry"] = clipped.geometry.simplify(
            simplify_tolerance_m, preserve_topology=True
        )
    clipped = clipped[~clipped.geometry.is_empty].copy()

    gdf_wgs84 = clipped.to_crs("EPSG:4326")
    assert_crs_equals(gdf_wgs84.crs, "EPSG:4326", str(output_path))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.geojson")
    gdf_wgs84.to_file(tmp_path, driver="GeoJSON")
    tmp_path.replace(output_path)

    size_bytes = output_path.stat().st_size
    if size_bytes >= max_size_bytes:
        raise RuntimeError(
            f"Exported GeoJSON {output_path} is {size_bytes} bytes (>= {max_size_bytes} limit)"
        )
    return output_path


def _write_point_overlay_geojson(
    source_path: Path,
    bbox_utm: Sequence[float],
    project_crs: str,
    output_path: Path,
    keep_columns: Sequence[str],
    storm_id: str | None = None,
    valid_land_mask: np.ndarray | None = None,
    land_transform: Affine | None = None,
    max_size_bytes: int = 2 * 1024 * 1024,
) -> tuple[Path, int]:
    """Clip a point vector layer to bbox_utm (and optional valid_land_mask), reproject to EPSG:4326, and write GeoJSON."""
    if not source_path.exists():
        raise FileNotFoundError(f"Point overlay source not found: {source_path}")
    assert_crs_equals(project_crs, "EPSG:26910", "project_crs")

    gdf = gpd.read_file(source_path)
    if gdf.crs is None:
        raise ValueError(f"{source_path} is missing CRS")

    gdf_utm = gdf.to_crs(project_crs)
    clipped = gpd.clip(gdf_utm, box(*bbox_utm)).copy()
    if valid_land_mask is not None and land_transform is not None:
        val_mod = _load_validate_module()
        clipped, _, _ = val_mod.extract_valid_land_points(
            clipped, valid_land_mask, land_transform
        )
    present_cols = [c for c in keep_columns if c in clipped.columns]
    clipped = clipped[[*present_cols, "geometry"]].copy()
    if storm_id is not None:
        clipped["storm_id"] = str(storm_id)
    gdf_wgs84 = clipped.to_crs("EPSG:4326")
    assert_crs_equals(gdf_wgs84.crs, "EPSG:4326", str(output_path))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.geojson")
    gdf_wgs84.to_file(tmp_path, driver="GeoJSON")
    tmp_path.replace(output_path)

    size_bytes = output_path.stat().st_size
    if size_bytes >= max_size_bytes:
        raise RuntimeError(
            f"Exported GeoJSON {output_path} is {size_bytes} bytes (>= {max_size_bytes} limit)"
        )
    return output_path, len(gdf_wgs84)


def export_311_geojson(
    source_path: Path,
    bbox_utm: Sequence[float],
    project_crs: str,
    output_path: Path,
    storm_id: str | None = None,
    valid_land_mask: np.ndarray | None = None,
    land_transform: Affine | None = None,
) -> Path:
    """Clip 311 flood reports to bbox_utm (and optional valid_land_mask), reproject to EPSG:4326, and write GeoJSON."""
    out_path, _ = _write_point_overlay_geojson(
        source_path=source_path,
        bbox_utm=bbox_utm,
        project_crs=project_crs,
        output_path=output_path,
        keep_columns=TIER_D_KEEP_COLUMNS,
        storm_id=storm_id,
        valid_land_mask=valid_land_mask,
        land_transform=land_transform,
    )
    return out_path


def export_tier_c_geojson(
    source_path: Path,
    bbox_utm: Sequence[float],
    project_crs: str,
    output_path: Path,
    storm_id: str | None = None,
    valid_land_mask: np.ndarray | None = None,
    land_transform: Affine | None = None,
) -> tuple[Path, int]:
    """Clip Tier C roadway/rescue dispatches to bbox_utm (and optional valid_land_mask), reproject to EPSG:4326, and write GeoJSON."""
    return _write_point_overlay_geojson(
        source_path=source_path,
        bbox_utm=bbox_utm,
        project_crs=project_crs,
        output_path=output_path,
        keep_columns=TIER_C_KEEP_COLUMNS,
        storm_id=storm_id,
        valid_land_mask=valid_land_mask,
        land_transform=land_transform,
    )


def export_tier_a_gauges_geojson(
    ensemble_metrics_path: Path,
    tide_gauges_cfg: Sequence[Mapping[str, Any]],
    project_crs: str,
    output_path: Path,
    exclude_storms: Sequence[str] = (),
    stream_gauges_cfg: Sequence[Mapping[str, Any]] = (),
) -> tuple[Path, int]:
    """Export Tier A gauge observed vs. modeled peak NAVD88 GeoJSON pins in EPSG:4326."""
    if not ensemble_metrics_path.exists():
        raise FileNotFoundError(
            f"Ensemble metrics file not found: {ensemble_metrics_path}"
        )
    assert_crs_equals(project_crs, "EPSG:26910", "project_crs")

    payload = json.loads(ensemble_metrics_path.read_text(encoding="utf-8"))
    coords_by_id = {
        str(g["id"]): (
            float(g["x_epsg26910"]),
            float(g["y_epsg26910"]),
            str(g.get("name", g["id"])),
        )
        for g in tide_gauges_cfg
        if "x_epsg26910" in g and "y_epsg26910" in g
    }
    stream_by_id = {
        str(g["id"]): (
            float(g["x_epsg26910"]),
            float(g["y_epsg26910"]),
            str(g.get("name", g["id"])),
        )
        for g in stream_gauges_cfg
        if "x_epsg26910" in g and "y_epsg26910" in g
    }
    excluded = {str(s) for s in exclude_storms}

    rows: list[dict[str, Any]] = []
    geoms: list[Point] = []
    for event in payload.get("events", []):
        storm_id = str(event.get("id", ""))
        if storm_id in excluded:
            continue
        gauge_val = event.get("gauge_hwm_validation") or {}
        datum = str(gauge_val.get("vertical_datum", "NAVD88"))
        for st in gauge_val.get("stations", []):
            st_id = str(st.get("station_id", ""))
            if st_id not in coords_by_id:
                continue
            x_utm, y_utm, cfg_name = coords_by_id[st_id]
            rows.append(
                {
                    "station_id": st_id,
                    "name": str(st.get("name") or cfg_name),
                    "provider": "noaa_coops",
                    "storm_id": storm_id,
                    "observed_peak_navd88_m": st.get("obs_peak_m"),
                    "modeled_peak_navd88_m": st.get("mod_peak_m"),
                    "bias_m": st.get("bias_m"),
                    "rmse_m": st.get("rmse_m"),
                    "peak_timing_error_min": st.get("peak_timing_error_min"),
                    "datum": datum,
                }
            )
            geoms.append(Point(x_utm, y_utm))

    # Optional USGS stream-gauge validation pins (v0.8+ sfc_epa ar_events format)
    for event in payload.get("ar_events", []):
        storm_id = str(event.get("id", ""))
        if storm_id in excluded:
            continue
        for sg_id, (x_utm, y_utm, sg_name) in stream_by_id.items():
            sg_val = event.get(f"tier_a_usgs_{sg_id}") or {}
            if sg_val.get("status") != "evaluated":
                continue
            rows.append(
                {
                    "station_id": sg_id,
                    "name": sg_name,
                    "provider": "usgs_nwis",
                    "storm_id": storm_id,
                    "observed_peak_navd88_m": sg_val.get("obs_peak_navd88_m"),
                    "modeled_peak_navd88_m": sg_val.get("mod_peak_navd88_m"),
                    "bias_m": sg_val.get("bias_m"),
                    "rmse_m": sg_val.get("rmse_m"),
                    "peak_timing_error_min": sg_val.get("peak_timing_error_min"),
                    "datum": "NAVD88",
                }
            )
            geoms.append(Point(x_utm, y_utm))

    if rows:
        gdf_utm = gpd.GeoDataFrame(rows, geometry=geoms, crs=project_crs)
        gdf_wgs84 = gdf_utm.to_crs("EPSG:4326")
    else:
        gdf_wgs84 = gpd.GeoDataFrame(
            columns=[
                "station_id",
                "name",
                "provider",
                "storm_id",
                "observed_peak_navd88_m",
                "modeled_peak_navd88_m",
                "bias_m",
                "rmse_m",
                "peak_timing_error_min",
                "datum",
                "geometry",
            ],
            geometry=[],
            crs="EPSG:4326",
        )

    assert_crs_equals(gdf_wgs84.crs, "EPSG:4326", str(output_path))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.geojson")
    gdf_wgs84.to_file(tmp_path, driver="GeoJSON")
    tmp_path.replace(output_path)
    return output_path, len(gdf_wgs84)


def export_tier_e_nfip_geojson(
    nfip_gpkg_path: Path,
    project_crs: str,
    output_path: Path,
    simplify_tolerance_m: float = 5.0,
) -> tuple[Path, int]:
    """Export census tracts with positive OpenFEMA NFIP claims to EPSG:4326 GeoJSON."""
    gdf = gpd.read_file(nfip_gpkg_path)
    if gdf.crs is None:
        gdf = gdf.set_crs(project_crs)
    if "claim_count" in gdf.columns:
        gdf = gdf[gdf["claim_count"].fillna(0) > 0].copy()
    gdf = gdf.to_crs(project_crs)
    if simplify_tolerance_m > 0:
        gdf["geometry"] = gdf.geometry.simplify(
            simplify_tolerance_m, preserve_topology=True
        )
    gdf_wgs84 = gdf.to_crs("EPSG:4326")
    keep_cols = [
        c
        for c in [
            "census_tract",
            "claim_count",
            "paid_claim_count",
            "paid_building_usd",
            "paid_contents_usd",
            "total_paid_usd",
            "geometry",
        ]
        if c in gdf_wgs84.columns
    ]
    assert_crs_equals(gdf_wgs84.crs, "EPSG:4326", str(output_path))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.geojson")
    gdf_wgs84[keep_cols].to_file(tmp_path, driver="GeoJSON")
    tmp_path.replace(output_path)
    return output_path, len(gdf_wgs84)


def export_topo_contours_geojson(
    dem_path: Path,
    project_crs: str,
    output_path: Path,
    interval_m: float = 10.0,
    major_interval_m: float = 50.0,
    downsample_factor: int = 6,
    min_length_m: float = 80.0,
    simplify_tolerance_m: float = 8.0,
    min_elev_m: float = 5.0,
    max_elev_m: float = 300.0,
) -> tuple[Path, int]:
    """Generate lightweight EPSG:4326 topographic contour lines from the hydro DEM."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path_dir = Path(tmp_dir)
        coarse_tif = tmp_path_dir / "dem_coarse.tif"
        raw_gpkg = tmp_path_dir / "contours.gpkg"

        with rasterio.open(dem_path) as src:
            factor = max(1, int(downsample_factor))
            out_h = max(2, src.height // factor)
            out_w = max(2, src.width // factor)
            data = src.read(
                1,
                out_shape=(out_h, out_w),
                resampling=Resampling.average,
            )
            transform = src.transform * Affine.scale(
                src.width / data.shape[1], src.height / data.shape[0]
            )
            profile = src.profile.copy()
            profile.update(
                height=data.shape[0],
                width=data.shape[1],
                transform=transform,
                compress="lzw",
            )
            with rasterio.open(coarse_tif, "w", **profile) as dst:
                dst.write(data, 1)

        subprocess.run(
            [
                "gdal_contour",
                "-a",
                "elev_m",
                "-i",
                str(interval_m),
                str(coarse_tif),
                str(raw_gpkg),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        gdf = gpd.read_file(raw_gpkg)

    if gdf.crs is None:
        gdf = gdf.set_crs(project_crs)
    gdf = gdf.to_crs(project_crs)
    if not gdf.empty:
        gdf = gdf[
            (gdf["elev_m"] >= min_elev_m)
            & (gdf["elev_m"] <= max_elev_m)
            & (gdf.geometry.length >= min_length_m)
        ].copy()
        gdf["is_major"] = (gdf["elev_m"] % major_interval_m == 0).astype(int)
        if simplify_tolerance_m > 0:
            gdf["geometry"] = gdf.geometry.simplify(simplify_tolerance_m)
    else:
        gdf["is_major"] = gpd.pd.Series(dtype="int64")

    gdf_wgs84 = gdf.to_crs("EPSG:4326")
    assert_crs_equals(gdf_wgs84.crs, "EPSG:4326", str(output_path))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".tmp.geojson")
    gdf_wgs84[["elev_m", "is_major", "geometry"]].to_file(tmp_path, driver="GeoJSON")
    tmp_path.replace(output_path)
    return output_path, len(gdf_wgs84)


def export_dem_cog(
    dem_path: Path,
    output_cog_path: Path,
    resolution_m: float = 4.0,
    output_crs: str = "EPSG:3857",
    blocksize: int = 256,
) -> Path:
    """Export hydro-enforced DEM to an EPSG:3857 Cloud Optimized GeoTIFF for 3D terrain."""
    output_cog_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_cog_path.with_suffix(".tmp.tif")
    subprocess.run(
        [
            "gdalwarp",
            "-overwrite",
            "-t_srs",
            output_crs,
            "-tr",
            str(resolution_m),
            str(resolution_m),
            "-r",
            "bilinear",
            "-of",
            "COG",
            "-co",
            "COMPRESS=DEFLATE",
            "-co",
            "PREDICTOR=3",
            "-co",
            f"BLOCKSIZE={blocksize}",
            "-co",
            "OVERVIEW_RESAMPLING=BILINEAR",
            str(dem_path),
            str(tmp_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    tmp_path.replace(output_cog_path)
    return output_cog_path


def write_epsg3857_cog(
    masked_depth_m: np.ndarray,
    src_transform: Affine,
    src_crs: Any,
    output_cog_path: Path,
    output_crs: str = "EPSG:3857",
    nodata_value: float = -9999.0,
    blocksize: int = 256,
) -> Path:
    """Reproject masked depth grid to EPSG:3857 and write a compliant Cloud Optimized GeoTIFF."""
    assert_crs_equals(src_crs, "EPSG:26910", "input depth grid")
    assert_crs_equals(output_crs, "EPSG:3857", "output COG CRS")

    output_cog_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmpdir_str:
        tmpdir = Path(tmpdir_str)
        src_tif = tmpdir / "src_26910.tif"
        warped_tif = tmpdir / "warped_3857.tif"
        cog_tmp = tmpdir / "cog_3857.tif"

        profile = {
            "driver": "GTiff",
            "height": masked_depth_m.shape[0],
            "width": masked_depth_m.shape[1],
            "count": 1,
            "dtype": "float32",
            "crs": src_crs,
            "transform": src_transform,
            "nodata": nodata_value,
            "compress": "DEFLATE",
        }
        with rasterio.open(src_tif, "w", **profile) as dst:
            dst.write(masked_depth_m.astype(np.float32, copy=False), 1)

        subprocess.run(
            [
                "gdalwarp",
                "-t_srs",
                output_crs,
                "-r",
                "bilinear",
                "-srcnodata",
                str(nodata_value),
                "-dstnodata",
                str(nodata_value),
                "-ot",
                "Float32",
                "-overwrite",
                str(src_tif),
                str(warped_tif),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )

        subprocess.run(
            [
                "gdal_translate",
                "-of",
                "COG",
                "-co",
                "COMPRESS=DEFLATE",
                "-co",
                "PREDICTOR=3",
                "-co",
                f"BLOCKSIZE={int(blocksize)}",
                "-co",
                "OVERVIEWS=IGNORE_EXISTING",
                str(warped_tif),
                str(cog_tmp),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )

        atomic_tmp = output_cog_path.with_suffix(".tmp.tif")
        shutil.move(str(cog_tmp), str(atomic_tmp))
        atomic_tmp.replace(output_cog_path)

    with rasterio.open(output_cog_path) as verify_ds:
        assert_crs_equals(verify_ds.crs, output_crs, str(output_cog_path))
        if verify_ds.dtypes[0] != "float32":
            raise ValueError(f"Expected float32 COG, got {verify_ds.dtypes[0]}")
        if verify_ds.nodata != nodata_value:
            raise ValueError(f"Expected nodata={nodata_value}, got {verify_ds.nodata}")
        if min(verify_ds.height, verify_ds.width) > int(
            blocksize
        ) and not verify_ds.overviews(1):
            raise RuntimeError(f"COG {output_cog_path} is missing internal overviews")

    return output_cog_path


def extend_wse_outward(
    zsmax_20m: np.ndarray,
    iterations: int = 2,
) -> np.ndarray:
    """Extend finite WSE cells outward into adjacent NaN cells by 1..iterations rings.

    Uses the mean of finite 8-neighbors per ring so that bilinear downscaling onto the
    2 m DEM lets the wet/dry edge follow the 2 m terrain contour instead of 20 m cell edges.
    """
    out = zsmax_20m.astype(np.float32, copy=True)
    if iterations <= 0:
        return out
    kernel = np.ones((3, 3), dtype=np.float32)
    for _ in range(iterations):
        finite = np.isfinite(out)
        if np.all(finite) or not np.any(finite):
            break
        val_sum = ndimage.convolve(
            np.where(finite, out, np.float32(0.0)), kernel, mode="constant", cval=0.0
        )
        cnt = ndimage.convolve(
            finite.astype(np.float32), kernel, mode="constant", cval=0.0
        )
        fill_mask = (~finite) & (cnt > 0.0)
        if not np.any(fill_mask):
            break
        out[fill_mask] = val_sum[fill_mask] / cnt[fill_mask]
    return out


def compute_local_mhhw_grid_m(
    shape: tuple[int, int],
    transform: Affine,
    tide_gauges: Sequence[Mapping[str, Any]] | None,
    default_mhhw_m: float = 1.798,
) -> np.ndarray:
    """Compute spatially interpolated local MHHW (m NAVD88) via IDW over NOAA tide gauges."""
    h, w = shape
    gauges = [
        (float(g["x_epsg26910"]), float(g["y_epsg26910"]), float(g["mhhw_m"]))
        for g in (tide_gauges or [])
        if g.get("x_epsg26910") is not None
        and g.get("y_epsg26910") is not None
        and g.get("mhhw_m") is not None
    ]
    if not gauges:
        return np.full((h, w), np.float32(default_mhhw_m), dtype=np.float32)
    if len(gauges) == 1:
        return np.full((h, w), np.float32(gauges[0][2]), dtype=np.float32)

    # Evaluate on a coarse 64x64 grid then upsample cleanly (MHHW varies over km scales).
    ch, cw = min(h, 64), min(w, 64)
    rows = np.linspace(0, h - 1, ch, dtype=np.float64)
    cols = np.linspace(0, w - 1, cw, dtype=np.float64)
    xs = transform.c + (cols + 0.5) * transform.a
    ys = transform.f + (rows + 0.5) * transform.e
    xx, yy = np.meshgrid(xs, ys)

    num = np.zeros((ch, cw), dtype=np.float64)
    den = np.zeros((ch, cw), dtype=np.float64)
    for gx, gy, gm in gauges:
        d2 = (xx - gx) ** 2 + (yy - gy) ** 2 + 1.0
        wt = 1.0 / d2
        num += wt * gm
        den += wt
    coarse = (num / den).astype(np.float32)

    zoom_y = h / ch
    zoom_x = w / cw
    return ndimage.zoom(coarse, (zoom_y, zoom_x), order=1).astype(np.float32)[:h, :w]


def compute_ocean_below_mhhw_mask(
    dem_m: np.ndarray,
    nodata_value: float,
    local_mhhw_m: np.ndarray | float,
    ocean_seed_zmax_m: float = 0.0,
) -> np.ndarray:
    """Return boolean mask of pixels connected to the open ocean/Bay with DEM < local MHHW.

    NOAA convention: normal sea below MHHW is not flooding. Inland low-lying land not
    hydraulically connected to the ocean below MHHW is NOT masked.
    """
    valid = (dem_m != nodata_value) & np.isfinite(dem_m)
    below_mhhw = (~valid) | (dem_m < local_mhhw_m)
    ocean_seeds = (~valid) | (dem_m < ocean_seed_zmax_m)
    if not np.any(ocean_seeds):
        return np.zeros(dem_m.shape, dtype=bool)
    structure = np.ones((3, 3), dtype=np.int8)
    labels, _ = ndimage.label(below_mhhw, structure=structure)
    seed_labels = np.unique(labels[ocean_seeds])
    seed_labels = seed_labels[seed_labels > 0]
    if seed_labels.size == 0:
        return np.zeros(dem_m.shape, dtype=bool)
    return np.isin(labels, seed_labels)


def filter_disconnected_edge_fragments(
    extended_depth_m: np.ndarray,
    base_depth_m: np.ndarray,
    min_depth_m: float = 0.05,
    nodata_value: float = -9999.0,
) -> tuple[np.ndarray, int]:
    """Keep extended-WSE wet pixels only if 8-connected to originally-wet pixels.

    Prevents outward WSE extension from wetting disconnected pockets behind seawalls or dunes,
    and eliminates isolated subgrid sawtooth fragments along the 20 m active-cell edge.
    """
    nd = np.float32(nodata_value)
    ext_wet = (
        np.isfinite(extended_depth_m)
        & (extended_depth_m != nd)
        & (extended_depth_m >= min_depth_m)
    )
    base_wet = (
        np.isfinite(base_depth_m) & (base_depth_m != nd) & (base_depth_m >= min_depth_m)
    )
    if not np.any(ext_wet):
        return extended_depth_m, 0

    structure = np.ones((3, 3), dtype=np.int8)
    labels, _ = ndimage.label(ext_wet, structure=structure)
    connected_labels = np.unique(labels[ext_wet & base_wet])
    connected_labels = connected_labels[connected_labels > 0]
    keep = (
        np.isin(labels, connected_labels)
        if connected_labels.size > 0
        else np.zeros_like(ext_wet)
    )
    dropped = ext_wet & (~keep)
    n_dropped = int(np.sum(dropped))
    if n_dropped == 0:
        return extended_depth_m, 0
    out = extended_depth_m.astype(np.float32, copy=True)
    out[dropped] = np.float32(0.0)
    return out, n_dropped


def build_osm_water_wetland_mask(
    osm_pbf_path: Path,
    target_shape: tuple[int, int],
    target_transform: Affine,
    project_crs: str,
    bbox_epsg26910: Sequence[float],
) -> np.ndarray:
    """Rasterize OSM water/wetland polygons (natural=water|wetland, water=*, landuse=reservoir)."""
    if not osm_pbf_path.exists():
        return np.zeros(target_shape, dtype=bool)
    if osm_pbf_path.suffix.lower() == ".pbf":
        gdf = gpd.read_file(osm_pbf_path, layer="multipolygons")
    else:
        gdf = gpd.read_file(osm_pbf_path)
    if gdf.empty:
        return np.zeros(target_shape, dtype=bool)

    nat = (
        gdf["natural"].fillna("").astype(str).str.strip().str.lower()
        if "natural" in gdf.columns
        else None
    )
    lu = (
        gdf["landuse"].fillna("").astype(str).str.strip().str.lower()
        if "landuse" in gdf.columns
        else None
    )
    ot = (
        gdf["other_tags"].fillna("").astype(str).str.lower()
        if "other_tags" in gdf.columns
        else None
    )
    is_water = np.zeros(len(gdf), dtype=bool)
    if nat is not None:
        is_water |= nat.isin({"water", "wetland"}).to_numpy(dtype=bool)
    if lu is not None:
        is_water |= (lu == "reservoir").to_numpy(dtype=bool)
    if ot is not None:
        is_water |= ot.str.contains(
            '"water"=>|"natural"=>"wetland"|"landuse"=>"reservoir"', regex=True
        ).to_numpy(dtype=bool)
    water_gdf = gdf[is_water].to_crs(project_crs)
    study_poly = box(*(float(v) for v in bbox_epsg26910))
    water_gdf = water_gdf[water_gdf.intersects(study_poly)]
    shapes_list = [
        (geom, 1)
        for geom in water_gdf.geometry
        if geom is not None and not geom.is_empty
    ]
    if not shapes_list:
        return np.zeros(target_shape, dtype=bool)
    return rasterize(
        shapes_list,
        out_shape=target_shape,
        transform=target_transform,
        all_touched=True,
        fill=0,
        dtype=np.uint8,
    ).astype(bool)


def _load_or_downscale_depth_m(
    cfg: Mapping[str, Any],
    scenario_id: str,
    project_crs: str,
) -> tuple[np.ndarray, Affine]:
    project = cfg["project"]
    domain = cfg["domain"]
    tprep = cfg["terrain_prep"]
    val_cfg = cfg["validation"]
    export_cfg = cfg.get("export", {})
    wse_extend_cells = int(export_cfg.get("wse_extend_cells", 0))
    min_depth_m = float(export_cfg.get("min_depth_m", 0.05))

    map_nc_path = Path(cfg["paths"]["runs_dir"]) / scenario_id / "sfincs_map.nc"
    downscaled_path = Path(val_cfg["downscaled_depth_file"])

    # When wse_extend_cells > 0 and sfincs_map.nc is present, downscale from zsmax with
    # outward WSE extension + 2 m connectivity check so shoreline follows the 2 m terrain.
    if not map_nc_path.exists():
        if (
            scenario_id == str(project["baseline_scenario"])
            and downscaled_path.exists()
        ):
            with rasterio.open(downscaled_path) as ds:
                assert_crs_equals(ds.crs, project_crs, str(downscaled_path))
                return ds.read(1).astype(np.float32), ds.transform
        raise FileNotFoundError(
            f"Neither {downscaled_path} nor {map_nc_path} exists for scenario '{scenario_id}'."
        )

    hydro_dem_path = Path(tprep["hydro_dem_file"])
    with rasterio.open(hydro_dem_path) as dem_ds:
        assert_crs_equals(dem_ds.crs, project_crs, str(hydro_dem_path))
        dem_m = dem_ds.read(1).astype(np.float32)
        dst_transform = dem_ds.transform
        dem_nodata = float(dem_ds.nodata if dem_ds.nodata is not None else -9999.0)

    with xr.open_dataset(map_nc_path) as ds:
        zsmax_da = ds["zsmax"]
        if "timemax" in zsmax_da.dims:
            zsmax_da = zsmax_da.isel(timemax=-1)
        zsmax_south_up = zsmax_da.values.astype(np.float32)

    bbox_utm = domain["bbox_epsg26910"]
    grid_res_m = float(domain["grid_resolution_m"])
    src_transform = from_origin(
        float(bbox_utm[0]), float(bbox_utm[3]), grid_res_m, grid_res_m
    )

    val_mod = _load_pipeline_module("03_validate_sf.py", "phase3_validate_sf")
    base_depth_m = val_mod.downscale_zsmax_to_depth_m(
        zsmax_south_up=zsmax_south_up,
        src_transform=src_transform,
        src_crs=project_crs,
        dem_m=dem_m,
        dst_transform=dst_transform,
        dst_crs=project_crs,
        dem_nodata=dem_nodata,
    )
    if wse_extend_cells <= 0:
        return base_depth_m, dst_transform

    zsmax_ext = extend_wse_outward(zsmax_south_up, iterations=wse_extend_cells)
    ext_depth_m = val_mod.downscale_zsmax_to_depth_m(
        zsmax_south_up=zsmax_ext,
        src_transform=src_transform,
        src_crs=project_crs,
        dem_m=dem_m,
        dst_transform=dst_transform,
        dst_crs=project_crs,
        dem_nodata=dem_nodata,
    )
    filtered_depth_m, _n_dropped = filter_disconnected_edge_fragments(
        extended_depth_m=ext_depth_m,
        base_depth_m=base_depth_m,
        min_depth_m=min_depth_m,
        nodata_value=dem_nodata,
    )
    return filtered_depth_m, dst_transform


def _build_land_mask(
    cfg: Mapping[str, Any],
    project_crs: str,
) -> np.ndarray | None:
    export_cfg = cfg["export"]
    if not bool(export_cfg.get("mask_open_water", True)):
        return None

    domain = cfg["domain"]
    tprep = cfg["terrain_prep"]
    val_cfg = cfg["validation"]
    hydro_dem_path = Path(tprep["hydro_dem_file"])
    with rasterio.open(hydro_dem_path) as dem_ds:
        assert_crs_equals(dem_ds.crs, project_crs, str(hydro_dem_path))
        dem_m = dem_ds.read(1).astype(np.float32)
        dst_transform = dem_ds.transform
        dem_nodata = float(dem_ds.nodata if dem_ds.nodata is not None else -9999.0)

    min_land_elev_m = float(val_cfg.get("min_land_elevation_m", 0.5))
    valid_dem = (dem_m != dem_nodata) & np.isfinite(dem_m)

    # 1. Ocean-connected normal sea below local MHHW (NOAA convention: not flooding in any mode).
    local_mhhw = compute_local_mhhw_grid_m(
        shape=dem_m.shape,
        transform=dst_transform,
        tide_gauges=cfg.get("project", {}).get("tide_gauges"),
    )
    ocean_below_mhhw = compute_ocean_below_mhhw_mask(
        dem_m=dem_m,
        nodata_value=dem_nodata,
        local_mhhw_m=local_mhhw,
    )

    # 2. OSM water/wetland mask (Crissy Marsh, Quartermaster Reach, Mountain Lake, Lake Merced,
    # Spreckels, Chain of Lakes, Laguna Honda, Yosemite Slough, Heron's Head, Botanical Garden).
    osm_pbf_raw = export_cfg.get("osm_water_pbf_source") or domain.get(
        "osm_water_wetlands_source"
    )
    if osm_pbf_raw and Path(osm_pbf_raw).exists():
        osm_water = build_osm_water_wetland_mask(
            osm_pbf_path=Path(osm_pbf_raw),
            target_shape=dem_m.shape,
            target_transform=dst_transform,
            project_crs=project_crs,
            bbox_epsg26910=domain["bbox_epsg26910"],
        )
    else:
        osm_water = np.zeros(dem_m.shape, dtype=bool)

    # 3. Inland NLCD 11 open water (excluded within 60 m of ocean_below_mhhw so 30 m NLCD
    # coastal stair-steps do not override the crisp 2 m DEM shoreline).
    inland_nlcd_water = np.zeros(dem_m.shape, dtype=bool)
    nlcd_src_raw = domain.get("nlcd_landcover_source")
    if nlcd_src_raw and Path(nlcd_src_raw).exists():
        nlcd_arr = np.zeros(dem_m.shape, dtype=np.uint8)
        with rasterio.open(Path(nlcd_src_raw)) as nlcd_ds:
            reproject(
                source=nlcd_ds.read(1),
                destination=nlcd_arr,
                src_transform=nlcd_ds.transform,
                src_crs=nlcd_ds.crs,
                dst_transform=dst_transform,
                dst_crs=project_crs,
                resampling=Resampling.nearest,
            )
        near_coast = ndimage.binary_dilation(ocean_below_mhhw, iterations=30)
        inland_nlcd_water = (nlcd_arr == 11) & (~near_coast)

    # 1-pixel (2 m) safety guard on ocean_below_mhhw prevents gdalwarp bilinear resampling
    # from bleeding a single wet pixel below local MHHW in EPSG:3857 COGs.
    ocean_below_mhhw_guard = ndimage.binary_dilation(ocean_below_mhhw, iterations=1)
    display_water = (
        ocean_below_mhhw_guard
        | osm_water
        | inland_nlcd_water
        | (dem_m < min_land_elev_m)
    )
    land_mask = valid_dem & (~display_water)

    # Save derived display water/wetland mask as a candidate product for sf_v2 (display only).
    mask_out_raw = export_cfg.get("display_water_mask_file")
    if mask_out_raw:
        mask_out_path = Path(mask_out_raw)
        mask_out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = mask_out_path.with_suffix(".tmp.tif")
        profile = {
            "driver": "GTiff",
            "height": dem_m.shape[0],
            "width": dem_m.shape[1],
            "count": 1,
            "dtype": "uint8",
            "crs": project_crs,
            "transform": dst_transform,
            "nodata": 255,
            "compress": "DEFLATE",
            "tiled": True,
            "blockxsize": 256,
            "blockysize": 256,
        }
        with rasterio.open(tmp_path, "w", **profile) as dst:
            dst.write(display_water.astype(np.uint8), 1)
        tmp_path.replace(mask_out_path)

    return land_mask


def _export_masked_cog(
    depth_grid: np.ndarray,
    src_transform: Affine,
    project_crs: str,
    output_crs: str,
    cog_path: Path,
    land_mask: np.ndarray | None,
    min_depth_m: float,
    nodata_value: float,
    blocksize: int,
) -> dict[str, float]:
    masked = mask_dry_cells(
        depth_m=depth_grid,
        min_depth_m=min_depth_m,
        nodata_value=nodata_value,
        land_mask=land_mask,
    )
    stats = compute_raster_summary_stats(
        masked_depth_m=masked,
        transform=src_transform,
        nodata_value=nodata_value,
        crs=project_crs,
    )
    write_epsg3857_cog(
        masked_depth_m=masked,
        src_transform=src_transform,
        src_crs=project_crs,
        output_cog_path=cog_path,
        output_crs=output_crs,
        nodata_value=nodata_value,
        blocksize=blocksize,
    )
    wet_cells = int(np.sum(masked != np.float32(nodata_value)))
    print(
        f"[04_export_cog] Wrote COG ({wet_cells} wet cells >= {min_depth_m} m, "
        f"area={stats['wet_area_km2']:.4f} km^2, max={stats['max_depth_m']:.3f} m) -> {cog_path}"
    )
    return stats


def export_cog(
    config_path: Path,
    scenario_id: str | None = None,
    export_all: bool = False,
) -> Path:
    """Mask dry cells, reproject to EPSG:3857 COGs, and write GeoJSON overlays + manifest."""
    with config_path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    project = cfg["project"]
    export_cfg = cfg["export"]

    project_crs = str(project["crs"])
    output_crs = str(project["output_crs"])
    assert_crs_equals(project_crs, "EPSG:26910", "config.project.crs")
    assert_crs_equals(output_crs, "EPSG:3857", "config.project.output_crs")

    build_mod = _load_pipeline_module("02_build_sfincs.py", "phase2_build_sfincs")
    target_scenarios = build_mod.resolve_scenarios(
        cfg, scenario_id=scenario_id, run_all=export_all
    )
    target_ids = {str(sc["id"]) for sc in target_scenarios}

    land_mask = _build_land_mask(cfg, project_crs)
    min_depth_m = float(export_cfg.get("min_depth_m", 0.05))
    nodata_value = float(export_cfg.get("nodata_value", -9999.0))
    blocksize = int(export_cfg.get("cog_blocksize", 256))
    web_out_dir = Path(cfg["paths"]["web_output_dir"])
    slr_increments = cfg.get("slr_increments", {})

    depth_cache: dict[str, tuple[np.ndarray, Affine]] = {}
    stats_by_cog: dict[str, dict[str, float]] = {}
    baseline_by_key: dict[tuple[str, str | None, str | None], np.ndarray] = {}
    rain_only_by_rain: dict[str, np.ndarray] = {}
    coast_only_by_slr: dict[str, np.ndarray] = {}
    first_cog_path: Path | None = None

    for sc in target_scenarios:
        sc_id = str(sc["id"])
        mode = resolve_scenario_mode(sc)
        rain_key = str(sc["rain"]) if sc.get("rain") is not None else None
        slr_key = str(sc["slr"]) if sc.get("slr") is not None else None
        slr_cfg = slr_increments[slr_key] if slr_key is not None else None
        coastal_tier = resolve_coastal_tier(sc, slr_cfg)

        depth_m, src_transform = _load_or_downscale_depth_m(cfg, sc_id, project_crs)
        if export_all:
            depth_cache[sc_id] = (depth_m, src_transform)

        if (
            mode in {"compound", "coast"}
            and slr_cfg is not None
            and math.isclose(float(slr_cfg["slr_ft"]), 0.0)
        ):
            baseline_by_key[(mode, rain_key, coastal_tier)] = depth_m

        if mode == "rain" and rain_key is not None:
            rain_only_by_rain[rain_key] = depth_m
        elif mode == "coast" and slr_key is not None:
            coast_only_by_slr[slr_key] = depth_m

        cog_path = web_out_dir / f"{sc_id}_depth_3857.tif"
        stats_by_cog[cog_path.name] = _export_masked_cog(
            depth_grid=depth_m,
            src_transform=src_transform,
            project_crs=project_crs,
            output_crs=output_crs,
            cog_path=cog_path,
            land_mask=land_mask,
            min_depth_m=min_depth_m,
            nodata_value=nodata_value,
            blocksize=blocksize,
        )
        if first_cog_path is None:
            first_cog_path = cog_path

    exported_deltas: set[str] = set()
    exported_synergies: set[str] = set()
    if export_all:
        # 1. SLR Delta COGs (Compound and Coast-Only with slr_ft > 0)
        for sc in target_scenarios:
            sc_id = str(sc["id"])
            mode = resolve_scenario_mode(sc)
            if mode not in {"compound", "coast"}:
                continue
            rain_key = str(sc["rain"]) if sc.get("rain") is not None else None
            slr_key = str(sc["slr"]) if sc.get("slr") is not None else None
            if slr_key is None:
                continue
            slr_cfg = slr_increments[slr_key]
            coastal_tier = resolve_coastal_tier(sc, slr_cfg)
            base_key = (mode, rain_key, coastal_tier)
            if float(slr_cfg["slr_ft"]) <= 0.0 or base_key not in baseline_by_key:
                continue
            depth_m, src_transform = depth_cache[sc_id]
            delta_m = compute_slr_delta_m(
                depth_slr_m=depth_m,
                depth_baseline_m=baseline_by_key[base_key],
                nodata_value=nodata_value,
            )
            delta_cog_path = web_out_dir / f"{sc_id}_delta_3857.tif"
            stats_by_cog[delta_cog_path.name] = _export_masked_cog(
                depth_grid=delta_m,
                src_transform=src_transform,
                project_crs=project_crs,
                output_crs=output_crs,
                cog_path=delta_cog_path,
                land_mask=land_mask,
                min_depth_m=min_depth_m,
                nodata_value=nodata_value,
                blocksize=blocksize,
            )
            exported_deltas.add(sc_id)

        # 2. Compound Interaction Synergy COGs (where matching rain-only & coast-only exist)
        for sc in target_scenarios:
            sc_id = str(sc["id"])
            if resolve_scenario_mode(sc) != "compound":
                continue
            rain_key = str(sc["rain"]) if sc.get("rain") is not None else None
            slr_key = str(sc["slr"]) if sc.get("slr") is not None else None
            if (
                rain_key is None
                or slr_key is None
                or rain_key not in rain_only_by_rain
                or slr_key not in coast_only_by_slr
            ):
                continue
            depth_m, src_transform = depth_cache[sc_id]
            synergy_m = compute_compound_synergy_m(
                depth_compound_m=depth_m,
                depth_rain_m=rain_only_by_rain[rain_key],
                depth_coast_m=coast_only_by_slr[slr_key],
                nodata_value=nodata_value,
            )
            synergy_cog_path = web_out_dir / f"{sc_id}_synergy_3857.tif"
            stats_by_cog[synergy_cog_path.name] = _export_masked_cog(
                depth_grid=synergy_m,
                src_transform=src_transform,
                project_crs=project_crs,
                output_crs=output_crs,
                cog_path=synergy_cog_path,
                land_mask=land_mask,
                min_depth_m=min_depth_m,
                nodata_value=nodata_value,
                blocksize=blocksize,
            )
            exported_synergies.add(sc_id)

    _export_overlays_and_manifest(
        cfg=cfg,
        project_crs=project_crs,
        target_ids=target_ids,
        exported_deltas=exported_deltas,
        exported_synergies=exported_synergies,
        stats_by_cog=stats_by_cog,
    )
    assert first_cog_path is not None
    return first_cog_path


def _export_overlays_and_manifest(
    cfg: Mapping[str, Any],
    project_crs: str,
    target_ids: set[str] | None = None,
    exported_deltas: set[str] | None = None,
    exported_synergies: set[str] | None = None,
    stats_by_cog: Mapping[str, Mapping[str, float]] | None = None,
) -> Path:
    """Export validation GeoJSON overlays and manifest.json from config & existing COGs."""
    domain = cfg["domain"]
    export_cfg = cfg["export"]
    val_cfg = cfg.get("validation", {})
    web_out_dir = Path(cfg["paths"]["web_output_dir"])
    manifest_version = str(export_cfg.get("manifest_version", "0.1")).strip()
    url_prefix = resolve_asset_url_prefix(
        str(export_cfg.get("web_data_url_prefix", "/data")),
        manifest_version,
    )
    web_subpath = str(export_cfg.get("web_data_subpath") or "").strip("/")
    if web_subpath:
        url_prefix = f"{url_prefix}/{web_subpath}"
    holdout_storms = {str(s) for s in export_cfg.get("holdout_storms", [])}

    overlays: dict[str, Any] = {}

    geojson_path = Path(export_cfg["benchmark_geojson_file"])
    val_ref = Path(domain["validation_reference"])
    if val_ref.exists():
        export_benchmark_geojson(
            validation_ref_path=val_ref,
            bbox_utm=domain["bbox_epsg26910"],
            project_crs=project_crs,
            output_path=geojson_path,
            simplify_tolerance_m=float(
                export_cfg.get("benchmark_simplify_tolerance_m", 1.0)
            ),
        )
        print(
            f"[04_export_cog] Wrote benchmark GeoJSON ({geojson_path.stat().st_size / 1024:.1f} KB) "
            f"-> {geojson_path}"
        )
    if geojson_path.exists():
        val_provider = str(domain.get("validation_reference_provider") or "").lower()
        tier_b_label = (
            "FEMA NFHL 100-Yr SFHA"
            if val_provider == "fema_nfhl"
            else "SFPUC 100-Yr Flood Risk"
        )
        overlays["tier_b_benchmark"] = {
            "url": f"{url_prefix}/{geojson_path.name}",
            "label": tier_b_label,
        }

    tier_c_by_storm: dict[str, dict[str, Any]] = {}
    tier_d_by_storm: dict[str, dict[str, Any]] = {}
    region_id_str = str(cfg["project"].get("region_id", "region"))
    region_prefix = "sf" if region_id_str.startswith("sf_") else region_id_str

    valid_land_mask: np.ndarray | None = None
    land_transform: Affine | None = None
    hydro_dem_for_mask = cfg.get("terrain_prep", {}).get("hydro_dem_file")
    if hydro_dem_for_mask and Path(hydro_dem_for_mask).exists():
        val_mod = _load_validate_module()
        nlcd_raw = domain.get("nlcd_landcover_source")
        valid_land_mask, land_transform = val_mod.load_land_valid_mask(
            hydro_dem_path=Path(hydro_dem_for_mask),
            project_crs=project_crs,
            min_land_elevation_m=float(val_cfg.get("min_land_elevation_m", 0.5)),
            nlcd_landcover_path=Path(nlcd_raw) if nlcd_raw else None,
            exclude_open_water=bool(val_cfg.get("exclude_open_water", True)),
        )

    for ev in val_cfg.get("hindcast_ensemble", []):
        storm_id = str(ev.get("id", ""))
        if not storm_id or storm_id in holdout_storms:
            continue
        storm_date = storm_id.removeprefix("ar_")

        ref_311 = ev.get("validation_311_reference")
        if ref_311 and Path(ref_311).exists():
            out_311 = web_out_dir / f"{region_prefix}_311_{storm_date}_floods.geojson"
            _, count_311 = _write_point_overlay_geojson(
                source_path=Path(ref_311),
                bbox_utm=domain["bbox_epsg26910"],
                project_crs=project_crs,
                output_path=out_311,
                keep_columns=TIER_D_KEEP_COLUMNS,
                storm_id=storm_id,
                valid_land_mask=valid_land_mask,
                land_transform=land_transform,
            )
            tier_d_by_storm[storm_id] = {
                "url": f"{url_prefix}/{out_311.name}",
                "count": count_311,
            }
            print(
                f"[04_export_cog] Wrote 311 GeoJSON ({count_311} pts, {out_311.stat().st_size / 1024:.1f} KB) -> {out_311}"
            )

        ref_tier_c = ev.get("road_closures_file")
        if ref_tier_c and Path(ref_tier_c).exists():
            out_tier_c = (
                web_out_dir / f"{region_prefix}_tier_c_{storm_date}_closures.geojson"
            )
            _, count_c = export_tier_c_geojson(
                source_path=Path(ref_tier_c),
                bbox_utm=domain["bbox_epsg26910"],
                project_crs=project_crs,
                output_path=out_tier_c,
                storm_id=storm_id,
                valid_land_mask=valid_land_mask,
                land_transform=land_transform,
            )
            tier_c_by_storm[storm_id] = {
                "url": f"{url_prefix}/{out_tier_c.name}",
                "count": count_c,
            }
            print(
                f"[04_export_cog] Wrote Tier C GeoJSON ({count_c} pts, {out_tier_c.stat().st_size / 1024:.1f} KB) -> {out_tier_c}"
            )

    if not tier_d_by_storm:
        ref_311_raw = domain.get("validation_311_reference")
        out_311_raw = export_cfg.get("floods_311_geojson_file")
        if ref_311_raw and out_311_raw and Path(ref_311_raw).exists():
            out_311_path = export_311_geojson(
                source_path=Path(ref_311_raw),
                bbox_utm=domain["bbox_epsg26910"],
                project_crs=project_crs,
                output_path=Path(out_311_raw),
                valid_land_mask=valid_land_mask,
                land_transform=land_transform,
            )
            print(
                f"[04_export_cog] Wrote 311 flood GeoJSON ({out_311_path.stat().st_size / 1024:.1f} KB) "
                f"-> {out_311_path}"
            )

    if tier_c_by_storm:
        overlays["tier_c_by_storm"] = tier_c_by_storm
    if tier_d_by_storm:
        overlays["tier_d_by_storm"] = tier_d_by_storm

    ens_path_raw = export_cfg.get("tier_a_scores_file") or val_cfg.get(
        "ensemble_metrics_file"
    )
    tier_a_out_raw = export_cfg.get("tier_a_gauges_geojson_file")
    tide_gauges_cfg = cfg["project"].get("tide_gauges", [])
    stream_gauges_cfg = cfg["project"].get("stream_gauges", [])
    if (
        ens_path_raw
        and tier_a_out_raw
        and Path(ens_path_raw).exists()
        and (tide_gauges_cfg or stream_gauges_cfg)
    ):
        tier_a_path, count_a = export_tier_a_gauges_geojson(
            ensemble_metrics_path=Path(ens_path_raw),
            tide_gauges_cfg=tide_gauges_cfg,
            project_crs=project_crs,
            output_path=Path(tier_a_out_raw),
            exclude_storms=sorted(holdout_storms),
            stream_gauges_cfg=stream_gauges_cfg,
        )
        tier_a_label = (
            "USGS Stream & NOAA Tide Gauges (NAVD88)"
            if stream_gauges_cfg
            else "NOAA Tide Gauges (NAVD88)"
        )
        overlays["tier_a_gauges"] = {
            "url": f"{url_prefix}/{tier_a_path.name}",
            "label": tier_a_label,
            "count": count_a,
        }
        print(
            f"[04_export_cog] Wrote Tier A gauges GeoJSON ({count_a} pins) -> {tier_a_path}"
        )

    nfip_raw = val_cfg.get("sources", {}).get("nfip_claims_file")
    tier_e_out_raw = export_cfg.get("tier_e_nfip_geojson_file")
    if nfip_raw and tier_e_out_raw and Path(nfip_raw).exists():
        tier_e_path, count_e = export_tier_e_nfip_geojson(
            nfip_gpkg_path=Path(nfip_raw),
            project_crs=project_crs,
            output_path=Path(tier_e_out_raw),
        )
        overlays["tier_e_nfip"] = {
            "url": f"{url_prefix}/{tier_e_path.name}",
            "label": "FEMA NFIP Claims (Census Tracts)",
            "count": count_e,
        }
        print(
            f"[04_export_cog] Wrote Tier E NFIP GeoJSON ({count_e} tracts) -> {tier_e_path}"
        )

    hydro_dem_raw = cfg.get("terrain_prep", {}).get("hydro_dem_file") or cfg.get(
        "outputs", {}
    ).get("hydro_dem_file")
    topo_out_raw = export_cfg.get("topo_contours_geojson_file")
    if hydro_dem_raw and topo_out_raw and Path(hydro_dem_raw).exists():
        topo_path, count_topo = export_topo_contours_geojson(
            dem_path=Path(hydro_dem_raw),
            project_crs=project_crs,
            output_path=Path(topo_out_raw),
        )
        overlays["topo_contours"] = {
            "url": f"{url_prefix}/{topo_path.name}",
            "label": "10 m Topographic Contours (NAVD88)",
            "count": count_topo,
        }
        print(
            f"[04_export_cog] Wrote topo contours GeoJSON ({count_topo} lines) -> {topo_path}"
        )

    dem_cog_raw = export_cfg.get("dem_cog_file")
    # Use the uncarved bare-earth topobathy DEM for viewer 3D terrain & elevation readouts
    # so tunnel roofs and bridge approaches render cleanly without carving scars or building bumps.
    display_dem_raw = domain.get("dem_source")
    dem_for_viewer = (
        Path(display_dem_raw)
        if display_dem_raw and Path(display_dem_raw).exists()
        else (
            Path(hydro_dem_raw)
            if hydro_dem_raw and Path(hydro_dem_raw).exists()
            else None
        )
    )
    if dem_for_viewer is not None and dem_cog_raw:
        dem_cog_path = export_dem_cog(
            dem_path=dem_for_viewer,
            output_cog_path=Path(dem_cog_raw),
            blocksize=int(export_cfg.get("cog_blocksize", 256)),
        )
        overlays["dem_cog"] = {
            "url": f"{url_prefix}/{dem_cog_path.name}",
            "label": "Bare-Earth LiDAR DEM (NAVD88)",
        }
        print(
            f"[04_export_cog] Wrote uncarved LiDAR DEM COG ({dem_for_viewer.name}) -> {dem_cog_path}"
        )

    active_target_ids = target_ids or set()
    active_deltas = exported_deltas or set()
    active_synergies = exported_synergies or set()
    cached_stats = stats_by_cog or {}
    rain_events = cfg.get("rain_events", {})
    slr_increments = cfg.get("slr_increments", {})

    def _get_stats(cog_name: str) -> tuple[float | None, float | None]:
        st = cached_stats.get(cog_name)
        if st is None:
            st = _try_read_cog_summary_stats(web_out_dir / cog_name)
        if st is None:
            return None, None
        return float(st["wet_area_km2"]), float(st["max_depth_m"])

    entries: list[dict[str, Any]] = []
    metric_specs: tuple[tuple[str, set[str]], ...] = (
        ("depth", active_target_ids),
        ("delta", active_deltas),
        ("synergy", active_synergies),
    )
    for metric, active_set in metric_specs:
        for sc in cfg.get("scenarios", []):
            sc_id = str(sc["id"])
            rain_key = str(sc["rain"]) if sc.get("rain") is not None else None
            slr_key = str(sc["slr"]) if sc.get("slr") is not None else None
            rain_cfg = rain_events[rain_key] if rain_key is not None else None
            slr_cfg = slr_increments[slr_key] if slr_key is not None else None

            storm_key = _resolve_scenario_storm_key(sc, slr_cfg)
            if storm_key is not None and storm_key in holdout_storms:
                continue

            cog_filename = f"{sc_id}_{metric}_3857.tif"
            if sc_id not in active_set and not (web_out_dir / cog_filename).exists():
                continue

            ar_label: str | None = None
            if (
                resolve_scenario_mode(sc) == "coast"
                and resolve_coastal_tier(sc, slr_cfg) == "observed"
                and storm_key is not None
            ):
                matched_rain = rain_events.get(f"rain_{storm_key}")
                if isinstance(matched_rain, Mapping) and matched_rain.get("label"):
                    ar_label = str(matched_rain["label"])

            wet_area_km2, max_depth_m = _get_stats(cog_filename)
            entries.append(
                build_manifest_entry(
                    scenario_cfg=sc,
                    rain_cfg=rain_cfg,
                    slr_cfg=slr_cfg,
                    cog_filename=cog_filename,
                    metric=metric,
                    url_prefix=url_prefix,
                    wet_area_km2=wet_area_km2,
                    max_depth_m=max_depth_m,
                    ar_label=ar_label,
                )
            )

    sfincs_cfg = cfg.get("sfincs_model", {})
    manifest = build_manifest(
        entries,
        version=manifest_version,
        drainage_tier=str(sfincs_cfg.get("drainage_tier", "tier0")),
        rain_source=str(sfincs_cfg.get("rain_source"))
        if sfincs_cfg.get("rain_source")
        else None,
        overlays=overlays or None,
        license=export_cfg.get("license", DEFAULT_MANIFEST_LICENSE),
        attribution=export_cfg.get("attribution", DEFAULT_MANIFEST_ATTRIBUTION),
    )
    manifest_path = Path(export_cfg["manifest_file"])
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print(
        f"[04_export_cog] Wrote manifest ({len(entries)} scenario(s)) -> {manifest_path}"
    )
    return manifest_path


def build_regions_index(
    region_configs: Sequence[Path],
    *,
    version: str = "v0.8.0",
) -> dict[str, Any]:
    """Build top-level v0.8+ multi-region regions.json index from region YAML configs."""
    regions: list[dict[str, Any]] = []
    all_w: list[float] = []
    all_s: list[float] = []
    all_e: list[float] = []
    all_n: list[float] = []

    for cfg_path in region_configs:
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        project = cfg["project"]
        domain = cfg["domain"]
        export_cfg = cfg["export"]
        region_id = str(project.get("region_id") or project["name"])
        label = str(
            project.get("label")
            or ("San Francisco" if region_id == "sf_citywide" else region_id)
        )
        proj_crs = str(project["crs"])
        bbox_utm = [float(v) for v in domain["bbox_epsg26910"]]
        t_wgs = Transformer.from_crs(proj_crs, "EPSG:4326", always_xy=True)
        w, s, e, n = t_wgs.transform_bounds(*bbox_utm, densify_pts=21)
        bounds = [round(w, 5), round(s, 5), round(e, 5), round(n, 5)]
        center = [round(0.5 * (w + e), 5), round(0.5 * (s + n), 5)]
        all_w.append(w)
        all_s.append(s)
        all_e.append(e)
        all_n.append(n)

        mode_order = ("rain", "compound", "coast")
        present_modes = {resolve_scenario_mode(sc) for sc in cfg.get("scenarios", [])}
        modes = [m for m in mode_order if m in present_modes]

        reg_ver = str(export_cfg.get("manifest_version", version)).strip()
        prefix = resolve_asset_url_prefix(
            str(export_cfg.get("web_data_url_prefix", "/data")), reg_ver
        )
        subpath = str(export_cfg.get("web_data_subpath") or "").strip("/")
        manifest_url = (
            f"{prefix}/{subpath}/manifest.json"
            if subpath
            else f"{prefix}/manifest.json"
        )

        default_zoom = 12.2 if region_id == "sf_citywide" else 12.8
        regions.append(
            {
                "id": region_id,
                "label": label,
                "bounds": bounds,
                "center": center,
                "zoom": float(export_cfg.get("default_zoom", default_zoom)),
                "modes": modes,
                "manifest_url": manifest_url,
            }
        )

    if all_w:
        bay_center = [
            round(0.5 * (min(all_w) + max(all_e)), 5),
            round(0.5 * (min(all_s) + max(all_n)), 5),
        ]
    else:
        bay_center = [-122.28, 37.62]

    return {
        "version": version,
        "default_camera": {
            "center": bay_center,
            "zoom": 9.8,
        },
        "regions": regions,
    }


def export_overlays_only(config_path: Path) -> Path:
    """Export lightweight validation GeoJSON overlays and manifest.json without re-running COGs."""
    with config_path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    project_crs = str(cfg["project"]["crs"])
    assert_crs_equals(project_crs, "EPSG:26910", "config.project.crs")
    return _export_overlays_and_manifest(cfg, project_crs=project_crs)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export SFINCS outputs to EPSG:3857 COGs."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/sf_benchmark.yml"),
        help="Path to scenario configuration YAML.",
    )
    parser.add_argument(
        "--scenario",
        type=str,
        default=None,
        help="Optional single scenario ID to export (defaults to project.baseline_scenario).",
    )
    parser.add_argument(
        "--all-scenarios",
        action="store_true",
        help="Export all depth COGs, derived SLR delta COGs, and GeoJSON overlays.",
    )
    parser.add_argument(
        "--overlays-only",
        action="store_true",
        help="Export validation GeoJSON overlays and manifest.json from existing COGs without re-exporting rasters.",
    )
    parser.add_argument(
        "--write-regions-index",
        action="store_true",
        help="Write top-level multi-region regions.json index from --region-configs.",
    )
    parser.add_argument(
        "--region-configs",
        type=Path,
        nargs="+",
        default=[Path("configs/sf_citywide.yml"), Path("configs/sfc_epa.yml")],
        help="Region config YAML paths to include in regions.json.",
    )
    parser.add_argument(
        "--regions-output",
        type=Path,
        default=Path("data/web_outputs/regions.json"),
        help="Output path for top-level regions.json.",
    )
    parser.add_argument(
        "--regions-version",
        type=str,
        default="v0.8.0",
        help="Top-level version tag written to regions.json.",
    )
    args = parser.parse_args()
    if args.write_regions_index:
        payload = build_regions_index(args.region_configs, version=args.regions_version)
        args.regions_output.parent.mkdir(parents=True, exist_ok=True)
        args.regions_output.write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )
        print(
            f"[04_export_cog] Wrote multi-region index ({len(payload['regions'])} regions) -> {args.regions_output}"
        )
    elif args.overlays_only:
        export_overlays_only(args.config)
    else:
        export_cog(args.config, args.scenario, export_all=args.all_scenarios)


if __name__ == "__main__":
    main()
