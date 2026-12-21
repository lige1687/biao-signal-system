"""Exchange days, source disagreements and split-adjusted domestic fund coverage."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from lei_signal.api.close_sessions import last_possible_session
from lei_signal.market_context import decision_fund_close as fund
from lei_signal.market_context import picture_inputs as src
from lei_signal.strategy_lab.fund_price_checks import factor_digest

END = date(2026, 12, 21)


def window(zone, end):
    dates = pd.date_range(end - pd.DateOffset(months=6), end)
    return dates[[last_possible_session(d, zone.key) == d for d in dates.date]]


def sample():
    dates = window(src.CN, END)
    split = date(2026, 7, 3)
    rows = [
        {"d": str(split), "s": "1", "f": "1", "u": "0"},
        {"d": "2019-05-01", "s": "2", "f": "1", "u": "0"},
    ]
    exchange = [(d, 1503 if d < split else 751) for d in dates.date]
    exchange[-1] = (END, 765)
    prices = np.array([0.7515 if d < split else 0.751 for d in dates.date])
    df = pd.DataFrame({"close": prices[:-1]}, index=dates[:-1])
    df.attrs = {
        "source": fund.SPLIT_SOURCE,
        "factor_digest": factor_digest(rows),
        "factor_rows": rows,
    }
    return df, SimpleNamespace(source="sse_raw", closes=exchange), rows


def test_rebuild_only_from_full_exchange_window_preserves_half_ticks():
    old, data, rows = sample()
    series = fund._adjusted_window(old, data, rows, END)
    assert series.iloc[-1] == 0.765 and series.iloc[0] == 0.7515
    assert series.index[-2] == old.index[-1]
    assert np.allclose(series.iloc[:-1], old.close)
    assert data.closes[0][1] == 1503


@pytest.mark.parametrize(
    "problem",
    [
        "old_quote",
        "split",
        "gap",
        "mixed",
        "old_mismatch",
        "wrong_source",
        "duplicate",
        "wrong_day",
    ],
)
def test_no_splicing_when_either_receipt_changes(problem):
    old, data, rows = sample()
    if problem == "old_quote":
        data.closes.pop()
    elif problem == "split":
        rows[0]["s"] = "1.2"
    elif problem == "gap":
        data.closes.pop(40)
    elif problem == "mixed":
        rows[0]["u"] = "0.12"
        old.attrs["factor_digest"] = factor_digest(rows)
    elif problem == "old_mismatch":
        old.iloc[-5, 0] += 0.001
    elif problem == "wrong_source":
        data.source = "other"
    elif problem == "duplicate":
        data.closes[13] = data.closes[12]
    elif problem == "wrong_day":
        data.closes[-1] = (date(2026, 12, 22), 765)
    with pytest.raises(ValueError):
        fund._adjusted_window(old, data, rows, END)


@pytest.mark.parametrize("zone", [src.CN, src.NY])
def test_start_and_end_missing_session_are_not_a_six_month_curve(zone):
    idx = window(zone, END)
    s = pd.Series(5.0, index=idx)
    assert src.close_window(s, zone, END).equals(s)
    for i in (0, 40, -1):
        with pytest.raises(ValueError):
            src.close_window(s.drop(idx[i]), zone, END)


def test_no_external_reads_for_isolated_or_historical_inputs(tmp_path, monkeypatch):
    def no_read(*args, **kwargs):
        pytest.fail("no external read")

    monkeypatch.setattr(fund, "_exchange", no_read)
    monkeypatch.setattr(fund.daily, "_factor_period", no_read)
    with pytest.raises(ValueError):
        fund.exchange_window(tmp_path, datetime(2020, 1, 1, tzinfo=UTC), END, None)


def test_china_release_does_not_move_into_us_day(monkeypatch, tmp_path):
    from lei_signal.public_events import snapshot

    now = datetime(2026, 12, 21, 2, tzinfo=UTC)
    event = {
        "date": "2026-12-21",
        "source": "统计局",
        "title": "统计局发布",
        "url": "https://www.stats.gov.cn/release",
    }
    doc = {
        "as_of": "2026-12-21",
        "window_start": "2026-12-15",
        "window_end": "2026-12-21",
        "events": [
            event,
            dict(event, url="https://www.stats.gov.cn.example.org/fake"),
            dict(event, url="https://www.sec.gov/not-yet"),
            dict(event, url="https://www.stats.gov.cn/fake?x=1"),
        ],
    }
    monkeypatch.setattr(snapshot, "current", lambda *_: (doc, now))
    assert src.dated_releases(tmp_path, now, market="cn")["events"] == [event]
    assert src.dated_releases(tmp_path, now, market="us")["events"] == []
