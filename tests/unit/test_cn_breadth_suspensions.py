"""Prior quotes may straddle a suspension, a bad response or a truncated market calendar."""

from __future__ import annotations

import gzip
import json
from types import SimpleNamespace

import pytest

from lei_signal.market_context import cn_breadth_suspensions as history
from lei_signal.strategy_portfolios.ledger import sessions

CN = "sh600000"
DAYS = [d for d in sessions("CN", 2026) if d <= "2026-12-18"]
LAST = DAYS[-1]
PREVIOUS = DAYS[-2]


def rows(*missing):
    return [(day, 100) for day in DAYS if day not in missing]


def missing(quotes, listed=DAYS[0]):
    return history.required({CN: listed}, DAYS, {CN: quotes}, PREVIOUS, LAST)


def test_gap_starts_at_actual_200th_trade_and_respects_ipo_and_halt():
    assert not missing(rows(DAYS[-201]))
    assert not missing(rows(LAST, PREVIOUS))  # no new mean for this stock
    assert not missing(rows()[40:], DAYS[40])
    assert missing(rows(DAYS[-199], DAYS[-200])) == {CN: {DAYS[-199], DAYS[-200]}}
    # A gap before the last 200 market sessions still contributes to a 200-trade mean.
    absent = set(DAYS[-202:-197])
    assert missing(rows(*absent)) == {CN: absent}
    with pytest.raises(ValueError):
        missing(sorted(rows() + [("2026-12-06", 20)]))
    with pytest.raises(ValueError):
        history.required({CN: DAYS[0]}, DAYS[-199:], {CN: rows()}, PREVIOUS, LAST)
    with pytest.raises(ValueError):
        history.required({CN: DAYS[0]}, DAYS[-200:], {CN: rows(PREVIOUS)}, PREVIOUS, LAST)


def test_confirmed_beijing_notices_include_two_distinct_stops_and_no_resumption_day():
    days = {"2026-04-29", "2026-04-30", "2026-12-07", "2026-12-08"}
    found = history._notices({"bj920023": days, "sz920023": days})
    assert found == {"bj920023": {"2026-04-29", "2026-12-07"}}
    assert not history._notices({"bj920058": {"2026-05-27"}})


def stop(**patch):
    return {"SECURITY_CODE": "600000", "SECUCODE": "600000.SH",
            "TRADE_MARKET_CODE": "069001001001", "SECURITY_TYPE_CODE": "058001001",
            "SUSPEND_START_DATE": PREVIOUS+" 00:00:00", "SUSPEND_START_TIME": PREVIOUS+" 09:30:00",
            "SUSPEND_END_TIME": PREVIOUS+" 15:00:00", **patch}


def confirm(raw):
    packet = dict(rows=[raw], sha256="a"*64, **{"from": PREVIOUS})
    return history._closed_days(packet, {CN: {PREVIOUS}}, LAST)


@pytest.mark.parametrize("patch", [
    dict(SUSPEND_END_TIME=None, PREDICT_RESUME_DATE=LAST+" 00:00:00"),
    dict(SUSPEND_END_TIME="2026-12-22 15:00:00"), dict(SUSPEND_END_TIME=PREVIOUS+" 14:59:00"),
    dict(SUSPEND_START_TIME=PREVIOUS+" 10:00:00"), dict(SUSPEND_START_DATE=LAST+" 00:00:00"),
    dict(SECURITY_TYPE_CODE="058001002"), dict(TRADE_MARKET_CODE="069001017"),
    dict(SECURITY_CODE="600001"), dict(SECUCODE="600000.SZ"),
])
def test_entire_session_identity_and_actual_end_required(patch):
    assert confirm(stop()) == {CN: {PREVIOUS}}
    assert not confirm(stop(**patch))


def test_historical_quote_failure_cannot_be_reclassified_as_a_stop():
    needs = {CN: {PREVIOUS}}
    sample = {"periods": {}, "cutoff": LAST, "notice_sha256": None,
              "baostock": {CN: []}, "received_at": LAST + "T17:30:00+08:00"}
    with pytest.raises(ValueError):
        history._verify(needs, sample, LAST)
    daily = {"code": "sh.600000", "date": PREVIOUS, "tradestatus": "1", "volume": "100", "amount": "200"}
    sample["baostock"][CN].append(daily)
    with pytest.raises(ValueError):
        history._verify(needs, sample, LAST)
    daily.update(tradestatus="0", volume="0", amount="0")
    assert history._verify(needs, sample, LAST)["days"] == 1


def test_saved_replay_recomputes_the_required_dates_without_network(tmp_path):
    payload = {"result": {"data": [stop()]}, "success": True, "code": 0}
    session = SimpleNamespace(get=lambda *a, **kw: SimpleNamespace(
        raise_for_status=lambda: None, content=json.dumps(payload).encode(), status_code=200))
    data = tmp_path / "raw"
    data.mkdir()
    receipt = dict(cutoff=LAST, old_last_date=PREVIOUS)
    listed, current = {CN: DAYS[0]}, {CN: rows(PREVIOUS)}
    history.collect(tmp_path, receipt, session, listed, DAYS, current, status_query=pytest.fail)
    args = (data, receipt, listed, DAYS, current, PREVIOUS)
    assert history.replay(*args)["closed_period_days"] == 1
    with pytest.raises(ValueError):
        history.replay(data, receipt, listed, DAYS, {CN: rows()}, PREVIOUS)
    receipt["history_status"]["days"] = 2
    with pytest.raises(ValueError):
        history.replay(*args)
    receipt["history_status"]["days"] = 1
    (data / history._FILE).write_bytes(gzip.compress(b"{}"))
    with pytest.raises(ValueError):
        history.replay(*args)

def test_network_failure_needs_positive_confirmation_or_blocks_install(tmp_path):
    record = {"code": "sh.600000", "date": PREVIOUS, "tradestatus": "1", "volume": "100", "amount": "200"}
    def query(asked):
        assert asked == [dict(symbol=CN, start=PREVIOUS, end=PREVIOUS)]
        return {CN: [record]}, {}

    def unavailable(*args, **kwargs):
        raise TimeoutError
    current = {CN: rows(PREVIOUS)}
    listed = {CN: DAYS[0]}
    session = SimpleNamespace(get=unavailable)
    test = tmp_path / "stale"
    (test/"raw").mkdir(parents=True)
    receipt = dict(cutoff=LAST, old_last_date=PREVIOUS)
    with pytest.raises(ValueError):
        history.collect(test, receipt, session, listed, DAYS, current, status_query=query)
    assert "history_status" not in receipt
    (tmp_path/"raw").mkdir()
    receipt = dict(cutoff=LAST, old_last_date=PREVIOUS)
    record.update(tradestatus="0", volume="0", amount="0")
    history.collect(tmp_path, receipt, session, listed, DAYS, current, status_query=query)
    checked = history.replay(tmp_path/"raw", receipt, listed, DAYS, current, PREVIOUS)
    assert checked["status_days"] == 1 and not checked["closed_period_days"]
