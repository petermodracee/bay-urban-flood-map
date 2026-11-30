# VALIDATION_SPEC.md — Multi-Source Hydrodynamic Validation Specification

Operational validation specification for `bay-urban-flood-map` across San Francisco (`v0.4`–`v0.6`), East/South Bay separate-MS4 pilots (`v0.7`), and the 9-county regional mosaic (`v1.0`). Designed to pair with [`docs/MODEL_SPEC.md`](MODEL_SPEC.md), [`docs/DATA_CONTRACTS.md`](DATA_CONTRACTS.md), and [`docs/METHODS.md`](METHODS.md).

---

## 1. Purpose, Scope & Hard Invariants

Because no single observational dataset captures every urban flood mechanism—gauges miss street ponding, 311 logs carry demographic/reporting bias, and satellites miss short-lived urban flash floods—`bay-urban-flood-map` uses a **triangulated, multi-source validation matrix**.

### Hard Invariants
- **Coordinate System & Units:** All raster downscaling, spatial buffering, and metric scoring run strictly in **meters**, **`EPSG:26910`** (NAD83 / UTM Zone 10N), and vertical datum **`NAVD88`**. Any `NGVD29` or `MLLW` gauge/high-water-mark record must be converted to `NAVD88` meters before scoring; never alter the base DEM datum.
- **Valid Land Mask (`land_valid_mask`):** Exclude open water (`NLCD == 11`) and sub-tidal/offshore cells (`hydro_dem_m < min_land_elevation_m`, default `0.5 m NAVD88`) from pluvial skill scores (`HR`, `FAR`, `CSI`, `ROC-AUC`, and random control sampling) so Bay/Ocean water never inflates or dilutes urban metrics.
- **Downscaling Standard:** Bilinearly interpolate coarse SFINCS peak water-surface elevation (`zsmax`) onto the `2 m` (or `1 m` benchmark) hydro-enforced DEM:
  $$d_{\text{2m}} = \max(0,\; \text{zsmax}_{\text{2m}} - \text{dem}_{\text{2m}})$$
- **Offline Testability:** All scoring primitives in `pipeline/03_validate_sf.py` (and future regional validators) must remain pure functions separated from file I/O and covered by fast, offline `pytest` fixtures—never triggering live downloads or SFINCS Docker runs inside tests.
- **Frozen Benchmark Default (`benchmark/sf_v1`):** `pipeline/03_validate_sf.py` defaults to `--benchmark benchmark/sf_v1`, scoring purely from the frozen, checksummed observation and forcing snapshot (`SHA256SUMS`, zero network calls) built by `pipeline/05_freeze_benchmark.py`. Live/cache scoring from raw config paths is opt-in via `--live-data`.
  - **Layout & Naming (`benchmark/<area>_v<N>/`):** Each geographic domain and benchmark revision uses `<area>_v<N>` (e.g., `sf_v1`, `sf_v2`, `sfq_v1`). Top-level docs (`README.md`, `metrics_spec.md`, `DATA_DICTIONARY.md`, `ATTRIBUTION.md`, `storm_events.csv`, `SHA256SUMS`) and `scores/model_<version>.json` are tracked in git; frozen data subdirectories (`controls/`, `forcing/`, `groundsource/`, `tier_*`) are git-ignored (`benchmark/*/*/` + `!benchmark/*/scores/`) and covered by `SHA256SUMS` (which excludes `scores/`).
  - **Score Recording & Verification:** `03_validate_sf.py` writes canonical per-model results to `benchmark/<benchmark>/scores/model_<version>.json` (refusing to overwrite unless `--overwrite-scores` is passed). Verify exact reproduction or compare two model versions using `pipeline/check_scores.py --benchmark benchmark/sf_v1 --expected scores/model_v0.6.1.json --actual <json>` (or `--compare model_a.json model_b.json`).

### Peer-Reviewed Literature Contribution Map
Each validation tier and scoring rule in this specification is derived from specific peer-reviewed studies, while clearly distinguishing established literature from project-specific engineering extensions:

| Validation Component | Source & Citation | What Is Directly Derived From It | Spec Section & Status |
| --- | --- | --- | --- |
| **Tier A: SFINCS gauge/HWM & compound driver validation** | `Grimley et al. (2025)` | Validating SFINCS peak water levels across multi-county domains against USGS/FEMA high-water marks (HWMs) and stream/tide gauges (`RMSE`, `MAE`, `Bias`), plus pluvial-vs.-coastal driver attribution | Section 2 (Tier A); **v0.5** (NOAA SF + offline NWIS/HWM scorer), **v0.7+** (creek gauges) |
| **Tier B: Local CA hydraulic benchmarks & regional drainage regimes** | `Sanders et al. (2023)`; `Schubert, Mach, & Sanders (2024)` | Demonstrates why continental/national flood models diverge from local infrastructure-resolving California models (`PRIMo` / `PRIMo-Drain`), motivating local flood-control benchmarks (SFPUC, Valley Water, ACFCD, OneShoreline) and county/watershed-specific drainage regimes | Sections 2 (Tier B) & 3.5; **v0.1–v0.5** (SFPUC), **v0.7+** (regional) |
| **Tier C: Roadway flood disruption validation** | `Praharaj et al. (2021)` | Filtering and scoring crowdsourced/agency roadway flood reports against local topography, depressions, and road corridors (adapted here to DataSF DEM/SFFD dispatches and open Caltrans/CHP/511 feeds) | Section 2 (Tier C); **Implemented v0.5+** |
| **Tier D: Municipal 311 spatial capture, bias awareness & `ROC-AUC`** | `Agonafir et al. (2022)`; `Lerma et al. (2025)` | Geo-located 311 flood/sewer complaint scoring with circular spatial buffers, right-of-way control sampling, subtype breakdown (`Flooding` vs. `Sewage_back_up`), demographic/reporting-bias stratification, and Mann-Whitney `ROC-AUC` | Section 2 (Tier D); **Implemented v0.2–v0.6.1** (`03_validate_sf.py`, `03_rescore_v061.py`) |
| **Multi-storm AR hindcast ensemble protocol** | `Eilander et al. (2023)` | Reproducible multi-event historical compound flood hindcast validation in `HydroMT-SFINCS` to separate generalizable model skill from single-storm overfitting | Section 3.2; **Implemented v0.4 (4-AR) / v0.6 (5-AR cal/holdout)** |
| **Tier E: Structural flood-loss cross-check (NFIP)** | `Wing et al. (2020)` | Leveraging FEMA NFIP claims big data to cross-check modeled spatial flood exposure and loss hotspots where physical gauges are sparse | Section 2 (Tier E); **Implemented v0.5+** |
| **News-derived flood archives & mean-rate drainage guardrail** | *Project engineering extensions* | Filtering Google Research Groundsource (`CC BY 4.0`) to `area_km2 <= 25` for historical storm-date discovery (zero specificity on SF sub-basins), and requiring mean-rate-matched drainage ablations after v0.4 Phase 2 | Sections 2 (Tier D) & 3.3; **v0.4–v0.6.1** |

---

## 2. Five-Tier Open Validation Source Matrix

Each validation dataset is assigned to a tier based on its spatial precision, physical meaning, and Bay-wide availability.

| Tier | Source(s) & Provenance | What It Validates | Primary Metrics | Spatial Scale & Applicability |
| --- | --- | --- | --- | --- |
| **A: Physical Ground Truth / Boundary QA** | USGS NWIS stream gauges, USGS STN High-Water Marks (HWMs), NOAA CO-OPS tide gauges, county ALERT / OneRain (`Grimley et al., 2025`; `Nederhoff et al., 2021`) | Peak water-surface elevation (`NAVD88`), hydrograph timing, compound tidal tailwater (serves as boundary-condition QA in SF-only domains where Presidio `9414290` is a forcing gauge) | `RMSE` (m), `MAE` (m), `Bias` (m), peak timing error (min), `NSE` / `KGE` | Point / reach; critical in **v0.5+** creek & Bay-margin watersheds (sparse in piped SF core) |
| **B: Authoritative Hydraulic Benchmarks** | SFPUC 100-Yr Flood Risk Map (`jzu3-4yxp`) & Flood Elevations (`wppz-u2hi`); Valley Water, ACFCD, OneShoreline, Marin creek/flood maps; FEMA NFHL sanity check (`Sanders et al., 2023`; `Schubert, Mach, & Sanders, 2024`) | Design-storm inundation extent (`>= 0.1524 m` / `6 in`, raw and deep-and-contiguous filtered) and continuous depth error/correlation | `HR`, `FAR`, `CSI`, depth `RMSE`/`MAE`/`Bias` (model minus benchmark), depth Pearson `r`/Spearman $\rho$ | Polygon-to-raster; SF (`v0.1–v0.6.1`) and county pilots (`v0.7+`) |
| **C: Roadway & Infrastructure Disruptions** | Caltrans QuickMap / PeMS, CHP incident logs, 511 SF Bay transit/road alerts, or pluggable municipal emergency dispatch (e.g., DataSF DEM `TRAFFIC HAZARD` / SFFD `Water Rescue`) *(open agency feeds only)* (`Praharaj et al., 2021`) | Highway/underpass & arterial flooding; verifies bridge/underpass hydro-enforcement | Road-snapped `25 m / 50 m` capture, lift vs. right-of-way controls, `ROC-AUC` | Linear/point along major corridors; all 9 counties (**v0.5+**) |
| **D: Crowdsourced Civic & News Archives** | Municipal 311 flood/sewer logs (`Agonafir et al., 2022`; `Lerma et al., 2025`) + **Google Research Groundsource** (`CC BY 4.0`, *project extension*) | Transient street/neighborhood flooding across multi-storm AR ensembles | **311:** `0 / 25 / 50 m` capture, lift vs. `2,000` right-of-way controls (primary in `v0.6.1+`; valid-land preserved for `v0.6` selection basis), Mann-Whitney `ROC-AUC`, income-tercile stratification. **Groundsource:** storm-date discovery catalog only (zero specificity on SF sub-basins) | **311:** `0–50 m` point buffers. **Groundsource:** storm-date catalog only |
| **E: Structural Loss & Remote Sensing** | **OpenFEMA NFIP Redacted Claims** (`Wing et al., 2020`) + **Sentinel-1 SAR** (Copernicus) | Multi-year property flood loss hotspots (NFIP); broad standing-water extent (SAR) | **NFIP:** census-tract Spearman $\rho$ vs. modeled building exposure. **SAR:** `CSI` / `HR` on open floodplains | **NFIP:** census tract / `0.1°` grid (`v0.5+`). **SAR:** flat East/South Bay floodplains only (excluded in dense SF urban canyons) |

### Tier C & D Licensing / Access Guardrails
- **No ToS-violating scraping or gated feeds:** Consumer Google Maps crisis layers must not be scraped. Google **Roads Management Insights (RMI)** and **Waze for Cities** feeds are restricted to partner public agencies; include them *only* if an agency publishes an open historical export.
- **Google Research Groundsource (`CC BY 4.0`):** Hosted as GeoParquet on Zenodo / Google Earth Engine (`area_km2`, `start_date`, `end_date`, WGS84 geometry). Filter to `area_km2 <= 25.0` and intersect with Bay Area sub-basins as a **storm-date discovery catalog** across counties lacking 311 APIs (not a quantitative sub-basin skill metric; `0.0` specificity on SF sub-basins in `v0.6.1`).

---

## 3. Multi-Storm Ensemble, Ablation & Regional Regime Rules

### 3.1 Frozen Control Baseline
The **v0.2 Tier 0** San Francisco baseline (`configs/sf_citywide.yml`, `20 m / 2 m`, `5.0 mm/hr`, `n_paved = 0.030`, single gauge `9414290`) is **frozen and immutable**:
- **SFPUC 100-Yr Citywide (`>= 0.1524 m`):** `HR = 0.3884`, `FAR = 0.7083`, `CSI = 0.1999` (`docs/reports/sf_v02_validation.md`).
- **Dec 31, 2022 AR vs. 311 (`>= 0.05 m`):** `0 m / 25 m / 50 m` lift `3.59x / 1.71x / 1.26x`, `25 m ROC-AUC = 0.6715`.
- Validation runs for v0.4+ ablations must **not** overwrite `docs/reports/sf_v02_validation.md`; ensemble and ablation reports write to dedicated report paths (e.g., `docs/reports/sf_v02_vs_v04_ablation.md`).

### 3.2 Multi-Storm AR Hindcast Ensemble (`Eilander et al., 2023`)
- Evaluate **3–4 historical SF atmospheric rivers** (e.g., `Oct 2021`, `Dec 31, 2022`, `Jan 2023`, `Feb 2024`) spanning different storm intensities and tidal phases (`Eilander et al., 2023`). As of v0.4 Phase 4b, **NOAA MRMS `MultiSensor_QPE_01H_Pass2` (`1 km` radar-gauge QPE)** is the default historical rainfall forcing (`rain_source: "mrms"`), which belongs to the modeling/forcing layer rather than the observational validation layer. Under v0.4 defaults (`20 m` grid, Tier 0 `5.0 mm/hr`, 4-gauge Bay tides, MRMS QPE), the 4-AR SF ensemble (`1,535` valid-land 311 points) establishes the landed regression baseline: `25 m` mean `36.95%` capture, `1.251x` lift, and `0.5888` `ROC-AUC` (`50 m` mean `57.30%` capture; [`docs/reports/sf_v02_vs_v04_ablation.md`](reports/sf_v02_vs_v04_ablation.md)).
- Report **per-event** metrics and **ensemble-mean** (plus min–max range) for `ROC-AUC`, capture rate, and lift across `0 / 25 / 50 m` buffers at both `>= 0.05 m` (`2 in`) and `>= 0.1524 m` (`6 in`), alongside subtype (`Flooding` vs. `Sewage_back_up`) and missed-cluster diagnostics (`Agonafir et al., 2022`; `Lerma et al., 2025`).

### 3.3 Controlled A/B Ablation & Mean-Rate-Matched Guardrail
- **One-factor-at-a-time:** Each methodology upgrade (multi-gauge tides, Tier 1a/1b drainage, quadtree mesh) is ablated independently against the frozen v0.2 control before combining.
- **Retain criterion:** Keep an upgrade as the regional default only if it improves ensemble skill (`CSI`, `25 m ROC-AUC`, `0 m` lift) **or** provides verified physical necessity (e.g., multi-gauge tidal amplification/phase lag toward South Bay; `Nederhoff et al., 2021`) without degrading citywide skill.
- **Mean-rate-matched drainage guardrail (Phase 2 lesson):** When comparing spatially varying 2D drainage (`Tier 1a/1b`, `netamprfile`; extended from `Wing et al., 2017`) against uniform `Tier 0` (`5.0 mm/hr`), do not conflate spatial pattern with a higher domain-mean abstraction rate (e.g., `2–10 mm/hr` scaled on dense SF imperviousness raised effective urban removal to `~8–9 mm/hr`, starving urban bowls and dropping `CSI` `0.1999 -> 0.1137`). Test rate-matched or slope-aware parameterizations when tuning MS4 regimes.

### 3.4 Anti-Overfitting Guardrails (for `v0.6+` Calibration)
To ensure that multi-tier calibration (`v0.6` on San Francisco and later regional tuning) improves genuine physical skill rather than overfitting to one storm or reporting dataset, every calibration change must obey five rules:
1. **Temporal Holdout Storm(s):** Split the AR hindcast ensemble into calibration storms (e.g., `Oct 2021`, `Dec 31, 2022`, `Jan 9, 2023`) and **1–2 untouched holdout storms** (e.g., `Feb 4, 2024` plus an additional Groundsource-flagged AR). Never tune parameters on holdout storms; accept a change only if it improves or holds neutral on the untouched holdout set.
2. **Cross-Tier Consensus:** Because 311 logs (civic reporting), Caltrans/CHP (highway closures), SFPUC (1D/2D design model), and NFIP (insured losses) have independent error structures, retain a change only if it improves **at least two independent tiers** without regressing the others (e.g., keeping SFPUC `CSI >= 0.1998`).
3. **Physical Bounds & Low Degrees of Freedom:** Reject per-neighborhood multipliers or blind multi-parameter grid searches. Test only physically grounded, literature-bounded mechanisms **one-factor-at-a-time** (e.g., USDA NRCS 5-day antecedent moisture `AMC-II -> AMC-III`, standard Chow/HEC-RAS Manning's `n` bounds, mean-rate-matched drainage).
4. **Parsimony Threshold:** Reject added model complexity unless it clears a minimum gain threshold (`>= +0.01` `ROC-AUC` or `>= +0.005` `CSI` on holdout/cross-tier metrics).
5. **Zero-Shot Spatial Transfer Test (`v0.8`):** Run the frozen `v0.6`/`v0.7` defaults **unmodified** as the first baseline run on the San Francisquito Creek / East Palo Alto pilot before any separate-MS4 tuning, directly measuring out-of-sample spatial generalization.

### 3.5 Regional Parameterization Without County-Line Seams
- **Watershed/sub-basin boundaries, county defaults:** Following `Sanders et al. (2023)` and `Schubert, Mach, & Sanders (2024)`—which show that uniform national drainage assumptions mischaracterize local California infrastructure—model domains follow hydrological sub-basins (`v0.8+` / `v1.0`) while inheriting drainage-tier defaults from the governing flood-control regime rather than hardcoding arbitrary county-line jumps:
  - **Combined-sewer core (SFPUC):** `Tier 0` (`5.0 mm/hr`) default unless rate-matched Tier 1 proves superior across the multi-AR ensemble.
  - **Separate MS4 flatlands (ACFCD, Valley Water, OneShoreline, Contra Costa):** `Tier 1a/1b` with county design-standard caps, explicit `polder_mask_source` exclusions for levee-protected pumped basins (e.g., Foster City, Redwood Shores, Bay Farm Island), and optional `Tier 2` `domain.storm_drain_source` municipal GIS enrichment.

### 3.6 Terrain-Only Null Baseline, Spatial Block Bootstrap & NFIP Normalization (`v0.7.0`)
- **Terrain-Only Null Baseline (`pipeline/07_null_baseline.py`):** Computes Wang & Liu (2006) 8-connectivity priority-flood depression depth (`max(0, filled_dem - dem)` via `pyflwdir.dem.fill_depressions`, `outlets="edge"`), supporting two variants: primary **`bare_earth`** (`null_fillsink_bare_v0.7.0.json`, reconstructed 2 m hydro-enforced DEM *without* the `+3.0 m` building raise, retaining shoreline crests and underpass carving, with depression depth zeroed inside building footprints; area-matched Tier B threshold `0.099380 m`) and sensitivity **`building_raised`** (`null_fillsink_v0.7.0.json`, on `sf_citywide_hydro_dem_2m.tif`; area-matched threshold `0.396242 m`). Scored through the frozen benchmark suite across Tiers B (native `0.1524 m` and area-matched to SFINCS `100yr_rain`), C/D (static across all five ARs), and E (`>= 0.05 m`).
- **Spatial Block Bootstrap & Paired Inference (`pipeline/08_bootstrap_ci.py`):** Runs `1,000` percentile bootstrap replicates (`95%` CIs, fixed `seed = 42`, written to `benchmark/sf_v1/scores/model_v0.7.0_bootstrap.json` without modifying `model_v0.7.0.json`): `500 m` spatial blocks on Tiers C/D (resampling report and control blocks separately within each event, plus `250 m` and `1,000 m` sensitivity checks for pooled `25 m` RoW lift/AUC), `1 km` tiles (`153` valid-land tiles) on Tier B (raw/filtered HR/FAR/CSI and mutually-wet depth `r`/`ρ`/`RMSE`/`bias`), and census-tract resampling on Tier E. Paired deltas (`SFINCS - Null` and `5.0 - 2.5 mm/hr` drainage) share identical resampled blocks/tiles/tracts across both arms.
- **Tier E Area Normalization & Partial Correlation:** Alongside raw tract-level counts, scores `claims_per_km2` vs. `flooded_fraction` (Spearman $\rho$, Kendall $\tau_b$) and partial Spearman correlation of `claim_count` vs. `flooded_land_area_m2` controlling for `valid_land_area_m2` across tracts with `valid_land_area_m2 > 0`. Loss-year filtering and policy-in-force normalization require a future benchmark revision (`sf_v2`).

---

## 4. Config & JSON Output Contracts

### 4.1 Backward-Compatible YAML Extensions (`configs/*.yml`)
Existing v0.2 single-event keys (`validation.hindcast_scenario`, `domain.validation_311_reference`) and the landed v0.4 `validation.hindcast_ensemble` schema (`configs/sf_citywide.yml`) remain supported. Multi-source validation in v0.5+ adds optional per-event (`road_closures_file`, `gauges_file`) and regional (`validation.sources`) keys:

```yaml
validation:
  depth_threshold_m: 0.1524
  min_land_elevation_m: 0.5
  report_markdown_file: "docs/reports/sf_v02_validation.md"
  ensemble_metrics_file: "data/processed/sf_citywide/validation_ensemble_metrics.json"
  hindcast_ensemble:
    - id: "ar_20211024"
      label: "Oct 24, 2021 Atmospheric River"
      scenario: "sf_citywide_ar_20211024"
      depth_file: "data/processed/sf_citywide/sf_citywide_ar_20211024_depth_2m.tif"
      validation_311_reference: "data/raw/sf_citywide/sf_311_20211024_floods.gpkg"
      validation_311_start_utc: "2021-10-24T00:00:00"
      validation_311_end_utc: "2021-10-26T00:00:00"
      road_closures_file: null    # Optional Tier C (v0.5+)
      gauges_file: null           # Optional Tier A (v0.5+)
    - id: "ar_20221231"
      label: "Dec 31, 2022 Atmospheric River"
      scenario: "sf_citywide_ar_20221231"
      depth_file: "data/processed/sf_citywide/sf_citywide_ar_20221231_depth_2m.tif"
      validation_311_reference: "data/raw/sf_citywide/sf_311_20221231_floods.gpkg"
      validation_311_start_utc: "2022-12-31T00:00:00"
      validation_311_end_utc: "2023-01-02T00:00:00"
      road_closures_file: null
      gauges_file: null
  sources:
    groundsource_file: null       # Optional CC BY 4.0 GeoParquet filtered to bbox
    nfip_claims_file: null        # Optional OpenFEMA tract-aggregated claims
```

### 4.2 Standardized Ensemble Metrics JSON (`validation_ensemble_metrics.json`)
Extends the landed v0.4 `aggregate_ensemble_311_metrics()` output in `pipeline/03_validate_sf.py` additively so existing v0.4 keys (`n_events`, `total_311_points`, `events[].{id, label, scenario, valid_land_points, by_buffer}`, `ensemble_mean.by_buffer`) remain unchanged:

```json
{
  "region": "sf_citywide",
  "drainage_tier": "tier0",
  "rain_source": "mrms",
  "n_events": 4,
  "total_311_points": 1535,
  "design_benchmark": {
    "source": "sfpuc_100yr",
    "depth_threshold_m": 0.1524,
    "hit_rate": 0.3887,
    "false_alarm_ratio": 0.7086,
    "csi": 0.1998
  },
  "events": [
    {
      "id": "ar_20221231",
      "label": "Dec 31, 2022 Atmospheric River",
      "scenario": "sf_citywide_ar_20221231",
      "valid_land_points": 424,
      "by_buffer": [],
      "tiers_evaluated": ["311"],
      "road_closures_validation": null,
      "gauge_hwm_validation": null
    }
  ],
  "ensemble_mean": {
    "by_buffer": [
      {
        "radius_m": 25.0,
        "ar_roc_auc": 0.5888,
        "thresholds": {
          "0.05m": {
            "capture_rate": 0.3695,
            "lift": 1.251
          }
        }
      }
    ]
  },
  "regional_crosschecks": {
    "groundsource_subbasin_match": null,
    "nfip_tract_spearman_rho": null
  }
}
```

---

## 5. Upstream Validation Data Licensing & Attribution (for `docs/DATA_SOURCES.md`)

| Dataset | Provider / Source | License / Terms | Usage & Attribution Notes |
| --- | --- | --- | --- |
| **USGS NWIS & STN High-Water Marks** | USGS Water Data / Flood Event Viewer | **Public Domain** | Credit *U.S. Geological Survey*. Convert any `NGVD29` records to `NAVD88` meters. |
| **Caltrans QuickMap / CHP Incident Logs / 511 SF Bay** | Caltrans / CHP / MTC 511 | **Public / CA Open Data** | Open agency feeds for highway & underpass flood closures. |
| **SF DEM Dispatched Calls (`2zdj-bwza`) & SFFD Fire Calls (`nuek-vuh3`)** | City & County of San Francisco / DataSF | **Open Data Commons PDDL** | Tier C SF emergency dispatches (`TRAFFIC HAZARD` & `Water Rescue`) within AR hindcast windows. |
| **Google Research Groundsource** | Google Research (Zenodo / GEE GeoParquet) | **CC BY 4.0** | Credit *Google Research Groundsource (CC BY 4.0)*. Filter `area_km2 <= 25` for storm-date discovery catalog only. |
| **OpenFEMA NFIP Redacted Claims (`v3/NfipClaims`)** | FEMA OpenFEMA API | **Public Domain** | Tract / `0.1°` privacy-aggregated; use only for tract-level loss correlation (`v0.5+`). |
| **U.S. Census Bureau ACS 5-Year (`B19013`)** | U.S. Census Bureau (via Census Reporter API) | **Public Domain** | Census-tract median household income for Tier D (311) income-tercile stratification (`v0.6.1`). |
| **Copernicus Sentinel-1 SAR** | ESA / Copernicus Data Space | **Copernicus Open Access** | Credit *Copernicus Sentinel data*. Flat Bay-margin/floodplain extent only (`v0.5+`). |

---

## 6. Phased Implementation Rollout

1. **v0.4 (Complete — San Francisco Ensemble & Ablation):** Implemented Tier D 4-AR 311 ensemble scoring (`Oct 2021`, `Dec 31 2022`, `Jan 2023`, `Feb 2024`), 4-gauge Bay tides, Tier 1a/1b/2 drainage hooks, opt-in quadtree refinement, and NOAA MRMS 1 km QPE forcing in [`docs/reports/sf_v02_vs_v04_ablation.md`](reports/sf_v02_vs_v04_ablation.md).
2. **v0.5 (Complete — [`docs/plan/PLAN_V05.md`](plan/PLAN_V05.md)):** Built, unit-tested, and live baseline-scored all 5 open validation tiers (Tier A NOAA/USGS, Tier B pluggable hydraulic benchmarks, Tier C pluggable DataSF emergency dispatch / Caltrans / 511, Tier D 311 + Groundsource, Tier E OpenFEMA `v3/NfipClaims`) on the frozen **San Francisco (`sf_citywide`)** v0.4 outputs ([`docs/reports/sf_v05_multitier_validation.md`](reports/sf_v05_multitier_validation.md)) with zero model changes.
3. **v0.6 / v0.6.1 (Complete — [`docs/plan/PLAN_V06.md`](plan/PLAN_V06.md)):** Applied Section 3.4 anti-overfitting guardrails across a 5-AR cal/holdout split (`docs/reports/sf_v06_calibration_report.md`), retaining Phase 2A terrain QA fixes + frozen v0.4 physics and promoting `ar_20241122`; completed `v0.6.1` rescoring (right-of-way controls, SFPUC deep-and-contiguous filter & `wppz-u2hi` depth comparison, ACS income stratification) and drainage/temporal sensitivity analyses ([`docs/reports/sf_v061_rescore_report.md`](reports/sf_v061_rescore_report.md), [`docs/reports/sf_v061_phase3_report.md`](reports/sf_v061_phase3_report.md)).
4. **v0.7 (Hazard Mode Separation — [`docs/plan/PLAN_V07.md`](plan/PLAN_V07.md)):** Score Tier B (SFPUC 100-Yr) against `100yr` **rain-only** (`constant_msl`) as primary apples-to-apples pluvial validation (reporting compound `100yr_slr0ft` alongside for continuity), and decompose the 4-AR historical ensemble into `rain-only`, `coast-only`, and `compound` contributions (following `Grimley et al., 2025`).
5. **v0.8 (San Francisquito Creek / East Palo Alto Separate-MS4 & Fluvial Pilot):** Run a zero-shot spatial transfer baseline, generalize `00_fetch_data.py` for non-SF counties, add upstream creek discharge boundaries (`sfincs.dis` / `sfincs.src`) and SFINCS `pump` structures, ablate rate-matched Tier 1a/1b/2 MS4 drainage, validate live against USGS `11164500`, and add multi-region switching to `web/`.
6. **v1.0 (9-County Regional Mosaic):** Automated per-sub-basin validation summaries aggregated into a regional accuracy dashboard.

### Peer-Reviewed References
- **Agonafir, C., Ramirez Pabon, A., Lakhankar, T., Khanbilvardi, R., & Devineni, N. (2022).** Understanding New York City street flooding through 311 complaints. *Journal of Hydrology*, 605, 127300. [https://doi.org/10.1016/j.jhydrol.2021.127300](https://doi.org/10.1016/j.jhydrol.2021.127300)
- **Bates, P. D., Quinn, N., Sampson, C., Smith, A., Wing, O., et al. (2021).** Combined modeling of US fluvial, pluvial, and coastal flood hazard under current and future climates. *Water Resources Research*, 57(2), e2020WR028673. [https://doi.org/10.1029/2020WR028673](https://doi.org/10.1029/2020WR028673)
- **Eilander, D., Couasnon, A., Leijnse, T., Ikeuchi, H., Yamazaki, D., et al. (2023).** A globally applicable framework for compound flood hazard modeling. *Natural Hazards and Earth System Sciences*, 23, 823–846. [https://doi.org/10.5194/nhess-23-823-2023](https://doi.org/10.5194/nhess-23-823-2023)
- **Grimley, L. E., Sebastian, A., Leijnse, T., Eilander, D., Ratcliff, J., & Luettich, R. (2025).** Determining the relative contributions of runoff, coastal, and compound processes to flood exposure across the Carolinas during Hurricane Florence. *Water Resources Research*, 61(3), e2023WR036727. [https://doi.org/10.1029/2023WR036727](https://doi.org/10.1029/2023WR036727)
- **Lerma, N. R., Goodall, J. L., & Quinn, J. D. (2025).** Uncovering the drivers of urban flood reports: An environmental and socioeconomic analysis using 311 data. *Water*, 17(21), 3178. [https://doi.org/10.3390/w17213178](https://doi.org/10.3390/w17213178)
- **Nederhoff, K., Saleh, R., Tehranirad, B., Herdman, L., Erikson, L., Barnard, P. L., et al. (2021).** Drivers of extreme water levels in a large, urban, high-energy coastal estuary – A case study of the San Francisco Bay. *Coastal Engineering*, 170, 103984. [https://doi.org/10.1016/j.coastaleng.2021.103984](https://doi.org/10.1016/j.coastaleng.2021.103984)
- **Praharaj, S., Zahura, F. T., Chen, T. D., Shen, Y., Zeng, L., & Goodall, J. L. (2021).** Assessing trustworthiness of crowdsourced flood incident reports using Waze data: A Norfolk, Virginia case study. *Transportation Research Record*, 2675(12), 650–662. [https://doi.org/10.1177/03611981211031212](https://doi.org/10.1177/03611981211031212)
- **Sanders, B. F., Schubert, J. E., Kahl, D. T., Mach, K. J., Brady, D., et al. (2023).** Large and inequitable flood risks in Los Angeles, California. *Nature Sustainability*, 6, 47–57. [https://doi.org/10.1038/s41893-022-00977-7](https://doi.org/10.1038/s41893-022-00977-7)
- **Schubert, J. E., Mach, K. J., & Sanders, B. F. (2024).** National-scale flood hazard data unfit for urban risk management. *Earth's Future*, 12(7), e2024EF004549. [https://doi.org/10.1029/2024EF004549](https://doi.org/10.1029/2024EF004549)
- **Wing, O. E. J., Pinter, N., Bates, P. D., & Kousky, C. (2020).** New insights into US flood vulnerability revealed from flood insurance big data. *Nature Communications*, 11, 1444. [https://doi.org/10.1038/s41467-020-15264-2](https://doi.org/10.1038/s41467-020-15264-2)
