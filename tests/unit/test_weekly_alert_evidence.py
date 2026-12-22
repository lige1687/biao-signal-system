from datetime import datetime

from lei_signal.copilot.weekly_questions import build_weekly, weekly_scope
from lei_signal.market_context.observation_sessions import MarketClock
from lei_signal.research.alert_evidence import evaluate, outcome, summarize


def history():
    clock = MarketClock("US", datetime.fromisoformat("2026-12-19T00:00:00Z"))
    return clock, dict.fromkeys(clock.complete, 100.0)


def test_risk_uses_next_close_and_does_not_credit_an_old_crash():
    c, p = history()
    d = c.days
    p[d[60]] = 105
    p[d[64]] = 90
    row = outcome(c, p, d[60], "defense")
    assert row["start"] == d[61] and row["lead_sessions"] == 3 and row["event"]
    assert not row["late"]
    p[d[53]] = 135
    assert outcome(c, p, d[60], "defense")["late"]
    del p[d[70]]
    assert outcome(c, p, d[60], "defense")["status"] == "missing_quote"
    assert outcome(c, p, c.latest, "defense")["status"] == "waiting"


def test_profitable_is_not_better_than_splitting_and_low_is_not_drawdown():
    c, p = history()
    p[c.days[81]] = 50
    p[c.days[181]] = 110
    result = outcome(c, p, c.days[60], "opportunity")
    assert result["price_change_pct"] == 10 and not result["event"]
    assert result["versus_split_pct"] < 0 and result["low_pct"] == -50
    p[c.days[81]] = 120
    assert outcome(c, p, c.days[60], "opportunity")["event"]


def test_only_confirmed_transitions_count_and_bad_rows_break_runs():
    c, p = history()
    days = c.days
    rows = [
        dict(day=days[i], first_later_close=days[i + 1], flags=[], lit=flag, signal_date=days[i])
        for i, flag in enumerate([True, False, True, True, False, True], 60)
    ]
    rows[4]["flags"] = ["before_close"]
    p[days[70]] = 88
    r = evaluate(rows, c, p, "defense", days[60])
    assert [x["state"] for x in r] == ["unknown", "off", "first", "continued", "unknown"]
    assert r[2]["lead_sessions"] == 7
    stats = summarize(r)
    assert stats["firsts"] == stats["hit"] == stats["episodes"] == 1
    assert stats["missed_episodes"] == stats["false"] == 0
    assert stats["random_expected_hits"] == 1
    rows[2]["first_later_close"] = days[64]
    assert not any(x["state"] == "first" for x in evaluate(rows, c, p, "defense", days[60]))


def test_unknown_is_not_a_miss_and_counterexample_counts():
    c, p = history()
    days = c.days
    rows = [
        dict(day=days[i], first_later_close=days[i + 1], flags=[], lit=flag, signal_date=days[i])
        for i, flag in [(65, False), (66, True), (138, False), (139, False)]
    ]
    p[days[143]] = 85
    s = summarize(evaluate(rows, c, p, "defense", days[65]))
    assert s["false"] == 1 and s["missed_episodes"] == 1 and s["hit"] == 0
    assert s["random_expected_hits"] == 0.5
    assert s["worst_missed_pct"] == -15


def test_weekly_specific_route_no_private_mixed_requests(tmp_path):
    question = "这周风险和机会提醒怎么样？"
    assert weekly_scope(question)[0] == "alert_evidence"
    assert not weekly_scope(question + "我的持仓该减吗")
    report = build_weekly(
        question, now=datetime.fromisoformat("2026-12-20T14:00:00Z"), cache_dir=tmp_path
    )
    assert report["status"] == "missing" and report["gaps"]
    assert not list(tmp_path.iterdir())


def test_stale_and_future_records_do_not_turn_into_silence(tmp_path):
    question = "这周风险和机会提醒怎么样？"
    (tmp_path / "verified_signal_forward_ledger.json").write_text('{"entries": {}}')
    report = build_weekly(
        question, now=datetime.fromisoformat("2026-12-20T14:00:00Z"), cache_dir=tmp_path
    )
    assert report["status"] == "missing" and "无法核实" in report["markdown"]
    assert "没有可确认的新触发" not in report["markdown"]


def test_late_and_overlapping_successes_are_not_separate_crises():
    c, p = history()
    days = c.days
    rows = [
        dict(day=days[i], first_later_close=days[i + 1], flags=[], lit=flag, signal_date=days[i])
        for i, flag in enumerate([False, True, False, True], 61)
    ]
    p[days[68]] = 85
    s = summarize(evaluate(rows, c, p, "defense", days[61]))
    assert s["firsts"] == s["hit"] == 2 and s["episodes"] == 1
    assert s["separate_firsts"] == 1
    assert s["same_count"]["count"] == s["same_count"]["simple_hits"] == 2
    assert s["same_count"]["extra_hits"] == 0
    p[days[37]] = 120
    s = summarize(evaluate(rows, c, p, "defense", days[61]))
    assert s["firsts"] == s["hit"] == s["episodes"] == 0 and s["late_firsts"] == 2


def test_undeclared_calendar_never_rolls_into_a_weekday():
    c = MarketClock("CN", datetime.fromisoformat("2026-12-22T15:00:00Z"), use_2026_only=True)
    assert (
        outcome(c, dict.fromkeys(c.complete, 20), c.latest, "opportunity")["status"]
        == "calendar_unavailable"
    )
