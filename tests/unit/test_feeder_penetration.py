"""Offline unit tests for read-only two-layer portfolio feeder and FOF penetration."""
from __future__ import annotations

from contextlib import redirect_stdout
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tokenize
from unittest.mock import patch

import pytest
import requests

from lei_signal.fundamentals.feeder_lookthrough import multiply_two_layer_weight
from lei_signal.portfolio import feeder_penetration as fp
from lei_signal.strategy_lab.plain_language_guard import (
    check_no_engineering_chatter,
    check_plain_chinese,
)


@pytest.fixture(autouse=True)
def _block_all_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _deny(*_args, **_kwargs):
        raise AssertionError("offline unit test attempted outbound network access")

    monkeypatch.setattr(requests.Session, "request", _deny)
    monkeypatch.setattr(requests, "request", _deny)
    monkeypatch.setattr("urllib.request.urlopen", _deny)


def _create_fixture_db(
    db_path: Path,
    holdings: list[tuple[str, str, str, str, float, str]],
    top10_rows: list[tuple[str, str, str, str, str, str, float]],
    *,
    as_of: str = "2026-12-23",
) -> Path:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE portfolio_groups (
            group_key TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            market TEXT NOT NULL,
            sort_order INTEGER NOT NULL,
            verdict_cn TEXT NOT NULL DEFAULT '',
            verdict_basis TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE portfolio_holdings (
            holding_id TEXT PRIMARY KEY,
            group_key TEXT NOT NULL,
            name TEXT NOT NULL,
            code TEXT,
            market_value REAL NOT NULL,
            return_pct REAL,
            tags TEXT NOT NULL DEFAULT '[]',
            note TEXT NOT NULL DEFAULT '',
            as_of TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE portfolio_holdings_nav (
            holding_id TEXT PRIMARY KEY,
            code TEXT NOT NULL,
            snapshot_nav REAL NOT NULL,
            snapshot_nav_date TEXT NOT NULL,
            implied_shares REAL NOT NULL,
            cost_value REAL NOT NULL,
            latest_nav REAL,
            latest_nav_date TEXT,
            updated_at TEXT NOT NULL DEFAULT ''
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
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT ''
        );
        """
    )
    conn.executemany(
        "INSERT INTO portfolio_groups (group_key, name, market, sort_order) VALUES (?, ?, ?, ?)",
        [
            ("us_tech", "海外科技主动", "us", 1),
            ("cn_info", "A股信息产业", "cn", 2),
            ("hk_tech", "港股恒生科技", "hk", 3),
            ("cn_broad", "A股宽基指数", "cn", 4),
            ("us_index", "海外宽基指数", "us", 5),
            ("gold_other", "偏离约定黄金", "other", 6),
        ],
    )
    for hid, gkey, code, name, mv, h_as_of in holdings:
        conn.execute(
            "INSERT INTO portfolio_holdings (holding_id, group_key, code, name, market_value, as_of) VALUES (?, ?, ?, ?, ?, ?)",
            (hid, gkey, code, name, mv, h_as_of),
        )
        conn.execute(
            "INSERT INTO portfolio_holdings_nav (holding_id, code, snapshot_nav, snapshot_nav_date, implied_shares, cost_value, latest_nav, latest_nav_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (hid, code, 1.0, h_as_of, mv, mv, 1.0, h_as_of),
        )
    conn.executemany(
        "INSERT INTO portfolio_fund_top10 (holding_id, report_quarter, report_date, stock_code, stock_name, market, weight_pct) VALUES (?, ?, ?, ?, ?, ?, ?)",
        top10_rows,
    )
    conn.execute("INSERT INTO portfolio_meta (key, value) VALUES ('as_of', ?)", (as_of,))
    conn.commit()
    conn.close()
    return db_path


def _mock_target_etf_data() -> dict[str, dict]:
    return {
        "513180": {
            "target_code": "513180",
            "report_date": "2026-09-30",
            "source_url": "https://fundf10.eastmoney.com/ccmx_513180.html",
            "stocks": [
                {"stock_code": "09999", "stock_name": "网易", "market": "hk", "weight_pct": 8.45},
                {"stock_code": "00700", "stock_name": "腾讯控股", "market": "hk", "weight_pct": 8.09},
                {"stock_code": "09988", "stock_name": "阿里巴巴-W", "market": "hk", "weight_pct": 8.00},
                {"stock_code": "00981", "stock_name": "中芯国际", "market": "hk", "weight_pct": 7.30},
            ],
        },
        "510310": {
            "target_code": "510310",
            "report_date": "2026-09-30",
            "source_url": "https://fundf10.eastmoney.com/ccmx_510310.html",
            "stocks": [
                {"stock_code": "300308", "stock_name": "中际旭创", "market": "cn", "weight_pct": 3.59},
                {"stock_code": "600519", "stock_name": "贵州茅台", "market": "cn", "weight_pct": 3.12},
                {"stock_code": "300502", "stock_name": "新易盛", "market": "cn", "weight_pct": 2.14},
            ],
        },
        "513330": {
            "target_code": "513330",
            "report_date": "2026-09-30",
            "source_url": "https://fundf10.eastmoney.com/ccmx_513330.html",
            "stocks": [
                {"stock_code": "00700", "stock_name": "腾讯控股", "market": "hk", "weight_pct": 15.09},
                {"stock_code": "09988", "stock_name": "阿里巴巴-W", "market": "hk", "weight_pct": 14.92},
            ],
        },
    }


def _mock_gold_statutory(code: str, name: str) -> dict | None:
    if code == "004253":
        return {
            "feeder_code": "004253",
            "feeder_name": name,
            "target_etf_code": "518800",
            "target_etf_name": "国泰黄金交易型开放式证券投资基金",
            "layer1_report_date": "2026-09-30",
            "layer1_published_on": "2026-10-27",
            "layer1_source_url": "https://pdf.dfcfw.com/pdf/H2_AN202610271830985228_1.pdf",
            "layer1_target_weight_pct": 93.47,
            "layer2_report_date": "2026-09-30",
            "layer2_published_on": "2026-10-27",
            "layer2_source_url": "https://pdf.dfcfw.com/pdf/H2_AN202610261830936598_1.pdf",
            "layer2_gold_weight_pct": 99.95,
            "underlying_asset_code": "Au9999",
            "underlying_asset_name": "上海黄金交易所黄金现货合约",
        }
    return None


def _build_32_holding_fixture(tmp_path: Path) -> Path:
    holdings: list[tuple[str, str, str, str, float, str]] = [
        ("h01", "us_tech", "022184", "富国全球科技互联网股票(QDII)C", 12000.0, "2026-12-23"),
        ("h02", "cn_info", "001513", "易方达信息产业混合A", 10000.0, "2026-12-23"),
        ("h03", "us_tech", "012920", "易方达全球成长精选混合(QDII)A", 8000.0, "2026-12-23"),
    ]
    top10_rows: list[tuple[str, str, str, str, str, str, float]] = [
        ("h01", "2026Q3", "2026-09-30", "NVDA", "英伟达", "us", 10.0),
        ("h01", "2026Q3", "2026-09-30", "TSM", "台积电", "us", 8.0),
        ("h01", "2026Q3", "2026-09-30", "005930", "三星电子", "cn", 8.4),
        ("h01", "2026Q3", "2026-09-30", "000660", "SK海力士", "cn", 7.6),
        ("h01", "2026Q3", "2026-09-30", "GOOGL", "谷歌-A", "us", 5.0),
        ("h02", "2026Q3", "2026-09-30", "300308", "中际旭创", "cn", 6.0),
        ("h02", "2026Q3", "2026-09-30", "300502", "新易盛", "cn", 5.0),
        ("h03", "2026Q3", "2026-09-30", "2330", "台积电", "other", 4.0),
        ("h03", "2026Q3", "2026-09-30", "GOOG", "谷歌-C", "us", 6.0),
        ("h03", "2026Q3", "2026-09-30", "00700", "腾讯控股", "hk", 5.0),
    ]
    for idx in range(4, 28):
        hid = f"h{idx:02d}"
        code = f"9000{idx:02d}"
        holdings.append((hid, "us_index", code, f"测试直持基金{idx:02d}", 1000.0, "2026-12-23"))
        top10_rows.append((hid, "2026Q3", "2026-09-30", "NVDA", "英伟达", "us", 10.0))
        top10_rows.append((hid, "2026Q3", "2026-09-30", "MSFT", "微软", "us", 10.0))

    holdings.extend(
        [
            ("f01", "hk_tech", "013403", "华夏恒生科技ETF联接(QDII)C", 1476.98, "2026-12-23"),
            ("f02", "cn_broad", "110020", "易方达沪深300ETF联接A", 1073.31, "2026-12-23"),
            ("f03", "us_index", "007721", "天弘标普500(QDII-FOF)A", 1046.21, "2026-12-23"),
            ("f04", "gold_other", "004253", "国泰黄金ETF联接C", 386.96, "2026-12-23"),
            ("f05", "hk_tech", "013171", "华夏恒生互联网科技业ETF联接(QDII)A", 223.82, "2026-12-23"),
        ]
    )
    return _create_fixture_db(tmp_path / "fixture32.db", holdings, top10_rows)


def test_readonly_uri_enforcement_and_zero_db_mutation(tmp_path: Path) -> None:
    db_path = _build_32_holding_fixture(tmp_path)
    before_bytes = hashlib.sha256(db_path.read_bytes()).hexdigest()
    before_mtime = db_path.stat().st_mtime_ns
    os.chmod(db_path, 0o444)
    try:
        conn = fp._connect_readonly(db_path)
        try:
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE forbidden_write (id INT)")
        finally:
            conn.close()

        targets = _mock_target_etf_data()
        res = fp.analyze_portfolio_penetration(
            db_path=db_path,
            today=date(2026, 12, 24),
            allow_network=False,
            target_resolver=targets.get,
            gold_resolver=_mock_gold_statutory,
        )
        assert res["ok"] is True
        assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_bytes
        assert db_path.stat().st_mtime_ns == before_mtime
    finally:
        os.chmod(db_path, 0o644)


def test_full_32_holding_penetration_before_after_two_layer_and_regions(tmp_path: Path) -> None:
    db_path = _build_32_holding_fixture(tmp_path)
    targets = _mock_target_etf_data()
    res = fp.analyze_portfolio_penetration(
        db_path=db_path,
        today=date(2026, 12, 24),
        allow_network=False,
        target_resolver=targets.get,
        gold_resolver=_mock_gold_statutory,
    )
    assert res["ok"] is True
    before, after, delta = res["before"], res["after"], res["delta"]

    assert before["total_holdings_count"] == 32
    assert before["covered_fund_count"] == 27
    assert after["covered_fund_count"] == 32
    assert delta["covered_fund_count_delta"] == 5

    before_region_sum = sum(v["amount_yuan"] for v in before["regions"].values())
    after_region_sum = sum(v["amount_yuan"] for v in after["regions"].values())
    assert abs(before_region_sum - before["total_mv_yuan"]) <= 0.05
    assert abs(after_region_sum - after["total_mv_yuan"]) <= 0.05
    assert after["undisclosed_mv_yuan"] > 0

    assert before["korean_market_corrected_mv_yuan"] == pytest.approx(12000.0 * (8.4 + 7.6) / 100.0, abs=0.02)
    assert set(before["korean_market_corrected_issuers"]) == {"三星电子", "海力士半导体"}
    assert before["regions"]["other"]["amount_yuan"] == pytest.approx(12000.0 * 0.16 + 8000.0 * 0.04, abs=0.02)

    by_code = {it["code"]: it for it in res["missing_feeders"]}
    assert set(by_code) == {"013403", "110020", "007721", "004253", "013171"}

    f_hstech = by_code["013403"]
    assert f_hstech["target_code"] == "513180"
    assert f_hstech["layer1_report_date"] == "2026-09-30"
    assert f_hstech["layer2_report_date"] == "2026-09-30"
    assert f_hstech["dates_aligned"] is True
    expected_netease = multiply_two_layer_weight(94.39, 8.45)
    assert f_hstech["penetrated_stocks"][0]["effective_weight_pct"] == expected_netease

    f_csi300 = by_code["110020"]
    assert f_csi300["target_code"] == "510310"
    assert f_csi300["layer1_weight_pct"] == 92.58
    assert f_csi300["layer2_coverage_pct"] == 8.85
    expected_zhongji_eff = multiply_two_layer_weight(92.58, 3.59)
    assert f_csi300["penetrated_stocks"][0]["effective_weight_pct"] == expected_zhongji_eff

    f_fof = by_code["007721"]
    assert f_fof["penetration_kind"] == "multi_overseas_etf_fof"
    assert f_fof["layer1_report_date"] == "2026-09-30"
    assert f_fof["layer2_report_date"] is None
    assert f_fof["layer1_weight_pct"] == 88.40
    assert f_fof["effective_stock_coverage_pct"] == 0.0
    assert len(f_fof["overseas_etfs"]) == 5
    assert delta["regions"]["us"]["delta_yuan"] == pytest.approx(1046.21 * 0.884, abs=0.02)

    f_gold = by_code["004253"]
    assert f_gold["asset_category"] == fp.GOLD_DEVIATION_LABEL
    assert f_gold["policy_alert"] == "偏离不碰黄金约定"
    assert f_gold["layer1_report_date"] == "2026-09-30"
    assert f_gold["layer2_report_date"] == "2026-09-30"
    expected_gold_eff = multiply_two_layer_weight(93.47, 99.95)
    assert f_gold["effective_coverage_pct"] == expected_gold_eff
    assert before["regions"]["gold"]["amount_yuan"] == 0.0
    assert after["regions"]["gold"]["amount_yuan"] == pytest.approx(386.96 * expected_gold_eff / 100.0, abs=0.02)
    assert len(res["gold_deviation_alerts"]) == 1

    issuers = {it["issuer_name"]: it for it in after["top_core_stocks"]}
    assert issuers["台积电"]["exposure_mv"] == pytest.approx(12000.0 * 0.08 + 8000.0 * 0.04, abs=0.02)
    assert issuers["谷歌"]["exposure_mv"] == pytest.approx(12000.0 * 0.05 + 8000.0 * 0.06, abs=0.02)
    assert issuers["中际旭创"]["feeder_penetrated_mv"] == pytest.approx(1073.31 * expected_zhongji_eff / 100.0, abs=0.02)
    assert issuers["中际旭创"]["direct_mv"] == pytest.approx(600.0, abs=0.02)
    assert after["semi_hardware_mv_yuan"] > before["semi_hardware_mv_yuan"]
    assert after["semi_hardware_portfolio_pct"] < after["semi_hardware_share_of_disclosed_stocks_pct"]


def test_arbitrary_gold_feeder_without_live_weights_stays_in_gold_bucket(tmp_path: Path) -> None:
    db_path = _create_fixture_db(
        tmp_path / "gold_only.db",
        [
            ("d1", "cn_info", "001513", "易方达信息产业混合A", 1000.0, "2026-12-23"),
            ("g1", "gold_other", "999888", "某测试黄金ETF联接A", 500.0, "2026-12-23"),
        ],
        [
            ("d1", "2026Q3", "2026-09-30", "300308", "中际旭创", "cn", 10.0),
        ],
    )
    res = fp.analyze_portfolio_penetration(
        db_path=db_path,
        today=date(2026, 12, 24),
        allow_network=False,
        gold_resolver=lambda _c, _n: None,
    )
    assert res["ok"] is True
    gold_item = res["missing_feeders"][0]
    assert gold_item["asset_category"] == fp.GOLD_DEVIATION_LABEL
    assert gold_item["status"] == "gold_classified_without_live_weights"
    assert res["after"]["regions"]["gold"]["amount_yuan"] == 500.0
    assert res["after"]["regions"]["undisclosed"]["amount_yuan"] == 900.0
    report = fp.format_penetration_report(res)
    assert "商品/黄金（偏离不碰黄金约定）" in report
    assert "按契约整只归入黄金" in report


def test_graceful_degradation_on_date_mismatch_and_unavailable_layer2(tmp_path: Path) -> None:
    db_path = _create_fixture_db(
        tmp_path / "degrade.db",
        [
            ("f1", "hk_tech", "013403", "华夏恒生科技ETF联接(QDII)C", 1000.0, "2026-12-23"),
            ("f2", "cn_broad", "110020", "易方达沪深300ETF联接A", 1000.0, "2026-12-23"),
        ],
        [],
    )

    def _resolver(code: str) -> dict | None:
        if code == "513180":
            return {
                "target_code": "513180",
                "report_date": "2026-06-30",
                "stocks": [{"stock_code": "00700", "stock_name": "腾讯控股", "market": "hk", "weight_pct": 8.0}],
            }
        return None

    res = fp.analyze_portfolio_penetration(
        db_path=db_path,
        today=date(2026, 12, 24),
        allow_network=False,
        target_resolver=_resolver,
    )
    assert res["ok"] is True
    by_code = {it["code"]: it for it in res["missing_feeders"]}
    assert by_code["013403"]["status"] == "layer2_date_mismatch"
    assert by_code["013403"]["effective_coverage_pct"] == 0.0
    assert by_code["110020"]["status"] == "layer2_unavailable"
    assert by_code["110020"]["effective_coverage_pct"] == 0.0
    assert res["after"]["effective_penetrated_mv_yuan"] == 0.0
    assert res["after"]["undisclosed_mv_yuan"] == 2000.0


def test_parse_gold_metal_from_pdf_handles_linewrap() -> None:
    sample_text = (
        "5.7 报告期末按公允价值占基金资产净值比例大小排序的前五名贵金属投资明细\n"
        "1 Au9999 Au9999 39,022,000.00 35,405,441,040\n.00 99.95\n"
    )

    class _FakePage:
        def extract_text(self) -> str:
            return sample_text

    class _FakeReader:
        pages = [_FakePage()]

    with patch("pypdf.PdfReader", return_value=_FakeReader()):
        parsed = fp.parse_gold_metal_from_pdf(b"%PDF-1.4")
    assert parsed is not None
    assert parsed["metal_code"] == "Au9999"
    assert parsed["weight_pct"] == 99.95


def test_cli_text_json_plain_language_and_hygiene(tmp_path: Path) -> None:
    db_path = _build_32_holding_fixture(tmp_path)
    targets = _mock_target_etf_data()

    def _patched_analyze(*args, **kwargs):
        kwargs["today"] = date(2026, 12, 24)
        kwargs["allow_network"] = False
        kwargs["target_resolver"] = targets.get
        kwargs["gold_resolver"] = _mock_gold_statutory
        return orig_analyze(*args, **kwargs)

    orig_analyze = fp.analyze_portfolio_penetration
    with patch.object(fp, "analyze_portfolio_penetration", side_effect=_patched_analyze):
        text_buf = io.StringIO()
        with redirect_stdout(text_buf):
            rc_text = fp.main(["--db", str(db_path), "--offline"])
        assert rc_text == 0
        text_out = text_buf.getvalue()

        json_buf = io.StringIO()
        with redirect_stdout(json_buf):
            rc_json = fp.main(["--db", str(db_path), "--offline", "--json"])
        assert rc_json == 0
        payload = json.loads(json_buf.getvalue())

    assert payload["ok"] is True
    assert payload["before"]["covered_fund_count"] == 27
    assert payload["after"]["covered_fund_count"] == 32
    assert "商品/黄金（偏离不碰黄金约定）" in text_out
    assert "第一层 2026-09-30 / 第二层 2026-09-30" in text_out
    assert check_plain_chinese(text_out) == []
    assert check_no_engineering_chatter(text_out) == []

    for checked_path in (Path(fp.__file__), Path(__file__)):
        assert checked_path.stat().st_size < 65_000
        with checked_path.open("rb") as fh:
            comment_tokens = [
                tok for tok in tokenize.tokenize(fh.readline)
                if tok.type == tokenize.COMMENT
            ]
        assert comment_tokens == []
