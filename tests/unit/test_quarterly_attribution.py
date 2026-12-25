"""季度三路人民币扣费归因台账与大白话播报单元测试。"""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3

import pytest

from lei_signal.portfolio.quarterly_attribution import (
    ARM_KEYS,
    compute_quarterly_attribution,
    load_quarterly_holdings_snapshot,
    render_quarterly_attribution_text,
)
from lei_signal.strategy_lab.plain_language_guard import (
    check_no_engineering_chatter,
    check_plain_chinese,
)


def _make_temp_lab_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "lab.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE portfolio_holdings (
            holding_id TEXT PRIMARY KEY,
            group_key TEXT,
            name TEXT,
            code TEXT,
            market_value REAL,
            return_pct REAL,
            as_of TEXT
        );
        CREATE TABLE portfolio_meta (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE portfolio_holdings_nav (
            holding_id TEXT PRIMARY KEY,
            code TEXT,
            implied_shares REAL,
            snapshot_nav REAL,
            snapshot_nav_date TEXT,
            latest_nav REAL,
            latest_nav_date TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO portfolio_holdings VALUES ('h1', 'us_index', '广发纳斯达克100ETF联接C', '006479', 10000.0, 5.0, '2026-12-24')"
    )
    conn.execute(
        "INSERT INTO portfolio_holdings_nav VALUES ('h1', '006479', 4000.0, 2.5, '2026-12-24', 2.52, '2026-12-25')"
    )
    conn.execute("INSERT INTO portfolio_meta VALUES ('as_of', '2026-12-24')")
    conn.commit()
    conn.close()
    return db_path


def test_complete_three_way_attribution_with_fees_dividends_fx_and_mdd() -> None:
    """验证同一现金流下三路归因：费用、分红、汇率、最大回撤、少赚幅度、耗时与维持原计划日志均精确成立。"""
    # 场景设计（2026-Q4: 2026-10-01 至 2026-12-31）：
    # 期初人民币 10,000；2026-11-16 同一天投入 +5,000 元 -> 三路净投入同为 15,000.00 元。
    # 1) actual_account:
    #    - 期初持有 022184（人民币）10,000 元；2026-10-20 发生 -15% 回撤（1.00 -> 0.85 -> 0.90）。
    #    - 2026-11-16 存入 5,000 元后全部从 022184 卖出并买入 US_ETF（美元，换仓卖出费 0.5%，买入费 0.2%），
    #      叠加年化 0.40% 服务费与 2026-12-31 一次性扣费 20 元。
    # 2) original_plan:
    #    - 100% 持有/定投 US_ETF（美元），享受美元升值（7.00 -> 7.20）+ 每份 0.10 美元分红（12-15，汇率 7.15），无折腾。
    # 3) fixed_broad_index:
    #    - 50% US_ETF（美元）+ 50% CN_300（人民币），期间平稳上涨，12-15 各自按份额分红。
    navs = {
        "022184": {
            "2026-10-01": 1.00,
            "2026-10-20": 0.85,
            "2026-11-16": 0.90,
            "2026-12-31": 0.92,
        },
        "US_ETF": {
            "2026-10-01": 10.00,
            "2026-10-20": 9.50,
            "2026-11-16": 10.50,
            "2026-12-15": 10.80,
            "2026-12-31": 11.00,
        },
        "CN_300": {
            "2026-10-01": 4.00,
            "2026-10-20": 3.88,
            "2026-11-16": 4.10,
            "2026-12-15": 4.16,
            "2026-12-31": 4.20,
        },
    }
    fx = {
        "USD_RMB": {
            "2026-10-01": 7.00,
            "2026-10-20": 7.00,
            "2026-11-16": 7.10,
            "2026-12-15": 7.15,
            "2026-12-31": 7.20,
        }
    }

    res = compute_quarterly_attribution(
        start_date="2026-10-01",
        end_date="2026-12-31",
        actual_opening_holdings=[{"code": "022184", "shares": 10000.0}],
        cashflows=[{"date": "2026-11-16", "amount_rmb": 5000.0}],
        actual_trades=[
            {
                "date": "2026-11-16",
                "action": "switch",
                "from_code": "022184",
                "to_code": "US_ETF",
                "sell_all": True,
                "sell_fee_rate": 0.005,
                "buy_fee_rate": 0.002,
                "time_cost_minutes": 35,
            },
            {
                "date": "2026-11-16",
                "action": "buy",
                "code": "US_ETF",
                "amount_rmb": 5000.0,
                "fee_rmb": 10.0,
                "time_cost_minutes": 10,
            },
        ],
        original_plan_weights={"US_ETF": 1.0},
        broad_index_weights={"US_ETF": 0.5, "CN_300": 0.5},
        nav_series_by_code=navs,
        currency_by_code={"US_ETF": "USD", "022184": "CNY", "CN_300": "CNY"},
        fx_series_by_pair=fx,
        dividends_per_share_by_code={"US_ETF": {"2026-12-15": 0.10}},
        fee_events=[{"date": "2026-12-31", "arm": "actual_account", "amount_rmb": 20.0}],
        annual_fee_rate_by_arm={"actual_account": {"022184": 0.004}},
        time_cost_minutes_by_arm={"original_plan": 10.0, "fixed_broad_index": 5.0},
    )

    assert res["status"] == "ok"
    assert res["quarter"] == "2026-Q4"
    assert res["opening_value_rmb"] == 10000.00
    assert res["net_invested_rmb"] == 15000.00

    # 手算核对 original_plan (100% US_ETF, 无交易费):
    # - 10-01 买 10000 / (10.00 * 7.00) = 142.85714286 份
    # - 11-16 买 5000 / (10.50 * 7.10) = 67.06908115 份 -> 合计 209.92622401 份
    # - 12-15 现金分红 = 209.92622401 * 0.10 * 7.15 = 150.09725 元
    # - 12-31 期末市值 = 209.92622401 * (11.00 * 7.20) + 150.09725 = 16626.157 + 150.097 = 16776.25 元
    orig = res["arms"]["original_plan"]
    assert orig["net_invested_rmb"] == 15000.00
    assert orig["total_dividends_rmb"] == pytest.approx(150.10, abs=0.02)
    assert orig["ending_value_rmb"] == pytest.approx(16776.25, abs=0.05)
    assert orig["net_pnl_rmb"] == pytest.approx(1776.25, abs=0.05)
    assert orig["return_pct"] == pytest.approx(11.84, abs=0.02)
    assert orig["max_drawdown_pct"] == pytest.approx(-5.00, abs=0.05)
    assert orig["time_cost_minutes"] == 10.0
    assert orig["excess_vs_original_rmb"] == 0.0

    # 手算核对 fixed_broad_index (50% US_ETF + 50% CN_300):
    # - US_ETF: 5000/70 + 2500/74.55 = 104.963112 份; 12-15 分红 75.05 元; 12-31 市值 8313.08 + 75.05 = 8388.13 元
    # - CN_300: 5000/4.00 + 2500/4.10 = 1859.7561 份; 12-31 市值 1859.7561 * 4.20 = 7810.98 元
    # - 合计 16199.10 元
    broad = res["arms"]["fixed_broad_index"]
    assert broad["net_invested_rmb"] == 15000.00
    assert broad["ending_value_rmb"] == pytest.approx(16199.10, abs=0.05)
    assert broad["net_pnl_rmb"] == pytest.approx(1199.10, abs=0.05)
    assert broad["excess_vs_broad_rmb"] == 0.0

    # 核对 actual_account 必含所有 9 个核心指标且精确反映 022184 回撤与换仓/服务费拖累
    actual = res["arms"]["actual_account"]
    expected_keys = {
        "net_invested_rmb",
        "ending_value_rmb",
        "net_pnl_rmb",
        "return_pct",
        "max_drawdown_pct",
        "missed_upside_pct",
        "time_cost_minutes",
        "excess_vs_original_rmb",
        "excess_vs_broad_rmb",
    }
    assert expected_keys <= set(actual.keys())
    assert actual["time_cost_minutes"] == 45.0  # 35 + 10
    assert actual["total_fees_rmb"] > 80.0  # 卖出45 + 买入~18 + 10 + 额外20 + 期间服务费
    assert actual["max_drawdown_pct"] <= -15.0  # 022184 在 10-20 发生 -15% 以上回撤
    assert actual["excess_vs_original_rmb"] == round(actual["ending_value_rmb"] - orig["ending_value_rmb"], 2)
    assert actual["excess_vs_broad_rmb"] == round(actual["ending_value_rmb"] - broad["ending_value_rmb"], 2)
    assert actual["excess_vs_original_rmb"] < 0
    assert actual["missed_upside_pct"] == round(orig["return_pct"] - actual["return_pct"], 2)
    assert orig["missed_upside_pct"] == 0.0

    # 核对 1 行维持原计划记录
    keep_log = res["keep_original_plan_log"]
    assert keep_log["date"] == "2026-12-31"
    assert keep_log["decision"] == "维持原计划"
    assert "原因" in keep_log["one_line_cn"]
    assert "缺口" in keep_log["one_line_cn"]
    assert "\n" not in keep_log["one_line_cn"]

    # 核对大白话门禁（零黑话、零工程流水）
    text = render_quarterly_attribution_text(res)
    assert check_plain_chinese(text) == []
    assert check_no_engineering_chatter(text) == []
    assert check_plain_chinese(keep_log["one_line_cn"]) == []


def test_keep_original_plan_triggers_adjust_when_original_lags_broad_by_over_3pp() -> None:
    """原定计划扣费后跑输固定宽基对照超过 3 个百分点时，记录应提示调整并仍通过大白话安检。"""
    navs = {
        "ACTIVE_BAD": {"2026-07-01": 1.00, "2026-09-30": 0.96},
        "BROAD_ETF": {"2026-07-01": 1.00, "2026-09-30": 1.02},
    }
    res = compute_quarterly_attribution(
        start_date="2026-07-01",
        end_date="2026-09-30",
        opening_value_rmb=10000.0,
        actual_weights={"ACTIVE_BAD": 1.0},
        original_plan_weights={"ACTIVE_BAD": 1.0},
        broad_index_weights={"BROAD_ETF": 1.0},
        cashflows=[],
        nav_series_by_code=navs,
    )
    assert res["status"] == "ok"
    assert res["quarter"] == "2026-Q3"
    assert res["keep_original_plan_log"]["decision"] == "调整"
    assert check_plain_chinese(res["rendered_text_cn"]) == []
    assert check_no_engineering_chatter(res["rendered_text_cn"]) == []


def test_incomplete_inputs_refusal_never_fabricates_attribution() -> None:
    """现金流日期/金额、期初市值、净值或外汇汇率缺失时，必须显式拒答并列出准确缺失字段。"""
    # 1. 缺少现金流日期、金额，以及部分标的配置
    res_cf = compute_quarterly_attribution(
        start_date="2026-10-01",
        end_date="2026-12-31",
        opening_value_rmb=None,
        original_plan_weights={"006479": 1.0},
        broad_index_weights=None,
        cashflows=[{"date": "", "amount_rmb": None}],
        nav_series_by_code={"006479": {"2026-10-01": 1.0}},
    )
    assert res_cf["status"] == "incomplete_inputs"
    assert res_cf["arms"] == {}
    assert res_cf["keep_original_plan_log"] is None
    assert "opening_value_rmb" in res_cf["missing_fields"]
    assert "broad_index_weights" in res_cf["missing_fields"]
    assert "cashflows[0].date" in res_cf["missing_fields"]
    assert "cashflows[0].amount_rmb" in res_cf["missing_fields"]
    assert check_plain_chinese(res_cf["rendered_text_cn"]) == []
    assert check_no_engineering_chatter(res_cf["rendered_text_cn"]) == []

    # 2. 缺少期末净值（不能静默沿用过期净值编造结果）
    res_nav = compute_quarterly_attribution(
        start_date="2026-10-01",
        end_date="2026-12-31",
        opening_value_rmb=10000.0,
        actual_weights={"006479": 1.0},
        original_plan_weights={"006479": 1.0},
        broad_index_weights={"510300": 1.0},
        cashflows=[{"date": "2026-11-02", "amount_rmb": 1000.0}],
        nav_series_by_code={
            "006479": {"2026-10-01": 1.0, "2026-11-02": 1.02},  # 缺 2026-12-31
            "510300": {"2026-10-01": 4.0, "2026-11-02": 4.1, "2026-12-31": 4.2},
        },
    )
    assert res_nav["status"] == "incomplete_inputs"
    assert "nav_series_by_code.006479@2026-12-31" in res_nav["missing_fields"]

    # 3. 美元标的缺少汇率时必须拒答（不能按 1.0 硬算）
    res_fx = compute_quarterly_attribution(
        start_date="2026-10-01",
        end_date="2026-12-31",
        opening_value_rmb=10000.0,
        actual_weights={"US_FUND": 1.0},
        original_plan_weights={"US_FUND": 1.0},
        broad_index_weights={"US_FUND": 1.0},
        cashflows=[],
        nav_series_by_code={"US_FUND": {"2026-10-01": 10.0, "2026-12-31": 10.5}},
        currency_by_code={"US_FUND": "USD"},
        fx_series_by_pair={"USD_RMB": {"2026-10-01": 7.1}},  # 缺 2026-12-31
    )
    assert res_fx["status"] == "incomplete_inputs"
    assert "fx_series_by_pair.USD_RMB@2026-12-31" in res_fx["missing_fields"]
    assert check_plain_chinese(res_fx["rendered_text_cn"]) == []


def test_readonly_lab_db_snapshot_helper_and_file_size_cap(tmp_path: Path) -> None:
    """lab.db 只读快照读取绝不修改数据库，且源文件体积低于 75 KB 上限。"""
    db_path = _make_temp_lab_db(tmp_path)
    os.chmod(db_path, 0o444)
    try:
        snap = load_quarterly_holdings_snapshot(db_path)
        assert snap["ok"] is True
        assert snap["as_of"] == "2026-12-24"
        assert snap["holding_count"] == 1
        assert snap["total_market_value_rmb"] == 10000.00
        assert snap["has_cashflow_ledger"] is False
        assert snap["nav_series_by_code"]["006479"]["2026-12-25"] == 2.52
        assert check_plain_chinese(snap["missing_ledger_note_cn"]) == []
    finally:
        os.chmod(db_path, 0o644)

    missing_snap = load_quarterly_holdings_snapshot(tmp_path / "missing.db")
    assert missing_snap["ok"] is False
    assert missing_snap["has_cashflow_ledger"] is False

    src_file = Path(__file__).resolve().parents[2] / "src/lei_signal/portfolio/quarterly_attribution.py"
    assert src_file.stat().st_size <= 75_000
    assert sorted(ARM_KEYS) == ["actual_account", "fixed_broad_index", "original_plan"]


def test_partial_withdrawal_dividend_reinvest_and_holiday_staleness() -> None:
    """验证中途赎回出金（负现金流）、分红再投资与跨节假日净值容忍窗口。"""
    navs = {
        "FUND_A": {"2026-10-01": 1.00, "2026-11-10": 1.10, "2026-12-30": 1.21},
        "BROAD": {"2026-10-01": 1.00, "2026-11-10": 1.05, "2026-12-30": 1.10},
    }
    res = compute_quarterly_attribution(
        start_date="2026-10-01",
        end_date="2026-12-31",  # 12-31 无新净值，依赖 max_nav_staleness_days=2 回看 12-30
        actual_opening_holdings=[{"code": "FUND_A", "value_rmb": 10000.0}],
        actual_weights={"FUND_A": 1.0},
        original_plan_weights={"FUND_A": 1.0},
        broad_index_weights={"BROAD": 1.0},
        cashflows=[{"date": "2026-11-10", "amount_rmb": 2200.0, "action": "withdrawal"}],
        nav_series_by_code=navs,
        dividend_events=[{"date": "2026-11-10", "arm": "all", "code": "FUND_A", "amount_rmb": 110.0}],
        reinvest_dividends=True,
        max_nav_staleness_days=2,
        time_cost_minutes_by_arm={"actual_account": 15, "original_plan": 15, "fixed_broad_index": 5},
    )
    assert res["status"] == "ok"
    assert res["net_invested_rmb"] == 7800.00  # 10,000 - 2,200
    orig = res["arms"]["original_plan"]
    # 10-01: 10000 份; 11-10 分红 110 元按 1.10 再投 -> +100 份 -> 10100 份; 出金 2200 元按 1.10 卖 2000 份 -> 剩 8100 份
    # 12-31 (用 12-30 净值 1.21): 8100 * 1.21 = 9801.00 元; 净盈亏 9801 - 7800 = +2001.00 元
    assert orig["ending_value_rmb"] == pytest.approx(9801.00, abs=0.02)
    assert orig["net_pnl_rmb"] == pytest.approx(2001.00, abs=0.02)
    assert orig["max_drawdown_pct"] == 0.0  # 出金不应被误算为回撤
    assert check_plain_chinese(res["rendered_text_cn"]) == []


def test_same_day_explicit_sell_and_withdrawal_avoids_double_liquidation() -> None:
    """同一天既有显式卖出又有出金现金流时，应先用卖出回款支付出金，不得重复按比例强卖持仓。"""
    navs = {
        "A": {"2026-10-01": 1.0, "2026-11-01": 1.0, "2026-12-31": 1.2},
        "B": {"2026-10-01": 1.0, "2026-11-01": 1.0, "2026-12-31": 1.0},
    }
    res = compute_quarterly_attribution(
        start_date="2026-10-01",
        end_date="2026-12-31",
        actual_opening_holdings=[{"code": "A", "shares": 5000.0}, {"code": "B", "shares": 5000.0}],
        cashflows=[{"date": "2026-11-01", "amount_rmb": -2000.0}],
        actual_trades=[{"date": "2026-11-01", "action": "sell", "code": "A", "amount_rmb": 2000.0}],
        original_plan_weights={"A": 0.5, "B": 0.5},
        broad_index_weights={"A": 0.5, "B": 0.5},
        nav_series_by_code=navs,
    )
    assert res["status"] == "ok"
    actual = res["arms"]["actual_account"]
    assert actual["ending_shares"] == {"A": 3000.0, "B": 5000.0}
    assert actual["ending_cash_rmb"] == 0.0
    assert actual["ending_value_rmb"] == 8600.0


def test_partial_sell_plus_larger_withdrawal_and_surplus_sell_withdrawal() -> None:
    """验证部分卖出+更大出金只对剩余缺口按比例赎回，以及全额卖出大于出金时保留剩余现金。"""
    navs = {
        "A": {"2026-10-01": 1.0, "2026-11-01": 1.0, "2026-12-31": 1.0},
        "B": {"2026-10-01": 1.0, "2026-11-01": 1.0, "2026-12-31": 1.0},
    }
    # 1) 部分卖出 A 1,000 元 + 当日出金 2,800 元：先扣 1,000 现金，再从剩余 9,000 元中按 1,800/9,000 = 20% 赎回
    res_partial = compute_quarterly_attribution(
        start_date="2026-10-01",
        end_date="2026-12-31",
        actual_opening_holdings=[{"code": "A", "shares": 5000.0}, {"code": "B", "shares": 5000.0}],
        cashflows=[{"date": "2026-11-01", "amount_rmb": -2800.0}],
        actual_trades=[{"date": "2026-11-01", "action": "sell", "code": "A", "amount_rmb": 1000.0}],
        original_plan_weights={"A": 0.5, "B": 0.5},
        broad_index_weights={"A": 0.5, "B": 0.5},
        nav_series_by_code=navs,
    )
    assert res_partial["status"] == "ok"
    actual_p = res_partial["arms"]["actual_account"]
    assert actual_p["ending_shares"] == {"A": 3200.0, "B": 4000.0}
    assert actual_p["ending_cash_rmb"] == 0.0
    assert actual_p["ending_value_rmb"] == 7200.0

    # 2) 清仓 A 得 5,000 元 + 当日出金 2,000 元：不触碰 B，保留 3,000 元现金
    res_surplus = compute_quarterly_attribution(
        start_date="2026-10-01",
        end_date="2026-12-31",
        actual_opening_holdings=[{"code": "A", "shares": 5000.0}, {"code": "B", "shares": 5000.0}],
        cashflows=[{"date": "2026-11-01", "amount_rmb": -2000.0}],
        actual_trades=[{"date": "2026-11-01", "action": "sell", "code": "A", "sell_all": True}],
        original_plan_weights={"A": 0.5, "B": 0.5},
        broad_index_weights={"A": 0.5, "B": 0.5},
        nav_series_by_code=navs,
    )
    assert res_surplus["status"] == "ok"
    actual_s = res_surplus["arms"]["actual_account"]
    assert actual_s["ending_shares"] == {"B": 5000.0}
    assert actual_s["ending_cash_rmb"] == 3000.0
    assert actual_s["ending_value_rmb"] == 8000.0



