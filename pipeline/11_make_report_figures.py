"""Generate static publication figures for methodology.html and validation/sfc-epa.html.

Produces two static PNG figures in ``web/public/figures/``:
  1. ``study_areas_overview.png``: Bay Area regional study-area map showing
     ``sf_citywide`` and ``sfc_epa`` domains, the four NOAA CO-OPS anchor tide
     gauges, USGS 11164500, and 2 m terrain-elevation insets for both domains.
  2. ``sfc_dec2022_comparison.png``: San Francisquito Creek Dec 31, 2022 modeled
     flood extent (adopted D0, riparian n = 0.055, fixed O'Connor Pump) overlaid
     with Valley Water's observed extent polygon (``SFC_5_8kStanford_2023.shp``),
     labeling key bridges, USGS 11164500, and O'Connor Pump Station.

Usage:
    conda run -n bay-urban-flood-map python pipeline/11_make_report_figures.py --fig all
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")

import matplotlib.colors as mcolors
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
import rasterio
import xarray as xr
import yaml
from matplotlib.lines import Line2D
from rasterio.features import rasterize
from rasterio.transform import from_origin

# isort: split
import geopandas as gpd

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "web" / "public" / "figures"

# Key San Francisquito Creek landmarks in EPSG:26910 (verified against 2 m LiDAR & OSM)
SFC_LANDMARKS: list[tuple[str, float, float, tuple[float, float], str]] = [
    ("USGS 11164500\n(Stanford)", 571722.2, 4142137.3, (14, 14), "left"),
    ("Middlefield Rd", 574047.0, 4145561.0, (-14, 14), "right"),
    ("Pope-Chaucer\nBridge", 574856.0, 4145861.0, (-8, 24), "center"),
    ("University Ave", 575892.0, 4146004.0, (12, 18), "left"),
    ("Newell Rd", 576361.0, 4145633.0, (10, -20), "left"),
    ("US-101", 577139.0, 4145460.0, (14, -14), "left"),
    ("O'Connor Pump\nStation", 577436.0, 4146375.0, (14, 14), "left"),
]


def _load_validate_sf() -> Any:
    spec = importlib.util.spec_from_file_location(
        "val_sf_fig", REPO_ROOT / "pipeline" / "03_validate_sf.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["val_sf_fig"] = mod
    spec.loader.exec_module(mod)
    return mod


def _compute_hillshade(
    dem_m: np.ndarray,
    dx_m: float,
    azimuth_deg: float = 315.0,
    altitude_deg: float = 45.0,
) -> np.ndarray:
    """Compute a subtle terrain hillshade in [0, 1]."""
    arr = np.where(np.isfinite(dem_m) & (dem_m > -100.0), dem_m, 0.0)
    dy, dx = np.gradient(arr, dx_m)
    slope = np.pi / 2.0 - np.arctan(np.hypot(dx, dy))
    aspect = np.arctan2(-dx, dy)
    az = np.deg2rad(azimuth_deg)
    alt = np.deg2rad(altitude_deg)
    hs = np.sin(alt) * np.sin(slope) + np.cos(alt) * np.cos(slope) * np.cos(az - aspect)
    return np.clip((hs + 1.0) / 2.0, 0.0, 1.0)


def _draw_scalebar(
    ax: plt.Axes,
    x0_m: float,
    y0_m: float,
    length_m: float,
    label: str,
    color: str = "#0f172a",
) -> None:
    ax.plot(
        [x0_m, x0_m + length_m],
        [y0_m, y0_m],
        color=color,
        linewidth=2.4,
        solid_capstyle="butt",
        zorder=20,
    )
    ax.plot(
        [x0_m, x0_m],
        [y0_m - length_m * 0.03, y0_m + length_m * 0.03],
        color=color,
        linewidth=1.2,
        zorder=20,
    )
    ax.plot(
        [x0_m + length_m, x0_m + length_m],
        [y0_m - length_m * 0.03, y0_m + length_m * 0.03],
        color=color,
        linewidth=1.2,
        zorder=20,
    )
    ax.text(
        x0_m + length_m / 2.0,
        y0_m + length_m * 0.05,
        label,
        ha="center",
        va="bottom",
        fontsize=8,
        fontweight="bold",
        color=color,
        bbox={"facecolor": "white", "alpha": 0.78, "edgecolor": "none", "pad": 1.2},
        zorder=21,
    )


def make_study_areas_figure(
    out_path: Path = OUT_DIR / "study_areas_overview.png",
) -> Path:
    """Build Figure 1: Bay Area study domains, anchor gauges, and 2 m DEM insets."""
    sf_cfg = yaml.safe_load((REPO_ROOT / "configs" / "sf_citywide.yml").read_text())
    sfc_cfg = yaml.safe_load((REPO_ROOT / "configs" / "sfc_epa.yml").read_text())
    sf_bbox = [float(v) for v in sf_cfg["domain"]["bbox_epsg26910"]]
    sfc_bbox = [float(v) for v in sfc_cfg["domain"]["bbox_epsg26910"]]
    gauges = sf_cfg["project"]["tide_gauges"]

    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["DejaVu Sans", "Liberation Sans", "Arial"],
            "axes.edgecolor": "#cbd5e1",
            "axes.linewidth": 0.8,
        }
    )

    fig = plt.figure(figsize=(11.2, 6.6), dpi=200, facecolor="white")
    gs = fig.add_gridspec(
        2,
        2,
        width_ratios=[1.15, 1.0],
        height_ratios=[1.0, 1.0],
        wspace=0.14,
        hspace=0.22,
    )
    ax_bay = fig.add_subplot(gs[:, 0])
    ax_sf = fig.add_subplot(gs[0, 1])
    ax_sfc = fig.add_subplot(gs[1, 1])

    # --- Left Panel: Regional SF Bay Shoreline + Domain Boxes + Anchor Gauges ---
    ax_bay.set_facecolor("#e8f2f9")
    sfei_gdb = (
        REPO_ROOT
        / "data"
        / "raw"
        / "SFBayShoreInventory_SFEI_2016_0"
        / "ESRI ArcGIS"
        / "SFBayShoreInventory__SFEI_2016.gdb"
    )
    if sfei_gdb.exists():
        shore = gpd.read_file(
            sfei_gdb, layer="San_Francisco_Bay_Shore_Inventory"
        ).to_crs("EPSG:26910")
        shore.plot(ax=ax_bay, color="#64748b", linewidth=0.9, alpha=0.85, zorder=2)

    # Plot both modeled domain rectangles
    domain_specs = [
        (
            sf_bbox,
            "San Francisco\n(sf_citywide, 121.0 km²)",
            "#0284c7",
            (540500, 4175500),
        ),
        (
            sfc_bbox,
            "San Francisquito / EPA\n(sfc_epa, 50.5 km²)",
            "#0f766e",
            (560000, 4148000),
        ),
    ]
    for bbox, label, col, (tx, ty) in domain_specs:
        rect = mpatches.Rectangle(
            (bbox[0], bbox[1]),
            bbox[2] - bbox[0],
            bbox[3] - bbox[1],
            facecolor=col,
            alpha=0.22,
            edgecolor=col,
            linewidth=2.0,
            zorder=4,
        )
        ax_bay.add_patch(rect)
        ax_bay.annotate(
            label,
            xy=((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0),
            xytext=(tx, ty),
            ha="right",
            va="center",
            fontsize=8.0,
            fontweight="bold",
            color=col,
            bbox={
                "boxstyle": "round,pad=0.25",
                "facecolor": "white",
                "edgecolor": col,
                "alpha": 0.94,
                "linewidth": 0.9,
            },
            arrowprops={"arrowstyle": "->", "color": col, "lw": 1.1},
            zorder=8,
        )

    # Plot 4 NOAA CO-OPS tide gauges
    gauge_offsets = {
        "9414290": (-14, 16, "right"),
        "9414863": (10, -10, "left"),
        "9414750": (12, 4, "left"),
        "9414523": (10, 18, "left"),
    }
    for g in gauges:
        gid = str(g["id"])
        gx, gy = float(g["x_epsg26910"]), float(g["y_epsg26910"])
        peak_100 = float(g["mhhw_m"]) + float(g["surge_100yr_m"])
        ax_bay.scatter(
            [gx],
            [gy],
            marker="^",
            s=56,
            facecolor="#b91c1c",
            edgecolor="white",
            linewidth=0.8,
            zorder=10,
        )
        ox, oy, ha = gauge_offsets.get(gid, (10, 4, "left"))
        ax_bay.annotate(
            f"NOAA {gid} ({g['name'].split(' (')[0]})\n1% AEP: {peak_100:.2f} m NAVD88"
            if gid != "9414523"
            else f"NOAA {gid} ({g['name'].split(' (')[0]})\n1% AEP: 3.26 m NAVD88",
            xy=(gx, gy),
            xytext=(ox, oy),
            textcoords="offset points",
            ha=ha,
            va="center",
            fontsize=7.1,
            color="#1e293b",
            bbox={
                "boxstyle": "round,pad=0.2",
                "facecolor": "white",
                "edgecolor": "#cbd5e1",
                "alpha": 0.92,
                "linewidth": 0.7,
            },
            arrowprops={"arrowstyle": "-", "color": "#64748b", "lw": 0.7},
            zorder=11,
        )

    # Plot USGS 11164500 stream gauge
    ax_bay.scatter(
        [571722.2],
        [4142137.3],
        marker="D",
        s=42,
        facecolor="#7c3aed",
        edgecolor="white",
        linewidth=0.8,
        zorder=10,
    )
    ax_bay.annotate(
        "USGS 11164500\n(SFC at Stanford)",
        xy=(571722.2, 4142137.3),
        xytext=(-14, -14),
        textcoords="offset points",
        ha="right",
        va="top",
        fontsize=7.2,
        color="#4c1d95",
        bbox={
            "boxstyle": "round,pad=0.2",
            "facecolor": "white",
            "edgecolor": "#c4b5fd",
            "alpha": 0.94,
            "linewidth": 0.7,
        },
        arrowprops={"arrowstyle": "-", "color": "#7c3aed", "lw": 0.8},
        zorder=11,
    )

    ax_bay.set_xlim(510000, 606000)
    ax_bay.set_ylim(4132000, 4208000)
    ax_bay.set_aspect("equal")
    ax_bay.set_title(
        "A. Modeled Domains & Anchor Gauges (EPSG:26910)",
        fontsize=9.8,
        fontweight="bold",
        color="#0f172a",
        pad=7,
    )
    ax_bay.set_xlabel("UTM 10N Easting (km)", fontsize=8, color="#334155")
    ax_bay.set_ylabel("UTM 10N Northing (km)", fontsize=8, color="#334155")
    ax_bay.xaxis.set_major_formatter(lambda v, _: f"{v / 1000:.0f}")
    ax_bay.yaxis.set_major_formatter(lambda v, _: f"{v / 1000:.0f}")
    ax_bay.tick_params(labelsize=7.5, colors="#475569")
    ax_bay.grid(True, linestyle=":", linewidth=0.5, color="#94a3b8", alpha=0.45)
    _draw_scalebar(ax_bay, 520500, 4136500, 10000, "10 km")

    bay_legend = [
        mpatches.Patch(
            facecolor="#0284c7",
            alpha=0.3,
            edgecolor="#0284c7",
            lw=1.5,
            label="Modeled domain",
        ),
        Line2D([0], [0], color="#64748b", lw=1.2, label="SFEI Bay shoreline"),
        Line2D(
            [0],
            [0],
            marker="^",
            color="none",
            markerfacecolor="#b91c1c",
            markeredgecolor="white",
            markersize=7,
            label="NOAA CO-OPS tide gauge",
        ),
        Line2D(
            [0],
            [0],
            marker="D",
            color="none",
            markerfacecolor="#7c3aed",
            markeredgecolor="white",
            markersize=6,
            label="USGS stream gauge",
        ),
    ]
    ax_bay.legend(
        handles=bay_legend,
        loc="upper left",
        fontsize=7.3,
        frameon=True,
        facecolor="white",
        framealpha=0.94,
        edgecolor="#cbd5e1",
    )

    # --- Top-Right Panel: San Francisco 2 m DEM relief ---
    dem_cmap = plt.cm.terrain
    sf_dem_path = REPO_ROOT / sf_cfg["terrain_prep"]["hydro_dem_file"]
    with rasterio.open(sf_dem_path) as src:
        step = 10  # 20 m display decimation
        dem_sf = src.read(1)[::step, ::step].astype(np.float32)
        b = src.bounds
    hs_sf = _compute_hillshade(dem_sf, dx_m=20.0)
    sea_sf = (~np.isfinite(dem_sf)) | (dem_sf < 1.80)
    dem_norm = np.clip((dem_sf - 0.0) / 140.0, 0.0, 1.0)
    rgb_sf = dem_cmap(0.25 + 0.65 * dem_norm)[:, :, :3]
    rgb_sf = np.clip(rgb_sf * (0.62 + 0.50 * hs_sf[:, :, None]), 0.0, 1.0)
    rgb_sf[sea_sf] = np.array([0.85, 0.92, 0.97])
    ax_sf.imshow(
        rgb_sf,
        extent=[b.left, b.right, b.bottom, b.top],
        origin="upper",
        interpolation="bilinear",
    )
    ax_sf.scatter(
        [547016.8],
        [4184458.7],
        marker="^",
        s=45,
        facecolor="#b91c1c",
        edgecolor="white",
        linewidth=0.7,
        zorder=8,
    )
    for txt, tx, ty in [
        ("Presidio 9414290", 549200, 4184550),
        ("SOMA /\nMission Bay", 552700, 4180700),
        ("Bayview /\nIslais Cr.", 553500, 4176700),
        ("Alemany", 550800, 4175700),
    ]:
        ax_sf.text(
            tx,
            ty,
            txt,
            fontsize=6.8,
            fontweight="bold",
            color="#0f172a",
            ha="center",
            va="center",
            bbox={"facecolor": "white", "alpha": 0.78, "edgecolor": "none", "pad": 1.0},
            zorder=9,
        )
    ax_sf.set_title(
        "B. San Francisco Peninsula (2 m LiDAR relief; max ~280 m)",
        fontsize=9.2,
        fontweight="bold",
        color="#0f172a",
        pad=5,
    )
    ax_sf.xaxis.set_major_formatter(lambda v, _: f"{v / 1000:.0f}")
    ax_sf.yaxis.set_major_formatter(lambda v, _: f"{v / 1000:.0f}")
    ax_sf.tick_params(labelsize=7.2, colors="#475569")
    _draw_scalebar(ax_sf, b.left + 800, b.bottom + 800, 2000, "2 km")

    # --- Bottom-Right Panel: San Francisquito Creek / EPA 2 m DEM relief ---
    sfc_dem_path = REPO_ROOT / sfc_cfg["terrain_prep"]["hydro_dem_file"]
    with rasterio.open(sfc_dem_path) as src:
        step = 5  # 10 m display decimation
        dem_sfc = src.read(1)[::step, ::step].astype(np.float32)
        bs = src.bounds
    hs_sfc = _compute_hillshade(dem_sfc, dx_m=10.0)
    sea_sfc = (~np.isfinite(dem_sfc)) | (dem_sfc < 2.14)
    dem_s_norm = np.clip((dem_sfc - 0.0) / 35.0, 0.0, 1.0)
    rgb_sfc = dem_cmap(0.25 + 0.65 * dem_s_norm)[:, :, :3]
    rgb_sfc = np.clip(rgb_sfc * (0.65 + 0.45 * hs_sfc[:, :, None]), 0.0, 1.0)
    rgb_sfc[sea_sfc] = np.array([0.85, 0.92, 0.97])
    ax_sfc.imshow(
        rgb_sfc,
        extent=[bs.left, bs.right, bs.bottom, bs.top],
        origin="upper",
        interpolation="bilinear",
    )
    ww_path = REPO_ROOT / "data" / "raw" / "sfc_epa" / "sfc_epa_osm_waterways.gpkg"
    if ww_path.exists():
        ww = gpd.read_file(ww_path).to_crs("EPSG:26910")
        ww = ww[ww.get("waterway", "").isin(["stream", "river"])]
        ww.plot(ax=ax_sfc, color="#0369a1", linewidth=1.2, zorder=6)

    ax_sfc.scatter(
        [571722.2],
        [4142137.3],
        marker="D",
        s=36,
        facecolor="#7c3aed",
        edgecolor="white",
        lw=0.7,
        zorder=9,
    )
    ax_sfc.scatter(
        [574856.0],
        [4145861.0],
        marker="o",
        s=32,
        facecolor="#dc2626",
        edgecolor="white",
        lw=0.7,
        zorder=9,
    )
    ax_sfc.scatter(
        [577436.0],
        [4146375.0],
        marker="s",
        s=32,
        facecolor="#0f766e",
        edgecolor="white",
        lw=0.7,
        zorder=9,
    )
    for txt, tx, ty in [
        ("USGS 11164500", 573250, 4142200),
        ("Pope-Chaucer", 574200, 4146550),
        ("O'Connor\nPump", 578550, 4147050),
        ("East Palo Alto", 576250, 4148150),
        ("Palo Alto", 575550, 4143900),
    ]:
        ax_sfc.text(
            tx,
            ty,
            txt,
            fontsize=6.8,
            fontweight="bold",
            color="#0f172a",
            ha="center",
            va="center",
            bbox={"facecolor": "white", "alpha": 0.85, "edgecolor": "none", "pad": 1.1},
            zorder=10,
        )
    ax_sfc.set_xlim(bs.left, bs.right)
    ax_sfc.set_ylim(bs.bottom, bs.top)
    ax_sfc.set_aspect("equal")
    ax_sfc.set_title(
        "C. San Francisquito Creek / EPA (flat Bay-margin plain)",
        fontsize=9.2,
        fontweight="bold",
        color="#0f172a",
        pad=5,
    )
    ax_sfc.set_xlabel("UTM 10N Easting (km)", fontsize=8, color="#334155")
    ax_sfc.set_ylabel("")
    ax_sfc.xaxis.set_major_formatter(lambda v, _: f"{v / 1000:.0f}")
    ax_sfc.yaxis.set_major_formatter(lambda v, _: f"{v / 1000:.0f}")
    ax_sfc.tick_params(labelsize=7.2, colors="#475569")
    _draw_scalebar(ax_sfc, bs.left + 400, bs.top - 950, 2000, "2 km")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"[11_make_report_figures] Wrote {out_path}")
    return out_path


def make_sfc_dec2022_comparison_figure(
    out_path: Path = OUT_DIR / "sfc_dec2022_comparison.png",
) -> Path:
    """Build Figure 2: Dec 31, 2022 modeled extent vs. Valley Water observed polygon."""
    vsf = _load_validate_sf()
    sfc_cfg = yaml.safe_load((REPO_ROOT / "configs" / "sfc_epa.yml").read_text())
    dem_path = REPO_ROOT / sfc_cfg["terrain_prep"]["hydro_dem_file"]
    run_dir = REPO_ROOT / "data" / "runs" / "sfc_epa_ar_20221231"
    vw_shp = (
        REPO_ROOT
        / "data"
        / "raw"
        / "sfc_epa"
        / "valley_water_cpra"
        / "SFC_5_8kStanford_2023.shp"
    )
    if not (run_dir / "sfincs_map.nc").exists():
        raise FileNotFoundError(
            f"Missing SFINCS run output: {run_dir / 'sfincs_map.nc'}"
        )
    if not vw_shp.exists():
        raise FileNotFoundError(f"Missing Valley Water shapefile: {vw_shp}")

    with rasterio.open(dem_path) as src:
        dem = src.read(1).astype(np.float32)
        tr = src.transform
        bounds = src.bounds
    vlm = vsf.load_benchmark_valid_land_mask(
        REPO_ROOT / "benchmark" / "sfc_epa_v1", "EPSG:26910", dem.shape
    )

    ds = xr.open_dataset(run_dir / "sfincs_map.nc")
    zs = ds["zsmax"].max(dim="timemax", skipna=True).values.astype(np.float32)
    x20, y20 = ds["x"].values, ds["y"].values
    X20, Y20 = np.meshgrid(x20, y20) if x20.ndim == 1 else (x20, y20)
    ri_pc, ci_pc = np.unravel_index(
        int(np.argmin(np.hypot(X20 - 574856.0, Y20 - 4145861.0))), X20.shape
    )
    pc_wse_m = float(zs[ri_pc, ci_pc])
    ds.close()

    bbox = sfc_cfg["domain"]["bbox_epsg26910"]
    src_tr = from_origin(float(bbox[0]), float(bbox[3]), 20.0, 20.0)
    d2m = vsf.downscale_zsmax_to_depth_m(
        zs, src_tr, "EPSG:26910", dem, tr, "EPSG:26910", -9999.0
    )

    vw = gpd.read_file(vw_shp).to_crs("EPSG:26910")
    vw_mask = rasterize(
        [(g, 1) for g in vw.geometry],
        out_shape=dem.shape,
        transform=tr,
        fill=0,
        dtype="uint8",
    ).astype(bool)

    m05 = vsf.compute_flood_metrics(d2m, vw_mask, vlm, 0.05)
    mod_km2 = float(np.count_nonzero(vlm & (d2m >= 0.05)) * 4 / 1e6)
    vw_km2 = float(np.count_nonzero(vlm & vw_mask) * 4 / 1e6)

    # Decimate 2x (4 m) for crisp, compact plotting
    step = 2
    dem_p = dem[::step, ::step]
    d_p = d2m[::step, ::step]
    vlm_p = vlm[::step, ::step]
    hs = _compute_hillshade(dem_p, dx_m=4.0)

    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["DejaVu Sans", "Liberation Sans", "Arial"],
            "axes.edgecolor": "#cbd5e1",
            "axes.linewidth": 0.8,
        }
    )

    fig, ax = plt.subplots(figsize=(10.5, 6.8), dpi=200, facecolor="white")
    bg = np.stack([0.84 + 0.13 * hs] * 3, axis=-1)
    bay_mask = ~vlm_p
    bg[bay_mask] = np.array([0.86, 0.93, 0.98])
    ax.imshow(
        bg,
        extent=[bounds.left, bounds.right, bounds.bottom, bounds.top],
        origin="upper",
        interpolation="bilinear",
        zorder=1,
    )

    # Roads context (subtle gray)
    roads_path = REPO_ROOT / "data" / "raw" / "sfc_epa" / "sfc_epa_osm_roads_rail.gpkg"
    if roads_path.exists():
        roads = gpd.read_file(roads_path).to_crs("EPSG:26910")
        if "highway" in roads.columns:
            major = roads[
                roads["highway"].isin(
                    ["motorway", "trunk", "primary", "secondary", "tertiary"]
                )
            ]
            minor = roads[~roads.index.isin(major.index)]
            minor.plot(ax=ax, color="#cbd5e1", linewidth=0.35, alpha=0.55, zorder=2)
            major.plot(ax=ax, color="#94a3b8", linewidth=0.85, alpha=0.75, zorder=3)

    # Creek centerline
    ww_path = REPO_ROOT / "data" / "raw" / "sfc_epa" / "sfc_epa_osm_waterways.gpkg"
    if ww_path.exists():
        ww = gpd.read_file(ww_path).to_crs("EPSG:26910")
        ww = ww[ww.get("waterway", "").isin(["stream", "river"])]
        ww.plot(ax=ax, color="#0369a1", linewidth=1.25, alpha=0.9, zorder=4)

    # Modeled flood depth >= 0.05 m on valid land
    depth_masked = np.ma.masked_where(
        (~vlm_p) | (~np.isfinite(d_p)) | (d_p < 0.05), d_p
    )
    depth_cmap = mcolors.ListedColormap(["#93c5fd", "#3b82f6", "#1d4ed8", "#1e3a8a"])
    depth_norm = mcolors.BoundaryNorm([0.05, 0.15, 0.50, 1.00, 10.0], depth_cmap.N)
    ax.imshow(
        depth_masked,
        cmap=depth_cmap,
        norm=depth_norm,
        extent=[bounds.left, bounds.right, bounds.bottom, bounds.top],
        origin="upper",
        alpha=0.78,
        interpolation="nearest",
        zorder=5,
    )

    # Valley Water observed flood extent (hatched translucent fill + crisp red outline)
    vw.plot(
        ax=ax,
        facecolor="#ef4444",
        alpha=0.22,
        edgecolor="#dc2626",
        linewidth=1.35,
        zorder=7,
    )

    # Landmarks
    for lbl, lx, ly, (ox, oy), ha in SFC_LANDMARKS:
        mkr = "D" if "USGS" in lbl else ("s" if "Pump" in lbl else "o")
        col = (
            "#7c3aed" if "USGS" in lbl else ("#0f766e" if "Pump" in lbl else "#0f172a")
        )
        ax.scatter(
            [lx],
            [ly],
            marker=mkr,
            s=42,
            facecolor=col,
            edgecolor="white",
            linewidth=0.9,
            zorder=11,
        )
        ax.annotate(
            lbl,
            xy=(lx, ly),
            xytext=(ox, oy),
            textcoords="offset points",
            ha=ha,
            va="center",
            fontsize=7.6,
            fontweight="bold",
            color=col,
            bbox={
                "boxstyle": "round,pad=0.22",
                "facecolor": "white",
                "edgecolor": "#cbd5e1",
                "alpha": 0.92,
                "linewidth": 0.8,
            },
            arrowprops={"arrowstyle": "-", "color": col, "lw": 0.85},
            zorder=12,
        )

    # Focus view on creek & floodplain corridor
    ax.set_xlim(571400, 579600)
    ax.set_ylim(4141700, 4148400)
    ax.set_aspect("equal")
    ax.set_title(
        "San Francisquito Creek — Dec 31, 2022 Modeled Depth (D0, n = 0.055) vs. Valley Water Observed Extent",
        fontsize=10.2,
        fontweight="bold",
        color="#0f172a",
        pad=8,
    )
    ax.set_xlabel("UTM 10N Easting (km)", fontsize=8.2, color="#334155")
    ax.set_ylabel("UTM 10N Northing (km)", fontsize=8.2, color="#334155")
    ax.xaxis.set_major_formatter(lambda v, _: f"{v / 1000:.1f}")
    ax.yaxis.set_major_formatter(lambda v, _: f"{v / 1000:.1f}")
    ax.tick_params(labelsize=7.6, colors="#475569")
    _draw_scalebar(ax, 571800, 4148000, 1000, "1 km")

    # Legend + concise quantitative box
    handles = [
        mpatches.Patch(facecolor="#93c5fd", alpha=0.85, label="Modeled 0.05–0.15 m"),
        mpatches.Patch(facecolor="#3b82f6", alpha=0.85, label="Modeled 0.15–0.50 m"),
        mpatches.Patch(facecolor="#1d4ed8", alpha=0.85, label="Modeled 0.50–1.00 m"),
        mpatches.Patch(facecolor="#1e3a8a", alpha=0.85, label="Modeled > 1.00 m"),
        mpatches.Patch(
            facecolor="#ef4444",
            alpha=0.35,
            edgecolor="#dc2626",
            lw=1.4,
            label="Valley Water observed extent",
        ),
        Line2D([0], [0], color="#0369a1", lw=1.4, label="San Francisquito Creek"),
    ]
    ax.legend(
        handles=handles,
        loc="lower right",
        fontsize=7.6,
        frameon=True,
        facecolor="white",
        framealpha=0.94,
        edgecolor="#cbd5e1",
    )

    stats_txt = (
        f"Domain wet (>= 0.05 m): {mod_km2:.2f} km²\n"
        f"Valley Water polygon: {vw_km2:.2f} km²\n"
        f"Extent vs. VW (>= 0.05 m): HR {m05['hit_rate']:.2f} | FAR {m05['false_alarm_ratio']:.2f} | CSI {m05['csi']:.2f}\n"
        f"Pope-Chaucer peak WSE: {pc_wse_m:.2f} m (bank ~13.6–14.1 m)"
    )
    ax.text(
        0.015,
        0.885,
        stats_txt,
        transform=ax.transAxes,
        fontsize=7.6,
        color="#0f172a",
        va="top",
        ha="left",
        bbox={
            "boxstyle": "round,pad=0.35",
            "facecolor": "white",
            "edgecolor": "#94a3b8",
            "alpha": 0.94,
            "linewidth": 0.9,
        },
        zorder=15,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"[11_make_report_figures] Wrote {out_path}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate static report figures for methodology and validation pages."
    )
    parser.add_argument(
        "--fig",
        choices=["overview", "dec2022", "all"],
        default="all",
        help="Which figure(s) to generate.",
    )
    args = parser.parse_args()
    if args.fig in ("overview", "all"):
        make_study_areas_figure()
    if args.fig in ("dec2022", "all"):
        make_sfc_dec2022_comparison_figure()


if __name__ == "__main__":
    main()
