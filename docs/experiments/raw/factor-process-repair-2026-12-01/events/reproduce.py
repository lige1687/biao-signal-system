#!/usr/bin/env python3
"""Recheck the already viewed 2026-12-01 event studies with local inputs only."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pandas as pd

RAW = Path(__file__).resolve().parents[2]
REPO = RAW.parents[2]
HOME_DATA = Path.home() / ".lei_signal_lab"
sys.path[:0] = [str(REPO / "src"), str(RAW / "cn6-full-lit-regime-2026-12-01"),
                str(RAW / "signal-conflict-breadth-funding-vs-cn6-2026-12-01")]

import run_cn6_full_lit_study as full_old  # noqa: E402
import run_conflict_study as conflict_old  # noqa: E402
from lei_signal.copilot.signal_conflict_events import (  # noqa: E402
    evaluate_two_signal_conflict_2x2,
    event_windows,
    nonoverlapping_windows,
    summarize_state_windows,
)

INPUTS = (
    "research_ext_data/cn_futures_spot.parquet",
    "research_ext_data/cn_margin_official.parquet",
    "research_ext_data_r2/global_cross_asset.parquet",
    "research_ext_data_r2/cn_bond_yields.parquet",
    "cache/cn_macro_credit_liquidity/ext_global_signals.parquet",
    "cache/cn_macro_credit_liquidity/global_rates_fx.parquet",
    "cache/cn_macro_credit_liquidity/cn_sse_broad_etf_shares.parquet",
    "research_ext_data_r5/yf_asia_credit_r27.parquet",
    "research_ext_data_r5/cn_style_indices.parquet",
    "research_ext_data_r5/cn_all_a_delisted_daily.parquet",
    "cache/tx_amount_panel.parquet",
)
HORIZONS = (20, 60, 120)


def _sha(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _summary(window: pd.DataFrame, horizon: int) -> dict:
    result = summarize_state_windows(window, horizon=horizon, cooldown_days=20)
    kept = nonoverlapping_windows(window, horizon=horizon, cooldown_days=20)
    result["selected_windows"] = [
        {"trigger": str(day.date()), "entry": str(row.entry_session.date()),
         "exit": str(row.exit_session.date()), "r_pct": round(float(row.return_pct), 2),
         "further_drop_pct": round(float(row.further_drop_pct), 2)}
        for day, row in kept.iterrows()
    ]
    return result


def _legacy_2x2(prices: pd.Series, ice: pd.Series, high: pd.Series) -> dict:
    """Reproduce the old report's 20-session sampler, including overlapping returns."""
    result = {}
    windows = event_windows(prices, pd.Series("legacy", index=prices.index), horizon=60)
    for name, mask in {"A1_B0": ice & ~high, "A1_B1": ice & high,
                       "A0_B1": ~ice & high, "A0_B0": ~ice & ~high}.items():
        sampled = conflict_old._independent_episodes(prices, mask, cooldown=20)
        dates = pd.DatetimeIndex([episode["date"] for episode in sampled])
        valid = windows.loc[dates].dropna(subset=["return_pct"])
        returns = valid["return_pct"]
        stat = {"n": len(returns), "mean_pct": round(float(returns.mean()), 2),
                "median_pct": round(float(returns.median()), 2),
                "win_rate_pct": round(float((returns > 0).mean() * 100), 1),
                "median_dd_pct": round(float(valid["further_drop_pct"].median()), 2)}
        result[name] = {"days": int(mask.sum()), "h60": stat}
    return result


def _legacy_full_windows(prices: pd.Series, records: list[dict], horizon: int, target: str) -> dict:
    starts = pd.DatetimeIndex([record["entry_date"] for record in records])
    windows = event_windows(prices, pd.Series("full", index=prices.index), horizon=horizon)
    windows["episode_start"] = windows.index.isin(starts)
    windows = windows.loc[starts]
    result = _summary(windows, horizon)
    returns = pd.Series([record[target].get(f"ret_{horizon}d_pct") for record in records], dtype=float).dropna()
    drops = pd.Series([record[target].get(f"max_dd_{horizon}d_pct") for record in records], dtype=float).dropna()
    result["all_legacy_starts"] = {
        "trigger_dates": [str(day.date()) for day in starts], "n_mature": len(returns),
        "n_down": int((returns < 0).sum()),
        "mean_pct": round(float(returns.mean()), 2), "median_pct": round(float(returns.median()), 2),
        "median_further_drop_pct": round(float(drops.median()), 2),
    }
    mature = windows.loc[windows["mature"]]
    result["overlap_pairs"] = [
        [str(first.date()), str(later.date())]
        for first, row in mature.iterrows()
        for later, later_row in mature.loc[mature.index > first].iterrows()
        if later_row.entry_session <= row.exit_session
    ]
    result["crossed_development_cutoff"] = [
        str(day.date()) for day in mature.index[mature["exit_session"] > full_old.sc.EXPLORE_END]
    ]
    # A sparse subset contains only episode dates, so daily-window averages do not apply.
    for key in ("days", "all_days_valid_windows", "all_days_mean_pct"):
        del result[key]
    return result


def _market_defense(index: pd.DatetimeIndex) -> tuple[pd.DataFrame, pd.Series]:
    sc = full_old.sc
    w_risk = full_old._w_risk
    downside = sc.weights_from_flag(full_old.r12.b_cn_vol_live(11.0).reindex(index).ffill().fillna(1.0),
                                    index, "W", "weight")
    sse_raw = sc.b_sse(85)
    sse_start = sse_raw.index.min() + pd.Timedelta(days=100)
    weights = pd.DataFrame({
        "fxi": w_risk(sc.b_fxi(120), index, "US", "CN", "M"),
        "cnus": w_risk(sc.b_cnus(0.50), index, "CN", "CN", "M"),
        "emb": w_risk(full_old.r27.b_emb(120), index, "US", "CN", "M"),
        "dvol": downside,
        "div": w_risk(full_old.r15.b_cn_div(120), index, "CN", "CN", "M"),
        "sse": w_risk(sse_raw, index, "CN", "CN", "W").where(index >= sse_start),
    }, index=index)
    return weights, downside


def _funding_signal(index: pd.DatetimeIndex, end: str) -> pd.Series:
    tx = pd.read_parquet(HOME_DATA / "cache/tx_amount_panel.parquet")
    amount = tx.loc[:, tx.columns.str.startswith(("sh", "sz"))].apply(pd.to_numeric, errors="coerce").sum(axis=1)
    amount.index = pd.to_datetime(amount.index)
    margin = pd.read_parquet(HOME_DATA / "research_ext_data/cn_margin_official.parquet")["total_rzmre"]
    margin.index = pd.to_datetime(margin.index)
    share = (margin / (amount * 1.0961) * 100).dropna().sort_index()
    average = share.rolling(20, min_periods=15).mean()
    percentile = average.rolling(252, min_periods=120).apply(lambda x: (x <= x[-1]).mean() * 100, raw=True)
    known = percentile.le(10).astype("boolean").where(percentile.notna())
    return known.reindex(index).shift(1).loc[:end]


def run() -> dict:
    source_hashes = {name: _sha(HOME_DATA / name) for name in INPUTS}
    full_path = full_old.OUT_DIR / "cn6_full_lit_results.json"
    conflict_path = conflict_old.OUT_DIR / "conflict_study_results.json"
    full_archive = json.loads(full_path.read_text())
    conflict_archive = json.loads(conflict_path.read_text())
    sc = full_old.sc
    first, last = full_archive["data_range"]
    hs300 = sc.target("沪深300").loc[first:last]
    zz500 = sc.target("中证500").reindex(hs300.index)
    weights, downside = _market_defense(hs300.index)
    lit = weights.lt(0.999).sum(axis=1)
    available = weights.notna().sum(axis=1)
    ratio = lit / available
    full = lit.eq(available)
    legacy_events = full_old._extract_episodes(hs300, zz500.ffill(), full, lit, available, cooldown_days=20)
    if legacy_events != full_archive["episodes_full_100pct"]:
        raise ValueError("Local closes or defense reconstruction do not reproduce the archived full-light events")
    development_events = [record for record in legacy_events if record["period"] == "explore"]
    old_ranges = {"development": slice(None, sc.EXPLORE_END), "recent_already_viewed": slice(sc.HOLD_START, None)}

    breadth = pd.read_parquet(HOME_DATA / "research_ext_data_r5/cn_all_a_delisted_daily.parquet")["breadth_50_pct"]
    breadth.index = pd.to_datetime(breadth.index)
    breadth_first, breadth_last = conflict_archive["breadth_range"]
    breadth = breadth.loc[breadth_first:breadth_last]
    ice = breadth.le(18).astype("boolean").where(breadth.notna())
    high = ratio.ge(0.65)
    funding_last = conflict_archive["funding_results"]["sample_range"][-1]
    funding = _funding_signal(hs300.index, funding_last)
    funding = funding.loc[conflict_archive["funding_results"]["sample_range"][0]:]

    output = {"local_input_sha256": source_hashes, "original_artifact_sha256": {
        full_path.name: _sha(full_path), conflict_path.name: _sha(conflict_path),
    }, "first_last_session": [first, last], "breadth_first_last_session": [breadth_first, breadth_last],
        "funding_first_last_session": [str(funding.index.min().date()), str(funding.index.max().date())],
        "status": "diagnostic only, already viewed dates, original files preserved",
        "original_full_light_archive_reproduced": True, "targets": {}}

    for name, prices in (("hs300", hs300), ("zz500", zz500)):
        legacy_prices = prices.ffill() if name == "zz500" else prices
        old_px = legacy_prices.loc[:sc.EXPLORE_END].reindex(ice.dropna().loc[:sc.EXPLORE_END].index).dropna()
        legacy_2x2 = _legacy_2x2(old_px, ice.reindex(old_px.index).astype(bool), high.reindex(old_px.index))
        if [row["h60"]["n"] for row in legacy_2x2.values()] != [35, 20, 42, 142]:
            raise ValueError(f"Local inputs do not reproduce archived 35/20/42/142 sampling for {name}")
        result = {"old_full_light_daily": full_archive["regime_table"][name]["explore_2008_2023"]["regimes"]["full_100pct"],
                  "old_full_light_events": {h: _legacy_full_windows(legacy_prices, development_events, h, name)
                                            for h in HORIZONS},
                  "old_2x2": legacy_2x2, "repaired_full_light": {}, "repaired_breadth_2x2": {}, "repaired_funding_2x2": {}}
        for split, date_slice in old_ranges.items():
            target_px = prices.loc[date_slice]
            # Binary labels treat subtypes as one continuous interval whenever their test definition permits it.
            conditions = {"all_lit": full, "at_least_80": ratio.ge(0.80),
                          "at_least_80_mild_vol": ratio.ge(0.80) & downside.gt(0.75)}
            result["repaired_full_light"][split] = {}
            for label, signal in conditions.items():
                state = signal.map({True: label, False: "other"})
                result["repaired_full_light"][split][label] = {}
                for horizon in HORIZONS:
                    windows = event_windows(target_px, state, horizon=horizon)
                    result["repaired_full_light"][split][label][horizon] = _summary(windows.loc[windows["state"].eq(label)], horizon)
            breadth_px = prices.loc[breadth_first:breadth_last].loc[date_slice]
            result["repaired_breadth_2x2"][split] = {
                horizon: evaluate_two_signal_conflict_2x2(breadth_px, ice, high, horizon=horizon)
                for horizon in HORIZONS
            }
        funding_px = prices.loc[funding.index.min():funding_last]
        result["repaired_funding_2x2"] = {horizon: evaluate_two_signal_conflict_2x2(funding_px, funding, high, horizon=horizon)
                                         for horizon in HORIZONS}
        output["targets"][name] = result
    return output


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, separators=(",", ":"), allow_nan=False))
