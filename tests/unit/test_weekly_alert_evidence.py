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


def test_breadth_question_keeps_markets_and_private_requests_separate():
    assert weekly_scope("这周宽度怎么看？") == ("participation", ("cn", "us"))
    assert weekly_scope("这周A股市场宽度怎么样？") == ("participation", ("cn",))
    assert weekly_scope("本周美股宽度如何") == ("participation", ("us",))
    assert not weekly_scope("这周市场宽度怎么看？我的持仓要减吗")
    assert not weekly_scope("这周市场宽度能预测下周涨跌吗")


def test_participation_and_different_horizons_are_not_votes():
    from lei_signal.copilot.weekly_breadth import add_breadth

    week = dict(
        market="us",
        dates=["2026-12-11", "2026-12-18"],
        index_cn="标普500",
        index=dict(source_cn="收盘", current_pct=1.25),
        pool_cn="标普500登记样本",
        advancers=dict(total=4, common=4, current=dict(up=1, down=3)),
        breadth=dict(
            levels={
                "20": dict(above=3, eligible=4, pct=75),
                "50": dict(above=1, eligible=4, pct=25),
                "200": dict(above=0, eligible=3, pct=0),
            }
        ),
    )

    def view():
        evidence = dict(
            strongest_counterevidence_cn="不能将这些期限当成独立证据。",
            dominant_evidence_cn="",
            approved_research=[],
        )
        lean = dict(continue_observing_spec={}, what_would_change_view_cn="")
        rows = dict(
            topic="participation",
            gaps=[],
            limitations=[],
            status="complete",
            four_questions=dict(q2_what_matters_most=evidence, q4_options_and_lean=lean),
        )
        add_breadth(rows, [week])
        return rows

    report = view()
    text = report["markdown"]
    assert "只有20日过半" in text and "3只跌" in text
    assert "官方名单" in text and "下次周收盘" in text and "沪深" not in text
    assert "75.00%" in report["four_questions"]["q2_what_matters_most"]["dominant_evidence_cn"]
    assert not report["four_questions"]["q2_what_matters_most"]["approved_research"]
    week["breadth"]["levels"]["20"].update(above=2, pct=50)
    tie = view()
    assert "刚好一半" in tie["markdown"] and "只有20日过半" not in tie["markdown"]
    del week["breadth"]["levels"]
    partial = view()
    assert "不同期限均价比例待核" in partial["markdown"]
    assert "只有20日过半" not in partial["markdown"] and "25.00%" not in partial["markdown"]


def test_missing_prices_cannot_decide_a_majority():
    from lei_signal.copilot.weekly_breadth import _coverage

    counts = dict(total=10, eligible=8, up=5, down=3)
    row = dict(evidence=counts)
    assert _coverage(row) == ""
    counts.update(up=6, down=2)
    assert "缺的2只即使全跌" in _coverage(row)
    counts.update(up=1, down=7)
    assert "缺的2只即使全涨" in _coverage(row)
