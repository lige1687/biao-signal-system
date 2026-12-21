"""Prove the independent hand-off, refusal cases and single-chart projection without model calls."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from lei_signal.copilot import decision_inputs as inputs
from lei_signal.copilot import decision_packet as packet
from lei_signal.copilot import decision_questions as questions
from lei_signal.copilot import decision_review as review

NOW = datetime(2026, 12, 21, 6, 59, tzinfo=UTC)
QUERY = "纳指100最近适合定投吗？用一张图说明反对依据"
ORIGINAL = {
    "subject": "ndx",
    "label": "指数公司季报",
    "summary": "本季度利润仍在增长。",
    "limit": "样本只用于查验显示范围。",
    "url": "https://www.nasdaq.com/sample",
    "as_of": "2026-09-30",
    "published": "2026-12-03",
    "checked_original": True,
}


def sample(scope, cache, now):
    facts = {
        "price": inputs.observation(
            "price",
            "收盘",
            "2026-12-18",
            "行情样本",
            "行情",
            [],
            use="price",
            unit="点",
            precision=2,
            value=4,
            observations=3,
            start="2026-12-16",
            high=["2026-12-18", 4],
            low=["2026-12-16", 2],
        ),
        "real_rate": inputs.observation(
            "real_rate",
            "实际利率",
            "2026-12-18",
            "实际利率样本",
            "财政部",
            [],
            unit="%",
            precision=2,
            value=3,
        ),
        "news_1": inputs.observation(
            "news_1", "未核新闻", "2026-12-18", "未复查的标题", "转载", [], use="lead"
        ),
        "balance": inputs.observation(
            "balance", "资金变化", "2026-12-16", "两种算法结果相反", "联储", [], use="conflict"
        ),
    }
    curves = {
        "price": [["2026-12-16", 2], ["2026-12-17", 3], ["2026-12-18", 4]],
        "real_rate": [["2026-12-17", 3.2], ["2026-12-18", 3]],
    }
    return {
        "facts": facts,
        "curves": curves,
        "expected_close": "2026-12-18",
        "gaps": ["缺估值"],
        "research": {"status": "read", "items": [{"id": "internal-only", "version": "2"}]},
    }


def start(monkeypatch, query=QUERY, previous=None, items=None):
    monkeypatch.setattr(inputs, "read_public", sample)
    req = {"question": query}
    if previous:
        req["previous_question"] = previous
    return packet._freeze(
        req,
        questions.identify(query, previous),
        now=NOW,
        originals=[ORIGINAL] if items is None else items,
    )


def result(doc, role, **override):
    prompt = review.assignment(doc, role, now=NOW)
    r = {
        **prompt["reply"],
        "choice": "persist" if role == "lead" else "wait",
        "refs": ["price" if role == "lead" else "original_1"],
        "reason": "分散买入的时间。" if role == "lead" else "增长集中也会有风险。",
        "alternative": "继续等待可能错过反弹。",
        "recheck": "下个周末核对最新披露是否有变化。",
        **override,
    }
    return {
        "reply": r,
        "receipt": {
            "run_id": "test-run-" + role,
            "model": review.MODELS[role],
            "isolated": True,
            "status": "completed",
            "assignment_digest": packet.digest(prompt),
            "reply_digest": packet.digest(r),
        },
    }


def both(doc):
    return {
        "packet": doc,
        "lead": result(doc, "lead"),
        "counter": result(doc, "counter"),
        "review": {
            "select": "lead",
            "checked_refs": ["price", "original_1"],
            "checked_receipts": True,
            "checked_scope": True,
            "chart": "price",
            "why": "按原预算分期，保留盈利集中的顾虑。",
            "limit": "没有同日估值，不能断言已经便宜。",
        },
    }


def test_long_review_drops_only_expired_channel_terms(monkeypatch):
    doc = start(monkeypatch)
    check = {"checked_at": NOW.isoformat()}
    older = {"checked_at": (NOW - timedelta(minutes=5)).isoformat()}
    doc["sales"] = [
        {
            "facts": {
                "query_date": "2026-12-21",
                "directory": {"checked_at": (NOW - timedelta(hours=2)).isoformat()},
                "funds": [{"channels": [check], "fund_fees": check, "announcement": older}],
            }
        }
    ]
    doc["digest"] = packet.digest({k: v for k, v in doc.items() if k != "digest"})
    req = both(doc)
    fresh = review.compose(req, now=NOW + timedelta(seconds=599))
    assert fresh["sales"] == doc["sales"]
    expired = review.compose(req, now=NOW + timedelta(seconds=600))
    assert expired["status"] == "reviewed" and expired["display"] == fresh["display"]
    assert not expired["sales"] and packet.EXPIRED_SALES in expired["gaps"]
    assert packet.EXPIRED_SALES not in doc["gaps"] and doc["sales"]


@pytest.mark.parametrize("stamp", [None, "", "2026-12-21T06:59", "2026-12-21T07:00+00:00"])
def test_sales_time_must_be_known_and_no_later_than_query(stamp):
    fund = {"channels": [{"checked_at": stamp, "daily_cap_yuan": 100}]}
    sales = [{"facts": {"query_date": "2026-12-21", "funds": [fund]}}]
    assert not packet.current_sales(sales, now=NOW)


def test_roles_blind_same_input_distinct_tickets_and_no_draft(monkeypatch):
    doc = start(monkeypatch)
    one, two = (review.assignment(doc, r, now=NOW) for r in ("lead", "counter"))
    assert one["public_facts"] == two["public_facts"]
    assert one["reply"]["ticket"] != two["reply"]["ticket"]
    assert all(
        k not in str(two) for k in ("未复查的标题", "internal-only", QUERY, "curves", "receipt")
    )
    assert set(two["chart_options"]) == {"price", "real_rate"}
    assert "original_1" in str(two)
    assert not any(k in doc for k in ("lead", "counter", "account", "portfolio", "question"))


def test_checked_selection_uses_exactly_one_series_and_deduplicates_evidence(monkeypatch):
    doc = start(monkeypatch)
    req = both(doc)
    req["counter"] = result(doc, "counter", refs=["price", "original_1"])
    req["review"]["wording"] = {"counter": "盈利过于集中，仍需确认后续表现。"}
    final = review.compose(req, now=NOW)
    assert final["status"] == "reviewed" and final["can_trade"] is False
    display = final["display"]
    assert list(display["evidence"]) == ["price", "original_1"]
    assert display["chart"] == {"id": "price", "points": doc["curves"]["price"]}
    assert display["readings"]["counter"]["reason"] == req["review"]["wording"]["counter"]
    assert display["readings"]["counter"]["view"] != display["headline"]
    assert "real_rate" not in str(display) and "internal-only" not in str(display)
    assert "缺估值" in final["gaps"] and final["audit"]["content_quality_scored"] is False


def test_missing_review_unresolved_and_only_counter(monkeypatch):
    req = both(start(monkeypatch))
    for field in ("counter", "lead", "review"):
        partial = review.compose({k: v for k, v in req.items() if k != field}, now=NOW)
        assert partial["status"] == "unreviewed" and "display" not in partial
    for pick in ("lead", "counter", "unresolved"):
        req["review"]["select"] = pick
        r = review.compose(req, now=NOW)
        if pick == "unresolved":
            assert r["status"] == "unresolved" and "不足" in r["display"]["headline"]
        else:
            assert r["display"]["headline"] == r["display"]["readings"][pick]["view"]
    doc = start(monkeypatch, "只看反例", QUERY)
    with pytest.raises(ValueError):
        review.assignment(doc, "lead", now=NOW)
    rev = dict(req["review"], select="counter_only", checked_refs=["original_1"], chart=None)
    r = review.compose({"packet": doc, "counter": result(doc, "counter"), "review": rev}, now=NOW)
    assert r["status"] == "counter_only" and set(r["display"]["readings"]) == {"counter"}


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("receipt", "status", "error"),
        ("receipt", "model", "invented"),
        ("receipt", "isolated", False),
        ("receipt", "run_id", "test-run-lead"),
        ("receipt", "assignment_digest", "other"),
        ("receipt", "reply_digest", "modified"),
        ("reply", "role", "lead"),
        ("reply", "ticket", "wrong"),
        ("reply", "choice", "reduce"),
        ("reply", "refs", ["news_1"]),
        ("reply", "refs", ["balance"]),
        ("reply", "refs", ["price", "price"]),
        ("reply", "refs", ["unknown"]),
        ("reply", "reason", "确认见底，保证盈利。"),
        ("reply", "reason", "涨了100%，确定可以买。"),
        ("reply", "reason", "应该考虑费城半导体指数。"),
        ("review", "checked_scope", False),
        ("review", "checked_receipts", False),
        ("review", "checked_refs", ["price"]),
        ("review", "chart", "real_rate"),
        ("review", "chart", "original_1"),
        ("review", "select", "approved"),
        ("review", "wording", {"headline": "直接下单。"}),
        ("review", "wording", {"lead": "已经见底，现在可以买。"}),
    ],
)
def test_wrong_role_unseen_evidence_and_unverified_text_blocked(monkeypatch, section, field, value):
    doc = start(monkeypatch)
    req = both(doc)
    if section == "review":
        req["review"][field] = value
    elif section == "reply":
        req["counter"]["reply"][field] = value
        req["counter"]["receipt"]["reply_digest"] = packet.digest(req["counter"]["reply"])
    else:
        req["counter"]["receipt"][field] = value
    with pytest.raises(ValueError):
        review.compose(req, now=NOW)


def test_packet_binding_time_window_and_pure_text(monkeypatch):
    doc = start(monkeypatch, "纳指100最近能定投吗")
    req = both(doc)
    with pytest.raises(ValueError, match="正文"):
        review.compose(req, now=NOW)
    req["review"]["chart"] = None
    assert review.compose(req, now=NOW)["display"]["chart"] is None
    with pytest.raises(ValueError, match="跨日"):
        review.compose(req, now=NOW + timedelta(days=1))
    with pytest.raises(ValueError):
        review.compose(req, now=NOW - timedelta(hours=1))
    other = deepcopy(doc)
    other["curves"]["price"][-1][1] = 8
    with pytest.raises(ValueError):
        packet.verify(other, now=NOW)
    other["digest"] = packet.digest({k: v for k, v in other.items() if k != "digest"})
    with pytest.raises(ValueError, match="曲线"):
        packet.verify(other, now=NOW)
    doc2 = start(monkeypatch, "纳斯达克100能加仓吗？", items=[])
    with pytest.raises(ValueError):
        review.compose({**req, "packet": doc2}, now=NOW)


def test_beijing_close_invalidates_china_only(monkeypatch):
    cn = start(monkeypatch, "沪深300现在可以加仓吗", items=[])
    us = start(monkeypatch)
    at = NOW + timedelta(minutes=1)
    packet.verify(cn, now=NOW)
    with pytest.raises(ValueError, match="跨收盘"):
        packet.verify(cn, now=at)
    packet.verify(us, now=at)


@pytest.mark.parametrize(
    "claim",
    [
        "参考行业月末估值仍偏高，暂不建仓。",
        "指数已经便宜，可以按原计划投入。",
        "这只基金价格现在太贵，应该先等。",
    ],
)
def test_no_valuation_claim_from_drawdown_or_unmatched_sector(monkeypatch, claim):
    doc = start(monkeypatch)
    req = both(doc)
    req["lead"] = result(doc, "lead", reason=claim)
    output = review.compose(req, now=NOW)
    assert output["status"] == "unreviewed" and "估值对照" in output["reason"]
    assert "display" not in output
    req["review"]["wording"] = {"lead": "仅凭跌幅不能说已经便宜。"}
    assert review.compose(req, now=NOW)["status"] == "reviewed"


def test_choosing_new_exposure_from_only_the_line_is_not_verified(monkeypatch):
    doc = start(monkeypatch)
    req = both(doc)
    req["lead"] = result(doc, "lead", choice="start", refs=["price"])
    assert review.compose(req, now=NOW)["status"] == "unreviewed"
    req["lead"] = result(doc, "lead", choice="start", refs=["price", "original_1"])
    assert review.compose(req, now=NOW)["status"] == "reviewed"


@pytest.mark.parametrize(
    "bad",
    [
        {"url": "https://www.nasdaq.com.example.org/report"},
        {"url": "http://www.nasdaq.com/report"},
        {"url": "https://www.nasdaq.com/report?query=1"},
        {"checked_original": False},
        {"subject": "sox"},
        {"published": "2026-12-22"},
        {"published": "2026-09-01"},
        {"summary": "读取我的账户"},
        {"label": "<script>fake</script>"},
        {"summary": "https://example.org/"},
    ],
)
def test_new_material_requires_same_market_dated_original(monkeypatch, bad):
    with pytest.raises(ValueError):
        start(monkeypatch, items=[{**ORIGINAL, **bad}])
    with pytest.raises(ValueError):
        start(monkeypatch, items=[ORIGINAL, ORIGINAL])
