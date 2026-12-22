# Metrics Specification — `sfc_epa_v1`

Exact definitions of validation metrics for `sfc_epa` (`sfc_epa_v1`).

## 1. Valid Land Mask (`controls/valid_land_mask.tif`)
- **CRS & Grid:** `EPSG:26910`, `2.0 m` resolution aligned to `hydro_dem_2m.tif`.
- **Inclusion Rule:** `finite(dem_m) AND (dem_m != -9999.0) AND (dem_m >= 0.5 m NAVD88) AND (NLCD_2021 != 11)` + Bay-connected ground below MHHW (`2.140 m NAVD88`) + OSM water/wetlands (#90).

## 2. Tier A (Stream & Tide Gauges)
- Observed 15-min USGS NWIS stream-gauge WSE (`NAVD88` m) and 6-min NOAA CO-OPS tide-gauge WSE (`NAVD88` m): `Peak Error (m)`, `Peak Timing Error (min)`, `RMSE (m)`, `MAE (m)`, `Bias (m)`.

## 3. Tier B (FEMA NFHL 100-Yr SFHA)
- Binary contingency on `valid_land_mask` (`depth >= 0.1524 m` vs. FEMA NFHL SFHA zones `AE/AH/AO/VE/A/V`): `Hit Rate (HR)`, `False Alarm Ratio (FAR)`, `CSI`.

## 4. Tier E (OpenFEMA NFIP Claims)
- Census-tract aggregation (`San Mateo 06081` + `Santa Clara 06085` intersecting domain): Spearman `rho`, ties-aware Kendall `tau_b`, and binary-presence Mann-Whitney `AUC`.
