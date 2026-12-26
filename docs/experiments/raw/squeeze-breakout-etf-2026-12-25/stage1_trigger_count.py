#!/usr/bin/env python3
"""Stage 1 Pre-Check Hard Gate: Squeeze + Strong-Pause Box Breakout Trigger Counter.

Implements the pre-fixed Stage 1 signal specification (§4.1) and hard gate (§5)
without any parameter relaxation or Stage 2 backtesting.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

WARMUP_BARS = 275
GATE_START_DATE = "2016-08-24"
GATE_END_DATE = "2026-09-07"
OOS_START_DATE = "2022-01-01"

STAGE1_THRESHOLDS = {
    "total_broad_base_10y": 30,
    "a_share_broad_base_10y": 15,
    "oos_broad_base": 10,
}

FUNNEL_STEPS = [
    "squeeze_setup",
    "plus_box_amp",
    "plus_strong_pause",
    "plus_breakout_close",
    "plus_volume_ok",
    "plus_positive_trend",
    "plus_negative_restraint",
]


def _extract_date_series(df: pd.DataFrame) -> pd.Series:
    if "date" in df.columns:
        raw = df["date"]
    else:
        raw = df.index
    return pd.Series(pd.to_datetime(raw), index=df.index).dt.strftime("%Y-%m-%d")


def load_ohlcv_dataframe(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path) if path.suffix.lower() == ".csv" else pd.read_parquet(path)
    out = df.copy()
    out["date"] = _extract_date_series(out).to_numpy()
    out = out.reset_index(drop=True)
    return out


def adjust_split_volume(df: pd.DataFrame, ticker: str) -> pd.DataFrame:
    """Adjust pre-split unadjusted share volume for split-consistent qfq prices.

    For 513100.SS (1:5 split on 2022-01-13), multiplies volume by 5.0 where date < "2022-01-13".
    """
    out = df.copy()
    if "date" not in out.columns:
        out["date"] = _extract_date_series(out).to_numpy()
    else:
        out["date"] = pd.Series(pd.to_datetime(out["date"]), index=out.index).dt.strftime("%Y-%m-%d")
    out["volume"] = out["volume"].astype(float)
    if ticker == "513100.SS":
        mask = out["date"] < "2022-01-13"
        out.loc[mask, "volume"] = out.loc[mask, "volume"] * 5.0
    return out


def _empirical_mid_rank_pctl(values: np.ndarray, window: int) -> np.ndarray:
    """Compute trailing empirical mid-rank percentile over `window` valid values."""
    n = len(values)
    out = np.full(n, np.nan, dtype=float)
    for idx in range(window - 1, n):
        win = values[idx - window + 1 : idx + 1]
        if np.isnan(win).any():
            continue
        cur = win[-1]
        less = np.sum(win < cur)
        equal = np.sum(win == cur)
        out[idx] = (less + 0.5 * equal) / float(window)
    return out


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    if len(tr) > 0:
        tr.iloc[0] = np.nan
    return tr


def compute_stage1_signals(df: pd.DataFrame) -> pd.DataFrame:
    """Compute §4.1 indicators and signal columns strictly without lookahead."""
    out = df.copy().reset_index(drop=True)
    if "date" not in out.columns:
        out["date"] = _extract_date_series(df).to_numpy()
    else:
        out["date"] = pd.Series(pd.to_datetime(out["date"]), index=out.index).dt.strftime("%Y-%m-%d")

    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)
    volume = out["volume"].astype(float)

    if (high < low).any():
        raise ValueError("Invalid OHLC bars: high < low detected")

    # 1. Bollinger Bandwidth historical low-percentile squeeze
    valid_close = np.isfinite(close) & (close > 0.0)
    clean_close = close.where(valid_close, np.nan)
    mb = clean_close.rolling(20, min_periods=20).mean()
    sd = clean_close.rolling(20, min_periods=20).std(ddof=0)
    bbw = pd.Series(
        np.where((mb > 0.0) & np.isfinite(mb) & np.isfinite(sd), 4.0 * sd / mb, np.nan),
        index=out.index,
        dtype=float,
    )
    bbw_pctl = pd.Series(
        _empirical_mid_rank_pctl(bbw.to_numpy(dtype=float), 252),
        index=out.index,
        dtype=float,
    )
    squeeze_on = (bbw_pctl <= 0.20).fillna(False)
    squeeze_count_5 = squeeze_on.astype(int).shift(1).rolling(5, min_periods=5).sum()
    bbw_pctl_prev = bbw_pctl.shift(1)
    squeeze_setup = (
        (squeeze_count_5 >= 3) & (bbw_pctl_prev <= 0.25)
    ).fillna(False)

    # 2. Strong-pause box (prior 20 completed bars [t-20 : t])
    box_high = high.shift(1).rolling(20, min_periods=20).max()
    box_low = low.shift(1).rolling(20, min_periods=20).min()
    box_amp = pd.Series(
        np.where(
            np.isfinite(box_high) & np.isfinite(box_low) & (box_low > 0.0),
            (box_high - box_low) / box_low,
            np.nan,
        ),
        index=out.index,
        dtype=float,
    )
    prior_252_high = high.shift(1).rolling(252, min_periods=252).max()
    strong_pause = (
        np.isfinite(box_low)
        & np.isfinite(prior_252_high)
        & (prior_252_high > 0.0)
        & (box_low >= 0.85 * prior_252_high)
    )

    # 3. Fresh close breakout + volume confirmation
    breakout_close = (
        np.isfinite(close)
        & np.isfinite(box_high)
        & np.isfinite(close.shift(1))
        & np.isfinite(box_high.shift(1))
        & (close > box_high)
        & (close.shift(1) <= box_high.shift(1))
    )

    valid_vol = np.isfinite(volume) & (volume > 0.0)
    prior20_vol_min = volume.shift(1).rolling(20, min_periods=20).min()
    prior20_vol_mean = volume.shift(1).rolling(20, min_periods=20).mean()
    volume_ok = (
        valid_vol
        & np.isfinite(prior20_vol_min)
        & (prior20_vol_min > 0.0)
        & np.isfinite(prior20_vol_mean)
        & (prior20_vol_mean > 0.0)
        & (volume >= 1.5 * prior20_vol_mean)
    ).fillna(False)

    # 4. Dual-sided structural filter
    sma_120 = clean_close.rolling(120, min_periods=120).mean()
    close_lag_120 = clean_close.shift(120)
    positive_trend_filter = (
        np.isfinite(clean_close)
        & np.isfinite(sma_120)
        & np.isfinite(close_lag_120)
        & (clean_close > sma_120)
        & (clean_close > close_lag_120)
    ).fillna(False)

    tr = _true_range(high, low, clean_close)
    atr20 = tr.rolling(20, min_periods=20).mean()
    atr20_pct = pd.Series(
        np.where(
            np.isfinite(atr20) & np.isfinite(clean_close) & (clean_close > 0.0),
            atr20 / clean_close,
            np.nan,
        ),
        index=out.index,
        dtype=float,
    )
    atr20_pct_pctl = pd.Series(
        _empirical_mid_rank_pctl(atr20_pct.to_numpy(dtype=float), 252),
        index=out.index,
        dtype=float,
    )
    atr20_pct_pctl_prev = atr20_pct_pctl.shift(1)
    box_amp_ok = (np.isfinite(box_amp) & (box_amp <= 0.12)).fillna(False)

    negative_vol_restraint = (
        np.isfinite(atr20_pct_pctl_prev)
        & (atr20_pct_pctl_prev <= 0.80)
        & box_amp_ok
        & np.isfinite(bbw_pctl_prev)
        & (bbw_pctl_prev <= 0.25)
    ).fillna(False)

    warmup_ok = pd.Series(np.arange(len(out)) >= WARMUP_BARS, index=out.index, dtype=bool)
    signal = (
        warmup_ok
        & squeeze_setup
        & box_amp_ok
        & strong_pause
        & breakout_close
        & volume_ok
        & positive_trend_filter
        & negative_vol_restraint
    ).astype(bool)

    out["bbw"] = bbw
    out["bbw_pctl"] = bbw_pctl
    out["squeeze_on"] = squeeze_on.astype(bool)
    out["squeeze_setup"] = squeeze_setup.astype(bool)
    out["box_high"] = box_high
    out["box_low"] = box_low
    out["box_amp"] = box_amp
    out["strong_pause"] = strong_pause.astype(bool)
    out["breakout_close"] = breakout_close.astype(bool)
    out["volume_ok"] = volume_ok.astype(bool)
    out["positive_trend_filter"] = positive_trend_filter.astype(bool)
    out["negative_vol_restraint"] = negative_vol_restraint.astype(bool)
    out["atr20_pct_pctl_prev"] = atr20_pct_pctl_prev
    out["sma120"] = sma_120
    out["warmup_ok"] = warmup_ok
    out["signal"] = signal
    return out


def evaluate_stage1_gate(gate_summary: dict[str, Any]) -> dict[str, Any]:
    """Evaluate pre-fixed §5 Stage 1 minimum broad-base trigger thresholds."""
    total_val = int(gate_summary["total_broad_base_10y"])
    a_share_val = int(gate_summary["a_share_broad_base_10y"])
    oos_val = int(gate_summary["oos_broad_base"])

    checks = {
        "total_broad_base_10y": {
            "actual": total_val,
            "required_min": STAGE1_THRESHOLDS["total_broad_base_10y"],
            "passed": total_val >= STAGE1_THRESHOLDS["total_broad_base_10y"],
        },
        "a_share_broad_base_10y": {
            "actual": a_share_val,
            "required_min": STAGE1_THRESHOLDS["a_share_broad_base_10y"],
            "passed": a_share_val >= STAGE1_THRESHOLDS["a_share_broad_base_10y"],
        },
        "oos_broad_base": {
            "actual": oos_val,
            "required_min": STAGE1_THRESHOLDS["oos_broad_base"],
            "passed": oos_val >= STAGE1_THRESHOLDS["oos_broad_base"],
        },
    }
    passed = all(c["passed"] for c in checks.values())
    return {
        "passed": passed,
        "status": "PASS" if passed else "FAIL",
        "checks": checks,
    }


def _compute_funnel(frame: pd.DataFrame) -> dict[str, int]:
    s1 = frame["squeeze_setup"]
    s2 = s1 & (frame["box_amp"] <= 0.12).fillna(False)
    s3 = s2 & frame["strong_pause"]
    s4 = s3 & frame["breakout_close"]
    s5 = s4 & frame["volume_ok"]
    s6 = s5 & frame["positive_trend_filter"]
    s7 = s6 & frame["negative_vol_restraint"]
    no_squeeze_breakout = (
        (frame["box_amp"] <= 0.12).fillna(False)
        & frame["strong_pause"]
        & frame["breakout_close"]
        & frame["volume_ok"]
        & frame["positive_trend_filter"]
        & frame["negative_vol_restraint"]
    )
    return {
        "evaluable_bars": int(len(frame)),
        "squeeze_setup": int(s1.sum()),
        "plus_box_amp": int(s2.sum()),
        "plus_strong_pause": int(s3.sum()),
        "plus_breakout_close": int(s4.sum()),
        "plus_volume_ok": int(s5.sum()),
        "plus_positive_trend": int(s6.sum()),
        "plus_negative_restraint": int(s7.sum()),
        "no_squeeze_breakout_diagnostic": int(no_squeeze_breakout.sum()),
    }


def run_stage1(repo: Path, manifest_path: Path, output_path: Path) -> dict[str, Any]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    breadth_path = repo / manifest["supplemental_breadth"]["path"]
    breadth_df = pd.read_parquet(breadth_path)
    breadth_dates = pd.Series(pd.to_datetime(breadth_df.index)).dt.strftime("%Y-%m-%d").to_numpy()
    breadth_b200 = dict(zip(breadth_dates, breadth_df["b200"].astype(float).tolist()))

    per_ticker: list[dict[str, Any]] = []
    market_10y: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "in_sample": 0, "oos": 0})
    broad_10y_by_year: dict[str, int] = defaultdict(int)
    a_share_broad_10y_by_year: dict[str, int] = defaultdict(int)

    broad_funnel_10y = {k: 0 for k in ["evaluable_bars", *FUNNEL_STEPS, "no_squeeze_breakout_diagnostic"]}
    a_share_broad_funnel_10y = {k: 0 for k in ["evaluable_bars", *FUNNEL_STEPS, "no_squeeze_breakout_diagnostic"]}

    for entry in manifest["datasets"]:
        ticker = entry["ticker"]
        market = entry["market"]
        category = entry["category"]
        in_gate = bool(entry["in_stage1_broad_gate"])

        raw_df = load_ohlcv_dataframe(repo / entry["path"])
        adj_df = adjust_split_volume(raw_df, ticker)
        sig_df = compute_stage1_signals(adj_df)

        eval_full = sig_df[sig_df["warmup_ok"]].copy()
        eval_10y = eval_full[
            (eval_full["date"] >= GATE_START_DATE) & (eval_full["date"] <= GATE_END_DATE)
        ].copy()
        eval_10y_is = eval_10y[eval_10y["date"] < OOS_START_DATE]
        eval_10y_oos = eval_10y[eval_10y["date"] >= OOS_START_DATE]

        trig_10y = eval_10y[eval_10y["signal"]]
        trig_full = eval_full[eval_full["signal"]]

        by_year_10y: dict[str, int] = defaultdict(int)
        trigger_events_10y: list[dict[str, Any]] = []
        for _, row in trig_10y.iterrows():
            d = str(row["date"])
            y = d[:4]
            by_year_10y[y] += 1
            if in_gate:
                broad_10y_by_year[y] += 1
                if market == "A_SHARE":
                    a_share_broad_10y_by_year[y] += 1
            ev: dict[str, Any] = {
                "date": d,
                "split": "OOS" if d >= OOS_START_DATE else "IS",
                "close": round(float(row["close"]), 4),
                "box_high": round(float(row["box_high"]), 4),
                "box_low": round(float(row["box_low"]), 4),
                "box_amp": round(float(row["box_amp"]), 4),
                "bbw_pctl_prev": round(float(sig_df.loc[row.name - 1, "bbw_pctl"]), 4),
                "atr20_pct_pctl_prev": round(float(row["atr20_pct_pctl_prev"]), 4),
            }
            if market in {"A_SHARE", "HK_QDII", "US_QDII"}:
                ev["b200_diag"] = round(breadth_b200[d], 4) if d in breadth_b200 else None
            trigger_events_10y.append(ev)

        by_year_full: dict[str, int] = defaultdict(int)
        for _, row in trig_full.iterrows():
            by_year_full[str(row["date"])[:4]] += 1

        funnel_10y = _compute_funnel(eval_10y)
        if in_gate:
            for k, v in funnel_10y.items():
                broad_funnel_10y[k] += v
                if market == "A_SHARE":
                    a_share_broad_funnel_10y[k] += v

        count_10y = int(len(trig_10y))
        count_10y_is = int(eval_10y_is["signal"].sum())
        count_10y_oos = int(eval_10y_oos["signal"].sum())
        count_full = int(len(trig_full))
        count_full_is = int((eval_full["signal"] & (eval_full["date"] < OOS_START_DATE)).sum())
        count_full_oos = int((eval_full["signal"] & (eval_full["date"] >= OOS_START_DATE)).sum())

        if in_gate:
            market_10y[market]["total"] += count_10y
            market_10y[market]["in_sample"] += count_10y_is
            market_10y[market]["oos"] += count_10y_oos

        per_ticker.append({
            "ticker": ticker,
            "name": entry["name"],
            "market": market,
            "category": category,
            "in_stage1_broad_gate": in_gate,
            "raw_start_date": entry["start_date"],
            "raw_end_date": entry["end_date"],
            "evaluable_start_10y": str(eval_10y["date"].iloc[0]) if len(eval_10y) > 0 else None,
            "evaluable_end_10y": str(eval_10y["date"].iloc[-1]) if len(eval_10y) > 0 else None,
            "window_10y": {
                "total": count_10y,
                "in_sample": count_10y_is,
                "oos": count_10y_oos,
                "by_year": dict(sorted(by_year_10y.items())),
                "funnel": funnel_10y,
                "triggers": trigger_events_10y,
            },
            "supplemental_full_history": {
                "evaluable_bars": int(len(eval_full)),
                "evaluable_start": str(eval_full["date"].iloc[0]) if len(eval_full) > 0 else None,
                "evaluable_end": str(eval_full["date"].iloc[-1]) if len(eval_full) > 0 else None,
                "total": count_full,
                "in_sample": count_full_is,
                "oos": count_full_oos,
                "by_year": dict(sorted(by_year_full.items())),
            },
        })

    gate_summary = {
        "total_broad_base_10y": sum(t["window_10y"]["total"] for t in per_ticker if t["in_stage1_broad_gate"]),
        "a_share_broad_base_10y": sum(
            t["window_10y"]["total"]
            for t in per_ticker
            if t["in_stage1_broad_gate"] and t["market"] == "A_SHARE"
        ),
        "oos_broad_base": sum(t["window_10y"]["oos"] for t in per_ticker if t["in_stage1_broad_gate"]),
        "in_sample_broad_base_10y": sum(
            t["window_10y"]["in_sample"] for t in per_ticker if t["in_stage1_broad_gate"]
        ),
    }
    gate_result = evaluate_stage1_gate(gate_summary)

    sector_summary_10y = {
        "a_share_sector_total": sum(t["window_10y"]["total"] for t in per_ticker if t["category"] == "sector" and t["market"] == "A_SHARE"),
        "a_share_sector_oos": sum(t["window_10y"]["oos"] for t in per_ticker if t["category"] == "sector" and t["market"] == "A_SHARE"),
        "us_sector_total": sum(t["window_10y"]["total"] for t in per_ticker if t["category"] == "sector" and t["market"] == "US"),
        "us_sector_oos": sum(t["window_10y"]["oos"] for t in per_ticker if t["category"] == "sector" and t["market"] == "US"),
    }
    hk_proxy_summary_10y = {
        t["ticker"]: {
            "total": t["window_10y"]["total"],
            "in_sample": t["window_10y"]["in_sample"],
            "oos": t["window_10y"]["oos"],
        }
        for t in per_ticker
        if t["category"] == "index_proxy"
    }

    result = {
        "schema_version": "squeeze-breakout-stage1-results/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "gate_window": [GATE_START_DATE, GATE_END_DATE],
        "oos_start": OOS_START_DATE,
        "warmup_bars": WARMUP_BARS,
        "gate_summary": gate_summary,
        "gate_result": gate_result,
        "broad_base_10y_by_market": dict(market_10y),
        "broad_base_10y_by_year": dict(sorted(broad_10y_by_year.items())),
        "a_share_broad_10y_by_year": dict(sorted(a_share_broad_10y_by_year.items())),
        "broad_base_10y_funnel": broad_funnel_10y,
        "a_share_broad_10y_funnel": a_share_broad_funnel_10y,
        "sector_summary_10y": sector_summary_10y,
        "hk_index_proxy_summary_10y": hk_proxy_summary_10y,
        "supplemental_full_history_summary": {
            "broad_base_total": sum(t["supplemental_full_history"]["total"] for t in per_ticker if t["in_stage1_broad_gate"]),
            "a_share_broad_total": sum(
                t["supplemental_full_history"]["total"]
                for t in per_ticker
                if t["in_stage1_broad_gate"] and t["market"] == "A_SHARE"
            ),
            "sector_total": sum(t["supplemental_full_history"]["total"] for t in per_ticker if t["category"] == "sector"),
        },
        "per_ticker": per_ticker,
    }
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default_repo = Path(__file__).resolve().parents[4]
    default_dir = Path(__file__).resolve().parent
    parser.add_argument("--repo", type=Path, default=default_repo)
    parser.add_argument("--manifest", type=Path, default=default_dir / "dataset_manifest.json")
    parser.add_argument("--output", type=Path, default=default_dir / "stage1_results.json")
    args = parser.parse_args()

    res = run_stage1(args.repo, args.manifest, args.output)
    print(f"Stage 1 Gate: {res['gate_result']['status']}")
    print("Gate summary:", json.dumps(res["gate_summary"], ensure_ascii=False))
    print("By market (10y broad):", json.dumps(res["broad_base_10y_by_market"], ensure_ascii=False))
    print("Sector 10y:", json.dumps(res["sector_summary_10y"], ensure_ascii=False))
    print("HK proxy 10y:", json.dumps(res["hk_index_proxy_summary_10y"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
