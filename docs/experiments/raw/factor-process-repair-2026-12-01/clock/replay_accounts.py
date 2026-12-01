#!/usr/bin/env python3
"""Replay the two published account tables using local inputs and read-only sources."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[5]
RAW = REPO / "docs/experiments/raw"
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(RAW / "factor-scorecard-2026-11-29"))

import round12_candidates as r12  # noqa: E402
import round15_candidates as r15  # noqa: E402
import round27_wave as r27  # noqa: E402
import scorecard as sc  # noqa: E402

from lei_signal.strategy_lab.validation import evaluate_investor_six_rulers  # noqa: E402

FULL = RAW / "cn6-full-lit-regime-2026-12-01/cn6_full_lit_results.json"
CONFLICT = RAW / "signal-conflict-breadth-funding-vs-cn6-2026-12-01/conflict_study_results.json"
INPUTS = {
    "沪深300和中证500收盘价": sc.R1 / "cn_futures_spot.parquet",
    "旧程序读取的全球市场收盘价": sc.R2 / "global_cross_asset.parquet",
    "境内十年国债利率": sc.R2 / "cn_bond_yields.parquet",
    "美国十年国债利率": sc.MACRO / "global_rates_fx.parquet",
    "离岸中国大盘基金": sc.MACRO / "ext_global_signals.parquet",
    "宽基基金份额": sc.MACRO / "cn_sse_broad_etf_shares.parquet",
    "国内红利与沪深300收盘价": r15.R5 / "cn_style_indices.parquet",
    "新兴市场美元债基金": r27.R5 / "yf_asia_credit_r27.parquet",
    "含退市的全A宽度": r27.R5 / "cn_all_a_delisted_daily.parquet",
}


def market_and_defense(start: str, end: str) -> tuple[dict[str, pd.Series], pd.DataFrame]:
    hs300 = sc.target("沪深300").loc[start:end]
    idx = hs300.index
    zz500 = sc.target("中证500").reindex(idx).ffill()

    def risk_weights(flag: pd.Series, source: str, frequency: str) -> pd.Series:
        aligned = sc.to_target(flag.astype(float), idx, source, "CN").fillna(0.0)
        return sc.weights_from_flag(aligned, idx, frequency, "risk").fillna(1.0)

    sse = sc.b_sse(85)
    lights = pd.DataFrame(
        {
            "fxi": risk_weights(sc.b_fxi(120), "US", "M"),
            "cnus": risk_weights(sc.b_cnus(0.50), "CN", "M"),
            "emb": risk_weights(r27.b_emb(120), "US", "M"),
            "dvol": sc.weights_from_flag(
                r12.b_cn_vol_live(11.0).reindex(idx).ffill().fillna(1.0), idx, "W", "weight"
            ),
            "div": risk_weights(r15.b_cn_div(120), "CN", "M"),
            "sse": risk_weights(sse, "CN", "W").where(
                idx >= sse.index.min() + pd.Timedelta(days=100)
            ),
        },
        index=idx,
    )
    return {"hs300": hs300, "zz500": zz500}, lights


def read_breadth(index: pd.DatetimeIndex) -> pd.Series:
    breadth = pd.read_parquet(INPUTS["含退市的全A宽度"], columns=["breadth_50_pct"])
    breadth.index = pd.to_datetime(breadth.index)
    return breadth["breadth_50_pct"].reindex(index).dropna()


def legacy_input_check(returns: pd.Series, target: pd.Series, old: dict) -> dict:
    """Compare archived metrics under the old equation to detect input drift."""
    planned = target.reindex(returns.index).ffill().fillna(1.0).clip(0.0, 1.0)
    held = planned.shift(1).fillna(1.0)
    turn = held.diff().abs().fillna(0.0)
    avg = float(held.mean())
    years = max(0.25, (returns.index[-1] - returns.index[0]).days / 365.25)
    strat = returns * held - turn * 0.0005
    nav = (1 + strat).cumprod()
    computed = {
        "avg_weight_pct": round(avg * 100.0, 1),
        "cagr_pct": round((nav.iloc[-1] ** (1.0 / years) - 1) * 100, 2),
        "mdd_pct": round(float((nav / nav.cummax() - 1).min()) * 100, 1),
        "same_weight_cagr_pct": round(((1 + returns * avg).prod() ** (1.0 / years) - 1) * 100, 2),
        "cer_pct": round((strat.mean() - 1.5 * strat.var()) * 252 * 100, 2),
        "ann_turnover": round(float(turn.sum() / years), 2),
    }
    archived = {
        "avg_weight_pct": old["avg_weight_pct"],
        "cagr_pct": old["ruler2_return_and_utility"]["cagr_pct"],
        "mdd_pct": old["ruler3_four_layer_risk"]["mdd_pct"],
        "same_weight_cagr_pct": old["ruler2_return_and_utility"]["same_weight_cagr_pct"],
        "cer_pct": old["ruler2_return_and_utility"]["cer_pct"],
        "ann_turnover": old["ruler4_friction_and_insurance"]["ann_turnover"],
    }
    return {
        "n_return_days": len(returns),
        "range": [str(returns.index[0].date()), str(returns.index[-1].date())],
        "matched_all_archived_checks": computed == archived,
        "mismatches": {
            name: {"archived": archived[name], "reconstructed": computed[name]}
            for name in computed
            if computed[name] != archived[name]
        },
    }


def replay() -> dict:
    full = json.loads(FULL.read_text(encoding="utf-8"))
    conflict = json.loads(CONFLICT.read_text(encoding="utf-8"))
    market, lights = market_and_defense(*full["data_range"])
    baseline = lights.mean(axis=1)
    extreme = (
        lights.lt(0.999).where(lights.notna()).sum(axis=1) / lights.notna().sum(axis=1) >= 0.80
    )
    breadth = read_breadth(baseline.loc[slice(*conflict["breadth_range"])].index)
    ice = breadth.le(18.0)
    breadth_baseline = baseline.reindex(breadth.index)
    if [str(breadth.index[0].date()), str(breadth.index[-1].date())] != conflict["breadth_range"]:
        raise ValueError("Current breadth cache does not span the archived account period")

    studies = (
        (
            FULL,
            full["six_rulers"],
            market,
            {
                "baseline_continuous_6lights": (baseline, None, 6.0),
                "contrarian_cancel_defense_at_ge80": (baseline.mask(extreme, 1.0), baseline, 1.0),
                "defend_only_at_ge80": (
                    pd.Series(1.0, index=baseline.index).mask(extreme, 0.40),
                    baseline,
                    6.0,
                ),
            },
            [
                "2026-11-27T16:00:00-05:00",
                "2026-11-28T05:00:00+08:00",
                "2026-11-30T15:00:00+08:00",
                "2026-12-01T15:00:00+08:00",
            ],
        ),
        (
            CONFLICT,
            conflict["six_rulers_conflict"],
            {name: values.reindex(breadth.index) for name, values in market.items()},
            {
                "baseline_cn6": (breadth_baseline, None, 6.0),
                "override_buy_when_breadth_ice": (
                    breadth_baseline.mask(ice, 1.0),
                    breadth_baseline,
                    1.0,
                ),
            },
            [
                "2026-10-23T15:00:00+08:00",
                "2026-10-23T18:00:00+08:00",
                "2026-10-23T18:30:00+08:00",
                "2026-10-26T15:00:00+08:00",
            ],
        ),
    )
    input_fingerprints = {}
    for description, path in INPUTS.items():
        with path.open("rb") as handle:
            input_fingerprints[description] = {
                "path_from_home": str(path.relative_to(Path.home())),
                "sha256": hashlib.file_digest(handle, "sha256").hexdigest(),
            }
    result = {
        "qualification": "已读历史按原规则回放。"
        "原研究未封存逐日输入，输入一致性只核对原成绩所能提供的数值。",
        "local_inputs": input_fingerprints,
        "studies": {},
    }
    for file, archived, prices, plans, timestamps in studies:
        report = result["studies"][file.parent.name] = {}
        chain = dict(
            zip(
                ("event_time", "available_time", "signal_time", "earliest_exec_time"),
                timestamps,
                strict=True,
            )
        )
        for index_name, close in prices.items():
            rr = close.pct_change().dropna()
            report[index_name] = {}
            for split, returns in (
                ("explore", rr.loc[: sc.EXPLORE_END]),
                ("holdout", rr.loc[sc.HOLD_START :]),
            ):
                rows = report[index_name][split] = {}
                for name, (target, existing, share) in plans.items():
                    old = archived[index_name][split][name]
                    check = legacy_input_check(returns, target, old)
                    updated = evaluate_investor_six_rulers(
                        economic_rationale_cn=old["economic_rationale_cn"],
                        asset_returns=returns,
                        target_weights=target.reindex(returns.index),
                        existing_portfolio_weights=existing.reindex(returns.index)
                        if existing is not None
                        else None,
                        existing_weight_share=share,
                        timestamps=chain,
                        purpose=old["purpose"],
                        n_shifts=300,
                    )
                    rows[name] = {
                        "input_check": check,
                        "archived_verdict": old["verdict"],
                        "corrected": updated,
                    }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-results", action="store_true", help="write next to this script instead of stdout"
    )
    options = parser.parse_args()
    output = json.dumps(replay(), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if options.write_results:
        Path(__file__).with_name("replayed_accounts.json").write_text(output, encoding="utf-8")
    else:
        sys.stdout.write(output)
