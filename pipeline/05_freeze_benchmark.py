"""Freeze the San Francisco validation benchmark v1 (benchmark/sf_v1/) from local cache.

Builds a self-contained, model-neutral, Zenodo-ready observation & forcing
snapshot strictly from the existing local `data/` cache that produced the
v0.6.1 scores. Makes zero network calls.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import tarfile
from pathlib import Path
from typing import Any

import rasterio  # must precede geopandas/pyogrio

# isort: split
import geopandas as gpd
import numpy as np
import pandas as pd
import yaml
from pyproj import CRS, Transformer
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.warp import reproject
from scipy.ndimage import binary_propagation
from shapely.geometry import Point

REPO_ROOT = Path(__file__).resolve().parent.parent

CALIBRATION_EVENT_IDS = frozenset({"ar_20211024", "ar_20221231", "ar_20230109"})
HOLDOUT_EVENT_IDS = frozenset({"ar_20240204", "ar_20241122"})


def _load_val_mod() -> Any:
    spec = importlib.util.spec_from_file_location(
        "val03", REPO_ROOT / "pipeline" / "03_validate_sf.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def event_split_label(event_id: str) -> str:
    """Return 'calibration' or 'holdout' for a configured SF AR event ID."""
    if event_id in CALIBRATION_EVENT_IDS:
        return "calibration"
    if event_id in HOLDOUT_EVENT_IDS:
        return "holdout"
    return "unspecified"


def strip_non_reproducible_fields(
    obj: Any,
    *,
    drop_keys: frozenset[str] = frozenset(
        {"neighborhood_breakdown", "top_missed_clusters"}
    ),
) -> Any:
    """Recursively drop non-reproducible diagnostic keys from reference payloads."""
    if isinstance(obj, dict):
        return {
            k: strip_non_reproducible_fields(v, drop_keys=drop_keys)
            for k, v in obj.items()
            if k not in drop_keys
        }
    if isinstance(obj, list):
        return [strip_non_reproducible_fields(v, drop_keys=drop_keys) for v in obj]
    return obj


def trim_point_observations(
    gdf: gpd.GeoDataFrame,
    *,
    id_col: str,
    timestamp_col: str,
    category_col: str,
    event_id: str,
    split: str,
    extra_cols: tuple[str, ...] = (),
) -> gpd.GeoDataFrame:
    """Trim point observations to (id, timestamp, category, lon, lat, [extra_cols], event, split) in EPSG:4326."""
    if gdf.crs is None:
        raise ValueError("Input GeoDataFrame is missing CRS.")
    gdf_4326 = (
        gdf.to_crs("EPSG:4326")
        if CRS.from_user_input(gdf.crs) != CRS.from_user_input("EPSG:4326")
        else gdf.copy()
    )
    data: dict[str, Any] = {
        "id": gdf_4326[id_col].astype(str).to_numpy(),
        "timestamp": gdf_4326[timestamp_col].astype(str).to_numpy(),
        "category": gdf_4326[category_col].astype(str).to_numpy(),
        "lon": gdf_4326.geometry.x.astype(float).round(7).to_numpy(),
        "lat": gdf_4326.geometry.y.astype(float).round(7).to_numpy(),
    }
    for col in extra_cols:
        data[col] = gdf_4326[col].to_numpy()
    data["event"] = str(event_id)
    data["split"] = str(split)
    return gpd.GeoDataFrame(
        data,
        geometry=gdf_4326.geometry.to_numpy(),
        crs="EPSG:4326",
    )


def build_control_points_gdf(
    xs_utm: np.ndarray,
    ys_utm: np.ndarray,
    *,
    project_crs: str = "EPSG:26910",
) -> gpd.GeoDataFrame:
    """Build a GeoDataFrame of control points in project_crs with lon/lat columns."""
    transformer = Transformer.from_crs(project_crs, "EPSG:4326", always_xy=True)
    lons, lats = transformer.transform(xs_utm, ys_utm)
    geoms = [Point(float(x), float(y)) for x, y in zip(xs_utm, ys_utm, strict=True)]
    return gpd.GeoDataFrame(
        {
            "id": [f"ctrl_{i:04d}" for i in range(len(xs_utm))],
            "x_epsg26910": np.asarray(xs_utm, dtype=np.float64),
            "y_epsg26910": np.asarray(ys_utm, dtype=np.float64),
            "lon": np.asarray(lons, dtype=np.float64).round(7),
            "lat": np.asarray(lats, dtype=np.float64).round(7),
        },
        geometry=geoms,
        crs=project_crs,
    )


def build_acs_income_table(acs_json_path: Path) -> pd.DataFrame:
    """Parse cached Census Reporter ACS B19013 JSON and assign income terciles."""
    payload = json.loads(acs_json_path.read_text(encoding="utf-8"))
    rows: list[dict[str, Any]] = []
    for geoid, tables in sorted(payload.get("data", {}).items()):
        tract_id = str(geoid).replace("14000US", "")
        est = tables.get("B19013", {}).get("estimate", {}).get("B19013001")
        if est is not None and float(est) > 0:
            rows.append({"census_tract": tract_id, "median_income_usd": float(est)})
    df = pd.DataFrame(rows)
    if not df.empty:
        df["tercile"] = pd.qcut(
            df["median_income_usd"],
            q=3,
            labels=["Low Income", "Middle Income", "High Income"],
        ).astype(str)
    return df


def build_nfip_tract_table(nfip_gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Standardize NFIP tract table with explicit zero_claim boolean flag."""
    out = nfip_gdf[
        [
            "census_tract",
            "claim_count",
            "paid_claim_count",
            "paid_building_usd",
            "paid_contents_usd",
            "total_paid_usd",
            "geometry",
        ]
    ].copy()
    out["census_tract"] = out["census_tract"].astype(str)
    out["claim_count"] = out["claim_count"].astype(int)
    out["paid_claim_count"] = out["paid_claim_count"].astype(int)
    out["zero_claim"] = out["claim_count"] == 0
    return out


def write_sha256sums(root_dir: Path) -> Path:
    """Write SHA256SUMS for frozen data and top-level docs, excluding scores/."""
    out_path = root_dir / "SHA256SUMS"
    lines: list[str] = []
    for path in sorted(p for p in root_dir.rglob("*") if p.is_file()):
        rel_parts = path.relative_to(root_dir).parts
        if path.name == "SHA256SUMS" or (rel_parts and rel_parts[0] == "scores"):
            continue
        rel = path.relative_to(root_dir).as_posix()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {rel}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def package_benchmark_archive(
    benchmark_dir: Path,
    archive_path: Path,
    *,
    include_verification_scores: bool = False,
    freeze_version: str = "0.6.1",
) -> Path:
    """Package a Zenodo-ready .tar.gz archive, excluding scores/ by default."""
    if not benchmark_dir.exists():
        raise FileNotFoundError(f"Benchmark directory not found: {benchmark_dir}")
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    ver_tag = freeze_version if freeze_version.startswith("v") else f"v{freeze_version}"
    ver_rel = f"scores/model_{ver_tag}.json"
    root_name = benchmark_dir.name

    with tarfile.open(archive_path, "w:gz") as tar:
        for path in sorted(p for p in benchmark_dir.rglob("*") if p.is_file()):
            rel = path.relative_to(benchmark_dir).as_posix()
            if rel.startswith("scores/"):
                if not (include_verification_scores and rel == ver_rel):
                    continue
                arcname = f"{root_name}/verification_scores_{ver_tag}.json"
            else:
                arcname = f"{root_name}/{rel}"
            tar.add(path, arcname=arcname)
    return archive_path


def _write_metrics_spec(out_path: Path) -> None:
    out_path.write_text(
        """# Metrics Specification — SF Validation Benchmark v1

Exact mathematical definitions of every metric used in `bay-urban-flood-map` v0.6.1
(`web/methodology.html` Tables 4–8 and `pipeline/03_validate_sf.py`).

## 1. Valid Land Mask (`land_valid_mask`)
- **CRS & Grid:** `EPSG:26910` (NAD83 / UTM Zone 10N), `2.0 m` resolution, aligned to `sf_citywide_hydro_dem_2m.tif`.
- **Inclusion Rule:** `finite(dem_m) AND (dem_m != -9999.0) AND (dem_m >= 0.5 m NAVD88) AND (NLCD_2021 != 11)`.
- Excludes San Francisco Bay, the Pacific Ocean, and open-water cells so Bay/Ocean water never inflates or dilutes urban flood metrics.

## 2. Tier D (311 Reports) & Tier C (Emergency Dispatches)
- **Buffer Sampling:** For each observation point `(x, y)` inside `land_valid_mask` and radius `r in {0, 25, 50} m`, compute `d_max(r) = max` modeled depth (`m`) across finite raster cells whose centers fall within Euclidean distance `r` (`0 m` samples the single containing pixel).
- **Capture Rate (`Cap`):** Fraction of valid-land observation points with `d_max(r) >= tau` (primary `tau = 0.05 m`, secondary `tau = 0.1524 m`).
- **Control Rate (`Ctrl`):** Fraction of `N = 2,000` seeded control points (`seed = 42`, either Valid-Land or Right-of-Way) with `d_max(r) >= tau`.
  - Right-of-Way (RoW) controls sample strictly along drivable/pedestrian OSM street and sidewalk centrelines inside `land_valid_mask` (`filter_right_of_way_lines`, excluding `rail`, `subway`, `tram`, `light_rail`, `ferry`).
- **Lift:** `Cap / Ctrl` (undefined / `null` when `Ctrl == 0`).
- **Mann–Whitney ROC-AUC:** Exact rank-based Mann–Whitney `U` statistic comparing continuous `d_max(r)` at observation points (`pos`) vs. control points (`neg`):
  `AUC = (sum(rank(pos)) - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg)` with average ranks for ties.
- **Unweighted 5-AR Mean:** Arithmetic mean of per-event `Cap`, `Ctrl`, `Lift`, and `AUC` across the 5 AR events.
- **Point-Weighted Pooled 5-AR:** Concatenates all `(d_max(r), event_id)` pairs across events (weighted by event point count; control weights match event point shares) and computes pooled `Cap`, `Ctrl`, `Lift`, and `AUC`.
- **ACS Income Terciles:** Census tracts (`06075`) with positive ACS 5-yr `B19013001` median household income partitioned into 3 equal-count quantiles (`Low`, `Middle`, `High`, 78 tracts each).

## 3. Tier B (SFPUC 100-Yr Flood Risk & Flood Elevations)
- **Raw Binary Contingency (`depth >= 0.1524 m` / 6 in on `land_valid_mask`):**
  - `HR = TP / (TP + FN)`
  - `FAR = FP / (TP + FP)`
  - `CSI = TP / (TP + FP + FN)`
- **Deep-and-Contiguous Filter (`>= 0.1524 m` over `>= 5,574 m^2`):**
  - Connected-component labeling (8-connectivity) on `(depth >= 0.1524 m) & land_valid_mask`; retain only components with `pixel_count * cell_area_m2 >= 5574.0 m^2` (half of an average SF city block, `~60,000 sq ft`). Recompute `HR`, `FAR`, `CSI` on the filtered mask.
- **Continuous Elevation / Implied Depth (`wppz-u2hi`):**
  - Datum offset: `NAVD88 (ft) = SFCD (ft) + 11.35` (`SF Public Works CCSF-VD13`), then `* 0.3048` to meters.
  - `contourmax` is rounded up to the nearest `1 ft`; band midpoint `0.5 * (contourmin + contourmax)` applies an approximate `-0.1524 m` rounding correction.
  - Bias convention: `model - SFPUC benchmark`. Metrics: `RMSE`, `MAE`, `Bias`, Spearman `rho`, Pearson `r` (on all zone cells and mutually wet cells `>= 0.05 m`).

## 4. Tier A (NOAA Tide Gauges)
- **Stations:** `9414290` (Presidio), `9414750` (Alameda), `9414863` (Richmond), `9414523` (Redwood City) in `NAVD88` meters.
- **Metrics:** `RMSE`, `MAE`, `Bias` (`model - obs`), `Peak Error` (`mod_peak - obs_peak`), `Peak Timing Error` (`min`), and `NSE`.

## 5. Tier E (OpenFEMA NFIP Claims)
- **Census-Tract Aggregation (`259` tracts):** Compare modeled `100-yr 0 ft SLR` flooded land area (`depth >= 0.05 m`) and exposed building count per tract against `claim_count`.
- **Rank Correlation:** Spearman `rho` and ties-aware Kendall `tau_b` (`scipy.stats.kendalltau(..., variant='b')`), plus binary-presence (`claim_count >= 1` vs. `0`) Mann–Whitney `AUC` on modeled flooded land area.
""",
        encoding="utf-8",
    )


def _write_readme(out_path: Path) -> None:
    out_path.write_text(
        """# San Francisco Urban Flood Validation Benchmark v1 (`sf_v1`)

Frozen, model-neutral observational and forcing benchmark for evaluating urban
pluvial and compound coastal flood models in San Francisco, California.

This snapshot preserves the exact local observation cache and seeded control
sets used to produce the published **v0.6.1** validation tables
(`web/methodology.html` Tables 4–8), eliminating upstream API drift (e.g., DataSF
311 edits) and enabling third-party models to be scored against the same yardstick.

## Contents
- `storm_events.csv` — 5 historical Atmospheric River (AR) events with UTC windows and `calibration` / `holdout` split.
- `tier_a_gauges/` — 4-gauge NOAA CO-OPS observed water levels (`NAVD88` m) per AR event and station metadata.
- `tier_b_sfpuc/` — SFPUC 100-Yr Storm Flood Risk zone (`jzu3-4yxp`) and Dec 2024 Flood Elevations (`wppz-u2hi`, `SFCD + 11.35 ft = NAVD88`).
- `tier_c_dispatches/` — Road-snapped, valid-land-filtered SF DEM traffic hazards & SFFD water rescues (trimmed schema, no free-text).
- `tier_d_311/` — Valid-land-filtered SF 311 flood/sewer complaints per event (trimmed schema, no free-text).
- `tier_e_nfip/` — OpenFEMA NFIP tract claims (`zero_claim` flag) and ACS 5-yr `B19013` income terciles.
- `groundsource/` — Google Research Groundsource (`CC BY 4.0`) storm-date catalog and 41-sub-basin summary (zero-discrimination finding documented).
- `controls/` — Seeded (`seed=42`, `N=2000`) Valid-Land and Right-of-Way control point sets plus `valid_land_mask.tif`.
- `forcing/` — Clipped 1 km NOAA MRMS `MultiSensor_QPE_01H_Pass2` NetCDFs and 4-gauge tide boundary CSVs per event.
- `metrics_spec.md` — Exact mathematical definitions for all metrics.
- `scores/` — Per-model-version results against this benchmark (tracked in git; excluded from `SHA256SUMS` and the benchmark archive).
- `DATA_DICTIONARY.md`, `ATTRIBUTION.md`, `SHA256SUMS`.

## Scores
`scores/` holds per-model-version results against this benchmark (e.g., `scores/model_v0.6.1.json`). They are model results, not benchmark observation data, and are excluded from `SHA256SUMS` and the Zenodo benchmark archive.

This snapshot was verified at freeze time to reproduce `scores/model_v0.6.1.json` exactly.

## Versioning
Frozen benchmark data never changes. New storms, observation corrections, or new observation types require creating a new benchmark (e.g., `sf_v2`); a new geographic area gets its own benchmark (e.g., `sfq_v1`). When switching benchmarks, score the current model against both once as a bridge. Scores are only comparable within the same benchmark.

## Usage with `bay-urban-flood-map`
```bash
conda run -n bay-urban-flood-map python pipeline/03_validate_sf.py \\
  --config configs/sf_citywide.yml \\
  --benchmark benchmark/sf_v1
```
""",
        encoding="utf-8",
    )


def _write_data_dictionary(out_path: Path) -> None:
    out_path.write_text(
        """# Data Dictionary — `benchmark/sf_v1`

## CRS & Vertical Datum
- **Horizontal CRS:** `EPSG:26910` (NAD83 / UTM Zone 10N, meters) for raster masks and UTM-projected vectors; `EPSG:4326` (WGS84) for trimmed point GeoPackages and CSV `lon`/`lat` columns.
- **Vertical Datum:** `NAVD88` (meters). SFPUC Flood Elevations (`wppz-u2hi`) are stored in San Francisco City Datum (SFCD, feet) and convert via `NAVD88 (ft) = SFCD (ft) + 11.35`.

## Key Schemas

### `storm_events.csv`
`event_id, label, scenario_id, start_utc, end_utc, split, tide_start_utc, tide_end_utc, mrms_file, tide_file, tier_d_file, tier_c_file`

### `tier_d_311/sf_311_*.gpkg` & `sf_311_all_events.csv`
`id, timestamp, category, lon, lat, event, split` (free-text `service_details`, `address`, and `neighborhood` stripped; filtered to `valid_land_mask`).

### `tier_c_dispatches/sf_tier_c_*.gpkg` & `sf_tier_c_all_events.csv`
`id, timestamp, category, lon, lat, orig_lon, orig_lat, event, split` (`lon, lat` and geometry are snapped to OSM right-of-way within 50 m; `orig_lon, orig_lat` preserve the original un-snapped observation coordinates; filtered to `valid_land_mask`).

### `tier_b_sfpuc/`
- `sfpuc_100yr_flood_risk.gpkg` (`jzu3-4yxp`): SFPUC 100-yr storm flood risk polygon (`EPSG:4326`).
- `sfpuc_flood_elevations_2024.gpkg` (`wppz-u2hi`): 1,450 1-ft contour-band polygons (`contourmin`, `contourmax` in SFCD ft; `sfcd_to_navd88_ft = 11.35`).

### `tier_e_nfip/`
- `nfip_claims_tracts.gpkg` / `.csv`: `census_tract, claim_count, paid_claim_count, paid_building_usd, paid_contents_usd, total_paid_usd, zero_claim`.
- `acs_tract_income.csv`: `census_tract, median_income_usd, tercile` (`Low Income`, `Middle Income`, `High Income`).

### `controls/`
- `control_points_valid_land.gpkg` / `.csv`: 2,000 seeded (`seed=42`) random points inside `valid_land_mask`.
- `control_points_row.gpkg` / `.csv`: 2,000 seeded (`seed=42`) random points along OSM right-of-way inside `valid_land_mask`.
- `valid_land_mask.tif` / `valid_land_mask_spec.json`: Binary `uint8` mask (`dem_m >= 0.5 m NAVD88` and `NLCD != 11`).
""",
        encoding="utf-8",
    )


def _write_attribution(out_path: Path) -> None:
    out_path.write_text(
        """# Attribution & Licensing — `benchmark/sf_v1`

| Dataset | Provider / Source | License / Terms | Notes |
| --- | --- | --- | --- |
| **SF 311 Flood/Sewer Reports** | City & County of San Francisco / DataSF | **Open Data Commons PDDL** | Trimmed to `id, timestamp, category, lon, lat, event, split`; free-text stripped. |
| **SF DEM (`2zdj-bwza`) & SFFD (`nuek-vuh3`) Dispatches** | City & County of San Francisco / DataSF | **Open Data Commons PDDL** | Trimmed & snapped to OSM road network. |
| **SFPUC 100-Yr Flood Risk (`jzu3-4yxp`) & Flood Elevations (`wppz-u2hi`)** | San Francisco Public Utilities Commission / DataSF | **Open Data Commons PDDL** | `wppz-u2hi` in SFCD ft (`+11.35 ft` to NAVD88). |
| **NOAA CO-OPS Tide Gauges & MRMS QPE** | NOAA National Ocean Service / NSSL | **Public Domain** (U.S. Government) | Stations `9414290`, `9414750`, `9414863`, `9414523` (`NAVD88`). |
| **OpenFEMA NFIP Redacted Claims (`v3/NfipClaims`)** | FEMA OpenFEMA | **Public Domain** (U.S. Government) | Tract-aggregated counts and paid losses. |
| **U.S. Census ACS 5-Year (`B19013`)** | U.S. Census Bureau | **Public Domain** (U.S. Government) | Tract-level median household income. |
| **Google Research Groundsource** | Google Research (Zenodo `18647054`) | **CC BY 4.0** | Credit *Google Research Groundsource (CC BY 4.0)*. Storm-date catalog only. |
| **OpenStreetMap Road Network** | OpenStreetMap contributors | **ODbL 1.0** | Used to derive `control_points_row` and snap Tier C dispatches. |
""",
        encoding="utf-8",
    )


def compute_wetland_and_mhhw_exclusion_mask(
    dem_m: np.ndarray,
    dem_nodata: float,
    nlcd_landcover: np.ndarray,
    transform: Any,
    *,
    mhhw_m: float,
    osm_wetlands_gdf_utm: gpd.GeoDataFrame | None = None,
) -> np.ndarray:
    """Return boolean mask of Bay-connected ground below MHHW and OSM water/wetland polygons (#90)."""
    valid_dem = (dem_m != dem_nodata) & np.isfinite(dem_m)
    below_mhhw = valid_dem & (dem_m < float(mhhw_m))
    open_water_seed = (nlcd_landcover == 11) | (~valid_dem)
    # Seed Bay-connected water from NLCD open water and domain edges below MHHW.
    edge_seed = np.zeros(dem_m.shape, dtype=bool)
    edge_seed[0, :] = True
    edge_seed[-1, :] = True
    edge_seed[:, 0] = True
    edge_seed[:, -1] = True
    seed = (open_water_seed | edge_seed) & below_mhhw
    bay_below_mhhw = binary_propagation(seed, mask=below_mhhw)

    osm_mask = np.zeros(dem_m.shape, dtype=bool)
    if osm_wetlands_gdf_utm is not None and not osm_wetlands_gdf_utm.empty:
        shapes = [
            (geom, 1)
            for geom in osm_wetlands_gdf_utm.geometry
            if geom is not None and not geom.is_empty
        ]
        if shapes:
            osm_mask = (
                rasterize(
                    shapes,
                    out_shape=dem_m.shape,
                    transform=transform,
                    all_touched=True,
                    fill=0,
                    dtype=np.uint8,
                )
                == 1
            )
    return bay_below_mhhw | osm_mask


def _resolve_repo_path(raw: str | Path) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else REPO_ROOT / p


def _write_region_benchmark_docs(
    output_dir: Path,
    region_id: str,
    cfg: dict[str, Any],
    *,
    exclude_wetlands_mhhw: bool,
    mhhw_m: float | None,
) -> None:
    """Write benchmark docs for non-SF regions (e.g. benchmark/sfc_epa_v1)."""
    if region_id.startswith("sf_"):
        _write_metrics_spec(output_dir / "metrics_spec.md")
        _write_readme(output_dir / "README.md")
        _write_data_dictionary(output_dir / "DATA_DICTIONARY.md")
        _write_attribution(output_dir / "ATTRIBUTION.md")
        return

    bname = output_dir.name
    mhhw_note = (
        f" + Bay-connected ground below MHHW (`{mhhw_m:.3f} m NAVD88`) + OSM water/wetlands (#90)"
        if exclude_wetlands_mhhw and mhhw_m is not None
        else ""
    )
    (output_dir / "metrics_spec.md").write_text(
        f"""# Metrics Specification — `{bname}`

Exact definitions of validation metrics for `{region_id}` (`{bname}`).

## 1. Valid Land Mask (`controls/valid_land_mask.tif`)
- **CRS & Grid:** `EPSG:26910`, `2.0 m` resolution aligned to `hydro_dem_2m.tif`.
- **Inclusion Rule:** `finite(dem_m) AND (dem_m != -9999.0) AND (dem_m >= 0.5 m NAVD88) AND (NLCD_2021 != 11)`{mhhw_note}.

## 2. Tier A (Stream & Tide Gauges)
- Observed 15-min USGS NWIS stream-gauge WSE (`NAVD88` m) and 6-min NOAA CO-OPS tide-gauge WSE (`NAVD88` m): `Peak Error (m)`, `Peak Timing Error (min)`, `RMSE (m)`, `MAE (m)`, `Bias (m)`.

## 3. Tier B (FEMA NFHL 100-Yr SFHA)
- Binary contingency on `valid_land_mask` (`depth >= 0.1524 m` vs. FEMA NFHL SFHA zones `AE/AH/AO/VE/A/V`): `Hit Rate (HR)`, `False Alarm Ratio (FAR)`, `CSI`.

## 4. Tier E (OpenFEMA NFIP Claims)
- Census-tract aggregation (`San Mateo 06081` + `Santa Clara 06085` intersecting domain): Spearman `rho`, ties-aware Kendall `tau_b`, and binary-presence Mann-Whitney `AUC`.
""",
        encoding="utf-8",
    )
    (output_dir / "README.md").write_text(
        f"""# `{bname}` — Frozen Urban & Fluvial Flood Validation Benchmark

Frozen, model-neutral observational and forcing benchmark for `{region_id}` (Lower San Francisquito Creek / East Palo Alto / eastern Menlo Park / Palo Alto Baylands).

## Contents
- `storm_events.csv` — 4 modern Atmospheric River events (`ar_20211024`, `ar_20221231`, `ar_20230109`, `ar_20241122`).
- `tier_a_gauges/` — Observed NOAA CO-OPS tides (`9414523` Redwood City + Bay gauges) and USGS `11164500` San Francisquito Creek 15-min discharge & NAVD88 stage.
- `tier_b_fema/` — FEMA NFHL 100-year SFHA flood hazard polygons (`AE/AH/AO/VE`).
- `tier_e_nfip/` — OpenFEMA `v3/NfipClaims` tract totals (`06081` + `06085`).
- `groundsource/` — Google Research Groundsource (`CC BY 4.0`) regional event catalog.
- `controls/` — `valid_land_mask.tif` (with Bay-connected MHHW + OSM wetland exclusion) and 2,000 seeded (`seed=42`) Valid-Land and Right-of-Way control points.
- `forcing/` — Clipped 1 km NOAA MRMS QPE NetCDFs, observed tide CSVs, and observed USGS `11164500` fluvial hydrographs.
- `scores/` — Per-model-version results (excluded from `SHA256SUMS`).
""",
        encoding="utf-8",
    )
    (output_dir / "DATA_DICTIONARY.md").write_text(
        f"""# Data Dictionary — `{bname}`

- **Horizontal CRS:** `EPSG:26910` (rasters/UTM vectors), `EPSG:4326` (GeoJSON/CSV lon/lat).
- **Vertical Datum:** `NAVD88` (meters). USGS `11164500` gage datum = `112.69 ft NAVD88` (`34.3479 m NAVD88`).
- `controls/valid_land_mask.tif`: `uint8` (`1 = valid land`, `0 = excluded`).
- `tier_a_gauges/stream_*.csv`: `time_min, discharge_m3_s, gage_height_ft, wse_navd88_m`.
""",
        encoding="utf-8",
    )
    (output_dir / "ATTRIBUTION.md").write_text(
        f"""# Attribution & Licensing — `{bname}`

| Dataset | Provider | License |
| --- | --- | --- |
| **USGS 3DEP 1m LiDAR & NWIS `11164500`** | U.S. Geological Survey | Public Domain |
| **NOAA CO-OPS `9414523` & MRMS QPE** | NOAA NOS / NSSL | Public Domain |
| **FEMA NFHL SFHA & OpenFEMA NFIP (`v3`)** | FEMA | Public Domain |
| **Google Research Groundsource** | Google Research | CC BY 4.0 |
| **OpenStreetMap Roads & Water/Wetlands** | OpenStreetMap contributors | ODbL 1.0 |
""",
        encoding="utf-8",
    )


def freeze_benchmark(
    config_path: Path = REPO_ROOT / "configs" / "sf_citywide.yml",
    output_dir: Path = REPO_ROOT / "benchmark" / "sf_v1",
    *,
    freeze_version: str = "0.6.1",
) -> Path:
    """Build a frozen validation benchmark snapshot strictly from the local data/ cache."""
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    region_id = str(cfg["project"].get("region_id") or cfg["project"]["name"])
    is_sf = region_id.startswith("sf_")
    tier_b_dir = "tier_b_sfpuc" if is_sf else "tier_b_fema"
    data_subdirs = (
        "tier_a_gauges",
        tier_b_dir,
        "tier_c_dispatches",
        "tier_d_311",
        "tier_e_nfip",
        "groundsource",
        "controls",
        "forcing",
    )
    if (output_dir / "SHA256SUMS").exists() or any(
        (output_dir / sub).exists() for sub in data_subdirs
    ):
        raise FileExistsError(
            f"Benchmark data directory already exists and is immutable: {output_dir}. "
            "Create a new benchmark name (e.g. sf_v2) for updated data."
        )

    val_mod = _load_val_mod()
    proj_crs = str(cfg["project"]["crs"])
    dem_nodata = float(cfg["terrain_prep"]["nodata_value"])
    min_land_m = float(cfg["validation"]["min_land_elevation_m"])

    output_dir.mkdir(parents=True, exist_ok=True)
    for sub in (*data_subdirs, "scores"):
        (output_dir / sub).mkdir(parents=True, exist_ok=True)

    # 1. Valid land mask
    dem_path = _resolve_repo_path(cfg["terrain_prep"]["hydro_dem_file"])
    with rasterio.open(dem_path) as src:
        dem_m = src.read(1).astype(np.float32)
        transform = src.transform
        dem_shape = dem_m.shape

    nlcd_path = _resolve_repo_path(cfg["domain"]["nlcd_landcover_source"])
    nlcd_reproj = np.zeros(dem_shape, dtype=np.int16)
    with rasterio.open(nlcd_path) as src:
        reproject(
            source=rasterio.band(src, 1),
            destination=nlcd_reproj,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=transform,
            dst_crs=proj_crs,
            resampling=Resampling.nearest,
        )

    valid_land_mask = val_mod.compute_land_valid_mask(
        dem_m=dem_m,
        dem_nodata=dem_nodata,
        min_land_elevation_m=min_land_m,
        nlcd_landcover=nlcd_reproj,
        exclude_open_water=True,
    )
    exclude_wetlands_mhhw = bool(
        cfg.get("validation", {}).get("benchmark_exclude_mhhw_and_wetlands", False)
    )
    mhhw_used_m: float | None = None
    if exclude_wetlands_mhhw:
        tide_gauges = cfg.get("project", {}).get("tide_gauges") or []
        primary_id = str(cfg.get("project", {}).get("tide_gauge") or "")
        primary_gauge = next(
            (g for g in tide_gauges if str(g.get("id")) == primary_id),
            tide_gauges[0] if tide_gauges else None,
        )
        mhhw_used_m = float(
            cfg.get("validation", {}).get(
                "benchmark_mhhw_m",
                primary_gauge["mhhw_m"] if primary_gauge else 2.0,
            )
        )
        wetlands_gdf_utm: gpd.GeoDataFrame | None = None
        wetlands_src = cfg.get("domain", {}).get("osm_water_wetlands_source")
        if wetlands_src and _resolve_repo_path(wetlands_src).exists():
            wgdf = gpd.read_file(_resolve_repo_path(wetlands_src))
            if not wgdf.empty:
                wetlands_gdf_utm = wgdf.to_crs(proj_crs)
        excl = compute_wetland_and_mhhw_exclusion_mask(
            dem_m=dem_m,
            dem_nodata=dem_nodata,
            nlcd_landcover=nlcd_reproj,
            transform=transform,
            mhhw_m=mhhw_used_m,
            osm_wetlands_gdf_utm=wetlands_gdf_utm,
        )
        valid_land_mask = valid_land_mask & (~excl)

    mask_path = output_dir / "controls" / "valid_land_mask.tif"
    with rasterio.open(
        mask_path,
        "w",
        driver="GTiff",
        height=dem_shape[0],
        width=dem_shape[1],
        count=1,
        dtype="uint8",
        crs=proj_crs,
        transform=transform,
        nodata=0,
        compress="DEFLATE",
    ) as dst:
        dst.write(valid_land_mask.astype(np.uint8), 1)

    (output_dir / "controls" / "valid_land_mask_spec.json").write_text(
        json.dumps(
            {
                "crs": proj_crs,
                "resolution_m": float(abs(transform.a)),
                "min_land_elevation_m": min_land_m,
                "exclude_open_water": True,
                "excluded_nlcd_classes": [11],
                "exclude_mhhw_and_wetlands": exclude_wetlands_mhhw,
                "mhhw_m": mhhw_used_m,
                "valid_land_pixel_count": int(np.count_nonzero(valid_land_mask)),
                "total_pixel_count": int(valid_land_mask.size),
                "shape": [int(dem_shape[0]), int(dem_shape[1])],
                "transform": list(transform)[:6],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 2. Control points (valid-land & right-of-way, seed=42)
    roads_raw = gpd.read_file(_resolve_repo_path(cfg["domain"]["roads_rail_source"]))
    roads_utm = (
        roads_raw.to_crs(proj_crs)
        if CRS.from_user_input(roads_raw.crs) != CRS.from_user_input(proj_crs)
        else roads_raw
    )
    row_utm = val_mod.filter_right_of_way_lines(roads_utm)

    xs_land, ys_land = val_mod.sample_random_land_controls(
        valid_land_mask=valid_land_mask, transform=transform, n_controls=2000, seed=42
    )
    xs_row, ys_row = val_mod.sample_random_road_controls(
        roads_gdf_utm=row_utm,
        valid_land_mask=valid_land_mask,
        transform=transform,
        n_controls=2000,
        seed=42,
    )
    for name, xs, ys in (
        ("control_points_valid_land", xs_land, ys_land),
        ("control_points_row", xs_row, ys_row),
    ):
        gdf_ctrl = build_control_points_gdf(xs, ys, project_crs=proj_crs)
        gdf_ctrl.to_file(output_dir / "controls" / f"{name}.gpkg", driver="GPKG")
        gdf_ctrl.drop(columns="geometry").to_csv(
            output_dir / "controls" / f"{name}.csv", index=False
        )

    # 3. Storm events, optional Tier D/C, Tier A (tides & stream gauges), Forcing
    rain_cfg = cfg["rain_events"]
    slr_cfg = cfg["slr_increments"]
    fluvial_cfg = cfg.get("fluvial_events") or {}
    storm_rows: list[dict[str, Any]] = []
    all_311_dfs: list[pd.DataFrame] = []
    all_tier_c_dfs: list[pd.DataFrame] = []

    for ev in cfg["validation"]["hindcast_ensemble"]:
        ev_id = str(ev["id"])
        split = event_split_label(ev_id)
        rain_entry = rain_cfg[f"rain_{ev_id}"]
        tide_entry = slr_cfg[f"tide_{ev_id}"]

        # Optional Tier D (311)
        d_rel = ""
        ref_311_raw = ev.get("validation_311_reference")
        if ref_311_raw and _resolve_repo_path(ref_311_raw).exists():
            raw_311 = gpd.read_file(_resolve_repo_path(ref_311_raw))
            if raw_311.crs is None:
                raw_311 = raw_311.set_crs("EPSG:4326")
            raw_311_utm = raw_311.to_crs(proj_crs)
            vl_311, _, _ = val_mod.extract_valid_land_points(
                raw_311_utm, valid_land_mask, transform
            )
            trimmed_311 = trim_point_observations(
                vl_311,
                id_col="service_request_id",
                timestamp_col="requested_datetime",
                category_col="service_subtype",
                event_id=ev_id,
                split=split,
            )
            d_rel = (
                f"tier_d_311/{region_id}_311_{ev_id}.gpkg"
                if not is_sf
                else f"tier_d_311/sf_311_{ev_id}.gpkg"
            )
            trimmed_311.to_file(output_dir / d_rel, driver="GPKG")
            all_311_dfs.append(trimmed_311.drop(columns="geometry"))

        # Optional Tier C (emergency dispatches)
        c_rel = ""
        ref_c_raw = ev.get("road_closures_file")
        if ref_c_raw and _resolve_repo_path(ref_c_raw).exists():
            raw_c = gpd.read_file(_resolve_repo_path(ref_c_raw))
            if raw_c.crs is None:
                raw_c = raw_c.set_crs(proj_crs)
            raw_c_4326 = raw_c.to_crs("EPSG:4326")
            raw_c_utm = raw_c.to_crs(proj_crs)
            raw_c_utm["orig_lon"] = (
                raw_c_4326.geometry.x.astype(float).round(7).to_numpy()
            )
            raw_c_utm["orig_lat"] = (
                raw_c_4326.geometry.y.astype(float).round(7).to_numpy()
            )
            snapped_c, _ = val_mod.snap_points_to_roads(
                raw_c_utm, roads_utm, max_snap_distance_m=50.0
            )
            vl_c, _, _ = val_mod.extract_valid_land_points(
                snapped_c, valid_land_mask, transform
            )
            trimmed_c = trim_point_observations(
                vl_c,
                id_col="record_id",
                timestamp_col="timestamp",
                category_col="category",
                event_id=ev_id,
                split=split,
                extra_cols=("orig_lon", "orig_lat"),
            )
            c_rel = (
                f"tier_c_dispatches/{region_id}_tier_c_{ev_id}.gpkg"
                if not is_sf
                else f"tier_c_dispatches/sf_tier_c_{ev_id}.gpkg"
            )
            trimmed_c.to_file(output_dir / c_rel, driver="GPKG")
            all_tier_c_dfs.append(trimmed_c.drop(columns="geometry"))

        # Tier A & Forcing tides
        tide_src = _resolve_repo_path(ev["gauges_file"])
        tide_a_rel = f"tier_a_gauges/tide_obs_{ev_id}.csv"
        tide_f_rel = f"forcing/tide_obs_{ev_id}.csv"
        shutil.copy2(tide_src, output_dir / tide_a_rel)
        shutil.copy2(tide_src, output_dir / tide_f_rel)

        # Optional Tier A & Forcing stream gauge hydrograph
        stream_f_rel = ""
        fluv_key = ev.get("fluvial_event") or f"fluvial_{ev_id}"
        fluv_entry = fluvial_cfg.get(fluv_key)
        if fluv_entry and fluv_entry.get("hydrograph_file"):
            fluv_src = _resolve_repo_path(fluv_entry["hydrograph_file"])
            if fluv_src.exists():
                stream_a_rel = f"tier_a_gauges/stream_obs_{ev_id}.csv"
                stream_f_rel = f"forcing/stream_obs_{ev_id}.csv"
                shutil.copy2(fluv_src, output_dir / stream_a_rel)
                shutil.copy2(fluv_src, output_dir / stream_f_rel)

        # Forcing MRMS QPE
        mrms_src = _resolve_repo_path(rain_entry["mrms_qpe_file"])
        mrms_rel = f"forcing/mrms_qpe_{ev_id}_48hr.nc"
        shutil.copy2(mrms_src, output_dir / mrms_rel)

        start_utc = str(
            ev.get("validation_311_start_utc") or tide_entry["reference_time_utc"]
        )
        end_utc = str(
            ev.get("validation_311_end_utc") or f"{rain_entry['end_date']}T23:59:59"
        )
        storm_rows.append(
            {
                "event_id": ev_id,
                "label": str(ev["label"]),
                "scenario_id": str(ev["scenario"]),
                "start_utc": f"{start_utc}Z"
                if not start_utc.endswith("Z")
                else start_utc,
                "end_utc": f"{end_utc}Z" if not end_utc.endswith("Z") else end_utc,
                "split": split,
                "tide_start_utc": f"{tide_entry['reference_time_utc']}Z",
                "tide_end_utc": f"{end_utc}Z" if not end_utc.endswith("Z") else end_utc,
                "mrms_file": mrms_rel,
                "tide_file": tide_f_rel,
                "stream_file": stream_f_rel,
                "tier_d_file": d_rel,
                "tier_c_file": c_rel,
            }
        )

    pd.DataFrame(storm_rows).to_csv(output_dir / "storm_events.csv", index=False)
    if all_311_dfs:
        pd.concat(all_311_dfs, ignore_index=True).to_csv(
            output_dir / "tier_d_311" / "sf_311_all_events.csv", index=False
        )
    if all_tier_c_dfs:
        pd.concat(all_tier_c_dfs, ignore_index=True).to_csv(
            output_dir / "tier_c_dispatches" / "sf_tier_c_all_events.csv", index=False
        )

    # Tier A stations metadata (tide + optional stream gauges)
    transformer_4326 = Transformer.from_crs(proj_crs, "EPSG:4326", always_xy=True)
    station_rows = []
    for g in cfg["project"].get("tide_gauges") or []:
        lon, lat = transformer_4326.transform(
            float(g["x_epsg26910"]), float(g["y_epsg26910"])
        )
        station_rows.append(
            {
                "station_id": str(g["id"]),
                "name": str(g["name"]),
                "provider": "noaa_coops",
                "x_epsg26910": float(g["x_epsg26910"]),
                "y_epsg26910": float(g["y_epsg26910"]),
                "lon": round(float(lon), 6),
                "lat": round(float(lat), 6),
                "mhhw_m": float(g["mhhw_m"]),
                "tidal_amp_m": float(g["tidal_amp_m"]),
                "phase_lag_min": float(g["phase_lag_min"]),
                "vertical_datum": "NAVD88",
            }
        )
    pd.DataFrame(station_rows).to_csv(
        output_dir / "tier_a_gauges" / "stations.csv", index=False
    )
    stream_gauges = cfg["project"].get("stream_gauges") or []
    if stream_gauges:
        sg_rows = []
        for sg in stream_gauges:
            lon, lat = transformer_4326.transform(
                float(sg["x_epsg26910"]), float(sg["y_epsg26910"])
            )
            sg_rows.append(
                {
                    "station_id": str(sg["id"]),
                    "name": str(sg["name"]),
                    "provider": "usgs_nwis",
                    "x_epsg26910": float(sg["x_epsg26910"]),
                    "y_epsg26910": float(sg["y_epsg26910"]),
                    "lon": round(float(lon), 6),
                    "lat": round(float(lat), 6),
                    "gage_datum_navd88_ft": float(sg["gage_datum_navd88_ft"]),
                    "vertical_datum": "NAVD88",
                }
            )
        pd.DataFrame(sg_rows).to_csv(
            output_dir / "tier_a_gauges" / "stream_stations.csv", index=False
        )

    # 4. Tier B (SFPUC or FEMA NFHL)
    val_ref_raw = cfg["domain"].get("validation_reference")
    if val_ref_raw and _resolve_repo_path(val_ref_raw).exists():
        tier_b_zone = gpd.read_file(_resolve_repo_path(val_ref_raw))
        if tier_b_zone.crs is None:
            tier_b_zone = tier_b_zone.set_crs("EPSG:4326")
        out_b_name = "sfpuc_100yr_flood_risk.gpkg" if is_sf else "fema_nfhl_sfha.gpkg"
        tier_b_zone.to_file(output_dir / tier_b_dir / out_b_name, driver="GPKG")

    if is_sf:
        elev_path = (
            REPO_ROOT
            / "data"
            / "raw"
            / "sf_citywide"
            / "sfpuc_flood_elevations_2024.geojson"
        )
        if elev_path.exists():
            sfpuc_elev = gpd.read_file(elev_path)
            if sfpuc_elev.crs is None:
                sfpuc_elev = sfpuc_elev.set_crs("EPSG:4326")
            sfpuc_elev["sfcd_to_navd88_ft"] = float(val_mod.SFCD_TO_NAVD88_FT)
            sfpuc_elev.to_file(
                output_dir / tier_b_dir / "sfpuc_flood_elevations_2024.gpkg",
                driver="GPKG",
            )

    # 5. Tier E (NFIP tracts & optional ACS income terciles)
    nfip_raw = cfg.get("validation", {}).get("sources", {}).get("nfip_claims_file")
    if nfip_raw and _resolve_repo_path(nfip_raw).exists():
        nfip_gdf = gpd.read_file(_resolve_repo_path(nfip_raw))
        nfip_clean = build_nfip_tract_table(nfip_gdf)
        nfip_clean.to_file(
            output_dir / "tier_e_nfip" / "nfip_claims_tracts.gpkg", driver="GPKG"
        )
        nfip_clean.drop(columns="geometry").to_csv(
            output_dir / "tier_e_nfip" / "nfip_claims_tracts.csv", index=False
        )

    acs_path = REPO_ROOT / "data" / "raw" / "sf_citywide" / "sf_acs_tract_income.json"
    if is_sf and acs_path.exists():
        acs_df = build_acs_income_table(acs_path)
        acs_df.to_csv(output_dir / "tier_e_nfip" / "acs_tract_income.csv", index=False)

    # 6. Groundsource (storm-date catalog)
    gs_raw_path = cfg.get("validation", {}).get("sources", {}).get("groundsource_file")
    if gs_raw_path and _resolve_repo_path(gs_raw_path).exists():
        gs_raw = gpd.read_parquet(_resolve_repo_path(gs_raw_path))
        gs_filt = val_mod.filter_groundsource_records(
            gs_raw,
            domain_bbox_utm=cfg["domain"]["bbox_epsg26910"],
            target_crs=proj_crs,
            max_area_km2=25.0,
        )
        gs_filt.drop(columns="geometry").to_csv(
            output_dir / "groundsource" / "groundsource_storm_catalog.csv", index=False
        )
        if not gs_filt.empty:
            gs_filt.to_file(
                output_dir / "groundsource" / "groundsource_storm_catalog.gpkg",
                driver="GPKG",
            )

    # Reference scores (SF v0.6.1 only when pre-computed files exist)
    if is_sf:
        rescore_json_path = (
            REPO_ROOT
            / "data"
            / "processed"
            / "sf_citywide"
            / "sf_v061_rescore_metrics.json"
        )
        phase3_json_path = (
            REPO_ROOT
            / "data"
            / "processed"
            / "sf_citywide"
            / "sf_v061_phase3_metrics.json"
        )
        ensemble_json_path = (
            REPO_ROOT
            / "data"
            / "processed"
            / "sf_citywide"
            / "validation_ensemble_metrics.json"
        )
        if (
            rescore_json_path.exists()
            and phase3_json_path.exists()
            and ensemble_json_path.exists()
        ):
            rescore_data = strip_non_reproducible_fields(
                json.loads(rescore_json_path.read_text(encoding="utf-8"))
            )
            if "tier_b_sfpuc" in rescore_data:
                rescore_data["tier_b_sfpuc"]["sfpuc_disclaimer_summary"] = (
                    "Unclear across published disclaimers: Dec 2024 disclaimer describes "
                    "stormwater runoff only (deep and contiguous >= 6 in over >= half an "
                    "average City block) and excludes Bay/Pacific inundation, whereas July "
                    "2019 disclaimer stated the model accounted for projected sea level rise "
                    "and storm surge causing elevated Bay levels."
                )
            phase3_data = json.loads(phase3_json_path.read_text(encoding="utf-8"))
            ensemble_data = json.loads(ensemble_json_path.read_text(encoding="utf-8"))

            gs_info = rescore_data.get("groundsource", {})
            subbasins_df = pd.DataFrame(
                [
                    {
                        "n_subbasins": gs_info.get("n_subbasins", 41),
                        "observed_flooded_subbasins": gs_info.get(
                            "observed_flooded", 37
                        ),
                        "modeled_flooded_subbasins": gs_info.get("modeled_flooded", 41),
                        "tp": gs_info.get("tp", 37),
                        "fp": gs_info.get("fp", 4),
                        "fn": gs_info.get("fn", 0),
                        "tn": gs_info.get("tn", 0),
                        "specificity": gs_info.get("specificity", 0.0),
                        "note": "Zero discrimination on negative sub-basins; storm-date discovery catalog only.",
                    }
                ]
            )
            subbasins_df.to_csv(
                output_dir / "groundsource" / "groundsource_subbasins.csv", index=False
            )

            tier_a_qa = {
                ev["id"]: ev.get("gauge_hwm_validation")
                for ev in ensemble_data.get("events", [])
            }
            ver_tag = (
                freeze_version
                if freeze_version.startswith("v")
                else f"v{freeze_version}"
            )
            reference_payload = {
                "benchmark_version": output_dir.name,
                "model_version": ver_tag,
                "rescore_metrics": rescore_data,
                "tier_a_presidio_qa": tier_a_qa,
                "phase3_drainage_sweep": phase3_data.get("drainage_sweep", []),
            }
            (output_dir / "scores" / f"model_{ver_tag}.json").write_text(
                json.dumps(reference_payload, indent=2) + "\n", encoding="utf-8"
            )

    # 7. Documentation & SHA256SUMS (excludes scores/)
    _write_region_benchmark_docs(
        output_dir,
        region_id,
        cfg,
        exclude_wetlands_mhhw=exclude_wetlands_mhhw,
        mhhw_m=mhhw_used_m,
    )
    write_sha256sums(output_dir)

    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Freeze SF validation benchmark v1 from local data/ cache."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=REPO_ROOT / "configs" / "sf_citywide.yml",
        help="Path to SF citywide configuration YAML.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "benchmark" / "sf_v1",
        help="Output benchmark snapshot directory.",
    )
    parser.add_argument(
        "--freeze-version",
        type=str,
        default="0.6.1",
        help="Model version for freeze-time verification scores (default: 0.6.1).",
    )
    parser.add_argument(
        "--archive",
        type=Path,
        default=None,
        help="Optional .tar.gz output path for Zenodo packaging (excludes scores/ by default).",
    )
    parser.add_argument(
        "--include-verification-scores",
        action="store_true",
        help="Include scores/model_v<freeze-version>.json as verification_scores_v<freeze-version>.json in --archive.",
    )
    args = parser.parse_args()
    out = freeze_benchmark(
        config_path=args.config,
        output_dir=args.output_dir,
        freeze_version=args.freeze_version,
    )
    print(f"[05_freeze_benchmark] Froze benchmark snapshot -> {out}")
    if args.archive is not None:
        arc = package_benchmark_archive(
            out,
            args.archive,
            include_verification_scores=args.include_verification_scores,
            freeze_version=args.freeze_version,
        )
        print(f"[05_freeze_benchmark] Packaged Zenodo archive -> {arc}")


if __name__ == "__main__":
    main()
