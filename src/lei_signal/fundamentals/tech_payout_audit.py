"""Quarterly US Nasdaq Top-5 vs HK Tech Top-5 Primary-Filing Net Shareholder Yield Valuation Tool (Top 9).

Strict Methodology Boundary:
  Valuation & expectation hygiene table ONLY (zero return-prediction alpha claims, NEVER a buy/sell switch).
  Loads the verified dated snapshot (`docs/research/data/tech_payout_table_2026-12-25.json`) by default,
  or rebuilds from local primary SEC EDGAR / HKEXnews filings via `--rebuild --raw-dir <path>`.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from lei_signal.fundamentals import tech_payout_builders as _builders
from lei_signal.fundamentals import tech_payout_hk as _hk
from lei_signal.fundamentals.tech_payout_builders import (  # noqa: F401
    AS_OF_DATE,
    DUCKDB_BIN,
    LATEST_PRICE_DATE,
    avg_fx,
    build_us5_records,
    get_price,
    load_fx_series,
    load_prices,
    lookup_fx,
    parse_all_hkex_ff301,
)
from lei_signal.fundamentals.tech_payout_hk import (  # noqa: F401
    build_hk5_records,
    verify_pdf_snippets,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
DEFAULT_SNAPSHOT_PATH = REPO_ROOT / "docs" / "research" / "data" / "tech_payout_table_2026-12-25.json"

# ---------------------------------------------------------------------------
# 5. Enrich All Records with Strictly Currency-Consistent Valuation Metrics
# ---------------------------------------------------------------------------


def enrich_record(rec: Dict[str, Any]) -> Dict[str, Any]:
    r = dict(rec)
    usd_cny = r["fx_usd_cny"]
    usd_hkd = r["fx_usd_hkd"]
    hkd_cny = usd_cny / usd_hkd

    # Market Cap in native reporting currency AND USD (100% currency consistent!)
    if r["reporting_ccy"] == "USD" and r["trading_ccy"] == "USD":
        mktcap_native_m = r["close_price_trading_ccy"] * r["ending_shares_m"]
        mktcap_usd_m = mktcap_native_m
        native_to_usd = 1.0
    elif r["reporting_ccy"] == "CNY" and r["trading_ccy"] == "HKD":
        mktcap_hkd_m = r["close_price_trading_ccy"] * r["ending_shares_m"]
        mktcap_native_m = mktcap_hkd_m * hkd_cny
        mktcap_usd_m = mktcap_hkd_m / usd_hkd
        native_to_usd = 1.0 / usd_cny
    else:
        raise ValueError(f"Unsupported currency pair: {r['reporting_ccy']}/{r['trading_ccy']}")

    r["market_cap_native_m"] = round(mktcap_native_m, 2)
    r["market_cap_usd_m"] = round(mktcap_usd_m, 2)

    # USD equivalents for cross-market aggregation & display
    for field in [
        "net_income", "dividends", "gross_buybacks", "cancelled_buybacks",
        "sbc", "rsu_tax_withholding", "external_equity_issuance",
        "cash_and_investments", "total_debt", "net_cash", "prev_net_cash",
    ]:
        r[f"{field}_usd_m"] = round(r[f"{field}_native_m"] * native_to_usd, 2)

    # Core Yields (computed in native currency -> invariant to USD conversion!)
    gross_bb_y = 100.0 * r["gross_buybacks_native_m"] / mktcap_native_m
    canc_bb_y = 100.0 * r["cancelled_buybacks_native_m"] / mktcap_native_m
    div_y = 100.0 * r["dividends_native_m"] / mktcap_native_m
    sbc_y = 100.0 * r["sbc_native_m"] / mktcap_native_m
    true_net_cash_m = r["dividends_native_m"] + r["cancelled_buybacks_native_m"] - r["sbc_native_m"]
    true_net_y = 100.0 * true_net_cash_m / mktcap_native_m
    all_in_net_m = true_net_cash_m - r["external_equity_issuance_native_m"]
    all_in_net_y = 100.0 * all_in_net_m / mktcap_native_m

    r["gross_buyback_yield_pct"] = round(gross_bb_y, 4)
    r["cancelled_buyback_yield_pct"] = round(canc_bb_y, 4)
    r["dividend_yield_pct"] = round(div_y, 4)
    r["sbc_yield_pct"] = round(sbc_y, 4)
    r["true_net_payout_native_m"] = round(true_net_cash_m, 2)
    r["true_net_payout_usd_m"] = round(true_net_cash_m * native_to_usd, 2)
    r["true_net_shareholder_yield_pct"] = round(true_net_y, 4)
    r["all_in_net_equity_flow_yield_pct"] = round(all_in_net_y, 4)

    # Share Count YoY Changes
    r["yoy_ending_share_change_pct"] = (
        round(100.0 * (r["ending_shares_m"] / r["prev_ending_shares_m"] - 1.0), 4)
        if r.get("prev_ending_shares_m")
        else None
    )
    r["yoy_diluted_share_change_pct"] = (
        round(100.0 * (r["diluted_shares_m"] / r["prev_diluted_shares_m"] - 1.0), 4)
        if r.get("prev_diluted_shares_m")
        else None
    )

    # Balance Sheet Net Cash & Debt-Funded Buyback Flag
    nc_chg_native = r["net_cash_native_m"] - r["prev_net_cash_native_m"]
    nc_chg_usd = nc_chg_native * native_to_usd
    r["net_cash_to_mktcap_pct"] = round(100.0 * r["net_cash_native_m"] / mktcap_native_m, 4)
    r["yoy_net_cash_change_native_m"] = round(nc_chg_native, 2)
    r["yoy_net_cash_change_usd_m"] = round(nc_chg_usd, 2)

    gross_cash_return = r["dividends_native_m"] + r["gross_buybacks_native_m"]
    flag = False
    reasons = []
    if gross_cash_return > 0:
        if r["net_cash_native_m"] < 0:
            flag = True
            reasons.append("NET_DEBT_POSITION")
        if nc_chg_native < 0 and abs(nc_chg_native) >= 0.50 * gross_cash_return:
            flag = True
            reasons.append("NET_CASH_DECLINE_GE_50PCT_OF_PAYOUT")
        if r["external_equity_issuance_native_m"] > gross_cash_return:
            flag = True
            reasons.append("EXTERNAL_EQUITY_ISSUANCE_EXCEEDS_PAYOUT")
    r["debt_funded_buyback_flag"] = flag
    r["debt_funded_reason"] = "+".join(reasons) if reasons else "NONE"

    # Valuation & Effective Cash Return per Unit of Valuation
    if r["net_income_native_m"] > 0:
        pe = mktcap_native_m / r["net_income_native_m"]
        ey = 100.0 / pe
        payout_conv = true_net_y / ey  # = true_net_payout / net_income
        eff_per_10x_pe = true_net_y * (10.0 / pe)
        r["headline_pe"] = round(pe, 2)
        r["earnings_yield_pct"] = round(ey, 4)
        r["net_payout_conversion_ratio"] = round(payout_conv, 4)
        r["effective_cash_return_per_10x_pe_pct"] = round(eff_per_10x_pe, 4)
    else:
        r["headline_pe"] = None
        r["earnings_yield_pct"] = round(100.0 * r["net_income_native_m"] / mktcap_native_m, 4)
        r["net_payout_conversion_ratio"] = None
        r["effective_cash_return_per_10x_pe_pct"] = None

    return r


# ---------------------------------------------------------------------------
# 6. Cross-Market Summary, Ranking Shift & HK Treasury Audit
# ---------------------------------------------------------------------------


def spearman_corr(xs: List[float], ys: List[float]) -> float:
    n = len(xs)
    assert n == len(ys) and n >= 2
    def ranks(vals):
        order = sorted(range(n), key=lambda i: vals[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
                j += 1
            avg_r = (i + j) / 2.0 + 1.0
            for k in range(i, j + 1):
                r[order[k]] = avg_r
            i = j + 1
        return r
    rx, ry = ranks(xs), ranks(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return round(num / den, 4) if den > 0 else 0.0


def build_ranking_and_group_summary(latest_rows: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    # Rank 1 = Cheapest by Headline PE (highest Earnings Yield, so negative-earnings Meituan ranks #10!)
    pe_sorted = sorted(latest_rows, key=lambda r: r["earnings_yield_pct"], reverse=True)
    pe_rank_map = {r["ticker"]: i + 1 for i, r in enumerate(pe_sorted)}

    # Rank 1 = Highest True Net Shareholder Cash Yield
    ny_sorted = sorted(latest_rows, key=lambda r: r["true_net_shareholder_yield_pct"], reverse=True)
    ny_rank_map = {r["ticker"]: i + 1 for i, r in enumerate(ny_sorted)}

    # Rank 1 = Highest All-In Net Equity Flow Yield (after external placements/issuance!)
    allin_sorted = sorted(latest_rows, key=lambda r: r["all_in_net_equity_flow_yield_pct"], reverse=True)
    allin_rank_map = {r["ticker"]: i + 1 for i, r in enumerate(allin_sorted)}

    ranked_rows = []
    for r in latest_rows:
        rr = dict(r)
        rr["pe_cheapest_rank"] = pe_rank_map[r["ticker"]]
        rr["net_yield_rank"] = ny_rank_map[r["ticker"]]
        rr["all_in_equity_flow_rank"] = allin_rank_map[r["ticker"]]
        # Positive shift = moves UP (looks MORE attractive) after stripping SBC & treasury vs headline PE
        rr["rank_shift_pe_to_net_yield"] = rr["pe_cheapest_rank"] - rr["net_yield_rank"]
        rr["rank_shift_pe_to_all_in"] = rr["pe_cheapest_rank"] - rr["all_in_equity_flow_rank"]
        ranked_rows.append(rr)

    ranked_rows.sort(key=lambda r: r["net_yield_rank"])

    def agg_group(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        tot_mc = sum(r["market_cap_usd_m"] for r in rows)
        tot_ni = sum(r["net_income_usd_m"] for r in rows)
        tot_div = sum(r["dividends_usd_m"] for r in rows)
        tot_gbb = sum(r["gross_buybacks_usd_m"] for r in rows)
        tot_cbb = sum(r["cancelled_buybacks_usd_m"] for r in rows)
        tot_sbc = sum(r["sbc_usd_m"] for r in rows)
        tot_ext = sum(r["external_equity_issuance_usd_m"] for r in rows)
        tot_nc = sum(r["net_cash_usd_m"] for r in rows)
        n = len(rows)
        pos_pe = [r["headline_pe"] for r in rows if r["headline_pe"] is not None]
        return {
            "count": n,
            "total_market_cap_usd_b": round(tot_mc / 1e3, 2),
            "agg_headline_pe": round(tot_mc / tot_ni, 2) if tot_ni > 0 else None,
            "ew_headline_pe_pos_only": round(sum(pos_pe) / len(pos_pe), 2) if pos_pe else None,
            "ew_earnings_yield_pct": round(sum(r["earnings_yield_pct"] for r in rows) / n, 3),
            "mcw_gross_buyback_yield_pct": round(100.0 * tot_gbb / tot_mc, 3),
            "mcw_cancelled_buyback_yield_pct": round(100.0 * tot_cbb / tot_mc, 3),
            "mcw_dividend_yield_pct": round(100.0 * tot_div / tot_mc, 3),
            "mcw_sbc_yield_pct": round(100.0 * tot_sbc / tot_mc, 3),
            "mcw_true_net_yield_pct": round(100.0 * (tot_div + tot_cbb - tot_sbc) / tot_mc, 3),
            "mcw_all_in_net_equity_flow_yield_pct": round(100.0 * (tot_div + tot_cbb - tot_sbc - tot_ext) / tot_mc, 3),
            "ew_gross_buyback_yield_pct": round(sum(r["gross_buyback_yield_pct"] for r in rows) / n, 3),
            "ew_cancelled_buyback_yield_pct": round(sum(r["cancelled_buyback_yield_pct"] for r in rows) / n, 3),
            "ew_dividend_yield_pct": round(sum(r["dividend_yield_pct"] for r in rows) / n, 3),
            "ew_sbc_yield_pct": round(sum(r["sbc_yield_pct"] for r in rows) / n, 3),
            "ew_true_net_yield_pct": round(sum(r["true_net_shareholder_yield_pct"] for r in rows) / n, 3),
            "ew_all_in_net_equity_flow_yield_pct": round(sum(r["all_in_net_equity_flow_yield_pct"] for r in rows) / n, 3),
            "ew_yoy_ending_share_change_pct": round(sum(r["yoy_ending_share_change_pct"] for r in rows) / n, 3),
            "mcw_net_cash_to_mktcap_pct": round(100.0 * tot_nc / tot_mc, 3),
            "ew_net_cash_to_mktcap_pct": round(sum(r["net_cash_to_mktcap_pct"] for r in rows) / n, 3),
            "debt_funded_flagged_count": sum(1 for r in rows if r["debt_funded_buyback_flag"]),
        }

    us_rows = [r for r in ranked_rows if r["market"] == "US"]
    hk_rows = [r for r in ranked_rows if r["market"] == "HK"]

    ey_vec = [r["earnings_yield_pct"] for r in ranked_rows]
    ny_vec = [r["true_net_shareholder_yield_pct"] for r in ranked_rows]
    allin_vec = [r["all_in_net_equity_flow_yield_pct"] for r in ranked_rows]

    group_summary = {
        "US_TOP5": agg_group(us_rows),
        "HK_TOP5": agg_group(hk_rows),
        "spread_hk_minus_us_mcw_net_yield_pp": round(
            agg_group(hk_rows)["mcw_true_net_yield_pct"] - agg_group(us_rows)["mcw_true_net_yield_pct"], 3
        ),
        "spread_hk_minus_us_ew_net_yield_pp": round(
            agg_group(hk_rows)["ew_true_net_yield_pct"] - agg_group(us_rows)["ew_true_net_yield_pct"], 3
        ),
        "spread_hk_minus_us_mcw_all_in_yield_pp": round(
            agg_group(hk_rows)["mcw_all_in_net_equity_flow_yield_pct"] - agg_group(us_rows)["mcw_all_in_net_equity_flow_yield_pct"], 3
        ),
        "spearman_earnings_yield_vs_true_net_yield": spearman_corr(ey_vec, ny_vec),
        "spearman_earnings_yield_vs_all_in_yield": spearman_corr(ey_vec, allin_vec),
        "mean_abs_rank_shift_pe_to_net_yield": round(sum(abs(r["rank_shift_pe_to_net_yield"]) for r in ranked_rows) / len(ranked_rows), 2),
        "max_abs_rank_shift_pe_to_net_yield": max(abs(r["rank_shift_pe_to_net_yield"]) for r in ranked_rows),
    }
    return group_summary, ranked_rows


def build_hk_treasury_summary(ff301_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Summarize post-June-2024 HKEX Treasury Share Reform behavior across all 5 HK Tech leaders."""
    summary = []
    meta_map = {
        "00700": ("0700.HK", "Tencent Holdings", "Primary Listed (FF301 monthly)", 0.0, "Zero HKEX treasury shares across all 30 post-June-2024 months; 100% of repurchased shares cancelled promptly. Separate Employee Share Award Scheme trust purchases ~RMB 4.7B/yr on market."),
        "09988": ("9988.HK", "Alibaba Group", "Dual Primary Listed since Aug 2024 (FF301 monthly + 20-F)", 534.36, "Zero HKEX-registered treasury shares, BUT US-GAAP Balance Sheet carries RMB 36.13B (~534.4M shares = 2.69% of FF301 issued) as Treasury Shares/ESOP-ADS trust gap (FF301 19,902.0M vs BS 19,367.6M as of Sep-26). Aug 2026 HK$80B 710M-share placement reversed prior share shrinkage."),
        "03690": ("3690.HK", "Meituan", "Primary Listed WVR (FF301 monthly)", 0.0, "Actively used post-June-2024 HKEX treasury-share regime in Jun-Aug 2024 (peaking at 115.84M Class B treasury shares = 1.86% of issued) before cancelling all by Dec-24. In 2026, 2.92M shares repurchased Jun 29-30 stayed uncancelled ('pending cancellation') through Oct-26 while ESOP issuance expanded share count +2.14% since Dec-24."),
        "01810": ("1810.HK", "Xiaomi Corporation", "Primary Listed WVR (FF301 monthly)", 0.0, "Used post-June-2024 HKEX treasury-share regime in Jun-Jul 2024 (peaking at 70.41M Class B treasury shares = 0.28% of issued) before cancelling all by Dec-24. Mar-2025 800M-share placement expanded shares +3.78% in 2025; 2026 cancelled 536.0M shares (with proportional WVR Class A->B conversion) with 0 treasury overhang."),
    }
    for code, (ticker, name, reg_status, bs_gap_m, commentary) in meta_map.items():
        sub = [r for r in ff301_rows if r["hkex_code"] == code]
        post = [r for r in sub if r["period_ym"] >= "2024-06"]
        peak_tr = max(post, key=lambda r: r["treasury_shares"])
        latest = sorted(sub, key=lambda r: r["period_ym"])[-1]
        dec23 = next((r for r in sub if r["period_ym"] == "2023-12"), None)
        dec24 = next((r for r in sub if r["period_ym"] == "2024-12"), None)
        dec25 = next((r for r in sub if r["period_ym"] == "2025-12"), None)
        months_nonzero = [r["period_ym"] for r in post if r["treasury_shares"] > 0]
        summary.append({
            "ticker": ticker,
            "company_name": name,
            "hkex_listing_regime": reg_status,
            "ff301_returns_audited": len(sub),
            "post_jun2024_returns_audited": len(post),
            "post_jun2024_peak_treasury_shares": peak_tr["treasury_shares"],
            "post_jun2024_peak_treasury_month": peak_tr["period_ym"] if peak_tr["treasury_shares"] > 0 else "NONE",
            "post_jun2024_months_with_treasury": len(months_nonzero),
            "latest_ff301_period": latest["period_ym"],
            "latest_ff301_filing_date": latest["filing_date"],
            "latest_issued_excl_treasury_m": round(latest["issued_excl_treasury"] / 1e6, 3),
            "latest_hkex_treasury_shares_m": round(latest["treasury_shares"] / 1e6, 3),
            "us_gaap_bs_treasury_trust_gap_m": bs_gap_m,
            "cum_share_chg_dec2023_to_latest_pct": round(100.0 * (latest["issued_excl_treasury"] / dec23["issued_excl_treasury"] - 1.0), 3) if dec23 else None,
            "cum_share_chg_dec2024_to_latest_pct": round(100.0 * (latest["issued_excl_treasury"] / dec24["issued_excl_treasury"] - 1.0), 3) if dec24 else None,
            "ytd_share_chg_dec2025_to_latest_pct": round(100.0 * (latest["issued_excl_treasury"] / dec25["issued_excl_treasury"] - 1.0), 3) if dec25 else None,
            "commentary": commentary,
        })

    # Add 9618.HK (JD.com — Secondary Listed under Rule 19C, exempt from FF301, audited via 20-F & HKEX BS/Cancellation Updates)
    summary.append({
        "ticker": "9618.HK",
        "company_name": "JD.com, Inc.",
        "hkex_listing_regime": "Secondary Listed WVR (Rule 19C exempt from FF301; audited via SEC 20-F + HKEX BS & Cancellation Updates)",
        "ff301_returns_audited": 0,
        "post_jun2024_returns_audited": 0,
        "post_jun2024_peak_treasury_shares": 284120516,  # Dec 31, 2024 BS: 3,187.55M issued - 2,903.43M outstanding = 284.12M (8.91%)!
        "post_jun2024_peak_treasury_month": "2024-12 (20-F BS)",
        "post_jun2024_months_with_treasury": 0,
        "latest_ff301_period": "2026-09 (Q3 BS)",
        "latest_ff301_filing_date": "2026-11-17",
        "latest_issued_excl_treasury_m": 2691.0,
        "latest_hkex_treasury_shares_m": 0.0,
        "us_gaap_bs_treasury_trust_gap_m": 65.0,  # Sep 30, 2026 Q3 BS: 2,756M issued vs 2,691M outstanding = 65M (2.36%)
        "cum_share_chg_dec2023_to_latest_pct": round(100.0 * (2691.0 / (2820.98 + 316.69) - 1.0), 3),
        "cum_share_chg_dec2024_to_latest_pct": round(100.0 * (2691.0 / (2587.30 + 316.14) - 1.0), 3),
        "ytd_share_chg_dec2025_to_latest_pct": round(100.0 * (2691.0 / (2426.35 + 315.50) - 1.0), 3),
        "commentary": "Secondary-listed under HKEX Rule 19C (no monthly FF301); primary reconciliation from SEC 20-F + HKEX Q3 BS + Jan 8, 2026 Voluntary Cancellation Update confirms all 183.2M shares ($3.0B) bought in 2025 were cancelled, cutting BS treasury overhang from 284.1M (8.91% at Dec-24) to 65.0M (2.36% at Sep-26) and delivering -14.24% real share contraction since Dec-23.",
    })
    return summary


# ---------------------------------------------------------------------------
# 7. Write JSON + Build DuckDB Database
# ---------------------------------------------------------------------------


def write_duckdb(
    db_path: pathlib.Path,
    panel: List[Dict[str, Any]],
    latest_ranked: List[Dict[str, Any]],
    ff301_rows: List[Dict[str, Any]],
    hk_treasury_summary: List[Dict[str, Any]],
    fx_series: Dict[str, List[Tuple[str, float]]],
) -> None:
    """Materialize tech_payout.duckdb with clean relational tables and SQL views via DuckDB CLI."""
    tmp_dir = BASE_DIR / "_duckdb_stage"
    tmp_dir.mkdir(exist_ok=True)

    def dump_ndjson(name: str, rows: List[Dict[str, Any]]) -> pathlib.Path:
        p = tmp_dir / f"{name}.json"
        p.write_text(json.dumps(rows, ensure_ascii=False))
        return p

    p_panel = dump_ndjson("payout_panel", panel)
    p_latest = dump_ndjson("latest_ttm_summary", latest_ranked)
    p_ff301 = dump_ndjson("hkex_ff301_monthly", ff301_rows)
    p_hk_tr = dump_ndjson("hk_treasury_summary", hk_treasury_summary)

    # Combine FX daily table
    fx_map: Dict[str, Dict[str, Any]] = {}
    for d, v in fx_series["DEXCHUS"]:
        fx_map.setdefault(d, {"fx_date": d})["usd_cny"] = v
    for d, v in fx_series["DEXHKUS"]:
        fx_map.setdefault(d, {"fx_date": d})["usd_hkd"] = v
    fx_rows = []
    for d in sorted(fx_map):
        row = fx_map[d]
        if "usd_cny" in row and "usd_hkd" in row:
            row["hkd_cny"] = round(row["usd_cny"] / row["usd_hkd"], 6)
            fx_rows.append(row)
    p_fx = dump_ndjson("fx_rates", fx_rows)

    if db_path.exists():
        db_path.unlink()

    sql = f"""
    CREATE TABLE payout_panel AS SELECT * FROM read_json_auto('{p_panel}');
    CREATE TABLE latest_ttm_summary AS SELECT * FROM read_json_auto('{p_latest}');
    CREATE TABLE hkex_ff301_monthly AS SELECT * FROM read_json_auto('{p_ff301}');
    CREATE TABLE hk_treasury_summary AS SELECT * FROM read_json_auto('{p_hk_tr}');
    CREATE TABLE fx_rates AS SELECT * FROM read_json_auto('{p_fx}');

    CREATE VIEW v_us_vs_hk_ttm AS
    SELECT
        market,
        CAST(COUNT(*) AS INTEGER) AS n_issuers,
        ROUND(SUM(market_cap_usd_m) / 1000.0, 1) AS total_mktcap_usd_b,
        ROUND(SUM(market_cap_usd_m) / NULLIF(SUM(net_income_usd_m), 0), 2) AS agg_pe,
        ROUND(100.0 * SUM(gross_buybacks_usd_m) / SUM(market_cap_usd_m), 2) AS mcw_gross_bb_pct,
        ROUND(100.0 * SUM(dividends_usd_m) / SUM(market_cap_usd_m), 2) AS mcw_div_pct,
        ROUND(100.0 * SUM(sbc_usd_m) / SUM(market_cap_usd_m), 2) AS mcw_sbc_pct,
        ROUND(100.0 * SUM(dividends_usd_m + cancelled_buybacks_usd_m - sbc_usd_m) / SUM(market_cap_usd_m), 2) AS mcw_true_net_yield_pct,
        ROUND(AVG(true_net_shareholder_yield_pct), 2) AS ew_true_net_yield_pct,
        ROUND(100.0 * SUM(dividends_usd_m + cancelled_buybacks_usd_m - sbc_usd_m - external_equity_issuance_usd_m) / SUM(market_cap_usd_m), 2) AS mcw_all_in_yield_pct,
        ROUND(AVG(yoy_ending_share_change_pct), 2) AS ew_yoy_share_chg_pct,
        ROUND(100.0 * SUM(net_cash_usd_m) / SUM(market_cap_usd_m), 2) AS mcw_net_cash_pct,
        CAST(SUM(CASE WHEN debt_funded_buyback_flag THEN 1 ELSE 0 END) AS INTEGER) AS flagged_debt_funded
    FROM latest_ttm_summary
    GROUP BY market
    ORDER BY market DESC;

    CREATE VIEW v_ranking_shift AS
    SELECT
        CAST(net_yield_rank AS INTEGER) AS net_yield_rank,
        CAST(pe_cheapest_rank AS INTEGER) AS pe_cheapest_rank,
        CAST(rank_shift_pe_to_net_yield AS INTEGER) AS rank_shift,
        ticker,
        market,
        ROUND(market_cap_usd_m / 1000.0, 1) AS mktcap_usd_b,
        headline_pe,
        ROUND(gross_buyback_yield_pct, 2) AS gross_bb_pct,
        ROUND(dividend_yield_pct, 2) AS div_pct,
        ROUND(sbc_yield_pct, 2) AS sbc_pct,
        ROUND(true_net_shareholder_yield_pct, 2) AS true_net_yield_pct,
        ROUND(all_in_net_equity_flow_yield_pct, 2) AS all_in_yield_pct,
        ROUND(yoy_ending_share_change_pct, 2) AS yoy_sh_chg_pct,
        ROUND(net_cash_to_mktcap_pct, 2) AS net_cash_pct,
        debt_funded_buyback_flag,
        debt_funded_reason
    FROM latest_ttm_summary
    ORDER BY net_yield_rank;
    """
    proc = subprocess.run(
        [DUCKDB_BIN, "-dark-mode", "-batch", str(db_path)],
        input=sql,
        text=True,
        capture_output=True,
        check=True,
    )
    # Clean staging files
    for f in tmp_dir.glob("*.json"):
        f.unlink()
    tmp_dir.rmdir()



def load_verified_snapshot(path: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    """Load the verified primary-filing US/HK Tech net payout snapshot JSON."""
    target = pathlib.Path(path) if path is not None else DEFAULT_SNAPSHOT_PATH
    if not target.is_file():
        raise FileNotFoundError(f"Verified tech payout snapshot not found: {target}")
    data = json.loads(target.read_text(encoding="utf-8"))
    meta = data.get("metadata") or {}
    if not meta.get("valuation_hygiene_only") or meta.get("return_prediction_alpha_claim") or meta.get("short_term_timing_switch"):
        raise ValueError("Snapshot violates strict valuation-hygiene-only boundary")
    return data


def print_audit_table(payload: Dict[str, Any]) -> None:
    meta = payload["metadata"]
    latest_ranked = payload["latest_ttm_comparison"]
    group_summary = payload["group_summary"]
    print("=" * 115)
    print(f"US TOP-5 vs HK TOP-5 PRIMARY-FILING NET SHAREHOLDER YIELD AUDIT (AS OF {meta['as_of_date']} | PRICES {meta['latest_price_date']})")
    print("BOUNDARY: Valuation & expectation hygiene ONLY — zero return-prediction alpha claim, NOT a timing switch.")
    print("=" * 115)
    hdr = f"{'RkNY':>4} {'RkPE':>4} {'Shft':>4} {'Ticker':8} {'Mkt':3} {'MktCap$B':>8} {'PE':>6} {'GrBB%':>6} {'Div%':>5} {'SBC%':>5} {'NetY%':>6} {'AllIn%':>7} {'ShChg%':>7} {'NetC%':>6} {'Flag':5} {'Filed':10}"
    print(hdr)
    print("-" * len(hdr))
    for r in latest_ranked:
        pe_s = f"{r['headline_pe']:.1f}x" if r["headline_pe"] is not None else "N/M"
        print(
            f"{r['net_yield_rank']:4d} {r['pe_cheapest_rank']:4d} {r['rank_shift_pe_to_net_yield']:+4d} "
            f"{r['ticker']:8s} {r['market']:3s} {r['market_cap_usd_m']/1e3:8.1f} {pe_s:>6s} "
            f"{r['gross_buyback_yield_pct']:6.2f} {r['dividend_yield_pct']:5.2f} {r['sbc_yield_pct']:5.2f} "
            f"{r['true_net_shareholder_yield_pct']:+6.2f} {r['all_in_net_equity_flow_yield_pct']:+7.2f} "
            f"{r['yoy_ending_share_change_pct']:+7.2f} {r['net_cash_to_mktcap_pct']:+6.1f} "
            f"{'YES' if r['debt_funded_buyback_flag'] else 'no':5s} {r['filing_date']:10s}"
        )
    print("-" * len(hdr))
    for gname in ("US_TOP5", "HK_TOP5"):
        g = group_summary[gname]
        sh_chg = g.get("ew_yoy_share_chg_pct", g.get("ew_yoy_ending_share_change_pct", 0.0))
        print(
            f"  {gname:8s}: MktCap=${g['total_market_cap_usd_b']:,.1f}B | AggPE={g['agg_headline_pe']}x | "
            f"MCW NetY={g['mcw_true_net_yield_pct']:+.2f}% (AllIn={g['mcw_all_in_net_equity_flow_yield_pct']:+.2f}%) | "
            f"EW NetY={g['ew_true_net_yield_pct']:+.2f}% (AllIn={g['ew_all_in_net_equity_flow_yield_pct']:+.2f}%) | "
            f"EW ShChg={sh_chg:+.2f}% | MCW NetCash={g['mcw_net_cash_to_mktcap_pct']:+.1f}% | Flagged={g['debt_funded_flagged_count']}/5"
        )
    print(
        f"  Spearman(EarningsYield vs TrueNetYield) = {group_summary['spearman_earnings_yield_vs_true_net_yield']:+.4f} | "
        f"Mean |Rank Shift| = {group_summary['mean_abs_rank_shift_pe_to_net_yield']:.2f} | "
        f"Max |Rank Shift| = {group_summary['max_abs_rank_shift_pe_to_net_yield']}"
    )


def rebuild_from_raw(raw_dir: pathlib.Path, out_dir: pathlib.Path) -> Dict[str, Any]:
    """Rebuild JSON + DuckDB from cached SEC EDGAR / HKEXnews primary filings under raw_dir."""
    _builders.RAW_DIR = raw_dir
    _builders.SEC_DIR = raw_dir / "sec"
    _builders.FF301_DIR = raw_dir / "hkex_ff301"
    _builders.HKREP_DIR = raw_dir / "hkex_reports"
    _builders.FX_DIR = raw_dir / "fx"
    _builders.PRICE_DIR = raw_dir / "prices"
    _hk.HKREP_DIR = raw_dir / "hkex_reports"

    pdf_checks = verify_pdf_snippets()
    fx_series = load_fx_series()
    yahoo_fy, westock_bfq = load_prices()
    ff301_rows = parse_all_hkex_ff301()
    us_raw = build_us5_records(fx_series, yahoo_fy, westock_bfq)
    hk_raw = build_hk5_records(ff301_rows, fx_series, yahoo_fy, westock_bfq)
    panel = [enrich_record(r) for r in (us_raw + hk_raw)]
    latest_rows = [r for r in panel if r["is_latest_ttm"]]
    group_summary, latest_ranked = build_ranking_and_group_summary(latest_rows)
    hk_treasury_summary = build_hk_treasury_summary(ff301_rows)
    fx_latest = lookup_fx(fx_series, LATEST_PRICE_DATE)
    baba_hk = next(r for r in latest_ranked if r["ticker"] == "9988.HK")
    jd_hk = next(r for r in latest_ranked if r["ticker"] == "9618.HK")
    baba_ads_implied = baba_hk["close_price_trading_ccy"] * 8.0 / fx_latest["usd_hkd"]
    baba_ads_actual = westock_bfq["usBABA"][LATEST_PRICE_DATE]
    jd_ads_implied = jd_hk["close_price_trading_ccy"] * 2.0 / fx_latest["usd_hkd"]
    jd_ads_actual = westock_bfq["usJD"][LATEST_PRICE_DATE]

    base_meta = load_verified_snapshot()["counterexamples"] if DEFAULT_SNAPSHOT_PATH.is_file() else []
    payload = {
        "metadata": {
            "title": "US Nasdaq Top-5 vs HK Tech Top-5 Primary-Source Net Shareholder Yield Valuation Audit (2021-2026)",
            "as_of_date": AS_OF_DATE,
            "latest_price_date": LATEST_PRICE_DATE,
            "valuation_hygiene_only": True,
            "return_prediction_alpha_claim": False,
            "short_term_timing_switch": False,
            "methodology_boundary": (
                "Strictly a 3-5Y primary-source valuation & expectation hygiene table comparing US Nasdaq Top-5 vs HK Tech Top-5. "
                "Zero return-prediction alpha claims (~5-year HK buyback history has zero statistical predictive power) and NOT a buy/sell switch."
            ),
            "fx_latest": fx_latest,
            "ads_parity_check_2026_12_24": {
                "BABA_implied_from_9988HK_usd": round(baba_ads_implied, 2),
                "BABA_actual_nyse_usd": baba_ads_actual,
                "BABA_diff_pct": round(100.0 * (baba_ads_implied / baba_ads_actual - 1.0), 3),
                "JD_implied_from_9618HK_usd": round(jd_ads_implied, 2),
                "JD_actual_nasdaq_usd": jd_ads_actual,
                "JD_diff_pct": round(100.0 * (jd_ads_implied / jd_ads_actual - 1.0), 3),
            },
            "primary_pdf_checks_passed": len(pdf_checks),
            "hkex_ff301_returns_parsed": len(ff301_rows),
            "total_panel_rows": len(panel),
        },
        "group_summary": group_summary,
        "latest_ttm_comparison": latest_ranked,
        "hk_treasury_audit": hk_treasury_summary,
        "counterexamples": base_meta,
        "annual_panel": panel,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "tech_payout_table.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    write_duckdb(out_dir / "tech_payout.duckdb", panel, latest_ranked, ff301_rows, hk_treasury_summary, fx_series)
    return payload


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="US Nasdaq Top-5 vs HK Tech Top-5 Primary-Filing Net Shareholder Yield Valuation Hygiene Audit (zero timing claims)."
    )
    ap.add_argument("--snapshot", type=pathlib.Path, default=DEFAULT_SNAPSHOT_PATH, help="Verified JSON snapshot path")
    ap.add_argument("--json", action="store_true", help="Output structured JSON instead of formatted table")
    ap.add_argument("--rebuild", action="store_true", help="Rebuild from raw SEC/HKEX filings cache")
    ap.add_argument("--raw-dir", type=pathlib.Path, default=None, help="Raw filings cache directory (required with --rebuild)")
    ap.add_argument("--out-dir", type=pathlib.Path, default=None, help="Output directory for --rebuild")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.rebuild:
        if not args.raw_dir or not args.out_dir:
            raise SystemExit("--rebuild requires both --raw-dir and --out-dir")
        payload = rebuild_from_raw(args.raw_dir, args.out_dir)
    else:
        payload = load_verified_snapshot(args.snapshot)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print_audit_table(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
