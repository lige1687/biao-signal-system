"""Standalone local zero-friction RMB counterfactual attribution & friction-leakage CLI (Top 7).

Re-exports all core & engine symbols so callers can import directly from `lei_signal.copilot.trade_attrib`
or invoke `python3 -m lei_signal.copilot.trade_attrib`.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from lei_signal.copilot.trade_attrib_core import (  # noqa: F401
    CENT,
    DEFAULT_FWD_OBS_DB,
    DEFAULT_LEDGER_DIR,
    DEFAULT_LEI_HOME,
    DEFAULT_REPO_ROOT,
    DEFAULT_STRAT_PORT_DB,
    DEFAULT_WAVE1_INAV_DIR,
    DEFAULT_WAVE1_MRF_DIR,
    LOW_SAMPLE_MIN_DAYS,
    LOW_SAMPLE_MIN_TRADES,
    LOW_SAMPLE_WARNING_BANNER,
    PRICE_Q,
    SHARE_Q,
    US_QDII_SPECS,
    ZERO,
    LedgerStore,
    PublicMarketResolver,
    TradeRecord,
    _FORBIDDEN_PATH_TOKENS,
    _assert_public_path,
    _clean_float,
    _d,
    _money,
    _q_price,
    _q_shares,
    build_cli_trade,
    make_trade_id,
    normalize_code,
    normalize_side,
    parse_date_and_time,
    parse_trade_file,
    validate_trade_accounting,
)
from lei_signal.copilot.trade_attrib_engine import (  # noqa: F401
    FifoLot,
    _build_composite_benchmark_nav,
    _build_low_sample_guard,
    _export_staged_shadow_to_fwd_obs_schema,
    _simulate_cashflow_counterfactual_nav_series,
    compute_xirr,
    materialize_duckdb_and_verify,
    parse_benchmark_spec,
    read_forward_observation_shadow,
    read_strategy_portfolios_shadow,
    run_staged_rule_shadow,
)

# ---------------------------------------------------------------------------
# Master Attribution Engine
# ---------------------------------------------------------------------------
def run_attribution(
    *,
    trades: list[TradeRecord],
    resolver: PublicMarketResolver,
    as_of_date: str | None = None,
    benchmark_spec: str = "510300",
    broker_rate_bps: Decimal = Decimal("1.0"),
    baseline_fee_bps: Decimal = Decimal("1.0"),
    qdii_max_premium_pct: Decimal = Decimal("2.0"),
    fwd_obs_db: Path = DEFAULT_FWD_OBS_DB,
    strat_port_db: Path = DEFAULT_STRAT_PORT_DB,
    shadow_db_out: Path | None = None,
    duckdb_out: Path | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    if not trades:
        raise ValueError("No trades in ledger")

    # Determine as_of_date from latest common public mark date if not specified
    if as_of_date is None:
        bench_codes = [c for c, _ in parse_benchmark_spec(benchmark_spec)]
        all_codes = sorted({t.code for t in trades} | set(bench_codes))
        latest_dates = []
        for c in all_codes:
            s = resolver.get_price_series(c)
            if s:
                latest_dates.append(max(s.keys()))
        as_of_date = min(latest_dates) if latest_dates else max(t.confirm_date for t in trades)

    # Filter trades on or before as_of_date
    active_trades = [t for t in trades if t.trade_date <= as_of_date]
    guard = _build_low_sample_guard(active_trades, as_of_date)

    # 1. Exact Decimal FIFO Accounting & Per-Trade Friction Diagnostics
    fifo_lots: dict[tuple[str, str], list[FifoLot]] = {}
    open_shares_by_code: dict[str, Decimal] = {}
    total_buy_out = ZERO
    total_sell_in = ZERO
    total_div_in = ZERO
    total_explicit_fees = ZERO
    gross_realized_pnl = ZERO

    # Friction totals (strictly partitioned: Explicit Cash vs Implicit Execution)
    explicit_non_cliff_fees = ZERO
    min5_excess_total = ZERO
    redemption_cliff_7d_total = ZERO
    redemption_cliff_30d_total = ZERO
    redemption_cliff_total = ZERO
    qdii_prem_causal_total = ZERO
    qdii_prem_official_total = ZERO
    otc_transit_lag_total = ZERO

    trade_diagnostics: list[dict[str, Any]] = []
    daily_flows: dict[str, tuple[Decimal, Decimal]] = {}
    xirr_flows: list[tuple[date, float]] = []
    broker_rate = broker_rate_bps / Decimal("10000")

    for tr in active_trades:
        validate_trade_accounting(tr)
        total_explicit_fees += tr.explicit_fee_rmb
        b_prev, w_prev = daily_flows.get(tr.trade_date, (ZERO, ZERO))
        if tr.side == "buy":
            total_buy_out += abs(tr.cash_flow_rmb)
            daily_flows[tr.trade_date] = (b_prev + abs(tr.cash_flow_rmb), w_prev)
            xirr_flows.append((date.fromisoformat(tr.trade_date), float(tr.cash_flow_rmb)))
        elif tr.side == "sell":
            total_sell_in += tr.cash_flow_rmb
            daily_flows[tr.trade_date] = (b_prev, w_prev + tr.cash_flow_rmb)
            xirr_flows.append((date.fromisoformat(tr.trade_date), float(tr.cash_flow_rmb)))
        elif tr.side == "dividend_cash":
            total_div_in += tr.cash_flow_rmb
            daily_flows[tr.trade_date] = (b_prev, w_prev + tr.cash_flow_rmb)
            xirr_flows.append((date.fromisoformat(tr.trade_date), float(tr.cash_flow_rmb)))

        # Per-trade friction buckets
        min5_excess = ZERO
        cliff_fee = ZERO
        cliff_bucket = "none"
        cliff_audit_flag = ""
        fifo_held_days: int | None = None
        realized_ex_fee = ZERO

        qdii_prem_causal = ZERO
        qdii_prem_official = ZERO
        qdii_prem_causal_pct: float | None = None
        qdii_prem_official_pct: float | None = None
        qdii_fair_nav_str = ""
        qdii_off_nav_str = ""

        otc_transit_cost = ZERO
        otc_transit_days = max(0, (date.fromisoformat(tr.confirm_date) - date.fromisoformat(tr.trade_date)).days)
        otc_decision_nav_str = ""

        # Bucket 1: Broker min-5-RMB excess drag
        if tr.channel == "broker_etf" and tr.side in ("buy", "sell"):
            prop_fee = _money(tr.trade_value_rmb * broker_rate)
            if tr.explicit_fee_rmb >= Decimal("5.00") and prop_fee < Decimal("5.00"):
                min5_excess = _money(min(tr.explicit_fee_rmb, Decimal("5.00")) - prop_fee)
                min5_excess_total += min5_excess

        # FIFO lot update + Bucket 2: Redemption-cliff fee classification
        key = (tr.account_id, tr.code)
        if tr.side in ("buy", "dividend_reinvest"):
            cost_basis = tr.trade_value_rmb if tr.side == "buy" else ZERO
            unit_c = (cost_basis / tr.shares) if tr.shares > ZERO else ZERO
            fifo_lots.setdefault(key, []).append(
                FifoLot(
                    lot_id=tr.trade_id,
                    account_id=tr.account_id,
                    code=tr.code,
                    channel=tr.channel,
                    trade_date=tr.trade_date,
                    confirm_date=tr.confirm_date,
                    remaining_shares=tr.shares,
                    remaining_cost_rmb=cost_basis,
                    unit_cost_rmb=unit_c,
                )
            )
            open_shares_by_code[tr.code] = _q_shares(open_shares_by_code.get(tr.code, ZERO) + tr.shares)
            explicit_non_cliff_fees += tr.explicit_fee_rmb
        elif tr.side == "sell":
            lots = fifo_lots.get(key, [])
            rem_to_sell = tr.shares
            matched_cost = ZERO
            lot_matches: list[tuple[Decimal, int]] = []
            for lot in lots:
                if rem_to_sell <= ZERO:
                    break
                if lot.remaining_shares <= ZERO:
                    continue
                if rem_to_sell >= lot.remaining_shares:
                    take_sh = lot.remaining_shares
                    take_cost = lot.remaining_cost_rmb  # exact exhaustion -> zero rounding leak!
                    lot.remaining_shares = ZERO
                    lot.remaining_cost_rmb = ZERO
                else:
                    take_sh = rem_to_sell
                    take_cost = _money(lot.remaining_cost_rmb * (take_sh / lot.remaining_shares))
                    lot.remaining_shares = _q_shares(lot.remaining_shares - take_sh)
                    lot.remaining_cost_rmb = _money(lot.remaining_cost_rmb - take_cost)
                rem_to_sell = _q_shares(rem_to_sell - take_sh)
                matched_cost += take_cost
                held_d = max(0, (date.fromisoformat(tr.confirm_date) - date.fromisoformat(lot.confirm_date)).days)
                lot_matches.append((take_sh, held_d))

            if rem_to_sell > Decimal("0.001"):
                raise ValueError(
                    f"Sell shares exceed FIFO holdings for {tr.account_id}/{tr.code} on {tr.trade_date}: short {rem_to_sell}"
                )
            open_shares_by_code[tr.code] = _q_shares(open_shares_by_code.get(tr.code, ZERO) - tr.shares)
            realized_ex_fee = _money(tr.trade_value_rmb - matched_cost)
            gross_realized_pnl += realized_ex_fee

            if lot_matches:
                # Weighted average / minimum held days for audit
                min_held = min(d for _, d in lot_matches)
                fifo_held_days = min_held
                if tr.channel == "alipay_otc":
                    # Proportion of sold shares in <7d and 7..29d cliffs
                    sh_7d = sum((sh for sh, d in lot_matches if d < 7), ZERO)
                    sh_30d = sum((sh for sh, d in lot_matches if 7 <= d < 30), ZERO)
                    tot_m = sum((sh for sh, _ in lot_matches), ZERO)
                    if tot_m > ZERO and (sh_7d > ZERO or sh_30d > ZERO):
                        # Allocate actual explicit_fee_rmb across statutory cliff weights (no double-count!)
                        est_7d = _money(tr.trade_value_rmb * (sh_7d / tot_m) * Decimal("0.015"))
                        est_30d = _money(tr.trade_value_rmb * (sh_30d / tot_m) * Decimal("0.005"))
                        est_tot = est_7d + est_30d
                        if tr.explicit_fee_rmb > ZERO:
                            cliff_fee = tr.explicit_fee_rmb
                            if est_tot > ZERO:
                                c7 = _money(cliff_fee * (est_7d / est_tot))
                                c30 = _money(cliff_fee - c7)
                            else:
                                c7, c30 = (cliff_fee, ZERO) if sh_7d > ZERO else (ZERO, cliff_fee)
                            redemption_cliff_7d_total += c7
                            redemption_cliff_30d_total += c30
                            redemption_cliff_total += cliff_fee
                            cliff_bucket = "cliff_7d_1.5pct" if sh_7d > ZERO and sh_30d == ZERO else (
                                "cliff_30d_0.5pct" if sh_30d > ZERO and sh_7d == ZERO else "cliff_mixed_7d_30d"
                            )
                        else:
                            cliff_audit_flag = f"MISSING_FEE_WARNING: held={min_held}d, statutory est={est_tot} RMB"
                            explicit_non_cliff_fees += tr.explicit_fee_rmb
                    else:
                        explicit_non_cliff_fees += tr.explicit_fee_rmb
                else:
                    explicit_non_cliff_fees += tr.explicit_fee_rmb
            else:
                explicit_non_cliff_fees += tr.explicit_fee_rmb
        else:
            explicit_non_cliff_fees += tr.explicit_fee_rmb

        # Bucket 3: QDII Execution Premium Paid Above Fair-Value NAV
        if tr.channel == "broker_etf" and tr.side in ("buy", "sell") and tr.code in US_QDII_SPECS:
            causal_nav, off_nav, _ = resolver.get_qdii_fair_nav(tr.code, tr.trade_date)
            sign = Decimal("1") if tr.side == "buy" else Decimal("-1")
            if causal_nav and causal_nav > ZERO:
                qdii_fair_nav_str = str(causal_nav)
                qdii_prem_causal = _money(sign * (tr.fill_price - causal_nav) * tr.shares)
                qdii_prem_causal_pct = round(float((tr.fill_price / causal_nav - Decimal("1")) * Decimal("100")), 2)
                qdii_prem_causal_total += qdii_prem_causal
            if off_nav and off_nav > ZERO:
                qdii_off_nav_str = str(off_nav)
                qdii_prem_official = _money(sign * (tr.fill_price - off_nav) * tr.shares)
                qdii_prem_official_pct = round(float((tr.fill_price / off_nav - Decimal("1")) * Decimal("100")), 2)
                qdii_prem_official_total += qdii_prem_official

        # Bucket 4: OTC Cross-Border / Post-Cutoff Transit Lag Cost
        if tr.channel == "alipay_otc" and tr.side in ("buy", "sell"):
            _, dec_nav = resolver.get_price_on_or_before(tr.code, tr.trade_date)
            if dec_nav and dec_nav > ZERO:
                otc_decision_nav_str = str(dec_nav)
                sign = Decimal("1") if tr.side == "buy" else Decimal("-1")
                otc_transit_cost = _money(sign * (tr.fill_price - dec_nav) * tr.shares)
                otc_transit_lag_total += otc_transit_cost

        trade_diagnostics.append({
            "trade_id": tr.trade_id,
            "trade_date": tr.trade_date,
            "confirm_date": tr.confirm_date,
            "code": tr.code,
            "name": tr.name,
            "side": tr.side,
            "channel": tr.channel,
            "shares": float(tr.shares),
            "fill_price": float(tr.fill_price),
            "trade_value_rmb": float(tr.trade_value_rmb),
            "explicit_fee_rmb": float(tr.explicit_fee_rmb),
            "cash_flow_rmb": float(tr.cash_flow_rmb),
            "realized_ex_fee_rmb": float(realized_ex_fee),
            "fifo_min_held_days": fifo_held_days,
            "min5_excess_rmb": float(min5_excess),
            "redemption_cliff_fee_rmb": float(cliff_fee),
            "redemption_cliff_bucket": cliff_bucket,
            "cliff_audit_flag": cliff_audit_flag,
            "qdii_causal_inav": float(qdii_fair_nav_str) if qdii_fair_nav_str else None,
            "qdii_official_nav": float(qdii_off_nav_str) if qdii_off_nav_str else None,
            "qdii_premium_causal_pct": qdii_prem_causal_pct,
            "qdii_premium_official_pct": qdii_prem_official_pct,
            "qdii_premium_cost_causal_rmb": float(qdii_prem_causal),
            "qdii_premium_cost_official_rmb": float(qdii_prem_official),
            "otc_decision_nav": float(otc_decision_nav_str) if otc_decision_nav_str else None,
            "otc_transit_lag_days": otc_transit_days,
            "after_cutoff_1500": tr.after_cutoff_1500,
            "otc_transit_lag_cost_rmb": float(otc_transit_cost),
        })

    # 2. Mark Open Positions at as_of_date (Both Market Close & QDII Fair-NAV)
    ending_mv = ZERO
    ending_fair_nav_mv = ZERO
    open_cost_ex_fee = ZERO
    open_positions_summary: list[dict[str, Any]] = []
    for (acct_id, code), lots in sorted(fifo_lots.items()):
        rem_sh = sum((l.remaining_shares for l in lots), ZERO)
        rem_cost = sum((l.remaining_cost_rmb for l in lots), ZERO)
        if rem_sh <= ZERO:
            continue
        mark_dt, mark_px = resolver.get_price_on_or_before(code, as_of_date)
        if mark_px is None:
            mark_px = lots[-1].unit_cost_rmb
            mark_dt = lots[-1].confirm_date
        mv = _money(rem_sh * mark_px)
        ending_mv += mv
        open_cost_ex_fee += rem_cost

        fair_px = mark_px
        embedded_prem_rmb = ZERO
        if code in US_QDII_SPECS:
            c_nav, o_nav, _ = resolver.get_qdii_fair_nav(code, as_of_date)
            fair_px = o_nav or c_nav or mark_px
            embedded_prem_rmb = _money((mark_px - fair_px) * rem_sh)
        ending_fair_nav_mv += _money(rem_sh * fair_px)
        open_positions_summary.append({
            "account_id": acct_id,
            "code": code,
            "open_shares": str(rem_sh),
            "cost_basis_ex_fee_rmb": str(rem_cost),
            "mark_date": mark_dt,
            "mark_price": str(mark_px),
            "market_value_rmb": str(mv),
            "unrealized_ex_fee_rmb": str(_money(mv - rem_cost)),
            "fair_nav_mark_price": str(fair_px),
            "embedded_qdii_premium_rmb": str(embedded_prem_rmb),
        })

    gross_unrealized_pnl = _money(ending_mv - open_cost_ex_fee)
    net_invested_rmb = _money(total_buy_out - total_sell_in - total_div_in)
    net_pnl_cashflow = _money(ending_mv - net_invested_rmb)
    net_pnl_fifo_decomp = _money(gross_realized_pnl + gross_unrealized_pnl + total_div_in - total_explicit_fees)
    reconciliation_diff = _money(net_pnl_cashflow - net_pnl_fifo_decomp)
    fee_partition_diff = _money(total_explicit_fees - (explicit_non_cliff_fees + redemption_cliff_total))

    # Strict 0.01 RMB reconciliation check
    if abs(reconciliation_diff) > CENT:
        raise AssertionError(
            f"RMB PnL reconciliation breach: cashflow={net_pnl_cashflow}, fifo={net_pnl_fifo_decomp}, diff={reconciliation_diff}"
        )
    if abs(fee_partition_diff) > CENT:
        raise AssertionError(
            f"Fee partition breach: total={total_explicit_fees}, sum={explicit_non_cliff_fees + redemption_cliff_total}"
        )

    # 3. Actual Daily Equity Curve, Unitized TWR, & Max Drawdown
    first_dt = active_trades[0].trade_date
    all_codes_held = sorted({t.code for t in active_trades})
    price_maps = {c: resolver.get_price_series(c) for c in all_codes_held}
    union_dates = sorted({d for s in price_maps.values() for d in s.keys() if first_dt <= d <= as_of_date} | {t.trade_date for t in active_trades})

    trades_by_day: dict[str, list[TradeRecord]] = {}
    for tr in active_trades:
        trades_by_day.setdefault(tr.trade_date, []).append(tr)

    daily_curve: list[dict[str, Any]] = []
    cur_sh: dict[str, Decimal] = {}
    last_px_map: dict[str, Decimal] = {}
    cum_buy = ZERO
    cum_in = ZERO
    port_units = 0.0
    nav_idx = 1.0
    peak_nav = 1.0
    max_dd_twr_pct = 0.0
    peak_pnl_rmb = ZERO
    max_dd_rmb = ZERO

    for d in union_dates:
        # Step 1: Update market prices for PRIOR holdings before applying day-d trades (GIPS EOD unitization!)
        for c in list(cur_sh.keys()):
            if d in price_maps.get(c, {}):
                last_px_map[c] = _q_price(price_maps[c][d])
            elif c not in last_px_map:
                _, p0 = resolver.get_price_on_or_before(c, d)
                if p0 is not None:
                    last_px_map[c] = p0

        day_div = ZERO
        for tr in trades_by_day.get(d, []):
            if tr.side == "dividend_cash":
                day_div += tr.cash_flow_rmb

        mv_pre = ZERO
        for c, sh in cur_sh.items():
            if sh > ZERO:
                mv_pre += _money(sh * last_px_map.get(c, ZERO))

        if port_units > 1e-12 and float(mv_pre + day_div) > 0.0:
            nav_pre = float(mv_pre + day_div) / port_units
        else:
            nav_pre = nav_idx

        # Step 2: Apply day-d external buys/sells
        day_buy = ZERO
        day_sell = ZERO
        for tr in trades_by_day.get(d, []):
            if tr.side in ("buy", "dividend_reinvest"):
                cur_sh[tr.code] = _q_shares(cur_sh.get(tr.code, ZERO) + tr.shares)
                if d in price_maps.get(tr.code, {}):
                    last_px_map[tr.code] = _q_price(price_maps[tr.code][d])
                else:
                    last_px_map[tr.code] = tr.fill_price
                if tr.side == "buy":
                    day_buy += abs(tr.cash_flow_rmb)
            elif tr.side == "sell":
                cur_sh[tr.code] = _q_shares(cur_sh.get(tr.code, ZERO) - tr.shares)
                if d in price_maps.get(tr.code, {}):
                    last_px_map[tr.code] = _q_price(price_maps[tr.code][d])
                else:
                    last_px_map[tr.code] = tr.fill_price
                day_sell += tr.cash_flow_rmb

        mv_d = ZERO
        for c, sh in cur_sh.items():
            if sh > ZERO:
                mv_d += _money(sh * last_px_map.get(c, ZERO))

        # Cash dividend is an income return (already in nav_pre) that gets distributed out of portfolio
        ext_net_units_delta = float(day_buy - day_sell - day_div)
        if day_buy > ZERO or day_sell > ZERO or day_div > ZERO:
            port_units += ext_net_units_delta / nav_pre if nav_pre > 1e-12 else 0.0
            if port_units > 1e-12 and float(mv_d) > 0.0:
                nav_idx = float(mv_d) / port_units
            else:
                nav_idx = nav_pre
                if float(mv_d) <= 1e-9:
                    port_units = 0.0
        else:
            nav_idx = nav_pre

        cum_buy += day_buy
        cum_in += day_sell + day_div
        peak_nav = max(peak_nav, nav_idx)
        dd_pct = (nav_idx / peak_nav - 1.0) * 100.0
        max_dd_twr_pct = min(max_dd_twr_pct, dd_pct)

        cum_pnl_d = _money(mv_d - (cum_buy - cum_in))
        if cum_pnl_d > peak_pnl_rmb:
            peak_pnl_rmb = cum_pnl_d
        dd_rmb = _money(cum_pnl_d - peak_pnl_rmb)
        if dd_rmb < max_dd_rmb:
            max_dd_rmb = dd_rmb

        daily_curve.append({
            "date": d,
            "market_value_rmb": float(mv_d),
            "net_invested_rmb": float(cum_buy - cum_in),
            "cum_pnl_rmb": float(cum_pnl_d),
            "twr_nav": round(nav_idx, 6),
            "drawdown_twr_pct": _clean_float(dd_pct, 2),
        })

    actual_xirr = compute_xirr(xirr_flows + [(date.fromisoformat(as_of_date), float(ending_mv))])
    actual_xirr_fair = compute_xirr(xirr_flows + [(date.fromisoformat(as_of_date), float(ending_fair_nav_mv))])
    net_pnl_fair_nav = _money(ending_fair_nav_mv - net_invested_rmb)
    actual_twr_pct = _clean_float((nav_idx - 1.0) * 100.0, 2)
    actual_simple_pct = _clean_float(float(net_pnl_cashflow / total_buy_out) * 100.0, 2) if total_buy_out > ZERO else 0.0

    # 4. Counterfactual #1: Same-Cash, Same-Day Naive Baseline / DCA
    bench_weights = parse_benchmark_spec(benchmark_spec)
    bench_nav = _build_composite_benchmark_nav(bench_weights, resolver, first_dt, as_of_date)
    cf1 = _simulate_cashflow_counterfactual_nav_series(
        daily_flows=daily_flows,
        nav_series=bench_nav,
        as_of_date=as_of_date,
        fee_bps=baseline_fee_bps,
        label=f"naive_dca_{benchmark_spec}",
    )
    cf1_pnl = _money(cf1["net_pnl_rmb"])
    rmb_alpha_vs_cf1 = _money(net_pnl_cashflow - cf1_pnl)
    xirr_alpha_pp_vs_cf1 = (
        _clean_float((actual_xirr * 100.0) - cf1["xirr_pct"], 2)
        if (actual_xirr is not None and cf1["xirr_pct"] is not None)
        else None
    )

    # 5. Counterfactual #2: Staged-Rule Shadow Portfolio (2A Live Repo DBs + 2B Full-Span Staged-Rule Shadow)
    live_shadow_reconciliations: list[dict[str, Any]] = []
    for reader_fn, dbp in ((read_forward_observation_shadow, fwd_obs_db), (read_strategy_portfolios_shadow, strat_port_db)):
        info = reader_fn(dbp)
        if not info.get("available"):
            live_shadow_reconciliations.append({"path": str(dbp), "available": False})
            continue
        acct_recons: dict[str, Any] = {}
        for acct_key, adata in info["accounts"].items():
            ns = adata.get("nav_series", {})
            if not ns:
                continue
            s_min, s_max = min(ns.keys()), max(ns.keys())
            overlap_flows = {d: fl for d, fl in daily_flows.items() if s_min <= d <= s_max}
            coverage = "FULL_OVERLAP" if (s_min <= first_dt and s_max >= as_of_date) else (
                "PARTIAL_OVERLAP" if overlap_flows else "NO_TRADE_OVERLAP"
            )
            replay = None
            if overlap_flows:
                replay = _simulate_cashflow_counterfactual_nav_series(
                    daily_flows=overlap_flows,
                    nav_series=ns,
                    as_of_date=min(as_of_date, s_max),
                    fee_bps=ZERO,  # shadow NAV is already net of shadow fees!
                    label=f"{info['schema']}::{acct_key}",
                )
            acct_recons[acct_key] = {
                "nav_dates_count": len(ns),
                "nav_start": s_min,
                "nav_end": s_max,
                "coverage_status": coverage,
                "overlap_flow_days": len(overlap_flows),
                "overlap_replay": replay,
            }
        live_shadow_reconciliations.append({
            "schema": info["schema"],
            "path": info["path"],
            "available": True,
            "accounts": acct_recons,
        })

    cf2_staged = run_staged_rule_shadow(
        trades=active_trades,
        resolver=resolver,
        as_of_date=as_of_date,
        broker_rate_bps=broker_rate_bps,
        qdii_max_premium_pct=qdii_max_premium_pct,
        shadow_db_out=shadow_db_out,
    )
    cf2_pnl = _money(cf2_staged["net_pnl_rmb"])
    cf2_pnl_fair = _money(cf2_staged["net_pnl_fair_nav_rmb"])
    rmb_alpha_vs_cf2 = _money(net_pnl_cashflow - cf2_pnl)
    rmb_alpha_fair_vs_cf2 = _money(net_pnl_fair_nav - cf2_pnl_fair)
    xirr_alpha_pp_vs_cf2 = (
        _clean_float((actual_xirr * 100.0) - cf2_staged["xirr_pct"], 2)
        if (actual_xirr is not None and cf2_staged["xirr_pct"] is not None)
        else None
    )
    xirr_alpha_fair_pp_vs_cf2 = (
        _clean_float((actual_xirr_fair * 100.0) - cf2_staged["xirr_fair_nav_pct"], 2)
        if (actual_xirr_fair is not None and cf2_staged["xirr_fair_nav_pct"] is not None)
        else None
    )

    # 6. Friction Summary (Explicit vs Implicit — Zero Double-Counting)
    implicit_execution_total_causal = _money(qdii_prem_causal_total + otc_transit_lag_total)
    total_economic_friction_causal = _money(total_explicit_fees + implicit_execution_total_causal)
    embedded_open_qdii_prem = _money(ending_mv - ending_fair_nav_mv)

    friction_summary = {
        "explicit_cash_fees": {
            "total_explicit_fees_rmb": str(total_explicit_fees),
            "explicit_non_cliff_fees_rmb": str(explicit_non_cliff_fees),
            "min5_excess_drag_rmb": str(min5_excess_total),
            "redemption_cliff_total_rmb": str(redemption_cliff_total),
            "redemption_cliff_7d_1_5pct_rmb": str(redemption_cliff_7d_total),
            "redemption_cliff_30d_0_5pct_rmb": str(redemption_cliff_30d_total),
            "fee_partition_diff_rmb": str(fee_partition_diff),
        },
        "implicit_execution_slippage": {
            "qdii_premium_cost_causal_1500_rmb": str(qdii_prem_causal_total),
            "qdii_premium_cost_official_nav_rmb": str(qdii_prem_official_total),
            "otc_transit_lag_cost_rmb": str(otc_transit_lag_total),
            "total_implicit_causal_rmb": str(implicit_execution_total_causal),
        },
        "total_economic_friction_causal_rmb": str(total_economic_friction_causal),
        "friction_pct_of_gross_invested": round(float(total_economic_friction_causal / total_buy_out) * 100.0, 2) if total_buy_out > ZERO else 0.0,
        "embedded_unrealized_qdii_premium_at_asof_rmb": str(embedded_open_qdii_prem),
    }

    actual_summary = {
        "as_of_date": as_of_date,
        "trade_count": len(active_trades),
        "total_buy_cash_out_rmb": str(total_buy_out),
        "total_sell_cash_in_rmb": str(total_sell_in),
        "total_div_cash_in_rmb": str(total_div_in),
        "net_invested_capital_rmb": str(net_invested_rmb),
        "ending_market_value_rmb": str(ending_mv),
        "ending_fair_nav_value_rmb": str(ending_fair_nav_mv),
        "net_pnl_rmb": str(net_pnl_cashflow),
        "net_pnl_fair_nav_rmb": str(net_pnl_fair_nav),
        "gross_realized_pnl_ex_fee_rmb": str(gross_realized_pnl),
        "gross_unrealized_pnl_ex_fee_rmb": str(gross_unrealized_pnl),
        "total_explicit_fees_rmb": str(total_explicit_fees),
        "net_pnl_fifo_reconciled_rmb": str(net_pnl_fifo_decomp),
        "reconciliation_diff_rmb": str(reconciliation_diff),
        "reconciliation_pass_0_01": abs(reconciliation_diff) <= CENT,
        "simple_return_pct": actual_simple_pct,
        "xirr_pct": _clean_float(actual_xirr * 100.0, 2) if actual_xirr is not None else None,
        "xirr_fair_nav_pct": _clean_float(actual_xirr_fair * 100.0, 2) if actual_xirr_fair is not None else None,
        "twr_pct": actual_twr_pct,
        "max_drawdown_twr_pct": _clean_float(max_dd_twr_pct, 2),
        "max_drawdown_rmb": str(max_dd_rmb),
    }

    # 7. Optional DuckDB Materialization & SQL Verification
    duckdb_audit: dict[str, Any] = {"enabled": False}
    if duckdb_out is not None:
        flat_summary = {
            "as_of_date": as_of_date,
            "trade_count": len(active_trades),
            "actual_net_pnl_rmb": float(net_pnl_cashflow),
            "actual_xirr_pct": actual_summary["xirr_pct"],
            "cf1_net_pnl_rmb": float(cf1_pnl),
            "rmb_alpha_vs_cf1": float(rmb_alpha_vs_cf1),
            "cf2_staged_net_pnl_rmb": float(cf2_pnl),
            "rmb_alpha_vs_cf2_staged": float(rmb_alpha_vs_cf2),
            "total_explicit_fees_rmb": float(total_explicit_fees),
            "min5_excess_drag_rmb": float(min5_excess_total),
            "redemption_cliff_total_rmb": float(redemption_cliff_total),
            "qdii_premium_cost_causal_rmb": float(qdii_prem_causal_total),
            "otc_transit_lag_cost_rmb": float(otc_transit_lag_total),
            "low_sample_triggered": guard["triggered"],
        }
        duckdb_audit = materialize_duckdb_and_verify(
            duckdb_path=duckdb_out,
            trades=active_trades,
            trade_diagnostics=trade_diagnostics,
            daily_curve=daily_curve,
            summary_dict=flat_summary,
        )
        if duckdb_audit.get("enabled"):
            sa = duckdb_audit["sql_trades_audit"]
            sf = duckdb_audit["sql_friction_audit"]
            diffs = [
                abs(_money(sa["sql_total_fees_rmb"]) - total_explicit_fees),
                abs(_money(sa["sql_buy_out_rmb"]) - total_buy_out),
                abs(_money(sa["sql_sell_in_rmb"]) - total_sell_in),
                abs(_money(sa["sql_div_in_rmb"]) - total_div_in),
                abs(_money(sf["sql_min5_excess_rmb"]) - min5_excess_total),
                abs(_money(sf["sql_cliff_fee_rmb"]) - redemption_cliff_total),
                abs(_money(sf["sql_qdii_prem_causal_rmb"]) - qdii_prem_causal_total),
                abs(_money(sf["sql_otc_transit_rmb"]) - otc_transit_lag_total),
            ]
            duckdb_audit["sql_max_abs_diff_rmb"] = str(max(diffs))
            duckdb_audit["sql_matches_decimal_0_01"] = all(x <= CENT for x in diffs)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "low_sample_guard": guard,
        "actual_portfolio": actual_summary,
        "counterfactual_1_naive_dca": {
            **cf1,
            "benchmark_spec": benchmark_spec,
            "rmb_alpha_vs_cf1": str(rmb_alpha_vs_cf1),
            "xirr_alpha_pp_vs_cf1": xirr_alpha_pp_vs_cf1,
        },
        "counterfactual_2_staged_shadow": {
            "staged_rule_full_span": {
                **cf2_staged,
                "rmb_alpha_vs_staged_shadow": str(rmb_alpha_vs_cf2),
                "xirr_alpha_pp_vs_staged_shadow": xirr_alpha_pp_vs_cf2,
                "rmb_alpha_fair_nav_vs_staged_shadow": str(rmb_alpha_fair_vs_cf2),
                "xirr_alpha_fair_nav_pp_vs_staged_shadow": xirr_alpha_fair_pp_vs_cf2,
            },
            "live_repo_shadow_reconciliations": live_shadow_reconciliations,
        },
        "friction_leakage": friction_summary,
        "open_positions": open_positions_summary,
        "trade_diagnostics": trade_diagnostics,
        "daily_curve_points": len(daily_curve),
        "duckdb_audit": duckdb_audit,
        "engine_elapsed_ms": elapsed_ms,
    }


# ---------------------------------------------------------------------------
# Human-Readable CLI & Markdown Renderers (Non-Suppressible Guard Banner)
# ---------------------------------------------------------------------------
def format_cli_report(res: dict[str, Any]) -> str:
    g = res["low_sample_guard"]
    a = res["actual_portfolio"]
    c1 = res["counterfactual_1_naive_dca"]
    c2 = res["counterfactual_2_staged_shadow"]["staged_rule_full_span"]
    fr = res["friction_leakage"]
    ex = fr["explicit_cash_fees"]
    im = fr["implicit_execution_slippage"]

    lines: list[str] = []
    if g["triggered"]:
        lines.append("=" * 78)
        lines.append(f"[!WARNING 样本噪音护栏触发] {g['banner']}")
        lines.append(f"  当前跨度: {g['portfolio_span_days']} 天 (<180天警戒) | 交易笔数: {g['trade_count']} 笔 (<12笔警戒)")
        lines.append("=" * 78)
    else:
        lines.append(f"[样本检查通过] 跨度 {g['portfolio_span_days']} 天 (>=180天) | 交易 {g['trade_count']} 笔 (>=12笔)")

    lines.append("")
    lines.append(f"=== 1. 实盘扣费人民币结果 (截至 {a['as_of_date']}) ===")
    lines.append(f"  累计买入投入: {a['total_buy_cash_out_rmb']} 元 | 累计卖出+分红回款: {_money(_d(a['total_sell_cash_in_rmb']) + _d(a['total_div_cash_in_rmb']))} 元 | 净投入本金: {a['net_invested_capital_rmb']} 元")
    lines.append(f"  期末持仓市值: {a['ending_market_value_rmb']} 元 (按公允净值重估: {a['ending_fair_nav_value_rmb']} 元, 含未实现QDII溢价敞口 {fr['embedded_unrealized_qdii_premium_at_asof_rmb']} 元)")
    lines.append(f"  扣费净盈亏:   {a['net_pnl_rmb']} 元 | 简单收益: {a['simple_return_pct']}% | XIRR: {a['xirr_pct']}% | TWR: {a['twr_pct']}% | 最大回撤(TWR): {a['max_drawdown_twr_pct']}% (RMB回撤 {a['max_drawdown_rmb']} 元)")
    lines.append(f"  0.01元对账核验: 已实现({a['gross_realized_pnl_ex_fee_rmb']}) + 未实现({a['gross_unrealized_pnl_ex_fee_rmb']}) + 分红({a['total_div_cash_in_rmb']}) - 显性费({a['total_explicit_fees_rmb']}) = {a['net_pnl_fifo_reconciled_rmb']} 元 (差额 {a['reconciliation_diff_rmb']} 元, PASS={a['reconciliation_pass_0_01']})")

    lines.append("")
    lines.append("=== 2. 反事实归因对比 (同笔现金、同日现金流镜像) ===")
    lines.append(f"  CF#1 傻瓜基准 ({c1['benchmark_spec']}): 净盈亏 {c1['net_pnl_rmb']} 元 | XIRR {c1['xirr_pct']}% | 最大回撤 {c1['max_drawdown_twr_pct']}%")
    lines.append(f"       -> 相对基准超额/后悔值: {c1['rmb_alpha_vs_cf1']} 元 ({c1['xirr_alpha_pp_vs_cf1']} pp)")
    lines.append(f"  CF#2 分阶规则影子组合 (禁买>2%溢价QDII + 去最低5元 + AP#149避断崖 + 15点前下单): 净盈亏 {c2['net_pnl_rmb']} 元 (公允净值口径 {c2['net_pnl_fair_nav_rmb']} 元) | XIRR {c2['xirr_pct']}% (公允净值 {c2['xirr_fair_nav_pct']}%)")
    lines.append(f"       -> 实盘相对纪律影子损益: 市值口径 {c2['rmb_alpha_vs_staged_shadow']} 元 ({c2['xirr_alpha_pp_vs_staged_shadow']} pp) | 剥离QDII虚高溢价公允净值口径 {c2['rmb_alpha_fair_nav_vs_staged_shadow']} 元 ({c2['xirr_alpha_fair_nav_pp_vs_staged_shadow']} pp)")

    lines.append("")
    lines.append("=== 3. 人民币摩擦损漏拆解 (显性扣款 vs 隐性成交滑点，零重复计算) ===")
    lines.append(f"  [A] 显性现金费用合计: {ex['total_explicit_fees_rmb']} 元")
    lines.append(f"      - 非断崖申购/交易费: {ex['explicit_non_cliff_fees_rmb']} 元 (其中场内小单最低5元多付: {ex['min5_excess_drag_rmb']} 元)")
    lines.append(f"      - 短期赎回断崖罚费:  {ex['redemption_cliff_total_rmb']} 元 (<7天1.5%: {ex['redemption_cliff_7d_1_5pct_rmb']} 元 | 7-29天0.5%: {ex['redemption_cliff_30d_0_5pct_rmb']} 元)")
    lines.append(f"  [B] 隐性执行滑点合计 (按Wave-1因果15:00 iNAV): {im['total_implicit_causal_rmb']} 元")
    lines.append(f"      - QDII高溢价多付: {im['qdii_premium_cost_causal_1500_rmb']} 元 (按T日官方净值口径: {im['qdii_premium_cost_official_nav_rmb']} 元)")
    lines.append(f"      - 场外跨境/盘后在途滑点: {im['otc_transit_lag_cost_rmb']} 元")
    lines.append(f"  [A+B] 综合经济摩擦损漏: {fr['total_economic_friction_causal_rmb']} 元 (占累计买入本金 {fr['friction_pct_of_gross_invested']}%)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------
def cmd_add(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    store = LedgerStore(Path(args.ledger_dir))
    tr = build_cli_trade(
        trade_date=args.date,
        code=args.code,
        side=args.side,
        rmb=args.rmb,
        fee=args.fee,
        channel=args.channel,
        price=args.price,
        shares=args.shares,
        confirm_date=args.confirm_date,
        account_id=args.account,
        name=args.name or "",
        note=args.note or "",
        amount_is_principal=args.amount_is_principal,
    )
    stats = store.upsert_trades([tr])
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    print(
        json.dumps(
            {
                "action": "add",
                "trade_id": tr.trade_id,
                "trade_date": tr.trade_date,
                "code": tr.code,
                "side": tr.side,
                "channel": tr.channel,
                "shares": str(tr.shares),
                "fill_price": str(tr.fill_price),
                "trade_value_rmb": str(tr.trade_value_rmb),
                "explicit_fee_rmb": str(tr.explicit_fee_rmb),
                "cash_flow_rmb": str(tr.cash_flow_rmb),
                **stats,
                "elapsed_ms": elapsed_ms,
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    store = LedgerStore(Path(args.ledger_dir))
    all_recs: list[TradeRecord] = []
    per_file: list[dict[str, Any]] = []
    for f_str in args.files:
        p = Path(f_str)
        recs = parse_trade_file(p, forced_channel=args.channel)
        all_recs.extend(recs)
        per_file.append({"file": str(p), "parsed_rows": len(recs)})
    stats = store.upsert_trades(all_recs)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    print(
        json.dumps(
            {"action": "import", "files": per_file, **stats, "elapsed_ms": elapsed_ms},
            ensure_ascii=False,
        )
    )
    return 0


def cmd_attrib(args: argparse.Namespace) -> int:
    store = LedgerStore(Path(args.ledger_dir))
    trades = store.load_all()
    resolver = PublicMarketResolver()
    shadow_db_out = Path(args.shadow_db_out) if args.shadow_db_out else Path(args.ledger_dir) / "shadow_staged.db"
    duckdb_out = Path(args.duckdb_out) if args.duckdb_out else Path(args.ledger_dir) / "trade_attrib.duckdb"
    res = run_attribution(
        trades=trades,
        resolver=resolver,
        as_of_date=args.as_of,
        benchmark_spec=args.benchmark,
        broker_rate_bps=_d(args.broker_rate_bps),
        baseline_fee_bps=_d(args.baseline_fee_bps),
        qdii_max_premium_pct=_d(args.qdii_max_premium_pct),
        fwd_obs_db=Path(args.fwd_obs_db) if args.fwd_obs_db else DEFAULT_FWD_OBS_DB,
        strat_port_db=Path(args.strat_port_db) if args.strat_port_db else DEFAULT_STRAT_PORT_DB,
        shadow_db_out=shadow_db_out,
        duckdb_out=duckdb_out,
    )
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.format == "json":
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(format_cli_report(res))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    duck = shutil.which("duckdb")
    if not duck:
        raise RuntimeError("duckdb CLI not found in PATH")
    dbp = Path(args.duckdb_path)
    proc = subprocess.run(
        [duck, "-dark-mode", "-batch", "-readonly", str(dbp), "-c", args.sql],
        capture_output=True, text=True, check=True, timeout=15,
    )
    print(proc.stdout)
    return 0


def cmd_benchmark(args: argparse.Namespace) -> int:
    bench_dir = Path(args.ledger_dir) / "_bench_tmp"
    shutil.rmtree(bench_dir, ignore_errors=True)
    bench_dir.mkdir(parents=True, exist_ok=True)
    try:
        # 1. Cold subprocess benchmark: batch CSV import (Alipay + Broker)
        t0 = time.perf_counter()
        subprocess.run(
            [
                sys.executable, str(Path(__file__).resolve()), "import",
                str(SCRIPT_DIR / "sample_alipay.csv"),
                str(SCRIPT_DIR / "sample_broker.csv"),
                "--ledger-dir", str(bench_dir),
            ],
            capture_output=True, text=True, check=True,
        )
        batch_sec = round(time.perf_counter() - t0, 4)

        # 2. Cold subprocess benchmark: 1-line CLI add (with live DuckDB price lookup!)
        t1 = time.perf_counter()
        subprocess.run(
            [
                sys.executable, str(Path(__file__).resolve()), "add",
                "--date", "2026-06-15", "--code", "513650", "--side", "buy",
                "--rmb", "5000", "--fee", "5", "--channel", "broker_etf",
                "--ledger-dir", str(bench_dir),
            ],
            capture_output=True, text=True, check=True,
        )
        cli_add_sec = round(time.perf_counter() - t1, 4)

        # 3. Cold subprocess benchmark: 1-line CLI add (with explicit price)
        t2 = time.perf_counter()
        subprocess.run(
            [
                sys.executable, str(Path(__file__).resolve()), "add",
                "--date", "2026-06-16", "--code", "510300", "--side", "buy",
                "--rmb", "5000", "--fee", "5", "--price", "4.9200", "--channel", "broker_etf",
                "--ledger-dir", str(bench_dir),
            ],
            capture_output=True, text=True, check=True,
        )
        cli_add_explicit_sec = round(time.perf_counter() - t2, 4)

        out = {
            "batch_csv_import_sec": batch_sec,
            "batch_csv_pass_lt_1s": batch_sec < 1.0,
            "cli_add_with_auto_price_sec": cli_add_sec,
            "cli_add_explicit_price_sec": cli_add_explicit_sec,
            "cli_add_pass_lt_5s": cli_add_sec < 5.0 and cli_add_explicit_sec < 5.0,
            "gate_15s_pass": batch_sec < 15.0 and cli_add_sec < 15.0,
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        if not (out["batch_csv_pass_lt_1s"] and out["cli_add_pass_lt_5s"]):
            return 2
        return 0
    finally:
        shutil.rmtree(bench_dir, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="极简本地实盘反事实人民币归因 & 摩擦损漏对账工具")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="1行极速追加单笔实盘交易 (<5s)")
    p_add.add_argument("--date", required=True, help="交易/下单日期 (YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS)")
    p_add.add_argument("--confirm-date", default=None, help="确认日期 (默认同 --date)")
    p_add.add_argument("--code", required=True, help="6位基金/ETF代码")
    p_add.add_argument("--side", required=True, help="buy | sell | dividend_cash | dividend_reinvest (支持中文)")
    p_add.add_argument("--rmb", required=True, help="人民币金额 (元)")
    p_add.add_argument("--fee", default="0", help="显性手续费/佣金/赎回费 (元)")
    p_add.add_argument("--channel", default="broker_etf", choices=["broker_etf", "alipay_otc"])
    p_add.add_argument("--price", default=None, help="可选成交价/确认净值 (省略时自动从本地公开行情补查)")
    p_add.add_argument("--shares", default=None, help="可选成交份额/股数")
    p_add.add_argument("--account", default=None, help="可选账户标识")
    p_add.add_argument("--name", default="", help="可选标的名称")
    p_add.add_argument("--note", default="", help="可选备注")
    p_add.add_argument("--amount-is-principal", action="store_true", help="买入时 --rmb 表示不含费成交本金(默认表示含费总支出)")
    p_add.add_argument("--ledger-dir", default=str(DEFAULT_LEDGER_DIR))
    p_add.set_defaults(func=cmd_add)

    p_imp = sub.add_parser("import", help="1条命令批量导入支付宝/券商CSV或JSON账单 (<1s)")
    p_imp.add_argument("files", nargs="+", help="CSV / TSV / JSON 文件路径")
    p_imp.add_argument("--channel", default="auto", choices=["auto", "alipay_otc", "broker_etf"])
    p_imp.add_argument("--ledger-dir", default=str(DEFAULT_LEDGER_DIR))
    p_imp.set_defaults(func=cmd_import)

    p_att = sub.add_parser("attrib", help="执行反事实人民币归因、摩擦损漏拆解与DuckDB物化")
    p_att.add_argument("--ledger-dir", default=str(DEFAULT_LEDGER_DIR))
    p_att.add_argument("--as-of", default=None, help="估值截止日 (默认取公共行情最新日)")
    p_att.add_argument("--benchmark", default="510300", help="CF#1基准代码或加权组合, 如 510300 或 50:513650+30:512890+20:510300")
    p_att.add_argument("--broker-rate-bps", default="1.0", help="无最低5元券商比例佣金率(bps, 默认1.0=万一)")
    p_att.add_argument("--baseline-fee-bps", default="1.0", help="CF#1基准交易费率(bps)")
    p_att.add_argument("--qdii-max-premium-pct", default="2.0", help="CF#2分阶护栏QDII因果溢价上限(%)")
    p_att.add_argument("--fwd-obs-db", default=None, help="可选外部 forward-observation/ledger.db 只读路径")
    p_att.add_argument("--strat-port-db", default=None, help="可选外部 strategy-portfolios/ledger.sqlite 只读路径")
    p_att.add_argument("--shadow-db-out", default=None)
    p_att.add_argument("--duckdb-out", default=None)
    p_att.add_argument("--json-out", default=None)
    p_att.add_argument("--format", default="text", choices=["text", "json"])
    p_att.set_defaults(func=cmd_attrib)

    p_q = sub.add_parser("query", help="直接用本地DuckDB SQL查询归因结果库")
    p_q.add_argument("sql", help="SQL 查询语句")
    p_q.add_argument("--duckdb-path", default=str(DEFAULT_LEDGER_DIR / "trade_attrib.duckdb"))
    p_q.set_defaults(func=cmd_query)

    p_b = sub.add_parser("benchmark", help="冷启动实测导入与CLI追加耗时门禁")
    p_b.add_argument("--ledger-dir", default=str(DEFAULT_LEDGER_DIR))
    p_b.set_defaults(func=cmd_benchmark)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
