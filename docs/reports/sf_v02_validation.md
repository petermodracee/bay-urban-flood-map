# San Francisco Citywide v0.2 Dual Validation Report

## Model Configuration
- **Region:** `sf_citywide`
- **Uniform Drainage Capacity:** `5.0 mm/hr`
- **Paved Manning's n:** `0.030`
- **Depth Threshold (SFPUC):** `0.1524 m` (`6 in`)

## 1. Citywide SFPUC 100-Year Storm Validation (`sf_citywide_100yr_slr0ft`)

| Scope | Hit Rate | False Alarm Ratio | CSI | Land Cells | Obs Flood Cells | Mod Flood Cells |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Citywide Land (>= 0.5 m)** | 0.3911 | 0.7177 | 0.1961 | — | — | — |
| Mission | 0.2615 | 0.7174 | 0.1571 | 1,300,000 | 51,328 | 47,490 |
| Alemany | 0.4467 | 0.1353 | 0.4175 | 1,170,000 | 123,492 | 63,800 |
| SOMA / Mission Bay | 0.4719 | 0.4171 | 0.3528 | 1,500,259 | 234,117 | 189,548 |
| Marina / Crissy Field | 0.3186 | 0.9018 | 0.0811 | 1,072,087 | 11,256 | 36,534 |
| Sunset / Lake Merced | 0.3215 | 0.8282 | 0.1261 | 6,326,437 | 114,496 | 214,263 |
| Bayview / Islais Creek | 0.4129 | 0.5438 | 0.2767 | 2,371,471 | 253,710 | 229,641 |
| Visitacion Valley | 0.0772 | 0.9756 | 0.0189 | 1,190,387 | 7,736 | 24,420 |

## 2. Dec 31, 2022 Atmospheric River Hindcast vs. SF 311 Reports (3-Way Comparison)

- **311 Flood Reports Evaluated:** `424` of `424` points on valid land (`dropped=0`)
- **Random Dry Control Points:** `2000`

| Buffer | AR >= 0.05 m Hit Rate | AR 0.05 m Ctrl Rate | AR 0.05 m Lift | AR >= 0.1524 m Hit Rate | AR 0.1524 m Lift | SFPUC Hit Rate | SFPUC Lift | AR ROC-AUC |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 m | 7.1% (30) | 2.1% | 3.45x | 4.2% (18) | 4.47x | 21.7% (92) | 9.64x | 0.5284 |
| 25 m | 58.7% (249) | 30.9% | 1.90x | 37.3% (158) | 1.84x | 27.1% (115) | 6.16x | 0.6605 |
| 50 m | 77.6% (329) | 59.6% | 1.30x | 64.4% (273) | 1.45x | 29.9% (127) | 4.99x | 0.6344 |

## 3. 311 Subtype Breakdown (`50 m` buffer)

| Service Subtype | Count | AR >= 0.05 m (25 m) | AR >= 0.05 m (50 m) | AR >= 0.1524 m (50 m) | SFPUC (50 m) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Flooding | 356 | 61.8% | 79.8% | 67.4% | 33.1% |
| Sewage_back_up | 51 | 39.2% | 64.7% | 45.1% | 13.7% |
| other | 15 | 53.3% | 73.3% | 60.0% | 13.3% |
| Odor | 1 | 100.0% | 100.0% | 100.0% | 0.0% |
| Water_leak | 1 | 0.0% | 0.0% | 0.0% | 0.0% |

## 4. Top SF Neighborhoods by Dec 31, 2022 311 Volume (`50 m` buffer)

| Neighborhood | 311 Calls | AR >= 0.05 m (25 m) | AR >= 0.05 m (50 m) | AR >= 0.1524 m (50 m) | SFPUC (50 m) |
| --- | ---: | ---: | ---: | ---: | ---: |
| South of Market | 67 | 91.0% | 100.0% | 95.5% | 73.1% |
| Mission | 27 | 88.9% | 96.3% | 96.3% | 70.4% |
| Bernal Heights | 26 | 34.6% | 69.2% | 53.8% | 34.6% |
| Central Waterfront | 14 | 92.9% | 100.0% | 100.0% | 35.7% |
| Civic Center | 12 | 75.0% | 100.0% | 75.0% | 50.0% |
| Western Addition | 11 | 100.0% | 100.0% | 63.6% | 18.2% |
| Lower Pacific Heights | 10 | 80.0% | 80.0% | 70.0% | 60.0% |
| Pacific Heights | 10 | 30.0% | 90.0% | 70.0% | 0.0% |
| Noe Valley | 9 | 44.4% | 66.7% | 66.7% | 0.0% |
| Potrero Hill | 9 | 33.3% | 66.7% | 66.7% | 0.0% |
| Seacliff | 9 | 0.0% | 0.0% | 0.0% | 0.0% |
| Glen Park | 8 | 37.5% | 75.0% | 62.5% | 0.0% |

## 5. Diagnostic Clusters

### Top Land False-Positive Clusters (`sf_citywide_100yr_slr0ft` vs. SFPUC)

| Area (`m^2`) | Centroid Easting (`m`) | Centroid Northing (`m`) |
| ---: | ---: | ---: |
| 172,400 | 543380.0 | 4178032.7 |
| 96,000 | 543205.0 | 4178038.9 |
| 95,200 | 543639.9 | 4176383.6 |
| 77,200 | 552476.2 | 4173374.6 |
| 73,600 | 547845.9 | 4184306.0 |
| 65,200 | 553618.1 | 4175437.1 |
| 64,800 | 554603.7 | 4175296.3 |
| 64,000 | 555334.6 | 4177172.4 |

### Top Missed 311 Clusters (`AR < 0.05 m` at `50 m`)

| Neighborhood | Missed / Total | Caught by SFPUC | Sample Addresses |
| --- | ---: | ---: | --- |
| Seacliff | 9 / 9 | 0 | Intersection of 24TH AVE and WEST CLAY ST, 107 24TH AVE, SAN FRANCISCO, CA, 94121 |
| Bernal Heights | 8 / 26 | 1 | Intersection of COLERIDGE ST and HEYMAN AVE, 66 FAIR AVE, SAN FRANCISCO, CA, 94110, 1 LUNDYS LN, SAN FRANCISCO, CA, 94110 |
| Golden Gate Park | 4 / 6 | 0 | Intersection of 25TH AVE and MARTIN LUTHER KING JR DR, Intersection of JOHN F KENNEDY DR and KEZAR DR, GGP Conservatory of Flowers, , SAN FRANCISCO, CA, 94122 |
| Miraloma Park | 4 / 6 | 0 | 1257 BOSWORTH ST, SAN FRANCISCO, CA, 94131, 238 JUANITA WAY, SAN FRANCISCO, CA, 94127, 236 JUANITA WAY, SAN FRANCISCO, CA, 94127 |
| University Mound | 4 / 5 | 0 | 1236 WAYLAND ST, SAN FRANCISCO, CA, 94134, Intersection of CAMBRIDGE ST and WAYLAND ST, 486 AMHERST ST, SAN FRANCISCO, CA, 94134 |
| Visitacion Valley | 4 / 5 | 0 | 16 ARLETA AVE, SAN FRANCISCO, CA, 94134, 87 ALPHA ST, SAN FRANCISCO, CA, 94134, 1 TUCKER AVE, SAN FRANCISCO, CA, 94134 |
| Dolores Heights | 3 / 5 | 0 | 3770 CESAR CHAVEZ ST, SAN FRANCISCO, CA, 94110, 177 LIBERTY ST, SAN FRANCISCO, CA, 94110, 454 LIBERTY ST, SAN FRANCISCO, CA, 94114 |
| Midtown Terrace | 3 / 4 | 0 | 26 OLYMPIA WAY, SAN FRANCISCO, CA, 94131 |
| Noe Valley | 3 / 9 | 0 | Intersection of DIAMOND ST and DUNCAN ST, 4254 CESAR CHAVEZ ST, SAN FRANCISCO, CA, 94131, 4230 CESAR CHAVEZ ST, SAN FRANCISCO, CA, 94131 |
| Potrero Hill | 3 / 9 | 0 | Intersection of 25TH ST and WISCONSIN ST, 1637 19TH ST, SAN FRANCISCO, CA, 94107, 310 MISSOURI ST, SAN FRANCISCO, CA, 94107 |
