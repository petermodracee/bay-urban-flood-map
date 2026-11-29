# Attribution & Licensing — `benchmark/sf_v1`

| Dataset | Provider / Source | License / Terms | Notes |
| --- | --- | --- | --- |
| **SF 311 Flood/Sewer Reports** | City & County of San Francisco / DataSF | **Open Data Commons PDDL** | Trimmed to `id, timestamp, category, lon, lat, event, split`; free-text stripped. |
| **SF DEM (`2zdj-bwza`) & SFFD (`nuek-vuh3`) Dispatches** | City & County of San Francisco / DataSF | **Open Data Commons PDDL** | Trimmed & snapped to OSM road network. |
| **SFPUC 100-Yr Flood Risk (`jzu3-4yxp`) & Flood Elevations (`wppz-u2hi`)** | San Francisco Public Utilities Commission / DataSF | **Open Data Commons PDDL** | `wppz-u2hi` in SFCD ft (`+11.35 ft` to NAVD88). |
| **NOAA CO-OPS Tide Gauges & MRMS QPE** | NOAA National Ocean Service / NSSL | **Public Domain** (U.S. Government) | Stations `9414290`, `9414750`, `9414863`, `9414523` (`NAVD88`). |
| **OpenFEMA NFIP Redacted Claims (`v3/NfipClaims`)** | FEMA OpenFEMA | **Public Domain** (U.S. Government) | Tract-aggregated counts and paid losses. |
| **U.S. Census ACS 5-Year (`B19013`)** | U.S. Census Bureau | **Public Domain** (U.S. Government) | Tract-level median household income. |
| **Google Research Groundsource** | Google Research (Zenodo `18647054`) | **CC BY 4.0** | Credit *Google Research Groundsource (CC BY 4.0)*. Storm-date catalog only. |
| **OpenStreetMap Road Network** | OpenStreetMap contributors | **ODbL 1.0** | Used to derive `control_points_row` and snap Tier C dispatches. |
