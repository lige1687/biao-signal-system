#!/usr/bin/env python3
"""22-year 4-cell controlled combo (P4b NFCI x P4c DFII10) + component ablation + parameter-plateau audit.

Strictly diagnostic (never tunes or replaces pre-registered rules):
1. 22-year (2004-2025) + IS (2004-2014) + OOS (2015-2025) 4-cell matrix of P4b_weekly x P4c_weekly with Block Bootstrap.
2. Ablation of P4b (NFCI > 0 alone vs Δ13w > 0.25 alone vs OR) and threshold plateau check for P4b, P4c, P1a.
3. Also tests STLFSI4 > 0.5 (independent St. Louis Fed stress index) as a cross-source verification of NFCI!
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT / "src"))
from lei_signal.timing_backtest.engine import simulate  # noqa: E402

STUDY_PATH = Path(__file__).resolve().parent / "run_real_cycle_study.py"
spec = importlib.util.spec_from_file_location("run_real_cycle_study", STUDY_PATH)
assert spec is not None and spec.loader is not None
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)

CACHE_DIR = Path.home() / ".lei_signal_lab/cache/us_tech_semicap_real_cycle"
RAW_OUT_DIR = REPO_ROOT / "docs/experiments/raw/us-tech-semicap-real-cycle-2026-12-25"


def eval_weight_series(etf_df: pd.DataFrame, weight_s: pd.Series, ws: str, we: str, do_boot: bool = False) -> dict[str, Any]:
    sl = etf_df.loc[ws:we].copy()
    wt = weight_s.reindex(sl.index).ffill().fillna(1.0)
    res = simulate(sl, wt, fee_bps=1.0, cash_rate=0.0)
    st = rc.compute_metrics(res.daily["equity"], res.daily["weight"], res.trades)
    ce_eq = rc.simulate_constant_exposure(sl, st["avg_weight"], cash_rate=0.0, fee_bps=1.0)
    ce_st = rc.compute_metrics(ce_eq)
    bh_st = rc.compute_metrics(res.daily["benchmark"])
    out = {
        "stats": st,
        "dBH_cagr": round(st["cagr"] - bh_st["cagr"], 4),
        "dBH_sharpe": round(st["sharpe"] - bh_st["sharpe"], 4),
        "dBH_mdd": round(st["max_dd"] - bh_st["max_dd"], 4),
        "dCE_cagr": round(st["cagr"] - ce_st["cagr"], 4),
        "dCE_sharpe": round(st["sharpe"] - ce_st["sharpe"], 4),
        "dCE_mdd": round(st["max_dd"] - ce_st["max_dd"], 4),
        "dCE_calmar": round(st["calmar"] - ce_st["calmar"], 4),
    }
    if do_boot:
        r_s = res.daily["equity"].pct_change().dropna().to_numpy(dtype=float)
        r_bh = res.daily["benchmark"].pct_change().dropna().to_numpy(dtype=float)
        r_ce = ce_eq.pct_change().dropna().to_numpy(dtype=float)
        out["boot_bh"] = rc.circular_block_bootstrap_sharpe(r_s, r_bh)
        out["boot_ce"] = rc.circular_block_bootstrap_sharpe(r_s, r_ce)
    return out


def main() -> None:
    prices_df = pd.read_parquet(CACHE_DIR / "etf_prices_2001_2026.parquet")
    prices_df["date"] = pd.to_datetime(prices_df["date"])
    etf_dfs = {sym: prices_df[prices_df["symbol"] == sym].set_index("date").sort_index() for sym in rc.ETFS}
    trading_days = etf_dfs["SPY"].index
    sigs = pd.read_parquet(CACHE_DIR / "all_pillar_flags_daily.parquet")

    yw = pd.Series(trading_days.to_period("W-FRI"), index=trading_days)
    we_dates = trading_days[(yw != yw.shift(-1)).to_numpy()]

    # 1. Full 22-year (2004-2025) + IS/OOS 4-cell controlled combo: P4b_weekly x P4c_weekly
    fa = sigs["P4b_fci_nfci_weekly"]
    fb = sigs["P4c_realrate_dfii10_weekly"]
    w_none = pd.Series(1.0, index=trading_days)
    w_a50 = pd.Series(np.where(fa >= 0.5, 0.50, 1.0), index=trading_days)
    w_b50 = pd.Series(np.where(fb >= 0.5, 0.50, 1.0), index=trading_days)
    w_both50 = pd.Series(np.clip(1.0 - 0.50 * (fa >= 0.5).astype(float) - 0.50 * (fb >= 0.5).astype(float), 0.0, 1.0), index=trading_days)
    w_both_or_w0 = pd.Series(np.where((fa >= 0.5) | (fb >= 0.5), 0.0, 1.0), index=trading_days)

    combo_22y: dict[str, Any] = {}
    for wname, ws, we in (("full_2004_2025", "2004-01-02", "2025-12-31"), ("is_2004_2014", "2004-01-02", "2014-12-31"), ("oos_2015_2025", "2015-01-02", "2025-12-31")):
        combo_22y[wname] = {}
        for sym in ("SOXX", "XLK", "SMH", "QQQ", "SPY"):
            do_b = (wname == "full_2004_2025")
            combo_22y[wname][sym] = {
                "corr_ab": round(float(fa.loc[ws:we].corr(fb.loc[ws:we])), 4),
                "none_bh": eval_weight_series(etf_dfs[sym], w_none, ws, we, False),
                "only_nfci_w50": eval_weight_series(etf_dfs[sym], w_a50, ws, we, do_b),
                "only_dfii10_w50": eval_weight_series(etf_dfs[sym], w_b50, ws, we, do_b),
                "both_additive_1_05_0": eval_weight_series(etf_dfs[sym], w_both50, ws, we, do_b),
                "both_or_w0": eval_weight_series(etf_dfs[sym], w_both_or_w0, ws, we, do_b),
            }

    # 2. NFCI component ablation & plateau + STLFSI4 cross-verification (2004-2025)
    nfci_raw = rc.load_fred_series("NFCI")
    nfci_lag = nfci_raw.copy()
    nfci_lag.index = nfci_lag.index + pd.Timedelta(days=7)
    nfci_we = nfci_lag.reindex(we_dates, method="ffill")
    nfci_d13 = nfci_we - nfci_we.shift(13)

    stl_raw = rc.load_fred_series("STLFSI4")
    stl_lag = stl_raw.copy()
    stl_lag.index = stl_lag.index + pd.Timedelta(days=7)
    stl_we = stl_lag.reindex(we_dates, method="ffill")

    ablation_nfci: dict[str, Any] = {}
    nfci_variants = {
        "nfci_gt_0_only": (nfci_we > 0.0).astype(float).reindex(trading_days).ffill(),
        "nfci_d13_gt_025_only": (nfci_d13 > 0.25).astype(float).reindex(trading_days).ffill(),
        "nfci_prereg_0_or_025": ((nfci_we > 0.0) | (nfci_d13 > 0.25)).astype(float).reindex(trading_days).ffill(),
        "nfci_gt_-01_or_020": ((nfci_we > -0.10) | (nfci_d13 > 0.20)).astype(float).reindex(trading_days).ffill(),
        "nfci_gt_+01_or_035": ((nfci_we > 0.10) | (nfci_d13 > 0.35)).astype(float).reindex(trading_days).ffill(),
        "stlfsi4_gt_050_crosscheck": (stl_we > 0.50).astype(float).reindex(trading_days).ffill(),
        "stlfsi4_gt_100_crosscheck": (stl_we > 1.00).astype(float).reindex(trading_days).ffill(),
    }
    for vname, flg in nfci_variants.items():
        w50 = pd.Series(np.where(flg >= 0.5, 0.50, 1.0), index=trading_days)
        ablation_nfci[vname] = {
            "episodes": len(rc.count_independent_episodes(flg.loc["2004-01-02":"2025-12-31"])),
            "SOXX_22y": eval_weight_series(etf_dfs["SOXX"], w50, "2004-01-02", "2025-12-31", False),
            "XLK_22y": eval_weight_series(etf_dfs["XLK"], w50, "2004-01-02", "2025-12-31", False),
            "SPY_22y": eval_weight_series(etf_dfs["SPY"], w50, "2004-01-02", "2025-12-31", False),
            "SOXX_oos": eval_weight_series(etf_dfs["SOXX"], w50, "2015-01-02", "2025-12-31", False),
            "SPY_oos": eval_weight_series(etf_dfs["SPY"], w50, "2015-01-02", "2025-12-31", False),
        }

    # 3. DFII10 plateau check (0.50 / 0.65 / 0.75 / 0.85 / 1.00% over 126d, weekly, +1d lag)
    dfii_raw = rc.load_fred_series("DFII10")
    dfii_d = dfii_raw.reindex(trading_days, method="ffill").shift(1)
    dfii_126 = dfii_d - dfii_d.shift(126)
    plateau_dfii10: dict[str, Any] = {}
    for thr in (0.50, 0.65, 0.75, 0.85, 1.00):
        flg = (dfii_126 > thr).where(dfii_126.notna()).astype(float).reindex(we_dates).reindex(trading_days).ffill()
        w50 = pd.Series(np.where(flg >= 0.5, 0.50, 1.0), index=trading_days)
        plateau_dfii10[f"dfii10_d126_gt_{thr:.2f}"] = {
            "episodes": len(rc.count_independent_episodes(flg.loc["2004-01-02":"2025-12-31"])),
            "SOXX_22y": eval_weight_series(etf_dfs["SOXX"], w50, "2004-01-02", "2025-12-31", False),
            "XLK_22y": eval_weight_series(etf_dfs["XLK"], w50, "2004-01-02", "2025-12-31", False),
            "SPY_22y": eval_weight_series(etf_dfs["SPY"], w50, "2004-01-02", "2025-12-31", False),
            "SOXX_oos": eval_weight_series(etf_dfs["SOXX"], w50, "2015-01-02", "2025-12-31", False),
            "XLK_oos": eval_weight_series(etf_dfs["XLK"], w50, "2015-01-02", "2025-12-31", False),
        }

    # 4. P1a CapEx YoY plateau check (15% / 20% / 25% / 30% / 35% on 16-firm median, 2012-12-31..2025-12-31)
    diag_q = pd.read_csv(RAW_OUT_DIR / "xbrl_quarterly_pillars_2010_2025.csv", index_col=0, parse_dates=True)
    med_capex = diag_q["p1_med_capex_yoy"]
    plateau_p1a: dict[str, Any] = {}
    for thr in (0.15, 0.20, 0.25, 0.30, 0.35):
        flg = (med_capex > thr).where(med_capex.notna()).astype(float).reindex(trading_days).ffill()
        w50 = pd.Series(np.where(flg >= 0.5, 0.50, 1.0), index=trading_days)
        plateau_p1a[f"semi_capex_yoy_gt_{int(thr*100)}pct"] = {
            "episodes": len(rc.count_independent_episodes(flg.loc["2012-12-31":"2025-12-31"])),
            "SOXX_13y": eval_weight_series(etf_dfs["SOXX"], w50, "2012-12-31", "2025-12-31", False),
            "XLK_13y": eval_weight_series(etf_dfs["XLK"], w50, "2012-12-31", "2025-12-31", False),
            "SMH_13y": eval_weight_series(etf_dfs["SMH"], w50, "2012-12-31", "2025-12-31", False),
        }

    out = {
        "combo_22y_nfci_x_dfii10": combo_22y,
        "ablation_and_plateau_nfci": ablation_nfci,
        "plateau_dfii10": plateau_dfii10,
        "plateau_p1a_capex_yoy": plateau_p1a,
    }
    out_path = RAW_OUT_DIR / "plateau_and_combo22y_2026_12_25.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] Saved to {out_path}\n")

    print("=== 1. 22-YEAR 4-CELL COMBO: NFCI_weekly (P4b) x DFII10_weekly (P4c) ===")
    for wname in ("full_2004_2025", "is_2004_2014", "oos_2015_2025"):
        print(f"\n-- {wname} --")
        for sym in ("SOXX", "XLK", "SMH", "QQQ", "SPY"):
            v = combo_22y[wname][sym]
            bh = v["none_bh"]["stats"]
            b50 = v["both_additive_1_05_0"]
            b0 = v["both_or_w0"]
            p_b50 = f" pCE={b50['boot_ce']['p_one_sided']:.3f}" if "boot_ce" in b50 else ""
            p_b0 = f" pCE={b0['boot_ce']['p_one_sided']:.3f}" if "boot_ce" in b0 else ""
            print(f"  {sym:4s} (r={v['corr_ab']:+.3f}) | BH: C={bh['cagr']:+.4f} S={bh['sharpe']:.3f} M={bh['max_dd']:+.4f} | BOTH_1/0.5/0: C={b50['stats']['cagr']:+.4f} S={b50['stats']['sharpe']:.3f} M={b50['stats']['max_dd']:+.4f} Cal={b50['stats']['calmar']:.3f} Wt={b50['stats']['avg_weight']:.3f} dCE_C={b50['dCE_cagr']:+.4f} dCE_S={b50['dCE_sharpe']:+.3f}{p_b50} | OR_w0: C={b0['stats']['cagr']:+.4f} S={b0['stats']['sharpe']:.3f} M={b0['stats']['max_dd']:+.4f} Cal={b0['stats']['calmar']:.3f}{p_b0}")

    print("\n=== 2. NFCI ABLATION & STLFSI4 CROSS-CHECK (22Y w50) ===")
    for k, v in ablation_nfci.items():
        s, x, sp = v["SOXX_22y"], v["XLK_22y"], v["SPY_22y"]
        print(f"  {k:26s} (ep={v['episodes']:2d}) | SOXX: S={s['stats']['sharpe']:.3f} dCE_S={s['dCE_sharpe']:+.3f} M={s['stats']['max_dd']:+.4f} | XLK: S={x['stats']['sharpe']:.3f} dCE_S={x['dCE_sharpe']:+.3f} | SPY: S={sp['stats']['sharpe']:.3f} dCE_S={sp['dCE_sharpe']:+.3f} M={sp['stats']['max_dd']:+.4f} | OOS_SPY_dS={v['SPY_oos']['dCE_sharpe']:+.3f}")

    print("\n=== 3. DFII10 THRESHOLD PLATEAU (22Y w50) ===")
    for k, v in plateau_dfii10.items():
        s, x, sp = v["SOXX_22y"], v["XLK_22y"], v["SPY_22y"]
        print(f"  {k:22s} (ep={v['episodes']:2d}) | SOXX: S={s['stats']['sharpe']:.3f} dCE_S={s['dCE_sharpe']:+.3f} M={s['stats']['max_dd']:+.4f} (OOS dS={v['SOXX_oos']['dCE_sharpe']:+.3f}) | XLK: S={x['stats']['sharpe']:.3f} dCE_S={x['dCE_sharpe']:+.3f} (OOS dS={v['XLK_oos']['dCE_sharpe']:+.3f}) | SPY: S={sp['stats']['sharpe']:.3f} dCE_S={sp['dCE_sharpe']:+.3f}")

    print("\n=== 4. P1a SEMI CAPEX YOY THRESHOLD PLATEAU (2012-2025 w50) ===")
    for k, v in plateau_p1a.items():
        s, x, m = v["SOXX_13y"], v["XLK_13y"], v["SMH_13y"]
        print(f"  {k:24s} (ep={v['episodes']:2d}) | SOXX: C={s['stats']['cagr']:+.4f} S={s['stats']['sharpe']:.3f} dCE_S={s['dCE_sharpe']:+.3f} M={s['stats']['max_dd']:+.4f} | XLK: S={x['stats']['sharpe']:.3f} dCE_S={x['dCE_sharpe']:+.3f} | SMH: S={m['stats']['sharpe']:.3f} dCE_S={m['dCE_sharpe']:+.3f}")


if __name__ == "__main__":
    main()
