"""Point-in-time, monthly research inputs. No quote fetches, future labels or trades.

The hypothetical state table is constructed without a market history. The only
object intended for a model is that entire table (never a sequence of real cases).
The caller supplies a verified local trading calendar and published editions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import product
from math import fsum, isfinite

import numpy as np
import pandas as pd

UNKNOWN = -9
FIELDS = ("above_mean", "positive_twenty", "high_downside", "above_trend", "growth_rising")
TARGETS = ("loss3", "gain1", "move1", "gain6")


def scenarios() -> tuple[tuple[int, ...], ...]:
    """Full Cartesian support, including a hidden group and no information.

    No dates, prices, tickers, observed frequencies or future outcomes are used.
    """
    quotes = [*product((0, 1), repeat=3), (UNKNOWN,) * 3]
    news = [*product((0, 1), repeat=2), (UNKNOWN,) * 2]
    return tuple(left + right for left, right in product(quotes, news))


def first_close_snapshot(
    as_of: str, index_close: pd.Series, editions: Mapping[str, Sequence]
) -> dict:
    """Read 292 local sessions to the first close, and only the previous edition.

    The edition key is its public release month, not the economic reference month.
    A vintage contains the last observation and the observation three months
    earlier, both as printed in THAT vintage. There is no current-series fallback.
    """
    day = pd.Timestamp(as_of)
    if day.tz is not None or day != day.normalize() or str(day.date()) != as_of:
        raise ValueError("use an exact local session date")
    if not isinstance(index_close.index, pd.DatetimeIndex) or index_close.index.tz is not None:
        raise ValueError("expected local trading dates")
    past = index_close[index_close.index <= day]
    dates = past.index
    if (
        len(past) < 292
        or dates[-1] != day
        or not dates.is_unique
        or not dates.is_monotonic_increasing
        or dates[-2].month == day.month
        or dates[-2].to_period("M") + 1 != day.to_period("M")
        or not dates.equals(dates.normalize())
    ):
        raise ValueError("require the first close, consecutive months and full history")
    values = past.iloc[-292:].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("invalid quote in observation window")
    neg = np.minimum(values[1:] / values[:-1] - 1.0, 0.0)
    windows = np.lib.stride_tricks.sliding_window_view(neg**2, 40)
    # Equal trailing values count as at or below the current value.
    # Sliding a zero through a window must not break a tie by rounding.
    power = np.array([fsum(window) for window in windows])
    rank = float((power <= power[-1]).mean())
    gap = float(values[-1] / values[-200:].mean() - 1)
    move = float(values[-1] / values[-21] - 1)
    month = day.to_period("M") - 1
    observation = editions.get(str(month))
    quote_bits = (int(gap > 0), int(move > 0), int(power[-1] > 0 and rank >= 0.85))
    result = dict(
        as_of=as_of,
        gap=gap,
        change20=move,
        downside_percentile=rank,
        edition=str(month),
        quotes=quote_bits,
        bulletin=None,
        economy=None,
    )
    if observation is None:
        return result
    ref, last, older = observation
    period = pd.Period(ref, freq="M")
    if str(period) != ref or period >= month or (month - period).n > 3:
        raise ValueError("invalid reference month for this edition")
    if not all(type(v) in (int, float) and isfinite(v) and v > 0 for v in (last, older)):
        raise ValueError("invalid published indicator")
    result.update(
        bulletin=(int(last >= 100), int(last > older)),
        economy=dict(reference=ref, latest=last, three_months_earlier=older),
    )
    return result


def forecast_keys(snapshot: dict) -> dict:
    """Missing bulletin means abstain in both affected arms, never assume flat."""
    quotes, news = tuple(snapshot["quotes"]), snapshot["bulletin"]
    q_none, n_none = (UNKNOWN,) * 3, (UNKNOWN,) * 2
    if len(quotes) != 3 or (news is not None and len(news) != 2):
        raise ValueError("unexpected feature dimension")
    if any(type(x) is not int or x not in (0, 1) for x in quotes + tuple(news or ())):
        raise ValueError("invalid feature")
    return {
        "empty": q_none + n_none,
        "market": quotes + n_none,
        "news": None if news is None else q_none + tuple(news),
        "both": None if news is None else quotes + tuple(news),
    }


def bind_forecasts(rows: Sequence, ordered_states: Sequence) -> dict:
    """Accept exactly one answer per hypothetical id. Never interpret booleans as odds."""
    states = tuple(tuple(s) for s in ordered_states)
    possible = scenarios()
    if (
        len(states) != len(possible)
        or set(states) != set(possible)
        or any(type(v) is not int for s in states for v in s)
    ):
        raise ValueError("unrecognized, missing or duplicate scenarios")
    if not isinstance(rows, (list, tuple)) or len(rows) != len(states):
        raise ValueError("incomplete answer table")
    book = {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 1 + len(TARGETS):
            raise ValueError("unexpected row shape")
        key, *chances = row
        if type(key) is not int or not 1 <= key <= len(states) or states[key - 1] in book:
            raise ValueError("answer id outside the frozen table or repeated")
        if any(type(v) is not int or not 0 <= v <= 100 for v in chances):
            raise ValueError("expected whole percents")
        book[states[key - 1]] = {name: p / 100 for name, p in zip(TARGETS, chances, strict=True)}
    return book


def forecasts(book: dict, snapshot: dict) -> dict:
    return {
        arm: None if key is None else dict(book[key])
        for arm, key in forecast_keys(snapshot).items()
    }
