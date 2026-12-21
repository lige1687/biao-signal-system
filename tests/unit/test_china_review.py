"""Offline checks for the public release and active-research paths."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from lei_signal.market_context import china_cases as history
from lei_signal.market_context import china_collection as collect
from lei_signal.market_context import china_companies as companies
from lei_signal.market_context import china_display as display
from lei_signal.market_context import china_industry as industry
from lei_signal.market_context import china_macro as macro
from lei_signal.market_context import china_questions as q
from lei_signal.market_context import china_release as pub
from lei_signal.market_context import china_review as cn
from lei_signal.market_context import combined_evidence as rules
from lei_signal.market_context.review_queries import research_key, research_lookup

NOW = datetime.fromisoformat("2026-12-20T12:10:00+08:00")
NEW = datetime.fromisoformat("2026-12-21T09:05:00+08:00")


def _bytes(z):
    return json.dumps(z, ensure_ascii=False).encode()


@pytest.mark.parametrize(
    "question,topic",
    [
        ("中国经济、央行的货币政策，包括A股各个行业的情绪和基本面", q.OVERVIEW),
        ("中国经济和央行货币政策怎么看？对A股有什么机会和风险？", q.CN),
        ("中国人民银行最近降息了吗？", q.POLICY),
        ("中国人民银行LPR最新报价", q.POLICY),
        ("央行最近的货币政策是怎么样的？", q.POLICY),
        ("A股各个行业的情绪和基本面怎么样？", q.SECTORS),
        ("光伏的情绪和基本面怎么样？", q.PREFIX + "光伏设备"),
        ("银行的情绪和基本面怎么样？", q.PREFIX + "银行"),
        ("半导体行业情绪和公司盈利怎么样？", q.PREFIX + "半导体"),
        ("组合判断的准确率是多少？", q.QUALITY + "·追问准确率"),
        ("指标打架时听谁", q.QUALITY + "·追问分歧"),
        ("组合判断能提高交易收益吗？", q.QUALITY + "·追问收益"),
        ("A股行业组合判断准确率", q.SECTOR_QUALITY + "·追问准确率"),
        ("A股行业和大盘走势矛盾怎么办", q.CROSS),
        ("行业和大盘相反时听谁", q.CROSS),
        ("半导体和大盘打架时怎么办", q.PREFIX + "半导体·追问分歧"),
        (
            "以及最好能证明你说的这个收益，交易收益的提高，对吧？用你觉得合适的方式。",
            q.QUALITY + "·追问收益",
        ),
        (
            "那国内这块呢？中国经济、央行的货币政策，包括A股各个行业的情绪和基本面，你也按照美国这套去审查一下，看看还有哪些缺口去补齐。然后这些数据和判断能不能随着新数据公布持续自动更新？",
            q.OVERVIEW,
        ),
        (
            "我们是要验证组合的就是组合判断的一个准确率。当然每个单独的准确率都是，也都可以，好吧？嗯，对，然后矛盾当然是要重点解决的，不能让指标打架。",
            q.QUALITY + "·追问准确率",
        ),
    ],
)
def test_public_question_round_trip(question, topic):
    assert research_key(question) == topic == research_key(topic)


def test_group_name_coverage():
    assert len(industry.GROUPS) == 31
    assert len(industry.GROUP) == sum(len(t.split()) for t in industry.GROUPS.values())
    for name in q.GROUP_NAMES:
        assert research_key("A股" + name + "行业的基本面和情绪怎么样？") == q.PREFIX + name
    for head in [*q.TOPICS, *[q.PREFIX + name for name in q.GROUP_NAMES]]:
        for view in q.VIEWS:
            key = head + "·追问" + view
            assert research_key(key) == key


@pytest.mark.parametrize(
    "question",
    [
        "我的组合收益",
        "我们的组合交易收益怎么样",
        "我们组合收益怎么样",
        "我组合收益",
        "中国经济现在怎么样，还有我的持仓呢",
        "我的行业组合判断准确率",
        "中国经济和央行政策，帮我下单",
        "央行政策下今天买什么",
        "银行业绩，查一下我的资金",
        "银行情绪，删除数据",
        "2025年的银行情绪和基本面",
        "光伏设备的情绪和基本面，给我推送",
        "中国央行降准了吗",
        "A股行业全景·追问",
        "不看央行了",
        "银行的情绪和工商银行业绩",
        "美联储和中国央行政策，昨天的呢",
        "央行政策和美元兑日元怎么看",
        "上个月行业情绪",
        "昨天组合判断收益",
        "看看" * 120 + "我的",
        "央行政策，贷款组合收益率",
        "组合收益",
    ],
)
def test_no_other_intent_or_private_scope(question):
    assert research_key(question, q.OVERVIEW) is None


def test_followup_and_unchanged_subjects():
    assert research_key("那银行呢", q.SECTORS) == q.PREFIX + "银行"
    assert research_key("那美国呢", q.CN) == "美国宏观综合解读"
    assert research_key("只看反例", "银行的情绪和基本面怎么样？") == q.PREFIX + "银行·追问反例"
    assert research_key("历史上出现这种情况一般怎么样？", q.CN) == q.CN + "·追问历史"
    assert research_key("这次哪里不一样", q.CN) == q.CN + "·追问这次不同"
    assert research_key("这些数据和判断能自动更新吗？", q.CN) == q.CN + "·追问更新"
    assert research_key("那证券呢", "我的组合有银行和医药") is None
    assert research_key("半导体复盘") == "中美半导体复盘"
    assert research_key("美联储为什么加息") == "美联储政策解读"
    assert research_key("中国经济现在怎么样") == "中国经济解读"
    for surface in ("trading", "notification", "daily", "account"):
        for fn in (research_lookup, cn.review):
            with pytest.raises(ValueError):
                fn(q.CN, surface=surface)


def test_read_incomplete_has_no_trading_advice(tmp_path):
    for key in [q.POLICY, q.SECTORS, q.OVERVIEW]:
        out = cn.review(key, cache=tmp_path, now=NOW)
        assert out["research_use_only"] and out["status"] == "partial"
        assert out["暂缺或过期"] and "账户" in out["用途"]
        assert not tmp_path.exists() or not list(tmp_path.iterdir())
    with pytest.raises(ValueError):
        cn.review(q.CN, now=NOW.replace(tzinfo=None))


def _lpr(*rows):
    return _bytes(
        {
            "data": {"baseCurveCfgList": ["1Y", "5Y"]},
            "records": [{"showDateCN": day, "1Y": one, "5Y": five} for day, one, five in rows],
        }
    )


BEFORE = ("2026-11-20", 3.0, 3.5)
OLDER = ("2026-10-20", 3.0, 3.5)
AFTER = ("2026-12-21", 2.9, 3.5)


def test_lpr_date_revisions_and_business_sunday():
    early = NEW.replace(hour=8, minute=59)
    assert pub.lpr_due(NOW) == date(2026, 11, 20)
    assert pub.lpr_due(early) == date(2026, 11, 20)
    assert pub.lpr_due(NEW) == date(2026, 12, 21)
    assert pub.quote_current(date(2026, 9, 20), NOW.replace(month=9, day=21))
    for r in [
        _lpr(AFTER, BEFORE),
        _lpr(BEFORE, BEFORE),
        _lpr(BEFORE, ("2026-09-20", 3.0, 3.5)),
        _lpr(("2026-11-20", None, 3.5), OLDER),
        _lpr(("2026-11-20", True, 3.5), OLDER),
    ]:
        with pytest.raises(ValueError):
            pub.quotes(r, early)
    assert pub.quotes(_lpr(BEFORE, OLDER, ("2026-09-20", 3.0, 3.5)), NOW)["date"] == BEFORE[0]


def _url(day):
    return pub.PBC + "125475/" + day.strftime("%Y%m%d") + "08511469362/index.html"


def _op(d, rate=1.25):
    return (
        f"<p>{d.year}年{d.month}月{d.day}日公开市场业务交易公告，投放100亿元隔夜逆回购操作。</p>"
        f"<table><tr><th>期限</th><th>操作利率</th></tr>"
        f"<tr><td>7天</td><td>2.50%</td></tr><tr><td>隔夜</td><td>{rate}%</td></tr></table>"
    ).encode()


def test_daily_repo_only_explicit_overnight():
    data = pub.operation_body(_op(NEW), _url(NEW), NEW)
    assert data["rate"] == 1.25 and data["amount"] == 100
    for payload in [
        _op(NEW).replace("隔夜".encode(), "7天".encode()),
        _op(NEW) + "隔夜逆回购利率为1.3%".encode(),
        _op(NOW),
    ]:
        with pytest.raises(ValueError):
            pub.operation_body(payload, _url(NEW), NEW)
    with pytest.raises(ValueError):
        pub.operation_body(_op(NEW), _url(NEW), NOW)
    with pytest.raises(ValueError):
        pub.operation_body(_op(NEW), "https://example.org/index.html", NEW)
    with pytest.raises(ValueError):
        macro._check_release("operations", data, NEW + timedelta(days=1, hours=2))


def test_policy_summary_keeps_each_publication_date_during_morning(tmp_path):
    friday = NOW.replace(day=18)
    pub.save(tmp_path, "operations", pub.operation_body(_op(friday), _url(friday), friday), NOW)
    pub.save(tmp_path, "rates", pub.quotes(_lpr(BEFORE, OLDER), NOW), NOW)

    def assess(t):
        return macro.policy(macro.read_inputs(tmp_path, t, policy_only=True))

    early = assess(NEW.replace(hour=8))
    assert "只核到2026-12-18" in early["判断"] and "2026-11-20两档贷款报价" in early["判断"]
    wait = assess(NEW)
    assert "贷款报价未核实" in wait["判断"] and "银行贷款报价" not in wait
    pub.save(tmp_path, "rates", pub.quotes(_lpr((AFTER[0], *BEFORE[1:]), BEFORE), NEW), NEW)
    separate = assess(NEW)["判断"]
    assert "只核到2026-12-18，当日利率1.25%" in separate
    assert "2026-12-21两档贷款报价较上次都不变" in separate
    assert "隔夜操作利率较" not in separate
    late = assess(NEW.replace(hour=10))
    assert "央行实际操作" not in late and "央行最新操作未核实" in late["判断"]
    assert "2026-12-21两档贷款报价" in late["判断"]
    today = pub.operation_body(_op(NEW, 1.20), _url(NEW), NEW)
    today["previous"] = {"date": str(friday.date()), "rate": 1.25, "url": _url(friday)}
    pub.save(tmp_path, "operations", today, NEW)
    assert "2026-12-21央行隔夜操作利率较上份已核公告下调0.05个百分点" in assess(NEW)["判断"]


def test_unchanged_operation_is_distinct_from_a_change_to_one_loan_quote(tmp_path):
    pub.save(tmp_path, "operations", pub.operation_body(_op(NEW), _url(NEW), NEW), NEW)
    pub.save(tmp_path, "rates", pub.quotes(_lpr(AFTER, BEFORE), NEW), NEW)
    title = macro.policy(macro.read_inputs(tmp_path, NEW, policy_only=True))["判断"]
    assert "2026-12-21央行隔夜操作利率较2026年11月2日不变" in title
    assert "2026-12-21贷款报价较上次，1年期下调0.10个百分点，5年期以上不变" in title


def test_rolling_public_refresh_and_fail_closed(tmp_path):
    friday = NOW.replace(day=18)
    pub.save(tmp_path, "operations", pub.operation_body(_op(friday), _url(friday), friday), NOW)
    pub.save(tmp_path, "rates", pub.quotes(_lpr(BEFORE, OLDER), NOW), NOW)
    calls = []
    lpr = [_lpr(AFTER, ("2026-11-20", 3.1, 3.5))]

    def get(url, params=None):
        calls.append(url)
        if url == pub.LPR:
            return lpr[-1]
        if url == _url(NEW):
            return _op(NEW, 1.20)
        if url == pub.PBC + "125475/index.html":
            return f'<a href="{_url(NEW)}">公开市场业务交易公告</a>'.encode()
        raise ValueError("fixture is offline")

    r = collect.refresh_china(tmp_path, now=NEW, fetch=get)["sources"]
    assert r["operations"]["ok"] and not r["rates"]["ok"]
    x = macro.read_inputs(tmp_path, NEW, policy_only=True)
    assert "rates" not in x["values"] and "贷款报价未核实" in macro.policy(x)["判断"]
    assert pub.read(tmp_path, "rates", NEW)["value"]["date"] == BEFORE[0]
    lpr.append(_lpr(AFTER, BEFORE, OLDER))
    later = NEW + timedelta(minutes=31)
    assert collect.refresh_china(tmp_path, now=later, fetch=get)["sources"]["rates"]["ok"]
    y = macro.policy(macro.read_inputs(tmp_path, later, policy_only=True))
    assert "下调0.05个百分点" in y["央行实际操作"]
    assert "1年期下调0.10个百分点" in y["银行贷款报价"]
    assert "5年期以上不变" in y["银行贷款报价"]
    collect.refresh_china(tmp_path, now=later + timedelta(minutes=36), fetch=get)
    assert calls.count(pub.LPR) == 2 and calls.count(_url(NEW)) == 1
    assert pub.read(tmp_path, "rates", later)["value"]["date"] == AFTER[0]


def test_tampered_future_and_truncated_records(tmp_path):
    row = pub.quotes(_lpr(BEFORE, OLDER), NOW)
    pub.save(tmp_path, "rates", row, NOW)
    with pytest.raises(ValueError):
        pub.read(tmp_path, "rates", NOW - timedelta(seconds=1))
    with pytest.raises(ValueError):
        pub.save(tmp_path, "rates", {**row, "date": "2026-10-20"}, NOW)
    p = tmp_path / pub.BASE / "rates.json.gz"
    p.write_bytes(p.read_bytes()[:15])
    assert "rates" not in macro.read_inputs(tmp_path, NOW, policy_only=True)["values"]


def _directory(day, data):
    return pub.directory(
        "".join(
            f'<a href="./{day:%Y%m}/t{day:%Y%m%d}_{i}.html">{s}</a>' for i, s in enumerate(data)
        ).encode(),
        day,
    )


def test_release_stock_and_flow_and_future():
    now = NOW.replace(day=15)
    s = _directory(
        now,
        [
            "2026年11月份规模以上工业增加值增长4.6%",
            "2026年11月份社会消费品零售总额增长0.5%",
            "2026年1—11月份全国固定资产投资下降8.9%",
        ],
    )
    body = {
        s["economy"][2]: "11月份，社会消费品零售总额500亿元，同比增长0.5%。",
        s["capital"][2]: "1—11月份，全国固定资产投资（不含农户）800亿元，同比下降8.9%。",
    }
    z = pub.activity(s, lambda url: body[url].encode(), now)
    assert z["retail"] == 0.5 and z["investment"] == -8.9 and z["period"] == "2026-11"
    assert macro._check_release("economy", z, NOW) == z
    with pytest.raises(ValueError):
        macro._check_release("economy", z, NOW.replace(day=14))
    with pytest.raises(ValueError):
        macro._check_release("economy", z, NEW.replace(year=2027, month=1, day=24))
    body[s["economy"][2]] = "1—11月份，社会消费品零售总额500亿元，同比增长5.8%。"
    with pytest.raises(ValueError):
        pub.activity(s, lambda url: body[url].encode(), now)
    prices = _directory(
        now, ["2026年11月份居民消费价格同比上涨0.6%", "2026年11月份工业生产者出厂价格同比下降0.8%"]
    )
    z = pub.prices(prices, NOW)
    assert z["cpi"] == 0.6 and z["ppi"] == -0.8
    with pytest.raises(ValueError):
        pub._pct("同比上涨5%同比下降1%", "同比")


def test_demand_changes_with_evidence():
    e = dict(
        period="2026-11",
        date="2026-12-15",
        two_months=False,
        industry=4.6,
        retail=0.5,
        investment=-8.9,
    )
    o = dict(month="2026-11", orders=49.4, inventory=48.9)
    v = {"economy": e, "orders": o}
    assert "需求尚未" in macro.demand({"values": v})["判断"]
    o["orders"] = 52
    e["investment"] = 1
    assert "同步改善" in macro.demand({"values": v})["判断"]
    o["month"] = "2026-12"
    assert "等同月" in macro.demand({"values": v})["判断"]
    assert "暂停" in macro.demand({"values": {}})["判断"]


def test_industry_time_period_and_coverage():
    for t, d in [
        (date(2027, 1, 1), "2026-09-30"),
        (date(2027, 4, 30), "2026-09-30"),
        (date(2027, 5, 1), "2027-03-31"),
        (date(2027, 9, 1), "2027-06-30"),
        (date(2027, 11, 1), "2027-09-30"),
    ]:
        assert companies.periods(t)[0] == d
    assert companies.periods(date(2027, 4, 3))[1] == ["2026-12-31", "2027-03-31"]
    d = "2026-09-30"
    row = dict.fromkeys(companies.INFO.split(","), 1)
    row.update(
        NOTICE_DATE="2026-10-10",
        REPORTDATE=d,
        PUBLISHNAME="半导体",
        UPDATE_DATE="2026-12-13",
        QUOTE_TIME=int(NOW.replace(day=18, hour=14).timestamp()),
        CLOSE_PRICE=10.0,
        CHANGE_5D=5.0,
        CHANGE_RATE_QUOTES=3.0,
    )
    val = companies._project(row, d, NOW)
    assert val[11:] == [None] * 5
    row.update(QUOTE_TIME=int(NOW.replace(day=18, hour=15).timestamp()))
    assert companies._project(row, d, NOW)[11:] == ["2026-12-18", 10.0, 5.0, None, 3.0]
    assert companies._project({**row, "NOTICE_DATE": "2026-12-21"}, d, NOW) is None
    with pytest.raises(ValueError):
        companies._project(row, "2026-06-30", NOW)


def _sector(n=12):
    return pd.DataFrame(
        dict(
            group="电子",
            activity="半导体",
            sales=1.0,
            profit=1.0,
            cash=2.0,
            net=2.0,
            margin=20.0,
            roe=4.0,
            five=3.0,
            twenty=np.nan,
            unstable=False,
        ),
        index=range(n),
    )


def test_no_manufactured_confidence_on_different_firms():
    f = _sector()
    f.loc[:3, "sales"] = -3.0
    f.loc[4:7, "profit"] = -2.0
    f.loc[8:11, "five"] = -1.0
    f.loc[0, "net"] = -1
    s = industry.describe(f, {}, "电子")
    assert s["price"] == s["sales"] == s["profit"] == 8
    assert s["all_three"] == 0 and s["net_positive"] == 7 and s["cash_supported"] == 4
    assert "三项同时满足的未过半" in display.tension(s)
    f.loc[:3, "unstable"] = True
    z = industry.describe(f, {}, "电子")
    assert z["fragile"] and "先不判断" in display.tension(z)
    f.loc[:5, "five"] = np.nan
    z = industry.describe(f, {}, "电子")
    assert z["median"] is None and z["matched"] == 6 and z["n"] == 12
    assert "情绪判断" in display.tension(z)


def test_bank_uses_different_financial_analysis_and_no_price_fill():
    f = _sector().assign(group="银行", activity="银行")
    f.loc[:8, "five"] = -1.0
    b = industry.describe(f, {}, "银行")
    assert "现金" in display.details(b)["现金核对"] and "坏账" in display.focus("银行")
    assert "cash_facts" not in b and not b["nonfinancial"]
    assert "低估" in display.tension(b)
    f["five"] = np.nan
    b = industry.describe(f, {}, "银行")
    assert "未合并价格" in display.terse(b)
    assert "股价" not in display.details(b)
    assert "没有" in display.tension(industry.describe(f, {}, "通信"))


def test_quoted_closes_from_other_batch_cannot_leak_into_today(tmp_path):
    days = pd.bdate_range(end="2026-12-18", periods=21).strftime("%Y-%m-%d").tolist()
    calendar = [{"date": d} for d in days]
    row = {"date": days[-1], "sample_counts": {"universe_count": 3501}}
    seq = [(day, float(i + 1)) for i, day in enumerate(days)]
    series = {f"sh{600000 + n}": seq for n in range(3501)}
    companies.retain_closes(tmp_path, row, series, calendar[:-1], NOW)
    c = industry._closes(tmp_path, row, days, NOW)
    assert list(c.iloc[0]) == [1.0, 16.0, 20.0, 21.0]
    with pytest.raises(ValueError):
        industry._closes(tmp_path, {**row, "change": 1}, days, NOW)
    with pytest.raises(ValueError):
        industry._closes(tmp_path, row, days[1:], NOW)


def test_separate_signs_ties_missing_only_eligible_denominators():
    assert rules.decide(1, -1, -1)["majority"] == -1
    assert rules.decide(1, -1, -1)["agree"] == 0
    assert rules.decide(1, 1, None)["majority"] == 0
    assert rules.decide(1, 1, 0)["majority"] == 1
    assert rules.decide(1, -1, 0)["majority"] == 0
    rows = [
        dict(asof="2021-09-01", **rules.decide(1, -1, -1), result=-1),
        dict(asof="2021-09-01", **rules.decide(1, -1, -1), result=1),
        dict(asof="2021-10-01", **rules.decide(1, 1, None), result=1),
        dict(asof="2021-10-01", **rules.decide(0, 1, 1), result=1),
        dict(asof="2021-11-01", **rules.decide(1, 1, 1), result=0),
        dict(asof="2021-12-01", **rules.decide(1, 1, 1)),
    ]
    z = rules.score(rows, "majority")
    u = rules.paired(rows)
    assert (z["n"], z["hit"], z["flat"], z["unknown"]) == (3, 2, 1, 1)
    assert (u["right"], u["base"], u["months"], u["n"], u["fixed"], u["spoiled"]) == (
        1,
        1,
        1,
        2,
        1,
        1,
    )


def test_monthly_decisions_and_bond_publication_lag():
    d = pd.bdate_range("2020-01-01", "2021-07-06")
    raw = pd.Series(np.arange(len(d)) + 2.0, index=d)
    costs = pd.Series(0.5, index=d)
    costs.loc["2021-06-01":] = 10.0
    dates = pd.period_range("2019-12", "2021-06", freq="M")
    archive = {str(p): [str(p - 1), 96.0, 97.0] for p in dates}
    a = rules.macro_rows(d, raw, archive, costs)[-1]
    assert (a["asof"], a["start"], a["end"]) == ("2021-06-01", "2021-06-02", "2021-07-02")
    assert a["edition"] == "2021-05" and a["survey"] == "2021-04" and a["extra"] == 0.0
    assert a["trend"] == 1 and a["cycle"] == -1 and a["majority"] == 0
    assert rules.prior_change(costs.iloc[:-42], pd.Timestamp("2021-07-06")) == {}
    checked = raw.copy()
    checked.loc["2021-06-01"] = 9.0
    assert rules.outcome(raw, a["start"], a["end"]) == rules.outcome(checked, a["start"], a["end"])


def test_reader_cannot_apply_unreviewed_versions(tmp_path):
    z = history.load_study(str(NOW.date()))
    assert z and z["markets"]["CHN"]["main"]["hit"] == 22
    assert z["markets"]["USA"]["main"]["hit"] == 27
    assert len(z["groups"]) == 34 and len(z["industry_funds"]) == 10
    assert history.load_study("2026-12-19") is None
    for label in ("docs/research/cn-market-evidence.v1.json", history.REPORT):
        p = tmp_path / label
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((history.ROOT / label).read_bytes())
    assert history.load_study("2026-12-20", tmp_path) == z
    (tmp_path / history.REPORT).write_bytes(b"unverified")
    assert history.load_study("2026-12-20", tmp_path) is None
    for key in (q.QUALITY, q.SECTOR_QUALITY):
        for view in ("准确率", "收益", "反例", "分歧", "详细"):
            data = cn.review(key + "·追问" + view, cache=tmp_path, now=NOW)
            assert data["status"] == "available" and data["research_use_only"]
            assert data["判断"] and "边界" in data
    out = cn.review(q.QUALITY + "·追问准确率", cache=tmp_path, now=NOW)
    assert "47次中猜对22次" in out["沪深300"]["组合"]
    assert "改对3次、改错5次" in out["标普500"]["意见不同时"]
    sector = cn.review(q.SECTOR_QUALITY, cache=tmp_path, now=NOW)
    assert "707次中猜对319次" in sector["按二十日上涨家数"]["组合"]
    assert "改对135次、改错136次" in sector["改用五日上涨家数"]["意见不同时"]


def test_economy_year_end_and_combined_months():
    january = NOW.replace(year=2027, month=1, day=18)
    rows = _directory(
        january,
        [
            "2026年12月份规模以上工业增加值增长3.2%",
            "2026年社会消费品零售总额增长8.8%",
            "2026年全国固定资产投资（不含农户）下降2.0%",
        ],
    )
    pages = {
        rows["capital"][2]: "2026年，全国固定资产投资（不含农户）800亿元，比上年下降2.0%。",
        rows["economy"][
            2
        ]: "2026年，社会消费品零售总额同比增长8.8%。12月份，社会消费品零售总额同比增长2.1%。",
    }
    data = pub.activity(rows, lambda url: pages[url].encode(), january)
    assert data["retail"] == 2.1 and data["investment"] == -2.0 and data["period"] == "2026-12"
    march = january.replace(month=3, day=17)
    rows = _directory(
        march,
        [
            "2027年1—2月份规模以上工业增加值增长3.2%",
            "2027年1—2月份社会消费品零售总额增长1.5%",
            "2027年1—2月份全国固定资产投资（不含农户）增长1.0%",
        ],
    )
    pages = {
        rows["capital"][2]: "1—2月份，全国固定资产投资（不含农户）800亿元，同比增长1.0%。",
        rows["economy"][2]: "1—2月份，社会消费品零售总额同比增长1.5%。",
    }
    data = pub.activity(rows, lambda url: pages[url].encode(), march)
    assert data["two_months"] and data["period"] == "2027-02"
    assert "1至2月" in macro.demand({"values": {"economy": data}})["生产和消费"]


def test_narrow_followup_stays_with_the_topic():
    assert research_key("组合判断准不准", q.SECTORS) == q.SECTOR_QUALITY + "·追问准确率"
    assert research_key("交易收益能提高吗", "半导体的情绪和基本面") == q.PREFIX + "半导体·追问收益"
    assert research_key("组合判断准不准", "我的银行持仓") is None
    assert research_key("中美大盘组合判断准确率", q.SECTORS) == q.QUALITY + "·追问准确率"


def test_daily_public_aggregates_are_immutable_and_do_not_name_stocks(tmp_path):
    from lei_signal.market_context import china_history as history

    original = _sector()
    original.index = [f"sh{600000 + i}" for i in range(len(original))]
    initial = {"report": "2026-09-30", "groups": history._counts(original)}
    assert "sh600000" not in str(initial)
    assert history._keep(tmp_path, "groups", "2026-12-17", lambda: initial, NOW)
    assert not history._keep(tmp_path, "groups", "2026-12-17", lambda: {"arbitrary": True}, NOW)
    f = original.copy()
    f.loc[f.index[:3], "five"] = -1.0
    info = {"dates": ["2026-12-17", "2026-12-18"], "report": "2026-09-30"}

    def compare():
        return history.compare(tmp_path, NOW, info, "电子", f)

    assert "12家变成9家" in compare()
    f = f.rename(index={f.index[0]: "sz000001"})
    assert "范围有变化" in compare()
    assert "12家变成9家" not in compare()
    p = history._name(tmp_path, "groups", "2026-12-17")
    stored = json.loads(p.read_bytes())
    stored["record"]["values"]["groups"]["电子"]["up"] = 3
    p.write_bytes(_bytes(stored))
    with pytest.raises(ValueError):
        compare()


def test_compare_same_dates_excludes_requested_group_and_classification_changes(tmp_path):
    a, b = _sector(), _sector(24)
    b[["group", "activity"]] = ["煤炭", "煤炭"]
    b["five"] = -1.0
    s = pd.concat([a, b], ignore_index=True)
    meta = {
        "dates": [
            "2026-12-11",
            "2026-12-14",
            "2026-12-15",
            "2026-12-16",
            "2026-12-17",
            "2026-12-18",
        ],
        "last_report": "2026-11-18",
        "report": "2026-09-30",
    }
    assert display.same_dates(tmp_path, meta) == ""
    each = industry.describe(s, meta, "电子")
    text = display.relative(each, industry.describe(s, meta))
    assert "其余24家有0.0%" in text and "不能推断" in text
    assert not display.relative(dict(each, fragile=True), industry.describe(s, meta))
    out = display.disagreement(s, meta, "")
    assert len(out["行业和其余市场方向相反"]) == 2
    assert "固定听一方" in display.disagreement(s, meta, "", "收益")["证据范围"]
    assert display.disagreement(s, meta, "", "反例").get("可另查")
    assert display.relative(each, each) == ""
    s.loc[:5, "five"] = 0
    assert len(display.disagreement(s, meta, "")["行业和其余市场方向相反"]) == 1
    assert "没有可确认" in display.disagreement(s, meta, "")["行业和其余市场方向相反"][0]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("行业和大盘打架时谁更准", q.CROSS + "·追问准确率"),
        ("三项一致才动为什么收益高", q.QUALITY + "·追问收益"),
        ("沪深300组合收益主要靠什么", q.QUALITY + "·追问收益"),
        ("只有三项一致才动是什么收益", q.QUALITY + "·追问收益"),
        ("景气和新订单都弱时，后来怎么样？", q.CN + "·追问分歧"),
        ("中国景气与新订单的历史", q.CN + "·追问历史"),
        ("景气和新订单都弱时我该不该卖基金", None),
        ("我们组合收益主要靠什么", None),
    ],
)
def test_aggregation_question_has_a_concrete_public_object(text, expected):
    assert research_key(text) == expected


def test_joint_judgments_have_fixed_denominators_and_distinct_outcomes(tmp_path):
    answer = cn.review(q.CROSS + "·追问准确率", cache=tmp_path, now=NOW)
    assert answer["status"] == "available"
    assert "438次分歧" in answer["大盘与行业相反"]
    assert "229次" in answer["大盘与行业相反"] and "209次" in answer["大盘与行业相反"]
    assert "86次" in answer["原来较早的11个月"] and "90次" in answer["原来较早的11个月"]
    assert "255次" in answer["上涨家数从二十日改看五日"]
    assert "269次" in answer["两边一致"] and "90次" in answer["两边一致"]
    assert "房地产" in answer["听行业判断错的例子"]
    assert "不能宣称多赚" in answer["交易限制"]
    assert research_key("组合判断准不准", "大盘和行业相反时听谁") == q.CROSS + "·追问准确率"
    assert "未核" not in str(answer)
    assert "历史资料待核" in str(cn.conflicts.sectors(None))
    stale = cn.review(q.CROSS + "·追问准确率", cache=tmp_path, now=NOW - timedelta(days=1))
    assert stale["status"] == "partial" and "229次" not in str(stale)


def test_missed_rallies_and_a_single_success_have_dates(tmp_path):
    r = cn.review(q.QUALITY + "·追问收益", cache=tmp_path, now=NOW)["交易比较"]
    assert "未核完" not in r
    note = r["一致才动为何显得好"]
    assert "2021-12-02" in note and "2023-05-05" in note
    assert "2.64%" in note and "-16.24%" in note
    a, b, c = r["多数意见转为现金的各段"]
    assert "8.04%" in a and "11.74%" in b and "-15.24%" in c
    assert "费用" in r["口径"]


def test_orders_only_match_a_contemporaneous_release():
    z = history.load_study("2026-12-20")
    c = {"观察月": "2026-11", "三个月变化（点）": -1.22}
    o = {"month": "2026-11", "orders": 49.4}
    x = cn.conflicts.context(z, o, c)
    assert "13次" in x["相同方向的旧月份"] and "6次收涨" in x["相同方向的旧月份"]
    assert "9.94%" in x["两个结果"] and "-8.65%" in x["两个结果"]
    assert "39个月" in x["为什么不能套到今天"]
    for d in (dict(o, month="2026-10"), dict(o, orders=50), None):
        assert "相同方向的旧月份" not in cn.conflicts.context(z, d, c)
    assert "方向相反" in cn.conflicts.context(z, dict(o, orders=51), c)["当前两项"]
    assert "6次" in cn.conflicts.context(z, dict(o, orders=51), c)["相同方向的旧月份"]


def test_same_close_new_listing_requires_a_provably_identical_prior_roster():
    old = {"sh600000": "1999-11-10", "sz000001": "1991-04-03"}
    last = "2026-12-18"
    book = dict(
        rows={"sh600000": []}, roster_day=last, roster_n=len(old), roster_sha=pub.digest(old)
    )
    assert companies.report_roster(book, old, last) == old
    added = {**old, "bj920097": last}
    assert companies.report_roster(book, added, last) == old
    assert companies.report_roster(book, {**added, "bj920098": last}, last) == old
    assert added["bj920097"] == last
    assert book["roster_sha"] == pub.digest(old)
    for case, names, stamp in [
        (book, added, "2026-12-21"),
        (book, {**added, "bj920097": "2026-12-17"}, last),
        (book, {**added, "sz000001": "1991-04-04"}, last),
        (book, {"sh600000": old["sh600000"], "bj920097": last}, last),
        (book, {"sh600000": old["sh600000"]}, last),
        ({**book, "rows": {"bj920097": []}}, added, last),
        ({**book, "roster_sha": "0" * 64}, added, last),
    ]:
        with pytest.raises(ValueError):
            companies.report_roster(case, names, stamp)


def test_unchanged_close_revised_counts_are_labeled_and_never_republished(tmp_path):
    h = cn.archive
    frame = _sector().rename(index=lambda i: f"sh6000{i:02}")
    stamp = "2026-12-18"
    meta = {"dates": [stamp], "report": "2026-09-30", "price_source": "逐只收盘"}
    old = {"report": meta["report"], "source": "旧的涨跌幅", "groups": h._counts(frame)}
    assert h._keep(tmp_path, "groups", stamp, lambda: old, NOW)
    p = h._name(tmp_path, "groups", stamp)
    first = p.read_bytes()
    assert h.same_close(tmp_path, NOW, meta, "", frame) == ""
    frame.loc["sh600000", "five"] = 0
    x = h.same_close(tmp_path, NEW, meta, "电子", frame)
    assert "12家中12家" in x and "12家中11家" in x
    assert "不能当作新一天" in x and "逐只收盘" in x
    frame.loc["sh600001", "five"] = np.nan
    assert "可比公司有变化" in h.same_close(tmp_path, NEW, meta, "", frame)
    assert not h._keep(tmp_path, "groups", stamp, lambda: {}, NEW)
    assert p.read_bytes() == first


def test_same_day_ipo_does_not_force_an_intraday_report_download(tmp_path, monkeypatch):
    close = "2026-12-18"
    names = {"sh600000": "1999-11-10", "sz000001": "1991-04-03", "sh600519": "2001-08-27"}
    names.update({f"sh6000{i:02}": "2000-03-01" for i in range(1, 18)})
    book = dict(
        rows={k: [None] * 11 + [close, 1, 0] for k in names},
        roster_day=close,
        roster_n=len(names),
        roster_sha=pub.digest(names),
        paired=len(names),
        date="2026-09-30",
    )
    monkeypatch.setattr(collect, "roster", lambda *_: (close, {**names, "bj920097": close}))
    monkeypatch.setattr(companies, "roster", collect.roster)
    prior = dict(checked=NOW.isoformat(), ok=False, last=book["date"], reason="ValueError")
    pub.save(tmp_path, "health", {"date": "2026-12-20", "items": {"industry": prior}}, NOW)
    pub.save(tmp_path, "industry", book, NOW)
    attempted = []

    def offline(url, params=None):
        attempted.append(url)
        raise ValueError("offline")

    r = collect.refresh_china(tmp_path, now=NEW.replace(hour=11), fetch=offline)
    assert pub.FIN not in attempted and r["sources"]["industry"] == prior
    assert pub.read(tmp_path, "industry", NEW)["value"] == book
    r = collect.refresh_china(tmp_path, now=NEW.replace(hour=15, minute=30), fetch=offline)
    assert pub.FIN in attempted and not r["sources"]["industry"]["ok"]
    assert pub.read(tmp_path, "industry", NEW)["value"] == book


def test_morning_placeholder_is_not_a_trading_close(tmp_path):
    days = industry.MarketClock("CN", NEW).complete[-21:]
    path = tmp_path / "a_share_ma_breadth_history.json"
    rows = [{"date": day} for day in days]
    path.write_bytes(_bytes([*rows, {"date": "2026-12-21"}]))
    assert industry._calendar(tmp_path, NEW) == (days, rows[-1], True)
    path.write_bytes(_bytes([*rows, {"date": "2026-12-22"}]))
    with pytest.raises(ValueError):
        industry._calendar(tmp_path, NEW)
    path.write_bytes(_bytes([*rows[:-1], {"date": "2026-12-21"}]))
    with pytest.raises(ValueError):
        industry._calendar(tmp_path, NEW)


def test_incomplete_amounts_cannot_hide_a_suspension_on_the_final_day(tmp_path, monkeypatch):
    days = industry.MarketClock("CN", NEW).complete[-10:]
    frame = pd.DataFrame(
        [
            (f"sh{600000 + j}", d, 0 if i == 9 and j == 0 else 100)
            for i, d in enumerate(days)
            for j in range(3510)
            if not (i == 0 and j == 0) and not (i == 9 and j == 1)
        ],
        columns=["code", "date", "amount"],
    )
    monkeypatch.setattr(pd, "read_parquet", lambda *args, **kwargs: frame)
    t = industry._money(tmp_path, days)
    assert not t.at["sh600000", "active"] and np.isnan(t.at["sh600000", "before"])
    assert not t.at["sh600001", "active"]
    assert t.at["sh600002", "active"] and t.at["sh600002", "recent"] == 500


def test_missing_end_and_first_day_additions_in_the_same_session(tmp_path, monkeypatch):
    close = "2026-12-18"
    names = {f"sh{600000 + i}": "2006-10-30" for i in range(20)}
    current = {**names, "bj920097": close}
    now = NEW.replace(hour=11)
    frame = _sector(len(names)).assign(quote=close, close=10.0, day=0.0, five=0.0)
    frame.index = list(names)
    last = "2026-10-31"
    frame[["announced", "updated"]] = last
    book = dict(
        rows={k: [] for k in names},
        roster_day=close,
        roster_n=len(names),
        roster_sha=pub.digest(names),
        paired=len(names),
        date="2026-09-30",
        url=pub.FILINGS + "20260930/yjbb.html",
    )
    pub.save(tmp_path, "industry", book, NOW)
    pub.save(tmp_path, "health", {"items": {"industry": {"ok": False}}}, NOW)
    days = industry.MarketClock("CN", NEW).complete[-21:]
    row = {"sample_counts": {"universe_count": len(current)}}
    monkeypatch.setattr(industry, "roster", lambda *a: (close, current))
    monkeypatch.setattr(industry, "_calendar", lambda *a: (days, row, True))
    monkeypatch.setattr(industry, "_rows", lambda *a: frame.copy())
    monkeypatch.setattr(industry, "_check_five", lambda *a: None)
    money = pd.DataFrame(dict(active=True, before=1, recent=1), index=frame.index)
    money.loc["sh600002", "active"] = False
    monkeypatch.setattr(industry, "_money", lambda *a: money)
    quotes = pd.DataFrame(dict(prior20=1, prior5=1.0, prior=1, last=1.0), index=frame.index)
    quotes.loc["sh600000", "last"] = np.nan
    quotes.loc["sh600001", "prior5"] = np.nan
    monkeypatch.setattr(industry, "_closes", lambda *a: quotes)
    f, info = industry.assemble(tmp_path, now)
    assert info["dates"][-1] == close and info["report"] == "2026-09-30"
    assert "公司报表最新一轮未收齐" in str(info["issues"])
    assert info["first_day_additions"] == 1 and info["missing_start"] == 1
    assert set(f.index[f.five.isna()]) == {"sh600000", "sh600001", "sh600002"}
    assert industry.describe(f, info)["matched"] == 17
    row["sample_counts"]["universe_count"] -= 1
    f, info = industry.assemble(tmp_path, now)
    assert not info.get("dates") and f.five.isna().all()
    row["sample_counts"]["universe_count"] += 1
    monkeypatch.setattr(industry, "_closes", lambda *a: (_ for _ in ()).throw(FileNotFoundError()))
    f, info = industry.assemble(tmp_path, now)
    assert not info.get("dates") and f.five.isna().all()
