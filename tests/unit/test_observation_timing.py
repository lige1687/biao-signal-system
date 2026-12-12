"""Prove that a late observation cannot be treated as a decision at an earlier price."""

from copy import deepcopy
from datetime import datetime

import pandas as pd
import pytest

from lei_signal.research.observation_timing import MarketClock, audit, closes


def single(day="2026-11-27", recorded="2026-11-29T15:00:00Z", *, market="us", price=100):
    ref = "spy" if market == "us" else "sh000300"
    name = market + "-test"
    entry = dict(
        entry_date=day,
        recorded_at=recorded,
        benchmark_key=ref,
        entry_price=price,
        signal_as_of=day,
        is_lit=True,
    )
    raw = {"baseline_started_at": "2026-11-29", "entries": {name: {day: entry}}}
    metadata = {name: {"benchmark_key": ref}}
    series = {ref: {day: 100.0}}
    return raw, metadata, series


def when(ts="2026-12-12T04:00:00Z"):
    return datetime.fromisoformat(ts)


def test_unavailable_at_weekend_and_half_day():
    c = MarketClock("US", when())
    assert c.first_after(when("2026-11-27T17:59:59Z")) == "2026-11-27"
    assert c.first_after(when("2026-11-27T18:00:00Z")) == "2026-11-30"
    assert c.first_after(when("2026-12-24T18:00:00Z")) == "2026-12-28"
    assert c.first_after(when("2026-12-31T21:00:00Z")) is None
    assert c.first_after(when("2026-07-06T20:00:00Z")) == "2026-07-07"
    assert MarketClock("CN", when()).first_after(when("2026-10-01T13:00:00Z")) == "2026-10-08"


@pytest.mark.parametrize(
    "market,due,shifted",
    [
        ("cn", "2026-12-25", "2026-12-28"),
        ("us", "2026-12-28", "2026-12-29"),
    ],
)
def test_recorded_sunday_cannot_get_prior_friday_close(market, due, shifted):
    raw, metadata, series = single(market=market)
    frozen = deepcopy(raw)
    result = audit(raw, metadata, series, when())
    assert raw == frozen
    r = result["rows"][0]
    assert "before_baseline" in r["flags"]
    assert r["frozen"]["20"]["due"] == due
    assert r["first_later_close"] == "2026-11-30"
    assert r["later"]["20"]["due"] == shifted
    assert r["later"]["60"]["due"] is None
    assert r["later"]["20"]["status"] == "waiting"
    assert r["later"]["20"]["return_pct"] is None
    assert "2026-11-30" in result["coverage"][market + "-test"]["no_record"]


def test_mid_session_mismatch_and_signal_date_later_do_not_pass():
    raw, meta, series = single("2026-11-30", "2026-11-30T17:23:00Z", price=102)
    rec = raw["entries"]["us-test"]["2026-11-30"]
    rec["signal_as_of"] = "2026-12-01"
    rec["ret_20d"] = 9.5
    rec["settled_20d_date"] = "2026-12-02"
    a = audit(raw, meta, series, when())
    r = a["rows"][0]
    assert set(r["flags"]) >= {
        "before_close",
        "price_differs",
        "signal_later",
        "settlement_20_unverified",
    }
    assert r["frozen"]["20"]["status"] == "review"
    assert r["later"]["20"]["status"] == "review"
    rec["entry_price"] = 100
    assert "before_close" in audit(raw, meta, series, when())["rows"][0]["flags"]


def test_hole_does_not_shift_maturity_or_turn_into_a_return():
    raw, meta, series = single(market="cn")
    instant = when("2026-12-30T08:00:00Z")
    calendar = MarketClock("CN", instant).days
    series["sh000300"] = {k: 100 for k in calendar if k >= "2026-11-27"}
    series["sh000300"].update({"2026-12-25": 90, "2026-12-28": 104, "2026-12-29": 115})
    r = audit(raw, meta, series, instant)["rows"][0]
    assert r["frozen"]["20"]["return_pct"] == -10
    assert r["later"]["20"]["return_pct"] == 4
    series["sh000300"].pop("2026-12-07")
    r = audit(raw, meta, series, instant)["rows"][0]
    assert r["later"]["20"] == dict(
        due="2026-12-28", status="missing_quote", return_pct=None, missing="2026-12-07"
    )
    assert r["frozen"]["20"]["return_pct"] is None


def test_market_hours_instead_of_utc_day_and_wrong_benchmark():
    raw, meta, prices = single("2026-12-03", "2026-12-03T16:12:00Z", market="cn")
    r = raw["entries"]["cn-test"]["2026-12-03"]
    r["benchmark_key"] = "etf_510300"
    result = audit(raw, meta, prices, when())["rows"][0]
    assert "different_benchmark" in result["flags"]
    assert result["first_later_close"] == "2026-12-04"
    assert result["later"]["20"]["status"] == "review"


def test_duplicate_observation_dates_and_combo_do_not_inflate_single_counts():
    raw, meta, prices = single("2026-12-07", "2026-12-08T08:00:00Z", market="cn")
    first = raw["entries"]["cn-test"]["2026-12-07"]
    raw["entries"]["cn-test"]["2026-12-08"] = dict(
        first, entry_date="2026-12-08", recorded_at="2026-12-08T10:00:00Z"
    )
    prices["sh000300"]["2026-12-08"] = 100
    raw["entries"]["resonance-cn-6"] = deepcopy(raw["entries"]["cn-test"])
    result = audit(raw, meta, prices, when())
    assert result["summary"]["CN"]["entries"] == 2
    assert result["summary"]["CN"]["unique_signal_starts"] == 1
    assert result["summary"]["CN"]["combo_entries"] == 2
    assert len(result["rows"]) == 4


def test_partial_latest_row_uses_common_session_and_exposes_missing_dates():
    raw, meta, prices = single(market="cn")
    meta["cn-extra"] = {"benchmark_key": "sh000905"}
    prices["sh000300"]["2026-12-11"] = 103
    prices["sh000300"]["2026-12-10"] = 102
    prices["sh000905"] = {"2026-12-10": 106}
    result = audit(raw, meta, prices, when())
    assert result["summary"]["CN"]["common_close"] == "2026-12-10"
    assert "2026-12-11" in result["coverage"]["cn-extra"]["no_record"]


def test_ambiguous_date_fails_closed():
    raw, meta, series = single(recorded="2026-11-30T02:20:00")
    with pytest.raises(ValueError):
        audit(raw, meta, series, when())
    with pytest.raises(ValueError):
        MarketClock("US", when("2027-01-01T14:00:00Z"))
    with pytest.raises(ValueError):
        closes(pd.DataFrame({"spy": [1, 2]}, index=["2026-11-30", "2026-11-30"]), ["spy"])


def test_unreadable_prices_and_missing_metadata_are_not_silent():
    raw, meta, series = single()
    data = pd.DataFrame(
        {"spy": [float("inf"), float("nan"), 0, 1]},
        index=["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03"],
    )
    assert closes(data, ["spy"]) == {"spy": {"2026-12-03": 1.0}}
    with pytest.raises(ValueError):
        audit(raw, {}, series, when())


def test_no_control_from_an_incomplete_or_early_session():
    raw, meta, series = single("2026-11-30", "2026-11-30T17:23:00Z")
    first = raw["entries"]["us-test"]["2026-11-30"]
    first["is_lit"] = False
    raw["entries"]["us-test"]["2026-12-02"] = dict(
        first,
        entry_date="2026-12-02",
        recorded_at="2026-12-02T21:30:00Z",
        signal_as_of="2026-12-02",
        is_lit=True,
    )
    series["spy"]["2026-12-02"] = 100
    result = audit(raw, meta, series, when())["summary"]["US"]
    assert result["both_states_raw"] == ["us-test"]
    assert result["both_states_checked"] == []
    assert result["nonoverlapping_by_signal"]["20"] == 0


def test_same_day_two_conflicting_states_do_not_create_a_valid_control():
    raw, meta, prices = single("2026-12-07", "2026-12-08T08:00:00Z", market="cn")
    first = raw["entries"]["cn-test"]["2026-12-07"]
    raw["entries"]["cn-test"]["2026-12-08"] = dict(
        first,
        entry_date="2026-12-08",
        signal_as_of="2026-12-08",
        recorded_at="2026-12-08T09:30:00Z",
        is_lit=False,
    )
    prices["sh000300"]["2026-12-08"] = 100
    result = audit(raw, meta, prices, when())["summary"]["CN"]
    assert not result["both_states_checked"]
    assert result["conflicting_starts"] == 1


def test_completed_overlapping_windows_are_distinct_from_disjoint_periods():
    raw, meta, prices = single("2026-11-30", "2026-11-30T08:00:00Z", market="cn")
    obs = raw["entries"]["cn-test"]
    obs["2026-12-01"] = dict(
        obs["2026-11-30"],
        entry_date="2026-12-01",
        signal_as_of="2026-12-01",
        recorded_at="2026-12-01T08:00:00Z",
        is_lit=False,
    )
    instant = when("2026-12-31T08:00:00Z")
    prices["sh000300"] = {k: 100 for k in MarketClock("CN", instant).days}
    summary = audit(raw, meta, prices, instant)["summary"]["CN"]
    assert summary["matured"]["20"] == 2
    assert summary["nonoverlapping_by_signal"]["20"] == 1
    assert summary["both_states_checked"] == ["cn-test"]
