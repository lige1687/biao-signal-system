import csv
import json
import sqlite3
from datetime import date

import pytest

from lei_signal.portfolio import private_review_evidence as review


@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "_today_cn", lambda: date(2027, 2, 1))
    path = tmp_path / "private ? funds.db"
    archive = tmp_path / "private-reviews" / "20261224-checkup"
    archive.mkdir(parents=True)

    def profile(code, full_name, *, category="QDII-混合偏股", service=0, tracking=None):
        return {
            "code": code,
            "short_name": full_name,
            "full_name": full_name,
            "fund_type": category,
            "manager": "某某基金管理公司",
            "mgmt_pct": 1.2,
            "cust_pct": 0.2,
            "serv_pct": service,
            "tracking_index": tracking,
            "checked_on": "2026-12-24",
        }

    saved_profiles = {
        "100055": profile("100055", "甲科技基金"),
        "022184": profile("022184", "甲科技基金", service=0.4),
        "006373": profile("006373", "乙科技基金"),
        "008971": profile("008971", "丙指数基金", category="指数型", tracking="纳斯达克100指数"),
        "018231": {
            **profile("018231", "丁全球股票基金"),
            "short_name": "丁全球股票基金美元现汇A",
        },
    }
    (archive / "profiles.json").write_text(json.dumps(saved_profiles), encoding="utf-8")
    with (archive / "perf.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "c",
                "bench",
                "window",
                "full",
                "start",
                "end",
                "ret",
                "ref",
                "delta",
                "dd",
                "b_dd",
                "vol",
                "b_vol",
                "exbest",
            ]
        )
        writer.writerow(
            [
                "022184",
                "QQQ",
                "trailing",
                "False",
                "2024-09-18",
                "2026-12-22",
                65.2,
                36.0,
                29.2,
                -48.0,
                -22.5,
                28.3,
                23.4,
                -10,
            ]
        )
        writer.writerow(
            [
                "018229",
                "ACWI",
                "trailing",
                "True",
                "2023-12-22",
                "2026-12-22",
                35,
                30,
                5,
                -20,
                -18,
                24,
                22,
                2,
            ]
        )

    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE portfolio_holdings
                (holding_id TEXT PRIMARY KEY, code TEXT, name TEXT, market_value REAL, as_of TEXT);
            CREATE TABLE portfolio_holdings_nav
                (holding_id TEXT PRIMARY KEY, code TEXT, implied_shares REAL, latest_nav REAL,
                 snapshot_nav_date TEXT, latest_nav_date TEXT);
            CREATE TABLE portfolio_fund_top10
                (holding_id TEXT, report_date TEXT, report_quarter TEXT,
                 stock_code TEXT, stock_name TEXT, weight_pct REAL);
            INSERT INTO portfolio_holdings VALUES
                ('a', '100055', '甲科技A', 100, '2026-12-23'),
                ('c', '022184', '甲科技C', 100, '2026-12-23'),
                ('b', '006373', '乙科技A', 300, '2026-12-23'),
                ('n', '008971', '丙纳斯达克100指数C', 150, '2026-12-23'),
                ('f', '018231', '丁全球股票A', 150, '2026-12-23'),
                ('z', '099999', '无权重披露', 100, '2026-12-23');
            INSERT INTO portfolio_holdings_nav VALUES
                ('a', '100055', 100, 2, '2026-12-22', '2026-12-24'),
                ('f', '018231', 1500, .25, '2026-12-22', '2026-12-24');
            INSERT INTO portfolio_fund_top10 VALUES
                ('a', '2026-09-30', '2026Q3', 'NVDA', '英伟达', 10),
                ('c', '2026-09-30', '2026Q3', 'NVDA', 'Nvidia Corp', 10),
                ('b', '2026-09-30', '2026Q3', 'NVDA', '英伟达', 20),
                ('b', '2026-09-30', '2026Q3', '688981', '中芯国际', 5),
                ('c', '2026-09-30', '2026Q3', '00981', '中芯国际', 1),
                ('b', '2026-09-30', '2026Q3', 'LITE', '朗美通', 20),
                ('b', '2026-09-30', '2026Q3', '005930', '三星电子', 10),
                ('n', '2023-08-31', '2023Q3', 'NVDA', '英伟达', 30),
                ('z', '2026-09-30', '2026Q3', 'NVDA', '英伟达', 0);
        """)
    return path


def test_same_quarter_overlap_uses_current_values_and_distinct_portfolios(portfolio):
    before = portfolio.read_bytes()
    result = review.private_review_evidence(topic="semi", db_path=portfolio)
    assert result["status"] == "partial"
    assert portfolio.read_bytes() == before
    assert result["evidence"]["portfolio"]["total_cny"] == 1000
    data = result["evidence"]["semiconductor"]
    assert (data["report_date"], data["same_quarter_share_count"], data["covered_share_count"]) == (
        "2026-09-30",
        4,
        3,
    )
    assert data["direct_stock_disclosure_pct"] == 19.6
    assert data["semiconductor_disclosure_pct"] == 10.6
    assert data["older_disclosures"] == [{"code": "008971", "report_date": "2023-08-31"}]
    assert data["missing_report_codes"] == ["018231"]
    assert data["invalid_report_codes"] == ["099999"]
    assert data["overlapping_companies"] == [
        {"name": "英伟达", "fund_portfolio_count": 2, "share_count": 3, "portfolio_pct": 9.0},
        {"name": "中芯国际", "fund_portfolio_count": 2, "share_count": 2, "portfolio_pct": 1.6},
    ]


def test_semi_automatically_moves_to_newest_dated_quarter(portfolio):
    with sqlite3.connect(portfolio) as conn:
        conn.execute("""
            INSERT INTO portfolio_fund_top10 VALUES
            ('b', '2026-12-31', '2026Q4', 'MU', '美光科技', 5),
            ('a', '2027-03-31', '2027Q1', 'NVDA', '英伟达', 10)
        """)
    data = review.private_review_evidence(topic="semi", db_path=portfolio)["evidence"][
        "semiconductor"
    ]
    assert data["report_date"] == "2026-12-31"
    assert data["covered_share_count"] == 1
    assert data["direct_stock_disclosure_pct"] == 1.5
    assert data["overlapping_companies"] == []


def test_active_checks_fee_shares_and_comparables_independently(portfolio):
    result = review.private_review_evidence(topic="active", db_path=portfolio)
    data = result["evidence"]["active_funds"]
    assert data["active_portfolio_pct"] == 75
    assert data["unknown_classification_codes"] == ["099999"]
    assert {
        "name": "甲科技",
        "codes": ["100055", "022184"],
        "value_cny": 300,
        "portfolio_pct": 30,
    } in data["families"]
    assert data["same_portfolio_fee_differences"] == [
        {
            "held_code": "022184",
            "other_code": "100055",
            "name": "甲科技",
            "held_annual_pct": 1.8,
            "other_annual_pct": 1.4,
            "difference_pp": 0.4,
            "held_checked_on": "2026-12-24",
            "other_checked_on": "2026-12-24",
            "annual_difference_cny_at_current_value": 0.4,
        }
    ]
    evidence_by_code = {row["code"]: row for row in data["shares"]}
    share = evidence_by_code["022184"]["performance"][0]
    assert share["reference"] == "纳斯达克100基金"
    assert share["full_window"] is False
    assert share["fund_drawdown_pct"] == -48.0
    assert evidence_by_code["018231"]["fee"]["annual_pct"] is None
    assert evidence_by_code["018231"]["performance"] == []
    assert data["funds_with_reference_count"] == 1
    assert data["active_peer_ranking_status"] == "unavailable"
    assert "跌 48.0%" in result["summary_cn"]


def test_registered_nasdaq_plan_is_distinct_from_holding_or_payment(portfolio):
    result = review.private_review_evidence(topic="nasdaq", db_path=portfolio)
    evidence = result["evidence"]
    assert set(evidence) == {"portfolio", "nasdaq"}
    assert evidence["nasdaq"]["share_count"] == 1
    assert evidence["nasdaq"]["portfolio_pct"] == 15
    assert evidence["nasdaq"]["registered_active_plan_count"] is None

    original = {
        "code": "008971",
        "status": "active",
        "start_date": "2026-12-23",
        "frequency": "weekly:mon",
        "amount_rmb": 23456.78,
        "plan_id": "original",
    }
    plans = [
        original,
        {**original, "plan_id": "future", "start_date": "2027-02-03"},
        {**original, "plan_id": "another fund", "code": "100055"},
        {**original, "plan_id": "paused", "paused_from": "2027-01-31"},
    ]
    (portfolio.parent / "dca_plans.json").write_text(json.dumps({"plans": plans}), encoding="utf-8")
    updated = review.private_review_evidence(topic="nasdaq", db_path=portfolio)
    assert updated["evidence"]["nasdaq"]["registered_active_plan_count"] == 1
    assert "实际扣款仍需对账" in updated["summary_cn"]
    assert "23456.78" not in json.dumps(updated)


def test_missing_local_evidence_stays_unknown_without_creating_database(tmp_path):
    missing = tmp_path / "missing.db"
    result = review.private_review_evidence(topic="overview", db_path=missing)
    assert result["status"] == "unavailable"
    assert result["evidence"] == {}
    assert not missing.exists()


def test_semiconductor_classifier_requires_matching_numeric_issuer():
    assert review.is_disclosed_chip("000660", "SK海力士")
    assert not review.is_disclosed_chip("000660", "中国境内同代码股票")
    assert review.is_disclosed_chip("2330", "Taiwan Semiconductor Manufacturing Co")
    assert not review.is_disclosed_chip("2330", "香港同代码股票")
    assert not review.is_disclosed_chip("005930", "三星电子")
    assert not review.is_disclosed_chip("LITE", "朗美通")


def test_registered_dates_not_recurring_payment_and_no_duplicate_sum(portfolio):
    code = "008971"
    plan = dict(
        code=code,
        plan_id="first",
        frequency="weekly:mon",
        amount_rmb=100,
        start_date="2026-12-23",
        status="paused",
        paused_from="2027-02-15",
    )
    manual = [
        dict(code=code, date="2027-01-20", action="buy", shares=3),
        dict(code=code, date="2027-01-26", action="sell", shares=5),
        dict(code=code, date="2027-02-10", action="buy", shares=8),
        dict(code=code, date="2027-01-27", action="buy", shares=-8),
    ]
    path = portfolio.parent / "dca_plans.json"
    path.write_text(json.dumps(dict(plans=[plan], manual_trades=manual)))
    with sqlite3.connect(portfolio) as db:
        db.execute("CREATE TABLE fund_trades(fund_code,side,amount,trade_date)")
        db.executemany(
            "INSERT INTO fund_trades VALUES(?,?,?,?)",
            [
                (code, "buy", 123, "2027-01-21"),
                (code, "sell", 100, "2027-01-28"),
                (code, "buy", 100, "2027-02-12"),
                ("100055", "buy", 100, "2027-01-31"),
            ],
        )
    result = review.private_review_evidence(topic="nasdaq", db_path=portfolio)
    evidence = result["evidence"]["nasdaq"]
    assert evidence["registered_active_plan_count"] == 1
    assert evidence["last_registered_buy"] == "2027-01-21"
    assert evidence["last_manual_buy"] == "2027-01-20"
    assert evidence["payment_status"] == "unverified"
    assert "无法区分原定投和加买" in result["summary_cn"]
    manual.append(dict(code=code, date="2027-01-30", action="pause_dca"))
    path.write_text(json.dumps(dict(plans=[plan], manual_trades=manual)))
    updated = review.private_review_evidence(topic="nasdaq", db_path=portfolio)
    assert updated["evidence"]["nasdaq"]["registered_active_plan_count"] is None
