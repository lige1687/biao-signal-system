"""Historical comparisons and dated public statements must be separable."""

from __future__ import annotations

import json
import shutil
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from lei_signal.market_context import china_questions as q
from lei_signal.market_context import china_release as store
from lei_signal.market_context import china_review as cn
from lei_signal.market_context import cycle_archive
from lei_signal.market_context import path_readings as live
from lei_signal.market_context import path_review as path
from lei_signal.market_context.observation_sessions import MarketClock
from lei_signal.market_context.review_queries import research_key

NOW = datetime.fromisoformat("2026-12-21T08:30:00+08:00")
ASK = "指标打架时要担心大跌吗"


@pytest.mark.parametrize(
    "s",
    [
        ASK,
        "大盘分歧会不会有下跌风险",
        "分歧时会不会大跌",
        "信号冲突意味着更容易下跌吗",
        "三项信号冲突会加大下跌风险吗",
        "指标打架要警惕大跌吗",
        "指标相反的时候大盘会跌吗",
    ],
)
def test_market_only_uses_specific_path_question(s):
    assert research_key(s) == q.PATH


@pytest.mark.parametrize(
    "s",
    [
        "暂停判断能少犯多少错",
        "先不做判断会少犯多少错",
        "指标冲突时暂停判断会错过多少上涨",
        "暂缓判断会漏掉多少上涨",
    ],
)
def test_opportunity_cost(s):
    assert research_key(s) == q.PATH + "·追问准确率"


@pytest.mark.parametrize(
    "s",
    [
        "我的账户分歧要担心大跌吗",
        "指标打架时该不该卖基金",
        "昨天指标打架时会不会大跌",
        "指标打架时要担心大跌吗，推送给我",
        "上周指标打架怎么判断下跌",
        "指标冲突会加大下跌风险吗，提醒我",
        "指标分歧还要不要买入",
        "我持有两只基金要担心大跌吗",
        "我持仓的大盘分歧风险",
        "指标打架时要担心大跌吗，帮我下单",
        "2026年12月指标打架要担心大跌吗",
    ],
)
def test_personal_and_unrelated_work_not_routed(s):
    assert research_key(s) is None


def test_follow_through_and_boundaries():
    for prompt, view in [
        ("那会错过多少上涨", "准确率"),
        ("只看反例", "反例"),
        ("这次有什么不同", "这次不同"),
        ("下一步看什么", "下一步"),
        ("展开", "详细"),
        ("来源", "来源"),
        ("数据更新到哪天", "更新"),
    ]:
        assert research_key(prompt, ASK) == q.PATH + "·追问" + view
    assert research_key("那会错过多少上涨", "我持有的几只基金呢") is None
    assert research_key("行业和大盘打架时谁更准") == q.CROSS + "·追问准确率"
    assert research_key("指标打架时听谁") == q.QUALITY + "·追问分歧"
    assert research_key("三项一致才动为什么收益高", ASK) == q.QUALITY + "·追问收益"
    with pytest.raises(ValueError):
        cn.review(q.PATH, now=NOW, surface="trade")


def test_no_hidden_counts_or_lookahead(tmp_path):
    z = cn.review(q.PATH + "·追问准确率", cache=tmp_path, now=NOW)
    assert z["status"] == "available" and "按本月资料回看" not in z
    assert "少说错15次" in z["沪深300"]["暂停的代价"]
    assert "少说对13次" in z["沪深300"]["暂停的代价"]
    assert "少说对15次" in z["标普500"]["暂停的代价"]
    assert "19次中对9次" in z["沪深300"]["到期方向"]
    assert "45个月" in z["标普500"]["到期方向"]
    assert "46次" in z["月份为何不同"] and "2021年11月" in z["月份为何不同"]
    v = cn.review(q.PATH + "·追问反例", cache=tmp_path, now=NOW)
    assert "9.94%" in str(v["沪深300"]) and "-8.27%" in str(v["标普500"])
    assert "-12.21%" in str(v["标普500"])
    y = cn.review(q.PATH, cache=tmp_path, now=NOW)
    assert y["status"] == "partial" and "收盘日" not in y and "历史范围" in y
    y = cn.review(q.PATH + "·追问准确率", cache=tmp_path, now=NOW.replace(day=20))
    assert y["status"] == "partial" and "沪深300" not in y and "判断" not in y


def test_missing_and_tampered_evidence(tmp_path):
    for n in (path.BOOK, path.REPORT, "docs/experiments/registry.json"):
        p = tmp_path / n
        p.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(path.ROOT / n, p)
    for n in (path.BOOK, path.REPORT, "docs/experiments/registry.json"):
        p = tmp_path / n
        first = p.read_bytes()
        assert path.study("2026-12-21", tmp_path)
        if "registry" in n:
            x = json.loads(first)
            x["entries"][path.REPORT]["execution_status"] = "paused"
            p.write_text(json.dumps(x))
        else:
            p.write_bytes(first + b" ")
        assert path.study("2026-12-21", tmp_path) is None
        p.write_bytes(first)


def _fake_index(tmp_path, market, now=NOW):
    clock = MarketClock(market, now)
    d = pd.to_datetime(clock.complete)
    old = pd.bdate_range(end="2025-12-31", periods=120)
    x = pd.DataFrame({"close": 100.0}, index=old.append(d))
    if d[-1] >= pd.Timestamp("2026-12-04"):
        x.loc["2026-12-03", "close"] = 95
        x.loc["2026-12-04", "close"] = 105
    f = tmp_path / ("000300.SS.bars.parquet" if market == "CN" else "^GSPC.bars.parquet")
    x.to_parquet(f)
    return f, x


def test_first_and_second_close_separate_and_gaps_fail_closed(tmp_path):
    now = NOW.replace(day=1, hour=16)
    _fake_index(tmp_path, "CN", now)
    a, first, sign, end = live._prices(tmp_path, "CN", now)
    assert "尚未" in str(a) and str(first.date()) == end == "2026-12-01" and sign == 0
    p, x = _fake_index(tmp_path, "CN")
    a = live._prices(tmp_path, "CN", NOW)[0]["已走过的行情"]
    assert "2026-12-03最低-5.00%" in a and "2026-12-04最高+5.00%" in a
    assert "曾跌" in a and "曾涨" in a and "累计+0.00%" in a
    x.drop(pd.Timestamp("2026-12-03")).to_parquet(p)
    with pytest.raises(ValueError):
        live._prices(tmp_path, "CN", NOW)
    x.drop(pd.Timestamp("2026-12-18")).to_parquet(p)
    with pytest.raises(ValueError):
        live._prices(tmp_path, "CN", NOW)


def test_economic_release_and_market_reading_independent(tmp_path, monkeypatch):
    for key in ("CN", "US"):
        _fake_index(tmp_path, key)
    book = dict(
        date="2026-12-20",
        markets={
            c: dict(history={"2026-11": ["2026-10", 99, 100], "2026-12": ["2026-11", 110, 100]})
            for c in ("CHN", "USA")
        },
    )
    monkeypatch.setattr(cycle_archive, "read_archive", lambda d: book)
    x, d, missing = live.current(tmp_path, NOW)
    assert d == {"中国": "2026-12-18", "美国": "2026-12-18"}
    assert len(missing) == 2 and all("债券" in w for w in missing)
    for v in ("标普500", "沪深300"):
        assert "暂不判断" in x[v]["三项关系"]
        assert "-1.00点" in x[v]["经济景气"] and "10.00点" not in str(x)
        assert "曾跌" in x[v]["已走过的行情"]
    book["date"] = "2026-12-22"
    x, _, missing = live.current(tmp_path, NOW)
    assert len(missing) == 4 and "经济景气" not in x["沪深300"]


def _credit_data():
    d = pd.bdate_range(start="2026-07-31", end="2026-12-17")
    x = np.linspace(0.0, 1.0, len(d))
    f = pd.DataFrame({"gov": 3.0 + x, "corp": 5.0 + x * 0.9}, index=d)
    return f


def _record(f, now):
    z = cycle_archive._rates(f, now.date())
    return dict(
        date=str(now.date()), markets={"USA": {"rates": z}}, sources={"USA": store.digest(z)}
    )


def test_verified_monthly_response_retains_only_common_dates(tmp_path):
    f = _credit_data()
    book = _record(f, NOW)
    assert not live.retain_pairs(tmp_path, NOW, book, f.tail(2))
    assert live.retain_pairs(tmp_path, NOW, book, f)
    assert not live.retain_pairs(tmp_path, NOW, book, f)
    assert live._us(tmp_path, book, NOW).values.tolist() == f.values.tolist()
    x, msg = live._quotes(tmp_path, "US", pd.Timestamp("2026-12-01"), book, NOW)
    assert x == 1 and "企业未必" not in msg and "未必便宜" in msg
    assert "2026-11-24" in msg and "2026-08-24" in msg
    revised = f.copy()
    revised.loc["2026-11-24", "corp"] += 0.02
    with pytest.raises(ValueError):
        live.retain_pairs(tmp_path, NOW, _record(revised, NOW), revised)
    assert live._us(tmp_path, book, NOW).equals(f)
    wrong = {"date": "2026-12-18", "markets": book["markets"], "sources": book["sources"]}
    with pytest.raises(ValueError):
        live._us(tmp_path, wrong, NOW)
    with pytest.raises(ValueError):
        live._quotes(tmp_path, "US", pd.Timestamp("2027-02-01"), book, NOW)
    with pytest.raises(ValueError):
        live._clean(f.iloc[::-1])
    with pytest.raises(ValueError):
        live._unpack({"pairs": [], "date": "2026-12-13"})


def test_source_and_target_grade_are_not_synonyms():
    assert "三项同向" in live._situation([1, 1, 1])
    assert "低于均价" in live._situation([-1, -1, -1])
    assert "利率差" in live._situation([-1, -1, 1])
    assert "暂不判断" in live._situation([0, -1, -1])


def test_existing_monthly_publication_carries_the_new_us_table(tmp_path, monkeypatch):
    from lei_signal.market_context import china_cycle as release

    f = _credit_data()
    book = _record(f, NOW)
    countries = ("CHN", "USA")
    old = {
        "date": "2026-11-18",
        "markets": {
            key: {"history": {"2026-11": [1, 2, 3]}, "latest": "2026-11"} for key in countries
        },
    }
    monkeypatch.setattr(cycle_archive, "read_archive", lambda p: old)
    saved = []
    requests = []

    def fetch(url, params):
        requests.append(url)
        if url == release.VINTAGE:
            return (
                b"STRUCTURE_ID,EDITION\n"
                b"OECD.SDD.STES:DSD_STES_REVISIONS@DF_STES_REVISIONS(1.0),202612\n"
            )
        assert url == release.REFERENCE
        return b"STRUCTURE_ID\nOECD.SDD.STES:DSD_STES@DF_CLI(1.0)\n"

    def prep(*args, **k):
        for key in countries:
            book["markets"].setdefault(key, {})["history"] = {
                "2026-11": [1, 2, 3],
                "2026-12": [2, 3, 4],
            }
        return book

    monkeypatch.setattr(cycle_archive, "prepare", prep)
    monkeypatch.setattr(cycle_archive, "preserve", lambda obj, dir: saved.append(obj))
    monkeypatch.setattr(
        release, "_credit", lambda *args: ({"USA": f}, {"USA": book["sources"]["USA"]})
    )
    x = release.fresh(tmp_path, NOW, fetch)
    assert x["paired"] and x["period"] == "2026-12" and len(saved) == 1
    assert requests == [release.VINTAGE, release.REFERENCE]
    assert live._us(tmp_path, book, NOW).equals(f)
    monkeypatch.setattr(live, "retain_pairs", lambda *args: (_ for _ in ()).throw(ValueError()))
    assert release.fresh(tmp_path, NOW, fetch)["paired"] is False
    assert len(saved) == 2 and live._us(tmp_path, book, NOW).equals(f)


def test_new_month_never_reports_previous_month_as_current(tmp_path):
    before = NOW.replace(day=1, hour=9)
    _fake_index(tmp_path, "CN", before)
    with pytest.raises(ValueError, match="本月"):
        live._prices(tmp_path, "CN", before)


def test_empty_month_does_not_make_a_false_positive(tmp_path):
    z = cn.review(q.PATH + "·追问详细", cache=tmp_path, now=NOW)
    assert "暂缺或过期" in z and z["status"] == "partial"
    assert "-0.0262" in z["沪深300"]["预测误差"]
    assert "+0.0073" in z["标普500"]["预测误差"]
    assert "预测误差" not in str(z["按本月资料回看"])


def test_changing_data_after_monthly_cutoff_does_not_rewrite_the_comparison(tmp_path):
    f = _credit_data()
    book = _record(f, NOW)
    assert live.retain_pairs(tmp_path, NOW, book, f)
    expected = live._quotes(tmp_path, "US", pd.Timestamp("2026-12-01"), book, NOW)
    f.loc["2026-11-25":, "corp"] += 0.5
    new = _record(f, NOW)
    other = tmp_path / "independent"
    assert live.retain_pairs(other, NOW, new, f)
    assert live._quotes(other, "US", pd.Timestamp("2026-12-01"), new, NOW) == expected
