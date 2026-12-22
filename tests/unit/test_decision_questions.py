"""Everyday Codex questions, from intent to explicitly scoped current public facts."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from lei_signal.copilot import decision_inputs as inputs
from lei_signal.copilot import decision_packet as packet
from lei_signal.copilot import decision_questions as questions
from lei_signal.copilot import decision_review
from lei_signal.copilot.capability_reads import discover
from lei_signal.copilot.public_question_read import collect

NOW = datetime(2026, 12, 21, 6, 30, tzinfo=UTC)
MIXED = "纳指100场外定投，结合宏观和新闻，看看哪里限额少、费率多少，用一张图说明依据和反对意见"


@pytest.mark.parametrize(
    ("question", "key", "action"),
    [
        ("纳斯达克最近能定投吗", "ndx", "plan"),
        ("我最近想定投纳斯达克", "ndx", "plan"),
        ("ＮＤＸ现在适合加仓吗", "ndx", "add"),
        ("纳斯达克１００的定投要不要暂停？", "ndx", "pause"),
        ("沪深300现在适合加仓吗", "hs300", "add"),
        ("科创50现在可以投第一笔吗", "star50", "first"),
        ("标普500能定投吗", "spx", "plan"),
        ("标普500现在要卖出吗", "spx", "reduce"),
        ("费城半导体指数合适继续持有吗", "sox", "hold"),
        ("美股半导体现在能抄底吗", "sox", "first"),
        ("A股半导体想抄底，现在能买么", "cn_semi", "first"),
        (
            "我想抄底半导体行业，主要考虑国内场内基金512480，现在值得买第一笔吗？",
            "cn_semi",
            "first",
        ),
        ("我想抄底半导体行业", "semi_unspecified", "first"),
    ],
)
def test_subject_and_kind_of_money(question, key, action):
    match = questions.identify(question)
    assert (match["key"], match["action"]) == (key, action)


@pytest.mark.parametrize(
    "q",
    [
        "这周中美和半导体有大事吗",
        "纳指100和沪深300可以定投吗",
        "今天新闻能改变判断吗",
        "纳斯达克综合指数能定投吗",
        "纳指100的杠杆基金适合定投吗",
        "纳指100回测定投收益",
        "我的持仓和纳指100定投结合看图",
        "纳指100现在值得买入吗，别查新闻",
        "标普500和费城半导体，买哪个好",
        "512480买入前核查",
        "先核对512480卖出前有什么风险",
        "纳斯达克100场外基金申购限额和费率",
        "000834和纳指100适合定投吗",
        "纳指100定投费率多少？",
        "纳指100定投费率多少，顺便看限额",
        "海外半导体现在值得抄底吗",
        "纳指100现在多少点",
        "纳指100当时适合定投吗",
        "场外半导体基金今天能买入吗",
        "美国半导体512480值得买入吗",
        "纳指100定投给我下单",
        "科创50择时指标值得买吗",
        "纳指100哪只基金适合定投",
        "纳指100定投适合我的账户吗",
    ],
)
def test_do_not_swallow_another_reader(q):
    assert questions.identify(q) is None


def test_followup_requires_one_anchor_and_respects_change_of_subject():
    q = "纳斯达克最近能定投吗"
    assert questions.identify("那用一张图告诉我主张和反对依据", q)["chart"]
    assert questions.identify("那只看反例", q)["counter_only"]
    assert questions.identify("那沪深300适合加仓吗", q)["key"] == "hs300"
    assert questions.identify("那美股呢", "我想抄底半导体行业")["key"] == "sox"
    assert questions.identify("国内呢", "我想抄底半导体行业")["assumed"]
    assert not questions.identify("给我看看图", "标普500和纳指100能定投吗")
    assert not questions.identify("给我画图", "我的持仓和纳指100能定投吗")
    assert not questions.identify("那场外费率呢", q)
    assert not questions.identify("纳指100能定投吗，别画图")["chart"]


def test_discovery_and_historical_guard(monkeypatch):
    def fail(*a, **kw):
        pytest.fail("must not trigger a live read")

    monkeypatch.setattr(inputs, "read_public", fail)
    monkeypatch.setattr(packet, "_terms", fail)
    q = {"question": MIXED}
    req = discover(q)
    assert req["public_decision"]["funds"] and req["public_decision"]["chart"]
    assert req["compose"]["prepare_argv"][-1] == "prepare"
    assert not discover(dict(q, needs=["查询纳指100"])).get("public_decision")
    assert discover({"question": "纳斯达克100的场外基金限额多少"})["otc_terms"]
    assert not discover({"question": "我的账户里有512480，能买第一笔吗"}).get("public_decision")
    assert not questions.authorised(MIXED, None, [])
    hist = dict(q, known_at="2020-01-01T16:00:00-05:00")
    result = collect(hist)
    assert result["distinct_calls"] == 0 and result["evidence"] == []
    with pytest.raises(ValueError):
        packet.prepare(hist)
    with pytest.raises(ValueError):
        packet.prepare(dict(q, account=True))


def sample_prices(scope, cache, now):
    value = 1.234 if scope["market"] == "cn" else 333.4
    row = inputs.observation(
        "price",
        scope["name"],
        "2026-12-18",
        "样本收盘",
        "行情",
        [],
        use="price",
        value=value,
        observations=2,
        start="2026-12-17",
    )
    return {
        "expected_close": "2026-12-18",
        "facts": {"price": row},
        "curves": {"price": [["2026-12-17", 1.111], ["2026-12-18", value]]},
        "gaps": [],
        "research": {"status": "read", "items": []},
    }


def test_ambiguous_chips_keep_markets_apart(monkeypatch):
    monkeypatch.setattr(inputs, "read_public", sample_prices)
    q = {"question": "我想抄底半导体行业"}
    out = collect(q)
    assert out["decision"]["stage"] == "needs_subject"
    assert [x["facts"]["price"]["value"] for x in out["evidence"]] == [1.234, 333.4]
    with pytest.raises(ValueError):
        packet.prepare(q, now=NOW)
    for next_q, key in (("那美股呢？", "sox"), ("国内呢", "cn_semi")):
        result = collect({"question": next_q, "previous_question": q["question"]})
        assert result["decision"]["subject"]["key"] == key


@pytest.mark.parametrize(
    "text",
    [
        MIXED,
        "纳指定投，顺便看限额和费率",
        "纳指100还能定投吗？顺便查场外限额和费率，给一张图。",
        "纳指100每月定投1000元，可以吗，天天基金限额呢",
        "我想定投纳斯达克，顺便查查场外限购情况",
    ],
)
def test_mixed_keeps_both_reads_separates_fund_payload(monkeypatch, text):
    from lei_signal.copilot import otc_questions

    calls = []

    def terms(req, **_):
        calls.append(req["question"])
        f = {
            "funds": [{"name": "仅本机展示的产品", "code": "000834"}],
            "query_date": "2026-12-21",
            "amount_yuan": 12345,
        }
        return {
            "evidence": [{"tool": "otc-terms", "facts": f}],
            "open_needs": [{"reason": "其他渠道未核"}],
        }

    monkeypatch.setattr(inputs, "read_public", sample_prices)
    monkeypatch.setattr(otc_questions, "collect_terms", terms)
    q = {"question": text}
    match = discover(q)["public_decision"]
    out = packet.collect_decision(q, match, now=NOW)
    assert [e["tool"] for e in out["evidence"]] == ["public-decision", "otc-terms"]
    assert "其他渠道未核" in str(out["open_needs"])
    assert calls == [text] and "curves" not in str(out)
    pack = packet.prepare(q, now=NOW)
    assert pack["sales"][0]["facts"]["amount_yuan"] == 12345
    prompt = decision_review.assignment(pack, "counter", now=NOW)
    assert all(v not in str(prompt) for v in ("仅本机展示", "12345", text, "000834"))
    assert len(calls) == 2


def test_partial_quote_failure_still_returns_price(monkeypatch):
    from lei_signal.copilot import otc_questions

    def broken(*a, **kw):
        raise TimeoutError()

    monkeypatch.setattr(inputs, "read_public", sample_prices)
    monkeypatch.setattr(otc_questions, "collect_terms", broken)

    # Exercise the actual collect route on the Monday before the US close.
    class TestClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(packet, "datetime", TestClock)
    monkeypatch.setattr(inputs, "valuation", lambda *a, **kw: None)
    out = collect({"question": MIXED})
    assert len(out["evidence"]) == 1 and out["evidence"][0]["facts"]["price"]
    assert out["evidence"][0]["as_of"]["expected_close"] == "2026-12-18"
    assert "不能判断买哪只" in str(out["open_needs"])


def test_offline_request_and_followups_keep_public_lookups_disabled(monkeypatch):
    from lei_signal.copilot import otc_questions
    from lei_signal.fundamentals import otc_quotes

    def offline(scope, cache, now):
        assert not scope["live"]
        return sample_prices(scope, cache, now)

    def reject(*args, **kwargs):
        pytest.fail("不得在仅本机的追问里补查外部销售页")

    monkeypatch.setattr(inputs, "read_public", offline)
    monkeypatch.setattr(otc_quotes, "lookup", reject)
    monkeypatch.setattr(packet, "_terms", reject)
    req = {"question": "那好买基金呢？", "previous_question": "只用本机查000834的限额"}
    assert "仅用本机" in otc_questions.collect_terms(req)["open_needs"][0]["reason"]
    assert not otc_questions.collect_terms({"question": "离线，查000834的费率"})["evidence"]
    doc = packet.prepare({"question": MIXED, "previous_question": "仅用本地查纳指100定投"})
    assert not doc["sales"] and "未查询销售页" in str(doc["gaps"])


def test_rate_summary_gives_both_reviewers_the_same_historical_context(monkeypatch):
    def fake(*args, **kwargs):
        return {
            "unit": "%",
            "value": 2.5,
            "date": "2026-12-18",
            "prior20": {"value": 2.51, "date": "2026-11-19"},
            "windows": {"3": {"n": 750, "le": 600, "at_or_below_pct": 80.0}},
            "note": "时间已核。",
            "sources": [],
            "daily": [["2026-12-18", 2.5]],
        }

    monkeypatch.setattr(inputs.picture, "_rate", fake)
    record, _ = inputs._rate(None, NOW, False)
    assert "近三年有80.00%的日读数不高于本次" in record["summary"]
    assert "不代表未来涨跌概率" in record["limit"]


def test_unavailable_closes_do_not_allow_action(tmp_path, monkeypatch):
    monkeypatch.setattr(
        inputs, "_research", lambda: {"status": "unknown", "items": [], "note": "未核许可"}
    )
    doc = packet.prepare({"question": "纳斯达克最近能定投吗"}, cache=tmp_path, now=NOW)
    assert not doc["curves"] and doc["research"]["status"] == "unknown"
    assert any("半年收盘" in gap for gap in doc["gaps"])
    with pytest.raises(ValueError, match="完整收盘"):
        decision_review.assignment(doc, "lead", now=NOW)
    assert not list(tmp_path.iterdir())
