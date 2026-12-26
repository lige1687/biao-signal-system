"""Regression tests verifying STAGE2-VERIFICATION-REPORT.md figures match stage2_results.json."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS_PATH = (
    REPO_ROOT / "docs/experiments/raw/squeeze-breakout-etf-2026-12-25/stage2_results.json"
)
REPORT_PATH = (
    REPO_ROOT
    / "docs/research/proposals/squeeze-breakout-etf-2026-12-25/STAGE2-VERIFICATION-REPORT.md"
)


def _find_row(report_text: str, prefix: str) -> str:
    for line in report_text.splitlines():
        if line.strip().startswith(prefix):
            return line
    raise AssertionError(f"Row starting with {prefix!r} not found in report")


def test_stage2_report_sha256_and_tables_match_json() -> None:
    report = REPORT_PATH.read_text(encoding="utf-8")
    s2 = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    actual_sha = hashlib.sha256(RESULTS_PATH.read_bytes()).hexdigest()
    assert actual_sha in report, f"Report missing exact stage2_results.json sha256 {actual_sha}"

    p1 = s2["pillar1_independent_events"]

    # Table 3.1: 7-calendar-day rolling cluster counts
    row_us_broad = _find_row(report, "| **美股宽基含 QDII (`US_BROAD_ALL`")
    us_r7 = str(p1["decluster_overview_10y"]["US_BROAD_ALL"]["rolling_7cd_within_market"]["total"])
    assert f"| {us_r7} |" in row_us_broad, f"US_BROAD_ALL 7cd mismatch: expected {us_r7} in {row_us_broad}"

    row_broad14 = _find_row(report, "| **Stage 1 主宽基池 (`BROAD_14_ETFS`)")
    b14_r7 = str(p1["decluster_overview_10y"]["BROAD_14_ETFS"]["rolling_7cd_within_market"]["total"])
    assert f"| {b14_r7} |" in row_broad14, f"BROAD_14_ETFS 7cd mismatch: expected {b14_r7} in {row_broad14}"

    # Table 3.2: A_BROAD 120d and L3, plus US_NATIVE_FULL win rate
    a120 = p1["sma120_10y"]["A_BROAD"]["ALL"]["horizons"]["120"]
    row_a120 = [ln for ln in report.splitlines() if "`A_BROAD` (SMA120, 10y)" in ln and "| 120d |" in ln][0]
    assert f"+{a120['mean_pct']:.2f}% / +{a120['median_pct']:.2f}%" in row_a120
    assert f"+{a120['baseline_matched_mean_pct']:.2f}%" in row_a120
    assert f"{a120['boot_ci95_pct'][0]:+.2f}%, {a120['boot_ci95_pct'][1]:+.2f}%" in row_a120

    al3 = p1["sma120_10y"]["A_BROAD"]["ALL"]["l3_trade"]
    row_al3 = [ln for ln in report.splitlines() if "`A_BROAD` (SMA120, L3退出)" in ln][0]
    assert f"{al3['t_stat']:.2f}" in row_al3
    assert f"[{al3['boot_ci95_pct'][0]:+.2f}%, {al3['boot_ci95_pct'][1]:+.2f}%]" in row_al3

    us_full_20 = p1["full_history"]["US_NATIVE_FULL_1994_2026"]["sma120"]["ALL"]["horizons"]["20"]
    us_full_60 = p1["full_history"]["US_NATIVE_FULL_1994_2026"]["sma120"]["ALL"]["horizons"]["60"]
    row_us_full = [ln for ln in report.splitlines() if "`US_NATIVE` (1994–2026全史)" in ln][0]
    assert f"{us_full_20['win_rate_pct']:.1f}% / {us_full_60['win_rate_pct']:.1f}%" in row_us_full

    # Table 4.2: A_BROAD IS & OOS metrics
    p2_a = s2["pillar2_risk_brake_overlay"]["base_10y_10bp_cash0"]["A_BROAD"]
    for mode, label in [
        ("sma120_entry_brake", "`sma120_entry_brake`"),
        ("sma120_hv_zero", "`sma120_hv_zero`"),
        ("expost_match_sma120_hv_half", "`expost_match_hv_half`"),
        ("sma120_dual_sided", "`sma120_dual_sided`"),
    ]:
        row = [ln for ln in report.splitlines() if label in ln][0]
        is_m = p2_a[mode]["IS"]
        oos_m = p2_a[mode]["OOS"]
        expected_is = f"{is_m['cagr_pct']:+.2f}/{is_m['max_dd_pct']:.2f}/{is_m['sharpe']:.2f}"
        expected_oos = f"{oos_m['cagr_pct']:+.2f}/{oos_m['max_dd_pct']:.2f}/{oos_m['sharpe']:.2f}"
        assert expected_is in row, f"{mode} IS mismatch: expected {expected_is} in {row}"
        assert expected_oos in row, f"{mode} OOS mismatch: expected {expected_oos} in {row}"

    # Section 5: b200 > 70% IS incremental deltas
    v_b200 = s2["pillar3_multi_indicator_increment"]["candidate_verdicts"][0]
    d_is = v_b200["deltas_vs_sma120_hv_half_10y"]["IS"]
    row_b200 = _find_row(report, "| **1. 全 A 股宽度 `b200 > 70%`")
    expected_is_b200 = (
        f"IS {d_is['d_cagr_pp']:+.2f}pp/{d_is['d_mdd_pp']:+.2f}pp/{d_is['d_sharpe']:+.2f}"
    )
    assert re.search(re.escape(expected_is_b200), row_b200), (
        f"b200>70% IS delta mismatch: expected {expected_is_b200} in {row_b200}"
    )
