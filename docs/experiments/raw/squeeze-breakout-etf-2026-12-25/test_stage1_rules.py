"""Independent black-box unit and no-lookahead tests for Stage 1 rules (SPEC §4.1 & §5).

Written strictly against SPEC.md §4.1 & §5 without inspecting or importing
implementation internals.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

EXPERIMENT_DIR = Path(__file__).resolve().parent
if str(EXPERIMENT_DIR) not in sys.path:
    sys.path.insert(0, str(EXPERIMENT_DIR))

from stage1_trigger_count import (  # noqa: E402
    adjust_split_volume,
    compute_stage1_signals,
    evaluate_stage1_gate,
)

REQUIRED_COLUMNS = (
    "bbw",
    "bbw_pctl",
    "squeeze_on",
    "squeeze_setup",
    "box_high",
    "box_low",
    "box_amp",
    "strong_pause",
    "breakout_close",
    "volume_ok",
    "positive_trend_filter",
    "negative_vol_restraint",
    "signal",
)


# ---------------------------------------------------------------------------
# Independent Reference Helpers (derived solely from SPEC.md §4.1)
# ---------------------------------------------------------------------------


def _empirical_mid_rank_pctl(window: np.ndarray, value: float) -> float:
    n = len(window)
    less = int(np.sum(window < value))
    equal = int(np.sum(window == value))
    return (less + 0.5 * equal) / n


def _ref_indicators(df: pd.DataFrame) -> dict[str, np.ndarray]:
    n = len(df)
    high = df["high"].to_numpy(dtype=float)
    low = df["low"].to_numpy(dtype=float)
    close = df["close"].to_numpy(dtype=float)
    volume = df["volume"].to_numpy(dtype=float)

    bbw = np.full(n, np.nan)
    bbw_pctl = np.full(n, np.nan)
    sma120 = np.full(n, np.nan)
    tr = np.full(n, np.nan)
    atr20 = np.full(n, np.nan)
    atr20_pct = np.full(n, np.nan)
    atr20_pct_pctl_prev = np.full(n, np.nan)
    box_high = np.full(n, np.nan)
    box_low = np.full(n, np.nan)
    box_amp = np.full(n, np.nan)

    for t in range(n):
        if t >= 19:
            w = close[t - 19 : t + 1]
            if np.all(np.isfinite(w)) and np.all(w > 0):
                mb = float(np.mean(w))
                sd = float(np.std(w, ddof=0))
                if mb > 0:
                    bbw[t] = 4.0 * sd / mb
        if t >= 270:
            bw_win = bbw[t - 251 : t + 1]
            if np.all(np.isfinite(bw_win)):
                bbw_pctl[t] = _empirical_mid_rank_pctl(bw_win, float(bbw[t]))
        if t >= 119:
            c120 = close[t - 119 : t + 1]
            if np.all(np.isfinite(c120)):
                sma120[t] = float(np.mean(c120))
        if t >= 1:
            tr[t] = max(
                high[t] - low[t],
                abs(high[t] - close[t - 1]),
                abs(low[t] - close[t - 1]),
            )
        if t >= 20:
            tr_w = tr[t - 19 : t + 1]
            if np.all(np.isfinite(tr_w)):
                atr20[t] = float(np.mean(tr_w))
                if close[t] > 0:
                    atr20_pct[t] = atr20[t] / close[t]
        if t >= 272:
            ap_win = atr20_pct[t - 252 : t]
            if np.all(np.isfinite(ap_win)):
                atr20_pct_pctl_prev[t] = _empirical_mid_rank_pctl(ap_win, float(atr20_pct[t - 1]))
        if t >= 20:
            bh = float(np.max(high[t - 20 : t]))
            bl = float(np.min(low[t - 20 : t]))
            box_high[t] = bh
            box_low[t] = bl
            if bl > 0:
                box_amp[t] = (bh - bl) / bl

    return {
        "bbw": bbw,
        "bbw_pctl": bbw_pctl,
        "sma120": sma120,
        "tr": tr,
        "atr20": atr20,
        "atr20_pct": atr20_pct,
        "atr20_pct_pctl_prev": atr20_pct_pctl_prev,
        "box_high": box_high,
        "box_low": box_low,
        "box_amp": box_amp,
    }


def _make_breakout_df(
    breakout_idx: int = 280,
    total_bars: int = 300,
    start_date: str = "2023-01-02",
) -> pd.DataFrame:
    """Build deterministic OHLCV data engineered to emit a clean Stage-1 signal at breakout_idx."""
    assert breakout_idx >= 274
    assert total_bars > breakout_idx + 1

    open_ = np.zeros(total_bars, dtype=float)
    high = np.zeros(total_bars, dtype=float)
    low = np.zeros(total_bars, dtype=float)
    close = np.zeros(total_bars, dtype=float)
    volume = np.full(total_bars, 1000.0, dtype=float)

    ramp_start = 220
    flat_start = breakout_idx - 25

    for i in range(total_bars):
        if i < ramp_start:
            c = 90.0 + 3.0 * (1.0 if i % 2 == 0 else -1.0)
            o = c
            h = c + 1.5
            l = c - 1.5
        elif i < flat_start:
            frac = (i - ramp_start) / max(1, flat_start - ramp_start)
            c = 93.0 + 7.0 * frac
            o = c
            h = c + 0.3
            l = c - 0.3
        elif i < breakout_idx:
            c = 100.0 + 0.05 * (1.0 if i % 2 == 0 else -1.0)
            o = 100.0
            h = 100.20
            l = 99.80
        elif i == breakout_idx:
            o = 100.10
            h = 102.00
            l = 100.00
            c = 101.50
            volume[i] = 2000.0
        else:
            o = 101.50
            h = 101.80
            l = 101.20
            c = 101.50

        open_[i] = o
        high[i] = h
        low[i] = l
        close[i] = c

    return pd.DataFrame(
        {
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        },
        index=pd.bdate_range(start_date, periods=total_bars, name="date"),
    )


# ---------------------------------------------------------------------------
# 1. Warmup Boundary (Bars 0..274 never signal; first evaluable bar is 275)
# ---------------------------------------------------------------------------


def test_warmup_blocks_signal_before_bar_275() -> None:
    df_early = _make_breakout_df(breakout_idx=274, total_bars=290)
    res_early = compute_stage1_signals(df_early)

    for col in REQUIRED_COLUMNS:
        assert col in res_early.columns, f"Missing required column: {col}"

    assert not res_early["signal"].iloc[:275].fillna(False).any(), (
        "Bars 0..274 must NEVER emit signal == True"
    )
    assert res_early["signal"].iloc[274] == False  # noqa: E712


def test_bar_275_is_first_evaluable_bar() -> None:
    df_275 = _make_breakout_df(breakout_idx=275, total_bars=290)
    res_275 = compute_stage1_signals(df_275)

    assert not res_275["signal"].iloc[:275].fillna(False).any()
    assert bool(res_275["signal"].iloc[275]) is True


# ---------------------------------------------------------------------------
# 2. Exact Indicator Math (Independent Reference Differential)
# ---------------------------------------------------------------------------


def test_exact_indicator_math_matches_reference_with_ties() -> None:
    rng = np.random.default_rng(42)
    n = 310
    close = np.full(n, 100.0)
    # Inject distinct volatility blocks AND identical flat blocks to create exact BBW ties.
    for i in range(60):
        close[i] = 90.0 + 2.5 * np.sin(i * 0.7)
    for i in range(60, 120):
        close[i] = 95.0 + 0.5 * (1.0 if i % 2 == 0 else -1.0)
    for i in range(120, 180):
        close[i] = 95.0 + 0.5 * (1.0 if i % 2 == 0 else -1.0)  # identical BBW ties
    for i in range(180, n):
        close[i] = 98.0 + np.cumsum(rng.normal(0.02, 0.4, 1))[0] + 0.2 * np.sin(i)

    high = close + rng.uniform(0.1, 0.8, n)
    low = close - rng.uniform(0.1, 0.8, n)
    # Extreme wick on bar 0 only: TR(0) must be NaN and not enter ATR20.
    high[0] = 500.0
    low[0] = 1.0

    df = pd.DataFrame(
        {
            "open": close,
            "high": high,
            "low": low,
            "close": close,
            "volume": rng.uniform(1e5, 5e5, n),
        },
        index=pd.bdate_range("2022-01-03", periods=n, name="date"),
    )

    res = compute_stage1_signals(df)
    ref = _ref_indicators(df)

    for col in ("bbw", "bbw_pctl", "box_high", "box_low", "box_amp"):
        actual = res[col].to_numpy(dtype=float)
        expected = ref[col]
        np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12, equal_nan=True)

    # Check optional raw columns if exposed by implementation
    if "tr" in res.columns:
        assert np.isnan(res["tr"].iloc[0])
        np.testing.assert_allclose(res["tr"].to_numpy(dtype=float), ref["tr"], rtol=1e-12, atol=1e-12, equal_nan=True)
    if "atr20" in res.columns:
        assert np.isnan(res["atr20"].iloc[19])
        assert np.isfinite(res["atr20"].iloc[20])
        np.testing.assert_allclose(res["atr20"].to_numpy(dtype=float), ref["atr20"], rtol=1e-12, atol=1e-12, equal_nan=True)
    if "sma_120" in res.columns:
        np.testing.assert_allclose(res["sma_120"].to_numpy(dtype=float), ref["sma120"], rtol=1e-12, atol=1e-12, equal_nan=True)


def test_tr0_nan_prevents_bar_271_atr_pctl_evaluation() -> None:
    """With TR(0)=NaN, ATR20(19)=NaN so ATR20_pct_pctl(270) over [19:271] lacks 252 values."""
    df = _make_breakout_df(breakout_idx=280, total_bars=290)
    # Give bar 0 a massive range; with TR(0)=NaN it cannot produce ATR20(19) or distort ATR20(20).
    df.iloc[0, df.columns.get_loc("high")] = 500.0
    df.iloc[0, df.columns.get_loc("low")] = 1.0

    res = compute_stage1_signals(df)
    assert bool(res["negative_vol_restraint"].iloc[271]) is False
    assert bool(res["negative_vol_restraint"].iloc[272]) is True


def test_box_high_excludes_current_bar_t() -> None:
    df = _make_breakout_df(breakout_idx=280, total_bars=290)
    res_base = compute_stage1_signals(df)

    df_wick = df.copy()
    df_wick.iloc[280, df_wick.columns.get_loc("high")] = 150.0
    res_wick = compute_stage1_signals(df_wick)

    assert res_wick["box_high"].iloc[280] == pytest.approx(res_base["box_high"].iloc[280], rel=1e-12)
    assert res_wick["box_high"].iloc[280] == pytest.approx(float(df["high"].iloc[260:280].max()), rel=1e-12)
    assert bool(res_wick["breakout_close"].iloc[280]) is True


def test_atr20_pct_pctl_mid_rank_boundary_080() -> None:
    """Verify ATR20, ATR20_pct_pctl empirical mid-rank (distinguishing mid-rank 201.5/252 <= 0.80 from <= rank 202/252)."""
    n = 285
    t_eval = 280

    def _build(spread: float) -> pd.DataFrame:
        df = _make_breakout_df(breakout_idx=t_eval, total_bars=n)
        for i in range(0, 220):
            c = 90.0 + 0.5 * (1.0 if i % 2 == 0 else -1.0)
            df.iloc[i, df.columns.get_loc("open")] = c
            df.iloc[i, df.columns.get_loc("close")] = c
            df.iloc[i, df.columns.get_loc("high")] = c + 0.5
            df.iloc[i, df.columns.get_loc("low")] = c - 0.5
        for i in range(220, 260):
            df.iloc[i, df.columns.get_loc("open")] = 100.0
            df.iloc[i, df.columns.get_loc("close")] = 100.0
            df.iloc[i, df.columns.get_loc("high")] = 104.0
            df.iloc[i, df.columns.get_loc("low")] = 96.0
        for i in range(260, t_eval):
            df.iloc[i, df.columns.get_loc("open")] = 100.0
            df.iloc[i, df.columns.get_loc("close")] = 100.0
            df.iloc[i, df.columns.get_loc("high")] = 100.0 + spread
            df.iloc[i, df.columns.get_loc("low")] = 100.0 - spread
        return df

    df_pass = _build(2.5)
    ref_pass = _ref_indicators(df_pass)
    assert ref_pass["atr20_pct_pctl_prev"][t_eval] == pytest.approx(201.5 / 252.0, rel=1e-12)
    assert ref_pass["bbw_pctl"][t_eval - 1] <= 0.25
    assert ref_pass["box_amp"][t_eval] <= 0.12
    res_pass = compute_stage1_signals(df_pass)
    assert bool(res_pass["negative_vol_restraint"].iloc[t_eval]) is True

    df_fail = _build(3.0)
    ref_fail = _ref_indicators(df_fail)
    assert ref_fail["atr20_pct_pctl_prev"][t_eval] > 0.80
    res_fail = compute_stage1_signals(df_fail)
    assert bool(res_fail["negative_vol_restraint"].iloc[t_eval]) is False
    assert bool(res_fail["signal"].iloc[t_eval]) is False


# ---------------------------------------------------------------------------
# 3. Non-Tautological Fresh Breakout
# ---------------------------------------------------------------------------


def test_consecutive_above_box_high_suppresses_second_day_breakout_close() -> None:
    df = _make_breakout_df(breakout_idx=280, total_bars=290)
    # Bar 280 breaks out: close(280) = 101.50 > box_high(280) = 100.20.
    # On bar 281: box_high(281) = max(high[261:281]) = 102.00; set close(281) = 103.00 > 102.00
    # and high(281) = 103.50, volume(281) = 3000.0.
    # Even though close(281) > box_high(281), close(280) > box_high(280), so bar 281 is NOT a fresh breakout!
    df.iloc[281, df.columns.get_loc("open")] = 101.60
    df.iloc[281, df.columns.get_loc("high")] = 103.50
    df.iloc[281, df.columns.get_loc("low")] = 101.50
    df.iloc[281, df.columns.get_loc("close")] = 103.00
    df.iloc[281, df.columns.get_loc("volume")] = 3000.0

    res = compute_stage1_signals(df)
    assert bool(res["breakout_close"].iloc[280]) is True
    assert bool(res["signal"].iloc[280]) is True
    assert float(res["close"].iloc[281] if "close" in res.columns else df["close"].iloc[281]) > float(res["box_high"].iloc[281])
    assert bool(res["breakout_close"].iloc[281]) is False
    assert bool(res["signal"].iloc[281]) is False


def test_equal_to_box_high_on_prev_bar_allows_fresh_breakout() -> None:
    df = _make_breakout_df(breakout_idx=280, total_bars=290)
    # Set close(279) == box_high(279) == 100.20 (<= holds), then close(280) > 100.20.
    df.iloc[279, df.columns.get_loc("close")] = 100.20
    res = compute_stage1_signals(df)
    assert bool(res["breakout_close"].iloc[279]) is False
    assert bool(res["breakout_close"].iloc[280]) is True


# ---------------------------------------------------------------------------
# 4. No-Lookahead / Future Perturbation Invariance
# ---------------------------------------------------------------------------


def test_future_perturbation_and_truncation_invariance() -> None:
    df = _make_breakout_df(breakout_idx=280, total_bars=320)
    base = compute_stage1_signals(df)

    # Extreme perturbation on bars > 280
    perturbed = df.copy()
    perturbed.iloc[281:, perturbed.columns.get_loc("open")] *= 5.0
    perturbed.iloc[281:, perturbed.columns.get_loc("high")] *= 12.0
    perturbed.iloc[281:, perturbed.columns.get_loc("low")] *= 0.1
    perturbed.iloc[281:, perturbed.columns.get_loc("close")] *= 8.0
    perturbed.iloc[281:, perturbed.columns.get_loc("volume")] = 0.0
    res_pert = compute_stage1_signals(perturbed)

    for col in base.columns:
        pd.testing.assert_series_equal(
            res_pert[col].iloc[:281],
            base[col].iloc[:281],
            rtol=1e-12,
            atol=1e-12,
            obj=f"perturbed[:281][{col}]",
        )

    # Prefix truncation invariance across multiple cutoffs
    for cut in (275, 280, 281, 300):
        trunc = compute_stage1_signals(df.iloc[:cut])
        for col in base.columns:
            pd.testing.assert_series_equal(
                trunc[col],
                base[col].iloc[:cut],
                rtol=1e-12,
                atol=1e-12,
                obj=f"truncated[:{cut}][{col}]",
            )


# ---------------------------------------------------------------------------
# 5. Data Hygiene & Split-Volume Edge Cases
# ---------------------------------------------------------------------------


def test_zero_volume_bar_forces_volume_ok_false_and_blocks_20d_window() -> None:
    df = _make_breakout_df(breakout_idx=280, total_bars=310)
    # Put a single zero-volume bar at z = 270 (inside [280-20 : 280]).
    z = 270
    df.iloc[z, df.columns.get_loc("volume")] = 0.0
    # Boost bar 280 volume massively — must still be False because z=270 is in [260:280].
    df.iloc[280, df.columns.get_loc("volume")] = 50_000.0

    res = compute_stage1_signals(df)
    assert bool(res["volume_ok"].iloc[z]) is False
    assert bool(res["signal"].iloc[z]) is False
    for t in range(z, z + 21):
        assert bool(res["volume_ok"].iloc[t]) is False, f"Bar {t} should block volume_ok while zero-volume bar {z} is in [t-20:t+1]"
        assert bool(res["signal"].iloc[t]) is False

    # Once z=270 exits [t-20:t] at t = 291, finite positive volume check recovers cleanly
    # (note bar 280 has volume=50_000 inside [271:291], so mean=3450 -> 1.5*mean=5175).
    df.iloc[291, df.columns.get_loc("volume")] = 6000.0
    res2 = compute_stage1_signals(df)
    assert bool(res2["volume_ok"].iloc[291]) is True


def test_nonfinite_volume_does_not_crash_and_blocks_volume_ok() -> None:
    df = _make_breakout_df(breakout_idx=280, total_bars=290)
    df.iloc[275, df.columns.get_loc("volume")] = np.nan
    df.iloc[276, df.columns.get_loc("volume")] = np.inf
    res = compute_stage1_signals(df)
    assert bool(res["volume_ok"].iloc[275]) is False
    assert bool(res["volume_ok"].iloc[280]) is False
    assert bool(res["signal"].iloc[280]) is False


@pytest.mark.parametrize("ticker", ["513100.SS", "510300.SS", "SPY", "513500.SS"])
def test_adjust_split_volume_513100_boundary(ticker: str) -> None:
    dates = pd.to_datetime(["2022-01-11", "2022-01-12", "2022-01-13", "2022-01-14"])
    df = pd.DataFrame(
        {
            "open": [1.0, 1.0, 1.0, 1.0],
            "high": [1.1, 1.1, 1.1, 1.1],
            "low": [0.9, 0.9, 0.9, 0.9],
            "close": [1.0, 1.0, 1.0, 1.0],
            "volume": [100.0, 200.0, 300.0, 400.0],
        },
        index=pd.DatetimeIndex(dates, name="date"),
    )
    orig = df.copy()
    out = adjust_split_volume(df, ticker)

    # Must not mutate input in-place
    pd.testing.assert_frame_equal(df, orig)
    # Prices untouched
    for col in ("open", "high", "low", "close"):
        pd.testing.assert_series_equal(out[col], orig[col])

    if ticker == "513100.SS":
        expected_vol = [500.0, 1000.0, 300.0, 400.0]
    else:
        expected_vol = [100.0, 200.0, 300.0, 400.0]
    np.testing.assert_allclose(out["volume"].to_numpy(dtype=float), expected_vol, rtol=1e-12, atol=1e-12)


# ---------------------------------------------------------------------------
# 6. Dual-Sided Filter, Exclusions & Stage 1 Gate
# ---------------------------------------------------------------------------


def test_negative_restraint_blocks_high_atr_pctl() -> None:
    """ATR20_pct_pctl(t-1) > 0.80 blocks signal even when squeeze_setup, box_amp<=0.12, breakout, volume, trend all pass."""
    t_eval = 280
    df = _make_breakout_df(breakout_idx=t_eval, total_bars=290)
    # Keep closes flat at 100.0 in [255..279] so BBW stays near 0 (squeeze_setup == True),
    # while widening high/low wicks inside <=12% box_amp on [260..279] so ATR20_pct_pctl(279) > 0.80.
    for i in range(20, 255):
        df.iloc[i, df.columns.get_loc("open")] = 96.0 + 0.3 * (1.0 if i % 2 == 0 else -1.0)
        df.iloc[i, df.columns.get_loc("close")] = df["open"].iloc[i]
        df.iloc[i, df.columns.get_loc("high")] = df["close"].iloc[i] + 0.05
        df.iloc[i, df.columns.get_loc("low")] = df["close"].iloc[i] - 0.05
    for i in range(255, t_eval):
        df.iloc[i, df.columns.get_loc("open")] = 100.0
        df.iloc[i, df.columns.get_loc("close")] = 100.0
        df.iloc[i, df.columns.get_loc("high")] = 104.0
        df.iloc[i, df.columns.get_loc("low")] = 96.0
    df.iloc[t_eval, df.columns.get_loc("high")] = 106.0
    df.iloc[t_eval, df.columns.get_loc("close")] = 105.0

    ref = _ref_indicators(df)
    assert ref["atr20_pct_pctl_prev"][t_eval] > 0.80

    res = compute_stage1_signals(df)
    assert bool(res["squeeze_setup"].iloc[t_eval]) is True
    assert float(res["box_amp"].iloc[t_eval]) <= 0.12
    assert bool(res["breakout_close"].iloc[t_eval]) is True
    assert bool(res["volume_ok"].iloc[t_eval]) is True
    assert bool(res["positive_trend_filter"].iloc[t_eval]) is True
    assert bool(res["negative_vol_restraint"].iloc[t_eval]) is False
    assert bool(res["signal"].iloc[t_eval]) is False


def test_negative_restraint_blocks_wide_box_amp() -> None:
    """box_amp(t) > 0.12 blocks negative_vol_restraint and signal."""
    t_eval = 280
    df = _make_breakout_df(breakout_idx=t_eval, total_bars=290)
    # Drop one low inside [260:280] so box_amp = (100.20 - 89.0)/89.0 = 12.58% > 12%,
    # while box_low=89.0 >= 0.85 * 100.20 = 85.17 (strong_pause still passes) and BBW stays tiny.
    df.iloc[270, df.columns.get_loc("low")] = 89.0

    res = compute_stage1_signals(df)
    assert float(res["box_amp"].iloc[t_eval]) > 0.12
    assert bool(res["strong_pause"].iloc[t_eval]) is True
    assert bool(res["negative_vol_restraint"].iloc[t_eval]) is False
    assert bool(res["signal"].iloc[t_eval]) is False


def test_negative_restraint_blocks_bbw_pctl_prev_above_025() -> None:
    """BBW_PCTL(t-1) > 0.25 blocks both squeeze_setup and negative_vol_restraint."""
    t_eval = 280
    df = _make_breakout_df(breakout_idx=t_eval, total_bars=290)
    # Keep bars 250..277 tight so squeeze_on is True on 275, 276, 277 (>=3 of [275:280]),
    # then jump close on 278, 279 within box [99.8, 100.2]? No, jump within [96, 104] or widen earlier
    # Wait: if closes in 0..249 had std=0.05..0.5, make 278..279 swing +-2.0 inside box [97.5, 102.5].
    for i in range(220, 278):
        df.iloc[i, df.columns.get_loc("close")] = 100.0
        df.iloc[i, df.columns.get_loc("high")] = 100.2
        df.iloc[i, df.columns.get_loc("low")] = 99.8
    # Make bars 0..219 moderately calm (std ~ 0.4) so +-1.5 swings at 278..279 push BBW_PCTL(279) > 0.25
    for i in range(0, 220):
        c = 95.0 + 0.4 * (1.0 if i % 2 == 0 else -1.0)
        df.iloc[i, df.columns.get_loc("open")] = c
        df.iloc[i, df.columns.get_loc("close")] = c
        df.iloc[i, df.columns.get_loc("high")] = c + 0.4
        df.iloc[i, df.columns.get_loc("low")] = c - 0.4
    df.iloc[278, df.columns.get_loc("close")] = 97.5
    df.iloc[278, df.columns.get_loc("low")] = 97.5
    df.iloc[279, df.columns.get_loc("close")] = 102.0
    df.iloc[279, df.columns.get_loc("high")] = 102.0
    df.iloc[t_eval, df.columns.get_loc("close")] = 103.0
    df.iloc[t_eval, df.columns.get_loc("high")] = 103.5

    ref = _ref_indicators(df)
    assert ref["bbw_pctl"][t_eval - 1] > 0.25

    res = compute_stage1_signals(df)
    assert bool(res["squeeze_setup"].iloc[t_eval]) is False
    assert bool(res["negative_vol_restraint"].iloc[t_eval]) is False
    assert bool(res["signal"].iloc[t_eval]) is False


def test_positive_trend_filter_blocks_below_sma120() -> None:
    t_eval = 280
    df = _make_breakout_df(breakout_idx=t_eval, total_bars=290)
    # Raise bars 161..220 to 112.0 so SMA_120(280) > 101.50, while close(160)=95.0 < 101.50
    # and box_low(280)=99.8 >= 0.85 * 112.5 = 95.625 (strong_pause still passes).
    df.iloc[160, df.columns.get_loc("close")] = 95.0
    for i in range(161, 220):
        df.iloc[i, df.columns.get_loc("open")] = 112.0
        df.iloc[i, df.columns.get_loc("close")] = 112.0
        df.iloc[i, df.columns.get_loc("high")] = 112.5
        df.iloc[i, df.columns.get_loc("low")] = 111.5

    ref = _ref_indicators(df)
    assert df["close"].iloc[t_eval] <= ref["sma120"][t_eval]
    assert df["close"].iloc[t_eval] > df["close"].iloc[t_eval - 120]

    res = compute_stage1_signals(df)
    assert bool(res["positive_trend_filter"].iloc[t_eval]) is False
    assert bool(res["signal"].iloc[t_eval]) is False


def test_positive_trend_filter_blocks_close_le_close_lag120() -> None:
    t_eval = 280
    df = _make_breakout_df(breakout_idx=t_eval, total_bars=290)
    # Single spike at t-120 = 160 so close(280)=101.50 <= close(160)=103.0, while close(280) > SMA_120(280).
    df.iloc[160, df.columns.get_loc("close")] = 103.0
    df.iloc[160, df.columns.get_loc("high")] = 103.5

    ref = _ref_indicators(df)
    assert df["close"].iloc[t_eval] > ref["sma120"][t_eval]
    assert df["close"].iloc[t_eval] <= df["close"].iloc[t_eval - 120]

    res = compute_stage1_signals(df)
    assert bool(res["positive_trend_filter"].iloc[t_eval]) is False
    assert bool(res["signal"].iloc[t_eval]) is False


@pytest.mark.parametrize(
    ("summary", "expected_passed"),
    [
        ({"total_broad_base_10y": 30, "a_share_broad_base_10y": 15, "oos_broad_base": 10}, True),
        ({"total_broad_base_10y": 45, "a_share_broad_base_10y": 20, "oos_broad_base": 14}, True),
        ({"total_broad_base_10y": 29, "a_share_broad_base_10y": 15, "oos_broad_base": 10}, False),
        ({"total_broad_base_10y": 30, "a_share_broad_base_10y": 14, "oos_broad_base": 10}, False),
        ({"total_broad_base_10y": 30, "a_share_broad_base_10y": 15, "oos_broad_base": 9}, False),
        ({"total_broad_base_10y": 0, "a_share_broad_base_10y": 0, "oos_broad_base": 0}, False),
        (
            {
                "total_broad_base_10y": 29,
                "a_share_broad_base_10y": 15,
                "oos_broad_base": 10,
                "full_history_broad_base": 500,
                "sector_10y": 200,
                "hk_index_proxy_10y": 50,
            },
            False,
        ),
    ],
)
def test_evaluate_stage1_gate_thresholds(summary: dict, expected_passed: bool) -> None:
    out = evaluate_stage1_gate(summary)
    assert isinstance(out, dict)
    assert "passed" in out
    assert bool(out["passed"]) is expected_passed
