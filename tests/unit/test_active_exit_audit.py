"""Unit tests for active-fund exit, fee-drain, and concentration audit (active_exit_audit)."""

from __future__ import annotations

import io
import json
import sqlite3
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

import pytest

from lei_signal.portfolio import active_exit_audit
from lei_signal.research import dr_lowcost
from lei_signal.strategy_lab.plain_language_guard import check_plain_chinese


def _create_sample_db(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE portfolio_groups (group_key TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE portfolio_holdings (
            holding_id TEXT PRIMARY KEY,
            group_key TEXT,
            code TEXT,
            name TEXT,
            market_value REAL,
            return_pct REAL,
            as_of TEXT
        );
        CREATE TABLE portfolio_holdings_nav (
            holding_id TEXT PRIMARY KEY,
            latest_nav REAL,
            snapshot_nav REAL,
            cost_value REAL,
            implied_shares REAL,
            latest_nav_date TEXT
        );
        CREATE TABLE portfolio_fund_top10 (
            holding_id TEXT,
            report_quarter TEXT,
            stock_code TEXT,
            stock_name TEXT,
            weight_pct REAL
        );

        INSERT INTO portfolio_groups VALUES
            ('g_global', '海外·全球科技主动'),
            ('g_us_idx', '海外·标普纳指'),
            ('g_bond', '稳健债基');

        -- Note: h1 & h2 already have market_value refreshed to latest_nav * implied_shares.
        -- Old bug multiplied refreshed market_value by (latest_nav / snapshot_nav) again (double-scaling!).
        -- h1: implied_shares=4000, snapshot_nav=1.0, latest_nav=1.5 => exact value = 6000 (NOT 9000!)
        -- h2: implied_shares=4000, snapshot_nav=1.0, latest_nav=1.25 => exact value = 5000 (NOT 6250!)
        -- Combined family (100055 + 022184) = 11000 / 20000 = 55.0% (> 15% cap, mixed A+C)
        INSERT INTO portfolio_holdings VALUES
            ('h1', 'g_global', '100055', '富国全球科技互联网股票(QDII)A', 6000.0, 50.0, '2026-09-04'),
            ('h2', 'g_global', '022184', '富国全球科技互联网股票(QDII)C', 5000.0, 25.0, '2026-09-04'),
            ('h3', 'g_us_idx', '161125', '易方达标普500指数(QDII-LOF)A', 7500.0, 10.0, '2026-09-04'),
            ('h4', 'g_global', '017730', '嘉实全球产业升级股票(QDII)C', 300.0, -5.0, '2026-09-04'),
            ('h5', 'g_bond',   '010807', '融通稳信增益6个月持有期混合A', 1200.0, 2.0, '2026-09-04');

        INSERT INTO portfolio_holdings_nav VALUES
            ('h1', 1.50, 1.00, 4000.0, 4000.0, '2026-12-22'),
            ('h2', 1.25, 1.00, 4000.0, 4000.0, '2026-12-22'),
            ('h3', 1.50, 1.50, 7000.0, 5000.0, '2026-12-22'),
            ('h4', 0.95, 1.00, 315.79, 315.7894736842, '2026-12-22'),
            ('h5', 1.02, 1.00, 1176.47, 1176.4705882353, '2026-12-22');

        -- Include an older quarter (2026Q2) to prove only MAX(report_quarter) is counted
        INSERT INTO portfolio_fund_top10 VALUES
            ('h1', '2026Q2', 'OLD1', '旧季误算股', 50.0),
            ('h1', '2026Q3', 'TSM',  '台积电', 10.0),
            ('h1', '2026Q3', 'NVDA', '英伟达', 10.0),
            ('h1', '2026Q3', 'MSFT', '微软',   10.0),
            ('h2', '2026Q3', 'TSM',  '台积电', 10.0),
            ('h2', '2026Q3', '300308', '中际旭创', 10.0),
            ('h3', '2026Q3', 'NVDA', '英伟达', 10.0),
            ('h3', '2026Q3', 'GOOGL', '谷歌-A', 10.0);
        """
    )
    con.commit()
    con.close()
    return path


def test_exact_implied_shares_no_double_scaling_family_merge_dust_and_lookthrough(tmp_path: Path) -> None:
    db = _create_sample_db(tmp_path / "lab.db")
    res = active_exit_audit.build_active_exit_audit(
        db_path=db,
        today=date(2026, 12, 24),
        single_family_cap_pct=15.0,
        dust_limit_yuan=500.0,
    )
    assert res["ok"] is True
    summary = res["summary"]

    # Exact total = 6000 + 5000 + 7500 + 300 + 1200 = 20000.0 (proves zero NAV double-scaling!)
    assert summary["holding_count"] == 5
    assert summary["total_mv_yuan"] == pytest.approx(20000.0, abs=0.05)
    # Active funds = h1(6000) + h2(5000) + h4(300) = 11300 => 56.5%
    assert summary["active_fund_pct"] == pytest.approx(56.5, abs=0.05)
    # C class = h2(5000) + h4(300) = 5300 => 26.5%
    assert summary["c_class_pct"] == pytest.approx(26.5, abs=0.05)
    assert summary["missing_purchase_date_count"] == 5

    # A/C family merge: 100055 + 022184 merged into one family = 11000 (55.0%)
    fam_by_name = {f["family"]: f for f in res["families"]}
    fg = fam_by_name["富国全球科技互联网股票"]
    assert set(fg["codes"]) == {"100055", "022184"}
    assert set(fg["share_classes"]) == {"A", "C"}
    assert fg["mixed_ac"] is True
    assert fg["cur_val"] == pytest.approx(11000.0, abs=0.05)
    assert fg["weight_pct"] == pytest.approx(55.0, abs=0.05)
    assert fg["over_cap"] is True

    # Step 1: dust (<500: h4=300) and bond/mixed (h5=1200)
    step1 = res["disposition_plan"]["step1_cleanup_dust_and_off_charter"]
    assert step1["dust_count"] == 1
    assert step1["bond_mixed_count"] == 1
    assert {item["code"] for item in step1["items"]} == {"017730", "010807"}

    # Step 2: C-class active fee drag (>=500 only -> 022184 flagged, dust 017730 excluded)
    step2 = res["disposition_plan"]["step2_beta_neutral_c_class_fee_drop"]
    assert step2["count"] == 1
    assert step2["total_mv_yuan"] == pytest.approx(5000.0, abs=0.05)
    assert step2["items"][0]["code"] == "022184"
    assert step2["items"][0]["redemption_tier"]["zero_fee_ready"] is None

    # Step 3: over-cap active family (index fund h3=37.5% is NOT in over-cap active list)
    over_cap = res["disposition_plan"]["step3_staggered_deconcentration"]["over_cap_families"]
    assert [f["family"] for f in over_cap] == ["富国全球科技互联网股票"]

    # Look-through top-10 (2026Q3 only; 2026Q2 excluded):
    # h1(6000): TSM 600 (semi), NVDA 600 (semi), MSFT 600 (non) => 1800 disclosed, 1200 semi
    # h2(5000): TSM 500 (semi), 中际旭创 500 (semi) => 1000 disclosed, 1000 semi
    # h3(7500): NVDA 750 (semi), GOOGL 750 (non) => 1500 disclosed, 750 semi
    # Total disclosed = 4300 / 20000 = 21.5%; Total semi/hw = 2950 / 20000 = 14.75%
    assert summary["disclosed_top10_coverage_pct"] == pytest.approx(21.5, abs=0.05)
    assert summary["disclosed_semi_hardware_pct"] == pytest.approx(14.75, abs=0.05)
    top_by_name = {s["stock_name"]: s for s in res["top_disclosed_stocks"]}
    assert "旧季误算股" not in top_by_name
    assert top_by_name["英伟达"]["exposure_val"] == pytest.approx(1350.0, abs=0.05)
    assert top_by_name["英伟达"]["is_semi_hardware"] is True
    assert top_by_name["台积电"]["exposure_val"] == pytest.approx(1100.0, abs=0.05)
    assert top_by_name["谷歌-A"]["is_semi_hardware"] is False


def test_redemption_fee_tier_hints_and_lot_purchase_dates(tmp_path: Path) -> None:
    # Direct unit checks for all redemption fee tiers
    t_none = active_exit_audit.redemption_fee_tier_hint(None, "C")
    assert t_none["zero_fee_ready"] is None and "待补" in t_none["status"]

    for cls in ("A", "C"):
        t_lt7 = active_exit_audit.redemption_fee_tier_hint(5, cls)
        assert t_lt7["zero_fee_ready"] is False
        assert "1.5%" in t_lt7["note"] and "未满7天" in t_lt7["status"]

    t_c_short = active_exit_audit.redemption_fee_tier_hint(15, "C")
    assert t_c_short["zero_fee_ready"] is False and "7-29天" in t_c_short["status"]

    t_c_ready = active_exit_audit.redemption_fee_tier_hint(30, "C")
    assert t_c_ready["zero_fee_ready"] is True and "满30天" in t_c_ready["status"]

    t_a_mid = active_exit_audit.redemption_fee_tier_hint(180, "A")
    assert t_a_mid["zero_fee_ready"] is False and "未满1年" in t_a_mid["status"]

    t_a_ready = active_exit_audit.redemption_fee_tier_hint(365, "A")
    assert t_a_ready["zero_fee_ready"] is True and "满1年" in t_a_ready["status"]

    # Integrated with build_active_exit_audit + lot_purchase_dates
    db = _create_sample_db(tmp_path / "lab.db")
    today = date(2026, 12, 24)
    res_ready = active_exit_audit.build_active_exit_audit(
        db_path=db,
        lot_purchase_dates={
            "100055": "2025-10-01",  # A >= 365d -> zero_fee_ready True
            "022184": "2026-11-01",  # C >= 30d  -> zero_fee_ready True
            "017730": "2026-12-21",  # < 7d penalty
        },
        today=today,
    )
    assert res_ready["summary"]["missing_purchase_date_count"] == 2
    c_item = res_ready["disposition_plan"]["step2_beta_neutral_c_class_fee_drop"]["items"][0]
    assert c_item["code"] == "022184"
    assert c_item["redemption_tier"]["zero_fee_ready"] is True

    # C-class bought 3 days ago hits <7d penalty
    res_pen = active_exit_audit.build_active_exit_audit(
        db_path=db,
        lot_purchase_dates={"022184": "2026-12-21"},
        today=today,
    )
    c_pen = res_pen["disposition_plan"]["step2_beta_neutral_c_class_fee_drop"]["items"][0]
    assert c_pen["redemption_tier"]["zero_fee_ready"] is False
    assert "未满7天" in c_pen["redemption_tier"]["status"]


def test_active_exit_audit_legacy_schema_null_cost_and_cli(tmp_path: Path) -> None:
    # Legacy DB without as_of or implied_shares, and one holding with NULL cost_value
    db = tmp_path / "legacy.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE portfolio_groups (group_key TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE portfolio_holdings (
            holding_id TEXT PRIMARY KEY, group_key TEXT, code TEXT, name TEXT, market_value REAL, return_pct REAL
        );
        CREATE TABLE portfolio_holdings_nav (
            holding_id TEXT PRIMARY KEY, latest_nav REAL, snapshot_nav REAL, cost_value REAL
        );
        CREATE TABLE portfolio_fund_top10 (
            holding_id TEXT, report_quarter TEXT, stock_code TEXT, stock_name TEXT, weight_pct REAL
        );
        INSERT INTO portfolio_holdings VALUES
            ('h1', NULL, '001513', '易方达信息产业混合A', 1000.0, -10.0),
            ('h2', NULL, '', '汇添富中证细分有色金属产业主题ETF联接C', 480.0, -4.0);
        INSERT INTO portfolio_holdings_nav VALUES
            ('h1', 1.2, 1.0, 1000.0);
        """
    )
    con.commit()
    con.close()

    res = active_exit_audit.build_active_exit_audit(db_path=db)
    assert res["ok"] is True
    # h1 fallback: 1000 * (1.2 / 1.0) = 1200; h2 fallback: 480 with preserved return_pct = -4.0% (implied cost = 500)
    assert res["summary"]["total_mv_yuan"] == pytest.approx(1680.0, abs=0.05)
    assert res["summary"]["total_cost_yuan"] == pytest.approx(1500.0, abs=0.05)
    assert res["disposition_plan"]["step3_staggered_deconcentration"]["cap_configured"] is False
    assert res["disposition_plan"]["step3_staggered_deconcentration"]["over_cap_families"] == []
    assert all(f["over_cap"] is None for f in res["families"])
    assert "满一年" in res["disposition_plan"]["step2_beta_neutral_c_class_fee_drop"]["policy_note_cn"]

    # CLI summary & JSON & missing DB
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = active_exit_audit.main(["--db", str(db)])
    assert rc == 0
    assert "总市值=1680.00元" in buf.getvalue()
    assert check_plain_chinese(buf.getvalue()) == []

    buf_json = io.StringIO()
    with redirect_stdout(buf_json):
        rc = active_exit_audit.main(["--db", str(db), "--json"])
    assert rc == 0
    assert json.loads(buf_json.getvalue())["ok"] is True

    buf_miss = io.StringIO()
    with redirect_stdout(buf_miss):
        rc = active_exit_audit.main(["--db", str(tmp_path / "missing.db")])
    assert rc == 1
    assert check_plain_chinese(buf_miss.getvalue()) == []


def test_plain_chinese_compliance_for_active_exit_audit_and_dr_lowcost(tmp_path: Path) -> None:
    db = _create_sample_db(tmp_path / "lab.db")
    audit = active_exit_audit.build_active_exit_audit(
        db_path=db,
        lot_purchase_dates={"100055": "2025-01-01", "022184": "2026-12-20"},
        today=date(2026, 12, 24),
    )
    plan = audit["disposition_plan"]
    audit_texts = [
        plan["hard_precondition"],
        plan["step3_staggered_deconcentration"]["recommended_pace"],
        *plan["step4_kept_active_mandate_guardrails"],
        *[f"{f['family']} {f['kind']}" for f in audit["families"]],
        *[
            f"{item['redemption_tier']['status']} {item['redemption_tier']['note']}"
            for item in plan["step2_beta_neutral_c_class_fee_drop"]["items"]
        ],
    ]
    for days, cls in ((None, "A"), (3, "C"), (15, "C"), (40, "C"), (100, "A"), (400, "A")):
        hint = active_exit_audit.redemption_fee_tier_hint(days, cls)
        audit_texts.extend([hint["status"], hint["note"]])

    assert check_plain_chinese("\n".join(audit_texts)) == []

    # Check user-facing dr_lowcost messages
    bloat = dr_lowcost.detect_context_bloat("data:image/png;base64,AAAA== ?token=abc " + "字" * 3000)
    san = dr_lowcost.sanitize_runner_reply("data:image/png;base64,AAAA== ?token=abc " + "字" * 3000)
    due = dr_lowcost.list_due_jobs(queue_path=tmp_path / "empty-q.json")
    dr_texts = [
        *bloat["reasons"],
        san["cleaned_text"],
        due["recommendation"],
        *[v["executor"] + " " + v["lifecycle"] for v in dr_lowcost.HOST_RUNNER_PROFILES.values()],
    ]
    assert check_plain_chinese("\n".join(dr_texts)) == []


def test_m2_guardrails_note_scarce_channels_domestic_scope_usd_and_q3_disclosures(tmp_path: Path) -> None:
    db = tmp_path / "m2.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE portfolio_groups (group_key TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE portfolio_holdings (
            holding_id TEXT PRIMARY KEY,
            group_key TEXT,
            code TEXT,
            name TEXT,
            market_value REAL,
            return_pct REAL,
            note TEXT,
            as_of TEXT
        );
        CREATE TABLE portfolio_holdings_nav (
            holding_id TEXT PRIMARY KEY,
            latest_nav REAL,
            snapshot_nav REAL,
            cost_value REAL,
            implied_shares REAL,
            latest_nav_date TEXT
        );
        CREATE TABLE portfolio_fund_top10 (
            holding_id TEXT,
            report_quarter TEXT,
            stock_code TEXT,
            stock_name TEXT,
            weight_pct REAL
        );
        INSERT INTO portfolio_groups VALUES
            ('cn_info', '国内科技信息'),
            ('us_index', '海外标普纳指'),
            ('us_growth_em', '海外全球与新兴');
        INSERT INTO portfolio_holdings VALUES
            ('a1', 'cn_info', '006503', '财通集成电路产业股票C', 2637.99, 10.0, '', '2026-12-24'),
            ('a2', 'cn_info', '017811', '东方人工智能主题混合C', 3306.62, 4.0, '', '2026-12-24'),
            ('a3', 'us_growth_em', '018231', '易方达全球优质企业混合(QDII)A', 2086.14, -20.0, '', '2026-12-24'),
            ('a4', 'us_growth_em', '016664', '天弘全球高端制造混合(QDII)A', 2075.31, -40.0, '', '2026-12-24'),
            ('a5', 'us_growth_em', '270023', '广发全球精选股票(QDII)A', 403.17, 0.8, '新开仓/确认中金额400.00', '2026-12-24'),
            ('a6', 'us_growth_em', '539002', '建信新兴市场优选混合(QDII)A', 202.51, 1.2, '新开仓/确认中金额200.00', '2026-12-24'),
            ('a7', 'us_index', '539001', '建信纳斯达克100指数(QDII)A', 20.17, 0.8, '新开仓/确认中金额20.00', '2026-12-24'),
            ('a8', 'us_index', '161125', '易方达标普500指数(QDII-LOF)A', 268.08, 7.0, '', '2026-12-24'),
            ('a9', 'us_index', '008971', '大成纳斯达克100ETF联接(QDII)C', 445.91, 8.0, '', '2026-12-24'),
            ('a10', 'cn_info', '016441', '华夏中证红利质量ETF联接C', 4.18, 1.0, '零碎尾仓', '2026-12-24');
        """
    )
    con.commit()
    con.close()

    res = active_exit_audit.build_active_exit_audit(db_path=db, today=date(2026, 12, 24))
    assert res["ok"] is True
    assert "直接重仓披露覆盖" in res["summary"]["coverage_scope_label_cn"]
    assert "未做两层联接穿透" in res["summary"]["coverage_scope_label_cn"]

    step1 = res["disposition_plan"]["step1_cleanup_dust_and_off_charter"]
    assert [x["code"] for x in step1["items"]] == ["016441"]
    assert [x["code"] for x in step1["new_open_7d_locked"]] == ["539001", "539002", "270023"]
    assert all("1.5%" in x["guard_hint_cn"] for x in step1["new_open_7d_locked"])
    assert [x["code"] for x in step1["scarce_us_channel_hold"]] == ["161125", "008971"]

    step2_by_code = {x["code"]: x for x in res["disposition_plan"]["step2_beta_neutral_c_class_fee_drop"]["items"]}
    for code in ("006503", "017811"):
        assert step2_by_code[code]["market_scope"] == "cn_domestic"
        assert step2_by_code[code]["schedule_applicable"] is False
        assert "110020" in step2_by_code[code]["domestic_switch_hint_cn"]
    assert "2.20%" in step2_by_code["006503"]["domestic_switch_hint_cn"]
    assert "12 月 31 日" in step2_by_code["006503"]["domestic_switch_hint_cn"]

    disc = res["special_disclosures"]
    assert [w["code"] for w in disc["currency_mismatch_warnings"]] == ["018231"]
    assert "018229" in disc["currency_mismatch_warnings"][0]["warning_cn"]
    assert {d["code"] for d in disc["q3_derivatives_disclosures"]} == {"539002", "016664", "270023"}

    all_texts = [
        res["summary"]["coverage_scope_label_cn"],
        *[x["guard_hint_cn"] for x in step1["new_open_7d_locked"] + step1["scarce_us_channel_hold"]],
        *[x["domestic_switch_hint_cn"] for x in step2_by_code.values() if x["domestic_switch_hint_cn"]],
        *[w["warning_cn"] for w in disc["currency_mismatch_warnings"]],
        *[d["summary_cn"] for d in disc["q3_derivatives_disclosures"]],
    ]
    assert check_plain_chinese("\n".join(all_texts)) == []

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = active_exit_audit.main(["--db", str(db)])
    assert rc == 0
    assert "直接重仓披露覆盖" in buf.getvalue()
    assert check_plain_chinese(buf.getvalue()) == []


def test_legacy_fixture_db_without_note_and_group_key_columns(tmp_path: Path) -> None:
    """缺少 note 与 group_key 列的旧版持仓库不应在 LEFT JOIN 时崩溃。"""
    db = tmp_path / "legacy_no_group_key.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE portfolio_groups (group_key TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE portfolio_holdings (
            holding_id TEXT PRIMARY KEY,
            name TEXT,
            code TEXT,
            market_value REAL,
            return_pct REAL
        );
        CREATE TABLE portfolio_holdings_nav (
            holding_id TEXT PRIMARY KEY,
            code TEXT,
            snapshot_nav REAL,
            cost_value REAL,
            latest_nav REAL
        );
        CREATE TABLE portfolio_fund_top10 (
            holding_id TEXT,
            report_quarter TEXT,
            stock_code TEXT,
            stock_name TEXT,
            weight_pct REAL
        );
        INSERT INTO portfolio_holdings VALUES ('h1', '财通集成电路产业股票C', '006503', 2600.0, -50.0);
        INSERT INTO portfolio_holdings VALUES ('h2', '易方达标普500指数(QDII-LOF)A', '161125', 260.0, 10.0);
        INSERT INTO portfolio_holdings VALUES ('h3', '易方达全球优质企业混合(QDII)A', '018231', 2086.0, -21.0);
        INSERT INTO portfolio_holdings VALUES ('h4', '广发全球精选股票(QDII)A', '270023', 400.0, 1.0);
        """
    )
    con.commit()
    con.close()

    res = active_exit_audit.build_active_exit_audit(
        db_path=db,
        today=date(2026, 12, 25),
        lot_purchase_dates={"270023": "2026-12-23"},
    )
    assert res["ok"] is True
    s1 = res["disposition_plan"]["step1_cleanup_dust_and_off_charter"]
    assert [x["code"] for x in s1["new_open_7d_locked"]] == ["270023"]
    assert [x["code"] for x in s1["scarce_us_channel_hold"]] == ["161125"]
    s2 = {x["code"]: x for x in res["disposition_plan"]["step2_beta_neutral_c_class_fee_drop"]["items"]}
    assert s2["006503"]["market_scope"] == "cn_domestic"
    assert s2["006503"]["schedule_applicable"] is False


