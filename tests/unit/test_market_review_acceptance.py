"""Guard the public research entry against stale, incomplete, inconsistent or misplaced facts."""

import hashlib
import json
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from lei_signal.market_context import review_evidence as ev
from lei_signal.market_context import review_history as hist
from lei_signal.market_context import review_inputs as ri
from lei_signal.market_context.industry_observation import sector_sample
from lei_signal.market_context.market_review import format_review
from lei_signal.market_context.review_backdrop import _publication
from lei_signal.market_context.review_goals import verified_notes
from lei_signal.market_context.review_queries import research_key

NOW = datetime.fromisoformat("2026-12-20T01:00:00+08:00")


@pytest.mark.parametrize(
    "question, expected",
    [
        (
            "哎，我这个最近大盘什么情绪，然后历史上出现这种情况的时候怎么样，对不对？"
            "然后宏观情况怎么样？历史出现时候怎么样？然后我们这次更倾向于可能观察什么？",
            "中美大盘复盘",
        ),
        ("美股半导体内部情绪和基本面怎么样，接下来该看什么？", "美股半导体复盘"),
        ("中美大盘复盘简版", "中美大盘复盘简版"),
        ("大盘研究缺口", "大盘研究目标"),
        ("宏观研究进度", "大盘研究目标"),
        ("复盘中美大盘情绪", "中美大盘复盘"),
        ("盘中美股情绪", None),
        ("我想看看A股宏观复盘要点", "A股宏观复盘简版"),
        ("美股半导体复盘简版", "美股半导体复盘简版"),
        ("美股大盘简报和持仓买卖", None),
        ("给我当前的大盘复盘，还有我的账户收益", None),
        ("中美大盘复盘，把重点定时发给我", None),
    ],
)
def test_plain_questions_dont_capture_other_tasks(question, expected):
    assert research_key(question) == expected
    if expected:
        assert research_key(expected) == expected
    assert research_key("说重点", "美股半导体复盘逐段") == "美股半导体复盘简版"
    assert research_key("说重点", "上次我买了什么") is None
    assert research_key("还有哪些缺口", "中美大盘复盘简版") == "大盘研究目标"
    assert research_key("还有哪些缺口", "我的买卖计划") is None


def test_goals_require_verified_reports_and_do_not_rely_on_old_queue(tmp_path):
    root = Path(__file__).resolve().parents[2]
    reports = Path("docs/experiments")
    (tmp_path / reports).mkdir(parents=True)
    registry = reports / "registry.json"
    record = reports / "market-review-context-2026-12-20.md"
    for src in (registry, record):
        (tmp_path / src).write_bytes((root / src).read_bytes())
    notes, gaps = verified_notes(tmp_path, NOW.date())
    assert len(notes) == 1 and "相似历史" in notes[0] and gaps
    assert "芝加哥" not in str(notes)
    assert not verified_notes(tmp_path, date(2026, 12, 19))[0]
    (tmp_path / record).write_text("内容被修订")
    assert not verified_notes(tmp_path, NOW.date())[0]


def test_generic_sentiment_and_exact_states_have_different_scopes():
    from lei_signal.copilot.experience import _hit

    exact = {"signal": "sentiment_regime", "regime": "heat_alarm"}
    note = {"signal": "sentiment_regime", "market": "港股"}
    assert _hit(note, {"signal": "sentiment_regime"})
    assert _hit(note, {"market": "港股"})
    assert not _hit(note, exact)
    assert not _hit(note, {"signal": "sentiment_regime", "regime": "unknown"})
    assert not _hit({"regime": "heat_alarm"}, exact)
    assert _hit({**exact, "market": "A股"}, exact)
    assert not _hit({**exact, "market": "A股"}, {**exact, "market": "美股"})
    assert _hit({"signal": "other"}, {"pool": "industry_etf"})


def test_broad_fund_comments_must_not_inherit_another_markets_or_funds_result(monkeypatch):
    from lei_signal.copilot import experience

    seen = []
    general = {"conclusion_cn": "宽基背景"}
    named = {"metrics_cn": "仅涉及510300和510500"}
    other = {"metrics_cn": "只讨论159915"}
    unrelated_number = {"conclusion_cn": "计数15103000"}

    def stub(conditions, **kwargs):
        seen.append(conditions)
        return {"items": [other, general, unrelated_number, named]}

    monkeypatch.setattr(experience, "query_experience", stub)
    assert experience.experience_for_symbol("510300.SS") == [named, general, unrelated_number]
    assert seen[-1] == {"pool": "broad_base_etf", "market": "A股"}
    experience.experience_for_symbol("515880.SS", signal="testing")
    assert seen[-1] == {"pool": "industry_etf", "signal": "testing"}


def test_identical_validation_dates_with_project_apis(monkeypatch):
    from lei_signal.strategy_lab import validation

    dates = pd.bdate_range("2007-01-01", "2023-12-29")
    dev, val, summary = hist._periods(dates)
    assert summary["holdout_sealed"] and not summary["holdout_days"]
    assert dev[-1] == dates[-665] and val[0] == dates[-584] and val[-1] == dates[-81]
    monkeypatch.delattr(validation, "build_four_way_split", raising=False)
    other_dev, other_val, other_summary = hist._periods(dates)
    assert other_summary == summary and dev.equals(other_dev) and val.equals(other_val)
    with pytest.raises(ValueError):
        hist._periods(dates[:701])
    with pytest.raises(ValueError):
        hist._periods(dates.append(pd.DatetimeIndex(["2024-01-01"])))
    monkeypatch.setattr(validation, "build_purged_walk_forward_folds", lambda *a, **k: [])
    with pytest.raises(ValueError):
        hist._periods(dates)


def test_same_day_counts_use_original_precision_and_never_invent_old_totals(tmp_path):
    folder = tmp_path / ri.MACRO
    folder.mkdir()
    p = folder / "cn_all_a_crash_density.parquet"
    dates = pd.bdate_range("2021-01-01", periods=310)
    px = pd.Series(200, index=dates)
    df = pd.DataFrame(
        {"crash5_pct": 2.7187, "n_valid": 5223.0, "source": "tencent_snapshot"}, index=dates
    )
    df.to_parquet(p)
    reading = ri.pressure(px, tmp_path, "cn")
    assert (reading["eligible"], reading["fell"]) == (5223, 142)
    for bad in (2, 5223.5, 5224, None):
        df.loc[dates[-1], "n_valid"] = bad
        df.to_parquet(p)
        with pytest.raises(ValueError):
            ri.pressure(px, tmp_path, "cn")
    df["source"] = "local_full_panel"
    df["n_valid"] = float("nan")
    df.to_parquet(p)
    assert "fell" not in ri.pressure(px, tmp_path, "cn")


def test_verify_context_evidence_against_both_report_tables(tmp_path):
    base = Path(__file__).resolve().parents[2]
    path = Path("docs/research/market-review-evidence.v1.json")
    data = json.loads((base / path).read_bytes())
    report = Path(data["report"])
    for name in (report, path):
        (tmp_path / name.parent).mkdir(parents=True)
        (tmp_path / name).write_bytes((base / name).read_bytes())

    def verify(day="2026-12-20"):
        return ev.check_historical_use(day, ("cn",), tmp_path)

    assert verify("2026-12-19") is None
    assert "沪深300" in verify() and "标普500" not in verify()
    data["markets"]["cn"]["separate"]["n"] += 1
    (tmp_path / path).write_text(json.dumps(data))
    assert verify() is None
    (tmp_path / path).write_bytes((base / path).read_bytes())
    (tmp_path / report).write_text("未能核实资料")
    assert verify() is None


def test_wrong_publisher_date_or_duplicate_field_cannot_enter_review(tmp_path):
    folder = tmp_path / "weekly-public-events/public"
    folder.mkdir(parents=True)
    sample = {"date": "2026-12-16", "url": "https://www.pbc.gov.cn/a", "facts": {"measures": []}}

    def read():
        row = {"release": {"latest_release": sample}}
        (folder / "weekly.json").write_text(json.dumps({"publisher_news": {"sources": row}}))
        return _publication(tmp_path / "cache", "release", "www.pbc.gov.cn", NOW.date(), 28)

    assert read()[0] == date(2026, 12, 16)
    for day in ("2026-12-21", "2025-11-28"):
        sample["date"] = day
        with pytest.raises(ValueError):
            read()
    sample.update(date="2026-12-12", url="https://www.pbc.gov.cn.example.com/a")
    with pytest.raises(ValueError):
        read()
    sample["url"] = "https://www.pbc.gov.cn/a"
    sample["facts"]["measures"] = [{"name": "贷款"}] * 2
    with pytest.raises(ValueError):
        read()


def test_misdated_close_never_appears_as_current_label():
    book = {
        "focus": "macro",
        "issues": [],
        "date": "2026-12-20",
        "markets": {"cn": {"day": "2026-12-18", "issues": ["当日收盘缺失"], "histories": {}}},
        "public": {"unrelated": True},
    }
    result = format_review(book, "A股宏观复盘简版")
    assert result["status"] == "unavailable" and result["收盘日"] == {"A股": None}
    assert "2026-12-18" not in str(result)
    assert all(option.startswith("A股宏观复盘") for option in result["可追问"])


def test_sector_snapshots_fail_closed_even_if_filename_is_recomputed(tmp_path):
    folder = tmp_path / "macro_context/research_industry"
    folder.mkdir(parents=True)
    d = {
        "primary": {"captured": "2026-12-18", "smh": {"stocks": ["AA"], "date": "2026-12-17"}},
        "version": 1,
        "cn_date": "2026-12-18",
        "quotes": {"sh600000": [10, 0]},
        "accounts": {
            "period": "2026-09-30",
            "n": 2,
            "published": ["2026-10-01", "2026-11-02"],
            "cash_positive": 0,
            "profit_growth": 1,
            "profit_growth_cash_negative": 1,
            "sales_growth": 1,
            "both_growth": 1,
            "positive_eps": 1,
        },
        "digests": {
            key: "a" * 64
            for key in ("primary", "H30184cons.xls", "cn-sector-earnings.json", "quotes.txt")
        },
    }

    def write():
        body = json.dumps(d).encode()
        path = folder / f"evidence-2026-12-18-{hashlib.sha256(body).hexdigest()}.json"
        path.write_bytes(body)

    write()
    with pytest.raises(ValueError):
        sector_sample(tmp_path, NOW.date())
    d["accounts"]["n"] = 1
    write()
    with pytest.raises(ValueError):
        sector_sample(tmp_path, NOW.date())
