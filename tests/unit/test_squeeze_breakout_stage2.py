"""Black-box acceptance and regression tests for Stage 2 Squeeze-Breakout verification."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = REPO_ROOT / "docs" / "experiments" / "raw" / "squeeze-breakout-etf-2026-12-25"
PROPOSAL_DIR = REPO_ROOT / "docs" / "research" / "proposals" / "squeeze-breakout-etf-2026-12-25"

STAGE2_SCRIPT = RAW_DIR / "stage2_verification.py"
STAGE2_RESULTS = RAW_DIR / "stage2_results.json"
STAGE2_REPORT = PROPOSAL_DIR / "STAGE2-VERIFICATION-REPORT.md"

EXPECTED_LOCKED_SHA256 = (
    "647caf3e8b89737ced721f72b40263373a8664576d4a1dc600e97492bf3813e1"
)

PROTECTED_EXACT_SHA256 = {
    "docs/research/proposals/squeeze-breakout-etf-2026-12-25/RESEARCH-DRAFT.md": (
        "a5785138e92e1b80c0fcd71c711f6f63aeaa3b3e3835e3260d93051a22d4a634"
    ),
    "docs/experiments/raw/squeeze-breakout-etf-2026-12-25/stage1_trigger_count.py": (
        "7b4dc98bef343fd7fb499fa9592246b84481c6766ede1c5f9f95949089699e10"
    ),
    "docs/experiments/raw/squeeze-breakout-etf-2026-12-25/stage1_results.json": (
        "f85592ea88d5088d2cf7df6142723d815cc935aa0417c4d2e2bb84cfe38d14bf"
    ),
}

COLD_ARCHIVED_PRICE_DIR = REPO_ROOT / "docs/experiments/raw/research-eighth-2026-09-08"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_stage2_module():
    if str(RAW_DIR) not in sys.path:
        sys.path.insert(0, str(RAW_DIR))
    spec = importlib.util.spec_from_file_location("stage2_verification", STAGE2_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def s2_mod():
    return _load_stage2_module()


@pytest.fixture(scope="module")
def results() -> dict:
    return json.loads(STAGE2_RESULTS.read_text(encoding="utf-8"))


def test_zero_parameter_tuning_and_stage1_parity(s2_mod, results: dict) -> None:
    script_text = STAGE2_SCRIPT.read_text(encoding="utf-8")
    assert ".gemini/antigravity/brain" not in script_text
    assert "/scratch/" not in script_text
    for banned_dep in ("scipy", "statsmodels", "sklearn"):
        assert f"import {banned_dep}" not in script_text

    if COLD_ARCHIVED_PRICE_DIR.is_dir():
        task_state, manifest, stage1_res, input_hashes = s2_mod.verify_startup_integrity()
        assert input_hashes["locked_params_sha256"] == EXPECTED_LOCKED_SHA256
    else:
        task_state = json.loads((PROPOSAL_DIR / "task-state.json").read_text(encoding="utf-8"))
        manifest = json.loads((RAW_DIR / "dataset_manifest.json").read_text(encoding="utf-8"))
        stage1_res = json.loads((RAW_DIR / "stage1_results.json").read_text(encoding="utf-8"))
        assert task_state["locked_params_sha256"] == EXPECTED_LOCKED_SHA256
    assert task_state["status"] == "halted_stage1_fail"
    assert results["input_hashes"]["locked_params_sha256"] == EXPECTED_LOCKED_SHA256
    assert results["input_hashes"]["stage1_trigger_count_sha256"] == _sha256(
        RAW_DIR / "stage1_trigger_count.py"
    )
    assert results["input_hashes"]["stage1_results_sha256"] == _sha256(
        RAW_DIR / "stage1_results.json"
    )

    rec = results["reconciliation"]
    assert rec["stage1_parity_verified"] is True
    assert rec["tickers_verified"] == len(manifest["datasets"]) == 36
    assert rec["raw_trigger_counts_vs_scratch"]["A_BROAD"] == (
        stage1_res["gate_summary"]["a_share_broad_base_10y"]
    )
    assert "2019_W50_us_broad_6_triggers_1_cluster" in rec["clustering_examples"]
    assert "159915.SZ" in rec["blocked_dates_baseline_fix_audit"]
    assert "513100.SS" in rec["blocked_dates_baseline_fix_audit"]
    assert set(rec["scratch_10bp_overlay_reconciliation_sample"].keys()) >= {
        "A_BROAD_sma120_100",
        "A_BROAD_sma120_hv_half",
        "US_BROAD_sma120_100",
        "US_BROAD_sma120_hv_half",
    }


def test_pillar1_schema_and_independent_window_invariants(results: dict) -> None:
    p1 = results["pillar1_independent_events"]
    overview = p1["decluster_overview_10y"]
    for group in (
        "A_BROAD",
        "US_BROAD_ALL",
        "US_NATIVE",
        "A_SECTOR",
        "US_SECTOR",
        "BROAD_14_ETFS",
        "BROAD_DEDUP_12_ETFS",
        "ALL_DEDUP_32_ETFS",
    ):
        entry = overview[group]
        assert entry["iso_week_within_market"]["total"] <= entry["raw_triggers_total"]
        assert entry["rolling_7cd_within_market"]["total"] <= entry["raw_triggers_total"]
        assert entry["iso_week_cross_market"]["total"] <= entry["iso_week_within_market"]["total"]

    assert overview["A_BROAD"]["raw_triggers_total"] == 13
    assert overview["A_BROAD"]["iso_week_within_market"]["total"] == 12
    assert overview["A_BROAD"]["iso_week_within_market"]["oos"] == 2
    assert overview["BROAD_DEDUP_12_ETFS"]["raw_triggers_total"] == 36
    assert overview["BROAD_DEDUP_12_ETFS"]["iso_week_within_market"]["total"] == 29

    for branch_key in ("sma120_10y", "sma200_subset_10y"):
        branch = p1[branch_key]
        for group in ("A_BROAD", "US_NATIVE", "BROAD_DEDUP_12_ETFS", "ALL_DEDUP_32_ETFS"):
            assert {"ALL", "IS", "OOS"} <= branch[group].keys()
            all_block = branch[group]["ALL"]
            assert set(all_block["horizons"].keys()) == {"5", "10", "20", "60", "120"}
            assert "l3_trade" in all_block
            h20 = all_block["horizons"]["20"]
            for field in (
                "n_clusters",
                "mean_pct",
                "median_pct",
                "win_rate_pct",
                "t_stat_vs_0",
                "p_val_vs_0",
                "boot_ci95_pct",
                "baseline_pooled_mean_pct",
                "baseline_matched_mean_pct",
                "excess_vs_matched_pp",
                "t_stat_vs_matched",
                "p_val_vs_matched",
                "mc_mean_pct",
                "mc_p_two_sided",
            ):
                assert field in h20

    assert set(p1["fee_sensitivity_10y"]["BROAD_DEDUP_12_ETFS"].keys()) == {"0bp", "10bp", "20bp"}
    assert {"US_NATIVE_FULL_1994_2026", "US_SECTOR_FULL_1999_2026", "A_LONG_2ETF_2014_2026"} <= p1[
        "full_history"
    ].keys()
    assert "BROAD_DEDUP_12_ETFS" in p1["sensitivity_rolling_7cd_and_cross_market"]


def test_pillar2_risk_brake_and_controls_schema(results: dict) -> None:
    p2 = results["pillar2_risk_brake_overlay"]
    assert {"A_BROAD", "US_BROAD", "US_NATIVE", "A_SECTOR", "US_SECTOR"} <= p2[
        "conditional_vol_risk_10y"
    ].keys()

    base = p2["base_10y_10bp_cash0"]
    required_modes = {
        "buy_hold",
        "sma120_100",
        "sma120_entry_brake",
        "sma120_hv_half",
        "sma120_hv_zero",
        "sma120_50",
        "sma120_50_plus_squeeze",
        "sma120_dual_sided",
        "sma200_100",
        "sma200_entry_brake",
        "sma200_hv_half",
        "sma200_hv_zero",
        "sma200_50",
        "sma200_50_plus_squeeze",
        "sma200_dual_sided",
        "expost_match_sma120_hv_half",
        "expost_match_sma120_hv_zero",
        "expost_match_sma200_hv_half",
        "expost_match_sma200_hv_zero",
    }
    for pool in ("A_BROAD", "US_NATIVE", "US_BROAD", "A_SECTOR", "US_SECTOR"):
        assert required_modes <= base[pool].keys()
        for mode in ("sma120_hv_half", "sma120_hv_zero", "sma200_hv_half"):
            block = base[pool][mode]
            assert {"full", "IS", "OOS", "vs_expost_matched_full"} <= block.keys()
            assert "portfolio_block_boot" in block["full"]
            assert "paired_sharpe_p" in block["full"]
            assert "portfolio_block_boot" in block["vs_expost_matched_full"]

    assert {"A_BROAD", "US_BROAD", "US_NATIVE"} <= p2["cash_yield_150bp_10y_10bp"].keys()
    assert set(p2["fee_sensitivity_10y_cash0"].keys()) == {"0bp", "20bp"}
    assert {"US_NATIVE_FULL", "US_SECTOR_FULL", "A_LONG_2ETF_FULL"} <= p2[
        "full_history_10bp_cash0"
    ].keys()


def test_pillar3_candidates_and_verdicts_complete(results: dict) -> None:
    p3 = results["pillar3_multi_indicator_increment"]
    for key in (
        "cn_breadth_b200",
        "us_breadth_b20",
        "momentum_12_1",
        "rv_pctl_756d",
        "cn_margin_financing",
        "us_vix_and_treasury",
        "candidate_verdicts",
    ):
        assert key in p3

    assert "collinearity" in p3["rv_pctl_756d"]
    assert "collinearity_atr_vs_vix" in p3["us_vix_and_treasury"]
    assert "disclosures" in p3["cn_breadth_b200"]["overlay_cn_all_common_sample"]
    assert "disclosures" in p3["cn_margin_financing"]

    verdicts = p3["candidate_verdicts"]
    assert len(verdicts) == 8
    joined_names = " ".join(v["candidate"] for v in verdicts)
    for token in (
        "cn_breadth_b200_overheat_cap70",
        "cn_breadth_b200_weak_brake30",
        "cn_breadth_b200_crash_brake",
        "us_breadth_b20",
        "momentum_12_1",
        "rv_pctl_756d",
        "cn_margin_financing",
        "us_vix",
        "us_10_2_spread",
    ):
        assert token in joined_names
    for item in verdicts:
        assert item["verdict"] in {"ADOPT", "WATCH", "REJECT"}
        assert isinstance(item["rationale"], str) and len(item["rationale"]) > 20


def test_no_lookahead_and_data_quirks_helpers(s2_mod) -> None:
    # 1-2. External breadth/treasury cold-archive checks (run when 2026-12-01 archive is present locally).
    if (REPO_ROOT / s2_mod.CSI300_BREADTH_REL).is_file() and (REPO_ROOT / s2_mod.CN_BREADTH_REL).is_file():
        csi_raw = pd.read_parquet(REPO_ROOT / s2_mod.CSI300_BREADTH_REL)
        invalid_dates = set(
            pd.Series(pd.to_datetime(csi_raw[csi_raw["valid"] != True].index))  # noqa: E712
            .dt.strftime("%Y-%m-%d")
            .tolist()
        )
        assert len(invalid_dates) > 0
        ext = s2_mod.load_pillar3_external_series()
        csi_map = ext["csi300_breadth"]["map"]
        assert invalid_dates.isdisjoint(csi_map.keys())
        assert ext["csi300_breadth"]["end_date"] == "2026-06-30"

        # 2. Treasury series ends 2026-08-31 and never carries forward past missing tail (>5d).
        assert ext["treasury"]["end_date"] == "2026-08-31"
        probe_dates = np.array(["2026-08-31", "2026-09-01", "2026-09-07", "2026-09-10"])
        carried = s2_mod.causal_asof_lookup(
            probe_dates,
            ext["treasury"]["dates"],
            ext["treasury"]["spreads"],
            strictly_prior=False,
            max_calendar_gap_days=5,
        )
        assert np.isfinite(carried[0])
        assert np.isfinite(carried[1])  # <= 1 day gap within 5d holiday tolerance
        assert np.isnan(carried[2])  # 7 days past 2026-08-31 -> MUST remain NaN
        assert np.isnan(carried[3])

    # 3. US -> CN/QDII causal lookup requires strictly src_date < target_date.
    src_dates = np.array(["2026-08-27", "2026-08-28"])
    src_vals = np.array([10.0, 99.0])
    tgt_dates = np.array(["2026-08-28"])
    res_prior = s2_mod.causal_asof_lookup(
        tgt_dates, src_dates, src_vals, strictly_prior=True, max_calendar_gap_days=5
    )
    assert res_prior[0] == pytest.approx(10.0)

    # 4. hv(t) uses t-1 atr20_pct_pctl_prev and t+1 open execution skips BLOCKED_DATES.
    n = 10
    dates = np.array([f"2024-01-{10 + i:02d}" for i in range(n)])
    df_a = pd.DataFrame(
        {
            "date": dates,
            "open": np.full(n, 100.0),
            "close": np.full(n, 110.0),
            "sma120": np.full(n, 100.0),
            "sma200": np.full(n, 100.0),
            "ema20": np.full(n, 105.0),
            "atr20_pct_pctl_prev": np.array([0.5, 0.5, 0.5, 0.5, 0.9, 0.5, 0.5, 0.5, 0.5, 0.5]),
            "signal": np.zeros(n, dtype=bool),
            "box_low": np.full(n, np.nan),
        }
    )
    df_b = df_a.copy()
    df_b.loc[5:, "close"] = 50.0
    df_b.loc[5:, "atr20_pct_pctl_prev"] = 0.99
    w_a = s2_mod.generate_strategy_weights(df_a, "sma120_hv_half", 0, n - 1)
    w_b = s2_mod.generate_strategy_weights(df_b, "sma120_hv_half", 0, n - 1)
    np.testing.assert_allclose(w_a[:5], w_b[:5])
    assert w_a[4] == pytest.approx(0.5)

    # Execution at t+1 open skips blocked dates.
    sim_dates = np.array(["2021-02-05", "2021-02-08", "2021-02-09", "2021-02-10"])
    sim_opens = np.array([10.0, 999.0, 999.0, 10.0])
    sim_closes = np.array([10.0, 10.0, 10.0, 10.0])
    tw = np.array([1.0, 1.0, 1.0, 1.0])
    sim = s2_mod.simulate_target_weights(
        sim_dates,
        sim_opens,
        sim_closes,
        tw,
        lot_size=100,
        blocked={"2021-02-08", "2021-02-09"},
        i0=0,
        i1=3,
        fee_one_way=0.0,
    )
    # Day 0 close decides 1.0, blocked on Feb 8/9, executes at Feb 10 open (10.0) cleanly.
    assert sim["valid"] is True
    assert sim["eq"][-1] == pytest.approx(100_000.0)


def test_stage2_report_and_protected_files_integrity() -> None:
    report = STAGE2_REPORT.read_text(encoding="utf-8")
    for required in (
        "RESEARCH-DRAFT.md",
        "保持原样字节不动",
        "signal_nature",
        "routing_path",
        "raw_triggers vs independent_event_windows",
        "incremental_combination_verdict",
        "## 一句话结论（大白话）",
        "Path A",
        "Path B",
        "eval_predictive_effect.py",
        "eval_overlay_and_risk_brake.py",
        "## 最小决策卡",
        "ADOPT",
        "WATCH",
        "REJECT",
    ):
        assert required in report

    for rel_path, expected_hash in PROTECTED_EXACT_SHA256.items():
        p = REPO_ROOT / rel_path
        assert p.is_file(), f"Missing protected file: {rel_path}"
        assert _sha256(p) == expected_hash, f"Protected file altered: {rel_path}"

    for rel_json in (
        "docs/research/proposals/squeeze-breakout-etf-2026-12-25/task-state.json",
        "docs/experiments/raw/squeeze-breakout-etf-2026-12-25/dataset_manifest.json",
        "docs/experiments/registry.json",
        "docs/experiments/experience.json",
        "docs/experiments/module_winrate.json",
        "docs/research/definitions.v1.json",
    ):
        p = REPO_ROOT / rel_json
        assert p.is_file()
        json.loads(p.read_text(encoding="utf-8"))

    assert (PROPOSAL_DIR / "claim.lock").is_file()
