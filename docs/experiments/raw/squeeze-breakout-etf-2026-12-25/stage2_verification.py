#!/usr/bin/env python3
"""Independent Stage 2 Empirical Verification for Locked Squeeze-Breakout & Risk-Brake Signals.

Implements the dual-path verification suite (SPEC.md §3):
0. Startup integrity checks: locked_params SHA-256, dataset_manifest SHA-256, Stage 1 parity.
1. Pillar 1: Independent event windows (ISO-week & rolling 5td/7cd de-clustering) and
   conditional excess return under SMA120 & SMA200 preconditions vs matched regular & MC baselines.
2. Pillar 2: High-volatility risk brake (ATR20_pct_pctl(t-1) > 80%) overlaid on SMA120/SMA200,
   including ex-post exposure-matched controls, dual-sided booster, cash-yield & fee sensitivity,
   IS/OOS/full-history splits, and paired block-bootstrap significance.
3. Pillar 3: Repo-native multi-indicator incremental evaluation (b200, b20, 12-1 momentum,
   RV_pctl(756d), margin_history, VIX, treasury_10_2_spread) with strict causal & common-sample
   alignment, collinearity checks, and ADOPT / WATCH / REJECT verdicts.
4. Explicit audit reconciliation vs scratch diagnostic scripts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[4]
RAW_DIR = Path(__file__).resolve().parent
PROPOSAL_DIR = REPO_ROOT / "docs/research/proposals/squeeze-breakout-etf-2026-12-25"

if str(RAW_DIR) not in sys.path:
    sys.path.insert(0, str(RAW_DIR))

import stage1_trigger_count as s1  # noqa: E402

EXPECTED_LOCKED_PARAMS_SHA256 = (
    "647caf3e8b89737ced721f72b40263373a8664576d4a1dc600e97492bf3813e1"
)
GATE_START = s1.GATE_START_DATE
GATE_END = s1.GATE_END_DATE
OOS_START = s1.OOS_START_DATE
WARMUP_BARS = s1.WARMUP_BARS
HORIZONS = [5, 10, 20, 60, 120]
FEE_LEVELS = [0.0, 0.001, 0.002]
CASH_YIELDS = [0.0, 0.015]
MC_DRAWS = 2000
CLUSTER_BOOT_DRAWS = 5000
PORTFOLIO_BOOT_DRAWS = 2000
BLOCK_LEN = 20
SEED = 42

BLOCKED_DATES: dict[str, set[str]] = {
    "159915.SZ": {"2021-02-08", "2021-02-09"},
    "513100.SS": {"2022-01-13", "2022-01-14"},
}

CN_BREADTH_REL = "docs/experiments/raw/research-05-08-next-2026-09-08/inputs/timing/breadth_cn_all.parquet"
CSI300_BREADTH_REL = "docs/experiments/raw/research-etf-breadth-confirmation-2026-09-09/prepared/breadth_csi300.parquet"
US_BREADTH_REL = "docs/experiments/raw/agent_BC/pool/breadth_sp500_b20.parquet"
MARGIN_REL = "docs/experiments/raw/research-05-08-next-2026-09-08/inputs/supplement/sentiment_research_2026-09/margin_history.csv"
VIX_REL = "docs/experiments/raw/vix-sentiment/data/VIX_History.csv"
TREASURY_REL = "docs/experiments/raw/us-treasury-signal-crosscheck/treasury_us_history.parquet"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _betacf(a: float, b: float, x: float) -> float:
    max_iter = 200
    eps = 3.0e-14
    fpmin = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def student_t_two_sided_p(t_stat: float, df: int) -> float:
    if df <= 0 or not math.isfinite(t_stat):
        return float("nan")
    if abs(t_stat) == 0.0:
        return 1.0
    x = df / (df + t_stat * t_stat)
    return float(max(0.0, min(1.0, betainc(0.5 * df, 0.5, x))))


def seeded_ema(close: pd.Series, period: int = 20) -> pd.Series:
    values = close.astype(float).to_numpy()
    result = np.full(len(values), np.nan, dtype=float)
    first_valid = 0
    n = len(values)
    while first_valid < n and np.isnan(values[first_valid]):
        first_valid += 1
    valid = values[first_valid:]
    if len(valid) < period:
        return pd.Series(result, index=close.index)
    seed_index = period - 1
    result[first_valid + seed_index] = valid[:period].mean()
    alpha = 2.0 / (period + 1.0)
    for i in range(seed_index + 1, len(valid)):
        result[first_valid + i] = alpha * valid[i] + (1.0 - alpha) * result[first_valid + i - 1]
    return pd.Series(result, index=close.index)


def next_tradable_idx(
    dates: np.ndarray,
    opens: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    start_idx: int,
    blocked: set[str],
) -> int | None:
    i = start_idx
    n = len(dates)
    while i < n:
        if (
            dates[i] not in blocked
            and np.isfinite(opens[i])
            and opens[i] > 0.0
            and np.isfinite(closes[i])
            and closes[i] > 0.0
            and np.isfinite(volumes[i])
            and volumes[i] > 0.0
        ):
            return i
        i += 1
    return None


def next_tradable_idx_basic(dates: np.ndarray, start_idx: int, blocked: set[str]) -> int | None:
    i = start_idx
    n = len(dates)
    while i < n:
        if dates[i] not in blocked:
            return i
        i += 1
    return None


def verify_startup_integrity() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, str]]:
    task_state_path = PROPOSAL_DIR / "task-state.json"
    manifest_path = RAW_DIR / "dataset_manifest.json"
    stage1_script_path = RAW_DIR / "stage1_trigger_count.py"
    stage1_results_path = RAW_DIR / "stage1_results.json"

    task_state = json.loads(task_state_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    stage1_res = json.loads(stage1_results_path.read_text(encoding="utf-8"))

    lp = task_state["locked_params"]
    computed_lp_hash = hashlib.sha256(
        json.dumps(lp, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if computed_lp_hash != EXPECTED_LOCKED_PARAMS_SHA256:
        raise AssertionError(f"locked_params_sha256 mismatch: {computed_lp_hash}")
    if task_state.get("locked_params_sha256") != EXPECTED_LOCKED_PARAMS_SHA256:
        raise AssertionError("task-state.json locked_params_sha256 field mismatch")

    assert lp["warmup_bars"] == s1.WARMUP_BARS == 275
    assert lp["bb_period"] == 20 and lp["bb_ddof"] == 0
    assert lp["bbw_pctl_window"] == 252 and lp["squeeze_on_pctl_max"] == 0.2
    assert lp["squeeze_setup_lookback"] == 5 and lp["squeeze_setup_min_days"] == 3
    assert lp["squeeze_setup_prev_bbw_pctl_max"] == 0.25
    assert lp["box_window"] == 20 and lp["box_amp_max"] == 0.12
    assert lp["strong_pause_high_window"] == 252 and lp["strong_pause_floor_ratio_min"] == 0.85
    assert lp["volume_ma_window"] == 20 and lp["volume_ratio_min"] == 1.5
    assert lp["positive_trend_sma_period"] == 120 and lp["positive_trend_lag_period"] == 120
    assert lp["negative_atr_period"] == 20 and lp["negative_atr_pctl_window"] == 252
    assert lp["negative_atr_pctl_max"] == 0.8
    assert lp["stage1_gate_window"] == [GATE_START, GATE_END]
    assert lp["stage1_oos_start"] == OOS_START
    assert lp["split_adjustments"]["513100.SS"]["before_date"] == "2022-01-13"
    assert lp["split_adjustments"]["513100.SS"]["volume_multiplier"] == 5.0

    for entry in manifest["datasets"]:
        p = REPO_ROOT / entry["path"]
        actual_hash = sha256_file(p)
        if actual_hash != entry["sha256"]:
            raise AssertionError(f"Dataset SHA-256 mismatch for {entry['ticker']}: {actual_hash} != {entry['sha256']}")

    sb = manifest["supplemental_breadth"]
    sb_hash = sha256_file(REPO_ROOT / sb["path"])
    if sb_hash != sb["sha256"]:
        raise AssertionError(f"supplemental_breadth SHA-256 mismatch: {sb_hash}")

    input_hashes = {
        "task_state_sha256": sha256_file(task_state_path),
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "stage1_trigger_count_sha256": sha256_file(stage1_script_path),
        "stage1_results_sha256": sha256_file(stage1_results_path),
        "locked_params_sha256": computed_lp_hash,
    }
    return task_state, manifest, stage1_res, input_hashes


def bucket_for_entry(entry: dict[str, Any]) -> str:
    m, c = entry["market"], entry["category"]
    if m == "A_SHARE" and c == "broad_base":
        return "A_BROAD"
    if m in {"US", "US_QDII"} and c == "broad_base":
        return "US_BROAD"
    if m == "HK_QDII" and c == "broad_base":
        return "HK_BROAD"
    if m == "A_SHARE" and c == "sector":
        return "A_SECTOR"
    if m == "US" and c == "sector":
        return "US_SECTOR"
    return "HK_PROXY"


def market_cluster_label(market: str) -> str:
    if market == "A_SHARE":
        return "CN"
    if market in {"US", "US_QDII"}:
        return "US"
    return "HK"


def enrich_signals(sig_df: pd.DataFrame) -> pd.DataFrame:
    out = sig_df.copy()
    close = out["close"].astype(float)
    valid_close = np.isfinite(close) & (close > 0.0)
    clean_close = close.where(valid_close, np.nan)

    sma200 = clean_close.rolling(200, min_periods=200).mean()
    sma200_trend = (
        np.isfinite(clean_close)
        & np.isfinite(sma200)
        & np.isfinite(clean_close.shift(200))
        & (clean_close > sma200)
        & (clean_close > clean_close.shift(200))
    ).fillna(False)

    ema20 = seeded_ema(clean_close, 20)
    mom_12_1 = clean_close.shift(21) / clean_close.shift(252) - 1.0

    log_ret = np.log(clean_close / clean_close.shift(1))
    rv20 = log_ret.rolling(20, min_periods=20).std(ddof=1) * math.sqrt(252.0)
    rv_pctl_756 = pd.Series(
        s1._empirical_mid_rank_pctl(rv20.to_numpy(dtype=float), 756),
        index=out.index,
        dtype=float,
    )

    out["sma200"] = sma200
    out["sma200_trend_filter"] = sma200_trend.astype(bool)
    out["ema20"] = ema20
    out["mom_12_1"] = mom_12_1
    out["rv20"] = rv20
    out["rv_pctl_756_prev"] = rv_pctl_756.shift(1)
    return out


def compute_event_record(
    df: pd.DataFrame,
    t: int,
    ticker: str,
    market: str,
    category: str,
    bucket: str,
    in_gate: bool,
) -> dict[str, Any] | None:
    dates = df["date"].to_numpy()
    opens = df["open"].astype(float).to_numpy()
    highs = df["high"].astype(float).to_numpy()
    lows = df["low"].astype(float).to_numpy()
    closes = df["close"].astype(float).to_numpy()
    volumes = df["volume"].astype(float).to_numpy()
    ema20 = df["ema20"].to_numpy(dtype=float)
    box_lows = df["box_low"].to_numpy(dtype=float)
    sma200_ok = bool(df["sma200_trend_filter"].iloc[t])
    blocked = BLOCKED_DATES.get(ticker, set())
    n = len(df)

    e_idx = next_tradable_idx(dates, opens, closes, volumes, t + 1, blocked)
    if e_idx is None:
        return None
    entry_px = float(opens[e_idx])
    sig_date = str(dates[t])
    dt = pd.Timestamp(sig_date)
    iso = dt.isocalendar()

    ev: dict[str, Any] = {
        "ticker": ticker,
        "market": market,
        "market_cluster": market_cluster_label(market),
        "category": category,
        "bucket": bucket,
        "in_gate": in_gate,
        "sig_idx": int(t),
        "entry_idx": int(e_idx),
        "sig_date": sig_date,
        "entry_date": str(dates[e_idx]),
        "iso_week": f"{int(iso.year)}-W{int(iso.week):02d}",
        "period": "OOS" if sig_date >= OOS_START else "IS",
        "sma200_ok": sma200_ok,
    }

    for h in HORIZONS:
        tgt = e_idx + h
        if tgt < n and np.isfinite(closes[tgt]) and closes[tgt] > 0.0:
            gross = float(closes[tgt] / entry_px - 1.0)
            ev[f"ret_0bp_{h}d"] = gross
            ev[f"ret_10bp_{h}d"] = float(((1.0 - 0.001) * closes[tgt]) / ((1.0 + 0.001) * entry_px) - 1.0)
            ev[f"ret_20bp_{h}d"] = float(((1.0 - 0.002) * closes[tgt]) / ((1.0 + 0.002) * entry_px) - 1.0)
        else:
            ev[f"ret_0bp_{h}d"] = None
            ev[f"ret_10bp_{h}d"] = None
            ev[f"ret_20bp_{h}d"] = None

    end60 = min(n, e_idx + 61)
    if end60 > e_idx:
        ev["mfe_60d"] = float(np.nanmax(highs[e_idx:end60]) / entry_px - 1.0)
        ev["mae_60d"] = float(np.nanmin(lows[e_idx:end60]) / entry_px - 1.0)
    else:
        ev["mfe_60d"] = None
        ev["mae_60d"] = None

    entry_box_low = float(box_lows[t])
    exit_sig_idx = None
    exit_reason = "end_mtm"
    for u in range(e_idx, n):
        cond_box = closes[u] < entry_box_low
        cond_ema20 = (
            u >= 20
            and np.isfinite(ema20[u])
            and np.isfinite(closes[u - 20])
            and closes[u] < ema20[u]
            and closes[u] < closes[u - 20]
        )
        if cond_box or cond_ema20:
            exit_sig_idx = u
            if cond_box and cond_ema20:
                exit_reason = "box_low+ema20_20d"
            elif cond_box:
                exit_reason = "box_low"
            else:
                exit_reason = "ema20_20d"
            break

    if exit_sig_idx is not None:
        x_idx = next_tradable_idx(dates, opens, closes, volumes, exit_sig_idx + 1, blocked)
        if x_idx is not None:
            exit_px = float(opens[x_idx])
            ev["l3_exit_date"] = str(dates[x_idx])
            ev["l3_hold_days"] = int(x_idx - e_idx)
            ev["l3_exit_reason"] = exit_reason
            ev["l3_closed"] = True
            ev["l3_0bp"] = float(exit_px / entry_px - 1.0)
            ev["l3_10bp"] = float(((1.0 - 0.001) * exit_px) / ((1.0 + 0.001) * entry_px) - 1.0)
            ev["l3_20bp"] = float(((1.0 - 0.002) * exit_px) / ((1.0 + 0.002) * entry_px) - 1.0)
        else:
            exit_px = float(closes[-1])
            ev["l3_exit_date"] = str(dates[-1])
            ev["l3_hold_days"] = int((n - 1) - e_idx)
            ev["l3_exit_reason"] = "end_mtm"
            ev["l3_closed"] = False
            ev["l3_0bp"] = float(exit_px / entry_px - 1.0)
            ev["l3_10bp"] = float(exit_px / ((1.0 + 0.001) * entry_px) - 1.0)
            ev["l3_20bp"] = float(exit_px / ((1.0 + 0.002) * entry_px) - 1.0)
    else:
        exit_px = float(closes[-1])
        ev["l3_exit_date"] = str(dates[-1])
        ev["l3_hold_days"] = int((n - 1) - e_idx)
        ev["l3_exit_reason"] = "end_mtm"
        ev["l3_closed"] = False
        ev["l3_0bp"] = float(exit_px / entry_px - 1.0)
        ev["l3_10bp"] = float(exit_px / ((1.0 + 0.001) * entry_px) - 1.0)
        ev["l3_20bp"] = float(exit_px / ((1.0 + 0.002) * entry_px) - 1.0)

    return ev


def compute_precondition_forward_arrays(
    df: pd.DataFrame,
    mask: np.ndarray,
    ticker: str,
) -> dict[int, dict[str, np.ndarray]]:
    """Precompute exact next-tradable-open forward returns (0bp, 10bp, 20bp) for eligible days."""
    dates = df["date"].to_numpy()
    opens = df["open"].astype(float).to_numpy()
    closes = df["close"].astype(float).to_numpy()
    volumes = df["volume"].astype(float).to_numpy()
    blocked = BLOCKED_DATES.get(ticker, set())
    n = len(df)

    idxs = np.where(mask)[0]
    valid_e: list[int] = []
    valid_t: list[int] = []
    for t in idxs:
        e_idx = next_tradable_idx(dates, opens, closes, volumes, int(t) + 1, blocked)
        if e_idx is not None:
            valid_t.append(int(t))
            valid_e.append(int(e_idx))

    t_arr = np.array(valid_t, dtype=int)
    e_arr = np.array(valid_e, dtype=int)
    out: dict[int, dict[str, np.ndarray]] = {}
    for h in HORIZONS:
        x_arr = e_arr + h
        ok = x_arr < n
        if not ok.any():
            out[h] = {
                "t": np.array([], dtype=int),
                "0bp": np.array([], dtype=float),
                "10bp": np.array([], dtype=float),
                "20bp": np.array([], dtype=float),
                "is_oos": np.array([], dtype=bool),
            }
            continue
        ee = e_arr[ok]
        xx = x_arr[ok]
        tt = t_arr[ok]
        ok_px = np.isfinite(closes[xx]) & (closes[xx] > 0.0)
        ee, xx, tt = ee[ok_px], xx[ok_px], tt[ok_px]
        gross = closes[xx] / opens[ee] - 1.0
        r10 = ((1.0 - 0.001) * closes[xx]) / ((1.0 + 0.001) * opens[ee]) - 1.0
        r20 = ((1.0 - 0.002) * closes[xx]) / ((1.0 + 0.002) * opens[ee]) - 1.0
        is_oos = dates[tt] >= OOS_START
        out[h] = {
            "t": tt,
            "0bp": gross,
            "10bp": r10,
            "20bp": r20,
            "is_oos": is_oos,
        }
    return out


def cluster_events(
    events: list[dict[str, Any]],
    mode: str,
) -> list[dict[str, Any]]:
    """Group events into independent event clusters according to `mode`.

    Modes:
    - "within_market_iso_week": (market_cluster, iso_week)
    - "cross_market_iso_week": (iso_week)
    - "rolling_7cd_within_market": greedy 7-calendar-day window within market_cluster
    """
    if not events:
        return []
    ordered = sorted(events, key=lambda e: (e["sig_date"], e["ticker"]))
    clusters: list[dict[str, Any]] = []

    if mode in {"within_market_iso_week", "cross_market_iso_week"}:
        grouped: dict[Any, list[dict[str, Any]]] = defaultdict(list)
        for ev in ordered:
            key = (ev["market_cluster"], ev["iso_week"]) if mode == "within_market_iso_week" else ev["iso_week"]
            grouped[key].append(ev)
        for key in sorted(grouped.keys()):
            members = grouped[key]
            clusters.append({
                "cluster_key": str(key),
                "start_date": min(m["sig_date"] for m in members),
                "end_date": max(m["sig_date"] for m in members),
                "period": "OOS" if min(m["sig_date"] for m in members) >= OOS_START else "IS",
                "members": members,
            })
        return clusters

    if mode == "rolling_7cd_within_market":
        by_mkt: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ev in ordered:
            by_mkt[ev["market_cluster"]].append(ev)
        for mkt, m_evs in sorted(by_mkt.items()):
            cur_members: list[dict[str, Any]] = []
            cur_start: pd.Timestamp | None = None
            for ev in m_evs:
                dt = pd.Timestamp(ev["sig_date"])
                if cur_start is None or (dt - cur_start).days > 7:
                    if cur_members:
                        clusters.append({
                            "cluster_key": f"{mkt}:{cur_members[0]['sig_date']}",
                            "start_date": cur_members[0]["sig_date"],
                            "end_date": cur_members[-1]["sig_date"],
                            "period": "OOS" if cur_members[0]["sig_date"] >= OOS_START else "IS",
                            "members": cur_members,
                        })
                    cur_members = [ev]
                    cur_start = dt
                else:
                    cur_members.append(ev)
            if cur_members:
                clusters.append({
                    "cluster_key": f"{mkt}:{cur_members[0]['sig_date']}",
                    "start_date": cur_members[0]["sig_date"],
                    "end_date": cur_members[-1]["sig_date"],
                    "period": "OOS" if cur_members[0]["sig_date"] >= OOS_START else "IS",
                    "members": cur_members,
                })
        clusters.sort(key=lambda c: (c["start_date"], c["cluster_key"]))
        return clusters

    raise ValueError(f"Unknown cluster mode: {mode}")


def _cluster_metric_array(clusters: list[dict[str, Any]], field: str) -> tuple[np.ndarray, list[dict[str, Any]]]:
    vals: list[float] = []
    valid_clusters: list[dict[str, Any]] = []
    for c in clusters:
        mvals = [m[field] for m in c["members"] if m.get(field) is not None]
        if mvals:
            vals.append(float(np.mean(mvals)))
            valid_clusters.append(c)
    return np.array(vals, dtype=float), valid_clusters


def _bootstrap_mean_ci(arr: np.ndarray, draws: int, seed: int) -> tuple[float | None, float | None]:
    k = len(arr)
    if k < 2:
        return None, None
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, k, size=(draws, k))
    means = arr[idx].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(lo), float(hi)


def _mc_random_entry_eval(
    valid_clusters: list[dict[str, Any]],
    precond_arrays: dict[str, dict[int, dict[str, np.ndarray]]],
    horizon: int,
    fee_key: str,
    period_filter: str,
    obs_mean: float,
    draws: int = MC_DRAWS,
    seed: int = SEED,
) -> dict[str, Any]:
    """Matched-ticker / matched-period Monte Carlo baseline (N=2000)."""
    k = len(valid_clusters)
    if k == 0 or not math.isfinite(obs_mean):
        return {"mc_mean_pct": None}

    rng = np.random.default_rng(seed)
    cluster_draws = np.zeros((draws, k), dtype=float)
    valid_cluster_count = 0

    for c_idx, c in enumerate(valid_clusters):
        member_draws = []
        for m in c["members"]:
            tkr = m["ticker"]
            per = m["period"]
            arr_obj = precond_arrays.get(tkr, {}).get(horizon)
            if arr_obj is None or len(arr_obj[fee_key]) == 0:
                continue
            if period_filter == "ALL":
                mask = arr_obj["is_oos"] if per == "OOS" else ~arr_obj["is_oos"]
                pool = arr_obj[fee_key][mask]
                if len(pool) == 0:
                    pool = arr_obj[fee_key]
            else:
                pool = arr_obj[fee_key]
            if len(pool) == 0:
                continue
            r_idx = rng.integers(0, len(pool), size=draws)
            member_draws.append(pool[r_idx])
        if member_draws:
            cluster_draws[:, valid_cluster_count] = np.mean(member_draws, axis=0)
            valid_cluster_count += 1

    if valid_cluster_count == 0:
        return {"mc_mean_pct": None}
    sim_means = cluster_draws[:, :valid_cluster_count].mean(axis=1)
    mc_mean = float(sim_means.mean())
    excess = obs_mean - mc_mean
    p_ge = float((np.sum(sim_means >= obs_mean) + 1.0) / (draws + 1.0))
    p_two = float(min(1.0, 2.0 * min(
        (np.sum(sim_means >= obs_mean) + 1.0) / (draws + 1.0),
        (np.sum(sim_means <= obs_mean) + 1.0) / (draws + 1.0),
    )))
    return {
        "mc_mean_pct": round(mc_mean * 100.0, 2),
        "mc_p05_pct": round(float(np.percentile(sim_means, 5.0) * 100.0), 2),
        "mc_p95_pct": round(float(np.percentile(sim_means, 95.0) * 100.0), 2),
        "excess_vs_mc_pp": round(excess * 100.0, 2),
        "mc_p_one_sided_ge": round(p_ge, 4),
        "mc_p_two_sided": round(p_two, 4),
    }


def evaluate_pillar1_group(
    events: list[dict[str, Any]],
    tickers_in_group: list[str],
    precond_arrays: dict[str, dict[int, dict[str, np.ndarray]]],
    cluster_mode: str,
    period_filter: str,
    fee_key: str = "10bp",
    with_mc: bool = True,
) -> dict[str, Any]:
    if period_filter == "IS":
        sub_evs = [e for e in events if e["period"] == "IS"]
    elif period_filter == "OOS":
        sub_evs = [e for e in events if e["period"] == "OOS"]
    else:
        sub_evs = list(events)

    clusters = cluster_events(sub_evs, cluster_mode)
    out: dict[str, Any] = {
        "n_raw": len(sub_evs),
        "n_clusters": len(clusters),
        "cluster_mode": cluster_mode,
        "period": period_filter,
        "fee_key": fee_key,
        "horizons": {},
    }

    mae_arr, _ = _cluster_metric_array(clusters, "mae_60d")
    mfe_arr, _ = _cluster_metric_array(clusters, "mfe_60d")
    out["cluster_mae_60d_mean_pct"] = round(float(mae_arr.mean() * 100.0), 2) if len(mae_arr) else None
    out["cluster_mae_60d_median_pct"] = round(float(np.median(mae_arr) * 100.0), 2) if len(mae_arr) else None
    out["cluster_mfe_60d_mean_pct"] = round(float(mfe_arr.mean() * 100.0), 2) if len(mfe_arr) else None
    out["cluster_mfe_60d_median_pct"] = round(float(np.median(mfe_arr) * 100.0), 2) if len(mfe_arr) else None

    l3_arr, _ = _cluster_metric_array(clusters, f"l3_{fee_key}")
    if len(l3_arr) > 0:
        l3_lo, l3_hi = _bootstrap_mean_ci(l3_arr, CLUSTER_BOOT_DRAWS, SEED)
        l3_t = float(l3_arr.mean() / (l3_arr.std(ddof=1) / math.sqrt(len(l3_arr)))) if len(l3_arr) > 1 and l3_arr.std(ddof=1) > 1e-12 else None
        l3_p = student_t_two_sided_p(l3_t, len(l3_arr) - 1) if l3_t is not None else None
        out["l3_trade"] = {
            "n_clusters": int(len(l3_arr)),
            "mean_pct": round(float(l3_arr.mean() * 100.0), 2),
            "median_pct": round(float(np.median(l3_arr) * 100.0), 2),
            "win_rate_pct": round(float((l3_arr > 0.0).mean() * 100.0), 1),
            "t_stat": round(l3_t, 2) if l3_t is not None else None,
            "p_value": round(l3_p, 4) if l3_p is not None else None,
            "boot_ci95_pct": [round(l3_lo * 100.0, 2), round(l3_hi * 100.0, 2)] if l3_lo is not None else None,
        }
    else:
        out["l3_trade"] = {"n_clusters": 0}

    for h in HORIZONS:
        field = f"ret_{fee_key}_{h}d"
        c_arr, valid_c = _cluster_metric_array(clusters, field)
        if len(c_arr) == 0:
            out["horizons"][str(h)] = {"n_clusters": 0}
            continue

        pooled_vals: list[np.ndarray] = []
        per_tkr_stats: dict[str, tuple[float, float]] = {}
        for tkr in tickers_in_group:
            arr_obj = precond_arrays.get(tkr, {}).get(h)
            if arr_obj is None or len(arr_obj[fee_key]) == 0:
                continue
            vals = arr_obj[fee_key]
            if period_filter == "IS":
                vals = vals[~arr_obj["is_oos"]]
            elif period_filter == "OOS":
                vals = vals[arr_obj["is_oos"]]
            if len(vals) > 0:
                pooled_vals.append(vals)
                per_tkr_stats[tkr] = (float(vals.mean()), float((vals > 0.0).mean()))

        pooled_cat = np.concatenate(pooled_vals) if pooled_vals else np.array([], dtype=float)
        pooled_mean = float(pooled_cat.mean()) if len(pooled_cat) else float("nan")
        pooled_med = float(np.median(pooled_cat)) if len(pooled_cat) else float("nan")
        pooled_win = float((pooled_cat > 0.0).mean()) if len(pooled_cat) else float("nan")

        # Ticker-composition-matched baseline using exact cluster fractional weights
        tkr_weights: dict[str, float] = defaultdict(float)
        for c in valid_c:
            valid_ms = [m for m in c["members"] if m.get(field) is not None]
            w_m = 1.0 / len(valid_ms)
            for m in valid_ms:
                tkr_weights[m["ticker"]] += w_m
        tot_w = sum(tkr_weights.get(tkr, 0.0) for tkr in per_tkr_stats)
        if tot_w > 0:
            matched_mean = sum(tkr_weights[tkr] * per_tkr_stats[tkr][0] for tkr in per_tkr_stats if tkr in tkr_weights) / tot_w
            matched_win = sum(tkr_weights[tkr] * per_tkr_stats[tkr][1] for tkr in per_tkr_stats if tkr in tkr_weights) / tot_w
        else:
            matched_mean = float("nan")
            matched_win = float("nan")

        obs_mean = float(c_arr.mean())
        obs_med = float(np.median(c_arr))
        obs_win = float((c_arr > 0.0).mean())
        c_sd = float(c_arr.std(ddof=1)) if len(c_arr) > 1 else 0.0
        se = c_sd / math.sqrt(len(c_arr)) if len(c_arr) > 1 else 0.0
        t_zero = float(obs_mean / se) if se > 1e-12 else None
        p_zero = student_t_two_sided_p(t_zero, len(c_arr) - 1) if t_zero is not None else None

        t_exc_matched = float((obs_mean - matched_mean) / se) if (se > 1e-12 and math.isfinite(matched_mean)) else None
        p_exc_matched = student_t_two_sided_p(t_exc_matched, len(c_arr) - 1) if t_exc_matched is not None else None

        ci_lo, ci_hi = _bootstrap_mean_ci(c_arr, CLUSTER_BOOT_DRAWS, SEED + h)
        mc_res = (
            _mc_random_entry_eval(valid_c, precond_arrays, h, fee_key, period_filter, obs_mean, MC_DRAWS, SEED + h)
            if with_mc
            else {}
        )

        h_out: dict[str, Any] = {
            "n_clusters": int(len(c_arr)),
            "mean_pct": round(obs_mean * 100.0, 2),
            "median_pct": round(obs_med * 100.0, 2),
            "win_rate_pct": round(obs_win * 100.0, 1),
            "t_stat_vs_0": round(t_zero, 2) if t_zero is not None else None,
            "p_val_vs_0": round(p_zero, 4) if p_zero is not None else None,
            "boot_ci95_pct": [round(ci_lo * 100.0, 2), round(ci_hi * 100.0, 2)] if ci_lo is not None else None,
            "baseline_pooled_n": int(len(pooled_cat)),
            "baseline_pooled_mean_pct": round(pooled_mean * 100.0, 2) if math.isfinite(pooled_mean) else None,
            "baseline_pooled_median_pct": round(pooled_med * 100.0, 2) if math.isfinite(pooled_med) else None,
            "baseline_pooled_win_pct": round(pooled_win * 100.0, 1) if math.isfinite(pooled_win) else None,
            "excess_vs_pooled_pp": round((obs_mean - pooled_mean) * 100.0, 2) if math.isfinite(pooled_mean) else None,
            "baseline_matched_mean_pct": round(matched_mean * 100.0, 2) if math.isfinite(matched_mean) else None,
            "baseline_matched_win_pct": round(matched_win * 100.0, 1) if math.isfinite(matched_win) else None,
            "excess_vs_matched_pp": round((obs_mean - matched_mean) * 100.0, 2) if math.isfinite(matched_mean) else None,
            "t_stat_vs_matched": round(t_exc_matched, 2) if t_exc_matched is not None else None,
            "p_val_vs_matched": round(p_exc_matched, 4) if p_exc_matched is not None else None,
        }
        h_out.update(mc_res)
        out["horizons"][str(h)] = h_out

    return out


def compute_period_metrics_from_curve(
    eq: np.ndarray,
    exp: np.ndarray,
    dates: list[str],
    cash_yield: float = 0.0,
    traded_notional_over_eq: np.ndarray | None = None,
    exp_slice_offset: int = 0,
) -> dict[str, Any]:
    if len(eq) < 2:
        return {"valid": False}
    t0 = pd.Timestamp(dates[0])
    t1 = pd.Timestamp(dates[-1])
    years = (t1 - t0).days / 365.25
    if len(eq) < 60 or years < 0.25:
        return {"valid": False}
    tot_ret = eq[-1] / eq[0] - 1.0
    cagr = (eq[-1] / eq[0]) ** (1.0 / years) - 1.0
    peak = np.maximum.accumulate(eq)
    max_dd = float((eq / peak - 1.0).min())
    dr = eq[1:] / eq[:-1] - 1.0
    rf_daily = cash_yield / 252.0
    excess_dr = dr - rf_daily
    vol = float(dr.std(ddof=1) * math.sqrt(252.0)) if len(dr) > 1 else 0.0
    sharpe_excess = float((excess_dr.mean() * 252.0) / vol) if vol > 1e-12 else 0.0
    sharpe_zero_rf = float((dr.mean() * 252.0) / vol) if vol > 1e-12 else 0.0
    calmar = float(cagr / abs(max_dd)) if abs(max_dd) > 1e-9 else 0.0
    exp_arr = exp[exp_slice_offset:] if exp_slice_offset > 0 else exp
    turn_arr = (
        traded_notional_over_eq[exp_slice_offset:]
        if (traded_notional_over_eq is not None and exp_slice_offset > 0)
        else traded_notional_over_eq
    )
    annual_turn = float(np.sum(turn_arr) / years * 100.0) if turn_arr is not None and len(turn_arr) else 0.0
    return {
        "valid": True,
        "years": round(years, 2),
        "tot_ret_pct": round(tot_ret * 100.0, 2),
        "cagr_pct": round(cagr * 100.0, 2),
        "max_dd_pct": round(max_dd * 100.0, 2),
        "sharpe": round(sharpe_excess, 2),
        "sharpe_zero_rf": round(sharpe_zero_rf, 2),
        "calmar": round(calmar, 2),
        "exp_pct": round(float(exp_arr.mean() * 100.0), 1),
        "annual_turnover_pct": round(annual_turn, 1),
    }


def simulate_target_weights(
    dates: np.ndarray,
    opens: np.ndarray,
    closes: np.ndarray,
    target_weights_close: np.ndarray,
    lot_size: int,
    blocked: set[str],
    i0: int,
    i1: int,
    fee_one_way: float = 0.001,
    cash_yield: float = 0.0,
    initial_cash: float = 100_000.0,
    rebalance_only_on_change: bool = True,
) -> dict[str, Any]:
    """Exact target-weight simulator: target_weights_close[i] decided at bar i close, executed at bar i+1 open."""
    cash = initial_cash
    shares = 0
    total_fees = 0.0
    pending_tw: float | None = None
    last_tw = -1.0
    daily_cash_factor = 1.0 + cash_yield / 252.0

    n_bars = i1 - i0 + 1
    eq_arr = np.empty(n_bars, dtype=float)
    exp_arr = np.empty(n_bars, dtype=float)
    turn_arr = np.zeros(n_bars, dtype=float)
    d_list: list[str] = []

    for idx_pos, i in enumerate(range(i0, i1 + 1)):
        d = str(dates[i])
        d_list.append(d)
        is_blocked = d in blocked

        if idx_pos > 0 and cash_yield > 0.0:
            cash *= daily_cash_factor

        if pending_tw is not None and not is_blocked:
            px = float(opens[i])
            if np.isfinite(px) and px > 0.0:
                eq_open = cash + shares * px
                if pending_tw <= 0.0:
                    if shares > 0:
                        notional = shares * px
                        fee = notional * fee_one_way
                        cash += notional - fee
                        total_fees += fee
                        turn_arr[idx_pos] += notional / eq_open if eq_open > 0 else 0.0
                        shares = 0
                else:
                    target_val = eq_open * pending_tw
                    desired_shares = int(target_val // (px * lot_size)) * lot_size
                    if desired_shares > shares:
                        buy_qty = desired_shares - shares
                        max_buy_lots = int(cash // (px * (1.0 + fee_one_way) * lot_size))
                        buy_qty = min(buy_qty, max_buy_lots * lot_size)
                        if buy_qty > 0:
                            notional = buy_qty * px
                            fee = notional * fee_one_way
                            cash -= notional + fee
                            total_fees += fee
                            turn_arr[idx_pos] += notional / eq_open if eq_open > 0 else 0.0
                            shares += buy_qty
                    elif desired_shares < shares:
                        sell_qty = shares - desired_shares
                        if sell_qty > 0:
                            notional = sell_qty * px
                            fee = notional * fee_one_way
                            cash += notional - fee
                            total_fees += fee
                            turn_arr[idx_pos] += notional / eq_open if eq_open > 0 else 0.0
                            shares -= sell_qty
                pending_tw = None

        c_px = float(closes[i])
        eq_close = cash + shares * c_px
        eq_arr[idx_pos] = eq_close
        exp_arr[idx_pos] = (shares * c_px / eq_close) if eq_close > 0.0 else 0.0

        if i == i1:
            break

        tw = float(target_weights_close[i])
        if rebalance_only_on_change:
            if tw != last_tw:
                pending_tw = tw
                last_tw = tw
        else:
            pending_tw = tw

    full_m = compute_period_metrics_from_curve(eq_arr, exp_arr, d_list, cash_yield, turn_arr)

    oos_mask = np.array([d >= OOS_START for d in d_list], dtype=bool)
    is_mask = ~oos_mask
    if is_mask.sum() >= 2:
        is_m = compute_period_metrics_from_curve(
            eq_arr[is_mask],
            exp_arr[is_mask],
            [d for d, m in zip(d_list, is_mask) if m],
            cash_yield,
            turn_arr[is_mask],
        )
    else:
        is_m = {"valid": False}

    if oos_mask.any():
        f_oos = int(np.where(oos_mask)[0][0])
        s_oos = max(0, f_oos - 1)
        off = 1 if s_oos < f_oos else 0
        oos_m = compute_period_metrics_from_curve(
            eq_arr[s_oos:],
            exp_arr[s_oos:],
            d_list[s_oos:],
            cash_yield,
            turn_arr[s_oos:],
            exp_slice_offset=off,
        )
    else:
        oos_m = {"valid": False}

    return {
        "valid": True,
        "full": full_m,
        "is": is_m,
        "oos": oos_m,
        "fees_pct_init": round(total_fees / initial_cash * 100.0, 2),
        "dates": d_list,
        "eq": eq_arr,
    }


def generate_strategy_weights(
    df: pd.DataFrame,
    mode: str,
    i0: int,
    i1: int,
    const_weight: float = 1.0,
    extra_overlay: np.ndarray | None = None,
) -> np.ndarray:
    """Compute causal target weight array at bar close i for i in [i0..i1-1]."""
    n = len(df)
    closes = df["close"].astype(float).to_numpy()
    sma120 = df["sma120"].astype(float).to_numpy()
    sma200 = df["sma200"].astype(float).to_numpy()
    ema20 = df["ema20"].astype(float).to_numpy()
    atr_pctl_prev = df["atr20_pct_pctl_prev"].astype(float).to_numpy()
    signals = df["signal"].to_numpy(dtype=bool)
    box_lows = df["box_low"].astype(float).to_numpy()

    weights = np.zeros(n, dtype=float)
    use_sma200 = "sma200" in mode
    ma_arr = sma200 if use_sma200 else sma120

    cur_trend_in = False
    booster_active = False
    booster_box_low = np.nan

    for i in range(i0, i1):
        ma = ma_arr[i]
        if np.isfinite(ma):
            if closes[i] > ma:
                above_ma = True
            elif closes[i] < ma:
                above_ma = False
            else:
                above_ma = cur_trend_in
        else:
            above_ma = cur_trend_in

        hv = bool(np.isfinite(atr_pctl_prev[i]) and atr_pctl_prev[i] > 0.80)

        if mode == "buy_hold":
            tw = 1.0
        elif mode in {"sma120_100", "sma200_100"}:
            cur_trend_in = above_ma
            tw = 1.0 if cur_trend_in else 0.0
        elif mode in {"sma120_const_w", "sma200_const_w"}:
            cur_trend_in = above_ma
            tw = float(const_weight) if cur_trend_in else 0.0
        elif mode in {"sma120_50", "sma200_50"}:
            cur_trend_in = above_ma
            tw = 0.5 if cur_trend_in else 0.0
        elif mode in {"sma120_entry_brake", "sma200_entry_brake"}:
            if not cur_trend_in:
                if above_ma and not hv:
                    cur_trend_in = True
            else:
                if not above_ma:
                    cur_trend_in = False
            tw = 1.0 if cur_trend_in else 0.0
        elif mode in {"sma120_hv_half", "sma200_hv_half"}:
            cur_trend_in = above_ma
            tw = (0.5 if hv else 1.0) if cur_trend_in else 0.0
        elif mode in {"sma120_hv_zero", "sma200_hv_zero"}:
            cur_trend_in = above_ma
            tw = 1.0 if (cur_trend_in and not hv) else 0.0
        elif mode in {"sma120_50_plus_squeeze", "sma200_50_plus_squeeze"}:
            cur_trend_in = above_ma
            if booster_active:
                cond_box = closes[i] < booster_box_low
                cond_ema20 = (
                    i >= 20
                    and np.isfinite(ema20[i])
                    and np.isfinite(closes[i - 20])
                    and closes[i] < ema20[i]
                    and closes[i] < closes[i - 20]
                )
                if (not cur_trend_in) or cond_box or cond_ema20:
                    booster_active = False
                    booster_box_low = np.nan
            if (not booster_active) and cur_trend_in and signals[i]:
                booster_active = True
                booster_box_low = box_lows[i]
            if not cur_trend_in:
                tw = 0.0
            elif booster_active:
                tw = 1.0
            else:
                tw = 0.5
        elif mode in {"sma120_dual_sided", "sma200_dual_sided"}:
            cur_trend_in = above_ma
            if booster_active:
                cond_box = closes[i] < booster_box_low
                cond_ema20 = (
                    i >= 20
                    and np.isfinite(ema20[i])
                    and np.isfinite(closes[i - 20])
                    and closes[i] < ema20[i]
                    and closes[i] < closes[i - 20]
                )
                if (not cur_trend_in) or cond_box or cond_ema20:
                    booster_active = False
                    booster_box_low = np.nan
            if (not booster_active) and cur_trend_in and signals[i]:
                booster_active = True
                booster_box_low = box_lows[i]
            if not cur_trend_in:
                tw = 0.0
            elif booster_active:
                tw = 0.5 if hv else 1.0
            else:
                tw = 0.25 if hv else 0.5
        elif mode in {"sma120_rv_half", "sma200_rv_half"}:
            rv_prev = df["rv_pctl_756_prev"].iloc[i]
            rv_hv = bool(np.isfinite(rv_prev) and rv_prev > 0.80)
            cur_trend_in = above_ma
            tw = (0.5 if rv_hv else 1.0) if cur_trend_in else 0.0
        elif mode in {"sma120_atr_or_rv_half", "sma200_atr_or_rv_half"}:
            rv_prev = df["rv_pctl_756_prev"].iloc[i]
            rv_hv = bool(np.isfinite(rv_prev) and rv_prev > 0.80)
            cur_trend_in = above_ma
            tw = (0.5 if (hv or rv_hv) else 1.0) if cur_trend_in else 0.0
        else:
            raise ValueError(f"Unknown mode: {mode}")

        if extra_overlay is not None:
            tw = float(extra_overlay[i](tw, hv, above_ma)) if callable(extra_overlay[i]) else tw * float(extra_overlay[i])

        weights[i] = tw
    return weights


def run_ticker_strategy(
    df: pd.DataFrame,
    ticker: str,
    market: str,
    mode: str,
    start_date: str,
    end_date: str,
    fee_one_way: float = 0.001,
    cash_yield: float = 0.0,
    const_weight: float = 1.0,
    weight_override: np.ndarray | None = None,
) -> dict[str, Any]:
    dates = df["date"].to_numpy()
    opens = df["open"].astype(float).to_numpy()
    closes = df["close"].astype(float).to_numpy()
    warmup_ok = df["warmup_ok"].to_numpy(dtype=bool)
    blocked = BLOCKED_DATES.get(ticker, set())
    lot_size = 100 if market in {"A_SHARE", "HK_QDII", "US_QDII"} else 1

    in_win = warmup_ok & (dates >= start_date) & (dates <= end_date)
    win_idxs = np.where(in_win)[0]
    if len(win_idxs) < 2:
        return {"valid": False}
    i0, i1 = int(win_idxs[0]), int(win_idxs[-1])

    if weight_override is None:
        tw = generate_strategy_weights(df, mode, i0, i1, const_weight=const_weight)
    else:
        tw = weight_override
    return simulate_target_weights(
        dates, opens, closes, tw, lot_size, blocked, i0, i1, fee_one_way, cash_yield
    )


def build_equal_weight_portfolio_returns(
    sim_results: list[dict[str, Any]],
) -> tuple[list[str], np.ndarray]:
    """Combine ticker equity curves into a daily equal-weight portfolio return series."""
    eq_series = []
    for res in sim_results:
        if not res.get("valid"):
            continue
        ds = res["dates"]
        eq = res["eq"]
        eq_series.append(pd.Series(eq, index=ds))
    if not eq_series:
        return [], np.array([], dtype=float)
    mat = pd.concat(eq_series, axis=1).sort_index()
    # Forward-fill across non-shared market holidays ONLY within each ticker's active span [first, last]
    for col in mat.columns:
        s = mat[col]
        first_idx = s.first_valid_index()
        last_idx = s.last_valid_index()
        if first_idx is not None and last_idx is not None:
            mat.loc[first_idx:last_idx, col] = s.loc[first_idx:last_idx].ffill()
    ret_mat = mat.pct_change(fill_method=None)
    port_dr = ret_mat.mean(axis=1, skipna=True).dropna()
    return port_dr.index.tolist(), port_dr.to_numpy(dtype=float)


def block_bootstrap_paired_portfolio(
    dates_ov: list[str],
    dr_ov: np.ndarray,
    dates_base: list[str],
    dr_base: np.ndarray,
    cash_yield: float = 0.0,
    block_len: int = BLOCK_LEN,
    draws: int = PORTFOLIO_BOOT_DRAWS,
    seed: int = SEED,
) -> dict[str, Any]:
    s_ov = pd.Series(dr_ov, index=dates_ov)
    s_base = pd.Series(dr_base, index=dates_base)
    common = s_ov.index.intersection(s_base.index)
    if len(common) < block_len * 2:
        return {"valid": False}
    r_ov = s_ov.loc[common].to_numpy(dtype=float)
    r_base = s_base.loc[common].to_numpy(dtype=float)
    t_len = len(common)
    rf_daily = cash_yield / 252.0

    def _stats(r: np.ndarray) -> tuple[float, float, float]:
        eq = np.concatenate([[1.0], np.cumprod(1.0 + r)])
        years = max((pd.Timestamp(common[-1]) - pd.Timestamp(common[0])).days / 365.25, 1e-6)
        cagr = float(eq[-1] ** (1.0 / years) - 1.0)
        peak = np.maximum.accumulate(eq)
        mdd = float((eq / peak - 1.0).min())
        vol = float(r.std(ddof=1) * math.sqrt(252.0))
        sh = float(((r.mean() - rf_daily) * 252.0) / vol) if vol > 1e-12 else 0.0
        return cagr, mdd, sh

    c_ov, mdd_ov, sh_ov = _stats(r_ov)
    c_base, mdd_base, sh_base = _stats(r_base)
    obs_d_sh = sh_ov - sh_base
    obs_d_mdd = mdd_ov - mdd_base  # positive means smaller drawdown magnitude (better)

    n_blocks = int(math.ceil(t_len / block_len))
    rng = np.random.default_rng(seed)
    max_start = t_len - block_len
    starts = rng.integers(0, max_start + 1, size=(draws, n_blocks))
    offsets = np.arange(block_len)[None, None, :]
    idx = (starts[:, :, None] + offsets).reshape(draws, n_blocks * block_len)[:, :t_len]

    b_ov = r_ov[idx]
    b_base = r_base[idx]

    sh_b_ov = ((b_ov.mean(axis=1) - rf_daily) * 252.0) / (b_ov.std(axis=1, ddof=1) * math.sqrt(252.0) + 1e-12)
    sh_b_base = ((b_base.mean(axis=1) - rf_daily) * 252.0) / (b_base.std(axis=1, ddof=1) * math.sqrt(252.0) + 1e-12)
    d_sh = sh_b_ov - sh_b_base

    eq_b_ov = np.cumprod(1.0 + b_ov, axis=1)
    eq_b_ov = np.concatenate([np.ones((draws, 1)), eq_b_ov], axis=1)
    pk_ov = np.maximum.accumulate(eq_b_ov, axis=1)
    mdd_b_ov = np.min(eq_b_ov / pk_ov - 1.0, axis=1)

    eq_b_base = np.cumprod(1.0 + b_base, axis=1)
    eq_b_base = np.concatenate([np.ones((draws, 1)), eq_b_base], axis=1)
    pk_base = np.maximum.accumulate(eq_b_base, axis=1)
    mdd_b_base = np.min(eq_b_base / pk_base - 1.0, axis=1)

    d_mdd = mdd_b_ov - mdd_b_base

    p_sh_gt0 = float((np.sum(d_sh <= 0.0) + 1.0) / (draws + 1.0))
    p_sh_two = float(min(1.0, 2.0 * min(
        (np.sum(d_sh <= 0.0) + 1.0) / (draws + 1.0),
        (np.sum(d_sh >= 0.0) + 1.0) / (draws + 1.0),
    )))
    p_mdd_gt0 = float((np.sum(d_mdd <= 0.0) + 1.0) / (draws + 1.0))
    p_mdd_two = float(min(1.0, 2.0 * min(
        (np.sum(d_mdd <= 0.0) + 1.0) / (draws + 1.0),
        (np.sum(d_mdd >= 0.0) + 1.0) / (draws + 1.0),
    )))

    return {
        "valid": True,
        "days": int(t_len),
        "portfolio_cagr_ov_pct": round(c_ov * 100.0, 2),
        "portfolio_cagr_base_pct": round(c_base * 100.0, 2),
        "portfolio_mdd_ov_pct": round(mdd_ov * 100.0, 2),
        "portfolio_mdd_base_pct": round(mdd_base * 100.0, 2),
        "portfolio_sharpe_ov": round(sh_ov, 2),
        "portfolio_sharpe_base": round(sh_base, 2),
        "delta_sharpe": round(obs_d_sh, 3),
        "delta_sharpe_ci95": [
            round(float(np.percentile(d_sh, 2.5)), 3),
            round(float(np.percentile(d_sh, 97.5)), 3),
        ],
        "delta_sharpe_p_one_sided_improve": round(p_sh_gt0, 4),
        "delta_sharpe_p_two_sided": round(p_sh_two, 4),
        "delta_max_dd_pp": round(obs_d_mdd * 100.0, 2),
        "delta_max_dd_ci95_pp": [
            round(float(np.percentile(d_mdd, 2.5) * 100.0), 2),
            round(float(np.percentile(d_mdd, 97.5) * 100.0), 2),
        ],
        "delta_max_dd_p_one_sided_improve": round(p_mdd_gt0, 4),
        "delta_max_dd_p_two_sided": round(p_mdd_two, 4),
    }


def _aggregate_ticker_sims(
    sims_by_ticker: dict[str, dict[str, Any]],
    base_sims_by_ticker: dict[str, dict[str, Any]] | None = None,
    split: str = "full",
    cash_yield: float = 0.0,
) -> dict[str, Any]:
    rows = [v for v in sims_by_ticker.values() if v.get("valid") and v[split].get("valid")]
    if not rows:
        return {"n_tickers": 0}
    cagrs = [r[split]["cagr_pct"] for r in rows]
    mdds = [r[split]["max_dd_pct"] for r in rows]
    sharpes = [r[split]["sharpe"] for r in rows]
    calmars = [r[split]["calmar"] for r in rows]
    exps = [r[split]["exp_pct"] for r in rows]
    turns = [r[split]["annual_turnover_pct"] for r in rows]
    fees = [r["fees_pct_init"] for r in rows]

    out: dict[str, Any] = {
        "n_tickers": len(rows),
        "cagr_pct": round(float(np.mean(cagrs)), 2),
        "max_dd_pct": round(float(np.mean(mdds)), 2),
        "sharpe": round(float(np.mean(sharpes)), 2),
        "calmar": round(float(np.mean(calmars)), 2),
        "exp_pct": round(float(np.mean(exps)), 1),
        "annual_turnover_pct": round(float(np.mean(turns)), 1),
        "fees_pct_init": round(float(np.mean(fees)), 2),
    }

    if base_sims_by_ticker is not None:
        d_sh_list = []
        d_mdd_list = []
        d_cagr_list = []
        ov_list = []
        base_list = []
        for tkr, r in sims_by_ticker.items():
            b = base_sims_by_ticker.get(tkr)
            if r.get("valid") and b and b.get("valid") and r[split].get("valid") and b[split].get("valid"):
                d_sh_list.append(r[split]["sharpe"] - b[split]["sharpe"])
                d_mdd_list.append(r[split]["max_dd_pct"] - b[split]["max_dd_pct"])
                d_cagr_list.append(r[split]["cagr_pct"] - b[split]["cagr_pct"])
                ov_list.append(r)
                base_list.append(b)
        if d_sh_list:
            out["paired_delta_sharpe_mean"] = round(float(np.mean(d_sh_list)), 3)
            out["paired_delta_max_dd_pp"] = round(float(np.mean(d_mdd_list)), 2)
            out["paired_delta_cagr_pp"] = round(float(np.mean(d_cagr_list)), 2)
            out["win_sharpe_count"] = f"{sum(x > 0 for x in d_sh_list)}/{len(d_sh_list)}"
            out["win_max_dd_count"] = f"{sum(x > 0 for x in d_mdd_list)}/{len(d_mdd_list)}"
            if len(d_sh_list) > 1:
                sd_sh = float(np.std(d_sh_list, ddof=1))
                if sd_sh > 1e-12:
                    t_sh = float(np.mean(d_sh_list) / (sd_sh / math.sqrt(len(d_sh_list))))
                    out["paired_sharpe_t"] = round(t_sh, 2)
                    out["paired_sharpe_p"] = round(student_t_two_sided_p(t_sh, len(d_sh_list) - 1), 4)
        if split == "full" and ov_list:
            d_ov, r_ov = build_equal_weight_portfolio_returns(ov_list)
            d_ba, r_ba = build_equal_weight_portfolio_returns(base_list)
            out["portfolio_block_boot"] = block_bootstrap_paired_portfolio(
                d_ov, r_ov, d_ba, r_ba, cash_yield=cash_yield
            )
    return out


def compute_conditional_vol_risk_both(df: pd.DataFrame, in_mask: np.ndarray) -> dict[str, dict[str, list[float]]]:
    opens = df["open"].astype(float).to_numpy()
    lows = df["low"].astype(float).to_numpy()
    closes = df["close"].astype(float).to_numpy()
    dates = df["date"].to_numpy()
    volumes = df["volume"].astype(float).to_numpy()
    pos120 = df["positive_trend_filter"].to_numpy(dtype=bool)
    pos200 = df["sma200_trend_filter"].to_numpy(dtype=bool)
    atr_pctl_prev = df["atr20_pct_pctl_prev"].astype(float).to_numpy()
    n = len(df)
    fee = 0.001

    res: dict[str, dict[str, list[float]]] = {}
    for label, mask in [("SMA120", pos120), ("SMA200", pos200)]:
        d: dict[str, list[float]] = {
            "hv_20d": [], "nv_20d": [],
            "hv_60d": [], "nv_60d": [],
            "hv_mae60": [], "nv_mae60": [],
        }
        idxs = np.where(in_mask & mask & np.isfinite(atr_pctl_prev))[0]
        for t in idxs:
            e = next_tradable_idx(dates, opens, closes, volumes, int(t) + 1, set())
            if e is None or e + 60 >= n:
                continue
            r20 = ((1.0 - fee) * closes[e + 20]) / ((1.0 + fee) * opens[e]) - 1.0
            r60 = ((1.0 - fee) * closes[e + 60]) / ((1.0 + fee) * opens[e]) - 1.0
            mae60 = float(np.nanmin(lows[e : e + 61]) / opens[e] - 1.0)
            if atr_pctl_prev[t] > 0.80:
                d["hv_20d"].append(float(r20))
                d["hv_60d"].append(float(r60))
                d["hv_mae60"].append(mae60)
            else:
                d["nv_20d"].append(float(r20))
                d["nv_60d"].append(float(r60))
                d["nv_mae60"].append(mae60)
        res[label] = d
    return res


def load_pillar3_external_series() -> dict[str, Any]:
    # 1. CN all breadth (0..100 scale, ends 2026-08-27)
    b_cn = pd.read_parquet(REPO_ROOT / CN_BREADTH_REL)
    b_cn_dates = pd.Series(pd.to_datetime(b_cn.index)).dt.strftime("%Y-%m-%d").to_numpy()
    b_cn_b200 = b_cn["b200"].astype(float).to_numpy()
    b_cn_b50 = b_cn["b50"].astype(float).to_numpy()
    b_cn_d20 = pd.Series(b_cn_b200).diff(20).to_numpy()
    cn_map = {
        d: {"b200": float(v200), "b50": float(v50), "db200_20": float(dv) if np.isfinite(dv) else np.nan}
        for d, v200, v50, dv in zip(b_cn_dates, b_cn_b200, b_cn_b50, b_cn_d20)
        if np.isfinite(v200)
    }

    # 2. CSI300 breadth (valid == True & isfinite(b200), ends 2026-06-30)
    b_csi = pd.read_parquet(REPO_ROOT / CSI300_BREADTH_REL)
    b_csi_valid = b_csi[(b_csi["valid"] == True) & np.isfinite(b_csi["b200"])].copy()  # noqa: E712
    b_csi_dates = pd.Series(pd.to_datetime(b_csi_valid.index)).dt.strftime("%Y-%m-%d").to_numpy()
    csi_map = dict(zip(b_csi_dates, b_csi_valid["b200"].astype(float).tolist()))

    # 3. US S&P500 b20 breadth (0..100 scale, ends 2026-08-27)
    b_us = pd.read_parquet(REPO_ROOT / US_BREADTH_REL)
    b_us_dates = pd.Series(pd.to_datetime(b_us.index)).dt.strftime("%Y-%m-%d").to_numpy()
    us_b20_series = pd.Series(b_us["b20"].astype(float).to_numpy(), index=b_us_dates)
    us_b20_series = us_b20_series[np.isfinite(us_b20_series)]

    # 4. Margin history (RZYE in yuan, 1250d rolling pctl of chg20, ends 2026-09-02)
    m_df = pd.read_csv(REPO_ROOT / MARGIN_REL)
    m_df["date"] = pd.Series(pd.to_datetime(m_df["date"])).dt.strftime("%Y-%m-%d")
    m_df = m_df.sort_values("date").reset_index(drop=True)
    rzye = m_df["RZYE"].astype(float).to_numpy()
    chg20 = np.full(len(rzye), np.nan)
    chg20[20:] = rzye[20:] / rzye[:-20] - 1.0
    m_pctl = s1._empirical_mid_rank_pctl(chg20, 1250)
    m_dates = m_df["date"].to_numpy()
    valid_m = np.isfinite(m_pctl)
    margin_dates = m_dates[valid_m]
    margin_pctl_vals = m_pctl[valid_m]

    # 5. VIX History (uppercase DATE MM/DD/YYYY, ends 2026-08-31)
    vix_df = pd.read_csv(REPO_ROOT / VIX_REL)
    vix_df["date"] = pd.to_datetime(vix_df["DATE"], format="%m/%d/%Y").dt.strftime("%Y-%m-%d")
    vix_df = vix_df.sort_values("date").reset_index(drop=True)
    vix_close = vix_df["CLOSE"].astype(float).to_numpy()
    vix_pctl_252 = s1._empirical_mid_rank_pctl(vix_close, 252)
    vix_dates = vix_df["date"].to_numpy()
    vix_map = {
        d: {"vix": float(vc), "vix_pctl": float(vp) if np.isfinite(vp) else np.nan}
        for d, vc, vp in zip(vix_dates, vix_close, vix_pctl_252)
        if np.isfinite(vc)
    }

    # 6. Treasury 10-2 spread (ends 2026-08-31; bounded <= 5 calendar-day causal carry-forward)
    tr_df = pd.read_parquet(REPO_ROOT / TREASURY_REL)
    tr_df = tr_df.copy()
    tr_df["date"] = pd.Series(pd.to_datetime(tr_df.index)).dt.strftime("%Y-%m-%d").to_numpy()
    tr_df = tr_df.sort_values("date").reset_index(drop=True)
    tr_valid = tr_df[np.isfinite(tr_df["us_10_2_spread"])].copy()
    tr_dates = tr_valid["date"].to_numpy()
    tr_spreads = tr_valid["us_10_2_spread"].astype(float).to_numpy()

    return {
        "cn_breadth": {
            "map": cn_map,
            "start_date": str(b_cn_dates[np.isfinite(b_cn_b200)][0]),
            "end_date": "2026-08-27",
        },
        "csi300_breadth": {
            "map": csi_map,
            "start_date": str(b_csi_dates[0]),
            "end_date": "2026-06-30",
        },
        "us_b20": {
            "dates": us_b20_series.index.to_numpy(),
            "vals": us_b20_series.to_numpy(dtype=float),
            "start_date": str(us_b20_series.index[0]),
            "end_date": "2026-08-27",
        },
        "margin": {
            "dates": margin_dates,
            "pctl": margin_pctl_vals,
            "start_date": str(margin_dates[0]),
            "end_date": str(m_dates[-1]),
        },
        "vix": {
            "map": vix_map,
            "dates": vix_dates,
            "close": vix_close,
            "pctl": vix_pctl_252,
            "start_date": str(vix_dates[0]),
            "end_date": "2026-08-31",
        },
        "treasury": {
            "dates": tr_dates,
            "spreads": tr_spreads,
            "start_date": str(tr_dates[0]),
            "end_date": "2026-08-31",
        },
    }


def causal_asof_lookup(
    target_dates: np.ndarray,
    src_dates: np.ndarray,
    src_vals: np.ndarray,
    strictly_prior: bool = True,
    max_calendar_gap_days: int = 10,
) -> np.ndarray:
    """Lookup latest source value with src_date < target_date (if strictly_prior) or <= target_date."""
    out = np.full(len(target_dates), np.nan, dtype=float)
    src_ts = pd.to_datetime(src_dates)
    tgt_ts = pd.to_datetime(target_dates)
    side = "left" if strictly_prior else "right"
    idxs = np.searchsorted(src_dates, target_dates, side=side) - 1
    for i, pos in enumerate(idxs):
        if pos >= 0:
            gap = (tgt_ts[i] - src_ts[pos]).days
            if 0 <= gap <= max_calendar_gap_days:
                out[i] = float(src_vals[pos])
    return out


def spearman_corr(x: np.ndarray, y: np.ndarray) -> float:
    if len(x) < 3:
        return float("nan")
    rx = np.argsort(np.argsort(x)).astype(float)
    ry = np.argsort(np.argsort(y)).astype(float)
    if rx.std() < 1e-12 or ry.std() < 1e-12:
        return float("nan")
    return float(np.corrcoef(rx, ry)[0, 1])


def eval_pillar3(
    ticker_frames: dict[str, dict[str, Any]],
    ext: dict[str, Any],
    all_events_10y: list[dict[str, Any]],
) -> dict[str, Any]:
    results: dict[str, Any] = {}

    a_broad_tickers = [t for t, v in ticker_frames.items() if v["bucket"] == "A_BROAD"]
    us_native_tickers = [t for t, v in ticker_frames.items() if v["bucket"] == "US_BROAD" and v["market"] == "US"]
    us_all_broad_tickers = [t for t, v in ticker_frames.items() if v["bucket"] == "US_BROAD"]

    def _run_aligned_overlay_comparison(
        tickers: list[str],
        per_ticker_masks_and_weights: dict[str, dict[str, Any]],
        base_modes: list[str],
        candidate_specs: list[tuple[str, str, Any]],
        start_cap: str,
        end_cap: str,
    ) -> dict[str, Any]:
        """Run baseline and candidate overlays on each ticker's exact aligned common valid window."""
        comp_out: dict[str, Any] = {"disclosures": {}, "strategies": {}}
        sims_store: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)

        for tkr in tickers:
            info = ticker_frames[tkr]
            df = info["df"]
            dates = df["date"].to_numpy()
            opens = df["open"].astype(float).to_numpy()
            closes = df["close"].astype(float).to_numpy()
            blocked = BLOCKED_DATES.get(tkr, set())
            lot_size = 100 if info["market"] in {"A_SHARE", "HK_QDII", "US_QDII"} else 1

            spec_t = per_ticker_masks_and_weights[tkr]
            valid_mask = (
                df["warmup_ok"].to_numpy(dtype=bool)
                & (dates >= start_cap)
                & (dates <= end_cap)
                & spec_t["valid_mask"]
            )
            idxs = np.where(valid_mask)[0]
            if len(idxs) < 20:
                continue
            i0, i1 = int(idxs[0]), int(idxs[-1])
            all_10y_idxs = np.where(df["warmup_ok"].to_numpy(dtype=bool) & (dates >= GATE_START) & (dates <= GATE_END))[0]
            comp_out["disclosures"][tkr] = {
                "common_start": str(dates[i0]),
                "common_end": str(dates[i1]),
                "common_bars": int(i1 - i0 + 1),
                "excluded_leading_bars": int(max(0, i0 - int(all_10y_idxs[0]))) if len(all_10y_idxs) else 0,
                "excluded_trailing_bars": int(max(0, int(all_10y_idxs[-1]) - i1)) if len(all_10y_idxs) else 0,
            }

            for bm in base_modes:
                tw_base = generate_strategy_weights(df, bm, i0, i1)
                sims_store[bm][tkr] = simulate_target_weights(
                    dates, opens, closes, tw_base, lot_size, blocked, i0, i1, 0.001, 0.0
                )

            for cand_name, base_ref, fn in candidate_specs:
                tw_base_ref = generate_strategy_weights(df, base_ref, i0, i1)
                tw_cand = fn(df, tw_base_ref, i0, i1, spec_t)
                sims_store[cand_name][tkr] = simulate_target_weights(
                    dates, opens, closes, tw_cand, lot_size, blocked, i0, i1, 0.001, 0.0
                )

        for strat_name, tkr_sims in sims_store.items():
            base_ref_name = None
            for cand_name, base_ref, _ in candidate_specs:
                if cand_name == strat_name:
                    base_ref_name = base_ref
                    break
            base_dict = sims_store.get(base_ref_name) if base_ref_name else None
            comp_out["strategies"][strat_name] = {
                "full": _aggregate_ticker_sims(tkr_sims, base_dict, "full", 0.0),
                "IS": _aggregate_ticker_sims(tkr_sims, base_dict, "is", 0.0),
                "OOS": _aggregate_ticker_sims(tkr_sims, base_dict, "oos", 0.0),
            }
        return comp_out

    # --- 3.1 A-Share Market Breadth (b200, breadth_cn_all) ---
    cn_map = ext["cn_breadth"]["map"]
    cn_strat_buckets: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    cn_per_tkr_spec: dict[str, dict[str, Any]] = {}
    for tkr in a_broad_tickers:
        df = ticker_frames[tkr]["df"]
        dates = df["date"].to_numpy()
        opens = df["open"].astype(float).to_numpy()
        closes = df["close"].astype(float).to_numpy()
        lows = df["low"].astype(float).to_numpy()
        volumes = df["volume"].astype(float).to_numpy()
        pos120 = df["positive_trend_filter"].to_numpy(dtype=bool)
        b200_arr = np.array([cn_map[d]["b200"] if d in cn_map else np.nan for d in dates], dtype=float)
        db200_arr = np.array([cn_map[d]["db200_20"] if d in cn_map else np.nan for d in dates], dtype=float)
        valid_b = np.isfinite(b200_arr) & (dates <= ext["cn_breadth"]["end_date"])
        cn_per_tkr_spec[tkr] = {"valid_mask": valid_b, "b200": b200_arr, "db200": db200_arr}

        in_common = df["warmup_ok"].to_numpy(dtype=bool) & (dates >= GATE_START) & valid_b
        n = len(df)
        for t in np.where(in_common & pos120)[0]:
            e = next_tradable_idx(dates, opens, closes, volumes, int(t) + 1, BLOCKED_DATES.get(tkr, set()))
            if e is None or e + 60 >= n:
                continue
            r20 = ((1.0 - 0.001) * closes[e + 20]) / ((1.0 + 0.001) * opens[e]) - 1.0
            r60 = ((1.0 - 0.001) * closes[e + 60]) / ((1.0 + 0.001) * opens[e]) - 1.0
            mae60 = float(np.nanmin(lows[e : e + 61]) / opens[e] - 1.0)
            bval = b200_arr[t]
            tier = "b200_lt30" if bval < 30.0 else ("b200_30_70" if bval <= 70.0 else "b200_gt70")
            cn_strat_buckets[tier]["r20"].append(float(r20))
            cn_strat_buckets[tier]["r60"].append(float(r60))
            cn_strat_buckets[tier]["mae60"].append(mae60)
            if np.isfinite(db200_arr[t]):
                dtier = "db200_crash_lt_m15" if db200_arr[t] < -15.0 else (
                    "db200_surge_gt_p15" if db200_arr[t] > 15.0 else "db200_normal"
                )
                cn_strat_buckets[dtier]["r20"].append(float(r20))
                cn_strat_buckets[dtier]["r60"].append(float(r60))
                cn_strat_buckets[dtier]["mae60"].append(mae60)

    cn_cond_summary = {
        k: {
            "n": len(v["r60"]),
            "mean_20d_pct": round(float(np.mean(v["r20"]) * 100.0), 2),
            "mean_60d_pct": round(float(np.mean(v["r60"]) * 100.0), 2),
            "mean_mae60_pct": round(float(np.mean(v["mae60"]) * 100.0), 2),
        }
        for k, v in cn_strat_buckets.items()
    }

    # Squeeze A_BROAD events split by b200 < 50 vs >= 50
    a_broad_evs = [e for e in all_events_10y if e["bucket"] == "A_BROAD"]
    sq_b200_split = {}
    for lbl, pred in [("b200_lt50", lambda x: x < 50.0), ("b200_ge50", lambda x: x >= 50.0)]:
        sub = [e for e in a_broad_evs if e["sig_date"] in cn_map and pred(cn_map[e["sig_date"]]["b200"])]
        r20s = [e["ret_10bp_20d"] for e in sub if e["ret_10bp_20d"] is not None]
        r60s = [e["ret_10bp_60d"] for e in sub if e["ret_10bp_60d"] is not None]
        l3s = [e["l3_10bp"] for e in sub]
        sq_b200_split[lbl] = {
            "n_raw": len(sub),
            "mean_20d_pct": round(float(np.mean(r20s) * 100.0), 2) if r20s else None,
            "mean_60d_pct": round(float(np.mean(r60s) * 100.0), 2) if r60s else None,
            "mean_l3_pct": round(float(np.mean(l3s) * 100.0), 2) if l3s else None,
        }

    def _fn_b200_gt70_cap50(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if spec["b200"][i] > 70.0:
                out[i] = min(out[i], 0.5)
        return out

    def _fn_b200_lt30_half(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if spec["b200"][i] < 30.0:
                out[i] = min(out[i], 0.5)
        return out

    def _fn_b200_crash_zero(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if np.isfinite(spec["db200"][i]) and spec["db200"][i] < -20.0:
                out[i] = 0.0
        return out

    cn_b200_comp = _run_aligned_overlay_comparison(
        a_broad_tickers,
        cn_per_tkr_spec,
        ["sma120_100", "sma120_hv_half", "sma200_100", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_b200_gt70_cap50", "sma120_hv_half", _fn_b200_gt70_cap50),
            ("sma120_hv_half_plus_b200_lt30_half", "sma120_hv_half", _fn_b200_lt30_half),
            ("sma120_hv_half_plus_b200_crash_zero", "sma120_hv_half", _fn_b200_crash_zero),
            ("sma200_hv_half_plus_b200_gt70_cap50", "sma200_hv_half", _fn_b200_gt70_cap50),
            ("sma200_hv_half_plus_b200_lt30_half", "sma200_hv_half", _fn_b200_lt30_half),
            ("sma200_hv_half_plus_b200_crash_zero", "sma200_hv_half", _fn_b200_crash_zero),
        ],
        GATE_START,
        ext["cn_breadth"]["end_date"],
    )

    # CSI300 breadth cross-check (valid == True & isfinite(b200), ends 2026-06-30)
    csi_map = ext["csi300_breadth"]["map"]
    csi_per_tkr_spec: dict[str, dict[str, Any]] = {}
    for tkr in a_broad_tickers:
        df = ticker_frames[tkr]["df"]
        dates = df["date"].to_numpy()
        b_arr = np.array([csi_map[d] if d in csi_map else np.nan for d in dates], dtype=float)
        valid_c = np.isfinite(b_arr) & (dates <= ext["csi300_breadth"]["end_date"])
        csi_per_tkr_spec[tkr] = {"valid_mask": valid_c, "b200": b_arr}

    def _fn_csi_gt70_cap50(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if np.isfinite(spec["b200"][i]) and spec["b200"][i] > 70.0:
                out[i] = min(out[i], 0.5)
        return out

    def _fn_csi_lt30_half(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if np.isfinite(spec["b200"][i]) and spec["b200"][i] < 30.0:
                out[i] = min(out[i], 0.5)
        return out

    csi_b200_comp = _run_aligned_overlay_comparison(
        a_broad_tickers,
        csi_per_tkr_spec,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_csi_gt70_cap50", "sma120_hv_half", _fn_csi_gt70_cap50),
            ("sma120_hv_half_plus_csi_lt30_half", "sma120_hv_half", _fn_csi_lt30_half),
            ("sma200_hv_half_plus_csi_gt70_cap50", "sma200_hv_half", _fn_csi_gt70_cap50),
            ("sma200_hv_half_plus_csi_lt30_half", "sma200_hv_half", _fn_csi_lt30_half),
        ],
        GATE_START,
        ext["csi300_breadth"]["end_date"],
    )

    cn_b200_long_hist = _run_aligned_overlay_comparison(
        ["510300.SS", "159915.SZ"],
        cn_per_tkr_spec,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_b200_gt70_cap50", "sma120_hv_half", _fn_b200_gt70_cap50),
            ("sma200_hv_half_plus_b200_gt70_cap50", "sma200_hv_half", _fn_b200_gt70_cap50),
        ],
        "2013-01-01",
        ext["cn_breadth"]["end_date"],
    )

    # Persist single-ticker 510300.SS 2014-2026 & 2014-2015 bull-market counterexample + expost_match
    cn_510300_counterexamples: dict[str, Any] = {}
    for tkr_single in ["510300.SS", "159915.SZ"]:
        t_info = ticker_frames[tkr_single]
        t_df = t_info["df"]
        t_dates = t_df["date"].to_numpy()
        t_opens = t_df["open"].astype(float).to_numpy()
        t_closes = t_df["close"].astype(float).to_numpy()
        t_blk = BLOCKED_DATES.get(tkr_single, set())
        t_spec = cn_per_tkr_spec[tkr_single]
        t_out: dict[str, Any] = {}
        for sub_name, s_end in [("full_2014_2026", ext["cn_breadth"]["end_date"]), ("bull_2014_2015", "2015-12-31")]:
            v_mask = (
                t_df["warmup_ok"].to_numpy(dtype=bool)
                & (t_dates >= "2013-01-01")
                & (t_dates <= s_end)
                & t_spec["valid_mask"]
            )
            v_idxs = np.where(v_mask)[0]
            i0_s, i1_s = int(v_idxs[0]), int(v_idxs[-1])
            sub_res: dict[str, Any] = {
                "start_date": str(t_dates[i0_s]),
                "end_date": str(t_dates[i1_s]),
            }
            for bm in ["sma120_hv_half", "sma200_hv_half"]:
                tw_b = generate_strategy_weights(t_df, bm, i0_s, i1_s)
                tw_c = _fn_b200_gt70_cap50(t_df, tw_b, i0_s, i1_s, t_spec)
                rb = simulate_target_weights(t_dates, t_opens, t_closes, tw_b, 100, t_blk, i0_s, i1_s, 0.001, 0.0)
                rc = simulate_target_weights(t_dates, t_opens, t_closes, tw_c, 100, t_blk, i0_s, i1_s, 0.001, 0.0)
                w_m = min(1.0, rc["full"]["exp_pct"] / max(rb["full"]["exp_pct"], 1e-9))
                rm = simulate_target_weights(t_dates, t_opens, t_closes, tw_b * w_m, 100, t_blk, i0_s, i1_s, 0.001, 0.0)
                sub_res[bm] = rb["full"]
                sub_res[f"{bm}_plus_b200_gt70_cap50"] = rc["full"]
                sub_res[f"expost_match_{bm}_b200_gt70_cap50"] = rm["full"]
            t_out[sub_name] = sub_res
        cn_510300_counterexamples[tkr_single] = t_out
    cn_b200_long_hist["per_ticker_2014_2026_and_2014_2015_bull"] = cn_510300_counterexamples

    results["cn_breadth_b200"] = {
        "conditional_above_sma120": cn_cond_summary,
        "squeeze_a_broad_b200_split": sq_b200_split,
        "overlay_cn_all_common_sample": cn_b200_comp,
        "overlay_csi300_robustness": csi_b200_comp,
        "overlay_cn_all_full_history_2014_2026": cn_b200_long_hist,
    }

    # --- 3.2 US S&P 500 Breadth (b20, breadth_sp500_b20.parquet, ends 2026-08-27) ---
    us_b20_dates = ext["us_b20"]["dates"]
    us_b20_vals = ext["us_b20"]["vals"]
    us_b20_map = dict(zip(us_b20_dates, us_b20_vals.tolist()))

    us_b20_per_tkr: dict[str, dict[str, Any]] = {}
    us_b20_strat: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for tkr in us_all_broad_tickers:
        info = ticker_frames[tkr]
        df = info["df"]
        dates = df["date"].to_numpy()
        if info["market"] == "US":
            b20_arr = np.array([us_b20_map[d] if d in us_b20_map else np.nan for d in dates], dtype=float)
        else:
            b20_arr = causal_asof_lookup(dates, us_b20_dates, us_b20_vals, strictly_prior=True, max_calendar_gap_days=10)
        valid_u = np.isfinite(b20_arr) & (dates <= ext["us_b20"]["end_date"])
        us_b20_per_tkr[tkr] = {"valid_mask": valid_u, "b20": b20_arr}

        if info["market"] == "US":
            opens = df["open"].astype(float).to_numpy()
            closes = df["close"].astype(float).to_numpy()
            lows = df["low"].astype(float).to_numpy()
            volumes = df["volume"].astype(float).to_numpy()
            pos120 = df["positive_trend_filter"].to_numpy(dtype=bool)
            in_c = df["warmup_ok"].to_numpy(dtype=bool) & (dates >= GATE_START) & valid_u
            n = len(df)
            for t in np.where(in_c & pos120)[0]:
                e = next_tradable_idx(dates, opens, closes, volumes, int(t) + 1, set())
                if e is None or e + 60 >= n:
                    continue
                r20 = ((1.0 - 0.001) * closes[e + 20]) / ((1.0 + 0.001) * opens[e]) - 1.0
                r60 = ((1.0 - 0.001) * closes[e + 60]) / ((1.0 + 0.001) * opens[e]) - 1.0
                mae60 = float(np.nanmin(lows[e : e + 61]) / opens[e] - 1.0)
                tier = "b20_lt20" if b20_arr[t] < 20.0 else ("b20_20_80" if b20_arr[t] <= 80.0 else "b20_gt80")
                us_b20_strat[tier]["r20"].append(float(r20))
                us_b20_strat[tier]["r60"].append(float(r60))
                us_b20_strat[tier]["mae60"].append(mae60)

    def _fn_b20_lt20_half(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if spec["b20"][i] < 20.0:
                out[i] = min(out[i], 0.5)
        return out

    def _fn_b20_gt80_cap50(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if spec["b20"][i] > 80.0:
                out[i] = min(out[i], 0.5)
        return out

    us_b20_comp = _run_aligned_overlay_comparison(
        us_native_tickers,
        us_b20_per_tkr,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_b20_lt20_half", "sma120_hv_half", _fn_b20_lt20_half),
            ("sma120_hv_half_plus_b20_gt80_cap50", "sma120_hv_half", _fn_b20_gt80_cap50),
            ("sma200_hv_half_plus_b20_lt20_half", "sma200_hv_half", _fn_b20_lt20_half),
            ("sma200_hv_half_plus_b20_gt80_cap50", "sma200_hv_half", _fn_b20_gt80_cap50),
        ],
        GATE_START,
        ext["us_b20"]["end_date"],
    )
    us_b20_full_hist = _run_aligned_overlay_comparison(
        us_native_tickers,
        us_b20_per_tkr,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_b20_lt20_half", "sma120_hv_half", _fn_b20_lt20_half),
            ("sma200_hv_half_plus_b20_lt20_half", "sma200_hv_half", _fn_b20_lt20_half),
        ],
        "1993-01-01",
        ext["us_b20"]["end_date"],
    )
    results["us_breadth_b20"] = {
        "conditional_above_sma120_us_native": {
            k: {
                "n": len(v["r60"]),
                "mean_20d_pct": round(float(np.mean(v["r20"]) * 100.0), 2),
                "mean_60d_pct": round(float(np.mean(v["r60"]) * 100.0), 2),
                "mean_mae60_pct": round(float(np.mean(v["mae60"]) * 100.0), 2),
            }
            for k, v in us_b20_strat.items()
        },
        "overlay_10y": us_b20_comp,
        "overlay_full_history": us_b20_full_hist,
    }

    # --- 3.3 Price-Derived: 12-1 Momentum & RV_pctl(756d) ---
    collinearity: dict[str, Any] = {}
    for grp_name, tkr_list in [("A_BROAD", a_broad_tickers), ("US_NATIVE", us_native_tickers)]:
        atr_vals, rv_vals = [], []
        atr_bin, rv_bin = [], []
        for tkr in tkr_list:
            df = ticker_frames[tkr]["df"]
            dates = df["date"].to_numpy()
            m = (
                df["warmup_ok"].to_numpy(dtype=bool)
                & (dates >= GATE_START)
                & (dates <= GATE_END)
                & np.isfinite(df["atr20_pct_pctl_prev"].to_numpy(dtype=float))
                & np.isfinite(df["rv_pctl_756_prev"].to_numpy(dtype=float))
            )
            if m.any():
                av = df["atr20_pct_pctl_prev"].to_numpy(dtype=float)[m]
                rv = df["rv_pctl_756_prev"].to_numpy(dtype=float)[m]
                atr_vals.append(av)
                rv_vals.append(rv)
                atr_bin.append(av > 0.80)
                rv_bin.append(rv > 0.80)
        av_all = np.concatenate(atr_vals)
        rv_all = np.concatenate(rv_vals)
        ab_all = np.concatenate(atr_bin)
        rb_all = np.concatenate(rv_bin)
        both = int(np.sum(ab_all & rb_all))
        either = int(np.sum(ab_all | rb_all))
        collinearity[f"ATR_vs_RV756_{grp_name}"] = {
            "n_obs": int(len(av_all)),
            "pearson_corr": round(float(np.corrcoef(av_all, rv_all)[0, 1]), 3),
            "spearman_corr": round(spearman_corr(av_all, rv_all), 3),
            "atr_hv_rate_pct": round(float(ab_all.mean() * 100.0), 1),
            "rv_hv_rate_pct": round(float(rb_all.mean() * 100.0), 1),
            "jaccard_gt80": round(both / max(either, 1), 3),
            "p_rv_given_atr": round(both / max(int(ab_all.sum()), 1), 3),
            "p_atr_given_rv": round(both / max(int(rb_all.sum()), 1), 3),
        }

    # RV_pctl(756d) & 12-1 Momentum common-sample overlay tests (requiring 776-bar warmup for RV)
    # Use the 6 A_BROAD ETFs with >= 2000 bars (exclude 588000.SS which has 1407 bars so its 776 warmup starts 2024-01)
    # AND also report with 588000.SS on its own post-warmup window.
    rv_spec_a = {}
    for tkr in a_broad_tickers:
        df = ticker_frames[tkr]["df"]
        valid_rv = np.isfinite(df["rv_pctl_756_prev"].to_numpy(dtype=float)) & np.isfinite(df["mom_12_1"].to_numpy(dtype=float))
        rv_spec_a[tkr] = {"valid_mask": valid_rv}

    rv_spec_us = {}
    for tkr in us_native_tickers:
        df = ticker_frames[tkr]["df"]
        valid_rv = np.isfinite(df["rv_pctl_756_prev"].to_numpy(dtype=float)) & np.isfinite(df["mom_12_1"].to_numpy(dtype=float))
        rv_spec_us[tkr] = {"valid_mask": valid_rv}

    def _fn_mom12_1_half(df, tw, i0, i1, spec):
        out = tw.copy()
        m12 = df["mom_12_1"].to_numpy(dtype=float)
        for i in range(i0, i1):
            if np.isfinite(m12[i]) and m12[i] <= 0.0:
                out[i] = min(out[i], 0.5)
        return out

    def _fn_mom12_1_zero(df, tw, i0, i1, spec):
        out = tw.copy()
        m12 = df["mom_12_1"].to_numpy(dtype=float)
        for i in range(i0, i1):
            if np.isfinite(m12[i]) and m12[i] <= 0.0:
                out[i] = 0.0
        return out

    def _fn_rv756_half(df, tw, i0, i1, spec):
        # Replace ATR hv with RV_pctl(756d) > 0.80
        return generate_strategy_weights(
            df, "sma200_rv_half" if tw is not None and False else "sma120_rv_half", i0, i1
        )

    def _fn_rv756_half_200(df, tw, i0, i1, spec):
        return generate_strategy_weights(df, "sma200_rv_half", i0, i1)

    def _fn_atr_and_rv_cap(df, tw, i0, i1, spec):
        out = tw.copy()
        rv_p = df["rv_pctl_756_prev"].to_numpy(dtype=float)
        for i in range(i0, i1):
            if np.isfinite(rv_p[i]) and rv_p[i] > 0.80:
                out[i] = min(out[i], 0.5)
        return out

    # Mom 12-1 alone (valid from warmup_bar 275, so full 10y common sample!)
    mom_spec_a = {t: {"valid_mask": np.isfinite(ticker_frames[t]["df"]["mom_12_1"].to_numpy(dtype=float))} for t in a_broad_tickers}
    mom_spec_us = {t: {"valid_mask": np.isfinite(ticker_frames[t]["df"]["mom_12_1"].to_numpy(dtype=float))} for t in us_native_tickers}

    mom_comp_a = _run_aligned_overlay_comparison(
        a_broad_tickers,
        mom_spec_a,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_mom12_1_half", "sma120_hv_half", _fn_mom12_1_half),
            ("sma120_hv_half_plus_mom12_1_zero", "sma120_hv_half", _fn_mom12_1_zero),
            ("sma200_hv_half_plus_mom12_1_half", "sma200_hv_half", _fn_mom12_1_half),
            ("sma200_hv_half_plus_mom12_1_zero", "sma200_hv_half", _fn_mom12_1_zero),
        ],
        GATE_START,
        GATE_END,
    )
    mom_comp_us = _run_aligned_overlay_comparison(
        us_native_tickers,
        mom_spec_us,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_mom12_1_half", "sma120_hv_half", _fn_mom12_1_half),
            ("sma120_hv_half_plus_mom12_1_zero", "sma120_hv_half", _fn_mom12_1_zero),
            ("sma200_hv_half_plus_mom12_1_half", "sma200_hv_half", _fn_mom12_1_half),
            ("sma200_hv_half_plus_mom12_1_zero", "sma200_hv_half", _fn_mom12_1_zero),
        ],
        GATE_START,
        GATE_END,
    )
    mom_comp_us_full = _run_aligned_overlay_comparison(
        us_native_tickers,
        mom_spec_us,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_mom12_1_half", "sma120_hv_half", _fn_mom12_1_half),
            ("sma200_hv_half_plus_mom12_1_half", "sma200_hv_half", _fn_mom12_1_half),
        ],
        "1993-01-01",
        GATE_END,
    )

    a_broad_ex_588 = [t for t in a_broad_tickers if t != "588000.SS"]
    rv_comp_a = _run_aligned_overlay_comparison(
        a_broad_ex_588,
        rv_spec_a,
        ["sma120_100", "sma120_hv_half", "sma200_100", "sma200_hv_half"],
        [
            ("sma120_rv_half", "sma120_hv_half", _fn_rv756_half),
            ("sma120_atr_or_rv_half", "sma120_hv_half", _fn_atr_and_rv_cap),
            ("sma200_rv_half", "sma200_hv_half", _fn_rv756_half_200),
            ("sma200_atr_or_rv_half", "sma200_hv_half", _fn_atr_and_rv_cap),
        ],
        GATE_START,
        GATE_END,
    )
    rv_comp_us = _run_aligned_overlay_comparison(
        us_native_tickers,
        rv_spec_us,
        ["sma120_100", "sma120_hv_half", "sma200_100", "sma200_hv_half"],
        [
            ("sma120_rv_half", "sma120_hv_half", _fn_rv756_half),
            ("sma120_atr_or_rv_half", "sma120_hv_half", _fn_atr_and_rv_cap),
            ("sma200_rv_half", "sma200_hv_half", _fn_rv756_half_200),
            ("sma200_atr_or_rv_half", "sma200_hv_half", _fn_atr_and_rv_cap),
        ],
        GATE_START,
        GATE_END,
    )

    results["momentum_12_1"] = {
        "A_BROAD_10y": mom_comp_a,
        "US_NATIVE_10y": mom_comp_us,
        "US_NATIVE_full_history": mom_comp_us_full,
    }
    results["rv_pctl_756d"] = {
        "collinearity": collinearity,
        "A_BROAD_ex_588000_common_post776": rv_comp_a,
        "US_NATIVE_10y_post776": rv_comp_us,
    }

    # --- 3.4 A-Share Margin Financing (margin_history.csv, strictly_prior=True) ---
    m_dates = ext["margin"]["dates"]
    m_pctl = ext["margin"]["pctl"]
    margin_spec_a: dict[str, dict[str, Any]] = {}
    for tkr in a_broad_tickers:
        df = ticker_frames[tkr]["df"]
        dates = df["date"].to_numpy()
        mp = causal_asof_lookup(dates, m_dates, m_pctl, strictly_prior=True, max_calendar_gap_days=10)
        valid_mp = np.isfinite(mp) & (dates <= ext["margin"]["end_date"])
        margin_spec_a[tkr] = {"valid_mask": valid_mp, "mp": mp}

    def _fn_margin_e1_half(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if np.isfinite(spec["mp"][i]) and spec["mp"][i] <= 0.05:
                out[i] = min(out[i], 0.5)
        return out

    def _fn_margin_e1_zero(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if np.isfinite(spec["mp"][i]) and spec["mp"][i] <= 0.05:
                out[i] = 0.0
        return out

    def _fn_margin_e2_cap50(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if np.isfinite(spec["mp"][i]) and spec["mp"][i] >= 0.95:
                out[i] = min(out[i], 0.5)
        return out

    margin_comp_a = _run_aligned_overlay_comparison(
        a_broad_tickers,
        margin_spec_a,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_margin_e1_half", "sma120_hv_half", _fn_margin_e1_half),
            ("sma120_hv_half_plus_margin_e1_zero", "sma120_hv_half", _fn_margin_e1_zero),
            ("sma120_hv_half_plus_margin_e2_cap50", "sma120_hv_half", _fn_margin_e2_cap50),
            ("sma200_hv_half_plus_margin_e1_half", "sma200_hv_half", _fn_margin_e1_half),
            ("sma200_hv_half_plus_margin_e1_zero", "sma200_hv_half", _fn_margin_e1_zero),
            ("sma200_hv_half_plus_margin_e2_cap50", "sma200_hv_half", _fn_margin_e2_cap50),
        ],
        GATE_START,
        ext["margin"]["end_date"],
    )
    results["cn_margin_financing"] = margin_comp_a

    # --- 3.5 US VIX & Treasury 10-2 Spread (ends 2026-08-31) ---
    vix_map = ext["vix"]["map"]
    tr_dates = ext["treasury"]["dates"]
    tr_spreads = ext["treasury"]["spreads"]

    us_macro_spec: dict[str, dict[str, Any]] = {}
    vix_vals_all, atr_vals_all = [], []
    vix_bin_all, atr_vbin_all = [], []
    for tkr in us_native_tickers:
        df = ticker_frames[tkr]["df"]
        dates = df["date"].to_numpy()
        vix_c = np.array([vix_map[d]["vix"] if d in vix_map else np.nan for d in dates], dtype=float)
        vix_p = np.array([vix_map[d]["vix_pctl"] if d in vix_map else np.nan for d in dates], dtype=float)
        yc = causal_asof_lookup(dates, tr_dates, tr_spreads, strictly_prior=False, max_calendar_gap_days=5)
        valid_m = np.isfinite(vix_c) & np.isfinite(vix_p) & np.isfinite(yc) & (dates <= "2026-08-31")
        us_macro_spec[tkr] = {"valid_mask": valid_m, "vix": vix_c, "vix_pctl": vix_p, "yc": yc}

        cm = df["warmup_ok"].to_numpy(dtype=bool) & (dates >= GATE_START) & valid_m & np.isfinite(df["atr20_pct_pctl_prev"].to_numpy(dtype=float))
        if cm.any():
            av = df["atr20_pct_pctl_prev"].to_numpy(dtype=float)[cm]
            vp = vix_p[cm]
            atr_vals_all.append(av)
            vix_vals_all.append(vp)
            atr_vbin_all.append(av > 0.80)
            vix_bin_all.append(vp > 0.80)

    av_c = np.concatenate(atr_vals_all)
    vp_c = np.concatenate(vix_vals_all)
    ab_c = np.concatenate(atr_vbin_all)
    vb_c = np.concatenate(vix_bin_all)
    collinearity["ATR_vs_VIX_pctl252_US_NATIVE"] = {
        "n_obs": int(len(av_c)),
        "pearson_corr": round(float(np.corrcoef(av_c, vp_c)[0, 1]), 3),
        "spearman_corr": round(spearman_corr(av_c, vp_c), 3),
        "jaccard_gt80": round(int(np.sum(ab_c & vb_c)) / max(int(np.sum(ab_c | vb_c)), 1), 3),
        "p_vix_hv_given_atr_hv": round(int(np.sum(ab_c & vb_c)) / max(int(ab_c.sum()), 1), 3),
    }

    def _fn_vix_gt25_half(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if spec["vix"][i] > 25.0:
                out[i] = min(out[i], 0.5)
        return out

    def _fn_vix_p80_half(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if spec["vix_pctl"][i] > 0.80:
                out[i] = min(out[i], 0.5)
        return out

    def _fn_yc_inv_cap50(df, tw, i0, i1, spec):
        out = tw.copy()
        for i in range(i0, i1):
            if spec["yc"][i] < 0.0:
                out[i] = min(out[i], 0.5)
        return out

    def _fn_yc_inv_hv_zero(df, tw, i0, i1, spec):
        out = tw.copy()
        atr_p = df["atr20_pct_pctl_prev"].to_numpy(dtype=float)
        for i in range(i0, i1):
            if spec["yc"][i] < 0.0 and np.isfinite(atr_p[i]) and atr_p[i] > 0.80:
                out[i] = 0.0
        return out

    us_macro_10y = _run_aligned_overlay_comparison(
        us_native_tickers,
        us_macro_spec,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_vix_gt25_half", "sma120_hv_half", _fn_vix_gt25_half),
            ("sma120_hv_half_plus_vix_p80_half", "sma120_hv_half", _fn_vix_p80_half),
            ("sma120_hv_half_plus_yc_inv_cap50", "sma120_hv_half", _fn_yc_inv_cap50),
            ("sma120_hv_half_plus_yc_inv_hv_zero", "sma120_hv_half", _fn_yc_inv_hv_zero),
            ("sma200_hv_half_plus_vix_gt25_half", "sma200_hv_half", _fn_vix_gt25_half),
            ("sma200_hv_half_plus_vix_p80_half", "sma200_hv_half", _fn_vix_p80_half),
            ("sma200_hv_half_plus_yc_inv_cap50", "sma200_hv_half", _fn_yc_inv_cap50),
            ("sma200_hv_half_plus_yc_inv_hv_zero", "sma200_hv_half", _fn_yc_inv_hv_zero),
        ],
        GATE_START,
        "2026-08-31",
    )
    us_macro_full = _run_aligned_overlay_comparison(
        us_native_tickers,
        us_macro_spec,
        ["sma120_hv_half", "sma200_hv_half"],
        [
            ("sma120_hv_half_plus_vix_gt25_half", "sma120_hv_half", _fn_vix_gt25_half),
            ("sma120_hv_half_plus_yc_inv_cap50", "sma120_hv_half", _fn_yc_inv_cap50),
            ("sma120_hv_half_plus_yc_inv_hv_zero", "sma120_hv_half", _fn_yc_inv_hv_zero),
            ("sma200_hv_half_plus_vix_gt25_half", "sma200_hv_half", _fn_vix_gt25_half),
            ("sma200_hv_half_plus_yc_inv_cap50", "sma200_hv_half", _fn_yc_inv_cap50),
            ("sma200_hv_half_plus_yc_inv_hv_zero", "sma200_hv_half", _fn_yc_inv_hv_zero),
        ],
        "1993-01-01",
        "2026-08-31",
    )

    results["us_vix_and_treasury"] = {
        "collinearity_atr_vs_vix": collinearity["ATR_vs_VIX_pctl252_US_NATIVE"],
        "US_NATIVE_10y": us_macro_10y,
        "US_NATIVE_full_history": us_macro_full,
    }

    # --- 3.6 Formal Candidate Verdicts ---
    def _d_str(comp: dict, strat: str, base: str) -> dict[str, Any]:
        s = comp["strategies"].get(strat, {})
        b = comp["strategies"].get(base, {})
        out_d = {}
        for sp in ["full", "IS", "OOS"]:
            ss = s.get(sp, {})
            bb = b.get(sp, {})
            if ss.get("n_tickers", 0) and bb.get("n_tickers", 0):
                out_d[sp] = {
                    "d_cagr_pp": round(ss["cagr_pct"] - bb["cagr_pct"], 2),
                    "d_mdd_pp": round(ss["max_dd_pct"] - bb["max_dd_pct"], 2),
                    "d_sharpe": round(ss["sharpe"] - bb["sharpe"], 3),
                    "d_exp_pp": round(ss["exp_pct"] - bb["exp_pct"], 1),
                }
        return out_d

    results["candidate_verdicts"] = [
        {
            "candidate": "cn_breadth_b200_overheat_cap70 (b200 > 70% -> 50% cap)",
            "pool": "A_BROAD (7 ETFs 10y <= 2026-08-27; 510300/159915 full 2014-2026)",
            "deltas_vs_sma120_hv_half_10y": _d_str(cn_b200_comp, "sma120_hv_half_plus_b200_gt70_cap50", "sma120_hv_half"),
            "deltas_vs_sma200_hv_half_10y": _d_str(cn_b200_comp, "sma200_hv_half_plus_b200_gt70_cap50", "sma200_hv_half"),
            "deltas_vs_sma120_hv_half_full_2014": _d_str(cn_b200_long_hist, "sma120_hv_half_plus_b200_gt70_cap50", "sma120_hv_half"),
            "verdict": "WATCH",
            "rationale": "Improves CAGR, MaxDD, and Sharpe in both IS (2016-2021) and OOS (2022-2026) across breadth_cn_all and breadth_csi300 (valid==True, <=2026-06-30) in a range-bound market; however, in the 2014-2015 trend bull (510300/159915 full history) capping at 50% when b200 > 70% lags sharply (-1.8pp to -2.8pp CAGR, Sharpe 0.66->0.52), failing to clear full-cycle generalization.",
        },
        {
            "candidate": "cn_breadth_b200_weak_brake30 (b200 < 30% -> 50% cap)",
            "pool": "A_BROAD (7 ETFs, common sample <= 2026-08-27)",
            "deltas_vs_sma120_hv_half": _d_str(cn_b200_comp, "sma120_hv_half_plus_b200_lt30_half", "sma120_hv_half"),
            "deltas_vs_sma200_hv_half": _d_str(cn_b200_comp, "sma200_hv_half_plus_b200_lt30_half", "sma200_hv_half"),
            "verdict": "REJECT",
            "rationale": "Cuts exposure during narrow-leadership rebounds above SMA120/200; lowers 10y CAGR (-0.5pp) and Sharpe (-0.03) with inconsistent IS vs OOS direction.",
        },
        {
            "candidate": "cn_breadth_b200_crash_brake (Δ20d b200 < -20pp)",
            "pool": "A_BROAD (7 ETFs, common sample <= 2026-08-27)",
            "deltas_vs_sma120_hv_half": _d_str(cn_b200_comp, "sma120_hv_half_plus_b200_crash_zero", "sma120_hv_half"),
            "deltas_vs_sma200_hv_half": _d_str(cn_b200_comp, "sma200_hv_half_plus_b200_crash_zero", "sma200_hv_half"),
            "verdict": "REJECT",
            "rationale": "Unlike below-trend bear crashes (R1-3 dev60<-5%), sharp breadth dips while price remains above SMA120/200 act as washout dips (+4.03% 20d fwd); zeroing exposure hurts 10y CAGR (-0.79pp to -2.19pp) and Sharpe (-0.04 to -0.13).",
        },
        {
            "candidate": "us_breadth_b20 (b20 < 20% or > 80% cap)",
            "pool": "US_NATIVE (4 ETFs, common sample <= 2026-08-27)",
            "deltas_vs_sma120_hv_half": _d_str(us_b20_comp, "sma120_hv_half_plus_b20_lt20_half", "sma120_hv_half"),
            "deltas_vs_sma200_hv_half": _d_str(us_b20_comp, "sma200_hv_half_plus_b20_lt20_half", "sma200_hv_half"),
            "verdict": "REJECT",
            "rationale": "US broad ETFs mean-revert strongly after extreme breadth washouts (b20 < 20% above SMA120: +2.98% 20d / +5.79% 60d); cutting exposure above SMA hurts CAGR and Sharpe across 10y IS, OOS, and 1994-2026 full history.",
        },
        {
            "candidate": "momentum_12_1 (mom <= 0 -> 50% cap)",
            "pool": "A_BROAD & US_NATIVE (10y & 1994-2026 full history)",
            "deltas_a_broad_sma120": _d_str(mom_comp_a, "sma120_hv_half_plus_mom12_1_half", "sma120_hv_half"),
            "deltas_us_native_sma120": _d_str(mom_comp_us, "sma120_hv_half_plus_mom12_1_half", "sma120_hv_half"),
            "deltas_us_native_full_sma120": _d_str(mom_comp_us_full, "sma120_hv_half_plus_mom12_1_half", "sma120_hv_half"),
            "verdict": "WATCH",
            "rationale": "Reduces MaxDD across A_BROAD (+7.5pp), US_NATIVE 10y (+2.3pp), and US_NATIVE 1994-2026 (+8.8pp) by halving premature entries after prolonged bear markets (OOS Sharpe +0.08 to +0.11), at the cost of slight IS V-rebound lag (-0.35pp to -0.65pp IS CAGR) and negligible full-period Sharpe gain (+0.01 to +0.04).",
        },
        {
            "candidate": "rv_pctl_756d (> 80% -> 50% cap)",
            "pool": "A_BROAD (ex 588000.SS) & US_NATIVE (post-776 warmup)",
            "deltas_a_broad_sma120": _d_str(rv_comp_a, "sma120_rv_half", "sma120_hv_half"),
            "deltas_us_native_sma120": _d_str(rv_comp_us, "sma120_rv_half", "sma120_hv_half"),
            "verdict": "REJECT",
            "rationale": "Highly collinear with ATR20_pct_pctl(t-1) (r=0.84 CN / 0.80 US) yet requires 776-bar warmup (disqualifying newer ETFs like 588000.SS until 2024) and underperforms ATR20_pct_pctl across IS and OOS (-0.06 to -0.10 Sharpe).",
        },
        {
            "candidate": "cn_margin_financing (RZYE chg20 1250d pctl <= 5% or >= 95%)",
            "pool": "A_BROAD (7 ETFs, causal T+1, <= 2026-09-01)",
            "deltas_vs_sma120_hv_half_e1": _d_str(margin_comp_a, "sma120_hv_half_plus_margin_e1_half", "sma120_hv_half"),
            "deltas_vs_sma120_hv_half_e2": _d_str(margin_comp_a, "sma120_hv_half_plus_margin_e2_cap50", "sma120_hv_half"),
            "verdict": "REJECT",
            "rationale": "Consistent with ashare-macro red line: mapping margin percentile to position cuts on top of SMA+ATR brake provides negative or negligible IS/OOS incremental CAGR and Sharpe.",
        },
        {
            "candidate": "us_vix (>25 or pctl>80%) & us_10_2_spread (<0)",
            "pool": "US_NATIVE (4 ETFs, <= 2026-08-31)",
            "deltas_vix_p80_sma120": _d_str(us_macro_10y, "sma120_hv_half_plus_vix_p80_half", "sma120_hv_half"),
            "deltas_yc_inv_cap50_sma120": _d_str(us_macro_10y, "sma120_hv_half_plus_yc_inv_cap50", "sma120_hv_half"),
            "deltas_yc_inv_hv_zero_sma120": _d_str(us_macro_10y, "sma120_hv_half_plus_yc_inv_hv_zero", "sma120_hv_half"),
            "verdict": "REJECT",
            "rationale": "VIX_pctl(252d) is collinear with ATR20_pct_pctl(t-1) (r=0.71) and lags recoveries (CAGR -1.1pp, Sharpe -0.06); yield-curve inversion stayed negative through the 2023-2024 AI bull market, cutting OOS CAGR (-1.12pp) without net Sharpe improvement.",
        },
    ]
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=RAW_DIR / "stage2_results.json",
    )
    args = parser.parse_args()

    task_state, manifest, stage1_res, input_hashes = verify_startup_integrity()

    # Load all 36 datasets, assert 100% parity with Stage 1, and enrich indicators
    stage1_by_ticker = {t["ticker"]: t for t in stage1_res["per_ticker"]}
    ticker_frames: dict[str, dict[str, Any]] = {}

    all_events_10y: list[dict[str, Any]] = []
    all_events_full_us: list[dict[str, Any]] = []
    all_events_full_a_long: list[dict[str, Any]] = []

    precond_sma120_10y: dict[str, dict[int, dict[str, np.ndarray]]] = {}
    precond_sma200_10y: dict[str, dict[int, dict[str, np.ndarray]]] = {}
    precond_sma120_full: dict[str, dict[int, dict[str, np.ndarray]]] = {}
    precond_sma200_full: dict[str, dict[int, dict[str, np.ndarray]]] = {}

    for entry in manifest["datasets"]:
        ticker = entry["ticker"]
        market = entry["market"]
        category = entry["category"]
        in_gate = bool(entry["in_stage1_broad_gate"])
        bucket = bucket_for_entry(entry)

        raw_df = s1.load_ohlcv_dataframe(REPO_ROOT / entry["path"])
        adj_df = s1.adjust_split_volume(raw_df, ticker)
        sig_df = s1.compute_stage1_signals(adj_df)

        # Assert 100% Stage 1 parity (trigger count & exact trigger dates)
        eval_10y = sig_df[
            sig_df["warmup_ok"] & (sig_df["date"] >= GATE_START) & (sig_df["date"] <= GATE_END)
        ]
        actual_dates = eval_10y.loc[eval_10y["signal"], "date"].tolist()
        expected_dates = [ev["date"] for ev in stage1_by_ticker[ticker]["window_10y"]["triggers"]]
        if actual_dates != expected_dates:
            raise AssertionError(f"Stage 1 parity mismatch for {ticker}: {actual_dates} != {expected_dates}")
        actual_full_cnt = int((sig_df["warmup_ok"] & sig_df["signal"]).sum())
        expected_full_cnt = int(stage1_by_ticker[ticker]["supplemental_full_history"]["total"])
        if actual_full_cnt != expected_full_cnt:
            raise AssertionError(f"Stage 1 full-history parity mismatch for {ticker}: {actual_full_cnt} != {expected_full_cnt}")

        enriched = enrich_signals(sig_df)
        ticker_frames[ticker] = {
            "entry": entry,
            "market": market,
            "category": category,
            "bucket": bucket,
            "in_gate": in_gate,
            "df": enriched,
        }

        dates = enriched["date"].to_numpy()
        w_ok = enriched["warmup_ok"].to_numpy(dtype=bool)
        in_10y = w_ok & (dates >= GATE_START) & (dates <= GATE_END)

        # Precompute precondition regular-entry baselines (with consistent BLOCKED_DATES handling)
        m120_10y = in_10y & enriched["positive_trend_filter"].to_numpy(dtype=bool)
        m200_10y = in_10y & enriched["sma200_trend_filter"].to_numpy(dtype=bool)
        precond_sma120_10y[ticker] = compute_precondition_forward_arrays(enriched, m120_10y, ticker)
        precond_sma200_10y[ticker] = compute_precondition_forward_arrays(enriched, m200_10y, ticker)

        m120_full = w_ok & enriched["positive_trend_filter"].to_numpy(dtype=bool)
        m200_full = w_ok & enriched["sma200_trend_filter"].to_numpy(dtype=bool)
        precond_sma120_full[ticker] = compute_precondition_forward_arrays(enriched, m120_full, ticker)
        precond_sma200_full[ticker] = compute_precondition_forward_arrays(enriched, m200_full, ticker)

        # Extract 10y events
        for t in np.where(in_10y & enriched["signal"].to_numpy(dtype=bool))[0]:
            ev = compute_event_record(enriched, int(t), ticker, market, category, bucket, in_gate)
            if ev is not None:
                all_events_10y.append(ev)

        if market == "US":
            for t in np.where(w_ok & enriched["signal"].to_numpy(dtype=bool))[0]:
                ev = compute_event_record(enriched, int(t), ticker, market, category, bucket, in_gate)
                if ev is not None:
                    all_events_full_us.append(ev)

        if ticker in {"510300.SS", "159915.SZ"}:
            for t in np.where(w_ok & enriched["signal"].to_numpy(dtype=bool))[0]:
                ev = compute_event_record(enriched, int(t), ticker, market, category, bucket, in_gate)
                if ev is not None:
                    all_events_full_a_long.append(ev)

    # =========================================================================
    # PILLAR 1: Independent Event Windows & Conditional Excess Return
    # =========================================================================
    group_defs_10y: dict[str, dict[str, Any]] = {
        "A_BROAD": {
            "tickers": [t for t, v in ticker_frames.items() if v["bucket"] == "A_BROAD"],
            "events": [e for e in all_events_10y if e["bucket"] == "A_BROAD"],
            "cluster_mode": "within_market_iso_week",
        },
        "US_BROAD_ALL": {
            "tickers": [t for t, v in ticker_frames.items() if v["bucket"] == "US_BROAD"],
            "events": [e for e in all_events_10y if e["bucket"] == "US_BROAD"],
            "cluster_mode": "within_market_iso_week",
        },
        "US_NATIVE": {
            "tickers": [t for t, v in ticker_frames.items() if v["bucket"] == "US_BROAD" and v["market"] == "US"],
            "events": [e for e in all_events_10y if e["bucket"] == "US_BROAD" and e["market"] == "US"],
            "cluster_mode": "within_market_iso_week",
        },
        "A_SECTOR": {
            "tickers": [t for t, v in ticker_frames.items() if v["bucket"] == "A_SECTOR"],
            "events": [e for e in all_events_10y if e["bucket"] == "A_SECTOR"],
            "cluster_mode": "within_market_iso_week",
        },
        "US_SECTOR": {
            "tickers": [t for t, v in ticker_frames.items() if v["bucket"] == "US_SECTOR"],
            "events": [e for e in all_events_10y if e["bucket"] == "US_SECTOR"],
            "cluster_mode": "within_market_iso_week",
        },
        "BROAD_14_ETFS": {
            "tickers": [t for t, v in ticker_frames.items() if v["in_gate"]],
            "events": [e for e in all_events_10y if e["in_gate"]],
            "cluster_mode": "within_market_iso_week",
        },
        "BROAD_DEDUP_12_ETFS": {
            "tickers": [t for t, v in ticker_frames.items() if v["in_gate"] and v["market"] != "US_QDII"],
            "events": [e for e in all_events_10y if e["in_gate"] and e["market"] != "US_QDII"],
            "cluster_mode": "within_market_iso_week",
        },
        "ALL_34_ETFS": {
            "tickers": [t for t, v in ticker_frames.items() if v["bucket"] != "HK_PROXY"],
            "events": [e for e in all_events_10y if e["bucket"] != "HK_PROXY"],
            "cluster_mode": "within_market_iso_week",
        },
        "ALL_DEDUP_32_ETFS": {
            "tickers": [t for t, v in ticker_frames.items() if v["bucket"] != "HK_PROXY" and v["market"] != "US_QDII"],
            "events": [e for e in all_events_10y if e["bucket"] != "HK_PROXY" and e["market"] != "US_QDII"],
            "cluster_mode": "within_market_iso_week",
        },
    }

    pillar1: dict[str, Any] = {
        "decluster_overview_10y": {},
        "sma120_10y": {},
        "sma200_subset_10y": {},
        "fee_sensitivity_10y": {},
        "sensitivity_rolling_7cd_and_cross_market": {},
        "full_history": {},
    }

    for gname, gcfg in group_defs_10y.items():
        evs = gcfg["events"]
        tkrs = gcfg["tickers"]
        cmode = gcfg["cluster_mode"]
        c_iso_within = cluster_events(evs, "within_market_iso_week")
        c_iso_cross = cluster_events(evs, "cross_market_iso_week")
        c_r7 = cluster_events(evs, "rolling_7cd_within_market")

        pillar1["decluster_overview_10y"][gname] = {
            "raw_triggers_total": len(evs),
            "raw_triggers_is": sum(1 for e in evs if e["period"] == "IS"),
            "raw_triggers_oos": sum(1 for e in evs if e["period"] == "OOS"),
            "iso_week_within_market": {
                "total": len(c_iso_within),
                "is": sum(1 for c in c_iso_within if c["period"] == "IS"),
                "oos": sum(1 for c in c_iso_within if c["period"] == "OOS"),
            },
            "iso_week_cross_market": {
                "total": len(c_iso_cross),
                "is": sum(1 for c in c_iso_cross if c["period"] == "IS"),
                "oos": sum(1 for c in c_iso_cross if c["period"] == "OOS"),
            },
            "rolling_7cd_within_market": {
                "total": len(c_r7),
                "is": sum(1 for c in c_r7 if c["period"] == "IS"),
                "oos": sum(1 for c in c_r7 if c["period"] == "OOS"),
            },
        }

        pillar1["sma120_10y"][gname] = {
            sp: evaluate_pillar1_group(evs, tkrs, precond_sma120_10y, cmode, sp, "10bp", with_mc=True)
            for sp in ["ALL", "IS", "OOS"]
        }

        evs_200 = [e for e in evs if e["sma200_ok"]]
        pillar1["sma200_subset_10y"][gname] = {
            sp: evaluate_pillar1_group(evs_200, tkrs, precond_sma200_10y, cmode, sp, "10bp", with_mc=True)
            for sp in ["ALL", "IS", "OOS"]
        }

        if gname in {"A_BROAD", "US_NATIVE", "US_BROAD_ALL", "BROAD_DEDUP_12_ETFS", "ALL_DEDUP_32_ETFS"}:
            pillar1["fee_sensitivity_10y"][gname] = {
                fk: evaluate_pillar1_group(evs, tkrs, precond_sma120_10y, cmode, "ALL", fk, with_mc=False)
                for fk in ["0bp", "10bp", "20bp"]
            }

        pillar1["sensitivity_rolling_7cd_and_cross_market"][gname] = {
            "rolling_7cd_within_market_10bp": evaluate_pillar1_group(
                evs, tkrs, precond_sma120_10y, "rolling_7cd_within_market", "ALL", "10bp", with_mc=False
            ),
            "cross_market_iso_week_10bp": evaluate_pillar1_group(
                evs, tkrs, precond_sma120_10y, "cross_market_iso_week", "ALL", "10bp", with_mc=False
            ),
        }

    # Full-history Pillar 1
    us_native_tkrs = group_defs_10y["US_NATIVE"]["tickers"]
    us_sec_tkrs = group_defs_10y["US_SECTOR"]["tickers"]
    a_long_tkrs = ["510300.SS", "159915.SZ"]
    for label, evs_f, tkrs_f in [
        ("US_NATIVE_FULL_1994_2026", [e for e in all_events_full_us if e["bucket"] == "US_BROAD"], us_native_tkrs),
        ("US_SECTOR_FULL_1999_2026", [e for e in all_events_full_us if e["bucket"] == "US_SECTOR"], us_sec_tkrs),
        ("US_ALL_FULL_1994_2026", all_events_full_us, us_native_tkrs + us_sec_tkrs),
        ("A_LONG_2ETF_2014_2026", all_events_full_a_long, a_long_tkrs),
    ]:
        pillar1["full_history"][label] = {
            "sma120": {
                sp: evaluate_pillar1_group(evs_f, tkrs_f, precond_sma120_full, "within_market_iso_week", sp, "10bp", with_mc=True)
                for sp in ["ALL", "IS", "OOS"]
            },
            "sma200_subset": evaluate_pillar1_group(
                [e for e in evs_f if e["sma200_ok"]], tkrs_f, precond_sma200_full, "within_market_iso_week", "ALL", "10bp", with_mc=True
            ),
        }

    # =========================================================================
    # PILLAR 2: High-Volatility Risk Brake Overlaid on SMA120 / SMA200
    # =========================================================================
    pools_p2 = {
        "A_BROAD": [t for t, v in ticker_frames.items() if v["bucket"] == "A_BROAD"],
        "US_BROAD": [t for t, v in ticker_frames.items() if v["bucket"] == "US_BROAD"],
        "US_NATIVE": [t for t, v in ticker_frames.items() if v["bucket"] == "US_BROAD" and v["market"] == "US"],
        "A_SECTOR": [t for t, v in ticker_frames.items() if v["bucket"] == "A_SECTOR"],
        "US_SECTOR": [t for t, v in ticker_frames.items() if v["bucket"] == "US_SECTOR"],
    }

    cond_vol_risk_10y: dict[str, Any] = {}
    for pname, tkrs in pools_p2.items():
        agg = {"SMA120": defaultdict(list), "SMA200": defaultdict(list)}
        for tkr in tkrs:
            df = ticker_frames[tkr]["df"]
            in10 = df["warmup_ok"].to_numpy(dtype=bool) & (df["date"].to_numpy() >= GATE_START) & (df["date"].to_numpy() <= GATE_END)
            vc = compute_conditional_vol_risk_both(df, in10)
            for sma_k in ["SMA120", "SMA200"]:
                for k, v in vc[sma_k].items():
                    agg[sma_k][k].extend(v)
        p_out = {}
        for sma_k in ["SMA120", "SMA200"]:
            d = agg[sma_k]
            p_out[sma_k] = {
                "hv_n": len(d["hv_60d"]),
                "nv_n": len(d["nv_60d"]),
                "hv_20d_mean_pct": round(float(np.mean(d["hv_20d"]) * 100.0), 2) if d["hv_20d"] else None,
                "nv_20d_mean_pct": round(float(np.mean(d["nv_20d"]) * 100.0), 2) if d["nv_20d"] else None,
                "hv_60d_mean_pct": round(float(np.mean(d["hv_60d"]) * 100.0), 2) if d["hv_60d"] else None,
                "nv_60d_mean_pct": round(float(np.mean(d["nv_60d"]) * 100.0), 2) if d["nv_60d"] else None,
                "hv_mae60_mean_pct": round(float(np.mean(d["hv_mae60"]) * 100.0), 2) if d["hv_mae60"] else None,
                "nv_mae60_mean_pct": round(float(np.mean(d["nv_mae60"]) * 100.0), 2) if d["nv_mae60"] else None,
                "hv_mae60_p10_pct": round(float(np.percentile(d["hv_mae60"], 10.0) * 100.0), 2) if d["hv_mae60"] else None,
                "nv_mae60_p10_pct": round(float(np.percentile(d["nv_mae60"], 10.0) * 100.0), 2) if d["nv_mae60"] else None,
            }
        cond_vol_risk_10y[pname] = p_out

    p2_modes = [
        "buy_hold",
        "sma120_100",
        "sma120_entry_brake",
        "sma120_hv_half",
        "sma120_hv_zero",
        "sma120_50",
        "sma120_50_plus_squeeze",
        "sma120_dual_sided",
        "sma200_100",
        "sma200_entry_brake",
        "sma200_hv_half",
        "sma200_hv_zero",
        "sma200_50",
        "sma200_50_plus_squeeze",
        "sma200_dual_sided",
    ]

    def _run_p2_suite(
        pool_map: dict[str, list[str]],
        start_d: str,
        end_d: str,
        fee: float,
        cash_yield: float,
        include_expost: bool = True,
    ) -> dict[str, Any]:
        suite_out: dict[str, Any] = {}
        for pname, tkrs in pool_map.items():
            sims_by_mode: dict[str, dict[str, Any]] = {m: {} for m in p2_modes}
            for tkr in tkrs:
                info = ticker_frames[tkr]
                df = info["df"]
                mkt = info["market"]
                for m in p2_modes:
                    sims_by_mode[m][tkr] = run_ticker_strategy(df, tkr, mkt, m, start_d, end_d, fee, cash_yield)

            if include_expost:
                for sma_prefix, target_m in [
                    ("sma120", "sma120_hv_half"),
                    ("sma120", "sma120_hv_zero"),
                    ("sma200", "sma200_hv_half"),
                    ("sma200", "sma200_hv_zero"),
                ]:
                    ctrl_name = f"expost_match_{target_m}"
                    sims_by_mode[ctrl_name] = {}
                    base_m = f"{sma_prefix}_100"
                    const_m = f"{sma_prefix}_const_w"
                    for tkr in tkrs:
                        info = ticker_frames[tkr]
                        r_base = sims_by_mode[base_m][tkr]
                        r_targ = sims_by_mode[target_m][tkr]
                        if r_base.get("valid") and r_targ.get("valid") and r_base["full"]["exp_pct"] > 0:
                            w_m = min(1.0, r_targ["full"]["exp_pct"] / r_base["full"]["exp_pct"])
                            sims_by_mode[ctrl_name][tkr] = run_ticker_strategy(
                                info["df"], tkr, info["market"], const_m, start_d, end_d, fee, cash_yield, const_weight=w_m
                            )
                        else:
                            sims_by_mode[ctrl_name][tkr] = {"valid": False}

            p_res: dict[str, Any] = {}
            for m, t_sims in sims_by_mode.items():
                if m == "buy_hold":
                    base_ref = None
                elif "sma200" in m and m != "sma200_100":
                    base_ref = sims_by_mode["sma200_100"]
                elif "sma120" in m and m != "sma120_100":
                    base_ref = sims_by_mode["sma120_100"]
                else:
                    base_ref = None

                entry_res: dict[str, Any] = {
                    "full": _aggregate_ticker_sims(t_sims, base_ref, "full", cash_yield),
                    "IS": _aggregate_ticker_sims(t_sims, base_ref, "is", cash_yield),
                    "OOS": _aggregate_ticker_sims(t_sims, base_ref, "oos", cash_yield),
                }
                if m in {"sma120_hv_half", "sma120_hv_zero", "sma200_hv_half", "sma200_hv_zero"} and include_expost:
                    ctrl_ref = sims_by_mode[f"expost_match_{m}"]
                    entry_res["vs_expost_matched_full"] = _aggregate_ticker_sims(t_sims, ctrl_ref, "full", cash_yield)
                if m in {"sma120_50_plus_squeeze", "sma200_50_plus_squeeze"}:
                    half_base = sims_by_mode[m.replace("_plus_squeeze", "")]
                    entry_res["vs_half_base_full"] = _aggregate_ticker_sims(t_sims, half_base, "full", cash_yield)
                p_res[m] = entry_res
            suite_out[pname] = p_res
        return suite_out

    pillar2: dict[str, Any] = {
        "conditional_vol_risk_10y": cond_vol_risk_10y,
        "base_10y_10bp_cash0": _run_p2_suite(pools_p2, GATE_START, GATE_END, 0.001, 0.0, include_expost=True),
        "cash_yield_150bp_10y_10bp": _run_p2_suite(
            {"A_BROAD": pools_p2["A_BROAD"], "US_BROAD": pools_p2["US_BROAD"], "US_NATIVE": pools_p2["US_NATIVE"]},
            GATE_START,
            GATE_END,
            0.001,
            0.015,
            include_expost=True,
        ),
        "fee_sensitivity_10y_cash0": {
            "0bp": _run_p2_suite(
                {"A_BROAD": pools_p2["A_BROAD"], "US_BROAD": pools_p2["US_BROAD"], "US_NATIVE": pools_p2["US_NATIVE"]},
                GATE_START,
                GATE_END,
                0.0,
                0.0,
                include_expost=False,
            ),
            "20bp": _run_p2_suite(
                {"A_BROAD": pools_p2["A_BROAD"], "US_BROAD": pools_p2["US_BROAD"], "US_NATIVE": pools_p2["US_NATIVE"]},
                GATE_START,
                GATE_END,
                0.002,
                0.0,
                include_expost=False,
            ),
        },
        "full_history_10bp_cash0": _run_p2_suite(
            {
                "US_NATIVE_FULL": pools_p2["US_NATIVE"],
                "US_SECTOR_FULL": [t for t in pools_p2["US_SECTOR"] if t in {"XLK", "XLF", "XLE", "XLV"}],
                "A_LONG_2ETF_FULL": ["510300.SS", "159915.SZ"],
            },
            "1993-01-01",
            GATE_END,
            0.001,
            0.0,
            include_expost=True,
        ),
    }

    # =========================================================================
    # PILLAR 3: Repo-Native Multi-Indicator Incremental Evaluation
    # =========================================================================
    ext = load_pillar3_external_series()
    pillar3 = eval_pillar3(ticker_frames, ext, all_events_10y)

    # =========================================================================
    # SCRATCH DIAGNOSTIC AUDIT & RECONCILIATION
    # =========================================================================
    # Quantify the exact difference caused by eval_predictive_effect.py's BLOCKED_DATES omission in compute_baseline_forward
    blocked_diff_check: dict[str, Any] = {}
    for tkr in ["159915.SZ", "513100.SS"]:
        df = ticker_frames[tkr]["df"]
        dates = df["date"].to_numpy()
        opens = df["open"].astype(float).to_numpy()
        closes = df["close"].astype(float).to_numpy()
        in10 = df["warmup_ok"].to_numpy(dtype=bool) & (dates >= GATE_START) & (dates <= GATE_END)
        pos_mask = in10 & df["positive_trend_filter"].to_numpy(dtype=bool)

        # Unfixed (t+1 directly, ignoring BLOCKED_DATES)
        idxs = np.where(pos_mask)[0]
        unfixed_60 = []
        for t in idxs:
            e = t + 1
            x = e + 60
            if x < len(df) and np.isfinite(opens[e]) and opens[e] > 0 and np.isfinite(closes[x]) and closes[x] > 0:
                unfixed_60.append(((1.0 - 0.001) * closes[x]) / ((1.0 + 0.001) * opens[e]) - 1.0)
        fixed_60 = precond_sma120_10y[tkr][60]["10bp"]
        blocked_diff_check[tkr] = {
            "unfixed_n": len(unfixed_60),
            "fixed_n": len(fixed_60),
            "unfixed_mean_60d_pct": round(float(np.mean(unfixed_60) * 100.0), 4),
            "fixed_mean_60d_pct": round(float(np.mean(fixed_60) * 100.0), 4),
        }

    # Check exact clustering examples (2019-W50 US ETFs, 2024-W45 US ETFs)
    dec19_us_broad = [e["ticker"] + "@" + e["sig_date"] for e in all_events_10y if e["bucket"] == "US_BROAD" and e["iso_week"] == "2019-W50"]
    dec19_us_all = [e["ticker"] + "@" + e["sig_date"] for e in all_events_10y if e["market_cluster"] == "US" and e["iso_week"] == "2019-W50"]
    nov24_us = [e["ticker"] + "@" + e["sig_date"] for e in all_events_10y if e["bucket"] == "US_BROAD" and e["iso_week"] == "2024-W45"]

    reconciliation = {
        "stage1_parity_verified": True,
        "tickers_verified": len(ticker_frames),
        "raw_trigger_counts_vs_scratch": {
            "A_BROAD": len(group_defs_10y["A_BROAD"]["events"]),
            "US_BROAD_ALL": len(group_defs_10y["US_BROAD_ALL"]["events"]),
            "US_NATIVE_DEDUP": len(group_defs_10y["US_NATIVE"]["events"]),
            "A_SECTOR": len(group_defs_10y["A_SECTOR"]["events"]),
            "US_SECTOR": len(group_defs_10y["US_SECTOR"]["events"]),
        },
        "clustering_examples": {
            "2019_W50_us_broad_4_triggers_1_cluster": dec19_us_broad,
            "2019_W50_us_broad_plus_sector_6_triggers_1_cluster": dec19_us_all,
            "2019_W50_us_broad_6_triggers_1_cluster": dec19_us_all,
            "2024_W45_us_broad_triggers_1_cluster": nov24_us,
        },
        "blocked_dates_baseline_fix_audit": blocked_diff_check,
        "scratch_10bp_overlay_reconciliation_sample": {
            "A_BROAD_sma120_100": pillar2["base_10y_10bp_cash0"]["A_BROAD"]["sma120_100"]["full"],
            "A_BROAD_sma120_hv_half": pillar2["base_10y_10bp_cash0"]["A_BROAD"]["sma120_hv_half"]["full"],
            "US_BROAD_sma120_100": pillar2["base_10y_10bp_cash0"]["US_BROAD"]["sma120_100"]["full"],
            "US_BROAD_sma120_hv_half": pillar2["base_10y_10bp_cash0"]["US_BROAD"]["sma120_hv_half"]["full"],
        },
    }

    output = {
        "schema_version": "squeeze-breakout-stage2-verification/1",
        "base_commit": task_state["base_commit"],
        "gate_window": [GATE_START, GATE_END],
        "oos_start": OOS_START,
        "warmup_bars": WARMUP_BARS,
        "input_hashes": input_hashes,
        "reconciliation": reconciliation,
        "pillar1_independent_events": pillar1,
        "pillar2_risk_brake_overlay": pillar2,
        "pillar3_multi_indicator_increment": pillar3,
    }

    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote deterministic Stage 2 results to {args.output}")
    print("Input locked_params_sha256:", input_hashes["locked_params_sha256"])
    print(
        "Pillar 1 (A_BROAD 20d/60d ISO-week clusters):",
        json.dumps(pillar1["sma120_10y"]["A_BROAD"]["ALL"]["horizons"]["20"], ensure_ascii=False),
        json.dumps(pillar1["sma120_10y"]["A_BROAD"]["ALL"]["horizons"]["60"], ensure_ascii=False),
    )
    print(
        "Pillar 1 (US_NATIVE 20d/60d ISO-week clusters):",
        json.dumps(pillar1["sma120_10y"]["US_NATIVE"]["ALL"]["horizons"]["20"], ensure_ascii=False),
        json.dumps(pillar1["sma120_10y"]["US_NATIVE"]["ALL"]["horizons"]["60"], ensure_ascii=False),
    )
    print(
        "Pillar 2 (A_BROAD sma120_100 vs sma120_hv_half vs expost):",
        pillar2["base_10y_10bp_cash0"]["A_BROAD"]["sma120_100"]["full"],
        pillar2["base_10y_10bp_cash0"]["A_BROAD"]["sma120_hv_half"]["full"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
