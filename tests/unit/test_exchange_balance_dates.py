"""A two-market daily change needs consecutive verified closes from both exchanges."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from lei_signal.public_events import policy_sources as source

NOW = datetime(2026, 12, 13, 19, tzinfo=ZoneInfo("Asia/Shanghai"))
DAYS = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]


def report(day, amount):
    meta = {
        "catalogid": "1837_xxpl",
        "tabkey": "tab1",
        "subname": day,
        "cols": {"jrrzye": "融资余额<br>(亿元)"},
    }
    return [
        {
            "metadata": meta,
            "error": None,
            "data": [] if amount is None else [{"jrrzye": str(amount)}],
        }
    ]


def read(values, *, drop=None, mutate=None, days=DAYS, now=NOW):
    rows = [
        dict(opDate=d.replace("-", ""), rzye=10_000 * 10**8) for d in reversed(days) if d != drop
    ]
    shenzhen = {k: report(k, v) for k, v in zip(days, values, strict=True)}
    if mutate:
        mutate(rows, shenzhen)

    def fetch(url):
        if url.startswith(source.CN_MARGIN_INDEX):
            return json.dumps({"pageHelp": {"data": rows}}).encode()
        assert url.startswith(source.SZSE_MARGIN_API + "&txtDate=")
        return json.dumps(shenzhen[url[-10:]]).encode()

    events, _, stats = source.read_cn_margin_daily(now, fetch)
    return events, stats, stats["latest_release"]["facts"]


@pytest.mark.parametrize("absent", ["shanghai", "shenzhen"])
def test_never_join_across_a_missing_session_or_claim_a_weekly_extreme(absent):
    # A missing Wednesday hides how the balance changed between Tuesday and Thursday.
    # Thursday to Friday is up one. A false one-day jump would create an article.
    events, stats, facts = read(
        [10000, 10001, None, 10340, 10341], drop=DAYS[2] if absent == "shanghai" else None
    )
    assert events == {} and stats["invalid"] == 1
    assert facts["missing_trade_dates"] == [DAYS[2]]
    assert [i["date"] for i in facts["history"]] == DAYS[3:]
    assert facts["measures"][1]["value"] == 1
    assert "本周单日" not in stats["latest_release"]["title"]


def test_missing_day_before_latest_preserves_level_only():
    events, stats, facts = read([10000, 10001, 10002, None, 10341])
    assert not events and stats["invalid"] == 1
    assert facts["period"] == DAYS[-1] and facts.get("previous_period") is None
    assert len(facts["measures"]) == 1 and facts["measures"][0]["value"] == 20341
    assert "单日" not in stats["latest_release"]["title"]


@pytest.mark.parametrize(
    "corrupt", ["amount", "unit", "undated", "wrong_day", "other_table", "many", "error"]
)
def test_wrong_date_unit_or_table_does_not_add_a_second_market(corrupt):
    def mutate(_, rows):
        value = rows[DAYS[-1]][0]
        meta = value["metadata"]
        if corrupt == "amount":
            value["data"][0]["jrrzye"] = "NaN"
        elif corrupt == "unit":
            meta["cols"]["jrrzye"] = "融资余额（元）"
        elif corrupt == "undated":
            del value["metadata"]
        elif corrupt == "wrong_day":
            meta["subname"] = DAYS[-2]
        elif corrupt == "other_table":
            meta["tabkey"] = "tab2"
        elif corrupt == "many":
            value["data"].append({"jrrzye": "18000"})
        else:
            value["error"] = "暂未发布"

    events, stats, facts = read([10000, 10001, 10002, 10003, 10344], mutate=mutate)
    assert stats["invalid"] == 1 and not events
    assert stats["latest_listed"] == DAYS[-2] and facts["missing_trade_dates"] == [DAYS[-1]]
    assert facts["measures"][1]["value"] == 1


def test_real_adjacent_days_and_one_missing_most_recent_close_remain_separate():
    events, stats, facts = read([10000, 10001, 10002, 10300, None])
    assert stats["invalid"] == 1 and facts["period"] == DAYS[-2]
    assert facts["measures"][1]["value"] == 298
    assert facts["missing_trade_dates"] == [DAYS[-1]]
    assert "本周单日" not in stats["latest_release"]["title"]
    assert all(i["date"] == DAYS[-2] for i in events.values())
    # Crossing a real exchange holiday does not require prices on the closed days.
    events, stats, facts = read(
        [10000, 10301], days=["2026-09-30", "2026-10-08"], now=NOW.replace(month=10, day=8)
    )
    assert stats["invalid"] == 0 and facts["measures"][1]["value"] == 301
    assert len(events) == 1


@pytest.mark.parametrize("reason", ["stock", "duplicate", "nonfinite"])
def test_shanghai_rows_are_unique_aggregate_amounts(reason):
    def change(rows, _):
        if reason == "stock":
            rows[0]["stockCode"] = "600000"
        elif reason == "duplicate":
            rows.append(dict(rows[0], rzye=50000 * 10**8))
        else:
            rows[0]["rzye"] = "Infinity"

    with pytest.raises(ValueError):
        read([10000, 10001, 10002, 10003, 10004], mutate=change)


def test_only_one_day_and_missing_calendar_never_claim_a_daily_move(monkeypatch):
    from lei_signal.strategy_portfolios import ledger

    events, stats, facts = read([10000], days=DAYS[-1:])
    assert stats["invalid"] == 1 and not events and len(facts["measures"]) == 1
    original = ledger.sessions

    def unknown(market, year):
        if year == 2026:
            raise ValueError("休市日期尚未核实")
        return original(market, year)

    monkeypatch.setattr(ledger, "sessions", unknown)
    events, stats, facts = read([10000, 10001, 10302, 10900, 10901])
    assert stats["invalid"] and not events and not facts["calendar_checked"]
    assert facts["period"] == DAYS[-1] and len(facts["measures"]) == 1


def test_partial_history_cannot_choose_an_earlier_daily_extreme():
    events, stats, facts = read([9000, 9999, None, 10003, 10004])
    assert stats["invalid"] and not events
    assert facts["previous_period"] == DAYS[-2]
    assert [r["value"] for r in facts["measures"]] == [20004, 1, 1]
