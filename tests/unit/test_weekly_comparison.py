"""A comparison must not turn related observations into separate votes."""

from datetime import UTC, datetime

import pytest

from lei_signal.copilot import weekly_questions as questions
from lei_signal.copilot.public_question_read import weekly_result
from tests.unit.test_weekly_questions import market_data

NOW = datetime(2026, 12, 13, 14, tzinfo=UTC)
PAIR = "这周中美宏观和大盘，哪些指标在打架，哪些互相印证？"


@pytest.mark.parametrize(
    ("question", "topic", "markets"),
    [
        (PAIR, "connections", ("cn", "us")),
        ("这周中美大盘和宏观有哪些变化？有什么反证？", "connections", ("cn", "us")),
        ("国内大盘和宏观指标是协调还是打架？", "connections", ("cn",)),
        ("这周美国宏观指标和股市同向吗？", "connections", ("us",)),
        ("A股这周哪些指标有分歧？", "connections", ("cn",)),
        ("大盘择时现在看哪些指标？", "monitoring", ("cn", "us")),
        ("美股宏观和大盘还可以看哪些指标？", "monitoring", ("us",)),
        ("这周中美大盘有什么机会和风险？", "market", ("cn", "us")),
    ],
)
def test_public_comparison_route(question, topic, markets):
    assert questions.weekly_scope(question) == (topic, markets)


@pytest.mark.parametrize(
    "q",
    [
        "这周宏观指标和我的仓位有冲突吗",
        "这周应买入什么股票？哪些指标同向？",
        "今天美国宏观和大盘有分歧吗",
        "美股和宏观信号打架时帮我下单",
        "这周大盘和宏观什么情况？同时查腾讯的盈利",
        "上周宏观和大盘有哪些变化",
        "这周国内宏观数据公布时间",
        "宏观指标打架吗？帮我研究历史收益",
        "这周宏观和大盘如何，顺便看看银行和半导体",
        "沪深300和科创50宏观指标有什么冲突",
        "我不要中美大盘和宏观的分析",
        "2024年宏观和大盘指标冲突吗",
        "这周宏观有哪些指标，查询手续费",
    ],
)
def test_no_conflation(q):
    assert questions.weekly_scope(q) is None


def test_public_followup_and_missing_sources_are_explicit(tmp_path):
    previous = "本周美国大盘怎么样？"
    assert questions.weekly_intent("哪些指标在打架？", previous) == ("connections", ("us",))
    assert questions.weekly_intent("那国内呢？", PAIR) == ("connections", ("cn",))
    assert not questions.weekly_intent("哪些指标在打架？", "我的账户最近怎么样")
    market_data(tmp_path)
    report = questions.build_weekly(PAIR, now=NOW, cache_dir=tmp_path)
    assert report["topic"] == "connections" and report["status"] == "partial"
    assert report["gaps"] and "待核" in report["markdown"]
    assert not report["four_questions"]["q2_what_matters_most"]["approved_research"]
    assert report["four_questions"]["q4_options_and_lean"]["ai_preferred_option_id"] == "observe"
    assert not any(
        row["evidence"].get("released") for row in report["indicator_relations"].values()
    )
    assert weekly_result(PAIR, report)["open_needs"]
    missing = questions.build_weekly(PAIR, now=NOW, cache_dir=tmp_path / "absent")
    assert missing["status"] == "missing"
    assert "风险升高" not in missing["markdown"]


def test_default_brief_keeps_both_markets_even_when_sources_are_missing(tmp_path):
    import runpy
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / ".agents/skills/lei-system-chat/scripts/query.py"
    compact = runpy.run_path(str(script))["compact"]
    market_data(tmp_path)
    report = questions.build_weekly(PAIR, now=NOW, cache_dir=tmp_path)
    rows = report["indicator_relations"]
    assert len(rows) == 11 and {"cn_margin", "us_risk", "us_consumption"} <= rows.keys()
    assert all(name == row["market"] + "_" + row["key"] for name, row in rows.items())
    assert compact({"weekly_review": report})["weekly_review"]["indicator_relations"] == rows
    dates = weekly_result(PAIR, report)["evidence"][0]["as_of"]
    for name, row in rows.items():
        if row["state"] == "unavailable":
            assert name not in dates
        else:
            assert dates[name]["period"] == row["evidence"]["period"]


def test_members_not_prices_and_majority_must_survive_missing_names():
    from lei_signal.market_context.market_relations import _prices

    w = dict(
        market="cn",
        index_cn="沪深300",
        index={"current_pct": -2, "source_cn": "指数"},
        advancers={"total": 10, "common": 7, "current": dict(up=5, down=2)},
        dates=["2026-12-04", "2026-12-11"],
    )
    assert _prices(w)["state"] == "inconclusive"
    w["advancers"]["current"] = dict(up=6, down=1)
    assert _prices(w)["state"] == "opposed"
    w["advancers"]["held_list"] = {"total": 10, "common": 7, "current": dict(up=1, down=6)}
    assert _prices(w)["state"] == "aligned" and "周初名单" in _prices(w)["text_cn"]
    w["index"]["current_pct"] = 0
    assert _prices(w)["state"] == "inconclusive"


def test_eligibility_and_direction_for_each_horizon(tmp_path):
    import json
    import os

    from lei_signal.copilot.weekly_market import read_market_week
    from lei_signal.market_context.market_relations import _levels

    market_data(tmp_path)
    p = tmp_path / "sp500_ma_breadth_history.json"
    history = json.loads(p.read_bytes())
    row = history[-1]
    row.update(breadth_20=75, breadth_200=0)
    row["sample_counts"]["above"].update({"20": 3, "200": 0})
    row["sample_counts"]["eligible"].update({"20": 4, "200": 3})

    def check():
        p.write_text(json.dumps(history))
        os.utime(p, (NOW.timestamp(), NOW.timestamp()))
        w = read_market_week("us", tmp_path, NOW)
        assert w["breadth"]["current_pct"] == 25
        return _levels(w)

    assert check()["state"] == "different_horizons"
    row["breadth_20"] = 50
    assert check() is None
    row["sample_counts"]["above"]["20"] = 2
    assert check()["state"] == "inconclusive"
    row["breadth_200"] = False
    assert check() is None
    row["breadth_200"] = 0
    row["sample_counts"]["eligible"]["20"] = 0
    assert check() is None


@pytest.mark.parametrize(
    "pct,spread,verdict",
    [
        (-1, 4, "aligned"),
        (1, 2, "aligned"),
        (-1, 2, "opposed"),
        (1, 4, "opposed"),
        (1, 3, "inconclusive"),
        (0, 4, "inconclusive"),
    ],
)
def test_credit_risk_is_not_read_in_the_price_direction(pct, spread, verdict):
    from lei_signal.market_context.market_relations import _risk

    result = _risk(
        dict(
            index_change_pct=pct,
            prior_spread=3,
            spread=spread,
            period="2026-12-10",
            previous_period="2026-12-04",
        )
    )
    assert result["state"] == verdict
    assert set(result["families"]) == {"prices", "corporate_bonds"}


def test_same_survey_and_total_component_are_not_independent():
    from lei_signal.market_context.market_relations import _credit, _inventory, _labor, _survey

    data = dict(
        period="2026-11",
        current=dict(
            production=51, new_orders=49, output_price=47, finished_inventory=46, backlog=43
        ),
    )
    assert _survey(data)["state"] == "opposed"
    assert _inventory(data)["families"] == _survey(data)["families"]
    assert "不能" in _inventory(data)["text_cn"]
    data["current"]["new_orders"] = 50
    assert _survey(data)["state"] == "inconclusive"
    data["current"]["new_orders"] = 53
    assert _survey(data)["state"] == "aligned"
    info = _credit(
        dict(
            period="2026-11",
            financing=dict(previous=7.2, current=7.3),
            loans=dict(previous=5, current=4.9),
        )
    )
    assert info["state"] == "opposed" and info["comparison"] == "total_vs_component"
    out = _labor(
        dict(
            period="2026-12-05",
            claims=180000,
            prior_claims=170000,
            average=170000,
            prior_average=190000,
        )
    )
    assert out["state"] == "different_horizons" and out["families"] == ["claims"]


def test_followup_only_when_relevant_and_cannot_trigger_writes(tmp_path):
    market_data(tmp_path)
    report = questions.build_weekly(
        "那美国呢？", previous_question=PAIR, now=NOW, cache_dir=tmp_path
    )
    assert report["continued_from"] == "previous_public_weekly_question"
    assert report["topic"] == "connections"
    assert {r["market"] for r in report["indicator_relations"].values()} == {"us"}
    assert "沪深" not in report["markdown"] and "国内" not in report["markdown"]
    assert report["basis"] == "public_observation_only"
    assert "approved_research" in report["four_questions"]["q2_what_matters_most"]


@pytest.mark.parametrize(
    "q",
    [
        "低频择时看哪些宏观和大盘指标？",
        "做大盘择时，需要监控哪些指标？",
        "现在大盘择时还会看哪些指标？",
    ],
)
def test_indicators_are_a_different_question_from_a_market_move(q):
    assert questions.weekly_scope(q) == ("monitoring", ("cn", "us"))


@pytest.mark.parametrize(
    ("q", "market", "keys"),
    [
        ("沪深300和融资余额打架吗？", "cn", {"margin"}),
        ("那美国企业债呢？", "us", {"risk"}),
        ("国内制造业生产和新订单同步吗？", "cn", {"survey", "inventory"}),
        ("初请失业金和四周均值方向相反吗？", "us", {"labor"}),
    ],
)
def test_explicit_pair_does_not_explain_a_different_source(tmp_path, q, market, keys):
    market_data(tmp_path)
    report = questions.build_weekly(q, now=NOW, cache_dir=tmp_path, previous_question=PAIR)
    assert {r["key"] for r in report["indicator_relations"].values()} == keys
    assert {r["market"] for r in report["indicator_relations"].values()} == {market}
    assert "待核" in report["markdown"] and "方向一致" not in report["markdown"]
    assert report["status"] == "missing"


def test_unsupported_or_other_region_requests_do_not_inherit_a_public_pair():
    for q in [
        "国内企业债和指数同向吗？",
        "美股和融资余额同步吗？",
        "帮我看汇率和宏观指标有没有冲突",
        "之前说的基金和大盘指标打架吗",
    ]:
        assert questions.weekly_intent(q, PAIR) is None
    assert questions.weekly_intent("这些指标有没有重复？", PAIR) == ("overlap", ("cn", "us"))
    assert questions.weekly_intent(
        "这些指标还有哪些在打架？", "这周国内大盘有什么机会和风险？"
    ) == ("connections", ("cn",))
