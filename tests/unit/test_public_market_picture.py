"""What the current public review may and may not imply."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pandas as pd
import pytest

from lei_signal.copilot import public_market_picture as picture
from lei_signal.market_context import picture_inputs as src

NOW = datetime(2026, 12, 21, 4, 12, tzinfo=UTC)
SAMPLE = "我在内地定投纳斯达克100的场外基金，结合新闻、宏观、历史给我看图解释，现在怎么判断？"


@pytest.mark.parametrize(
    "question",
    [
        SAMPLE,
        "纳指100，最近走势，宏观和新闻放在一起看，给个图文判断",
        "纳斯达克100场外定投，配上新闻和宏观看图",
        "纳斯达克最近能定投吗",
        "纳指最近能继续定投吗",
        "想看ＮＤＸ配合新闻和宏观的折线图",
        "纳指100定投看截图",
    ],
)
def test_market_picture_subject(question):
    assert picture.requested(question)


@pytest.mark.parametrize(
    "question",
    [
        "纳斯达克100场外基金限额、费率，看历史图",
        "纳指100和标普500的宏观历史画图",
        "美股和半导体看图",
        "画个图看当时的纳斯达克100和新闻",
        "纳斯达克综合指数可以定投吗，看宏观折线图",
        "我的持仓和纳指100定投用宏观图说明",
        "纳指100回测定投收益折线图",
        "纳指100不要画图只看新闻",
        "纳指100日线图",
        "纳斯达克100月投能买多少，查申购限额",
        "不用新闻，只看纳指100历史图",
        "纳指100定投，画图看去年",
        "只要报价，纳斯达克100",
        "想到纳斯达克100和512480定投，给图文",
    ],
)
def test_other_reads_not_redirected(question):
    assert not picture.requested(question)


def test_followup_and_required_sources():
    follow = "结合新闻和宏观给我一个折线图"
    assert picture.requested(follow, "纳斯达克最近能定投吗")
    assert not picture.requested(follow, "标普500和纳斯达克定投")
    assert not picture.requested(follow)
    rows = [
        {"id": i, "access": "read"}
        for i in ("news-weekly", "macro-sentiment-context", "product-facts")
    ]
    assert picture.available(rows)
    rows[0]["access"] = "private"
    assert not picture.available(rows)


def test_old_time_and_unknown_subject_do_not_trigger_any_live_lookup(monkeypatch):
    monkeypatch.setattr(src, "closes", lambda *_: pytest.fail("do not read a current close"))
    for request in (
        {"question": SAMPLE, "known_at": "2018-12-24T20:00:00Z"},
        {"question": "半导体买入"},
    ):
        r = picture.collect_picture(request, detail=True)
        assert r["distinct_calls"] == 0 and not r["evidence"] and r["status"] == "partial"
    with pytest.raises(ValueError):
        picture.collect_picture({"question": SAMPLE, "account": True})


def test_calendar_counts_include_ties_but_exclude_left_boundary():
    days = pd.date_range("2023-12-18", "2026-12-18", freq="B")
    q = pd.Series(2.0, index=days)
    q.iloc[0] = -9
    q.iloc[1] = 2.1
    r = src.distribution(q, 3)
    assert r["start"] == "2023-12-19" and r["n"] == len(q) - 1
    assert r["le"] == len(q) - 2 and r["low"] == r["median"] == 2
    with pytest.raises(ValueError):
        src.distribution(q, 10)


@pytest.mark.parametrize("bad", ["stale", "duplicate", "missing", "nan"])
def test_stale_or_discontinuous_series_rejected(bad):
    q = pd.Series(5.0, pd.date_range("2026-01-01", periods=50))
    start, end = q.index[[0, -1]]
    q = {
        "stale": q.iloc[:-1],
        "duplicate": pd.concat([q, q.iloc[-1:]]),
        "missing": q.drop(q.index[1:8]),
        "nan": q.mask(q.index == q.index[3]),
    }[bad]
    with pytest.raises(ValueError):
        src.validate(q, start, end, min_days=30)


def test_conflicting_calculations_and_staggered_dates_survive_summary(tmp_path, monkeypatch):
    days = pd.bdate_range("2016-12-19", "2026-12-18")
    rate = pd.Series(2.0, index=days)
    rate.iloc[-1] = 3.0

    def failed(*args):
        raise ValueError("not a public message")

    monkeypatch.setattr(src, "closes", lambda *_: rate.iloc[-128:] * 10000)
    monkeypatch.setattr(src, "credit_cost", lambda *_: (rate.iloc[:-1], days[-760]))
    monkeypatch.setattr(src, "real_rates", lambda *_: (rate, {"refs": [], "limitations": ["test"]}))
    monkeypatch.setattr(src, "dated_releases", failed)
    frame = pd.DataFrame(
        {
            "net_liq_wdtgal_busd": [6.0, 7.0, 5.0, 6.0, 5.0],
            "net_liq_wtregen_busd": [5.0, 6.0, 7.0, 8.0, 8.0],
        },
        index=pd.date_range("2026-11-18", periods=5, freq="W-WED"),
    )
    monkeypatch.setattr(
        src,
        "money",
        lambda *_: (
            frame,
            {"latest_date": "2026-12-16", "change_4w_wdtgal_busd": -1.0, "change_4w_busd": 3.0},
        ),
    )
    request = {"question": SAMPLE}

    def read(detail):
        actual = picture.collect_picture(request, now=NOW, cache=tmp_path, detail=detail)
        assert actual["status"] == "partial"
        assert "not a public message" not in json.dumps(actual)
        assert any("2026-12-17" in gap["reason"] for gap in actual["open_needs"])
        assert any("公开原件" in gap["reason"] for gap in actual["open_needs"])
        return actual["evidence"][0]["facts"]

    a = read(False)
    assert a["资金估算"]["four_week_change"] == {"周三存款": -10, "全周平均存款": 30}
    assert "方向相反" in a["资金估算"]["note"]
    assert a["chart_source"]["detail"] and "daily" not in a["半年收盘"]
    b = read(True)
    assert len(b["半年收盘"]["daily"]) == b["半年收盘"]["observations"]
    assert b["低评级企业债多付的利息"]["daily"][-1][0] == "2026-12-17"
    assert len(b["十年期实际利率"]["monthly_low_median_high"]) == 121
    for k, rows in b["资金估算"]["weekly_change_from_start"].items():
        assert rows[0][1] == 0 and rows[-1][1] == a["资金估算"]["four_week_change"][k]
    assert not list(tmp_path.iterdir())


def test_no_live_evidence_is_not_a_success(tmp_path):
    r = picture.collect_picture({"question": SAMPLE}, cache=tmp_path, now=NOW)
    assert r["status"] == "partial" and not r["evidence"]
    assert r["open_needs"] and not list(tmp_path.iterdir())


def test_entry_explicit_chart_precedes_incidental_otc_but_not_channel_terms(monkeypatch):
    from lei_signal.copilot.capability_reads import discover
    from lei_signal.copilot.public_question_read import collect

    q = {"question": "我在内地定投纳斯达克100场外基金，结合新闻和宏观画折线图"}
    guide = discover(q)
    assert guide.get("public_picture") and not guide.get("otc_terms")
    assert discover({"question": "纳斯达克100场外基金申购限额和费率"})["otc_terms"]
    assert not discover({"question": "纳指100和标普500比较，结合新闻看图"}).get("public_picture")
    assert not discover({"question": "我的持仓和纳指100定投，结合新闻看图"}).get("public_picture")
    assert not discover(dict(q, needs=["查询纳斯达克100走势"])).get("public_picture")
    blocked = collect(dict(q, known_at="2008-01-22T16:45:00-05:00"))
    assert blocked["distinct_calls"] == 0 and not blocked["evidence"]
    monkeypatch.setattr(picture, "collect_picture", lambda request: {"received": request})
    assert collect(q) == {"received": q}


def test_weekly_news_respects_us_release_clock_and_keeps_scope(monkeypatch, tmp_path):
    from lei_signal.public_events import snapshot

    stamp = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)  # Sunday evening in New York
    release = dict(
        date="2026-12-18",
        source="企业季报",
        title="单家公司",
        scope_tag="不代表整个行业",
        url="https://www.sec.gov/Archives/edgar/example.htm",
        unrelated="omitted",
    )
    bundle = dict(
        as_of="2026-12-21",
        window_start="2026-12-15",
        window_end="2026-12-21",
        events=[
            release,
            dict(release, date="2026-12-21"),
            dict(release, date="2026-12-14"),
            dict(release, url="https://www.sec.gov.example.org/fake"),
            dict(release, url="https://www.sec.gov/other?query=1"),
        ],
    )
    monkeypatch.setattr(snapshot, "current", lambda *_: (bundle, stamp))
    result = src.dated_releases(tmp_path, stamp)
    assert len(result["events"]) == 1
    assert "unrelated" not in result["events"][0]
    assert result["events"][0]["scope_tag"] == "不代表整个行业"
