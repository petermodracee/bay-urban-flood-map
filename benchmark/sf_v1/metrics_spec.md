# Metrics Specification — SF Validation Benchmark v1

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
