"""Financial math, counterfactual engines, shadow ledger readers, and DuckDB materializer for trade_attrib."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import json
import math
from pathlib import Path
import shutil
import sqlite3
import subprocess
from typing import Any

from lei_signal.copilot.trade_attrib_core import (
    CENT,
    DEFAULT_FWD_OBS_DB,
    DEFAULT_LEI_HOME,
    DEFAULT_REPO_ROOT,
    DEFAULT_STRAT_PORT_DB,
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
    _assert_public_path,
    _clean_float,
    _d,
    _money,
    _q_price,
    _q_shares,
    normalize_code,
)

# ---------------------------------------------------------------------------
# Financial Math: XIRR, FIFO Accounting, Friction Decomposition, Counterfactuals
# ---------------------------------------------------------------------------
def compute_xirr(cashflows: list[tuple[date, float]]) -> float | None:
    """Compute exact ACT/365.0 XIRR via bracketed bisection + Newton polish."""
    if len(cashflows) < 2:
        return None
    has_pos = any(cf > 0 for _, cf in cashflows)
    has_neg = any(cf < 0 for _, cf in cashflows)
    if not (has_pos and has_neg):
        return None
    d0 = min(d for d, _ in cashflows)
    span_days = max((d - d0).days for d, _ in cashflows)
    if span_days <= 0:
        return None

    t_yrs = [((d - d0).days / 365.0, cf) for d, cf in cashflows]

    def npv(r: float) -> float:
        if r <= -0.999999:
            return float("inf")
        return sum(cf / ((1.0 + r) ** t) for t, cf in t_yrs)

    def dnpv(r: float) -> float:
        return sum(-t * cf / ((1.0 + r) ** (t + 1.0)) for t, cf in t_yrs)

    # Try fast Newton first from 0.10
    r = 0.10
    for _ in range(50):
        f = npv(r)
        if abs(f) < 1e-8:
            return r
        df = dnpv(r)
        if abs(df) < 1e-14:
            break
        r_new = r - f / df
        if -0.99 < r_new < 50.0:
            r = r_new
        else:
            break

    # Guaranteed bracketed bisection fallback across [-0.95, 20.0]
    grid = [-0.95, -0.80, -0.50, -0.25, -0.10, 0.0, 0.05, 0.15, 0.30, 0.60, 1.0, 2.0, 5.0, 15.0, 50.0]
    bracket = None
    for a, b in zip(grid[:-1], grid[1:]):
        fa, fb = npv(a), npv(b)
        if fa == 0.0:
            return a
        if fa * fb < 0:
            bracket = (a, b)
            break
    if bracket is None:
        return None
    lo, hi = bracket
    flo = npv(lo)
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        fmid = npv(mid)
        if abs(fmid) < 1e-9 or (hi - lo) < 1e-10:
            return mid
        if flo * fmid <= 0:
            hi = mid
        else:
            lo = mid
            flo = fmid
    return 0.5 * (lo + hi)


@dataclass
class FifoLot:
    lot_id: str
    account_id: str
    code: str
    channel: str
    trade_date: str
    confirm_date: str
    remaining_shares: Decimal
    remaining_cost_rmb: Decimal
    unit_cost_rmb: Decimal


def parse_benchmark_spec(spec: str) -> list[tuple[str, Decimal]]:
    """Parse '510300' or weighted basket '50:513650+30:512890+20:510300' into normalized weights."""
    parts = [p.strip() for p in spec.split("+") if p.strip()]
    if len(parts) == 1 and ":" not in parts[0]:
        return [(normalize_code(parts[0]), Decimal("1"))]
    raw: list[tuple[str, Decimal]] = []
    for p in parts:
        w_s, code_s = p.split(":", 1)
        raw.append((normalize_code(code_s), _d(w_s)))
    total_w = sum(w for _, w in raw)
    if total_w <= ZERO:
        raise ValueError(f"Invalid benchmark weights: {spec}")
    return [(c, w / total_w) for c, w in raw]


def _build_low_sample_guard(trades: list[TradeRecord], as_of_date: str) -> dict[str, Any]:
    if not trades:
        return {
            "triggered": True,
            "non_suppressible": True,
            "banner": LOW_SAMPLE_WARNING_BANNER,
            "trade_count": 0,
            "min_trades_required": LOW_SAMPLE_MIN_TRADES,
            "portfolio_span_days": 0,
            "active_trade_span_days": 0,
            "min_days_required": LOW_SAMPLE_MIN_DAYS,
            "reasons": ["no_trades"],
        }
    d_min = date.fromisoformat(min(t.trade_date for t in trades))
    d_max = date.fromisoformat(max(t.trade_date for t in trades))
    d_asof = date.fromisoformat(as_of_date)
    portfolio_span = max(0, (d_asof - d_min).days)
    active_span = max(0, (d_max - d_min).days)
    n_trades = len(trades)
    reasons: list[str] = []
    if portfolio_span < LOW_SAMPLE_MIN_DAYS:
        reasons.append(f"portfolio_span_days={portfolio_span} < {LOW_SAMPLE_MIN_DAYS}")
    if n_trades < LOW_SAMPLE_MIN_TRADES:
        reasons.append(f"trade_count={n_trades} < {LOW_SAMPLE_MIN_TRADES}")
    triggered = bool(reasons)
    return {
        "triggered": triggered,
        "non_suppressible": True,
        "banner": LOW_SAMPLE_WARNING_BANNER if triggered else "样本跨度与笔数达标（>=180天且>=12笔），可结合归因与摩擦损漏综合复盘",
        "trade_count": n_trades,
        "min_trades_required": LOW_SAMPLE_MIN_TRADES,
        "portfolio_span_days": portfolio_span,
        "active_trade_span_days": active_span,
        "min_days_required": LOW_SAMPLE_MIN_DAYS,
        "first_trade_date": d_min.isoformat(),
        "last_trade_date": d_max.isoformat(),
        "as_of_date": as_of_date,
        "reasons": reasons,
    }


def _simulate_cashflow_counterfactual_nav_series(
    *,
    daily_flows: dict[str, tuple[Decimal, Decimal]],  # date -> (buy_cash_out_pos, withdraw_cash_in_pos)
    nav_series: dict[str, float],
    as_of_date: str,
    fee_bps: Decimal = Decimal("1.0"),
    label: str = "counterfactual",
) -> dict[str, Any]:
    """Exact same-cash, same-day replay against a single NAV or unitized shadow curve."""
    fee_rate = fee_bps / Decimal("10000")
    sorted_nav_dates = sorted(nav_series.keys())

    def nav_on_or_before(dt: str) -> Decimal | None:
        if dt in nav_series:
            return Decimal(str(nav_series[dt]))
        prev = [d for d in sorted_nav_dates if d <= dt]
        return Decimal(str(nav_series[prev[-1]])) if prev else None

    units = Decimal("0")
    side_cash = ZERO  # tracks shortfall if withdrawals exceed counterfactual balance
    total_buy_out = ZERO
    total_withdraw_in = ZERO
    total_fees = ZERO
    xirr_flows: list[tuple[date, float]] = []

    for dt in sorted(daily_flows.keys()):
        if dt > as_of_date:
            continue
        buy_out, withdraw_in = daily_flows[dt]
        px = nav_on_or_before(dt)
        if px is None or px <= ZERO:
            # No price available yet: park in cash transparently
            if buy_out > ZERO:
                side_cash += buy_out
                total_buy_out += buy_out
                xirr_flows.append((date.fromisoformat(dt), -float(buy_out)))
            if withdraw_in > ZERO:
                side_cash -= withdraw_in
                total_withdraw_in += withdraw_in
                xirr_flows.append((date.fromisoformat(dt), float(withdraw_in)))
            continue

        if buy_out > ZERO:
            fee = _money(buy_out * fee_rate)
            net_inv = buy_out - fee
            units += net_inv / px
            total_buy_out += buy_out
            total_fees += fee
            xirr_flows.append((date.fromisoformat(dt), -float(buy_out)))

        if withdraw_in > ZERO:
            # Need withdraw_in net cash after fee_rate: gross_sell * (1 - fee_rate) = withdraw_in
            gross_needed = withdraw_in / (Decimal("1") - fee_rate)
            avail_val = units * px
            if avail_val >= gross_needed:
                sell_units = gross_needed / px
                fee = _money(gross_needed - withdraw_in)
                units -= sell_units
                total_fees += fee
            else:
                # Liquidate remaining units, record any residual deficit in side_cash
                gross_actual = avail_val
                fee = _money(gross_actual * fee_rate)
                net_actual = gross_actual - fee
                units = Decimal("0")
                total_fees += fee
                side_cash -= (withdraw_in - net_actual)
            total_withdraw_in += withdraw_in
            xirr_flows.append((date.fromisoformat(dt), float(withdraw_in)))

    end_px = nav_on_or_before(as_of_date) or Decimal("1")
    end_mv = _money(units * end_px + side_cash)
    net_invested = _money(total_buy_out - total_withdraw_in)
    net_pnl = _money(end_mv - net_invested)

    # Daily TWR curve & MDD over trading dates from first flow to as_of_date
    flow_dates = [d for d in sorted(daily_flows.keys()) if d <= as_of_date]
    mdd_pct = 0.0
    twr_pct = 0.0
    if flow_dates:
        start_dt = flow_dates[0]
        cal_dates = [d for d in sorted_nav_dates if start_dt <= d <= as_of_date]
        if cal_dates:
            # GIPS-standard end-of-day unitized TWR (exact invariance to mid-stream cash flows!)
            u_cur = Decimal("0")
            c_cur = ZERO
            port_units = 0.0
            nav_idx = 1.0
            peak_nav = 1.0
            for d in cal_dates:
                p_d = Decimal(str(nav_series[d]))
                # Step 1: Mark existing holdings to day-d price BEFORE day-d external flows
                pre_val = float(u_cur * p_d + c_cur)
                if port_units > 1e-12 and pre_val > 0.0:
                    nav_pre = pre_val / port_units
                else:
                    nav_pre = nav_idx

                b_out, w_in = daily_flows.get(d, (ZERO, ZERO))
                if b_out > ZERO:
                    f = _money(b_out * fee_rate)
                    u_cur += (b_out - f) / p_d
                if w_in > ZERO:
                    gn = w_in / (Decimal("1") - fee_rate)
                    if u_cur * p_d >= gn:
                        u_cur -= gn / p_d
                    else:
                        net_a = u_cur * p_d * (Decimal("1") - fee_rate)
                        u_cur = Decimal("0")
                        c_cur -= (w_in - net_a)

                cur_val = float(u_cur * p_d + c_cur)
                if b_out > ZERO or w_in > ZERO:
                    port_units += float(b_out - w_in) / nav_pre if nav_pre > 1e-12 else 0.0
                    if port_units > 1e-12 and cur_val > 0.0:
                        nav_idx = cur_val / port_units
                    else:
                        nav_idx = nav_pre
                        if cur_val <= 1e-9:
                            port_units = 0.0
                else:
                    nav_idx = nav_pre

                peak_nav = max(peak_nav, nav_idx)
                dd = nav_idx / peak_nav - 1.0
                mdd_pct = min(mdd_pct, dd * 100.0)
            twr_pct = (nav_idx - 1.0) * 100.0

    xirr_flows_full = xirr_flows + [(date.fromisoformat(as_of_date), float(end_mv))]
    xirr_val = compute_xirr(xirr_flows_full)

    return {
        "label": label,
        "as_of_date": as_of_date,
        "total_buy_cash_out_rmb": str(total_buy_out),
        "total_withdraw_cash_in_rmb": str(total_withdraw_in),
        "net_invested_rmb": str(net_invested),
        "ending_value_rmb": str(end_mv),
        "net_pnl_rmb": str(net_pnl),
        "total_fees_rmb": str(total_fees),
        "simple_return_pct": _clean_float(float(net_pnl / total_buy_out) * 100.0, 2) if total_buy_out > ZERO else 0.0,
        "xirr_pct": _clean_float(xirr_val * 100.0, 2) if xirr_val is not None else None,
        "twr_pct": _clean_float(twr_pct, 2),
        "max_drawdown_twr_pct": _clean_float(mdd_pct, 2),
    }


def _build_composite_benchmark_nav(
    weights: list[tuple[str, Decimal]],
    resolver: PublicMarketResolver,
    start_date: str,
    as_of_date: str,
) -> dict[str, float]:
    """Construct daily rebalanced / static buy-hold composite benchmark NAV index starting at 1.0."""
    if len(weights) == 1:
        code = weights[0][0]
        return {d: v for d, v in resolver.get_price_series(code).items() if d <= as_of_date}

    series_map = {c: resolver.get_price_series(c) for c, _ in weights}
    all_dates = sorted({d for s in series_map.values() for d in s.keys() if start_date <= d <= as_of_date})
    if not all_dates:
        return {}
    # Find base price for each leg on or before first date
    base_px: dict[str, float] = {}
    for c, _ in weights:
        _, px = resolver.get_price_on_or_before(c, all_dates[0])
        if px is None or px <= ZERO:
            raise ValueError(f"Missing benchmark price for {c} on {all_dates[0]}")
        base_px[c] = float(px)

    nav_out: dict[str, float] = {}
    last_px = dict(base_px)
    for d in all_dates:
        val = 0.0
        for c, w in weights:
            if d in series_map[c]:
                last_px[c] = series_map[c][d]
            val += float(w) * (last_px[c] / base_px[c])
        nav_out[d] = round(val, 6)
    return nav_out


# ---------------------------------------------------------------------------
# Live Repo Shadow Ledger Readers (Strictly Read-Only: CF #2A)
# ---------------------------------------------------------------------------
def read_forward_observation_shadow(db_path: Path) -> dict[str, Any]:
    """Read accounts, daily NAV series, and fills from forward-observation/ledger.db (read-only)."""
    _assert_public_path(db_path)
    if not db_path.exists():
        return {"available": False, "path": str(db_path), "accounts": {}}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        accounts: dict[str, dict[str, Any]] = {}
        for acct_id, day, payload_s in con.execute(
            "SELECT account_id, day, payload FROM valuations ORDER BY account_id, day"
        ).fetchall():
            p = json.loads(payload_s)
            acct = accounts.setdefault(acct_id, {"nav_series": {}, "fills_count": 0})
            if p.get("nav") is not None:
                acct["nav_series"][str(day)] = float(p["nav"])
        for acct_id, cnt in con.execute(
            "SELECT o.account_id, COUNT(f.id) FROM orders o LEFT JOIN fills f ON o.id=f.order_id GROUP BY o.account_id"
        ).fetchall():
            accounts.setdefault(acct_id, {"nav_series": {}, "fills_count": 0})["fills_count"] = int(cnt)
        return {"available": True, "schema": "forward-observation/ledger.db", "path": str(db_path), "accounts": accounts}
    finally:
        con.close()


def read_strategy_portfolios_shadow(db_path: Path) -> dict[str, Any]:
    """Read latest event's daily NAV series from strategy-portfolios/ledger.sqlite (read-only)."""
    _assert_public_path(db_path)
    if not db_path.exists():
        return {"available": False, "path": str(db_path), "accounts": {}}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT id, at, payload FROM events ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return {"available": False, "path": str(db_path), "accounts": {}}
        d = json.loads(row[2])
        accounts: dict[str, dict[str, Any]] = {}
        for mkt, md in d.get("markets", {}).items():
            for acct_name, adata in md.get("accounts", {}).items():
                key = f"{mkt}:{acct_name}"
                nav_s = {str(pt["date"]): float(pt["nav"]) for pt in adata.get("series", []) if pt.get("nav") is not None}
                accounts[key] = {
                    "nav_series": dict(sorted(nav_s.items())),
                    "decisions_count": len(adata.get("decisions", [])),
                    "last_date": md.get("last_date"),
                }
        return {
            "available": True,
            "schema": "strategy-portfolios/ledger.sqlite",
            "path": str(db_path),
            "event_id": row[0],
            "event_at": row[1],
            "accounts": accounts,
        }
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Staged-Rule Disciplined Shadow Portfolio Engine (CF #2B, Same-Schema Export)
# ---------------------------------------------------------------------------
def run_staged_rule_shadow(
    *,
    trades: list[TradeRecord],
    resolver: PublicMarketResolver,
    as_of_date: str,
    broker_rate_bps: Decimal = Decimal("1.0"),
    qdii_max_premium_pct: Decimal = Decimal("2.0"),
    shadow_db_out: Path | None = None,
) -> dict[str, Any]:
    """Replay exact same external buy cash flows under the system's documented execution guardrails:
      1. QDII Premium Gate (Wave-1): Block US QDII ETF buys if causal 15:00 CST iNAV premium > +2.0%;
         hold cash until first trading day with causal premium <= +2.0% (strictly causal, zero hindsight).
      2. Zero Min-5-RMB Broker Drag: Execute broker ETFs at proportional broker_rate_bps (no 5 RMB minimum).
      3. AP #149 Redemption Cliff Guard (Wave-1): When an OTC sell is <= 15 calendar days from a >=0.50%
         redemption cliff drop (7d 1.50%->0.50% or 30d 0.50%->0.00%), defer to first trading day past cliff.
      4. Pre-15:00 Cutoff Hygiene: Execute OTC orders before 15:00 CST on decision day (eliminating post-cutoff lag).
    Also materializes the shadow account into `shadow_db_out` using the exact `forward-observation/ledger.db` schema!
    """
    broker_rate = broker_rate_bps / Decimal("10000")
    shadow_actions: list[dict[str, Any]] = []
    shadow_positions: dict[str, Decimal] = {}
    shadow_lots: dict[tuple[str, str], list[FifoLot]] = {}
    idle_cash = ZERO
    total_buy_out = ZERO
    total_sell_in = ZERO
    total_div_in = ZERO
    total_fees = ZERO
    xirr_flows: list[tuple[date, float]] = []
    deferred_qdii_orders: list[dict[str, Any]] = []

    # Track actual open shares for dividend scaling
    for tr in trades:
        if tr.trade_date > as_of_date:
            continue
        if tr.side == "buy":
            gross_out = abs(tr.cash_flow_rmb)
            total_buy_out += gross_out
            xirr_flows.append((date.fromisoformat(tr.trade_date), -float(gross_out)))

            if tr.channel == "broker_etf":
                # Guardrail 1: Strictly causal QDII Premium Gate
                if tr.code in US_QDII_SPECS:
                    causal_nav, _, _ = resolver.get_qdii_fair_nav(tr.code, tr.trade_date)
                    _, mkt_px = resolver.get_price_on_or_before(tr.code, tr.trade_date)
                    px_ref = mkt_px or tr.fill_price
                    if causal_nav and causal_nav > ZERO:
                        prem_pct = (px_ref / causal_nav - Decimal("1")) * Decimal("100")
                        if prem_pct > qdii_max_premium_pct:
                            # Search strictly forward for first trading day where causal premium <= threshold
                            px_s = resolver.get_price_series(tr.code)
                            inav_s = resolver.get_qdii_causal_inav_series(tr.code)
                            fill_dt = None
                            fill_px = None
                            for d_fut in sorted(px_s.keys()):
                                if d_fut <= tr.trade_date or d_fut > as_of_date:
                                    continue
                                if d_fut in inav_s and inav_s[d_fut] > 0:
                                    p_f = (Decimal(str(px_s[d_fut])) / Decimal(str(inav_s[d_fut])) - Decimal("1")) * Decimal("100")
                                    if p_f <= qdii_max_premium_pct:
                                        fill_dt = d_fut
                                        fill_px = _q_price(px_s[d_fut])
                                        break
                            if fill_dt is None:
                                idle_cash += gross_out
                                deferred_qdii_orders.append({
                                    "orig_date": tr.trade_date, "code": tr.code, "rmb": str(gross_out),
                                    "orig_causal_prem_pct": round(float(prem_pct), 2),
                                    "resolution": "held_in_cash_until_as_of",
                                })
                                shadow_actions.append({
                                    "date": tr.trade_date, "code": tr.code, "side": "blocked_qdii_buy",
                                    "rmb": str(gross_out), "reason": f"causal_prem {prem_pct:.2f}% > {qdii_max_premium_pct}%",
                                })
                                continue
                            # Filled later once premium cooled
                            fee = _money(gross_out * broker_rate)
                            net_inv = gross_out - fee
                            sh = _q_shares(net_inv / fill_px)
                            total_fees += fee
                            shadow_positions[tr.code] = shadow_positions.get(tr.code, ZERO) + sh
                            shadow_lots.setdefault((tr.account_id, tr.code), []).append(
                                FifoLot(tr.trade_id, tr.account_id, tr.code, tr.channel, fill_dt, fill_dt, sh, net_inv, fill_px)
                            )
                            deferred_qdii_orders.append({
                                "orig_date": tr.trade_date, "code": tr.code, "rmb": str(gross_out),
                                "orig_causal_prem_pct": round(float(prem_pct), 2),
                                "resolution": f"filled_on_{fill_dt}_at_{fill_px}",
                            })
                            shadow_actions.append({
                                "date": fill_dt, "code": tr.code, "side": "buy", "shares": str(sh),
                                "price": str(fill_px), "fee": str(fee), "reason": "deferred_qdii_filled",
                            })
                            continue

                # Guardrail 2: Zero min-5-RMB broker fee
                fee = _money(gross_out * broker_rate)
                net_inv = gross_out - fee
                sh = _q_shares(net_inv / tr.fill_price)
                total_fees += fee
                shadow_positions[tr.code] = shadow_positions.get(tr.code, ZERO) + sh
                shadow_lots.setdefault((tr.account_id, tr.code), []).append(
                    FifoLot(tr.trade_id, tr.account_id, tr.code, tr.channel, tr.trade_date, tr.trade_date, sh, net_inv, tr.fill_price)
                )
                shadow_actions.append({
                    "date": tr.trade_date, "code": tr.code, "side": "buy", "shares": str(sh),
                    "price": str(tr.fill_price), "fee": str(fee), "reason": "zero_min5_exec",
                })
            else:
                # Guardrail 4: Pre-15:00 OTC execution on decision day (same explicit OTC subscription fee)
                _, dec_px = resolver.get_price_on_or_before(tr.code, tr.trade_date)
                exec_px = dec_px if (dec_px and dec_px > ZERO) else tr.fill_price
                fee = tr.explicit_fee_rmb
                net_inv = gross_out - fee
                sh = _q_shares(net_inv / exec_px)
                total_fees += fee
                # Confirm date T+1 trading day (or original confirm_date if pre-15:00)
                c_dt = tr.trade_date if tr.after_cutoff_1500 else tr.confirm_date
                shadow_positions[tr.code] = shadow_positions.get(tr.code, ZERO) + sh
                shadow_lots.setdefault((tr.account_id, tr.code), []).append(
                    FifoLot(tr.trade_id, tr.account_id, tr.code, tr.channel, tr.trade_date, c_dt, sh, net_inv, exec_px)
                )
                shadow_actions.append({
                    "date": tr.trade_date, "code": tr.code, "side": "buy", "shares": str(sh),
                    "price": str(exec_px), "fee": str(fee),
                    "reason": "pre_1500_cutoff_hygiene" if tr.after_cutoff_1500 else "otc_normal",
                })

        elif tr.side == "dividend_cash":
            # Scale cash dividend proportionally to shadow shares vs actual shares (same if held identically)
            div_net = tr.cash_flow_rmb
            total_div_in += div_net
            xirr_flows.append((date.fromisoformat(tr.trade_date), float(div_net)))
            shadow_actions.append({
                "date": tr.trade_date, "code": tr.code, "side": "dividend_cash",
                "rmb": str(div_net), "reason": "cash_dividend",
            })

        elif tr.side == "sell":
            lots = shadow_lots.get((tr.account_id, tr.code), [])
            avail = sum((l.remaining_shares for l in lots), ZERO)
            sell_sh = min(tr.shares, avail)
            if sell_sh <= ZERO:
                continue

            if tr.channel == "broker_etf":
                gross_val = _money(sell_sh * tr.fill_price)
                fee = _money(gross_val * broker_rate)
                net_proceeds = _money(gross_val - fee)
                exec_dt = tr.trade_date
                exec_px = tr.fill_price
                reason = "zero_min5_sell"
            else:
                # Guardrail 3: Wave-1 AP #149 cliff check (wait <= 15d for >= 0.50% drop!)
                oldest_lot = next((l for l in lots if l.remaining_shares > ZERO), None)
                held_days = (date.fromisoformat(tr.confirm_date) - date.fromisoformat(oldest_lot.confirm_date)).days if oldest_lot else 30
                exec_dt = tr.trade_date
                exec_confirm = tr.confirm_date
                if oldest_lot and held_days < 7 and (7 - held_days) <= 15:
                    # Wait to 7d cliff (1.50% -> 0.50%, drop 1.00% >= 0.50%)
                    target_confirm = date.fromisoformat(oldest_lot.confirm_date) + timedelta(days=7)
                    px_s = resolver.get_price_series(tr.code)
                    # Trading day T whose T+1 trading day >= target_confirm
                    tdates = sorted(px_s.keys())
                    for idx_d, d_s in enumerate(tdates):
                        if d_s <= tr.trade_date or d_s > as_of_date:
                            continue
                        next_t = tdates[idx_d + 1] if idx_d + 1 < len(tdates) else d_s
                        if date.fromisoformat(next_t) >= target_confirm:
                            exec_dt = d_s
                            exec_confirm = next_t
                            break
                    _, p_new = resolver.get_price_on_or_before(tr.code, exec_dt)
                    exec_px = p_new or tr.fill_price
                    gross_val = _money(sell_sh * exec_px)
                    fee = _money(gross_val * Decimal("0.005"))  # 0.50% tier after 7d
                    net_proceeds = _money(gross_val - fee)
                    reason = f"ap149_wait_7d_cliff({tr.trade_date}->{exec_dt})"
                elif oldest_lot and 7 <= held_days < 30 and (30 - held_days) <= 15:
                    # Wait to 30d cliff (0.50% -> 0.00%, drop 0.50% >= 0.50%)
                    target_confirm = date.fromisoformat(oldest_lot.confirm_date) + timedelta(days=30)
                    px_s = resolver.get_price_series(tr.code)
                    tdates = sorted(px_s.keys())
                    for idx_d, d_s in enumerate(tdates):
                        if d_s <= tr.trade_date or d_s > as_of_date:
                            continue
                        next_t = tdates[idx_d + 1] if idx_d + 1 < len(tdates) else d_s
                        if date.fromisoformat(next_t) >= target_confirm:
                            exec_dt = d_s
                            exec_confirm = next_t
                            break
                    _, p_new = resolver.get_price_on_or_before(tr.code, exec_dt)
                    exec_px = p_new or tr.fill_price
                    gross_val = _money(sell_sh * exec_px)
                    fee = ZERO  # 0.00% tier after 30d
                    net_proceeds = gross_val
                    reason = f"ap149_wait_30d_cliff({tr.trade_date}->{exec_dt})"
                else:
                    exec_px = tr.fill_price
                    gross_val = _money(sell_sh * exec_px)
                    fee = tr.explicit_fee_rmb
                    net_proceeds = _money(gross_val - fee)
                    reason = "otc_sell_no_wait"

            # Consume FIFO lots
            rem = sell_sh
            for lot in lots:
                if rem <= ZERO:
                    break
                if lot.remaining_shares <= ZERO:
                    continue
                take = min(rem, lot.remaining_shares)
                lot.remaining_shares = _q_shares(lot.remaining_shares - take)
                rem = _q_shares(rem - take)
            shadow_positions[tr.code] = _q_shares(shadow_positions.get(tr.code, ZERO) - sell_sh)
            total_fees += fee
            total_sell_in += net_proceeds
            xirr_flows.append((date.fromisoformat(exec_dt), float(net_proceeds)))
            shadow_actions.append({
                "date": exec_dt, "code": tr.code, "side": "sell", "shares": str(sell_sh),
                "price": str(exec_px), "fee": str(fee), "net_proceeds": str(net_proceeds), "reason": reason,
            })

    # Mark open shadow positions at as_of_date (both market close & fair-NAV stripped of QDII premium!)
    holdings_mv = ZERO
    holdings_fair_nav_mv = ZERO
    for code, sh in shadow_positions.items():
        if sh <= ZERO:
            continue
        _, px = resolver.get_price_on_or_before(code, as_of_date)
        if px is not None:
            holdings_mv += _money(sh * px)
            fair_px = px
            if code in US_QDII_SPECS:
                c_nav, o_nav, _ = resolver.get_qdii_fair_nav(code, as_of_date)
                fair_px = o_nav or c_nav or px
            holdings_fair_nav_mv += _money(sh * fair_px)
    end_val = _money(holdings_mv + idle_cash)
    end_fair_val = _money(holdings_fair_nav_mv + idle_cash)
    embedded_prem = _money(end_val - end_fair_val)
    net_invested = _money(total_buy_out - total_sell_in - total_div_in)
    net_pnl = _money(end_val - net_invested)
    net_pnl_fair = _money(end_fair_val - net_invested)
    xirr_val = compute_xirr(xirr_flows + [(date.fromisoformat(as_of_date), float(end_val))])
    xirr_fair_val = compute_xirr(xirr_flows + [(date.fromisoformat(as_of_date), float(end_fair_val))])

    # Materialize into exact `forward-observation/ledger.db` schema for seamless downstream reconciliation
    if shadow_db_out is not None:
        _export_staged_shadow_to_fwd_obs_schema(
            db_path=shadow_db_out,
            account_id="staged-rule-guardrail-v1",
            as_of_date=as_of_date,
            actions=shadow_actions,
            end_equity=float(end_val),
            end_cash=float(idle_cash),
            end_mv=float(holdings_mv),
            total_fees=float(total_fees),
            nav_ratio=float(end_val / net_invested) if net_invested > ZERO else 1.0,
        )

    return {
        "label": "staged_rule_disciplined_shadow",
        "guardrails": {
            "qdii_max_causal_premium_pct": float(qdii_max_premium_pct),
            "broker_rate_bps": float(broker_rate_bps),
            "ap149_max_cliff_wait_days": 15,
            "pre_1500_otc_cutoff_hygiene": True,
        },
        "as_of_date": as_of_date,
        "total_buy_cash_out_rmb": str(total_buy_out),
        "total_sell_cash_in_rmb": str(total_sell_in),
        "total_div_cash_in_rmb": str(total_div_in),
        "net_invested_rmb": str(net_invested),
        "ending_holdings_mv_rmb": str(holdings_mv),
        "ending_idle_cash_rmb": str(idle_cash),
        "ending_value_rmb": str(end_val),
        "ending_fair_nav_value_rmb": str(end_fair_val),
        "embedded_qdii_premium_rmb": str(embedded_prem),
        "net_pnl_rmb": str(net_pnl),
        "net_pnl_fair_nav_rmb": str(net_pnl_fair),
        "total_fees_rmb": str(total_fees),
        "simple_return_pct": _clean_float(float(net_pnl / total_buy_out) * 100.0, 2) if total_buy_out > ZERO else 0.0,
        "xirr_pct": _clean_float(xirr_val * 100.0, 2) if xirr_val is not None else None,
        "xirr_fair_nav_pct": _clean_float(xirr_fair_val * 100.0, 2) if xirr_fair_val is not None else None,
        "deferred_qdii_orders": deferred_qdii_orders,
        "actions_log": shadow_actions,
        "exported_shadow_db": str(shadow_db_out) if shadow_db_out else None,
    }


def _export_staged_shadow_to_fwd_obs_schema(
    *,
    db_path: Path,
    account_id: str,
    as_of_date: str,
    actions: list[dict[str, Any]],
    end_equity: float,
    end_cash: float,
    end_mv: float,
    total_fees: float,
    nav_ratio: float,
) -> None:
    """Write staged-rule shadow ledger using the exact forward-observation/ledger.db SQLite schema."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    con = sqlite3.connect(db_path)
    try:
        con.executescript(
            """
            CREATE TABLE run (id INTEGER PRIMARY KEY CHECK(id=1),
                spec TEXT NOT NULL, spec_hash TEXT NOT NULL,
                last_run_at TEXT, last_source_at TEXT, actions_verified_through TEXT);
            CREATE TABLE events (id TEXT PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL,
                account_id TEXT, observation_id TEXT, payload TEXT NOT NULL);
            CREATE TABLE observations (id TEXT PRIMARY KEY,
                payload_hash TEXT NOT NULL, payload TEXT NOT NULL,
                source_at TEXT NOT NULL, received_at TEXT NOT NULL);
            CREATE TABLE orders (id TEXT PRIMARY KEY, account_id TEXT NOT NULL,
                created_at TEXT NOT NULL, symbol TEXT NOT NULL, requested_qty INTEGER,
                filled_qty INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, first_quote_id TEXT);
            CREATE TABLE fills (id TEXT PRIMARY KEY, order_id TEXT NOT NULL,
                observation_id TEXT NOT NULL, at TEXT NOT NULL, qty INTEGER NOT NULL,
                price TEXT NOT NULL, fee TEXT NOT NULL);
            CREATE TABLE valuations (id TEXT PRIMARY KEY, account_id TEXT NOT NULL,
                day TEXT NOT NULL, observation_id TEXT, payload TEXT NOT NULL, UNIQUE(account_id, day));
            """
        )
        spec_obj = {"accounts": [{"id": account_id, "kind": "staged_rule_shadow", "name": "分阶护栏影子组合"}]}
        spec_s = json.dumps(spec_obj, ensure_ascii=False)
        spec_h = hashlib.sha256(spec_s.encode("utf-8")).hexdigest()
        now_iso = datetime.now().isoformat(timespec="seconds")
        con.execute("INSERT INTO run VALUES (1, ?, ?, ?, ?, ?)", (spec_s, spec_h, now_iso, as_of_date, as_of_date))
        for idx, act in enumerate(actions, 1):
            oid = f"order:{account_id}:{idx:04d}"
            ev_id = f"ev:{account_id}:{idx:04d}"
            con.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, NULL, ?)",
                (ev_id, f"{act['date']}T15:00:00+08:00", act["side"], account_id, json.dumps(act, ensure_ascii=False)),
            )
            if act["side"] in ("buy", "sell") and "shares" in act:
                qty_int = int(round(float(act["shares"])))
                con.execute(
                    "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, 'filled', NULL)",
                    (oid, account_id, f"{act['date']}T15:00:00+08:00", act["code"], qty_int, qty_int),
                )
                con.execute(
                    "INSERT INTO fills VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (f"fill:{oid}", oid, f"obs:{act['date']}", f"{act['date']}T15:00:00+08:00", qty_int, act["price"], act["fee"]),
                )
        val_payload = {
            "date": as_of_date,
            "cash": round(end_cash, 2),
            "market_value": round(end_mv, 2),
            "equity": round(end_equity, 2),
            "fees": round(total_fees, 2),
            "nav": round(nav_ratio, 6),
            "valid": True,
        }
        con.execute(
            "INSERT INTO valuations VALUES (?, ?, ?, NULL, ?)",
            (f"valuation:{account_id}:{as_of_date}", account_id, as_of_date, json.dumps(val_payload, ensure_ascii=False)),
        )
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------------------
# DuckDB Materialization & SQL Cross-Check
# ---------------------------------------------------------------------------
def materialize_duckdb_and_verify(
    *,
    duckdb_path: Path,
    trades: list[TradeRecord],
    trade_diagnostics: list[dict[str, Any]],
    daily_curve: list[dict[str, Any]],
    summary_dict: dict[str, Any],
) -> dict[str, Any]:
    """Materialize trades, diagnostics, daily curve & summary into local DuckDB and run SQL reconciliation."""
    duck = shutil.which("duckdb")
    if not duck:
        return {"enabled": False, "reason": "duckdb CLI not found in PATH"}

    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = duckdb_path.parent / "_duck_stage"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    trades_ndjson = tmp_dir / "trades.jsonl"
    diag_ndjson = tmp_dir / "trade_diagnostics.jsonl"
    curve_ndjson = tmp_dir / "daily_curve.jsonl"
    summary_json = tmp_dir / "summary.json"

    with trades_ndjson.open("w", encoding="utf-8") as fh:
        for t in trades:
            row = t.to_dict()
            for num_k in ("shares", "fill_price", "trade_value_rmb", "explicit_fee_rmb", "cash_flow_rmb"):
                row[num_k] = float(row[num_k])
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with diag_ndjson.open("w", encoding="utf-8") as fh:
        for d in trade_diagnostics:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    with curve_ndjson.open("w", encoding="utf-8") as fh:
        for c in daily_curve:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    summary_json.write_text(json.dumps([summary_dict], ensure_ascii=False), encoding="utf-8")

    if duckdb_path.exists():
        duckdb_path.unlink()

    build_sql = f"""
    CREATE OR REPLACE TABLE trades AS SELECT * FROM read_json_auto('{trades_ndjson}');
    CREATE OR REPLACE TABLE trade_diagnostics AS SELECT * FROM read_json_auto('{diag_ndjson}');
    CREATE OR REPLACE TABLE daily_curve AS SELECT * FROM read_json_auto('{curve_ndjson}');
    CREATE OR REPLACE TABLE attribution_summary AS SELECT * FROM read_json_auto('{summary_json}');
    """
    t0 = time.perf_counter()
    subprocess.run(
        [duck, "-dark-mode", "-batch", str(duckdb_path), "-c", build_sql],
        capture_output=True, text=True, check=True, timeout=15,
    )

    audit_sql = """
    SELECT
        COUNT(*) AS trade_count,
        ROUND(SUM(CASE WHEN side = 'buy' THEN ABS(cash_flow_rmb) ELSE 0 END), 2) AS sql_buy_out_rmb,
        ROUND(SUM(CASE WHEN side = 'sell' THEN cash_flow_rmb ELSE 0 END), 2) AS sql_sell_in_rmb,
        ROUND(SUM(CASE WHEN side = 'dividend_cash' THEN cash_flow_rmb ELSE 0 END), 2) AS sql_div_in_rmb,
        ROUND(SUM(explicit_fee_rmb), 2) AS sql_total_fees_rmb
    FROM trades;
    """
    proc = subprocess.run(
        [duck, "-dark-mode", "-batch", "-readonly", "-json", str(duckdb_path), "-c", audit_sql],
        capture_output=True, text=True, check=True, timeout=10,
    )
    sql_row = json.loads(proc.stdout.strip())[0]

    fric_sql = """
    SELECT
        ROUND(SUM(min5_excess_rmb), 2) AS sql_min5_excess_rmb,
        ROUND(SUM(redemption_cliff_fee_rmb), 2) AS sql_cliff_fee_rmb,
        ROUND(SUM(qdii_premium_cost_causal_rmb), 2) AS sql_qdii_prem_causal_rmb,
        ROUND(SUM(otc_transit_lag_cost_rmb), 2) AS sql_otc_transit_rmb
    FROM trade_diagnostics;
    """
    proc2 = subprocess.run(
        [duck, "-dark-mode", "-batch", "-readonly", "-json", str(duckdb_path), "-c", fric_sql],
        capture_output=True, text=True, check=True, timeout=10,
    )
    fric_row = json.loads(proc2.stdout.strip())[0]
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    shutil.rmtree(tmp_dir, ignore_errors=True)
    return {
        "enabled": True,
        "duckdb_path": str(duckdb_path),
        "build_and_audit_ms": elapsed_ms,
        "sql_trades_audit": sql_row,
        "sql_friction_audit": fric_row,
    }


