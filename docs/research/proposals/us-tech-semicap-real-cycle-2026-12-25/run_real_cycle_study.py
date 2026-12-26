#!/usr/bin/env python3
"""4-Pillar Path-A Divergent Empirical Study (v1.3 Governance):
From 'Cheap Talk' to 'Revealed Corporate Actions, Physical Cycle & Credit/Real-Rate Brakes'.

Strictly zero-lookahead, pre-registered rules (zero parameter search):
- Pillar 1 (Micro SEC XBRL, 16 Semicap Leaders, 2012-2025):
    P1a: Marathon CapEx Acceleration (TTM CapEx YoY > 25% & expanding top-20%)
    P1b: Lev-Thiagarajan Inventory-Revenue Scissors + Margin Compression (>50% cohort)
- Pillar 2 (Downstream 6 Cloud Hyperscalers SEC XBRL, 2012-2025):
    P2a: Cloud CapEx YoY 2Q Deceleration <= -10pp
    P2b: Cloud CapEx / Operating Cash Flow expanding top-20%
- Pillar 3 (Official FRED Physical Electronics/Semi Macro, 2004-2025, strict +1M/+2M lag):
    P3a: Census A34SIS (Computers & Electronics Inv/Shipments) > SMA12 & YoY > 0
    P3b: Census A34SNO New Orders YoY < 0 & Fed IPG3344S Semi IP YoY < SMA12
- Pillar 4 (Official FRED Credit, Financial Conditions & Real-Rate Brakes, 2004-2025):
    P4a: Moody's BAA10Y Credit Spread > SMA252+1σ or 63d jump > +0.50% (weekly, +1d lag)
    P4b: Chicago Fed NFCI > 0.0 or 13w tightening > +0.25 (weekly, +7d lag)
    P4c: 10Y TIPS Real Yield DFII10 126d jump > +0.75% (month-end, +1d lag)

Mandatory v1.3 Path-A Controls:
- Constant-exposure de-leveraged cash-drag benchmark (w_const = strategy avg_weight)
- Circular Block Bootstrap (B=2000, block=21d) for ΔSharpe vs B&H and vs ConstExp
- Multi-cost (0/1/10/20 bps) & cash-rate (0.0% / 1.5%) sensitivity
- Chronological IS/OOS splits + cross-asset generalization (SOXX, SMH, XLK, QQQ, SPY)
- Distinct independent brake episode counting + shock forensics (2008, 2018Q4, Mar 2020, 2022, 2023-25 AI).
"""
from __future__ import annotations

import json
import math
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT / "src"))
from lei_signal.timing_backtest.engine import simulate  # noqa: E402

CACHE_DIR = Path.home() / ".lei_signal_lab/cache/us_tech_semicap_real_cycle"
XBRL_DIR = CACHE_DIR / "sec_xbrl"
FRED_DIR = CACHE_DIR / "fred"
RAW_OUT_DIR = REPO_ROOT / "docs/experiments/raw/us-tech-semicap-real-cycle-2026-12-25"

HYPERSCALERS: tuple[str, ...] = ("AAPL", "MSFT", "AMZN", "GOOGL", "META", "ORCL")
SEMICAP_16: tuple[str, ...] = (
    "NVDA", "AVGO", "TSM", "ASML", "AMD", "QCOM", "TXN", "INTC",
    "MU", "AMAT", "LRCX", "KLAC", "ADI", "MCHP", "ON", "MRVL",
)
ETFS: tuple[str, ...] = ("SOXX", "SMH", "XLK", "QQQ", "SPY")


# =============================================================================
# 1. CLEAN, BUG-FREE POINT-IN-TIME SEC XBRL EXTRACTION (FIXING NVDA & Q4 BUGS)
# =============================================================================

CAPEX_TAGS: tuple[str, ...] = (
    "PaymentsToAcquirePropertyPlantAndEquipment",
    "PaymentsToAcquireProductiveAssets",
    "PurchaseOfPropertyPlantAndEquipment",
    "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
)
REV_TAGS: tuple[str, ...] = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
    "Revenue",
)
GP_TAGS: tuple[str, ...] = ("GrossProfit",)
COGS_TAGS: tuple[str, ...] = (
    "CostOfGoodsAndServicesSold",
    "CostOfRevenue",
    "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization",
    "CostOfSales",
)
INV_TAGS: tuple[str, ...] = ("InventoryNet", "Inventories")
OCF_TAGS: tuple[str, ...] = (
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    "CashFlowsFromUsedInOperatingActivities",
)


def _extract_xbrl_facts(facts_root: dict[str, Any], tags: tuple[str, ...], is_instant: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ns in ("us-gaap", "ifrs-full"):
        ns_d = facts_root.get(ns, {})
        for tag_rank, tag in enumerate(tags):
            if tag not in ns_d:
                continue
            units = ns_d[tag].get("units", {})
            chosen_u = "USD" if "USD" in units else (next(iter(units.keys())) if units else None)
            if not chosen_u:
                continue
            for rec in units[chosen_u]:
                form = str(rec.get("form") or "")
                if form not in ("10-K", "10-Q", "20-F", "6-K"):
                    continue
                filed = str(rec.get("filed") or "")
                end = str(rec.get("end") or "")
                val = rec.get("val")
                if not filed or not end or val is None:
                    continue
                if is_instant:
                    out.append({"filed": filed, "end": end, "days": 0, "val": float(val), "rank": tag_rank, "unit": chosen_u})
                else:
                    start = str(rec.get("start") or "")
                    if not start:
                        continue
                    dur = (date.fromisoformat(end) - date.fromisoformat(start)).days
                    out.append({"filed": filed, "start": start, "end": end, "days": dur, "val": float(val), "rank": tag_rank, "unit": chosen_u})
    return out


def _derive_pit_ttm_flow(facts: list[dict[str, Any]], abs_value: bool = False) -> dict[str, tuple[str, float]]:
    """Compute strictly first-reported point-in-time TTM flow keyed by period_end -> (filed, ttm_val).

    Fixes Round-1 bug: derives Q2/Q3 AND Q4 (= Annual 12m - YTD 9m) strictly from filings known <= filed,
    AND uses annual 12m directly as exact TTM on annual filing dates. Zero restatement lookahead.
    """
    if not facts:
        return {}
    # Deduplicate per (start, end, unit): keep earliest filed (tie-break by tag priority rank)
    dedup: dict[tuple[str, str], tuple[str, int, float, int]] = {}
    for r in facts:
        key = (r["start"], r["end"])
        val = abs(r["val"]) if abs_value else r["val"]
        cur = dedup.get(key)
        cand = (r["filed"], r["rank"], val, r["days"])
        if cur is None or (cand[0], cand[1]) < (cur[0], cur[1]):
            dedup[key] = cand

    q_flows: dict[str, tuple[str, float]] = {}  # end -> (filed, q_val)
    ytd_map: dict[tuple[str, str], tuple[str, float, int]] = {}  # (start, end) -> (filed, val, days)
    annual_ttm: dict[str, tuple[str, float]] = {}  # end -> (filed, annual_val)

    for (start, end), (filed, _rank, val, d) in sorted(dedup.items(), key=lambda x: x[1][0]):
        if 75 <= d <= 108:
            if end not in q_flows or filed < q_flows[end][0]:
                q_flows[end] = (filed, val)
        if 160 <= d <= 390:
            ytd_map[(start, end)] = (filed, val, d)
        if 330 <= d <= 390:
            if end not in annual_ttm or filed < annual_ttm[end][0]:
                annual_ttm[end] = (filed, val)

    # Derive missing quarters (Q2=6m-3m, Q3=9m-6m, Q4=12m-9m) strictly causally
    all_periods = dict(ytd_map)
    for (start, end), (filed, _rank, val, d) in dedup.items():
        if 75 <= d <= 108:
            all_periods[(start, end)] = (filed, val, d)

    for (start, end), (filed, val, d) in sorted(ytd_map.items(), key=lambda x: x[1][0]):
        if end in q_flows:
            continue
        prev_cands = [
            (p_end, p_filed, p_val, p_d)
            for (p_s, p_end), (p_filed, p_val, p_d) in all_periods.items()
            if p_s == start and p_end < end and p_filed <= filed and 65 <= (d - p_d) <= 120
        ]
        if prev_cands:
            prev_cands.sort(key=lambda x: x[0], reverse=True)
            _, _, p_val, _ = prev_cands[0]
            q_val = val - p_val
            if abs_value:
                q_val = max(0.0, q_val)
            q_flows[end] = (filed, q_val)

    # Build TTM by summing 4 consecutive quarters (span 240..395d)
    q_list = sorted([(end, f, v) for end, (f, v) in q_flows.items()], key=lambda x: x[0])
    ttm_by_end: dict[str, tuple[str, float]] = dict(annual_ttm)
    for i in range(3, len(q_list)):
        win = q_list[i - 3 : i + 1]
        span = (date.fromisoformat(win[-1][0]) - date.fromisoformat(win[0][0])).days
        if 240 <= span <= 400:
            end_dt = win[-1][0]
            filed_dt = max(w[1] for w in win)
            ttm_val = sum(w[2] for w in win)
            if end_dt not in ttm_by_end or filed_dt < ttm_by_end[end_dt][0]:
                ttm_by_end[end_dt] = (filed_dt, ttm_val)
    return ttm_by_end


def build_clean_xbrl_panel(tickers: tuple[str, ...], trading_days: pd.DatetimeIndex) -> pd.DataFrame:
    """Build clean, bug-free point-in-time quarterly XBRL panel (CapEx, Rev, GM, Inv, OCF + YoY rates)."""
    rows: list[dict[str, Any]] = []
    for ticker in tickers:
        capex_f, rev_f, gp_f, cogs_f, inv_f, ocf_f = [], [], [], [], [], []
        for fp in sorted(XBRL_DIR.glob(f"{ticker}_*_facts.json")):
            facts = json.loads(fp.read_text(encoding="utf-8")).get("facts", {})
            capex_f.extend(_extract_xbrl_facts(facts, CAPEX_TAGS, is_instant=False))
            rev_f.extend(_extract_xbrl_facts(facts, REV_TAGS, is_instant=False))
            gp_f.extend(_extract_xbrl_facts(facts, GP_TAGS, is_instant=False))
            cogs_f.extend(_extract_xbrl_facts(facts, COGS_TAGS, is_instant=False))
            inv_f.extend(_extract_xbrl_facts(facts, INV_TAGS, is_instant=True))
            ocf_f.extend(_extract_xbrl_facts(facts, OCF_TAGS, is_instant=False))

        capex_ttm = _derive_pit_ttm_flow(capex_f, abs_value=True)
        rev_ttm = _derive_pit_ttm_flow(rev_f, abs_value=False)
        gp_ttm = _derive_pit_ttm_flow(gp_f, abs_value=False)
        cogs_ttm = _derive_pit_ttm_flow(cogs_f, abs_value=False)
        ocf_ttm = _derive_pit_ttm_flow(ocf_f, abs_value=False)

        inv_by_end: dict[str, tuple[str, float]] = {}
        for r in sorted(inv_f, key=lambda x: (x["filed"], x["rank"])):
            if r["end"] not in inv_by_end:
                inv_by_end[r["end"]] = (r["filed"], r["val"])

        all_ends = sorted(set(rev_ttm.keys()) | set(capex_ttm.keys()))
        firm_rows: list[dict[str, Any]] = []
        for end_dt in all_ends:
            if end_dt not in rev_ttm:
                continue
            f_r, r_val = rev_ttm[end_dt]
            if r_val <= 0:
                continue
            filed_list = [f_r]
            c_val = np.nan
            if end_dt in capex_ttm:
                f_c, c_val = capex_ttm[end_dt]
                filed_list.append(f_c)
            gm_val = np.nan
            if end_dt in gp_ttm:
                f_g, g_val = gp_ttm[end_dt]
                filed_list.append(f_g)
                gm_val = g_val / r_val
            elif end_dt in cogs_ttm:
                f_co, co_val = cogs_ttm[end_dt]
                filed_list.append(f_co)
                gm_val = (r_val - co_val) / r_val
            i_val = np.nan
            if end_dt in inv_by_end:
                f_i, i_val = inv_by_end[end_dt]
                filed_list.append(f_i)
            o_val = np.nan
            if end_dt in ocf_ttm:
                f_o, o_val = ocf_ttm[end_dt]
                filed_list.append(f_o)

            filed_dt = max(filed_list)
            # Effective close date = strictly next US trading day after official SEC `filed` date
            pos = trading_days.searchsorted(pd.Timestamp(filed_dt), side="right")
            eff = trading_days[min(pos, len(trading_days) - 1)]
            firm_rows.append({
                "ticker": ticker,
                "period_end": end_dt,
                "filed_date": filed_dt,
                "effective_close_date": eff,
                "rev_ttm": r_val,
                "capex_ttm": c_val,
                "gross_margin_ttm": gm_val,
                "inventory": i_val,
                "ocf_ttm": o_val,
            })

        # Deduplicate comparative historical rows filed on the same day (keep latest period_end per filed_date)
        by_filed: dict[str, dict[str, Any]] = {}
        for fr in sorted(firm_rows, key=lambda x: (x["filed_date"], x["period_end"])):
            by_filed[fr["filed_date"]] = fr
        dedup_firm = sorted(by_filed.values(), key=lambda x: x["period_end"])

        # Compute strictly causal YoY growth rates (requiring prior period 320..410d earlier & filed <= cur filed)
        for k, cur in enumerate(dedup_firm):
            cur_end = date.fromisoformat(cur["period_end"])
            cur_filed = cur["filed_date"]
            prevs = [
                p for p in dedup_firm[:k]
                if p["filed_date"] <= cur_filed
                and 320 <= (cur_end - date.fromisoformat(p["period_end"])).days <= 410
            ]
            if prevs:
                prev = prevs[-1]
                cur["rev_yoy"] = (cur["rev_ttm"] / prev["rev_ttm"] - 1.0) if prev["rev_ttm"] > 0 else np.nan
                cur["capex_yoy"] = (
                    float(np.clip(cur["capex_ttm"] / prev["capex_ttm"] - 1.0, -0.95, 3.0))
                    if (pd.notna(cur["capex_ttm"]) and pd.notna(prev["capex_ttm"]) and prev["capex_ttm"] > 0)
                    else np.nan
                )
                cur["inv_yoy"] = (
                    float(np.clip(cur["inventory"] / prev["inventory"] - 1.0, -0.95, 3.0))
                    if (pd.notna(cur["inventory"]) and pd.notna(prev["inventory"]) and prev["inventory"] > 0)
                    else np.nan
                )
                cur["gm_yoy_diff"] = (
                    float(cur["gross_margin_ttm"] - prev["gross_margin_ttm"])
                    if (pd.notna(cur["gross_margin_ttm"]) and pd.notna(prev["gross_margin_ttm"]))
                    else np.nan
                )
                cur["inv_minus_rev_yoy"] = (
                    float(cur["inv_yoy"] - cur["rev_yoy"])
                    if (pd.notna(cur["inv_yoy"]) and pd.notna(cur["rev_yoy"]))
                    else np.nan
                )
                cur["inv_glut_flag"] = (
                    1.0 if (pd.notna(cur["inv_minus_rev_yoy"]) and pd.notna(cur["gm_yoy_diff"])
                            and cur["inv_minus_rev_yoy"] > 0.0 and cur["gm_yoy_diff"] < 0.0)
                    else (0.0 if (pd.notna(cur["inv_minus_rev_yoy"]) and pd.notna(cur["gm_yoy_diff"])) else np.nan)
                )
            else:
                cur["rev_yoy"] = np.nan
                cur["capex_yoy"] = np.nan
                cur["inv_yoy"] = np.nan
                cur["gm_yoy_diff"] = np.nan
                cur["inv_minus_rev_yoy"] = np.nan
                cur["inv_glut_flag"] = np.nan
            rows.append(cur)

    return pd.DataFrame(rows).sort_values(["ticker", "effective_close_date"]).reset_index(drop=True)


# =============================================================================
# 2. STRICT POINT-IN-TIME SIGNAL CONSTRUCTION FOR ALL 4 PILLARS
# =============================================================================

def load_fred_series(sid: str) -> pd.Series:
    df = pd.read_csv(FRED_DIR / f"{sid}.csv")
    dcol, vcol = df.columns[0], df.columns[1]
    s = pd.to_numeric(df[vcol], errors="coerce")
    s.index = pd.to_datetime(df[dcol])
    return s.dropna().sort_index()


def build_all_signals(trading_days: pd.DatetimeIndex, semi_xbrl: pd.DataFrame, cloud_xbrl: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Return daily boolean/float risk-brake flags (1.0 = brake active, 0.0 = normal, NaN = warmup) with strict PIT lags."""
    sigs = pd.DataFrame(index=trading_days)
    # Identify month-ends, quarter-ends, and week-ends (Fridays or last trading day of ISO week)
    ym = pd.Series(trading_days.to_period("M"), index=trading_days)
    is_me = (ym != ym.shift(-1)).to_numpy()
    me_dates = trading_days[is_me]

    yq = pd.Series(trading_days.to_period("Q"), index=trading_days)
    is_qe = (yq != yq.shift(-1)).to_numpy()
    qe_dates = trading_days[is_qe]

    yw = pd.Series(trading_days.to_period("W-FRI"), index=trading_days)
    is_we = (yw != yw.shift(-1)).to_numpy()
    we_dates = trading_days[is_we]

    meta: dict[str, Any] = {}

    # ----- PILLAR 1: Micro Semiconductor CapEx & Inventory-Margin Glut (Quarterly, 16 issuers) -----
    semi_by_t = {t: g for t, g in semi_xbrl.groupby("ticker")}
    p1_med_capex = pd.Series(np.nan, index=qe_dates)
    p1_inv_glut_frac = pd.Series(np.nan, index=qe_dates)
    p1_active_capex_n = pd.Series(0, index=qe_dates)
    p1_active_glut_n = pd.Series(0, index=qe_dates)

    for qd in qe_dates:
        if qd < pd.Timestamp("2010-06-30"):
            continue
        cap_vals, glut_vals = [], []
        for t in SEMICAP_16:
            g = semi_by_t.get(t)
            if g is None:
                continue
            avail = g[g["effective_close_date"] <= qd]
            if avail.empty:
                continue
            last = avail.iloc[-1]
            # Stale limit: 210 days for quarterly filers, 420 days for annual-only FPI (TSM)
            stale_lim = 420 if t == "TSM" else 210
            if (qd - last["effective_close_date"]).days > stale_lim:
                continue
            if pd.notna(last["capex_yoy"]):
                cap_vals.append(float(last["capex_yoy"]))
            if pd.notna(last["inv_glut_flag"]):
                glut_vals.append(float(last["inv_glut_flag"]))
        p1_active_capex_n.loc[qd] = len(cap_vals)
        p1_active_glut_n.loc[qd] = len(glut_vals)
        if len(cap_vals) >= 8:
            p1_med_capex.loc[qd] = float(np.median(cap_vals))
        if len(glut_vals) >= 8:
            p1_inv_glut_frac.loc[qd] = float(np.mean(glut_vals))

    # P1a fixed Marathon (> 25%) and strictly causal expanding top-20% (min 8 prior quarters)
    p1a_gt25 = (p1_med_capex > 0.25).where(p1_med_capex.notna()).astype(float)
    p1a_top20 = pd.Series(np.nan, index=qe_dates)
    hist_c: list[float] = []
    for qd, v in p1_med_capex.items():
        if pd.isna(v):
            continue
        if len(hist_c) >= 8:
            p1a_top20.loc[qd] = 1.0 if v > float(np.quantile(hist_c, 0.80)) else 0.0
        hist_c.append(float(v))

    # P1b Lev-Thiagarajan > 50% semiconductor cohort in simultaneous Inv>Rev + GM drop
    p1b_glut = (p1_inv_glut_frac > 0.50).where(p1_inv_glut_frac.notna()).astype(float)

    sigs["P1a_semi_capex_yoy_gt25"] = p1a_gt25.reindex(trading_days).ffill()
    sigs["P1a_semi_capex_yoy_top20"] = p1a_top20.reindex(trading_days).ffill()
    sigs["P1b_semi_inv_glut_gt50"] = p1b_glut.reindex(trading_days).ffill()

    # ----- PILLAR 2: Downstream 6 Cloud Hyperscalers CapEx Cycle (Quarterly) -----
    cloud_by_t = {t: g for t, g in cloud_xbrl.groupby("ticker")}
    p2_agg_capex_yoy = pd.Series(np.nan, index=qe_dates)
    p2_agg_capex_ocf = pd.Series(np.nan, index=qe_dates)
    for qd in qe_dates:
        if qd < pd.Timestamp("2010-06-30"):
            continue
        tot_cap, tot_ocf, yoy_list = 0.0, 0.0, []
        n_ok = 0
        for t in HYPERSCALERS:
            g = cloud_by_t.get(t)
            if g is None:
                continue
            avail = g[g["effective_close_date"] <= qd]
            if avail.empty:
                continue
            last = avail.iloc[-1]
            if (qd - last["effective_close_date"]).days > 210:
                continue
            if pd.notna(last["capex_ttm"]) and pd.notna(last["ocf_ttm"]) and last["ocf_ttm"] > 0:
                tot_cap += float(last["capex_ttm"])
                tot_ocf += float(last["ocf_ttm"])
                n_ok += 1
            if pd.notna(last["capex_yoy"]):
                yoy_list.append(float(last["capex_yoy"]))
        if n_ok >= 5 and tot_ocf > 0:
            p2_agg_capex_ocf.loc[qd] = tot_cap / tot_ocf
        if len(yoy_list) >= 5:
            p2_agg_capex_yoy.loc[qd] = float(np.median(yoy_list))

    # P2a: Cloud CapEx YoY 2-quarter deceleration <= -10pp
    p2a_decel = ((p2_agg_capex_yoy - p2_agg_capex_yoy.shift(2)) <= -0.10).where(
        p2_agg_capex_yoy.notna() & p2_agg_capex_yoy.shift(2).notna()
    ).astype(float)
    # P2b: Cloud CapEx/OCF expanding top-20%
    p2b_strain = pd.Series(np.nan, index=qe_dates)
    hist_ocf: list[float] = []
    for qd, v in p2_agg_capex_ocf.items():
        if pd.isna(v):
            continue
        if len(hist_ocf) >= 8:
            p2b_strain.loc[qd] = 1.0 if v > float(np.quantile(hist_ocf, 0.80)) else 0.0
        hist_ocf.append(float(v))

    sigs["P2a_cloud_capex_decel"] = p2a_decel.reindex(trading_days).ffill()
    sigs["P2b_cloud_capex_ocf_top20"] = p2b_strain.reindex(trading_days).ffill()

    # ----- PILLAR 3: Official FRED Physical Semi & Electronics Macro (22Y 2004-2025, Strict +2M/+1M Lag) -----
    a34sis = load_fred_series("A34SIS")  # monthly, ref month M -> available at end of M+2 (Census M3 lag)
    a34sno = load_fred_series("A34SNO")  # monthly, ref month M -> available at end of M+2
    ipg3344 = load_fred_series("IPG3344S")  # monthly, ref month M -> available at end of M+1 (Fed G.17 lag)

    def _lag_monthly_to_me(s: pd.Series, lag_months: int) -> pd.Series:
        # Map month-start timestamp M to last trading day of calendar month (M + lag_months)
        out = pd.Series(np.nan, index=me_dates)
        me_by_ym = {d.to_period("M"): d for d in me_dates}
        for dt, val in s.items():
            avail_p = dt.to_period("M") + lag_months
            if avail_p in me_by_ym:
                out.loc[me_by_ym[avail_p]] = float(val)
        return out

    sis_me = _lag_monthly_to_me(a34sis, lag_months=2)
    sno_me = _lag_monthly_to_me(a34sno, lag_months=2)
    ipg_me = _lag_monthly_to_me(ipg3344, lag_months=1)

    # Compute strictly causal trailing stats on the lagged month-end series
    sis_sma12 = sis_me.rolling(12, min_periods=12).mean()
    sis_yoy = sis_me / sis_me.shift(12) - 1.0
    p3a_invship = ((sis_me > sis_sma12) & (sis_yoy > 0.0)).where(sis_sma12.notna() & sis_yoy.notna()).astype(float)

    sno_yoy = sno_me / sno_me.shift(12) - 1.0
    ipg_yoy = ipg_me / ipg_me.shift(12) - 1.0
    ipg_yoy_sma12 = ipg_yoy.rolling(12, min_periods=12).mean()
    p3b_orders = ((sno_yoy < 0.0) & (ipg_yoy < ipg_yoy_sma12)).where(sno_yoy.notna() & ipg_yoy_sma12.notna()).astype(float)

    sigs["P3a_elec_invship_rise"] = p3a_invship.reindex(trading_days).ffill()
    sigs["P3b_semi_orders_slow"] = p3b_orders.reindex(trading_days).ffill()

    # ----- PILLAR 4: High-Frequency Credit, Financial Conditions & Real-Rate Risk Brakes (22Y 2004-2025) -----
    # P4a: Moody's BAA10Y daily (+1 trading day publication lag!), evaluated weekly on Friday close
    baa_raw = load_fred_series("BAA10Y")
    # Reindex to trading days forward-filling holidays, then shift(+1) for strict +1 trading day publication lag!
    baa_d = baa_raw.reindex(trading_days, method="ffill").shift(1)
    baa_sma252 = baa_d.rolling(252, min_periods=252).mean()
    baa_std252 = baa_d.rolling(252, min_periods=252).std(ddof=1)
    baa_chg63 = baa_d - baa_d.shift(63)
    p4a_daily = ((baa_d > (baa_sma252 + 1.0 * baa_std252)) | (baa_chg63 > 0.50)).where(baa_std252.notna()).astype(float)
    # Weekly cadence (evaluate ONLY on week-end close, hold through next week -> low-turnover risk brake!)
    p4a_weekly = p4a_daily.reindex(we_dates).reindex(trading_days).ffill()
    p4a_monthly = p4a_daily.reindex(me_dates).reindex(trading_days).ffill()

    # P4b: Chicago Fed NFCI weekly (Friday obs -> +7 calendar day publication lag -> next Friday close!)
    nfci_raw = load_fred_series("NFCI")
    nfci_lag = nfci_raw.copy()
    nfci_lag.index = nfci_lag.index + pd.Timedelta(days=7)  # Strict +7d publication lag
    nfci_we = nfci_lag.reindex(we_dates, method="ffill")
    nfci_chg13 = nfci_we - nfci_we.shift(13)
    p4b_weekly = ((nfci_we > 0.0) | (nfci_chg13 > 0.25)).where(nfci_chg13.notna()).astype(float).reindex(trading_days).ffill()

    # P4c: 10Y TIPS Real Yield DFII10 daily (+1 trading day lag!), evaluated at month-end & weekly
    dfii_raw = load_fred_series("DFII10")
    dfii_d = dfii_raw.reindex(trading_days, method="ffill").shift(1)
    dfii_chg126 = dfii_d - dfii_d.shift(126)
    p4c_daily = (dfii_chg126 > 0.75).where(dfii_chg126.notna()).astype(float)
    p4c_monthly = p4c_daily.reindex(me_dates).reindex(trading_days).ffill()
    p4c_weekly = p4c_daily.reindex(we_dates).reindex(trading_days).ffill()

    sigs["P4a_credit_baa10y_weekly"] = p4a_weekly
    sigs["P4a_credit_baa10y_monthly"] = p4a_monthly
    sigs["P4b_fci_nfci_weekly"] = p4b_weekly
    sigs["P4c_realrate_dfii10_monthly"] = p4c_monthly
    sigs["P4c_realrate_dfii10_weekly"] = p4c_weekly

    # Save raw pillar diagnostic series for auditability
    meta["xbrl_coverage"] = {
        "semicap_16_rows": int(len(semi_xbrl)),
        "semicap_16_per_ticker": {
            t: {
                "rows": int(len(g)),
                "capex_yoy_nonnull": int(g["capex_yoy"].notna().sum()),
                "inv_glut_nonnull": int(g["inv_glut_flag"].notna().sum()),
                "min_filed": str(g["filed_date"].min()),
                "max_filed": str(g["filed_date"].max()),
            }
            for t, g in semi_xbrl.groupby("ticker")
        },
        "cloud_6_rows": int(len(cloud_xbrl)),
        "p1_med_capex_valid_q": int(p1_med_capex.notna().sum()),
        "p1_inv_glut_valid_q": int(p1_inv_glut_frac.notna().sum()),
        "p2_capex_yoy_valid_q": int(p2_agg_capex_yoy.notna().sum()),
    }
    diag_q = pd.DataFrame({
        "p1_med_capex_yoy": p1_med_capex,
        "p1_active_capex_n": p1_active_capex_n,
        "p1_inv_glut_frac": p1_inv_glut_frac,
        "p1_active_glut_n": p1_active_glut_n,
        "p2_cloud_capex_yoy": p2_agg_capex_yoy,
        "p2_cloud_capex_ocf": p2_agg_capex_ocf,
    })
    diag_q.to_csv(RAW_OUT_DIR / "xbrl_quarterly_pillars_2010_2025.csv")
    return sigs, meta


# =============================================================================
# 3. v1.3 PATH-A BACKTEST, CONSTANT-EXPOSURE BENCHMARK & BLOCK BOOTSTRAP
# =============================================================================

def count_independent_episodes(flag_series: pd.Series, min_gap_days: int = 10) -> list[dict[str, Any]]:
    """De-cluster contiguous active brake periods into independent event windows (v1.3 §15)."""
    s = flag_series.dropna()
    active_dates = s.index[s >= 0.5].to_list()
    if not active_dates:
        return []
    episodes: list[dict[str, Any]] = []
    ep_start = active_dates[0]
    ep_prev = active_dates[0]
    ep_days = 1
    for d in active_dates[1:]:
        if (d - ep_prev).days <= min_gap_days:
            ep_prev = d
            ep_days += 1
        else:
            episodes.append({"start": str(ep_start.date()), "end": str(ep_prev.date()), "trading_days": ep_days})
            ep_start = d
            ep_prev = d
            ep_days = 1
    episodes.append({"start": str(ep_start.date()), "end": str(ep_prev.date()), "trading_days": ep_days})
    return episodes


def simulate_constant_exposure(etf_df: pd.DataFrame, const_weight: float, cash_rate: float = 0.0, fee_bps: float = 1.0) -> pd.Series:
    """v1.3 §15 Ex-Post Constant-Exposure De-Leveraged Cash-Drag Benchmark (same avg exposure, zero timing skill)."""
    # Match engine.py timing: enter at day 1 open with const_weight, hold static daily-rebalanced exposure
    close = etf_df["close"].to_numpy(dtype=float)
    open_ = etf_df["open"].to_numpy(dtype=float)
    n = len(etf_df)
    eq = np.ones(n, dtype=float)
    w = float(np.clip(const_weight, 0.0, 1.0))
    fee_rate = fee_bps * 1e-4
    for i in range(1, n):
        if i == 1:
            # Entry at open[1] deducting initial fee on invested capital
            r_etf = (close[1] / open_[1] - 1.0) if open_[1] > 0 else 0.0
            eq[1] = (1.0 - w * fee_rate) * (1.0 + w * r_etf + (1.0 - w) * (cash_rate / 252.0))
        else:
            r_etf = close[i] / close[i - 1] - 1.0
            eq[i] = eq[i - 1] * (1.0 + w * r_etf + (1.0 - w) * (cash_rate / 252.0))
    return pd.Series(eq, index=etf_df.index)


def compute_metrics(eq: pd.Series, weights: pd.Series | None = None, trades: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    eq = eq.dropna()
    ret = eq.pct_change().dropna()
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    total_ret = float(eq.iloc[-1] / eq.iloc[0] - 1.0)
    cagr = float((eq.iloc[-1] / eq.iloc[0]) ** (1.0 / years) - 1.0) if years > 0 else np.nan
    ann_vol = float(ret.std(ddof=1) * math.sqrt(252.0))
    sharpe = float((ret.mean() * 252.0) / ann_vol) if ann_vol > 1e-12 else np.nan
    dd = eq / eq.cummax() - 1.0
    max_dd = float(dd.min())
    calmar = float(cagr / abs(max_dd)) if max_dd < -1e-9 else np.nan
    # Max underwater duration (trading days)
    under = (dd < -1e-9).to_numpy()
    max_uw = 0
    cur_uw = 0
    for u in under:
        if u:
            cur_uw += 1
            if cur_uw > max_uw:
                max_uw = cur_uw
        else:
            cur_uw = 0
    return {
        "start": str(eq.index[0].date()),
        "end": str(eq.index[-1].date()),
        "years": round(years, 2),
        "cagr": round(cagr, 4),
        "ann_vol": round(ann_vol, 4),
        "sharpe": round(sharpe, 4),
        "max_dd": round(max_dd, 4),
        "calmar": round(calmar, 4),
        "max_uw_days": int(max_uw),
        "avg_weight": round(float(weights.mean()), 4) if weights is not None else 1.0,
        "n_trades": len(trades) if trades is not None else 1,
        "ann_turnover": round(float(sum(t["turnover"] for t in trades)) / years, 4) if (trades is not None and years > 0) else 0.0,
    }


def circular_block_bootstrap_sharpe(
    r_strat: np.ndarray,
    r_bench: np.ndarray,
    block_len: int = 21,
    n_boot: int = 2000,
    seed: int = 20261225,
) -> dict[str, float]:
    """Circular block bootstrap for ΔSharpe = Sharpe(strat) - Sharpe(bench) (respects serial dependence)."""
    n = min(len(r_strat), len(r_bench))
    if n < block_len * 3:
        return {"delta_sharpe": np.nan, "ci_lo": np.nan, "ci_hi": np.nan, "p_one_sided": np.nan}
    rs = r_strat[:n]
    rb = r_bench[:n]
    obs_s = (rs.mean() / rs.std(ddof=1)) * math.sqrt(252.0) if rs.std(ddof=1) > 1e-12 else 0.0
    obs_b = (rb.mean() / rb.std(ddof=1)) * math.sqrt(252.0) if rb.std(ddof=1) > 1e-12 else 0.0
    obs_diff = obs_s - obs_b

    rng = np.random.default_rng(seed)
    n_blocks = int(math.ceil(n / block_len))
    # Pre-build circular index array
    idx_ext = np.concatenate([np.arange(n), np.arange(block_len)])
    starts = rng.integers(0, n, size=(n_boot, n_blocks))
    offsets = np.arange(block_len)

    diffs = np.empty(n_boot, dtype=float)
    for b in range(n_boot):
        sel = idx_ext[(starts[b, :, None] + offsets[None, :]).ravel()[:n]]
        xs = rs[sel]
        xb = rb[sel]
        sd_s = xs.std(ddof=1)
        sd_b = xb.std(ddof=1)
        sh_s = (xs.mean() / sd_s) * math.sqrt(252.0) if sd_s > 1e-12 else 0.0
        sh_b = (xb.mean() / sd_b) * math.sqrt(252.0) if sd_b > 1e-12 else 0.0
        diffs[b] = sh_s - sh_b

    return {
        "delta_sharpe": round(float(obs_diff), 4),
        "ci_lo": round(float(np.quantile(diffs, 0.025)), 4),
        "ci_hi": round(float(np.quantile(diffs, 0.975)), 4),
        "p_one_sided": round(float(np.mean(diffs <= 0.0)), 4),
    }


def make_month_end_ma200(etf_df: pd.DataFrame) -> pd.Series:
    close = etf_df["close"]
    ma200 = close.rolling(200, min_periods=200).mean()
    ym = pd.Series(etf_df.index.to_period("M"), index=etf_df.index)
    is_me = ym != ym.shift(-1)
    t = pd.Series(np.nan, index=etf_df.index, dtype=float)
    valid = ma200[is_me].notna()
    t.loc[is_me[is_me].index[valid]] = np.where(close[is_me][valid] >= ma200[is_me][valid], 1.0, 0.0)
    return t.ffill()


def evaluate_pillar_on_window(
    etf_df: pd.DataFrame,
    brake_flag: pd.Series,
    start_date: str,
    end_date: str,
    brake_weight: float,
    fee_bps: float = 1.0,
    cash_rate: float = 0.0,
    run_bootstrap: bool = True,
) -> dict[str, Any]:
    sliced = etf_df.loc[start_date:end_date].copy()
    flg = brake_flag.reindex(sliced.index).ffill().fillna(0.0)
    target = pd.Series(np.where(flg >= 0.5, brake_weight, 1.0), index=sliced.index)
    res = simulate(sliced, target, fee_bps=fee_bps, cash_rate=cash_rate)
    st = compute_metrics(res.daily["equity"], res.daily["weight"], res.trades)

    # Constant-exposure cash-drag benchmark at EXACT avg_weight
    ce_eq = simulate_constant_exposure(sliced, st["avg_weight"], cash_rate=cash_rate, fee_bps=fee_bps)
    ce_st = compute_metrics(ce_eq)
    bh_st = compute_metrics(res.daily["benchmark"])

    out: dict[str, Any] = {
        "strategy": st,
        "vs_bh": {
            "delta_cagr": round(st["cagr"] - bh_st["cagr"], 4),
            "delta_sharpe": round(st["sharpe"] - bh_st["sharpe"], 4),
            "delta_mdd": round(st["max_dd"] - bh_st["max_dd"], 4),  # positive = smaller drawdown!
            "delta_calmar": round(st["calmar"] - bh_st["calmar"], 4),
        },
        "vs_const_exp": {
            "const_exp_cagr": ce_st["cagr"],
            "const_exp_sharpe": ce_st["sharpe"],
            "const_exp_mdd": ce_st["max_dd"],
            "const_exp_calmar": ce_st["calmar"],
            "delta_cagr": round(st["cagr"] - ce_st["cagr"], 4),
            "delta_sharpe": round(st["sharpe"] - ce_st["sharpe"], 4),
            "delta_mdd": round(st["max_dd"] - ce_st["max_dd"], 4),
            "delta_calmar": round(st["calmar"] - ce_st["calmar"], 4),
        },
        "episodes_n": len(count_independent_episodes(flg)),
        "pct_days_brake_active": round(float((flg >= 0.5).mean()), 4),
    }
    if run_bootstrap:
        r_s = res.daily["equity"].pct_change().dropna().to_numpy(dtype=float)
        r_bh = res.daily["benchmark"].pct_change().dropna().to_numpy(dtype=float)
        r_ce = ce_eq.pct_change().dropna().to_numpy(dtype=float)
        out["bootstrap_vs_bh"] = circular_block_bootstrap_sharpe(r_s, r_bh)
        out["bootstrap_vs_const_exp"] = circular_block_bootstrap_sharpe(r_s, r_ce)
    return out


def shock_period_returns(etf_df: pd.DataFrame, brake_flag: pd.Series, brake_weight: float, start_date: str, end_date: str) -> dict[str, Any]:
    """Audit strategy vs Buy & Hold across major stress & bull episodes."""
    sliced = etf_df.loc[start_date:end_date].copy()
    flg = brake_flag.reindex(sliced.index).ffill().fillna(0.0)
    target = pd.Series(np.where(flg >= 0.5, brake_weight, 1.0), index=sliced.index)
    res = simulate(sliced, target, fee_bps=1.0, cash_rate=0.0)
    daily = res.daily

    episodes = {
        "2008_gfc": ("2008-01-02", "2009-03-09"),
        "2018q4_fed": ("2018-09-28", "2018-12-24"),
        "2020_covid_crash": ("2020-02-19", "2020-03-23"),
        "2020_covid_full_yr": ("2020-01-02", "2020-12-31"),
        "2022_rate_semi_bust": ("2021-12-31", "2022-10-14"),
        "2023q3_2025q4_ai_boom": ("2023-06-30", "2025-12-31"),
        "2025_q1_tariff_drop": ("2024-12-31", "2025-04-08"),
    }
    out: dict[str, Any] = {}
    for ename, (es, ee) in episodes.items():
        sub = daily.loc[es:ee]
        if len(sub) < 10:
            continue
        s_ret = float(sub["equity"].iloc[-1] / sub["equity"].iloc[0] - 1.0)
        b_ret = float(sub["benchmark"].iloc[-1] / sub["benchmark"].iloc[0] - 1.0)
        s_dd = float((sub["equity"] / sub["equity"].cummax() - 1.0).min())
        b_dd = float((sub["benchmark"] / sub["benchmark"].cummax() - 1.0).min())
        out[ename] = {
            "strat_ret": round(s_ret, 4),
            "bh_ret": round(b_ret, 4),
            "diff_ret": round(s_ret - b_ret, 4),
            "strat_mdd": round(s_dd, 4),
            "bh_mdd": round(b_dd, 4),
            "avg_wt": round(float(sub["weight"].mean()), 3),
        }
    return out


def main() -> None:
    RAW_OUT_DIR.mkdir(parents=True, exist_ok=True)
    prices_df = pd.read_parquet(CACHE_DIR / "etf_prices_2001_2026.parquet")
    prices_df["date"] = pd.to_datetime(prices_df["date"])
    etf_dfs = {
        sym: prices_df[prices_df["symbol"] == sym].set_index("date").sort_index()
        for sym in ETFS
    }
    trading_days = etf_dfs["SPY"].index

    print("[1/5] Extracting clean point-in-time SEC XBRL for 16 Semiconductor + 6 Cloud Hyperscalers...")
    semi_xbrl = build_clean_xbrl_panel(SEMICAP_16, trading_days)
    cloud_xbrl = build_clean_xbrl_panel(HYPERSCALERS, trading_days)
    semi_xbrl.to_parquet(CACHE_DIR / "clean_semi16_xbrl.parquet", index=False)
    cloud_xbrl.to_parquet(CACHE_DIR / "clean_cloud6_xbrl.parquet", index=False)

    print("[2/5] Constructing strictly lagged Point-in-Time signals for all 4 Pillars...")
    sigs, meta = build_all_signals(trading_days, semi_xbrl, cloud_xbrl)
    sigs.to_parquet(CACHE_DIR / "all_pillar_flags_daily.parquet")

    # Define evaluation windows per pillar group (respecting front warm-up & common tail 2025-12-31)
    long_pillars = [
        "P3a_elec_invship_rise",
        "P3b_semi_orders_slow",
        "P4a_credit_baa10y_weekly",
        "P4a_credit_baa10y_monthly",
        "P4b_fci_nfci_weekly",
        "P4c_realrate_dfii10_monthly",
        "P4c_realrate_dfii10_weekly",
    ]
    xbrl_pillars = [
        "P1a_semi_capex_yoy_gt25",
        "P1a_semi_capex_yoy_top20",
        "P1b_semi_inv_glut_gt50",
        "P2a_cloud_capex_decel",
        "P2b_cloud_capex_ocf_top20",
    ]

    print("[3/5] Running 22-Year (2004-2025) & 14-Year (2012-2025) Horse Race with Cash-Drag & Bootstrap Controls...")
    # 3A: Baselines (Buy & Hold + Month-End MA200)
    baselines: dict[str, Any] = {}
    windows_spec = {
        "long_2004_2025": ("2004-01-02", "2025-12-31"),
        "is_2004_2014": ("2004-01-02", "2014-12-31"),
        "oos_2015_2025": ("2015-01-02", "2025-12-31"),
        "xbrl_2012_2025": ("2012-03-30", "2025-12-31"),
        "xbrl_is_2012_2018": ("2012-03-30", "2018-12-31"),
        "xbrl_oos_2019_2025": ("2019-01-02", "2025-12-31"),
    }
    ma200_targets = {sym: make_month_end_ma200(etf_dfs[sym]) for sym in ETFS}
    for wname, (ws, we) in windows_spec.items():
        baselines[wname] = {}
        for sym in ETFS:
            sl = etf_dfs[sym].loc[ws:we].copy()
            bh_r = simulate(sl, pd.Series(1.0, index=sl.index), fee_bps=1.0, cash_rate=0.0)
            ma_t = ma200_targets[sym].reindex(sl.index).ffill().fillna(1.0)
            ma_r = simulate(sl, ma_t, fee_bps=1.0, cash_rate=0.0)
            ma_st = compute_metrics(ma_r.daily["equity"], ma_r.daily["weight"], ma_r.trades)
            ma_ce = compute_metrics(simulate_constant_exposure(sl, ma_st["avg_weight"], cash_rate=0.0, fee_bps=1.0))
            baselines[wname][sym] = {
                "buy_and_hold": compute_metrics(bh_r.daily["benchmark"]),
                "month_end_ma200": ma_st,
                "ma200_vs_const_exp": {
                    "delta_cagr": round(ma_st["cagr"] - ma_ce["cagr"], 4),
                    "delta_sharpe": round(ma_st["sharpe"] - ma_ce["sharpe"], 4),
                    "delta_mdd": round(ma_st["max_dd"] - ma_ce["max_dd"], 4),
                },
            }

    # 3B: Evaluate all 4 Pillars (w50 & w0) across all 5 ETFs and Full / IS / OOS windows
    pillar_results: dict[str, Any] = {}
    for pname in long_pillars:
        pillar_results[pname] = {"group": "long_22y", "episodes_2004_2025": count_independent_episodes(sigs[pname].loc["2004-01-02":"2025-12-31"])}
        for wname in ("long_2004_2025", "is_2004_2014", "oos_2015_2025", "xbrl_2012_2025"):
            ws, we = windows_spec[wname]
            pillar_results[pname][wname] = {}
            for sym in ETFS:
                do_boot = (wname == "long_2004_2025" and sym in ("SOXX", "XLK", "SPY"))
                pillar_results[pname][wname][sym] = {
                    "w50": evaluate_pillar_on_window(etf_dfs[sym], sigs[pname], ws, we, 0.50, run_bootstrap=do_boot),
                    "w0": evaluate_pillar_on_window(etf_dfs[sym], sigs[pname], ws, we, 0.00, run_bootstrap=do_boot),
                }

    for pname in xbrl_pillars:
        # Note P1a_top20 & P2b_ocf_top20 have 8-quarter warmup starting ~2013Q2; use strict common start 2013-06-28 if needed
        first_valid = sigs[pname].first_valid_index()
        pillar_results[pname] = {
            "group": "xbrl_14y",
            "first_valid": str(first_valid.date()) if first_valid is not None else None,
            "episodes_2012_2025": count_independent_episodes(sigs[pname].loc["2012-03-30":"2025-12-31"]),
        }
        for wname in ("xbrl_2012_2025", "xbrl_is_2012_2018", "xbrl_oos_2019_2025"):
            ws, we = windows_spec[wname]
            # Strict v1.3 alignment: if pillar warm-up finishes after ws, start evaluation at max(ws, first_valid)
            eff_ws = max(pd.Timestamp(ws), first_valid) if first_valid is not None else pd.Timestamp(ws)
            eff_ws_str = str(eff_ws.date())
            pillar_results[pname][wname] = {}
            for sym in ETFS:
                do_boot = (wname == "xbrl_2012_2025" and sym in ("SOXX", "XLK", "SPY"))
                pillar_results[pname][wname][sym] = {
                    "w50": evaluate_pillar_on_window(etf_dfs[sym], sigs[pname], eff_ws_str, we, 0.50, run_bootstrap=do_boot),
                    "w0": evaluate_pillar_on_window(etf_dfs[sym], sigs[pname], eff_ws_str, we, 0.00, run_bootstrap=do_boot),
                }

    print("[4/5] Running v1.3 Cost/Cash Sensitivity, Collinearity Matrix, MA200 Overlay & Shock Forensics...")
    # Collinearity matrix across all pillars (2014-2025 common active sample)
    all_p = xbrl_pillars + long_pillars
    corr_2014_2025 = sigs.loc["2014-01-02":"2025-12-31", all_p].corr().round(3).to_dict()

    # Overlay on Month-End MA200 + Cost/Cash Sensitivity for each pillar on SOXX & XLK
    overlays_and_sens: dict[str, Any] = {}
    for pname in all_p:
        ws = "2004-01-02" if pname in long_pillars else str(max(pd.Timestamp("2012-03-30"), sigs[pname].first_valid_index()).date())
        we = "2025-12-31"
        overlays_and_sens[pname] = {}
        for sym in ("SOXX", "XLK"):
            sl = etf_dfs[sym].loc[ws:we].copy()
            flg = sigs[pname].reindex(sl.index).ffill().fillna(0.0)
            ma_t = ma200_targets[sym].reindex(sl.index).ffill().fillna(1.0)
            ov_t = pd.Series(np.minimum(ma_t.to_numpy(), np.where(flg >= 0.5, 0.50, 1.0)), index=sl.index)
            ov_r = simulate(sl, ov_t, fee_bps=1.0, cash_rate=0.0)
            # Cost & cash sensitivity on w50 and w0
            sens = {}
            for fee in (0.0, 1.0, 10.0, 20.0):
                for cr in (0.0, 0.015):
                    r50 = simulate(sl, pd.Series(np.where(flg >= 0.5, 0.50, 1.0), index=sl.index), fee_bps=fee, cash_rate=cr)
                    sens[f"w50_f{int(fee)}_c{int(cr*1000)}"] = compute_metrics(r50.daily["equity"], r50.daily["weight"], r50.trades)
            overlays_and_sens[pname][sym] = {
                "overlay_ma200_w50": compute_metrics(ov_r.daily["equity"], ov_r.daily["weight"], ov_r.trades),
                "sensitivity": sens,
                "shocks_w50": shock_period_returns(etf_dfs[sym], sigs[pname], 0.50, ws, we),
                "shocks_w0": shock_period_returns(etf_dfs[sym], sigs[pname], 0.00, ws, we),
            }

    # 4-cell controlled interaction check on common valid sample (2013-06-28..2025-12-31) between top Micro (P1a/P1b) and Macro Credit/RealRate (P4a/P4b/P4c)
    print("[5/5] Running Controlled 4-Cell Cross-Pillar Interaction Check (Common Aligned Sample 2013-06-28..2025-12-31)...")
    c_start, c_end = "2013-06-28", "2025-12-31"
    cross_combos: dict[str, Any] = {}
    pairs = [
        ("P1a_semi_capex_yoy_gt25", "P4a_credit_baa10y_weekly"),
        ("P1a_semi_capex_yoy_gt25", "P4b_fci_nfci_weekly"),
        ("P1a_semi_capex_yoy_gt25", "P4c_realrate_dfii10_monthly"),
        ("P1b_semi_inv_glut_gt50", "P4a_credit_baa10y_weekly"),
        ("P4a_credit_baa10y_weekly", "P4c_realrate_dfii10_monthly"),
        ("P4b_fci_nfci_weekly", "P4c_realrate_dfii10_monthly"),
    ]
    for pa, pb in pairs:
        key = f"{pa}__X__{pb}"
        cross_combos[key] = {}
        for sym in ("SOXX", "XLK", "SMH"):
            sl = etf_dfs[sym].loc[c_start:c_end].copy()
            fa = sigs[pa].reindex(sl.index).ffill().fillna(0.0)
            fb = sigs[pb].reindex(sl.index).ffill().fillna(0.0)
            # 4-cell: None, A-only (w50), B-only (w50), Additive risk-brake (each active cuts 50% -> 1.0 / 0.5 / 0.0!)
            w_none = pd.Series(1.0, index=sl.index)
            w_a = pd.Series(np.where(fa >= 0.5, 0.50, 1.0), index=sl.index)
            w_b = pd.Series(np.where(fb >= 0.5, 0.50, 1.0), index=sl.index)
            w_both = pd.Series(np.clip(1.0 - 0.50 * (fa >= 0.5).astype(float) - 0.50 * (fb >= 0.5).astype(float), 0.0, 1.0), index=sl.index)
            r_none = simulate(sl, w_none, fee_bps=1.0, cash_rate=0.0)
            r_a = simulate(sl, w_a, fee_bps=1.0, cash_rate=0.0)
            r_b = simulate(sl, w_b, fee_bps=1.0, cash_rate=0.0)
            r_both = simulate(sl, w_both, fee_bps=1.0, cash_rate=0.0)
            st_both = compute_metrics(r_both.daily["equity"], r_both.daily["weight"], r_both.trades)
            ce_both = compute_metrics(simulate_constant_exposure(sl, st_both["avg_weight"], cash_rate=0.0, fee_bps=1.0))
            cross_combos[key][sym] = {
                "none_bh": compute_metrics(r_none.daily["benchmark"]),
                "only_A_w50": compute_metrics(r_a.daily["equity"], r_a.daily["weight"], r_a.trades),
                "only_B_w50": compute_metrics(r_b.daily["equity"], r_b.daily["weight"], r_b.trades),
                "both_additive_1_05_0": st_both,
                "both_vs_const_exp": {
                    "delta_cagr": round(st_both["cagr"] - ce_both["cagr"], 4),
                    "delta_sharpe": round(st_both["sharpe"] - ce_both["sharpe"], 4),
                    "delta_mdd": round(st_both["max_dd"] - ce_both["max_dd"], 4),
                    "delta_calmar": round(st_both["calmar"] - ce_both["calmar"], 4),
                },
                "corr_ab": round(float(fa.corr(fb)), 3),
            }

    out = {
        "schema_version": "us-tech-semicap-real-cycle-study/1",
        "governance": "experiment-backtest-principles v1.3 (2026-12-25) Path A",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "meta": meta,
        "baselines": baselines,
        "pillar_results": pillar_results,
        "collinearity_2014_2025": corr_2014_2025,
        "overlays_and_sensitivity": overlays_and_sens,
        "controlled_4cell_combos_2013_2025": cross_combos,
    }
    out_path = RAW_OUT_DIR / "real_cycle_study_results_2026_12_25.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] Saved complete 4-Pillar study results to {out_path}")


if __name__ == "__main__":
    main()
