"""Read-only checks. Run at the repo root with PYTHONPATH=src. No sealed prices."""
import json
import re
from pathlib import Path
from statistics import mean, median

import pandas as pd
from lei_signal.copilot.signal_conflict_audit import evaluate_two_signal_conflict_2x2
from lei_signal.strategy_lab.validation import evaluate_investor_six_rulers


def next_close_example():
    dates = pd.bdate_range("2019-01-01", periods=180)
    weights = pd.Series(1.0, index=dates)
    weights.iloc[70:] = 0
    returns = pd.Series(0.0, index=dates)
    returns.iloc[71] = -0.10
    signal_date = str(dates[70].date())
    sale_date = str(dates[71].date())
    check = evaluate_investor_six_rulers(
        economic_rationale_cn="验证次日收盘才卖出时此前跌幅仍属于原持仓",
        asset_returns=returns, target_weights=weights, cost_one_way=0,
        timestamps={
            "event_time": signal_date + "T15:00:00+08:00",
            "available_time": signal_date + "T15:01:00+08:00",
            "signal_time": signal_date + "T15:02:00+08:00",
            "earliest_exec_time": sale_date + "T15:00:00+08:00",
        },
    )
    result = check["ruler3_four_layer_risk"]
    return {
        "chain_accepted": check["prerequisite_ok"],
        "reported_change_in_down_month_pct": result["paired_worst_month_diag"]["strategy_month_pct"],
        "cash_account_from_same_closes_pct": -10.0,
        "fixture": "100 before signal, 90 at the following close when sale fills; zero fees",
    }


def repeated_event_example():
    dates = pd.bdate_range("2018-01-01", periods=320)
    prices = pd.Series(100.0, index=dates)
    state_a = pd.Series(False, index=dates)
    state_b = state_a.copy()
    state_a.iloc[20:120] = True
    state_a.iloc[160:260] = True
    state_b.iloc[160:260] = True
    prices.iloc[76:] *= 1.1
    prices.iloc[216:] *= 0.9
    result = evaluate_two_signal_conflict_2x2(prices, state_a, state_b)
    return {
        "actual_continuous_runs_per_condition": [1, 1],
        "reported_independent_events": [result["quadrants"][key]["independent_episodes"] for key in ("A1_B0", "A1_B1")],
        "median_pct": [result["quadrants"][key]["episode_median_pct"] for key in ("A1_B0","A1_B1")],
        "verdict": result["outcome"],
        "adjacent_60_trading_day_windows_share": 40,
    }


def published_event_arithmetic():
    report = Path("docs/experiments/cn6-full-lit-regime-2026-12-01.md").read_text()
    outcomes, troughs = [], []
    for line in report.splitlines():
        if re.match(r"^\| \d{4}-\d{2}-\d{2} \|", line) and "开发集" in line:
            column = line.strip("|").split("|")[6]
            outcome, trough = [float(x) for x in re.findall(r"([+-]?\d+(?:\.\d+)?)%", column)]
            outcomes.append(outcome)
            troughs.append(trough)
    if len(outcomes) != 8:
        raise ValueError("Original table differs from the audited eight rows")
    return {"events": len(outcomes), "down": sum(v < 0 for v in outcomes),
            "mean_60d_pct": round(mean(outcomes), 3), "median_adverse_move_pct": round(median(troughs), 3)}


if __name__ == "__main__":
    print(json.dumps({"timing": next_close_example(), "independence": repeated_event_example(),
                      "published_eight_events": published_event_arithmetic()}, indent=2, ensure_ascii=False))
