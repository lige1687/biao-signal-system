import json
import sqlite3
from datetime import UTC, datetime

import pytest

from lei_signal.fundamentals import catalyst_evidence as board
from lei_signal.portfolio.funddata import classify_market
from lei_signal.portfolio.holdings_report import load_exposures
from lei_signal.portfolio.same_quarter import korean_listing


@pytest.fixture
def portfolio(tmp_path):
    db = tmp_path / "holdings.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE portfolio_holdings (holding_id TEXT, code TEXT,
                name TEXT, market_value REAL);
            CREATE TABLE portfolio_holdings_nav (holding_id TEXT, latest_nav REAL,
                                                 snapshot_nav REAL,
                                                 implied_shares REAL, latest_nav_date TEXT);
            CREATE TABLE portfolio_fund_top10 (holding_id TEXT, report_quarter TEXT,
                report_date TEXT, stock_code TEXT, stock_name TEXT, market TEXT, weight_pct REAL);
            INSERT INTO portfolio_holdings VALUES
                ('1','000001','甲基金A',200), ('2','000002','甲基金C',100), ('3','000003','乙',100);
            INSERT INTO portfolio_holdings_nav VALUES
                ('1',2,1,100,'2024-11-08'),('2',1,1,100,'2024-11-07');
            INSERT INTO portfolio_fund_top10 VALUES
                ('1','2024Q3','2024-09-30','NVDA','英伟达','us',10),
                ('1','2024Q3','2024-09-30','000660','SK海力士','cn',5),
                ('2','2024Q3','2024-09-30','005930','三星电子','cn',10),
                ('2','2024Q3','2024-09-30','NVDA','英伟达','us',5),
                ('3','2023Q3','2023-09-30','NVDA','英伟达','us',9),
                ('3','2024Q4','2024-09-30','600000','冲突','cn',8),
                ('3','2999Q4','2999-12-31','600001','未来','cn',8),
                ('orphan','2025Q1','2025-03-31','600002','旧档','cn',8);
        """)
    return db


def test_same_quarter_and_denominator(portfolio):
    data = board.compute_portfolio_lookthrough(portfolio)
    assert data["latest_quarter"] == "2024Q3"
    assert (data["covered_count"], data["holding_count"]) == (2, 3)
    assert data["coverage_pct"] == 11.25
    assert data["nav_date_range"] == ["2024-11-07", "2024-11-08"]
    assert data["theme_summary"][0]["effective_pct"] == 8.75
    stocks = {x["name"]: x for x in data["top_stocks"]}
    assert stocks["三星电子"]["market_cn"] == stocks["SK海力士"]["market_cn"] == "韩国股市"
    assert stocks["英伟达"]["fund_count"] == 2
    assert stocks["英伟达"]["effective_pct"] == 6.25
    with sqlite3.connect(portfolio) as conn:
        conn.row_factory = sqlite3.Row
        groups = load_exposures(conn)
        assert set(groups) == {"1", "2"}
        assert groups["1"].by_market_pct == {"us": 10, "other": 5}
        assert conn.execute("SELECT COUNT(*) FROM portfolio_fund_top10").fetchone()[0] == 8


def test_invalid_group_excluded_and_cache_refreshed(portfolio, tmp_path):
    with sqlite3.connect(portfolio) as conn:
        conn.execute("UPDATE portfolio_fund_top10 SET weight_pct=98 WHERE stock_code='005930'")
    cached = {
        "generated_at": datetime.now(UTC).isoformat(),
        "lookthrough": {"holding_count": 29},
        "cards": [{"subject_code": "000660", "subject_type": "stock"}],
        "upcoming_earnings": [],
    }
    (tmp_path / "catalyst_evidence_cache.json").write_text(json.dumps(cached))
    data = board.build_portfolio_catalyst_board(db_path=portfolio, cache=tmp_path)
    assert data["lookthrough"]["covered_count"] == 1
    assert data["lookthrough"]["holding_count"] == 3
    assert data["cards"] == []


def test_code_collision_requires_name():
    assert korean_listing("009150", "Samsung Electro-Mechanics") == "三星电机"
    assert classify_market("000660", "SK Hynix Inc") == "other"
    assert classify_market("000660", "其他公司") == "cn"
    assert classify_market("600000", "三星电子") == "cn"
    assert board._normalize_stock_key("2330", "其他公司")[0] != "台积电"
