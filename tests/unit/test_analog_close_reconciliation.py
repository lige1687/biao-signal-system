"""Reconcile only a corrected last print against a later completed close."""

import json

import pandas as pd
import pytest

from lei_signal.market_context import analog_sources as quotes


def _prices():
    return pd.Series(
        [100.0, 101.0, 100.0, 102.0, 103.0, 99.0, 104.0, 105.0],
        index=pd.bdate_range("2002-12-16", periods=8),
    )


def _save(folder, series, fetched, symbol="SPY"):
    series.to_frame("close").to_parquet(folder / "SPY.bars.parquet")
    (folder / "SPY.bars.meta.json").write_text(
        json.dumps(
            {
                "symbol": symbol,
                "kind": "bars",
                "rows": len(series),
                "provider": "yahoo_v8",
                "last_date": str(series.index[-1]),
                "fetched_at": fetched,
            }
        )
    )


def test_last_price_revision_requires_completed_later_confirmation(tmp_path):
    latest = _prices()
    latest.index = pd.to_datetime(
        [
            "2002-12-16",
            "2002-12-17",
            "2002-12-18",
            "2002-12-19",
            "2026-12-18",
            "2026-12-21",
            "2026-12-22",
            "2026-12-23",
        ]
    )
    old = latest.iloc[:-1].copy()
    old.iloc[-1] -= 0.13

    def check():
        return quotes._verify_ref("us", {"SPY": old}, {"SPY": latest}, tmp_path)

    with pytest.raises(ValueError):
        check()
    _save(tmp_path, latest, "2026-12-23T15:00:00+00:00")
    with pytest.raises(ValueError):
        check()
    _save(tmp_path, latest, "2026-12-24T10:00:00+00:00")
    assert check()
    old.iloc[-2] += 0.01
    with pytest.raises(ValueError):
        check()
    old.iloc[-1] = latest.iloc[-2]
    assert check()


def test_early_close_excludes_live_reference_but_checks_final_prices(tmp_path):
    latest = _prices()
    latest.index = pd.to_datetime(
        [
            "2002-12-16",
            "2002-12-17",
            "2002-12-18",
            "2002-12-19",
            "2026-12-21",
            "2026-12-22",
            "2026-12-23",
            "2026-12-24",
        ]
    )
    live = latest.copy()
    live.iloc[-1] -= 2
    _save(tmp_path, live, "2026-12-24T15:17:00+00:00")
    quotes._verify_ref("us", {}, {"SPY": latest}, tmp_path)
    _save(tmp_path, live, "2026-12-24T18:05:00+00:00")
    with pytest.raises(ValueError):
        quotes._verify_ref("us", {}, {"SPY": latest}, tmp_path)
    _save(tmp_path, live, "2026-12-24T15:17:00+00:00", symbol="QQQ")
    with pytest.raises(ValueError):
        quotes._verify_ref("us", {}, {"SPY": latest}, tmp_path)
