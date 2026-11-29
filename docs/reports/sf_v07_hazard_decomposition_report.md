# SF Bay Urban Flood Map v0.7 — Hazard Mode Decomposition & Validation Report

**Model Configuration:** Frozen `v0.6` Phase 2A hydro-enforced `2 m` DEM (`20 m` SFINCS grid, `Tier 0` `5.0 mm/hr` uniform drainage, `n_paved = 0.030`, 4-gauge Bay tides, NOAA MRMS `1 km` QPE for ARs).  
**Methodology:** Hazard mode separation into **Rain Only** (`constant_msl`), **Coast Only** (`rain: null`), and **Compound** (`rain + tide/surge`), with compound interaction synergy $\max(0,\; d_{\text{compound}} - \max(d_{\text{rain}}, d_{\text{coast}}))$ following *Grimley et al. (2025)* (`doi:10.1029/2023WR036727`) and *Eilander et al. (2023)*.

---

## 1. Tier B — SFPUC 100-Yr Benchmark (`100yr` Rain-Only Primary vs. Compound Continuity)

Although SFPUC's published disclaimers differ across revisions (its July 2019 disclaimer noted SLR and storm-surge assumptions), the December 2024 disclaimer for the SFPUC 100-Yr Storm Flood Risk Map (`jzu3-4yxp`) and Flood Elevations (`wppz-u2hi`) describes storm-only flooding and excludes Bay and Pacific inundation; `sf_citywide_100yr_rain` (`constant_msl`) therefore provides the closest like-for-like Tier B comparison in `v0.7`, with `sf_citywide_100yr_slr0ft` (compound `MHHW + 0.35 m`) reported alongside for `v0.6.1` continuity.

| Scenario (Mode) | Raw HR / FAR / CSI | Filtered (5,574 m²) HR / FAR / CSI | `wppz-u2hi` All-Cell RMSE / MAE / Bias / $\rho$ (Midpoint) | `wppz-u2hi` Mutually-Wet RMSE / Bias / $r$ / $\rho$ (Midpoint) |
| --- | --- | --- | --- | --- |
| `100yr_rain` (Rain Only — **Primary**) | 0.3887 / 0.6776 / 0.2139 | 0.3559 / 0.4996 / 0.2626 | 0.3274 m / 0.1169 m / +0.0818 m / 0.7918 | 0.4872 m / +0.2718 m / 0.7310 / 0.7620 |
| `100yr_slr0ft` (Compound — `v0.6.1` Continuity) | 0.3901 / 0.7188 / 0.1953 | 0.3582 / 0.5961 / 0.2344 | 0.3247 m / 0.1164 m / +0.0833 m / 0.7956 | 0.4842 m / +0.2711 m / 0.7361 / 0.7626 |

### `wppz-u2hi` Raw Rounded-Up (`contourmax`) Comparison

| Scenario | All-Cell RMSE / MAE / Bias / $\rho$ | Mutually-Wet Cells ($N$) | Mutually-Wet RMSE / MAE / Bias / $r$ / $\rho$ |
| --- | --- | --- | --- |
| `100yr_rain` (Rain Only) | 0.3090 m / 0.0959 m / +0.0360 m / 0.8421 | 185,655 | 0.4143 m / 0.2206 m / +0.1315 m / 0.7346 / 0.7672 |
| `100yr_slr0ft` (Compound) | 0.3054 m / 0.0951 m / +0.0375 m / 0.8461 | 186,710 | 0.4115 m / 0.2211 m / +0.1308 m / 0.7393 / 0.7679 |

---

## 2. 4-AR Historical Hazard Decomposition (*Grimley et al., 2025*)

### 2.1 Flooded Land Area Attribution (`>= 0.05 m` / 2 in and `>= 0.1524 m` / 6 in)

Compound flooded area is partitioned into four mutually exclusive driver classes (`Rain Only` + `Coast Only` + `Both` + `Synergy Only` = `Compound Total`), alongside total area with compound interaction synergy $\ge$ threshold.

#### Threshold `>= 0.05 m (2 in)`

| Event | Rain-Only (km²) | Coast-Only (km²) | Compound (km²) | Rain Driver | Coast Driver | Both Drivers | Synergy-Only New | Synergy Depth $\ge$ Thr (km²) | Max Synergy (m) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Oct 24, 2021 Atmospheric River | 2.565 | 0.508 | 2.833 | 2.314 (81.7%) | 0.257 (9.1%) | 0.250 (8.8%) | 0.012 (0.4%) | 0.043 | 0.780 |
| Dec 31, 2022 Atmospheric River | 2.036 | 0.503 | 2.349 | 1.827 (77.8%) | 0.293 (12.5%) | 0.209 (8.9%) | 0.020 (0.8%) | 0.082 | 0.774 |
| Jan 9, 2023 Atmospheric River | 0.808 | 0.507 | 1.120 | 0.607 (54.1%) | 0.306 (27.3%) | 0.200 (17.9%) | 0.008 (0.7%) | 0.029 | 0.765 |
| Nov 22, 2024 Atmospheric River | 2.821 | 0.406 | 3.164 | 2.610 (82.5%) | 0.193 (6.1%) | 0.211 (6.7%) | 0.149 (4.7%) | 0.468 | 1.477 |

#### Threshold `>= 0.1524 m (6 in)`

| Event | Rain-Only (km²) | Coast-Only (km²) | Compound (km²) | Rain Driver | Coast Driver | Both Drivers | Synergy-Only New | Synergy Depth $\ge$ Thr (km²) | Max Synergy (m) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Oct 24, 2021 Atmospheric River | 1.556 | 0.460 | 1.846 | 1.377 (74.6%) | 0.280 (15.2%) | 0.179 (9.7%) | 0.010 (0.5%) | 0.016 | 0.780 |
| Dec 31, 2022 Atmospheric River | 1.162 | 0.454 | 1.453 | 0.983 (67.7%) | 0.275 (18.9%) | 0.178 (12.3%) | 0.016 (1.1%) | 0.045 | 0.774 |
| Jan 9, 2023 Atmospheric River | 0.540 | 0.459 | 0.828 | 0.364 (43.9%) | 0.283 (34.2%) | 0.175 (21.2%) | 0.006 (0.7%) | 0.010 | 0.765 |
| Nov 22, 2024 Atmospheric River | 1.691 | 0.368 | 2.002 | 1.510 (75.4%) | 0.185 (9.3%) | 0.181 (9.1%) | 0.125 (6.3%) | 0.354 | 1.477 |

### 2.2 Tier A — NOAA Presidio (`9414290`) Boundary QA Across Modes

| Event | Rain-Only (`constant_msl`) RMSE / Bias | Coast-Only (Observed Tide) RMSE / MAE / Bias | Compound (MRMS + Observed Tide) RMSE / MAE / Bias |
| --- | --- | --- | --- |
| Oct 24, 2021 Atmospheric River | 0.6022 m / -0.2904 m | 0.0237 m / 0.0044 m / +0.0041 m | 0.0013 m / 0.0010 m / +0.0007 m |
| Dec 31, 2022 Atmospheric River | 0.5281 m / -0.1950 m | 0.0347 m / 0.0061 m / -0.0043 m | 0.0014 m / 0.0011 m / +0.0007 m |
| Jan 9, 2023 Atmospheric River | 0.6842 m / -0.3630 m | 0.0306 m / 0.0059 m / +0.0057 m | 0.0019 m / 0.0015 m / +0.0013 m |
| Nov 22, 2024 Atmospheric River | 0.4630 m / -0.0596 m | 0.0865 m / 0.0135 m / -0.0119 m | 0.0013 m / 0.0010 m / +0.0006 m |

### 2.3 Tier D — SF 311 Flood Reports (Street Right-of-Way Controls, `>= 0.05 m`)

Format: `Capture / Control Rate / Lift / ROC-AUC` at `25 m` (and `0 m` / `50 m` in summary rows).

| Event / Summary | Mode | 0 m | 25 m | 50 m |
| --- | --- | --- | --- | --- |
| Oct 24, 2021 Atmospheric River (567) | `rain` | 4.06% / 3.90% / 1.040x / 0.5025 | 53.62% / 37.90% / 1.415x / 0.5835 | 79.01% / 69.25% / 1.141x / 0.5480 |
| Dec 31, 2022 Atmospheric River (424) | `rain` | 7.08% / 3.15% / 2.246x / 0.5221 | 58.73% / 35.75% / 1.643x / 0.6357 | 77.59% / 66.80% / 1.162x / 0.5954 |
| Jan 9, 2023 Atmospheric River (403) | `rain` | 0.99% / 0.65% / 1.527x / 0.5061 | 34.74% / 22.20% / 1.565x / 0.6066 | 70.47% / 56.35% / 1.251x / 0.5821 |
| Nov 22, 2024 Atmospheric River (536) | `rain` | 11.19% / 4.30% / 2.603x / 0.5438 | 57.09% / 37.45% / 1.524x / 0.6130 | 82.65% / 67.90% / 1.217x / 0.5819 |
| Oct 24, 2021 Atmospheric River (567) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.53% / 1.10% / 0.481x / 0.4980 | 1.23% / 2.15% / 0.574x / 0.4949 |
| Dec 31, 2022 Atmospheric River (424) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.94% / 1.10% / 0.858x / 0.4992 | 2.36% / 2.15% / 1.097x / 0.5015 |
| Jan 9, 2023 Atmospheric River (403) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.05% / 0.000x / 0.4948 | 1.24% / 2.10% / 0.591x / 0.4951 |
| Nov 22, 2024 Atmospheric River (536) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.15% / 0.000x / 0.4943 | 0.75% / 2.20% / 0.339x / 0.4925 |
| Oct 24, 2021 Atmospheric River (567) | `compound` | 4.06% / 3.90% / 1.040x / 0.5025 | 53.62% / 37.90% / 1.415x / 0.5833 | 79.01% / 69.40% / 1.139x / 0.5472 |
| Dec 31, 2022 Atmospheric River (424) | `compound` | 7.08% / 3.15% / 2.246x / 0.5221 | 58.73% / 35.75% / 1.643x / 0.6350 | 77.59% / 66.90% / 1.160x / 0.5946 |
| Jan 9, 2023 Atmospheric River (403) | `compound` | 0.99% / 0.65% / 1.527x / 0.5061 | 34.74% / 22.30% / 1.558x / 0.6053 | 70.47% / 56.55% / 1.246x / 0.5809 |
| Nov 22, 2024 Atmospheric River (536) | `compound` | 11.19% / 4.35% / 2.573x / 0.5436 | 57.09% / 37.45% / 1.524x / 0.6125 | 82.65% / 68.00% / 1.215x / 0.5807 |
| **4-AR Unweighted Mean** | | | | |
| 4-AR Mean | `rain` | 5.83% / 3.00% / 1.854x / 0.5186 | 51.04% / 33.32% / 1.537x / 0.6097 | 77.43% / 65.07% / 1.193x / 0.5768 |
| 4-AR Mean | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.37% / 1.10% / 0.335x / 0.4965 | 1.40% / 2.15% / 0.650x / 0.4960 |
| 4-AR Mean | `compound` | 5.83% / 3.01% / 1.846x / 0.5186 | 51.04% / 33.35% / 1.535x / 0.6090 | 77.43% / 65.21% / 1.190x / 0.5758 |
| **4-AR Pooled** | | | | |
| 4-AR Pooled (1,930) | `rain` | 6.06% / 3.00% / 2.021x / 0.5201 | 51.76% / 33.32% / 1.553x / 0.6104 | 77.93% / 65.08% / 1.198x / 0.5772 |
| 4-AR Pooled (1,930) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.36% / 1.10% / 0.330x / 0.4966 | 1.35% / 2.15% / 0.627x / 0.4957 |
| 4-AR Pooled (1,930) | `compound` | 6.06% / 3.01% / 2.012x / 0.5201 | 51.76% / 33.35% / 1.552x / 0.6098 | 77.93% / 65.21% / 1.195x / 0.5762 |

### 2.4 Tier C — SF Emergency Dispatches (Street Right-of-Way Controls, `>= 0.05 m`)

Format: `Capture / Control Rate / Lift / ROC-AUC` at `25 m` (and `0 m` / `50 m` in summary rows).

| Event / Summary | Mode | 0 m | 25 m | 50 m |
| --- | --- | --- | --- | --- |
| Oct 24, 2021 Atmospheric River (64) | `rain` | 4.69% / 3.90% / 1.202x / 0.4966 | 51.56% / 37.90% / 1.360x / 0.5740 | 78.12% / 69.25% / 1.128x / 0.5606 |
| Dec 31, 2022 Atmospheric River (66) | `rain` | 13.64% / 3.15% / 4.329x / 0.5475 | 56.06% / 35.75% / 1.568x / 0.6377 | 83.33% / 66.80% / 1.248x / 0.6422 |
| Jan 9, 2023 Atmospheric River (33) | `rain` | 0.00% / 0.65% / 0.000x / 0.4938 | 24.24% / 22.20% / 1.092x / 0.5181 | 66.67% / 56.35% / 1.183x / 0.5559 |
| Nov 22, 2024 Atmospheric River (50) | `rain` | 16.00% / 4.30% / 3.721x / 0.5715 | 46.00% / 37.45% / 1.228x / 0.5760 | 84.00% / 67.90% / 1.237x / 0.6189 |
| Oct 24, 2021 Atmospheric River (64) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.10% / 0.000x / 0.4945 | 0.00% / 2.15% / 0.000x / 0.4888 |
| Dec 31, 2022 Atmospheric River (66) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.10% / 0.000x / 0.4945 | 1.52% / 2.15% / 0.705x / 0.4962 |
| Jan 9, 2023 Atmospheric River (33) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.05% / 0.000x / 0.4948 | 3.03% / 2.10% / 1.443x / 0.5040 |
| Nov 22, 2024 Atmospheric River (50) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 2.00% / 1.15% / 1.739x / 0.5043 | 2.00% / 2.20% / 0.909x / 0.4987 |
| Oct 24, 2021 Atmospheric River (64) | `compound` | 4.69% / 3.90% / 1.202x / 0.4966 | 51.56% / 37.90% / 1.360x / 0.5733 | 78.12% / 69.40% / 1.126x / 0.5591 |
| Dec 31, 2022 Atmospheric River (66) | `compound` | 13.64% / 3.15% / 4.329x / 0.5475 | 56.06% / 35.75% / 1.568x / 0.6368 | 83.33% / 66.90% / 1.246x / 0.6412 |
| Jan 9, 2023 Atmospheric River (33) | `compound` | 0.00% / 0.65% / 0.000x / 0.4938 | 24.24% / 22.30% / 1.087x / 0.5171 | 66.67% / 56.55% / 1.179x / 0.5545 |
| Nov 22, 2024 Atmospheric River (50) | `compound` | 16.00% / 4.35% / 3.678x / 0.5713 | 46.00% / 37.45% / 1.228x / 0.5753 | 84.00% / 68.00% / 1.235x / 0.6178 |
| **4-AR Unweighted Mean** | | | | |
| 4-AR Mean | `rain` | 8.58% / 3.00% / 2.313x / 0.5273 | 44.46% / 33.32% / 1.312x / 0.5764 | 78.03% / 65.07% / 1.199x / 0.5944 |
| 4-AR Mean | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.50% / 1.10% / 0.435x / 0.4970 | 1.64% / 2.15% / 0.764x / 0.4969 |
| 4-AR Mean | `compound` | 8.58% / 3.01% / 2.302x / 0.5273 | 44.46% / 33.35% / 1.311x / 0.5756 | 78.03% / 65.21% / 1.197x / 0.5931 |
| **4-AR Pooled** | | | | |
| 4-AR Pooled (213) | `rain` | 9.39% / 3.00% / 3.130x / 0.5310 | 47.42% / 33.32% / 1.423x / 0.5902 | 79.34% / 65.08% / 1.219x / 0.6052 |
| 4-AR Pooled (213) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.47% / 1.10% / 0.427x / 0.4969 | 1.41% / 2.15% / 0.655x / 0.4958 |
| 4-AR Pooled (213) | `compound` | 9.39% / 3.01% / 3.117x / 0.5309 | 47.42% / 33.35% / 1.422x / 0.5894 | 79.34% / 65.21% / 1.217x / 0.6039 |

---

## 3. Design Storm Hazard Decomposition (`10yr` & `100yr` × `0 / +1 / +3 / +5 ft` SLR)

Flooded valid-land area (`>= 0.05 m` / 2 in) comparing Rain-Only (`constant_msl`), Coast-Only (`winter_tide`), and Compound (`rain + winter_tide`).

| Design Scenario | Rain-Only (km²) | Coast-Only (km²) | Compound (km²) | Rain Driver (km²) | Coast Driver (km²) | Both (km²) | Synergy-Only New (km²) | Synergy $\ge$ 0.05 m (km²) | Max Synergy (m) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `sf_citywide_10yr_slr0ft` | 3.100 | 0.853 | 3.894 | 2.843 | 0.555 | 0.256 | 0.239 | 0.829 | 1.577 |
| `sf_citywide_10yr_slr1ft` | 3.100 | 1.265 | 4.226 | 2.777 | 0.862 | 0.323 | 0.265 | 1.168 | 1.905 |
| `sf_citywide_10yr_slr3ft` | 3.100 | 2.657 | 5.392 | 2.565 | 2.020 | 0.535 | 0.272 | 1.483 | 2.031 |
| `sf_citywide_10yr_slr5ft` | 3.100 | 4.698 | 7.029 | 2.291 | 3.812 | 0.808 | 0.118 | 1.250 | 2.282 |
| `sf_citywide_100yr_slr0ft` | 6.658 | 0.853 | 7.373 | 6.335 | 0.494 | 0.322 | 0.221 | 0.820 | 1.577 |
| `sf_citywide_100yr_slr1ft` | 6.658 | 1.265 | 7.657 | 6.229 | 0.763 | 0.428 | 0.236 | 1.118 | 1.906 |
| `sf_citywide_100yr_slr3ft` | 6.658 | 2.657 | 8.615 | 5.795 | 1.707 | 0.863 | 0.250 | 1.533 | 2.031 |
| `sf_citywide_100yr_slr5ft` | 6.658 | 4.698 | 9.882 | 5.131 | 3.101 | 1.526 | 0.124 | 1.235 | 2.282 |

---

## 4. Coast-Only Inundation Matrix (`winter_tide` vs. `surge_100yr` × `0 / +1 / +3 / +5 ft` SLR)

| Coast-Only Scenario | Coastal Tier | SLR | Flooded Land $\ge$ 0.05 m (km²) | Flooded Land $\ge$ 0.1524 m (km²) | Max Land Depth (m) |
| --- | --- | --- | ---: | ---: | ---: |
| `sf_citywide_coast_winter_tide_slr0ft` | `winter_tide` | `+0ft` | 0.853 | 0.759 | 4.177 |
| `sf_citywide_coast_winter_tide_slr1ft` | `winter_tide` | `+1ft` | 1.265 | 1.102 | 4.139 |
| `sf_citywide_coast_winter_tide_slr3ft` | `winter_tide` | `+3ft` | 2.657 | 2.280 | 4.049 |
| `sf_citywide_coast_winter_tide_slr5ft` | `winter_tide` | `+5ft` | 4.698 | 4.380 | 4.282 |
| `sf_citywide_coast_surge_100yr_slr0ft` | `surge_100yr` | `+0ft` | 1.276 | 1.129 | 3.722 |
| `sf_citywide_coast_surge_100yr_slr1ft` | `surge_100yr` | `+1ft` | 2.105 | 1.814 | 4.086 |
| `sf_citywide_coast_surge_100yr_slr3ft` | `surge_100yr` | `+3ft` | 4.209 | 3.840 | 4.288 |
| `sf_citywide_coast_surge_100yr_slr5ft` | `surge_100yr` | `+5ft` | 6.026 | 5.747 | 5.359 |

---

## 5. Canonical `benchmark/sf_v1` Verification

- **Status:** `PASS` — `pipeline/check_scores.py` verified `1,918` numeric leaves against `benchmark/sf_v1/scores/model_v0.6.1.json` with `0` diffs (`tol=1e-09`) and `0` missing keys.
- **Recorded Score File:** `benchmark/sf_v1/scores/model_v0.7.0.json` (preserves all `1,918` canonical compound metrics plus the `v0.7` `tier_b_100yr_rain_primary`, `ar_4event_decomposition`, `design_storm_decomposition`, and `coast_only_matrix` payloads).
- **Summary:** Existing frozen `v0.6.1` compound simulations are unmodified. Tier B primary pluvial score shifts to `sf_citywide_100yr_rain` (`constant_msl`: raw `CSI = 0.2139`, filtered `CSI = 0.2626`), with `sf_citywide_100yr_slr0ft` (`0.1953` / `0.2344`) reported alongside for continuity.
