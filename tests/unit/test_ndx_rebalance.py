"""Artificial prices and symbols, only dates and announcement changes are real."""

from datetime import datetime

import pytest

from lei_signal.research.ndx_rebalance import ADD, DROP, check, readiness
from lei_signal.strategy_portfolios.ledger import sessions

TODAY = datetime.fromisoformat("2026-12-12T23:40:00+08:00")
END = datetime.fromisoformat("2026-12-22T09:00:00+08:00")
KEEP = {f"TEST{i}" for i in range(96)}


def fake(day):
    prior = day == "2026-12-18"
    members = sorted(KEEP | (DROP if prior else ADD))
    dates = [s for s in sessions("US") if s <= day][-200:]
    prices = {symbol: {t: 10 for t in dates} for symbol in set(members) | ADD}
    prices["ANT"] = {t: 10 for t in dates if t >= "2026-11-19"}
    prices["TEST1"][day] = 12 if not prior else 10
    prices["TEST2"]["2026-12-18"] = 12
    prices["ANT"][day] = 11
    return dict(
        index="NDX",
        as_of=day,
        roster_as_of=day,
        roster_source="https://indexes.nasdaq.com/Index/Weighting/NDX",
        roster_kind="official",
        security_count=len(members),
        members=members,
        prices=prices,
        price_basis="USD_adjusted_close",
        provider="synthetic",
        listed={"ANT": "2026-11-19"},
        captured_at=day + "T18:00:00-05:00",
    )


def test_market_times_and_new_stock_coverage_are_not_observations():
    plan = readiness(TODAY)
    assert plan["phase"] == "waiting_for_prior_close"
    assert plan["as_of_completed"] == "2026-12-11"
    assert plan["ant_session_limits"] == [16, 21, 22]
    assert plan["window_starts"]["2026-12-18"][20] == "2026-11-20"
    assert plan["window_starts"]["2026-12-21"][20] == "2026-11-23"
    assert check(TODAY)["comparison"] is None
    assert check(END)["comparison"] is None
    with pytest.raises(ValueError):
        check(TODAY, fake("2026-12-18"))
    with pytest.raises(ValueError):
        check(END, None, fake("2026-12-21"))


def test_before_only_offers_a_counterfactual_without_future_or_a_floor_on_security_count():
    prior = fake("2026-12-18")
    out = check(datetime.fromisoformat("2026-12-19T08:00:00+08:00"), prior)
    assert out["comparison"] is None
    tab = out["baseline"][20]
    assert tab["original"]["above"] == 1 and tab["original"]["eligible"] == 101
    assert tab["new_members_same_prices"]["above"] == 2
    assert tab["change_pp"] == pytest.approx(100 / 101)
    assert out["baseline"][50]["new_members_same_prices"]["eligible"] == 100
    assert (
        out["baseline"][50]["new_members_same_prices"]["excluded"]["ANT"]["reason"] == "too_short"
    )


def test_common_denominator_and_constituent_change_are_separate():
    prior = fake("2026-12-18")
    after = fake("2026-12-21")
    out = check(END, prior, after)
    tab = out["comparison"][20]
    assert tab["common_both"] == 96
    assert tab["crossed_up"] == ["TEST1"] and tab["crossed_down"] == ["TEST2"]
    assert tab["common_change_pp"] == 0
    assert tab["new_actual"]["above"] == 2
    assert tab["total_change_pp"] == pytest.approx(100 / 101)
    assert out["comparison"][200]["new_actual"]["eligible"] == 100


def test_halted_and_unknown_are_different_and_no_window_bridge():
    prior = fake("2026-12-18")
    after = fake("2026-12-21")
    del after["prices"]["TEST2"]["2026-12-15"]
    out = check(END, prior, after)["comparison"][20]
    assert out["new_actual"]["unknown"] == ["TEST2"]
    assert out["total_change_pp"] is None and out["common_change_pp"] is None
    after["halts"] = {"TEST2": ["2026-12-15"]}
    out = check(END, prior, after)["comparison"][20]
    assert out["common_both"] == 95 and out["crossed_down"] == []
    assert out["new_actual"]["eligible"] == 100 and out["new_actual"]["unknown"] == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("roster_as_of", "2026-12-11"),
        ("as_of", "2026-12-11"),
        ("index", "SPX"),
        ("roster_kind", "fund_holdings"),
        ("security_count", 100),
        ("captured_at", "2026-12-18T14:24:00-05:00"),
        ("captured_at", "2026-12-18T17:00:00"),
        ("price_basis", "USD_close"),
        ("roster_source", "https://example.org/NDX"),
    ],
)
def test_no_backfill_of_date_universe_or_price_type(field, value):
    old = fake("2026-12-18")
    old[field] = value
    with pytest.raises(ValueError):
        check(END, old)


def test_confirm_missing_or_inconsistent_membership_and_no_future_prices():
    prior = fake("2026-12-18")
    after = fake("2026-12-21")
    after["members"][-1] = after["members"][-2]
    with pytest.raises(ValueError):
        check(END, prior, after)
    after = fake("2026-12-21")
    after["members"][-1] = "OTHER"
    with pytest.raises(ValueError):
        check(END, prior, after)
    prior["prices"]["ANT"]["2026-12-21"] = 999
    with pytest.raises(ValueError):
        check(END, prior)


def test_listing_data_is_not_a_replacement_price():
    prior = fake("2026-12-18")
    prior["prices"]["ANT"] = {}
    out = check(END, prior)["baseline"][20]
    assert out["original"]["pct"] is not None
    assert out["new_members_same_prices"]["unknown"] == ["ANT"]
    assert out["change_pp"] is None


def test_date_in_shanghai_cannot_be_used_before_us_close():
    prior = fake("2026-12-18")
    for t in ("2026-12-18T23:59:00+08:00", "2026-12-19T04:59:59+08:00"):
        with pytest.raises(ValueError):
            check(datetime.fromisoformat(t), prior)
    r = readiness(datetime.fromisoformat("2026-12-19T05:00:00+08:00"))
    assert r["phase"] == "waiting_for_first_close"
    assert r["close_beijing"]["2026-12-21"] == "2026-12-22T05:00:00+08:00"


def test_drop_only_announcements_cannot_stand_in_for_complete_roster():
    prior = fake("2026-12-18")
    prior["members"] = sorted(DROP)
    prior["security_count"] = len(DROP)
    with pytest.raises(ValueError):
        check(END, prior)


def test_invalid_trade_data_does_not_get_counted_as_traded_or_below_average():
    prior = fake("2026-12-18")
    prior["prices"]["TEST3"]["2026-11-20"] = 0
    before = check(END, prior)["baseline"][20]
    assert before["original"]["unknown"] == ["TEST3"]
    assert before["original"]["pct"] is None
    prior["halts"] = {"TEST1": ["2026-12-15"]}
    with pytest.raises(ValueError):
        check(END, prior)


def test_not_a_security_count_assumption_and_no_repeat_adjustment():
    from lei_signal.research.ndx_rebalance import _unique

    with pytest.raises(ValueError):
        _unique([("2026-12-18", 10), ("2026-12-18", 9)])
    prior = fake("2026-12-18")
    after = fake("2026-12-21")
    after["provider"] = "another"
    with pytest.raises(ValueError):
        check(END, prior, after)
    prior["prices"]["ANT"].pop("2026-11-20")
    out = check(END, prior)["baseline"][20]
    assert out["change_pp"] is None


def test_decimal_input_and_stale_names_are_not_silently_rounded():
    from decimal import Decimal

    prior = fake("2026-12-18")
    prior["prices"]["TEST3"]["2026-12-18"] = Decimal("10.000001")
    tab = check(END, prior)["baseline"][20]
    assert tab["original"]["above"] == 2
