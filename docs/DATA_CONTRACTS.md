# DATA_CONTRACTS.md — Pipeline-to-Web Interfaces

This file defines the exact formats shared between `pipeline/` (Python) and `web/` (JavaScript).

## 1. Directory Layout (`data/`, git-ignored)

```text
data/
├── raw/            # Unmodified downloads (USGS 3DEP, NLCD, DataSF)
├── processed/      # Hydro-enforced DEMs, Curve Number grids (EPSG:26910)
├── runs/           # SFINCS model directories & NetCDF outputs
└── web_outputs/    # Final EPSG:3857 COGs, PMTiles, and manifest.json
```

## 2. Raster Output Contract (COGs)

Every flood raster exported by `04_export_cog.py` for the web frontend must meet these exact specs:

- **Filename Pattern:**
  - **Compound (`mode: "compound"`):**
    - Design storms: `{region}_{storm}_{slr}_{metric}_3857.tif` (`metric` in `depth`, `delta`, `synergy`)
    - Historical AR hindcasts (observed tides): `{region}_{ar_storm}_{metric}_3857.tif` (`metric` in `depth`, `synergy`)
  - **Rain-Only (`mode: "rain"`, `v0.7+`):**
    - Design storms & historical ARs: `{region}_{storm}_rain_depth_3857.tif`
  - **Coast-Only (`mode: "coast"`, `v0.7+`):**
    - Design coastal tiers (`winter_tide`, `surge_100yr`): `{region}_coast_{coastal_tier}_{slr}_{metric}_3857.tif` (`metric` in `depth`, `delta`)
    - Historical AR observed tides (`coastal_tier: "observed"`): `{region}_{ar_storm}_coast_depth_3857.tif`
  - Examples:
    - `sf_citywide_100yr_slr0ft_depth_3857.tif`
    - `sf_citywide_100yr_slr3ft_delta_3857.tif`
    - `sf_citywide_100yr_slr0ft_synergy_3857.tif`
    - `sf_citywide_ar_20221231_depth_3857.tif`
    - `sf_citywide_ar_20221231_synergy_3857.tif`
    - `sf_citywide_100yr_rain_depth_3857.tif`
    - `sf_citywide_ar_20221231_rain_depth_3857.tif`
    - `sf_citywide_coast_winter_tide_slr0ft_depth_3857.tif`
    - `sf_citywide_coast_surge_100yr_slr3ft_delta_3857.tif`
    - `sf_citywide_ar_20221231_coast_depth_3857.tif`
- **All-NoData Derived Rasters (`v0.7+`):** A derived `delta` or `synergy` raster where no cell meets `>= 0.05 m` is still a valid `Float32` COG (all cells `-9999.0`) with `"wet_area_km2": 0.0` and `"max_depth_m": 0.0` in `manifest.json`.
- **Auxiliary 3D Terrain DEM COG (`v0.6+`):** `sf_hydro_dem_3857.tif` (`EPSG:3857`, `4 m` resolution, `Float32` meters `NAVD88`, `BLOCKSIZE=256`, `COMPRESS=DEFLATE`, `PREDICTOR=3`), referenced by `overlays.dem_cog` for the viewer's `hybrid-dem://` 3D terrain mode and click-to-query ground/WSE readouts. Exported from the uncarved bare-earth LiDAR DEM (`domain.dem_source`) so tunnel roofs remain intact.
- **Derived Display Water/Wetland Mask (`v0.7` Phase 4.5, display-only candidate for `sf_v2`):** `data/processed/sf_citywide/sf_citywide_display_water_mask_2m.tif` (`EPSG:26910`, `2 m`, `uint8`: `1 = masked water/wetland/normal-sea`, `0 = display land`). Combines: (1) ocean/Bay-connected ground below local NOAA `MHHW` (IDW-interpolated from `project.tide_gauges`, `~1.80 m NAVD88` at Presidio `9414290`), (2) local OSM water/wetland polygons (`natural=water|wetland`, `water=*`, `landuse=reservoir`, incl. Crissy Field Marsh, Quartermaster Reach Marsh, Mountain Lake, Lake Merced, Spreckels Lake, Chain of Lakes, Laguna Honda Reservoir, Yosemite Slough, Heron's Head / India Basin wetlands, and Botanical Garden ponds), (3) inland `NLCD == 11` open water away from the coast, and (4) `DEM < 0.5 m NAVD88`. Applied at COG export only; `benchmark/sf_v1/controls/valid_land_mask.tif` is frozen and unchanged, and this derived raster is the candidate land mask for `benchmark/sf_v2`.
- **CRS:** `EPSG:3857` (Web Mercator) — required by `@geomatico/maplibre-cog-protocol`.
- **Data Type:** `Float32` (single band).
- **Units:** Meters (`m`).
- **NoData Value:** `-9999.0` (or `NaN`). Mask all dry/trace cells where `depth < 0.05` meters (approx. 2 inches) to NoData so transparent areas render cleanly over basemaps.
- **Format & Compression:** Cloud Optimized GeoTIFF (`-of COG`), `COMPRESS=DEFLATE`, `PREDICTOR=3`, `OVERVIEWS=IGNORE_EXISTING`, `BLOCKSIZE=256`.

## 3. Vector Overlay Contract

- **Format:** Static `PMTiles` (`.pmtiles`) in `EPSG:4326` (WGS84) for regional overlays, or lightweight GeoJSON (`< 2 MB`) for SF benchmark polygons and event-matched validation overlays.
- **Required Benchmark Layer (Tier B, v0.1+):** `sf_sfpuc_100yr_benchmark.geojson` (simplified to 1m tolerance if needed for browser performance).
- **Per-Storm 311 Flood Reports (Tier D, v0.2+ / v0.6+):** `sf_311_{YYYYMMDD}_floods.geojson` (`EPSG:4326` points filtered to valid urban land via `03_validate_sf.py`'s `load_land_valid_mask` / `extract_valid_land_points`: `dem >= validation.min_land_elevation_m` (default `0.5 m NAVD88`) and excluding `NLCD == 11` open water; properties: `service_request_id`, `requested_datetime`, `service_subtype`, `neighborhood`, and `storm_id`; free-text `service_details` and street `address` are stripped; `sf_311_20221231_floods.geojson` is retained for backwards compatibility).
- **Per-Storm Roadway Closures & Emergency Dispatches (Tier C, v0.6+):** `sf_tier_c_{YYYYMMDD}_closures.geojson` (`EPSG:4326` points filtered to valid urban land via the same valid-land helper; properties: `record_id`, `timestamp`, `category`, `source`, optional `neighborhood`, and `storm_id`; free-text descriptions, caller info, and street `address` are stripped).
- **Coastal / Stream Gauge Peak WSE Pins (Tier A, v0.6+):** `sf_tier_a_gauges.geojson` (`EPSG:4326` points with `station_id`, `name`, `provider`, `storm_id`, `observed_peak_navd88_m`, `modeled_peak_navd88_m`, `bias_m`, `peak_timing_error_min`, and `datum` = `"NAVD88"`).
- **FEMA NFIP Claims Choropleth (Tier E, v0.6+):** `sf_tier_e_nfip_tracts.geojson` (`EPSG:4326` census-tract polygons with positive NFIP claim counts and paid-loss aggregates, referenced by `overlays.tier_e_nfip`).
- **Topographic Contours (v0.6+):** `sf_topo_contours.geojson` (`EPSG:4326` `10 m` `NAVD88` contour lines derived from the hydro-enforced DEM with `is_major` flag, referenced by `overlays.topo_contours`).

## 4. Validation Summary Contract (`validation_summary.json`)

Output by `03_validate_sf.py` for parameter sweeps:

```json
{
  "region": "sf_mission_alemany",
  "drainage_rate_mm_hr": 15.0,
  "manning_n_paved": 0.02,
  "depth_threshold_m": 0.1524,
  "metrics": {
    "hit_rate": 0.0,
    "false_alarm_ratio": 0.0,
    "csi": 0.0
  }
}
```

## 5. Scenario Manifest (`data/web_outputs/manifest.json`)

The web frontend reads this file to populate dropdowns and resolve COG URLs without hardcoding filenames:

```json
{
  "version": "0.1",
  "scenarios": [
    {
      "id": "sf_100yr_slr0ft_depth",
      "label": "100-Yr Storm — Today (0 ft SLR)",
      "storm": "100yr",
      "slr_ft": 0,
      "metric": "depth",
      "url": "/data/sf_100yr_slr0ft_depth_3857.tif"
    }
  ]
}
```

- **v0.2+ Extensions:** Historical hindcasts use string storm IDs (e.g., `"storm": "ar_20221231"`), derived SLR delta rasters use `"metric": "delta"`, and entries may include optional `"opc_2024_pathway"` and `"opc_2024_horizon"` metadata strings for UI display.
- **v0.4+ Extensions:** Top-level manifest payload may include `"drainage_tier"` (`"tier0"`, `"tier1a"`, `"tier1b"`, or `"tier2"`) indicating the active storm-drain abstraction tier.
- **v0.6+ Extensions:**
  - Top-level `"version": "0.6"` and `"rain_source"` (e.g., `"mrms"` or `"open_meteo_archive"`).
  - Top-level `"overlays"` object for discovering validation GeoJSONs and dynamic feature counts without hardcoding filenames:
    ```json
    "overlays": {
      "tier_b_benchmark": {
        "url": "/data/sf_sfpuc_100yr_benchmark.geojson",
        "label": "SFPUC 100-Yr Flood Risk"
      },
      "tier_a_gauges": {
        "url": "/data/sf_tier_a_gauges.geojson",
        "label": "NOAA Tide Gauges (NAVD88)"
      },
      "tier_e_nfip": {
        "url": "/data/sf_tier_e_nfip_tracts.geojson",
        "label": "FEMA NFIP Claims (Census Tracts)",
        "count": 44
      },
      "topo_contours": {
        "url": "/data/sf_topo_contours.geojson",
        "label": "10 m Topographic Contours (NAVD88)",
        "count": 1266
      },
      "dem_cog": {
        "url": "/data/sf_hydro_dem_3857.tif",
        "label": "Hydro-Enforced LiDAR DEM (NAVD88)"
      },
      "tier_c_by_storm": {
        "ar_20221231": {
          "url": "/data/sf_tier_c_20221231_closures.geojson",
          "count": 135
        }
      },
      "tier_d_by_storm": {
        "ar_20221231": {
          "url": "/data/sf_311_20221231_floods.geojson",
          "count": 424
        }
      }
    }
    ```
- **v0.6.1+ Version-Prefixed Object Keys, License Metadata & Pointer (`latest.json`):**
  - Top-level `"version"` uses the `v`-prefixed release tag (e.g., `"v0.6.1"`), and all scenario and overlay `"url"` paths include that version prefix (e.g., `"/data/v0.6.1/sf_citywide_100yr_slr0ft_depth_3857.tif"`).
  - Top-level licensing and attribution metadata for derived outputs:
    - `"license": "CC-BY-4.0"`
    - `"attribution": "SF Bay Urban Flood Map (Peter Modracee). Includes data © OpenStreetMap contributors (ODbL); see ATTRIBUTION.md."`
  - **R2 Bucket Key Layout (`deploy/upload_r2.sh`):**
    - `<version>/<filename>` (COGs, GeoJSON overlays, and `<version>/manifest.json`): served with `Cache-Control: public, max-age=31536000, immutable`. Released version prefixes are write-once; `deploy/upload_r2.sh` fails if the prefix already exists in the bucket.
    - `latest.json` (unversioned root pointer, uploaded last): served with `Cache-Control: public, max-age=300` so clients discover new releases within 5 minutes without busting immutable raster caches:
      ```json
      {
        "version": "v0.6.1",
        "manifest": "v0.6.1/manifest.json"
      }
      ```
  - **Frontend Resolution (`web/src/dataUrls.js`):** When `VITE_DATA_VERSION` is set at build time, the viewer loads `<VITE_DATA_BASE_URL>/<version>/manifest.json` directly. Otherwise it fetches `<VITE_DATA_BASE_URL>/latest.json` (`cache: "no-store"`), follows its `"manifest"` path, and falls back to `<VITE_DATA_BASE_URL>/manifest.json` on `404` (for local dev or pre-versioned buckets).
- **v0.7+ Hazard Mode Separation & Summary Stats:**
  - Each scenario entry in `manifest.json` includes:
    - `"mode"`: `"rain"` | `"compound"` | `"coast"` (consumers default missing `"mode"` to `"compound"` for backwards compatibility with pre-`v0.7` manifests).
    - `"coastal_tier"` (optional): `"winter_tide"` | `"surge_100yr"` | `"observed"` — required for `"coast"` entries and optional on `"compound"` entries.
    - `"metric"`: `"depth"` | `"delta"` | `"synergy"`, where `"synergy"` is $\max(0,\; d_{\text{compound}} - \max(d_{\text{rain}}, d_{\text{coast}}))$.
    - `"wet_area_km2"`: non-negative float (total unmasked area in $\text{km}^2$ with value $\ge 0.05\text{ m}$; `0.0` for all-NoData rasters).
    - `"max_depth_m"`: non-negative float (maximum unmasked raster value in meters; `0.0` for all-NoData rasters).
  - For `"rain"` entries, `"slr_ft"` is `null` (coastal boundary held at constant `MSL`, or free outflow `msk = 3` for inland non-tidal domains). For design `"coast"` entries (`winter_tide`, `surge_100yr`), `"storm"` is `null`; for historical AR `"coast"` entries (`coastal_tier: "observed"`), `"storm"` matches the AR ID (e.g., `"ar_20221231"`) so the viewer can pair compound, rain-only, and coast-only layers.
  - Example `v0.7+` scenario entries:
    ```json
    [
      {
        "id": "sf_citywide_100yr_rain_depth",
        "label": "100-Year Design Storm — Rain Only (Constant MSL)",
        "mode": "rain",
        "storm": "100yr",
        "slr_ft": null,
        "metric": "depth",
        "wet_area_km2": 14.25,
        "max_depth_m": 2.41,
        "url": "/data/v0.7.0/sf_citywide_100yr_rain_depth_3857.tif"
      },
      {
        "id": "sf_citywide_coast_surge_100yr_slr3ft_delta",
        "label": "100-Yr Coastal Surge — +3 ft SLR (Added Depth)",
        "mode": "coast",
        "coastal_tier": "surge_100yr",
        "storm": null,
        "slr_ft": 3,
        "metric": "delta",
        "wet_area_km2": 5.82,
        "max_depth_m": 1.15,
        "url": "/data/v0.7.0/sf_citywide_coast_surge_100yr_slr3ft_delta_3857.tif"
      },
      {
        "id": "sf_citywide_100yr_slr0ft_synergy",
        "label": "100-Year Design Storm — Today (0 ft SLR) (Compound Synergy)",
        "mode": "compound",
        "coastal_tier": "winter_tide",
        "storm": "100yr",
        "slr_ft": 0,
        "metric": "synergy",
        "wet_area_km2": 0.42,
        "max_depth_m": 0.31,
        "url": "/data/v0.7.0/sf_citywide_100yr_slr0ft_synergy_3857.tif"
      }
    ]
    ```
- **v0.8+ Multi-Region Index (`data/web_outputs/regions.json`):**
  - To render multiple modeled watersheds simultaneously on a unified Bay Area map without hardcoding region paths in `web/`, `04_export_cog.py` writes a top-level `regions.json` index (with full backwards compatibility: if `regions.json` returns `404`, `web/` falls back to single-region `latest.json` / `manifest.json`):
    ```json
    {
      "version": "v0.8.0",
      "default_camera": {
        "center": [-122.28, 37.62],
        "zoom": 9.8
      },
      "regions": [
        {
          "id": "sf_citywide",
          "label": "San Francisco",
          "bounds": [-122.517, 37.703, -122.369, 37.815],
          "center": [-122.443, 37.759],
          "zoom": 12.2,
          "modes": ["rain", "compound", "coast"],
          "manifest_url": "/data/v0.7.0/manifest.json"
        },
        {
          "id": "sfc_epa",
          "label": "San Francisquito Creek / East Palo Alto",
          "bounds": [-122.193, 37.418, -122.095, 37.487],
          "center": [-122.144, 37.452],
          "zoom": 12.8,
          "modes": ["rain", "compound", "coast"],
          "manifest_url": "/data/v0.8.0/sfc_epa/manifest.json"
        }
      ]
    }
    ```
  - Each region entry specifies:
    - `"id"`: unique region identifier (`"sf_citywide"`, `"sfc_epa"`, …)
    - `"label"`: human-readable region name for UI camera presets, popups, and legend badges
    - `"bounds"`: `[west, south, east, north]` in `EPSG:4326` (used for domain outlines at low zoom and `[lng, lat]` click-to-query routing)
    - `"center"` & `"zoom"`: camera preset target for the "Jump to" bar
    - `"modes"`: supported hazard modes (`["rain", "compound", "coast"]`, or `["rain"]` for future inland-only domains)
    - `"manifest_url"`: URL to that region's standard `manifest.json` (which follows the `v0.7+` schema above).
  - Unversioned `latest.json` may also include an optional `"regions"` field (e.g., `"regions": "v0.8.0/regions.json"`) alongside `"manifest"` so `web/src/dataUrls.js` discovers multi-region releases cleanly while older single-region clients still work.

## 6. Multi-Tier Ensemble Validation Contract (`validation_ensemble_metrics.json`)

Output by `03_validate_sf.py` (`validation.ensemble_metrics_file`) for multi-storm hindcast ensembles and multi-tier validation (`docs/VALIDATION_SPEC.md` §4.2). All v0.4 keys (`n_events`, `total_311_points`, `events[].{id, label, scenario, valid_land_points, by_buffer}`, `ensemble_mean.by_buffer`) are preserved unchanged, with additive v0.5+ metadata and tier fields:

```json
{
  "region": "sf_citywide",
  "drainage_tier": "tier0",
  "rain_source": "mrms",
  "n_events": 4,
  "total_311_points": 1535,
  "design_benchmark": {
    "source": "sfpuc_100yr",
    "depth_threshold_m": 0.1524,
    "hit_rate": 0.3887,
    "false_alarm_ratio": 0.7086,
    "csi": 0.1998
  },
  "events": [
    {
      "id": "ar_20221231",
      "label": "Dec 31, 2022 Atmospheric River",
      "scenario": "sf_citywide_ar_20221231",
      "valid_land_points": 424,
      "by_buffer": [],
      "tiers_evaluated": ["311"],
      "road_closures_validation": null,
      "gauge_hwm_validation": null
    }
  ],
  "ensemble_mean": {
    "by_buffer": [
      {
        "radius_m": 25.0,
        "ar_roc_auc": 0.5888,
        "thresholds": {
          "0.05m": {
            "capture_rate": 0.3695,
            "control_rate": 0.2377,
            "lift": 1.251
          }
        }
      }
    ]
  },
  "regional_crosschecks": {
    "groundsource_subbasin_match": null,
    "nfip_tract_spearman_rho": null
  }
}
```

- **Preserved v0.4 keys:** `n_events`, `total_311_points`, `events[].{id, label, scenario, valid_land_points, by_buffer}`, and `ensemble_mean.by_buffer`.
- **Additive v0.5+ top-level keys:** `region`, `drainage_tier`, `rain_source`, `design_benchmark` (`null` when no Tier B benchmark is configured), and `regional_crosschecks`.
- **Additive v0.5+ per-event keys:** `tiers_evaluated` (e.g., `["311"]`), `road_closures_validation` (`null` until Tier C is evaluated), and `gauge_hwm_validation` (`null` until Tier A is evaluated).
