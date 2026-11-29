# METHODS.md — Scientific Methodology & Reference Formulation

This document is the living scientific methodology reference for `bay-urban-flood-map`. It explains what each peer-reviewed source contributes to the pipeline, documents the exact formulations and parameters used in the frozen **v0.2** San Francisco baseline, **v0.4** upgrades, **v0.6** anti-overfitting calibration ([`docs/reports/sf_v06_calibration_report.md`](reports/sf_v06_calibration_report.md)), and **v0.7** hazard mode separation ([`docs/reports/sf_v07_hazard_decomposition_report.md`](reports/sf_v07_hazard_decomposition_report.md)), and distinguishes mitigable model limitations from structural 2D-modeling boundaries. For the 5-tier multi-source validation protocol (`v0.5+`), see [`docs/VALIDATION_SPEC.md`](VALIDATION_SPEC.md).

For operational pipeline contracts and CLI stages, see [`docs/MODEL_SPEC.md`](MODEL_SPEC.md). For upstream data licenses and provenance, see [`docs/DATA_SOURCES.md`](DATA_SOURCES.md).

---

## 1. Modeling Scope & Literature Provenance

`bay-urban-flood-map` is a **screening-level 2D overland pooling and compound sea level rise (SLR) flood hazard model** for the San Francisco Bay Area. It fills the gap between coastal bathtub SLR viewers (which omit rainfall runoff) and FEMA riverine/coastal floodplains (which omit localized urban pluvial ponding). Outputs must not be used as parcel-exact engineering design depths or regulatory FEMA determinations.

### Peer-Reviewed Literature Contribution Map
Each component of the pipeline is derived from—or benchmarked against—specific peer-reviewed methods, while clearly separating established literature from our own experimental extensions:

| Component | Source & Citation | What Is Derived From It | Status |
| --- | --- | --- | --- |
| **Automated model assembly** | `Eilander et al. (2023)` | Reproducible `HydroMT-SFINCS` clipping, reprojection, forcing assembly, and multi-event hindcast validation protocol | Implemented (`02_build_sfincs.py`, 4-AR ensemble in **v0.4**, 5-AR cal/holdout in **v0.6**) |
| **Reduced-physics compound solver** | `Leijnse et al. (2021)` | 2D local-inertial shallow-water equations with advection/viscosity, coupled rain + tide boundaries, and quadtree mesh refinement | Implemented (`v0.2` regular grid; `--quadtree` `40 m → 10 m` opt-in in **v0.4**) |
| **Subgrid topography & friction** | `van Ormondt et al. (2025)` | Exact subgrid volume–depth and wet-area conveyance lookup tables (`sfincs.sbg`) mapping `2 m` terrain onto `20 m` cells | Implemented (`v0.1`/`v0.2`) |
| **Urban building representation** | `Schubert & Sanders (2012)` | Building block-out (`+3.0 m` elevation bump + elevated roughness) to route runoff along street corridors rather than inside buildings | Implemented (`01_prep_terrain.py`) |
| **Upscaled 2D urban raster concepts** | `Sanders & Schubert (2019)` | Fine-scale urban storage/conveyance retention and simplified drainage abstraction concepts for fast regional raster inundation | Conceptual design reference |
| **2D urban drainage proxy** | `Wing et al. (2017)` | Design-standard 2D urban drainage abstraction (with project-specific **NLCD imperviousness** scaling in Tier 1a) instead of unobtainable 1D pipe-invert GIS | Implemented (`--drainage-tier tier1a`, `--mean-rate-matched`); SF default remains Tier 0 (`5.0 mm/hr` effective parameter) after v0.4 & v0.6 ablations |
| **Tide-locked outfall heuristic** | *Experimental extension* | Attenuating Tier 1a 2D drainage capacity as `(DEM - tide(t)) -> 0` (excluding pumped polders) | Implemented (`--drainage-tier tier1b`, **v0.4**); opt-in for **v0.8+** MS4s |
| **SF Bay tidal amplification** | `Nederhoff et al. (2021)` | Spatially varying estuarine water levels (tidal amplification toward South Bay + surge) via multi-gauge NOAA CO-OPS interpolation | **Retained (`v0.4`)** 4-gauge `sfincs.bnd`/`sfincs.bzs` (`9414290`, `9414750`, `9414863`, `9414523`) |
| **Extreme coastal stillwater (1% AEP)** | `Zervas (2013)` (NOAA Tech. Rep. NOS CO-OPS 067); FEMA SF Bay Area Coastal Study | Published 100-yr (1% AEP) extreme stillwater levels per primary NOAA gauge (`9414290`, `9414750`, `9414863`) and tidal-amplification scaling for secondary gauges (`9414523`) | Implemented (`surge_100yr` Coast-Only tier in **v0.7**) |
| **Compound hazard decomposition & synergy** | `Grimley et al. (2025)`; `Eilander et al. (2023)` | Separating Rain-Only (`constant_msl`), Coast-Only (`rain: null`), and Compound runs to quantify nonlinear interaction synergy $\max(0,\; d_{\text{compound}} - \max(d_{\text{rain}}, d_{\text{coast}}))$ and driver attribution | Implemented (`v0.7` pipeline, validation & web viewer) |
| **Gridded radar-gauge QPE** | NOAA MRMS (`MultiSensor_QPE_01H_Pass2`) | `1 km` hourly gauge-corrected radar precipitation (`netamprfile`) resolving convective AR rain bands and orographic gradients | **Retained (`v0.4`)** for historical AR hindcasts (`rain_source: "mrms"`) |
| **311 crowdsourced validation** | `Agonafir et al. (2022)`; `Lerma et al. (2025)` | Using geo-located municipal 311 flood complaints with buffer capture, control sampling, and `ROC-AUC` to validate urban pluvial models | Implemented (`03_validate_sf.py`, 5-AR cal/holdout ensemble in **v0.6**) |

---

## 2. Study Domain, Coordinate Systems & Core Data Sources

All terrain processing, hydrodynamic modeling, and raster scoring are performed strictly in:
- **Horizontal CRS:** `EPSG:26910` (NAD83 / UTM Zone 10N, meters)
- **Vertical Datum:** `NAVD88` (meters)
- **Web Export CRS:** `EPSG:3857` (Web Mercator) Cloud Optimized GeoTIFFs (COGs)

Core datasets (full citations and licenses in [`docs/DATA_SOURCES.md`](DATA_SOURCES.md)):
- **Topobathy DEM:** USGS 3DEP 1 m–2 m LiDAR DEM (`NAVD88`).
- **Shoreline Defenses:** SFEI San Francisco Bay Shore Inventory (`SFBayShoreInventory_SFEI_2016_0`, `Z_Mean` crest elevations).
- **Urban Features:** OpenStreetMap roads/rail (`bridge`, `tunnel`, `layer`) and DataSF / OSM building footprints.
- **Land Cover & Soils:** USGS Annual NLCD (land cover + % imperviousness) and USDA SSURGO Hydrologic Soil Groups (`HSG` A–D).
- **Hydrometeorology & Validation:** NOAA Atlas 14 Vol. 6 IDF depths & temporal distributions, NOAA MRMS 1 km hourly radar-gauge QPE (`MultiSensor_QPE_01H_Pass2`, default for historical ARs), Open-Meteo archive hourly rainfall (v0.2 control), 4-gauge NOAA CO-OPS Bay tide network (`9414290`, `9414750`, `9414863`, `9414523`), SFPUC 100-Year Storm Flood Risk Map (`jzu3-4yxp`) & Flood Elevations (`wppz-u2hi`), DataSF 311 flooding service requests, DataSF DEM / SFFD dispatches, and OpenFEMA NFIP claims.

---

## 3. Terrain Hydro-Enforcement & Urban Feature Representation

Raw LiDAR DEMs contain elevated bridge decks and smoothed coastal berms that block 2D overland flow. `pipeline/01_prep_terrain.py` and `pipeline/04_export_cog.py` apply the following deterministic steps at `2 m` subgrid resolution (`1 m` in v0.1):

1. **Building Block-Out (`Schubert & Sanders, 2012`):**
   Following Schubert & Sanders' *building block-out (BB)* treatment, building footprints are raised by `+3.0 m` (`building_handling: "elevation_bump"`) and assigned elevated roughness (`n = 0.30`), preventing artificial ponding inside structures and forcing runoff along street corridors.
2. **Open-Bridge Hydro-Enforcement & SFINCS Drainage Culverts (`01_prep_terrain.py`, `02_build_sfincs.py`):**
   Open-sky underpasses (roads passing beneath elevated `bridge=yes` decks, including surface-street bridges crossing over depressed freeways such as Halleck Street over Presidio Parkway) are carved linearly between minimum approach elevations (`0–25 m` approach search, `min_bump_m = 0.15 m`, `max_bump_m = 6.0 m`, `carve_half_width_m = 5.0 m`), with reproducible YAML QA overrides (`carve_exclude_osm_ids` for the Winston Dr / Stonestown skybridges). Covered tunnels and pedestrian underpasses (`OSM tunnel=yes` or `covered=yes` on any `highway=*`, including `footway`/`path`/`cycleway`) are **not** carved so their roofs remain intact in both the hydraulic DEM and the uncarved 3D display DEM; instead, they are represented as native SFINCS bidirectional type-2 drainage culverts (`sfincs.drn`) via `hydromt_sfincs` `drainage_structures.create`, with endpoints snapped via a pure-terrain rule to the lowest subgrid bed elevation among the portal SFINCS cell and its immediate approach-side neighbors and ordered upstream → downstream. Culvert capacity parameters follow $\text{par1} = \mu A \sqrt{2g}$ ($\mu = 0.6$, $g = 9.81\text{ m/s}^2$): vehicular tunnels use OSM `width`/`lanes` when tagged or default `2 lanes × 3.7 m × 4.5 m = 33.3 m²` (`par1 = 88.50 m³/s`); pedestrian/cycleway arches (e.g., Alvord Lake Bridge) assume `4 m × 3 m × π/4 = 9.42 m²` (`par1 = 25.05 m³/s`); and the Lobos Creek culvert under Lincoln Blvd uses an explicit **ASSUMPTION** of a `2.0 m` diameter circular pipe (`A = 3.14 m²`, `par1 = 8.35 m³/s`).
3. **Export Shoreline Smoothing & NOAA MHHW Display Masking (`04_export_cog.py`, Display Only):**
   Before computing `depth = WSE - DEM` at 2 m for web COG export, `zsmax` is extended 2 computational cells outward into adjacent dry/inactive cells and filtered by an 8-connected 2 m wet/dry connectivity check so the wet/dry boundary follows the 2 m terrain contour without 20 m cell-border sawtooth or false wetting behind seawalls. Following NOAA convention, normal sea connected to the open ocean/Bay below local Mean Higher High Water (`MHHW`, IDW-interpolated from the four NOAA CO-OPS tide gauges in `NAVD88`, `1.798 m` at Presidio `9414290` to `2.140 m` at Redwood City `9414523`) is masked as non-flooding in every mode, alongside local OSM water/wetland polygons (`natural=water|wetland`, `water=*`, `landuse=reservoir`, incl. Crissy Field Marsh, Quartermaster Reach Marsh, Mountain Lake, Lake Merced, Spreckels Lake, Chain of Lakes, Laguna Honda Reservoir, Yosemite Slough, Heron's Head / India Basin wetlands, and Botanical Garden ponds) and inland `NLCD == 11` open water. In Compound and Coast-Only modes, shoreline inundation shown on ground above local `MHHW` (`~1.80 m NAVD88` at Presidio) is expected physical inundation under the assumed winter storm tide (`MHHW + 0.35 m`), not a mask artifact. This display mask does **not** alter the frozen `benchmark/sf_v1/controls/valid_land_mask.tif`.
4. **Upward-Only Shoreline Crest Enforcement:**
   SFEI engineered shoreline defense classes (levees, seawalls, floodwalls, berms, engineered road embankments) are burned upward-only (`dem = max(dem, Z_Mean)`) across a `±2.0 m` half-width so narrow coastal defenses are preserved in coarse subgrid tables.
5. **Roughness & SCS Curve Number Grids:**
   Manning's $n$ is mapped by NLCD class and impervious fraction (`n_paved = 0.030`, `n_water = 0.020`, `n_open_space = 0.035`, `n_vegetation = 0.060`), and SCS Curve Numbers ($CN \in [30, 100]$; USDA NRCS NEH-630 Ch. 9, *Hydrologic Soil-Cover Complexes*) are assigned from NLCD × USDA SSURGO HSG (defaulting urban fill/unclassified cells to HSG `D`).

---

## 4. Hydrodynamic Solver & Subgrid Formulation

Simulations use **Deltares SFINCS** (`deltares/sfincs-cpu`) assembled automatically via `HydroMT-SFINCS` (`Leijnse et al., 2021`; `Eilander et al., 2023`):

- **Governing Physics (`Leijnse et al., 2021`):** Solves the 2D local-inertial shallow-water equations with advection (`advection = 1`), viscosity (`viscosity = 1`), wetting/drying threshold `huthresh = 0.01 m`, and CFL factor `alpha = 0.75`.
- **Subgrid Lookup Tables (`van Ormondt et al., 2025`; cf. `Sanders & Schubert, 2019`):** A `20 m` computational grid (`650 × 620`, `329,070` active cells for citywide SF) stores pre-computed subgrid volume–depth and wet-area conveyance relationships (`sfincs.sbg`, `nr_subgrid_pixels = 10`, `nbins = 10`, `max_gradient = 5.0`) derived directly from the `2 m` hydro-enforced DEM and Manning's $n$ grid.
- **Infiltration:** Spatially distributed SCS Curve Number soil abstraction (`scsfile`) handles pervious rainfall losses.
- **Downscaling:** Peak coarse water-surface elevations (`zsmax`) are bilinearly interpolated onto the `2 m` hydro-enforced DEM (`depth_m = max(0, zsmax_2m - dem_2m)`).

---

## 5. Storm-Drain Abstraction — Three-Tier Progressive Architecture

Because complete 1D underground storm-pipe invert elevations and pump curves do not exist uniformly across the 9-county SF Bay Area (`Wing et al., 2017`; [`docs/DECISIONS.md`](DECISIONS.md)), urban drainage is parameterized in three progressive tiers:

| Tier | Method & Provenance | Data Required | SFINCS Mechanism |
| --- | --- | --- | --- |
| **Tier 0** *(v0.1 / v0.2 frozen baseline)* | Effective (calibrated) uniform subtraction (`5.0 mm/hr`, not physical pipe capacity; well below SFPUC's SSIP LOS 5-yr 3-hr mean of `10.84 mm/hr` and peak-hour `~18.3 mm/hr`, San Francisco Public Works, 2017, Sec. 3.1 & Table 3, approximate comparison on 1941 City IDF vs. NOAA Atlas 14) | None | Scalar subtraction on `sfincs.prp` (`max(0, rain - 5.0)`) + SCS CN |
| **Tier 1a** *(v0.4, extended from `Wing et al., 2017`)* | NLCD imperviousness-scaled 2D drainage abstraction | NLCD imperviousness + land cover | 2D gridded net rainfall (`netamprfile`) + SCS CN |
| **Tier 1b** *(v0.4, experimental extension)* | Dynamic tide-coupled gravity-outfall attenuation | DEM + NOAA CO-OPS tide + pumped-polder flags | Attenuates Tier 1a capacity in `netamprfile` as `(DEM - tide(t)) -> 0` |
| **Tier 2** *(v0.8+ optional enrichment)* | Local refinement where open municipal storm-drain / pump GIS exists | Optional `domain.storm_drain_source` (`null` by default) | Locally refines Tier 1 grid + SFINCS `pump` / `culvert` structures |

---

## 6. Coastal Boundary Conditions & Compound Scenario Design

- **Domain Masking (`msk`):** Offshore `NoData` cells beyond the coastal DEM extent are masked inactive (`msk = 0`); Bay and Pacific shoreline perimeter cells (`z <= 0.5 m NAVD88`) receive dynamic water-level forcing (`msk = 2` via `sfincs.bnd` / `sfincs.bzs`); upland southern San Mateo County border cells (`z > 0.5 m`) act as open outflow (`msk = 3`).
- **2024 CA OPC Coincident Stress Scenarios:** Crosses `10-yr` (`90.4 mm` / 24 hr) and `100-yr` (`144.0 mm` / 24 hr) 15-minute alternating-block NOAA Atlas 14 storms with fixed `0`, `+1`, `+3`, `+5 ft` SLR increments added onto a dynamic 24-hr semidiurnal tidal hydrograph (`MHHW 1.85 m + 0.35 m surge`; joint return period undefined), plus historical 48-hr hourly MRMS Atmospheric River hindcasts. Because the `5.0 mm/hr` effective drainage rate was evaluated on hourly MRMS hindcasts but applied to 15-minute alternating-block stress scenarios, synthetic extents may be biased wet and are sensitive to storm shape (replacing the alternating block with the Atlas 14 50% median temporal distribution cuts 100-yr 0 ft flooded area $\ge 0.05\text{ m}$ by ~44%, from `7.367` to `4.145 km²`).
- **Derived SLR Delta:** Added flood depth from sea level rise is isolated for both **Compound** and **Coast-Only** runs as:
  $$\Delta d_{\text{SLR}} = \max\bigl(0,\; d(\text{Scenario} + \text{SLR}) - d(\text{Scenario} + 0\,\text{ft})\bigr)$$
- **Hazard Mode Separation & Compound Interaction Synergy (`v0.7`, `Grimley et al., 2025`; `Eilander et al., 2023`):** To separate pluvial ponding, dry-day coastal overtopping, and nonlinear rain–tide interaction, `v0.7` decomposes the model into three explicit hazard modes on the same frozen Phase 2A terrain and `v0.6` physics:
  1. **Rain Only (`mode: "rain"`):** For coastal domains (e.g., San Francisco), `msk = 2` is held at **constant Mean Sea Level (`MSL`)** per NOAA gauge (`msl_m`, e.g., `0.95 m NAVD88` at Presidio `9414290`), preventing artificial free-fall drawdown at tidal creek mouths while causing zero coastal overtopping. For inland non-tidal domains (`tide_gauges: []`, `slr: null`), all perimeter edges use `msk = 3` open outflow with no tidal boundary files.
  2. **Coast Only (`mode: "coast"`, `rain: null`):** Zero rainfall with `zsini` initialized cleanly at `t = 0` tide level across two design coastal tiers — **Winter Storm Tide** (`MHHW + 0.35 m` + `0 / +1 / +3 / +5 ft` SLR, matching the coastal boundary inside compound design runs 1:1) and **100-Yr Extreme Coastal Surge** (NOAA CO-OPS 1% AEP stillwater per gauge from *Zervas, 2013* & FEMA SF Bay Area Coastal Study, ~`MHHW + 0.87 m` at Presidio + `0 / +1 / +3 / +5 ft` SLR) — plus 4 historical AR observed multi-gauge tides.
  3. **Compound (`mode: "compound"`):** Coupled rain + tide/surge (existing `10yr`/`100yr` × `0/+1/+3/+5 ft` SLR and 4 historical AR hindcasts). Nonlinear **Compound Interaction Synergy** is computed as:
     $$\Delta d_{\text{synergy}} = \max\bigl(0,\; d_{\text{compound}} - \max(d_{\text{rain}}, d_{\text{coast}})\bigr)$$
- **Multi-Gauge Bay Interpolation (`v0.4`, `Nederhoff et al., 2021`):** San Francisco Bay exhibits strong tidal amplification toward the South Bay plus localized surge/wind setup. Validated v0.4 supplies 4 NOAA CO-OPS anchor stations (`9414290` Presidio, `9414750` Alameda, `9414863` Richmond, `9414523` Redwood City) in `sfincs.bnd` / `sfincs.bzs` for spatial interpolation along `msk = 2`. Full v0.2 vs. v0.4 ablation results live in [`docs/reports/sf_v02_vs_v04_ablation.md`](reports/sf_v02_vs_v04_ablation.md).

---

## 7. Dual Validation Protocol & Frozen v0.2 Baseline

Every upgrade is evaluated against two complementary datasets in `pipeline/03_validate_sf.py`:

1. **Design-Storm Benchmark (SFPUC 100-Year Storm Flood Risk Map):**
   Downscaled `2 m` depths are thresholded at `>= 0.1524 m` (`6 in`) over valid land (`dem >= 0.5 m NAVD88`, excluding `NLCD 11` open water) and scored using **Hit Rate (HR)**, **False Alarm Ratio (FAR)**, and **Critical Success Index (CSI)** citywide and across 7 urban corridors.
2. **Real-Storm Crowdsourced Validation (`Agonafir et al., 2022`; `Lerma et al., 2025`):**
   Following Agonafir et al.'s use of 311 street-flooding/sewer-backup logs and Lerma et al.'s `ROC-AUC` evaluation, historical hindcasts are scored against geo-located 311 reports within `0 m`, `25 m`, and `50 m` circular buffers at `>= 0.05 m` (`2 in`) and `>= 0.1524 m` (`6 in`), reporting capture rate, **lift** over `2,000` seeded random land control points, and **Mann-Whitney `ROC-AUC`**.

**Frozen v0.2 Tier 0 Control Baseline** (full breakdown in [`docs/reports/sf_v02_validation.md`](reports/sf_v02_validation.md)):
- **Citywide SFPUC (`100-yr`, `5.0 mm/hr`, `n = 0.030`):** `HR = 0.3884`, `FAR = 0.7083`, `CSI = 0.1999` (Alemany `CSI = 0.4157`, SOMA / Mission Bay `CSI = 0.3591`, Bayview / Islais Creek `CSI = 0.2798`).
- **Dec 31, 2022 AR vs. 424 SF 311 Reports:** `0 m` lift `3.59x` (`>= 0.05 m`) / `3.92x` (`>= 0.1524 m`); `25 m` capture `67.2%` (`1.71x` lift, `ROC-AUC = 0.6715`); `50 m` capture `83.5%` (`1.26x` lift, `ROC-AUC = 0.6596`; SOMA `100.0%`, Mission `96.3%`, Central Waterfront `100.0%`).

> **v0.5–v0.7.0 Expansion:** Validation expanded to a 5-tier open matrix ([`docs/VALIDATION_SPEC.md`](VALIDATION_SPEC.md)) across a 5-AR calibration/holdout ensemble (`2,071` 311 points), with `v0.6.1` adopting street right-of-way controls as primary for Tiers C & D, adding the SFPUC deep-and-contiguous filter (`>= 5,574 m²`) and continuous depth scoring against `wppz-u2hi`, and stratifying 311 skill by Census ACS income terciles ([`docs/reports/sf_v061_rescore_report.md`](reports/sf_v061_rescore_report.md), [`docs/reports/sf_v061_phase3_report.md`](reports/sf_v061_phase3_report.md)). In **`v0.7.0`** ([`docs/reports/sf_v07_hazard_decomposition_report.md`](reports/sf_v07_hazard_decomposition_report.md)), Tier B SFPUC primary scoring shifted to like-for-like **`100yr` Rain-Only** (`constant_msl`: raw `CSI = 0.2149`, filtered `CSI = 0.2635`, `wppz-u2hi` midpoint `RMSE = 0.3279 m`, mutually-wet `r = 0.7308`) with `100yr_slr0ft` compound (`0.1961` / `0.2351`) reported alongside for comparison, and the 4 published ARs were decomposed into Rain-Only, Coast-Only, and Compound synergy (`54%–83%` of flooded area $\ge 0.05\text{ m}$ rain-driven; `4-AR` pooled Tier D `25 m` `ROC-AUC = 0.6096` rain-only vs. `0.4966` coast-only).

---

## 8. Known Limitations & Local Artifacts

### Model-Wide Limitations Planned for Future Versions
- **Flat-street nuisance ponding (Tier 0 uniform drainage):** Uniform `5.0 mm/hr` over-ponds flat residential streets (`48.7%` of cells with slope `< 2%` reach `>= 0.05 m` in the Dec 2022 AR), while raising uniform drainage starves downstream bowls. *v0.6 ablation outcome:* Mean-rate-matched **Tier 1a/1b** (`--mean-rate-matched`, extended from `Wing et al., 2017`) still starved SF's dense combined-sewer bowls (`CSI 0.1953 -> 0.1689` in the v0.6 ablation), so uniform `Tier 0` (`5.0 mm/hr` effective parameter; in the `2.5–20 mm/hr` sweep, AUC and CSI are flat across `2.5–5.0 mm/hr` while 311 capture is higher at `2.5 mm/hr`) remains the frozen SF default while `--mean-rate-matched` is deferred to `v0.8` separate-MS4 testing.
- **Open-coast Pacific wave setup and runup:** Coastal scenarios are still-water (tide + surge); open-coast Pacific wave setup and runup along Ocean Beach, Fort Funston, and Baker Beach are not modeled (`Nederhoff et al., 2021`), so coastal flooding there is likely underestimated (see [USGS CoSMoS](https://www.usgs.gov/centers/pcmsc/science/coastal-storm-modeling-system-cosmos) / [Our Coast, Our Future](https://ourcoastourfuture.org/)). *Mitigation (future):* Optional coupling with SFINCS `SnapWave` along open-coast Pacific boundaries.
- **Pumped polders and urban pump stations:** Mechanical pump stations—both in pumped coastal polders (e.g., East Palo Alto/Foster City, Alameda/Oakland low-lying basins) and in depressed urban sumps—are not modeled in `v0.7`, and Tier 1b `(DEM - tide)` lock-up is physically invalid inside pump-drained polders. *Mitigation (`v0.8`):* Explicit `polder_mask_source` exclusions and SFINCS `pump` structures.
- **`20 m` sub-cell street smoothing:** Narrow alleys and curb-gutter channels (`< 20 m`) are averaged within computational cells, limiting exact `0 m` point accuracy (`17.2%` in v0.2). *v0.4 ablation outcome:* **SFINCS quadtree refinement** (`40 m -> 10 m` via `--quadtree`; `Leijnse et al., 2021`) was implemented and ablated, but uniform `20 m` scored better on SF citywide (`docs/reports/sf_v02_vs_v04_ablation.md`), so `--quadtree` remains opt-in.
- **Single-storm & 311 reporting bias:** Single-event validation and citizen 311 reporting biases (demographics, clogged catch basins, lateral backups; `Agonafir et al., 2022`). *Mitigation (`v0.4`–`v0.6.1`):* **5-AR MRMS cal/holdout hindcast ensemble** (`Eilander et al., 2023`) paired with 5-tier open validation (NOAA/USGS gauges, SFPUC `jzu3-4yxp`/`wppz-u2hi`, DataSF DEM/SFFD, 311 with right-of-way controls & ACS income-tercile stratification, OpenFEMA NFIP; [`docs/VALIDATION_SPEC.md`](VALIDATION_SPEC.md)).

### Known Local Artifacts
Places where the map is known to over- or under-state flooding for a specific, identified reason:
- **Engineered/pumped basins and low points (out of scope until `v0.8`):** Sunken basins and depressed infrastructure that rely on mechanical pumping rather than gravity outflow—including the Oceanside WPCP / SF Zoo basin, Kezar Stadium, the SFSU athletic bowl, the I-280 Daly City BART sag, the Cesar Chavez / US-101 "Hairball" interchange pit, the Geary/Fillmore underpass (full sag), the Presidio Battery EB east-approach sag, and sunken BART/Muni/Caltrain rail portals—are not pumped in `v0.7` and may show artificial ponding.
- **Local storm-drain upgrades vs. uniform `5 mm/hr` Tier 0:** Because storm-drain capacity is represented only by the uniform `5 mm/hr` rate, areas with dedicated drainage upgrades can look worse than reality—for example, Mason St / Crissy Field, where historic flooding led to a proposed replacement and extension of the IJKL outfall as part of the Presidio Parkway project ([NPS PEPC #46130](https://parkplanning.nps.gov/projectHome.cfm?projectId=46130)); beach outfalls also depend on tide and sand conditions not represented in the model.
- **Park lawns & sports fields:** Large manicured lawns and athletic fields (e.g., Golden Gate Park Big Rec / Nealon fields and Little Rec fields) may infiltrate or drain via subsurface field underdrains faster than their NLCD-based Curve Number implies.
- **SFINCS drainage culverts (screening simplification):** Covered highway tunnels, pedestrian underpasses, and the Lobos Creek culvert (assumed `2 m` diameter) are represented as idealized type-2 culverts with geometry-derived capacities; real tunnel sumps and drains can be overwhelmed or clogged during severe storms.
- **Southern domain edge effects:** Low-lying areas near the southern San Mateo County outflow boundary (e.g., Bayshore rail yard, Daly City border) are subject to boundary proximity effects until a future regional expansion.
- **20 m computational grid sawtooth & model agreement (Cayuga Ave):** Diagonal street corridors such as Cayuga Ave can show localized diagonal sawtooth streaks at `20 m` grid resolution (queued for a `10 m` pass in `v0.8`). Even at `20 m`, modeled Cayuga Ave ponding matches both the SFPUC 100-yr flood-risk map and documented historical flooding (`Lagos, 2014`).

### Structural 2D-Model Boundaries (No Practical Bay-Wide Fix)
- **No 1D parcel-level storm-pipe hydraulics:** Modeling individual inlets, pipe slopes, and manhole surcharging requires complete municipal 1D pipe-invert GIS across 101 cities and 9 counties—data that is fragmented, inconsistent, or unavailable publicly across the Bay Area. Subsurface trunk conveyance and manhole surcharging (e.g., uphill catch-basin backups in Bernal Heights or pressurized trunk surcharges in Mission/Visitacion Valley) remain an irreducible gap in any Bay-wide 2D-only screening model.
- **Linear-inertial steep-slope approximation:** SFINCS's reduced-physics momentum equations omit full convective acceleration terms needed for supercritical flow on steep hillsides (`> 10%` slope, e.g., Twin Peaks/Bernal Heights); steep-hillside sheetflow remains approximate.

---

## 9. Peer-Reviewed References

- **Agonafir, C., Ramirez Pabon, A., Lakhankar, T., Khanbilvardi, R., & Devineni, N. (2022).** Understanding New York City street flooding through 311 complaints. *Journal of Hydrology*, 605, 127300. [https://doi.org/10.1016/j.jhydrol.2021.127300](https://doi.org/10.1016/j.jhydrol.2021.127300)
- **Bates, P. D., Quinn, N., Sampson, C., Smith, A., Wing, O., et al. (2021).** Combined modeling of US fluvial, pluvial, and coastal flood hazard under current and future climates. *Water Resources Research*, 57(2), e2020WR028673. [https://doi.org/10.1029/2020WR028673](https://doi.org/10.1029/2020WR028673)
- **Eilander, D., Couasnon, A., Leijnse, T., Ikeuchi, H., Yamazaki, D., et al. (2023).** A globally applicable framework for compound flood hazard modeling. *Natural Hazards and Earth System Sciences*, 23, 823–846. [https://doi.org/10.5194/nhess-23-823-2023](https://doi.org/10.5194/nhess-23-823-2023)
- **FEMA (2016).** *San Francisco Bay Area Coastal Study: Coastal Hazard Analysis and Mapping.* Federal Emergency Management Agency Region IX (with BakerAECOM / DHI). Stillwater and tidal-amplification guidance for San Francisco Bay secondary gauges.
- **Grimley, L. E., Sebastian, A., Leijnse, T., Eilander, D., Ratcliff, J., & Luettich, R. (2025).** Determining the relative contributions of runoff, coastal, and compound processes to flood exposure across the Carolinas during Hurricane Florence. *Water Resources Research*, 61(3), e2023WR036727. [https://doi.org/10.1029/2023WR036727](https://doi.org/10.1029/2023WR036727)
- **Lagos, M. (2014).** Low-lying neighborhood flooded again, despite S.F.'s promise. *San Francisco Chronicle / SFGate*. [https://www.sfgate.com/politics/article/Low-lying-neighborhood-flooded-again-despite-5979140.php](https://www.sfgate.com/politics/article/Low-lying-neighborhood-flooded-again-despite-5979140.php)
- **Leijnse, T. W. B., van Ormondt, M., Nederhoff, K., & van Dongeren, A. R. (2021).** Modeling compound flooding in coastal systems using a computationally efficient reduced-physics solver: Including fluvial, pluvial, tidal, wind- and wave-driven processes. *Coastal Engineering*, 163, 103796. [https://doi.org/10.1016/j.coastaleng.2020.103796](https://doi.org/10.1016/j.coastaleng.2020.103796)
- **Lerma, N. R., Goodall, J. L., & Quinn, J. D. (2025).** Uncovering the drivers of urban flood reports: An environmental and socioeconomic analysis using 311 data. *Water*, 17(21), 3178. [https://doi.org/10.3390/w17213178](https://doi.org/10.3390/w17213178)
- **Nederhoff, K., Saleh, R., Tehranirad, B., Herdman, L., Erikson, L., Barnard, P. L., et al. (2021).** Drivers of extreme water levels in a large, urban, high-energy coastal estuary – A case study of the San Francisco Bay. *Coastal Engineering*, 170, 103984. [https://doi.org/10.1016/j.coastaleng.2021.103984](https://doi.org/10.1016/j.coastaleng.2021.103984)
- **San Francisco Public Works (2017).** *Folsom Area Stormwater Improvement Project: Needs Assessment and Alternatives Analysis Report.* Prepared for the San Francisco Public Utilities Commission, Sewer System Improvement Program (Project ID CWWSIPFCDB14), Section 3.1 & Table 3. [https://sfpuc.gov/sites/default/files/documents/Alternative-Analysis-Report-FASIP.pdf](https://sfpuc.gov/sites/default/files/documents/Alternative-Analysis-Report-FASIP.pdf)
- **Sanders, B. F., & Schubert, J. E. (2019).** PRIMo: Parallel raster inundation model. *Advances in Water Resources*, 126, 79–95. [https://doi.org/10.1016/j.advwatres.2019.02.007](https://doi.org/10.1016/j.advwatres.2019.02.007)
- **Schubert, J. E., & Sanders, B. F. (2012).** Building treatments for urban flood inundation models and implications for predictive skill and modeling efficiency. *Advances in Water Resources*, 41, 49–64. [https://doi.org/10.1016/j.advwatres.2012.02.012](https://doi.org/10.1016/j.advwatres.2012.02.012)
- **van Ormondt, M., Leijnse, T., de Goede, R., Nederhoff, K., & van Dongeren, A. (2025).** Subgrid corrections for the linear inertial equations of a compound flood model – a case study using SFINCS 2.1.1 Dollerup release. *Geoscientific Model Development*, 18, 843–861. [https://doi.org/10.5194/gmd-18-843-2025](https://doi.org/10.5194/gmd-18-843-2025)
- **Wing, O. E. J., Bates, P. D., Sampson, C. C., Smith, A. M., Johnson, K. A., & Erickson, T. A. (2017).** Validation of a 30 m resolution flood hazard model of the conterminous United States. *Water Resources Research*, 53(9), 7968–7986. [https://doi.org/10.1002/2017WR020917](https://doi.org/10.1002/2017WR020917)
- **Zervas, C. (2013).** *Extreme Water Levels of the United States 1893–2010.* NOAA Technical Report NOS CO-OPS 067, Center for Operational Oceanographic Products and Services, Silver Spring, MD. [https://tidesandcurrents.noaa.gov/publications/NOAA_Technical_Report_NOS_COOPS_067a.pdf](https://tidesandcurrents.noaa.gov/publications/NOAA_Technical_Report_NOS_COOPS_067a.pdf)
