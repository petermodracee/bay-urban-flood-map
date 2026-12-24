# PLAN_V09.md — Mid-Peninsula CPRA Ground Truth, Tier 2 Ablation, Figures, Exposure & Bay-Margin Physics Stabilization

**Goal:** Stabilize the physics, automated QA, visual validation, and exposure analytics on San Francisco (`sf_citywide`) and San Francisquito Creek / East Palo Alto (`sfc_epa`) *before* scaling across the remaining Bay Area corridors in `v0.10`–`v0.14`. `v0.9.0` integrates the standalone Zenodo `CC0` Mid-Peninsula CPRA dataset ([#115](https://github.com/petermodracee/bay-urban-flood-map/issues/115) / [#116](https://github.com/petermodracee/bay-urban-flood-map/issues/116)), runs the first real 3-city `Tier 2` storm-drain GIS ablation and pump-off isolation check, adds `10 m` creek quadtree refinement and automated post-run FP cluster QA ([#91](https://github.com/petermodracee/bay-urban-flood-map/issues/91)), upgrades Bay-margin physics with InSAR vertical land motion (VLM / subsidence) and joint rain–surge probability, and delivers reusable case-study figures and building/population exposure summaries (plus the viewer neighborhood stats panel).

---

## Design Decisions Locked In

1. **Freeze Physics After `v0.9.0`:** Keeping the core solver formulation stabilized after `v0.9.0` lets `v0.10`–`v0.14` (San Mateo, Santa Clara, Inner East Bay, South Alameda / West Contra Costa, Marin) run as clean out-of-sample corridor rollouts rather than per-county re-tuning.
2. **Standalone `CC0` CPRA Provenance (`#115`):** Cleaned CPRA public records (zero PII, standardized schemas, `PROVENANCE.md`, `SHA256SUMS`) are published as an independent Zenodo `CC0` deposit so `pipeline/00_fetch_data.py` stays 100% public and unauthenticated.
3. **Immutable Benchmarks:** Keep `benchmark/sf_v1` and `benchmark/sfc_epa_v1` untouched; freeze `benchmark/sfc_epa_v2` when adding the new CPRA Tier A/B/C/D ground-truth layers.
4. **Reusable Multi-Region Pipelines:** Build the case-study figure generator, exposure/equity pipeline, and post-run FP cluster classifier to operate on any `configs/<region>.yml` so `v0.10`–`v1.0` regions inherit them automatically.

---

## Phase 1: Mid-Peninsula CPRA `CC0` Integration & Full 5-Tier Validation (`#115`, `#116`)
- [ ] Complete PII scrubbing, schema standardization (`EPSG:4326`/`EPSG:26910` + `NAVD88`), `PROVENANCE.md`, and standalone Zenodo `CC0` publish for the 5 Mid-Peninsula CPRA requests + self-service Valley Water ALERT hydrographs ([#115](https://github.com/petermodracee/bay-urban-flood-map/issues/115)).
- [ ] Wire permanent Zenodo `CC0` download URLs into `configs/sfc_epa.yml` and `pipeline/00_fetch_data.py` (with offline `pytest` unit tests) and freeze `benchmark/sfc_epa_v2`.
- [ ] Complete full 5-tier validation in `pipeline/03_validate_sfc_epa.py` and `pipeline/03_validate_sf.py`:
  - **Tier A (Field HWMs & Downstream Gauges):** Score `ar_20221231` WSE against Valley Water/SFCJPA field-surveyed HWMs (RMSE, bias, MAE in `NAVD88`) and downstream ALERT gauges (`Pope-Chaucer Bridge`, `Hwy 101 / Baylands`).
  - **Tier B (Observed Breakout Extent):** Score `ar_20221231` against observed Dec 31, 2022 flood inundation/breakout polygons (CSI, HR, FAR) alongside FEMA NFHL SFHA.
  - **Tier C (Caltrans District 4 Roadway Closures):** Score highway/underpass/ramp flooding closures (`US-101`, `I-280`, `SR-84`, `SR-82`) across both `sf_citywide` and `sfc_epa` (`25 m / 50 m` capture, lift, `ROC-AUC`).
  - **Tier D (3-City Civic 311):** Combine Palo Alto 311 + East Palo Alto Public Works + Menlo Park SeeClickFix for full-domain street-level pluvial validation across all three municipalities.

---

## Phase 2: First 3-City `Tier 2` Storm-Drain Ablation & Pump-Off Isolation Check (`pipeline/`)
- [ ] Merge Palo Alto + East Palo Alto + Menlo Park storm-drain pipe/inlet/outfall GIS layers into `storm_drain_source` and run a controlled ablation of **`Tier 2` (inlet/pipe density)** vs. **`Tier 0` (`5.0 mm/hr` uniform)** against `benchmark/sfc_epa_v2` under `docs/VALIDATION_SPEC.md` parsimony rules ([#116](https://github.com/petermodracee/bay-urban-flood-map/issues/116)).
- [ ] Run a **pump-off isolation diagnostic** (`Fluvial + Tier 0`, O'Connor Pump Station disabled) on `sfc_epa` to cleanly separate upstream creek-inflow gain from pumped-polder impact in the ablation table.

---

## Phase 3: `10 m` Creek Quadtree Refinement & Automated Post-Run QA (`#91`)
- [ ] Enable local **`10 m` quadtree refinement** along incised creek corridors (starting with San Francisquito Creek) to resolve the `+1.2` to `+1.9 m` canyon-mouth injection-cell stage bias at USGS `11164500`, and verify runtime/accuracy tradeoff on `deltares/sfincs-cpu`.
- [ ] Implement the **automated post-run false-positive (FP) cluster classifier** (second half of [#91](https://github.com/petermodracee/bay-urban-flood-map/issues/91)) to flag uncarved bridges, residual DEM spikes, and isolated ponding artifacts across any region before scaling to `v0.10`–`v1.0`.

---

## Phase 4: Bay-Margin Physics Upgrades — InSAR VLM (Subsidence) & Joint Rain–Surge Probability (`pipeline/`, `configs/`, `docs/`)
- [ ] **InSAR Vertical Land Motion (VLM / Subsidence):** Ingest published Bay Area InSAR VLM rate grids (Shirzaei & Bürgmann, 2018; Govorčin et al., 2025) to apply spatially varying local relative SLR offsets rather than uniform Bay-wide SLR increments, documenting provenance in `docs/DATA_SOURCES.md` and `docs/METHODS.md`.
- [ ] **Joint Rain–Surge Probability:** Estimate empirical rain–surge dependence from multi-decade Bay Area precipitation + NOAA CO-OPS tide-gauge records (Wahl et al., 2015; Moftakhari et al., 2017; Gori & Lin, 2022) to characterize joint return periods for compound design scenarios (and quantify how coincident stress scenarios compare against empirically coupled design events).
- [ ] Add fast offline `pytest` unit tests for VLM offset raster math and joint rain–surge marginal/copula calculations.

---

## Phase 5: Reproducible Case-Study Figures, Exposure/Equity Analytics & Viewer Stats Panel (`pipeline/`, `web/`)
- [ ] Build a reproducible **case-study figure generator** (`pipeline/09_make_figures.py` → `web/public/figures/`) producing lightweight, publication-ready PNG/WebP figures for any configured region:
  - Study Area & Boundary Map (terrain, domain boundary, gauges, SFEI levees, pumps)
  - Tier B Spatial Error Map (Hit / Miss / False Alarm)
  - Observed vs. Modeled Stage Hydrographs (e.g., USGS `11164500` & ALERT gauges on Dec 31, 2022 & Jan 9, 2023)
  - Hazard Mode / Compound Synergy Map (contrasting SF pluvial dominance vs. SFC/EPA bay-margin compound synergy)
- [ ] Build a reusable **exposure & equity summary script** computing flooded valid-land area, exposed building footprints, and census-tract population/income-tercile exposure by hazard mode (`Rain Only` / `Coast Only` / `Compound`) and SLR increment (`0 / +1 / +3 / +5 ft`).
- [ ] Embed the generated figures and exposure tables into `web/validation/sf.html` and `web/validation/sfc-epa.html`, and add the **Neighborhood Summary Stats Panel** to the `web/` interactive viewer.

---

## Phase 6: Reports, R2/Pages Publish (`bayareafloodmap.org`) & `v0.9.0` Zenodo Release
- [ ] Publish `docs/reports/v09_cpra_tier2_and_physics_report.md`, update `web/methodology.html`, `web/validation/sf.html`, `web/validation/sfc-epa.html`, and `web/about.html`, and verify with `pytest`, `ruff`, `check_methodology_numbers.py`, `node --test`, `npm run lint`, and `npm run build`.
- [ ] Upload `v0.9.0/` assets to Cloudflare R2 (`data.bayareafloodmap.org`), deploy `web/` to `bayareafloodmap.org`, update `CITATION.cff`, publish the `v0.9.0` Zenodo Dataset & `benchmark/sfc_epa_v2` archive, and cut the `v0.9.0` (`--prerelease`) GitHub Release.
- [ ] Submit Wave-2 CPRA requests for `v0.10` (**OneShoreline**) and `v0.11` (**Valley Water**) per the tracker in `docs/plan/ROADMAP.md`.

---

## Exit Criteria
- `benchmark/sfc_epa_v2` is scored across all 5 tiers using the public Zenodo `CC0` CPRA deposit (`#115`/`#116`), with `Tier 2` storm-drain GIS and pump-off ablations documented under `docs/VALIDATION_SPEC.md` parsimony rules.
- `10 m` creek quadtree, `#91` post-run FP cluster QA, InSAR VLM, and joint rain–surge probability are implemented, unit-tested, and documented in `docs/METHODS.md` and `web/methodology.html`.
- Both `web/validation/sf.html` and `web/validation/sfc-epa.html` include reproducible figures and exposure summaries, and the `web/` neighborhood summary stats panel passes `node --test`, `npm run lint`, and `npm run build`.
