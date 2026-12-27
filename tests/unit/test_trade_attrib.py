"""Unit & end-to-end tests for lei_signal.copilot.trade_attrib (Top 7)."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from lei_signal.copilot import trade_attrib as ta

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "trade_attrib"


def test_alipay_and_broker_csv_import_and_dedup(tmp_path: Path) -> None:
    store = ta.LedgerStore(tmp_path)
    alipay_recs = ta.parse_trade_file(FIXTURE_DIR / "sample_alipay.csv")
    broker_recs = ta.parse_trade_file(FIXTURE_DIR / "sample_broker.csv")
    assert len(alipay_recs) == 6
    assert len(broker_recs) == 9
    assert all(r.channel == "alipay_otc" for r in alipay_recs)
    assert all(r.channel == "broker_etf" for r in broker_recs)

    mrf_buys = [r for r in alipay_recs if r.code == "968022"]
    assert all(r.after_cutoff_1500 for r in mrf_buys)
    cn_otc = [r for r in alipay_recs if r.code == "004881"]
    assert all(not r.after_cutoff_1500 for r in cn_otc)

    s1 = store.upsert_trades(alipay_recs + broker_recs)
    assert s1["inserted"] == 15 and s1["skipped_duplicates"] == 0
    s2 = store.upsert_trades(alipay_recs + broker_recs)
    assert s2["inserted"] == 0 and s2["skipped_duplicates"] == 15
    assert len(store.load_all()) == 15


def test_gbk_tsv_and_json_batch_import(tmp_path: Path) -> None:
    tsv_path = tmp_path / "broker_gbk.tsv"
    tsv_text = (
        "成交日期\t证券代码\t证券名称\t买卖标志\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t过户费\t发生金额\n"
        "20260512\tSH510300\t沪深300ETF\t买入\t2000\t4.500\t¥9,000.00\t5.00\t0.00\t0.09\t-9005.09\n"
    )
    tsv_path.write_bytes(tsv_text.encode("gb18030"))
    recs = ta.parse_trade_file(tsv_path)
    assert len(recs) == 1
    assert recs[0].code == "510300"
    assert recs[0].explicit_fee_rmb == Decimal("5.09")
    assert recs[0].cash_flow_rmb == Decimal("-9005.09")

    j_path = tmp_path / "batch.json"
    j_path.write_text(
        json.dumps(
            {
                "trades": [
                    {
                        "trade_date": "2026-06-15",
                        "code": "513650.SS",
                        "side": "buy",
                        "channel": "broker_etf",
                        "shares": 1000,
                        "price": 1.918,
                        "amount": 1918.00,
                        "fee": 5.00,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    jrecs = ta.parse_trade_file(j_path)
    assert len(jrecs) == 1 and jrecs[0].cash_flow_rmb == Decimal("-1923.00")


def test_cli_module_import_and_add_latency_gates(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    t0 = time.perf_counter()
    p_imp = subprocess.run(
        [
            sys.executable,
            "-m",
            "lei_signal.copilot.trade_attrib",
            "import",
            str(FIXTURE_DIR / "sample_alipay.csv"),
            str(FIXTURE_DIR / "sample_broker.csv"),
            "--ledger-dir",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert time.perf_counter() - t0 < 3.0
    assert json.loads(p_imp.stdout)["inserted"] == 15

    t1 = time.perf_counter()
    p_add = subprocess.run(
        [
            sys.executable,
            "-m",
            "lei_signal.copilot.trade_attrib",
            "add",
            "--date",
            "2026-06-15",
            "--code",
            "513650",
            "--side",
            "buy",
            "--rmb",
            "5000",
            "--price",
            "1.918",
            "--fee",
            "5",
            "--channel",
            "broker_etf",
            "--ledger-dir",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert time.perf_counter() - t1 < 5.0
    add_out = json.loads(p_add.stdout)
    assert add_out["inserted"] == 1
    assert add_out["cash_flow_rmb"] == "-5000.00"
    assert add_out["trade_value_rmb"] == "4995.00"


def test_privacy_denylist_blocks_private_paths() -> None:
    for bad in (
        Path("/tmp/personal_actions.json"),
        Path("/tmp/private-reviews/test.json"),
        Path("/tmp/portfolio_holdings.csv"),
        Path("/tmp/fund_trades.csv"),
    ):
        with pytest.raises(PermissionError):
            ta._assert_public_path(bad)


def test_exact_xirr_and_synthetic_0_01_reconciliation() -> None:
    r = ta.compute_xirr([(date(2025, 1, 1), -10000.0), (date(2026, 1, 1), 11000.0)])
    assert r == pytest.approx(0.10, abs=1e-6)

    prices = {
        "513100": {"2025-01-02": 2.0, "2025-06-02": 2.4, "2025-09-01": 1.8, "2026-01-02": 2.2},
        "510300": {"2025-01-02": 4.0, "2025-06-02": 4.2, "2025-09-01": 4.0, "2026-01-02": 4.4},
        "968022": {"2025-06-02": 10.0, "2025-06-04": 10.5, "2025-06-09": 10.5, "2025-06-20": 11.0, "2026-01-02": 12.0},
    }
    fair_navs = {"513100": {"2025-01-02": 1.8, "2026-01-02": 2.0}}
    resolver = ta.PublicMarketResolver(custom_prices=prices, custom_fair_navs=fair_navs, custom_official_navs=fair_navs)

    trades = [
        ta.TradeRecord(
            trade_id="t1", trade_date="2025-01-02", trade_time="", confirm_date="2025-01-02",
            after_cutoff_1500=False, code="513100", name="NDX", side="buy", channel="broker_etf",
            account_id="B1", shares=Decimal("1000"), fill_price=Decimal("2.0000"),
            trade_value_rmb=Decimal("2000.00"), explicit_fee_rmb=Decimal("5.00"), cash_flow_rmb=Decimal("-2005.00"),
        ),
        ta.TradeRecord(
            trade_id="t2", trade_date="2025-06-02", trade_time="15:30:00", confirm_date="2025-06-04",
            after_cutoff_1500=True, code="968022", name="MRF", side="buy", channel="alipay_otc",
            account_id="A1", shares=Decimal("200"), fill_price=Decimal("10.5000"),
            trade_value_rmb=Decimal("2100.00"), explicit_fee_rmb=Decimal("0.00"), cash_flow_rmb=Decimal("-2100.00"),
        ),
        ta.TradeRecord(
            trade_id="t3", trade_date="2025-06-09", trade_time="14:00:00", confirm_date="2025-06-09",
            after_cutoff_1500=False, code="968022", name="MRF", side="sell", channel="alipay_otc",
            account_id="A1", shares=Decimal("100"), fill_price=Decimal("10.5000"),
            trade_value_rmb=Decimal("1050.00"), explicit_fee_rmb=Decimal("15.75"), cash_flow_rmb=Decimal("1034.25"),
        ),
        ta.TradeRecord(
            trade_id="t4", trade_date="2025-06-20", trade_time="14:00:00", confirm_date="2025-06-20",
            after_cutoff_1500=False, code="968022", name="MRF", side="sell", channel="alipay_otc",
            account_id="A1", shares=Decimal("100"), fill_price=Decimal("11.0000"),
            trade_value_rmb=Decimal("1100.00"), explicit_fee_rmb=Decimal("5.50"), cash_flow_rmb=Decimal("1094.50"),
        ),
        ta.TradeRecord(
            trade_id="t5", trade_date="2025-09-01", trade_time="", confirm_date="2025-09-01",
            after_cutoff_1500=False, code="513100", name="NDX", side="dividend_cash", channel="broker_etf",
            account_id="B1", shares=Decimal("0"), fill_price=Decimal("0.0500"),
            trade_value_rmb=Decimal("50.00"), explicit_fee_rmb=Decimal("0.00"), cash_flow_rmb=Decimal("50.00"),
        ),
    ]
    res = ta.run_attribution(
        trades=trades,
        resolver=resolver,
        as_of_date="2026-01-02",
        benchmark_spec="510300",
        broker_rate_bps=Decimal("1.0"),
        fwd_obs_db=Path("/nonexistent/fwd.db"),
        strat_port_db=Path("/nonexistent/strat.sqlite"),
    )
    act = res["actual_portfolio"]
    assert act["net_pnl_rmb"] == "273.75"
    assert act["reconciliation_diff_rmb"] == "0.00"
    assert act["reconciliation_pass_0_01"] is True
    assert res["friction_leakage"]["explicit_cash_fees"]["min5_excess_drag_rmb"] == "4.80"
    assert res["friction_leakage"]["explicit_cash_fees"]["redemption_cliff_total_rmb"] == "21.25"
    assert res["friction_leakage"]["implicit_execution_slippage"]["qdii_premium_cost_causal_1500_rmb"] == "200.00"
    assert res["friction_leakage"]["implicit_execution_slippage"]["otc_transit_lag_cost_rmb"] == "100.00"
    assert res["low_sample_guard"]["triggered"] is True


def test_low_sample_noise_guard_all_four_quadrants() -> None:
    def make_n(n: int, start: date, step: int) -> list[ta.TradeRecord]:
        return [
            ta.TradeRecord(
                trade_id=f"g{i}",
                trade_date=(start + timedelta(days=i * step)).isoformat(),
                trade_time="",
                confirm_date=(start + timedelta(days=i * step)).isoformat(),
                after_cutoff_1500=False,
                code="510300",
                name="300",
                side="buy",
                channel="broker_etf",
                account_id="A",
                shares=Decimal("100"),
                fill_price=Decimal("4.0000"),
                trade_value_rmb=Decimal("400.00"),
                explicit_fee_rmb=Decimal("5.00"),
                cash_flow_rmb=Decimal("-405.00"),
            )
            for i in range(n)
        ]

    assert ta._build_low_sample_guard(make_n(5, date(2026, 10, 1), 10), "2026-12-23")["triggered"] is True
    assert ta._build_low_sample_guard(make_n(11, date(2026, 1, 1), 20), "2026-12-23")["triggered"] is True
    assert ta._build_low_sample_guard(make_n(12, date(2026, 9, 15), 5), "2026-12-23")["triggered"] is True
    q4 = ta._build_low_sample_guard(make_n(12, date(2026, 6, 26), 10), "2026-12-23")
    assert q4["portfolio_span_days"] == 180 and q4["trade_count"] == 12 and q4["triggered"] is False
