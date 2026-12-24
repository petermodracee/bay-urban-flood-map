# WEB_SPEC.md — MapLibre Frontend Specification

## 1. Tech Stack (`web/`)
- **Build Tool:** Vite (vanilla JS or TypeScript; keep dependencies minimal).
- **Mapping:** `maplibre-gl` + `@geomatico/maplibre-cog-protocol` for serverless COG streaming, client-side color functions (`setColorFunction`), and pixel value queries (`locationValues`).
- **Vector Overlays:** Lightweight GeoJSON (`< 2 MB`) for current SF validation and contour overlays (`pmtiles` protocol planned for `v1.0` regional vector layers).
- **Hosting Target:** Static files only (Cloudflare Pages / GitHub Pages + R2/S3 for COGs). Hosted R2 objects live under immutable version prefixes (`<version>/<filename>`, `Cache-Control: public, max-age=31536000, immutable`) fronted by an unversioned `latest.json` pointer (`max-age=300`). `web/src/dataUrls.js` resolves the manifest via `latest.json` (or a build-time `VITE_DATA_VERSION` pin to `<version>/manifest.json`, with `404` fallback to unversioned `manifest.json`) and loads versioned asset paths against `VITE_DATA_BASE_URL`. In local dev/preview, `web/vite.config.js` serves `data/web_outputs/` at `/data/` (transparently falling back from `/data/<version>/<file>` to flat `data/web_outputs/<file>`) with HTTP `Range` request support.

## 2. Visual Hierarchy & Layer Ordering
Street legibility is critical for urban flood maps. Use a free, no-API-key vector basemap (e.g., OpenFreeMap Positron) and always insert flood-depth COG layers **below** the basemap's road-label and building-outline layers (using MapLibre's `beforeId` parameter).

## 3. Color Ramps & Units
All COG pixels are `Float32` meters (`< 0.05 m` is NoData/transparent). Convert to **inches** (if `< 12 in`) or **feet** (if `>= 12 in`) in tooltips and legends.

- **Flood Depth (`depth`):** Sequential blue-to-indigo ramp:
  - `0.05 m – 0.15 m` (2–6 in): Light cyan (nuisance ponding)
  - `0.15 m – 0.30 m` (6–12 in): Medium blue (curb overtopping / SFPUC threshold)
  - `0.30 m – 0.91 m` (1–3 ft): Deep blue (impassable to passenger vehicles)
  - `> 0.91 m` (> 3 ft): Dark indigo/purple (severe inundation)
- **Drainage Lock Delta (`delta`):** Distinct warm ramp (amber → crimson) to visually separate *added SLR-driven flooding* from baseline pooling.
- **Compound Interaction Synergy (`synergy`, `v0.7+`):** Distinct magenta/fuchsia ramp (`#f5d0fe` → `#e879f9` → `#c026d3` → `#86198f` / `#4a044e`) in `web/src/floodColors.js` to isolate nonlinear extra depth $\max(0,\; d_{\text{compound}} - \max(d_{\text{rain}}, d_{\text{coast}}))$ cleanly from both `depth` (blue-indigo) and `delta` (amber-crimson).

## 4. Core UI Controls (v0.1)
- **Scenario Switcher:** Driven by `manifest.json` (Storm intensity × SLR increment + Delta view).
- **Benchmark Overlay Toggle (v0.1):** Toggle SFPUC 100-Year Storm Flood Risk polygon outline on/off for visual comparison.
- **Opacity Slider:** Adjust flood raster transparency (`0% – 100%`, default `75%`).
- **Click-to-Query Popup:** Clicking any flooded pixel reads the raw COG value via `locationValues` and displays depth in both imperial and metric (e.g., `14 in (0.36 m)`).
- **Disclaimer Banner:** Clearly state that this is an experimental overland pooling & tidal-lock model (not a parcel-level pipe-capacity or FEMA regulatory map).

## 5. v0.6 Viewer Upgrades
- **Docked Sidebar & Navigation:** Collapsible `320px` left sidebar panel (`scrollbar-gutter: stable`) with live `manifest.json` metadata (`version`, `drainage_tier`, `rain_source`), grouped Coincident Stress Scenarios vs. Historical AR storm selector, shareable URL hash state (`#storm=&slr=&metric=&lat=&lng=&z=&3d=`), quick-jump hotspot chips, and a bounded SF Photon address/intersection search.
- **3D Terrain (`hybrid-dem://`):** A `3D` toggle beneath the top-right compass dial switches `maxPitch` (`0°` locked in 2D, `70°` in 3D), pitches to `55°`, and streams our `4 m` `EPSG:3857` LiDAR DEM COG (`dem_cog`, `raw >= 0 m`) composited pixel-for-pixel over AWS Terrarium outside SF (`hybrid-dem://`), paired with DEM hillshade, `10 m` topographic contours (`topo_contours`), and directional-lit `fill-extrusion` buildings. Middle-mouse drag rotates bearing and tilts pitch (when `3D` is enabled).
- **Highways & Elevated Bridges (2.5D, off by default):** Optional `transportation` vector overlay rendering at-grade highways and elevated bridges (`brunnel == "bridge"`) with a soft drop shadow and deck casing above the flood COG, plus an inline sub-legend.
- **Validation Overlays (plain-English UI labels, off by default):** SFPUC 100-Yr Flood Risk, per-storm 311 Reports, per-storm Traffic & Rescues, NOAA Tide Gauge (`NAVD88`), and FEMA NFIP Claims (44 positive-claim census tracts with claim-count choropleth legend). Shared singleton `Popup` uses `closeOnClick: false` and a `±6 px` click hit-box for single-click inspection.
- **About & Methodology Pages (`web/about.html` & `web/methodology.html`):** Two separate static Vite entrypoints sharing `web/src/methodology.css` and Public Sans typography, linked from the sidebar and disclaimer modal — a 6th-grade plain-English About explainer (`about.html`, with inline SVG workflow diagram and `v0.7.0` validation highlights) and a graduate-level technical Methodology research paper (`methodology.html`, with governing equations, `v0.2`–`v0.7.0` ablation/calibration/decomposition tables with metric footnotes, AI/use disclosure, data sources, and unified references). All three HTML entrypoints include `schema.org` JSON-LD, Open Graph/Twitter metadata, canonical links, and static crawl/brand assets in `web/public/` (`favicon.svg`, `og-preview.jpg`, `robots.txt`, `sitemap.xml`). **Maintenance invariant:** Both `web/about.html` and `web/methodology.html` (version number, date byline, validation numbers, scenario coverage, and methodology/limitation notes) must be updated with every version change or milestone release.

## 6. v0.7 Viewer Upgrades (Hazard Mode Separation)
- **3-Way Hazard Mode Segmented Toggle:** Positioned above the event selector in the order **`Rain Only` | `Compound` | `Coast Only`**, centered on **`Compound`** by default, with backwards-compatible `#mode=rain|compound|coast` (and `#tier=` for design coastal tiers) URL hash state:
  - **Rain Only (`rain`):** Storm selector (`100-Yr`, `10-Yr`, Historical ARs); SLR dropdown disabled with `"Constant MSL (Bay)"` (coastal domain) or `"Free Outflow"` (inland non-tidal domain); Metric locked to `Depth`.
  - **Compound (`compound`, default):** Storm selector + SLR selector + 3-way Metric toggle (`Depth` | `SLR Delta` | `Synergy`).
  - **Coast Only (`coast`):** Coastal Tide / Surge selector (`Winter Storm Tide (MHHW + 0.35 m)` | `100-Yr Coastal Surge (NOAA 1% AEP)` | Historical AR Observed Tides) + SLR selector (`0 / +1 / +3 / +5 ft`, disabled for observed tides) + Metric (`Depth` | `SLR Delta`).
  - **Inland-Only Graceful Degradation:** When `manifest.json` contains only `"mode": "rain"` scenarios, `Compound` and `Coast Only` buttons are automatically disabled and hidden, defaulting cleanly to `Rain Only`.
- **Scenario Summary Stats & Empty-Scenario Notice:** Displays per-scenario `wet_area_km2` and `max_depth_m` below the metric toggle and shows a clear non-error status badge (e.g., *"No compound synergy ≥ 2 in (0.05 m) for this scenario."*) whenever `wet_area_km2 === 0`.
- **Compound Click-to-Query Attribution Popup:** Clicking any cell in **Compound** mode queries the matching `compound`, `rain`, and `coast` COGs in parallel via `locationValues` and displays an inline attribution grid (`Compound`, `Rain only`, `Coast only`, and `Synergy`).

## 7. v0.8 Multi-Region Viewer & Multi-Page Documentation Architecture
- **Unified Multi-Region Canvas (`web/src/multiRegion.js`):** Loads `regions.json` (with fallback to single-region `manifest.json`) and mounts all modeled Bay Area regions concurrently (each region's active scenario COG, low-zoom dashed domain outlines, merged Tier A/E/contour overlays, distinct Tier B toggles for **SFPUC 100-Yr Pluvial** vs. **FEMA 100-Yr Floodplain**, **Jump to Region** camera presets, and `[lng, lat]` bbox-routed click-to-query with region attribution).
- **MapLibre GL v6 Worker Bundling:** Bundles `maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url` via Vite and registers it with `maplibregl.setWorkerUrl(...)` so production static builds work with `maplibre-gl@6.x`.
- **Multi-Page Documentation & Shared Vite Chrome (`web/vite.config.js`):** Build-time HTML partial plugin injects the shared 4-item header (`← Flood Map | About | Methodology | Validation`) and 3-column doc footer across all static doc entrypoints:
  - `web/about.html` — plain-English neighborhood guide, quick-start, and Bay Area Coverage Roadmap SVG.
  - `web/methodology.html` — preprint-grade general multi-region formulation, compact Cross-Region Validation Scorecard, disclosure, code/data availability, and unified references.
  - `web/validation/index.html`, `web/validation/sf.html`, `web/validation/sfc-epa.html` — regional validation hub and standardized per-region case-study pages (Region at a Glance, Coverage & Control Parity, Dec 31, 2022 walkthrough, full benchmark tables verified by `pipeline/check_methodology_numbers.py`).
  - `web/run.html` — local workstation & Docker reproduction guide.
- **Custom Domain Metadata:** Canonical, Open Graph/Twitter, JSON-LD, `robots.txt`, and `sitemap.xml` target `https://bayareafloodmap.org` (with hosted COGs under `https://data.bayareafloodmap.org`).

## 8. Editorial & Prose Standards (Public Web Documentation)
All public-facing HTML pages (`web/about.html`, `web/methodology.html`, `web/run.html`, `web/validation/*.html`) must follow these writing and markup invariants:

- **No extraneous eyebrow subheaders:** Do not add `<p class="eyebrow">` or decorative kicker labels above page titles or section headings.
- **No internal version numbers in prose:** Write the site as a single coherent release. Do not cite internal milestone tags (`v0.2`, `v0.6`, `v0.7`, `v0.8`, `v0.9`, `v0.10–v0.14`, `v1.0`) in body paragraphs, section headings, or table captions. Version identifiers belong only in `<title>`, `<meta>`, the document byline (`.paper-meta`), and the shared footer.
- **Strict `<code>` / monospace hygiene:** Never wrap plain numbers, percentages, dimensions, or units in `<code>` (e.g., write `2 m`, `0.66`, `72%`, not `<code>2 m</code>`). Reserve `<code>` strictly for code identifiers, CLI commands, file paths, CRS codes (`EPSG:26910`), and dataset/scenario IDs (`ar_20221231`).
- **Avoid AI prose signals:**
  - Do not use em-dashes (`—` / `&mdash;`) as a prose crutch (allowed only in `<title>` separators or empty table cells `<td>&mdash;</td>`).
  - Avoid promotional/filler phrasing (e.g., *"delve"*, *"comprehensive"*, *"robust"*, *"seamless"*, *"cutting-edge"*, *"crucial"*, *"notably"*).
  - Avoid repetitive **Bold Lead-In:** bullet lists where plain prose or a compact table reads more naturally.
- **Page-specific register:**
  - `web/about.html`: Plain 6th-grade reading level, short direct sentences, minimal technical jargon.
  - `web/methodology.html` & `web/validation/*.html`: Restrained academic/technical paper register, letting numbers and tables carry the argument.
  - `web/run.html`: Direct, copy-pasteable engineering instructions without marketing fluff.
