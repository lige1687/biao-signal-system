"""定投自动滚算、支付宝/基金E账户对账解析与现金流修复测算单元测试。"""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import sqlite3

import pytest

from lei_signal.portfolio import dca_rollup
from lei_signal.strategy_lab.plain_language_guard import (
    check_no_engineering_chatter,
    check_plain_chinese,
)


def _make_temp_db(tmp_path: Path) -> Path:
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
            tags TEXT,
            note TEXT,
            as_of TEXT,
            updated_at TEXT
        );
        CREATE TABLE portfolio_meta (
            key TEXT PRIMARY KEY,
            value TEXT,
            updated_at TEXT
        );
        """
    )
    conn.executemany(
        """
        INSERT INTO portfolio_holdings
            (holding_id, group_key, name, code, market_value, return_pct, tags, note, as_of, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, '', '', '2026-09-04', '2026-09-04')
        """,
        [
            ("h_ndx", "us_index", "广发纳斯达克100ETF联接(QDII)C", "006479", 10000.0, 5.0),
            ("h_semi", "cn_info", "国联安中证全指半导体ETF联接C", "007301", 6000.0, -3.0),
            ("h_metal", "cn_metal", "汇添富中证细分有色金属产业主题ETF联接C", None, 2000.0, 1.0),
            ("h_old", "us_tech_active", "富国全球科技互联网股票(QDII)C", "022184", 2000.0, 0.0),
        ],
    )
    conn.execute(
        "INSERT OR REPLACE INTO portfolio_meta (key, value, updated_at) VALUES ('as_of', '2026-09-04', '2026-09-04')"
    )
    conn.commit()
    conn.close()
    return db_path


def test_schedule_generation_and_plan_persistence(tmp_path: Path) -> None:
    plans_file = tmp_path / "dca_plans.json"
    empty = dca_rollup.load_dca_plans(plans_file)
    assert empty == {"schema_version": 1, "plans": [], "manual_trades": []}
    assert not plans_file.exists()

    plan = dca_rollup.register_dca_plan(
        code="006479",
        frequency="weekly:周四",
        amount_rmb=200.0,
        start_date="2026-09-07",
        fee_rate=0.0012,
        name="广发纳指100联接C",
        plans_path=plans_file,
    )
    assert plan["frequency"] == "weekly:thu"
    assert plans_file.is_file()

    parsed = dca_rollup.parse_manual_trade_line("2026-09-20 pause_dca 006479")
    assert parsed["action"] == "pause_dca"
    dca_rollup.record_manual_trade(
        trade_date=parsed["date"],
        action=parsed["action"],
        code=parsed["code"],
        plans_path=plans_file,
    )
    reloaded = dca_rollup.load_dca_plans(plans_file)
    assert reloaded["plans"][0]["paused_from"] == "2026-09-20"
    assert reloaded["plans"][0]["status"] == "paused"

    tds = [
        date(2026, 9, 7), date(2026, 9, 8), date(2026, 9, 9), date(2026, 9, 10), date(2026, 9, 11),
        date(2026, 9, 14), date(2026, 9, 16), date(2026, 9, 17), date(2026, 9, 18),
        date(2026, 9, 24),
    ]
    weekly = dca_rollup.generate_schedule_dates(
        "weekly:thu", date(2026, 9, 7), date(2026, 9, 30), paused_from=date(2026, 9, 20), trading_days=tds
    )
    assert weekly == [date(2026, 9, 10), date(2026, 9, 17)]

    monthly = dca_rollup.generate_schedule_dates(
        "monthly:15", date(2026, 9, 7), date(2026, 9, 30), trading_days=tds
    )
    assert monthly == [date(2026, 9, 16)]

    daily = dca_rollup.generate_schedule_dates(
        "daily_trading", date(2026, 9, 7), date(2026, 9, 10), trading_days=tds
    )
    assert daily == [date(2026, 9, 7), date(2026, 9, 8), date(2026, 9, 9), date(2026, 9, 10)]

    with pytest.raises(ValueError):
        dca_rollup.validate_frequency("yearly:1")


def test_rollup_portfolio_with_dca_fees_and_manual_trades() -> None:
    holdings = [
        {"holding_id": "h1", "code": "006479", "name": "广发纳指100联接C", "market_value": 1000.0, "as_of": "2026-09-04"},
        {"holding_id": "h2", "code": None, "name": "缺代码基金", "market_value": 500.0, "as_of": "2026-09-04"},
    ]
    navs = {
        "006479": {
            "2026-09-04": 1.00,
            "2026-09-10": 1.00,
            "2026-09-17": 1.25,
            "2026-09-24": 1.50,
            "2026-09-30": 1.20,
        },
        "510300": {
            "2026-09-15": 4.00,
            "2026-09-30": 4.40,
        },
    }
    plans = [
        {"code": "006479", "name": "广发纳指100联接C", "frequency": "weekly:thu", "amount_rmb": 100.0, "fee_rate": 0.0, "start_date": "2026-09-07"},
        {"code": "510300", "name": "沪深300ETF", "frequency": "monthly:15", "amount_rmb": 400.0, "fee_rate": 0.0, "start_date": "2026-09-15"},
    ]
    trades = [
        {"date": "2026-09-17", "action": "buy", "code": "006479", "amount_rmb": 250.0, "fee_rate": 0.0},
        {"date": "2026-09-20", "action": "pause_dca", "code": "006479"},
        {"date": "2026-09-24", "action": "sell", "code": "006479", "amount_rmb": 150.0, "fee_rate": 0.0},
    ]
    res = dca_rollup.rollup_portfolio(
        holdings=holdings,
        nav_series_by_code=navs,
        plans=plans,
        manual_trades=trades,
        as_of="2026-09-30",
    )
    ndx = next(x for x in res["items"] if x["code"] == "006479")
    assert ndx["dca_installments"] == 2
    assert ndx["dca_invested_rmb"] == 200.0
    assert ndx["dca_added_shares"] == 180.0
    assert ndx["manual_net_rmb"] == 100.0
    assert ndx["estimated_shares"] == 1280.0
    assert ndx["estimated_mv"] == 1536.0

    hs300 = next(x for x in res["items"] if x["code"] == "510300")
    assert hs300["dca_installments"] == 1
    assert hs300["estimated_shares"] == 100.0
    assert hs300["estimated_mv"] == 440.0

    assert res["total_estimated_mv"] == 2476.0
    assert check_plain_chinese(res["summary_cn"]) == []
    assert check_no_engineering_chatter(res["summary_cn"]) == []


def test_parse_statement_formats_and_reconcile_dry_run_vs_apply(tmp_path: Path) -> None:
    db_path = _make_temp_db(tmp_path)
    catalog = {
        "006479": "广发纳斯达克100ETF联接(QDII)C",
        "007301": "国联安中证全指半导体ETF联接C",
        "019165": "汇添富有色金属ETF联接C",
        "019164": "汇添富有色金属ETF联接A",
        "510300": "沪深300ETF华泰柏瑞",
    }

    csv_text = (
        "基金名称,持有金额,持有收益率\n"
        "广发纳斯达克100ETF联接(QDII)C,11200.50,+8.2%\n"
        "汇添富中证细分有色金属产业主题ETF联接C,2300.00,+4.5%\n"
        "未知测试基金Z,888.00,-1.0%\n"
    )
    rows_csv = dca_rollup.parse_statement(csv_text, catalog=catalog)
    by_name = {r["name"]: r for r in rows_csv}
    assert by_name["广发纳斯达克100ETF联接(QDII)C"]["code"] == "006479"
    assert by_name["汇添富中证细分有色金属产业主题ETF联接C"]["code"] == "019165"
    assert by_name["未知测试基金Z"]["code"] is None

    chinaclear_text = (
        "基金代码 基金名称 份额 净值 参考市值\n"
        "006479 广发纳斯达克100ETF联接(QDII)C 4000.00 2.00 8000.00\n"
        "006479 广发纳斯达克100ETF联接(QDII)C 1600.25 2.00 3200.50\n"
        "510300 沪深300ETF华泰柏瑞 1000.00 4.20 4200.00\n"
    )
    rows_cc = dca_rollup.parse_statement(chinaclear_text, catalog=catalog)
    cc_map = {r["code"]: r for r in rows_cc}
    assert cc_map["006479"]["market_value"] == 11200.5
    assert cc_map["006479"]["shares"] == 5600.25
    assert cc_map["006479"]["account_lines"] == 2
    assert cc_map["510300"]["market_value"] == 4200.0

    alipay_block = (
        "广发纳斯达克100ETF联接(QDII)C\n"
        "持有金额 11200.50\n"
        "持有收益率 +8.20%\n"
        "国联安中证全指半导体ETF联接C\n"
        "持有金额 6000.00\n"
    )
    rows_blk = dca_rollup.parse_statement(alipay_block, catalog=catalog)
    assert len(rows_blk) == 2

    rollup_mock = {"items": [{"code": "006479", "estimated_mv": 11000.0, "latest_nav": 2.0}]}
    diff = dca_rollup.reconcile_statement(rows_cc + [by_name["汇添富中证细分有色金属产业主题ETF联接C"]], db_path=db_path, rollup_result=rollup_mock)
    assert diff["dry_run"] is True
    assert len(diff["added"]) == 1 and diff["added"][0]["code"] == "510300"
    assert len(diff["changed"]) == 2
    assert len(diff["removed"]) == 2
    ch_ndx = next(x for x in diff["changed"] if x["code"] == "006479")
    assert ch_ndx["drift_vs_rollup_rmb"] == 200.5
    assert check_plain_chinese(diff["summary_cn"]) == []

    no_op = dca_rollup.apply_reconciliation(diff, db_path=db_path, as_of="2026-12-22", apply=False)
    assert no_op["applied"] is False
    assert dca_rollup.load_holdings_readonly(db_path)["as_of"] == "2026-09-04"

    applied = dca_rollup.apply_reconciliation(diff, db_path=db_path, as_of="2026-12-22", apply=True)
    assert applied["applied"] is True
    assert applied["updated_count"] == 2
    assert applied["added_count"] == 1
    after = dca_rollup.load_holdings_readonly(db_path)
    assert after["as_of"] == "2026-12-22"
    assert any(h["code"] == "510300" and h["market_value"] == 4200.0 for h in after["holdings"])


def test_rebalance_feasibility_math_and_cli(tmp_path: Path, monkeypatch, capsys) -> None:
    holdings = [
        {"group_key": "us_tech_active", "name": "美股科技", "market_value": 65500.0},
        {"group_key": "cn_info", "name": "A股半导体", "market_value": 29700.0},
        {"group_key": "hk_tech", "name": "恒生科技", "market_value": 4800.0},
    ]
    res = dca_rollup.compute_rebalance_feasibility(
        holdings=holdings,
        as_of="2026-09-04",
        reference_weights={"overseas": 0.50, "cn_sector": 0.20, "cn_broad": 0.25, "hk": 0.05},
        monthly_cash_rates_pct=(0.5, 1.0, 2.0),
        monthly_cash_rmb=5000.0,
        target_months=12,
    )
    assert res["total_mv"] == 100000.0
    assert res["overseas_zero_sell_inflow_min_rmb"] == 31000.0
    assert res["global_zero_sell_inflow_min_rmb"] == 48500.0
    assert res["binding_bucket"] == "cn_sector"

    s1 = next(s for s in res["scenarios"] if s["monthly_rate_pct"] == 1.0)
    assert s1["overseas_zero_sell_months"] == 31.0
    assert s1["global_zero_sell_months"] == 48.5
    assert s1["projected_total_after_t_rmb"] == 112000.0
    assert s1["overseas_staged_trim_rmb"] == 9500.0
    assert s1["total_staged_trim_rmb"] == 16800.0

    s_custom = next(s for s in res["scenarios"] if s["monthly_cash_rmb"] == 5000.0)
    assert s_custom["overseas_staged_trim_rmb"] == 0.0
    assert s_custom["total_staged_trim_rmb"] == 0.0

    assert "仅供数学参考，非强制配置" in res["rendered_text_cn"]
    assert check_plain_chinese(res["rendered_text_cn"]) == []
    assert check_no_engineering_chatter(res["rendered_text_cn"]) == []

    db_path = _make_temp_db(tmp_path)
    monkeypatch.setattr(dca_rollup, "sqlite_path", lambda: db_path)
    rc = dca_rollup.main([
        "rebalance-math",
        "--monthly-rmb", "1000",
        "--target-overseas-pct", "50",
        "--target-cn-broad-pct", "25",
        "--target-cn-sector-pct", "20",
        "--target-hk-pct", "5",
        "--json",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "ok"
    assert out["fund_count"] == 4
    assert out["buckets"]["overseas"]["reference_weight_pct"] == 50.0
    assert out["buckets"]["cn_broad"]["reference_weight_pct"] == 25.0
    assert out["buckets"]["cn_sector"]["reference_weight_pct"] == 20.0
    assert out["buckets"]["hk"]["reference_weight_pct"] == 5.0


def test_rebalance_math_cli_blank_weights_and_validation(tmp_path: Path, monkeypatch, capsys) -> None:
    db_path = _make_temp_db(tmp_path)
    monkeypatch.setattr(dca_rollup, "sqlite_path", lambda: db_path)

    rc_blank = dca_rollup.main(["rebalance-math", "--monthly-rmb", "1000", "--json"])
    assert rc_blank == 0
    cap = capsys.readouterr()
    assert cap.err == ""
    out_blank = json.loads(cap.out)
    assert out_blank["status"] == "no_reference_weights"
    assert out_blank["scenarios"] == []
    assert out_blank["overseas_zero_sell_inflow_min_rmb"] is None
    assert out_blank["global_zero_sell_inflow_min_rmb"] is None
    assert all(b["reference_weight_pct"] is None for b in out_blank["buckets"].values())
    assert "不生成减持金额测算" in out_blank["rendered_text_cn"]
    assert "需海外减" not in out_blank["rendered_text_cn"]
    assert check_plain_chinese(out_blank["rendered_text_cn"]) == []
    assert check_no_engineering_chatter(out_blank["rendered_text_cn"]) == []

    bad_argvs = [
        ["rebalance-math", "--target-overseas-pct", "50", "--json"],
        ["rebalance-math", "--target-cn-broad-pct", "25", "--json"],
        ["rebalance-math", "--target-overseas-pct", "50", "--target-cn-broad-pct", "25", "--target-cn-sector-pct", "20", "--json"],
        ["rebalance-math", "--target-overseas-pct", "50", "--target-cn-broad-pct", "25", "--target-cn-sector-pct", "20", "--target-hk-pct", "4", "--json"],
        ["rebalance-math", "--target-overseas-pct", "50", "--target-cn-broad-pct", "25", "--target-cn-sector-pct", "20", "--target-hk-pct", "6", "--json"],
        ["rebalance-math", "--target-overseas-pct", "55", "--target-cn-broad-pct", "25", "--target-cn-sector-pct", "25", "--target-hk-pct", "-5", "--json"],
        ["rebalance-math", "--target-overseas-pct", "nan", "--target-cn-broad-pct", "50", "--target-cn-sector-pct", "30", "--target-hk-pct", "20", "--json"],
        ["rebalance-math", "--target-overseas-pct", "inf", "--target-cn-broad-pct", "50", "--target-cn-sector-pct", "30", "--target-hk-pct", "20", "--json"],
    ]
    for argv in bad_argvs:
        rc_bad = dca_rollup.main(argv)
        assert rc_bad == 2, f"expected exit code 2 for {argv}"
        bad_cap = capsys.readouterr()
        assert bad_cap.out == ""
        assert "参数错误" in bad_cap.err

    rc_tol = dca_rollup.main([
        "rebalance-math",
        "--target-overseas-pct", "50",
        "--target-cn-broad-pct", "25",
        "--target-cn-sector-pct", "20",
        "--target-hk-pct", "5.4",
        "--json",
    ])
    assert rc_tol == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"


def test_gold_bucket_isolated_and_no_default_reference_weights() -> None:
    assert dca_rollup._bucket({"group_key": "cn_green_other", "code": "004253", "name": "国泰黄金ETF联接C"}) == "gold_other"
    assert dca_rollup._bucket({"group_key": "gold_other", "code": "999999", "name": "自定义贵金属配置"}) == "gold_other"

    holdings = [
        {"group_key": "us_tech_active", "code": "022184", "name": "富国全球科技互联网股票(QDII)C", "market_value": 20000.0},
        {"group_key": "cn_green_other", "code": "004253", "name": "国泰黄金ETF联接C", "market_value": 5000.0},
        {"group_key": "gold_other", "code": "999999", "name": "自定义贵金属配置", "market_value": 3000.0},
        {"group_key": "cn_info", "code": "001513", "name": "易方达信息产业混合A", "market_value": 15000.0},
    ]
    res = dca_rollup.compute_rebalance_feasibility(holdings=holdings, as_of="2026-12-24")
    assert res["status"] == "no_reference_weights"
    assert res["buckets"]["gold_other"]["market_value"] == 8000.0
    assert res["buckets"]["cn_sector"]["market_value"] == 15000.0
    assert res["scenarios"] == []
    assert res["overseas_zero_sell_inflow_min_rmb"] is None
    assert "不生成减持金额测算" in res["rendered_text_cn"]
    assert "需海外减" not in res["rendered_text_cn"]
    assert check_plain_chinese(res["rendered_text_cn"]) == []
