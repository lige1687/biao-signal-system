"""Keep illustrative observations separate from forecasts, user funds and other indices."""

from __future__ import annotations

import hashlib
import io
import json
import math
import statistics
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from zipfile import ZipFile

import pandas as pd
import pytest

from lei_signal.copilot import decision_inputs, decision_questions, decision_review
from lei_signal.copilot.decision_figure import figure_plan, public_figure
from lei_signal.copilot.decision_packet import _supplements
from lei_signal.market_context import ndx_context as ndx
from lei_signal.market_context import ndx_sources as feed

END = date(2026, 12, 18)
NOW = datetime(2026, 12, 21, 16, 20, tzinfo=UTC)
REV = "a" * 40


@pytest.mark.parametrize(
    ("question", "previous", "intent", "chart"),
    [
        ("纳指100股权风险溢价离上下轨多远？", None, "context", False),
        ("纳斯达克100最近能定投吗？用一张静态图讲清宏观和新闻", None, "plan", True),
        ("纳斯达克ERP现在高吗？不用给交互图，给一个图", None, "context", True),
        ("纳指100定投，十年期美债收益率和ERP怎么看？", None, "plan", False),
        ("纳指100现在还能定投吗？有哪些类似的情况，当时发生了什么？", None, "plan", False),
        ("ERP离上轨多远，结合新闻用一张图说明", "纳斯达克最近能定投吗", "plan", True),
        ("纳指100的股债利差用图画一下", "我现在考虑减仓纳指100吗", "reduce", True),
        ("只看纳指100的股债差，给张图", "纳斯达克最近能定投吗", "context", True),
        ("只看ERP，给张图", "纳斯达克最近能定投吗", "context", True),
        ("纳指ERP趋势图，不要给定投建议", "现在要加仓纳指100吗？", "context", True),
        ("纳指100估值在历史什么位置？", None, "context", False),
        ("纳斯达克的估值在历史什么位置？一张图", None, "context", True),
        ("纳指100的ERP在哪，不用给交互图", None, "context", False),
        ("纳指100股债利差，别给我交互图，只看一张静态图", None, "context", True),
        ("纳斯达克最近能定投吗", None, "plan", False),
    ],
)
def test_daily_context_intentions(question, previous, intent, chart):
    match = decision_questions.identify(question, previous)
    assert match["action"] == intent and match["chart"] is chart
    assert decision_questions.wants_valuation(question, match)


@pytest.mark.parametrize(
    "text",
    [
        "纳指100的场内ETF溢价能定投吗",
        "纳指100的ETF溢价和ERP对比定投",
        "纳斯达克综合指数的股权风险溢价",
        "纳指100当时能不能定投？",
        "纳指100股债利差预测定投胜率",
        "账户里纳指100定投收益率跟ERP",
        "标普500和纳指100的股债差哪个高",
        "纳指100定投历史回报和ERP",
        "纳指100的布林线上下轨怎么走",
        "纳指100的价格离上下轨多远了？",
        "纳指100市盈率预测明年是多少",
    ],
)
def test_refuse_another_readers_scope(text):
    assert decision_questions.identify(text) is None


def test_no_ndx_fallback_for_other_markets_or_omitted_valuation():
    for q in (
        "标普500能定投吗？静态图",
        "纳指100还能定投吗？别查估值",
        "纳指100能定投吗？不需要看ERP",
    ):
        assert not decision_questions.wants_valuation(q, decision_questions.identify(q))


def test_explanation_cannot_turn_into_trading_advice():
    scope = decision_questions.scope(
        decision_questions.identify("只看ERP，给张图", "纳指100还能继续定投吗")
    )
    assert set(decision_review._choices(scope)) == {"unknown", "explain"}
    assert decision_review._plain("相对位置换一种估值口径就会变化。", scope)
    for phrase in ("可以分批买入。", "建议继续定投。", "加仓的机会到了。"):
        with pytest.raises(ValueError):
            decision_review._plain(phrase, scope)


def quote(file, day, when, value, source="5"):
    label = datetime.fromisoformat(day).replace(tzinfo=feed.CN)
    return [
        file,
        int(label.timestamp() * 1000),
        int(datetime.fromisoformat(when).timestamp() * 1000),
        value,
        source,
    ]


def test_estimate_is_anchored_to_last_closed_us_session():
    old = quote("2026-12-18", "2026-12-18", "2026-12-18T05:30-05:00", 28.0, None)
    repeat = quote("2026-12-19", "2026-12-18", "2026-12-18T07:00-05:00", 28.001)
    new = quote("2026-12-21", "2026-12-18", "2026-12-18T20:32-05:00", 25.0)
    data, count = feed.align([old, repeat, new], NOW, END)
    assert data == {"2026-12-17": 28, "2026-12-18": 25}
    assert count["repeated"] == 1
    for rows in (
        [old],
        [old, old],
        [old, repeat[:3] + [19.0, "5"], new],
        [new[:3] + [float("nan"), "5"]],
        [new[:-1] + ["7"]],
    ):
        with pytest.raises(ValueError):
            feed.align(rows, NOW, END)
    with pytest.raises(ValueError):
        feed.align([new], datetime(2026, 12, 18, 22, tzinfo=UTC), END)


def _csv(pe="25"):
    return (
        "index_code,name,pe,ts,created_at,updated_at,source\n"
        f"NDX,纳指100,{pe},1797523200000,1797643920309,1797643920309,5\n"
    ).encode()


def test_archive_has_a_fixed_subject_and_never_extracts():
    blob = io.BytesIO()
    with ZipFile(blob, "w") as z:
        z.writestr(f"djeva-{REV}/csv/2026-12-21.csv", _csv())
        z.writestr("../local.py", "raise Exception()")
    assert feed._rows(blob.getvalue(), REV) == [
        ["2026-12-21", 1797523200000, 1797643920309, 25.0, "5"]
    ]
    with pytest.raises(ValueError):
        feed._row(_csv().replace("纳指100".encode(), b"SPX"), "2026-12-21")
    with pytest.raises(ValueError):
        feed._row(_csv() + _csv().splitlines()[1], "2026-12-21")


def test_incremental_read_detects_revised_prior_files(monkeypatch):
    day = "2026-12-21"
    seed = {"revision": "b" * 40, "blobs": {day: "a" * 40}, "rows": [[day, 0, 0, 5, "5"]]}
    raw = _csv()
    oid = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    tree = {day: oid}

    def get(url, limit):
        if url == feed.REV:
            return json.dumps({"sha": REV}).encode()
        assert url.endswith(f"/{REV}/csv/{day}.csv")
        return raw

    monkeypatch.setattr(feed, "_get", get)
    monkeypatch.setattr(feed, "tree", lambda r: tree)
    assert feed._archive(seed)["rows"][0][3] == 25
    tree[day] = "f" * 40
    with pytest.raises(ValueError):
        feed._archive(seed)


def test_one_close_cache_is_read_only_fail_closed(tmp_path, monkeypatch):
    doc = {"end": str(END), "at": NOW.isoformat(), "rows": [1]}
    path = feed.save_snapshot(tmp_path, doc)
    monkeypatch.setattr(feed, "download", lambda *_: pytest.fail("不应联网"))
    assert feed.acquire(tmp_path, NOW, END, live=False) == doc
    with pytest.raises(FileExistsError):
        feed.save_snapshot(tmp_path, doc)
    with pytest.raises(ValueError):
        feed.acquire(tmp_path, NOW - timedelta(minutes=1), END, live=False)
    with pytest.raises(ValueError):
        feed.acquire(tmp_path, NOW, date(2026, 12, 21), live=False)
    with pytest.raises(ValueError):
        feed.acquire(tmp_path, NOW + timedelta(days=2), END, live=False)
    assert path.stat().st_size > 0


def test_nominal_treasury_tenor_and_dateline():
    row = """<entry><content><properties><NEW_DATE>2026-12-18T00:00:00</NEW_DATE>
    <TC_10YEAR>2.84</TC_10YEAR><BC_10YEAR>4.98</BC_10YEAR></properties></content></entry>"""
    doc = f"""<feed xmlns="http://www.w3.org/2005/Atom">
    <title>DailyTreasuryYieldCurveRateData</title><updated>2026-12-18T22:30:00Z</updated>
    {row}</feed>"""
    assert feed._treasury(doc.encode(), 2026, NOW) == {"2026-12-18": 4.98}
    for bad in (
        doc.replace("BC_10YEAR", "TC_10YEAR"),
        doc.replace(row, row * 2),
        doc.replace("2026-12-18T22", "2026-12-23T22"),
        doc.replace("4.98", "NaN"),
        doc.replace("DailyTreasuryYield", "DailyTreasuryRealYield"),
    ):
        with pytest.raises(ValueError):
            feed._treasury(bad.encode(), 2026, NOW)


def test_same_date_only_no_stale_carry_or_real_rate_substitution():
    pe = {"2026-12-17": 20, str(END): 25}
    assert ndx.paired_values(pe, {str(END): 4.98}, str(END)) == [[str(END), 25, 4.98]]
    with pytest.raises(ValueError):
        ndx.paired_values(pe, {"2026-12-17": 5.0}, str(END))
    with pytest.raises(ValueError):
        ndx.paired_values({str(END): 0}, {str(END): 4.98}, str(END))


def test_desktop_window_is_three_calendar_years_excluding_today():
    rows = [
        [str(t.date()), 22 + i % 9, 4.2] for i, t in enumerate(pd.bdate_range("2022-01-03", END))
    ]
    p = ndx.position(rows)
    prior = [100 / pe - y for day, pe, y in rows if "2023-12-18" <= day < str(END)]
    mean, std = statistics.mean(prior), statistics.pstdev(prior)
    assert p["n"] == len(prior)
    assert math.isclose(p["upper"], mean + 2 * std)
    assert math.isclose(p["lower"], mean - 2 * std)
    assert p["le"] == sum(x <= p["value"] for x in prior)
    changed = ndx.position(rows[:-1] + [[str(END), 10, 4.2]])
    assert changed["upper"] == p["upper"] and changed["to_upper"] < 0
    assert "高于上轨" in ndx.summary(changed)
    assert ndx._before("2024-02-29", 3) == "2021-02-28"
    for bad in (rows[-500:], rows[::2], rows[:-2] + [rows[-1]] * 2):
        with pytest.raises(ValueError):
            ndx.position(bad)


def test_examples_do_not_depend_on_subsequent_price_action():
    rows = [
        ["2023-12-20", 25, 4.98],
        ["2024-08-19", 25, 4.93],
        ["2025-05-07", 25, 5.0],
        ["2025-05-15", 25, 5.01],
        ["2026-04-17", 25, 4.99],
        [str(END), 25, 4.99],
    ]
    days = pd.to_datetime([r[0] for r in rows])
    real = pd.Series([1.5, 2.2, 2.0, 2.0, 3.0, 2.9], index=days)
    prices = real * 3000
    selected, context = ndx.nearest(rows, real, real, prices)
    # Equidistant observations prefer the later date. Never rank by the next quarter.
    assert [s["day"] for s in selected] == ["2025-05-07", "2023-12-20"]
    assert context["n"] == 4 and context["high"] == 2.2
    prices[:] = 123.45
    assert ndx.nearest(rows, real, real, prices) == (selected, context)


def test_missing_valuation_fails_locally_without_sp500_or_zero(tmp_path):
    data = {
        "expected_close": str(END),
        "facts": {"price": {"id": "price"}},
        "curves": {"price": [[str(END), 101.0]]},
        "gaps": [],
    }
    decision_inputs.valuation(data, tmp_path, NOW, live=False)
    assert set(data["facts"]) == {"price"} and "valuation" not in data
    assert "不借用标普" in data["gaps"][0]


def _figure():
    scope = decision_questions.scope(decision_questions.identify("纳指100可以定投吗？给一张静态图"))
    curve = [[str(END - timedelta(days=i)), 10.0] for i in range(20, -1, -1)]
    stats = {"n": 2500, "le": 1250, "at_or_below_pct": 50.0}
    refs = ["price", "erp", "credit", "real_rate"]
    facts = {
        key: {
            "use": "context",
            "as_of": str(END),
            "prior20": {"date": curve[0][0], "value": 10.0},
            "windows": {"3": stats, "10": stats},
        }
        for key in refs
    }
    for k, day in [("now", "2026-12-17"), ("then", "2025-05-07"), ("later", "2025-05-12")]:
        facts[k] = {
            "use": "original" if k == "now" else "historical",
            "published": day,
            "summary": "已核原件",
            "label": "公告",
            "as_of": day,
            "limit": "仅作说明",
        }
    notes = {
        "checked_refs": refs + ["history", "now", "then", "later"],
        "news": ["now"],
        "events": {"2025-05-07": "then"},
        "later": {"2025-05-07": "later"},
        "notes": {},
    }
    facts["history"] = {"use": "illustration"}
    packet = {
        "digest": "example",
        "scope": scope,
        "facts": facts,
        "checked_at": NOW.isoformat(),
        "expected_close": str(END),
        "valuation": {"rows": [], "examples": [{"day": "2025-05-07", "through": "2025-08-07"}]},
        "curves": {k: curve for k in refs},
        "sales": [{"private": "not visible"}],
    }
    display = {"readings": {"counter": {"reason": "不确定"}}, "evidence": {"erp": facts["erp"]}}
    for key in (
        "headline",
        "resolution",
        "recheck",
        "execution",
        "limit",
        "alternative",
        "assumption",
    ):
        display[key] = "判断"
    return {"status": "reviewed", "display": display, "audit": {"case": "example"}}, packet, notes


def test_only_approved_refs_enter_image_no_future_news_or_private_material():
    result, packet, notes = _figure()
    plan = figure_plan(packet, result["display"])
    assert plan["ready"] and plan["to_check"] == sorted(notes["checked_refs"])
    assert plan["illustration"] == {**notes, "checked_refs": []}
    with pytest.raises(ValueError):
        public_figure(result, packet, plan["illustration"])
    with pytest.raises(ValueError):
        public_figure(result, {**packet, "digest": "another"}, notes)
    figure = public_figure(result, packet, notes)
    assert "not visible" not in str(figure)
    assert figure["examples"][0]["later"] == "2025-05-12"
    for changes in (
        {"checked_refs": ["price"]},
        {"news": ["then"]},
        {"notes": {"erp": "已经便宜"}},
        {"later": {"2025-05-07": "then"}, "events": {"2025-05-07": "later"}},
    ):
        with pytest.raises(ValueError):
            public_figure(result, packet, {**notes, **changes})
    for key, field, value in (
        ("credit", "as_of", "2026-12-17"),
        ("then", "published", "2025-05-08"),
        ("later", "published", "2025-08-20"),
        ("now", "use", "lead"),
    ):
        doc = deepcopy(packet)
        doc["facts"][key][field] = value
        with pytest.raises(ValueError):
            public_figure(result, doc, notes)
    with pytest.raises(ValueError):
        public_figure({**result, "status": "unreviewed"}, packet, notes)


def test_issuer_supplements_are_scoped_to_subject_and_publisher():
    scope = decision_questions.scope(decision_questions.identify("纳指100可以定投吗？"))
    row = {
        "subject": "ndx",
        "as_of": "2026-12-03",
        "published": "2026-12-17",
        "label": "季度",
        "summary": "收入变化",
        "limit": "不能代表整个行业",
        "checked_original": True,
        "url": "https://investors.micron.com/news/press-release/2026/quarter/",
    }
    assert _supplements([row], scope, NOW)["original_1"]["use"] == "original"
    for url in (
        "https://investors.micron.com/other/report",
        "https://www.whitehouse.gov/other/",
        "https://investors.micron.com.example.net/news/press-release/2026/report",
    ):
        with pytest.raises(ValueError):
            _supplements([{**row, "url": url}], scope, NOW)
