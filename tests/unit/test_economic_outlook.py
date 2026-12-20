"""Public, dated examples only. No network, portfolio reads, or dependency on the user's cache."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime

import pytest

from lei_signal.market_context import economic_outlook as module
from lei_signal.market_context import economic_reading as reading
from lei_signal.market_context import outlook_questions as q
from lei_signal.market_context import policy_cases as cases
from lei_signal.market_context import policy_inputs as inputs
from lei_signal.market_context import us_publications as releases
from lei_signal.market_context.review_import import process
from lei_signal.market_context.review_queries import research_key, research_lookup

NOW = datetime.fromisoformat("2026-12-20T12:00:00+08:00")
BASE = releases.ROOT / "docs/research/us-publications.v1.json"


@pytest.mark.parametrize(
    "question,topic",
    [
        ("目前看起来美国经济怎么样？", q.ECON),
        ("美联储的货币政策是怎么样？", q.FED),
        ("美国经济和美联储现在怎么看，历史上出现这种情况一般怎么样？这次有哪些地方不一样？", q.US),
        ("现在美股有什么机会和风险？", q.MARKET),
        ("历史上美联储加息之后，美股一般怎么样？", q.FED + "历史"),
        ("结合宏观指标，讲讲美国经济、市场机会和风险", q.US),
        ("美国经济是还在扩张还是衰退？", q.ECON),
        ("现在中美市场有什么风险和机会？", q.BOTH),
        ("美联储最近加息还是降息？", q.FED),
        ("美联储为什么加息？", q.FED),
        ("现在大盘有什么机会和风险？", q.BOTH),
        ("宏观情况怎么样？", q.BOTH),
        ("美国经济在放缓吗？", q.ECON),
        ("美国宏观模型综合讲解", q.US),
        ("美国现在的货币政策对美股有什么影响？", q.FED),
        ("最近A股机会和风险", q.ASHARES),
        ("中国经济现在怎么样？", q.CN),
        ("中国央行的货币政策如何", "人民银行政策解读"),
        ("美国宏观反例", "美股宏观复盘反例"),
        ("帮我看下最近A股大盘情绪和宏观，历史上类似时怎样？", "A股大盘复盘"),
    ],
)
def test_roles_and_old_review_priority(question, topic):
    assert research_key(question) == topic == research_key(topic)


@pytest.mark.parametrize(
    "text,prior,result",
    [
        ("历史上出现这种情况一般怎么样？", "美联储的货币政策是怎么样？", q.FED + "历史"),
        ("这次有哪些地方不一样？", "美国经济怎么样？", q.ECON + "这次不同"),
        ("下次重点看什么？", "美国经济和美联储政策怎么样？", q.US + "下一步"),
        ("只看反例", q.US + "历史", q.US + "反例"),
        ("那美国呢", "中国经济怎么样", q.US),
        ("这次与以前相比有哪些地方不一样？", "美国经济和美联储现在怎么看？", q.US + "这次不同"),
        ("那中国呢", "美联储在做什么？", q.CN),
        ("来源", "美股宏观复盘", "美股宏观复盘来源"),
        ("展开", "美股宏观复盘", "美股宏观复盘明细"),
        ("还有哪些风险？", q.US, q.US + "机会与风险"),
        ("这次哪里不同", "美股宏观复盘", q.US + "这次不同"),
        ("下一步观察什么", "美国经济和我的持仓", None),
        ("历史上呢", None, None),
    ],
)
def test_explain_only_clear_antecedents(text, prior, result):
    assert research_key(text, prior) == result


@pytest.mark.parametrize(
    "bad",
    [
        "美国经济怎么样，我的资金如何安排？",
        "美国经济怎么样，今天买什么",
        "不看美国经济",
        "美联储昨天决定了吗",
        "2022年美国经济怎么走",
        "美国经济和日本经济怎么样",
        "中国央行的货币政策如何，我该调整仓位吗",
        "历史上美联储降息后美股一般怎么样",
        "不要分析美国经济",
        "美国经济和新闻都查一下",
        "美国经济怎么样，帮我推送",
        "美国经济如何，顺便查美债",
        "美国经济怎么样，微软呢",
        "美股机会和风险，查询账户",
        "美联储下次加息概率多少",
        "请列出我买入的美国股票",
        "上周美联储的利率政策",
        "那怎么调整仓位",
    ],
)
def test_safety_scope_and_time(bad):
    assert research_key(bad, "美国经济怎么样") is None


def test_closed_surfaces_and_key_roundtrip():
    for topic in q.TOPICS:
        for suffix in ("", *q.VIEWS):
            assert research_key(topic + suffix) == topic + suffix
    for f in [module.outlook_review, research_lookup]:
        for surface in ("daily", "trading", "notification", "account"):
            with pytest.raises(ValueError):
                f(q.US, surface=surface)


def _official():
    return json.loads(BASE.read_bytes())


def test_clock_and_distinction_between_official_goal_and_cpi(tmp_path):
    r, gaps = releases.publications(tmp_path, NOW)
    assert not gaps
    assert set(r) == set(releases.SPECS)
    timeline = reading.chronology(r)
    assert timeline["决定之后才公布"] == ["居民消费价格（2026-12-10）"]
    assert len(timeline["公布决定前可见"]) == 3
    assert "2%长期目标看个人消费价格" in reading.prices_explanation(r)
    assert "4.00%至4.25%" in reading.policy(r)
    assert "预估" in reading._projection(r["outlook"])
    assert "2026-12-23 21:30" in reading.watch(r, {})[0]
    assert "2027-01-08 21:30" in reading.watch(r, {})[1]
    first, _ = releases.publications(tmp_path, datetime.fromisoformat("2026-12-20T10:50:00+08:00"))
    assert first == {}
    d = datetime.fromisoformat("2026-12-23T21:30:00+08:00")
    c, missing = releases.publications(tmp_path, d)
    assert not ({"spending", "output"} & c.keys()) and len(missing) == 2
    assert "扩张" not in reading.economy(c, {}, {})
    assert "12-23" not in str(reading.watch(c, {}))
    assert "4.25%" in reading.policy(c)
    later, issues = releases.publications(
        tmp_path, datetime.fromisoformat("2027-01-27T09:00:00+08:00")
    )
    assert later == {} and len(issues) == len(releases.SPECS)


@pytest.mark.parametrize(
    "row,attr,wrong",
    [
        ("jobs", "url", "https://www.bls.gov.evil.example/news.release/empsit.nr0.htm"),
        ("prices", "period", "2026-12"),
        ("jobs", "check_at", "2027-01-08T08:30:00"),
        ("policy", "released_at", "2026-12-09T14:00:00-04:00"),
        ("policy", "instructions", "https://www.federalreserve.gov/not-a-note.htm"),
        ("policy", "period", "2026-12-07"),
        (
            "spending",
            "url",
            "https://www.bea.gov/news/2026/personal-income-and-outlays-october-2026?secret=1",
        ),
        ("output", "period", "2026-Q4"),
    ],
)
def test_reject_bad_release(row, attr, wrong):
    z = _official()
    z["entries"][row][attr] = wrong
    with pytest.raises(ValueError):
        releases.validate(z, NOW)


@pytest.mark.parametrize(
    "row,attr,wrong",
    [
        ("policy", "change_bp", -25),
        ("policy", "prior_high", 9),
        ("policy", "low", 4.5),
        ("spending", "core_mom", float("nan")),
        ("jobs", "payroll_k", False),
        ("prices", "core_yoy", float("inf")),
        ("outlook", "year_end_rate", 7.3),
        ("output", "estimate", 5),
    ],
)
def test_bad_units_and_internal_conflicts(row, attr, wrong):
    z = _official()
    z["entries"][row]["values"][attr] = wrong
    with pytest.raises(ValueError):
        releases.validate(z, NOW)


def _synthetic_next_month():
    r = deepcopy(_official()["entries"]["spending"])
    r.update(
        period="2026-11",
        released_at="2026-12-23T08:30:00-05:00",
        check_at="2027-01-01T00:00:00-05:00",
        scheduled=False,
        url=r["url"].replace("october", "november"),
    )
    r["values"].update(core_mom=0.1, real_mom=0.4)
    return {"schema": 1, "reviewed_at": "2026-12-23T22:00:00+08:00", "entries": {"spending": r}}


def test_append_without_rewriting_earlier_facts(tmp_path):
    src = tmp_path / "example.json"
    cache = tmp_path / "private-test-cache"
    item = _synthetic_next_month()
    src.write_text(json.dumps(item))
    now = datetime.fromisoformat("2026-12-23T23:00:00+08:00")
    with pytest.raises(ValueError):
        process("policy", src, cache, now=NOW)
    assert not process("policy", src, cache, now=now)["保存已核对的资料"]
    assert not cache.exists()
    a = process("policy", src, cache, record=True, now=now)
    assert process("policy", src, cache, record=True, now=now) == a
    old, _ = releases.publications(cache, NOW)
    new, gaps = releases.publications(cache, now)
    assert old["spending"]["period"] == "2026-10"
    assert new["spending"]["values"]["real_mom"] == 0.4
    assert "会后" in reading.policy(new)
    assert "output" not in new and len(gaps) == 1
    item["entries"]["spending"]["values"]["real_mom"] = 0.7
    src.write_text(json.dumps(item))
    with pytest.raises(ValueError):
        process("policy", src, cache, record=True, now=now)
    (file,) = list(cache.rglob("official-*.json"))
    file.write_text('{"changed":true}')
    assert not releases.publications(cache, now)[0]


def test_published_local_change_invalidates_old_spending(monkeypatch, tmp_path):
    monkeypatch.setattr(
        releases, "_publication", lambda *a: (NOW.date(), {"period": "2026-11"}, {}, None)
    )
    r, gaps = releases.publications(tmp_path, NOW)
    assert "spending" not in r and len(gaps) == 1
    assert "扩张" not in reading.economy(r, {}, {})


def test_on_conflict_do_not_infer_easing_or_tightening(monkeypatch, tmp_path):
    def wrong(cache, now, end, source):
        return {"day": "2026-12-17", "iorb": 3.9}

    monkeypatch.setattr(inputs, "_funding", wrong)
    r, _ = releases.publications(tmp_path, NOW)
    observed, missing = inputs.context(tmp_path, NOW, {"index": {"day": "2026-12-18"}}, r)
    assert "overnight" not in observed and "policy" not in r and "outlook" not in r
    assert "不一致" in str(missing)
    assert "4.25%" not in reading.policy(r)


def test_futures_are_month_average_and_no_stale_contract(tmp_path):
    cache = tmp_path / "cache"
    path = tmp_path / "weekly-public-events/public/weekly.json"
    path.parent.mkdir(parents=True)
    x = {
        "contract": "ZQF27",
        "price": 95.83,
        "implied_month_avg_effr_pct": 4.17,
        "quoted_at_shanghai": "2026-12-19T05:59:57+08:00",
        "source_url": "https://finance.yahoo.com/quote/ZQF27.CBT",
    }
    data = {"fed_pricing": {"meeting_date": "2027-01-27", "cbot_fed_funds_futures": x}}
    path.write_text(json.dumps(data))
    fed = _official()["entries"]["policy"]
    entry = inputs._futures(cache, NOW, fed)
    assert "全月" in reading.transmission({"futures": entry}, {})["市场预期"]
    for wrong in [
        {"price": 96},
        {"quoted_at_shanghai": "2026-12-12T05:59:57+08:00"},
        {"contract": "ZQH27"},
    ]:
        x0 = deepcopy(x)
        x.update(wrong)
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            inputs._futures(cache, NOW, fed)
        x.update(x0)


def test_study_clustering_and_explicit_counterexample():
    s = cases.read_study("2026-12-20")
    assert s and not cases.read_study("2026-12-19")
    g = s["groups"]["hike_matched"]
    a = g["cases"]
    assert len(a) == 7 and len({r["group"] for r in a}) == 2
    assert sum(r["rate"] > 0 and r["ret"] > 0 for r in a) == g["both"] == 3
    assert g["late"]["n"] == 0 and g["limits"]["first"]["equity_up"] == 1
    assert all(r["day"] < r["start"] < r["close"] < "2024-01-01" for r in a)
    c = cases.counterexamples(s, current=True, economic=True)
    assert "2006-03-28" in str(c) and "7.70%" in str(c)
    assert "2.89%" in cases.distinction(s) and "2.67%" in cases.distinction(s)
    r = _official()["entries"]
    assert cases.same_decision(s, r)
    r["policy"]["period"] = "2027-01-28"
    assert not cases.same_decision(s, r)
    assert "同幅加息且景气相近" not in cases.history(s, economic=False, current=False)
    assert "2006-03-28" not in str(cases.counterexamples(s, current=False, economic=False))
    assert "同样按加息" not in str(module._us(q.US, "这次不同", {}, r, {}, s))


def test_distinguish_receipts_before_decision_and_after(tmp_path):
    r, _ = releases.publications(tmp_path, NOW)
    r["policy"]["values"].update(change_bp=-25, low=3.5, high=3.75, reserves=3.65)
    assert "降息" in reading.policy(r)
    assert "加息" not in reading.policy(r)
    r["output"]["values"].update(real_growth=-2, private_sales=-1)
    assert "收缩" in reading.economy(r, {"weekly": {"value": 2}}, {})
    assert not reading.implication({}, {}, {})


def test_newer_monthly_only_cannot_replace_annual_rate(tmp_path, monkeypatch):
    later = datetime.fromisoformat("2026-12-25T10:00:00+08:00")
    doc = {"period": "2026-11", "previous_period": "2026-10"}
    fields = {
        k: dict(basis="较上月，采用同一版表的一位小数", unit="%", value=0.1)
        for k in ("扣除物价后的个人消费", "个人消费价格", "扣除食品和能源的个人消费价格")
    }
    original = _synthetic_next_month()["entries"]["spending"]
    pub = datetime.fromisoformat(original["released_at"])
    monkeypatch.setattr(
        releases, "_publication", lambda *a: (pub.date(), doc, fields, original["url"])
    )
    assert not releases.latest_monthly_change(tmp_path, pub)
    changed = releases.latest_monthly_change(tmp_path, later)
    assert "年涨幅仍待核对" in changed["text"]
    assert "3.8%" not in changed["text"]
    assert "spending" not in releases.publications(tmp_path, later)[0]
    doc["period"] = "2026-10"
    assert not releases.latest_monthly_change(tmp_path, later)


def test_failed_download_requires_exact_end_and_all_observations(tmp_path):
    import pandas as pd

    from lei_signal.market_context.review_backdrop import _inflation

    c = tmp_path / "macro_context"
    c.mkdir()
    dates = pd.bdate_range(end="2026-12-18", periods=21)
    quotes = pd.Series([2.16] * 20 + [2.14], index=dates)
    quotes.to_frame("T10YIE").to_parquet(c / "fred_T10YIE.parquet")
    quotes.to_frame("t10yie").to_parquet(c / "us_macro_history_daily.parquet")

    def receipt(values, errors):
        (c / "fred_daily.json").write_text(
            json.dumps(
                {
                    "feed": "fred_daily",
                    "source_url": "https://fred.stlouisfed.org/graph/fredgraph.csv",
                    "status": "ok",
                    "fetched_at": "2026-12-20T03:34:00+00:00",
                    "series": values,
                    "errors": errors,
                }
            )
        )

    error = {"T10YIE": "download failed"}
    receipt({}, error)
    info = _inflation(tmp_path, NOW, "2026-12-18")
    assert info["as_of"] == "2026-12-18" and "同一来源" in info["reuse"] and "2.14%" in info["text"]
    with pytest.raises(ValueError):
        _inflation(tmp_path, NOW, "2026-12-21")
    receipt({}, {})
    with pytest.raises(ValueError):
        _inflation(tmp_path, NOW, "2026-12-18")
    value = {
        "unit": "Percent",
        "latest_date": "2026-12-18",
        "latest_value": 3.1,
        "change_20d": -0.02,
    }
    receipt({"T10YIE": value}, error)
    with pytest.raises(ValueError):
        _inflation(tmp_path, NOW, "2026-12-18")
    value["latest_value"] = 2.14
    receipt({"T10YIE": value}, {})
    assert "reuse" not in _inflation(tmp_path, NOW, "2026-12-18")
    receipt({}, error)
    for value in [1.1, None, pd.NA]:
        broken = quotes.astype("Float64") if value is pd.NA else quotes.copy()
        broken.iloc[4] = value
        broken.to_frame("t10yie").to_parquet(c / "us_macro_history_daily.parquet")
        with pytest.raises(ValueError):
            _inflation(tmp_path, NOW, "2026-12-18")


@pytest.mark.parametrize(
    "prompt,key",
    [
        ("从宏观指标来看，目前市场的机会和风险是什么？", q.BOTH),
        ("通过观察宏观指标，对现在的市场和机会、风险有一个较明确的认识。", q.BOTH),
        ("A股和美股现在分别有哪些机会和风险？", q.BOTH),
        ("美国经济怎么样，历史上出现这种情况的时候怎么样？", q.ECON),
        ("美国经济怎么样，历史上类似的时候股市表现怎样？", q.US),
        ("现在美股是反弹还是反转？", q.MARKET),
        ("A股是反转还是反弹？", q.ASHARES),
        ("美国股市情绪怎么样", "美股大盘复盘"),
        ("美国股市情绪和基金买卖怎么做", None),
        ("从宏观指标看，现在买股有哪些风险", None),
        ("从宏观指标分析日本市场的机会和风险", None),
        ("宏观政策风险如何", None),
        ("从宏观指标来看，不要谈美国市场的机会和风险", None),
        ("美国经济怎么样，顺便看我的账户历史盈亏", None),
    ],
)
def test_ask_for_the_macro_reading_with_both_market_and_history(prompt, key):
    assert research_key(prompt) == key


def test_inherit_complete_two_part_question():
    prior = "美国经济怎么样，历史上类似的时候股市表现怎样？"
    assert research_key("这种情况跟过去比有什么不一样？", prior) == q.US + "这次不同"
    assert research_key("什么情况会改变你的判断？", prior) == q.US + "下一步"
    assert research_key("这些判断什么时候会失效？", prior) == q.US + "下一步"
    assert research_key("这些判断什么时候会失效？", prior + "还要分析持仓") is None


def test_weekly_participation_compares_matching_weeks_and_different_universes():
    def prep(n, earlier, rising, declining):
        return {
            "index": {"day": "2026-12-18", "dev": -0.02, "return20": -0.01},
            "week_pct": 0.02,
            "breadth": {
                "50": {"above": 8, "total": 40, "value": 20},
                "week": {
                    "dates": ["2026-12-04", "2026-12-11", "2026-12-18"],
                    "common": n,
                    "current": {"up": rising, "down": declining},
                    "previous": {"up": earlier},
                },
            },
        }

    cn, us = prep(10, 6, 3, 7), prep(20, 4, 14, 6)
    book = {"cn": cn, "us": us}
    china = reading.market(cn, "cn")
    assert "3只上涨，7只下跌" in china and "反弹" not in china
    assert "反弹" in reading.market(us, "us")
    line = reading.together(book)
    assert "6家变为3家" in line and "4家变为14家" in line and "200日" in line
    us["index"]["day"] = "2026-12-21"
    assert "200日" not in reading.together(book)
    us["breadth"]["week"]["dates"][1] = "2026-12-10"
    assert reading.together(book) == ""
    assert reading.together({"cn": cn}) == ""
