# SF Bay Urban Flood Map v0.7 — Hazard Mode Decomposition & Validation Report

**Model Configuration:** Frozen `v0.6` Phase 2A hydro-enforced `2 m` DEM (`20 m` SFINCS grid, `Tier 0` `5.0 mm/hr` uniform drainage, `n_paved = 0.030`, 4-gauge Bay tides, NOAA MRMS `1 km` QPE for ARs).  
**Methodology:** Hazard mode separation into **Rain Only** (`constant_msl`), **Coast Only** (`rain: null`), and **Compound** (`rain + tide/surge`), with compound interaction synergy $\max(0,\; d_{\text{compound}} - \max(d_{\text{rain}}, d_{\text{coast}}))$ following *Grimley et al. (2025)* (`doi:10.1029/2023WR036727`) and *Eilander et al. (2023)*.

---

## 1. Tier B — SFPUC 100-Yr Benchmark (`100yr` Rain-Only Primary vs. Compound Continuity)

Because the SFPUC 100-Yr Storm Flood Risk Map (`jzu3-4yxp`) and Flood Elevations (`wppz-u2hi`) model pluvial storm flooding without Bay tides, `sf_citywide_100yr_rain` (`constant_msl`) is the primary apples-to-apples Tier B benchmark in `v0.7`. `sf_citywide_100yr_slr0ft` (compound `MHHW + 0.35 m`) is reported alongside for `v0.6.1` continuity.

| Scenario (Mode) | Raw HR / FAR / CSI | Filtered (5,574 m²) HR / FAR / CSI | `wppz-u2hi` All-Cell RMSE / MAE / Bias / $\rho$ (Midpoint) | `wppz-u2hi` Mutually-Wet RMSE / Bias / $r$ / $\rho$ (Midpoint) |
| --- | --- | --- | --- | --- |
| `100yr_rain` (Rain Only — **Primary**) | 0.3897 / 0.6762 / 0.2149 | 0.3565 / 0.4974 / 0.2635 | 0.3279 m / 0.1174 m / +0.0823 m / 0.7919 | 0.4886 m / +0.2735 m / 0.7308 / 0.7613 |
| `100yr_slr0ft` (Compound — `v0.6.1` Continuity) | 0.3911 / 0.7177 / 0.1961 | 0.3588 / 0.5945 / 0.2351 | 0.3252 m / 0.1168 m / +0.0838 m / 0.7957 | 0.4857 m / +0.2727 m / 0.7357 / 0.7619 |

### `wppz-u2hi` Raw Rounded-Up (`contourmax`) Comparison

| Scenario | All-Cell RMSE / MAE / Bias / $\rho$ | Mutually-Wet Cells ($N$) | Mutually-Wet RMSE / MAE / Bias / $r$ / $\rho$ |
| --- | --- | --- | --- |
| `100yr_rain` (Rain Only) | 0.3092 m / 0.0964 m / +0.0364 m / 0.8424 | 186,101 | 0.4149 m / 0.2219 m / +0.1327 m / 0.7350 / 0.7671 |
| `100yr_slr0ft` (Compound) | 0.3057 m / 0.0956 m / +0.0379 m / 0.8464 | 187,158 | 0.4122 m / 0.2225 m / +0.1320 m / 0.7395 / 0.7677 |

---

## 2. 4-AR Historical Hazard Decomposition (*Grimley et al., 2025*)

### 2.1 Flooded Land Area Attribution (`>= 0.05 m` / 2 in and `>= 0.1524 m` / 6 in)

Compound flooded area is partitioned into four mutually exclusive driver classes (`Rain Only` + `Coast Only` + `Both` + `Synergy Only` = `Compound Total`), alongside total area with compound interaction synergy $\ge$ threshold.

#### Threshold `>= 0.05 m (2 in)`

| Event | Rain-Only (km²) | Coast-Only (km²) | Compound (km²) | Rain Driver | Coast Driver | Both Drivers | Synergy-Only New | Synergy Depth $\ge$ Thr (km²) | Max Synergy (m) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Oct 24, 2021 Atmospheric River | 2.558 | 0.508 | 2.826 | 2.306 (81.6%) | 0.257 (9.1%) | 0.251 (8.9%) | 0.012 (0.4%) | 0.043 | 0.780 |
| Dec 31, 2022 Atmospheric River | 2.034 | 0.503 | 2.346 | 1.824 (77.7%) | 0.292 (12.5%) | 0.210 (8.9%) | 0.020 (0.8%) | 0.082 | 0.774 |
| Jan 9, 2023 Atmospheric River | 0.809 | 0.507 | 1.121 | 0.607 (54.2%) | 0.306 (27.3%) | 0.200 (17.9%) | 0.008 (0.7%) | 0.029 | 0.765 |
| Nov 22, 2024 Atmospheric River | 2.827 | 0.406 | 3.166 | 2.613 (82.5%) | 0.190 (6.0%) | 0.214 (6.8%) | 0.149 (4.7%) | 0.468 | 1.456 |

#### Threshold `>= 0.1524 m (6 in)`

| Event | Rain-Only (km²) | Coast-Only (km²) | Compound (km²) | Rain Driver | Coast Driver | Both Drivers | Synergy-Only New | Synergy Depth $\ge$ Thr (km²) | Max Synergy (m) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Oct 24, 2021 Atmospheric River | 1.547 | 0.460 | 1.837 | 1.368 (74.5%) | 0.280 (15.3%) | 0.179 (9.7%) | 0.010 (0.5%) | 0.016 | 0.780 |
| Dec 31, 2022 Atmospheric River | 1.158 | 0.454 | 1.449 | 0.980 (67.6%) | 0.275 (19.0%) | 0.178 (12.3%) | 0.016 (1.1%) | 0.045 | 0.774 |
| Jan 9, 2023 Atmospheric River | 0.540 | 0.459 | 0.828 | 0.364 (43.9%) | 0.283 (34.2%) | 0.175 (21.2%) | 0.006 (0.7%) | 0.010 | 0.765 |
| Nov 22, 2024 Atmospheric River | 1.691 | 0.368 | 2.001 | 1.509 (75.4%) | 0.185 (9.3%) | 0.181 (9.1%) | 0.125 (6.3%) | 0.354 | 1.456 |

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
| Oct 24, 2021 Atmospheric River (567) | `rain` | 4.06% / 3.85% / 1.054x / 0.5023 | 53.62% / 38.05% / 1.409x / 0.5832 | 79.01% / 69.30% / 1.140x / 0.5498 |
| Dec 31, 2022 Atmospheric River (424) | `rain` | 7.08% / 3.05% / 2.320x / 0.5221 | 58.73% / 35.95% / 1.634x / 0.6351 | 77.59% / 66.95% / 1.159x / 0.5958 |
| Jan 9, 2023 Atmospheric River (403) | `rain` | 0.99% / 0.55% / 1.805x / 0.5061 | 34.74% / 22.30% / 1.558x / 0.6058 | 70.47% / 56.40% / 1.249x / 0.5822 |
| Nov 22, 2024 Atmospheric River (536) | `rain` | 10.63% / 4.30% / 2.473x / 0.5424 | 56.90% / 37.50% / 1.517x / 0.6114 | 82.65% / 67.90% / 1.217x / 0.5817 |
| Oct 24, 2021 Atmospheric River (567) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.53% / 1.10% / 0.481x / 0.4980 | 1.23% / 2.15% / 0.574x / 0.4949 |
| Dec 31, 2022 Atmospheric River (424) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.94% / 1.10% / 0.858x / 0.4992 | 2.36% / 2.15% / 1.097x / 0.5015 |
| Jan 9, 2023 Atmospheric River (403) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.05% / 0.000x / 0.4948 | 1.24% / 2.10% / 0.591x / 0.4951 |
| Nov 22, 2024 Atmospheric River (536) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.15% / 0.000x / 0.4943 | 0.75% / 2.20% / 0.339x / 0.4925 |
| Oct 24, 2021 Atmospheric River (567) | `compound` | 4.06% / 3.85% / 1.054x / 0.5023 | 53.62% / 38.05% / 1.409x / 0.5830 | 79.01% / 69.45% / 1.138x / 0.5490 |
| Dec 31, 2022 Atmospheric River (424) | `compound` | 7.08% / 3.10% / 2.282x / 0.5219 | 58.73% / 35.95% / 1.634x / 0.6342 | 77.59% / 67.05% / 1.157x / 0.5950 |
| Jan 9, 2023 Atmospheric River (403) | `compound` | 0.99% / 0.55% / 1.805x / 0.5061 | 34.74% / 22.40% / 1.551x / 0.6046 | 70.47% / 56.60% / 1.245x / 0.5810 |
| Nov 22, 2024 Atmospheric River (536) | `compound` | 10.63% / 4.40% / 2.417x / 0.5419 | 56.90% / 37.50% / 1.517x / 0.6110 | 82.65% / 68.00% / 1.215x / 0.5806 |
| **4-AR Unweighted Mean** | | | | |
| 4-AR Mean | `rain` | 5.69% / 2.94% / 1.913x / 0.5182 | 51.00% / 33.45% / 1.530x / 0.6089 | 77.43% / 65.14% / 1.191x / 0.5774 |
| 4-AR Mean | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.37% / 1.10% / 0.335x / 0.4965 | 1.40% / 2.15% / 0.650x / 0.4960 |
| 4-AR Mean | `compound` | 5.69% / 2.98% / 1.889x / 0.5180 | 51.00% / 33.47% / 1.528x / 0.6082 | 77.43% / 65.28% / 1.189x / 0.5764 |
| **4-AR Pooled** | | | | |
| 4-AR Pooled (1,930) | `rain` | 5.91% / 2.94% / 2.011x / 0.5197 | 51.71% / 33.45% / 1.546x / 0.6096 | 77.93% / 65.14% / 1.196x / 0.5777 |
| 4-AR Pooled (1,930) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.36% / 1.10% / 0.330x / 0.4966 | 1.35% / 2.15% / 0.627x / 0.4957 |
| 4-AR Pooled (1,930) | `compound` | 5.91% / 2.97% / 1.985x / 0.5195 | 51.71% / 33.48% / 1.545x / 0.6089 | 77.93% / 65.28% / 1.194x / 0.5767 |

### 2.4 Tier C — SF Emergency Dispatches (Street Right-of-Way Controls, `>= 0.05 m`)

Format: `Capture / Control Rate / Lift / ROC-AUC` at `25 m` (and `0 m` / `50 m` in summary rows).

| Event / Summary | Mode | 0 m | 25 m | 50 m |
| --- | --- | --- | --- | --- |
| Oct 24, 2021 Atmospheric River (64) | `rain` | 4.69% / 3.85% / 1.218x / 0.4967 | 51.56% / 38.05% / 1.355x / 0.5729 | 78.12% / 69.30% / 1.127x / 0.5609 |
| Dec 31, 2022 Atmospheric River (66) | `rain` | 19.70% / 3.05% / 6.458x / 0.5789 | 56.06% / 35.95% / 1.559x / 0.6368 | 83.33% / 66.95% / 1.245x / 0.6420 |
| Jan 9, 2023 Atmospheric River (33) | `rain` | 0.00% / 0.55% / 0.000x / 0.4938 | 24.24% / 22.30% / 1.087x / 0.5172 | 66.67% / 56.40% / 1.182x / 0.5561 |
| Nov 22, 2024 Atmospheric River (50) | `rain` | 16.00% / 4.30% / 3.721x / 0.5716 | 46.00% / 37.50% / 1.227x / 0.5752 | 84.00% / 67.90% / 1.237x / 0.6194 |
| Oct 24, 2021 Atmospheric River (64) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.10% / 0.000x / 0.4945 | 0.00% / 2.15% / 0.000x / 0.4888 |
| Dec 31, 2022 Atmospheric River (66) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.10% / 0.000x / 0.4945 | 1.52% / 2.15% / 0.705x / 0.4962 |
| Jan 9, 2023 Atmospheric River (33) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.00% / 1.05% / 0.000x / 0.4948 | 3.03% / 2.10% / 1.443x / 0.5040 |
| Nov 22, 2024 Atmospheric River (50) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 2.00% / 1.15% / 1.739x / 0.5043 | 2.00% / 2.20% / 0.909x / 0.4987 |
| Oct 24, 2021 Atmospheric River (64) | `compound` | 4.69% / 3.85% / 1.218x / 0.4967 | 51.56% / 38.05% / 1.355x / 0.5722 | 78.12% / 69.45% / 1.125x / 0.5593 |
| Dec 31, 2022 Atmospheric River (66) | `compound` | 19.70% / 3.10% / 6.354x / 0.5786 | 56.06% / 35.95% / 1.559x / 0.6358 | 83.33% / 67.05% / 1.243x / 0.6409 |
| Jan 9, 2023 Atmospheric River (33) | `compound` | 0.00% / 0.55% / 0.000x / 0.4938 | 24.24% / 22.40% / 1.082x / 0.5162 | 66.67% / 56.60% / 1.178x / 0.5547 |
| Nov 22, 2024 Atmospheric River (50) | `compound` | 16.00% / 4.40% / 3.636x / 0.5711 | 46.00% / 37.50% / 1.227x / 0.5745 | 84.00% / 68.00% / 1.235x / 0.6183 |
| **4-AR Unweighted Mean** | | | | |
| 4-AR Mean | `rain` | 10.10% / 2.94% / 2.849x / 0.5352 | 44.46% / 33.45% / 1.307x / 0.5755 | 78.03% / 65.14% / 1.198x / 0.5946 |
| 4-AR Mean | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.50% / 1.10% / 0.435x / 0.4970 | 1.64% / 2.15% / 0.764x / 0.4969 |
| 4-AR Mean | `compound` | 10.10% / 2.98% / 2.802x / 0.5350 | 44.46% / 33.47% / 1.306x / 0.5747 | 78.03% / 65.28% / 1.195x / 0.5933 |
| **4-AR Pooled** | | | | |
| 4-AR Pooled (213) | `rain` | 11.27% / 2.94% / 3.836x / 0.5407 | 47.42% / 33.45% / 1.418x / 0.5893 | 79.34% / 65.14% / 1.218x / 0.6053 |
| 4-AR Pooled (213) | `coast` | 0.00% / 0.00% / n/a / 0.5000 | 0.47% / 1.10% / 0.427x / 0.4969 | 1.41% / 2.15% / 0.655x / 0.4958 |
| 4-AR Pooled (213) | `compound` | 11.27% / 2.97% / 3.787x / 0.5405 | 47.42% / 33.48% / 1.417x / 0.5884 | 79.34% / 65.28% / 1.216x / 0.6040 |

---

## 3. Design Storm Hazard Decomposition (`10yr` & `100yr` × `0 / +1 / +3 / +5 ft` SLR)

Flooded valid-land area (`>= 0.05 m` / 2 in) comparing Rain-Only (`constant_msl`), Coast-Only (`winter_tide`), and Compound (`rain + winter_tide`).

| Design Scenario | Rain-Only (km²) | Coast-Only (km²) | Compound (km²) | Rain Driver (km²) | Coast Driver (km²) | Both (km²) | Synergy-Only New (km²) | Synergy $\ge$ 0.05 m (km²) | Max Synergy (m) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `sf_citywide_10yr_slr0ft` | 3.099 | 0.853 | 3.892 | 2.841 | 0.554 | 0.258 | 0.238 | 0.828 | 1.577 |
| `sf_citywide_10yr_slr1ft` | 3.099 | 1.265 | 4.224 | 2.774 | 0.860 | 0.325 | 0.265 | 1.169 | 1.905 |
| `sf_citywide_10yr_slr3ft` | 3.099 | 2.683 | 5.370 | 2.556 | 2.022 | 0.543 | 0.249 | 1.373 | 2.031 |
| `sf_citywide_10yr_slr5ft` | 3.099 | 4.707 | 7.033 | 2.291 | 3.818 | 0.808 | 0.116 | 1.168 | 2.282 |
| `sf_citywide_100yr_slr0ft` | 6.653 | 0.853 | 7.367 | 6.329 | 0.495 | 0.323 | 0.221 | 0.819 | 1.577 |
| `sf_citywide_100yr_slr1ft` | 6.653 | 1.265 | 7.652 | 6.223 | 0.763 | 0.429 | 0.237 | 1.121 | 1.906 |
| `sf_citywide_100yr_slr3ft` | 6.653 | 2.683 | 8.597 | 5.775 | 1.710 | 0.877 | 0.235 | 1.438 | 2.031 |
| `sf_citywide_100yr_slr5ft` | 6.653 | 4.707 | 9.879 | 5.123 | 3.104 | 1.529 | 0.122 | 1.187 | 2.282 |

---

## 4. Coast-Only Inundation Matrix (`winter_tide` vs. `surge_100yr` × `0 / +1 / +3 / +5 ft` SLR)

| Coast-Only Scenario | Coastal Tier | SLR | Flooded Land $\ge$ 0.05 m (km²) | Flooded Land $\ge$ 0.1524 m (km²) | Max Land Depth (m) |
| --- | --- | --- | ---: | ---: | ---: |
| `sf_citywide_coast_winter_tide_slr0ft` | `winter_tide` | `+0ft` | 0.853 | 0.760 | 4.177 |
| `sf_citywide_coast_winter_tide_slr1ft` | `winter_tide` | `+1ft` | 1.265 | 1.102 | 4.139 |
| `sf_citywide_coast_winter_tide_slr3ft` | `winter_tide` | `+3ft` | 2.683 | 2.314 | 4.049 |
| `sf_citywide_coast_winter_tide_slr5ft` | `winter_tide` | `+5ft` | 4.707 | 4.389 | 4.307 |
| `sf_citywide_coast_surge_100yr_slr0ft` | `surge_100yr` | `+0ft` | 1.271 | 1.126 | 3.722 |
| `sf_citywide_coast_surge_100yr_slr1ft` | `surge_100yr` | `+1ft` | 2.129 | 1.840 | 4.086 |
| `sf_citywide_coast_surge_100yr_slr3ft` | `surge_100yr` | `+3ft` | 4.221 | 3.854 | 4.288 |
| `sf_citywide_coast_surge_100yr_slr5ft` | `surge_100yr` | `+5ft` | 6.028 | 5.749 | 5.359 |

---

## 5. Canonical `benchmark/sf_v1` Verification

- **Status:** compound unchanged from v0.6.1; v0.7 adds rain-only & coast-only modes
- **Summary:** Existing frozen v0.6.1 compound simulations are unmodified. Tier B primary pluvial score shifts to sf_citywide_100yr_rain (constant_msl), with sf_citywide_100yr_slr0ft reported alongside for continuity.
