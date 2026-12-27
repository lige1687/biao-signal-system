"""Unit tests for fifo_fee_calc.py and contract_diff_checker.py (2027 Fee Reform)."""
from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal
import json
from pathlib import Path

import pytest

from lei_signal.copilot import contract_diff_checker, fifo_fee_calc

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "fee_fifo"
BASELINE_PATH = REPO_ROOT / "docs" / "research" / "data" / "fee_reform_baseline_2026-12-25.json"


def test_json_csv_ledger_parity() -> None:
    lots_json = fifo_fee_calc.load_ledger(FIXTURE_DIR / "sample_ledger.json")
    lots_csv = fifo_fee_calc.load_ledger(FIXTURE_DIR / "sample_ledger.csv")
    assert len(lots_json) == len(lots_csv)
    assert lots_json == lots_csv


def test_exact_fifo_multi_lot_consumption_and_tier_split() -> None:
    lots = fifo_fee_calc.load_ledger(FIXTURE_DIR / "sample_ledger.json")
    res = fifo_fee_calc.simulate_fifo_sell(
        lots,
        account_id="alipay_otc",
        fund_code="007300",
        sell_date=date(2026, 12, 28),
        sell_shares=Decimal("5000"),
    )
    assert len(res["lots_consumed"]) == 2
    c1, c2 = res["lots_consumed"]
    assert c1["lot_id"] == "SEMI-A-01"
    assert c1["held_days"] == 363
    assert c1["redemption_rate_pct"] == 0.50
    assert c1["redemption_fee_yuan"] == pytest.approx(30.00, abs=1e-2)
    assert c2["lot_id"] == "SEMI-A-02"
    assert c2["held_days"] == 5
    assert c2["redemption_rate_pct"] == 1.50
    assert c2["redemption_fee_yuan"] == pytest.approx(22.50, abs=1e-2)
    assert res["redemption_fee_yuan"] == pytest.approx(52.50, abs=1e-2)
    assert len(res["cliff_wait_alerts"]) == 2
    assert res["cliff_wait_alerts"][0]["wait_days"] == 2
    assert res["cliff_wait_alerts"][1]["wait_days"] == 2


def test_statutory_grandfathering_lower_of_old_new_vs_post2027_lot() -> None:
    lots = fifo_fee_calc.load_ledger(FIXTURE_DIR / "sample_ledger.json")
    pre_c = fifo_fee_calc.PositionLot(
        lot_id="PRE-C-40D",
        account_id="alipay_otc",
        account_type="otc_distributor",
        fund_code="990002",
        fund_name="示例主动混合C",
        track="CN_ACTIVE_DEMO",
        share_class="C",
        fund_category="active_mixed",
        purchase_date=date(2026, 12, 1),
        shares=Decimal("2000"),
        unit_value=Decimal("1.00"),
        old_redemption_tiers=fifo_fee_calc.parse_tiers_spec("0:1.50;7:0.50;30:0.00"),
        new_redemption_tiers=fifo_fee_calc.parse_tiers_spec("0:1.50;7:1.00;30:0.50;180:0.00"),
    )
    r_pre, rule_pre, days_pre = fifo_fee_calc.effective_redemption_rate(pre_c, date(2027, 1, 10))
    assert days_pre == 40
    assert r_pre == Decimal("0.00")
    assert rule_pre == "post_2027_grandfather_lower_of_old_new"

    post_c = next(l for l in lots if l.lot_id == "ACTIVE-C-POST2027")
    r_15, rule_15, _ = fifo_fee_calc.effective_redemption_rate(post_c, date(2027, 1, 20))
    r_40, rule_40, _ = fifo_fee_calc.effective_redemption_rate(post_c, date(2027, 2, 14))
    assert r_15 == Decimal("1.00") and rule_15 == "post_2027_new_contract"
    assert r_40 == Decimal("0.50") and rule_40 == "post_2027_new_contract"


def test_hard_antipattern_c_to_same_fund_a_trap_and_late_dec_2026_split() -> None:
    lots = fifo_fee_calc.load_ledger(FIXTURE_DIR / "sample_ledger.json")
    base_c = next(l for l in lots if l.lot_id == "ACTIVE-C-240D")
    for held in (219, 228, 240, 365, 450):
        sell_dt = date.fromordinal(base_c.purchase_date.toordinal() + held)
        res = fifo_fee_calc.evaluate_c_to_same_fund_a_switch(base_c, sell_dt)
        assert res["verdict"] == "DO_NOT_SWITCH_SAME_FUND_A"
        assert res["anti_pattern_triggered"] == "ap-csrc-1y-c-to-a-fee-trap-20261224"

    # Late-Dec-2026 split test: purchased 2026-10-01, sold 2026-12-28 (held=88d < 219d).
    # Remaining 277 Y1 days = 4 days pre-2027 @ 0.40% + 273 days post-2027 @ 0.20% (not all 277d @ 0.40%!)
    late_dec_c = fifo_fee_calc.PositionLot(
        lot_id="LATE-DEC-C",
        account_id="alipay_otc",
        account_type="otc_distributor",
        fund_code="004348",
        fund_name="南方中证500联接C",
        track="CN_CSI500",
        share_class="C",
        fund_category="index",
        purchase_date=date(2026, 10, 1),
        shares=Decimal("10000"),
        unit_value=Decimal("1.00"),
        old_redemption_tiers=fifo_fee_calc.parse_tiers_spec("0:1.50;7:0.00"),
        new_redemption_tiers=fifo_fee_calc.parse_tiers_spec("0:1.50;7:0.00"),
        c_serv_old_pct=Decimal("0.40"),
        c_serv_new_pct=Decimal("0.20"),
        a_buy_1zhe_old_pct=Decimal("0.12"),
        a_buy_1zhe_new_pct=Decimal("0.03"),
    )
    res_split = fifo_fee_calc.evaluate_c_to_same_fund_a_switch(late_dec_c, date(2026, 12, 28))
    expected_rem_yuan = round(10000.0 * ((4 / 365) * 0.40 + (273 / 365) * 0.20) / 100.0, 2)
    assert res_split["max_remaining_c_service_fee_yuan"] == pytest.approx(expected_rem_yuan, abs=0.02)
    # Must be meaningfully smaller than the unsplit all-0.40% figure (¥30.36)
    assert res_split["max_remaining_c_service_fee_yuan"] < 16.0


def test_hard_antipattern_ap149_cliff_filter() -> None:
    lots = fifo_fee_calc.load_ledger(FIXTURE_DIR / "sample_ledger.json")
    hk_c = next(l for l in lots if l.lot_id == "HKTECH-C-25D")
    c_cross = fifo_fee_calc.evaluate_cliff_wait(hk_c, date(2026, 12, 28), hk_c.market_value)
    assert c_cross["wait_alert"] is True
    assert c_cross["wait_days"] == 4
    assert c_cross["target_date"] == "2027-01-01"

    hs_a = next(l for l in lots if l.lot_id == "HS300-A-720D")
    c_no_025 = fifo_fee_calc.evaluate_cliff_wait(
        hs_a,
        date(2026, 12, 27),
        hs_a.market_value,
        max_wait_days=60,
        min_fee_drop_pct=Decimal("0.10"),
    )
    assert c_no_025["wait_alert"] is False
    assert c_no_025["suppressed_by_ap149"] is True


def test_cross_account_sell_order_optimization() -> None:
    lots = fifo_fee_calc.load_ledger(FIXTURE_DIR / "sample_ledger.json")
    plan = fifo_fee_calc.plan_cross_account_sell(
        lots,
        track="CN_SEMI",
        target_amount_yuan=Decimal("9000"),
        sell_date=date(2026, 12, 28),
    )
    assert plan["legs"][0]["fund_code"] == "007301"
    assert plan["legs"][0]["gross_proceeds_yuan"] == pytest.approx(7250.0, abs=0.01)
    assert plan["optimal_total_exit_friction_yuan"] < 10.0


def test_contract_diff_checker_detects_2027_amendments() -> None:
    assert BASELINE_PATH.is_file()
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    simulated = copy.deepcopy(baseline)
    simulated["as_of_date"] = "2027-01-02"
    f110 = simulated["funds"]["110020"]
    f110["fees"]["sub_std_pct"] = 0.30
    f110["fees"]["sub_disc_pct"] = 0.03
    f110["fees"]["free_redemption_days"] = 7
    f110["amendment"]["status"] = "FULL_FEE_REFORM_AMENDED"
    f110["amendment"]["full_fee_reform_notices"].append(
        {
            "date": "2026-12-30",
            "id": "AN20261230SIMULATED",
            "title": "易方达基金管理有限公司关于旗下部分基金调整销售费用并修改基金合同的公告",
            "pdf_url": "https://pdf.dfcfw.com/pdf/H2_AN20261230SIMULATED_1.pdf",
            "source": "eastmoney_jjgg",
        }
    )
    diff = contract_diff_checker.diff_snapshots(baseline, simulated)
    assert diff["changed_count"] == 1
    assert diff["newly_amended_codes"] == ["110020"]
    assert "110020" not in diff["still_pending_otc_codes"]
