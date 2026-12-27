"""Unit & accounting reconciliation tests for lei_signal.fundamentals.tech_payout_audit (Top 9)."""
from __future__ import annotations

from datetime import date
import io
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from lei_signal.fundamentals import tech_payout_audit as tpa

SNAPSHOT_PATH = tpa.DEFAULT_SNAPSHOT_PATH


def test_strict_valuation_hygiene_boundary() -> None:
    data = tpa.load_verified_snapshot(SNAPSHOT_PATH)
    meta = data["metadata"]
    assert meta["as_of_date"] == "2026-12-25"
    assert meta["valuation_hygiene_only"] is True
    assert meta["return_prediction_alpha_claim"] is False
    assert meta["short_term_timing_switch"] is False
    assert len(data["counterexamples"]) >= 4


def test_universe_period_completeness_and_primary_provenance() -> None:
    data = tpa.load_verified_snapshot(SNAPSHOT_PATH)
    panel = data["annual_panel"]
    latest = data["latest_ttm_comparison"]
    expected = {"AAPL", "MSFT", "NVDA", "GOOGL", "META", "0700.HK", "9988.HK", "3690.HK", "1810.HK", "9618.HK"}
    assert {r["ticker"] for r in latest} == expected
    assert len(latest) == 10

    for t in expected:
        rows = [r for r in panel if r["ticker"] == t]
        labels = {r["period_label"] for r in rows}
        assert {"FY2021", "FY2022", "FY2023", "FY2024", "FY2025", "2026_TTM"} <= labels
        assert sum(1 for r in rows if r["is_latest_ttm"]) == 1

    for r in panel:
        assert r["filing_date"] >= r["report_date"]
        assert r["filing_date"] <= data["metadata"]["as_of_date"]
        lag = (date.fromisoformat(r["filing_date"]) - date.fromisoformat(r["report_date"])).days
        assert lag <= 150
        assert r["source_url"].startswith(("https://www.sec.gov/", "https://www1.hkexnews.hk/"))


def test_currency_consistency_ads_parity_and_accounting_identities() -> None:
    data = tpa.load_verified_snapshot(SNAPSHOT_PATH)
    for r in data["annual_panel"]:
        ny_usd = 100.0 * (r["dividends_usd_m"] + r["cancelled_buybacks_usd_m"] - r["sbc_usd_m"]) / r["market_cap_usd_m"]
        assert ny_usd == pytest.approx(r["true_net_shareholder_yield_pct"], abs=0.01)

        recalc_ny = r["dividend_yield_pct"] + r["cancelled_buyback_yield_pct"] - r["sbc_yield_pct"]
        assert recalc_ny == pytest.approx(r["true_net_shareholder_yield_pct"], abs=0.002)
        assert r["cancelled_buybacks_native_m"] <= r["gross_buybacks_native_m"] + 1e-6

        calc_sh = 100.0 * (r["ending_shares_m"] / r["prev_ending_shares_m"] - 1.0)
        assert calc_sh == pytest.approx(r["yoy_ending_share_change_pct"], abs=0.002)

    parity = data["metadata"]["ads_parity_check_2026_12_24"]
    assert abs(parity["BABA_diff_pct"]) < 1.5
    assert abs(parity["JD_diff_pct"]) < 1.5


def test_ranking_recomputation_and_hk_treasury_summary() -> None:
    data = tpa.load_verified_snapshot(SNAPSHOT_PATH)
    grp, ranked = tpa.build_ranking_and_group_summary(data["latest_ttm_comparison"])
    assert sorted(r["net_yield_rank"] for r in ranked) == list(range(1, 11))
    assert grp["HK_TOP5"]["mcw_true_net_yield_pct"] == pytest.approx(1.77, abs=0.02)
    assert grp["US_TOP5"]["mcw_true_net_yield_pct"] == pytest.approx(0.91, abs=0.02)
    assert grp["HK_TOP5"]["mcw_all_in_net_equity_flow_yield_pct"] < grp["US_TOP5"]["mcw_all_in_net_equity_flow_yield_pct"]

    by_t = {x["ticker"]: x for x in data["hk_treasury_audit"]}
    assert by_t["0700.HK"]["post_jun2024_peak_treasury_shares"] == 0
    assert by_t["3690.HK"]["post_jun2024_peak_treasury_shares"] == 115843100
    assert by_t["1810.HK"]["post_jun2024_peak_treasury_shares"] == 70413800


def test_cli_renders_verified_snapshot_cleanly() -> None:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = tpa.main([])
    assert rc == 0
    out = buf.getvalue()
    assert "US TOP-5 vs HK TOP-5" in out
    assert "Valuation & expectation hygiene ONLY" in out
    assert "9618.HK" in out and "AAPL" in out
