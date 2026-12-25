"""节后美股场外额度与低溢价执行雷达的离线单元测试。"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
import io
import json
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import requests
import urllib.request

from lei_signal.copilot import overseas_execution_radar as radar
from lei_signal.fundamentals.fund_switch_breakeven import (
    PublicFundFeeProfile,
    RedemptionTier,
    SubscriptionTier,
)
from lei_signal.strategy_lab.plain_language_guard import (
    check_no_engineering_chatter,
    check_plain_chinese,
)

_CN = ZoneInfo("Asia/Shanghai")


@pytest.fixture(autouse=True)
def _block_all_external_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """确保全部单元测试严格离线，不触碰任何外网请求。"""
    def _deny(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("离线单元测试禁止发起外网请求")

    monkeypatch.setattr(urllib.request, "urlopen", _deny)
    monkeypatch.setattr(requests.Session, "get", _deny)
    monkeypatch.setattr(requests, "get", _deny)


def _snap(
    code: str,
    name: str,
    *,
    state: str = "limited",
    cap: float | None = 100.0,
    unlimited: bool = False,
    disc: str | None = "0.10%",
    std: str | None = "1.00%",
    run_pct: float | None = 0.75,
    free_days: int | None = 7,
    free_cn: str = "满 7 天免赎回费",
    minimum: float | None = 10.0,
    dca: bool | None = True,
) -> dict[str, Any]:
    status_map = {
        "open": "开放申购",
        "limited": "限大额",
        "suspended": "暂停申购",
        "unknown": "开放情况未核实",
        "not_sold": "未代销",
    }
    return {
        "code": code,
        "name": name,
        "state": state,
        "status_cn": status_map[state],
        "daily_cap_yuan": cap,
        "explicitly_unlimited": unlimited,
        "dca_supported": dca,
        "minimum_yuan": minimum,
        "purchase_fee_offer": disc,
        "standard_purchase_fee": std,
        "annual_run_pct": run_pct,
        "redemption_rows": [],
        "free_redemption_days": free_days,
        "free_redemption_cn": free_cn,
        "source_url": f"https://fundf10.eastmoney.com/jjfl_{code}.html",
    }


def _prem_row(
    code: str,
    name: str,
    index_group: str,
    *,
    price: float,
    nav: float,
    prem: float | None,
    quote_date: str = "2026-12-24",
    nav_date: str = "2026-12-22",
    lag_td: int = 2,
    adj: float | None = None,
    certainty_state: str = "confirmed_over_limit",
    certainty_cn: str = "确定超限",
) -> dict[str, Any]:
    return {
        "code": code,
        "name": name,
        "index_group": index_group,
        "market_price": price,
        "quote_date": quote_date,
        "official_nav": nav,
        "nav_date": nav_date,
        "premium_pct": prem,
        "adjusted_premium_pct": prem if adj is None else adj,
        "certainty_state": certainty_state,
        "certainty_cn": certainty_cn,
        "uncertainty_band_pct": 2.12 if lag_td > 0 else 0.0,
        "premium_low_pct": (prem - 2.12) if prem is not None else None,
        "premium_high_pct": (prem + 2.12) if prem is not None else None,
        "overnight_delta_pct": None,
        "nav_lag": nav_date < quote_date,
        "nav_lag_days": (date.fromisoformat(quote_date) - date.fromisoformat(nav_date)).days,
        "nav_lag_trading_days": lag_td,
        "subscribe_status": "场内买入",
        "note_cn": "按最新披露净值测算参考溢价。",
    }


def _sample_premium_doc(
    *,
    quote_date: str = "2026-12-24",
    nav_date: str = "2026-12-22",
    sp500_prems: tuple[float, float, float] = (1.50, 2.60, 10.07),
    ndx_prems: tuple[float, float, float, float] = (1.95, 2.80, 3.01, 18.50),
) -> dict[str, Any]:
    return {
        "reference_date": quote_date,
        "errors": [],
        "items": [
            _prem_row("513500", "标普500ETF博时", "标普500", price=2.50, nav=2.27, prem=sp500_prems[2], quote_date=quote_date, nav_date=nav_date),
            _prem_row("159655", "标普ETF华夏", "标普500", price=1.85, nav=1.80, prem=sp500_prems[1], quote_date=quote_date, nav_date=nav_date, certainty_state="uncertain", certainty_cn="无法确认"),
            _prem_row("513650", "标普500ETF南方", "标普500", price=1.80, nav=1.77, prem=sp500_prems[0], quote_date=quote_date, nav_date=nav_date, certainty_state="confirmed_within_limit", certainty_cn="确定未超限"),
            _prem_row("513100", "纳指ETF国泰", "纳指100", price=2.20, nav=1.86, prem=ndx_prems[3], quote_date=quote_date, nav_date=nav_date),
            _prem_row("159941", "纳指ETF广发", "纳指100", price=1.60, nav=1.55, prem=ndx_prems[2], quote_date=quote_date, nav_date=nav_date),
            _prem_row("513300", "纳斯达克ETF华夏", "纳指100", price=2.36, nav=2.30, prem=ndx_prems[1], quote_date=quote_date, nav_date=nav_date, certainty_state="uncertain", certainty_cn="无法确认"),
            _prem_row("513110", "纳指ETF华泰柏瑞", "纳指100", price=2.15, nav=2.11, prem=ndx_prems[0], quote_date=quote_date, nav_date=nav_date, certainty_state="confirmed_within_limit", certainty_cn="确定未超限"),
        ],
    }


def _all_suspended_mock(*, drop_539001: bool = False) -> dict[str, dict[str, Any]]:
    data: dict[str, dict[str, Any]] = {
        "050025": _snap("050025", "博时标普500联接A", state="suspended", cap=100.0, disc="0.12%", std="1.20%", run_pct=0.80, free_days=1095, free_cn="满 1095 天免赎回费"),
        "007721": _snap("007721", "天弘标普500A", state="suspended", cap=100.0, disc="0.10%", std="1.00%", run_pct=0.80, free_days=365, free_cn="满 365 天免赎回费"),
        "018064": _snap("018064", "华夏标普500联接A", state="suspended", cap=100.0, disc="0.12%", std="1.20%", run_pct=0.75, free_days=7, free_cn="满 7 天免赎回费"),
        "017641": _snap("017641", "摩根标普500A", state="suspended", cap=1.0, disc="0.12%", std="1.20%", run_pct=0.65, free_days=730, free_cn="满 730 天免赎回费", minimum=10.0),
        "017028": _snap("017028", "国泰标普500联接A", state="suspended", cap=10000.0, disc="0.10%", std="1.00%", run_pct=0.75, free_days=7, free_cn="满 7 天免赎回费"),
        "161125": _snap("161125", "易方达标普500A", state="suspended", cap=10.0, disc="0.12%", std="1.20%", run_pct=1.00, free_days=730, free_cn="满 730 天免赎回费"),
        "015299": _snap("015299", "华夏纳斯达克100联接A", state="suspended", cap=100.0, disc="0.12%", std="1.20%", run_pct=0.80, free_days=7, free_cn="满 7 天免赎回费"),
        "016055": _snap("016055", "博时纳斯达克100联接A", state="suspended", cap=None, disc="0.10%", std="1.00%", run_pct=0.65, free_days=7, free_cn="满 7 天免赎回费"),
        "016532": _snap("016532", "嘉实纳斯达克100联接A", state="suspended", cap=100.0, disc="0.10%", std="1.00%", run_pct=0.60, free_days=30, free_cn="满 30 天免赎回费"),
        "018043": _snap("018043", "天弘纳斯达克100A", state="suspended", cap=100.0, disc="0.10%", std="1.00%", run_pct=0.60, free_days=365, free_cn="满 365 天免赎回费"),
        "161130": _snap("161130", "易方达纳斯达克100联接A", state="suspended", cap=10.0, disc="0.12%", std="1.20%", run_pct=0.60, free_days=730, free_cn="满 730 天免赎回费"),
        "040046": _snap("040046", "华安纳斯达克100联接A", state="suspended", cap=5.0, disc="0.12%", std="1.20%", run_pct=0.80, free_days=7, free_cn="满 7 天免赎回费", minimum=5.0),
        "019172": _snap("019172", "摩根纳斯达克100A", state="suspended", cap=1.0, disc="0.12%", std="1.20%", run_pct=0.60, free_days=7, free_cn="满 7 天免赎回费", minimum=10.0),
        "019547": _snap("019547", "招商纳斯达克100联接A", state="suspended", cap=10.0, disc="0.12%", std="1.20%", run_pct=0.65, free_days=7, free_cn="满 7 天免赎回费"),
        "539001": _snap("539001", "建信纳斯达克100A", state="suspended", cap=10.0, disc="0.12%", std="1.20%", run_pct=1.00, free_days=90, free_cn="满 90 天免赎回费"),
        "016452": _snap("016452", "南方纳斯达克100A", state="suspended", cap=10.0, disc="0.12%", std="1.20%", run_pct=0.65, free_days=7, free_cn="满 7 天免赎回费"),
        "160213": _snap("160213", "国泰纳斯达克100", state="suspended", cap=10.0, disc="0.15%", std="1.50%", run_pct=1.00, free_days=730, free_cn="满 730 天免赎回费"),
        "270042": _snap("270042", "广发纳指100联接A", state="suspended", cap=5.0, disc="0.13%", std="1.30%", run_pct=1.00, free_days=730, free_cn="满 2 年免赎回费", minimum=2.0),
        "000834": _snap("000834", "大成纳斯达克100联接A", state="suspended", cap=5.0, disc="0.12%", std="1.20%", run_pct=1.00, free_days=730, free_cn="满 2 年免赎回费", minimum=5.0),
        "019524": _snap("019524", "华泰柏瑞纳斯达克100联接A", state="suspended", cap=5.0, disc="0.12%", std="1.20%", run_pct=0.65, free_days=30, free_cn="满 30 天免赎回费", minimum=5.0),
    }
    if drop_539001:
        data.pop("539001", None)
    return data


def _mixed_normal_day_mock(*, drop_539001: bool = True) -> dict[str, dict[str, Any]]:
    data = _all_suspended_mock(drop_539001=drop_539001)
    data["017028"]["state"] = "limited"
    data["017028"]["status_cn"] = "限大额"
    data["018064"]["state"] = "limited"
    data["018064"]["status_cn"] = "限大额"
    data["007721"]["state"] = "limited"
    data["007721"]["status_cn"] = "限大额"
    data["016532"]["state"] = "limited"
    data["016532"]["status_cn"] = "限大额"
    data["018043"]["state"] = "limited"
    data["018043"]["status_cn"] = "限大额"
    data["015299"]["state"] = "limited"
    data["015299"]["status_cn"] = "限大额"
    data["019172"]["state"] = "limited"
    data["019172"]["status_cn"] = "限大额"
    return data


def test_us_holiday_calendar_and_next_trading_day_across_years() -> None:
    h2026 = radar.us_market_holidays(2026)
    expected_2026 = {
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
    }
    assert set(h2026.keys()) == expected_2026
    assert "顺延休市" in h2026[date(2026, 7, 3)]
    assert date(2026, 12, 24) in radar.us_early_close_days(2026)

    assert radar.next_us_trading_day(date(2026, 12, 24)) == date(2026, 12, 28)
    assert radar.next_us_trading_day(date(2026, 12, 25)) == date(2026, 12, 28)
    assert radar.next_us_trading_day(date(2026, 12, 31)) == date(2027, 1, 4)
    assert radar.next_us_trading_day(date(2026, 7, 3)) == date(2026, 7, 6)

    h2027 = radar.us_market_holidays(2027)
    assert date(2027, 7, 5) in h2027
    assert date(2027, 12, 24) in h2027
    assert date(2027, 12, 31) not in h2027
    assert radar.is_us_trading_day(date(2027, 12, 31)) is True


@pytest.mark.parametrize("holiday_day", [date(2026, 12, 24), date(2026, 12, 25)])
def test_christmas_holiday_pause_identification_and_post_holiday_preselection(
    holiday_day: date,
) -> None:
    mock_tt = _all_suspended_mock(drop_539001=True)
    observed = datetime(holiday_day.year, holiday_day.month, holiday_day.day, 17, 15, 0, tzinfo=_CN)

    payload = radar.build_overseas_execution_radar(
        target_amount=12896,
        track="all",
        now=observed,
        today=holiday_day,
        live_fetch=False,
        tiantian_loader=lambda c: mock_tt.get(c),
        fee_profile_loader=lambda _c, _d: None,
        premium_loader=lambda _specs: _sample_premium_doc(
            quote_date=holiday_day.isoformat(),
            nav_date="2026-12-22",
            sp500_prems=(10.07, 10.27, 12.00),
            ndx_prems=(17.66, 20.52, 21.02, 21.81),
        ),
    )

    regime = payload["market_regime"]
    assert regime["regime"] == "overseas_holiday_pause"
    assert regime["is_holiday_pause"] is True
    assert regime["next_us_trading_day"] == "2026-12-28"
    assert regime["recheck_plan"] is not None
    assert "2026-12-28（周一）" in regime["recheck_plan"]["next_us_trading_day_cn"]

    sp = payload["tracks"]["sp500"]
    assert sp["otc"]["open_count"] == 0
    assert sp["otc"]["status_banner_cn"] == "今日无开放场外 A 类（因海外节假日休市）"
    assert len(sp["otc"]["candidate_reference_funds"]) == 6
    assert sp["execution_plan"]["today_executable"] is False
    assert sp["execution_plan"]["today_otc_capacity_yuan"] == 0.0
    assert sp["execution_plan"]["pair_batches_needed"] is None

    sp_pre = sp["execution_plan"]["post_holiday_preselection"]
    assert sp_pre["mode"] == "post_holiday_recheck"
    assert sp_pre["primary"]["code"] == "017028"
    assert sp_pre["backup"]["code"] == "018064"
    assert sp_pre["if_restored_reference"]["is_today_buyable"] is False
    assert sp_pre["if_restored_reference"]["assumed_pair_daily_capacity_yuan"] == 10100.0
    assert sp_pre["if_restored_reference"]["assumed_batches_needed"] == 2

    nd = payload["tracks"]["ndx100"]
    assert nd["otc"]["open_count"] == 0
    assert nd["otc"]["unfetched_count"] == 1
    assert nd["execution_plan"]["today_otc_capacity_yuan"] == 0.0
    nd_pre = nd["execution_plan"]["post_holiday_preselection"]
    assert nd_pre["primary"]["code"] == "016532"
    assert nd_pre["backup"]["code"] == "018043"
    assert nd_pre["if_restored_reference"]["assumed_pair_daily_capacity_yuan"] == 200.0
    assert nd_pre["if_restored_reference"]["assumed_batches_needed"] == 65

    unfetched_codes = [u["code"] for u in payload["boundaries"]["unfetched_sales_pages"]]
    assert unfetched_codes == ["539001"]
    assert "下单前须核对支付宝确认页实时额度" in payload["boundaries"]["alipay_confirmation_notice_cn"]
    assert payload["checked_at_local"] == f"{holiday_day.isoformat()} 17:15:00"

    text = radar.render_execution_radar_text(payload)
    assert "今日无开放场外 A 类（因海外节假日休市）" in text
    assert "2026-12-28（周一）" in text
    assert "539001" in text
    assert "下单前须核对支付宝确认页实时额度" in text
    assert f"{holiday_day.isoformat()} 17:15:00（北京时间）" in text
    assert ">3% 高风险禁追高" in text
    assert check_plain_chinese(text) == []
    assert check_no_engineering_chatter(text) == []


def test_normal_trading_day_mixed_open_split_batches_for_12896_and_3000() -> None:
    mock_tt = _mixed_normal_day_mock(drop_539001=True)
    normal_day = date(2026, 12, 22)
    observed = datetime(2026, 12, 22, 14, 10, 0, tzinfo=_CN)

    p12896 = radar.build_overseas_execution_radar(
        target_amount=12896,
        track="all",
        now=observed,
        today=normal_day,
        live_fetch=False,
        tiantian_loader=lambda c: mock_tt.get(c),
        fee_profile_loader=lambda _c, _d: None,
        premium_loader=lambda _specs: _sample_premium_doc(
            quote_date="2026-12-22",
            nav_date="2026-12-18",
            sp500_prems=(1.50, 2.60, 10.07),
            ndx_prems=(2.00, 3.00, 3.01, 18.50),
        ),
    )
    assert p12896["market_regime"]["regime"] == "normal_trading_day"
    assert p12896["market_regime"]["is_holiday_pause"] is False
    assert p12896["market_regime"]["recheck_plan"] is None

    sp_plan = p12896["tracks"]["sp500"]["execution_plan"]
    assert sp_plan["today_executable"] is True
    assert sp_plan["today_otc_capacity_yuan"] == 10200.0
    assert sp_plan["recommended_pair"]["primary"]["code"] == "017028"
    assert sp_plan["recommended_pair"]["backup"]["code"] == "018064"
    assert sp_plan["recommended_pair"]["pair_daily_capacity_yuan"] == 10100.0
    assert sp_plan["pair_batches_needed"] == 2
    assert "第 1 批 10100 元" in sp_plan["rolling_plan_cn"]
    assert "2796" in sp_plan["rolling_plan_cn"]

    nd_plan = p12896["tracks"]["ndx100"]["execution_plan"]
    assert nd_plan["today_executable"] is True
    assert nd_plan["today_otc_capacity_yuan"] == 300.0
    assert nd_plan["recommended_pair"]["primary"]["code"] == "016532"
    assert nd_plan["recommended_pair"]["backup"]["code"] == "018043"
    assert nd_plan["recommended_pair"]["pair_daily_capacity_yuan"] == 200.0
    assert nd_plan["pair_batches_needed"] == 65
    assert "耗时提示" in nd_plan["rolling_plan_cn"]

    sp_tiers = {r["code"]: r["tier_label_cn"] for r in p12896["tracks"]["sp500"]["exchange_premium"]["items"]}
    assert sp_tiers["513650"] == "≤2% 可考虑"
    assert sp_tiers["159655"] == "2%–3% 警示"
    assert sp_tiers["513500"] == ">3% 高风险禁追高"

    nd_tiers = {r["code"]: r["tier_label_cn"] for r in p12896["tracks"]["ndx100"]["exchange_premium"]["items"]}
    assert nd_tiers["513110"] == "≤2% 可考虑"
    assert nd_tiers["513300"] == "2%–3% 警示"
    assert nd_tiers["159941"] == ">3% 高风险禁追高"
    assert nd_tiers["513100"] == ">3% 高风险禁追高"

    text_12896 = radar.render_execution_radar_text(p12896)
    assert "≤2% 可考虑" in text_12896
    assert "2%–3% 警示" in text_12896
    assert ">3% 高风险禁追高" in text_12896
    assert "净值滞后 2 个交易日" in text_12896
    assert check_plain_chinese(text_12896) == []
    assert check_no_engineering_chatter(text_12896) == []

    p3000 = radar.build_overseas_execution_radar(
        target_amount=3000,
        track="all",
        now=observed,
        today=normal_day,
        live_fetch=False,
        tiantian_loader=lambda c: mock_tt.get(c),
        fee_profile_loader=lambda _c, _d: None,
        premium_loader=lambda _specs: _sample_premium_doc(quote_date="2026-12-22", nav_date="2026-12-18"),
    )
    assert p3000["tracks"]["sp500"]["execution_plan"]["pair_batches_needed"] == 1
    assert p3000["tracks"]["ndx100"]["execution_plan"]["pair_batches_needed"] == 15
    text_3000 = radar.render_execution_radar_text(p3000)
    assert check_plain_chinese(text_3000) == []
    assert check_no_engineering_chatter(text_3000) == []


def test_normal_trading_day_all_suspended_is_not_misclassified_as_holiday() -> None:
    mock_tt = _all_suspended_mock(drop_539001=False)
    normal_day = date(2026, 12, 22)
    payload = radar.build_overseas_execution_radar(
        target_amount=3000,
        track="sp500",
        now=datetime(2026, 12, 22, 11, 0, 0, tzinfo=_CN),
        today=normal_day,
        live_fetch=False,
        tiantian_loader=lambda c: mock_tt.get(c),
        fee_profile_loader=lambda _c, _d: None,
        premium_loader=lambda _specs: _sample_premium_doc(quote_date="2026-12-22", nav_date="2026-12-18"),
    )
    assert payload["market_regime"]["regime"] == "normal_trading_day"
    assert payload["market_regime"]["is_holiday_pause"] is False
    assert payload["market_regime"]["label_cn"] == "正常交易日额度暂停"
    assert payload["tracks"]["sp500"]["otc"]["status_banner_cn"] == "今日无开放场外 A 类（正常交易日全部暂停申购）"
    assert payload["tracks"]["sp500"]["execution_plan"]["today_otc_capacity_yuan"] == 0.0
    assert payload["tracks"]["sp500"]["execution_plan"]["post_holiday_preselection"]["mode"] == "suspended_watchlist"
    text = radar.render_execution_radar_text(payload)
    assert "正常交易日额度暂停" in text
    assert "恢复开放优先盯盘主力" in text
    assert "节后首日优先重查主力" not in text
    assert check_plain_chinese(text) == []
    assert check_no_engineering_chatter(text) == []


def test_fee_profile_enrichment_and_premium_tier_boundaries_and_loader_failure() -> None:
    assert radar.classify_radar_premium_tier(-1.25) == ("considerable", "≤2% 可考虑")
    assert radar.classify_radar_premium_tier(2.0) == ("considerable", "≤2% 可考虑")
    assert radar.classify_radar_premium_tier(2.01) == ("caution", "2%–3% 警示")
    assert radar.classify_radar_premium_tier(3.0) == ("caution", "2%–3% 警示")
    assert radar.classify_radar_premium_tier(3.01) == ("high_risk", ">3% 高风险禁追高")
    assert radar.classify_radar_premium_tier(None) == ("unavailable", "溢价待核")

    prof_017028 = PublicFundFeeProfile(
        code="017028",
        short_name="国泰标普500联接A",
        full_name="国泰标普500交易型开放式指数证券投资基金发起式联接基金A",
        fund_type="指数型-海外股票",
        manager="国泰基金",
        tracking_index="标普500指数",
        benchmark="标普500指数收益率",
        channel="otc",
        purchase_status="限大额",
        redemption_status="开放赎回",
        daily_limit_yuan=10000.0,
        mgmt_pct=0.50,
        cust_pct=0.15,
        serv_pct=0.0,
        subscriptions=(
            SubscriptionTier(0.0, 1.0, 0.10, None),
            SubscriptionTier(1_000_000.0, None, None, 1000.0),
        ),
        redemptions=(
            RedemptionTier(0, 1.5, "小于7天"),
            RedemptionTier(7, 0.0, "大于等于7天"),
        ),
        checked_on="2026-12-22",
        source_urls=("https://fundf10.eastmoney.com/jjfl_017028.html",),
    )

    mock_tt = _mixed_normal_day_mock(drop_539001=False)
    mock_tt["017028"]["purchase_fee_offer"] = None
    mock_tt["017028"]["annual_run_pct"] = None
    mock_tt["017028"]["free_redemption_days"] = None
    mock_tt["017028"]["free_redemption_cn"] = ""

    def _flaky_tt(code: str) -> dict[str, Any] | None:
        if code == "539001":
            raise RuntimeError("timeout")
        return mock_tt.get(code)

    payload = radar.build_overseas_execution_radar(
        target_amount=3000,
        track="all",
        now=datetime(2026, 12, 22, 10, 30, 0, tzinfo=_CN),
        today=date(2026, 12, 22),
        live_fetch=False,
        tiantian_loader=_flaky_tt,
        fee_profile_loader=lambda c, _d: prof_017028 if c == "017028" else None,
        premium_loader=lambda _specs: _sample_premium_doc(quote_date="2026-12-22", nav_date="2026-12-21"),
    )

    open_sp = {r["code"]: r for r in payload["tracks"]["sp500"]["otc"]["open_funds"]}
    assert open_sp["017028"]["annual_run_pct"] == 0.65
    assert open_sp["017028"]["mgmt_pct"] == 0.50
    assert open_sp["017028"]["cust_pct"] == 0.15
    assert open_sp["017028"]["alipay_1zhe_buy_fee_pct"] == 0.10
    assert open_sp["017028"]["free_redemption_days"] == 7
    assert open_sp["017028"]["free_redemption_cn"] == "满 7 天免赎回费"
    assert [u["code"] for u in payload["boundaries"]["unfetched_sales_pages"]] == ["539001"]


def test_unlimited_and_cost_tiebreak_and_pre_new_year_window() -> None:
    mock_tt = _mixed_normal_day_mock(drop_539001=False)
    mock_tt["050025"]["state"] = "open"
    mock_tt["050025"]["status_cn"] = "开放申购"
    mock_tt["050025"]["daily_cap_yuan"] = None
    mock_tt["050025"]["explicitly_unlimited"] = True

    p3000 = radar.build_overseas_execution_radar(
        target_amount=3000,
        track="sp500",
        now=datetime(2026, 12, 22, 13, 0, 0, tzinfo=_CN),
        today=date(2026, 12, 22),
        live_fetch=False,
        tiantian_loader=lambda c: mock_tt.get(c),
        fee_profile_loader=lambda _c, _d: None,
        premium_loader=lambda _specs: _sample_premium_doc(quote_date="2026-12-22", nav_date="2026-12-18"),
    )
    sp3000 = p3000["tracks"]["sp500"]["execution_plan"]
    assert sp3000["today_has_unlimited"] is True
    assert sp3000["recommended_pair"]["primary"]["code"] == "017028"
    assert sp3000["recommended_pair"]["backup"]["code"] == "050025"
    assert sp3000["recommended_pair"]["pair_unlimited"] is True
    assert sp3000["pair_batches_needed"] == 1

    p20000 = radar.build_overseas_execution_radar(
        target_amount=20000,
        track="sp500",
        now=datetime(2026, 12, 22, 13, 0, 0, tzinfo=_CN),
        today=date(2026, 12, 22),
        live_fetch=False,
        tiantian_loader=lambda c: mock_tt.get(c),
        fee_profile_loader=lambda _c, _d: None,
        premium_loader=lambda _specs: _sample_premium_doc(quote_date="2026-12-22", nav_date="2026-12-18"),
    )
    sp20000 = p20000["tracks"]["sp500"]["execution_plan"]
    assert sp20000["recommended_pair"]["primary"]["code"] == "050025"
    assert sp20000["pair_batches_needed"] == 1

    pre_ny = radar.build_overseas_execution_radar(
        target_amount=3000,
        track="sp500",
        now=datetime(2026, 12, 31, 14, 0, 0, tzinfo=_CN),
        today=date(2026, 12, 31),
        live_fetch=False,
        tiantian_loader=lambda c: _all_suspended_mock().get(c),
        fee_profile_loader=lambda _c, _d: None,
        premium_loader=lambda _specs: _sample_premium_doc(quote_date="2026-12-31", nav_date="2026-12-30"),
    )
    assert pre_ny["market_regime"]["is_holiday_pause"] is True
    assert pre_ny["market_regime"]["next_us_trading_day"] == "2027-01-04"
    text_ny = radar.render_execution_radar_text(pre_ny)
    assert check_plain_chinese(text_ny) == []
    assert check_no_engineering_chatter(text_ny) == []


def test_cli_track_filter_json_output_and_invalid_amount(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_tt = _mixed_normal_day_mock(drop_539001=True)
    orig_build = radar.build_overseas_execution_radar
    monkeypatch.setattr(
        radar,
        "build_overseas_execution_radar",
        lambda **kw: orig_build(
            target_amount=kw["target_amount"],
            track=kw["track"],
            now=datetime(2026, 12, 22, 14, 0, 0, tzinfo=_CN),
            today=date(2026, 12, 22),
            live_fetch=False,
            tiantian_loader=lambda c: mock_tt.get(c),
            fee_profile_loader=lambda _c, _d: None,
            premium_loader=lambda _specs: _sample_premium_doc(quote_date="2026-12-22", nav_date="2026-12-18"),
        ),
    )

    buf_json = io.StringIO()
    with redirect_stdout(buf_json):
        rc = radar.main(["--target-amount", "12896", "--track", "ndx100", "--json"])
    assert rc == 0
    parsed = json.loads(buf_json.getvalue())
    assert list(parsed["tracks"].keys()) == ["ndx100"]
    assert parsed["target_amount_yuan"] == 12896.0
    assert parsed["tracks"]["ndx100"]["execution_plan"]["pair_batches_needed"] == 65

    buf_txt = io.StringIO()
    with redirect_stdout(buf_txt):
        rc_sp = radar.main(["--target-amount", "3000", "--track", "sp500"])
    assert rc_sp == 0
    sp_text = buf_txt.getvalue()
    assert "【标普500】" in sp_text
    assert "【纳指100】" not in sp_text
    assert check_plain_chinese(sp_text) == []
    assert check_no_engineering_chatter(sp_text) == []

    buf_err = io.StringIO()
    with redirect_stderr(buf_err):
        rc_bad = radar.main(["--target-amount", "0"])
    assert rc_bad == 2
    assert "目标金额" in buf_err.getvalue()
