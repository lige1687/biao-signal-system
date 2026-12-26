#!/usr/bin/env python3
"""Low-Turnover SMA200 + High-Volatility Half-Position Risk Brake Shared-Capital Portfolio Study.

Strictly implements the pre-registered PROTOCOL.md (Path A, v1.3.0 standards):
- Shared-capital multi-asset accounts with strict currency & exchange calendar isolation.
- Fixed slot weight budgets + idle cash retained as cash (no re-normalization to other assets).
- Sell-before-buy open execution on regime state changes only, integer lot rounding,
  non-negative cash, exact daily accounting conservation check, and trading-halt deferral.
- Ex-post exposure-matched static de-leveraging diagnostic control for every braked variant.
- Paired 20-day block bootstrap (N=2000, seed=42) for Delta-Sharpe & Delta-MaxDD.
- Multi-cost (0/10/20bp) & cash-yield (0%/1.5%) sensitivity and IS/OOS splits.
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[4]
RAW_DIR = Path(__file__).resolve().parent
PROPOSAL_DIR = REPO_ROOT / "docs/research/proposals/low-turnover-hv-brake-portfolio-2026-12-25"
STAGE1_RAW_DIR = REPO_ROOT / "docs/experiments/raw/squeeze-breakout-etf-2026-12-25"

if str(STAGE1_RAW_DIR) not in sys.path:
    sys.path.insert(0, str(STAGE1_RAW_DIR))

import stage1_trigger_count as s1  # noqa: E402

INITIAL_CASH = 1_000_000.0
WARMUP_BARS = 275
OOS_START = "2022-01-01"
HV_ENGAGE = 0.80
HV_RELEASE = 0.70
HV_SCALE = 0.50
BLOCK_LEN = 20
BOOT_DRAWS = 2000
SEED = 42

BLOCKED_DATES: dict[str, set[str]] = {
    "159915.SZ": {"2021-02-08", "2021-02-09"},
    "513100.SS": {"2022-01-13", "2022-01-14"},
}

PORTFOLIOS: dict[str, dict[str, Any]] = {
    "PORT_CNY_CROSS": {
        "label": "A股+美股境内跨市场宽基（50/50市场预算）",
        "currency": "CNY",
        "lot_size": 100,
        "weights": {
            "510300.SS": 0.125,
            "510050.SS": 0.125,
            "510500.SS": 0.125,
            "159915.SZ": 0.125,
            "513100.SS": 0.250,
            "513500.SS": 0.250,
        },
        "min_start_date": "2016-08-24",
    },
    "PORT_CNY_EW6": {
        "label": "A股+美股境内跨市场宽基（6只等权）",
        "currency": "CNY",
        "lot_size": 100,
        "weights": {
            "510300.SS": 1.0 / 6.0,
            "510050.SS": 1.0 / 6.0,
            "510500.SS": 1.0 / 6.0,
            "159915.SZ": 1.0 / 6.0,
            "513100.SS": 1.0 / 6.0,
            "513500.SS": 1.0 / 6.0,
        },
        "min_start_date": "2016-08-24",
    },
    "PORT_CNY_A_ONLY": {
        "label": "纯A股宽基共享资金组合（4只等权）",
        "currency": "CNY",
        "lot_size": 100,
        "weights": {
            "510300.SS": 0.25,
            "510050.SS": 0.25,
            "510500.SS": 0.25,
            "159915.SZ": 0.25,
        },
        "min_start_date": "2016-08-24",
    },
    "PORT_CNY_LONG3": {
        "label": "A股+纳指长周期组合（3只等权，含2015股灾）",
        "currency": "CNY",
        "lot_size": 100,
        "weights": {
            "510300.SS": 1.0 / 3.0,
            "159915.SZ": 1.0 / 3.0,
            "513100.SS": 1.0 / 3.0,
        },
        "min_start_date": "2013-01-01",
    },
    "PORT_USD_NATIVE_10Y": {
        "label": "美股本土宽基10年组合（4只等权）",
        "currency": "USD",
        "lot_size": 1,
        "weights": {
            "SPY": 0.25,
            "QQQ": 0.25,
            "DIA": 0.25,
            "IWM": 0.25,
        },
        "min_start_date": "2016-08-24",
    },
    "PORT_USD_NATIVE_LONG": {
        "label": "美股本土宽基25年全牛熊组合（4只等权）",
        "currency": "USD",
        "lot_size": 1,
        "weights": {
            "SPY": 0.25,
            "QQQ": 0.25,
            "DIA": 0.25,
            "IWM": 0.25,
        },
        "min_start_date": "2000-01-01",
    },
}

BACKBONE_SPECS: dict[str, dict[str, Any]] = {
    "daily_sma200": {"ma_period": 200, "band": 0.0, "weekly": False},
    "band2_sma200": {"ma_period": 200, "band": 0.02, "weekly": False},
    "weekly_sma200": {"ma_period": 200, "band": 0.0, "weekly": True},
    "weekly_band2_sma200": {"ma_period": 200, "band": 0.02, "weekly": True},
    # Pre-registered sensitivities (not used for post-hoc selection)
    "band1_sma200": {"ma_period": 200, "band": 0.01, "weekly": False},
    "daily_sma120": {"ma_period": 120, "band": 0.0, "weekly": False},
    "band2_sma120": {"ma_period": 120, "band": 0.02, "weekly": False},
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_verified_tickers() -> tuple[dict[str, pd.DataFrame], dict[str, str]]:
    manifest = json.loads((STAGE1_RAW_DIR / "dataset_manifest.json").read_text(encoding="utf-8"))
    needed = {t for p in PORTFOLIOS.values() for t in p["weights"]}
    frames: dict[str, pd.DataFrame] = {}
    hashes: dict[str, str] = {}

    for entry in manifest["datasets"]:
        t = entry["ticker"]
        if t not in needed:
            continue
        fpath = REPO_ROOT / entry["path"]
        actual_hash = sha256_file(fpath)
        if actual_hash != entry["sha256"]:
            raise RuntimeError(f"SHA-256 mismatch for {t}: expected {entry['sha256']}, got {actual_hash}")
        hashes[t] = actual_hash
        raw = s1.load_ohlcv_dataframe(fpath)
        adj = s1.adjust_split_volume(raw, t)
        sig = s1.compute_stage1_signals(adj)
        sig["sma200"] = sig["close"].astype(float).rolling(200, min_periods=200).mean()
        frames[t] = sig
    missing = needed - set(frames)
    if missing:
        raise RuntimeError(f"Missing datasets in manifest: {sorted(missing)}")
    return frames, hashes


def build_common_panel(
    frames: dict[str, pd.DataFrame],
    tickers: list[str],
    min_start_date: str,
) -> dict[str, Any]:
    """Align all portfolio tickers to their strict intersection of post-warmup valid dates."""
    date_sets = []
    for t in tickers:
        df = frames[t]
        valid = df[df["warmup_ok"] & (df["date"] >= min_start_date)]
        date_sets.append(set(valid["date"].tolist()))
    common_dates = sorted(set.intersection(*date_sets))
    if len(common_dates) < 100:
        raise RuntimeError(f"Too few common dates ({len(common_dates)}) for {tickers}")

    # Pre-compute ISO week last trading day strictly from the known exchange calendar
    ts = pd.to_datetime(common_dates)
    iso = ts.isocalendar()
    iso_keys = list(zip(iso["year"].tolist(), iso["week"].tolist()))
    is_week_end = np.zeros(len(common_dates), dtype=bool)
    for idx in range(len(common_dates)):
        if idx == len(common_dates) - 1 or iso_keys[idx] != iso_keys[idx + 1]:
            is_week_end[idx] = True

    data: dict[str, dict[str, np.ndarray]] = {}
    for t in tickers:
        df = frames[t].set_index("date").loc[common_dates]
        opens = df["open"].astype(float).to_numpy()
        closes = df["close"].astype(float).to_numpy()
        if not (np.isfinite(opens).all() and (opens > 0).all() and np.isfinite(closes).all() and (closes > 0).all()):
            raise RuntimeError(f"Non-positive or NaN prices in aligned panel for {t}")
        data[t] = {
            "open": opens,
            "close": closes,
            "sma120": df["sma120"].astype(float).to_numpy(),
            "sma200": df["sma200"].astype(float).to_numpy(),
            "atr_pctl_prev": df["atr20_pct_pctl_prev"].astype(float).to_numpy(),
        }
    return {
        "dates": np.array(common_dates),
        "is_week_end": is_week_end,
        "tickers": tickers,
        "data": data,
    }


def compute_asset_target_states(
    panel: dict[str, Any],
    backbone_name: str,
    brake_mode: str,
    static_scale: float = 1.0,
) -> dict[str, np.ndarray]:
    """Compute strictly causal EOD target state multiplier in [0, 1] for each ticker.

    Signal evaluated at bar i close -> applies to bar i+1 open.
    """
    n = len(panel["dates"])
    is_week_end = panel["is_week_end"]
    spec = BACKBONE_SPECS[backbone_name]
    ma_key = "sma200" if spec["ma_period"] == 200 else "sma120"
    band = float(spec["band"])
    weekly = bool(spec["weekly"])

    states: dict[str, np.ndarray] = {}
    for t in panel["tickers"]:
        close = panel["data"][t]["close"]
        ma = panel["data"][t][ma_key]
        atr_pctl = panel["data"][t]["atr_pctl_prev"]
        out = np.zeros(n, dtype=float)

        trend_in = False
        hv_active = False

        for i in range(n):
            c = close[i]
            m = ma[i]
            ap = atr_pctl[i]

            # Initial day i == 0 initializes regime state on available bar 0 close (no lookahead)
            eval_trend = (not weekly) or is_week_end[i] or (i == 0)
            if eval_trend and np.isfinite(m) and m > 0.0:
                if band == 0.0:
                    if c > m:
                        trend_in = True
                    elif c < m:
                        trend_in = False
                else:
                    if not trend_in and c > m * (1.0 + band):
                        trend_in = True
                    elif trend_in and c < m * (1.0 - band):
                        trend_in = False

            if brake_mode == "base":
                hv_active = False
            elif brake_mode == "hv_half_daily":
                hv_active = bool(np.isfinite(ap) and ap > HV_ENGAGE)
            elif brake_mode == "hv_half_hyst":
                if np.isfinite(ap):
                    if not hv_active and ap > HV_ENGAGE:
                        hv_active = True
                    elif hv_active and ap <= HV_RELEASE:
                        hv_active = False
            elif brake_mode == "hv_half_weekly":
                if is_week_end[i] or (i == 0):
                    hv_active = bool(np.isfinite(ap) and ap > HV_ENGAGE)
            elif brake_mode == "hv_half_weekly_hyst":
                if (is_week_end[i] or (i == 0)) and np.isfinite(ap):
                    if not hv_active and ap > HV_ENGAGE:
                        hv_active = True
                    elif hv_active and ap <= HV_RELEASE:
                        hv_active = False
            else:
                raise ValueError(f"Unknown brake_mode: {brake_mode}")

            if not trend_in:
                out[i] = 0.0
            else:
                out[i] = (HV_SCALE if hv_active else 1.0) * static_scale
        states[t] = out
    return states


def simulate_shared_portfolio(
    panel: dict[str, Any],
    weights: dict[str, float],
    lot_size: int,
    target_states: dict[str, np.ndarray] | None,
    *,
    buy_hold: bool = False,
    monthly_rebalance: bool = False,
    fee_one_way: float = 0.001,
    cash_yield: float = 0.0,
    start_idx: int = 0,
    end_idx: int | None = None,
    initial_cash: float = INITIAL_CASH,
) -> dict[str, Any]:
    """Simulate a shared-capital multi-asset portfolio with strict cash conservation."""
    dates = panel["dates"]
    tickers = panel["tickers"]
    n = len(dates)
    if end_idx is None:
        end_idx = n - 1

    cash = float(initial_cash)
    shares: dict[str, int] = {t: 0 for t in tickers}
    cost_basis: dict[str, float] = {t: 0.0 for t in tickers}
    realized_pnl: dict[str, float] = {t: 0.0 for t in tickers}
    fees_paid: dict[str, float] = {t: 0.0 for t in tickers}
    total_interest = 0.0
    rebalance_days = 0
    order_fills = 0
    buy_clip_days = 0
    min_buy_fill_ratio = 1.0

    pending_state: dict[str, float | None] = {t: None for t in tickers}
    last_signal_state: dict[str, float] = {t: -1.0 for t in tickers}

    eq_list: list[float] = []
    exp_list: list[float] = []
    turn_list: list[float] = []
    d_list: list[str] = []

    max_accounting_err = 0.0

    for i in range(start_idx, end_idx + 1):
        d = str(dates[i])

        # 1. Accrue idle cash interest from prior close to today
        if i > start_idx and cash_yield > 0.0 and cash > 0.0:
            interest = cash * (cash_yield / 252.0)
            cash += interest
            total_interest += interest

        # 2. Execute pending orders at today's open (sell before buy, respect trading halts)
        open_px: dict[str, float] = {}
        for t in tickers:
            if d in BLOCKED_DATES.get(t, set()):
                open_px[t] = float(panel["data"][t]["close"][max(0, i - 1)])
            else:
                open_px[t] = float(panel["data"][t]["open"][i])

        eq_open = cash + sum(shares[t] * open_px[t] for t in tickers)
        day_traded_notional = 0.0
        any_fill_today = False

        tradable_pending = [
            t for t in tickers
            if pending_state[t] is not None and d not in BLOCKED_DATES.get(t, set())
        ]

        if tradable_pending:
            desired_map: dict[str, int] = {}
            for t in tradable_pending:
                st = float(pending_state[t])
                px = open_px[t]
                if st <= 0.0:
                    desired_map[t] = 0
                else:
                    target_val = eq_open * weights[t] * st
                    desired_map[t] = int(target_val // (px * (1.0 + fee_one_way) * lot_size)) * lot_size

            # Pass A: execute all sells first
            for t in tradable_pending:
                des = desired_map[t]
                if des < shares[t]:
                    sell_qty = shares[t] - des
                    px = open_px[t]
                    notional = sell_qty * px
                    fee = notional * fee_one_way
                    avg_cost = cost_basis[t] / shares[t] if shares[t] > 0 else 0.0
                    realized_pnl[t] += sell_qty * (px - avg_cost)
                    cost_basis[t] -= sell_qty * avg_cost
                    if des == 0:
                        cost_basis[t] = 0.0
                    shares[t] = des
                    cash += (notional - fee)
                    fees_paid[t] += fee
                    day_traded_notional += notional
                    order_fills += 1
                    any_fill_today = True
                    pending_state[t] = None

            # Pass B: execute buys strictly within available cash
            buy_reqs: list[tuple[str, int, float]] = []
            total_buy_cash_needed = 0.0
            for t in tradable_pending:
                if pending_state[t] is None:
                    continue
                des = desired_map[t]
                if des > shares[t]:
                    qty = des - shares[t]
                    px = open_px[t]
                    buy_reqs.append((t, qty, px))
                    total_buy_cash_needed += qty * px * (1.0 + fee_one_way)
                else:
                    pending_state[t] = None

            if buy_reqs:
                scale_down = 1.0
                if total_buy_cash_needed > cash and total_buy_cash_needed > 0.0:
                    scale_down = max(0.0, (cash / total_buy_cash_needed) * 0.999999)
                    if scale_down < 0.99:
                        buy_clip_days += 1
                        if scale_down < min_buy_fill_ratio:
                            min_buy_fill_ratio = scale_down
                for t, qty, px in buy_reqs:
                    adj_qty = int((qty * scale_down) // lot_size) * lot_size if scale_down < 1.0 else qty
                    max_afford = int(cash // (px * (1.0 + fee_one_way) * lot_size)) * lot_size
                    exec_qty = min(adj_qty, max_afford)
                    if exec_qty > 0:
                        notional = exec_qty * px
                        fee = notional * fee_one_way
                        cash -= (notional + fee)
                        cost_basis[t] += notional
                        shares[t] += exec_qty
                        fees_paid[t] += fee
                        day_traded_notional += notional
                        order_fills += 1
                        any_fill_today = True
                    pending_state[t] = None

        if any_fill_today:
            rebalance_days += 1

        if cash < -1e-6:
            raise AssertionError(f"Negative cash detected on {d}: {cash}")

        # 3. EOD MTM equity & accounting conservation audit
        close_vals = {t: shares[t] * float(panel["data"][t]["close"][i]) for t in tickers}
        mtm_assets = sum(close_vals.values())
        eq_close = cash + mtm_assets
        unrealized_total = sum(close_vals[t] - cost_basis[t] for t in tickers)
        recon_eq = initial_cash + sum(realized_pnl.values()) + unrealized_total + total_interest - sum(fees_paid.values())
        err = abs(eq_close - recon_eq)
        if err > max_accounting_err:
            max_accounting_err = err
        if err > 1e-3:
            raise AssertionError(f"Accounting mismatch on {d}: eq={eq_close}, recon={recon_eq}, err={err}")

        eq_list.append(float(eq_close))
        exp_list.append(float(mtm_assets / eq_close) if eq_close > 0 else 0.0)
        turn_list.append(float(day_traded_notional / eq_open) if eq_open > 0 else 0.0)
        d_list.append(d)

        # 4. Generate next-open target signals from bar i close
        if i == end_idx:
            break
        if buy_hold:
            if i == start_idx:
                for t in tickers:
                    pending_state[t] = 1.0
        else:
            assert target_states is not None
            is_month_end = monthly_rebalance and (str(dates[i])[:7] != str(dates[i + 1])[:7])
            for t in tickers:
                st = float(target_states[t][i])
                if st != last_signal_state[t] or is_month_end:
                    pending_state[t] = st
                    last_signal_state[t] = st

    eq_arr = np.array(eq_list, dtype=float)
    exp_arr = np.array(exp_list, dtype=float)
    turn_arr = np.array(turn_list, dtype=float)

    asset_contrib = {}
    for t in tickers:
        end_mtm = shares[t] * float(panel["data"][t]["close"][end_idx])
        unreal = end_mtm - cost_basis[t]
        net_c = realized_pnl[t] + unreal - fees_paid[t]
        asset_contrib[t] = {
            "realized_pnl": round(realized_pnl[t], 2),
            "unrealized_pnl": round(unreal, 2),
            "fees_paid": round(fees_paid[t], 2),
            "net_contrib": round(net_c, 2),
        }

    return {
        "dates": d_list,
        "equity": eq_arr,
        "exposure": exp_arr,
        "turnover_daily": turn_arr,
        "rebalance_days": rebalance_days,
        "order_fills": order_fills,
        "buy_clip_days": buy_clip_days,
        "min_buy_fill_ratio": round(min_buy_fill_ratio, 4),
        "total_fees": round(sum(fees_paid.values()), 2),
        "total_fees_pct_init": round(sum(fees_paid.values()) / initial_cash * 100.0, 2),
        "total_interest": round(total_interest, 2),
        "end_cash": round(cash, 2),
        "end_equity": round(float(eq_arr[-1]), 2),
        "max_accounting_err": round(max_accounting_err, 8),
        "asset_contrib": asset_contrib,
    }


def compute_period_metrics(
    dates: list[str],
    eq: np.ndarray,
    exp: np.ndarray,
    turn_daily: np.ndarray,
    cash_yield: float = 0.0,
    exp_offset: int = 0,
) -> dict[str, Any]:
    if len(eq) < 2:
        return {"valid": False}
    t0 = pd.Timestamp(dates[0])
    t1 = pd.Timestamp(dates[-1])
    years = max((t1 - t0).days / 365.25, 1e-6)
    tot_ret = eq[-1] / eq[0] - 1.0
    cagr = (eq[-1] / eq[0]) ** (1.0 / years) - 1.0
    peak = np.maximum.accumulate(eq)
    dd = eq / peak - 1.0
    max_dd = float(dd.min())

    # Longest unrecovered drawdown duration (calendar days) + unrecovered-at-end flag
    longest_dd_days = 0
    cur_peak_date = pd.Timestamp(dates[0])
    for idx in range(len(eq)):
        if eq[idx] >= peak[idx] - 1e-9:
            cur_peak_date = pd.Timestamp(dates[idx])
        else:
            span = (pd.Timestamp(dates[idx]) - cur_peak_date).days
            if span > longest_dd_days:
                longest_dd_days = span
    unrecovered_at_end = bool(eq[-1] < peak[-1] - 1e-6)

    dr = eq[1:] / eq[:-1] - 1.0
    rf_daily = cash_yield / 252.0
    vol = float(dr.std(ddof=1) * math.sqrt(252.0)) if len(dr) > 1 else 0.0
    sharpe = float(((dr - rf_daily).mean() * 252.0) / vol) if vol > 1e-12 else 0.0
    calmar = float(cagr / abs(max_dd)) if abs(max_dd) > 1e-9 else 0.0

    sub_exp = exp[exp_offset:]
    sub_turn = turn_daily[exp_offset:]
    annual_turn = float(np.sum(sub_turn) / years * 100.0) if len(sub_turn) else 0.0

    return {
        "valid": True,
        "start_date": dates[0],
        "end_date": dates[-1],
        "years": round(years, 2),
        "tot_ret_pct": round(tot_ret * 100.0, 2),
        "cagr_pct": round(cagr * 100.0, 2),
        "max_dd_pct": round(max_dd * 100.0, 2),
        "longest_dd_cal_days": int(longest_dd_days),
        "unrecovered_at_end": unrecovered_at_end,
        "ann_vol_pct": round(vol * 100.0, 2),
        "sharpe": round(sharpe, 3),
        "calmar": round(calmar, 3),
        "exp_pct": round(float(sub_exp.mean() * 100.0), 1),
        "annual_turnover_pct": round(annual_turn, 1),
    }


def split_metrics(sim: dict[str, Any], cash_yield: float = 0.0) -> dict[str, Any]:
    dates = sim["dates"]
    eq = sim["equity"]
    exp = sim["exposure"]
    turn = sim["turnover_daily"]

    full_m = compute_period_metrics(dates, eq, exp, turn, cash_yield, 0)
    is_idxs = [k for k, d in enumerate(dates) if d < OOS_START]
    oos_idxs = [k for k, d in enumerate(dates) if d >= OOS_START]

    if len(is_idxs) >= 60:
        is_m = compute_period_metrics(
            [dates[k] for k in is_idxs], eq[is_idxs], exp[is_idxs], turn[is_idxs], cash_yield, 0
        )
    else:
        is_m = {"valid": False}

    if len(oos_idxs) >= 60:
        f_oos = oos_idxs[0]
        s_oos = max(0, f_oos - 1)
        offset = f_oos - s_oos
        oos_m = compute_period_metrics(
            dates[s_oos:], eq[s_oos:], exp[s_oos:], turn[s_oos:], cash_yield, offset
        )
    else:
        oos_m = {"valid": False}

    # Calendar year returns
    by_year: dict[str, float] = {}
    years_seen = sorted({d[:4] for d in dates})
    for yr in years_seen:
        idxs = [k for k, d in enumerate(dates) if d.startswith(yr)]
        if not idxs:
            continue
        anchor = max(0, idxs[0] - 1)
        by_year[yr] = round(float((eq[idxs[-1]] / eq[anchor] - 1.0) * 100.0), 2)

    return {
        "full": full_m,
        "is": is_m,
        "oos_sliced": oos_m,
        "by_year_pct": by_year,
        "rebalance_days": sim["rebalance_days"],
        "order_fills": sim["order_fills"],
        "buy_clip_days": sim["buy_clip_days"],
        "min_buy_fill_ratio": sim["min_buy_fill_ratio"],
        "total_fees_pct_init": sim["total_fees_pct_init"],
        "max_accounting_err": sim["max_accounting_err"],
        "asset_contrib": sim["asset_contrib"],
    }


def solve_exact_expost_match(
    panel: dict[str, Any],
    weights: dict[str, float],
    lot_size: int,
    backbone_name: str,
    target_mean_exp: float,
    fee_one_way: float = 0.001,
    cash_yield: float = 0.0,
) -> tuple[float, dict[str, Any]]:
    """Bisect static de-leveraging scale so realized mean exposure matches within <=0.1pp."""
    lo, hi = 0.0, 1.0
    best_scale = 1.0
    best_sim = None
    best_err = float("inf")
    for _ in range(12):
        mid = 0.5 * (lo + hi)
        st = compute_asset_target_states(panel, backbone_name, "base", mid)
        sim = simulate_shared_portfolio(panel, weights, lot_size, st, fee_one_way=fee_one_way, cash_yield=cash_yield)
        exp = float(sim["exposure"].mean())
        err = abs(exp - target_mean_exp)
        if err < best_err:
            best_err = err
            best_scale = mid
            best_sim = sim
        if err <= 0.0005:
            break
        if exp < target_mean_exp:
            lo = mid
        else:
            hi = mid
    assert best_sim is not None
    return best_scale, best_sim


def paired_block_bootstrap(
    eq_cand: np.ndarray,
    eq_base: np.ndarray,
    cash_yield: float = 0.0,
    block_len: int = BLOCK_LEN,
    draws: int = BOOT_DRAWS,
    seed: int = SEED,
) -> dict[str, Any]:
    """Paired circular block bootstrap of daily returns for Delta-Sharpe and Delta-MaxDD."""
    dr_c = eq_cand[1:] / eq_cand[:-1] - 1.0
    dr_b = eq_base[1:] / eq_base[:-1] - 1.0
    n = len(dr_c)
    if n < block_len * 2:
        return {"valid": False}
    rf = cash_yield / 252.0
    rng = np.random.default_rng(seed)
    n_blocks = math.ceil(n / block_len)
    offsets = np.arange(block_len, dtype=np.int64)
    d_sharpe = np.empty(draws, dtype=float)
    d_mdd = np.empty(draws, dtype=float)

    chunk = 200
    for start in range(0, draws, chunk):
        end = min(draws, start + chunk)
        m = end - start
        starts = rng.integers(0, n, size=(m, n_blocks))
        idx = ((starts[:, :, None] + offsets[None, None, :]) % n).reshape(m, -1)[:, :n]
        rc = dr_c[idx]
        rb = dr_b[idx]
        vc = rc.std(axis=1, ddof=1) * math.sqrt(252.0)
        vb = rb.std(axis=1, ddof=1) * math.sqrt(252.0)
        sc = np.where(vc > 1e-12, (rc - rf).mean(axis=1) * 252.0 / vc, 0.0)
        sb = np.where(vb > 1e-12, (rb - rf).mean(axis=1) * 252.0 / vb, 0.0)
        d_sharpe[start:end] = sc - sb

        ec = np.cumprod(1.0 + rc, axis=1)
        eb = np.cumprod(1.0 + rb, axis=1)
        mc = (ec / np.maximum.accumulate(ec, axis=1) - 1.0).min(axis=1)
        mb = (eb / np.maximum.accumulate(eb, axis=1) - 1.0).min(axis=1)
        d_mdd[start:end] = (mc - mb) * 100.0

    obs_vc = dr_c.std(ddof=1) * math.sqrt(252.0)
    obs_vb = dr_b.std(ddof=1) * math.sqrt(252.0)
    obs_ds = (((dr_c - rf).mean() * 252.0 / obs_vc) if obs_vc > 1e-12 else 0.0) - (
        ((dr_b - rf).mean() * 252.0 / obs_vb) if obs_vb > 1e-12 else 0.0
    )
    obs_dm = float(((eq_cand / np.maximum.accumulate(eq_cand) - 1.0).min() - (eq_base / np.maximum.accumulate(eq_base) - 1.0).min()) * 100.0)

    return {
        "valid": True,
        "obs_delta_sharpe": round(obs_ds, 3),
        "delta_sharpe_ci95": [round(float(np.percentile(d_sharpe, 2.5)), 3), round(float(np.percentile(d_sharpe, 97.5)), 3)],
        "prob_delta_sharpe_pos": round(float(np.mean(d_sharpe > 0.0) * 100.0), 1),
        "obs_delta_mdd_pp": round(obs_dm, 2),
        "delta_mdd_ci95_pp": [round(float(np.percentile(d_mdd, 2.5)), 2), round(float(np.percentile(d_mdd, 97.5)), 2)],
        "prob_delta_mdd_better": round(float(np.mean(d_mdd > 0.0) * 100.0), 1),
    }


def run_all() -> dict[str, Any]:
    task_state = json.loads((PROPOSAL_DIR / "task-state.json").read_text(encoding="utf-8"))
    proto_hash = sha256_file(PROPOSAL_DIR / "PROTOCOL.md")
    if proto_hash != task_state["protocol_sha256"]:
        raise RuntimeError(f"PROTOCOL.md SHA-256 drift: {proto_hash} != {task_state['protocol_sha256']}")

    frames, data_hashes = load_verified_tickers()

    primary_backbones = ["daily_sma200", "band2_sma200", "weekly_sma200", "weekly_band2_sma200"]
    sensitivity_backbones = ["band1_sma200", "daily_sma120", "band2_sma120"]
    all_backbones = primary_backbones + sensitivity_backbones

    results: dict[str, Any] = {
        "schema_version": "low-turnover-hv-brake-portfolio/1.0",
        "protocol_sha256": proto_hash,
        "dataset_sha256": data_hashes,
        "portfolios": {},
    }

    for pname, pcfg in PORTFOLIOS.items():
        tickers = list(pcfg["weights"].keys())
        panel = build_common_panel(frames, tickers, pcfg["min_start_date"])
        weights = pcfg["weights"]
        lot_size = int(pcfg["lot_size"])

        p_out: dict[str, Any] = {
            "label": pcfg["label"],
            "currency": pcfg["currency"],
            "lot_size": lot_size,
            "weights": weights,
            "start_date": str(panel["dates"][0]),
            "end_date": str(panel["dates"][-1]),
            "trading_days": int(len(panel["dates"])),
            "variants_10bp_0cash": {},
            "sensitivity": {},
            "bootstrap_vs_base": {},
            "bootstrap_vs_expost": {},
            "oos_flat_reset_10bp": {},
        }

        # Buy & hold baseline
        bh_sim = simulate_shared_portfolio(panel, weights, lot_size, None, buy_hold=True, fee_one_way=0.001, cash_yield=0.0)
        p_out["variants_10bp_0cash"]["buy_hold"] = split_metrics(bh_sim, 0.0)

        # Standalone OOS flat reset start index
        oos_idxs = np.where(panel["dates"] >= OOS_START)[0]
        oos_i0 = int(oos_idxs[0]) if len(oos_idxs) >= 60 else None
        if oos_i0 is not None:
            bh_oos_flat = simulate_shared_portfolio(panel, weights, lot_size, None, buy_hold=True, fee_one_way=0.001, cash_yield=0.0, start_idx=oos_i0)
            p_out["oos_flat_reset_10bp"]["buy_hold"] = compute_period_metrics(
                bh_oos_flat["dates"], bh_oos_flat["equity"], bh_oos_flat["exposure"], bh_oos_flat["turnover_daily"], 0.0, 0
            )

        sims_primary: dict[str, dict[str, Any]] = {}

        for bname in all_backbones:
            is_weekly = BACKBONE_SPECS[bname]["weekly"]
            brake_list = (
                ["base", "hv_half_daily", "hv_half_weekly", "hv_half_weekly_hyst"]
                if is_weekly
                else ["base", "hv_half_daily", "hv_half_hyst"]
            )
            base_states = compute_asset_target_states(panel, bname, "base", 1.0)
            base_sim = simulate_shared_portfolio(panel, weights, lot_size, base_states, fee_one_way=0.001, cash_yield=0.0)
            base_key = f"{bname}__base"
            sims_primary[base_key] = base_sim
            p_out["variants_10bp_0cash"][base_key] = split_metrics(base_sim, 0.0)
            base_exp = float(base_sim["exposure"].mean())

            if oos_i0 is not None and bname in primary_backbones:
                s_flat = simulate_shared_portfolio(panel, weights, lot_size, base_states, fee_one_way=0.001, cash_yield=0.0, start_idx=oos_i0)
                p_out["oos_flat_reset_10bp"][base_key] = compute_period_metrics(
                    s_flat["dates"], s_flat["equity"], s_flat["exposure"], s_flat["turnover_daily"], 0.0, 0
                )

            for brk in brake_list[1:]:
                vkey = f"{bname}__{brk}"
                v_states = compute_asset_target_states(panel, bname, brk, 1.0)
                v_sim = simulate_shared_portfolio(panel, weights, lot_size, v_states, fee_one_way=0.001, cash_yield=0.0)
                sims_primary[vkey] = v_sim
                p_out["variants_10bp_0cash"][vkey] = split_metrics(v_sim, 0.0)

                if oos_i0 is not None and bname in primary_backbones:
                    s_flat = simulate_shared_portfolio(panel, weights, lot_size, v_states, fee_one_way=0.001, cash_yield=0.0, start_idx=oos_i0)
                    p_out["oos_flat_reset_10bp"][vkey] = compute_period_metrics(
                        s_flat["dates"], s_flat["equity"], s_flat["exposure"], s_flat["turnover_daily"], 0.0, 0
                    )

                # Exact bisected ex-post exposure-matched static de-leveraging control (diagnostic only)
                v_exp = float(v_sim["exposure"].mean())
                match_scale, m_sim = solve_exact_expost_match(
                    panel, weights, lot_size, bname, v_exp, fee_one_way=0.001, cash_yield=0.0
                )
                mkey = f"{vkey}__expost_match"
                p_out["variants_10bp_0cash"][mkey] = split_metrics(m_sim, 0.0)
                p_out["variants_10bp_0cash"][mkey]["expost_scale"] = round(match_scale, 4)
                p_out["variants_10bp_0cash"][mkey]["expost_exp_err_pp"] = round(
                    (float(m_sim["exposure"].mean()) - v_exp) * 100.0, 3
                )

                # Paired 20d block bootstrap on primary backbones
                if bname in primary_backbones:
                    p_out["bootstrap_vs_base"][vkey] = paired_block_bootstrap(v_sim["equity"], base_sim["equity"], 0.0)
                    p_out["bootstrap_vs_expost"][vkey] = paired_block_bootstrap(v_sim["equity"], m_sim["equity"], 0.0)

                    # Cost (0bp, 20bp) and Cash Yield (1.5%) sensitivity on primary backbones
                    for fee_lbl, fee_val, cy_lbl, cy_val in [
                        ("0bp_0cash", 0.0, "0", 0.0),
                        ("20bp_0cash", 0.002, "0", 0.0),
                        ("10bp_150cash", 0.001, "1.5%", 0.015),
                    ]:
                        sens_bucket = p_out["sensitivity"].setdefault(fee_lbl, {})
                        if base_key not in sens_bucket:
                            sb = simulate_shared_portfolio(panel, weights, lot_size, base_states, fee_one_way=fee_val, cash_yield=cy_val)
                            sens_bucket[base_key] = split_metrics(sb, cy_val)["full"]
                        sv = simulate_shared_portfolio(panel, weights, lot_size, v_states, fee_one_way=fee_val, cash_yield=cy_val)
                        sens_bucket[vkey] = split_metrics(sv, cy_val)["full"]

        # Controlled monthly-rebalance drift-attribution diagnostic on core portfolios
        if pname in {"PORT_CNY_CROSS", "PORT_CNY_LONG3", "PORT_USD_NATIVE_LONG"}:
            drift_diag: dict[str, Any] = {}
            for bname_d, brk_d in [
                ("band2_sma200", "hv_half_hyst"),
                ("weekly_band2_sma200", "hv_half_weekly"),
                ("weekly_band2_sma200", "hv_half_weekly_hyst"),
            ]:
                st_b = compute_asset_target_states(panel, bname_d, "base", 1.0)
                st_v = compute_asset_target_states(panel, bname_d, brk_d, 1.0)
                sb_m = simulate_shared_portfolio(panel, weights, lot_size, st_b, monthly_rebalance=True, fee_one_way=0.001, cash_yield=0.0)
                sv_m = simulate_shared_portfolio(panel, weights, lot_size, st_v, monthly_rebalance=True, fee_one_way=0.001, cash_yield=0.0)
                drift_diag[f"{bname_d}__base_monthly_reb"] = split_metrics(sb_m, 0.0)["full"]
                drift_diag[f"{bname_d}__{brk_d}_monthly_reb"] = split_metrics(sv_m, 0.0)["full"]
            p_out["monthly_rebalance_drift_diagnostic"] = drift_diag

        results["portfolios"][pname] = p_out

    # Pre-fixed PROTOCOL.md §4 Acceptance Gate Evaluation
    # Strictly limited to the 6 pre-registered low-turnover candidates in PROTOCOL.md §3.2.
    # Out-of-protocol exploratory variants (hv_half_weekly_hyst) are evaluated separately below.
    ref_turn = float(
        results["portfolios"]["PORT_CNY_CROSS"]["variants_10bp_0cash"]["daily_sma200__hv_half_daily"]["full"]["annual_turnover_pct"]
    )

    preregistered_candidates = [
        ("band2_sma200__hv_half_daily", "band2_sma200__base"),
        ("band2_sma200__hv_half_hyst", "band2_sma200__base"),
        ("weekly_sma200__hv_half_daily", "weekly_sma200__base"),
        ("weekly_sma200__hv_half_weekly", "weekly_sma200__base"),
        ("weekly_band2_sma200__hv_half_daily", "weekly_band2_sma200__base"),
        ("weekly_band2_sma200__hv_half_weekly", "weekly_band2_sma200__base"),
    ]
    exploratory_candidates = [
        ("weekly_sma200__hv_half_weekly_hyst", "weekly_sma200__base"),
        ("weekly_band2_sma200__hv_half_weekly_hyst", "weekly_band2_sma200__base"),
    ]

    def _eval_gate_list(cand_list: list[tuple[str, str]], prereg: bool) -> dict[str, Any]:
        out_eval: dict[str, Any] = {}
        c_cross = results["portfolios"]["PORT_CNY_CROSS"]["variants_10bp_0cash"]
        c_long3 = results["portfolios"]["PORT_CNY_LONG3"]["variants_10bp_0cash"]
        c_us10 = results["portfolios"]["PORT_USD_NATIVE_10Y"]["variants_10bp_0cash"]
        c_uslong = results["portfolios"]["PORT_USD_NATIVE_LONG"]["variants_10bp_0cash"]

        for vkey, bkey in cand_list:
            mkey = f"{vkey}__expost_match"
            turn = float(c_cross[vkey]["full"]["annual_turnover_pct"])
            turn_cut = round((1.0 - turn / ref_turn) * 100.0, 1) if ref_turn > 0 else 0.0
            c1_pass = bool((turn_cut >= 60.0) and (turn <= 250.0))

            c2_checks = {}
            for pname_c, pmap in [("PORT_CNY_CROSS", c_cross), ("PORT_CNY_LONG3", c_long3), ("PORT_USD_NATIVE_LONG", c_uslong)]:
                vf, bf, mf = pmap[vkey]["full"], pmap[bkey]["full"], pmap[mkey]["full"]
                ok = bool(
                    vf["max_dd_pct"] > bf["max_dd_pct"]
                    and vf["sharpe"] >= bf["sharpe"]
                    and vf["sharpe"] >= mf["sharpe"]
                )
                c2_checks[pname_c] = {
                    "passed": ok,
                    "mdd_cand_vs_base_vs_expost": [vf["max_dd_pct"], bf["max_dd_pct"], mf["max_dd_pct"]],
                    "sharpe_cand_base_expost": [vf["sharpe"], bf["sharpe"], mf["sharpe"]],
                }
            c2_pass = bool(all(x["passed"] for x in c2_checks.values()))

            c3_checks = {}
            for pname_c, pmap in [("PORT_CNY_CROSS", c_cross), ("PORT_USD_NATIVE_10Y", c_us10)]:
                vo, bo = pmap[vkey]["oos_sliced"], pmap[bkey]["oos_sliced"]
                ok = bool((vo["max_dd_pct"] >= bo["max_dd_pct"]) and ((vo["cagr_pct"] - bo["cagr_pct"]) >= -0.50))
                c3_checks[pname_c] = {
                    "passed": ok,
                    "oos_mdd_cand_vs_base": [vo["max_dd_pct"], bo["max_dd_pct"]],
                    "oos_cagr_diff_pp": round(vo["cagr_pct"] - bo["cagr_pct"], 2),
                }
            c3_pass = bool(all(x["passed"] for x in c3_checks.values()))

            c4_checks = {}
            for sens_name in ["20bp_0cash", "10bp_150cash"]:
                ok_all = True
                detail = {}
                for pname_c in ["PORT_CNY_CROSS", "PORT_CNY_LONG3", "PORT_USD_NATIVE_LONG"]:
                    sm = results["portfolios"][pname_c]["sensitivity"][sens_name]
                    ok = bool((sm[vkey]["max_dd_pct"] > sm[bkey]["max_dd_pct"]) and (sm[vkey]["sharpe"] >= sm[bkey]["sharpe"]))
                    detail[pname_c] = {"passed": ok, "sharpe": [sm[vkey]["sharpe"], sm[bkey]["sharpe"]], "mdd": [sm[vkey]["max_dd_pct"], sm[bkey]["max_dd_pct"]]}
                    ok_all = bool(ok_all and ok)
                c4_checks[sens_name] = {"passed": ok_all, "detail": detail}
            c4_pass = bool(all(x["passed"] for x in c4_checks.values()))

            # Strictly aligned with PROTOCOL.md §4 (no un-registered magic cutoffs):
            # - ADOPT requires all 4 pre-registered clauses AND pre-registered status.
            # - WATCH: risk brake passes cross-cycle & stress validity (C2 & C4) but misses turnover cap (C1) or OOS CAGR drag (C3).
            # - REJECT: brake fails cross-cycle or stress validity.
            if prereg and c1_pass and c2_pass and c3_pass and c4_pass:
                verdict = "ADOPT"
            elif c2_pass and c4_pass:
                verdict = "WATCH" if prereg else "EXPLORATORY_WATCH"
            else:
                verdict = "REJECT"

            out_eval[vkey] = {
                "preregistered": prereg,
                "verdict": verdict,
                "c1_turnover_pass": c1_pass,
                "port_cny_cross_turnover_pct": turn,
                "turnover_reduction_vs_daily_pct": turn_cut,
                "c2_cross_cycle_pass": c2_pass,
                "c2_checks": c2_checks,
                "c3_oos_pass": c3_pass,
                "c3_checks": c3_checks,
                "c4_stress_pass": c4_pass,
                "c4_checks": c4_checks,
            }
        return out_eval

    results["acceptance_gate_evaluation"] = _eval_gate_list(preregistered_candidates, prereg=True)
    results["exploratory_extension_evaluation"] = _eval_gate_list(exploratory_candidates, prereg=False)

    out_path = RAW_DIR / "portfolio_results.json"
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return results


def print_summary(res: dict[str, Any]) -> None:
    for pname in ["PORT_CNY_CROSS", "PORT_CNY_LONG3", "PORT_CNY_A_ONLY", "PORT_USD_NATIVE_10Y", "PORT_USD_NATIVE_LONG"]:
        p = res["portfolios"][pname]
        print(f"\n=== {pname}: {p['label']} ({p['start_date']}..{p['end_date']}, {p['trading_days']}d) ===")
        vm = p["variants_10bp_0cash"]
        keys = [
            "buy_hold",
            "daily_sma200__base", "daily_sma200__hv_half_daily", "daily_sma200__hv_half_hyst",
            "band2_sma200__base", "band2_sma200__hv_half_daily", "band2_sma200__hv_half_hyst", "band2_sma200__hv_half_hyst__expost_match",
            "weekly_sma200__base", "weekly_sma200__hv_half_weekly", "weekly_sma200__hv_half_weekly_hyst", "weekly_sma200__hv_half_weekly__expost_match",
            "weekly_band2_sma200__base", "weekly_band2_sma200__hv_half_weekly", "weekly_band2_sma200__hv_half_weekly_hyst", "weekly_band2_sma200__hv_half_weekly__expost_match",
        ]
        for k in keys:
            if k not in vm:
                continue
            f = vm[k]["full"]
            o = vm[k]["oos_sliced"]
            o_str = f"OOS {o['cagr_pct']:+5.2f}% / {o['max_dd_pct']:+6.2f}% / Sh {o['sharpe']:+.2f}" if o.get("valid") else "OOS N/A"
            print(
                f"  {k:<44s} CAGR={f['cagr_pct']:+6.2f}% MDD={f['max_dd_pct']:+6.2f}% Sh={f['sharpe']:+.3f} "
                f"Cal={f['calmar']:+.2f} Exp={f['exp_pct']:4.1f}% Turn={f['annual_turnover_pct']:5.1f}% | {o_str}"
            )

    print("\n=== PRE-FIXED PROTOCOL §4 ACCEPTANCE GATE ===")
    for k, g in res["acceptance_gate_evaluation"].items():
        print(
            f"  {k:<40s} => {g['verdict']:<6s} | C1(turn={g['port_cny_cross_turnover_pct']:.1f}%, -{g['turnover_reduction_vs_daily_pct']:.1f}%)={g['c1_turnover_pass']} "
            f"| C2(cross-cycle)={g['c2_cross_cycle_pass']} | C3(OOS)={g['c3_oos_pass']} | C4(stress)={g['c4_stress_pass']}"
        )


if __name__ == "__main__":
    res = run_all()
    print_summary(res)
