"""Observation, market outcomes and cash choices must stay distinct."""

from datetime import UTC, datetime

import pandas as pd

from lei_signal.copilot.weekly_questions import weekly_scope
from lei_signal.market_context.observation_sessions import MarketClock
from lei_signal.research import alert_evidence
from lei_signal.research import industry_followup as tech


def edition(month, date, seq=100):
    months = [str(m) for m in pd.period_range("2025-01", month, freq="M")]
    return {
        "period": month,
        "published_on": date[:10],
        "checked_at": date,
        "series": {
            "A34SVS": {m: seq + i for i, m in enumerate(months)},
            "A34STI": {m: seq * 2 - i for i, m in enumerate(months)},
        },
    }


def test_rates_include_ordinary_dates_and_do_not_score_the_cash_example():
    c = MarketClock("US", datetime(2026, 12, 19, tzinfo=UTC))
    d = c.complete
    p = dict.fromkeys(d, 100.0)
    p[d[81]], p[d[181]] = 50, 110
    first = alert_evidence.outcome(c, p, d[60], "opportunity")
    assert first["positive"] and not first["event"]
    assert first["drawdown_pct"] == -50
    token = dict(day=d[60], state="first", **first)
    other = dict(day=d[61], state="off", **alert_evidence.outcome(c, p, d[61], "opportunity"))
    market, cash = alert_evidence.separate_scores([token, other], "opportunity")
    assert market["hit"] == 1 and cash["hit"] == 0
    assert market["comparable"] == 2 and market["ordinary_rate_pct"] == 50
    assert market["median_vs_split_pct"] is None and cash["median_vs_split_pct"] < 0
    assert market["first_minus_other_pct"] == 10 and not other["positive"]
    assert market["worst_drawdown_pct"] == -50
    assert market["same_count"]["count"] == 1
    assert not token["event"]


def test_observed_profit_can_hide_a_drawdown():
    c = MarketClock("US", datetime(2026, 12, 19, tzinfo=UTC))
    d = c.complete
    p = dict.fromkeys(d, 100.0)
    p[d[74]], p[d[181]] = 200, 105
    got = alert_evidence.outcome(c, p, d[60], "opportunity")
    assert got["drawdown_pct"] == -50 and got["low_pct"] == 0 and got["positive"]


def test_no_manufactured_opportunity_from_an_unconfirmed_or_missing_observation():
    a, b = alert_evidence.separate_scores(
        [
            dict(state="unknown", status="complete", positive=True, event=True),
            dict(state="first", status="missing_quote"),
        ],
        "opportunity",
    )
    assert a["ordinary_rate_pct"] is None and a["first_minus_other_pct"] is None
    assert a["firsts"] == b["firsts"] == 0
    assert a["unverified"] == 1


def test_prospective_cuts_ignore_revisions_and_pending_month():
    seen = edition("2026-10", "2026-12-20T07:30:00+00:00")
    later = edition("2026-11", "2027-01-02T08:20:00+00:00", seq=900)
    ck = MarketClock("US", datetime(2026, 12, 23, tzinfo=UTC))
    rows = tech.monthly_rows(ck, [seen], {})
    assert not rows
    assert tech.next_observation(ck) == "2026-12-31"
    ck2 = MarketClock("US", datetime(2027, 1, 12, tzinfo=UTC))
    got = tech.monthly_rows(ck2, [later, seen], {})
    assert len(got) == 1 and got[0]["period"] == seen["period"]
    assert got[0]["date"] == "2026-12-31"
    assert got[0]["start"] == "2027-01-04"
    assert got[0]["target_month"] == "2027-03" and got[0]["business"] is None
    assert got[0]["relative"] is None and got[0]["cash"] is None
    stale = tech.monthly_rows(ck2, [later], {})[0]
    assert stale["status"] == "source_missing" and "period" not in stale


def test_first_available_full_edition_and_market_benchmark_at_identical_dates():
    c = MarketClock("US", datetime(2027, 8, 25, tzinfo=UTC))
    first, later = (
        edition("2026-10", "2026-12-20T07:30:00+00:00"),
        edition("2027-03", "2027-05-05T17:00:00+00:00"),
    )
    correction = edition("2027-03", "2027-05-07T17:00:00+00:00")
    correction["series"]["A34SVS"]["2027-03"] = 1
    quotes = {k: dict.fromkeys(c.complete, 100.0) for k in ("smh", "spy", "qqq")}
    pos = c.positions["2027-01-04"]
    quotes["smh"][c.days[pos + 20]] = 70
    quotes["smh"][c.days[pos + 120]] = 105
    quotes["qqq"][c.days[pos + 120]] = 115
    row = tech.monthly_rows(c, [correction, first, later], quotes)[0]
    assert row["business"]["higher"] and row["relative"]["ahead"]
    assert row["relative"]["vs_growth_pct"] == -10 and row["relative"]["positive"]
    assert not row["cash"]["profitable_and_ahead"]
    del quotes["spy"][c.days[pos + 2]]
    other = tech.monthly_rows(c, [first, later], quotes)[0]
    assert other["relative"] is None and other["cash"] is not None
    assert other["business"] == row["business"]
    assert tech.monthly_rows(c, [first], quotes)[0]["business"] is None


def test_stale_or_tampered_inputs_never_become_a_market_call(tmp_path):
    c = MarketClock("US", datetime(2027, 1, 15, tzinfo=UTC))
    stale = edition("2026-07", "2026-09-10T20:00:00+00:00")
    assert tech.monthly_rows(c, [stale], {})[0]["status"] == "source_missing"
    root = tmp_path / "cn_macro_credit_liquidity" / "electronics-editions" / "not_an_edition"
    root.mkdir(parents=True)
    bad = root / "receipt.json"
    bad.write_text("{}")
    state = tech.audit(tmp_path, datetime(2026, 12, 23, tzinfo=UTC))
    assert state["status"] == "unavailable" and state["rows"] == []
    assert bad.read_text() == "{}" and list(tmp_path.rglob("*.*")) == [bad]
    assert weekly_scope("这周四项验收怎么样？") == ("alert_evidence", ("cn", "us"))
    assert not weekly_scope("这周四项验收怎么样，我要不要减仓？")


def test_separate_facts_use_mature_opportunities_and_count_overlap_only_once():
    from datetime import date

    def origin(d, up, down, business, ahead):
        month = pd.Period(d[:7], "M")
        return dict(
            date=d,
            start=(date.fromisoformat(d) + pd.offsets.BDay()).date().isoformat(),
            due=str((month + 6).end_time.date()),
            status="observed",
            shipments_up=up,
            inventory_down=down,
            business=None if business is None else {"higher": business},
            relative=None if ahead is None else {"ahead": ahead},
        )

    rows = [
        origin("2026-12-31", True, False, True, False),
        origin("2027-01-29", False, False, True, True),
        origin("2027-06-30", True, True, False, True),
        origin("2027-07-30", True, True, True, None),
        origin("2027-08-31", False, True, None, None),
        dict(date="2027-09-30", status="source_missing"),
    ]
    summary = tech.by_observation(rows)
    assert summary["missing"] == 1
    assert summary["ordinary"]["business"] == dict(n=4, hits=3, disjoint=2, rate_pct=75)
    assert summary["ordinary"]["relative"] == dict(n=3, hits=2, disjoint=2, rate_pct=66.67)
    assert summary["shipments_up"]["yes"]["relative"]["hits"] == 1
    assert summary["inventory_down"]["yes"]["business"]["hits"] == 1
    assert summary["inventory_down"]["no"]["relative"]["n"] == 2
    assert tech.by_observation([])["ordinary"]["business"]["rate_pct"] is None


def test_one_concurrent_refresh_restarts_the_whole_read_only_once(tmp_path, monkeypatch):
    from unittest.mock import Mock

    import pytest

    now = datetime(2026, 12, 23, tzinfo=UTC)
    refresh = alert_evidence.ObservationChanged("changed")
    read = Mock(side_effect=[refresh, {"summary": {"US": {}}}])
    monkeypatch.setattr(alert_evidence, "read_local", read)
    state = alert_evidence.review(tmp_path, now, ("us",))
    assert not state["markets"] and read.call_count == 2
    assert read.call_args_list[0] == read.call_args_list[1]
    assert read.call_args.args == (tmp_path, now)
    read.reset_mock()
    read.side_effect = [refresh, refresh]
    with pytest.raises(alert_evidence.ObservationChanged):
        alert_evidence.review(tmp_path, now, ("us",))
    assert read.call_count == 2
    read.reset_mock()
    read.side_effect = ValueError("data issue")
    with pytest.raises(ValueError, match="data issue"):
        alert_evidence.review(tmp_path, now, ("us",))
    assert read.call_count == 1


def test_four_questions_do_not_credit_the_past_or_confuse_sector_with_plan(monkeypatch, tmp_path):
    from lei_signal.copilot import weekly_alert_review
    from lei_signal.copilot.weekly_questions import build_weekly

    def records(*args):
        item = dict(score={"firsts": 0}, latest=None, recent_missing=0, first_in_five=[])
        return dict(
            gaps=[],
            markets={"us": dict(through="2026-12-21", count=2, both_states=1)},
            signals={
                "us-panic-bottom": dict(side="opportunity", **item),
                "us-sox-ma120": dict(side="defense", **item),
            },
            plan_comparison="not_evaluated",
        )

    def saved(*args):
        return dict(
            latest=tech._fact(edition("2026-10", "2026-12-20T08:00:00+00:00")),
            next_observation="2026-12-31",
            rows=[],
            source="US Census",
            by_observation=tech.by_observation([]),
        )

    monkeypatch.setattr(alert_evidence, "review", records)
    monkeypatch.setattr(tech, "audit", saved)
    now = datetime(2026, 12, 23, tzinfo=UTC)
    check = build_weekly("这周四项验收怎么样", now=now, cache_dir=tmp_path)
    parts = check["alert_evidence"]["checks"]
    assert parts["personal_effect"] == "not_evaluated"
    assert parts["opportunity"]["industry_windows"] == 0
    assert parts["risk"] == {"monitored": 1, "with_mature_firsts": 0}
    assert "2026-12-31" in check["markdown"] and "尚无" in check["markdown"]
    assert not weekly_alert_review._monthly_comparisons(saved())
    assert "原定投另对账" in check["markdown"]
    assert "不能推出芯片销量" in check["markdown"]
    assert not weekly_alert_review._company_and_production(
        {"company": {"period": "2026-10"}, "context": {"production": {"period": "2026-10"}}}
    )


def test_same_attention_comparison_cannot_win_by_calling_one_decline_twice():
    def point(i, state, prior, breach, lead):
        return dict(
            day=f"2027-01-{i:02}",
            start=f"2027-01-{i + 1:02}",
            due="2027-04-04",
            state=state,
            status="complete",
            prior_return=prior,
            breach=f"2027-01-{breach:02}",
            event=True,
            low_pct=-11.0,
            lead_sessions=lead,
        )

    earlier = point(2, "first", 0.04, 8, 4)
    simple = point(3, "off", -0.05, 8, 3)
    repeated = point(4, "first", 0.02, 9, 3)
    other = point(13, "off", -0.07, 17, 2)
    summary = alert_evidence.summarize([earlier, simple, repeated, other])
    check = summary["same_count"]
    assert check["count"] == check["simple_hits"] == check["first_hits"] == 2
    assert check["observed_episodes"] == 1 and check["simple_episodes"] == 2
    assert check["common_episodes"] == check["observed_earlier"] == 1
    assert check["simple_earlier"] == 0
    assert summary["missed_episodes"] == summary["repeat_hits"] == 1
    assert summary["first_lead_per_episode"] == 4
    assert check["observed_false"] == check["simple_false"] == 0


def test_visible_missed_and_late_risk_even_without_a_single_timely_alert(monkeypatch, tmp_path):
    from lei_signal.copilot.weekly_alert_review import four_checks, weekly_alert_report

    clock = MarketClock("US", datetime(2026, 12, 19, tzinfo=UTC))
    d = clock.complete
    quotes = dict.fromkeys(d, 100.0)
    quotes[d[70]] = 78.0
    rows = [
        dict(day=d[i], state=tag, **alert_evidence.outcome(clock, quotes, d[i], "defense"))
        for i, tag in [(62, "off"), (70, "first")]
    ]
    score = alert_evidence.summarize(rows)
    assert score["firsts"] == 0 and score["late_firsts"] == score["missed_episodes"] == 1

    def review(*args):
        return dict(
            gaps=[],
            markets={"cn": dict(through="2026-12-22", count=1, both_states=1)},
            signals={
                "cn-downside-vol": dict(
                    score=score,
                    side="defense",
                    latest=None,
                    recent_missing=0,
                    first_in_five=[],
                    prepaid_cash_example=None,
                )
            },
        )

    monkeypatch.setattr(alert_evidence, "review", review)
    data = weekly_alert_report(tmp_path, datetime(2026, 12, 23, tzinfo=UTC), ("cn",))
    for _ in range(2):
        assert "漏了1段" in data["markdown"] and "1次已晚" in data["markdown"]
        assert "漏掉的下跌中最深" in data["markdown"]
        assert "误报0次" not in data["markdown"]
        four_checks(data)
