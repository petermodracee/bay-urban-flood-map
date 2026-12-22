# `sfc_epa_v1` — Frozen Urban & Fluvial Flood Validation Benchmark

Frozen, model-neutral observational and forcing benchmark for `sfc_epa` (Lower San Francisquito Creek / East Palo Alto / eastern Menlo Park / Palo Alto Baylands).

## Contents
- `storm_events.csv` — 4 modern Atmospheric River events (`ar_20211024`, `ar_20221231`, `ar_20230109`, `ar_20241122`).
- `tier_a_gauges/` — Observed NOAA CO-OPS tides (`9414523` Redwood City + Bay gauges) and USGS `11164500` San Francisquito Creek 15-min discharge & NAVD88 stage.
- `tier_b_fema/` — FEMA NFHL 100-year SFHA flood hazard polygons (`AE/AH/AO/VE`).
- `tier_e_nfip/` — OpenFEMA `v3/NfipClaims` tract totals (`06081` + `06085`).
- `groundsource/` — Google Research Groundsource (`CC BY 4.0`) regional event catalog.
- `controls/` — `valid_land_mask.tif` (with Bay-connected MHHW + OSM wetland exclusion) and 2,000 seeded (`seed=42`) Valid-Land and Right-of-Way control points.
- `forcing/` — Clipped 1 km NOAA MRMS QPE NetCDFs, observed tide CSVs, and observed USGS `11164500` fluvial hydrographs.
- `scores/` — Per-model-version results (excluded from `SHA256SUMS`).
