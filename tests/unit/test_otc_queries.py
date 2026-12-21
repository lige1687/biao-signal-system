"""Regression cases for the public query, its freshness bounds and channel attribution."""

import json
from datetime import datetime, timedelta

import pytest

from lei_signal.copilot.otc_questions import collect_terms
from lei_signal.fundamentals.otc_disclosures import REVIEWED, check_filing, company_quote
from lei_signal.fundamentals.otc_quotes import lookup
from lei_signal.fundamentals.otc_search import eligible, question, select
from lei_signal.fundamentals.otc_sources import CN, PublicPages, _filings

NOW = datetime(2026, 12, 21, 11, 10, tzinfo=CN)


def notice(code="000834", day="2026-11-27"):
    key = REVIEWED[code].filing
    return {
        "title": "调整大额申购公告",
        "date": day,
        "url": f"https://pdf.dfcfw.com/pdf/H2_{key}_1.pdf",
    }


def html(code="000834", cap="5元"):
    return f"""
      <title>大成纳斯达克100联接A({code})基金费率 _ 天天基金网</title>
      <div class="boxitem"><h4>交易状态</h4><table>
      <tr><td>申购状态</td><td>开放申购</td><td>定投状态</td><td>支持</td></tr></table></div>
      <div class="boxitem"><h4>申购与赎回金额</h4><table>
      <tr><td>申购起点</td><td>5元</td><td>定投起点</td><td>5元</td>
      <td>日累计申购限额</td><td>{cap}</td></tr></table></div>
      <div class="boxitem"><h4>申购费率（后端）</h4><table>
      <tbody><tr><td>---</td><td>2.00%</td></tr></tbody></table></div>
      <div class="boxitem"><h4>申购费率（前端）</h4><table>
      <tbody><tr><td>小于50万元</td><td>1.20% | 0.12%</td></tr>
      <tr><td>大于等于50万元</td><td>0.80% | 0.08%</td></tr></tbody></table></div>
    """


def test_query_preserves_only_unambiguous_context_and_money():
    prev = "易方达沪深300联接A在天天基金定投1,000元，限额和费率呢"
    q = question("那好买呢？", prev)
    assert (q.amount, q.dca, q.channels, q.share) == (1000, True, ("好买基金",), "A")
    names = {
        "007339": "易方达沪深300ETF联接C",
        "110020": "易方达沪深300ETF联接A",
        "110021": "易方达沪深300增强A",
        "000051": "华夏沪深300ETF联接A",
    }
    assert select(q, names, {})[0] == ["110020"]
    assert question("那换C类费率呢？", "000834基金限额").gap
    assert question("场外基金000834、008971限额和费率").codes == ("000834", "008971")
    assert question("基金000834 008971限额").codes == ("000834", "008971")
    assert question("基金000001申购100000元，费率多少").codes == ("000001",)
    assert question("场外基金每次买2.5万元，限额如何").amount == 25000
    assert question("场外基金000834定投50元和200元").gap
    assert question("基金000834买10美元的申购费").gap
    assert question("中证A500场外基金限额").share == ""
    assert question("刷新天天基金000834最新限额").refresh
    assert question("刷新", "天天基金000834限额").refresh
    assert not question("不定投，场外基金000834限额").dca
    assert question("天天基金000834费率").refresh is False
    assert question("那定投10元呢？", "天天基金000834限额和费率").amount == 10
    assert question("场外基金哪里不限额？", "纳斯达克最近能定投吗").subject.startswith("纳斯达克")
    assert question("基金000834直销、天天、好买限额").channels == ("天天基金", "好买基金", "直销")


@pytest.mark.parametrize(
    "other",
    [
        "纳斯达克最近能定投吗",
        "场内ETF512480的佣金和费率",
        "上周场外基金定投限额",
        "我的持仓基金申购费",
        "不要查基金限额",
        "纯场内ETF申购费率",
        "中美大盘复盘",
        "去年基金000834申购费率",
        "天天基金000834历史限额",
        "半导体买入时机",
    ],
)
def test_other_routes_unchanged(other):
    assert question(other) is None


def test_name_matching_excludes_listed_foreign_and_nonretail():
    names = {
        "000834": "大成纳斯达克100ETF联接(QDII)A",
        "021000": "南方纳斯达克100指数发起(QDII)I",
        "030178": "天弘纳斯达克100指数发起(QDII)T",
        "000055": "广发纳指100ETF联接美元A",
        "513100": "国泰纳斯达克100ETF",
        "123456": "某纳斯达克100等权指数A",
    }
    selection, count, _ = select(question("纳指场外申购限额"), names, {})
    assert set(selection) == {"000834", "021000"} and count == 2
    assert not eligible("某基金（后端）")
    assert select(question("华夏成长混合基金限额"), {"000001": "华夏成长混合"}, {})[0] == ["000001"]


def test_daily_cache_recalculates_tiers_and_never_replays_expired_data(tmp_path):
    calls = []

    def fetch(k, c):
        calls.append((k, c))
        return html(c)

    def read(minutes, loader, amount=5, force=False):
        reader = PublicPages(
            now=NOW + timedelta(minutes=minutes), root=tmp_path, refresh=force, download=loader
        )
        return reader.read("tt", "000834", amount=amount)

    def offline(*_):
        raise OSError("offline")

    first = read(0, fetch)
    assert first.data["fees"]["discount"] == "0.12%"
    assert read(10, offline, 500_000).data["fees"]["discount"] == "0.08%"
    assert read(12, offline, force=True).data is None
    assert read(15, offline).data is None
    assert read(-1, offline).data is None
    assert read(16, lambda k, c: html(c, "10元")).data["cap_yuan"] == 10
    assert len(calls) == 1
    last_minute = datetime(2026, 12, 21, 23, 59, tzinfo=CN)
    PublicPages(now=last_minute, root=tmp_path, download=fetch).read("tt", "000834")
    new_day = PublicPages(now=last_minute + timedelta(minutes=2), root=tmp_path, download=offline)
    assert new_day.read("tt", "000834").data is None
    with pytest.raises(ValueError):
        new_day.read("tt", "../000834")


def test_announcement_expiration_and_wrong_page():
    event = notice()
    today = "2026-12-21"
    assert check_filing("000834", [event], today)["direct"] == 50
    assert check_filing("000834", [event], "2026-11-28")["hold"]
    assert check_filing("000834", None, today)["hold"]
    later = {
        "date": "2026-12-21",
        "title": "节假日暂停申购公告",
        "url": "https://pdf.dfcfw.com/pdf/H2_AN9999_1.pdf",
    }
    assert check_filing("000834", [later, event], today)["hold"]
    change = check_filing("017641", [notice("017641", "2026-12-18")], today)
    assert company_quote("017641", change, None)["state"] == "suspended"
    assert change["agency"] == 1
    entry = {
        "ID": "AN123",
        "TITLE": "调整申购",
        "PUBLISHDATEDesc": "2026-12-20",
        "FUNDCODE": "000834",
    }
    body = {"ErrCode": 0, "TotalCount": 1, "Data": [entry]}
    assert json.loads(_filings(json.dumps(body), "000834"))[0]["title"] == "调整申购"
    with pytest.raises(ValueError):
        _filings(json.dumps(body), "008971")
    with pytest.raises(ValueError):
        _filings(json.dumps({**body, "TotalCount": 4}), "000834")


def test_official_and_distributor_must_not_mix(tmp_path):
    calls = []

    def source(kind, code):
        calls.append((kind, code))
        return html(code) if kind == "tt" else json.dumps([notice(code)])

    def ask(text, **extra):
        reader = PublicPages(now=NOW, root=tmp_path, download=source)
        return collect_terms({"question": text, **extra}, reader=reader)

    question_text = "场外基金000834直销和天天基金每天定投50元，限额和费率呢"
    assert not ask(question_text, known_at="2026-12-18")["evidence"]
    assert not calls
    assert not ask("沪深300场外基金000834限额和费率")["evidence"]
    facts = ask(question_text)["evidence"][0]["facts"]
    direct, agency = facts["funds"][0]["channels"]
    assert direct["daily_cap_yuan"] == 50 and agency["daily_cap_yuan"] == 5
    assert agency["purchase_fee_offer"] == "0.12%" and "purchase_fee_offer" not in direct
    assert "超过" in agency["check"]
    alipay = ask("支付宝呢", previous_question=question_text)
    assert alipay["status"] == "partial"
    assert not alipay["evidence"][0]["facts"]["funds"][0]["channels"]
    assert all(c == "000834" for _, c in calls)


@pytest.mark.parametrize("stale_page", ["无限额", "500元"])
def test_conflicting_or_changed_rules_cannot_approve_purchase(stale_page, tmp_path):
    def response(kind, code):
        return html(code, stale_page) if kind == "tt" else json.dumps([notice(code)])

    reader = PublicPages(now=NOW, root=tmp_path, download=response)
    q = question("000834天天基金限额和申购费")
    out = lookup(q, reader=reader)["funds"][0]["channels"][0]
    assert out["conflict"] and not out["explicitly_unlimited"]
    assert out["daily_cap_yuan"] is None
    reader = PublicPages(
        now=NOW + timedelta(hours=1),
        root=tmp_path,
        download=lambda k, c: html(c) if k == "tt" else "bad data",
    )
    changed = lookup(q, reader=reader)["funds"][0]["channels"][0]
    assert changed["daily_cap_yuan"] is None and "待核" in changed["check"]
