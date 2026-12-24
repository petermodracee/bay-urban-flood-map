"""Fast offline unit tests for v0.7 Phase 1 hazard mode separation."""

from __future__ import annotations

import csv
import importlib.util
import math
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
import yaml
from hydromt_sfincs import SfincsModel
from rasterio.transform import from_origin

REPO_ROOT = Path(__file__).resolve().parent.parent
CITYWIDE_CONFIG_PATH = REPO_ROOT / "configs" / "sf_citywide.yml"


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_FETCH = _load_module("v07_fetch_data", "pipeline/00_fetch_data.py")
_BUILD = _load_module("v07_build_sfincs", "pipeline/02_build_sfincs.py")
_EXPORT = _load_module("v07_export_cog", "pipeline/04_export_cog.py")


def _write_synthetic_utm_raster(
    path: Path, data: np.ndarray, x0: float, ymax: float, res_m: float
) -> None:
    profile = {
        "driver": "GTiff",
        "height": data.shape[0],
        "width": data.shape[1],
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:26910",
        "transform": from_origin(x0, ymax, res_m, res_m),
        "nodata": -9999.0,
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(data.astype(np.float32), 1)


def _make_synthetic_sfincs_inputs(
    tmp_path: Path,
    dem_arr: np.ndarray,
    x0: float = 550000.0,
    y0: float = 4180000.0,
    grid_res_m: float = 20.0,
    subgrid_res_m: float = 10.0,
) -> dict[str, Any]:
    """Create tiny synthetic DEM, Manning n, CN, and hyetograph files for fast --skip-run tests."""
    nrows, ncols = dem_arr.shape
    xmax = x0 + ncols * subgrid_res_m
    ymax = y0 + nrows * subgrid_res_m

    dem_path = tmp_path / "hydro_dem.tif"
    manning_path = tmp_path / "manning_n.tif"
    cn_path = tmp_path / "curve_number.tif"
    _write_synthetic_utm_raster(dem_path, dem_arr, x0, ymax, subgrid_res_m)
    _write_synthetic_utm_raster(
        manning_path,
        np.full_like(dem_arr, 0.03, dtype=np.float32),
        x0,
        ymax,
        subgrid_res_m,
    )
    _write_synthetic_utm_raster(
        cn_path, np.full_like(dem_arr, 85.0, dtype=np.float32), x0, ymax, subgrid_res_m
    )

    hyet_path = tmp_path / "hyetograph.csv"
    hyet_path.write_text(
        "time_min,depth_mm,intensity_mm_hr\n0.0,0.0,0.0\n60.0,20.0,20.0\n120.0,0.0,0.0\n",
        encoding="utf-8",
    )

    return {
        "bbox": [x0, y0, xmax, ymax],
        "grid_res_m": grid_res_m,
        "subgrid_res_m": subgrid_res_m,
        "dem_path": dem_path,
        "manning_path": manning_path,
        "cn_path": cn_path,
        "hyet_path": hyet_path,
    }


def _read_sfincs_inp(inp_path: Path) -> dict[str, str]:
    params: dict[str, str] = {}
    for line in inp_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        params[k.strip().lower()] = v.strip()
    return params


def test_sf_citywide_config_has_v07_gauge_datums_and_scenarios() -> None:
    cfg = yaml.safe_load(CITYWIDE_CONFIG_PATH.read_text(encoding="utf-8"))
    gauges = {g["id"]: g for g in cfg["project"]["tide_gauges"]}
    assert set(gauges) == {"9414290", "9414750", "9414863", "9414523"}
    for gid, gauge in gauges.items():
        assert 0.8 <= float(gauge["msl_m"]) <= 1.2, f"Unexpected msl_m for {gid}"
        assert 0.7 <= float(gauge["surge_100yr_m"]) <= 1.25, (
            f"Unexpected surge_100yr_m for {gid}"
        )
        assert float(gauge["mhhw_m"]) > float(gauge["msl_m"])

    slr_inc = cfg["slr_increments"]
    assert slr_inc["constant_msl"]["tide_method"] == "constant_msl"
    for slr_tag in ("slr0ft", "slr1ft", "slr3ft", "slr5ft"):
        assert slr_inc[f"surge_100yr_{slr_tag}"]["tide_method"] == "surge_100yr"

    by_id = {sc["id"]: sc for sc in cfg["scenarios"]}
    assert by_id["sf_citywide_100yr_rain"]["rain"] == "rain_100yr"
    assert by_id["sf_citywide_100yr_rain"]["slr"] == "constant_msl"
    assert by_id["sf_citywide_coast_winter_tide_slr0ft"]["rain"] is None
    assert by_id["sf_citywide_coast_surge_100yr_slr3ft"]["rain"] is None
    assert by_id["sf_citywide_ar_20221231_coast"]["rain"] is None


def test_generate_constant_and_surge_100yr_tidal_hydrographs(tmp_path: Path) -> None:
    const_rows = _FETCH.generate_constant_tidal_hydrograph(
        duration_hr=4.0, timestep_min=60.0, level_m=0.969
    )
    assert len(const_rows) == 5
    assert [t for t, _ in const_rows] == [0.0, 60.0, 120.0, 180.0, 240.0]
    assert all(math.isclose(w, 0.969, abs_tol=1e-9) for _, w in const_rows)

    msl_csv = tmp_path / "tide_msl.csv"
    surge_csv = tmp_path / "tide_surge_100yr_slr3ft.csv"
    cfg = {
        "project": {
            "tide_gauge": "9414290",
            "tide_gauges": [
                {
                    "id": "9414290",
                    "mhhw_m": 1.798,
                    "msl_m": 0.969,
                    "surge_100yr_m": 0.79,
                    "tidal_amp_m": 0.829,
                    "phase_lag_min": 0.0,
                },
                {
                    "id": "9414523",
                    "mhhw_m": 2.140,
                    "msl_m": 0.982,
                    "surge_100yr_m": 0.91,
                    "tidal_amp_m": 1.158,
                    "phase_lag_min": 60.0,
                },
            ],
        },
        "slr_increments": {
            "constant_msl": {
                "tide_method": "constant_msl",
                "msl_m": 0.969,
                "duration_hr": 24.0,
                "timestep_min": 60.0,
                "tidal_hydrograph_file": str(msl_csv),
            },
            "surge_100yr_slr3ft": {
                "tide_method": "surge_100yr",
                "mhhw_m": 1.798,
                "surge_m": 0.79,
                "tidal_amp_m": 0.829,
                "slr_m": 0.9144,
                "peak_time_hr": 12.0,
                "duration_hr": 24.0,
                "timestep_min": 10.0,
                "tidal_hydrograph_file": str(surge_csv),
            },
        },
    }
    _FETCH._fetch_tidal_hydrographs(cfg, force=True)

    with msl_csv.open("r", encoding="utf-8") as f:
        msl_rows = list(csv.DictReader(f))
    assert len(msl_rows) == 25
    assert all(
        math.isclose(float(r["wl_9414290_m"]), 0.969, abs_tol=1e-4) for r in msl_rows
    )
    assert all(
        math.isclose(float(r["wl_9414523_m"]), 0.982, abs_tol=1e-4) for r in msl_rows
    )

    with surge_csv.open("r", encoding="utf-8") as f:
        surge_rows = list(csv.DictReader(f))
    assert len(surge_rows) == 145
    peak_9414290 = max(surge_rows, key=lambda r: float(r["wl_9414290_m"]))
    peak_9414523 = max(surge_rows, key=lambda r: float(r["wl_9414523_m"]))
    assert float(peak_9414290["time_min"]) == pytest.approx(720.0)
    assert float(peak_9414290["wl_9414290_m"]) == pytest.approx(
        1.798 + 0.79 + 0.9144, abs=1e-3
    )
    assert float(peak_9414523["time_min"]) == pytest.approx(780.0)
    assert float(peak_9414523["wl_9414523_m"]) == pytest.approx(
        2.140 + 0.91 + 0.9144, abs=1e-3
    )


def test_coast_only_rain_null_timing_zsini_and_no_precip_files(tmp_path: Path) -> None:
    # Left 2 columns offshore (z = -2.0 m), right 6 columns upland (z = 5.0 m)
    dem_arr = np.full((8, 8), 5.0, dtype=np.float32)
    dem_arr[:, :2] = -2.0
    inputs = _make_synthetic_sfincs_inputs(tmp_path, dem_arr)

    tide_csv = tmp_path / "tide_coast.csv"
    tide_csv.write_text(
        "time_min,wl_9414290_m\n0.0,2.100\n720.0,3.050\n1440.0,2.100\n",
        encoding="utf-8",
    )

    cfg = {
        "project": {
            "name": "synth_coast",
            "crs": "EPSG:26910",
            "tide_gauges": [
                {
                    "id": "9414290",
                    "x_epsg26910": 550010.0,
                    "y_epsg26910": 4180040.0,
                    "msl_m": 0.969,
                }
            ],
        },
        "domain": {
            "bbox_epsg26910": inputs["bbox"],
            "grid_resolution_m": inputs["grid_res_m"],
            "subgrid_resolution_m": inputs["subgrid_res_m"],
        },
        "terrain_prep": {
            "hydro_dem_file": str(inputs["dem_path"]),
            "manning_n_file": str(inputs["manning_path"]),
            "curve_number_file": str(inputs["cn_path"]),
        },
        "rain_events": {},
        "slr_increments": {
            "surge_100yr_slr0ft": {
                "slr_ft": 0.0,
                "slr_m": 0.0,
                "duration_hr": 24.0,
                "reference_time_utc": "2022-12-31T00:00:00",
                "tidal_hydrograph_file": str(tide_csv),
            }
        },
        "scenarios": [
            {
                "id": "synth_coast_only",
                "mode": "coast",
                "rain": None,
                "slr": "surge_100yr_slr0ft",
            }
        ],
        "paths": {"runs_dir": str(tmp_path / "runs")},
        "sfincs_model": {
            "reference_time_utc": "2020-01-01T00:00:00",
            "rain_source": "mrms",
            "drainage_tier": "tier0",
            "drainage_rate_mm_hr": 5.0,
            "outflow_perimeter_bounds": True,
            "coastal_bound_zmax_m": 0.5,
        },
    }

    _BUILD._build_and_run_single_scenario(
        cfg=cfg,
        scenario=cfg["scenarios"][0],
        drainage_rate_mm_hr=5.0,
        skip_run=True,
        force=True,
    )

    run_dir = tmp_path / "runs" / "synth_coast_only"
    assert (run_dir / "sfincs.inp").exists()
    assert (run_dir / "sfincs.bnd").exists()
    assert (run_dir / "sfincs.bzs").exists()
    assert not (run_dir / "sfincs.prp").exists()
    assert not (run_dir / "sfincs_netampr.nc").exists()

    inp = _read_sfincs_inp(run_dir / "sfincs.inp")
    assert "precipfile" not in inp
    assert "netamprfile" not in inp
    assert inp["tref"].startswith("20221231")
    assert inp["tstop"].startswith("20230101")
    # High t=0 tide (2.10 m) is capped at gauge MSL (0.969 m) to prevent pre-flooding behind seawalls
    assert float(inp["zsini"]) == pytest.approx(0.969, abs=1e-3)


def test_compute_initial_waterlevel_m_edge_cases() -> None:
    stations = [{"id": "9414290", "msl_m": 0.969}]
    # Low tide at t=0 (< MSL) uses t=0 directly
    low_rows = [
        {"time_min": 0.0, "wl_9414290_m": 0.35},
        {"time_min": 60.0, "wl_9414290_m": 1.20},
    ]
    assert _BUILD.compute_initial_waterlevel_m(low_rows, stations) == pytest.approx(
        0.35
    )
    # High tide at t=0 (> MSL) caps at MSL
    high_rows = [{"time_min": 0.0, "wl_9414290_m": 2.40}]
    assert _BUILD.compute_initial_waterlevel_m(high_rows, stations) == pytest.approx(
        0.969
    )
    # Explicit override wins
    assert _BUILD.compute_initial_waterlevel_m(
        high_rows, stations, slr_cfg={"zsini_m": 0.50}
    ) == pytest.approx(0.50)

    # Duration & reference time resolution with rain_cfg=None
    assert _BUILD.resolve_duration_hr(None, {"duration_hr": 48.0}) == pytest.approx(
        48.0
    )
    assert _BUILD.resolve_duration_hr(
        None, {}, tidal_rows=[{"time_min": 0.0}, {"time_min": 1440.0}]
    ) == pytest.approx(24.0)
    assert _BUILD.resolve_reference_time_utc(
        {"reference_time_utc": "2020-01-01T00:00:00"},
        None,
        {"reference_time_utc": "2023-01-09T00:00:00"},
    ) == datetime(2023, 1, 9, 0, 0)


def test_rain_only_constant_msl_coastal_domain(tmp_path: Path) -> None:
    dem_arr = np.full((8, 8), 5.0, dtype=np.float32)
    dem_arr[:, :2] = -2.0
    inputs = _make_synthetic_sfincs_inputs(tmp_path, dem_arr)

    msl_csv = tmp_path / "tide_constant_msl.csv"
    msl_csv.write_text(
        "time_min,wl_9414290_m\n0.0,0.969\n120.0,0.969\n",
        encoding="utf-8",
    )

    cfg = {
        "project": {
            "name": "synth_rain_coastal",
            "crs": "EPSG:26910",
            "tide_gauges": [
                {
                    "id": "9414290",
                    "x_epsg26910": 550010.0,
                    "y_epsg26910": 4180040.0,
                    "msl_m": 0.969,
                }
            ],
        },
        "domain": {
            "bbox_epsg26910": inputs["bbox"],
            "grid_resolution_m": inputs["grid_res_m"],
            "subgrid_resolution_m": inputs["subgrid_res_m"],
        },
        "terrain_prep": {
            "hydro_dem_file": str(inputs["dem_path"]),
            "manning_n_file": str(inputs["manning_path"]),
            "curve_number_file": str(inputs["cn_path"]),
        },
        "rain_events": {
            "rain_100yr": {
                "duration_hr": 2.0,
                "hyetograph_file": str(inputs["hyet_path"]),
            }
        },
        "slr_increments": {
            "constant_msl": {
                "slr_ft": 0.0,
                "slr_m": 0.0,
                "tide_method": "constant_msl",
                "msl_m": 0.969,
                "tidal_hydrograph_file": str(msl_csv),
            }
        },
        "scenarios": [
            {
                "id": "synth_100yr_rain",
                "mode": "rain",
                "rain": "rain_100yr",
                "slr": "constant_msl",
            }
        ],
        "paths": {"runs_dir": str(tmp_path / "runs")},
        "sfincs_model": {
            "reference_time_utc": "2020-01-01T00:00:00",
            "drainage_tier": "tier0",
            "drainage_rate_mm_hr": 5.0,
            "outflow_perimeter_bounds": True,
            "coastal_bound_zmax_m": 0.5,
        },
    }

    _BUILD._build_and_run_single_scenario(
        cfg=cfg,
        scenario=cfg["scenarios"][0],
        drainage_rate_mm_hr=5.0,
        skip_run=True,
        force=True,
    )

    run_dir = tmp_path / "runs" / "synth_100yr_rain"
    assert (run_dir / "sfincs.prp").exists()
    assert (run_dir / "sfincs.bnd").exists()
    assert (run_dir / "sfincs.bzs").exists()

    bzs_lines = [
        ln.split()
        for ln in (run_dir / "sfincs.bzs").read_text().splitlines()
        if ln.strip()
    ]
    assert all(float(cols[1]) == pytest.approx(0.969, abs=1e-3) for cols in bzs_lines)

    sf_check = SfincsModel(root=str(run_dir), mode="r")
    sf_check.read()
    mask_var = "mask" if "mask" in sf_check.grid.data else "msk"
    msk = sf_check.grid.data[mask_var].values
    assert np.any(msk == 2), (
        "Coastal rain-only run must retain msk=2 waterlevel boundary."
    )


def test_inland_non_tidal_domain_msk3_all_edges_and_no_bnd_bzs(tmp_path: Path) -> None:
    # Fully upland inland basin (all cells > 20 m NAVD88)
    dem_arr = np.full((8, 8), 25.0, dtype=np.float32)
    inputs = _make_synthetic_sfincs_inputs(tmp_path, dem_arr)

    assert not _BUILD.has_coastal_tidal_forcing({"tide_gauges": []}, None)
    assert not _BUILD.has_coastal_tidal_forcing(
        {"tide_gauges": []}, {"tidal_hydrograph_file": "unused.csv"}
    )

    cfg = {
        "project": {
            "name": "synth_inland",
            "crs": "EPSG:26910",
            "tide_gauges": [],
        },
        "domain": {
            "bbox_epsg26910": inputs["bbox"],
            "grid_resolution_m": inputs["grid_res_m"],
            "subgrid_resolution_m": inputs["subgrid_res_m"],
        },
        "terrain_prep": {
            "hydro_dem_file": str(inputs["dem_path"]),
            "manning_n_file": str(inputs["manning_path"]),
            "curve_number_file": str(inputs["cn_path"]),
        },
        "rain_events": {
            "rain_100yr": {
                "duration_hr": 2.0,
                "hyetograph_file": str(inputs["hyet_path"]),
            }
        },
        "slr_increments": {},
        "scenarios": [
            {
                "id": "synth_inland_100yr_rain",
                "mode": "rain",
                "rain": "rain_100yr",
                "slr": None,
            }
        ],
        "paths": {"runs_dir": str(tmp_path / "runs")},
        "sfincs_model": {
            "reference_time_utc": "2020-01-01T00:00:00",
            "drainage_tier": "tier0",
            "drainage_rate_mm_hr": 5.0,
            "outflow_perimeter_bounds": True,
            "coastal_bound_zmax_m": 0.5,
        },
    }

    _BUILD._build_and_run_single_scenario(
        cfg=cfg,
        scenario=cfg["scenarios"][0],
        drainage_rate_mm_hr=5.0,
        skip_run=True,
        force=True,
    )

    run_dir = tmp_path / "runs" / "synth_inland_100yr_rain"
    assert (run_dir / "sfincs.inp").exists()
    assert (run_dir / "sfincs.prp").exists()
    assert not (run_dir / "sfincs.bnd").exists()
    assert not (run_dir / "sfincs.bzs").exists()

    inp = _read_sfincs_inp(run_dir / "sfincs.inp")
    assert "bndfile" not in inp
    assert "bzsfile" not in inp

    sf_check = SfincsModel(root=str(run_dir), mode="r")
    sf_check.read()
    mask_var = "mask" if "mask" in sf_check.grid.data else "msk"
    msk = sf_check.grid.data[mask_var].values
    assert not np.any(msk == 2), "Inland non-tidal domain must have zero msk=2 cells."
    assert np.all(msk[0, :] == 3), "Top edge must be msk=3 outflow."
    assert np.all(msk[-1, :] == 3), "Bottom edge must be msk=3 outflow."
    assert np.all(msk[:, 0] == 3), "Left edge must be msk=3 outflow."
    assert np.all(msk[:, -1] == 3), "Right edge must be msk=3 outflow."


def test_compute_compound_synergy_m_math_and_nodata() -> None:
    nd = -9999.0
    compound = np.array(
        [
            [0.80, 0.40, 0.30],
            [0.25, nd, 0.50],
        ],
        dtype=np.float32,
    )
    rain = np.array(
        [
            [0.50, 0.45, 0.10],
            [nd, 0.20, 0.20],
        ],
        dtype=np.float32,
    )
    coast = np.array(
        [
            [0.20, 0.30, 0.35],
            [nd, 0.10, 0.50],
        ],
        dtype=np.float32,
    )

    synergy = _EXPORT.compute_compound_synergy_m(compound, rain, coast, nodata_value=nd)
    # (0,0): 0.80 - max(0.50, 0.20) = 0.30
    assert float(synergy[0, 0]) == pytest.approx(0.30, abs=1e-6)
    # (0,1): 0.40 - max(0.45, 0.30) -> clamped to 0.0
    assert float(synergy[0, 1]) == pytest.approx(0.0, abs=1e-6)
    # (0,2): 0.30 - max(0.10, 0.35) -> clamped to 0.0
    assert float(synergy[0, 2]) == pytest.approx(0.0, abs=1e-6)
    # (1,0): compound wet where both rain and coast are dry/NoData -> full compound depth
    assert float(synergy[1, 0]) == pytest.approx(0.25, abs=1e-6)
    # (1,1): compound NoData stays NoData
    assert float(synergy[1, 1]) == nd
    # (1,2): 0.50 - max(0.20, 0.50) = 0.0
    assert float(synergy[1, 2]) == pytest.approx(0.0, abs=1e-6)

    with pytest.raises(ValueError, match="Shape mismatch"):
        _EXPORT.compute_compound_synergy_m(
            compound, np.zeros((2, 2), dtype=np.float32), coast
        )
