"""Read-only 512480 close when the exchange has published before the adjusted provider.

Never append a quote to an adjusted curve. Rebuild the entire visible period from exchange
closes with today's independently re-read split record, comparing every overlapping price.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from lei_signal.api.close_sessions import adjacent_closes, last_completed
from lei_signal.fundamentals import industry_exchange_quotes as exchange
from lei_signal.strategy_lab import candidate_close_data as daily
from lei_signal.strategy_lab.fund_price_checks import SPLIT_SOURCE, factor_digest, split_divisors

from .picture_inputs import CN, check, close_window

SYMBOL = "512480.SS"


def _exchange(cache, end, now):
    path = cache / "industry_exchange_closes" / (SYMBOL + ".json")
    check(not path.is_symlink())
    data = exchange._load(path, SYMBOL)
    if data and data.closes[-1][0] >= end:
        doc = json.loads(path.read_bytes())
        stamp = datetime.fromisoformat(doc["checked_at"])
        check(
            stamp.tzinfo
            and stamp <= now
            and last_completed(stamp, CN.key) == end
            and data.closes[-1][0] == end
            and exchange._load(path, SYMBOL) == data
        )
        return data
    # Raw daily history must agree with a post-close exchange snapshot for today's row.
    return exchange._fetch_history(SYMBOL, end, daily._session_calendar(), now)


def _adjusted_window(old, data, rows, end):
    check(data.source == "sse_raw" and data.closes[-1][0] == end)
    check(
        old.attrs["source"] == SPLIT_SOURCE
        and old.attrs["factor_digest"] == factor_digest(rows)
        and old.attrs["factor_rows"] == rows
    )
    idx = pd.to_datetime([k for k, _ in data.closes])
    raw = pd.Series([ticks / 1000 for _, ticks in data.closes], index=idx)
    check(idx.is_unique and idx.is_monotonic_increasing)
    ratios = split_divisors(idx, rows)
    if ratios is None:
        # The last split may have left the exchange's shorter history. Anything besides
        # an uninterrupted plain-price period still requires a fresh adjusted feed.
        factors = daily.factors_by_day(rows)
        active = max(day for day in factors if day <= idx[0].date())
        for day, row in factors.items():
            if active <= day <= end:
                check(
                    set(row) == {"d", "f", "s", "u"}
                    and float(row["s"]) == float(row["f"]) == 1
                    and float(row["u"]) == 0
                )
        ratios = np.ones(len(idx))
    prices = close_window(raw / ratios, CN, end)
    check(prices.index[-2] == old.index[-1] and old.close.reindex(prices.index[:-1]).notna().all())
    check(np.allclose(prices.iloc[:-1], old.close.loc[prices.index[:-1]], rtol=0, atol=1e-8))
    return prices


def exchange_window(cache, now, end, portal):
    """Only for a live, single missing close. No historical replay, writes or new source."""
    check(
        cache == Path.home() / ".lei_signal_lab/cache"
        and now.tzinfo
        and last_completed(now, CN.key) == end == last_completed(datetime.now(CN), CN.key)
    )
    old = daily.read_candidate_bars(portal, SYMBOL)
    check(
        adjacent_closes(old.index[-1].date(), end, CN.key)
        and old.attrs["fund_tick"] == 0.001
        and old.attrs["fund_basis"] == 2
        and old.attrs["source"] == SPLIT_SOURCE
        and datetime.fromisoformat(old.attrs["requested_at"]) <= now
    )
    data = _exchange(cache, end, now)
    start, fingerprint, rows = daily._factor_period(SYMBOL, end)
    check(start and start <= old.index[-1].date() and fingerprint == old.attrs["factor_digest"])
    return _adjusted_window(old, data, rows, end)
