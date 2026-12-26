"""Unit & integrity tests for low-turnover SMA200 + HV half-position shared-capital portfolio."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = REPO_ROOT / "docs/experiments/raw/low-turnover-hv-brake-portfolio-2026-12-25"
PROPOSAL_DIR = REPO_ROOT / "docs/research/proposals/low-turnover-hv-brake-portfolio-2026-12-25"

if str(RAW_DIR) not in sys.path:
    sys.path.insert(0, str(RAW_DIR))

import run_portfolio_hv_brake as lp  # noqa: E402


def _synthetic_panel(n: int = 80) -> dict:
    dates = pd.bdate_range("2021-01-04", periods=n).strftime("%Y-%m-%d").to_numpy()
    ts = pd.to_datetime(dates)
    iso = ts.isocalendar()
    iso_keys = list(zip(iso["year"].tolist(), iso["week"].tolist()))
    is_week_end = np.array(
        [i == n - 1 or iso_keys[i] != iso_keys[i + 1] for i in range(n)],
        dtype=bool,
    )
    # Asset A: rises, chops near MA, drops; Asset B: stays below MA
    close_a = np.full(n, 100.0)
    close_a[:15] = 105.0
    close_a[15:25] = 100.5  # inside +/-2% band of 100
    close_a[25:35] = 99.0   # inside +/-2% band of 100 (should NOT exit band2!)
    close_a[35:50] = 97.0   # below 98 (exits band2)
    close_a[50:] = 103.0    # above 102 (re-enters band2)

    open_a = close_a.copy()
    sma200_a = np.full(n, 100.0)
    atr_pctl_a = np.full(n, 0.50)
    atr_pctl_a[5:10] = 0.85   # > 0.80 -> engage hv_half
    atr_pctl_a[10:15] = 0.75  # between 0.70 and 0.80 -> daily releases, hyst stays 0.5
    atr_pctl_a[15:20] = 0.65  # <= 0.70 -> hyst releases

    close_b = np.full(n, 90.0)
    open_b = close_b.copy()
    sma200_b = np.full(n, 100.0)
    atr_pctl_b = np.full(n, 0.50)

    return {
        "dates": dates,
        "is_week_end": is_week_end,
        "tickers": ["A", "B"],
        "data": {
            "A": {"open": open_a, "close": close_a, "sma120": sma200_a, "sma200": sma200_a, "atr_pctl_prev": atr_pctl_a},
            "B": {"open": open_b, "close": close_b, "sma120": sma200_b, "sma200": sma200_b, "atr_pctl_prev": atr_pctl_b},
        },
    }


def test_hysteresis_band_and_hv_hyst_semantics():
    panel = _synthetic_panel()
    st_daily = lp.compute_asset_target_states(panel, "band2_sma200", "hv_half_daily")
    st_hyst = lp.compute_asset_target_states(panel, "band2_sma200", "hv_half_hyst")

    # Day 0: close=105 > 102 -> trend_in=True, atr=0.5 -> 1.0
    assert st_daily["A"][0] == 1.0
    assert st_hyst["A"][0] == 1.0
    # Day 5..9: atr=0.85 > 0.80 -> both 0.5
    assert np.all(st_daily["A"][5:10] == 0.5)
    assert np.all(st_hyst["A"][5:10] == 0.5)
    # Day 10..14: atr=0.75 -> daily releases to 1.0, hyst stays at 0.5
    assert np.all(st_daily["A"][10:15] == 1.0)
    assert np.all(st_hyst["A"][10:15] == 0.5)
    # Day 15..19: atr=0.65 <= 0.70 -> hyst releases to 1.0
    assert np.all(st_hyst["A"][15:20] == 1.0)
    # Day 25..34: close=99 inside [98, 102] -> stays long (1.0)
    assert np.all(st_hyst["A"][25:35] == 1.0)
    # Day 35..49: close=97 < 98 -> exits (0.0)
    assert np.all(st_hyst["A"][35:50] == 0.0)
    # Day 50+: close=103 > 102 -> re-enters (1.0)
    assert np.all(st_hyst["A"][50:] == 1.0)
    # Asset B always below MA -> 0.0
    assert np.all(st_hyst["B"] == 0.0)


def test_weekly_cadence_ignores_midweek_whipsaw():
    panel = _synthetic_panel(30)
    # Make Asset A dip below 95 ONLY on Tuesday/Wednesday (idx 6, 7), recover on Friday (idx 9)
    panel["data"]["A"]["close"][:] = 105.0
    panel["data"]["A"]["close"][6] = 90.0
    panel["data"]["A"]["close"][7] = 90.0
    st_weekly = lp.compute_asset_target_states(panel, "weekly_sma200", "base")
    st_daily = lp.compute_asset_target_states(panel, "daily_sma200", "base")
    assert st_daily["A"][6] == 0.0
    assert st_weekly["A"][6] == 1.0
    assert st_weekly["A"][7] == 1.0


def test_shared_capital_idle_cash_no_renormalization_and_conservation():
    panel = _synthetic_panel()
    st = lp.compute_asset_target_states(panel, "band2_sma200", "hv_half_hyst")
    weights = {"A": 0.25, "B": 0.75}
    sim = lp.simulate_shared_portfolio(
        panel, weights, lot_size=100, target_states=st, fee_one_way=0.001, cash_yield=0.015
    )
    assert sim["max_accounting_err"] < 1e-6
    # B is always 0 -> portfolio exposure must never exceed ~26% (idle B budget stays cash!)
    assert float(sim["exposure"].max()) <= 0.27
    # When A is in hv_half (days 6..15), exposure ~12.5%
    assert 0.10 <= float(sim["exposure"][8]) <= 0.15


def test_blocked_date_defers_only_halted_ticker():
    panel = _synthetic_panel(30)
    # Rename A to 159915.SZ and put 2021-02-08/09 into dates at idx 1, 2
    dates = list(panel["dates"])
    dates[0] = "2021-02-05"
    dates[1] = "2021-02-08"
    dates[2] = "2021-02-09"
    dates[3] = "2021-02-10"
    panel["dates"] = np.array(dates)
    panel["tickers"] = ["159915.SZ", "510300.SS"]
    panel["data"]["159915.SZ"] = panel["data"].pop("A")
    panel["data"]["510300.SS"] = {k: v.copy() for k, v in panel["data"]["159915.SZ"].items()}
    panel["data"].pop("B")

    st = {"159915.SZ": np.ones(30), "510300.SS": np.ones(30)}
    sim = lp.simulate_shared_portfolio(
        panel, {"159915.SZ": 0.5, "510300.SS": 0.5}, lot_size=100, target_states=st, fee_one_way=0.001
    )
    # On idx 1 (2021-02-08), only 510300.SS fills (~50% exposure); 159915.SZ stays halted on 02-08 & 02-09, fills on 02-10 (idx 3)
    assert 0.45 <= sim["exposure"][1] <= 0.52
    assert 0.45 <= sim["exposure"][2] <= 0.52
    assert sim["exposure"][3] >= 0.95
    assert sim["max_accounting_err"] < 1e-6


def test_strict_no_lookahead_on_real_panel():
    cold_price_dir = REPO_ROOT / "docs/experiments/raw/research-eighth-2026-09-08"
    if cold_price_dir.is_dir():
        frames, _ = lp.load_verified_tickers()
        cfg = lp.PORTFOLIOS["PORT_CNY_LONG3"]
        tickers = list(cfg["weights"].keys())
        weights = cfg["weights"]
        panel_orig = lp.build_common_panel(frames, tickers, cfg["min_start_date"])
        cut = 1500
    else:
        panel_orig = _synthetic_panel(200)
        tickers = list(panel_orig["tickers"])
        weights = {"A": 0.5, "B": 0.5}
        cut = 100

    # Recompute is_week_end strictly on the truncated calendar [:cut+1] (no reliance on future dates)
    trunc_dates = panel_orig["dates"][: cut + 1]
    ts = pd.to_datetime(trunc_dates)
    iso = ts.isocalendar()
    iso_keys = list(zip(iso["year"].tolist(), iso["week"].tolist()))
    trunc_week_end = np.array(
        [idx == len(trunc_dates) - 1 or iso_keys[idx] != iso_keys[idx + 1] for idx in range(len(trunc_dates))],
        dtype=bool,
    )
    panel_pert = {
        "dates": panel_orig["dates"].copy(),
        "is_week_end": panel_orig["is_week_end"].copy(),
        "tickers": list(tickers),
        "data": {t: {k: v.copy() for k, v in d.items()} for t, d in panel_orig["data"].items()},
    }
    # Perturb ALL future prices & indicators strictly after cut by +50%
    for t in tickers:
        for k in ["open", "close", "sma120", "sma200"]:
            panel_pert["data"][t][k][cut + 1 :] *= 1.5
        panel_pert["data"][t]["atr_pctl_prev"][cut + 1 :] = 0.99

    # Also verify trunc_week_end matches panel_orig[:cut] strictly before the boundary bar
    assert np.array_equal(trunc_week_end[:-1], panel_orig["is_week_end"][:cut])

    for bname, brk in [("band2_sma200", "hv_half_hyst"), ("weekly_band2_sma200", "hv_half_weekly_hyst")]:
        st1 = lp.compute_asset_target_states(panel_orig, bname, brk)
        st2 = lp.compute_asset_target_states(panel_pert, bname, brk)
        for t in tickers:
            assert np.array_equal(st1[t][: cut + 1], st2[t][: cut + 1])
        sim1 = lp.simulate_shared_portfolio(panel_orig, weights, 100, st1)
        sim2 = lp.simulate_shared_portfolio(panel_pert, weights, 100, st2)
        assert np.allclose(sim1["equity"][: cut + 1], sim2["equity"][: cut + 1], atol=1e-9)


def test_protocol_hash_and_result_artifact_integrity():
    ts = json.loads((PROPOSAL_DIR / "task-state.json").read_text(encoding="utf-8"))
    assert lp.sha256_file(PROPOSAL_DIR / "PROTOCOL.md") == ts["protocol_sha256"]

    res_path = RAW_DIR / "portfolio_results.json"
    assert res_path.exists()
    res = json.loads(res_path.read_text(encoding="utf-8"))
    assert res["protocol_sha256"] == ts["protocol_sha256"]
    for pname in lp.PORTFOLIOS:
        assert pname in res["portfolios"]
        for vkey, vdata in res["portfolios"][pname]["variants_10bp_0cash"].items():
            assert vdata["max_accounting_err"] < 1e-4, f"{pname}/{vkey} accounting error"
    # Verify exact 6 pre-registered gate candidates and separate exploratory block
    assert len(res["acceptance_gate_evaluation"]) == 6
    assert "weekly_band2_sma200__hv_half_weekly_hyst" not in res["acceptance_gate_evaluation"]
    assert "weekly_band2_sma200__hv_half_weekly_hyst" in res["exploratory_extension_evaluation"]
    for k, g in res["acceptance_gate_evaluation"].items():
        assert g["preregistered"] is True
        assert g["verdict"] in {"ADOPT", "WATCH", "REJECT"}
    # Verify exact bisected ex-post exposure matching accuracy (<= 0.3pp error across all core portfolios)
    for pname in ["PORT_CNY_CROSS", "PORT_CNY_LONG3", "PORT_USD_NATIVE_LONG"]:
        vm = res["portfolios"][pname]["variants_10bp_0cash"]
        for vkey, vdata in vm.items():
            if vkey.endswith("__expost_match"):
                assert abs(vdata["expost_exp_err_pp"]) <= 0.3, f"{pname}/{vkey} exp err {vdata['expost_exp_err_pp']}pp"
