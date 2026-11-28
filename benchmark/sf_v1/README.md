# San Francisco Urban Flood Validation Benchmark v1 (`sf_v1`)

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
- `reference_scores_v0.6.1.json` — Published v0.6.1 reference scores (`Tables 4–8`).
- `DATA_DICTIONARY.md`, `ATTRIBUTION.md`, `SHA256SUMS`.

## Usage with `bay-urban-flood-map`
```bash
conda run -n bay-urban-flood-map python pipeline/03_validate_sf.py \
  --config configs/sf_citywide.yml \
  --benchmark benchmark/sf_v1
```
