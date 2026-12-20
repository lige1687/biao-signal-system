"""User wording, date/identity boundaries and minimum disclosure for two public comparisons."""

import json
from datetime import datetime

import pytest

from lei_signal.copilot import public_index_changes as changes
from lei_signal.copilot import research_topics as subjects

CN = "科创50换股"
US = "纳斯达克100换股"
STAMP = datetime.fromisoformat("2026-12-21T08:30:00+08:00")


@pytest.mark.parametrize("text", [
    "科创500换股首日涨了多少", "纳指1000换股的结果呢", "纳指100等权换股",
    "纳指100医疗换股", "NDXE换股", "纳指生物科技指数换股后有结果吗",
    "科创50换股我该不该加仓", "沪深300和纳指100换股分别如何",
    "科创50 2026年9月的换股", "去年科创50换股时如何", "换股公告原文在哪",
    "纳斯达克100 11月5日的换股", "纳指100 2026-12-101换股如何",
    "科创50换股后50日和250日有多少", "QQQ换股与纳指100换股是否一样",
    "纳指100换股10000元能赚多少", "纳斯达克100换股半年线怎么算",
])
def test_no_substitute_security_period_or_personal_order(text):
    assert not subjects.scenarios(text, text)


def test_named_source_does_not_default_to_the_oldest_index():
    q = "换股公告原文在哪"
    assert subjects.scenarios(q, q, US) == [dict(query=US, research_scope="followup")]
    assert not subjects.scenarios(q, q, "科创50和纳指100换股分别怎样了")
    assert not subjects.scenarios(q, q, "这轮复盘还等什么")
    assert subjects.scenarios("公告呢", "公告呢", CN)[0]["query"] == CN


def test_rebalance_report_has_three_denominators_and_no_future_close():
    check = changes.read_comparisons("分别核到哪", [CN, US], now=STAMP)
    assert check["research_use_only"] and not check["evidence"]
    assert check["status"] == "partial" and check["open_needs"][0]["text"] == US
    cn, us = check["research_evidence"]
    assert cn["as_of"]["observed_through"] == "2026-12-14"
    assert cn["facts"]["observation_state"] == "report_received"
    row = cn["facts"]["comparison"][0]
    assert [row[k]["above"] for k in ("prior", "same_prices", "first_close")] == [32, 33, 29]
    assert us["as_of"]["first_close_beijing"] == "2026-12-22T05:00:00+08:00"
    assert us["facts"]["observation_state"] == "waiting"
    assert all("first_close" not in r for r in us["facts"]["comparison"])
    row = us["facts"]["comparison"][2]
    assert row["prior"] == {"above": 50, "eligible": 99}
    assert row["same_prices"] == {"above": 53, "eligible": 98}
    assert row["membership_change_cn"] == "增加3.58个百分点"
    assert all(len(x["sources"]) == 2 for x in (cn, us))
    assert not any(term in json.dumps(check, ensure_ascii=False) for term in (
        "docs/", "report_sha", "permission_states", "/Users/", "file://", "configs/", "registry.json"
    ))


def test_time_and_registration_are_not_first_close_proof():
    before = datetime.fromisoformat("2026-12-19T00:00:00+08:00")
    assert not changes.read_comparisons("是哪天", [CN, US], now=before)["research_evidence"]
    after = datetime.fromisoformat("2026-12-22T05:00:01+08:00")
    record = changes.read_comparisons("收盘了吗", [US], now=after)
    assert record["status"] == "partial" and "已到" in record["open_needs"][0]["reason"]
    assert "first_close" not in record["research_evidence"][0]["facts"]["comparison"][0]


def test_new_registration_or_missing_article_is_not_public_approval(monkeypatch):
    pinned = changes._PUBLIC[CN]
    monkeypatch.setitem(changes._PUBLIC, CN, ("0"*64, *pinned[1:]))
    assert not changes.read_comparisons(CN, [CN], now=STAMP)["research_evidence"]
