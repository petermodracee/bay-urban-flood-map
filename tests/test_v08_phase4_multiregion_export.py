"""Offline unit tests for v0.8 Phase 4: multi-region regions.json index & Tier A stream-gauge export."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_export_mod():
    spec = importlib.util.spec_from_file_location(
        "export04", REPO_ROOT / "pipeline" / "04_export_cog.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_regions_index_includes_sf_and_sfc_epa() -> None:
    mod = _load_export_mod()
    payload = mod.build_regions_index(
        [
            REPO_ROOT / "configs" / "sf_citywide.yml",
            REPO_ROOT / "configs" / "sfc_epa.yml",
        ],
        version="v0.8.0",
    )
    assert payload["version"] == "v0.8.0"
    assert len(payload["regions"]) == 2
    by_id = {r["id"]: r for r in payload["regions"]}
    assert "sf_citywide" in by_id
    assert "sfc_epa" in by_id
    assert by_id["sf_citywide"]["manifest_url"] == "/data/v0.7.0/manifest.json"
    assert by_id["sfc_epa"]["manifest_url"] == "/data/v0.8.0/sfc_epa/manifest.json"
    assert by_id["sfc_epa"]["modes"] == ["rain", "compound", "coast"]
    assert len(by_id["sfc_epa"]["bounds"]) == 4


def test_export_tier_a_gauges_includes_usgs_stream_pins(tmp_path: Path) -> None:
    mod = _load_export_mod()
    scores_path = tmp_path / "scores.json"
    scores_path.write_text(
        json.dumps(
            {
                "ar_events": [
                    {
                        "id": "ar_20221231",
                        "tier_a_usgs_11164500": {
                            "status": "evaluated",
                            "obs_peak_navd88_m": 38.5237,
                            "mod_peak_navd88_m": 40.0873,
                            "bias_m": 0.8781,
                            "rmse_m": 0.9527,
                            "peak_timing_error_min": 113.0,
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    out_geojson = tmp_path / "tier_a.geojson"
    _, count = mod.export_tier_a_gauges_geojson(
        ensemble_metrics_path=scores_path,
        tide_gauges_cfg=[],
        stream_gauges_cfg=[
            {
                "id": "11164500",
                "name": "San Francisquito Creek at Stanford University",
                "x_epsg26910": 571722.2,
                "y_epsg26910": 4142137.3,
            }
        ],
        project_crs="EPSG:26910",
        output_path=out_geojson,
    )
    assert count == 1
    gj = json.loads(out_geojson.read_text(encoding="utf-8"))
    props = gj["features"][0]["properties"]
    assert props["station_id"] == "11164500"
    assert props["provider"] == "usgs_nwis"
    assert props["storm_id"] == "ar_20221231"
