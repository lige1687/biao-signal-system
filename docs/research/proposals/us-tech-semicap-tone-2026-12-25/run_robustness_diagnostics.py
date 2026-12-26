#!/usr/bin/env python3
"""Diagnostic & robustness checks (Controls A-E) on the cached scored corpora.

Strictly zero-lookahead, pre-specified robustness checks:
- Control A: Expanding aggregate-index standardization (equal ~20% overheat trigger frequency across all indices).
- Control B: Rolling 20-quarter (5-year) within-firm baseline to counter 20-year secular corporate PR optimism inflation.
- Control C: Stronger Baseline 1 — Point-in-time SEC XBRL CapEx YoY Growth (Marathon Capital Cycle, free of revenue-denominator lag).
- Control D: Leave-AMD-out check + Episode jackknife (excluding 2022 bear market & excluding 2020 COVID shock) to test if significance relies on 1-2 episodes.
- Control E: Price data audit against local ~/.lei_signal_lab/cache/{SOXX,XLK}.bars.parquet + exact trigger-quarter log.
"""
from __future__ import annotations

import importlib.util
import json
import math
import sys
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT / "src"))
from lei_signal.timing_backtest.engine import simulate  # noqa: E402

STUDY_PATH = Path(__file__).resolve().parent / "run_tone_study.py"
spec = importlib.util.spec_from_file_location("run_tone_study", STUDY_PATH)
assert spec is not None and spec.loader is not None
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)

CACHE_DIR = Path.home() / ".lei_signal_lab/cache/us_tech_semicap_tone"
SEC_XBRL_DIR = CACHE_DIR / "sec_xbrl"
RAW_OUT_DIR = REPO_ROOT / "docs/experiments/raw/us-tech-semicap-tone-2026-12-25"


def expanding_agg_z(s: pd.Series, min_prior: int = 8) -> pd.Series:
    """Standardize an aggregate quarterly index using strictly prior quarters (< t)."""
    vals = s.to_numpy(dtype=float)
    out = np.full(len(vals), np.nan)
    hist: list[float] = []
    for i, v in enumerate(vals):
        if np.isnan(v):
            continue
        if len(hist) >= min_prior:
            arr = np.asarray(hist, dtype=float)
            sd = float(arr.std(ddof=1))
            if sd > 1e-12:
                out[i] = float(np.clip((v - arr.mean()) / sd, -4.0, 4.0))
        hist.append(v)
    return pd.Series(out, index=s.index)


def expanding_top_quantile_flag(s: pd.Series, q: float = 0.80, min_prior: int = 8) -> pd.Series:
    """Return 1.0 if s[t] > expanding q-th quantile of strictly prior quarters (< t), else 0.0 (NaN during warmup)."""
    vals = s.to_numpy(dtype=float)
    out = np.full(len(vals), np.nan)
    hist: list[float] = []
    for i, v in enumerate(vals):
        if np.isnan(v):
            continue
        if len(hist) >= min_prior:
            thr = float(np.quantile(hist, q))
            out[i] = 1.0 if v > thr else 0.0
        hist.append(v)
    return pd.Series(out, index=s.index)


def add_within_firm_rolling_z(df: pd.DataFrame, cols: list[str], window: int = 20, min_prior: int = 8) -> pd.DataFrame:
    """Strictly causal rolling window (last `window` prior quarters, < t) to remove multi-decade secular PR drift."""
    df = df.sort_values(["ticker", "effective_close_date"]).copy()
    for c in cols:
        df[f"{c}_rz20"] = np.nan
    for _, grp in df.groupby("ticker", sort=False):
        idxs = grp.index.to_list()
        for c in cols:
            vals = grp[c].to_numpy(dtype=float)
            out = np.full(len(vals), np.nan)
            hist: list[float] = []
            for k, v in enumerate(vals):
                if np.isnan(v):
                    continue
                if len(hist) >= min_prior:
                    arr = np.asarray(hist[-window:], dtype=float)
                    sd = float(arr.std(ddof=1))
                    if sd > 1e-12:
                        out[k] = float(np.clip((v - arr.mean()) / sd, -4.0, 4.0))
                hist.append(v)
            df.loc[idxs, f"{c}_rz20"] = out
    return df


def build_capex_yoy_cycle(xbrl_df: pd.DataFrame) -> pd.DataFrame:
    """Compute point-in-time TTM CapEx YoY Growth (Marathon Capital Cycle without revenue-denominator lag)."""
    df = xbrl_df.sort_values(["ticker", "period_end_date"]).copy()
    df["capex_ttm_yoy"] = np.nan
    for _, grp in df.groupby("ticker", sort=False):
        recs = grp.to_dict("records")
        idxs = grp.index.to_list()
        for k, r in enumerate(recs):
            cur_end = date.fromisoformat(r["period_end_date"])
            cur_filed = r["filed_date"]
            # Find prior observation roughly 1 year earlier (330..400 days) already filed <= cur_filed
            prev_cands = [
                p for p in recs[:k]
                if p["filed_date"] <= cur_filed
                and 320 <= (cur_end - date.fromisoformat(p["period_end_date"])).days <= 410
                and p["capex_ttm"] > 0
            ]
            if prev_cands:
                prev = prev_cands[-1]
                yoy = (r["capex_ttm"] / prev["capex_ttm"]) - 1.0
                df.loc[idxs[k], "capex_ttm_yoy"] = float(np.clip(yoy, -1.0, 3.0))
    df = study.add_within_firm_expanding_z(df, ["capex_ttm_yoy"], min_prior=8)
    return df


def audit_local_price_overlap(prices_df: pd.DataFrame) -> dict[str, Any]:
    """Cross-verify yfinance prices against local ~/.lei_signal_lab/cache/{SOXX,XLK}.bars.parquet."""
    out: dict[str, Any] = {}
    for sym in ("SOXX", "XLK"):
        loc_path = Path.home() / f".lei_signal_lab/cache/{sym}.bars.parquet"
        if not loc_path.exists():
            continue
        loc = pd.read_parquet(loc_path)
        loc.index = pd.to_datetime(loc.index).tz_localize(None)
        yf_sub = prices_df[prices_df["symbol"] == sym].set_index("date").sort_index()
        common = loc.index.intersection(yf_sub.index)
        r_loc = loc.loc[common, "close"].pct_change().dropna()
        r_yf = yf_sub.loc[common, "close"].pct_change().dropna()
        corr = float(r_loc.corr(r_yf))
        max_ret_diff = float((r_loc - r_yf).abs().max())
        med_ret_diff = float((r_loc - r_yf).abs().median())
        out[sym] = {
            "overlap_days": int(len(common)),
            "overlap_range": [str(common.min().date()), str(common.max().date())],
            "daily_ret_corr": round(corr, 6),
            "median_abs_daily_ret_diff": round(med_ret_diff, 6),
            "max_abs_daily_ret_diff": round(max_ret_diff, 6),
        }
    return out


def backtest_from_flag(
    etf_df: pd.DataFrame,
    q_flag: pd.Series,
    start_date: str,
    end_date: str,
    overheat_weight: float,
    fee_bps: float = 1.0,
) -> dict[str, Any]:
    target = pd.Series(np.nan, index=etf_df.index, dtype=float)
    for dt, flag in q_flag.dropna().items():
        if dt in target.index:
            target.loc[dt] = overheat_weight if flag >= 0.5 else 1.0
    sliced = etf_df.loc[start_date:end_date].copy()
    t_aligned = target.ffill().reindex(sliced.index).ffill().fillna(1.0)
    res = simulate(sliced, t_aligned, fee_bps=fee_bps, cash_rate=0.0)
    return study.portfolio_stats(res.daily, res.trades)


def main() -> None:
    prices_df = pd.read_parquet(CACHE_DIR / "etf_prices_2005_2026.parquet")
    prices_df["date"] = pd.to_datetime(prices_df["date"])
    trading_days = study.build_trading_calendar(prices_df)
    q_panel = pd.read_parquet(CACHE_DIR / "quarterly_panel_2008_2025.parquet")
    call_scored = pd.read_parquet(CACHE_DIR / "scored_calls.parquet")
    sec_scored = pd.read_parquet(CACHE_DIR / "scored_sec.parquet")
    xbrl_df = pd.read_parquet(CACHE_DIR / "scored_semicap_xbrl.parquet")

    etf_dfs = {
        sym: prices_df[prices_df["symbol"] == sym].set_index("date").sort_index()
        for sym in ("SOXX", "SMH", "XLK", "QQQ", "SPY")
    }
    # Rebuild CHAIN_50_50
    common_idx = etf_dfs["SOXX"].index.intersection(etf_dfs["XLK"].index)
    sc, xc = etf_dfs["SOXX"].loc[common_idx], etf_dfs["XLK"].loc[common_idx]
    bret = 0.5 * sc["close"].pct_change().fillna(0.0) + 0.5 * xc["close"].pct_change().fillna(0.0)
    bclose = 100.0 * (1.0 + bret).cumprod()
    bopen = bclose.shift(1).fillna(100.0) * (
        1.0 + 0.5 * (sc["open"] / sc["close"].shift(1) - 1.0).fillna(0.0)
        + 0.5 * (xc["open"] / xc["close"].shift(1) - 1.0).fillna(0.0)
    )
    etf_dfs["CHAIN_50_50"] = pd.DataFrame({"open": bopen, "close": bclose}, index=common_idx)

    q_ends = q_panel.index

    # Control B: Rolling 20Q (5-year) within-firm baseline on calls
    call_r20 = add_within_firm_rolling_z(call_scored, ["net_tone_jiang", "capex_overheat_net", "qa_net_tone_jiang", "prep_net_tone_jiang"], window=20, min_prior=8)
    call_r20["comp_rz20"] = 0.5 * call_r20["net_tone_jiang_rz20"] + 0.5 * call_r20["capex_overheat_net_rz20"]
    r20_agg = study.aggregate_pit_index(
        call_r20, q_ends,
        ["net_tone_jiang_rz20", "capex_overheat_net_rz20", "comp_rz20", "qa_net_tone_jiang_rz20", "prep_net_tone_jiang_rz20"],
        study.CORE_US_TICKERS, max_stale_days=150, min_active_ratio=0.65,
    )
    q_panel["call_tone_rz20"] = r20_agg["net_tone_jiang_rz20"]
    q_panel["call_capex_rz20"] = r20_agg["capex_overheat_net_rz20"]
    q_panel["call_comp_rz20"] = r20_agg["comp_rz20"]
    q_panel["call_qa_rz20"] = r20_agg["qa_net_tone_jiang_rz20"]

    # Control C: Stronger Baseline 1 — Point-in-time SEC XBRL CapEx YoY Growth
    xbrl_yoy = build_capex_yoy_cycle(xbrl_df)
    yoy_agg = study.aggregate_pit_index(
        xbrl_yoy, q_ends, ["capex_ttm_yoy", "capex_ttm_yoy_z"],
        study.CORE_SEMICAP_TICKERS, max_stale_days=220, min_active_ratio=0.50,
    )
    q_panel["semicap_capex_yoy"] = yoy_agg["capex_ttm_yoy"]
    q_panel["semicap_capex_yoy_z"] = yoy_agg["capex_ttm_yoy_z"]

    # Control D1: Leave-AMD-Out index
    no_amd_tickers = tuple(t for t in study.CORE_US_TICKERS if t != "AMD")
    no_amd_agg = study.aggregate_pit_index(
        call_scored, q_ends, ["net_tone_jiang_z", "capex_overheat_net_z", "composite_z", "qa_net_tone_jiang_z"],
        no_amd_tickers, max_stale_days=150, min_active_ratio=0.65,
    )
    q_panel["no_amd_comp_z"] = no_amd_agg["composite_z"]
    q_panel["no_amd_qa_z"] = no_amd_agg["qa_net_tone_jiang_z"]

    # Distribution stats of raw aggregate indices (explaining cross-sectional variance shrinkage!)
    dist_stats: dict[str, Any] = {}
    for col in [
        "call_net_tone_z", "call_capex_z", "call_composite_z", "call_qa_z",
        "call_tone_rz20", "call_comp_rz20", "call_qa_rz20",
        "sec_composite_z", "dual_composite_z", "semicap_cycle_z", "semicap_capex_yoy", "semicap_capex_yoy_z",
    ]:
        s = q_panel[col].dropna()
        dist_stats[col] = {
            "n": int(len(s)),
            "mean": round(float(s.mean()), 4),
            "std": round(float(s.std(ddof=1)), 4),
            "min": round(float(s.min()), 4),
            "p20": round(float(s.quantile(0.20)), 4),
            "p50": round(float(s.quantile(0.50)), 4),
            "p80": round(float(s.quantile(0.80)), 4),
            "max": round(float(s.max()), 4),
            "n_gt_0.75": int((s > 0.75).sum()),
            "n_gt_1.0": int((s > 1.0).sum()),
        }

    # Control A: Fair-frequency (~20% expanding top-quintile) backtest comparison across 2010-2025 & 2014-2025 & 2018-2025
    fair_signals = [
        "call_net_tone_z", "call_capex_z", "call_composite_z", "call_qa_z",
        "call_comp_rz20", "call_qa_rz20",
        "semicap_cycle_z", "semicap_capex_yoy", "semicap_capex_yoy_z",
    ]
    fair_flags_q80 = {c: expanding_top_quantile_flag(q_panel[c], q=0.80, min_prior=8) for c in fair_signals}
    # Also add fixed threshold CapEx YoY > 25% (classic Marathon Capital Cycle overheating rule!)
    fair_flags_q80["marathon_capex_yoy_gt25pct"] = (q_panel["semicap_capex_yoy"] > 0.25).where(q_panel["semicap_capex_yoy"].notna()).astype(float)

    # For 2018-2025 dual window, also compute expanding top-20% for sec_composite_z & dual_composite_z (min_prior=4)
    fair_flags_2018 = {
        **fair_flags_q80,
        "sec_composite_z": expanding_top_quantile_flag(q_panel["sec_composite_z"], q=0.80, min_prior=4),
        "dual_composite_z": expanding_top_quantile_flag(q_panel["dual_composite_z"], q=0.80, min_prior=4),
    }

    fair_backtests: dict[str, Any] = {}
    for wname, ws, we, fmap in (
        ("fair_long_2010_2025", "2010-03-31", "2025-12-31", fair_flags_q80),
        ("fair_xbrl_2014_2025", "2014-03-31", "2025-12-31", fair_flags_q80),
        ("fair_dual_2018_2025", "2018-03-29", "2025-12-31", fair_flags_2018),
    ):
        fair_backtests[wname] = {}
        for sym in ("SOXX", "XLK", "CHAIN_50_50", "SMH"):
            etf_df = etf_dfs[sym]
            me_ma200 = study.make_month_end_ma200_target(etf_df)
            sliced = etf_df.loc[ws:we].copy()
            bh_res = simulate(sliced, pd.Series(1.0, index=sliced.index), fee_bps=1.0, cash_rate=0.0)
            ma_t = me_ma200.reindex(sliced.index).ffill().fillna(1.0)
            ma_res = simulate(sliced, ma_t, fee_bps=1.0, cash_rate=0.0)
            w_res: dict[str, Any] = {
                "baseline3_buy_and_hold": study.portfolio_stats(bh_res.daily, bh_res.trades, col="benchmark"),
                "baseline2_month_end_ma200": study.portfolio_stats(ma_res.daily, ma_res.trades),
            }
            for sname, flg in fmap.items():
                if flg.loc[ws:we].dropna().empty:
                    continue
                w_res[f"{sname}_top20_w50"] = backtest_from_flag(etf_df, flg, ws, we, overheat_weight=0.50)
                w_res[f"{sname}_top20_w0"] = backtest_from_flag(etf_df, flg, ws, we, overheat_weight=0.0)
                # Overlay on MA200
                t50 = pd.Series(np.nan, index=etf_df.index, dtype=float)
                for dt, fval in flg.dropna().items():
                    if dt in t50.index:
                        t50.loc[dt] = 0.50 if fval >= 0.5 else 1.0
                ov_t = np.minimum(ma_t.to_numpy(), t50.ffill().reindex(sliced.index).ffill().fillna(1.0).to_numpy())
                ov_res = simulate(sliced, pd.Series(ov_t, index=sliced.index), fee_bps=1.0, cash_rate=0.0)
                w_res[f"overlay_ma200_plus_{sname}_w50"] = study.portfolio_stats(ov_res.daily, ov_res.trades)
            fair_backtests[wname][sym] = w_res

    # Control B & C & D2: Predictive regressions for Rolling-20Q, CapEx YoY, Leave-AMD-out, and Episode Jackknife!
    jackknife_results: dict[str, Any] = {}
    base_long = q_panel.loc["2008-03-01":"2025-12-31"]
    subsets = {
        "full_2008_2025": base_long,
        "excl_2021_2022_bust": base_long[~base_long.index.year.isin([2021, 2022])],
        "excl_2020_covid": base_long[~base_long.index.year.isin([2020])],
        "excl_2020_and_2021_2022": base_long[~base_long.index.year.isin([2020, 2021, 2022])],
    }
    for sname, sub in subsets.items():
        jackknife_results[sname] = {}
        for etf_pfx in ("soxx", "xlk"):
            jackknife_results[sname][etf_pfx] = {}
            for sig in ("call_net_tone_z", "call_capex_z", "call_composite_z", "call_qa_z", "call_comp_rz20", "call_qa_rz20", "no_amd_comp_z", "no_amd_qa_z", "semicap_capex_yoy", "semicap_capex_yoy_z"):
                r2 = study.newey_west_ols(sub[sig].to_numpy(dtype=float), sub[f"{etf_pfx}_fwd_ret_2q"].to_numpy(dtype=float), max_lag=3)
                r4 = study.newey_west_ols(sub[sig].to_numpy(dtype=float), sub[f"{etf_pfx}_fwd_ret_4q"].to_numpy(dtype=float), max_lag=6)
                jackknife_results[sname][etf_pfx][sig] = {
                    "2q": {k: (None if (isinstance(v, float) and np.isnan(v)) else round(v, 4)) for k, v in r2.items()},
                    "4q": {k: (None if (isinstance(v, float) and np.isnan(v)) else round(v, 4)) for k, v in r4.items()},
                }

    # Check rolling-20Q optimism drift check
    r20_debias = {
        "call_tone_rz20_firm_mean": round(float(call_r20["net_tone_jiang_rz20"].dropna().mean()), 4),
        "call_tone_rz20_firm_pct_gt_0": round(float((call_r20["net_tone_jiang_rz20"].dropna() > 0).mean()), 4),
        "call_qa_rz20_firm_mean": round(float(call_r20["qa_net_tone_jiang_rz20"].dropna().mean()), 4),
        "call_qa_rz20_firm_pct_gt_0": round(float((call_r20["qa_net_tone_jiang_rz20"].dropna() > 0).mean()), 4),
    }

    # Exact trigger quarter log for top-20% flags on 2014-2025
    trigger_log: dict[str, list[str]] = {}
    for k in ("call_composite_z", "call_capex_z", "call_qa_z", "call_qa_rz20", "semicap_capex_yoy", "marathon_capex_yoy_gt25pct", "sec_composite_z"):
        flg = fair_flags_2018.get(k)
        if flg is not None:
            trig = flg.loc["2010-01-01":"2025-12-31"]
            trigger_log[k] = [str(dt.date()) for dt, v in trig.items() if v == 1.0]

    # Price overlap audit
    price_audit = audit_local_price_overlap(prices_df)

    out = {
        "distribution_stats": dist_stats,
        "rolling_20q_debias_check": r20_debias,
        "price_overlap_audit": price_audit,
        "trigger_quarters_top20": trigger_log,
        "jackknife_and_robustness": jackknife_results,
        "fair_frequency_backtests": fair_backtests,
    }
    out_path = RAW_OUT_DIR / "robustness_diagnostics_2026_12_25.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] Saved robustness diagnostics to {out_path}")

    print("\n=== DISTRIBUTION STATS (Cross-Sectional Shrinkage Check) ===")
    for k, v in dist_stats.items():
        print(f"  {k:22s}: n={v['n']:2d} mean={v['mean']:+.3f} std={v['std']:.3f} p80={v['p80']:+.3f} max={v['max']:+.3f} >0.75={v['n_gt_0.75']:2d} >1.0={v['n_gt_1.0']:2d}")

    print("\n=== ROLLING-20Q DEBIAS CHECK ===")
    print(" ", r20_debias)

    print("\n=== PRICE OVERLAP AUDIT ===")
    print(" ", price_audit)

    print("\n=== EPISODE JACKKNIFE & LEAVE-AMD-OUT (4Q Forward Return, SOXX & XLK) ===")
    for sname in subsets:
        print(f"\n-- {sname} --")
        for etf_pfx in ("soxx", "xlk"):
            for sig in ("call_composite_z", "call_qa_z", "call_qa_rz20", "no_amd_qa_z", "call_capex_z", "semicap_capex_yoy"):
                r4 = jackknife_results[sname][etf_pfx][sig]["4q"]
                print(f"  [{etf_pfx.upper():4s}] {sig:18s}: n={r4['n']:2d} b={str(r4['beta']):>7s} tNW={str(r4['t_nw']):>7s} p={str(r4['p_nw']):>6s} sp={str(r4['spearman']):>7s}")

    print("\n=== FAIR-FREQUENCY TOP-20% BACKTEST (SOXX & CHAIN_50_50) ===")
    for wname in ("fair_long_2010_2025", "fair_xbrl_2014_2025", "fair_dual_2018_2025"):
        print(f"\n=== {wname} ===")
        for sym in ("SOXX", "XLK", "CHAIN_50_50"):
            print(f"  [{sym}]")
            for strat, st in fair_backtests[wname][sym].items():
                if any(x in strat for x in ["baseline", "top20_w50", "top20_w0", "overlay_ma200_plus_call_qa_z", "overlay_ma200_plus_call_composite", "overlay_ma200_plus_marathon", "overlay_ma200_plus_dual"]):
                    if any(x in strat for x in ["baseline", "call_composite_z", "call_qa_z", "call_qa_rz20", "call_capex_z", "sec_composite_z", "dual_composite_z", "semicap_capex_yoy_top20", "marathon_capex_yoy"]):
                        print(f"    {strat:46s} | CAGR={st['cagr']:+.4f} Shp={st['sharpe']:.3f} MDD={st['max_dd']:+.4f} Cal={st['calmar']:.3f} Wt={st['avg_weight']:.3f} Tr={st['n_trades']:2d}")


if __name__ == "__main__":
    main()
