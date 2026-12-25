# PLAN_V08.md — San Francisquito Creek / East Palo Alto Separate-MS4 & Fluvial Pilot

**Goal:** Prove that `bay-urban-flood-map` generalizes beyond San Francisco's combined-sewer peninsula to a **flatland, bay-margin, separate-MS4, creek-fed** watershed: **Lower San Francisquito Creek / East Palo Alto (`sfc_epa`)**. This milestone adds upstream fluvial creek inflows (`sfincs.dis`/`sfincs.src`), pumped-polder structures (`sfincs.pump` + `polder_mask_source`), a zero-shot spatial transfer baseline, controlled separate-MS4 drainage ablations (Tier 0 vs. rate-matched Tier 1a/1b/2), live Tier A stream-gauge validation at USGS `11164500`, and a **unified multi-region map** in `web/` where all modeled watersheds render simultaneously.

---

## Design Decisions Locked In

1. **Target Domain (`sfc_epa`):** Lower San Francisquito Creek floodplain spanning East Palo Alto, eastern Menlo Park, and Palo Alto Baylands (~30–40 km², `EPSG:26910`), modeled at **`20 m` grid / `2 m` subgrid** to match `sf_citywide` 1:1 for an apples-to-apples zero-shot spatial transfer test.
2. **Historical Event Set (Same 4 Modern ARs):** Use the same 4 published atmospheric rivers as SF (`ar_20211024`, `ar_20221231`, `ar_20230109`, `ar_20241122`), with **Dec 31, 2022** (when San Francisquito Creek overtopped its banks and flooded East Palo Alto / Palo Alto) as the flagship compound fluvial–pluvial–coastal event. All 4 events have 1 km NOAA MRMS QPE, 15-min USGS `11164500` streamflow/stage, 6-min NOAA `9414523` Redwood City verified tides, and post-2019 SFCJPA channel/levee geometry matching modern 3DEP LiDAR. *(Pre-MRMS / pre-project floods like Dec 2012 or Feb 1998 are intentionally excluded to avoid forcing-type and channel-geometry mismatches.)*
3. **Separate Region Benchmark (`benchmark/sfc_epa_v1`):** Freeze a new model-neutral benchmark for San Francisquito / East Palo Alto (`benchmark/sfc_epa_v1`) before running ablations, keeping `benchmark/sf_v1` (Zenodo `10.5281/zenodo.25045446`) completely untouched.
4. **Zero-Shot Transfer First:** Run the frozen `v0.7` SF physics **unmodified** (`Tier 0` `5.0 mm/hr`, no creek inflow, no pumps) as Baseline 0 before enabling fluvial BCs, pump structures, or separate-MS4 drainage tiers, directly measuring out-of-sample transfer skill and isolating the gain from each new physical component.
5. **Unified Multi-Region Map (No Hard Region Switcher):** Render all modeled regions (`sf_citywide` and `sfc_epa`) **simultaneously** on a single Bay Area map so users can pan seamlessly across the Bay and flip Storm / SLR / Hazard Mode controls across all regions at once, paired with a lightweight **"Jump to" camera preset** (`Bay Overview | San Francisco | San Francisquito / East Palo Alto`), subtle modeled-domain outlines at low zoom, and `[lng, lat]` bbox-routed click-to-query.
6. **Explicit Deferrals (Out of Scope for `v0.8`):**
   - **Caltrans PeMS Tier C provider:** Deferred (PeMS historical CHP downloads remain unavailable during portal upgrade).
   - **SFEI shoreline/levee crest viewer overlay toggle:** Deferred to a later UX pass (keeps `v0.8` focused on core fluvial/MS4 physics and avoids SFEI vector redistribution questions).

---

## Phase 0: CI, Multi-County Data Generalization, Config & Benchmark Freeze (`.github/`, `configs/`, `pipeline/`)
- [x] Add a lightweight **GitHub Actions CI workflow** (`.github/workflows/ci.yml`) running `pytest`, `ruff check && ruff format --check`, `cd web && node --test src/*.test.js && npm run lint && npm run build` on pull requests to catch regressions while generalizing `pipeline/` and `web/`.
- [x] Generalize `pipeline/00_fetch_data.py` beyond San Francisco so any Bay Area region config can fetch:
  - Multi-county USGS 3DEP LiDAR / topobathy DEM (`2 m`), NLCD 2021 landcover + imperviousness, USDA SSURGO HSG soils, OSM roads/rail/buildings/waterways, and SFEI Bay Shore Inventory levees clipped to `domain.bbox_epsg26910`.
  - **USGS NWIS 15-min streamflow (`00060`) & gage height (`00065`)** for configured stream gauges (starting with `11164500` — San Francisquito Creek at Stanford University), with NAVD88 datum conversion documented in [`docs/DATA_SOURCES.md`](../DATA_SOURCES.md).
  - NOAA CO-OPS tides anchored at Redwood City (`9414523`) + regional Bay gauges, 1 km NOAA MRMS QPE for the 4 ARs, and OpenFEMA `v3/NfipClaims` filtered to San Mateo + Santa Clara counties.
  - Open Tier B / Tier D reference layers where available (FEMA NFHL floodways/SFHA, SFCJPA inundation boundaries if public, Groundsource events, and any open municipal flood reports).
- [x] Create `configs/sfc_epa.yml` defining `sfc_epa` domain bounds, NOAA Atlas 14 Vol. 6 IDF depths for East Palo Alto/Palo Alto (`10yr`, `100yr`), 4 AR event specs, NOAA `9414523` tidal BCs (`constant_msl`, `winter_tide`, `surge_100yr`, observed AR tides), USGS `11164500` upstream inflow point, and documented pumped-polder boundaries / pump stations (e.g., East Palo Alto O'Connor Pump Station).
- [x] Run `pipeline/01_prep_terrain.py` for `sfc_epa` with reproducible hydro-enforcement QA: carve creek bridge/culvert deck obstructions along lower San Francisquito Creek (US-101, Newell Rd, Middlefield Rd, Pope/Chaucer, Hwy 109), preserve SFEI Bayfront and lower-creek levees upward-only (`max(dem, Z_Mean)`), and add a lightweight **pre-run DEM breach / bridge-carving audit** (first half of [#91](https://github.com/petermodracee/bay-urban-flood-map/issues/91); full Bay-wide post-run FP cluster classifier deferred to `v1.0`).
- [x] Freeze `benchmark/sfc_epa_v1` (model-neutral valid-land mask incorporating the OSM water/wetland + MHHW exclusion from day 1 per [#90](https://github.com/petermodracee/bay-urban-flood-map/issues/90) so Palo Alto Baylands / EPA tidal marshes are cleanly masked while keeping `sf_v1` frozen, plus right-of-way controls, forcing metadata, Tier A USGS `11164500` + NOAA `9414523` observations, Tier B/D/E references, and `SHA256SUMS`) via `pipeline/05_freeze_benchmark.py`.

---

## Phase 1: Zero-Shot Spatial Transfer Baseline (`pipeline/02_build_sfincs.py`, `03_validate_sfc_epa.py`, `07_null_baseline.py`)
- [x] Run frozen `v0.7` physics **unmodified** on `sfc_epa` (`Tier 0` `5.0 mm/hr`, no creek discharge, no pumps) across the 4 ARs + `100yr` Rain-Only and Compound scenarios.
- [x] Build `pipeline/03_validate_sfc_epa.py` (sharing core scoring/control helpers with `03_validate_sf.py`) and run `pipeline/07_null_baseline.py` (`bare_earth` depression-filling null) on `sfc_epa`.
- [x] Record zero-shot baseline scores against `benchmark/sfc_epa_v1` (Tier A/B/D/E + bare-earth null) to anchor all subsequent ablations.

---

## Phase 2: Fluvial Inflow (`sfincs.dis`) & Pumped-Polder (`sfincs.pump`) Physics (`pipeline/02_build_sfincs.py`, `tests/`)
- [x] Extend `pipeline/02_build_sfincs.py` to support **upstream creek discharge boundary conditions** (`sfincs.src` + `sfincs.dis`):
  - Historical AR runs: inject observed 15-min USGS `11164500` discharge hydrographs (`m³/s`) at the upstream creek entry point.
  - Design storm runs (`10yr`, `100yr`): inject synthetic peak discharge hydrographs scaled to published USGS StreamStats / FEMA FIS return-period peaks for San Francisquito Creek, synchronized with the design hyetograph/tide.
  - Ensure **Coast-Only (`rain: null`)** runs omit fluvial storm hydrographs (or hold baseflow only) so Rain/Fluvial, Coast-Only, and Compound decompose cleanly.
- [x] Extend `pipeline/02_build_sfincs.py` to support **pumped-polder drainage** (reusable SFINCS type-1 `pump` infrastructure per [#92](https://github.com/petermodracee/bay-urban-flood-map/issues/92), keeping `sf_citywide` `v0.7.0` frozen):
  - Add SFINCS `pump` structures (`sfincs.src` / pump discharge configuration per HydroMT-SFINCS) at documented East Palo Alto / Baylands pump stations (location, rated capacity `m³/s`, trigger depth/water level).
  - Enforce `polder_mask_source` exclusions so Tier 1b `(DEM - tide)` gravity tide-locking is never applied inside mechanically pumped polders.
- [x] Add fast offline `pytest` unit tests covering `sfincs.src`/`sfincs.dis` generation, `pump` structure configuration, Coast-Only fluvial exclusion, and `polder_mask_source` masking in Tier 1b.

---

## Phase 3: Separate-MS4 Drainage Ablation & Validation Report (`pipeline/`, `docs/reports/`)
- [x] Run controlled ablations on `sfc_epa` (with fluvial inflow + pumps enabled) comparing:
  1. Zero-shot baseline (no fluvial, no pumps, `Tier 0` `5.0 mm/hr`)
  2. Fluvial + pumps + `Tier 0` (`5.0 mm/hr` uniform)
  3. Fluvial + pumps + rate-matched `Tier 1a` (impervious-scaled 2D drainage)
  4. Fluvial + pumps + rate-matched `Tier 1b` (tide-locked outside `polder_mask_source`)
  5. Optional `Tier 2` (if open Palo Alto / East Palo Alto / Menlo Park storm-drain GIS is available)
- [x] Score all variants against `benchmark/sfc_epa_v1` with spatial block bootstrap 95% CIs (`pipeline/08_bootstrap_ci.py`), including live Tier A peak WSE & timing at USGS `11164500` (and NOAA `9414523`) and paired comparisons against the bare-earth null baseline.
- [x] Select the winning `sfc_epa` configuration under the parsimony rules in [`docs/VALIDATION_SPEC.md`](../VALIDATION_SPEC.md) and publish `docs/reports/sfc_epa_v08_pilot_report.md`.

---

## Phase 4: Full Hazard-Mode Matrix, COG Export & Multi-Region Manifest (`docs/DATA_CONTRACTS.md`, `pipeline/04_export_cog.py`)
- [x] Update [`docs/DATA_CONTRACTS.md`](../DATA_CONTRACTS.md) first to define the **multi-region manifest contract** (top-level `regions.json` index pointing to per-region `manifest.json` files with region `id`, `label`, `bounds`, `center`, `zoom`, and `manifest_url`, preserving full backwards compatibility with single-region `manifest.json`) so `web/` mounts all modeled regions concurrently.
- [x] Run the full `sfc_epa` hazard-mode matrix (`Rain Only` [pluvial + fluvial], `Compound`, `Coast Only` × `0 / +1 / +3 / +5 ft` SLR + 4 ARs) on the selected `v0.8` configuration.
- [x] Export all `sfc_epa` `EPSG:3857` COGs (`depth`, `delta`, `synergy`), 3D terrain DEM COG, validation GeoJSONs (including Tier A USGS `11164500` + NOAA `9414523` pins), per-region `manifest.json`, and top-level `regions.json` via `pipeline/04_export_cog.py`.
- [x] Verify representative `sfc_epa` COGs across all modes and metrics with `gdalinfo` (`EPSG:3857`, `LAYOUT=COG`, internal overviews).

---

## Phase 5: Unified Multi-Region Web Viewer & Documentation (`web/`, `docs/`)
- [x] Upgrade `web/index.html` and `web/src/main.js` to a **Unified Multi-Region Map** rendering `sf_citywide` and `sfc_epa` simultaneously:
  - Load `regions.json` (with fallback to single-region `manifest.json`) and mount each region's active scenario COG as its own MapLibre raster source/layer so changing Storm / SLR / Hazard Mode updates all modeled regions together (gracefully hiding any region lacking the active mode, e.g., future inland-only domains in `Coast Only` mode).
  - Add a lightweight **"Jump to" camera preset** (`Bay Overview | San Francisco | San Francisquito / East Palo Alto`) and subtle modeled-domain footprint outlines at low zoom, syncing camera/preset and `#mode=...` state cleanly.
  - Route **Click-to-Query (`locationValues`)** by `[lng, lat]` bounding box to the containing region's COG(s) (and its rain/coast siblings in Compound mode), showing the region label in the popup.
  - Mount each region's available validation overlays on the unified map (e.g., SFPUC Tier B & DataSF in SF; USGS `11164500` stream-gauge pin alongside NOAA tide gauges in Tier A) and display viewport-aware (or combined) summary stats.
- [x] Add JS unit tests (`web/src/*.test.js`) covering multi-region `regions.json` loading, concurrent layer resolution, `[lng, lat]` bbox click-to-query routing, and inland-region mode filtering; verify with `cd web && node --test src/*.test.js && npm run lint && npm run build`.
- [x] Update [`docs/METHODS.md`](../METHODS.md), [`docs/DECISIONS.md`](../DECISIONS.md), [`docs/DATA_SOURCES.md`](../DATA_SOURCES.md), `web/about.html`, and the **unified Bay Area `web/methodology.html`** (broadening scope to the SF Bay Area, adding fluvial/pump formulation, preserving frozen SF `v0.7.1` tables and automated checks, and appending a dedicated San Francisquito / East Palo Alto `v0.8` pilot validation section).

---

## Phase 5b: Tier D Civic 311 Street-Level Validation (`SeeClickFix` + `PaloAlto311`)
- [x] Add `.env.example` template (and `!.env.example` in `.gitignore`) plus authenticated `PaloAlto311` (`PALOALTO_API_KEY` + `PALOALTO_311_GUID`) and unauthenticated Menlo Park `SeeClickFix` API v2 flood/storm-drain fetchers to `pipeline/00_fetch_data.py` with offline unit tests (`tests/test_v08_phase5b_tierd_civic.py`).
- [x] Add city-footprint-matched Tier D civic 311 scoring (`0 m / 25 m / 50 m` capture, lift, `ROC-AUC`) to `pipeline/03_validate_sfc_epa.py` and score `bare_earth` null, zero-shot, `Tier 0`, `Tier 1a`, and `Tier 1b` across `100yr_slr0ft`, `100yr_rain`, and all 4 ARs (`n = 125` valid-land Menlo Park SeeClickFix reports).
- [x] Publish Tier D civic validation results (and PaloAlto311 archive status) in `docs/reports/sfc_epa_v08_pilot_report.md` and `web/methodology.html`.

---

## Phase 5c: Preprint-Grade Methodology Split, Regional Validation Pages, Run Guide & Custom Domain (`web/`, `docs/`, `pipeline/`)
- [x] **Split `web/methodology.html` into a preprint-style multi-region methods paper + per-region validation case studies:**
  - Trim `web/methodology.html` to focus on the general model formulation (terrain hydro-enforcement, SFINCS equations & subgrid, drainage tiers, fluvial inflows & pumped polders, compound/coastal forcing, hazard decomposition, multi-tier validation protocol), a compact **Cross-Region Validation Scorecard**, limitations, disclosure, code/data availability, and unified references (fixing all `v0.7.0` / `v0.7.1` / `v0.8.0` version drift).
  - Add `web/validation/index.html` (lightweight regional validation hub comparing modeled regions and linking to each case study and map preset), `web/validation/sf.html` (full San Francisco ablations, calibration sweeps, holdouts, Phase 3 sensitivities, hazard decomposition, null baseline, combined ranking, and local artifacts), and `web/validation/sfc-epa.html` (San Francisquito Creek / East Palo Alto pilot, zero-shot transfer, separate-MS4 ablations, Tier A USGS `11164500`, Tier D Menlo Park SeeClickFix, and local caveats).
  - Standardize each regional case-study page with a **"Region at a Glance"** domain/infrastructure table (valid land, grid, drainage regime, LiDAR vintage, gauges, modeled vs. omitted local infrastructure, config & frozen benchmark ID), a **Validation Coverage & Control Parity** note, a brief **Dec 31, 2022 historical event walkthrough**, and `<details>` accordions for secondary sensitivity tables.
- [x] **Add dedicated `web/run.html` ("Run Locally / Reproduce") guide:**
  - Document prerequisites (`conda-forge` environment, `deltares/sfincs-cpu` Docker image, manual inputs such as SFEI Bay Shore Inventory), the 5-step pipeline command sequence (`00_fetch_data.py` → `04_export_cog.py`), workstation runtime expectations, local `web/` preview, and how to configure a new Bay Area watershed; link from `methodology.html` (*Code & Data Availability*), `about.html`, and the site footer.
- [x] **Refresh `web/about.html` for multi-region `v0.8.0` & SEO:**
  - Open with a plain-English, search-aligned neighborhood framing (*"what streets in my neighborhood might flood during a storm?"*), move a concise **"How to Use This Map"** quick-start near the top, update the workflow diagram and validation highlights for multi-region SF + San Francisquito / East Palo Alto (including creeks, pumps, and Jump-to presets), and add a **Bay Area Coverage Map** SVG showing Live (`v0.8`), Planned Urban Bay Core (`v0.10`–`v0.14`), and Future (`v1.1+`) corridors.
- [x] **Shared site chrome, 3-column footer, multi-page Vite config & custom domain (`bayareafloodmap.org`):**
  - Add a lightweight build-time Vite HTML partial in `web/vite.config.js` (zero new dependencies) injecting the shared 4-item header (`← Flood Map | About | Methodology | Validation`), compact 3-column doc-page footer (Project / Explore & Docs / Open Science & DOIs), and version string across all static doc entrypoints.
  - Wire `https://bayareafloodmap.org` (and `https://data.bayareafloodmap.org` for R2 COGs) across canonical tags, Open Graph/Twitter metadata, `schema.org` JSON-LD, `web/public/robots.txt`, and an expanded `web/public/sitemap.xml` listing all pages (`index`, `about`, `methodology`, `validation/`, `validation/sf`, `validation/sfc-epa`, `run`).
- [x] **Update `pipeline/check_methodology_numbers.py` & `docs/WEB_SPEC.md`:**
  - Extend `pipeline/check_methodology_numbers.py` so automated metric verification covers both `web/methodology.html` and the split `web/validation/*.html` pages; update `docs/WEB_SPEC.md` to document the multi-page doc architecture.
  - Verify with `conda run -n bay-urban-flood-map python pipeline/check_methodology_numbers.py` and `cd web && node --test src/*.test.js && npm run lint && npm run build`.

---

## Phase 5d: Pre-Release Referee Revision — Creek Over-Spilling Fix (`M1a`), AECOM (2016) Coastal Levels (`M9`) & Methodology Audit (`M1–M11`, `N1–N15`)
- [x] **Diagnose & fix San Francisquito Creek channel over-spilling (`M1a`, release blocker):**
  - Diagnosed root cause: `advection = 1, viscosity = 1, alpha = 0.75` triggered a local-inertial choking instability in the steep incised San Francisquito Creek channel (`+1.56` to `+1.95 m` gauge bias, `3.35 km²` spill on `ar_20230109`).
  - Switched `configs/sfc_epa.yml` to local-inertial mode (`advection = 0, viscosity = 0, alpha = 0.50`) + 5-min `sfincs.obs` (`sfincs_his.nc`, `dthisout_s = 300`): `ar_20230109` (`3,690 cfs`) stays 100% in-bank (`0.000 km²` overbank Stanford–Pope-Chaucer; `USGS 11164500` error `-0.018 m`), and all 4 ARs have `0.25–0.32 m` stage RMSE (`0–15 min` timing error).
  - Completed pump-off isolation (`benchmark/sfc_epa_v1/scores/model_v0.8.0_fluvial_pumpoff_tier1b.json`, `M3`): O'Connor Pump (`5.66 m³/s`) changes domain-wide `100yr_slr0ft` wet area by `0.0001 km²` (`ΔCSI < 0.0001`).
  - *(Held pending Valley Water CPRA datum confirmation)*: Score Valley Water's 39 Dec 2022 HWMs in `benchmark/sfc_epa_v2` once `NAVD88` vs. `NGVD29` is confirmed.
- [x] **Adopt AECOM (2016) 100-year coastal stillwater levels (`M9`) & pin solver/environment (`M11g–h`):**
  - [x] Updated `surge_100yr_m` (and fallback `surge_m`) across all 4 gauges to AECOM (2016) (`1.070 / 1.052 / 1.059 / 1.115 m` above model MHHW → `2.868 / 2.993 / 2.905 / 3.255 m NAVD88`), regenerated all 8 `surge_100yr` tidal CSVs via `00_fetch_data.py`, widened test bound in `tests/test_v07_phase1_hazard_modes.py`, pinned `deltares/sfincs-cpu@sha256:bc36a254...`, and committed `environment-lock.yml`.
  - [x] Re-ran the 4 `sf_citywide` Coast-Only 100-year AECOM surge scenarios (`docs/reports/phase5e_sf_aecom_coast_only.json`).
  - [ ] *(Pre-release COG gate — held until final methodology sign-off)*: Re-run the remaining non-validation `sfc_epa` viewer matrix under final `D0 + n = 0.055 + fixed O'Connor Pump + AECOM surge` and re-export consistent `sfc_epa` + `sf_citywide` COGs (`04_export_cog.py`) before Phase 6 R2 publish so zero viewer layers mix old and new settings (`R10`).

---

## Phase 5e: Second-Round Referee Revision (`R1–R11`, `E1–E10`, `M10–M11`)
- [x] **R1 (Pope-Chaucer Bridge reconciliation & historical stage validation):** Verified actual Pope-Chaucer Bridge coordinates (`574856, 4145861`; 2 m DEM bed `7.19 m`, banks `13.6–14.1 m NAVD88`), added general literature upward-only riparian channel roughness (`waterway_channel_manning_n = 0.055`, `half_width_m = 12.0`; Chow 1959; Arcement & Schneider 1989) in `pipeline/01_prep_terrain.py`, and validated blind against Noble Consultants (2009) Table 4-1 (`Feb 13, 2000`, `Dec 16, 2002`, `Jan 1, 2006`: RMSE `0.51 m`, `-0.29` to `+0.80 m`), plus ran an explicit SFCJPA (2023) `n = 0.065 / 0.050` sensitivity test (`docs/reports/phase5e_r1_historical_pope_chaucer.json`).
- [x] **R2 & R3 (1-factor-at-a-time solver ablation, Froude numbers & SF sensitivity):** Archived 4-way solver ablation on `sfc_epa_ar_20230109` with exact SFINCS Froude numbers (`0.214–0.404` urban channel, `0.521` Sand Hill) and 2-run SF sensitivity (`-0.76%` wet area, `-0.0031` SFPUC filtered CSI) in `docs/reports/phase5e_r2_r3_solver_ablation.json`; removed "out-of-sample transfer" wording for the separately configured creek pilot.
- [x] **R4 (Single adopted creek configuration `D0`):** Ran clean Zero-Shot, Adopted `D0`, Pump-Off, rate-matched `D1a`, and rate-matched `D1b` ablations under final physics (`benchmark/sfc_epa_v1/scores/model_v0.8.0_*.json`, `bootstrap_ci_v0.8.0.json`); confirmed `D0` (`5.0 mm/hr`, compound FEMA CSI `0.2538`, rain+fluvial `0.1961`) outperforms `D1a`/`D1b` and aligned `configs/sfc_epa.yml`, scores, pages, and map disclaimer.
- [x] **R5, R6, R7, R8, R9 (Honest creek reporting, spatial decompositions & O'Connor Pump fix):** Updated `methodology.html` abstract, governing equations, Table 1, Table 2, Limitations, and `validation/index.html` to report the Dec 31, 2022 Crescent Park miss (`HR = 0.19, FAR = 0.94, CSI = 0.05` vs. Valley Water's `0.97 km²` polygon) and the Jan 9, 2023 full-domain breakdown (`0.813` rain/tide + `0.228` in-channel + `0.000` upstream + `0.962 km²` downstream overbank); relocated O'Connor Pump Station 480 m east to the actual Reach 1 levee crossing (`331,281 m³` / `693,283 m³` pumped at `5.66 m³/s`, `docs/reports/phase5e_r6_r7_r9_diagnostics.json`); labeled the 4 ARs as development data with 2000–2006 historical stages as independent checks.
- [x] **R11, E1–E10 & M10–M11:** Rewrote `web/about.html`, `web/index.html`, and `web/src/main.js` click popup for screening-tool framing with prominent dry-area and creek-overtopping warnings; fixed all 10 numerical/reproducibility errors (`E1–E10`); created `pipeline/11_make_report_figures.py` and embedded Figure 1 (`study_areas_overview.png`) and Figure 2 (`sfc_dec2022_comparison.png`); added expected verification outputs to `web/run.html`; extended `pipeline/check_methodology_numbers.py` (`749/749` verified including `about.html`).
- [x] **Rescore existing outputs (`M2, M3, M4, M8`, Minor #7):**
  - Replaced square `maximum_filter` with exact circular disk sampling in `pipeline/03_validate_sfc_epa.py` and `pipeline/10_bootstrap_sfc_epa.py`.
  - Recomputed `sfc_epa` area-matched `bare_earth` null against adopted rain + compound runs with 500 m spatial block bootstrap 95% CIs and chance-corrected ETS; moved FEMA NFHL SFHA to supplementary regulatory comparison.
  - Audited and rescored Menlo Park SeeClickFix (`66` explicit `Flooding`, `3` `Sewer and Stormwater`, `66` unrelated civic) with storm-window filtering, Right-of-Way controls, `bare_earth` null, and paired 500 m block-bootstrap 95% CIs.
  - Updated `pipeline/08_bootstrap_ci.py` to share resampled 500 m blocks across all events in pooled multi-storm bootstraps, committed reproducible `pipeline/10_bootstrap_sfc_epa.py`, and normalized creek NFIP by tract valid-land area (`n = 42` tracts) + 95% CIs.
- [x] **Apply all text, numerical, literature & reproducibility fixes (`N1–N15`, `M1–M11`, `§5`, Minor #1–#11):**
  - Fixed `N1–N15` (including renumbering `sf.html` tables 1–12) and extended `pipeline/check_methodology_numbers.py` (**674/674** verified across `sf.html`, `sfc-epa.html`, `validation/index.html`, and `methodology.html`).
  - Rewrote abstract & title, added implementation-paper purpose statement, expanded Table 1 with departures column, moved SF-specific discussion into `validation/sf.html`, renamed drainage tiers `D0/D1a/D1b/D2` and creek `"Rain + Fluvial"`, fixed `web/run.html` CLI commands/paths/counts + smoke test, reconciled ODbL/SFEI/HydroMT-SFINCS licenses in `methodology.html` and `docs/DATA_SOURCES.md`, and added all 14 missing references (`§5.1–5.2`).

---

## Phase 6: Cloudflare R2 (`v0.8.0/`), Pages Publish (`bayareafloodmap.org`) & Zenodo DOI Release
- [ ] Upload `sfc_epa` COGs, GeoJSONs, per-region `manifest.json`, and top-level `regions.json` to Cloudflare R2 under `v0.8.0/` (`deploy/upload_r2.sh`) served via `https://data.bayareafloodmap.org` and update `latest.json` (keeping `sf_citywide` `v0.7.0/` assets intact/linked).
- [ ] Attach `bayareafloodmap.org` to Cloudflare Pages (with 301 redirect from `bay-urban-flood-map.pages.dev/*` → `https://bayareafloodmap.org/*` so `v0.7.0` Zenodo links stay live), deploy `web/`, and verify live HTTP `Range` / CORS streaming with both San Francisco and San Francisquito / East Palo Alto visible simultaneously across all three hazard modes, plus all doc/validation pages and `sitemap.xml`.
- [ ] Update `CITATION.cff` (`version: "0.8.0"`, `url: "https://bayareafloodmap.org"`, updated release date & abstract) and publish new **Zenodo Dataset** version (`v0.8.0` under Concept DOI [`10.5281/zenodo.25041526`](https://doi.org/10.5281/zenodo.25041526)) + frozen `benchmark/sfc_epa_v1` archive (`CC BY 4.0`, no raw SFEI/OSM vectors).
- [ ] Maintainer cuts `v0.8.0` (`--prerelease`) GitHub Release on `main` linking `docs/plan/PLAN_V08.md` and `docs/reports/sfc_epa_v08_pilot_report.md` (minting the `v0.8.0` Zenodo Code DOI under Concept DOI [`10.5281/zenodo.25042164`](https://doi.org/10.5281/zenodo.25042164)) and updates `README.md` (`v0.8.0` header, `bayareafloodmap.org` link, `sfc_epa` scenarios & validation summary, unified multi-region map, and DOI badges) and `web/methodology.html`.

---

## Exit Criteria
- `pipeline/00_fetch_data.py`, `01_prep_terrain.py`, and `02_build_sfincs.py` run cleanly for `configs/sfc_epa.yml` with upstream creek discharge (`sfincs.dis`/`sfincs.src`) and `pump` structures, covered by passing offline `pytest` unit tests.
- Zero-shot spatial transfer baseline and separate-MS4 ablations are scored against frozen `benchmark/sfc_epa_v1` (including live Tier A USGS `11164500` validation and bare-earth null baseline) and published in `docs/reports/sfc_epa_v08_pilot_report.md`.
- All `sfc_epa` COGs pass `gdalinfo` checks (`EPSG:3857`, `LAYOUT=COG`) and `web/` passes `node --test`, `npm run lint`, and `npm run build` with both San Francisco and San Francisquito / East Palo Alto verified live on the unified multi-region map.
