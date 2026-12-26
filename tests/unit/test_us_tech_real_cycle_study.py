"""Unit & zero-lookahead causality tests for the 4-Pillar Path-A Real Cycle Study."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MOD_PATH = REPO_ROOT / "docs/research/proposals/us-tech-semicap-real-cycle-2026-12-25/run_real_cycle_study.py"

spec = importlib.util.spec_from_file_location("run_real_cycle_study", MOD_PATH)
assert spec is not None and spec.loader is not None
rc = importlib.util.module_from_spec(spec)
sys.modules["run_real_cycle_study"] = rc
spec.loader.exec_module(rc)


def test_derive_pit_ttm_flow_reconstructs_q4_and_blocks_restatement_lookahead() -> None:
    """Verify Q2=6m-3m, Q3=9m-6m, Q4=12m-9m and earliest-filed wins over later restatements."""
    facts = [
        # FY2020 Q1, Q2 YTD, Q3 YTD, Annual 10-K
        {"filed": "2020-05-01", "start": "2020-01-01", "end": "2020-03-31", "days": 90, "val": 100.0, "rank": 0, "unit": "USD"},
        {"filed": "2020-08-01", "start": "2020-01-01", "end": "2020-06-30", "days": 181, "val": 220.0, "rank": 0, "unit": "USD"},
        {"filed": "2020-11-01", "start": "2020-01-01", "end": "2020-09-30", "days": 273, "val": 350.0, "rank": 0, "unit": "USD"},
        {"filed": "2021-02-20", "start": "2020-01-01", "end": "2020-12-31", "days": 365, "val": 500.0, "rank": 0, "unit": "USD"},
        # Later 2022 10-K restates 2020 annual to 999.0 -> MUST be ignored in favor of 2021-02-20 original filing!
        {"filed": "2022-02-20", "start": "2020-01-01", "end": "2020-12-31", "days": 365, "val": 999.0, "rank": 0, "unit": "USD"},
        # FY2021 Q1
        {"filed": "2021-05-01", "start": "2021-01-01", "end": "2021-03-31", "days": 89, "val": 140.0, "rank": 0, "unit": "USD"},
    ]
    ttm = rc._derive_pit_ttm_flow(facts, abs_value=True)
    # 2020-12-31 TTM must be original 500.0 filed 2021-02-20, NOT restated 999.0!
    assert ttm["2020-12-31"] == ("2021-02-20", 500.0)
    # 2021-03-31 TTM = Q2(120) + Q3(130) + Q4(150) + Q1_21(140) = 540.0, filed 2021-05-01!
    assert ttm["2021-03-31"] == ("2021-05-01", 540.0)


def test_constant_exposure_cash_drag_benchmark_matches_static_leverage() -> None:
    dates = pd.bdate_range("2020-01-02", periods=10)
    prices = np.array([100.0, 102.0, 104.04, 102.0, 105.0, 107.1, 106.0, 108.0, 110.0, 112.0])
    df = pd.DataFrame({"open": prices, "close": prices}, index=dates)

    eq_full = rc.simulate_constant_exposure(df, const_weight=1.0, cash_rate=0.0, fee_bps=0.0)
    eq_half = rc.simulate_constant_exposure(df, const_weight=0.5, cash_rate=0.0, fee_bps=0.0)
    eq_zero = rc.simulate_constant_exposure(df, const_weight=0.0, cash_rate=0.0, fee_bps=0.0)

    # Full exposure matches raw close[t] / open[1] from day 1 onward
    assert eq_full.iloc[-1] == pytest.approx(prices[-1] / prices[1], rel=1e-9)
    # Zero exposure stays 1.0 under 0% cash
    assert np.allclose(eq_zero.to_numpy(), 1.0)
    # Half exposure has exact half daily returns from day 2 onward
    r_full = eq_full.pct_change().iloc[2:]
    r_half = eq_half.pct_change().iloc[2:]
    assert np.allclose(r_half.to_numpy(), 0.5 * r_full.to_numpy(), atol=1e-12)


def test_independent_episode_declustering() -> None:
    dates = pd.bdate_range("2020-01-02", periods=40)
    vals = np.zeros(40)
    vals[2:6] = 1.0    # Episode 1
    vals[8:11] = 1.0   # Only 2 bdays (~2-4 cal days <= 10) after ep1 -> merges into Episode 1
    vals[28:35] = 1.0  # >10 cal days later -> Episode 2
    s = pd.Series(vals, index=dates)
    eps = rc.count_independent_episodes(s, min_gap_days=10)
    assert len(eps) == 2
    assert eps[0]["start"] == str(dates[2].date())
    assert eps[0]["end"] == str(dates[10].date())
    assert eps[1]["start"] == str(dates[28].date())
    assert eps[1]["end"] == str(dates[34].date())


def test_block_bootstrap_sharpe_detects_clear_improvement() -> None:
    rng = np.random.default_rng(42)
    rb = rng.normal(0.0003, 0.012, size=1000)
    rs = rb + 0.0015  # clear positive alpha every day
    out = rc.circular_block_bootstrap_sharpe(rs, rb, block_len=21, n_boot=500, seed=123)
    assert out["delta_sharpe"] > 1.0
    assert out["ci_lo"] > 0.0
    assert out["p_one_sided"] < 0.01
