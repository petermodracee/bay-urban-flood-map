# SF Bay Urban Flood Map v0.6.1 — Phase 3 Sensitivity Report

## 1. Drainage-Rate Sensitivity Sweep (Item 19)

SFPUC's Sewer System Improvement Program (SSIP) Level of Service (LOS) design storm is the **5-year, 3-hour storm (1.28 in / 32.51 mm)**, implying a mean drainage rate of **10.84 mm/hr** (comparable to England's Environment Agency 12–18 mm/hr urban default).

![Drainage-rate sensitivity sweep](figures/sf_v061_drainage_sweep.png)

| Rate (mm/hr) | Tier B Raw CSI | Tier B Filtered CSI (FAR) | Tier D 3-AR Pooled 25 m RoW (Cap / Lift / AUC) | Tier C 3-AR Pooled 25 m RoW (Cap / AUC) | Tier E NFIP Area $\tau_b$ |
| --- | --- | --- | --- | --- | --- |
| 2.5 | 0.1935 | 0.2345 (0.6598) | 61.62% / 1.475x / 0.6083 | 55.83% / 0.5830 | 0.1802 |
| 5.0 | 0.1961 | 0.2351 (0.5945) | 49.71% / 1.512x / 0.6048 | 47.85% / 0.5866 | 0.1831 |
| 10.0 | 0.1402 | 0.1344 (0.6137) | 7.89% / 1.442x / 0.5330 | 6.75% / 0.5141 | 0.1849 |
| 15.0 | 0.0727 | 0.0403 (0.8076) | 0.29% / 0.269x / 0.4964 | 0.00% / 0.4945 | 0.1934 |
| 20.0 | 0.0257 | 0.0016 (0.9903) | 0.29% / 0.269x / 0.4964 | 0.00% / 0.4945 | 0.1859 |

## 2. Atlas 14 Vol. 6 Temporal Distribution Sensitivity (Item 21)

Temporal distribution: **CA Region 8 24-hr ALL CASES 50% (median)** vs. alternating block (at 5.0 mm/hr Tier 0).

| Scenario | Method | Peak Intensity (mm/hr) | Flooded $\ge 0.05$ m (km²) | Flooded $\ge 0.1524$ m (km²) | Tier B Raw / Filtered CSI |
| --- | --- | --- | --- | --- | --- |
| sf_citywide_10yr_slr0ft | Alternating Block | 44.00 | 3.892 | 2.530 | n/a |
| sf_citywide_10yr_slr0ft | Atlas 14 TD (50%) | 4.81 | 1.041 | 0.924 | n/a |
| sf_citywide_100yr_slr0ft | Alternating Block | 66.80 | 7.367 | 5.138 | 0.1961 / 0.2351 |
| sf_citywide_100yr_slr0ft | Atlas 14 TD (50%) | 7.66 | 4.145 | 2.893 | 0.1286 / 0.1196 |

## 3. Tier A Leave-One-Gauge-Out Geometry Check (Item 20)

- **In-domain gauges:** 9414290 (Presidio)
- **Out-of-domain gauges:** 9414750 (Alameda), 9414863 (Richmond), 9414523 (Redwood City)
- **Status:** Retained as boundary-condition QA for SF-only domain; leave-one-gauge-out deferred to multi-gauge v0.7+/v1.0 domain.
