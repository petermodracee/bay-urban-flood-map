# Data Dictionary — `benchmark/sf_v1`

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
