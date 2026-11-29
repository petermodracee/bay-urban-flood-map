"""Tests for pipeline/check_methodology_numbers.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_checker():
    path = (
        Path(__file__).resolve().parent.parent
        / "pipeline"
        / "check_methodology_numbers.py"
    )
    spec = importlib.util.spec_from_file_location("check_methodology_numbers", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_methodology_html_matches_canonical_scores() -> None:
    checker = _load_checker()
    n_checked, errors = checker.verify_methodology_numbers()
    assert n_checked >= 250, f"Expected >= 250 checks, got {n_checked}"
    assert errors == [], "Methodology number mismatches:\n" + "\n".join(errors)
