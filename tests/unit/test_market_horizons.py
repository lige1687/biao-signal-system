from __future__ import annotations

import hashlib
import json
from itertools import product

import numpy as np
import pandas as pd
import pytest

from lei_signal.research import market_horizons as series
from lei_signal.strategy_lab import market_observation_history as verified
from lei_signal.strategy_lab.data_portal import DataPortal


def period(month, end, *, up=True, grow=True, net=0.01):
    return dict(
        asof=f"2020-{month:02d}-01",
        start=f"2020-{month:02d}-02",
        end=f"2020-{end:02d}-02",
        trend=up,
        cycle=grow,
        net=net,
        low=-0.04,
    )


def test_no_using_an_unfinished_episode_or_a_different_horizon():
    first = period(1, 7)
    later = period(2, 8)
    for day in ("2020-08-01", "2020-08-02"):
        with pytest.raises(ValueError):
            series.histories([first, later], day, 6, True, "cycle", True, minimum=1)
    with pytest.raises(ValueError):
        series.histories([first], "2020-08-02", 3, True, "cycle", True, minimum=1)
    with pytest.raises(ValueError):
        series.histories([first, first], "2020-09-02", 6, True, "cycle", True)
    with pytest.raises(ValueError):
        series.histories([first], "2020-09-02", 6, True, "cycle", 0)
    assert not series.histories([first], "2020-09-02", 6, True, "cycle", True)


def test_identical_input_samples_and_missing_macro_do_not_mean_weak():
    rows = [period(1, 2), period(2, 3, grow=None), period(3, 4, grow=False), period(4, 5, up=False)]
    known = series.histories(rows, "2020-07-01", 1, True, "cycle", True, minimum=1)
    assert known["all"] == [rows[0], rows[2], rows[3]]
    assert known["both"] == [rows[0]]
    assert known["trend"] == [rows[0], rows[2]]
    assert known["extra"] == [rows[0], rows[3]]
    no_release = series.histories(rows, "2020-07-01", 1, True, "cycle", None, minimum=1)
    assert set(no_release) == {"all", "trend"}


def test_separated_episodes_do_not_double_count_shared_returns():
    rows = [period(i, i + 3, net=(1 if i % 2 else -1) * 0.01) for i in range(1, 6)]
    before = series.separate(rows)
    after = series.separate(rows, recent=True)
    assert before == [rows[0], rows[3]]
    assert after == [rows[1], rows[4]]
    assert series.describe(before, "net")["rate"] == 0.5
    assert series.describe([], "low") is None
    with pytest.raises(ValueError):
        series.separate(rows[::-1])


def test_distribution_score_agrees_with_explicit_all_pairs():
    for x in [[1.0], [-0.1, 0.1], [0.8, -0.8, 0.01, 0.01, 0.09]]:
        for y in (-2, 0.01, 3):
            exact = np.mean([abs(k - y) for k in x]) - 0.5 * np.mean(
                [abs(a - b) for a, b in product(x, repeat=2)]
            )
            assert series.distribution_loss(x, y) == pytest.approx(exact)
    for bad in ([], [None], [1, np.inf]):
        with pytest.raises(ValueError):
            series.distribution_loss(bad, 0)


def test_controls_cannot_replace_first_answer_or_turn_an_invariant_call_into_a_direction():
    two = [0.3, 0.7] * 16
    assert series.agreement([0.45] * 3, two, 0.2, profit=False)["retained"] is None
    assert series.agreement([0.45] * 3, two, 0.4, profit=False)["retained"] is True
    assert series.agreement([0.4] * 3, two, 0.8, profit=True)["retained"] is False
    assert series.agreement([0.4, 0.7, 0.7], two, 0.6, profit=False)["retained"] is None
    assert series.agreement([0.6] * 3, [0.6] * 32, 0.5, profit=True)["retained"] is None
    assert series.agreement([0.5] * 3, two, 0.5, profit=True)["retained"] is None
    with pytest.raises(ValueError):
        series.agreement([0.5] * 3, two[:-1], 0.5, profit=True)


def test_cost_and_entry_differ_from_peak_to_trough():
    values = series.realized([100, 120, 99, 110], cost=0.001)
    assert values["net"] == pytest.approx(110 * 0.999 / 100.1 - 1)
    assert values["low"] == pytest.approx(-0.01)
    assert values["drawdown"] == pytest.approx(-0.175)
    assert not values["fell_ten"] and values["moved_five"]
    assert series.realized([100, 90], cost=0)["fell_ten"]
    with pytest.raises(ValueError):
        series.realized([100, -1], cost=0.01)


def seal(monkeypatch, key, dates, values):
    rows = "".join(f"{d:%Y-%m-%d} {v:.10f}\n" for d, v in zip(dates, values, strict=True))
    monkeypatch.setitem(verified._HISTORY, key, hashlib.sha256(rows.encode()).hexdigest())


def test_portal_never_joins_fixed_pool_or_old_cache_to_dynamic_history(tmp_path, monkeypatch):
    dates = pd.bdate_range("2023-08-01", periods=60)
    points = [{"date": str(d.date()), "value": -5.0} for d in dates]
    panel = tmp_path / "web/public/research/market-observation-panel/panel.v1.json"
    panel.parent.mkdir(parents=True)
    panel.write_text(json.dumps({"cards": {"focus-momentum": {"points": points}}}))
    old = tmp_path / "pit_cache/focus_momentum.parquet"
    old.parent.mkdir()
    pd.DataFrame({"focus": 0.8}, index=dates).to_parquet(old)
    marker = old.read_bytes()
    monkeypatch.setenv("LEI_EXTERNAL_RESULTS_DIR", str(tmp_path / "not-here"))
    portal = DataPortal(tmp_path, tmp_path)
    assert "focus-momentum" not in portal.load_all_market_indicators()
    local = tmp_path / verified._FOCUS_SOURCE
    local.parent.mkdir()
    sample = pd.DataFrame({"focus": 0.037}, index=dates)
    sample.loc[pd.Timestamp("2024-02-01")] = 5.0
    sample.to_parquet(local)
    seal(monkeypatch, "focus-momentum", dates, [3.7] * len(dates))
    measured = portal.load_all_market_indicators()["focus-momentum"].series
    assert measured.index.equals(dates) and np.allclose(measured, 3.7)
    sample.iloc[0, 0] = np.nan
    sample.to_parquet(local)
    assert "focus-momentum" not in portal.load_all_market_indicators()
    assert old.read_bytes() == marker


def test_dated_early_prefix_preserves_turnover_gaps_and_checks_vix_units(tmp_path, monkeypatch):
    root = tmp_path / "cache"
    (root / "macro_context").mkdir(parents=True)
    dates = pd.bdate_range("2023-10-02", periods=45)
    key = "cn-daily-amount-top5"
    seal(monkeypatch, key, dates[1:], [30.0] * 44)
    points = [{"date": str(d.date()), "value": 30.0 if i else None} for i, d in enumerate(dates)]
    packet = {"cards": [{"id": key, "frequency": "daily", "unit": "%", "points": points}]}
    daily = root / "turnover_concentration_daily_live.json"
    daily.write_text(json.dumps(packet))
    seal(monkeypatch, "vix", dates, [20.0] * 45)
    seal(monkeypatch, "vix-term-structure", dates, [0.8] * 45)
    path = root / "macro_context/cboe_vol.parquet"
    frame = pd.DataFrame(dict(vix=20.0, vix3m=25.0), index=dates)
    frame.to_parquet(path)
    actual = verified.exploration_history(tmp_path)
    assert actual[key].index.equals(dates[1:])
    assert np.allclose(actual["vix-term-structure"], 0.8)
    points[0]["value"] = 0
    daily.write_text(json.dumps(packet))
    frame.iloc[0, 0] = 2000.0
    frame.to_parquet(path)
    assert not verified.exploration_history(tmp_path)
