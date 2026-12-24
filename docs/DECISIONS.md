# DECISIONS.md — Architecture & Design Rationale

This file records *why* key architectural choices were made so future contributors and coding agents do not re-litigate or drift from them.

## 1. Standalone Repository First
- **Decision:** Build and publish `bay-urban-flood-map` as a standalone experimental project.
- **Why:** Shipping an experimental hydrodynamic model separately from official sources allows open iteration, public validation scores, and transparent caveats without risking credibility of official sources.
- **Graduation Path:** Validate standalone → produce as an external resource → optionally consume published COG/PMTiles endpoints as an opt-in Bay Area regional layer once calibrated.

## 2. 2D Rain-on-Grid (SFINCS) Over Fill-Sink or 1D Pipe Models
- **Decision:** Use **Deltares SFINCS** (2D reduced-physics compound flood solver with 1m–2m subgrid terrain) and approximate underground storm drains with a calibrated uniform drainage subtraction rate.
- **Why:**
  - *Why not a DEM fill-sink map?* Raw LiDAR depression maps generate massive false positives at unburned highway bridges/culverts and completely miss pumped polders.
  - *Why not a full 1D–2D pipe model?* Across the 9-county Bay Area, underground storm drain ownership is fragmented across 101 cities and 9 county flood control districts, with widespread gaps in pipe invert elevations and CAD/PDF-only records.
  - *Why SFINCS?* Runs coupled pluvial + tidal simulations in minutes on local workstation hardware while capturing curb-level overland pooling and tidal tailwater lock.

## 3. Fixed Water-Level Increments (`0 / +1 / +3 / +5 ft`)
- **Decision:** Simulate fixed water-level increments and map them to 2024 California OPC Sea Level Rise Guidance (Intermediate and Intermediate-High) in metadata and UI labels.
- **Why:** State SLR projections update roughly every five years. Hardcoding "2050" or "2100" into raster filenames makes the dataset go stale; fixed foot increments remain durable and align directly with NOAA, BCDC, and USGS CoSMoS viewers.

## 4. Two-Stage Validation Strategy
- **Decision:** Validate in two distinct phases: (1) San Francisco against SFPUC's 100-Year Storm Flood Risk Map, then (2) a flatland, bay-margin MS4 watershed against real-storm observations (311 flooded-street logs, CHP/Caltrans closures, county OneRain gauges).
- **Why:** San Francisco is an ideal sandbox for verifying terrain hydro-enforcement and baseline drainage subtraction, *but* SF operates a combined sewer system and SFPUC's December 2024 disclaimer describes storm-only flooding (excluding Bay/Pacific inundation, though its 2019 disclaimer noted SLR/surge assumptions). Stage 2 is strictly required to validate separate MS4 drainage and tidal backwater mechanics.

## 5. v0.1 SF Benchmark Calibration Baseline (Phase 3)
- **Decision:** Update `configs/sf_benchmark.yml` baseline defaults from `drainage_rate_mm_hr: 15.0` / `manning_n_paved: 0.020` to `drainage_rate_mm_hr: 5.0` / `manning_n_paved: 0.030` (`validation_summary.json`).
- **Why:**
  - *Sweep performance:* On the `sf_100yr_slr0ft` benchmark (`144.0 mm` 24-hr NOAA Atlas 14 storm, `>= 0.1524 m` threshold over land `>= 0.5 m` NAVD88), `15.0 mm/hr` subtracted ~88% of total rainfall (`17.30 mm` net runoff), yielding `HR=0.0735`, `FAR=0.6196`, `CSI=0.0656`. Lowering uniform drainage subtraction to `5.0 mm/hr` (`47.40 mm` net runoff) with `manning_n_paved=0.030` increased Hit Rate 4x (`0.3047`), reduced FAR (`0.5065`), and increased CSI 3.5x (`0.2321`).
  - *Structural score ceiling (do not overfit):* SFPUC 100-year polygons snap to full parcels (including building footprints), whereas the 1 m hydro-enforced DEM bumps buildings `+3.0 m` so ponding stays in street corridors. Combined with unmodeled spatial variation between older combined-sewer bowls and modern separated-sewer fill (e.g., Mission Bay, the largest false-positive cluster at `104,800 m²`), pixel-level CSI is expected to stay modest without artificial highway-dam artifacts.

## 6. Three-Tier Progressive Drainage Architecture (v0.2 Baseline vs. v0.4+)
- **Decision:** Keep **Tier 0** (`drainage_rate_mm_hr: 5.0` uniform baseline) as the San Francisco `sf_citywide` default after the v0.4 Phase 2 ablation (and confirmed in v0.6 Phase 2B), while retaining **Tier 1a/1b** (`netamprfile`, including `--mean-rate-matched`) and **Tier 2** (`storm_drain_source`) as opt-in capabilities for **v0.8** East/South Bay separate-MS4 watersheds.
- **Architecture:**
  - **Tier 0 — Uniform Baseline (v0.1 / v0.2 / v0.4 / v0.6 / v0.7 SF default):** Subtracts a calibrated uniform rate (`5.0 mm/hr`) from rainfall (`sfincs.prp`) while preserving SCS Curve Number soil infiltration. Confirmed optimal on San Francisco citywide (`CSI = 0.1999`, Alemany `0.4157`, SOMA `0.3591`; 311 `0 m` lift `3.59x`, `25 m` `AUC = 0.6715`).
  - **Tier 1a/1b — Universal Bay-Wide Physical Proxy (`--drainage-tier tier1a|tier1b`):** Uses only datasets already fetched across all 9 Bay Area counties (**DEM + NOAA tide + NLCD imperviousness/landcover**) to generate a 2D gridded net rainfall NetCDF (`netamprfile`, keeping SCS CN intact). In v0.4 Phase 2 ablation on SF, `2–10 mm/hr` NLCD scaling over-abstracted dense SF urban bowls (`CSI 0.1999 -> 0.1137`, `25 m AUC 0.6715 -> 0.6483`), and even mean-rate-matched `Tier 1a/1b` (`5.0 mm/hr` urban mean) still starved SF's combined-sewer bowls in v0.6 Phase 2B (`CSI 0.1953 -> 0.1689`), so it remains opt-in for separate-MS4 Bay-margin basins in v0.8.
  - **Tier 2 — Optional Municipal Infrastructure Override (`domain.storm_drain_source`):** Opt-in municipal storm-drain/pump GIS enrichment (`null` by default); provenance is tracked via `drainage_tier` in `manifest.json`.

## 7. Peer-Reviewed Scholarly Literature Foundation & Controlled Ablation Gate
- **Decision:** Ground every v0.4+ modeling component in peer-reviewed coastal/urban compound flood literature (`Eilander et al., 2023`; `Leijnse et al., 2021`; `van Ormondt et al., 2025`; `Schubert & Sanders, 2012`; `Bates et al., 2021`; `Nederhoff et al., 2021`; `Agonafir et al., 2022`; `Lerma et al., 2025`), explicitly separate experimental heuristics (e.g., Tier 1b tide-locked outfall attenuation), and gate every change behind a controlled one-factor-at-a-time ablation against the frozen v0.2 baseline (`docs/reports/sf_v02_vs_v04_ablation.md`).
- **Why:** Prevents ad-hoc tuning or complexity creep (e.g., adopting `10 m` quadtree or Tier 1a/1b unconditionally when uniform `20 m` + Tier 0 scores better on SF citywide) and keeps experimental extensions clearly labeled until proven on target watersheds.

## 8. NOAA MRMS 1 km Gridded QPE for Historical Hindcasts
- **Decision:** Adopt hourly **NOAA MRMS `MultiSensor_QPE_01H_Pass2`** (`1 km` gauge-corrected radar QPE via `netamprfile`) as the default rainfall forcing for historical AR hindcasts (`rain_source: "mrms"`), while keeping Open-Meteo single-point rainfall as the apples-to-apples v0.2 control and NOAA Atlas 14 hyetographs for design storms.
- **Why:** Single-point Open-Meteo smears localized convective AR rain bands and orographic gradients uniformly across SF. In our 4-AR ensemble ablation (`1,535` DataSF 311 points), MRMS QPE improved ensemble-mean `25 m` capture from `27.03%` to `36.95%` (`+9.92 pp`), `25 m` lift from `0.819x` to `1.251x`, and `25 m ROC-AUC` from `0.5629` to `0.5888` (`50 m` capture `38.91% -> 57.30%`), rescuing moderate events like Jan 9, 2023 (`0.0% -> 34.7%` at `25 m`).

## 9. v0.6 Phase 2A Terrain QA & Phase 2B Anti-Overfitting Calibration Retention Decision
- **Decision:** Retain **Phase 2A reproducible terrain QA fixes + frozen v0.4 physics** (`20 m / 2 m`, `Tier 0` `5.0 mm/hr` uniform drainage, `AMC-II`, 4-gauge Bay tides, NOAA MRMS 1 km QPE) as the **frozen v0.6 SF defaults**, and promote the out-of-sample validated **Nov 22, 2024 AR (`ar_20241122`)** into public Phase 3 COG exports (keeping sub-threshold `ar_20240204` as a documented holdout).
- **Why:**
  - *Reproducible terrain QA (Phase 2A):* Excluding covered mall skybridge segments at Winston Dr / Stonestown Galleria (`carve_exclude_osm_ids: [35156816, 35156817]`) and adding `manual_underpass_cuts` in `configs/sf_citywide.yml` eliminated artificial trench artifacts with zero regression across Tiers A–E.
  - *Anti-overfitting calibration gate (Phase 2B, `docs/reports/sf_v06_calibration_report.md`):* Under `docs/VALIDATION_SPEC.md` §3.4, neither **Candidate 1** (`AMC-II -> AMC-III` via 5-day prior MRMS `> 28.0 mm`; improved Tier D 311 `AUC` by only `+0.0057 < +0.01` while regressing Tier C `AUC` `0.5755 -> 0.5711`) nor **Candidate 2** (mean-rate-matched `Tier 1a/1b` at `5.0 mm/hr` urban mean; starved dense combined-sewer bowls, dropping SFPUC `CSI` `0.1953 -> 0.1689`) cleared the 3-AR calibration gate.
  - *Out-of-sample holdout validation:* On the untouched `ar_20241122` holdout (`536` 311 pts, `50` Tier C pts), the frozen v0.6 defaults achieved `57.09%` Tier D `25 m` capture (`1.684x` lift, `0.6285` `ROC-AUC`), `46.00%` Tier C `25 m` capture (`0.5753` `ROC-AUC`), and Tier A `RMSE = 0.0013 m`.

## 10. v0.6.1 Methodology Audit, Rescore & Versioned R2 Hosting
- **Decision:** Keep the frozen `v0.6` SF physics (`5.0 mm/hr` Tier 0) unchanged after the `v0.6.1` rescore and sensitivity analyses ([`docs/reports/sf_v061_rescore_report.md`](reports/sf_v061_rescore_report.md), [`docs/reports/sf_v061_phase3_report.md`](reports/sf_v061_phase3_report.md)), adopt street right-of-way controls as primary for Tiers C & D, relabel design runs as coincident stress scenarios, and publish R2 assets under immutable `<version>/` prefixes fronted by an unversioned `latest.json` pointer.
- **Why:**
  - *Drainage-rate sweep (`2.5–20.0 mm/hr`):* Skill across Tiers B/C/D is roughly flat across `2.5–5.0 mm/hr` (`5.0 mm/hr` maximizes filtered SFPUC `CSI = 0.2344`, Tier D lift `1.519x`, and Tier C `AUC = 0.5876`) and collapses at `>= 10.0 mm/hr`, confirming `5.0 mm/hr` as an effective screening parameter rather than physical SSIP pipe capacity (`10.84 mm/hr` mean / `~18.3 mm/hr` peak hour).
  - *Validation rigor:* Replacing valid-land random controls with street right-of-way controls removes building-footprint bias from 311/Tier C lift & `ROC-AUC`; adding the SFPUC deep-and-contiguous filter (`>= 5,574 m²`) and `wppz-u2hi` depth comparison (`r = 0.7393` mutually wet) isolates meaningful ponding from isolated cells; Groundsource (`37/41` positive, `0.0` specificity) is restricted to storm-date discovery.
  - *Immutable R2 version prefixes (`deploy/upload_r2.sh`, `web/src/dataUrls.js`):* Uploading COGs, overlays, and `manifest.json` under `<version>/` (`max-age=31536000, immutable`, write-once) with a short-TTL `latest.json` pointer (`max-age=300`) prevents stale CDN/browser cache mismatches across releases and lets Zenodo/archived builds pin `VITE_DATA_VERSION`.

## 11. v0.7 Hazard Mode Separation (Rain-Only, Coast-Only & Compound)
- **Decision:** Split the single compound-only workflow into three explicit, decomposable hazard modes — **Rain Only**, **Compound** (default), and **Coast Only** — on the exact same frozen `v0.6` Phase 2A terrain and physics before minting the project's first permanent Zenodo Code + Dataset DOIs (`v0.7.0`).
- **Why:**
  - *Inland scalability & physical coastal boundaries:* Inland Bay Area cities (e.g., San Jose, Walnut Creek, Livermore) have no tidal boundary and require `msk = 3` open outflow (`tide_gauges: []`, `slr: null`). For coastal domains (San Francisco), holding `msk = 2` at constant gauge **Mean Sea Level (`MSL`)** keeps the Bay physically filled so tidal creek mouths (Islais Creek, Mission Creek) do not experience artificial free-fall drawdown while causing zero coastal overtopping (*Eilander et al., 2023*).
  - *Like-for-like Tier B benchmark:* Because SFPUC's December 2024 disclaimer describes storm-only flooding and excludes Bay/Pacific inundation (whereas its 2019 disclaimer noted SLR/surge assumptions), shifting Tier B primary scoring to `100yr` **Rain Only** (`raw CSI = 0.2139`, filtered `CSI = 0.2626`) provides the closest like-for-like pluvial comparison and removes shoreline false alarms while retaining `100yr_slr0ft` compound (`0.1953` / `0.2344`) alongside for `v0.6.1` continuity.
  - *Transparent SLR & compound synergy attribution:* Adding **Coast Only** runs for both **Winter Storm Tide** (`MHHW + 0.35 m`, matching compound design runs 1:1) and **100-Yr Extreme Coastal Surge** (NOAA CO-OPS 1% AEP stillwater from *Zervas, 2013* & FEMA SF Bay Area Coastal Study) lets users isolate dry-day coastal flooding, SLR deltas, and nonlinear **Compound Interaction Synergy** $\max(0,\; d_{\text{compound}} - \max(d_{\text{rain}}, d_{\text{coast}}))$ (*Grimley et al., 2025*). Centering **`Compound`** between **`Rain Only`** and **`Coast Only`** in the web viewer's segmented toggle visually communicates that Compound combines the two, while inland-only manifests automatically lock/hide coastal modes.

### 10. Unified Multi-Region Map & Separate Region Benchmarks (`v0.8`)
- **Decision:** Render all modeled Bay Area watersheds (`sf_citywide`, `sfc_epa`, and future `v1.0` domains) **simultaneously** on one unified MapLibre canvas via `regions.json` (with lightweight "Jump to Region" camera presets, low-zoom domain outlines, and `[lng, lat]` bbox-routed click-to-query), keep `benchmark/sf_v1` frozen and untouched while freezing a separate `benchmark/sfc_epa_v1` (with Bay-connected MHHW + OSM wetland exclusion from day 1), and maintain one unified Bay Area `web/methodology.html`.
- **Rationale:**
  - *No artificial map walls:* Users comparing San Francisco and East Palo Alto / San Francisquito Creek can pan freely across the Bay and toggle Storm / SLR / Hazard Mode across all regions at once without losing context to a hard region switcher.
  - *Clean regional benchmarking:* Keeping `benchmark/sf_v1` immutable preserves Zenodo reproducibility (`10.5281/zenodo.25045446`) and all 597 automated SF methodology checks while allowing `sfc_epa_v1` to adopt improved wetland/MHHW masking (`#90`) and live USGS `11164500` stream-gauge validation from day 1.
