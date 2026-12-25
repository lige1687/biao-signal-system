"""Active-fund exit, fee-drain, and concentration audit infrastructure.

Computes exact portfolio weights from implied_shares * latest_nav (avoiding NAV double-scaling),
merges A/C shares by fund family for risk concentration while auditing C-class fee drag, dust lots,
look-through disclosed top-10 concentration, and redemption-fee lockup readiness.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from lei_signal.api.config import sqlite_path

INDEX_HINTS = (
    "指数", "ETF", "联接", "沪深300", "中证500", "中证1000", "中证A500",
    "标普500", "标普", "纳斯达克", "纳指", "恒生", "创业板", "科创", "红利",
)
BOND_MIXED_HINTS = ("债", "稳健", "纯债", "短债", "货币", "增益", "双债")
SEMI_HARDWARE_KEYWORDS = (
    "台积电", "英伟达", "NVIDIA", "TSMC", "三星", "SAMSUNG", "海力士", "HYNIX",
    "美光", "MICRON", "英特尔", "INTEL", "博通", "BROADCOM", "超威", "AMD",
    "阿斯麦", "ASML", "应用材料", "泛林", "科磊", "中际旭创", "新易盛", "天孚通信",
    "长鑫", "西部数据", "希捷", "SEAGATE", "WDC", "COHERENT", "ASMPT", "三环",
    "寒武纪", "中芯国际", "北方华创", "海光信息", "兆易创新", "澜起科技", "胜宏科技",
)

DUST_LIMIT_YUAN = 500.0
DEFAULT_SINGLE_FAMILY_CAP_PCT: float | None = None


def base_fund_family(name: str) -> str:
    """Normalize A/C share suffix and QDII tags to group the same fund family."""
    text = re.sub(r"\(QDII[^)]*\)", "", name or "", flags=re.IGNORECASE)
    text = re.sub(r"（QDII[^）]*）", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[\s\-]*[AC]\s*$", "", text).strip()
    return text


def detect_share_class(name: str) -> str:
    text = (name or "").strip()
    if re.search(r"C\s*$", text):
        return "C"
    if re.search(r"A\s*$", text):
        return "A"
    return "OTHER"


def is_index_fund(name: str, group_name: str = "") -> bool:
    combined = f"{group_name} {name}".upper()
    return any(hint.upper() in combined for hint in INDEX_HINTS)


def is_bond_or_cash(name: str, group_name: str = "") -> bool:
    combined = f"{group_name} {name}"
    return any(hint in combined for hint in BOND_MIXED_HINTS)


def is_semi_hardware_stock(stock_name: str, stock_code: str = "") -> bool:
    text = f"{stock_name} {stock_code}".upper()
    return any(k.upper() in text for k in SEMI_HARDWARE_KEYWORDS)


def redemption_fee_tier_hint(held_days: int | None, share_class: str) -> dict[str, Any]:
    """Provide conservative public-fund holding-period redemption tier guidance."""
    if held_days is None:
        return {
            "status": "待补买入日期",
            "zero_fee_ready": None,
            "note": "缺少每笔买入日期，须以支付宝/基金E账户实际赎回费率预览页为准",
        }
    if held_days < 7:
        return {
            "status": "高额惩罚期（未满7天）",
            "zero_fee_ready": False,
            "note": "未满7天通常收取1.5%惩罚性赎回费，严禁此时卖出",
        }
    if share_class == "C":
        ready = held_days >= 30
        return {
            "status": "C类通常已免赎回费（满30天）" if ready else "C类短期赎回费期（7-29天）",
            "zero_fee_ready": ready,
            "note": "满30天通常免赎回费，但仍需以实际基金招募说明书和平台确认页为准",
        }
    if held_days >= 365:
        return {
            "status": "A类长持低费/免赎回费期（满1年）",
            "zero_fee_ready": True,
            "note": "满1年多数A类赎回费降至极低或0，仍须核对具体基金条款（部分QDII为满2年免）",
        }
    return {
        "status": f"A类持有 {held_days} 天（未满1年）",
        "zero_fee_ready": False,
        "note": "通常仍有0.25%-0.5%赎回费，建议对照换基回本天数决定是否等满期",
    }


def build_active_exit_audit(
    db_path: Path | None = None,
    *,
    lot_purchase_dates: dict[str, str] | None = None,
    today: date | None = None,
    single_family_cap_pct: float | None = DEFAULT_SINGLE_FAMILY_CAP_PCT,
    dust_limit_yuan: float = DUST_LIMIT_YUAN,
) -> dict[str, Any]:
    """Generate a factual active-fund exit, fee-drain, and concentration audit from lab.db."""
    path = Path(db_path) if db_path else Path(sqlite_path())
    if not path.is_file():
        return {"ok": False, "error": f"未找到持仓数据库：{path}"}

    as_of_today = today or date.today()
    lot_dates = lot_purchase_dates or {}

    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        holding_cols = {row["name"] for row in con.execute("PRAGMA table_info(portfolio_holdings)")}
        as_of_expr = "COALESCE(h.as_of, '')" if "as_of" in holding_cols else "''"
        nav_cols = {row["name"] for row in con.execute("PRAGMA table_info(portfolio_holdings_nav)")}
        shares_expr = "n.implied_shares" if "implied_shares" in nav_cols else "NULL"
        latest_dt_expr = "n.latest_nav_date" if "latest_nav_date" in nav_cols else "NULL"
        rows = con.execute(
            f"""
            SELECT h.holding_id, COALESCE(g.name, '') AS group_name,
                   COALESCE(h.code, '') AS code, h.name, h.market_value, h.return_pct,
                   {as_of_expr} AS as_of,
                   n.latest_nav, n.snapshot_nav, n.cost_value,
                   {shares_expr} AS implied_shares,
                   {latest_dt_expr} AS latest_nav_date
            FROM portfolio_holdings h
            LEFT JOIN portfolio_groups g ON h.group_key = g.group_key
            LEFT JOIN portfolio_holdings_nav n ON h.holding_id = n.holding_id
            """
        ).fetchall()

        top10_rows = con.execute(
            """
            SELECT t.holding_id, t.report_quarter, t.stock_code, t.stock_name, t.weight_pct
            FROM portfolio_fund_top10 t
            INNER JOIN (
                SELECT holding_id, MAX(report_quarter) AS max_q
                FROM portfolio_fund_top10
                GROUP BY holding_id
            ) m ON t.holding_id = m.holding_id AND t.report_quarter IS m.max_q
            """
        ).fetchall()
    finally:
        con.close()

    top10_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for tr in top10_rows:
        top10_by_id[str(tr["holding_id"])].append(
            {
                "report_quarter": str(tr["report_quarter"] or ""),
                "stock_code": str(tr["stock_code"] or ""),
                "stock_name": str(tr["stock_name"] or ""),
                "weight_pct": float(tr["weight_pct"] or 0.0),
            }
        )

    holdings: list[dict[str, Any]] = []
    total_mv = 0.0
    total_cost = 0.0
    snapshot_dates: set[str] = set()
    latest_nav_dates: set[str] = set()

    for r in rows:
        mv = float(r["market_value"] or 0.0)
        shares = r["implied_shares"]
        ln, sn = r["latest_nav"], r["snapshot_nav"]
        if shares is not None and float(shares) > 0 and ln is not None and float(ln) > 0:
            cur_val = float(shares) * float(ln)
        elif ln and sn and float(sn) > 0 and mv > 0:
            cur_val = mv * (float(ln) / float(sn))
        else:
            cur_val = mv
        raw_cost = r["cost_value"]
        if raw_cost is not None and float(raw_cost) > 0:
            cost_val = float(raw_cost)
            ret_pct = (cur_val / cost_val - 1.0) * 100.0
        else:
            ret_pct = float(r["return_pct"]) if r["return_pct"] is not None else None
            cost_val = (
                cur_val / (1.0 + ret_pct / 100.0)
                if ret_pct is not None and (1.0 + ret_pct / 100.0) > 0
                else cur_val
            )
        code = str(r["code"] or "").strip()
        name = str(r["name"] or "").strip()
        group_name = str(r["group_name"] or "").strip()
        share_cls = detect_share_class(name)
        idx_flag = is_index_fund(name, group_name)
        bond_flag = is_bond_or_cash(name, group_name)
        kind = "债混或现金" if bond_flag else ("指数基金" if idx_flag else "主动基金")
        if r["as_of"]:
            snapshot_dates.add(str(r["as_of"]))
        if r["latest_nav_date"]:
            latest_nav_dates.add(str(r["latest_nav_date"]))

        buy_str = lot_dates.get(code) or lot_dates.get(str(r["holding_id"]))
        held_days: int | None = None
        if buy_str:
            try:
                held_days = (as_of_today - date.fromisoformat(buy_str)).days
            except ValueError:
                held_days = None

        total_mv += max(cur_val, 0.0)
        total_cost += max(cost_val, 0.0)
        holdings.append(
            {
                "holding_id": str(r["holding_id"]),
                "code": code,
                "name": name,
                "family": base_fund_family(name),
                "group_name": group_name,
                "share_class": share_cls,
                "kind": kind,
                "cur_val": round(cur_val, 2),
                "cost_val": round(cost_val, 2),
                "return_pct": round(ret_pct, 2) if ret_pct is not None else None,
                "as_of": str(r["as_of"] or ""),
                "latest_nav_date": str(r["latest_nav_date"] or ""),
                "held_days": held_days,
                "redemption_tier": redemption_fee_tier_hint(held_days, share_cls),
            }
        )

    for h in holdings:
        h["weight_pct"] = round(h["cur_val"] / total_mv * 100.0, 2) if total_mv > 0 else 0.0

    # Family-level merge (combining A and C of the same fund for true concentration risk)
    families: dict[str, dict[str, Any]] = {}
    for h in holdings:
        fam = families.setdefault(
            h["family"],
            {
                "family": h["family"],
                "kind": h["kind"],
                "cur_val": 0.0,
                "cost_val": 0.0,
                "share_classes": [],
                "codes": [],
                "items": [],
            },
        )
        fam["cur_val"] += h["cur_val"]
        fam["cost_val"] += h["cost_val"]
        if h["share_class"] not in fam["share_classes"]:
            fam["share_classes"].append(h["share_class"])
        if h["code"]:
            fam["codes"].append(h["code"])
        fam["items"].append(h)

    family_list: list[dict[str, Any]] = []
    for fam in families.values():
        wt = round(fam["cur_val"] / total_mv * 100.0, 2) if total_mv > 0 else 0.0
        pnl = round((fam["cur_val"] / fam["cost_val"] - 1.0) * 100.0, 2) if fam["cost_val"] > 0 else None
        family_list.append(
            {
                "family": fam["family"],
                "kind": fam["kind"],
                "codes": fam["codes"],
                "share_classes": fam["share_classes"],
                "cur_val": round(fam["cur_val"], 2),
                "weight_pct": wt,
                "return_pct": pnl,
                "over_cap": (wt > single_family_cap_pct) if single_family_cap_pct is not None else None,
                "mixed_ac": ("A" in fam["share_classes"] and "C" in fam["share_classes"]),
            }
        )
    family_list.sort(key=lambda x: x["cur_val"], reverse=True)

    # Disclosed top-10 stock & semi/hardware look-through
    stock_exposure: dict[str, dict[str, Any]] = {}
    disclosed_mv = 0.0
    semi_hw_mv = 0.0
    for h in holdings:
        for st in top10_by_id.get(h["holding_id"], []):
            val = h["cur_val"] * (st["weight_pct"] / 100.0)
            disclosed_mv += val
            key = st["stock_name"] or st["stock_code"]
            rec = stock_exposure.setdefault(
                key,
                {
                    "stock_name": st["stock_name"],
                    "stock_code": st["stock_code"],
                    "exposure_val": 0.0,
                    "fund_count": 0,
                    "is_semi_hardware": is_semi_hardware_stock(st["stock_name"], st["stock_code"]),
                },
            )
            rec["exposure_val"] += val
            rec["fund_count"] += 1
            if rec["is_semi_hardware"]:
                semi_hw_mv += val

    top_stocks = sorted(stock_exposure.values(), key=lambda x: x["exposure_val"], reverse=True)[:15]
    for s in top_stocks:
        s["exposure_val"] = round(s["exposure_val"], 2)
        s["portfolio_pct"] = round(s["exposure_val"] / total_mv * 100.0, 2) if total_mv > 0 else 0.0

    # Categorize 4-step disposition buckets
    active_mv = sum(h["cur_val"] for h in holdings if h["kind"] == "主动基金")
    c_class_mv = sum(h["cur_val"] for h in holdings if h["share_class"] == "C")
    dust_lots = [h for h in holdings if h["cur_val"] < dust_limit_yuan]
    off_charter_bond = [h for h in holdings if h["kind"] == "债混或现金"]
    c_class_active = [h for h in holdings if h["kind"] == "主动基金" and h["share_class"] == "C" and h["cur_val"] >= dust_limit_yuan]
    over_cap_families = [f for f in family_list if f["over_cap"] is True and f["kind"] == "主动基金"]
    missing_buy_dates = sum(1 for h in holdings if h["held_days"] is None)

    return {
        "ok": True,
        "snapshot_dates": sorted(snapshot_dates),
        "latest_nav_dates": sorted(latest_nav_dates),
        "summary": {
            "holding_count": len(holdings),
            "total_mv_yuan": round(total_mv, 2),
            "total_cost_yuan": round(total_cost, 2),
            "total_return_pct": round((total_mv / total_cost - 1.0) * 100.0, 2) if total_cost > 0 else None,
            "active_fund_pct": round(active_mv / total_mv * 100.0, 2) if total_mv > 0 else 0.0,
            "c_class_pct": round(c_class_mv / total_mv * 100.0, 2) if total_mv > 0 else 0.0,
            "disclosed_top10_coverage_pct": round(disclosed_mv / total_mv * 100.0, 2) if total_mv > 0 else 0.0,
            "disclosed_semi_hardware_pct": round(semi_hw_mv / total_mv * 100.0, 2) if total_mv > 0 else 0.0,
            "missing_purchase_date_count": missing_buy_dates,
        },
        "disposition_plan": {
            "hard_precondition": "赎回海外主动基金前，必须先核实替代美股指数渠道有可用申购额度且场内溢价不超过2%，避免卖后被迫空仓踏空。",
            "step1_cleanup_dust_and_off_charter": {
                "dust_count": len(dust_lots),
                "bond_mixed_count": len(off_charter_bond),
                "items": [
                    {"code": h["code"], "name": h["name"], "cur_val": h["cur_val"], "kind": h["kind"]}
                    for h in sorted(dust_lots + [b for b in off_charter_bond if b not in dust_lots], key=lambda x: x["cur_val"])
                ],
            },
            "step2_beta_neutral_c_class_fee_drop": {
                "count": len(c_class_active),
                "total_mv_yuan": round(sum(h["cur_val"] for h in c_class_active), 2),
                "policy_note_cn": "注意：按证监会费率新规，C类基金通常持有满一年不再收取销售服务费，切勿将已持有满一年的C类机械换成A类，以免多付赎回与申购费。",
                "items": [
                    {
                        "code": h["code"],
                        "name": h["name"],
                        "cur_val": h["cur_val"],
                        "weight_pct": h["weight_pct"],
                        "redemption_tier": h["redemption_tier"],
                    }
                    for h in sorted(c_class_active, key=lambda x: x["cur_val"], reverse=True)
                ],
            },
            "step3_staggered_deconcentration": {
                "single_family_cap_pct": single_family_cap_pct,
                "cap_configured": single_family_cap_pct is not None,
                "over_cap_families": over_cap_families,
                "recommended_pace": (
                    "按4至6个双周分批将单基金家族降至本人确认上限以内，不等回本、不做均线割肉"
                    if single_family_cap_pct is not None
                    else "尚未设定本人确认的单基金家族上限，当前仅展示各基金家族真实集中度，不自动判超限"
                ),
            },
            "step4_kept_active_mandate_guardrails": [
                "连续两季季报出现明显风格漂移或伪全球持仓时触发复核",
                "连续两年扣费后明显跑输同类基准或核心团队变动时触发复核",
                "禁止仅因短期价格跌破均线就对场外主动基金机械清仓",
            ],
        },
        "families": family_list,
        "top_disclosed_stocks": top_stocks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="存量主动基金退出、降费与集中度体检")
    parser.add_argument("--db", default="", help="可选：自定义 SQLite 持仓库路径")
    parser.add_argument("--cap", type=float, default=None, help="可选：本人确认的单基金家族权重上限百分比（默认不设上限，仅展示实际集中度）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    args = parser.parse_args(argv)
    res = build_active_exit_audit(
        db_path=Path(args.db) if args.db else None,
        single_family_cap_pct=args.cap,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if not res.get("ok"):
        print(res.get("error", "体检失败"))
        return 1
    s = res["summary"]
    print(
        f"快照日期={','.join(res['snapshot_dates'])}｜最新净值日={','.join(res['latest_nav_dates'][-2:])}\n"
        f"总市值={s['total_mv_yuan']:.2f}元（估算盈亏 {s['total_return_pct']}%）｜"
        f"主动基金占比={s['active_fund_pct']}%｜C类占比={s['c_class_pct']}%｜"
        f"已披露重仓覆盖={s['disclosed_top10_coverage_pct']}%｜半导体硬件穿透={s['disclosed_semi_hardware_pct']}%"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
