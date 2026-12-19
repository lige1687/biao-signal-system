"""Read the same identified episodes as the long answer, without reranking observations."""

from copy import deepcopy

import pytest

from lei_signal.market_context.market_review import format_review
from lei_signal.market_context.review_cases import cases, cycle_display
from lei_signal.market_context.review_queries import research_key, research_lookup


@pytest.mark.parametrize(
    "query,previous,key",
    [
        ("只看反例", "中美大盘复盘简版", "中美大盘复盘反例"),
        ("看反例", "美股大盘情绪", "美股大盘复盘情绪反例"),
        ("最差那次呢？", "美股半导体复盘基本面反例", "美股半导体复盘基本面反例"),
        ("这次和最差那次有什么不同", "中国宏观复盘", "A股宏观复盘反例"),
        ("看反例", "美股半导体基本面复盘", "美股半导体复盘基本面反例"),
        ("情绪反例呢", "沪深300复盘", "A股大盘复盘情绪反例"),
        ("半导体复盘，跌得最深的那次", None, "中美半导体复盘反例"),
        ("A股大盘有反例吗？", None, "A股大盘复盘反例"),
        ("美国宏观反例", None, "美股宏观复盘反例"),
        ("看美股情绪反例", None, "美股大盘复盘情绪反例"),
        ("A股大盘复盘只看反例", None, "A股大盘复盘反例"),
        ("来源", "中美半导体复盘基本面反例", "中美半导体复盘来源"),
        ("逐段看", "A股大盘复盘反例", "A股大盘复盘逐段"),
    ],
)
def test_case_query_preserves_object_and_qualifier(query, previous, key):
    assert research_key(query, previous) == key
    assert research_key(key) == key


@pytest.mark.parametrize(
    "text,previous",
    [
        ("反例呢", None),
        ("美国反例", None),
        ("最差的那次", "我的买卖复盘"),
        ("最差那次呢", "截至2022年8月的大盘复盘"),
        ("现在买么", "大盘复盘反例"),
        ("股票仓位的反例", "半导体复盘"),
        ("大盘反例和半导体基金分红", None),
        ("昨天的宏观反例", None),
        ("上周大盘反例", None),
        ("给我推送大盘反例", None),
        ("看反例", "我持有的半导体股票"),
        ("基本面反例", "美股宏观复盘"),
    ],
)
def test_unrelated_unsafe_or_ambiguous_requests_do_not_bind(text, previous):
    assert research_key(text, previous) is None


def test_denies_other_surfaces():
    for surface in ("agent", "daily"):
        with pytest.raises(ValueError):
            research_lookup("A股大盘复盘反例", surface=surface)


def _case(date, gain, drop):
    return {
        "date": date,
        "start": "2016-02-01",
        "end": "2016-05-03",
        "return": gain,
        "drawdown": drop,
        "conditions": [-0.12, 0.20],
    }


def _record():
    return {
        "match": {
            "n": 7,
            "up": 3,
            "worst": _case("2016-01-29", 4.0, -16.15),
            "lowest_end": _case("2014-04-22", -9.0, -11.2),
            "best": _case("2011-02-11", 12.0, -4),
        },
        "reverse": {"n": 6, "up": 5},
        "target": "费城半导体指数",
        "today": [-0.1, 0.13],
    }


def _book(r):
    return {
        "markets": {
            "us": {
                "day": "2026-12-18",
                "index": {"day": "2026-12-18"},
                "histories": {"price": r},
                "issues": [],
            }
        },
        "focus": "industry",
        "issues": [],
        "date": "2026-12-20",
    }


def test_decline_and_final_price_can_be_different_periods_without_combining_them():
    b = _book(_record())
    old = deepcopy(b)
    result = format_review(b, "美股半导体复盘反例")
    us = result["美股"]
    assert result["research_use_only"] and "A股" not in result
    assert "7段中3段" in us["比较范围"] and "6段中5段" in us["比较范围"]
    assert "2014-04-22" in us["期末表现最差"] and "跌9.00%" in us["期末表现最差"]
    assert "2016-01-29" in us["途中跌得最深"] and "涨4.00%" in us["途中跌得最深"]
    assert "16.15%" in us["途中跌得最深"] and "2011-02-11" in us["期末表现最好"]
    assert "12.00%" in us["这一段的起点"] and "10.00%" in us["这次"]
    assert b == old
    assert all(research_key(v) == v for v in result["可追问"])


def test_does_not_switch_to_price_when_the_request_is_about_business():
    b = _book(_record())
    result = cases(b, "美股半导体复盘基本面反例")
    assert "当时没有" in result["资料限制"]
    assert "没有足够资料" in result["美股"]["说明"]
    assert "费城" not in str(result)


def test_zero_one_and_all_positive_examples_are_not_converted_into_negative_cases():
    r = _record()
    r["match"] = {"n": 0}
    assert "没有同类" in cases(_book(r), "美股半导体复盘反例")["美股"]["说明"]
    row = _case("2016-01-29", 4.0, -16.15)
    r["match"] = dict(n=1, worst=row, lowest_end=row, best=row)
    x = cases(_book(r), "美股半导体复盘反例")["美股"]
    assert "唯一一段" in x and "期末表现最差" not in x
    assert "不能估计" in x["说明"]
    r["match"].update(n=2, up=2, best=_case("2011-02-11", 12.0, -4.0))
    y = cases(_book(r), "美股半导体复盘反例")["美股"]
    assert "同一段" in y["途中跌得最深"] and "没有以亏损" in y["说明"]


def test_use_the_unrounded_current_release_for_display_only():
    economy = {"观察月": "2026-11", "综合领先指标": 100.9379, "三个月变化（点）": 0.0736}
    raw = [0.94, 0.08]
    text, reason = cycle_display(raw, economy)
    assert "100.94" in text and "+0.07点" in text
    assert "+0.0736点" in reason and "+0.08点" in reason
    assert raw == [0.94, 0.08]
    assert not cycle_display([0.94, 0.07], economy)[1]
