#!/usr/bin/env python3
"""多账户 FIFO 批次持有天数、赎回费断崖与跨账户最优卖出精算器（零第三方依赖）。

核心规则与硬防错约束：
1. 严格按同一账户、同一基金代码内部「先进先出（FIFO）」逐批核定自然日持有天数。
2. 遵循证监会公告〔2025〕22号及 2026-12 实测修订公告（如中银 AN202612211832951932）：
   - 2027-01-01 前买入的老批次在 2027-01-01 后赎回，执行「新旧赎回费率两者孰低」；
   - 2027-01-01 及以后买入的新批次，严格执行新合同赎回费率；
   - 非货基 C 类持有超 365 天不再收销售服务费（多采用先收后返，赎回时随款退还）。
3. 硬约束 1（ap-csrc-1y-c-to-a-fee-trap-20261224）：
   - 严禁建议将已持超过 219–228 天（或已超过数学回本线 / 满 365 天）的老 C 类切回同基金 A 类。
4. 硬约束 2（AP #149）：
   - 仅当距下一赎回费断崖 <= 15 天（默认 15 天，上限不可超 15 天）且降幅 >= 0.50%（避开 1.50%/1.00%/0.50% 断崖）时提示「多等 X 天」；
   - 严禁为省 0.25% 赎回费或跨月/等满 730 天延迟卖出。
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
from typing import Any

REFORM_EFFECTIVE_DATE = date(2027, 1, 1)
HARD_MAX_CLIFF_WAIT_DAYS = 15
HARD_MIN_CLIFF_DROP_PCT = Decimal("0.50")
HARD_OLD_C_TRAP_MIN_DAYS = 219
_CENT = Decimal("0.01")
_SHARE_Q = Decimal("0.0001")


def _d(val: Any) -> Decimal:
    return Decimal(str(val))


def _money(val: Decimal) -> Decimal:
    return val.quantize(_CENT, rounding=ROUND_HALF_UP)


def _q_shares(val: Decimal) -> Decimal:
    return val.quantize(_SHARE_Q, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class RedemptionTier:
    min_days: int
    rate_pct: Decimal


@dataclass(frozen=True)
class PositionLot:
    lot_id: str
    account_id: str
    account_type: str  # "otc_distributor" | "otc_direct" | "broker_etf"
    fund_code: str
    fund_name: str
    track: str
    share_class: str  # "A" | "C" | "ETF"
    fund_category: str  # "index" | "index_enhanced" | "active_equity" | "active_mixed"
    purchase_date: date
    shares: Decimal
    unit_value: Decimal  # current NAV or ETF price (RMB)
    old_redemption_tiers: tuple[RedemptionTier, ...]
    new_redemption_tiers: tuple[RedemptionTier, ...]
    c_serv_old_pct: Decimal = Decimal("0")
    c_serv_new_pct: Decimal = Decimal("0")
    a_buy_1zhe_old_pct: Decimal = Decimal("0")
    a_buy_1zhe_new_pct: Decimal = Decimal("0")
    broker_rate_bps: Decimal = Decimal("0")
    broker_min_yuan: Decimal = Decimal("0")
    one_tick_bps: Decimal = Decimal("0")

    @property
    def market_value(self) -> Decimal:
        return _money(self.shares * self.unit_value)

    @property
    def is_etf(self) -> bool:
        return self.share_class.upper() == "ETF" or self.account_type == "broker_etf"

    @property
    def is_pre_2027(self) -> bool:
        return self.purchase_date < REFORM_EFFECTIVE_DATE


def parse_tiers_spec(raw: Any) -> tuple[RedemptionTier, ...]:
    """解析赎回费阶梯，支持 list[dict]/list[list] 或 CSV 字符串 '0:1.50;7:0.50;365:0.00'。"""
    if not raw:
        return (RedemptionTier(0, Decimal("0")),)
    tiers: list[RedemptionTier] = []
    if isinstance(raw, str):
        for seg in raw.split(";"):
            seg = seg.strip()
            if not seg:
                continue
            d_s, r_s = seg.split(":")
            tiers.append(RedemptionTier(int(d_s.strip()), _d(r_s.strip())))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                tiers.append(RedemptionTier(int(item["min_days"]), _d(item["rate_pct"])))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                tiers.append(RedemptionTier(int(item[0]), _d(item[1])))
    if not tiers:
        return (RedemptionTier(0, Decimal("0")),)
    tiers.sort(key=lambda t: t.min_days)
    return tuple(tiers)


def load_ledger(path: Path) -> list[PositionLot]:
    """从 JSON 或 CSV 读取匿名多账户批次台账。"""
    suffix = path.suffix.lower()
    rows: list[dict[str, Any]]
    if suffix == ".json":
        doc = json.loads(path.read_text(encoding="utf-8"))
        rows = doc["lots"] if isinstance(doc, dict) and "lots" in doc else doc
    elif suffix == ".csv":
        with path.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
    else:
        raise ValueError(f"不支持的台账格式: {suffix}（仅支持 .json 或 .csv）")

    lots: list[PositionLot] = []
    for r in rows:
        lots.append(
            PositionLot(
                lot_id=str(r["lot_id"]).strip(),
                account_id=str(r["account_id"]).strip(),
                account_type=str(r["account_type"]).strip(),
                fund_code=str(r["fund_code"]).strip(),
                fund_name=str(r["fund_name"]).strip(),
                track=str(r["track"]).strip(),
                share_class=str(r["share_class"]).strip().upper(),
                fund_category=str(r.get("fund_category") or "index").strip(),
                purchase_date=date.fromisoformat(str(r["purchase_date"]).strip()),
                shares=_d(r["shares"]),
                unit_value=_d(r["unit_value"]),
                old_redemption_tiers=parse_tiers_spec(r.get("old_redemption_tiers")),
                new_redemption_tiers=parse_tiers_spec(r.get("new_redemption_tiers") or r.get("old_redemption_tiers")),
                c_serv_old_pct=_d(r.get("c_serv_old_pct") or 0),
                c_serv_new_pct=_d(r.get("c_serv_new_pct") or 0),
                a_buy_1zhe_old_pct=_d(r.get("a_buy_1zhe_old_pct") or 0),
                a_buy_1zhe_new_pct=_d(r.get("a_buy_1zhe_new_pct") or 0),
                broker_rate_bps=_d(r.get("broker_rate_bps") or 0),
                broker_min_yuan=_d(r.get("broker_min_yuan") or 0),
                one_tick_bps=_d(r.get("one_tick_bps") or 0),
            )
        )
    return lots


def lookup_tier_rate(tiers: tuple[RedemptionTier, ...], held_days: int) -> Decimal:
    if held_days < 0:
        raise ValueError(f"持有天数不能为负: {held_days}")
    rate = tiers[0].rate_pct
    for t in tiers:
        if held_days >= t.min_days:
            rate = t.rate_pct
        else:
            break
    return rate


def effective_redemption_rate(lot: PositionLot, sell_date: date) -> tuple[Decimal, str, int]:
    """返回 (生效赎回费率%, 规则口径, 持有自然日)。"""
    held_days = (sell_date - lot.purchase_date).days
    if held_days < 0:
        raise ValueError(f"卖出日 {sell_date} 早于批次 {lot.lot_id} 买入日 {lot.purchase_date}")
    if lot.is_etf:
        return Decimal("0"), "etf_no_redemption_fee", held_days

    old_rate = lookup_tier_rate(lot.old_redemption_tiers, held_days)
    if sell_date < REFORM_EFFECTIVE_DATE:
        return old_rate, "pre_2027_current_contract", held_days

    new_rate = lookup_tier_rate(lot.new_redemption_tiers, held_days)
    if lot.is_pre_2027:
        eff = min(old_rate, new_rate)
        return eff, "post_2027_grandfather_lower_of_old_new", held_days
    return new_rate, "post_2027_new_contract", held_days


def evaluate_cliff_wait(
    lot: PositionLot,
    sell_date: date,
    gross_yuan: Decimal,
    *,
    max_wait_days: int = 15,
    min_fee_drop_pct: Decimal = HARD_MIN_CLIFF_DROP_PCT,
) -> dict[str, Any]:
    """检查是否存在值得等待的短期限赎回费断崖（严守 AP #149 红线）。

    硬规则：
    - max_wait_days 被强制截断至 <= 15 天；
    - min_fee_drop_pct 被强制抬高至 >= 0.50%；
    - 绝不为 0.25% 赎回费或跨月/等满 730 天给出等待建议。
    """
    eff_max_wait = min(int(max_wait_days), HARD_MAX_CLIFF_WAIT_DAYS)
    eff_min_drop = max(_d(min_fee_drop_pct), HARD_MIN_CLIFF_DROP_PCT)

    if lot.is_etf:
        return {
            "wait_alert": False,
            "wait_days": None,
            "target_date": None,
            "fee_drop_pct": 0.0,
            "saving_yuan": 0.0,
            "message": "场内ETF无赎回费阶梯。",
            "suppressed_by_ap149": False,
        }

    curr_rate, _, held_days = effective_redemption_rate(lot, sell_date)
    if curr_rate <= Decimal("0"):
        return {
            "wait_alert": False,
            "wait_days": None,
            "target_date": None,
            "fee_drop_pct": 0.0,
            "saving_yuan": 0.0,
            "message": "当前已免赎回费（0%），无断崖可等。",
            "suppressed_by_ap149": False,
        }

    # 收集所有未来可能的降费日期点（包括旧阶梯、新阶梯及 2027-01-01 切换日）
    candidate_dates: set[date] = set()
    for t in (*lot.old_redemption_tiers, *lot.new_redemption_tiers):
        if t.min_days > held_days:
            candidate_dates.add(lot.purchase_date + timedelta(days=t.min_days))
    if sell_date < REFORM_EFFECTIVE_DATE:
        candidate_dates.add(REFORM_EFFECTIVE_DATE)

    next_drop: tuple[date, int, Decimal, Decimal] | None = None
    best_eligible: tuple[date, int, Decimal, Decimal] | None = None

    for cand_date in sorted(candidate_dates):
        w_days = (cand_date - sell_date).days
        if w_days <= 0:
            continue
        cand_rate, _, _ = effective_redemption_rate(lot, cand_date)
        drop = curr_rate - cand_rate
        if drop > Decimal("0"):
            if next_drop is None:
                next_drop = (cand_date, w_days, cand_rate, drop)
            if w_days <= eff_max_wait and drop >= eff_min_drop:
                best_eligible = (cand_date, w_days, cand_rate, drop)
                break

    if best_eligible is not None:
        t_date, w_days, new_r, drop = best_eligible
        saving = _money(gross_yuan * drop / Decimal("100"))
        return {
            "wait_alert": True,
            "wait_days": w_days,
            "target_date": t_date.isoformat(),
            "current_rate_pct": float(curr_rate),
            "next_rate_pct": float(new_r),
            "fee_drop_pct": float(drop),
            "saving_yuan": float(saving),
            "message": (
                f"断崖提醒：多等 {w_days} 天至 {t_date.isoformat()}，赎回费率可从 {curr_rate:.2f}% 降至 {new_r:.2f}% "
                f"（直省 {drop:.2f}%，约 ¥{saving:.2f}）。"
            ),
            "suppressed_by_ap149": False,
        }

    if next_drop is not None:
        t_date, w_days, new_r, drop = next_drop
        saving = _money(gross_yuan * drop / Decimal("100"))
        reasons = []
        if drop < eff_min_drop:
            reasons.append(f"降幅仅 {drop:.2f}%（<0.50% 红线）")
        if w_days > eff_max_wait:
            reasons.append(f"需等待 {w_days} 天（>{eff_max_wait} 天红线）")
        return {
            "wait_alert": False,
            "wait_days": w_days,
            "target_date": t_date.isoformat(),
            "current_rate_pct": float(curr_rate),
            "next_rate_pct": float(new_r),
            "fee_drop_pct": float(drop),
            "saving_yuan": float(saving),
            "message": (
                f"[AP #149 已拦截等待建议] 下一降费日为 {t_date.isoformat()}（{curr_rate:.2f}%->{new_r:.2f}%，约省 ¥{saving:.2f}），"
                f"但因{'且'.join(reasons)}，不建议延迟卖出。"
            ),
            "suppressed_by_ap149": True,
        }

    return {
        "wait_alert": False,
        "wait_days": None,
        "target_date": None,
        "fee_drop_pct": 0.0,
        "saving_yuan": 0.0,
        "message": "后续无更低赎回费档位。",
        "suppressed_by_ap149": False,
    }


def evaluate_c_to_same_fund_a_switch(
    lot: PositionLot,
    sell_date: date,
    *,
    target_a_buy_fee_pct: Decimal | None = None,
    target_a_free_redemption_days: int = 365,
) -> dict[str, Any]:
    """硬护栏：核查老 C 类份额切回同基金 A 类是否落入 ap-csrc-1y-c-to-a-fee-trap-20261224 陷阱。"""
    if lot.share_class != "C":
        return {
            "applicable": False,
            "verdict": "NOT_C_CLASS",
            "anti_pattern_triggered": None,
            "message": "非 C 类份额，不适用老 C 转同基 A 陷阱核查。",
        }

    held_days = (sell_date - lot.purchase_date).days
    if held_days < 0:
        raise ValueError(f"卖出日 {sell_date} 早于买入日 {lot.purchase_date}")

    # 生效的 C 类销售服务费（新规上限与现有合同）与 A 类 1 折申购费
    eff_c_serv = lot.c_serv_new_pct if (sell_date >= REFORM_EFFECTIVE_DATE and lot.c_serv_new_pct > 0) else lot.c_serv_old_pct
    if eff_c_serv <= 0:
        eff_c_serv = lot.c_serv_old_pct or Decimal("0.20")
    if target_a_buy_fee_pct is None:
        a_buy = lot.a_buy_1zhe_new_pct if (sell_date >= REFORM_EFFECTIVE_DATE and lot.a_buy_1zhe_new_pct > 0) else lot.a_buy_1zhe_old_pct
    else:
        a_buy = _d(target_a_buy_fee_pct)

    red_rate, rule_used, _ = effective_redemption_rate(lot, sell_date)
    gross = lot.market_value
    red_yuan = _money(gross * red_rate / Decimal("100"))
    net_after_red = gross - red_yuan
    # 法定前端申购费 = M - M / (1 + r)
    a_buy_yuan = _money(net_after_red - net_after_red / (Decimal("1") + a_buy / Decimal("100")))
    immediate_switch_cost = red_yuan + a_buy_yuan

    # 证监会公告〔2025〕22号第11条：持有超 365 天不再收销售服务费（先收后返）
    remaining_y1_days = max(0, 365 - held_days)
    if sell_date >= REFORM_EFFECTIVE_DATE:
        if lot.account_type == "otc_direct":
            max_remaining_c_serv_pct = Decimal("0")
        else:
            max_remaining_c_serv_pct = (Decimal(remaining_y1_days) / Decimal("365")) * eff_c_serv
    else:
        pre_2027_rem = min(remaining_y1_days, (REFORM_EFFECTIVE_DATE - sell_date).days)
        post_2027_rem = max(0, remaining_y1_days - pre_2027_rem)
        post_rate = (
            Decimal("0")
            if lot.account_type == "otc_direct"
            else (lot.c_serv_new_pct if lot.c_serv_new_pct > 0 else eff_c_serv)
        )
        max_remaining_c_serv_pct = (
            (Decimal(pre_2027_rem) / Decimal("365")) * eff_c_serv
            + (Decimal(post_2027_rem) / Decimal("365")) * post_rate
        )
    max_remaining_c_serv_yuan = _money(gross * max_remaining_c_serv_pct / Decimal("100"))

    # 数学回本截止持有天数：T_trap = 365 * (1 - (a_buy + red_rate) / eff_c_serv_effective)
    total_switch_pct = red_rate + a_buy
    eff_c_serv_for_trap = (
        (max_remaining_c_serv_pct * Decimal("365") / Decimal(remaining_y1_days))
        if remaining_y1_days > 0 and max_remaining_c_serv_pct > 0
        else eff_c_serv
    )
    trap_day_exact = max(Decimal("0"), Decimal("365") * (Decimal("1") - total_switch_pct / eff_c_serv_for_trap))
    net_loss_yuan = immediate_switch_cost - max_remaining_c_serv_yuan

    # 硬约束触发条件：
    # 1) 持有 > 219 天（覆盖 ap-csrc-1y-c-to-a-fee-trap-20261224 的 219–228 天阈值）
    # 2) 或持有已满 365 天（已彻底免服务费，先收后返）
    # 3) 或剩余一年内最多省下的服务费 <= 立刻切 A 支付的显性换仓成本
    is_trap = (
        held_days >= HARD_OLD_C_TRAP_MIN_DAYS
        or held_days >= 365
        or Decimal(held_days) >= trap_day_exact
        or net_loss_yuan >= Decimal("0")
    )

    if is_trap:
        if held_days >= 365:
            reason_extra = (
                "该笔老 C 已持有满一年（≥365天），按证监会公告〔2025〕22号第11条不再收销售服务费（先收后返），"
                "切回同基 A 纯亏申购费并重算赎回锁！"
            )
        elif net_loss_yuan >= Decimal("0"):
            reason_extra = (
                f"该笔老 C 已持 {held_days} 天（距满 365 天停收服务费仅剩 {remaining_y1_days} 天），"
                f"剩余最多省服务费 ¥{max_remaining_c_serv_yuan:.2f}（{max_remaining_c_serv_pct:.4f}%），"
                f"不抵立刻切同基 A 成本 ¥{immediate_switch_cost:.2f}（净亏 ¥{net_loss_yuan:.2f}，赎回 {red_rate:.2f}% + 申购 {a_buy:.2f}%），"
                f"且将重置 A 类最长 {target_a_free_redemption_days} 天赎回锁。"
            )
        else:
            tiny_gross_save = -net_loss_yuan
            reason_extra = (
                f"该笔老 C 已持 {held_days} 天（已超过 219 天硬防坑线，距满 365 天停收服务费仅剩 {remaining_y1_days} 天），"
                f"剩余最多省服务费 ¥{max_remaining_c_serv_yuan:.2f} 扣立刻切 A 显性费 ¥{immediate_switch_cost:.2f} 后"
                f"名义仅余 ¥{tiny_gross_save:.2f}，远不足以抵补重置 A 类 {target_a_free_redemption_days} 天赎回锁（0.50%–1.50% 惩罚费）与在途踏空风险。"
            )
        return {
            "applicable": True,
            "lot_id": lot.lot_id,
            "fund_code": lot.fund_code,
            "held_days": held_days,
            "remaining_y1_days": remaining_y1_days,
            "verdict": "DO_NOT_SWITCH_SAME_FUND_A",
            "anti_pattern_triggered": "ap-csrc-1y-c-to-a-fee-trap-20261224",
            "rule_used": rule_used,
            "immediate_switch_cost_yuan": float(immediate_switch_cost),
            "max_remaining_c_service_fee_yuan": float(max_remaining_c_serv_yuan),
            "net_loss_if_switched_yuan": float(net_loss_yuan),
            "mathematical_trap_threshold_days": float(round(trap_day_exact, 1)),
            "message": f"[禁止老C换同基A] {reason_extra} 正确做法：老仓继续持有不动，仅把后续新钱改买 1 折 A 类。",
        }

    return {
        "applicable": True,
        "lot_id": lot.lot_id,
        "fund_code": lot.fund_code,
        "held_days": held_days,
        "remaining_y1_days": remaining_y1_days,
        "verdict": "CAUTIOUS_CHECK_REDEMPTION_LOCK",
        "anti_pattern_triggered": None,
        "rule_used": rule_used,
        "immediate_switch_cost_yuan": float(immediate_switch_cost),
        "max_remaining_c_service_fee_yuan": float(max_remaining_c_serv_yuan),
        "net_loss_if_switched_yuan": float(net_loss_yuan),
        "mathematical_trap_threshold_days": float(round(trap_day_exact, 1)),
        "message": (
            f"该笔 C 类仅持 {held_days} 天（低于单笔回本截止日 {trap_day_exact:.1f} 天），"
            f"剩余首年服务费约 ¥{max_remaining_c_serv_yuan:.2f} 高于立即换仓费 ¥{immediate_switch_cost:.2f}（净省约 ¥{-net_loss_yuan:.2f}）；"
            f"但仍须核对换入 A 类是否会重置 {target_a_free_redemption_days} 天赎回锁及在途踏空风险；一般优先「新钱改买 A、老仓到点再定」。"
        ),
    }


def simulate_fifo_sell(
    lots: list[PositionLot],
    *,
    account_id: str,
    fund_code: str,
    sell_date: date,
    sell_shares: Decimal | None = None,
    sell_amount_yuan: Decimal | None = None,
    max_wait_days: int = 15,
) -> dict[str, Any]:
    """在指定账户与基金下执行精确自然日 FIFO 卖出测算。"""
    matched = [l for l in lots if l.account_id == account_id and l.fund_code == fund_code]
    if not matched:
        raise ValueError(f"未在账户 {account_id} 中找到基金 {fund_code} 的持仓批次。")
    matched.sort(key=lambda l: (l.purchase_date, l.lot_id))

    total_avail_shares = sum((l.shares for l in matched), Decimal("0"))
    unit_val = matched[0].unit_value
    if sell_shares is None and sell_amount_yuan is None:
        target_shares = total_avail_shares
    elif sell_shares is not None:
        target_shares = _d(sell_shares)
    else:
        target_shares = _q_shares(_d(sell_amount_yuan) / unit_val)

    if target_shares <= 0:
        raise ValueError("卖出份额或金额必须大于 0。")
    if target_shares > total_avail_shares + Decimal("0.0001"):
        raise ValueError(
            f"卖出份额 {target_shares} 超过可用持仓 {total_avail_shares}（账户 {account_id} / {fund_code}）。"
        )
    target_shares = min(target_shares, total_avail_shares)

    remaining = target_shares
    consumed: list[dict[str, Any]] = []
    total_gross = Decimal("0")
    total_red_fee = Decimal("0")
    tier_breakdown: dict[str, Decimal] = {}
    cliff_alerts: list[dict[str, Any]] = []
    ap149_suppressed: list[dict[str, Any]] = []
    c_guards: list[dict[str, Any]] = []

    for lot in matched:
        if remaining <= Decimal("0"):
            break
        take_shares = min(lot.shares, remaining)
        gross = _money(take_shares * lot.unit_value)
        rate, rule_used, held_days = effective_redemption_rate(lot, sell_date)
        fee = _money(gross * rate / Decimal("100"))
        tier_key = f"{rate:.2f}%"
        tier_breakdown[tier_key] = tier_breakdown.get(tier_key, Decimal("0")) + fee

        cliff = evaluate_cliff_wait(lot, sell_date, gross, max_wait_days=max_wait_days)
        if cliff["wait_alert"]:
            cliff_alerts.append({"lot_id": lot.lot_id, **cliff})
        elif cliff["suppressed_by_ap149"]:
            ap149_suppressed.append({"lot_id": lot.lot_id, **cliff})

        if lot.share_class == "C":
            guard = evaluate_c_to_same_fund_a_switch(lot, sell_date)
            if guard.get("anti_pattern_triggered"):
                c_guards.append(guard)

        consumed.append({
            "lot_id": lot.lot_id,
            "purchase_date": lot.purchase_date.isoformat(),
            "is_pre_2027_lot": lot.is_pre_2027,
            "held_days": held_days,
            "shares_sold": float(_q_shares(take_shares)),
            "shares_remaining": float(_q_shares(lot.shares - take_shares)),
            "gross_yuan": float(gross),
            "redemption_rate_pct": float(rate),
            "redemption_fee_yuan": float(fee),
            "rule_applied": rule_used,
            "cliff_check": cliff,
        })
        total_gross += gross
        total_red_fee += fee
        remaining -= take_shares

    # 若为场内 ETF，另算券商卖出佣金 + 半跳盘口摩擦
    first = matched[0]
    broker_comm = Decimal("0")
    half_tick_yuan = Decimal("0")
    if first.is_etf and total_gross > 0:
        rate_part = _money(total_gross * first.broker_rate_bps / Decimal("10000"))
        broker_comm = max(rate_part, first.broker_min_yuan)
        half_tick_yuan = _money(total_gross * (first.one_tick_bps / Decimal("2")) / Decimal("10000"))

    explicit_cash_fee = total_red_fee + broker_comm
    total_friction = explicit_cash_fee + half_tick_yuan
    eff_cash_bps = round(float(explicit_cash_fee / total_gross * Decimal("10000")), 2) if total_gross > 0 else 0.0
    eff_total_bps = round(float(total_friction / total_gross * Decimal("10000")), 2) if total_gross > 0 else 0.0

    return {
        "account_id": account_id,
        "account_type": first.account_type,
        "fund_code": fund_code,
        "fund_name": first.fund_name,
        "share_class": first.share_class,
        "sell_date": sell_date.isoformat(),
        "total_shares_sold": float(_q_shares(target_shares)),
        "gross_proceeds_yuan": float(total_gross),
        "redemption_fee_yuan": float(total_red_fee),
        "broker_commission_yuan": float(broker_comm),
        "estimated_half_tick_spread_yuan": float(half_tick_yuan),
        "explicit_cash_fee_yuan": float(explicit_cash_fee),
        "total_exit_friction_yuan": float(total_friction),
        "net_cash_proceeds_yuan": float(total_gross - explicit_cash_fee),
        "explicit_fee_bps": eff_cash_bps,
        "total_friction_bps": eff_total_bps,
        "redemption_fee_by_tier_yuan": {k: float(v) for k, v in sorted(tier_breakdown.items())},
        "lots_consumed": consumed,
        "cliff_wait_alerts": cliff_alerts,
        "ap149_suppressed_waits": ap149_suppressed,
        "c_to_a_anti_pattern_guards": c_guards,
    }


def plan_cross_account_sell(
    lots: list[PositionLot],
    *,
    track: str,
    target_amount_yuan: Decimal,
    sell_date: date,
    max_wait_days: int = 15,
) -> dict[str, Any]:
    """跨账户最优卖出排序器：在同赛道下比较券商 ETF 与各场外账户 FIFO 批次，输出最低摩擦变现顺序。

    核心约束：
    - 同一 (account_id, fund_code) 内必须严格按 FIFO 从最早批次开始卖出，绝不可跳批；
    - 跨账户/跨份额（如券商 ETF vs 支付宝 A vs 支付宝 C）可自由决定先卖哪一篮子；
    - 同等显性摩擦下，优先卖出仍在计提销售服务费的 <365 天 C 类，保留已满 365 天零服务费老 C 类。
    """
    target = _money(_d(target_amount_yuan))
    if target <= 0:
        raise ValueError("目标变现金额必须大于 0。")

    scoped = [l for l in lots if l.track == track]
    if not scoped:
        raise ValueError(f"台账中未找到赛道 {track} 的持仓。")

    # 按 (account_id, fund_code) 分桶并各自 FIFO 排序
    buckets: dict[tuple[str, str], list[PositionLot]] = {}
    for l in scoped:
        buckets.setdefault((l.account_id, l.fund_code), []).append(l)
    for b in buckets.values():
        b.sort(key=lambda x: (x.purchase_date, x.lot_id))

    total_track_mv = sum((l.market_value for l in scoped), Decimal("0"))
    if target > total_track_mv + Decimal("0.05"):
        raise ValueError(f"赛道 {track} 总市值 ¥{total_track_mv:.2f} 不足目标卖出额 ¥{target:.2f}。")

    # 为每个桶构建逐段 FIFO 队列状态（追踪剩余可卖份额及已卖金额）
    state: dict[tuple[str, str], dict[str, Any]] = {}
    for key, blist in buckets.items():
        state[key] = {
            "lots": blist,
            "lot_idx": 0,
            "lot_rem_shares": blist[0].shares,
            "sold_shares": Decimal("0"),
            "sold_gross": Decimal("0"),
            "etf_min_fee_paid": False,
        }

    # 贪心按当前桶首部批次边际摩擦成本（bps）逐步抽钱，兼顾 ETF 最低 5 元一次性门槛
    remaining_need = target
    while remaining_need > Decimal("0.01"):
        candidates: list[tuple[Decimal, int, tuple[str, str], Decimal]] = []
        for key, st in state.items():
            if st["lot_idx"] >= len(st["lots"]):
                continue
            lot = st["lots"][st["lot_idx"]]
            rem_mv = _money(st["lot_rem_shares"] * lot.unit_value)
            if rem_mv <= Decimal("0"):
                continue
            chunk = min(remaining_need, rem_mv)

            if lot.is_etf:
                # 估算如果从此 ETF 桶取 chunk 的边际新增费用（含最低 5 元摊销 + 半跳价差）
                new_gross = st["sold_gross"] + chunk
                old_comm = (
                    max(_money(st["sold_gross"] * lot.broker_rate_bps / Decimal("10000")), lot.broker_min_yuan)
                    if st["sold_gross"] > 0
                    else Decimal("0")
                )
                new_comm = max(_money(new_gross * lot.broker_rate_bps / Decimal("10000")), lot.broker_min_yuan)
                marg_comm = new_comm - old_comm
                marg_spread = _money(chunk * (lot.one_tick_bps / Decimal("2")) / Decimal("10000"))
                marg_bps = (marg_comm + marg_spread) / chunk * Decimal("10000")
                # 若同为 0 赎回费，ETF 排在“仍在扣服务费的新C”之后、已满1年老C之前
                tie_prio = 2
            else:
                red_rate, _, held_days = effective_redemption_rate(lot, sell_date)
                marg_bps = red_rate * Decimal("100")
                # 优先级：0 = 仍在扣服务费的 <365d C类（若免赎优先清理掉省服务费）；
                # 1 = 普通 A 类；3 = 已满 365 天零服务费老 C 类（保留不轻易动）
                if lot.share_class == "C" and held_days < 365 and lot.account_type != "otc_direct":
                    tie_prio = 0
                elif lot.share_class == "C" and held_days >= 365:
                    tie_prio = 3
                else:
                    tie_prio = 1

            candidates.append((marg_bps, tie_prio, key, chunk))

        if not candidates:
            break
        candidates.sort(key=lambda x: (x[0], x[1], x[2]))
        _, _, best_key, take_yuan = candidates[0]
        st = state[best_key]
        lot = st["lots"][st["lot_idx"]]
        take_shares = min(st["lot_rem_shares"], _q_shares(take_yuan / lot.unit_value))
        if take_shares <= Decimal("0"):
            break
        actual_yuan = _money(take_shares * lot.unit_value)
        st["sold_shares"] += take_shares
        st["sold_gross"] += actual_yuan
        st["lot_rem_shares"] -= take_shares
        if st["lot_rem_shares"] <= Decimal("0.0001"):
            st["lot_idx"] += 1
            if st["lot_idx"] < len(st["lots"]):
                st["lot_rem_shares"] = st["lots"][st["lot_idx"]].shares
        remaining_need = max(Decimal("0"), target - sum((v["sold_gross"] for v in state.values()), Decimal("0")))

    # 用精确的 simulate_fifo_sell 核算每个被选中的账户/基金（零误差！）
    legs: list[dict[str, Any]] = []
    for (acc_id, fcode), st in state.items():
        if st["sold_shares"] > Decimal("0"):
            legs.append(
                simulate_fifo_sell(
                    scoped,
                    account_id=acc_id,
                    fund_code=fcode,
                    sell_date=sell_date,
                    sell_shares=st["sold_shares"],
                    max_wait_days=max_wait_days,
                )
            )
    legs.sort(key=lambda x: (x["total_friction_bps"], x["account_id"], x["fund_code"]))

    opt_gross = round(sum(l["gross_proceeds_yuan"] for l in legs), 2)
    opt_cash_fee = round(sum(l["explicit_cash_fee_yuan"] for l in legs), 2)
    opt_total_friction = round(sum(l["total_exit_friction_yuan"] for l in legs), 2)

    # 对照基准：单账户硬卖（如只卖某个持仓充足的场外账户或 ETF 账户）
    single_account_benchmarks: list[dict[str, Any]] = []
    for (acc_id, fcode), blist in sorted(buckets.items()):
        mv = sum((l.market_value for l in blist), Decimal("0"))
        if mv >= target - Decimal("0.05"):
            sim = simulate_fifo_sell(
                scoped,
                account_id=acc_id,
                fund_code=fcode,
                sell_date=sell_date,
                sell_amount_yuan=min(target, mv),
                max_wait_days=max_wait_days,
            )
            single_account_benchmarks.append({
                "account_id": acc_id,
                "fund_code": fcode,
                "fund_name": sim["fund_name"],
                "explicit_cash_fee_yuan": sim["explicit_cash_fee_yuan"],
                "total_exit_friction_yuan": sim["total_exit_friction_yuan"],
                "total_friction_bps": sim["total_friction_bps"],
            })

    return {
        "track": track,
        "sell_date": sell_date.isoformat(),
        "target_amount_yuan": float(target),
        "planned_gross_yuan": opt_gross,
        "optimal_explicit_cash_fee_yuan": opt_cash_fee,
        "optimal_total_exit_friction_yuan": opt_total_friction,
        "optimal_total_friction_bps": round(opt_total_friction / opt_gross * 10000.0, 2) if opt_gross > 0 else 0.0,
        "legs": legs,
        "single_account_benchmarks": single_account_benchmarks,
    }


def _print_fifo_result(res: dict[str, Any]) -> None:
    print(f"=== FIFO 卖出精算：{res['account_id']} / {res['fund_code']} {res['fund_name']}（卖出日 {res['sell_date']}）===")
    print(
        f"卖出份额: {res['total_shares_sold']:.4f} | 卖出总额: ¥{res['gross_proceeds_yuan']:,.2f} | "
        f"赎回费: ¥{res['redemption_fee_yuan']:,.2f} | 佣金: ¥{res['broker_commission_yuan']:,.2f} | "
        f"半跳价差估: ¥{res['estimated_half_tick_spread_yuan']:,.2f} | "
        f"总摩擦: ¥{res['total_exit_friction_yuan']:,.2f} ({res['total_friction_bps']:.2f} bps) | "
        f"到手现金: ¥{res['net_cash_proceeds_yuan']:,.2f}"
    )
    print(f"按档位拆分赎回费: {json.dumps(res['redemption_fee_by_tier_yuan'], ensure_ascii=False)}")
    for c in res["lots_consumed"]:
        tag = "2027前老仓" if c["is_pre_2027_lot"] else "2027后新仓"
        print(
            f"  - 批次 {c['lot_id']} ({tag}, 买于 {c['purchase_date']}, 持 {c['held_days']}天): "
            f"卖 {c['shares_sold']:.2f} 份 = ¥{c['gross_yuan']:,.2f} | "
            f"赎回费率 {c['redemption_rate_pct']:.2f}% -> ¥{c['redemption_fee_yuan']:,.2f} [{c['rule_applied']}]"
        )
    for a in res["cliff_wait_alerts"]:
        print(f"  [!] {a['lot_id']} {a['message']}")
    for s in res["ap149_suppressed_waits"]:
        print(f"  [i] {s['lot_id']} {s['message']}")
    for g in res["c_to_a_anti_pattern_guards"]:
        print(f"  [BLOCK] {g['lot_id']} {g['message']}")


def _print_cross_plan(plan: dict[str, Any]) -> None:
    print(f"=== 跨账户最优卖出方案：赛道 {plan['track']} | 目标 ¥{plan['target_amount_yuan']:,.2f} | 日期 {plan['sell_date']} ===")
    print(
        f"最优组合卖出额: ¥{plan['planned_gross_yuan']:,.2f} | 显性现金费: ¥{plan['optimal_explicit_cash_fee_yuan']:,.2f} | "
        f"含半跳总摩擦: ¥{plan['optimal_total_exit_friction_yuan']:,.2f} ({plan['optimal_total_friction_bps']:.2f} bps)"
    )
    for idx, leg in enumerate(plan["legs"], 1):
        print(
            f"  第 {idx} 步: {leg['account_id']} / {leg['fund_code']} {leg['fund_name']} "
            f"卖 ¥{leg['gross_proceeds_yuan']:,.2f} -> 现金费 ¥{leg['explicit_cash_fee_yuan']:,.2f} "
            f"(总摩擦 ¥{leg['total_exit_friction_yuan']:,.2f}, {leg['total_friction_bps']:.2f} bps)"
        )
        for a in leg["cliff_wait_alerts"]:
            print(f"      [!] {a['lot_id']} {a['message']}")
        for s in leg["ap149_suppressed_waits"]:
            print(f"      [i] {s['lot_id']} {s['message']}")
    if plan["single_account_benchmarks"]:
        print("单账户硬卖对照:")
        for b in plan["single_account_benchmarks"]:
            diff = round(b["total_exit_friction_yuan"] - plan["optimal_total_exit_friction_yuan"], 2)
            print(
                f"  - 若单卖 {b['account_id']} / {b['fund_code']} {b['fund_name']}: "
                f"现金费 ¥{b['explicit_cash_fee_yuan']:,.2f}, 总摩擦 ¥{b['total_exit_friction_yuan']:,.2f} "
                f"({b['total_friction_bps']:.2f} bps, 最优方案省 ¥{diff:,.2f})"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="多账户 FIFO 批次赎回费精算与跨账户卖出排序器")
    parser.add_argument("--ledger", type=Path, required=True, help="匿名批次台账路径 (.json 或 .csv)")
    parser.add_argument("--sell-date", required=True, help="拟卖出日期 YYYY-MM-DD")
    parser.add_argument("--account", help="单账户 FIFO 测算：账户 ID")
    parser.add_argument("--fund", help="单账户 FIFO 测算：基金代码")
    parser.add_argument("--sell-amount", type=float, help="拟卖出金额（元）")
    parser.add_argument("--sell-shares", type=float, help="拟卖出份额")
    parser.add_argument("--cross-track", help="跨账户最优卖出模式：赛道名（如 CN_SEMI / CN_HS300 / US_SP500）")
    parser.add_argument("--switch-audit-lot", help="核查指定老 C 批次换回同基 A 是否触发防坑拦截")
    parser.add_argument("--max-wait-days", type=int, default=15, help="短断崖等待提示上限天数（硬封顶 15 天）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    args = parser.parse_args(argv)

    lots = load_ledger(args.ledger)
    sell_dt = date.fromisoformat(args.sell_date)

    if args.switch_audit_lot:
        lot = next((l for l in lots if l.lot_id == args.switch_audit_lot), None)
        if lot is None:
            raise SystemExit(f"未找到批次 {args.switch_audit_lot}")
        out = evaluate_c_to_same_fund_a_switch(lot, sell_dt)
        print(json.dumps(out, ensure_ascii=False, indent=2) if args.json else out["message"])
        return 0

    if args.cross_track:
        if args.sell_amount is None:
            parser.error("--cross-track 模式必须提供 --sell-amount")
        plan = plan_cross_account_sell(
            lots,
            track=args.cross_track,
            target_amount_yuan=_d(args.sell_amount),
            sell_date=sell_dt,
            max_wait_days=args.max_wait_days,
        )
        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            _print_cross_plan(plan)
        return 0

    if not (args.account and args.fund):
        parser.error("请指定 --account 与 --fund，或使用 --cross-track / --switch-audit-lot")

    res = simulate_fifo_sell(
        lots,
        account_id=args.account,
        fund_code=args.fund,
        sell_date=sell_dt,
        sell_shares=_d(args.sell_shares) if args.sell_shares is not None else None,
        sell_amount_yuan=_d(args.sell_amount) if args.sell_amount is not None else None,
        max_wait_days=args.max_wait_days,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_fifo_result(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
