"""Offline unit tests for v0.8 Phase 5b Tier D civic 311 fetchers & scorer."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import numpy as np
from rasterio.transform import from_origin

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_module(script_name: str, mod_name: str) -> Any:
    path = REPO_ROOT / "pipeline" / script_name
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_load_dotenv_values_parses_and_ignores_comments(tmp_path: Path) -> None:
    fetch_mod = _load_module("00_fetch_data.py", "fetch_data_phase5b_test")
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment line\n\nPALOALTO_API_KEY='demo-key-123'\nPALOALTO_311_GUID=\"GUID-ABC\"\n",
        encoding="utf-8",
    )
    parsed = fetch_mod._load_dotenv_values(env_file)
    assert parsed == {
        "PALOALTO_API_KEY": "demo-key-123",
        "PALOALTO_311_GUID": "GUID-ABC",
    }
    assert fetch_mod._load_dotenv_values(tmp_path / "missing.env") == {}


def test_parse_seeclickfix_flood_issues_filters_and_deduplicates() -> None:
    fetch_mod = _load_module("00_fetch_data.py", "fetch_data_phase5b_scf")
    bbox = (-122.20, 37.41, -122.09, 37.49)
    raw_issues = [
        {
            "id": 101,
            "summary": "Sewer and Stormwater Issues",
            "description": "Irving Ave flooded all day",
            "lat": 37.455,
            "lng": -122.175,
            "created_at": "2023-01-01T12:00:00Z",
            "address": "100 Irving Ave Menlo Park, CA",
        },
        {
            "id": 101,  # duplicate ID
            "summary": "Sewer and Stormwater Issues",
            "description": "Irving Ave flooded all day",
            "lat": 37.455,
            "lng": -122.175,
            "created_at": "2023-01-01T12:00:00Z",
            "address": "100 Irving Ave Menlo Park, CA",
        },
        {
            "id": 102,
            "summary": "Pothole",
            "description": "Bump in the asphalt",
            "lat": 37.456,
            "lng": -122.176,
            "created_at": "2023-01-02T12:00:00Z",
            "address": "200 Oak Grove Ave Menlo Park, CA",
        },
        {
            "id": 103,
            "summary": "Street Sweeping",
            "description": "Clogged storm drain causing standing water",
            "lat": 37.460,
            "lng": -122.145,
            "created_at": "2023-01-05T12:00:00Z",
            "address": "500 University Ave East Palo Alto, CA",
        },
        {
            "id": 104,
            "summary": "Flooding",
            "description": "Outside bbox",
            "lat": 38.000,
            "lng": -122.175,
            "created_at": "2023-01-05T12:00:00Z",
            "address": "Far Away, CA",
        },
    ]
    gdf = fetch_mod.parse_seeclickfix_flood_issues(raw_issues, bbox_wgs84=bbox)
    assert len(gdf) == 2
    assert list(gdf["issue_id"]) == ["101", "103"]
    assert list(gdf["city"]) == ["Menlo Park", "East Palo Alto"]
    assert str(gdf.crs) == "EPSG:4326"


def test_parse_paloalto_311_payload_junar_and_list() -> None:
    fetch_mod = _load_module("00_fetch_data.py", "fetch_data_phase5b_pa")
    bbox = (-122.20, 37.41, -122.09, 37.49)

    junar_payload = {
        "result": {
            "fLength": 5,
            "fArray": [
                {"fStr": "request_id"},
                {"fStr": "request_type"},
                {"fStr": "description"},
                {"fStr": "latitude"},
                {"fStr": "longitude"},
                {"fStr": "PA-1"},
                {"fStr": "Storm, Flooding, or Drought"},
                {"fStr": "Standing water at curb"},
                {"fStr": "37.442"},
                {"fStr": "-122.143"},
                {"fStr": "PA-2"},
                {"fStr": "Graffiti"},
                {"fStr": "Tag on wall"},
                {"fStr": "37.443"},
                {"fStr": "-122.144"},
            ],
        }
    }
    gdf_junar = fetch_mod.parse_paloalto_311_payload(junar_payload, bbox_wgs84=bbox)
    assert len(gdf_junar) == 1
    assert gdf_junar.iloc[0]["issue_id"] == "PA-1"
    assert gdf_junar.iloc[0]["city"] == "Palo Alto"

    list_payload = [
        {
            "id": "PA-9",
            "summary": "Clogged storm drain",
            "lat": 37.445,
            "lng": -122.138,
            "created_at": "2022-12-31T18:00:00Z",
        }
    ]
    gdf_list = fetch_mod.parse_paloalto_311_payload(list_payload, bbox_wgs84=bbox)
    assert len(gdf_list) == 1
    assert gdf_list.iloc[0]["source"] == "paloalto_311"


def test_score_civic_311_reports_perfect_separation() -> None:
    val_mod = _load_module("03_validate_sfc_epa.py", "validate_sfc_epa_phase5b_test")
    # 50x50 grid @ 2 m resolution (100 m x 100 m)
    h, w = 50, 50
    transform = from_origin(572000.0, 4145000.0, 2.0, 2.0)
    valid_land = np.ones((h, w), dtype=bool)
    depth_m = np.zeros((h, w), dtype=np.float32)
    # Wet patch at rows 10..20, cols 10..20 (4% of domain)
    depth_m[10:20, 10:20] = 0.35

    # Place 4 civic reports directly inside the wet patch
    pts_xy = np.array(
        [
            [572023.0, 4144977.0],
            [572025.0, 4144975.0],
            [572027.0, 4144973.0],
            [572023.0, 4144973.0],
        ],
        dtype=np.float64,
    )
    scored = val_mod.score_civic_311_reports(
        depth_m=depth_m,
        valid_land_mask=valid_land,
        transform=transform,
        points_utm_xy=pts_xy,
        radii_m=(0, 10),
        depth_threshold_m=0.05,
        pad_m=100.0,
        n_controls=200,
        seed=42,
    )
    assert scored["n_points"] == 4
    assert scored["n_controls"] == 200
    assert scored["radii"]["0m"]["capture_pct"] == 100.0
    assert scored["radii"]["0m"]["lift"] > 10.0
    assert scored["radii"]["0m"]["roc_auc"] > 0.95
