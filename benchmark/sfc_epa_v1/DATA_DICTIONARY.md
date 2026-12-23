# Data Dictionary — `sfc_epa_v1`

- **Horizontal CRS:** `EPSG:26910` (rasters/UTM vectors), `EPSG:4326` (GeoJSON/CSV lon/lat).
- **Vertical Datum:** `NAVD88` (meters). USGS `11164500` gage datum = `112.69 ft NAVD88` (`34.3479 m NAVD88`).
- `controls/valid_land_mask.tif`: `uint8` (`1 = valid land`, `0 = excluded`).
- `tier_a_gauges/stream_*.csv`: `time_min, discharge_m3_s, gage_height_ft, wse_navd88_m`.
