"""节后美股换仓一单联查模块（严格只读串联三模块）。"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import json
import math
from pathlib import Path
import sys
from typing import Any, Callable
from zoneinfo import ZoneInfo

from lei_signal.copilot.overseas_execution_radar import _describe_batch_split, build_overseas_execution_radar
from lei_signal.portfolio.active_exit_audit import DUST_LIMIT_YUAN, build_active_exit_audit
from lei_signal.portfolio.feeder_penetration import GOLD_DEVIATION_LABEL, MARKET_KEYS, analyze_portfolio_penetration

_CN = ZoneInfo("Asia/Shanghai")
DEFAULT_SLOW_DAYS_THRESHOLD = 10
PRE_ORDER_NOTICE_CN = "下单前须核对支付宝确认页实时额度与平台实际赎回费率（含当日申购状态、折扣费率及盘中临时调额公告）。"
NO_MANUAL_WEIGHT_CN = "仅按承接效率、费率与分散度排通道顺序，不代编目标仓位比例。"
_SUBS = (
    ("(QDII-FOF)", "（跨境基金中基金）"), ("（QDII-FOF）", "（跨境基金中基金）"),
    ("(QDII-LOF)", "（跨境上市开放式基金）"), ("（QDII-LOF）", "（跨境上市开放式基金）"),
    ("(QDII)", "（跨境投资）"), ("（QDII）", "（跨境投资）"),
    ("ETF发起联接", "场内指数发起联接"), ("ETF联接", "场内指数联接"), ("ETF", "场内指数基金"),
)


def _r2(v: float) -> float:
    return round(float(v), 2)


def _plain(s: Any) -> str:
    t = str(s or "")
    for a, b in _SUBS:
        t = t.replace(a, b)
    return t


def _cap(pick: dict[str, Any] | None) -> float:
    if not pick or pick.get("cap_below_minimum"):
        return 0.0
    v = pick.get("daily_cap_yuan")
    return float(v) if type(v) in (int, float) and math.isfinite(v) and float(v) > 0 else 0.0


def _prem_brief(it: dict[str, Any] | None, track: str | None = None, lbl: str | None = None) -> dict[str, Any] | None:
    if not it:
        return None
    out = {"code": it.get("code"), "name": it.get("name"), "plain_name": _plain(it.get("name")), "premium_pct": _r2(float(it["premium_pct"])), "tier_label_cn": it.get("tier_label_cn")}
    if track is not None:
        out.update(track=track, track_label_cn=lbl)
    return out


def _extract_channel(key: str, data: dict[str, Any], is_hol: bool) -> dict[str, Any]:
    ep = data.get("execution_plan") or {}
    rec, pre = ep.get("recommended_pair"), ep.get("post_holiday_preselection") or {}
    buy = bool(ep.get("today_executable")) and not is_hol and bool(rec)
    src = rec if buy else (pre if pre.get("primary") is not None else (rec or {}))
    p, b = src.get("primary"), src.get("backup")
    pc, bc, unlim = _cap(p), _cap(b), bool(buy and src.get("pair_unlimited"))
    mode = "today_open" if buy else ("post_holiday_reference" if is_hol else "suspended_reference")
    mlbl = "按今日实测开放上限" if buy else (("节后恢复参考测算、非今日可买" + ("（销售页可能延迟）" if ep.get("today_executable") else "")) if is_hol else "恢复开放参考测算、非今日可买")
    return {"track": key, "label_cn": str(data.get("label_cn") or key), "capacity_mode": mode, "mode_label_cn": mlbl, "is_today_buyable": buy, "primary": p, "backup": b, "p_cap": pc, "b_cap": bc, "pair_unlimited": unlim, "pair_daily_capacity_yuan": None if unlim else (_r2(pc + bc) if pc + bc > 0 else None)}


def _schedule_one(amt: float, ch: dict[str, Any], is_hol: bool, thr: int) -> dict[str, Any]:
    lbl, buy, cap = ch["label_cn"], ch["is_today_buyable"], ch["pair_daily_capacity_yuan"]
    if amt <= 0:
        days, plan = 0, "待换金额为 0 元。"
    elif buy and ch["pair_unlimited"]:
        days, plan = 1, f"今日含不限额基金，{amt:,.2f} 元可 1 日承接。"
    elif ch["primary"] is not None and cap and cap > 0:
        days, plan = _describe_batch_split(amt, ch["primary"], ch["backup"], float(ch["p_cap"]), float(ch["b_cap"]), is_hypothetical=not buy, is_holiday_pause=is_hol)
        plan = plan if buy else f"{plan}（{ch['mode_label_cn']}）"
    else:
        days, plan = None, f"暂缺{lbl}单日限额，重查实测后重算。"
    slow = bool(days is not None and days > thr)
    return {
        **{k: ch[k] for k in ("track", "label_cn", "capacity_mode", "mode_label_cn", "is_today_buyable", "pair_unlimited", "pair_daily_capacity_yuan")},
        "days_needed": days, "batches_needed": days, "is_slow_channel": slow,
        "slow_warning_cn": f"慢通道提醒：换入{lbl}需 {days} 天（超 {thr} 天）" if slow else None, "batch_plan_cn": plan,
    }


def _build_execution_status(radar: dict[str, Any]) -> dict[str, Any]:
    reg, tracks = radar["market_regime"], radar["tracks"]
    is_hol = bool(reg.get("is_holiday_pause"))
    can_otc = (not is_hol) and any(bool((t.get("execution_plan") or {}).get("today_executable")) for t in tracks.values())
    all_p, by_t, cnt = [], {}, [0, 0, 0]
    for k, td in tracks.items():
        pr = td.get("exchange_premium") or {}
        val = [r for r in (pr.get("items") or []) if type(r.get("premium_pct")) in (int, float) and math.isfinite(r["premium_pct"])]
        c, w, h = int(pr.get("considerable_count") or 0), int(pr.get("caution_count") or 0), int(pr.get("high_risk_count") or 0)
        cnt, lbl = [cnt[0] + c, cnt[1] + w, cnt[2] + h], str(td.get("label_cn") or k)
        all_p.extend(_prem_brief(r, k, lbl) for r in val)
        by_t[k] = {"label_cn": lbl, "summary_cn": pr.get("summary_cn"), "considerable_count": c, "caution_count": w, "high_risk_count": h}
    lo = min(all_p, key=lambda r: float(r["premium_pct"])) if all_p else None
    hi = max(all_p, key=lambda r: float(r["premium_pct"])) if all_p else None
    if all_p and cnt[2] == len(all_p) and lo and hi:
        chase = f"场内全部 {len(all_p)} 只溢价超 3%（最低 {lo['plain_name']} {lo['premium_pct']:+.2f}%，最高 {hi['plain_name']} {hi['premium_pct']:+.2f}%），全线禁追高。"
    elif lo and hi:
        chase = f"场内最低 {lo['plain_name']} {lo['premium_pct']:+.2f}%，最高 {hi['plain_name']} {hi['premium_pct']:+.2f}%；{'仅 ≤2% 可考虑' if cnt[0] else '无 ≤2% 标的'}，超 3% 禁追高。"
    else:
        chase = "场内溢价暂缺，买前核对盘中净值，超 3% 禁追高。"
    nxt = str(reg.get("next_us_trading_day_cn") or "")
    if is_hol:
        verdict = f"今日不可立即同敞口换仓（{reg.get('label_cn')}），须于节后首个美股交易日 {nxt} 10:00 至 14:30 重查。"
    elif can_otc:
        verdict = f"今日正常交易日，{'、'.join(str(t['label_cn']) for t in tracks.values() if (t.get('execution_plan') or {}).get('today_executable'))}场外开放，可于 15:00 前分批滚换。"
    else:
        verdict = f"今日场外 A 类全停，不可场外换仓，请于 {nxt} 14:00 前复查，勿先卖空仓。"
    pts = list((reg.get("recheck_plan") or {}).get("recheck_points_cn") or []) or ([] if can_otc else [f"下个交易日 {nxt} 10:00 至 14:30 重查额度与溢价。", PRE_ORDER_NOTICE_CN])
    return {
        "today_can_switch_same_exposure": can_otc, "is_holiday_pause": is_hol, "verdict_cn": verdict, "recheck_points_cn": pts,
        **{k: reg.get(k) for k in ("regime", "label_cn", "reason_cn", "upcoming_holiday_notice_cn", "next_us_trading_day", "next_us_trading_day_cn")},
        "exchange_premium_overview": {"tier_rule_cn": "≤2% 可考虑；2%–3% 警示；>3% 高风险禁追高", "considerable_count": cnt[0], "caution_count": cnt[1], "high_risk_count": cnt[2], "min_premium_item": lo, "max_premium_item": hi, "chase_high_warning_cn": chase, "by_track": by_t},
    }


def _fee_score(ch: dict[str, Any]) -> float:
    p = ch.get("primary") or {}
    return round(sum(float(p[k]) if type(p.get(k)) in (int, float) else 99.0 for k in ("annual_run_pct", "alipay_1zhe_buy_fee_pct")), 4)


def _build_active_schedule(audit: dict[str, Any], radar: dict[str, Any], thr: int, lot_dates: dict[str, str] | None, today_dt: date) -> dict[str, Any]:
    s2 = (audit.get("disposition_plan") or {}).get("step2_beta_neutral_c_class_fee_drop") or {}
    raw = sorted(list(s2.get("items") or []), key=lambda x: (-float(x.get("cur_val") or 0.0), str(x.get("code") or "")))
    is_hol = bool(radar["market_regime"].get("is_holiday_pause"))
    chs = {k: _extract_channel(k, v, is_hol) for k, v in radar["tracks"].items()}
    bdates, tot_mv, tot_wt = lot_dates or {}, _r2(sum(float(x.get("cur_val") or 0.0) for x in raw)), _r2(sum(float(x.get("weight_pct") or 0.0) for x in raw))

    items, miss_cnt = [], 0
    for idx, it in enumerate(raw, 1):
        code, name = str(it.get("code") or "").strip(), str(it.get("name") or "").strip()
        amt, wt, tier = _r2(float(it.get("cur_val") or 0.0)), _r2(float(it.get("weight_pct") or 0.0)), it.get("redemption_tier") or {}
        t_st, z_ok, held = str(tier.get("status") or "待补买入日期"), tier.get("zero_fee_ready"), None
        if code in bdates:
            try:
                held = (today_dt - date.fromisoformat(bdates[code])).days
            except ValueError:
                held = None
        missing = bool(t_st == "待补买入日期" or (z_ok is None and held is None))
        miss_cnt += int(missing)
        if missing:
            hint = "缺买入日期：查支付宝确认满 30 天免赎回费与满 1 年免销售服务费（满 1 年 C 类勿机械换 A 类）。"
        elif held is not None and held >= 365:
            hint = f"已持有 {held} 天（满 1 年）：C 类通常免销售服务费，勿为降费机械换 A 类。"
        else:
            hint = f"赎回档位：{t_st}；若有单笔满 1 年份额已免销售服务费，勿机械换 A 类。"
        items.append({"rank": idx, "code": code, "name": name, "plain_name": _plain(name), "amount_yuan": amt, "weight_pct": wt, "missing_purchase_date": missing, "held_days": held, "redemption_status_cn": t_st, "one_year_fee_reminder_cn": hint, "track_schedules": {k: _schedule_one(amt, ch, is_hol, thr) for k, ch in chs.items()}})

    entries = []
    for k, ch in chs.items():
        tot_s = _schedule_one(tot_mv, ch, is_hol, thr)
        scnt = sum(1 for it in items if it["track_schedules"][k]["is_slow_channel"])
        entries.append({**{f: ch[f] for f in ("track", "label_cn", "capacity_mode", "mode_label_cn", "is_today_buyable", "primary", "backup", "pair_unlimited", "pair_daily_capacity_yuan")}, "total_days_needed": tot_s["days_needed"], "is_slow_channel": bool(tot_s["is_slow_channel"] or scnt > 0), "slow_items_count": scnt})
    entries.sort(key=lambda e: (0 if e["is_today_buyable"] else 1, 0 if (e["pair_unlimited"] or (e["pair_daily_capacity_yuan"] or 0.0) > 0) else 1, 0 if not e["is_slow_channel"] else 1, e["total_days_needed"] if e["total_days_needed"] is not None else 999_999, -(float("inf") if e["pair_unlimited"] else float(e["pair_daily_capacity_yuan"] or 0.0)), _fee_score(chs[e["track"]]), 0 if e["track"] == "sp500" else 1))
    prio = []
    for rnk, e in enumerate(entries, 1):
        p, b = e.get("primary"), e.get("backup")
        pair = (f"{_plain(p['name'])}（{p['code']}）" if p else "暂无主力") + (f" + {_plain(b['name'])}（{b['code']}）" if b else "")
        cap_s = "不限额" if e["pair_unlimited"] else (f"日限 {e['pair_daily_capacity_yuan']:,.0f} 元" if e["pair_daily_capacity_yuan"] else "额度待核")
        if tot_mv <= 0 or e["total_days_needed"] is None:
            rsn = f"{pair}（{cap_s}，{e['mode_label_cn']}）；{'当前无待换主动 C 类。' if tot_mv <= 0 else '暂缺限额，重查后再排批。'}"
        elif e["is_slow_channel"]:
            rsn = f"{pair}（{cap_s}，{e['mode_label_cn']}），整包需 {e['total_days_needed']} 天（超 {thr} 天），宜小额长周期承接，勿卖空或追高。"
        else:
            rsn = f"高效承接：{pair}（{cap_s}，{e['mode_label_cn']}），整包仅 {e['total_days_needed']} 天，宜优先承接大额{'并分散硬件' if e['track'] == 'sp500' else ''}。"
        prio.append({**e, "priority_rank": rnk, "priority_reason_cn": rsn})
    return {"count": len(items), "total_mv_yuan": tot_mv, "total_weight_pct": tot_wt, "missing_purchase_date_count": miss_cnt, "one_year_fee_policy_note_cn": str(s2.get("policy_note_cn") or "注意：C类满一年免销售服务费，勿把满一年C类机械换A类。"), "slow_days_threshold": thr, "no_manual_weight_note_cn": NO_MANUAL_WEIGHT_CN, "tracks_summary": {e["track"]: e for e in prio}, "channel_priority": prio, "items": items}


def _c_item(code: str, name: str, amt: float, ckey: str, clbl: str, also_d: bool, hint: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "name": name, "plain_name": _plain(name), "amount_yuan": _r2(amt), "category_key": ckey, "category_label_cn": clbl, "also_dust": also_d, "decision_hint_cn": hint, **extra}


def _build_cleanup_list(audit: dict[str, Any], pen: dict[str, Any]) -> dict[str, Any]:
    s1 = list(((audit.get("disposition_plan") or {}).get("step1_cleanup_dust_and_off_charter") or {}).get("items") or [])
    s1_keys, seen, overlap, gold, bond, dust = {str(x.get("code") or x.get("name") or "").strip() for x in s1}, set(), 0, [], [], []

    for g in sorted(list(pen.get("gold_deviation_alerts") or []), key=lambda x: (-float(x.get("market_value") or 0.0), str(x.get("code") or ""))):
        code, name = str(g.get("code") or "").strip(), str(g.get("name") or "").strip()
        key = code or name
        if not key or key in seen:
            continue
        seen.add(key)
        mv = float(g.get("market_value") or 0.0)
        also_d = key in s1_keys and mv < DUST_LIMIT_YUAN
        overlap += int(key in s1_keys)
        gold.append(_c_item(code, name, mv, "gold_deviation", str(g.get("asset_category") or GOLD_DEVIATION_LABEL), also_d, f"商品/黄金，偏离不碰黄金约定{'（兼不足 500 元零头）' if also_d else ''}，建议优先清退。"))
    for it in sorted(s1, key=lambda x: (-float(x.get("cur_val") or 0.0), str(x.get("code") or ""))):
        code, name = str(it.get("code") or "").strip(), str(it.get("name") or "").strip()
        key = code or name
        if not key or key in seen:
            continue
        seen.add(key)
        kind, amt = str(it.get("kind") or ""), float(it.get("cur_val") or 0.0)
        is_b = kind == "债混或现金"
        (bond if is_b else dust).append(_c_item(code, name, amt, "bond_mixed" if is_b else "dust_lot", "债混或现金" if is_b else f"小额零头（不足 {DUST_LIMIT_YUAN:g} 元）", amt < DUST_LIMIT_YUAN, "偏离纯股目标，供拍板。" if is_b else "确认免赎回费后可清退。", kind=kind))
    dust.sort(key=lambda x: (float(x["amount_yuan"]), str(x["code"])))
    groups = [{"group_key": k, "label_cn": lbl, "count": len(arr), "total_amount_yuan": _r2(sum(x["amount_yuan"] for x in arr)), "items": arr} for k, lbl, arr in (("gold_deviation", "偏离约定：商品/黄金", gold), ("bond_mixed", "偏离约定：债混或现金", bond), ("dust_lot", f"小额零头基金（不足 {DUST_LIMIT_YUAN:g} 元）", dust))]
    all_u = gold + bond + dust
    return {"total_unique_count": len(all_u), "total_amount_yuan": _r2(sum(x["amount_yuan"] for x in all_u)), "deduplicated_overlap_count": overlap, "gold_deviations": gold, "bond_mixed": bond, "dust_lots": dust, "groups": groups}


def _build_risk_summary(pen: dict[str, Any], include_partial: bool) -> dict[str, Any]:
    b, a, d = pen["before"], pen["after"], pen["delta"]
    m_cnt, pa = len(pen.get("missing_feeders") or []), pen.get("partial_feeder_audit")
    p_cnt = int(pa["count"]) if pa else 0
    hw_mv, hw_pct, hw_stk = float(a.get("semi_hardware_mv_yuan") or 0.0), float(a.get("semi_hardware_portfolio_pct") or 0.0), float(a.get("semi_hardware_share_of_disclosed_stocks_pct") or 0.0)
    hw_warn = f"半导体与算力硬件 {hw_mv:,.2f} 元（占全组合 {hw_pct:.2f}%，占已披露股票 {hw_stk:.2f}%），" + ("集中度偏高；换仓优先向美股宽基分散，勿叠加同质硬件。" if (hw_pct >= 30.0 or hw_stk >= 50.0) else "换仓宜优先用宽基分散。")
    p_ext = None
    if pa:
        fpct = _r2(float(pa.get("full_all_feeders_effective_pct") or 0.0))
        p_ext = {"count": p_cnt, "applied_in_main_after": bool(pa.get("applied_in_main_after")), "additional_effective_mv_yuan": _r2(float(pa.get("additional_effective_mv_yuan") or 0.0)), "additional_effective_pct_pts": _r2(fpct - float(a.get("effective_penetrated_pct") or 0.0)), "full_all_feeders_effective_mv_yuan": _r2(float(pa.get("full_all_feeders_effective_mv_yuan") or 0.0)), "full_all_feeders_effective_pct": fpct, "items": [{**it, "plain_name": _plain(it.get("name"))} for it in (pa.get("items") or [])]}
    cov = {f"{n}_{s}": src[k] for n, k in (("covered_fund_count", "covered_fund_count"), ("covered_fund_pct", "covered_fund_pct"), ("effective_penetrated_mv", "effective_penetrated_mv_yuan"), ("effective_penetrated_pct", "effective_penetrated_pct")) for s, src in (("before", b), ("after", a))}
    cov.update({k: d[k] for k in ("effective_penetrated_delta_yuan", "effective_penetrated_delta_pct_pts")}, **{k: a[k] for k in ("stock_top10_penetrated_pct", "gold_penetrated_pct", "overseas_etf_layer_pct", "undisclosed_pct")})
    return {"mode": pen.get("mode"), "include_partial_feeders": include_partial, "total_holdings_count": a["total_holdings_count"], "total_mv_yuan": a["total_mv_yuan"], "missing_feeder_count": m_cnt, "partial_feeder_count": p_cnt, "applied_feeder_count": m_cnt + (p_cnt if include_partial else 0), "coverage": cov, "regions": {k: dict(d["regions"][k]) for k in MARKET_KEYS}, "semi_hardware": {"amount_yuan": _r2(hw_mv), "portfolio_pct": _r2(hw_pct), "share_of_disclosed_stocks_pct": _r2(hw_stk), "concentration_warning_cn": hw_warn}, "top_core_stocks": list(a.get("top_core_stocks") or [])[:5], "partial_feeder_extension": p_ext}


def _build_boundaries(audit: dict[str, Any], radar: dict[str, Any], pen: dict[str, Any], sched: dict[str, Any]) -> dict[str, Any]:
    rb, asum = radar.get("boundaries") or {}, audit.get("summary") or {}
    unf, q_dates, fof, failed = list(rb.get("unfetched_sales_pages") or []), set(), [], []
    for it in pen.get("missing_feeders") or []:
        q_dates.update(str(it[k]) for k in ("layer1_report_date", "layer2_report_date") if it.get(k))
        pn = _plain(it.get("name"))
        if it.get("penetration_kind") == "multi_overseas_etf_fof":
            cnt, l1 = len(it.get("overseas_etfs") or []), it.get("layer1_weight_pct")
            fof.append({"code": it.get("code"), "plain_name": pn, "report_date": it.get("layer1_report_date"), "note_cn": f"{it.get('code')} {pn}：季报（{it.get('layer1_report_date') or '未披露'}）穿透至 {cnt} 只海外标普500基金（{f'{float(l1):.2f}%' if l1 is not None else '已核比例'} 计入美股），无单股明细不拆个股。"})
        elif it.get("status") in {"unavailable", "blocked_nested_or_cycle", "layer2_unavailable", "layer2_date_mismatch"}:
            failed.append(f"{it.get('code')} {pn}：{_plain(it.get('note'))}")
    for it in (pen.get("partial_feeder_audit") or {}).get("items") or []:
        q_dates.update(str(it[k]) for k in ("direct_report_date", "layer1_report_date", "layer2_report_date") if it.get(k))
    sq = sorted(q_dates)
    return {
        "checked_at_local_cn": str(rb.get("checked_at_local_cn") or radar.get("checked_at_local") or ""),
        "portfolio_snapshot_dates": list(audit.get("snapshot_dates") or pen.get("snapshot_dates") or []),
        "latest_nav_dates": list(audit.get("latest_nav_dates") or pen.get("latest_nav_dates") or []),
        "unfetched_sales_pages": unf, "unfetched_sales_pages_count": len(unf), "premium_errors": list(rb.get("premium_errors") or []),
        "missing_purchase_date_count": int(asum.get("missing_purchase_date_count") or 0), "total_holdings_count": int(asum.get("holding_count") or 0),
        "active_c_missing_purchase_date_count": int(sched["missing_purchase_date_count"]), "active_c_count": int(sched["count"]),
        "quarterly_report_dates": sq, "quarterly_report_lag_cn": f"底层持仓取法定季报日（{'、'.join(sq) if sq else '最近一期'}），市值取最新净值；季报后调仓与前十外保留未披露。",
        "overseas_fof_unsplit_boundaries": fof, "unfinished_feeder_gaps_cn": failed, "pre_order_confirmation_notice_cn": PRE_ORDER_NOTICE_CN,
    }


def build_post_holiday_switch_plan(
    *, track: str = "all", include_partial_feeders: bool = False, slow_days_threshold: int = DEFAULT_SLOW_DAYS_THRESHOLD,
    db_path: Path | None = None, today: date | None = None, now: datetime | None = None,
    lot_purchase_dates: dict[str, str] | None = None, live_fetch: bool = True,
    audit_loader: Callable[..., dict[str, Any]] | None = None, radar_loader: Callable[..., dict[str, Any]] | None = None,
    penetration_loader: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """单次只读串联三模块，组装节后换仓一单联查结果。"""
    if track not in ("sp500", "ndx100", "all"):
        raise ValueError("赛道参数仅支持 sp500、ndx100 或 all。")
    if isinstance(slow_days_threshold, bool) or not isinstance(slow_days_threshold, int) or slow_days_threshold < 1:
        raise ValueError("慢通道阈值必须为不小于 1 的整数。")
    obs = now.astimezone(_CN) if now and now.tzinfo else (now.replace(tzinfo=_CN) if now else datetime.now(_CN))
    dt = today or obs.date()

    audit = (audit_loader or build_active_exit_audit)(db_path=db_path, lot_purchase_dates=lot_purchase_dates, today=dt)
    if not audit.get("ok"):
        return {"ok": False, "error": str(audit.get("error") or "主动基金退出体检读取失败。")}
    pen = (penetration_loader or analyze_portfolio_penetration)(db_path=db_path, today=dt, allow_network=live_fetch, include_partial_feeders=include_partial_feeders)
    if not pen.get("ok"):
        return {"ok": False, "error": str(pen.get("error") or "全组合联接穿透读取失败。")}
    c_tot = float(((audit.get("disposition_plan") or {}).get("step2_beta_neutral_c_class_fee_drop") or {}).get("total_mv_yuan") or 0.0)
    radar = (radar_loader or build_overseas_execution_radar)(target_amount=_r2(c_tot) if c_tot > 0 else 3000.0, track=track, now=obs, today=dt, live_fetch=live_fetch)
    sched, asum = _build_active_schedule(audit, radar, slow_days_threshold, lot_purchase_dates, dt), audit.get("summary") or {}
    return {
        "ok": True, "schema_version": 1, "checked_at_local": str(radar.get("checked_at_local") or obs.strftime("%Y-%m-%d %H:%M:%S")),
        "checked_on": str(radar.get("checked_on") or dt.isoformat()), "requested_track": track,
        "include_partial_feeders": include_partial_feeders, "slow_days_threshold": slow_days_threshold,
        "portfolio_snapshot": {"as_of": str(pen.get("as_of") or (audit.get("snapshot_dates") or [""])[-1]), "snapshot_dates": list(audit.get("snapshot_dates") or []), "latest_nav_dates": list(audit.get("latest_nav_dates") or []), "holding_count": int(asum.get("holding_count") or 0), "total_mv_yuan": _r2(float(asum.get("total_mv_yuan") or 0.0)), "total_return_pct": asum.get("total_return_pct"), "active_fund_pct": asum.get("active_fund_pct"), "c_class_pct": asum.get("c_class_pct")},
        "execution_status": _build_execution_status(radar), "active_switch_schedule": sched,
        "cleanup_and_deviation_list": _build_cleanup_list(audit, pen), "portfolio_risk_summary": _build_risk_summary(pen, include_partial_feeders),
        "boundaries": _build_boundaries(audit, radar, pen, sched),
    }


def _fmt_days(s: dict[str, Any], thr: int) -> str:
    d = s.get("days_needed")
    if d is None:
        return f"耗时待核（{s['mode_label_cn']}）"
    cap = "不限额" if s.get("pair_unlimited") else (f"日限 {s['pair_daily_capacity_yuan']:,.0f} 元" if s.get("pair_daily_capacity_yuan") else "限额待核")
    return f"{d} 个交易日 / {d} 批（{cap}，{s['mode_label_cn']}）" + (f"【慢通道提醒：超 {thr} 天】" if s.get("is_slow_channel") else "")


def render_post_holiday_switch_plan_text(payload: dict[str, Any]) -> str:
    """将节后换仓一单联查结果渲染为纯大白话清单。"""
    if not payload.get("ok"):
        return f"节后换仓一单联查失败：{payload.get('error', '未知错误')}"
    sn, st, sc = payload["portfolio_snapshot"], payload["execution_status"], payload["active_switch_schedule"]
    pr, cl, rk, bn = st["exchange_premium_overview"], payload["cleanup_and_deviation_list"], payload["portfolio_risk_summary"], payload["boundaries"]
    cv, thr, nav = rk["coverage"], int(payload["slow_days_threshold"]), ("、".join(sn["latest_nav_dates"][-2:]) or "未标注")
    lo, hi, pe, unf = pr.get("min_premium_item"), pr.get("max_premium_item"), rk.get("partial_feeder_extension"), bn["unfetched_sales_pages"]
    out = [
        f"节后美股换仓一单联查（赛道：{'、'.join(t['label_cn'] for t in sc['tracks_summary'].values())}｜快照 {sn['as_of'] or '未标注'}｜净值日 {nav}）",
        f"查询时刻：{bn['checked_at_local_cn']}｜结论：{st['verdict_cn']}",
        "", "一、今日执行状态与重查日期",
        f"· 今日可否立即换仓：{'可以' if st['today_can_switch_same_exposure'] else '不可以'}｜定性：{st['label_cn']}｜依据：{st['reason_cn']}",
        *([f"· 临近假日：{st['upcoming_holiday_notice_cn']}"] if st.get("upcoming_holiday_notice_cn") else []),
        *([] if st["today_can_switch_same_exposure"] else [f"· 重查日期：{st['next_us_trading_day_cn']}", *(f"  {i}. {p}" for i, p in enumerate(st["recheck_points_cn"], 1))]),
        f"· 场内溢价（{pr['tier_rule_cn']}）：可考虑 {pr['considerable_count']}｜警示 {pr['caution_count']}｜禁追高 {pr['high_risk_count']}",
        *([f"  最低：{lo['plain_name']}（{lo['code']}）{lo['premium_pct']:+.2f}%｜最高：{hi['plain_name']}（{hi['code']}）{hi['premium_pct']:+.2f}%"] if lo and hi else []),
        f"  追高红线：{pr['chase_high_warning_cn']}",
        "", f"二、主动基金待换清单与分批耗时（慢通道线：超 {thr} 天）",
        f"· 主动 C 类：{sc['count']} 只，{sc['total_mv_yuan']:,.2f} 元（占 {sc['total_weight_pct']:.2f}%），缺买入日期 {sc['missing_purchase_date_count']} 只。",
        f"· 满 1 年提醒：{sc['one_year_fee_policy_note_cn']}",
        f"· 通道顺序（{sc['no_manual_weight_note_cn']}）：",
        *[f"  {c['priority_rank']}. {c['label_cn']}{'【慢通道提醒】' if c['is_slow_channel'] else ''}：{c['priority_reason_cn']}" for c in sc["channel_priority"]],
        "· 逐笔待换主动 C 类（按金额降序）：" if sc["items"] else "· 无达到清退门槛的主动 C 类基金。",
    ]
    for it in sc["items"]:
        out.extend([f"  {it['rank']}. {it['code']} {it['plain_name']}｜{it['amount_yuan']:,.2f} 元（占 {it['weight_pct']:.2f}%）｜{'缺买入日期' if it['missing_purchase_date'] else it['redemption_status_cn']}", f"     费率：{it['one_year_fee_reminder_cn']}", *(f"     换入{ts['label_cn']}：{_fmt_days(ts, thr)}" for ts in it["track_schedules"].values())])
    ov = f"，去重 {cl['deduplicated_overlap_count']} 只" if cl["deduplicated_overlap_count"] else ""
    out.extend(["", f"三、偏离约定与零头清退单（共 {cl['total_unique_count']} 只，{cl['total_amount_yuan']:,.2f} 元{ov}）"])
    for g in cl["groups"]:
        out.extend([f"· {g['label_cn']}（{g['count']} 只，{g['total_amount_yuan']:,.2f} 元）：", *([f"  - {x['code']} {x['plain_name']}｜{x['amount_yuan']:,.2f} 元｜{x['category_label_cn']}｜{x['decision_hint_cn']}" for x in g["items"]] or ["  无。"])])
    scope = f"补全 {rk['missing_feeder_count']} 只无直持并同步穿透 {rk['partial_feeder_count']} 只旧期联接" if rk["include_partial_feeders"] else f"补全 {rk['missing_feeder_count']} 只无直持联接"
    regs = [f"{r['label']} {r['after_pct']:.2f}%（{r['after_yuan']:,.2f} 元）" for k in MARKET_KEYS for r in (rk["regions"][k],)]
    out.extend([
        "", f"四、买前全组合风险提醒（{scope}）",
        f"· 有效穿透：覆盖 {cv['covered_fund_count_before']}->{cv['covered_fund_count_after']}/{rk['total_holdings_count']} 只；穿透 {cv['effective_penetrated_pct_before']:.2f}%->{cv['effective_penetrated_pct_after']:.2f}%（{cv['effective_penetrated_mv_after']:,.2f} 元，{cv['effective_penetrated_delta_yuan']:+,.2f} 元），股票 {cv['stock_top10_penetrated_pct']:.2f}% + 黄金 {cv['gold_penetrated_pct']:.2f}% + 基金层 {cv['overseas_etf_layer_pct']:.2f}%，未披露 {cv['undisclosed_pct']:.2f}%。",
        f"· 地域与黄金：{'｜'.join(regs[:3])}；{'｜'.join(regs[3:])}",
        f"· 硬件集中度：{rk['semi_hardware']['concentration_warning_cn']}",
        *(["· 前五大重仓：" + "、".join(f"{s['issuer_name']} {s['portfolio_pct']:.2f}%" for s in rk["top_core_stocks"])] if rk["top_core_stocks"] else []),
    ])
    if pe and pe["count"] > 0:
        pn = "、".join(f"{it['code']} {it['plain_name']}" for it in pe["items"])
        out.append(f"· 旧期联接（{pe['count']} 只）：已全部并入上述主口径（全口径 {pe['full_all_feeders_effective_pct']:.2f}%），含：{pn}。" if pe["applied_in_main_after"] else f"· 旧期联接附加增量（{pe['count']} 只）：同步穿透再增 {pe['additional_effective_mv_yuan']:,.2f} 元（{pe['additional_effective_pct_pts']:+.2f} 个百分点，升至 {pe['full_all_feeders_effective_pct']:.2f}%），含：{pn}。")
    utxt = "、".join(f"{_plain(u['name'])}（{u['code']}）" for u in unf)
    out.extend([
        "", "五、完整边界披露与下单前核对",
        f"· 查询时刻：{bn['checked_at_local_cn']}｜快照 {'、'.join(bn['portfolio_snapshot_dates']) or '未标注'}｜净值日 {nav}",
        f"· 未取回销售页（{len(unf)} 只，未计入额度）：{utxt}" if unf else "· 未取回销售页：无。",
        *([f"· 场内缺口：{'；'.join(bn['premium_errors'])}"] if bn["premium_errors"] else []),
        f"· 买入日期缺失：全组合 {bn['missing_purchase_date_count']}/{bn['total_holdings_count']} 只（主动 C 类 {bn['active_c_missing_purchase_date_count']}/{bn['active_c_count']} 只）。",
        f"· 季报时滞：{bn['quarterly_report_lag_cn']}",
        *([f"· 海外基金中基金未拆单股边界：{fb['note_cn']}" for fb in bn["overseas_fof_unsplit_boundaries"]] or ["· 海外基金中基金未拆单股边界：无。"]),
        *[f"· 穿透未完成缺口：{gap}" for gap in (bn.get("unfinished_feeder_gaps_cn") or [])],
        f"· 实盘硬提醒：{bn['pre_order_confirmation_notice_cn']}",
    ])
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    p = argparse.ArgumentParser(description="节后美股换仓一单联查（严格只读）")
    p.add_argument("--track", choices=("sp500", "ndx100", "all"), default="all")
    p.add_argument("--include-partial-feeders", action="store_true")
    p.add_argument("--slow-days-threshold", type=int, default=DEFAULT_SLOW_DAYS_THRESHOLD)
    p.add_argument("--json", action="store_true")
    p.add_argument("--db", default="")
    args = p.parse_args(argv)
    try:
        payload = build_post_holiday_switch_plan(track=args.track, include_partial_feeders=args.include_partial_feeders, slow_days_threshold=args.slow_days_threshold, db_path=Path(args.db) if args.db else None)
    except ValueError as exc:
        print(f"参数有误：{exc}", file=sys.stderr)
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else render_post_holiday_switch_plan_text(payload))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
