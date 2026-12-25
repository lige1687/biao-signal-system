"""海外与全球场外基金同口径折人民币基准对照与额度盘点单元测试。"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from lei_signal.copilot.overseas_otc_audit import (
    classify_overseas_holdings_profile,
    collect_overseas_otc_radar,
    compute_dual_window_benchmark_metrics,
    evaluate_overseas_benchmark_audit,
    is_overseas_fund,
    match_overseas_otc_question,
    parse_free_redemption_hint,
    render_radar_text,
)
from lei_signal.copilot.prebuy_guardrail import evaluate_prebuy_guardrail
from lei_signal.strategy_lab.plain_language_guard import (
    check_no_engineering_chatter,
    check_plain_chinese,
)


def _make_daily_series(
    start: date,
    end: date,
    *,
    crash_2022_depth: float = 0.0,
    total_growth: float = 1.0,
) -> dict[str, float]:
    out: dict[str, float] = {}
    days = (end - start).days
    for i in range(days + 1):
        d = start + timedelta(days=i)
        if d.weekday() >= 5:
            continue
        frac = i / max(days, 1)
        val = 1.0 * ((1.0 + total_growth) ** frac)
        if crash_2022_depth > 0 and date(2022, 1, 1) <= d <= date(2022, 12, 31):
            mid = (d - date(2022, 1, 1)).days / 365.0
            dip = 1.0 - crash_2022_depth * (1.0 - abs(2.0 * mid - 1.0))
            val *= dip
        out[d.isoformat()] = val
    return out


def test_parse_free_redemption_hint_and_overseas_detection() -> None:
    assert parse_free_redemption_hint(["小于7天: 1.50%", "大于等于180天: 0.00%"]) == (180, "满 180 天免赎回费")
    assert parse_free_redemption_hint(["大于等于1年，小于2年: 0.30%", "大于等于2年: 0.00%"]) == (730, "满 2 年免赎回费")
    assert parse_free_redemption_hint(["大于等于5年: 0.00%"]) == (1825, "满 5 年免赎回费")
    assert parse_free_redemption_hint([])[0] is None
    assert is_overseas_fund("519981") is True
    assert is_overseas_fund("270023") is True
    assert is_overseas_fund("016701") is True
    assert is_overseas_fund("110020", "易方达沪深300ETF联接A") is False


def test_classify_overseas_holdings_profile_separates_dispersed_tech_chips_and_drift() -> None:
    dispersed = classify_overseas_holdings_profile(
        [{"code": "META", "name": "Meta", "weight_pct": 1.9}, {"code": "TMO", "name": "赛默飞", "weight_pct": 1.1}],
        top_ten_weight_pct=12.04,
    )
    assert dispersed["profile_key"] == "broad_dispersed"
    assert dispersed["drift_warning_cn"] is None

    chips = classify_overseas_holdings_profile(
        [
            {"code": "AMD", "name": "超威半导体", "weight_pct": 5.4},
            {"code": "ASML", "name": "阿斯麦", "weight_pct": 4.2},
            {"code": "NVDA", "name": "英伟达", "weight_pct": 3.7},
            {"code": "LRCX", "name": "拉姆研究", "weight_pct": 3.5},
            {"code": "AMAT", "name": "应用材料", "weight_pct": 3.1},
            {"code": "MU", "name": "美光科技", "weight_pct": 3.0},
            {"code": "AMZN", "name": "亚马逊", "weight_pct": 4.0},
        ],
        top_ten_weight_pct=37.05,
    )
    assert chips["profile_key"] == "chip_hardware_heavy"
    assert chips["drift_warning_cn"] is not None

    big_tech = classify_overseas_holdings_profile(
        [
            {"code": "NVDA", "name": "英伟达", "weight_pct": 8.6},
            {"code": "AAPL", "name": "苹果", "weight_pct": 7.6},
            {"code": "MSFT", "name": "微软", "weight_pct": 6.1},
            {"code": "GOOGL", "name": "谷歌-A", "weight_pct": 6.0},
            {"code": "AMZN", "name": "亚马逊", "weight_pct": 5.3},
        ],
        top_ten_weight_pct=56.78,
    )
    assert big_tech["profile_key"] == "us_big_tech"

    drift = classify_overseas_holdings_profile(
        [
            {"code": "300454", "name": "深信服", "weight_pct": 9.6},
            {"code": "688256", "name": "寒武纪", "weight_pct": 7.1},
            {"code": "00268", "name": "金蝶国际", "weight_pct": 7.1},
            {"code": "KYMR", "name": "Kymera Therapeutics Inc", "weight_pct": 8.4},
        ],
        top_ten_weight_pct=55.0,
    )
    assert drift["profile_key"] == "cn_hk_or_pharma_drift"
    assert drift["drift_warning_cn"] is not None


def test_dual_window_metrics_catches_3y_underperformance_and_5y_bear_drag() -> None:
    end = date(2026, 12, 18)
    sp = _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.18, total_growth=0.95)
    nd = _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.28, total_growth=1.22)
    bear_drag_fund = _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.49, total_growth=0.64)
    m_drag = compute_dual_window_benchmark_metrics(bear_drag_fund, sp, nd, today=end)
    assert m_drag["status"] == "checked"
    assert m_drag["windows"]["full_cycle_5y"]["includes_2022_bear"] is True
    assert m_drag["windows"]["full_cycle_5y"]["fund"]["max_drawdown_pct"] < -40.0
    assert "落后标普 500" in m_drag["verdict_cn"]

    weak_recent_fund = _make_daily_series(date(2023, 3, 15), end, crash_2022_depth=0.0, total_growth=0.40)
    for dt_k in list(weak_recent_fund):
        if "2026-09-01" <= dt_k <= "2026-11-15":
            weak_recent_fund[dt_k] *= 0.72
    m_weak = compute_dual_window_benchmark_metrics(weak_recent_fund, sp, nd, today=end)
    assert "未完整经历 2022 年美股熊市" in m_weak["verdict_cn"]
    assert "同时落后标普 500 与纳指 100" in m_weak["verdict_cn"]


def test_question_matching_covers_real_user_prompts_without_hijacking_cn_or_switch() -> None:
    m1 = match_overseas_otc_question("看起来最近标普等权指数可以入手吗， 519981， 看起来每天200块有")
    assert m1 is not None and m1["codes"] == ["519981"] and m1["amount_yuan"] == 200.0
    assert match_overseas_otc_question("那我想买美股指数宽基，或者替代品，或者主动基金，全球类型的，有哪些优质基金？") is not None
    assert match_overseas_otc_question("场外的主要宽基纳斯达克类的没额度了哇是吧") is not None
    assert match_overseas_otc_question("沪深300和创业板现在适合入场吗") is None
    assert match_overseas_otc_question("帮我算一下我的持仓把001513换基成270023多久回本") is None


def test_radar_and_prebuy_guardrail_integration_pass_plain_language_guard(tmp_path: Path) -> None:
    end = date(2026, 12, 18)
    sp = _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.18, total_growth=0.95)
    nd = _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.28, total_growth=1.22)
    bench = {"basis_cn": "含分红折人民币", "includes_dividends": True, "sp500_rmb": sp, "ndx100_rmb": nd}

    fake_tt = {
        "050025": {"code": "050025", "name": "博时标普500联接A", "state": "suspended", "status_cn": "暂停申购", "daily_cap_yuan": 100.0, "explicitly_unlimited": False, "dca_supported": False, "annual_run_pct": 0.80, "free_redemption_days": 7, "free_redemption_cn": "满 7 天免赎回费"},
        "016452": {"code": "016452", "name": "南方纳斯达克100A", "state": "limited", "status_cn": "限大额", "daily_cap_yuan": 10.0, "explicitly_unlimited": False, "dca_supported": True, "annual_run_pct": 0.65, "free_redemption_days": 7, "free_redemption_cn": "满 7 天免赎回费"},
        "519981": {"code": "519981", "name": "长信标普100等权重增强", "state": "limited", "status_cn": "限大额", "daily_cap_yuan": 500.0, "explicitly_unlimited": False, "dca_supported": True, "annual_run_pct": 1.30, "free_redemption_days": 1825, "free_redemption_cn": "满 5 年免赎回费"},
        "270023": {"code": "270023", "name": "广发全球精选人民币A", "state": "limited", "status_cn": "限大额", "daily_cap_yuan": 20000.0, "explicitly_unlimited": False, "dca_supported": True, "annual_run_pct": 1.40, "free_redemption_days": 730, "free_redemption_cn": "满 2 年免赎回费"},
        "012535": {"code": "012535", "name": "万家全球成长一年持有A", "state": "open", "status_cn": "开放申购", "daily_cap_yuan": None, "explicitly_unlimited": True, "dca_supported": True, "annual_run_pct": 1.40, "free_redemption_days": 365, "free_redemption_cn": "满 1 年免赎回费"},
    }
    fake_top10 = {
        "519981": {"report_date": "2026-09-30", "top_ten_weight_pct": 12.04, "items": [{"code": "META", "name": "Meta", "weight_pct": 1.98}]},
        "270023": {"report_date": "2026-09-30", "top_ten_weight_pct": 37.05, "items": [{"code": "AMD", "name": "超威半导体", "weight_pct": 5.4}, {"code": "ASML", "name": "阿斯麦", "weight_pct": 4.2}, {"code": "NVDA", "name": "英伟达", "weight_pct": 3.7}, {"code": "LRCX", "name": "拉姆研究", "weight_pct": 3.5}, {"code": "AMAT", "name": "应用材料", "weight_pct": 3.1}, {"code": "MU", "name": "美光科技", "weight_pct": 3.0}]},
        "012535": {"report_date": "2026-09-30", "top_ten_weight_pct": 52.0, "items": [{"code": "300454", "name": "深信服", "weight_pct": 9.6}, {"code": "688256", "name": "寒武纪", "weight_pct": 7.1}, {"code": "00268", "name": "金蝶国际", "weight_pct": 7.1}]},
    }
    radar = collect_overseas_otc_radar(
        {"question": "那我想买美股指数宽基，或者替代品，或者主动基金，全球类型的，有哪些优质基金？"},
        live_fetch=False,
        today=date(2026, 12, 22),
        tiantian_loader=lambda c: fake_tt.get(c),
        top10_loader=lambda c: fake_top10.get(c, {"report_date": None, "top_ten_weight_pct": None, "items": []}),
        fund_series_loader=lambda _c: _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.20, total_growth=0.70),
        benchmark_loader=lambda: bench,
        premium_summary_loader=lambda: "美股跨境基金全部溢价超2%。",
    )
    facts = radar["evidence"][0]["facts"]
    assert facts["standard_sp500_otc"]["suspended_count"] == 1
    assert facts["standard_nasdaq100_otc"]["max_daily_cap_yuan"] == 10.0
    assert [x["code"] for x in facts["buyable_alternatives"]] == ["519981", "270023"]
    assert [x["code"] for x in facts["pseudo_global_drift_alerts"]] == ["012535"]
    text = render_radar_text(radar)
    assert check_plain_chinese(text) == []
    assert check_no_engineering_chatter(text) == []

    db_path = tmp_path / "lab.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        "CREATE TABLE portfolio_holdings (holding_id TEXT PRIMARY KEY, group_key TEXT, name TEXT, code TEXT, market_value REAL, return_pct REAL, tags TEXT, note TEXT, as_of TEXT, updated_at TEXT);"
        "CREATE TABLE portfolio_fund_top10 (holding_id TEXT, report_quarter TEXT, report_date TEXT, stock_code TEXT, stock_name TEXT, market TEXT, weight_pct REAL);"
        "CREATE TABLE portfolio_meta (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);"
    )
    conn.execute("INSERT INTO portfolio_meta VALUES ('as_of', '2026-12-20', '2026-12-20')")
    conn.commit()
    conn.close()
    feeder_path = tmp_path / "feeders.json"
    feeder_path.write_text('{"schema_version": 1, "feeders": {}}', encoding="utf-8")

    audit_270023 = evaluate_overseas_benchmark_audit(
        "270023",
        live_fetch=False,
        today=date(2026, 12, 22),
        tiantian_loader=lambda c: fake_tt.get(c),
        top10_loader=lambda c: fake_top10.get(c),
        fund_series_loader=lambda _c: _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.49, total_growth=0.64),
        benchmark_loader=lambda: bench,
    )
    g = evaluate_prebuy_guardrail(
        "270023",
        1000.0,
        dca=True,
        db_path=db_path,
        cache_dir=tmp_path / "cache",
        feeder_catalog_path=feeder_path,
        today=date(2026, 12, 22),
        live_fetch=False,
        top10_fetcher=lambda _c: None,
        joint_risk_evaluator=lambda **_kw: {"status": "unmapped", "summary_cn": ""},
        overseas_auditor=lambda **_kw: audit_270023,
    )
    assert g["checks"]["overseas_benchmark_audit"]["holdings_profile"]["profile_key"] == "chip_hardware_heavy"
    assert "6. 海外同口径基准对照与重仓去伪：" in g["rendered_text_cn"]
    assert any("海外基金重仓风格提醒" in w for w in g["warnings"])
    assert check_plain_chinese(g["rendered_text_cn"]) == []
    assert check_no_engineering_chatter(g["rendered_text_cn"]) == []


def test_alipay_boundary_notice_and_dca_certainty_gate_offline() -> None:
    end = date(2026, 12, 18)
    sp = _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.18, total_growth=0.95)
    nd = _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.28, total_growth=1.22)
    bench = {"basis_cn": "含分红折人民币", "includes_dividends": True, "sp500_rmb": sp, "ndx100_rmb": nd}

    fake_tt = {
        "050025": {
            "code": "050025",
            "name": "博时标普500联接A",
            "state": "suspended",
            "status_cn": "暂停申购",
            "daily_cap_yuan": 100.0,
            "explicitly_unlimited": False,
            "dca_supported": True,
            "annual_run_pct": 0.80,
            "free_redemption_days": 7,
            "free_redemption_cn": "满 7 天免赎回费",
        },
        "007721": {
            "code": "007721",
            "name": "天弘标普500A",
            "state": "limited",
            "status_cn": "限大额",
            "daily_cap_yuan": 50.0,
            "explicitly_unlimited": False,
            "dca_supported": None,
            "annual_run_pct": 0.70,
            "free_redemption_days": 7,
            "free_redemption_cn": "满 7 天免赎回费",
        },
        "016452": {
            "code": "016452",
            "name": "南方纳斯达克100A",
            "state": "limited",
            "status_cn": "限大额",
            "daily_cap_yuan": 10.0,
            "explicitly_unlimited": False,
            "dca_supported": False,
            "annual_run_pct": 0.65,
            "free_redemption_days": 7,
            "free_redemption_cn": "满 7 天免赎回费",
        },
        "019172": {
            "code": "019172",
            "name": "摩根纳斯达克100A",
            "state": "limited",
            "status_cn": "限大额",
            "daily_cap_yuan": 100.0,
            "explicitly_unlimited": False,
            "dca_supported": True,
            "annual_run_pct": 0.75,
            "free_redemption_days": 7,
            "free_redemption_cn": "满 7 天免赎回费",
        },
        "519981": {
            "code": "519981",
            "name": "长信标普100等权重增强",
            "state": "limited",
            "status_cn": "限大额",
            "daily_cap_yuan": 500.0,
            "explicitly_unlimited": False,
            "dca_supported": None,
            "annual_run_pct": 1.30,
            "free_redemption_days": 1825,
            "free_redemption_cn": "满 5 年免赎回费",
        },
        "270023": {
            "code": "270023",
            "name": "广发全球精选人民币A",
            "state": "limited",
            "status_cn": "限大额",
            "daily_cap_yuan": 20000.0,
            "explicitly_unlimited": False,
            "dca_supported": True,
            "annual_run_pct": 1.40,
            "free_redemption_days": 730,
            "free_redemption_cn": "满 2 年免赎回费",
        },
        "017436": {
            "code": "017436",
            "name": "华宝纳斯达克精选A",
            "state": "limited",
            "status_cn": "限大额",
            "daily_cap_yuan": 100.0,
            "explicitly_unlimited": False,
            "dca_supported": False,
            "annual_run_pct": 1.40,
            "free_redemption_days": 7,
            "free_redemption_cn": "满 7 天免赎回费",
        },
    }
    fake_top10 = {
        "519981": {"report_date": "2026-09-30", "top_ten_weight_pct": 12.04, "items": [{"code": "META", "name": "Meta", "weight_pct": 1.98}]},
        "270023": {"report_date": "2026-09-30", "top_ten_weight_pct": 20.0, "items": [{"code": "MSFT", "name": "微软", "weight_pct": 3.0}]},
        "017436": {"report_date": "2026-09-30", "top_ten_weight_pct": 20.0, "items": [{"code": "AAPL", "name": "苹果", "weight_pct": 3.0}]},
        "050025": {"report_date": "2026-09-30", "top_ten_weight_pct": 15.0, "items": [{"code": "MSFT", "name": "微软", "weight_pct": 2.5}]},
    }
    radar = collect_overseas_otc_radar(
        {"question": "请问 050025 和其他美股场外替代基金还能买吗"},
        live_fetch=False,
        today=date(2026, 12, 22),
        tiantian_loader=lambda c: fake_tt.get(c),
        top10_loader=lambda c: fake_top10.get(c, {"report_date": None, "top_ten_weight_pct": None, "items": []}),
        fund_series_loader=lambda _c: _make_daily_series(date(2021, 5, 14), end, crash_2022_depth=0.20, total_growth=0.70),
        benchmark_loader=lambda: bench,
        premium_summary_loader=lambda: "美股跨境基金全部溢价超2%。",
    )
    facts = radar["evidence"][0]["facts"]

    expected_notice = "第三方销售页或基金公司直销限额不等同于支付宝实时可买额度，实盘下单前须以支付宝确认页为准"
    assert expected_notice in facts["announcement_boundary_cn"]
    assert expected_notice in radar["evidence"][0]["limitations"][0]

    sp_open = {x["code"]: x for x in facts["standard_sp500_otc"]["open_items"]}
    assert sp_open["007721"]["dca_supported"] is None
    assert sp_open["007721"]["dca_certainty_state"] == "uncertain"
    assert sp_open["007721"]["dca_certainty_cn"] == "无法确认定投"

    nd_open = {x["code"]: x for x in facts["standard_nasdaq100_otc"]["open_items"]}
    assert nd_open["016452"]["dca_certainty_state"] == "confirmed_restricted"
    assert nd_open["016452"]["dca_certainty_cn"] == "暂停或不可定投"
    assert nd_open["019172"]["dca_certainty_state"] == "confirmed_dca"
    assert nd_open["019172"]["dca_certainty_cn"] == "可定投"

    alts = {x["code"]: x for x in facts["buyable_alternatives"]}
    assert alts["519981"]["dca_certainty_state"] == "uncertain"
    assert alts["519981"]["dca_certainty_cn"] == "无法确认定投"
    assert alts["270023"]["dca_certainty_state"] == "confirmed_dca"
    assert alts["270023"]["dca_certainty_cn"] == "可定投"
    assert alts["017436"]["dca_certainty_state"] == "confirmed_restricted"
    assert alts["017436"]["dca_certainty_cn"] == "暂停或不可定投"
    assert alts["050025"]["dca_certainty_state"] == "confirmed_restricted"
    assert alts["050025"]["dca_certainty_cn"] == "暂停或不可定投"

    text = render_radar_text(radar)
    assert expected_notice in text
    assert "无法确认定投" in text
    line_519981 = next(line for line in text.splitlines() if "519981" in line)
    assert "无法确认定投" in line_519981
    assert "｜可定投" not in line_519981
    assert "定投状态：可定投" not in line_519981
    line_sp500 = next(line for line in text.splitlines() if line.startswith("标准场外标普500："))
    assert "无法确认定投 1 只" in line_sp500
    assert "可定投 1 只" not in line_sp500
    assert check_plain_chinese(text) == []
    assert check_no_engineering_chatter(text) == []

    fallback_text = render_radar_text({"evidence": [{"facts": {"checked_on": "2026-12-22", "standard_sp500_otc": {}, "standard_nasdaq100_otc": {}, "buyable_alternatives": []}}]})
    assert expected_notice in fallback_text
    assert check_plain_chinese(fallback_text) == []
    assert check_no_engineering_chatter(fallback_text) == []
