"""节后美股换仓一单联查模块的离线单元测试。"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tokenize
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import requests
import urllib.request

from lei_signal.copilot import overseas_execution_radar as radar_mod
from lei_signal.copilot import post_holiday_switch_plan as switch_mod
from lei_signal.portfolio import feeder_penetration as pen_mod
from lei_signal.strategy_lab.plain_language_guard import (
    check_no_engineering_chatter,
    check_plain_chinese,
)

_CN = ZoneInfo("Asia/Shanghai")


@pytest.fixture(autouse=True)
def _block_all_external_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """确保全部单元测试严格离线，禁止任何外网请求。"""
    def _deny(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("离线单元测试禁止发起外网请求")

    monkeypatch.setattr(urllib.request, "urlopen", _deny)
    monkeypatch.setattr(requests.Session, "request", _deny)
    monkeypatch.setattr(requests.Session, "get", _deny)
    monkeypatch.setattr(requests, "request", _deny)
    monkeypatch.setattr(requests, "get", _deny)


def _create_fixture_db(db_path: Path) -> Path:
    """构建包含主动C类、黄金联接、债混、零头、基金中基金与旧期联接的只读测试库。"""
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE portfolio_groups (
            group_key TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            market TEXT NOT NULL,
            sort_order INTEGER NOT NULL
        );
        CREATE TABLE portfolio_holdings (
            holding_id TEXT PRIMARY KEY,
            group_key TEXT NOT NULL,
            name TEXT NOT NULL,
            code TEXT,
            market_value REAL NOT NULL,
            return_pct REAL,
            as_of TEXT NOT NULL
        );
        CREATE TABLE portfolio_holdings_nav (
            holding_id TEXT PRIMARY KEY,
            code TEXT NOT NULL,
            snapshot_nav REAL NOT NULL,
            snapshot_nav_date TEXT NOT NULL,
            implied_shares REAL NOT NULL,
            cost_value REAL NOT NULL,
            latest_nav REAL,
            latest_nav_date TEXT
        );
        CREATE TABLE portfolio_fund_top10 (
            holding_id TEXT NOT NULL,
            report_quarter TEXT NOT NULL,
            report_date TEXT NOT NULL,
            stock_code TEXT NOT NULL,
            stock_name TEXT NOT NULL,
            market TEXT NOT NULL,
            weight_pct REAL NOT NULL,
            PRIMARY KEY (holding_id, stock_code)
        );
        CREATE TABLE portfolio_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )
    conn.executemany(
        "INSERT INTO portfolio_groups (group_key, name, market, sort_order) VALUES (?, ?, ?, ?)",
        [
            ("us_tech", "海外科技主动", "us", 1),
            ("cn_semi", "半导体算力主动", "cn", 2),
            ("us_index", "海外宽基指数", "us", 3),
            ("cn_index", "A股宽基与行业指数", "cn", 4),
            ("bond_cash", "稳健债混", "cn", 5),
            ("gold_other", "商品黄金", "other", 6),
        ],
    )
    holdings = [
        ("h1", "us_tech", "022184", "富国全球科技互联网股票(QDII)C", 12993.07, -15.0, "2026-12-23"),
        ("h2", "us_tech", "018147", "建信新兴市场优选混合(QDII)C", 6369.31, -8.0, "2026-12-23"),
        ("h3", "cn_semi", "017811", "东方人工智能主题混合C", 3306.62, 4.0, "2026-12-23"),
        ("h4", "us_tech", "021842", "国富全球科技互联混合(QDII)C", 3121.01, -5.0, "2026-12-23"),
        ("h5", "cn_semi", "006503", "财通集成电路产业股票C", 2637.99, 10.0, "2026-12-23"),
        ("h6", "us_tech", "100055", "富国全球科技互联网股票(QDII)A", 7507.04, -20.0, "2026-12-23"),
        ("h7", "us_index", "007721", "天弘标普500(QDII-FOF)A", 2500.00, 6.0, "2026-12-23"),
        ("h8", "gold_other", "004253", "国泰黄金ETF联接C", 390.37, 12.0, "2026-12-23"),
        ("h9", "bond_cash", "000171", "易方达裕丰回报债券A", 820.00, 3.0, "2026-12-23"),
        ("h10", "cn_index", "004432", "南方有色金属ETF联接A", 1775.13, 5.0, "2026-12-23"),
        ("h11", "us_index", "008971", "大成纳斯达克100ETF联接(QDII)C", 445.91, 8.0, "2026-12-23"),
        ("h12", "cn_index", "016441", "华夏中证红利质量ETF联接C", 4.18, 1.0, "2026-12-23"),
        ("h13", "us_index", "161125", "易方达标普500指数(QDII-LOF)A", 268.08, 7.0, "2026-12-23"),
    ]
    for hid, gkey, code, name, mv, ret_pct, as_of in holdings:
        conn.execute(
            "INSERT INTO portfolio_holdings (holding_id, group_key, code, name, market_value, return_pct, as_of) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (hid, gkey, code, name, mv, ret_pct, as_of),
        )
        conn.execute(
            "INSERT INTO portfolio_holdings_nav (holding_id, code, snapshot_nav, snapshot_nav_date, implied_shares, cost_value, latest_nav, latest_nav_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (hid, code, 1.0, as_of, mv, mv, 1.0, "2026-12-24"),
        )

    top10_rows = [
        ("h1", "2026Q3", "2026-09-30", "NVDA", "英伟达", "us", 9.5),
        ("h1", "2026Q3", "2026-09-30", "TSM", "台积电", "us", 9.0),
        ("h1", "2026Q3", "2026-09-30", "000660", "海力士", "cn", 8.5),
        ("h1", "2026Q3", "2026-09-30", "005930", "三星电子", "cn", 8.0),
        ("h1", "2026Q3", "2026-09-30", "MSFT", "微软", "us", 6.0),
        ("h2", "2026Q3", "2026-09-30", "TSM", "台积电", "us", 9.2),
        ("h2", "2026Q3", "2026-09-30", "000660", "海力士", "cn", 8.8),
        ("h2", "2026Q3", "2026-09-30", "NVDA", "英伟达", "us", 7.5),
        ("h3", "2026Q3", "2026-09-30", "300308", "中际旭创", "cn", 9.0),
        ("h3", "2026Q3", "2026-09-30", "300502", "新易盛", "cn", 8.5),
        ("h4", "2026Q3", "2026-09-30", "NVDA", "英伟达", "us", 9.0),
        ("h4", "2026Q3", "2026-09-30", "AVGO", "博通", "us", 8.0),
        ("h5", "2026Q3", "2026-09-30", "688256", "寒武纪", "cn", 9.5),
        ("h5", "2026Q3", "2026-09-30", "002371", "北方华创", "cn", 8.5),
        ("h6", "2026Q3", "2026-09-30", "NVDA", "英伟达", "us", 9.5),
        ("h6", "2026Q3", "2026-09-30", "TSM", "台积电", "us", 9.0),
        ("h6", "2026Q3", "2026-09-30", "000660", "海力士", "cn", 8.5),
        ("h9", "2026Q3", "2026-09-30", "600519", "贵州茅台", "cn", 3.0),
        ("h10", "2026Q3", "2026-09-30", "601899", "紫金矿业", "cn", 1.71),
        ("h11", "2023Q3", "2023-08-31", "AAPL", "苹果", "us", 11.0),
        ("h12", "2026Q3", "2026-09-30", "600036", "招商银行", "cn", 0.0),
        ("h13", "2026Q3", "2026-09-30", "AAPL", "苹果", "us", 7.0),
    ]
    conn.executemany(
        "INSERT INTO portfolio_fund_top10 (holding_id, report_quarter, report_date, stock_code, stock_name, market, weight_pct) VALUES (?, ?, ?, ?, ?, ?, ?)",
        top10_rows,
    )
    conn.execute("INSERT INTO portfolio_meta (key, value) VALUES ('as_of', '2026-12-23')")
    conn.commit()
    conn.close()
    return db_path


def _snap(
    code: str,
    name: str,
    *,
    state: str,
    cap: float | None,
    unlimited: bool = False,
    disc: str = "0.10%",
    std: str = "1.00%",
    run_pct: float = 0.75,
    free_days: int = 7,
    free_cn: str = "满 7 天免赎回费",
    minimum: float = 10.0,
) -> dict[str, Any]:
    status_map = {
        "open": "开放申购",
        "limited": "限大额",
        "suspended": "暂停申购",
    }
    return {
        "code": code,
        "name": name,
        "state": state,
        "status_cn": status_map[state],
        "daily_cap_yuan": cap,
        "explicitly_unlimited": unlimited,
        "dca_supported": True,
        "minimum_yuan": minimum,
        "purchase_fee_offer": disc,
        "standard_purchase_fee": std,
        "annual_run_pct": run_pct,
        "redemption_rows": [],
        "free_redemption_days": free_days,
        "free_redemption_cn": free_cn,
        "source_url": f"https://fundf10.eastmoney.com/jjfl_{code}.html",
    }


def _mock_tiantian_map(*, state: str, drop_539001: bool = False) -> dict[str, dict[str, Any]]:
    overrides: dict[str, tuple[float | None, str, str, float, int, str, float]] = {
        "050025": (100.0, "0.12%", "1.20%", 0.80, 1095, "满 1095 天免赎回费", 10.0),
        "007721": (100.0, "0.10%", "1.00%", 0.80, 365, "满 365 天免赎回费", 10.0),
        "018064": (100.0, "0.12%", "1.20%", 0.75, 7, "满 7 天免赎回费", 10.0),
        "017641": (1.0, "0.12%", "1.20%", 0.65, 730, "满 730 天免赎回费", 10.0),
        "017028": (10000.0, "0.10%", "1.00%", 0.75, 7, "满 7 天免赎回费", 10.0),
        "016055": (None, "0.10%", "1.00%", 0.65, 7, "满 7 天免赎回费", 10.0),
        "016532": (100.0, "0.10%", "1.00%", 0.60, 30, "满 30 天免赎回费", 10.0),
        "018043": (100.0, "0.10%", "1.00%", 0.60, 365, "满 365 天免赎回费", 10.0),
        "015299": (100.0, "0.12%", "1.20%", 0.80, 7, "满 7 天免赎回费", 10.0),
    }
    data: dict[str, dict[str, Any]] = {}
    for code, name in radar_mod.SP500_OTC_UNIVERSE + radar_mod.NASDAQ100_OTC_UNIVERSE:
        if drop_539001 and code == "539001":
            continue
        cap, disc, std, run_pct, fdays, fcn, mn = overrides.get(code, (10.0, "0.12%", "1.20%", 0.80, 7, "满 7 天免赎回费", 10.0))
        data[code] = _snap(code, name, state=state, cap=cap, disc=disc, std=std, run_pct=run_pct, free_days=fdays, free_cn=fcn, minimum=mn)
    return data


def _mock_premium_doc(*, high_all: bool = True, quote_date: str = "2026-12-24") -> dict[str, Any]:
    sp_prems = (10.07, 13.80, 18.20) if high_all else (1.40, 2.50, 9.80)
    ndx_prems = (12.40, 16.90, 21.85) if high_all else (1.85, 2.70, 14.30)

    def _row(code: str, name: str, group: str, prem: float) -> dict[str, Any]:
        return {
            "code": code,
            "name": name,
            "index_group": group,
            "market_price": 2.10,
            "quote_date": quote_date,
            "official_nav": 1.85,
            "nav_date": "2026-12-22",
            "premium_pct": prem,
            "adjusted_premium_pct": prem,
            "certainty_state": "confirmed_over_limit" if prem > 3.0 else "confirmed_within_limit",
            "certainty_cn": "确定超限" if prem > 3.0 else "确定未超限",
            "uncertainty_band_pct": 1.8,
            "premium_low_pct": prem - 1.8,
            "premium_high_pct": prem + 1.8,
            "overnight_delta_pct": None,
            "nav_lag": True,
            "nav_lag_days": 2,
            "nav_lag_trading_days": 2,
            "subscribe_status": "场内买入",
            "note_cn": "按最新披露净值测算参考溢价。",
        }

    return {
        "reference_date": quote_date,
        "errors": [],
        "items": [
            _row("513650", "标普500ETF南方", "标普500", sp_prems[0]),
            _row("159655", "标普ETF华夏", "标普500", sp_prems[1]),
            _row("513500", "标普500ETF博时", "标普500", sp_prems[2]),
            _row("513110", "纳指ETF华泰柏瑞", "纳指100", ndx_prems[0]),
            _row("513300", "纳斯达克ETF华夏", "纳指100", ndx_prems[1]),
            _row("513100", "纳指ETF国泰", "纳指100", ndx_prems[2]),
        ],
    }


def _mock_target_resolver(target_code: str) -> dict[str, Any] | None:
    catalog: dict[str, dict[str, Any]] = {
        "512400": {
            "target_code": "512400",
            "report_date": "2026-09-30",
            "source_url": "https://fundf10.eastmoney.com/ccmx_512400.html",
            "stocks": [
                {"stock_code": "601899", "stock_name": "紫金矿业", "market": "cn", "weight_pct": 12.5},
                {"stock_code": "603993", "stock_name": "洛阳钼业", "market": "cn", "weight_pct": 8.0},
                {"stock_code": "600111", "stock_name": "北方稀土", "market": "cn", "weight_pct": 6.5},
            ],
        },
        "159513": {
            "target_code": "159513",
            "report_date": "2026-09-30",
            "source_url": "https://fundf10.eastmoney.com/ccmx_159513.html",
            "stocks": [
                {"stock_code": "NVDA", "stock_name": "英伟达", "market": "us", "weight_pct": 9.8},
                {"stock_code": "AAPL", "stock_name": "苹果", "market": "us", "weight_pct": 8.6},
                {"stock_code": "MSFT", "stock_name": "微软", "market": "us", "weight_pct": 8.1},
            ],
        },
        "159758": {
            "target_code": "159758",
            "report_date": "2026-09-30",
            "source_url": "https://fundf10.eastmoney.com/ccmx_159758.html",
            "stocks": [
                {"stock_code": "600036", "stock_name": "招商银行", "market": "cn", "weight_pct": 5.5},
                {"stock_code": "600519", "stock_name": "贵州茅台", "market": "cn", "weight_pct": 4.5},
            ],
        },
    }
    return catalog.get(target_code)


def _mock_gold_resolver(code: str, name: str) -> dict[str, Any] | None:
    if code != "004253":
        return None
    return {
        "feeder_code": code,
        "feeder_name": name,
        "target_etf_code": "518800",
        "target_etf_name": "国泰黄金交易型开放式证券投资基金",
        "layer1_report_date": "2026-09-30",
        "layer1_published_on": "2026-10-25",
        "layer1_source_url": "https://example.org/004253_q3.pdf",
        "layer1_target_weight_pct": 94.5,
        "layer2_report_date": "2026-09-30",
        "layer2_published_on": "2026-10-25",
        "layer2_source_url": "https://example.org/518800_q3.pdf",
        "layer2_gold_weight_pct": 99.1,
        "underlying_asset_code": "Au9999",
        "underlying_asset_name": "上海黄金交易所黄金现货合约",
    }


def _offline_penetration_loader(
    *,
    db_path: Path | None,
    today: date | None,
    allow_network: bool,
    include_partial_feeders: bool,
) -> dict[str, Any]:
    return pen_mod.analyze_portfolio_penetration(
        db_path=db_path,
        today=today,
        allow_network=False,
        include_partial_feeders=include_partial_feeders,
        target_resolver=_mock_target_resolver,
        gold_resolver=_mock_gold_resolver,
    )


def test_holiday_pause_blocks_switch_flags_slow_channel_and_deduplicates_gold(tmp_path: Path) -> None:
    """海外节假日休市须拦截当日换仓，单次调用雷达算清快慢通道，去重黄金偏离且文案零黑话。"""
    db = _create_fixture_db(tmp_path / "lab.db")
    before_sha = hashlib.sha256(db.read_bytes()).hexdigest()
    tt_map = _mock_tiantian_map(state="suspended")
    prem_doc = _mock_premium_doc(high_all=True, quote_date="2026-12-24")
    radar_calls = 0

    def _counting_radar_loader(**kwargs: Any) -> dict[str, Any]:
        nonlocal radar_calls
        radar_calls += 1
        return radar_mod.build_overseas_execution_radar(
            target_amount=kwargs["target_amount"],
            track=kwargs["track"],
            now=kwargs["now"],
            today=kwargs["today"],
            live_fetch=False,
            tiantian_loader=lambda code: tt_map.get(code),
            fee_profile_loader=lambda _c, _d: None,
            premium_loader=lambda _specs: prem_doc,
        )

    res = switch_mod.build_post_holiday_switch_plan(
        track="all",
        include_partial_feeders=False,
        slow_days_threshold=10,
        db_path=db,
        today=date(2026, 12, 24),
        now=datetime(2026, 12, 24, 14, 15, 0, tzinfo=_CN),
        live_fetch=False,
        radar_loader=_counting_radar_loader,
        penetration_loader=_offline_penetration_loader,
    )

    assert res["ok"] is True
    assert radar_calls == 1
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before_sha

    status = res["execution_status"]
    assert status["today_can_switch_same_exposure"] is False
    assert status["is_holiday_pause"] is True
    assert status["next_us_trading_day"] == "2026-12-28"
    prem = status["exchange_premium_overview"]
    assert prem["high_risk_count"] == 6
    assert prem["min_premium_item"]["premium_pct"] == 10.07
    assert prem["max_premium_item"]["premium_pct"] == 21.85

    sched = res["active_switch_schedule"]
    assert sched["count"] == 5
    assert sched["missing_purchase_date_count"] == 5
    amounts = [it["amount_yuan"] for it in sched["items"]]
    assert amounts == sorted(amounts, reverse=True)
    assert "满一年" in sched["one_year_fee_policy_note_cn"]

    top_item = sched["items"][0]
    assert top_item["code"] == "022184"
    assert top_item["market_scope"] == "overseas"
    assert top_item["schedule_applicable"] is True
    assert top_item["domestic_switch_hint_cn"] is None
    assert top_item["missing_purchase_date"] is True
    assert top_item["track_schedules"]["sp500"]["reference_only"] is False
    assert top_item["track_schedules"]["sp500"]["days_needed"] == 2
    assert top_item["track_schedules"]["sp500"]["is_slow_channel"] is False
    assert top_item["track_schedules"]["sp500"]["is_today_buyable"] is False
    assert "节后恢复参考测算" in top_item["track_schedules"]["sp500"]["mode_label_cn"]
    assert top_item["track_schedules"]["ndx100"]["days_needed"] == 65
    assert top_item["track_schedules"]["ndx100"]["is_slow_channel"] is True
    assert "慢通道提醒" in top_item["track_schedules"]["ndx100"]["slow_warning_cn"]

    by_code = {it["code"]: it for it in sched["items"]}
    for dcode in ("006503", "017811"):
        assert by_code[dcode]["market_scope"] == "cn_domestic"
        assert by_code[dcode]["schedule_applicable"] is False
        assert "110020" in by_code[dcode]["domestic_switch_hint_cn"]
        assert all(ts["reference_only"] is True for ts in by_code[dcode]["track_schedules"].values())
    assert "2.20%" in by_code["006503"]["domestic_switch_hint_cn"]
    assert "12 月 31 日" in by_code["006503"]["domestic_switch_hint_cn"]

    priority = sched["channel_priority"]
    assert [p["track"] for p in priority] == ["sp500", "ndx100"]
    assert priority[0]["is_slow_channel"] is False
    assert priority[1]["is_slow_channel"] is True

    cleanup = res["cleanup_and_deviation_list"]
    gold_codes = [x["code"] for x in cleanup["gold_deviations"]]
    bond_codes = [x["code"] for x in cleanup["bond_mixed"]]
    dust_codes = [x["code"] for x in cleanup["dust_lots"]]
    scarce_codes = [x["code"] for x in cleanup["scarce_us_channel_hold"]]
    assert gold_codes == ["004253"]
    assert cleanup["gold_deviations"][0]["also_dust"] is True
    assert "偏离不碰黄金约定" in cleanup["gold_deviations"][0]["category_label_cn"]
    assert "004253" not in dust_codes
    assert bond_codes == ["000171"]
    assert "000171" not in dust_codes
    assert dust_codes == ["016441"]
    assert scarce_codes == ["161125", "008971"]
    assert "008971" not in dust_codes and "161125" not in dust_codes
    assert all("稀缺" in x["decision_hint_cn"] for x in cleanup["scarce_us_channel_hold"])
    assert cleanup["deduplicated_overlap_count"] == 1

    bounds = res["boundaries"]
    assert bounds["missing_purchase_date_count"] == 13
    assert bounds["active_c_missing_purchase_date_count"] == 5
    assert bounds["direct_top10_coverage_pct"] is not None
    assert "直接重仓披露覆盖" in bounds["direct_coverage_label_cn"]
    assert len(bounds["overseas_fof_unsplit_boundaries"]) == 1
    assert bounds["overseas_fof_unsplit_boundaries"][0]["code"] == "007721"
    assert "支付宝确认页实时额度" in bounds["pre_order_confirmation_notice_cn"]

    rendered = switch_mod.render_post_holiday_switch_plan_text(res)
    assert check_plain_chinese(rendered) == []
    assert check_no_engineering_chatter(rendered) == []
    assert "2026-12-28" in rendered
    assert "慢通道提醒" in rendered
    assert "004253" in rendered
    assert "偏离不碰黄金约定" in rendered
    assert "007721" in rendered
    assert "境内对照参考" in rendered
    assert "直接重仓披露覆盖" in rendered
    assert "两层联接穿透" in rendered


def test_normal_trading_day_open_channels_buy_dates_and_custom_threshold(tmp_path: Path) -> None:
    """正常交易日开放通道须按今日实测上限测算，正确识别已知满一年买入日期与自定义慢通道阈值。"""
    db = _create_fixture_db(tmp_path / "lab.db")
    tt_map = _mock_tiantian_map(state="limited", drop_539001=True)
    prem_doc = _mock_premium_doc(high_all=False, quote_date="2026-12-28")

    def _open_radar_loader(**kwargs: Any) -> dict[str, Any]:
        return radar_mod.build_overseas_execution_radar(
            target_amount=kwargs["target_amount"],
            track=kwargs["track"],
            now=kwargs["now"],
            today=kwargs["today"],
            live_fetch=False,
            tiantian_loader=lambda code: tt_map.get(code),
            fee_profile_loader=lambda _c, _d: None,
            premium_loader=lambda _specs: prem_doc,
        )

    res = switch_mod.build_post_holiday_switch_plan(
        track="all",
        include_partial_feeders=False,
        slow_days_threshold=20,
        db_path=db,
        today=date(2026, 12, 28),
        now=datetime(2026, 12, 28, 10, 30, 0, tzinfo=_CN),
        lot_purchase_dates={"022184": "2025-11-01", "018147": "2026-11-01"},
        live_fetch=False,
        radar_loader=_open_radar_loader,
        penetration_loader=_offline_penetration_loader,
    )

    assert res["ok"] is True
    assert res["execution_status"]["today_can_switch_same_exposure"] is True
    assert res["execution_status"]["is_holiday_pause"] is False
    assert res["execution_status"]["exchange_premium_overview"]["considerable_count"] == 2
    assert res["boundaries"]["unfetched_sales_pages_count"] == 1
    assert res["boundaries"]["unfetched_sales_pages"][0]["code"] == "539001"

    items_by_code = {it["code"]: it for it in res["active_switch_schedule"]["items"]}
    assert res["active_switch_schedule"]["missing_purchase_date_count"] == 3
    assert items_by_code["022184"]["missing_purchase_date"] is False
    assert items_by_code["022184"]["held_days"] >= 365
    assert "满 1 年" in items_by_code["022184"]["one_year_fee_reminder_cn"]
    assert items_by_code["018147"]["missing_purchase_date"] is False
    assert items_by_code["006503"]["missing_purchase_date"] is True

    assert items_by_code["022184"]["track_schedules"]["sp500"]["capacity_mode"] == "today_open"
    assert items_by_code["022184"]["track_schedules"]["sp500"]["is_today_buyable"] is True
    assert items_by_code["006503"]["track_schedules"]["ndx100"]["days_needed"] == 14
    assert items_by_code["006503"]["track_schedules"]["ndx100"]["is_slow_channel"] is False
    assert items_by_code["022184"]["track_schedules"]["ndx100"]["days_needed"] == 65
    assert items_by_code["022184"]["track_schedules"]["ndx100"]["is_slow_channel"] is True

    rendered = switch_mod.render_post_holiday_switch_plan_text(res)
    assert check_plain_chinese(rendered) == []
    assert check_no_engineering_chatter(rendered) == []
    assert "539001" in rendered


def test_include_partial_feeders_increases_effective_penetration_and_surfaces_extension(tmp_path: Path) -> None:
    """开启旧期或残缺联接同步穿透须抬升有效穿透比例并如实列明增量。"""
    db = _create_fixture_db(tmp_path / "lab.db")
    tt_map = _mock_tiantian_map(state="suspended")
    prem_doc = _mock_premium_doc(high_all=True, quote_date="2026-12-24")

    def _radar_loader(**kwargs: Any) -> dict[str, Any]:
        return radar_mod.build_overseas_execution_radar(
            target_amount=kwargs["target_amount"],
            track=kwargs["track"],
            now=kwargs["now"],
            today=kwargs["today"],
            live_fetch=False,
            tiantian_loader=lambda code: tt_map.get(code),
            fee_profile_loader=lambda _c, _d: None,
            premium_loader=lambda _specs: prem_doc,
        )

    base = switch_mod.build_post_holiday_switch_plan(
        include_partial_feeders=False,
        db_path=db,
        today=date(2026, 12, 24),
        now=datetime(2026, 12, 24, 15, 0, 0, tzinfo=_CN),
        live_fetch=False,
        radar_loader=_radar_loader,
        penetration_loader=_offline_penetration_loader,
    )
    extended = switch_mod.build_post_holiday_switch_plan(
        include_partial_feeders=True,
        db_path=db,
        today=date(2026, 12, 24),
        now=datetime(2026, 12, 24, 15, 0, 0, tzinfo=_CN),
        live_fetch=False,
        radar_loader=_radar_loader,
        penetration_loader=_offline_penetration_loader,
    )

    base_cov = base["portfolio_risk_summary"]["coverage"]
    ext_cov = extended["portfolio_risk_summary"]["coverage"]
    base_partial = base["portfolio_risk_summary"]["partial_feeder_extension"]
    ext_partial = extended["portfolio_risk_summary"]["partial_feeder_extension"]

    assert base_partial is not None
    assert base_partial["applied_in_main_after"] is False
    assert base_partial["additional_effective_mv_yuan"] > 0
    assert ext_partial is not None
    assert ext_partial["applied_in_main_after"] is True
    assert ext_cov["effective_penetrated_mv_after"] > base_cov["effective_penetrated_mv_after"]
    assert ext_cov["effective_penetrated_pct_after"] > base_cov["effective_penetrated_pct_after"]
    assert extended["portfolio_risk_summary"]["applied_feeder_count"] > base["portfolio_risk_summary"]["applied_feeder_count"]
    assert extended["portfolio_risk_summary"]["semi_hardware"]["portfolio_pct"] > 0

    rendered_ext = switch_mod.render_post_holiday_switch_plan_text(extended)
    assert check_plain_chinese(rendered_ext) == []
    assert check_no_engineering_chatter(rendered_ext) == []
    assert "已全部并入上述主口径" in rendered_ext


def test_cli_json_track_filter_and_error_handling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """命令行参数过滤赛道、输出结构化结果、校验非法阈值与缺失数据库时均应准确响应。"""
    db = _create_fixture_db(tmp_path / "lab.db")
    tt_map = _mock_tiantian_map(state="limited")
    prem_doc = _mock_premium_doc(high_all=True, quote_date="2026-12-28")

    monkeypatch.setattr(
        switch_mod,
        "build_overseas_execution_radar",
        lambda **kwargs: radar_mod.build_overseas_execution_radar(
            target_amount=kwargs["target_amount"],
            track=kwargs["track"],
            now=datetime(2026, 12, 28, 11, 0, 0, tzinfo=_CN),
            today=date(2026, 12, 28),
            live_fetch=False,
            tiantian_loader=lambda code: tt_map.get(code),
            fee_profile_loader=lambda _c, _d: None,
            premium_loader=lambda _specs: prem_doc,
        ),
    )
    monkeypatch.setattr(switch_mod, "analyze_portfolio_penetration", _offline_penetration_loader)

    out_json = io.StringIO()
    with redirect_stdout(out_json):
        rc = switch_mod.main(["--track", "sp500", "--include-partial-feeders", "--json", "--db", str(db)])
    assert rc == 0
    parsed = json.loads(out_json.getvalue())
    assert parsed["ok"] is True
    assert parsed["requested_track"] == "sp500"
    assert parsed["include_partial_feeders"] is True
    assert list(parsed["active_switch_schedule"]["tracks_summary"].keys()) == ["sp500"]

    out_text = io.StringIO()
    with redirect_stdout(out_text):
        rc_txt = switch_mod.main(["--track", "ndx100", "--slow-days-threshold", "5", "--db", str(db)])
    assert rc_txt == 0
    txt = out_text.getvalue()
    assert check_plain_chinese(txt) == []
    assert check_no_engineering_chatter(txt) == []
    assert "纳指100" in txt
    assert "慢通道提醒" in txt

    err_buf = io.StringIO()
    with redirect_stderr(err_buf):
        rc_bad = switch_mod.main(["--slow-days-threshold", "0", "--db", str(db)])
    assert rc_bad == 2
    assert "慢通道阈值" in err_buf.getvalue()

    missing_out = io.StringIO()
    with redirect_stdout(missing_out):
        rc_miss = switch_mod.main(["--db", str(tmp_path / "missing.db")])
    assert rc_miss == 1
    assert "失败" in missing_out.getvalue()


def test_new_open_7d_usd_mismatch_and_q3_disclosures(tmp_path: Path) -> None:
    """新开仓未满7天与稀缺通道不得当作零头清退，且018231美元份额与Q3衍生品披露须完整呈现。"""
    db = _create_fixture_db(tmp_path / "lab_notes.db")
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE portfolio_holdings ADD COLUMN note TEXT DEFAULT ''")
    extras = [
        ("h14", "us_tech", "270023", "广发全球精选股票(QDII)A", 403.17, 0.8, "2026-12-24", "新开仓/确认中金额400.00"),
        ("h15", "us_tech", "539002", "建信新兴市场优选混合(QDII)A", 202.51, 1.2, "2026-12-24", "新开仓/确认中金额200.00"),
        ("h16", "us_index", "539001", "建信纳斯达克100指数(QDII)A", 20.17, 0.8, "2026-12-24", "新开仓/确认中金额20.00"),
        ("h17", "us_tech", "018231", "易方达全球优质企业混合(QDII)A", 2086.14, -21.0, "2026-12-24", ""),
        ("h18", "us_tech", "016664", "天弘全球高端制造混合(QDII)A", 2075.31, -40.0, "2026-12-24", ""),
    ]
    for hid, gk, code, name, mv, ret_pct, as_of, note in extras:
        conn.execute(
            "INSERT INTO portfolio_holdings (holding_id, group_key, code, name, market_value, return_pct, as_of, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (hid, gk, code, name, mv, ret_pct, as_of, note),
        )
        conn.execute(
            "INSERT INTO portfolio_holdings_nav (holding_id, code, snapshot_nav, snapshot_nav_date, implied_shares, cost_value, latest_nav, latest_nav_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (hid, code, 1.0, as_of, mv, mv, 1.0, "2026-12-24"),
        )
    conn.commit()
    conn.close()

    tt_map = _mock_tiantian_map(state="suspended")
    prem_doc = _mock_premium_doc(high_all=True, quote_date="2026-12-24")
    res = switch_mod.build_post_holiday_switch_plan(
        db_path=db,
        today=date(2026, 12, 24),
        now=datetime(2026, 12, 24, 15, 0, 0, tzinfo=_CN),
        live_fetch=False,
        radar_loader=lambda **kw: radar_mod.build_overseas_execution_radar(
            target_amount=kw["target_amount"],
            track=kw["track"],
            now=kw["now"],
            today=kw["today"],
            live_fetch=False,
            tiantian_loader=lambda code: tt_map.get(code),
            fee_profile_loader=lambda _c, _d: None,
            premium_loader=lambda _specs: prem_doc,
        ),
        penetration_loader=_offline_penetration_loader,
    )
    cl = res["cleanup_and_deviation_list"]
    assert [x["code"] for x in cl["new_open_7d_locked"]] == ["539001", "539002", "270023"]
    assert all("1.5%" in x["decision_hint_cn"] for x in cl["new_open_7d_locked"])
    assert [x["code"] for x in cl["dust_lots"]] == ["016441"]
    assert [x["code"] for x in cl["scarce_us_channel_hold"]] == ["161125", "008971"]

    bn = res["boundaries"]
    assert [w["code"] for w in bn["currency_mismatch_warnings"]] == ["018231"]
    assert "018229" in bn["currency_mismatch_warnings"][0]["warning_cn"]
    assert {d["code"] for d in bn["q3_derivatives_disclosures"]} == {"539002", "016664", "270023"}

    rendered = switch_mod.render_post_holiday_switch_plan_text(res)
    assert check_plain_chinese(rendered) == []
    assert check_no_engineering_chatter(rendered) == []
    assert "018231 为美元现汇 A 份额" in rendered
    assert "539002" in rendered and "016664" in rendered and "270023" in rendered


def test_module_and_tests_have_zero_inline_comments_and_compact_size() -> None:
    """新增源码与测试均不得含行内注释且体积远低于仓库 75 KB 红线。"""
    src_path = Path(switch_mod.__file__).resolve()
    test_path = Path(__file__).resolve()
    assert src_path.stat().st_size < 35_000
    assert test_path.stat().st_size < 35_000
    for target in (src_path, test_path):
        with target.open("r", encoding="utf-8") as fh:
            comments = [
                tok
                for tok in tokenize.generate_tokens(fh.readline)
                if tok.type == tokenize.COMMENT
            ]
        assert comments == [], f"{target.name} 存在行内注释：{comments}"
