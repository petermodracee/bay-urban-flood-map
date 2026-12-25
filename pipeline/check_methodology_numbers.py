"""Verify that key metrics quoted in web/methodology.html match canonical score files.

Checks extracted numbers in Abstract, validation prose, and Tables 4, 5, 6, 7, 10,
and 11 of ``web/methodology.html`` against:
- ``benchmark/sf_v1/scores/model_v0.7.0.json``
- ``docs/reports/sf_v07_hazard_decomposition_report.md``

Usage:
    conda run -n bay-urban-flood-map python pipeline/check_methodology_numbers.py
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HTML = REPO_ROOT / "web" / "validation" / "sf.html"
DEFAULT_METHODOLOGY_HTML = REPO_ROOT / "web" / "methodology.html"
DEFAULT_SFC_EPA_HTML = REPO_ROOT / "web" / "validation" / "sfc-epa.html"
DEFAULT_SFC_SCORES_DIR = REPO_ROOT / "benchmark" / "sfc_epa_v1" / "scores"
DEFAULT_SCORES_JSON = REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "model_v0.7.0.json"
DEFAULT_BOOTSTRAP_JSON = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "model_v0.7.0_bootstrap.json"
)
DEFAULT_NULL_JSON = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "null_fillsink_bare_v0.7.0.json"
)
DEFAULT_COMBINED_JSON = (
    REPO_ROOT / "benchmark" / "sf_v1" / "scores" / "combined_rank_v0.7.1.json"
)
DEFAULT_DECOMP_MD = (
    REPO_ROOT / "docs" / "reports" / "sf_v07_hazard_decomposition_report.md"
)


class _TableExtractor(HTMLParser):
    """Extract tables as lists of rows of stripped cell text."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._in_table = False
        self._in_cell = False
        self._current_table: list[list[str]] = []
        self._current_row: list[str] = []
        self._cell_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._in_table = True
            self._current_table = []
        elif tag == "tr" and self._in_table:
            self._current_row = []
        elif tag in ("td", "th") and self._in_table:
            self._in_cell = True
            self._cell_chunks = []
        elif tag == "br" and self._in_cell:
            self._cell_chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._in_cell:
            text = re.sub(r"\s+", " ", "".join(self._cell_chunks)).strip()
            self._current_row.append(text)
            self._in_cell = False
        elif tag == "tr" and self._in_table:
            if self._current_row:
                self._current_table.append(self._current_row)
        elif tag == "table" and self._in_table:
            self.tables.append(self._current_table)
            self._in_table = False

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_chunks.append(data)


def _strip_html(html_text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html_text)
    text = (
        text.replace("&times;", "x")
        .replace("&ndash;", "-")
        .replace("&minus;", "-")
        .replace("&ge;", ">=")
        .replace("&rho;", "rho")
        .replace("&tau;", "tau")
        .replace("&nbsp;", " ")
    )
    return re.sub(r"\s+", " ", text).strip()


def _parse_floats(cell: str) -> list[float]:
    norm = cell.replace("\u2212", "-")
    return [float(m) for m in re.findall(r"[+-]?\d+\.\d+", norm)]


def _parse_decomp_tables(md_text: str) -> dict[str, dict[str, list[float]]]:
    """Parse markdown tables from sf_v07_hazard_decomposition_report.md."""
    parsed: dict[str, dict[str, list[float]]] = {
        "tier_b": {},
        "ar_05": {},
        "coast": {},
    }
    section = ""
    for line in md_text.splitlines():
        s = line.strip()
        if s.startswith("## 1."):
            section = "tier_b"
        elif s.startswith("#### Threshold `>= 0.05 m"):
            section = "ar_05"
        elif s.startswith("#### Threshold `>= 0.1524 m"):
            section = "ar_15"
        elif s.startswith("## 4."):
            section = "coast"
        elif (
            s.startswith("## ")
            and not s.startswith("## 1.")
            and not s.startswith("## 4.")
        ):
            section = ""

        if (
            not s.startswith("|")
            or s.startswith("| ---")
            or "Scenario" in s
            or "Event" in s
        ):
            continue
        cols = [c.strip() for c in s.strip("|").split("|")]
        if section == "tier_b" and len(cols) >= 5:
            if "`100yr_rain`" in cols[0]:
                parsed["tier_b"]["100yr_rain"] = [
                    *_parse_floats(cols[1]),
                    *_parse_floats(cols[2]),
                    *_parse_floats(cols[3]),
                    *_parse_floats(cols[4]),
                ]
            elif "`100yr_slr0ft`" in cols[0]:
                parsed["tier_b"]["100yr_slr0ft"] = [
                    *_parse_floats(cols[1]),
                    *_parse_floats(cols[2]),
                    *_parse_floats(cols[3]),
                    *_parse_floats(cols[4]),
                ]
        elif section == "ar_05" and len(cols) >= 10:
            key = cols[0].replace(" Atmospheric River", "")
            parsed["ar_05"][key] = [
                float(x) for c in cols[1:10] for x in _parse_floats(c)
            ]
        elif section == "coast" and len(cols) >= 6:
            key = cols[0].strip("`")
            parsed["coast"][key] = _parse_floats(cols[3])
    return parsed


def _check_val(
    errors: list[str],
    checked: list[str],
    label: str,
    actual: float,
    expected: float,
    decimals: int | None = None,
    tol: float = 1e-4,
) -> None:
    target = round(expected, decimals) if decimals is not None else expected
    if abs(actual - target) > tol:
        errors.append(
            f"MISMATCH {label}: html={actual} expected={target} (raw={expected})"
        )
    else:
        checked.append(label)


def verify_methodology_numbers(
    html_path: Path = DEFAULT_HTML,
    scores_path: Path = DEFAULT_SCORES_JSON,
    decomp_path: Path = DEFAULT_DECOMP_MD,
    bootstrap_path: Path = DEFAULT_BOOTSTRAP_JSON,
    null_path: Path = DEFAULT_NULL_JSON,
    combined_path: Path = DEFAULT_COMBINED_JSON,
    tol: float = 1e-4,
) -> tuple[int, list[str]]:
    """Run all numerical consistency checks and return (n_checked, errors)."""
    html_text = html_path.read_text(encoding="utf-8")
    plain_text = _strip_html(html_text)
    scores = json.loads(scores_path.read_text(encoding="utf-8"))
    decomp_text = decomp_path.read_text(encoding="utf-8")
    decomp = _parse_decomp_tables(decomp_text)
    boot = json.loads(bootstrap_path.read_text(encoding="utf-8"))
    null_scores = json.loads(null_path.read_text(encoding="utf-8"))
    comb = json.loads(combined_path.read_text(encoding="utf-8"))

    extractor = _TableExtractor()
    extractor.feed(html_text)
    tables = extractor.tables

    # Tables in methodology.html are 1-indexed (Table 1..14); verify count >= 13.
    if len(tables) < 13:
        return 0, [
            f"Expected at least 13 HTML tables in {html_path}, found {len(tables)}"
        ]

    rm = scores["rescore_metrics"]
    errors: list[str] = []
    checked: list[str] = []

    # ------------------------------------------------------------------
    # 1. Abstract & key prose checks
    # ------------------------------------------------------------------
    rain_tb = decomp["tier_b"]["100yr_rain"]
    rain_tb_ci = boot["tier_b_sfpuc"]["arms"]["sfincs_100yr_rain"][
        "deep_and_contiguous_5574m2"
    ]["csi"]
    # rain_tb layout: raw(hr,far,csi), filt(hr,far,csi), all(rmse,mae,bias,rho), mw(rmse,bias,r,rho)
    abs_m = re.search(
        r"100-year Rain-Only run yields a filtered CSI of (\d+\.\d+) "
        r"\(95% CI: (\d+\.\d+)-(\d+\.\d+); raw CSI (\d+\.\d+); mutually-wet depth r = (\d+\.\d+)\)",
        plain_text,
    )
    if not abs_m:
        errors.append("Abstract Rain-Only Tier B sentence not found")
    else:
        _check_val(
            errors,
            checked,
            "Abstract Rain-Only filtered CSI",
            float(abs_m.group(1)),
            rain_tb[5],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Abstract Rain-Only filtered CSI CI low",
            float(abs_m.group(2)),
            rain_tb_ci["ci_low"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Abstract Rain-Only filtered CSI CI high",
            float(abs_m.group(3)),
            rain_tb_ci["ci_high"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Abstract Rain-Only raw CSI",
            float(abs_m.group(4)),
            boot["tier_b_sfpuc"]["arms"]["sfincs_100yr_rain"]["raw"]["csi"]["point"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Abstract Rain-Only mutually-wet r",
            float(abs_m.group(5)),
            rain_tb[12],
            4,
            tol,
        )

    nov_vl = next(
        e
        for e in rm["tier_d_311"]["valid_land_controls"]["events"]
        if e["scenario"] == "sf_citywide_ar_20241122"
    )
    nov_row = next(
        e
        for e in rm["tier_d_311"]["right_of_way_controls"]["events"]
        if e["scenario"] == "sf_citywide_ar_20241122"
    )
    nov_m = re.search(
        r"0 m capture is (\d+\.\d+)% \((\d+\.\d+)x valid-land lift; (\d+\.\d+)x right-of-way lift\)",
        plain_text,
    )
    if not nov_m:
        errors.append("Validation prose Nov 2024 0m lift sentence not found")
    else:
        _check_val(
            errors,
            checked,
            "Prose Nov 2024 0m capture",
            float(nov_m.group(1)),
            nov_row["by_buffer"][0]["thresholds"]["0.05m"]["capture_rate"] * 100.0,
            2,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Nov 2024 0m valid-land lift",
            float(nov_m.group(2)),
            nov_vl["by_buffer"][0]["thresholds"]["0.05m"]["lift"],
            3,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Nov 2024 0m RoW lift",
            float(nov_m.group(3)),
            nov_row["by_buffer"][0]["thresholds"]["0.05m"]["lift"],
            3,
            tol,
        )

    nfip = rm["tier_e_nfip"]
    nfip_area = nfip["additional_correlations"]["claim_count_vs_flooded_land_area_m2"]
    nfip_m = re.search(
        r"tau b = (\d+\.\d+), p = (\d+\.\d+); Spearman rho = (\d+\.\d+), p = (\d+\.\d+); "
        r"binary-presence Mann-Whitney U AUC = (\d+\.\d+)",
        plain_text,
    )
    if not nfip_m:
        errors.append("Tier E NFIP prose sentence not found")
    else:
        _check_val(
            errors,
            checked,
            "Prose Tier E tau_b",
            float(nfip_m.group(1)),
            nfip_area["kendall_tau_b"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Tier E rho",
            float(nfip_m.group(3)),
            nfip_area["spearman_rho"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Tier E binary AUC",
            float(nfip_m.group(5)),
            nfip["binary_presence_mwu"]["auc"],
            4,
            tol,
        )

    # ------------------------------------------------------------------
    # 2. Table 4 (index 3): Tier D 311 RoW (0m, 25m, 50m)
    # ------------------------------------------------------------------
    t4 = tables[3][1:]  # skip header
    row_blocks = [
        *rm["tier_d_311"]["right_of_way_controls"]["events"],
        rm["tier_d_311"]["right_of_way_controls"]["unweighted_mean"],
        rm["tier_d_311"]["right_of_way_controls"]["pooled"],
    ]
    for r_idx, (html_row, blk) in enumerate(zip(t4, row_blocks, strict=True)):
        row_name = html_row[0]
        for b_idx, rad_label in enumerate(["0m", "25m", "50m"]):
            vals = _parse_floats(html_row[2 + b_idx])
            buf = blk["by_buffer"][b_idx]
            thr = buf["thresholds"]["0.05m"]
            auc = buf.get("ar_roc_auc", buf.get("ar_roc_auc_weighted"))
            _check_val(
                errors,
                checked,
                f"Table4[{row_name} {rad_label}] cap",
                vals[0],
                thr["capture_rate"] * 100.0,
                2,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table4[{row_name} {rad_label}] ctrl",
                vals[1],
                thr["control_rate"] * 100.0,
                2,
                tol,
            )
            if thr["lift"] is None:
                _check_val(
                    errors,
                    checked,
                    f"Table4[{row_name} {rad_label}] auc",
                    vals[2],
                    auc,
                    4,
                    tol,
                )
            else:
                _check_val(
                    errors,
                    checked,
                    f"Table4[{row_name} {rad_label}] lift",
                    vals[2],
                    thr["lift"],
                    3,
                    tol,
                )
                if len(vals) >= 8:
                    # Pooled 25m row includes bracketed 95% CIs for lift and AUC
                    p25_ci = boot["tier_d_311"]["right_of_way_controls"]["pooled"][
                        "25m"
                    ]["sfincs"]
                    _check_val(
                        errors,
                        checked,
                        f"Table4[{row_name} {rad_label}] lift CI low",
                        vals[3],
                        p25_ci["lift"]["ci_low"],
                        3,
                        tol,
                    )
                    _check_val(
                        errors,
                        checked,
                        f"Table4[{row_name} {rad_label}] lift CI high",
                        vals[4],
                        p25_ci["lift"]["ci_high"],
                        3,
                        tol,
                    )
                    _check_val(
                        errors,
                        checked,
                        f"Table4[{row_name} {rad_label}] auc",
                        vals[5],
                        auc,
                        4,
                        tol,
                    )
                    _check_val(
                        errors,
                        checked,
                        f"Table4[{row_name} {rad_label}] auc CI low",
                        vals[6],
                        p25_ci["roc_auc"]["ci_low"],
                        4,
                        tol,
                    )
                    _check_val(
                        errors,
                        checked,
                        f"Table4[{row_name} {rad_label}] auc CI high",
                        vals[7],
                        p25_ci["roc_auc"]["ci_high"],
                        4,
                        tol,
                    )
                else:
                    _check_val(
                        errors,
                        checked,
                        f"Table4[{row_name} {rad_label}] auc",
                        vals[3],
                        auc,
                        4,
                        tol,
                    )

    # ------------------------------------------------------------------
    # 3. Table 5 (index 4): 311 VL 25m, 311 RoW 25m, Tier C RoW 25m
    # ------------------------------------------------------------------
    t5 = tables[4][1:]
    vl_blocks = [
        *rm["tier_d_311"]["valid_land_controls"]["events"],
        rm["tier_d_311"]["valid_land_controls"]["unweighted_mean"],
        rm["tier_d_311"]["valid_land_controls"]["pooled"],
    ]
    tc_blocks = [
        *rm["tier_c_dispatches"]["right_of_way_controls"]["events"],
        rm["tier_c_dispatches"]["right_of_way_controls"]["unweighted_mean"],
        rm["tier_c_dispatches"]["right_of_way_controls"]["pooled"],
    ]
    for html_row, vl_blk, row_blk, tc_blk in zip(
        t5, vl_blocks, row_blocks, tc_blocks, strict=True
    ):
        row_name = html_row[0]
        for col_idx, (col_name, blk) in enumerate(
            [("311_VL", vl_blk), ("311_RoW", row_blk), ("TierC_RoW", tc_blk)], start=1
        ):
            vals = _parse_floats(html_row[col_idx])
            buf = blk["by_buffer"][1]  # 25 m
            thr = buf["thresholds"]["0.05m"]
            auc = buf.get("ar_roc_auc", buf.get("ar_roc_auc_weighted"))
            _check_val(
                errors,
                checked,
                f"Table5[{row_name} {col_name}] cap",
                vals[0],
                thr["capture_rate"] * 100.0,
                2,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table5[{row_name} {col_name}] ctrl",
                vals[1],
                thr["control_rate"] * 100.0,
                2,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table5[{row_name} {col_name}] lift",
                vals[2],
                thr["lift"],
                3,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table5[{row_name} {col_name}] auc",
                vals[3],
                auc,
                4,
                tol,
            )

    # ------------------------------------------------------------------
    # 4. Table 6 (index 5): Income terciles
    # ------------------------------------------------------------------
    t6 = tables[5][1:]
    for html_row, stratum in zip(
        t6, rm["tier_d_311"]["income_terciles_row_controls"]["strata"], strict=True
    ):
        sname = stratum["stratum"]
        for col_idx, b_idx in [(3, 0), (4, 1)]:
            vals = _parse_floats(html_row[col_idx])
            buf = stratum["by_buffer"][b_idx]
            _check_val(
                errors,
                checked,
                f"Table6[{sname} b{b_idx}] cap",
                vals[0],
                buf["capture_rate"] * 100.0,
                2,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table6[{sname} b{b_idx}] ctrl",
                vals[1],
                buf["control_rate"] * 100.0,
                2,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table6[{sname} b{b_idx}] lift",
                vals[2],
                buf["lift"],
                3,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table6[{sname} b{b_idx}] auc",
                vals[3],
                buf["ar_roc_auc"],
                4,
                tol,
            )

    # ------------------------------------------------------------------
    # 5. Table 7 (index 6): Tier B SFPUC SLR comparison
    # ------------------------------------------------------------------
    t7 = tables[6][1:]
    for html_row, slr_key in zip(t7, ["0ft", "1ft", "3ft", "5ft"], strict=True):
        slr = rm["tier_b_sfpuc"]["slr_comparison"][slr_key]
        raw_vals = _parse_floats(html_row[1])
        filt_vals = _parse_floats(html_row[2])
        dep_vals = _parse_floats(html_row[3])
        _check_val(
            errors,
            checked,
            f"Table7[{slr_key}] raw HR",
            raw_vals[0],
            slr["raw"]["hit_rate"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"Table7[{slr_key}] raw FAR",
            raw_vals[1],
            slr["raw"]["false_alarm_ratio"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"Table7[{slr_key}] raw CSI",
            raw_vals[2],
            slr["raw"]["csi"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"Table7[{slr_key}] filt HR",
            filt_vals[0],
            slr["deep_and_contiguous_5574m2"]["hit_rate"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"Table7[{slr_key}] filt FAR",
            filt_vals[1],
            slr["deep_and_contiguous_5574m2"]["false_alarm_ratio"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"Table7[{slr_key}] filt CSI",
            filt_vals[2],
            slr["deep_and_contiguous_5574m2"]["csi"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"Table7[{slr_key}] mean_in",
            dep_vals[0],
            slr["depth_diagnostics"]["inside_benchmark"]["mean_m"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"Table7[{slr_key}] mean_out",
            dep_vals[1],
            slr["depth_diagnostics"]["outside_benchmark"]["mean_m"],
            4,
            tol,
        )

    # ------------------------------------------------------------------
    # 6. Table 10 (index 9): Tier B Rain-Only vs Compound
    # ------------------------------------------------------------------
    t10 = tables[9][1:]
    for html_row, key in zip(t10, ["100yr_rain", "100yr_slr0ft"], strict=True):
        exp = decomp["tier_b"][key]
        raw_v = _parse_floats(html_row[1])
        filt_v = _parse_floats(html_row[2])
        all_v = _parse_floats(html_row[3])
        mw_v = _parse_floats(html_row[4])
        for i, nm in enumerate(["raw_HR", "raw_FAR", "raw_CSI"]):
            _check_val(
                errors, checked, f"Table10[{key}] {nm}", raw_v[i], exp[i], 4, tol
            )
        for i, nm in enumerate(["filt_HR", "filt_FAR", "filt_CSI"]):
            _check_val(
                errors, checked, f"Table10[{key}] {nm}", filt_v[i], exp[3 + i], 4, tol
            )
        if len(filt_v) >= 5:
            arm_key = f"sfincs_{key}"
            tb_ci = boot["tier_b_sfpuc"]["arms"][arm_key]["deep_and_contiguous_5574m2"][
                "csi"
            ]
            _check_val(
                errors,
                checked,
                f"Table10[{key}] filt_CSI CI low",
                filt_v[3],
                tb_ci["ci_low"],
                4,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table10[{key}] filt_CSI CI high",
                filt_v[4],
                tb_ci["ci_high"],
                4,
                tol,
            )
        _check_val(
            errors, checked, f"Table10[{key}] all_RMSE", all_v[0], exp[6], 4, tol
        )
        _check_val(
            errors, checked, f"Table10[{key}] all_bias", all_v[1], exp[8], 4, tol
        )
        _check_val(errors, checked, f"Table10[{key}] mw_RMSE", mw_v[0], exp[10], 4, tol)
        _check_val(errors, checked, f"Table10[{key}] mw_r", mw_v[1], exp[12], 4, tol)
        _check_val(errors, checked, f"Table10[{key}] mw_rho", mw_v[2], exp[13], 4, tol)

    # ------------------------------------------------------------------
    # 7. Table 11 (index 10): 4-AR Decomposition
    # ------------------------------------------------------------------
    t11 = tables[10][1:]
    ar_keys = ["Oct 24, 2021", "Dec 31, 2022", "Jan 9, 2023", "Nov 22, 2024"]
    for html_row, ar_key in zip(t11, ar_keys, strict=True):
        exp = decomp["ar_05"][ar_key]
        act = [float(x) for c in html_row[1:9] for x in _parse_floats(c)]
        for i, (a, e) in enumerate(zip(act, exp[: len(act)], strict=True)):
            _check_val(errors, checked, f"Table11[{ar_key} val{i}]", a, e, None, tol)

    # Check Nov 2024 max synergy and Coast-Only 0->5ft ranges in prose
    syn_m = re.search(r"localized maximum \((\d+\.\d+) m\)", plain_text)
    if not syn_m:
        errors.append("Table 11 prose max synergy not found")
    else:
        _check_val(
            errors,
            checked,
            "Prose Nov 2024 max synergy",
            float(syn_m.group(1)),
            decomp["ar_05"]["Nov 22, 2024"][-1],
            3,
            tol,
        )

    coast_m = re.search(
        r"increases from (\d+\.\d+) to (\d+\.\d+) km 2 across 0 to \+5 ft SLR for the Winter Storm Tide tier "
        r"and from (\d+\.\d+) to (\d+\.\d+) km 2 for the 100-year extreme coastal surge tier",
        plain_text,
    )
    if not coast_m:
        errors.append("Coast-Only SLR range prose not found")
    else:
        _check_val(
            errors,
            checked,
            "Prose Coast winter 0ft",
            float(coast_m.group(1)),
            decomp["coast"]["sf_citywide_coast_winter_tide_slr0ft"][0],
            3,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Coast winter 5ft",
            float(coast_m.group(2)),
            decomp["coast"]["sf_citywide_coast_winter_tide_slr5ft"][0],
            3,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Coast surge 0ft",
            float(coast_m.group(3)),
            decomp["coast"]["sf_citywide_coast_surge_100yr_slr0ft"][0],
            3,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Coast surge 5ft",
            float(coast_m.group(4)),
            decomp["coast"]["sf_citywide_coast_surge_100yr_slr5ft"][0],
            3,
            tol,
        )

    # ------------------------------------------------------------------
    # 8. Table 12 (index 11): SFINCS vs. Terrain-Only Null Baseline + CIs
    # ------------------------------------------------------------------
    t12 = tables[11][1:]
    tb_b = boot["tier_b_sfpuc"]
    td_p25 = boot["tier_d_311"]["right_of_way_controls"]["pooled"]["25m"]
    tc_p25 = boot["tier_c_dispatches"]["right_of_way_controls"]["pooled"]["25m"]
    nov_25 = next(
        e
        for e in boot["tier_d_311"]["right_of_way_controls"]["events"]
        if e["id"] == "ar_20241122"
    )["by_radius"]["25m"]
    te_area = boot["tier_e_nfip"]["claim_count_vs_flooded_land_area_m2"]

    # Building-raised sensitivity arms
    td_p25_r = boot["tier_d_311_building_raised"]["right_of_way_controls"]["pooled"][
        "25m"
    ]
    tc_p25_r = boot["tier_c_dispatches_building_raised"]["right_of_way_controls"][
        "pooled"
    ]["25m"]
    nov_25_r = next(
        e
        for e in boot["tier_d_311_building_raised"]["right_of_way_controls"]["events"]
        if e["id"] == "ar_20241122"
    )["by_radius"]["25m"]
    te_area_r = boot["tier_e_nfip_building_raised"][
        "claim_count_vs_flooded_land_area_m2"
    ]

    t12_expected: list[tuple[str, dict, dict, dict, int]] = [
        (
            "TierB_raw_CSI_bare",
            tb_b["arms"]["sfincs_100yr_rain"]["raw"]["csi"],
            tb_b["arms"]["null_bare_area_matched"]["raw"]["csi"],
            tb_b["paired_deltas"]["sfincs_100yr_rain_vs_null_bare_area_matched"]["raw"][
                "csi"
            ],
            4,
        ),
        (
            "TierB_filt_CSI_bare",
            tb_b["arms"]["sfincs_100yr_rain"]["deep_and_contiguous_5574m2"]["csi"],
            tb_b["arms"]["null_bare_area_matched"]["deep_and_contiguous_5574m2"]["csi"],
            tb_b["paired_deltas"]["sfincs_100yr_rain_vs_null_bare_area_matched"][
                "deep_and_contiguous_5574m2"
            ]["csi"],
            4,
        ),
        (
            "TierD_5AR_lift_bare",
            td_p25["sfincs"]["lift"],
            td_p25["null_bare_earth"]["lift"],
            td_p25["paired_delta"]["lift"],
            3,
        ),
        (
            "TierD_5AR_AUC_bare",
            td_p25["sfincs"]["roc_auc"],
            td_p25["null_bare_earth"]["roc_auc"],
            td_p25["paired_delta"]["roc_auc"],
            4,
        ),
        (
            "TierC_5AR_lift_bare",
            tc_p25["sfincs"]["lift"],
            tc_p25["null_bare_earth"]["lift"],
            tc_p25["paired_delta"]["lift"],
            3,
        ),
        (
            "TierC_5AR_AUC_bare",
            tc_p25["sfincs"]["roc_auc"],
            tc_p25["null_bare_earth"]["roc_auc"],
            tc_p25["paired_delta"]["roc_auc"],
            4,
        ),
        (
            "Nov2024_lift_bare",
            nov_25["sfincs"]["lift"],
            nov_25["null_bare_earth"]["lift"],
            nov_25["paired_delta"]["lift"],
            3,
        ),
        (
            "Nov2024_AUC_bare",
            nov_25["sfincs"]["roc_auc"],
            nov_25["null_bare_earth"]["roc_auc"],
            nov_25["paired_delta"]["roc_auc"],
            4,
        ),
        (
            "TierE_area_tau_b_bare",
            te_area["sfincs"]["kendall_tau_b"],
            te_area["null_fillsink"]["kendall_tau_b"],
            te_area["paired_delta"]["kendall_tau_b"],
            4,
        ),
        (
            "TierE_norm_rho_bare",
            boot["tier_e_nfip"]["claims_per_km2_vs_flooded_fraction"]["sfincs"][
                "spearman_rho"
            ],
            boot["tier_e_nfip"]["claims_per_km2_vs_flooded_fraction"]["null_fillsink"][
                "spearman_rho"
            ],
            boot["tier_e_nfip"]["claims_per_km2_vs_flooded_fraction"]["paired_delta"][
                "spearman_rho"
            ],
            4,
        ),
        # Sensitivity rows (building-raised)
        (
            "TierB_filt_CSI_raised",
            tb_b["arms"]["sfincs_100yr_rain"]["deep_and_contiguous_5574m2"]["csi"],
            tb_b["arms"]["null_area_matched"]["deep_and_contiguous_5574m2"]["csi"],
            tb_b["paired_deltas"]["sfincs_100yr_rain_vs_null_area_matched"][
                "deep_and_contiguous_5574m2"
            ]["csi"],
            4,
        ),
        (
            "TierD_5AR_AUC_raised",
            td_p25_r["sfincs"]["roc_auc"],
            td_p25_r["null_fillsink"]["roc_auc"],
            td_p25_r["paired_delta"]["roc_auc"],
            4,
        ),
        (
            "TierC_5AR_AUC_raised",
            tc_p25_r["sfincs"]["roc_auc"],
            tc_p25_r["null_fillsink"]["roc_auc"],
            tc_p25_r["paired_delta"]["roc_auc"],
            4,
        ),
        (
            "Nov2024_AUC_raised",
            nov_25_r["sfincs"]["roc_auc"],
            nov_25_r["null_fillsink"]["roc_auc"],
            nov_25_r["paired_delta"]["roc_auc"],
            4,
        ),
        (
            "TierE_area_tau_b_raised",
            te_area_r["sfincs"]["kendall_tau_b"],
            te_area_r["null_fillsink"]["kendall_tau_b"],
            te_area_r["paired_delta"]["kendall_tau_b"],
            4,
        ),
    ]
    for html_row, (label, exp_sf, exp_null, exp_delta, dec) in zip(
        t12, t12_expected, strict=True
    ):
        for col_idx, (arm_lbl, exp_obj) in enumerate(
            [("sfincs", exp_sf), ("null", exp_null), ("delta", exp_delta)], start=1
        ):
            cell_clean = html_row[col_idx].replace("\u2212", "-")
            vals = _parse_floats(cell_clean)
            if len(vals) < 3:
                errors.append(
                    f"Table12[{label} {arm_lbl}] expected 3 floats, got {vals}"
                )
                continue
            _check_val(
                errors,
                checked,
                f"Table12[{label} {arm_lbl}] point",
                vals[0],
                exp_obj["point"],
                dec,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table12[{label} {arm_lbl}] ci_low",
                vals[1],
                exp_obj["ci_low"],
                dec,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"Table12[{label} {arm_lbl}] ci_high",
                vals[2],
                exp_obj["ci_high"],
                dec,
                tol,
            )

    # Check Tier E normalized & partial Spearman prose
    sf_norm = boot["tier_e_nfip"]["sfincs_normalized_and_partial"]
    null_norm = null_scores["rescore_metrics"]["tier_e_nfip"]["normalized_and_partial"]
    te_norm_m = re.search(
        r"claims per km 2 vs\. flooded land fraction yields Spearman rho = (\d+\.\d+) "
        r"\(\s*p = (\d+\.\d+); Kendall tau b = (\d+\.\d+), p = (\d+\.\d+)\), and partial Spearman "
        r"correlation of claim count vs\. flooded area controlling for tract valid-land area "
        r"yields rho = (\d+\.\d+) \(\s*p = (\d+\.\d+)\)",
        plain_text,
    )
    if not te_norm_m:
        errors.append("Tier E normalized/partial Spearman prose not found")
    else:
        _check_val(
            errors,
            checked,
            "Prose Tier E SFINCS norm rho",
            float(te_norm_m.group(1)),
            sf_norm["claims_per_km2_vs_flooded_fraction"]["spearman_rho"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Tier E SFINCS norm tau_b",
            float(te_norm_m.group(3)),
            sf_norm["claims_per_km2_vs_flooded_fraction"]["kendall_tau_b"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Tier E SFINCS partial rho",
            float(te_norm_m.group(5)),
            sf_norm["partial_spearman_claims_vs_flooded_area_given_valid_land_area"][
                "spearman_rho"
            ],
            4,
            tol,
        )

    te_null_m = re.search(
        r"bare-earth null baseline yields normalized rho = (\d+\.\d+) "
        r"\(\s*p = (\d+\.\d+);\s*tau b = (\d+\.\d+), p = (\d+\.\d+)\) and partial Spearman rho = (\d+\.\d+)",
        plain_text,
    )
    if not te_null_m:
        errors.append("Tier E null normalized/partial Spearman prose not found")
    else:
        _check_val(
            errors,
            checked,
            "Prose Tier E Null norm rho",
            float(te_null_m.group(1)),
            null_norm["claims_per_km2_vs_flooded_fraction"]["spearman_rho"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            "Prose Tier E Null partial rho",
            float(te_null_m.group(5)),
            null_norm["partial_spearman_claims_vs_flooded_area_given_valid_land_area"][
                "spearman_rho"
            ],
            4,
            tol,
        )

    # Check paired 5.0 vs 2.5 mm/hr drainage prose
    dr = boot["drainage_5p0_vs_2p5_paired"]
    if dr.get("status") == "completed":
        dr_m = re.search(
            r"Tier B 100-yr 0 ft filtered &Delta;CSI = ([+-]?\d+\.\d+) "
            r"\[95% CI: ([+-]?\d+\.\d+), ([+-]?\d+\.\d+)\], "
            r"Tier D 3-AR pooled 25 m RoW &Delta;AUC = ([+-]?\d+\.\d+) "
            r"\[([+-]?\d+\.\d+), ([+-]?\d+\.\d+)\]",
            plain_text,
        )
        if not dr_m:
            errors.append("Paired 5.0 vs 2.5 mm/hr drainage prose not found")
        else:
            tb_dr = dr["tier_b_100yr_slr0ft"]["deep_and_contiguous_5574m2"]["csi"]
            td_dr = dr["tier_d_311_3ar_25m_row"]["pooled"]["25m"]["paired_delta"][
                "roc_auc"
            ]
            _check_val(
                errors,
                checked,
                "Prose Drainage 5v2.5 Tier B filt dCSI",
                float(dr_m.group(1)),
                tb_dr["point"],
                4,
                tol,
            )
            _check_val(
                errors,
                checked,
                "Prose Drainage 5v2.5 Tier D dAUC",
                float(dr_m.group(4)),
                td_dr["point"],
                4,
                tol,
            )

    # ------------------------------------------------------------------
    # Table 13 (index 12): Combined SFINCS + bare-earth ranking (v0.7.1)
    # ------------------------------------------------------------------
    t13 = tables[12][1:]
    c_tb_arms = comb["tier_b_sfpuc"]["arms"]

    def _check_t13_cell(
        row_lbl: str,
        col_lbl: str,
        cell_text: str,
        exp_val: dict[str, float],
        exp_delta: dict[str, float] | None = None,
    ) -> None:
        vals = _parse_floats(cell_text.replace("\u2212", "-"))
        need = 6 if exp_delta is not None else 3
        if len(vals) < need:
            errors.append(
                f"Table13[{row_lbl} {col_lbl}] expected {need} floats, got {vals}"
            )
            return
        for idx, k in enumerate(["point", "ci_low", "ci_high"]):
            _check_val(
                errors,
                checked,
                f"Table13[{row_lbl} {col_lbl}] {k}",
                vals[idx],
                exp_val[k],
                4,
                tol,
            )
        if exp_delta is not None:
            for idx, k in enumerate(["point", "ci_low", "ci_high"], start=3):
                _check_val(
                    errors,
                    checked,
                    f"Table13[{row_lbl} {col_lbl}] delta_{k}",
                    vals[idx],
                    exp_delta[k],
                    4,
                    tol,
                )

    t13_refs = [
        (
            "SFINCS",
            c_tb_arms["sfincs_100yr_rain"]["deep_and_contiguous_5574m2"]["csi"],
            comb["point_bootstrap_ci"]["max_rank"]["tier_d_311_25m_row"]["vs_sfincs"][
                "pooled"
            ]["25m"]["sfincs"]["roc_auc"],
            next(
                e
                for e in comb["point_bootstrap_ci"]["max_rank"]["tier_d_311_25m_row"][
                    "vs_sfincs"
                ]["events"]
                if e["id"] == "ar_20241122"
            )["by_radius"]["25m"]["sfincs"]["roc_auc"],
            comb["point_bootstrap_ci"]["max_rank"]["tier_c_dispatches_25m_row"][
                "vs_sfincs"
            ]["pooled"]["25m"]["sfincs"]["roc_auc"],
            comb["tier_e_nfip"]["max_rank"]["bootstrap_vs_sfincs"][
                "claims_per_km2_vs_flooded_fraction"
            ]["null_fillsink"]["spearman_rho"],
        ),
        (
            "Bare-Earth",
            c_tb_arms["null_bare_earth"]["deep_and_contiguous_5574m2"]["csi"],
            comb["point_bootstrap_ci"]["max_rank"]["tier_d_311_25m_row"][
                "vs_bare_earth"
            ]["pooled"]["25m"]["null_bare_earth"]["roc_auc"],
            next(
                e
                for e in comb["point_bootstrap_ci"]["max_rank"]["tier_d_311_25m_row"][
                    "vs_bare_earth"
                ]["events"]
                if e["id"] == "ar_20241122"
            )["by_radius"]["25m"]["null_bare_earth"]["roc_auc"],
            comb["point_bootstrap_ci"]["max_rank"]["tier_c_dispatches_25m_row"][
                "vs_bare_earth"
            ]["pooled"]["25m"]["null_bare_earth"]["roc_auc"],
            comb["tier_e_nfip"]["max_rank"]["bootstrap_vs_bare_earth"][
                "claims_per_km2_vs_flooded_fraction"
            ]["null_fillsink"]["spearman_rho"],
        ),
    ]
    for idx_r, (lbl, v_tb, v_td, v_nov, v_tc, v_te) in enumerate(t13_refs):
        row_cells = t13[idx_r]
        _check_t13_cell(lbl, "TierB", row_cells[1], v_tb)
        _check_t13_cell(lbl, "TierD", row_cells[2], v_td)
        _check_t13_cell(lbl, "Nov2024", row_cells[3], v_nov)
        _check_t13_cell(lbl, "TierC", row_cells[4], v_tc)
        _check_t13_cell(lbl, "TierE", row_cells[5], v_te)

    for idx_v, var_name in enumerate(
        ["max_rank", "mean_rank", "gated", "reverse_gated"], start=2
    ):
        row_cells = t13[idx_v]
        v_tb = c_tb_arms[var_name]["deep_and_contiguous_5574m2"]["csi"]
        d_tb = comb["tier_b_sfpuc"]["paired_deltas"][var_name]["vs_sfincs"][
            "deep_and_contiguous_5574m2"
        ]["csi"]
        p_td = comb["point_bootstrap_ci"][var_name]["tier_d_311_25m_row"][
            "vs_bare_earth"
        ]["pooled"]["25m"]
        p_nov = next(
            e
            for e in comb["point_bootstrap_ci"][var_name]["tier_d_311_25m_row"][
                "vs_bare_earth"
            ]["events"]
            if e["id"] == "ar_20241122"
        )["by_radius"]["25m"]
        p_tc = comb["point_bootstrap_ci"][var_name]["tier_c_dispatches_25m_row"][
            "vs_bare_earth"
        ]["pooled"]["25m"]
        v_te = comb["tier_e_nfip"][var_name]["bootstrap_vs_sfincs"][
            "claims_per_km2_vs_flooded_fraction"
        ]["sfincs"]["spearman_rho"]
        _check_t13_cell(var_name, "TierB", row_cells[1], v_tb, d_tb)
        _check_t13_cell(
            var_name,
            "TierD",
            row_cells[2],
            p_td[var_name]["roc_auc"],
            p_td["paired_delta"]["roc_auc"],
        )
        _check_t13_cell(
            var_name,
            "Nov2024",
            row_cells[3],
            p_nov[var_name]["roc_auc"],
            p_nov["paired_delta"]["roc_auc"],
        )
        _check_t13_cell(
            var_name,
            "TierC",
            row_cells[4],
            p_tc[var_name]["roc_auc"],
            p_tc["paired_delta"]["roc_auc"],
        )
        _check_t13_cell(var_name, "TierE", row_cells[5], v_te)

    return len(checked), errors


def verify_sfc_epa_and_scorecard_numbers(
    sfc_html_path: Path = DEFAULT_SFC_EPA_HTML,
    methodology_html_path: Path = DEFAULT_METHODOLOGY_HTML,
    sfc_scores_dir: Path = DEFAULT_SFC_SCORES_DIR,
    sf_scores_path: Path = DEFAULT_SCORES_JSON,
    tol: float = 1e-4,
) -> tuple[int, list[str]]:
    """Verify v0.8.0 sfc_epa validation page, methodology/hub scorecards, and About page."""
    errors: list[str] = []
    checked: list[str] = []

    if not sfc_html_path.exists() or not sfc_scores_dir.exists():
        return 0, errors

    d0 = json.loads(
        (sfc_scores_dir / "model_v0.8.0_d0.json").read_text(encoding="utf-8")
    )
    d0_off = json.loads(
        (sfc_scores_dir / "model_v0.8.0_pumpoff_d0.json").read_text(encoding="utf-8")
    )
    d0_zs = json.loads(
        (sfc_scores_dir / "model_v0.8.0_zeroshot_d0.json").read_text(encoding="utf-8")
    )
    d1a = json.loads(
        (sfc_scores_dir / "model_v0.8.0_tier1a_rm.json").read_text(encoding="utf-8")
    )
    d1b = json.loads(
        (sfc_scores_dir / "model_v0.8.0_tier1b_rm.json").read_text(encoding="utf-8")
    )
    ci_sfc = json.loads(
        (sfc_scores_dir / "bootstrap_ci_v0.8.0.json").read_text(encoding="utf-8")
    )
    r1_hist = json.loads(
        (
            REPO_ROOT / "docs" / "reports" / "phase5e_r1_historical_pope_chaucer.json"
        ).read_text(encoding="utf-8")
    )
    r2_r3 = json.loads(
        (
            REPO_ROOT / "docs" / "reports" / "phase5e_r2_r3_solver_ablation.json"
        ).read_text(encoding="utf-8")
    )
    sf_scores = json.loads(sf_scores_path.read_text(encoding="utf-8"))

    ext = _TableExtractor()
    ext.feed(sfc_html_path.read_text(encoding="utf-8"))
    # Index 0 = Region at a Glance, 1 = Table 1 Solver Ablation, 2 = Table 2 Pope-Chaucer,
    # 3 = Table 3 Ablations & FEMA, 4 = Table 4 USGS 11164500 QA, 5 = Table 5 SeeClickFix
    if len(ext.tables) < 6:
        return 0, [f"Expected >= 6 tables in {sfc_html_path}, found {len(ext.tables)}"]

    # Table 1 (index 1) = 1-factor-at-a-time solver ablation (R2)
    r2_rows = ext.tables[1][1:]
    for key, row in zip(
        ["adv1_visc1_a75", "adv1_visc1_a50", "adv0_visc1_a50", "adv0_visc0_a50"],
        r2_rows,
        strict=True,
    ):
        arm = r2_r3["r2_sfc_ar20230109_ablation"][key]
        _check_val(
            errors,
            checked,
            f"sfc_epa.r2.{key}.wet05",
            _parse_floats(row[1])[0],
            arm["wet_0p05m_km2"],
            3,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.r2.{key}.usgs",
            _parse_floats(row[2])[0],
            arm["stations"]["USGS_11164500"]["peak_wse_m"],
            3,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.r2.{key}.pc",
            _parse_floats(row[4])[0],
            arm["stations"]["PopeChaucer"]["peak_wse_m"],
            3,
            tol,
        )

    # Table 2 (index 2) = Pope-Chaucer historical stage validation (R1)
    pc_rows = ext.tables[2][1:]
    for ev_key, row in zip(
        ["hist_20000213", "hist_20021216", "hist_20060101"], pc_rows[:3], strict=True
    ):
        ev = r1_hist["historical_2000_2002_2006"][ev_key]
        _check_val(
            errors,
            checked,
            f"sfc_epa.r1.{ev_key}.mod_m",
            _parse_floats(row[3])[1],
            ev["mod_pope_chaucer_m"],
            2,
            0.011,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.r1.{ev_key}.err_m",
            _parse_floats(row[4])[0],
            ev["pope_chaucer_err_m"],
            2,
            0.011,
        )
    _check_val(
        errors,
        checked,
        "sfc_epa.r1.dec2022.mod_m",
        _parse_floats(pc_rows[3][3])[1],
        r1_hist["ar_2022_2023_n055"]["sfc_epa_ar_20221231"]["pope_chaucer_wse_m"],
        2,
        0.011,
    )
    _check_val(
        errors,
        checked,
        "sfc_epa.r1.sfcjpa.mod_m",
        _parse_floats(pc_rows[4][3])[1],
        r1_hist["r1_4_sfcjpa_n065_n050_sensitivity"]["pope_chaucer_wse_m"],
        2,
        0.011,
    )

    # Table 3 (index 3) = Area-matched null, Zero-Shot, Adopted D0, Pump-Off, D1a, D1b
    ab_rows = ext.tables[3][1:]
    ci_tb_comp = ci_sfc["tier_b_fema_nfhl"]["sfc_epa_100yr_slr0ft"]["raw_0p1524m"]
    ci_tb_rain = ci_sfc["tier_b_fema_nfhl"]["sfc_epa_100yr_rain"]["raw_0p1524m"]
    ci_te = ci_sfc["tier_e_nfip"]["sfc_epa_100yr_slr0ft"]
    # Row 0 = area-matched bare-earth null (verifies E2 and E3!)
    _check_val(
        errors,
        checked,
        "sfc_epa.null.comp_csi",
        _parse_floats(ab_rows[0][1])[0],
        ci_tb_comp["null_bare_area_matched"]["csi"]["point"],
        4,
        tol,
    )
    _check_val(
        errors,
        checked,
        "sfc_epa.null.comp_ets",
        _parse_floats(ab_rows[0][1])[1],
        ci_tb_comp["null_bare_area_matched"]["ets"]["point"],
        4,
        tol,
    )
    _check_val(
        errors,
        checked,
        "sfc_epa.null.comp_hr",
        _parse_floats(ab_rows[0][2])[0],
        ci_tb_comp["null_bare_area_matched"]["hr"]["point"],
        4,
        tol,
    )
    _check_val(
        errors,
        checked,
        "sfc_epa.null.comp_far",
        _parse_floats(ab_rows[0][2])[1],
        ci_tb_comp["null_bare_area_matched"]["far"]["point"],
        4,
        tol,
    )
    _check_val(
        errors,
        checked,
        "sfc_epa.null.rain_csi",
        _parse_floats(ab_rows[0][3])[0],
        ci_tb_rain["null_bare_area_matched"]["csi"]["point"],
        4,
        tol,
    )
    _check_val(
        errors,
        checked,
        "sfc_epa.null.rain_ets",
        _parse_floats(ab_rows[0][3])[1],
        ci_tb_rain["null_bare_area_matched"]["ets"]["point"],
        4,
        tol,
    )
    _check_val(
        errors,
        checked,
        "sfc_epa.null.nfip_raw_auc",
        _parse_floats(ab_rows[0][5])[1],
        ci_te["raw"]["null_bare"]["auc"]["point"],
        4,
        tol,
    )
    _check_val(
        errors,
        checked,
        "sfc_epa.null.nfip_norm_rho",
        _parse_floats(ab_rows[0][6])[0],
        ci_te["normalized_by_valid_land_area"]["null_bare"]["rho"]["point"],
        4,
        tol,
    )
    _check_val(
        errors,
        checked,
        "sfc_epa.null.nfip_norm_auc",
        _parse_floats(ab_rows[0][6])[1],
        ci_te["normalized_by_valid_land_area"]["null_bare"]["auc"]["point"],
        4,
        tol,
    )

    for cfg_name, payload, row, check_raw_nfip, check_usgs in [
        ("zeroshot_d0", d0_zs, ab_rows[1], False, False),
        ("adopted_d0", d0, ab_rows[2], True, True),
        ("pumpoff_d0", d0_off, ab_rows[3], False, True),
        ("tier1a_rm", d1a, ab_rows[4], False, True),
        ("tier1b_rm", d1b, ab_rows[5], False, True),
    ]:
        comp = payload["tier_b_fema_nfhl"]["sfc_epa_100yr_slr0ft"]["raw_0p1524m"]
        nfip_norm = payload["tier_e_nfip"]["sfc_epa_100yr_slr0ft"][
            "normalized_by_valid_land_area"
        ]
        _check_val(
            errors,
            checked,
            f"sfc_epa.{cfg_name}.comp_csi",
            _parse_floats(row[1])[0],
            comp["csi"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.{cfg_name}.comp_ets",
            _parse_floats(row[1])[1],
            comp["ets"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.{cfg_name}.comp_hr",
            _parse_floats(row[2])[0],
            comp["hit_rate"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.{cfg_name}.comp_far",
            _parse_floats(row[2])[1],
            comp["false_alarm_ratio"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.{cfg_name}.nfip_norm_rho",
            _parse_floats(row[6])[0],
            nfip_norm["spearman_rho"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.{cfg_name}.nfip_norm_auc",
            _parse_floats(row[6])[1],
            nfip_norm["binary_presence_auc"],
            4,
            tol,
        )
        if check_usgs:
            ar22 = next(e for e in payload["ar_events"] if e["id"] == "ar_20221231")
            _check_val(
                errors,
                checked,
                f"sfc_epa.{cfg_name}.usgs_rmse",
                _parse_floats(row[4])[0],
                ar22["tier_a_usgs_11164500"]["rmse_m"],
                4,
                tol,
            )
        if check_raw_nfip:
            _check_val(
                errors,
                checked,
                f"sfc_epa.{cfg_name}.nfip_raw_rho",
                _parse_floats(row[5])[0],
                ci_te["raw"]["sfincs"]["rho"]["point"],
                4,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"sfc_epa.{cfg_name}.nfip_raw_auc",
                _parse_floats(row[5])[1],
                ci_te["raw"]["sfincs"]["auc"]["point"],
                4,
                tol,
            )
        if "sfc_epa_100yr_rain" in payload["tier_b_fema_nfhl"]:
            rain = payload["tier_b_fema_nfhl"]["sfc_epa_100yr_rain"]["raw_0p1524m"]
            _check_val(
                errors,
                checked,
                f"sfc_epa.{cfg_name}.rain_csi",
                _parse_floats(row[3])[0],
                rain["csi"],
                4,
                tol,
            )
            _check_val(
                errors,
                checked,
                f"sfc_epa.{cfg_name}.rain_ets",
                _parse_floats(row[3])[1],
                rain["ets"],
                4,
                tol,
            )

    # Table 4 (index 4) = Tier A USGS 11164500 (5-min his) across 4 ARs
    ta_rows = ext.tables[4][1:]
    for ev, row in zip(d0["ar_events"], ta_rows, strict=True):
        sg = ev["tier_a_usgs_11164500"]
        _check_val(
            errors,
            checked,
            f"sfc_epa.ta.{ev['id']}.mod_wse",
            _parse_floats(row[3])[0],
            sg["mod_peak_navd88_m"],
            None,
            0.0006,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.ta.{ev['id']}.err",
            _parse_floats(row[4])[0],
            sg["peak_error_m"],
            None,
            0.0006,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.ta.{ev['id']}.rmse",
            _parse_floats(row[6])[0],
            sg["rmse_m"],
            None,
            0.0006,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.ta.{ev['id']}.wet05",
            _parse_floats(row[7])[0],
            ev["wet_area_0p05m_km2"],
            None,
            0.0006,
        )

    # Table 5 (index 5) = Menlo Park SeeClickFix Tier D (25 m circular disks + paired CI; verifies E1!)
    td_rows = ext.tables[5][1:]
    scf = d0["tier_d_civic_311"]["seeclickfix"]
    for (sub_k, ctrl_k, n_sc, n_au), row in zip(
        [
            ("flood_only", "row_controls", 63, 66),
            ("flood_only", "valid_land_controls", 63, 66),
            ("all_raw", "row_controls", 125, 135),
            ("all_raw", "valid_land_controls", 125, 135),
        ],
        td_rows,
        strict=True,
    ):
        if f"{n_sc} scored / {n_au} audited" not in row[0]:
            errors.append(
                f"sfc_epa.td.{sub_k}.{ctrl_k}.counts: missing '{n_sc} scored / {n_au} audited' in '{row[0]}'"
            )
        else:
            checked.append(f"sfc_epa.td.{sub_k}.{ctrl_k}.counts")
        r25 = scf[sub_k]["sfc_epa_100yr_slr0ft"][ctrl_k]["radii"]["25m"]
        n25 = ci_sfc["tier_d_seeclickfix"][sub_k][ctrl_k]["25m"]["null_fillsink_bare"]
        d25 = ci_sfc["tier_d_seeclickfix"][sub_k][ctrl_k]["25m"]["paired_delta"][
            "roc_auc"
        ]
        v_cap = _parse_floats(row[1])
        _check_val(
            errors,
            checked,
            f"sfc_epa.td.{sub_k}.{ctrl_k}.cap",
            v_cap[0],
            r25["capture_pct"],
            2,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.td.{sub_k}.{ctrl_k}.lift",
            v_cap[2],
            r25["lift"],
            3,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.td.{sub_k}.{ctrl_k}.auc",
            _parse_floats(row[2])[0],
            r25["roc_auc"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.td.{sub_k}.{ctrl_k}.null_auc",
            _parse_floats(row[3])[0],
            n25["roc_auc"]["point"],
            4,
            tol,
        )
        _check_val(
            errors,
            checked,
            f"sfc_epa.td.{sub_k}.{ctrl_k}.d_auc",
            _parse_floats(row[4])[0],
            d25["point"],
            4,
            tol,
        )

    # Cross-Region Summary in web/methodology.html and web/validation/index.html
    hub_html_path = REPO_ROOT / "web" / "validation" / "index.html"
    sf_row_bufs = sf_scores["rescore_metrics"]["tier_d_311"]["right_of_way_controls"][
        "pooled"
    ]["by_buffer"]
    sf_row_25 = next(b for b in sf_row_bufs if b["radius_m"] == 25.0)
    sf_nfip_raw = sf_scores["rescore_metrics"]["tier_e_nfip"][
        "additional_correlations"
    ]["claim_count_vs_flooded_land_area_m2"]["spearman_rho"]
    scorecard_needles = [
        ("sf_rain_filtered_csi", "0.2635"),
        ("sf_row_311_auc", f"{sf_row_25['ar_roc_auc_weighted']:.4f}"),
        ("sf_row_311_lift", f"{sf_row_25['thresholds']['0.05m']['lift']:.3f}"),
        ("sf_null_tier_b_csi", "0.0608"),
        ("sf_null_tier_d_auc", "0.6654"),
        ("sf_nfip_raw_rho", f"{sf_nfip_raw:.4f}"),
        ("sfc_fema_csi", "0.2538"),
        ("sfc_fema_ets", "0.1867"),
        ("sfc_scf_flood_auc", "0.6100"),
        ("sfc_scf_scored_n", "63 scored"),
        ("sfc_nfip_n42", "n = 42"),
        ("sfc_nfip_norm_rho", "0.0499"),
        ("sfc_dec2022_hr", "HR 0.19"),
        ("sfc_pc_rmse", "0.51 m"),
    ]
    for page_label, page_path in [
        ("methodology.scorecard", methodology_html_path),
        ("validation_hub.scorecard", hub_html_path),
    ]:
        if page_path.exists():
            plain = _strip_html(page_path.read_text(encoding="utf-8"))
            for key, needle in scorecard_needles:
                lbl = f"{page_label}.{key}"
                if needle in plain:
                    checked.append(lbl)
                else:
                    errors.append(f"MISSING {lbl}: expected {needle} in {page_path}")

    # About page R11 checks (ensure current metrics & dry-area warning present, old creek claims absent)
    about_path = REPO_ROOT / "web" / "about.html"
    if about_path.exists():
        about_plain = _strip_html(about_path.read_text(encoding="utf-8"))
        for key, needle in [
            ("about.dry_area_warning", "Areas shown as dry can still flood"),
            ("about.sf_null_auc", "AUC 0.67 vs. 0.60"),
            ("about.sf_sfpuc_hr", "36%"),
            ("about.sfc_dec2022_hr", "19%"),
            ("about.sfc_scf_cap", "75%"),
            ("about.sfc_scf_ctrl", "61%"),
        ]:
            if needle in about_plain:
                checked.append(key)
            else:
                errors.append(f"MISSING {key}: expected '{needle}' in {about_path}")
        for key, stale in [
            ("about.no_old_2p23m", "2.23 m"),
            ("about.no_old_0p95m", "0.95 m"),
            ("about.no_old_72pct", "72%"),
            ("about.no_predictive_h1", "What Streets in My Neighborhood Might Flood"),
            ("about.no_pools_today", "see where water pools today"),
        ]:
            if stale in about_plain:
                errors.append(f"STALE {key}: found '{stale}' in {about_path}")
            else:
                checked.append(key)

    return len(checked), errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, default=DEFAULT_HTML)
    parser.add_argument("--sfc-html", type=Path, default=DEFAULT_SFC_EPA_HTML)
    parser.add_argument(
        "--methodology-html", type=Path, default=DEFAULT_METHODOLOGY_HTML
    )
    parser.add_argument("--scores", type=Path, default=DEFAULT_SCORES_JSON)
    parser.add_argument("--decomp", type=Path, default=DEFAULT_DECOMP_MD)
    parser.add_argument("--tol", type=float, default=1e-4)
    args = parser.parse_args()

    n_checked, errors = verify_methodology_numbers(
        html_path=args.html,
        scores_path=args.scores,
        decomp_path=args.decomp,
        tol=args.tol,
    )
    n_sfc, sfc_errors = verify_sfc_epa_and_scorecard_numbers(
        sfc_html_path=args.sfc_html,
        methodology_html_path=args.methodology_html,
        sf_scores_path=args.scores,
        tol=args.tol,
    )
    total_checked = n_checked + n_sfc
    all_errors = errors + sfc_errors
    if all_errors:
        print(
            f"FAILED: {len(all_errors)} mismatch(es) out of {total_checked + len(all_errors)} checks:"
        )
        for err in all_errors:
            print(f"  - {err}")
        return 1
    print(
        f"OK: {total_checked} methodology & validation metrics verified across {args.html.name}, {args.sfc_html.name}, and {args.methodology_html.name} (tol={args.tol})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
