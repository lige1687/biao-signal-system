"""Unit & zero-lookahead invariance tests for US Core Tech & Semiconductor Tone Study."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
STUDY_MOD_PATH = REPO_ROOT / "docs/research/proposals/us-tech-semicap-tone-2026-12-25/run_tone_study.py"

spec = importlib.util.spec_from_file_location("run_tone_study", STUDY_MOD_PATH)
assert spec is not None and spec.loader is not None
study = importlib.util.module_from_spec(spec)
sys.modules["run_tone_study"] = study
spec.loader.exec_module(study)


def _sample_trading_days() -> pd.DatetimeIndex:
    return pd.bdate_range("2020-01-02", "2020-06-30")


def test_transcript_date_only_always_strictly_next_trading_day() -> None:
    td = _sample_trading_days()
    # Thursday 2020-04-30 call -> cannot be used on 2020-04-30 close, must shift to Friday 2020-05-01
    eff = study.map_effective_close_date("2020-04-30", td, force_next_day=True)
    assert eff == pd.Timestamp("2020-05-01")
    assert eff > pd.Timestamp("2020-04-30")

    # Friday 2020-05-01 call -> must shift to Monday 2020-05-04
    eff_fri = study.map_effective_close_date("2020-05-01", td, force_next_day=True)
    assert eff_fri == pd.Timestamp("2020-05-04")


def test_sec_acceptance_timestamp_respects_1600_et_cutoff() -> None:
    td = _sample_trading_days()
    # 2020-04-30T22:03:10Z = 18:03 EDT (after close) -> next trading day 2020-05-01
    eff_after = study.map_effective_close_date("2020-04-30T22:03:10.000Z", td, force_next_day=False)
    assert eff_after == pd.Timestamp("2020-05-01")

    # 2020-04-30T19:30:00Z = 15:30 EDT (before 16:00 close) -> same trading day 2020-04-30
    eff_before = study.map_effective_close_date("2020-04-30T19:30:00.000Z", td, force_next_day=False)
    assert eff_before == pd.Timestamp("2020-04-30")

    # Saturday 2020-05-02T14:00:00Z -> Monday 2020-05-04
    eff_wknd = study.map_effective_close_date("2020-05-02T14:00:00.000Z", td, force_next_day=False)
    assert eff_wknd == pd.Timestamp("2020-05-04")


def test_expanding_within_firm_z_zero_future_leakage() -> None:
    dates = pd.date_range("2015-03-31", periods=16, freq="QE")
    base_vals = [0.01, 0.012, 0.009, 0.015, 0.011, 0.013, 0.010, 0.014, 0.020, 0.005, 0.018, 0.012, 0.022, 0.008, 0.019, 0.025]
    df1 = pd.DataFrame({"ticker": ["NVDA"] * 16, "effective_close_date": dates, "metric": base_vals})
    df2 = df1.copy()
    # Radically corrupt future values after index 10
    df2.loc[11:, "metric"] = [999.0, -999.0, 500.0, -500.0, 1000.0]

    out1 = study.add_within_firm_expanding_z(df1, ["metric"], min_prior=8)
    out2 = study.add_within_firm_expanding_z(df2, ["metric"], min_prior=8)

    # First 8 entries MUST be NaN (strict warmup)
    assert out1["metric_z"].iloc[:8].isna().all()
    assert out1["metric_z"].iloc[8:].notna().all()
    # Indices 0..10 MUST be bit-for-bit identical despite massive corruption at 11..15
    pd.testing.assert_series_equal(out1["metric_z"].iloc[:11], out2["metric_z"].iloc[:11])
    pd.testing.assert_series_equal(out1["metric_pct"].iloc[:11], out2["metric_pct"].iloc[:11])


def test_pit_cohort_aggregation_blocks_future_disclosures() -> None:
    obs = pd.DatetimeIndex([pd.Timestamp("2020-03-31"), pd.Timestamp("2020-06-30")])
    tickers = ("A", "B", "C", "D")
    base_rows = [
        {"ticker": t, "effective_close_date": pd.Timestamp("2020-02-15"), "val": 0.5}
        for t in tickers
    ]
    # Add future events after 2020-03-31
    future_rows = [
        {"ticker": t, "effective_close_date": pd.Timestamp("2020-04-01"), "val": -3.0}
        for t in tickers
    ]
    agg_base = study.aggregate_pit_index(pd.DataFrame(base_rows), obs, ["val"], tickers, min_active_ratio=0.75)
    agg_with_future = study.aggregate_pit_index(pd.DataFrame(base_rows + future_rows), obs, ["val"], tickers, min_active_ratio=0.75)

    assert agg_base.loc[pd.Timestamp("2020-03-31"), "val"] == pytest.approx(0.5)
    assert agg_with_future.loc[pd.Timestamp("2020-03-31"), "val"] == pytest.approx(0.5)
    assert agg_with_future.loc[pd.Timestamp("2020-06-30"), "val"] == pytest.approx(-3.0)


def test_lm_negation_and_capex_patterns() -> None:
    lex = {
        "pos": frozenset({"strong", "growth", "excellent"}),
        "neg": frozenset({"weak", "decline", "loss"}),
        "unc": frozenset({"uncertain", "volatility"}),
        "lit": frozenset(),
        "con": frozenset(),
    }
    filler = " ".join(["company", "quarter", "results", "market", "business"] * 12)
    s_pos = study.score_text(f"{filler}. We see strong growth and capacity expansion with tight supply and raising capex.", lex)
    s_neg = study.score_text(f"{filler}. We do not see strong growth; inventory digestion and order pushouts cause weak demand.", lex)

    assert s_pos["pos_cnt"] == 2
    assert s_pos["negated_pos_cnt"] == 0
    assert s_pos["capex_exp_cnt"] >= 3
    assert s_pos["capex_overheat_net"] > 0

    assert s_neg["negated_pos_cnt"] >= 1
    assert s_neg["capex_dig_cnt"] >= 2
    assert s_neg["capex_overheat_net"] < 0
    assert s_neg["net_tone_jiang"] < s_pos["net_tone_jiang"]
