"""Isolation checks for a research exercise, with artificial prices only."""

import copy

import numpy as np
import pandas as pd
import pytest

from lei_signal.research.masked_monthly_replay import (
    UNKNOWN,
    bind_forecasts,
    first_close_snapshot,
    forecast_keys,
    forecasts,
    scenarios,
)


def history():
    dates = pd.bdate_range("2009-04-01", "2011-03-15")
    prices = pd.Series(np.exp(np.sin(np.arange(len(dates)) * 0.03)), index=dates)
    return prices, {"2010-11": ["2010-09", 99, 100], "2010-12": ["2010-10", 101, 98]}


def sample_book():
    return [[i, i, 55, 29, 61] for i in range(1, len(scenarios()) + 1)]


def test_no_identity_and_mixed_order():
    states = scenarios()
    assert len(set(states)) == len(states) == 45
    assert all(len(s) == 5 and set(s) <= {UNKNOWN, 0, 1} for s in states)
    assert bind_forecasts(sample_book(), states) == bind_forecasts(sample_book()[::-1], states)
    assert states[-1] == (UNKNOWN,) * 5


def test_prefix_and_later_revision_invariance():
    prices, editions = history()
    day = "2010-12-01"
    expected = first_close_snapshot(day, prices.loc[:day], {"2010-11": editions["2010-11"]})
    assert expected["bulletin"] == (0, 0)
    assert expected["economy"]["reference"] == "2010-09"
    prices.iloc[prices.index > day] = np.nan
    editions["2010-12"] = ["2010-09", 101, 97]
    assert first_close_snapshot(day, prices, editions) == expected
    assert first_close_snapshot(day, prices, {})["economy"] is None


def test_missing_bulletin_abstains_without_suppressing_close():
    prices, editions = history()
    x = first_close_snapshot("2010-12-01", prices, editions)
    y = first_close_snapshot("2010-12-01", prices, {})
    book = bind_forecasts(sample_book(), scenarios())
    assert forecasts(book, x)["market"] == forecasts(book, y)["market"]
    assert forecasts(book, y)["both"] is forecasts(book, y)["news"] is None
    assert forecast_keys(x)["news"][:3] == (UNKNOWN,) * 3
    assert forecast_keys(x)["market"][3:] == (UNKNOWN,) * 2
    assert forecast_keys(x)["both"] == x["quotes"] + x["bulletin"]
    assert set(forecasts(book, x)["both"]) == {"loss3", "gain1", "move1", "gain6"}


@pytest.mark.parametrize("issue", ["invalid", "future", "stale", "second", "thin", "duplicate"])
def test_disallow_ambiguous_observations(issue):
    prices, editions = history()
    day = "2010-12-01"
    if issue == "invalid":
        prices.loc[day] = 0
    if issue == "future":
        editions["2010-11"][0] = "2010-11"
    if issue == "stale":
        editions["2010-11"][0] = "2010-01"
    if issue == "second":
        day = "2010-12-02"
    if issue == "thin":
        prices = prices.loc[:day].tail(291)
    if issue == "duplicate":
        prices = pd.concat([prices.loc[:day], prices.loc[[day]]])
    with pytest.raises(ValueError):
        first_close_snapshot(day, prices, editions)


@pytest.mark.parametrize("issue", ["incomplete", "state", "repeat", "bad", "bool", "unseen"])
def test_refuse_incomplete_and_malformed_blind_book(issue):
    data = copy.deepcopy(sample_book())
    states = list(scenarios())
    if issue == "incomplete":
        data.pop()
    if issue == "state":
        states[1] = states[0]
    if issue == "repeat":
        data[0][0] = data[1][0]
    if issue == "bad":
        data[0][3] = 101
    if issue == "bool":
        data[0][1] = True
    if issue == "unseen":
        data[-1][0] = 0
    with pytest.raises(ValueError):
        bind_forecasts(data, states)
