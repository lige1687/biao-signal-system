"""Failure cases for corporate actions, exact daily closes, and offline reproduction."""

import gzip
import json

import pytest

from lei_signal.market_context import cn_breadth_evidence as proof
from lei_signal.market_context import cn_trade_window as window

CN = "sh600000"
AS_OF = "2026-12-18"
PREV = "2026-12-17"
SPLIT = [dict(d=AS_OF, f="1"), dict(d="1900-01-01", f="2")]


def bar(day, value, volume="11"):
    return dict(day=day, open=value, high=value, low=value, close=value, volume=volume)


def prices(items):
    return b"/* comments before the daily data */\nvar(" + json.dumps(items).encode() + b");"


def event(items, symbol=CN, count=None):
    payload = dict(total=len(items) if count is None else count, data=items)
    return f"var {symbol}qfq=".encode() + json.dumps(payload).encode() + b";\n/* ui */"


def test_split_effective_on_date_and_raw_prices_only_with_explicit_zero_actions():
    body = prices([bar(PREV, "100"), bar(AS_OF, "51"), bar("2026-12-21", "60")])
    result, last = window.make_series(CN, AS_OF, "sina_qfq", body, event(SPLIT))
    assert last == "2026-12-21" and result == [(PREV, 50), (AS_OF, 51)]
    raw = json.loads(gzip.decompress(result.compressed_record))
    assert raw["bars"][0][2] == "100" and raw["actions"]["data"] == SPLIT
    assert window.parse_rows(raw, AS_OF) == (result, last)
    original, _ = window.make_series(CN, AS_OF, "sina_qfq", body, event([]))
    assert original == [(PREV, 100), (AS_OF, 51)]


@pytest.mark.parametrize("content", [
    b"", b"not json", b"var sh600000qfq={}", b"var sh600000qfq=null", b"var sh600000qfq=[]",
    b'var sh600000qfq={"total":0,"data":[],"data":[]}',
    event([], symbol="sz000001"), event(SPLIT, count=1), event([], count=False),
    event(SPLIT[::-1]), event(SPLIT[1:]), event(SPLIT[:1]),
    event([*SPLIT, SPLIT[-1]]), event([SPLIT[0], dict(SPLIT[0], f="1.5"), SPLIT[1]]),
    event([SPLIT[0], {"d": "1900-01-01", "f": "NaN"}]),
    event([SPLIT[0], {"d": "1900-01-01", "f": "Infinity"}]),
    event([SPLIT[0], {"d": "1900-01-01", "f": "0"}]),
    event([SPLIT[0], {"d": "1900-01-01", "f": "2", "u": "4"}]),
    event([dict(SPLIT[0], d="2026-02-31"), SPLIT[1]]),
])
def test_bad_actions_cannot_become_an_empty_history(content):
    with pytest.raises(ValueError):
        window.make_series(CN, AS_OF, "sina_qfq", prices([bar(AS_OF, "10")]), content)


@pytest.mark.parametrize("row", [
    bar(PREV, "50"), bar("2026-12-01", "50"), bar(AS_OF + "garbage", "10"),
    bar(AS_OF, "Infinity"), bar(AS_OF, "1", "NaN"), bar(AS_OF, True),
    dict(bar(AS_OF, "5"), high="3"), dict(bar(AS_OF, "0"), high="2", low="0"),
])
def test_inconsistent_or_repeated_day_cannot_be_silently_dropped(row):
    with pytest.raises(ValueError):
        window.make_series(CN, AS_OF, "sina_qfq", prices([bar(PREV, "100"), row]), event(SPLIT))


def test_secondary_exchange_symbol_and_trading_status_must_match():
    item = "2026-12-18,20,25,26,19,900,300"
    content = dict(rc=0, data=dict(code="920001", market=0, klines=[item]))
    good, _ = window.make_series("bj920001", AS_OF, "eastmoney", json.dumps(content).encode())
    assert good == [(AS_OF, 25)]
    with pytest.raises(ValueError):
        window.make_series("bj920002", AS_OF, "eastmoney", json.dumps(content).encode())
    halted = dict(date=AS_OF, code="sh.600000", tradestatus="0", amount="0.000", volume="0")
    assert proof.verified_halts(CN, [halted]) == {AS_OF}
    for rows in ([halted,halted], [dict(halted,volume="1")], [dict(halted,code="sz.000001")]):
        with pytest.raises(ValueError):
            proof.verified_halts(CN, rows)
    assert proof.verified_halts(CN, [dict(halted,tradestatus="1")]) == set()


def test_a_missing_index_day_does_not_turn_into_a_market_holiday():
    proof.check_calendar([PREV, AS_OF], PREV, AS_OF)
    with pytest.raises(ValueError):
        proof.check_calendar([PREV], PREV, AS_OF)
    with pytest.raises(ValueError):
        proof.check_calendar(["2026-12-16", AS_OF], "2026-12-16", AS_OF)


def test_price_response_is_bound_to_the_symbol_and_adjustment():
    from types import SimpleNamespace

    base = "https://example.test/kline"
    response = SimpleNamespace(url=base+"?symbol=sh600000&fqt=1", status_code=200,
                               raise_for_status=lambda: None, content=b"[]")
    params = {"symbol": CN, "fqt": 1}
    assert window.quoted_response(response, base, params) == b"[]"
    for path in ("?symbol=sh600001&fqt=1", "?symbol=sh600000&fqt=0", "?symbol=sh600000&fqt=1&fqt=1"):
        response.url = base + path
        with pytest.raises(ValueError):
            window.quoted_response(response, base, params)
    response.url = base+"?fqt=1&symbol=sh600000"
    response.history = [object()]
    with pytest.raises(ValueError):
        window.quoted_response(response, base, params)


def test_missing_past_market_day_also_invalidates_the_averages():
    with pytest.raises(ValueError):
        proof.check_calendar(["2026-12-15", PREV, AS_OF], PREV, AS_OF)
