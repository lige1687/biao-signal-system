"""No local caches, network calls, live calendars or user records in these examples."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from lei_signal.market_context import review_history as hist
from lei_signal.market_context.industry_observation import _accounts, _quote_rows, participation
from lei_signal.market_context.market_review import market_review
from lei_signal.market_context.review_coincidence import fixed_dates
from lei_signal.market_context.review_evidence import _live_prices, _orders, _survey
from lei_signal.market_context.review_language import history_line
from lei_signal.market_context.review_queries import research_key, research_lookup

NOW = datetime.fromisoformat("2026-12-20T01:00:00+08:00")


@pytest.mark.parametrize(
    "q,expected",
    [
        ("中美大盘复盘", "中美大盘复盘"),
        ("帮我看下最近A股大盘情绪和宏观，历史上类似时怎样？", "A股大盘复盘"),
        ("宏观复盘", "中美宏观复盘"),
        ("美股复盘逐段", "美股大盘复盘逐段"),
        (
            "最近大盘什么情绪，历史上出现这种情况的时候怎么样，宏观情况怎么样，这次更倾向于观察什么？",
            "中美大盘复盘",
        ),
        (
            "中美大盘情绪、宏观环境怎么样，历史相似时怎么样，半导体行业内部和基本面有什么值得观察？",
            "中美大盘复盘",
        ),
        ("中国半导体复盘来源", "A股半导体复盘来源"),
        ("经济周期修订 2008-8", "经济周期修订 2008-08"),
        ("美国宏观复盘明细", "美股宏观复盘明细"),
        ("大盘研究目标", "大盘研究目标"),
    ],
)
def test_canonical_names_are_idempotent(q, expected):
    assert research_key(q) == expected
    assert research_key(expected) == expected


@pytest.mark.parametrize(
    "q",
    [
        "我的账户持仓和大盘复盘",
        "半导体复盘后买入什么",
        "不要看大盘复盘",
        "大盘复盘，不看半导体",
        "上周大盘复盘",
        "截至2024-10-18的大盘复盘",
        "大盘复盘和我买的基金",
        "A股复盘和光伏行业",
        "看美股复盘，顺便查腾讯的盈利",
        "只读昨天的美股复盘",
        "A股复盘和白酒",
        "宏观复盘，帮我推送",
        "大盘复盘、标普500及纳斯达克比较",
        "宏观复盘和新闻",
        "大盘复盘 再查我的账户",
        "这周中美宏观和大盘，哪些指标在打架，哪些互相印证？",
        "经济周期 2022-13",
        "宏观研究目标并保存",
        "半导体基金复盘",
        "这周中美和半导体有哪几件大事值得关注？",
    ],
)
def test_mixed_private_and_unrelated_requests_stay_with_the_planner(q):
    assert research_key(q) is None


def test_scoped_followup_requires_a_valid_antecedent_and_never_reads_an_account():
    assert research_key("逐段看", "A股复盘") == "A股大盘复盘逐段"
    assert research_key("来源", "美股半导体复盘历史") == "美股半导体复盘来源"
    assert research_key("那宏观呢", "半导体复盘") == "中美宏观复盘"
    assert research_key("看历史", "我的账户大盘复盘") is None
    assert not research_key("逐段看")
    assert not research_key("帮我买入", "半导体复盘")
    for surface in ("daily", "agent"):
        for text in ("中美大盘复盘", "经济周期", "大盘研究目标"):
            with pytest.raises(ValueError):
                research_lookup(text, surface=surface)


def test_pressure_is_past_only_and_does_not_fill_missing_sessions():
    ix = pd.bdate_range("2021-01-01", periods=305)
    equity = pd.Series(np.arange(len(ix)) + 150.0, index=ix)
    risk = pd.Series(np.arange(len(ix)) + 4.0, index=ix)
    initial = hist.pressure_features(equity, risk, True)
    assert initial.reference.first_valid_index() == ix[271]
    assert initial.reference.iat[271] == pytest.approx(
        np.median([risk.iloc[i : i + 20].mean() for i in range(252)])
    )
    assert (
        initial.reference.iat[-1]
        == hist.pressure_features(equity, risk.mask(risk.index == ix[-1], 1e6), True).reference.iat[
            -1
        ]
    )
    broken = hist.pressure_features(equity, risk.drop(ix[-3]), True)
    assert pd.isna(broken.stress.iat[-1])
    assert hist.weekly(broken).index.equals(hist.weekly(initial).index)
    assert hist.pressure_features(equity, risk, False).reference.first_valid_index() == ix[252]


def test_missing_release_repeated_month_and_old_revisions_do_not_create_fresh_events():
    days = pd.bdate_range("2019-01-02", "2019-06-30")
    archive = {
        "history": {
            "2019-01": ["2018-12", 99.0, 101.0],
            "2019-02": ["2018-12", 102.0, 100.0],
            "2019-04": ["2019-03", 102.0, 101.0],
        },
        "current": {"2018-12": 104.0},
    }
    res = hist.macro_states(archive, days)
    assert res.dropna().index.tolist() == [pd.Timestamp("2019-02-01"), pd.Timestamp("2019-05-01")]
    assert res.loc["2019-02-01"].to_list() == [-1, -2]
    assert res.loc["2019-04-01"].isna().all()
    archive["history"]["2019-06"] = ["2019-06", 105.0, 106.0]
    with pytest.raises(ValueError):
        hist.macro_states(archive, days)


def test_annual_change_uses_the_same_month_and_a_real_lag_even_when_months_missing():
    d = pd.Series(
        [12.0, 14.0, 15.0], index=pd.PeriodIndex(["2018-12", "2019-11", "2019-12"], freq="M")
    )
    a = hist.annual_move(d)
    assert a.dropna().change.to_list() == [3.0]
    days = pd.bdate_range("2019-12-02", "2020-02-28")
    assert hist.monthly(a, days, 2).dropna().index.tolist() == [pd.Timestamp("2020-02-03")]
    with pytest.raises(ValueError):
        hist.monthly(a, days, 0)


def test_dates_next_close_drawdown_nonoverlap_missing_target_and_seal():
    dates = pd.bdate_range("2008-01-01", "2023-12-29")
    raw = pd.Series(100.0, index=dates)
    target = raw.copy()
    target.iloc[1:3] = [110.0, 120.0]
    target.iloc[3:5] = [104.0, 100.0]
    target.iloc[60:62] = [113.0, 115.0]
    f = pd.DataFrame({"trend": 1.0, "extra": 1.0}, index=dates)
    spec = hist.Comparison("测试市场", "位置相同", "附加项同向", (1.0, 1.0), "")
    result = hist.compare(raw, target, f, spec)
    x = result["examples"]
    assert x[0]["date"] == str(dates[0].date()) and x[0]["start"] == str(dates[1].date())
    assert x[0]["end"] == str(dates[61].date())
    assert x[0]["return"] == pytest.approx((115 / 110 - 1) * 100)
    assert x[0]["drawdown"] == pytest.approx((100 / 120 - 1) * 100)
    assert x[0]["drop10"] == 1
    assert all(left["end"] < right["start"] for left, right in zip(x, x[1:], strict=False))
    assert result["split"]["holdout_days"] == 0 and result["split"]["seam_gap_days"] == 80
    assert all(row["end"] < "2024" for row in x)
    broken = hist.compare(raw, target.drop(dates[45]), f, spec)
    assert broken["discarded_windows"] > 0
    assert broken["examples"][0]["date"] > str(dates[45].date())
    future = pd.concat([target, pd.Series([100.0], index=pd.to_datetime(["2024-01-02"]))])
    with pytest.raises(ValueError):
        hist.compare(raw, future, f, spec)
    with pytest.raises(ValueError):
        hist.compare(future, target, f, spec)


def test_same_dates_counts_cannot_be_read_as_probability():
    d = pd.bdate_range("2011-01-01", "2023-12-29")
    px = pd.Series(np.linspace(100, 150, len(d)), index=d)
    f = pd.DataFrame({"trend": 1.0, "extra": -1.0}, index=d)
    f.iloc[[10, 100], 1] = 1.0
    rep = hist.compare(px, px, f, hist.Comparison("示例", "位置相同", "附加项同向", (1.0, 1.0), ""))
    rep["fixed"] = fixed_dates(rep)
    assert rep["match"]["n"] == 2 and rep["match"]["up_pct"] is None
    assert rep["fixed"]["matched"]["n"] == 0 and rep["fixed"]["shared_count"] == 0
    assert "样本太少" in history_line(rep) and "100%" not in history_line(rep)


def test_parquet_date_filter(tmp_path):
    p = tmp_path / "prices.parquet"
    pd.DataFrame(
        {"close": [1.0, 2.0, 3.0]}, index=pd.to_datetime(["2023-12-28", "2023-12-29", "2024-01-02"])
    ).rename_axis("date").to_parquet(p)
    assert hist.read_history(p, "close").tolist() == [1.0, 2.0]
    with pytest.raises(ValueError):
        hist.read_history(p, "other")


def test_empty_inputs_do_not_become_current_market_recommendations(tmp_path):
    for q in ("半导体复盘", "中美大盘复盘", "中美宏观复盘"):
        result = market_review(q, cache=tmp_path, now=NOW)
        assert result["status"] == "unavailable" and result["暂缺或过期"]
        assert "平均" not in str(result["这次先看"])
        assert result["research_use_only"]
    with pytest.raises(ValueError):
        market_review("美股盘中复盘", cache=tmp_path, now=NOW)


def test_local_timestamps_and_dates_do_not_accept_a_future_fetch(tmp_path):
    p = tmp_path / "macro_context"
    p.mkdir()
    meta = {
        "fetched_at": "2026-12-20T03:00:00+08:00",
        "latest_date": "2026-12-16",
        "metrics": {"bull_pct": 42.0, "neutral_pct": 24.0, "bear_pct": 34.0},
        "source_url": "https://www.aaii.com/a",
    }
    (p / "aaii_recent.json").write_text(json.dumps(meta))
    with pytest.raises(ValueError):
        _survey(tmp_path, NOW)
    meta.update(status="ok", latest_date="2026-11")
    (p / "cn_pmi.json").write_text(json.dumps(meta))
    with pytest.raises(ValueError):
        _orders(tmp_path, NOW)


def test_calendar_gap_is_not_a_complete_month_of_closes(monkeypatch):
    from lei_signal.market_context import review_inputs

    clock = type(
        "Dates",
        (),
        {
            "latest": "2026-12-18",
            "days": ["2026-12-16", "2026-12-17", "2026-12-18"],
            "complete": ["2026-12-16", "2026-12-17", "2026-12-18"],
        },
    )()
    monkeypatch.setattr(
        review_inputs,
        "current_index",
        lambda *args: pd.Series([7.0, 10.0], index=pd.to_datetime(["2026-12-16", "2026-12-18"])),
    )
    with pytest.raises(ValueError):
        _live_prices(Path("."), "cn", clock)


def test_sector_coverage_is_actual_overlap_not_full_holdings():
    s = {"cn_date": "2026-12-18", "quotes": {"A": [3.0, 0], "B": [3.0, 0], "C": [2.0, 0]}}
    w = {
        "dates": ["2026-12-04", "2026-12-11", "2026-12-18"],
        "prices": {"A": [1, 2, 3], "B": [None, 3, 3], "D": [3, 5, 4]},
    }
    r = participation(s, "cn", w)
    assert r["universe"] == 3 and r["common"] == 1 and r["current"]["up"] == 1
    w["prices"]["A"][2] = 2.0
    with pytest.raises(ValueError):
        participation(s, "cn", w)
    s["cn_date"] = "2026-12-19"
    with pytest.raises(ValueError):
        participation(s, "cn", w)


def test_all_company_earnings_must_be_disclosed_and_no_company_is_silently_skipped():
    row = dict(
        SECURITY_CODE="000001",
        SECURITY_NAME_ABBR="公司",
        REPORTDATE="2026-09-30",
        NOTICE_DATE="2026-10-30",
        YSTZ=5,
        SJLTZ=10,
        MGJYXJJE=-1.0,
        BASIC_EPS=1.0,
    )
    pack = {"success": True, "result": {"count": 1, "pages": 1, "data": [row]}}
    names = {"000001": "公司"}
    assert _accounts(pack, names, NOW.date())["profit_growth_cash_negative"] == 1
    with pytest.raises(ValueError):
        _accounts(pack, names, date(2026, 10, 29))
    row["MGJYXJJE"] = float("nan")
    with pytest.raises(ValueError):
        _accounts(pack, names, NOW.date())
    with pytest.raises(ValueError):
        _quote_rows(b"", {"sh600000"}, "2026-12-18")
