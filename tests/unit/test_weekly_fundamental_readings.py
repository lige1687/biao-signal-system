"""Keep financial trends tied to adjacent, comparable periods and the original disclosure."""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from lei_signal.public_events import capex, manufacturing_orders, weekly_readings


NOW = datetime(2026, 12, 3, 18, 30, tzinfo=ZoneInfo("Asia/Shanghai"))


def test_weekly_editor_keeps_issuer_evidence_out_of_the_market_series_list():
    def release(url, source, title, evidence_type=""):
        return {"url": url, "source": source, "title": title, "evidence_type": evidence_type}

    items = [
        release("earnings", "FactSet", "S&P 500 Earnings Season Update", "机构盈利统计"),
        release("policy", "fed", "美联储议息会议正式声明"),
        release("memory", "集邦咨询", "Global DRAM Industry Revenue Rises", "机构原始调查"),
        release("top-five", "集邦咨询", "Global Top Five NAND Flash Suppliers’ Combined Revenue Rose", "机构原始调查"),
        release("vendor-study", "集邦咨询", "One Vendor Posts Quarterly Revenue Growth", "机构原始调查"),
        release("fab", "德州仪器", "厂房开产", "公司投产公告"),
        release("vendor", "博通", "AI 收入增加", "公司业绩公告"),
        release("platform", "谷歌", "大客户调整算力采购协议", "公司业绩公告"),
        release("supplier", "marvell", "单季业绩"),
    ]
    bundle = {"events": items}
    weekly_readings.attach_editorial_review(bundle)
    result = bundle["weekly_editor"]
    assert result["market_releases"] == ["earnings", "policy", "memory", "top-five"]
    assert result["verify_industry_impact"] == ["vendor-study", "fab", "vendor", "platform", "supplier"]
    assert "先作旁证" in bundle["events"][-1]["weekly_use"] and "weekly_use" not in items[-1]
    empty = {"events": []}
    weekly_readings.attach_editorial_review(empty)
    assert empty["weekly_editor"]["market_releases"] == []
    assert result["limit"] == 3


def cash_filings():
    def row(start, end, filed, fy, fp, number, value):
        accession = f"0001193125-{filed[2:4]}-{number:06d}"
        return {"start": start, "end": end, "filed": filed, "fy": fy, "fp": fp, "val": value,
                "accn": accession, "form": "10-K" if fp == "FY" else "10-Q"}
    return [
        row("2026-07-01", "2026-09-30", "2026-10-28", 2027, "Q1", 1, 39367),
        row("2025-07-01", "2025-09-30", "2026-10-28", 2027, "Q1", 1, 19394),
        row("2025-07-01", "2025-09-30", "2025-10-29", 2026, "Q1", 2, 19394),
        row("2025-07-01", "2026-06-30", "2026-07-29", 2026, "FY", 3, 115948),
        row("2024-07-01", "2025-06-30", "2026-07-29", 2026, "FY", 3, 64551),
        row("2025-07-01", "2026-03-31", "2026-04-29", 2026, "Q3", 4, 80146),
        row("2024-07-01", "2025-03-31", "2026-04-29", 2026, "Q3", 4, 47472),
        row("2026-01-01", "2026-03-31", "2026-04-29", 2026, "Q3", 4, 30876),
        row("2024-07-01", "2025-06-30", "2025-07-30", 2025, "FY", 5, 64551),
        row("2024-07-01", "2025-03-31", "2025-04-30", 2025, "Q3", 6, 47472),
    ]


def cash_result(rows, now=NOW):
    payload = {"cik": 789019, "taxonomy": "us-gaap", "tag": capex.TAG, "units": {"USD": rows}}
    return capex.parse_capex(json.dumps(payload), now)


def test_cash_trend_survives_fiscal_year_end_without_comparing_a_year_to_a_quarter():
    rows = cash_filings()
    facts = cash_result(rows)
    assert [r["value_usd"] for r in facts["quarter_history"]] == [30876, 35802, 39367]
    assert [round(r["qoq_pct"]) for r in facts["quarter_history"][1:]] == [16, 10]
    assert facts["direction"] == "连续两个季度上升" and facts["yoy_pct"] == 102.99
    assert "nine_month_url" in facts["quarter_history"][1]
    june = cash_result(rows, NOW.replace(month=8))
    assert (june["value_usd"], june["prior_value_usd"], june["prior_original_value_usd"]) == (35802, 17079, 17079)
    assert june["prior_comparison_nine_month_url"]
    missing = cash_result([r for r in rows if r["val"] != 80146])
    assert len(missing["quarter_history"]) == 1 and "缺少" in missing["direction"]
    # Missing the adjacent quarter cannot turn March and September into one comparison.
    assert missing["prior_value_usd"] == 19394


def test_old_capex_is_context_and_a_fresh_filing_enters_only_once():
    facts = {**cash_result(cash_filings()), "status": "已核对申报"}
    sector = {"buyer_capex": facts}
    fn = weekly_readings.with_company_readings
    assert fn([], sector, "2026-11-27", "2026-12-03") == []
    fresh = fn([], sector, "2026-10-27", "2026-11-02")
    assert len(fresh) == 1 and "连续两个季度" in fresh[0]["fundamental_reading"]["conclusion"]
    assert fn(fresh, sector, "2026-10-27", "2026-11-02") == fresh
    assert fn([], {"buyer_capex": {**facts, "status": "本次未核实"}}, "2026-10-27", "2026-11-02") == []


def test_manufacturing_conclusion_uses_orders_and_production_from_the_same_table():
    item = {"title": "2026年11月中国采购经理指数运行情况", "date": "2026-11-30"}
    heads = [("", "PMI", ""), manufacturing_orders.COMPONENTS]
    data = [("2026年9月", "50.1", "51.7", "50.5", "48.2", "48.4", "50.1"),
            ("2026年10月", "49.3", "49.8", "49.4", "48.4", "48.4", "50.2"),
            ("2026年11月", "49.4", "50.5", "49.4", "47.8", "48.3", "50.1")]
    def original(rows):
        table = "".join("<tr>" + "".join(f"<td>{x}</td>" for x in row) + "</tr>" for row in [*heads, *rows])
        return (f'<meta name="ArticleTitle" content="{item["title"]}"><meta name="PubDate" content="2026/11/30 09:30">'
                '<table><tr><td>商务活动</td><td>新订单</td></tr></table>' + f"<table>{table}</table>").encode()
    result = manufacturing_orders.survey_reading(original(data), item, NOW)
    assert result["conclusion"] == "制造业生产转入扩张区间，新订单近2个月均处于收缩区间。"
    assert [r["new_orders"] for r in result["history"]] == [50.5, 49.4, 49.4]
    gapped = manufacturing_orders.survey_reading(original([data[0], data[2]]), item, NOW)
    assert len(gapped["history"]) == 1 and "转入" not in gapped["conclusion"]
    with pytest.raises(ValueError):
        manufacturing_orders.survey_reading(original(data), {**item, "date": "2026-11-29"}, NOW)
