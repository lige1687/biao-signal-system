"""High-level questions, week-over-week facts, contrary evidence and abstention."""

import json
import os
from datetime import UTC, datetime

import pandas as pd
import pytest

from lei_signal.copilot import weekly_industry, weekly_market
from lei_signal.copilot import weekly_questions as questions
from lei_signal.market_context import weekly_participation as weekly
from tests.unit.test_weekly_participation import DATES, NOW

OVERVIEW = "这周中美市场有哪些值得注意的变化？有哪些相反证据？什么时候值得动？"
STOCKS = "指数上涨，有多少股票在跟涨，还是只有少数大公司在涨？这跟上周比发生了什么变化？"
CHIPS = "这周半导体行业有什么值得关注的变化？景气是改善还是转弱？跟上周比，哪些会让我改判？"


@pytest.mark.parametrize(
    ("q", "topic", "markets"),
    [
        (OVERVIEW, "market", ("cn", "us")),
        (STOCKS, "participation", ("cn", "us")),
        (CHIPS, "semiconductor", ("cn",)),
        ("这周美股是普涨，还是少数大公司在撑？", "participation", ("us",)),
        ("本周沪深300有多少只上涨？", "participation", ("cn",)),
        ("这周中美市场和半导体，有什么风险和机会？", "market_and_sector", ("cn", "us")),
        ("这周市场和半导体，有什么风险和机会？", "market_and_sector", ("cn", "us")),
        ("开始这周复盘", "market", ("cn", "us")),
        ("美股芯片这周如何？", "semiconductor", ("us",)),
    ],
)
def test_route(q, topic, markets):
    assert questions.weekly_scope(q) == (topic, markets)


@pytest.mark.parametrize(
    "q",
    [
        "",
        "20项提醒，资料到哪天了？这周沪深300涨跌呢？",
        "这周市场和情绪有什么变化？",
        "这周美股与特斯拉涨跌如何？",
        "这周中美债券市场有何变化？",
        "上周美股如何？",
        "中美市场今天涨了几只？",
        "这周市场上我的基金怎么换？",
        "这周港股市场风险如何？",
        "上证指数这周表现如何？",
        "上周一到周三的指数涨幅",
        "2025年这周中美市场如何？",
        "这周法国半导体市场如何？",
        "半导体现在估值高吗？",
        "复核上次决定，看看这周市场",
        "这周中美市场的宏观数据公布时间",
        "这周市场变化和买基金佣金",
        "这周半导体与银行哪个更好",
        "这周科创50和标普500有哪些变化？",
        "这周市场不看美股，只看大盘",
        "这周研究和信息来源有哪些？",
        "这周中美市场与人民币汇率有什么变化？",
        "我这周持仓跟涨了吗？",
    ],
)
def test_unrelated_or_mixed_requests_are_not_forced_into_weekly(q):
    assert not questions.weekly_scope(q)


def market_data(root):
    for _name, symbol, prices in [
        ("cn", "000300.SS", [90, 100, 99]),
        ("us", "^GSPC", [100, 100, 98]),
    ]:
        index = pd.to_datetime(DATES)
        pd.DataFrame(dict(close=prices), index=index).to_parquet(root / f"{symbol}.bars.parquet")
        d = dict(
            symbol=symbol,
            kind="bars",
            provider="tencent",
            rows=3,
            last_date=str(index[-1]),
            fetched_at=NOW.isoformat(),
        )
        (root / f"{symbol}.bars.meta.json").write_text(json.dumps(d))
    history = [
        {"date": day, "breadth_50": pct} for day, pct in zip(DATES, [90, 75, 25], strict=True)
    ]
    history[-1]["sample_counts"] = dict(above={"50": 1}, eligible={"50": 4}, universe_count=4)
    (root / "sp500_ma_breadth_history.json").write_text(json.dumps(history))
    prices = {"A": [10, 20, 15], "B": [11, 12, 13], "C": [1, 5, 3], "D": [1, 3, 2]}
    weekly.save_sample(root, "us", history[-1], prices, source="yahoo", now=NOW)
    (root / "a_share_ma_breadth_history.json").write_text(
        json.dumps(
            [{"date": day, "ma50_pct": pct} for day, pct in zip(DATES, [15, 21, 23], strict=True)]
        )
    )
    for f in root.glob("*breadth*.json"):
        os.utime(f, (NOW.timestamp(), NOW.timestamp()))


def test_no_hindsight_read_and_no_inference_of_up_stocks_from_moving_average(tmp_path):
    market_data(tmp_path)
    week = weekly_market.read_market_week("cn", tmp_path, NOW)
    assert week["advancers"] is None and week["breadth"]["current_pct"] == 23
    assert week["index"]["current_pct"] == -1
    assert weekly_market.read_market_week("cn", tmp_path, NOW.replace(day=6))["status"] == "missing"
    us = weekly_market.read_market_week("us", tmp_path, NOW)
    assert us["advancers"]["current"]["up"] == 1
    assert us["index"]["current_pct"] == -2
    assert us["status"] == "complete"
    f = tmp_path / "^GSPC.bars.meta.json"
    d = json.loads(f.read_text())
    f.write_text(json.dumps({**d, "symbol": "^NDX"}))
    assert weekly_market.read_market_week("us", tmp_path, NOW)["index"] is None
    f.write_text(json.dumps({**d, "fetched_at": "2026-12-11T12:00:00Z"}))
    assert weekly_market.read_market_week("us", tmp_path, NOW)["index"] is None


def test_malformed_and_late_history_cannot_create_a_change(tmp_path):
    market_data(tmp_path)
    p = tmp_path / "sp500_ma_breadth_history.json"
    rows = json.loads(p.read_text())
    for bad in [
        rows + [rows[-1]],
        [rows[-1]],
        [rows[-2], dict(rows[-1], breadth_50=True)],
        rows[:-1],
        rows + [dict(date="2026-12-14", breadth_50=67)],
    ]:
        p.write_text(json.dumps(bad))
        assert weekly_market.read_market_week("us", tmp_path, NOW)["breadth"] is None


def test_different_questions_trigger_distinct_reads_and_an_honest_gap(tmp_path):
    market_data(tmp_path)
    results = [
        questions.build_weekly(q, now=NOW, cache_dir=tmp_path) for q in [OVERVIEW, STOCKS, CHIPS]
    ]
    assert len({r["four_questions"]["q1_current_view_cn"] for r in results}) == 3
    assert "权重" in results[1]["markdown"]
    assert "均价" in results[0]["markdown"]
    assert "半导体" in results[2]["markdown"] and "台积电" not in results[0]["markdown"]
    assert results[2]["status"] == "missing"
    assert "亮起" not in str(results)
    for r in results:
        lean = r["four_questions"]["q4_options_and_lean"]
        assert sum(o["is_ai_preferred"] for o in lean["options"]) == 1
        assert all(lean["continue_observing_spec"].values())
        assert r["markdown"] and len(r["markdown"]) < 800


def test_boundary_no_approved_study_or_automatic_order(tmp_path):
    market_data(tmp_path)
    result = questions.build_weekly("标普500本周有多少股票上涨？", now=NOW, cache_dir=tmp_path)
    assert result["four_questions"]["q2_what_matters_most"]["approved_research"] == []
    assert "沪深300" not in result["markdown"]
    assert "同一批" in result["markdown"] or "同样" in result["markdown"]
    assert "买入" not in result["markdown"]
    assert not questions.build_weekly("回看上次决定", now=NOW, cache_dir=tmp_path)


def test_market_date_cannot_be_treated_as_calendar_week_end_during_the_week(tmp_path):
    partial = weekly_market.read_market_week("cn", tmp_path, datetime(2026, 12, 9, 9, tzinfo=UTC))
    assert partial["full_week"] is False
    assert partial["dates"][-1] == "2026-12-09"
    pre = weekly_market.read_market_week("cn", tmp_path, datetime(2026, 12, 14, 3, tzinfo=UTC))
    assert pre["before_first_close"]


def test_unknown_time_private_and_historical_calls_do_not_load_weekly(tmp_path, monkeypatch):
    from lei_signal.copilot import public_question_read as reader
    from lei_signal.copilot.decision_brief_text import question_fields

    def no_call(*args, **kw):
        raise AssertionError("must not load current public observations")

    monkeypatch.setattr(questions, "build_weekly", no_call)
    r = reader.collect({"question": OVERVIEW, "known_at": "2026-11-27"})
    assert r["evidence"] == [] and r["open_needs"]
    fields = question_fields(
        OVERVIEW,
        {},
        {"approved_for_agent": [], "status": "unavailable"},
        [],
        None,
        NOW,
        tmp_path,
        False,
    )
    assert "weekly_review" not in fields


def test_company_release_requires_verified_date_and_specific_units():
    from lei_signal.copilot.weekly_chip_release import _verified_item

    f = dict(
        period="2026-11",
        original_sha256="a" * 64,
        measures=[
            {"name": "月度营收同比", "value": 9, "unit": "%"},
            {"name": "月度营收环比", "value": -5, "unit": "%"},
        ],
    )
    item = dict(
        date="2026-12-10",
        url="https://www.sec.gov/Archives/edgar/data/1046179/000104617926000870/tsm-revenue20261210.htm",
        facts=f,
    )
    assert _verified_item(item, NOW, NOW)["month_pct"] == -5
    for bad in [
        dict(item, date="2026-11-10"),
        dict(item, url=item["url"].replace("1046179", "0000000")),
        dict(item, facts=dict(f, period="2026-12")),
        dict(item, facts=dict(f, original_sha256="a")),
    ]:
        with pytest.raises(ValueError):
            _verified_item(bad, NOW, NOW)
    with pytest.raises(ValueError):
        _verified_item(item, NOW, NOW.replace(day=10))
    f["measures"][0]["unit"] = "元"
    with pytest.raises(ValueError):
        _verified_item(item, NOW, NOW)


def test_weekly_issuer_snapshot_declines_carryover_when_only_new_headline_is_available(
    tmp_path, monkeypatch
):
    from lei_signal.copilot.weekly_chip_release import _weekly
    from lei_signal.public_events.collect import attach_handoff

    stale = {"status": "unavailable", "latest_release": {"date": "2026-11-10"}}
    bundle = {
        "publisher_news": {"sources": {"tsmc-sec-monthly-revenue": stale}},
        "events": [
            {
                "date": "2026-12-10",
                "url": "https://pr.tsmc.com/english/news/3361",
                "source": "台积电经营数据",
                "title": "TSMC November 2026 Revenue Report",
            }
        ],
    }
    monkeypatch.setattr(
        "lei_signal.public_events.collect.coverage_report", lambda b: {"status": "partial"}
    )
    attach_handoff(bundle, NOW)
    public = tmp_path / "weekly.json"
    public.write_text(json.dumps(bundle))
    assert _weekly(public, NOW) == (None, "2026-12-10")
    bundle["events"][0]["date"] = "2026-12-11"
    public.write_text(json.dumps(bundle))
    with pytest.raises(ValueError):
        _weekly(public, NOW)


def test_incomplete_coverage_never_claims_majority_outside_the_sample(tmp_path):
    from lei_signal.copilot.weekly_summary import summarize

    market_data(tmp_path)
    row = weekly_market.read_market_week("us", tmp_path, NOW)
    row["index"]["current_pct"] = 3.5
    row["advancers"] = weekly.changes(
        {"A": [10, 10, 9], "B": [10, 10, 9], "C": [8, 7, 8], "D": [9, None, 10], "E": [None, 10, 5]}
    )
    row["advancers"]["price_source_cn"] = "示例来源"
    result = summarize("participation", [row], None, NOW, attribution=True)
    assert "过半" not in result["four_questions"]["q1_current_view_cn"]
    assert result["status"] == "partial" and "逐股贡献" in result["gaps"][0]


def test_sector_not_counted_as_new_weekly_demand(monkeypatch, tmp_path):
    from lei_signal.copilot.weekly_summary import summarize

    monkeypatch.setattr(weekly_industry, "_monthly", lambda *args: {})
    monkeypatch.setattr(weekly_industry, "company_release", lambda *args: None)
    monkeypatch.setattr(
        weekly_industry.sector,
        "_us_closes",
        lambda: pd.Series([5, 6, 7], index=pd.to_datetime(DATES)),
    )
    out = weekly_industry.read_sector_week(("us",), tmp_path, NOW, live=True)
    assert out["status"] == "partial" and not out["company"]
    result = summarize("semiconductor", [], out, NOW)
    assert (
        "美国费城半导体指数上涨" in result["markdown"]
        and "需求是否转向还不能确定" in result["markdown"]
    )
    assert "中美市场" not in result["markdown"]


@pytest.mark.parametrize(
    ("prior", "review", "cue"),
    [
        (
            {"A": [8, 10, 20], "B": [9, 11, 12], "C": [2, 1, 5], "D": [2, 1, 3]},
            "reversed",
            "上周涨，本周跌",
        ),
        ({"A": [8, 10, 20], "B": [9, 11, 12], "C": [2, 1, 4], "D": [2, 1, 3]}, "revised", "有差异"),
        (
            {"Z": [8, 10, 20], "B": [9, 11, 12], "C": [2, 1, 5], "D": [2, 1, 3]},
            None,
            "名单或资料有变",
        ),
        (
            {"A": [8, 10, None], "B": [9, 11, 12], "C": [2, 1, 5], "D": [2, 1, 3]},
            None,
            "名单或资料有变",
        ),
    ],
)
def test_revisit_matches_real_prior_record_by_names_and_values(tmp_path, prior, review, cue):
    from lei_signal.copilot.weekly_summary import summarize

    market_data(tmp_path)
    source = tmp_path / "sp500_ma_breadth_history.json"
    rows = json.loads(source.read_bytes())
    rows[-2]["sample_counts"] = dict(above={"50": 3}, eligible={"50": 4}, universe_count=4)
    source.write_text(json.dumps(rows))
    os.utime(source, (NOW.timestamp(), NOW.timestamp()))
    weekly.save_sample(tmp_path, "us", rows[-2], prior, source="yahoo", now=NOW.replace(day=5))
    result = weekly_market.read_market_week("us", tmp_path, NOW)
    before = result["prior_observation"]
    assert before["same_comparable_stocks"] == (review is not None)
    assert before.get("review") == review
    report = summarize("market", [result], None, NOW)
    assert cue in report["markdown"]
    assert "members" not in report["markets"][0]["advancers"]


def test_consistent_comparison_requires_resolved_closing_days(tmp_path):
    from lei_signal.copilot.decision_brief_text import question_fields

    for q in [OVERVIEW, CHIPS]:
        fields = question_fields(q, {}, {}, [], None, NOW, tmp_path, True)
        assert fields["weekly_review"]["status"] == "missing"
        assert not fields["weekly_review"]["price_dates"] and fields["data_cutoff"] is None
    market_data(tmp_path)
    fields = question_fields(OVERVIEW, {}, {}, [], None, NOW, tmp_path, True)
    assert fields["data_cutoff"] == DATES[-1]
    assert set(fields["weekly_review"]["price_dates"]) == {"cn", "us"}


def test_repeat_weekly_outcome_and_partial_week_are_distinct(tmp_path):
    from lei_signal.copilot.weekly_market import _history

    price = {"A": [10, 9, 8], "B": [9, 8, 7]}
    rows = [
        dict(
            date=d,
            breadth_50=50,
            sample_counts=dict(above={"50": 1}, eligible={"50": 2}, universe_count=2),
        )
        for d in DATES[-2:]
    ]
    path = tmp_path / "sp500_ma_breadth_history.json"
    path.write_text(json.dumps(rows))
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    for position, row in enumerate(rows):
        points = {name: [v - position for v in px] for name, px in price.items()}
        weekly.save_sample(
            tmp_path, "us", row, points, source="yahoo", now=NOW.replace(day=5 + 7 * position)
        )
    for full in [True, False]:
        _, prior, _, _ = _history("us", tmp_path, dict(dates=DATES, full_week=full), NOW)
        assert prior.get("review") == ("continued" if full else None)


@pytest.mark.parametrize(
    ("prior", "q", "expected"),
    [
        (OVERVIEW, "那美国呢？", ("market", ("us",))),
        (OVERVIEW, "那半导体呢？", ("semiconductor", ("cn", "us"))),
        ("这周美股如何？", "那有多少只股票跟涨？", ("participation", ("us",))),
        (STOCKS, "那国内呢？", ("participation", ("cn",))),
        (CHIPS, "那美国呢？", ("semiconductor", ("us",))),
        (CHIPS, "那多少只上涨？", None),
        ("这周中美市场涨跌和我的账户", "那美国呢？", None),
        ("那美国呢？", "那有多少只股票在跟涨？", None),
        (OVERVIEW, "那美国的基金呢？", None),
        (OVERVIEW, "那下单呢？", None),
        (STOCKS, "那换多少？", None),
        (OVERVIEW, "那利率呢？", None),
    ],
)
def test_one_previous_public_topic_only(prior, q, expected):
    assert questions.weekly_intent(q, prior) == expected


def test_monthly_context_requires_the_successful_version(tmp_path, monkeypatch):
    from lei_signal.copilot import weekly_manufacturing as sector
    from lei_signal.public_events.collect import attach_handoff

    monkeypatch.setattr("lei_signal.public_events.collect.coverage_report", lambda bundle: {})
    source = sector.INDEX["kr_chips"]
    rule = {"feed_url": source, "economic_series": "kr_chips"}
    active = {sector._KR: rule}
    monkeypatch.setattr(sector, "subscriptions", lambda: (active, {}))
    monkeypatch.setattr(sector, "data_root", lambda: tmp_path)
    base = "https://www.motir.go.kr/kor/article/ATCL3f49a5a8c/"
    period = {"period": "2026-11"}
    facts = dict(
        period="2026-11",
        previous_period="2026-10",
        comparison_url=base + "10/view",
        comparison_status="同口径前期已核实",
        original_sha256="b" * 64,
        measures=[dict(name="半导体出口额", value=42, previous=41, unit="亿美元")],
    )
    doc = dict(date="2026-12-01", url=base + "11/view", facts=facts)
    stamp = "2026-12-08T01:40:00+00:00"
    success = dict(
        feed_url=source,
        status="complete",
        checked_at=stamp,
        last_success_at=stamp,
        latest_release=doc,
        invalid=0,
        feed_sha256="c" * 64,
    )
    previous = tmp_path / "history" / "2026-12-08"

    def save(folder, state, time):
        folder.mkdir(parents=True, exist_ok=True)
        bundle = {"publisher_news": {"sources": {sector._KR: state}}}
        attach_handoff(bundle, time)
        (folder / "weekly.json").write_text(json.dumps(bundle))

    save(tmp_path / "public", success, NOW)
    assert not sector.industry_context(NOW, period, None)["exports"]["background_only"]
    failed = dict(success, status="unavailable", checked_at=NOW.isoformat())
    save(tmp_path / "public", failed, NOW)
    assert not sector.industry_context(NOW, period, None)
    save(previous, success, NOW.replace(day=8, hour=2))
    exports = sector.industry_context(NOW, period, None)["exports"]
    assert exports["background_only"] and exports["current"] == 42 and exports["previous"] == 41
    assert not sector.industry_context(NOW, {"period": "2026-10"}, None)
    facts["measures"][0]["value"] = 43
    save(tmp_path / "public", failed, NOW)
    assert not sector.industry_context(NOW, period, None)
    save(tmp_path / "public", success, NOW)
    active.clear()
    assert not sector.industry_context(NOW, period, None)


def test_monthly_production_needs_same_edition_and_capacity_scope():
    from lei_signal.copilot.weekly_manufacturing import _output

    proof = dict(
        period="2026-10",
        previous_period="2026-09",
        released="2026-11-24",
        url="https://www.federalreserve.gov/releases/g17/Revisions/20261124/DefaultRev.htm",
    )
    facts = {
        "measures": [
            dict(name="美国半导体工业产出指数", value=108, previous=105, unit=""),
            dict(name="美国半导体产能利用率", value=80.35, previous=78.43, unit="%"),
        ]
    }
    capacity = dict(
        data_date="2026-10", value=80.3482, previous=dict(data_date="2026-09", value=78.4306)
    )
    assert _output(proof, facts, capacity)["revision"]
    for bad in (dict(capacity, value=80.31), dict(capacity, data_date="2026-11")):
        with pytest.raises(ValueError):
            _output(proof, facts, bad)
    with pytest.raises(ValueError):
        _output(dict(proof, released="2026-11-17"), facts, capacity)


def test_whole_market_questions_are_limited_to_named_sample(tmp_path):
    market_data(tmp_path)
    result = questions.build_weekly("这周美股有多少只股票上涨？", now=NOW, cache_dir=tmp_path)
    assert result["status"] == "partial" and "全市场家数待核" in result["markdown"]
    assert result["markdown"].startswith("以标普500为例")
    assert not questions.weekly_scope("上周复盘中美市场怎么样？")
    assert not questions.weekly_scope("这周半导体考虑入手吗？")
    assert not questions.weekly_scope("中美大盘这周如何？我的账户呢？")


def test_reading_a_saved_release_does_not_require_an_unrelated_document_parser():
    import subprocess
    import sys
    from pathlib import Path

    code = """
import sys
sys.modules['pypdf'] = None
sys.modules['openpyxl'] = None
from lei_signal.copilot.weekly_manufacturing import subscriptions
from lei_signal.public_events import commissioning,macro_ai_sources
assert callable(subscriptions)
for reader in (commissioning.read_smic, macro_ai_sources.read_dol_claims,
               macro_ai_sources.read_census_btos):
    try:
        reader(None,None)
    except ValueError as error:
        assert '读取工具' in str(error)
    else:
        raise AssertionError("The affected collector must report the missing dependency")
"""
    repo = Path(__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=repo,
        env={**os.environ, "PYTHONPATH": str(repo / "src")},
        check=True,
        timeout=20,
    )


def _quarterly_example():
    from lei_signal.copilot import weekly_filing_checks as checks

    base = "https://www.prnewswire.com/news-releases/broadcom-inc-announces-"
    end = "fiscal-year-2026-financial-results-and-quarterly-dividend-302000000.html"
    revenue = dict(
        name="AI 半导体收入",
        value=16.2,
        previous=12.1,
        unit="十亿美元",
        basis="公司披露的本财季实际收入",
    )
    facts = dict(
        period="FY2026 Q4",
        previous_period="FY2026 Q3",
        original_sha256="c" * 64,
        measures=[revenue],
        comparison_url=base + "third-quarter-" + end,
    )
    release = dict(
        date="2026-12-09",
        published_at="2026-12-09T21:15:00+00:00",
        url=base + "fourth-quarter-and-" + end,
        facts=facts,
    )
    stamp = NOW.isoformat()
    return dict(
        feed_url=checks.FEEDS[checks.EARNINGS],
        status="complete",
        invalid=0,
        checked_at=stamp,
        last_success_at=stamp,
        latest_release=release,
        feed_sha256="d" * 64,
    )


def test_quarterly_disclosure_needs_two_actuals_in_the_right_order():
    from datetime import timedelta

    from lei_signal.copilot import weekly_filing_checks as checks

    row = _quarterly_example()
    res = checks.recent_earnings(row, NOW)
    assert res["quarter"] == 4 and res["current"] == 16.2 and res["previous"] == 12.1
    assert not res["background_only"]
    with pytest.raises(ValueError):
        checks.recent_earnings(row, NOW + timedelta(days=6))
    with pytest.raises(ValueError):
        checks.recent_earnings(row, NOW - timedelta(seconds=1))
    for name, value in [
        ("previous_period", "FY2026 Q2"),
        ("comparison_url", row["latest_release"]["url"]),
        ("period", "FY2027 Q1"),
        ("original_sha256", ""),
    ]:
        broken = _quarterly_example()
        broken["latest_release"]["facts"][name] = value
        with pytest.raises(ValueError):
            checks.recent_earnings(broken, NOW)
    for name, value in [
        ("previous", False),
        ("unit", "亿美元"),
        ("value", float("nan")),
        ("basis", "管理层下季度预计收入"),
    ]:
        broken = _quarterly_example()
        broken["latest_release"]["facts"]["measures"][0][name] = value
        with pytest.raises(ValueError):
            checks.recent_earnings(broken, NOW)
    row["latest_release"]["date"] = "2026-12-10"
    with pytest.raises(ValueError):
        checks.recent_earnings(row, NOW)


def test_recheck_fills_an_outage_only_and_does_not_modify_the_bundle(tmp_path, monkeypatch):
    from datetime import timedelta

    from lei_signal.copilot import weekly_filing_checks as checks
    from lei_signal.copilot import weekly_manufacturing as sector
    from lei_signal.public_events import publisher_news
    from lei_signal.public_events.collect import attach_handoff

    key = checks.EARNINGS
    active = {key: dict(enabled=True, feed_url=checks.FEEDS[key])}
    monkeypatch.setattr(sector, "subscriptions", lambda: (active, {}))
    monkeypatch.setattr(publisher_news, "subscriptions", lambda: (active, {}))
    monkeypatch.setattr(sector, "data_root", lambda: tmp_path)
    monkeypatch.setattr("lei_signal.public_events.collect.coverage_report", lambda bundle: {})
    example = _quarterly_example()
    earlier = NOW - timedelta(days=1)
    missed = {
        key: dict(
            status="unavailable",
            feed_url=example["feed_url"],
            checked_at=earlier.isoformat(),
            last_success_at=None,
        )
    }
    public = tmp_path / "public"
    public.mkdir()

    def publish(rows, stamp):
        docs = {"publisher_news": {"sources": rows}}
        attach_handoff(docs, stamp)
        target = public / "weekly.json"
        target.write_text(json.dumps(docs))
        return target.read_bytes()

    original = publish(missed, earlier)
    assert not sector.industry_context(NOW, None, None, tmp_path)
    with pytest.raises(ValueError):
        checks.save_recheck(tmp_path, {key: dict(example, feed_url="https://example.org")}, NOW)
    with pytest.raises(ValueError):
        checks.save_recheck(tmp_path, {key: example}, NOW + timedelta(days=1))
    path = checks.save_recheck(tmp_path, {key: example}, NOW)
    with pytest.raises(FileExistsError):
        checks.save_recheck(tmp_path, {key: example}, NOW)
    assert not sector.industry_context(NOW, None, None)
    add = sector.industry_context(NOW, None, None, tmp_path)["earnings"]
    assert add["background_only"] and add["separate_recheck"] and add["current"] == 16.2
    assert original == (public / "weekly.json").read_bytes()
    assert checks.with_rechecks(tmp_path, NOW - timedelta(seconds=1), missed, active) == missed
    assert checks.with_rechecks(tmp_path, NOW + timedelta(days=7), missed, active) == missed
    assert checks.with_rechecks(tmp_path, NOW, missed, {}) == missed
    for new in [
        dict(status="partial"),
        dict(status="complete"),
        dict(feed_url="https://example.org"),
        dict(last_success_at=NOW.isoformat()),
        dict(latest_release={"date": "2026-12-11"}),
        dict(latest_release=dict(example["latest_release"], url="https://example.org")),
    ]:
        newer = {key: {**missed[key], **new}}
        assert checks.with_rechecks(tmp_path, NOW, newer, active) == newer
    # A successful collection replaces the separately checked copy.
    publish({key: example}, NOW)
    direct = sector.industry_context(NOW, None, None, tmp_path)["earnings"]
    assert not direct["background_only"] and not direct["separate_recheck"]
    publish({key: example}, earlier)
    assert not sector.industry_context(NOW, None, None, tmp_path)
    publish(missed, earlier)
    compromised = json.loads(path.read_bytes())
    compromised["rows"][key]["latest_release"]["facts"]["measures"][0]["value"] = 18.9
    path.write_text(json.dumps(compromised))
    assert not sector.industry_context(NOW, None, None, tmp_path)


def test_issuer_month_indicates_separate_recheck_until_schedule_confirms_it(tmp_path, monkeypatch):
    from lei_signal.copilot import weekly_chip_release as chip
    from lei_signal.copilot.weekly_summary import summarize
    from lei_signal.public_events import publisher_news

    proof = {
        "period": "2026-11",
        "filed": "2026-12-10",
        "checked_at": NOW.isoformat(),
        "month_pct": -2,
        "year_pct": 3,
    }
    active = {chip._ID: {"feed_url": chip.TSMC_SEC_INDEX}}
    monkeypatch.setattr(publisher_news, "subscriptions", lambda: (active, {}))
    monkeypatch.setattr(chip, "_weekly", lambda *a: (None, "2026-12-10"))
    monkeypatch.setattr(chip, "_document", lambda *a: proof)
    observed = chip.company_release(tmp_path, NOW)
    assert observed["separate_recheck"]
    industry = dict(prices=[], company=observed, monthly={}, gaps=[], status="complete")
    reply = summarize("semiconductor", [], industry, NOW)
    assert reply["status"] == "partial" and "台积电月报自动更新未核到" in reply["markdown"]
    monkeypatch.setattr(chip, "_weekly", lambda *a: (proof, "2026-12-10"))
    assert not chip.company_release(tmp_path, NOW).get("separate_recheck")
    monkeypatch.setattr(chip, "_weekly", lambda *a: (dict(proof, month_pct=12), "2026-12-10"))
    assert chip.company_release(tmp_path, NOW) is None
    monkeypatch.setattr(chip, "_weekly", lambda *a: (None, "2026-12-11"))
    assert chip.company_release(tmp_path, NOW) is None


def test_incomplete_recent_earnings_are_a_gap_until_both_actuals_are_present(tmp_path, monkeypatch):
    from datetime import timedelta

    from lei_signal.copilot import weekly_filing_checks as checks
    from lei_signal.copilot import weekly_manufacturing as sector
    from lei_signal.public_events.collect import attach_handoff

    key = checks.EARNINGS
    original = _quarterly_example()
    active = {key: {"feed_url": checks.FEEDS[key]}}
    monkeypatch.setattr(sector, "subscriptions", lambda: (active, {}))
    monkeypatch.setattr(sector, "data_root", lambda: tmp_path)
    monkeypatch.setattr("lei_signal.public_events.collect.coverage_report", lambda bundle: {})
    public = tmp_path / "public"
    public.mkdir()

    def exercise(source, at=NOW):
        doc = {"publisher_news": {"sources": {key: source}}}
        attach_handoff(doc, NOW)
        (public / "weekly.json").write_text(json.dumps(doc))
        gaps = []
        result = sector.industry_context(at, None, None, tmp_path, gaps=gaps)
        return result, gaps

    good, gaps = exercise(original)
    assert good["earnings"]["current"] == 16.2 and not gaps
    partial = dict(original, status="partial", invalid=1)
    missing, gaps = exercise(partial)
    assert not missing and len(gaps) == 1 and "博通" in gaps[0] and "实际收入" in gaps[0]
    assert exercise(partial, NOW + timedelta(days=6)) == ({}, [])
    unconfirmed = _quarterly_example()
    unconfirmed["latest_release"]["facts"]["measures"][0]["basis"] = "下一季度的预测"
    assert exercise(unconfirmed) == (missing, gaps)
    assert exercise(dict(partial, feed_url="https://example.org")) == ({}, [])
    active.clear()
    assert exercise(partial) == ({}, [])


def test_published_month_without_matching_industry_measure_is_not_marked_complete(
    tmp_path, monkeypatch
):
    from lei_signal.copilot import weekly_manufacturing as sector
    from lei_signal.public_events.collect import attach_handoff

    active = {
        sector._KR: {"feed_url": sector.INDEX["kr_chips"], "economic_series": "kr_chips"},
        sector._US: {"feed_url": sector.FED_SEMI_IP_INDEX},
    }
    monkeypatch.setattr(sector, "subscriptions", lambda: (active, {}))
    monkeypatch.setattr(sector, "data_root", lambda: tmp_path)
    monkeypatch.setattr("lei_signal.public_events.collect.coverage_report", lambda bundle: {})
    p = tmp_path / "public"
    p.mkdir()
    partials = {
        k: dict(feed_url=r["feed_url"], status="partial", invalid=1) for k, r in active.items()
    }
    doc = {"publisher_news": {"sources": partials}}
    attach_handoff(doc, NOW)
    (p / "weekly.json").write_text(json.dumps(doc))
    gaps = []
    assert (
        sector.industry_context(
            NOW, {"period": "2026-11"}, {"data_date": "2026-10"}, tmp_path, gaps=gaps
        )
        == {}
    )
    assert len(gaps) == 2 and "韩国" in gaps[0] and "美国" in gaps[1]
    gaps.clear()
    assert sector.industry_context(NOW, None, None, tmp_path, gaps=gaps) == {}
    assert not gaps
