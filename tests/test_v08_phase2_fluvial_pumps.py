"""Offline unit tests for v0.8 Phase 2: fluvial inflows (sfincs.dis) & pumped-polder (sfincs.drn type-1 pump)."""

from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
import rasterio
import yaml
from rasterio.transform import from_origin

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_build_mod():
    spec = importlib.util.spec_from_file_location(
        "build02", REPO_ROOT / "pipeline" / "02_build_sfincs.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_and_write_fluvial_forcing_inputs(tmp_path: Path) -> None:
    mod = _load_build_mod()
    tref = datetime(2022, 12, 31, 0, 0, 0)
    rows = [
        {"time_min": 0.0, "discharge_m3_s": 1.0},
        {"time_min": 60.0, "discharge_m3_s": 50.0},
        {"time_min": 120.0, "discharge_m3_s": 166.5},
    ]
    pts = [{"name": "sfc_11164500", "x_epsg26910": 571722.2, "y_epsg26910": 4142137.3}]
    dis_df, src_gdf = mod.build_fluvial_forcing_inputs(
        fluvial_rows=rows,
        points_cfg=pts,
        reference_time_utc=tref,
        duration_hr=4.0,
        project_crs="EPSG:26910",
    )
    assert len(src_gdf) == 1
    assert dis_df["sfc_11164500"].max() == pytest.approx(166.5)
    assert (dis_df.index[-1].to_pydatetime() - tref).total_seconds() == pytest.approx(
        4 * 3600.0
    )

    (tmp_path / "sfincs.inp").write_text("mmax = 10\nnmax = 10\n", encoding="utf-8")
    mod.write_sfincs_discharge_files(tmp_path, dis_df, src_gdf, tref)
    assert (tmp_path / "sfincs.src").exists()
    assert (tmp_path / "sfincs.dis").exists()
    inp_text = (tmp_path / "sfincs.inp").read_text(encoding="utf-8")
    assert "srcfile = sfincs.src" in inp_text
    assert "disfile = sfincs.dis" in inp_text


def test_build_pump_structures_gdf_filters_to_domain() -> None:
    mod = _load_build_mod()
    pumps_cfg = {
        "stations": [
            {
                "name": "epa_oconnor_pump",
                "capacity_m3_s": 5.66,
                "intake_epsg26910": [576960.0, 4146425.0],
                "outfall_epsg26910": [576995.0, 4146375.0],
            },
            {
                "name": "outside_pump",
                "capacity_m3_s": 10.0,
                "intake_epsg26910": [540000.0, 4180000.0],
                "outfall_epsg26910": [540050.0, 4180000.0],
            },
        ]
    }
    gdf = mod.build_pump_structures_gdf(
        pumps_cfg=pumps_cfg,
        bbox_epsg26910=[571400.0, 4141600.0, 580000.0, 4149200.0],
        project_crs="EPSG:26910",
    )
    assert len(gdf) == 1
    assert gdf.iloc[0]["name"] == "epa_oconnor_pump"
    assert int(gdf.iloc[0]["type"]) == 1
    assert float(gdf.iloc[0]["par1"]) == pytest.approx(5.66)


def test_polder_boxes_exclude_tier1b_tide_locking() -> None:
    mod = _load_build_mod()
    drain_1a = np.full((10, 10), 8.0, dtype=np.float32)
    dem = np.full((10, 10), 1.0, dtype=np.float32)  # below tide -> gravity locked
    polder = np.zeros((10, 10), dtype=bool)
    polder[2:5, 2:5] = True
    eff = mod.compute_tier1b_effective_drainage(
        drainage_1a_mm_hr=drain_1a,
        dem_m=dem,
        tide_m=2.5,
        head_full_m=1.5,
        polder_mask=polder,
    )
    assert float(eff[3, 3]) == pytest.approx(
        8.0
    )  # inside pumped polder: NOT tide-locked
    assert float(eff[0, 0]) == pytest.approx(0.0)  # outside polder: tide-locked


def test_coast_only_excludes_fluvial_while_compound_includes_fluvial_and_pump(
    tmp_path: Path,
) -> None:
    mod = _load_build_mod()
    # Tiny 10x10 20m grid (200m x 200m) with 2m subgrid (100x100)
    xmin, ymin, xmax, ymax = 576000.0, 4146000.0, 576200.0, 4146200.0
    tf = from_origin(xmin, ymax, 2.0, 2.0)
    dem = np.full((100, 100), 3.0, dtype=np.float32)
    dem[:, 80:] = 0.0  # Bay edge
    manning = np.full((100, 100), 0.03, dtype=np.float32)
    cn = np.full((100, 100), 90.0, dtype=np.float32)

    for fname, arr in (
        ("dem.tif", dem),
        ("manning.tif", manning),
        ("cn.tif", cn),
    ):
        with rasterio.open(
            tmp_path / fname,
            "w",
            driver="GTiff",
            height=100,
            width=100,
            count=1,
            dtype="float32",
            crs="EPSG:26910",
            transform=tf,
            nodata=-9999.0,
        ) as dst:
            dst.write(arr, 1)

    (tmp_path / "rain.csv").write_text(
        "time_min,depth_mm,intensity_mm_hr\n0.0,0.0,0.0\n60.0,10.0,10.0\n120.0,0.0,0.0\n",
        encoding="utf-8",
    )
    (tmp_path / "tide.csv").write_text(
        "time_min,water_level_m\n0.0,1.0\n60.0,2.2\n120.0,1.0\n",
        encoding="utf-8",
    )
    (tmp_path / "fluvial.csv").write_text(
        "time_min,discharge_m3_s,gage_height_ft,wse_navd88_m\n0.0,1.0,,\n60.0,120.0,,\n120.0,10.0,,\n",
        encoding="utf-8",
    )

    cfg = {
        "project": {
            "name": "tiny_sfc",
            "region_id": "tiny_sfc",
            "baseline_scenario": "tiny_compound",
            "crs": "EPSG:26910",
            "tide_gauge": "9414523",
        },
        "domain": {
            "bbox_epsg26910": [xmin, ymin, xmax, ymax],
            "grid_resolution_m": 20.0,
            "subgrid_resolution_m": 2.0,
        },
        "paths": {"runs_dir": str(tmp_path / "runs")},
        "terrain_prep": {
            "hydro_dem_file": str(tmp_path / "dem.tif"),
            "manning_n_file": str(tmp_path / "manning.tif"),
            "curve_number_file": str(tmp_path / "cn.tif"),
        },
        "rain_events": {
            "rain_test": {
                "duration_hr": 2,
                "hyetograph_file": str(tmp_path / "rain.csv"),
            }
        },
        "fluvial_events": {
            "fluvial_test": {
                "hydrograph_file": str(tmp_path / "fluvial.csv"),
            }
        },
        "slr_increments": {
            "tide_test": {
                "slr_m": 0.0,
                "duration_hr": 2,
                "tidal_hydrograph_file": str(tmp_path / "tide.csv"),
            }
        },
        "scenarios": [
            {
                "id": "tiny_compound",
                "mode": "compound",
                "rain": "rain_test",
                "fluvial": "fluvial_test",
                "slr": "tide_test",
            },
            {
                "id": "tiny_coast",
                "mode": "coast",
                "rain": None,
                "fluvial": "fluvial_test",
                "slr": "tide_test",
            },
        ],
        "sfincs_model": {
            "reference_time_utc": "2020-01-01T00:00:00",
            "drainage_tier": "tier0",
            "drainage_rate_mm_hr": 5.0,
            "fluvial_inflows": {
                "enabled": True,
                "points": [
                    {
                        "name": "inflow_1",
                        "x_epsg26910": 576040.0,
                        "y_epsg26910": 4146100.0,
                    }
                ],
            },
            "pumps": {
                "enabled": True,
                "stations": [
                    {
                        "name": "pump_1",
                        "capacity_m3_s": 5.66,
                        "intake_epsg26910": [576100.0, 4146100.0],
                        "outfall_epsg26910": [576140.0, 4146100.0],
                    }
                ],
            },
            "culverts": {"enabled": False},
        },
    }
    cfg_path = tmp_path / "cfg.yml"
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")

    mod.build_sfincs(cfg_path, run_all=True, skip_run=True)

    comp_dir = tmp_path / "runs" / "tiny_compound"
    coast_dir = tmp_path / "runs" / "tiny_coast"

    assert (comp_dir / "sfincs.src").exists()
    assert (comp_dir / "sfincs.dis").exists()
    assert (comp_dir / "sfincs.drn").exists()
    assert "srcfile = sfincs.src" in (comp_dir / "sfincs.inp").read_text(
        encoding="utf-8"
    )

    assert not (coast_dir / "sfincs.src").exists()
    assert not (coast_dir / "sfincs.dis").exists()
    assert "srcfile" not in (coast_dir / "sfincs.inp").read_text(encoding="utf-8")
