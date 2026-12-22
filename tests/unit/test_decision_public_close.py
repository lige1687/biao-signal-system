"""Only accept a complete, independently dated Nasdaq-100 window in a live read."""

import json
import os
from datetime import UTC, date, datetime

import pandas as pd
import pytest

from lei_signal.api.close_sessions import last_possible_session
from lei_signal.copilot import decision_inputs, decision_questions
from lei_signal.market_context import ndx_sources as feed
from lei_signal.market_context import picture_inputs as src

END = date(2026, 12, 21)
NOW = datetime(2026, 12, 22, 6, tzinfo=UTC)
ASSET = decision_questions.ASSETS["ndx"]


def series():
    days = [
        d
        for d in pd.bdate_range("2023-01-03", str(END))
        if d.date() == last_possible_session(d.date(), src.NY.key)
    ]
    return pd.Series([20000.0 + i for i in range(len(days))], index=days)


def table(q):
    headers = {
        "Series ID": "NASDAQ100",
        "Frequency": "Daily, Close",
        "Units": "Index",
        "Seasonal Adjustment": "Not Seasonally Adjusted",
        "Source": "Nasdaq, Inc.",
        "Last Updated": "2026-12-21 10:37 PM CST",
        "Date Range": f"{q.index[0].date()} to {q.index[-1].date()}",
    }

    def row(a, b):
        return f"<tr><td>{a}</td><td>{b}</td></tr>"

    return (
        '<table aria-label="metadata - Nasdaq">'
        + "".join(row(k, v) for k, v in headers.items())
        + '</table><table id="data-table-observations">'
        + row("DATE", "VALUE")
        + "".join(row(d.date(), v) for d, v in q.items())
        + "</table>"
    )


def local(cache, q):
    f = cache / "^NDX.bars.parquet"
    q.to_frame("close").to_parquet(f)
    stamp = NOW.timestamp()
    os.utime(f, (stamp, stamp))
    f.with_suffix(".meta.json").write_text(
        json.dumps(
            {
                "kind": "bars",
                "symbol": "^NDX",
                "fetched_at": NOW.isoformat(),
                "rows": len(q),
                "first_date": str(q.index[0]),
                "last_date": str(q.index[-1]),
            }
        )
    )
    return f


def test_same_verified_public_snapshot_does_not_mix_prices(tmp_path, monkeypatch):
    q = series()
    f = local(tmp_path, q.iloc[:-1] + 0.10)
    prior = f.read_bytes()
    hits = []

    def fetch(*args, **kwargs):
        hits.append(True)
        return {"prices": table(q)}

    monkeypatch.setattr(feed, "acquire", fetch)
    monkeypatch.setattr(feed, "_get", lambda *_: pytest.fail("only one public read"))
    bundle = {}
    item, points = decision_inputs._market(tmp_path, ASSET, NOW, END, live=True, ndx_bundle=bundle)
    assert hits == [True] and bundle["prices"] == table(q)
    assert len(points) == 128 and points[-2][1] == q.iloc[-2] and points[-1][1] == q.iloc[-1]
    assert item["as_of"] == str(END) and "2026-12-18" in item["limit"]
    assert feed.PRICES in item["urls"] and "联储" in item["source"]
    assert f.read_bytes() == prior

    # A valid price must not be discarded or used as proof of a current valuation.
    def lag(*args, **kw):
        assert kw["payload"] is bundle
        raise feed.LaggingValuation(date(2026, 12, 18))

    from lei_signal.market_context import ndx_context

    monkeypatch.setattr(ndx_context, "read", lag)
    current = dict(
        expected_close=str(END), facts={"price": item}, curves={"price": points}, gaps=[]
    )
    decision_inputs.valuation(current, tmp_path, NOW, live=True, ndx_bundle=bundle)
    assert set(current["facts"]) == {"price"} and "valuation" not in current
    assert "2026-12-18" in current["gaps"][0] and str(END) in current["gaps"][0]


@pytest.mark.parametrize(
    "bad", ["symbol", "history", "time", "early", "gap", "stale", "local_error", "unknown"]
)
def test_reject_bad_series_even_if_the_last_number_looks_real(tmp_path, monkeypatch, bad):
    q = series()
    local_copy = q.iloc[:-1]
    if bad == "unknown":
        local_copy = q.iloc[:-36]
    if bad == "local_error":
        local_copy = local_copy.drop(local_copy.index[-24])
    local(tmp_path, local_copy)
    if bad == "gap":
        q = q.drop(q.index[-18])
    if bad == "stale":
        q = q.iloc[:-1]
    if bad == "history":
        q.iloc[-80] += 2.0
    raw = table(q)
    if bad == "symbol":
        raw = raw.replace("NASDAQ100", "NASDAQCOM")
    if bad == "time":
        raw = raw.replace("2026-12-21 10:37 PM CST", "2026-12-22 10:37 PM CST")

    if bad == "early":
        raw = raw.replace("10:37 PM CST", "01:00 PM CST")

    def fetch(url, limit):
        assert url == feed.PRICES and limit == 2_000_000
        assert bad not in {"local_error", "unknown"}
        return raw.encode()

    monkeypatch.setattr(feed, "_get", fetch)
    with pytest.raises(ValueError):
        decision_inputs._market(tmp_path, ASSET, NOW, END, live=True)


def test_offline_and_current_data_never_fetch_an_extra_close(tmp_path, monkeypatch):
    q = series()
    monkeypatch.setattr(feed, "_get", lambda *_: pytest.fail("no web"))
    monkeypatch.setattr(feed, "acquire", lambda *a, **kw: pytest.fail("no bundle"))
    local(tmp_path, q.iloc[:-1])
    with pytest.raises(ValueError):
        decision_inputs._market(tmp_path, ASSET, NOW, END, live=False)
    local(tmp_path, q)
    item, _ = decision_inputs._market(tmp_path, ASSET, NOW, END, live=True, ndx_bundle={})
    assert item["source"] == "雷系统行情"
    assert feed.PRICES not in item["urls"]


def test_valuation_date_comes_from_the_source_timestamp():
    label = datetime(2026, 12, 18, tzinfo=src.CN)
    created = datetime(2026, 12, 19, 9, 32, tzinfo=src.CN)
    row = ["2026-12-21", int(label.timestamp() * 1000), int(created.timestamp() * 1000), 25.0, "5"]
    with pytest.raises(feed.LaggingValuation) as e:
        feed.align([row], NOW, END)
    assert e.value.latest == date(2026, 12, 18)
