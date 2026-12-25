"""季度三路人民币扣费归因台账与大白话播报。

在同一外部现金流日期与人民币金额前提下，对比三路表现：
1. ``actual_account``：实际持仓与已确认成交/调仓（扣除手续费、服务费，计入分红与汇率折算）；
2. ``original_plan``：若未改动并完全维持原定定投/持有计划；
3. ``fixed_broad_index``：按固定比例配置宽基指数对照组合（如美股宽基 + A股宽基）。

说明：``lab.db`` 仅存持仓快照，缺少每笔买入日期与外部出入金流水，因此本模块只接受外部显式传入的
流水、交易与净值/汇率序列（附只读快照读取辅助函数，绝不修改 ``lab.db``），并在缺数时显式拒答。
"""
from __future__ import annotations

import math
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from lei_signal.api.config import sqlite_path

ARM_KEYS = ("actual_account", "original_plan", "fixed_broad_index")
ARM_LABELS_CN = {
    "actual_account": "实际账户",
    "original_plan": "原定计划",
    "fixed_broad_index": "固定宽基对照",
}
VALID_DECISIONS = ("维持原计划", "调整")
_RMB_CODES = frozenset({"RMB", "CNY"})


def _s(value: Any) -> str:
    return str(value or "").strip()


def _r2(value: float) -> float:
    return round(float(value), 2)


def _parse_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    raw = _s(value)[:10]
    if len(raw) != 10:
        return None
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == raw else None


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _infer_quarter_label(end_dt: date) -> str:
    q = (end_dt.month - 1) // 3 + 1
    return f"{end_dt.year}-Q{q}"


def load_quarterly_holdings_snapshot(db_path: Path | None = None) -> dict[str, Any]:
    """只读读取 lab.db 中的持仓快照与已有净值记录，绝不写入或修改数据库。"""
    path = Path(db_path) if db_path else Path(sqlite_path())
    if not path.is_file():
        return {
            "ok": False,
            "db_path": str(path),
            "as_of": None,
            "holding_count": 0,
            "total_market_value_rmb": 0.0,
            "holdings": [],
            "nav_series_by_code": {},
            "has_cashflow_ledger": False,
            "missing_ledger_note_cn": "未找到持仓数据库，且季度归因须由外部显式传入流水与净值。",
        }

    uri = f"file:{path.resolve()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        holding_cols = {row["name"] for row in conn.execute("PRAGMA table_info(portfolio_holdings)")}
        as_of_expr = "COALESCE(h.as_of, '')" if "as_of" in holding_cols else "''"
        rows = conn.execute(
            f"""
            SELECT h.holding_id, COALESCE(h.group_key, '') AS group_key,
                   COALESCE(h.code, '') AS code, h.name, h.market_value,
                   h.return_pct, {as_of_expr} AS as_of
            FROM portfolio_holdings h
            ORDER BY h.market_value DESC, h.name
            """
        ).fetchall()
        meta: dict[str, str] = {}
        try:
            meta = {str(r["key"]): str(r["value"]) for r in conn.execute("SELECT key, value FROM portfolio_meta")}
        except sqlite3.OperationalError:
            meta = {}

        nav_series: dict[str, dict[str, float]] = {}
        for query in (
            "SELECT code, snapshot_nav_date, snapshot_nav FROM portfolio_holdings_nav",
            "SELECT code, latest_nav_date, latest_nav FROM portfolio_holdings_nav",
            "SELECT fund_code, nav_date, unit_nav FROM fund_forward_unit_navs",
            "SELECT fund_code, nav_date, nav FROM fund_forward_nav_cache",
        ):
            try:
                for cd, dt, nv in conn.execute(query):
                    code_s = _s(cd)
                    dt_p = _parse_date(dt)
                    nv_f = _finite_float(nv)
                    if code_s and dt_p is not None and nv_f is not None and nv_f > 0:
                        nav_series.setdefault(code_s, {})[dt_p.isoformat()] = nv_f
            except sqlite3.OperationalError:
                continue

    holdings = [
        {
            "holding_id": _s(r["holding_id"]),
            "group_key": _s(r["group_key"]),
            "code": _s(r["code"]),
            "name": _s(r["name"]),
            "market_value_rmb": _r2(float(r["market_value"] or 0.0)),
            "return_pct": _finite_float(r["return_pct"]),
            "as_of": _s(r["as_of"]),
        }
        for r in rows
    ]
    total_mv = _r2(sum(max(0.0, h["market_value_rmb"]) for h in holdings))
    as_of = meta.get("as_of") or min((h["as_of"] for h in holdings if h["as_of"]), default=None)
    return {
        "ok": True,
        "db_path": str(path),
        "as_of": as_of,
        "holding_count": len(holdings),
        "total_market_value_rmb": total_mv,
        "holdings": holdings,
        "nav_series_by_code": nav_series,
        "has_cashflow_ledger": False,
        "missing_ledger_note_cn": "持仓库仅记录快照市值与净值，不含每笔买入日期与外部出入金流水，季度归因须由外部显式传入流水与净值。",
    }


def _lookup_series_value(
    series: dict[str, float] | None,
    target_dt: date,
    *,
    max_staleness_days: int = 0,
    min_date: date | None = None,
) -> float | None:
    if not isinstance(series, dict) or not series:
        return None
    target_iso = target_dt.isoformat()
    direct = _finite_float(series.get(target_iso))
    if direct is not None and direct > 0:
        return direct
    if max_staleness_days <= 0:
        return None
    floor_dt = target_dt - timedelta(days=max_staleness_days)
    if min_date is not None and min_date > floor_dt:
        floor_dt = min_date
    best_dt: date | None = None
    best_val: float | None = None
    for raw_k, raw_v in series.items():
        dt = _parse_date(raw_k)
        val = _finite_float(raw_v)
        if dt is None or val is None or val <= 0:
            continue
        if floor_dt <= dt <= target_dt and (best_dt is None or dt > best_dt):
            best_dt = dt
            best_val = val
    return best_val


def _currency_of(code: str, currency_by_code: dict[str, str] | None) -> str:
    if not currency_by_code:
        return "CNY"
    raw = _s(currency_by_code.get(code) or "CNY").upper()
    return raw or "CNY"


def _fx_pair_name(ccy: str, fx_series_by_pair: dict[str, dict[str, float]] | None) -> str:
    if not fx_series_by_pair:
        return f"{ccy}_RMB"
    for cand in (f"{ccy}_RMB", f"{ccy}_CNY", f"{ccy}RMB", f"{ccy}CNY"):
        if cand in fx_series_by_pair:
            return cand
    return f"{ccy}_RMB"


def _unit_rmb_price(
    code: str,
    target_dt: date,
    *,
    nav_series_by_code: dict[str, dict[str, float]],
    currency_by_code: dict[str, str] | None,
    fx_series_by_pair: dict[str, dict[str, float]] | None,
    max_staleness_days: int,
    min_date: date | None = None,
) -> tuple[float | None, str | None]:
    nav_val = _lookup_series_value(
        nav_series_by_code.get(code),
        target_dt,
        max_staleness_days=max_staleness_days,
        min_date=min_date,
    )
    if nav_val is None:
        return None, f"nav_series_by_code.{code}@{target_dt.isoformat()}"
    ccy = _currency_of(code, currency_by_code)
    if ccy in _RMB_CODES:
        return nav_val, None
    pair = _fx_pair_name(ccy, fx_series_by_pair)
    fx_series = (fx_series_by_pair or {}).get(pair)
    fx_val = _lookup_series_value(
        fx_series,
        target_dt,
        max_staleness_days=max_staleness_days,
        min_date=min_date,
    )
    if fx_val is None:
        return None, f"fx_series_by_pair.{pair}@{target_dt.isoformat()}"
    return nav_val * fx_val, None


def _validate_weights(
    weights: dict[str, float] | None,
    field_name: str,
    missing_fields: list[str],
    missing_details_cn: list[str],
) -> dict[str, float] | None:
    if not isinstance(weights, dict) or not weights:
        missing_fields.append(field_name)
        label_map = {
            "actual_weights": "实际账户目标配置比例",
            "original_plan_weights": "原定计划配置比例",
            "broad_index_weights": "固定宽基对照配置比例",
        }
        missing_details_cn.append(f"缺少{label_map.get(field_name, '配置比例')}")
        return None
    cleaned: dict[str, float] = {}
    total = 0.0
    for code, raw_w in weights.items():
        c = _s(code)
        w = _finite_float(raw_w)
        if not c or w is None or w < 0:
            missing_fields.append(f"{field_name}.{c or 'unknown'}")
            missing_details_cn.append(f"{field_name} 中存在无效标的或负比例")
            return None
        if w > 0:
            cleaned[c] = w
            total += w
    if not cleaned or abs(total - 1.0) > 1e-3:
        missing_fields.append(field_name)
        missing_details_cn.append(f"{field_name} 各标的比例之和须等于 1.0（当前为 {total:.4f}）")
        return None
    return cleaned


def _normalize_cashflows(
    cashflows: list[dict[str, Any]] | None,
    start_dt: date | None,
    end_dt: date | None,
    missing_fields: list[str],
    missing_details_cn: list[str],
) -> list[dict[str, Any]]:
    if cashflows is None:
        missing_fields.append("cashflows")
        missing_details_cn.append("缺少外部现金流明细")
        return []
    if not isinstance(cashflows, list):
        missing_fields.append("cashflows")
        missing_details_cn.append("外部现金流格式无效，须为列表")
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(cashflows):
        if not isinstance(item, dict):
            missing_fields.append(f"cashflows[{idx}]")
            missing_details_cn.append(f"第 {idx + 1} 条现金流记录格式无效")
            continue
        dt = _parse_date(item.get("date"))
        if dt is None or (start_dt and dt < start_dt) or (end_dt and dt > end_dt):
            missing_fields.append(f"cashflows[{idx}].date")
            missing_details_cn.append(f"第 {idx + 1} 条现金流缺少有效日期或超出统计区间")
        amt = _finite_float(item.get("amount_rmb"))
        if amt is None or amt == 0:
            missing_fields.append(f"cashflows[{idx}].amount_rmb")
            missing_details_cn.append(f"第 {idx + 1} 条现金流缺少非零人民币金额")
        action = _s(item.get("action") or item.get("direction") or "").lower()
        if amt is not None and amt > 0 and action in ("sell", "withdraw", "withdrawal", "out"):
            amt = -amt
        if dt is not None and amt is not None and amt != 0:
            out.append(
                {
                    "date": dt,
                    "date_str": dt.isoformat(),
                    "amount_rmb": float(amt),
                    "fee_rmb": _finite_float(item.get("fee_rmb")),
                    "fee_rate": _finite_float(item.get("fee_rate")),
                }
            )
    out.sort(key=lambda x: x["date"])
    return out


def _normalize_trades(
    trades: list[dict[str, Any]] | None,
    start_dt: date | None,
    end_dt: date | None,
    missing_fields: list[str],
    missing_details_cn: list[str],
) -> list[dict[str, Any]]:
    if trades is None:
        return []
    if not isinstance(trades, list):
        missing_fields.append("actual_trades")
        missing_details_cn.append("实际成交明细须为列表")
        return []
    out: list[dict[str, Any]] = []
    for idx, tr in enumerate(trades):
        if not isinstance(tr, dict):
            missing_fields.append(f"actual_trades[{idx}]")
            missing_details_cn.append(f"第 {idx + 1} 条实际交易记录格式无效")
            continue
        dt = _parse_date(tr.get("date"))
        if dt is None or (start_dt and dt < start_dt) or (end_dt and dt > end_dt):
            missing_fields.append(f"actual_trades[{idx}].date")
            missing_details_cn.append(f"第 {idx + 1} 条实际交易缺少有效日期或超出区间")
            continue
        action = _s(tr.get("action")).lower()
        if action not in ("buy", "sell", "switch"):
            missing_fields.append(f"actual_trades[{idx}].action")
            missing_details_cn.append(f"第 {idx + 1} 条实际交易动作须为 buy/sell/switch")
            continue
        if action == "switch":
            from_code = _s(tr.get("from_code"))
            to_code = _s(tr.get("to_code"))
            amt = _finite_float(tr.get("amount_rmb"))
            sh = _finite_float(tr.get("shares"))
            sell_all = bool(tr.get("sell_all"))
            if not from_code:
                missing_fields.append(f"actual_trades[{idx}].from_code")
            if not to_code:
                missing_fields.append(f"actual_trades[{idx}].to_code")
            if not sell_all and (amt is None or amt <= 0) and (sh is None or sh <= 0):
                missing_fields.append(f"actual_trades[{idx}].amount_or_shares")
            if from_code and to_code and (sell_all or (amt and amt > 0) or (sh and sh > 0)):
                out.append(
                    {
                        "date": dt,
                        "date_str": dt.isoformat(),
                        "action": "switch",
                        "from_code": from_code,
                        "to_code": to_code,
                        "amount_rmb": amt,
                        "shares": sh,
                        "sell_all": sell_all,
                        "sell_fee_rmb": _finite_float(tr.get("sell_fee_rmb")),
                        "sell_fee_rate": _finite_float(tr.get("sell_fee_rate")),
                        "buy_fee_rmb": _finite_float(tr.get("buy_fee_rmb")),
                        "buy_fee_rate": _finite_float(tr.get("buy_fee_rate")),
                        "time_cost_minutes": _finite_float(tr.get("time_cost_minutes")) or 0.0,
                    }
                )
        else:
            code = _s(tr.get("code"))
            amt = _finite_float(tr.get("amount_rmb"))
            sh = _finite_float(tr.get("shares"))
            sell_all = bool(tr.get("sell_all")) and action == "sell"
            if not code:
                missing_fields.append(f"actual_trades[{idx}].code")
            if not sell_all and (amt is None or amt <= 0) and (sh is None or sh <= 0):
                missing_fields.append(f"actual_trades[{idx}].amount_or_shares")
            if code and (sell_all or (amt and amt > 0) or (sh and sh > 0)):
                out.append(
                    {
                        "date": dt,
                        "date_str": dt.isoformat(),
                        "action": action,
                        "code": code,
                        "amount_rmb": amt,
                        "shares": sh,
                        "sell_all": sell_all,
                        "fee_rmb": _finite_float(tr.get("fee_rmb")),
                        "fee_rate": _finite_float(tr.get("fee_rate")),
                        "time_cost_minutes": _finite_float(tr.get("time_cost_minutes")) or 0.0,
                    }
                )
    out.sort(key=lambda x: x["date"])
    return out


def _buy_shares(
    gross_rmb: float,
    unit_price_rmb: float,
    *,
    fee_rmb: float | None = None,
    fee_rate: float | None = None,
) -> tuple[float, float]:
    if gross_rmb <= 0 or unit_price_rmb <= 0:
        return 0.0, 0.0
    if fee_rmb is not None and fee_rmb >= 0:
        paid_fee = min(gross_rmb, float(fee_rmb))
        net_rmb = gross_rmb - paid_fee
    elif fee_rate is not None and fee_rate > 0:
        net_rmb = gross_rmb / (1.0 + float(fee_rate))
        paid_fee = gross_rmb - net_rmb
    else:
        net_rmb = gross_rmb
        paid_fee = 0.0
    return net_rmb / unit_price_rmb, paid_fee


def _sell_shares(
    held_shares: float,
    unit_price_rmb: float,
    *,
    target_shares: float | None = None,
    target_gross_rmb: float | None = None,
    sell_all: bool = False,
    fee_rmb: float | None = None,
    fee_rate: float | None = None,
) -> tuple[float, float, float]:
    if held_shares <= 0 or unit_price_rmb <= 0:
        return 0.0, 0.0, 0.0
    if sell_all:
        sold_sh = held_shares
    elif target_shares is not None and target_shares > 0:
        sold_sh = min(held_shares, float(target_shares))
    elif target_gross_rmb is not None and target_gross_rmb > 0:
        sold_sh = min(held_shares, float(target_gross_rmb) / unit_price_rmb)
    else:
        return 0.0, 0.0, 0.0
    gross_rmb = sold_sh * unit_price_rmb
    if fee_rmb is not None and fee_rmb >= 0:
        paid_fee = min(gross_rmb, float(fee_rmb))
    elif fee_rate is not None and fee_rate > 0:
        paid_fee = gross_rmb * float(fee_rate)
    else:
        paid_fee = 0.0
    return sold_sh, max(0.0, gross_rmb - paid_fee), paid_fee


def _simulate_arm(
    *,
    arm_key: str,
    start_dt: date,
    end_dt: date,
    valuation_dates: list[date],
    opening_value_rmb: float,
    opening_holdings: list[dict[str, Any]] | None,
    opening_cash_rmb: float,
    weights: dict[str, float] | None,
    cashflows: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    nav_series_by_code: dict[str, dict[str, float]],
    currency_by_code: dict[str, str] | None,
    fx_series_by_pair: dict[str, dict[str, float]] | None,
    buy_fee_rate_by_code: dict[str, float],
    sell_fee_rate_by_code: dict[str, float],
    default_buy_fee_rate: float,
    default_sell_fee_rate: float,
    annual_fee_rate_by_code: dict[str, float],
    dividends_per_share_by_code: dict[str, dict[str, float]],
    dividend_events: list[dict[str, Any]],
    fee_events: list[dict[str, Any]],
    reinvest_dividends: bool,
    max_nav_staleness_days: int,
    time_cost_minutes: float,
    missing_fields: list[str],
    missing_details_cn: list[str],
) -> dict[str, Any] | None:
    shares: dict[str, float] = {}
    cash_rmb = float(opening_cash_rmb)
    total_fees_rmb = 0.0
    total_tx_fees_rmb = 0.0
    total_ongoing_fees_rmb = 0.0
    total_dividends_rmb = 0.0
    last_known_price: dict[str, float] = {}

    def _anchor_price(code: str, dt: date) -> float | None:
        px, miss = _unit_rmb_price(
            code,
            dt,
            nav_series_by_code=nav_series_by_code,
            currency_by_code=currency_by_code,
            fx_series_by_pair=fx_series_by_pair,
            max_staleness_days=max_nav_staleness_days,
            min_date=start_dt,
        )
        if px is None and miss:
            missing_fields.append(miss)
            if miss.startswith("fx_series_by_pair."):
                missing_details_cn.append(f"缺少 {code} 在 {dt.isoformat()} 的汇率")
            else:
                missing_details_cn.append(f"缺少 {code} 在 {dt.isoformat()} 的净值")
            return None
        if px is not None:
            last_known_price[code] = px
        return px

    def _mtm_price(code: str, dt: date) -> float | None:
        px, _ = _unit_rmb_price(
            code,
            dt,
            nav_series_by_code=nav_series_by_code,
            currency_by_code=currency_by_code,
            fx_series_by_pair=fx_series_by_pair,
            max_staleness_days=max_nav_staleness_days,
            min_date=start_dt,
        )
        if px is not None:
            last_known_price[code] = px
            return px
        return last_known_price.get(code)

    if opening_holdings is not None:
        for h in opening_holdings:
            c = h["code"]
            px = _anchor_price(c, start_dt)
            if px is None:
                continue
            if h.get("shares") is not None:
                sh = float(h["shares"])
            else:
                sh = float(h["value_rmb"]) / px
            if sh > 0:
                shares[c] = shares.get(c, 0.0) + sh
    elif opening_value_rmb > 0 and weights:
        for c, w in weights.items():
            px = _anchor_price(c, start_dt)
            if px is not None:
                shares[c] = shares.get(c, 0.0) + (opening_value_rmb * w) / px

    cf_by_date: dict[date, list[dict[str, Any]]] = {}
    for cf in cashflows:
        cf_by_date.setdefault(cf["date"], []).append(cf)
    tr_by_date: dict[date, list[dict[str, Any]]] = {}
    for tr in trades:
        tr_by_date.setdefault(tr["date"], []).append(tr)
    div_by_date: dict[date, list[dict[str, Any]]] = {}
    for ev in dividend_events:
        div_by_date.setdefault(ev["date"], []).append(ev)
    fee_by_date: dict[date, list[dict[str, Any]]] = {}
    for fe in fee_events:
        fee_by_date.setdefault(fe["date"], []).append(fe)

    twr_idx = 1.0
    twr_peak = 1.0
    max_dd = 0.0
    prev_dt: date | None = None
    prev_v_after: float = 0.0
    started_twr = False

    def _holdings_value(dt: date, *, strict: bool = False) -> float:
        tot = 0.0
        for c, sh in shares.items():
            if sh <= 0:
                continue
            px = _anchor_price(c, dt) if strict else _mtm_price(c, dt)
            if px is not None:
                tot += sh * px
        return tot

    for dt in valuation_dates:
        if prev_dt is not None and dt > prev_dt and annual_fee_rate_by_code:
            dt_days = (dt - prev_dt).days
            for c, sh in list(shares.items()):
                ann = annual_fee_rate_by_code.get(c, 0.0)
                if sh > 0 and ann > 0:
                    drag = min(0.5, ann * (dt_days / 365.0))
                    px = _mtm_price(c, dt)
                    if px is not None:
                        fee_val = sh * px * drag
                        total_ongoing_fees_rmb += fee_val
                        total_fees_rmb += fee_val
                    shares[c] = sh * (1.0 - drag)

        dt_iso = dt.isoformat()
        for c, dps_map in dividends_per_share_by_code.items():
            sh = shares.get(c, 0.0)
            dps = _finite_float(dps_map.get(dt_iso))
            if sh > 0 and dps is not None and dps > 0:
                ccy = _currency_of(c, currency_by_code)
                fx_val = 1.0
                if ccy not in _RMB_CODES:
                    pair = _fx_pair_name(ccy, fx_series_by_pair)
                    fx_lookup = _lookup_series_value(
                        (fx_series_by_pair or {}).get(pair),
                        dt,
                        max_staleness_days=max_nav_staleness_days,
                        min_date=start_dt,
                    )
                    if fx_lookup is None:
                        missing_fields.append(f"fx_series_by_pair.{pair}@{dt_iso}")
                        missing_details_cn.append(f"缺少分红日 {dt_iso} 的 {pair} 汇率")
                        fx_lookup = 0.0
                    fx_val = fx_lookup
                div_rmb = sh * dps * fx_val
                total_dividends_rmb += div_rmb
                if reinvest_dividends:
                    px = _anchor_price(c, dt)
                    if px is not None:
                        shares[c] = shares.get(c, 0.0) + div_rmb / px
                else:
                    cash_rmb += div_rmb

        for ev in div_by_date.get(dt, []):
            ev_amt = float(ev["amount_rmb"])
            total_dividends_rmb += ev_amt
            ev_code = ev.get("code")
            if reinvest_dividends and ev_code:
                px = _anchor_price(ev_code, dt)
                if px is not None:
                    shares[ev_code] = shares.get(ev_code, 0.0) + ev_amt / px
            else:
                cash_rmb += ev_amt

        for fe in fee_by_date.get(dt, []):
            f_amt = float(fe["amount_rmb"])
            cash_rmb -= f_amt
            total_ongoing_fees_rmb += f_amt
            total_fees_rmb += f_amt

        v_before_cf = _holdings_value(dt, strict=(dt == end_dt)) + cash_rmb
        if started_twr and prev_v_after > 0:
            twr_idx *= max(0.0, v_before_cf / prev_v_after)
            if twr_idx > twr_peak:
                twr_peak = twr_idx
            dd = twr_idx / twr_peak - 1.0
            if dd < max_dd:
                max_dd = dd
        elif dt == start_dt and opening_value_rmb > 0:
            started_twr = True

        day_cfs = cf_by_date.get(dt, [])
        day_trs = tr_by_date.get(dt, [])
        day_ext_cf = sum(cf["amount_rmb"] for cf in day_cfs)
        day_tx_fee = 0.0

        has_explicit_buy = any(t["action"] in ("buy", "switch") for t in day_trs)

        # 1) 先执行当日显式卖出，使卖出回款可直接用于当日买入或出金，避免与负现金流重复按比例强卖
        for tr in day_trs:
            if tr["action"] != "sell":
                continue
            c = tr["code"]
            px = _anchor_price(c, dt)
            if px is None:
                continue
            fr = tr["fee_rate"] if tr["fee_rate"] is not None else sell_fee_rate_by_code.get(c, default_sell_fee_rate)
            sold_sh, net_p, paid_fee = _sell_shares(
                shares.get(c, 0.0),
                px,
                target_shares=tr.get("shares"),
                target_gross_rmb=tr.get("amount_rmb"),
                sell_all=bool(tr.get("sell_all")),
                fee_rmb=tr.get("fee_rmb"),
                fee_rate=fr,
            )
            shares[c] = max(0.0, shares.get(c, 0.0) - sold_sh)
            cash_rmb += net_p
            day_tx_fee += paid_fee

        # 2) 再处理当日入金（正现金流）
        for cf in day_cfs:
            amt = cf["amount_rmb"]
            if amt <= 0:
                continue
            if has_explicit_buy or not weights:
                cash_rmb += amt
            else:
                for c, w in weights.items():
                    px = _anchor_price(c, dt)
                    if px is None:
                        continue
                    alloc = amt * w
                    fr = cf["fee_rate"] if cf["fee_rate"] is not None else buy_fee_rate_by_code.get(c, default_buy_fee_rate)
                    fr_rmb = (cf["fee_rmb"] * w) if cf["fee_rmb"] is not None else None
                    add_sh, paid_fee = _buy_shares(alloc, px, fee_rmb=fr_rmb, fee_rate=fr)
                    shares[c] = shares.get(c, 0.0) + add_sh
                    day_tx_fee += paid_fee

        # 3) 执行当日显式买入与换仓
        for tr in day_trs:
            act = tr["action"]
            if act == "buy":
                c = tr["code"]
                px = _anchor_price(c, dt)
                if px is None:
                    continue
                gross_amt = float(tr["amount_rmb"]) if tr.get("amount_rmb") else float(tr["shares"]) * px
                cash_rmb -= gross_amt
                fr = tr["fee_rate"] if tr["fee_rate"] is not None else buy_fee_rate_by_code.get(c, default_buy_fee_rate)
                add_sh, paid_fee = _buy_shares(gross_amt, px, fee_rmb=tr.get("fee_rmb"), fee_rate=fr)
                shares[c] = shares.get(c, 0.0) + add_sh
                day_tx_fee += paid_fee
            elif act == "switch":
                fc = tr["from_code"]
                tc = tr["to_code"]
                f_px = _anchor_price(fc, dt)
                t_px = _anchor_price(tc, dt)
                if f_px is None or t_px is None:
                    continue
                s_fr = tr["sell_fee_rate"] if tr["sell_fee_rate"] is not None else sell_fee_rate_by_code.get(fc, default_sell_fee_rate)
                sold_sh, net_proceeds, s_fee = _sell_shares(
                    shares.get(fc, 0.0),
                    f_px,
                    target_shares=tr.get("shares"),
                    target_gross_rmb=tr.get("amount_rmb"),
                    sell_all=bool(tr.get("sell_all")),
                    fee_rmb=tr.get("sell_fee_rmb"),
                    fee_rate=s_fr,
                )
                shares[fc] = max(0.0, shares.get(fc, 0.0) - sold_sh)
                b_fr = tr["buy_fee_rate"] if tr["buy_fee_rate"] is not None else buy_fee_rate_by_code.get(tc, default_buy_fee_rate)
                add_sh, b_fee = _buy_shares(
                    net_proceeds, t_px, fee_rmb=tr.get("buy_fee_rmb"), fee_rate=b_fr
                )
                shares[tc] = shares.get(tc, 0.0) + add_sh
                day_tx_fee += s_fee + b_fee

        # 4) 最后处理当日出金（负现金流）：优先用账户现金（含当日显式卖出回款），仅缺口部分按比例赎回持仓
        for cf in day_cfs:
            amt = cf["amount_rmb"]
            if amt >= 0:
                continue
            need = abs(amt)
            if cash_rmb >= need:
                cash_rmb -= need
            else:
                from_cash = max(0.0, cash_rmb)
                cash_rmb -= from_cash
                rem = need - from_cash
                cur_hold_val = _holdings_value(dt, strict=True)
                if cur_hold_val > 0 and rem > 0:
                    ratio = min(1.0, rem / cur_hold_val)
                    for c, sh in list(shares.items()):
                        if sh <= 0:
                            continue
                        px = _anchor_price(c, dt)
                        if px is None:
                            continue
                        fr = cf["fee_rate"] if cf["fee_rate"] is not None else sell_fee_rate_by_code.get(c, default_sell_fee_rate)
                        sold_sh, net_p, paid_fee = _sell_shares(
                            sh, px, target_shares=sh * ratio, fee_rate=fr
                        )
                        shares[c] = max(0.0, sh - sold_sh)
                        day_tx_fee += paid_fee
                        cash_rmb += net_p
                    cash_rmb -= rem

        total_tx_fees_rmb += day_tx_fee
        total_fees_rmb += day_tx_fee
        v_after = _holdings_value(dt, strict=(dt == end_dt)) + cash_rmb
        v_before_tx_fee = v_before_cf + day_ext_cf
        if day_tx_fee > 0 and v_before_tx_fee > 0:
            if not started_twr:
                started_twr = True
            twr_idx *= max(0.0, v_after / v_before_tx_fee)
            if twr_idx > twr_peak:
                twr_peak = twr_idx
            dd = twr_idx / twr_peak - 1.0
            if dd < max_dd:
                max_dd = dd
        elif not started_twr and v_after > 0:
            started_twr = True

        prev_v_after = v_after
        prev_dt = dt

    if missing_fields:
        return None

    ending_value = _r2(prev_v_after)
    net_invested = _r2(opening_value_rmb + sum(cf["amount_rmb"] for cf in cashflows))
    net_pnl = _r2(ending_value - net_invested)
    ret_pct = round(net_pnl / net_invested * 100.0, 2) if net_invested > 0 else 0.0
    twr_pct = round((twr_idx - 1.0) * 100.0, 2)
    return {
        "arm_key": arm_key,
        "label_cn": ARM_LABELS_CN[arm_key],
        "net_invested_rmb": net_invested,
        "ending_value_rmb": ending_value,
        "net_pnl_rmb": net_pnl,
        "return_pct": ret_pct,
        "twr_return_pct": twr_pct,
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "missed_upside_pct": 0.0,
        "time_cost_minutes": round(float(time_cost_minutes), 1),
        "excess_vs_original_rmb": 0.0,
        "excess_vs_broad_rmb": 0.0,
        "total_fees_rmb": _r2(total_fees_rmb),
        "transaction_fees_rmb": _r2(total_tx_fees_rmb),
        "ongoing_fees_rmb": _r2(total_ongoing_fees_rmb),
        "total_dividends_rmb": _r2(total_dividends_rmb),
        "ending_cash_rmb": _r2(cash_rmb),
        "ending_shares": {c: round(sh, 4) for c, sh in sorted(shares.items()) if sh > 1e-8},
    }


def _build_keep_plan_log(
    *,
    end_dt: date,
    arms: dict[str, dict[str, Any]],
    decision: str | None,
    decision_reason_cn: str | None,
    gaps_list: list[str],
) -> dict[str, str]:
    actual = arms["actual_account"]
    orig = arms["original_plan"]
    broad = arms["fixed_broad_index"]
    if decision is not None:
        chosen = decision
    else:
        orig_vs_broad_pp = orig["return_pct"] - broad["return_pct"]
        if actual["excess_vs_original_rmb"] < 0 and orig["excess_vs_broad_rmb"] >= 0:
            chosen = "维持原计划"
        elif orig["excess_vs_broad_rmb"] < 0 and orig_vs_broad_pp <= -3.0:
            chosen = "调整"
        else:
            chosen = "维持原计划"

    if decision_reason_cn:
        reason = _s(decision_reason_cn)
    elif chosen == "调整":
        reason = (
            f"原定计划本季收益率 {orig['return_pct']:+.2f}% 跑输固定宽基对照 {broad['return_pct']:+.2f}% 较多"
            f"（差额 {orig['excess_vs_broad_rmb']:+,.2f} 元），触发计划结构或费率复核。"
        )
    else:
        reason = (
            f"本季实际账户比原定计划 {actual['excess_vs_original_rmb']:+,.2f} 元、"
            f"比固定宽基对照 {actual['excess_vs_broad_rmb']:+,.2f} 元，未现持续改道依据，维持原计划。"
        )
    gaps_cn = "；".join(gaps_list) if gaps_list else "无额外缺口（流水、净值、分红、费用与耗时均已显式核实）"
    dt_str = end_dt.isoformat()
    return {
        "date": dt_str,
        "decision": chosen,
        "reason_cn": reason,
        "gaps_cn": gaps_cn,
        "one_line_cn": f"原计划执行记录（{dt_str}）：{chosen}｜原因：{reason}｜缺口：{gaps_cn}",
    }


def compute_quarterly_attribution(
    *,
    start_date: str | date,
    end_date: str | date,
    quarter: str | None = None,
    opening_value_rmb: float | None = None,
    opening_cash_rmb: float = 0.0,
    actual_opening_holdings: list[dict[str, Any]] | None = None,
    actual_weights: dict[str, float] | None = None,
    original_plan_weights: dict[str, float] | None = None,
    broad_index_weights: dict[str, float] | None = None,
    cashflows: list[dict[str, Any]] | None = None,
    actual_trades: list[dict[str, Any]] | None = None,
    nav_series_by_code: dict[str, dict[str, float]] | None = None,
    currency_by_code: dict[str, str] | None = None,
    fx_series_by_pair: dict[str, dict[str, float]] | None = None,
    actual_buy_fee_rate: float = 0.0,
    actual_sell_fee_rate: float = 0.0,
    original_buy_fee_rate: float = 0.0,
    original_sell_fee_rate: float = 0.0,
    broad_buy_fee_rate: float = 0.0,
    broad_sell_fee_rate: float = 0.0,
    buy_fee_rate_by_code: dict[str, float] | None = None,
    sell_fee_rate_by_code: dict[str, float] | None = None,
    annual_fee_rate_by_arm: dict[str, dict[str, float]] | None = None,
    dividends_per_share_by_code: dict[str, dict[str, float]] | None = None,
    dividend_events: list[dict[str, Any]] | None = None,
    fee_events: list[dict[str, Any]] | None = None,
    reinvest_dividends: bool = False,
    time_cost_minutes_by_arm: dict[str, float] | None = None,
    decision: str | None = None,
    decision_reason_cn: str | None = None,
    max_nav_staleness_days: int = 0,
    valuation_dates: list[str | date] | None = None,
) -> dict[str, Any]:
    """计算季度三路人民币扣费归因账单；若关键输入缺失则拒绝编造并列出缺少字段。"""
    missing_fields: list[str] = []
    missing_details_cn: list[str] = []

    start_dt = _parse_date(start_date)
    end_dt = _parse_date(end_date)
    if start_dt is None:
        missing_fields.append("start_date")
        missing_details_cn.append("缺少有效的季度开始日期")
    if end_dt is None:
        missing_fields.append("end_date")
        missing_details_cn.append("缺少有效的季度结束日期")
    if start_dt is not None and end_dt is not None and end_dt < start_dt:
        missing_fields.append("date_range")
        missing_details_cn.append("结束日期不得早于开始日期")

    q_label = _s(quarter) or (_infer_quarter_label(end_dt) if end_dt else "未知季度")

    if decision is not None and decision not in VALID_DECISIONS:
        missing_fields.append("decision")
        missing_details_cn.append("计划决策必须为「维持原计划」或「调整」")

    if not isinstance(nav_series_by_code, dict) or not nav_series_by_code:
        missing_fields.append("nav_series_by_code")
        missing_details_cn.append("缺少各标的净值序列")
    nav_map = nav_series_by_code if isinstance(nav_series_by_code, dict) else {}

    norm_cfs = _normalize_cashflows(cashflows, start_dt, end_dt, missing_fields, missing_details_cn)
    norm_trades = _normalize_trades(actual_trades, start_dt, end_dt, missing_fields, missing_details_cn)

    orig_w = _validate_weights(original_plan_weights, "original_plan_weights", missing_fields, missing_details_cn)
    broad_w = _validate_weights(broad_index_weights, "broad_index_weights", missing_fields, missing_details_cn)

    norm_open_holdings: list[dict[str, Any]] | None = None
    open_val = _finite_float(opening_value_rmb)
    open_cash = _finite_float(opening_cash_rmb) or 0.0
    if actual_opening_holdings is not None:
        if not isinstance(actual_opening_holdings, list):
            missing_fields.append("actual_opening_holdings")
            missing_details_cn.append("期初持仓明细格式无效")
        else:
            norm_open_holdings = []
            for idx, item in enumerate(actual_opening_holdings):
                if not isinstance(item, dict):
                    missing_fields.append(f"actual_opening_holdings[{idx}]")
                    continue
                c = _s(item.get("code"))
                sh = _finite_float(item.get("shares"))
                vr = _finite_float(item.get("value_rmb"))
                if not c:
                    missing_fields.append(f"actual_opening_holdings[{idx}].code")
                    missing_details_cn.append(f"第 {idx + 1} 条期初持仓缺少基金代码")
                if (sh is None or sh < 0) and (vr is None or vr < 0):
                    missing_fields.append(f"actual_opening_holdings[{idx}].value_or_shares")
                    missing_details_cn.append(f"第 {idx + 1} 条期初持仓缺少份额或人民币金额")
                if c and ((sh is not None and sh >= 0) or (vr is not None and vr >= 0)):
                    norm_open_holdings.append({"code": c, "shares": sh, "value_rmb": vr})

    if open_val is None and norm_open_holdings is None:
        missing_fields.append("opening_value_rmb")
        missing_details_cn.append("缺少期初总市值或期初持仓明细")
    elif open_val is not None and open_val < 0:
        missing_fields.append("opening_value_rmb")
        missing_details_cn.append("期初总市值不可为负数")

    # 若传了期初持仓但未单独传 opening_value_rmb，则在校验完起初净值后按期初持仓人民币市值汇总
    derived_open_val = open_val
    if derived_open_val is None and norm_open_holdings is not None and start_dt is not None:
        acc_open = open_cash
        ok_open = True
        for h in norm_open_holdings:
            if h.get("value_rmb") is not None:
                acc_open += float(h["value_rmb"])
            else:
                px, miss = _unit_rmb_price(
                    h["code"],
                    start_dt,
                    nav_series_by_code=nav_map,
                    currency_by_code=currency_by_code,
                    fx_series_by_pair=fx_series_by_pair,
                    max_staleness_days=max_nav_staleness_days,
                    min_date=start_dt,
                )
                if px is None:
                    if miss:
                        missing_fields.append(miss)
                        missing_details_cn.append(f"缺少 {h['code']} 期初估值净值或汇率")
                    ok_open = False
                else:
                    acc_open += float(h["shares"]) * px
        if ok_open:
            derived_open_val = _r2(acc_open)

    actual_w: dict[str, float] | None = None
    has_untraded_deposit = any(
        cf["amount_rmb"] > 0 and not any(t["date"] == cf["date"] and t["action"] in ("buy", "switch") for t in norm_trades)
        for cf in norm_cfs
    )
    need_actual_w = ((derived_open_val or 0.0) > 0 and norm_open_holdings is None) or has_untraded_deposit
    if actual_weights is not None or need_actual_w:
        actual_w = _validate_weights(actual_weights, "actual_weights", missing_fields, missing_details_cn)

    if derived_open_val is not None and derived_open_val == 0 and not norm_cfs:
        missing_fields.append("cashflows")
        missing_details_cn.append("期初金额为 0 且无外部出入金流水，无法生成季度归因")

    if missing_fields:
        return _incomplete_result(
            quarter=q_label,
            start_dt=start_dt,
            end_dt=end_dt,
            raw_start=start_date,
            raw_end=end_date,
            missing_fields=missing_fields,
            missing_details_cn=missing_details_cn,
        )

    assert start_dt is not None and end_dt is not None and derived_open_val is not None
    assert orig_w is not None and broad_w is not None

    norm_divs: list[dict[str, Any]] = []
    for ev in dividend_events or []:
        dt = _parse_date(ev.get("date"))
        amt = _finite_float(ev.get("amount_rmb"))
        if dt is not None and start_dt <= dt <= end_dt and amt is not None and amt > 0:
            norm_divs.append({"date": dt, "arm": _s(ev.get("arm")) or "all", "code": _s(ev.get("code")), "amount_rmb": amt})

    norm_fees: list[dict[str, Any]] = []
    for fe in fee_events or []:
        dt = _parse_date(fe.get("date"))
        amt = _finite_float(fe.get("amount_rmb"))
        if dt is not None and start_dt <= dt <= end_dt and amt is not None and amt > 0:
            norm_fees.append({"date": dt, "arm": _s(fe.get("arm")) or "actual_account", "amount_rmb": amt})

    date_pool: set[date] = {start_dt, end_dt}
    for cf in norm_cfs:
        date_pool.add(cf["date"])
    for tr in norm_trades:
        date_pool.add(tr["date"])
    for dv in norm_divs:
        date_pool.add(dv["date"])
    for fe in norm_fees:
        date_pool.add(fe["date"])
    if valuation_dates is not None:
        for vd in valuation_dates:
            p = _parse_date(vd)
            if p is not None and start_dt <= p <= end_dt:
                date_pool.add(p)
    else:
        for series in nav_map.values():
            if isinstance(series, dict):
                for raw_d in series:
                    p = _parse_date(raw_d)
                    if p is not None and start_dt <= p <= end_dt:
                        date_pool.add(p)
    sorted_dates = sorted(date_pool)

    tc_map = time_cost_minutes_by_arm or {}
    actual_trade_minutes = sum(t["time_cost_minutes"] for t in norm_trades)
    actual_minutes = _finite_float(tc_map.get("actual_account"))
    if actual_minutes is None:
        actual_minutes = actual_trade_minutes
    orig_minutes = _finite_float(tc_map.get("original_plan"))
    broad_minutes = _finite_float(tc_map.get("fixed_broad_index"))

    gaps_list: list[str] = []
    if tc_map.get("actual_account") is None and actual_trade_minutes == 0:
        gaps_list.append("未记录实际账户操作耗时（按 0 分钟展示）")
    if not dividend_events and not dividends_per_share_by_code:
        gaps_list.append("未单独录入现金分红明细（若净值已为含分红复权口径则无需另计）")

    buy_rates = {str(k): float(v) for k, v in (buy_fee_rate_by_code or {}).items()}
    sell_rates = {str(k): float(v) for k, v in (sell_fee_rate_by_code or {}).items()}
    ann_map = annual_fee_rate_by_arm or {}
    dps_map = dividends_per_share_by_code or {}

    arm_specs = [
        (
            "actual_account",
            norm_open_holdings,
            open_cash if norm_open_holdings is not None else 0.0,
            actual_w,
            norm_trades,
            actual_buy_fee_rate,
            actual_sell_fee_rate,
            actual_minutes,
        ),
        (
            "original_plan",
            None,
            0.0,
            orig_w,
            [],
            original_buy_fee_rate,
            original_sell_fee_rate,
            orig_minutes if orig_minutes is not None else 0.0,
        ),
        (
            "fixed_broad_index",
            None,
            0.0,
            broad_w,
            [],
            broad_buy_fee_rate,
            broad_sell_fee_rate,
            broad_minutes if broad_minutes is not None else 0.0,
        ),
    ]

    arms: dict[str, dict[str, Any]] = {}
    for a_key, a_open_h, a_open_cash, a_w, a_trades, d_b_fr, d_s_fr, a_mins in arm_specs:
        arm_divs = [d for d in norm_divs if d["arm"] in ("all", a_key)]
        arm_fees = [f for f in norm_fees if f["arm"] in ("all", a_key)]
        arm_res = _simulate_arm(
            arm_key=a_key,
            start_dt=start_dt,
            end_dt=end_dt,
            valuation_dates=sorted_dates,
            opening_value_rmb=derived_open_val,
            opening_holdings=a_open_h,
            opening_cash_rmb=a_open_cash,
            weights=a_w,
            cashflows=norm_cfs,
            trades=a_trades,
            nav_series_by_code=nav_map,
            currency_by_code=currency_by_code,
            fx_series_by_pair=fx_series_by_pair,
            buy_fee_rate_by_code=buy_rates,
            sell_fee_rate_by_code=sell_rates,
            default_buy_fee_rate=float(d_b_fr),
            default_sell_fee_rate=float(d_s_fr),
            annual_fee_rate_by_code={str(k): float(v) for k, v in (ann_map.get(a_key) or {}).items()},
            dividends_per_share_by_code=dps_map,
            dividend_events=arm_divs,
            fee_events=arm_fees,
            reinvest_dividends=reinvest_dividends,
            max_nav_staleness_days=max_nav_staleness_days,
            time_cost_minutes=a_mins,
            missing_fields=missing_fields,
            missing_details_cn=missing_details_cn,
        )
        if arm_res is not None:
            arms[a_key] = arm_res

    if missing_fields or len(arms) != 3:
        return _incomplete_result(
            quarter=q_label,
            start_dt=start_dt,
            end_dt=end_dt,
            raw_start=start_date,
            raw_end=end_date,
            missing_fields=missing_fields,
            missing_details_cn=missing_details_cn,
        )

    best_ret = max(arms[k]["return_pct"] for k in ARM_KEYS)
    orig_end = arms["original_plan"]["ending_value_rmb"]
    broad_end = arms["fixed_broad_index"]["ending_value_rmb"]
    for k in ARM_KEYS:
        arm = arms[k]
        arm["missed_upside_pct"] = round(max(0.0, best_ret - arm["return_pct"]), 2)
        arm["excess_vs_original_rmb"] = _r2(arm["ending_value_rmb"] - orig_end)
        arm["excess_vs_broad_rmb"] = _r2(arm["ending_value_rmb"] - broad_end)

    keep_log = _build_keep_plan_log(
        end_dt=end_dt,
        arms=arms,
        decision=decision,
        decision_reason_cn=decision_reason_cn,
        gaps_list=gaps_list,
    )

    result: dict[str, Any] = {
        "status": "ok",
        "quarter": q_label,
        "start_date": start_dt.isoformat(),
        "end_date": end_dt.isoformat(),
        "opening_value_rmb": _r2(derived_open_val),
        "cashflow_count": len(norm_cfs),
        "net_invested_rmb": arms["actual_account"]["net_invested_rmb"],
        "arms": arms,
        "keep_original_plan_log": keep_log,
        "missing_fields": [],
        "missing_details_cn": [],
    }
    result["rendered_text_cn"] = render_quarterly_attribution_text(result)
    return result


def _incomplete_result(
    *,
    quarter: str,
    start_dt: date | None,
    end_dt: date | None,
    raw_start: Any,
    raw_end: Any,
    missing_fields: list[str],
    missing_details_cn: list[str],
) -> dict[str, Any]:
    dedup_fields: list[str] = []
    seen_f: set[str] = set()
    for f in missing_fields:
        if f not in seen_f:
            seen_f.add(f)
            dedup_fields.append(f)
    dedup_details: list[str] = []
    seen_d: set[str] = set()
    for d in missing_details_cn:
        if d not in seen_d:
            seen_d.add(d)
            dedup_details.append(d)
    result: dict[str, Any] = {
        "status": "incomplete_inputs",
        "quarter": quarter,
        "start_date": start_dt.isoformat() if start_dt else _s(raw_start),
        "end_date": end_dt.isoformat() if end_dt else _s(raw_end),
        "opening_value_rmb": None,
        "cashflow_count": 0,
        "net_invested_rmb": None,
        "arms": {},
        "keep_original_plan_log": None,
        "missing_fields": dedup_fields,
        "missing_details_cn": dedup_details,
    }
    result["rendered_text_cn"] = render_quarterly_attribution_text(result)
    return result


def render_quarterly_attribution_text(result: dict[str, Any]) -> str:
    """将季度三路归因结果格式化为纯大白话中文播报，确保零黑话、零英文缩写与零内部代号。"""
    q = _s(result.get("quarter")) or "本季度"
    sd = _s(result.get("start_date")) or "未知开始日"
    ed = _s(result.get("end_date")) or "未知结束日"
    if result.get("status") != "ok":
        details = result.get("missing_details_cn") or result.get("missing_fields") or ["关键流水或净值缺失"]
        detail_str = "；".join(str(x) for x in details[:6])
        return "\n".join([
            f"季度三路净收益对照（{q}，{sd} 至 {ed}）：输入不完整，暂不生成归因数字。",
            f"缺少项：{detail_str}。",
            "边界说明：缺少现金流日期、金额、净值或汇率时，不自动补数或编造结果。",
        ])

    arms = result["arms"]
    lines = [
        f"季度三路净收益对照（{q}，{sd} 至 {ed}，同一现金流日期与人民币金额，扣费含分红与汇率）："
    ]
    for k in ARM_KEYS:
        arm = arms[k]
        lines.append(
            f"- {arm['label_cn']}：净投入 {arm['net_invested_rmb']:,.2f} 元，"
            f"期末 {arm['ending_value_rmb']:,.2f} 元，"
            f"净盈亏 {arm['net_pnl_rmb']:+,.2f} 元（{arm['return_pct']:+.2f}%），"
            f"最大回撤 {arm['max_drawdown_pct']:.2f}%，"
            f"少赚幅度 {arm['missed_upside_pct']:.2f}%，"
            f"操作耗时 {arm['time_cost_minutes']:.1f} 分钟；"
            f"比原定计划 {arm['excess_vs_original_rmb']:+,.2f} 元，"
            f"比固定宽基对照 {arm['excess_vs_broad_rmb']:+,.2f} 元。"
        )
    keep_log = result["keep_original_plan_log"]
    lines.append(keep_log["one_line_cn"])
    return "\n".join(lines)
