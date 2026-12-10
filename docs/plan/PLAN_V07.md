# PLAN_V07.md — Hazard Mode Separation (Rain-Only, Coast-Only & Compound) & First Zenodo DOI Release

**Goal:** Split the current compound-only model into three explicit, cleanly decomposable hazard modes — **Rain Only** (pluvial), **Compound** (rain + tide/surge), and **Coast Only** (tide/surge, zero rainfall) — before minting the project's first permanent Zenodo Code and Dataset DOIs. This resolves three methodological gaps exposed during `v0.6.1`: (1) inland, non-tidal Bay Area cities cannot be forced with coastal `msk = 2` tides; (2) SFPUC's December 2024 disclaimer describes storm-only flooding (excluding Bay/Pacific inundation, even though the 2019 disclaimer noted SLR/surge assumptions), so a true rain-only run is the closest like-for-like Tier B comparison; and (3) separating dry-day coastal inundation (including historic king-tide / 100-yr coastal surge levels) from nonlinear compound rain–tide synergy makes SLR impacts transparent.

---

## Design Decisions Locked In

1. **Release & Zenodo Sequencing:** `v0.6.1` is published live on Cloudflare R2 & Pages without a Zenodo DOI. `v0.7.0` (`--prerelease`) will be the **first permanent Zenodo Code + `CC BY 4.0` Dataset DOI** release.
2. **Rain-Only Boundary Conditions:**
   - **Coastal domains (e.g., San Francisco, Bay-margin sub-basins):** Hold coastal perimeter `msk = 2` at **constant Mean Sea Level (`MSL`)** per NOAA gauge (`msl_m`, e.g., `~0.95 m NAVD88` at Presidio `9414290`). Keeping the Bay physically filled prevents artificial free-fall drawdown at tidal creek mouths (Islais Creek, Mission Creek, and later San Francisquito Creek) while causing zero coastal overtopping, matching SFINCS compound-flood literature (*Eilander et al., 2023*).
   - **Inland non-tidal domains (e.g., San Jose, Walnut Creek, Livermore):** Use `msk = 3` open outflow along the full perimeter with no tidal boundary files (`tide_gauges: []`).
3. **Coast-Only Forcing (`rain: null`, 8 design runs across `0 / +1 / +3 / +5 ft` SLR):**
   - **Winter Storm Tide (`MHHW + 0.35 m` surge + SLR):** Matches the coastal forcing inside existing `10yr`/`100yr` compound scenarios 1:1 so rain-only, coast-only, and compound decompose cleanly.
   - **100-Yr Extreme Coastal Surge (NOAA CO-OPS 1% AEP stillwater per gauge, ~`MHHW + 0.87 m` at Presidio + SLR):** Directly gauges historic king-tide + major storm-surge coastal impacts.
4. **Derived Metrics (following *Grimley et al., 2025*, `doi:10.1029/2023WR036727`, & *Eilander et al., 2023*):**
   - **SLR Delta (`delta`):** $\max(0,\; d(\text{Scenario} + \text{SLR}) - d(\text{Scenario} + 0\,\text{ft}))$ — exported for **both** Coast-Only (both tidal tiers) and Compound runs.
   - **Compound Interaction Synergy (`synergy`):** $\max(0,\; d_{\text{compound}} - \max(d_{\text{rain}}, d_{\text{coast}}))$ — isolates nonlinear extra depth where rain and coastal surge collide.
5. **Web Viewer Toggle:** Add a 3-way Hazard Mode segmented toggle in the order **`Rain Only` | `Compound` | `Coast Only`**, with **`Compound`** centered and selected by default so the UI visually communicates that Compound combines the two.

---

## Target San Francisco Scenario Matrix (`sf_citywide`)

| Mode | Scenarios | Runs | Derived Rasters |
| --- | --- | --- | --- |
| **Rain Only** | Design `10yr`, `100yr` (`constant_msl`) + 4 published ARs (`ar_20211024`, `ar_20221231`, `ar_20230109`, `ar_20241122`, MRMS + `constant_msl`) | 6 | — |
| **Coast Only** | `winter_tide` (`MHHW + 0.35 m`) × `0 / +1 / +3 / +5 ft` SLR; `surge_100yr` (NOAA 1% AEP stillwater) × `0 / +1 / +3 / +5 ft` SLR; + 4 published ARs (`0 mm` rain + observed NOAA multi-gauge tide) | 12 | 6 SLR deltas (`+1/+3/+5 ft` × 2 coastal tiers) |
| **Compound** | `10yr` / `100yr` × `0 / +1 / +3 / +5 ft` SLR (`MHHW + 0.35 m`) + 4 published ARs (MRMS + observed NOAA multi-gauge tide) | 12 | 6 SLR deltas + 8 design compound synergies + 4 AR compound synergies |

*(Note: Existing frozen `v0.6` compound runs do not change physics; `v0.7` adds the rain-only and coast-only runs and derived synergy rasters on the exact same Phase 2A hydro-enforced DEM and `Tier 0` `5.0 mm/hr` defaults.)*

---

## Phase 1: Data Contracts & Pipeline Support (`docs/DATA_CONTRACTS.md`, `configs/`, `pipeline/`)
- [x] Update [`docs/DATA_CONTRACTS.md`](../DATA_CONTRACTS.md) first with the `v0.7` contract extensions:
  - Add `"mode"` (`"rain"` | `"compound"` | `"coast"`), optional `"coastal_tier"` (`"winter_tide"` | `"surge_100yr"` | `"observed"`), `"metric"` (`"depth"` | `"delta"` | `"synergy"`), and lightweight per-scenario summary stats (`"wet_area_km2"`, `"max_depth_m"`) to `manifest.json` scenario entries.
  - Define canonical COG filenames for rain-only (`{region}_{storm}_rain_depth_3857.tif`), coast-only (`{region}_coast_{coastal_tier}_{slr}_{metric}_3857.tif` and `{region}_{ar_storm}_coast_depth_3857.tif`), and compound synergy (`{region}_{storm}_{slr}_synergy_3857.tif` / `{region}_{ar_storm}_synergy_3857.tif`).
- [x] Add NOAA CO-OPS `msl_m` and 1% AEP (`100-yr` Extreme Water Level) `surge_100yr_m` per anchor gauge (`9414290`, `9414750`, `9414863`, `9414523`) to `configs/sf_citywide.yml` — using published NOAA CO-OPS EWL tables (*Zervas, 2013*, NOAA Tech. Rep. NOS CO-OPS 067) where available (`9414290` Presidio, `9414750` Alameda, `9414863` Richmond) and FEMA San Francisco Bay Area Coastal Study / tidal-amplification scaling (*Nederhoff et al., 2021*) for secondary gauges (`9414523` Redwood City), documenting exact provenance in [`docs/DATA_SOURCES.md`](../DATA_SOURCES.md).
- [x] Extend `pipeline/00_fetch_data.py` to generate `constant_msl` and `surge_100yr` synthetic tidal hydrographs alongside existing `MHHW + 0.35 m` design tides.
- [x] Extend `pipeline/02_build_sfincs.py` to support:
  - **Coast-only runs (`rain: null`):** Skip precipitation forcing (`sfincs.prp` / `netamprfile`), fall back to `slr_cfg` for `duration_hr` / `reference_time_utc`, and initialize `zsini` cleanly (at `t = 0` tide level or `MSL`) to prevent startup bore waves in dry coastal bathymetry.
  - **Rain-only runs (`slr: constant_msl` for coastal domains; `slr: null` for inland non-tidal domains):** Enforce `msk = 2` at constant `MSL` when `tide_gauges` are configured, or `msk = 3` open outflow all around with zero `sfincs.bnd`/`sfincs.bzs` files when `tide_gauges` is empty / `slr: null`.
- [x] Add fast offline unit tests in `tests/` covering `rain: null` (including `slr_cfg` timing & `zsini`), `slr: constant_msl`, a synthetic **inland non-tidal domain** (`slr: null`, `tide_gauges: []`, verifying `msk = 3` on all 4 edges and zero `bnd`/`bzs` files), `surge_100yr` hydrograph generation, and compound-synergy raster math.

---

## Phase 2: SF Simulation Matrix, AR Decomposition & Validation (`pipeline/02_build_sfincs.py`, `03_validate_sf.py`)
- [x] Run the new SF `rain-only` (2 design + 4 ARs) and `coast-only` (8 design + 4 ARs) simulations via `deltares/sfincs-cpu` on the frozen Phase 2A terrain and `v0.6` physics.
- [x] Re-score **Tier B (SFPUC 100-Yr)** against `100yr` **rain-only** as the primary apples-to-apples pluvial benchmark (including deep-and-contiguous filter and `wppz-u2hi` depth comparison), reporting `100yr_slr0ft` compound alongside it for `v0.6.1` continuity.
- [x] Score the **4-AR historical decomposition** (`rain-only` vs. `coast-only` vs. `compound`) across Tiers A, C, and D (street right-of-way controls) and quantify flooded land area ($\ge 0.05\text{ m}$ and $\ge 0.1524\text{ m}$) attributable to rain, Bay tide, and compound synergy.
- [x] Record canonical `v0.7` scores against `benchmark/sf_v1` via `pipeline/check_scores.py` and publish [`docs/reports/sf_v07_hazard_decomposition_report.md`](../reports/sf_v07_hazard_decomposition_report.md).

---

## Phase 3: Full COG Export & `manifest.json` (`pipeline/04_export_cog.py`)
- [x] Extend `pipeline/04_export_cog.py` to export all Rain-Only, Coast-Only, and Compound depth COGs, Coast-Only & Compound **SLR Delta** COGs, and Compound **Interaction Synergy** COGs (`EPSG:3857`, `LAYOUT=COG`, `Float32`, `< 0.05 m` NoData), computing per-scenario `wet_area_km2` / `max_depth_m` summary stats (gracefully handling 100%-NoData synergy rasters) and writing `v0.7.0`-prefixed paths into `manifest.json`.
- [x] Verify representative COGs across all three modes and metrics with `gdalinfo` and run a quick local visual QA pass in `web/` (especially checking Embarcadero, Mission Bay, Islais Creek, Ocean Beach, and inland bowls).

---

## Phase 4: Web Viewer 3-Way Toggle & Methodology Pages (`web/`, `docs/`)
- [x] Add the **3-way Hazard Mode segmented toggle** (`Rain Only` | `Compound` | `Coast Only`, centered on `Compound` by default) to `web/index.html` and `web/src/main.js`, with backwards-compatible `#mode=rain|compound|coast` URL hash state:
  - **Rain Only:** Storm selector (`100-Yr`, `10-Yr`, Historical ARs); SLR disabled with `"Constant MSL (Bay)"` / `"Free Outflow"` indicator; Metric locked to `Depth`.
  - **Compound (default):** Storm selector + SLR selector + Metric (`Depth` | `SLR Delta` | `Compound Synergy`).
  - **Coast Only:** Coastal Tide selector (`Winter Storm Tide (MHHW + 0.35 m)` | `100-Yr Coastal Surge` | Historical AR Observed Tides) + SLR selector (`0 / +1 / +3 / +5 ft`, disabled for observed tides) + Metric (`Depth` | `SLR Delta`).
  - **Inland-only graceful degradation:** When a region's `manifest.json` contains only `"mode": "rain"` scenarios, automatically lock/hide `Compound` and `Coast Only` in the toggle (covered by JS unit tests).
  - **Empty-scenario notice:** Display a clear non-error badge (e.g., *"No compound synergy $\ge$ 2 in for this scenario"*) when `wet_area_km2 === 0`, alongside per-scenario summary stats.
- [x] Enhance **Click-to-Query Popup** in **Compound** mode to query the matching `rain` and `coast` COGs via `locationValues` and display the inline hazard attribution (`Compound`, `Rain only`, `Coast only`, `Synergy`).
- [x] Add a distinct color ramp and legend entry for **Compound Synergy (`synergy`)** in `web/src/floodColors.js` (clearly distinguishable from `depth` and `delta`) and update [`docs/WEB_SPEC.md`](../WEB_SPEC.md).
- [x] Update [`docs/METHODS.md`](../METHODS.md), [`docs/DECISIONS.md`](../DECISIONS.md), `web/about.html`, and `web/methodology.html` (maintaining version number, date byline, equations, promoting *Grimley et al. (2025)* and adding *Zervas (2013)* / NOAA CO-OPS EWL & FEMA SF Bay Area Coastal Study citations, and updating `v0.7` decomposition tables).
- [x] Verify `web/` with `cd web && node --test src/*.test.js && npm run lint && npm run build`.

---

## Phase 4.6: Null Baseline, Bootstrap CIs & NFIP Normalization (`pipeline/07_null_baseline.py`, `08_bootstrap_ci.py`, `web/methodology.html`, `docs/`)
- [x] Implement terrain-only depression-filling null baselines (`pipeline/07_null_baseline.py`, Wang & Liu 2006 `pyflwdir.dem.fill_depressions`): primary `bare_earth` (hydro-enforced DEM without `+3.0 m` building raise, building footprints zeroed; area-matched `0.099380 m`, `null_fillsink_bare_v0.7.0.json`) and `building_raised` sensitivity (`sf_citywide_hydro_dem_2m.tif`; area-matched `0.396242 m`, `null_fillsink_v0.7.0.json`).
- [x] Implement spatial block bootstrap (`pipeline/08_bootstrap_ci.py`, 1,000 replicates, `seed=42`, `500 m` point blocks with `250 m`/`1,000 m` sensitivity, `1 km` Tier B tiles, tract-level Tier E bootstrap), paired SFINCS-vs.-null and `5.0` vs. `2.5 mm/hr` drainage deltas, and area-normalized / partial Spearman NFIP metrics in `benchmark/sf_v1/scores/model_v0.7.0_bootstrap.json`.
- [x] Add offline `pytest` unit tests (`tests/test_v07_null_baseline_bootstrap.py`) for depression depth, area-matched threshold selection, bootstrap determinism, paired-delta sign convention, and partial Spearman correlation.
- [x] Update `web/methodology.html`, `docs/METHODS.md`, `docs/VALIDATION_SPEC.md`, and `pipeline/check_methodology_numbers.py` with the SFINCS-vs.-null table, 95% CIs on headline numbers, paired drainage result, and normalized/partial NFIP reporting.

---

## Phase 5: Cloudflare R2 (`v0.7.0/`) + Pages Publish & First Zenodo DOI Release
- [x] Upload `data/web_outputs/` under the immutable `v0.7.0/` prefix on Cloudflare R2 (`deploy/upload_r2.sh`) and update `latest.json`; deploy `web/` to Cloudflare Pages and verify live HTTP `Range` / CORS streaming across all three hazard modes.
- [x] Enable GitHub → Zenodo integration, verify `CITATION.cff` metadata for `v0.7.0`, and publish the companion **Zenodo Dataset** (`CC BY 4.0`, derived COGs + `manifest.json` + validation JSONs + `ATTRIBUTION.md`, no raw SFEI/OSM vectors) — Concept DOI [`10.5281/zenodo.25041526`](https://doi.org/10.5281/zenodo.25041526) (`v0.7.0`: [`10.5281/zenodo.25041527`](https://doi.org/10.5281/zenodo.25041527)).
- [x] Maintainer cuts `v0.7.0` (`--prerelease`) GitHub Release on `main` linking `docs/plan/PLAN_V07.md` and `docs/reports/sf_v07_hazard_decomposition_report.md` (minting the project's first permanent Zenodo Code DOI: Concept [`10.5281/zenodo.25042164`](https://doi.org/10.5281/zenodo.25042164), `v0.7.0`: [`10.5281/zenodo.25042165`](https://doi.org/10.5281/zenodo.25042165)), then badges both Code and Dataset DOIs in `README.md`.

---

## Exit Criteria
- `pipeline/02_build_sfincs.py` cleanly runs `rain-only` (`constant_msl` for coastal, `msk = 3` for inland), `coast-only` (`rain: null`), and `compound` scenarios, covered by passing offline `pytest` unit tests.
- SFPUC Tier B (`100yr` rain-only) and 4-AR hazard decomposition (`rain` vs. `coast` vs. `compound`) are scored and published in `docs/reports/sf_v07_hazard_decomposition_report.md`.
- All `v0.7.0` COGs pass `gdalinfo` checks (`EPSG:3857`, `LAYOUT=COG`) and `web/` passes `node --test`, `npm run lint`, and `npm run build` with the `Rain Only | Compound | Coast Only` toggle and `synergy` view verified.
- `v0.7.0` is live on Cloudflare R2/Pages and archived with permanent Zenodo Code + `CC BY 4.0` Dataset DOIs before starting `v0.8` (San Francisquito Creek / East Palo Alto).
