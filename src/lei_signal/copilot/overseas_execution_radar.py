"""节后美股场外额度与低溢价执行雷达。

复用海外场外基金盘点、场内跨境基金溢价与公募费率档案的只读能力，
自动区分海外节假日休市暂停与正常交易日额度管控，按标普500与纳指100
分别输出场外 A 类清单、场内实时溢价三档分级与目标金额拆批滚换方案。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import math
from pathlib import Path
import sys
from typing import Any, Callable
from zoneinfo import ZoneInfo

from lei_signal.copilot.overseas_otc_audit import (
    NASDAQ100_OTC_UNIVERSE,
    SP500_OTC_UNIVERSE,
    _fetch_tiantian_snapshot,
    parse_free_redemption_hint,
)
from lei_signal.fundamentals.etf_premium import (
    CROSS_BORDER_WATCHLIST,
    build_cross_border_premium,
)
from lei_signal.fundamentals.fund_switch_breakeven import (
    PublicFundFeeProfile,
    _load_disk_profile,
    _parse_pct,
    _sub_fee,
    fetch_public_fund_fees,
)

_CN = ZoneInfo("Asia/Shanghai")
_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

PREMIUM_CONSIDERABLE_MAX_PCT = 2.0
PREMIUM_CAUTION_MAX_PCT = 3.0
LARGE_ORDER_TIER_THRESHOLD_YUAN = 500_000.0
LONG_ROLLING_WARNING_DAYS = 10

ALIPAY_CONFIRMATION_NOTICE_CN = (
    "下单前须核对支付宝确认页实时额度、当日申购开放状态与实际折扣费率；"
    "基金公司可能盘中临时调降限额或发布暂停公告。"
)

TRACK_SPECS: dict[str, dict[str, Any]] = {
    "sp500": {
        "key": "sp500",
        "label_cn": "标普500",
        "etf_index_group": "标普500",
        "otc_universe": SP500_OTC_UNIVERSE,
    },
    "ndx100": {
        "key": "ndx100",
        "label_cn": "纳指100",
        "etf_index_group": "纳指100",
        "otc_universe": NASDAQ100_OTC_UNIVERSE,
    },
}


def _easter_sunday(year: int) -> date:
    """按格里高利历算法计算指定年份复活节周日日期。"""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month = (h + el - 7 * m + 114) // 31
    day = ((h + el - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """返回指定年月第 n 个星期 weekday（周一为 0）。"""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    """返回指定年月最后一个星期 weekday（周一为 0）。"""
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last = next_month - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _observed_fixed_holiday(
    year: int,
    month: int,
    day: int,
    *,
    observe_saturday: bool = True,
) -> tuple[date | None, bool]:
    """按美股交易所规则计算固定日期法定节假日的实际休市日与是否顺延。"""
    raw = date(year, month, day)
    wd = raw.weekday()
    if wd == 5:
        if not observe_saturday:
            return None, False
        return raw - timedelta(days=1), True
    if wd == 6:
        return raw + timedelta(days=1), True
    return raw, False


def us_market_holidays(year: int) -> dict[date, str]:
    """返回指定公历年美股全天法定休市日及中文名称。"""
    holidays: dict[date, str] = {}

    def _add_fixed(month: int, day: int, name: str, *, observe_saturday: bool = True) -> None:
        obs, shifted = _observed_fixed_holiday(
            year, month, day, observe_saturday=observe_saturday
        )
        if obs is not None and obs.year == year:
            holidays[obs] = f"{name}（顺延休市）" if shifted else name

    _add_fixed(1, 1, "元旦", observe_saturday=False)
    holidays[_nth_weekday_of_month(year, 1, 0, 3)] = "马丁·路德·金纪念日"
    holidays[_nth_weekday_of_month(year, 2, 0, 3)] = "总统日"
    holidays[_easter_sunday(year) - timedelta(days=2)] = "耶稣受难日"
    holidays[_last_weekday_of_month(year, 5, 0)] = "阵亡将士纪念日"
    if year >= 2022:
        _add_fixed(6, 19, "六月节", observe_saturday=True)
    _add_fixed(7, 4, "美国独立日", observe_saturday=True)
    holidays[_nth_weekday_of_month(year, 9, 0, 1)] = "美国劳动节"
    holidays[_nth_weekday_of_month(year, 11, 3, 4)] = "感恩节"
    _add_fixed(12, 25, "圣诞节", observe_saturday=True)
    return holidays


def us_early_close_days(year: int) -> dict[date, str]:
    """返回指定公历年美股常规提前休市日及中文说明。"""
    full_holidays = us_market_holidays(year)
    early: dict[date, str] = {}

    jul3 = date(year, 7, 3)
    if jul3.weekday() < 4 and jul3 not in full_holidays:
        early[jul3] = "美国独立日前一日（美股提前休市）"

    day_after_thanksgiving = _nth_weekday_of_month(year, 11, 3, 4) + timedelta(days=1)
    if day_after_thanksgiving not in full_holidays:
        early[day_after_thanksgiving] = "感恩节次日（美股提前休市）"

    christmas_eve = date(year, 12, 24)
    if christmas_eve.weekday() < 4 and christmas_eve not in full_holidays:
        early[christmas_eve] = "圣诞平安夜（美股提前休市）"

    return early


def is_us_trading_day(day: date) -> bool:
    """判断给定日期是否为美股交易日（排除周末及法定全天休市日）。"""
    return day.weekday() < 5 and day not in us_market_holidays(day.year)


def next_us_trading_day(day: date) -> date:
    """返回严格晚于给定日期的首个美股交易日。"""
    cursor = day + timedelta(days=1)
    for _ in range(30):
        if is_us_trading_day(cursor):
            return cursor
        cursor += timedelta(days=1)
    raise ValueError(f"{day.isoformat()} 之后 30 天内未找到美股交易日。")


def _format_date_with_weekday(day: date) -> str:
    return f"{day.isoformat()}（{_WEEKDAY_CN[day.weekday()]}）"


def evaluate_market_pause_regime(
    target_date: date,
    otc_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """结合美股节假日日历与场外实测状态，区分节假日休市暂停与正常交易日额度管控。"""
    fetched_rows = [r for r in otc_rows if r.get("fetched")]
    open_count = sum(1 for r in fetched_rows if r.get("is_open_today"))
    suspended_count = sum(1 for r in fetched_rows if r.get("state") == "suspended")
    all_suspended = bool(fetched_rows) and open_count == 0 and suspended_count == len(fetched_rows)

    holidays_this_year = us_market_holidays(target_date.year)
    early_days = us_early_close_days(target_date.year)
    tomorrow = target_date + timedelta(days=1)
    tomorrow_holiday = us_market_holidays(tomorrow.year).get(tomorrow)
    yesterday = target_date - timedelta(days=1)
    yesterday_holiday = us_market_holidays(yesterday.year).get(yesterday)
    next_open = next_us_trading_day(target_date)
    next_open_cn = _format_date_with_weekday(next_open)

    is_holiday_pause = False
    regime = "normal_trading_day"
    holiday_name: str | None = None
    partial_open_in_holiday = False
    upcoming_holiday_notice_cn: str | None = None

    if target_date in holidays_this_year:
        is_holiday_pause = True
        regime = "overseas_holiday_pause"
        holiday_name = holidays_this_year[target_date]
        label_cn = "海外节假日休市暂停"
        reason_cn = (
            f"今日 {_format_date_with_weekday(target_date)} 为美股{holiday_name}全天休市，"
            "境内跨境基金同步暂停申购，不属于永久限购或正常交易日额度耗尽。"
        )
        partial_open_in_holiday = open_count > 0
    elif target_date.weekday() >= 5:
        is_holiday_pause = True
        regime = "overseas_holiday_pause"
        if yesterday_holiday:
            holiday_name = f"{yesterday_holiday}后周末休市"
            reason_cn = (
                f"今日 {_format_date_with_weekday(target_date)} 处于美股{yesterday_holiday}后的周末休市时段，"
                "境内跨境基金无法确认当日申购，请等节后首个美股交易日重查。"
            )
        elif tomorrow_holiday:
            holiday_name = f"{tomorrow_holiday}前周末休市"
            reason_cn = (
                f"今日 {_format_date_with_weekday(target_date)} 为周末且次日 {tomorrow.isoformat()} 美股{tomorrow_holiday}休市，"
                "请等节后首个美股交易日重查。"
            )
        else:
            holiday_name = "周末休市"
            reason_cn = (
                f"今日 {_format_date_with_weekday(target_date)} 为周末休市，场外基金非交易日不确认申购，"
                "请等下个美股交易日重查。"
            )
        label_cn = "海外节假日及周末休市暂停"
        partial_open_in_holiday = open_count > 0
    elif target_date in early_days and (
        (target_date.month == 12 and target_date.day == 24)
        or tomorrow_holiday is not None
        or all_suspended
    ):
        is_holiday_pause = True
        regime = "overseas_holiday_pause"
        holiday_name = early_days[target_date]
        label_cn = "海外节假日休市暂停"
        if tomorrow_holiday:
            reason_cn = (
                f"今日 {_format_date_with_weekday(target_date)} 为{holiday_name}，"
                f"且次日 {_format_date_with_weekday(tomorrow)} 美股{tomorrow_holiday}全天休市，"
                "境内跨境基金同步进入节假日暂停申购窗口，不属于永久限购或正常交易日额度暂停。"
            )
        else:
            reason_cn = (
                f"今日 {_format_date_with_weekday(target_date)} 为{holiday_name}，"
                "已核查场外跨境基金全部暂停申购，属节假日暂停窗口，不属于永久限购。"
            )
        partial_open_in_holiday = open_count > 0
    elif tomorrow_holiday is not None and all_suspended:
        is_holiday_pause = True
        regime = "overseas_holiday_pause"
        holiday_name = f"{tomorrow_holiday}节前暂停申购窗口"
        label_cn = "海外节假日休市暂停"
        reason_cn = (
            f"次日 {_format_date_with_weekday(tomorrow)} 为美股{tomorrow_holiday}全天休市，"
            f"今日 {_format_date_with_weekday(target_date)} 全部已核查场外基金均暂停申购，"
            "属境内跨境基金节前暂停申购窗口，不属于日常额度耗尽。"
        )
    else:
        if all_suspended:
            label_cn = "正常交易日额度暂停"
            reason_cn = (
                f"今日 {_format_date_with_weekday(target_date)} 为正常美股交易日（非海外法定节假日），"
                "但已核查场外基金全部暂停申购，属于基金公司常规境外额度管控。"
            )
        else:
            label_cn = "正常交易日额度运行（含限额与暂停）"
            reason_cn = (
                f"今日 {_format_date_with_weekday(target_date)} 为正常美股交易日（非海外法定节假日），"
                "各基金开放、限大额或暂停申购均反映当前真实日常额度状态。"
            )
        if tomorrow_holiday:
            upcoming_holiday_notice_cn = (
                f"提示：次日 {_format_date_with_weekday(tomorrow)} 为美股{tomorrow_holiday}休市，"
                "部分跨境基金可能提前关闭申购，下单前请务必核对确认页。"
            )
        elif target_date in early_days:
            upcoming_holiday_notice_cn = (
                f"提示：今日为{early_days[target_date]}，部分跨境基金可能提前截单或暂停申购。"
            )

    if partial_open_in_holiday:
        reason_cn += "（注意：个别第三方销售页仍显示开放或限大额，可能存在公告同步延迟，请以支付宝确认页为准。）"

    recheck_plan: dict[str, Any] | None = None
    if is_holiday_pause:
        recheck_plan = {
            "next_us_trading_day": next_open.isoformat(),
            "next_us_trading_day_cn": next_open_cn,
            "recheck_points_cn": [
                f"节后首个美股交易日 {next_open_cn} 10:00 至 14:30 重新核查开放名单与单日限额，避免错过 15:00 截单。",
                "先核对各赛道预选「1 主力 + 1 备选」是否解除暂停；暂停前页面留存限额仅供排程参考，节后须按实测限额执行。",
                "若节后场外额度仍明显偏小，再核查同赛道场内跨境基金实时溢价是否回落到 2% 以内；溢价高于 3% 一律不追高。",
                ALIPAY_CONFIRMATION_NOTICE_CN,
            ],
        }

    return {
        "regime": regime,
        "is_holiday_pause": is_holiday_pause,
        "label_cn": label_cn,
        "holiday_name": holiday_name,
        "reason_cn": reason_cn,
        "upcoming_holiday_notice_cn": upcoming_holiday_notice_cn,
        "partial_open_during_holiday_window": partial_open_in_holiday,
        "next_us_trading_day": next_open.isoformat(),
        "next_us_trading_day_cn": next_open_cn,
        "recheck_plan": recheck_plan,
        "checked_otc_count": len(fetched_rows),
        "open_otc_count": open_count,
        "suspended_otc_count": suspended_count,
    }


def classify_radar_premium_tier(premium_pct: float | None) -> tuple[str, str]:
    """按雷达三档红线划分场内跨境基金实时溢价。"""
    if (
        type(premium_pct) not in (int, float)
        or not math.isfinite(premium_pct)
        or premium_pct <= -100.0
    ):
        return "unavailable", "溢价待核"
    if premium_pct <= PREMIUM_CONSIDERABLE_MAX_PCT:
        return "considerable", "≤2% 可考虑"
    if premium_pct <= PREMIUM_CAUTION_MAX_PCT:
        return "caution", "2%–3% 警示"
    return "high_risk", ">3% 高风险禁追高"


def _free_redemption_from_profile(profile: PublicFundFeeProfile) -> tuple[int | None, str]:
    for tier in profile.redemptions:
        if tier.rate_pct == 0.0:
            days = int(tier.min_days)
            if days == 0:
                return 0, "免赎回费"
            if days % 365 == 0:
                return days, f"满 {days // 365} 年免赎回费"
            return days, f"满 {days} 天免赎回费"
    return None, "免赎回费持有期未核实"


def _default_fee_profile_loader(
    code: str,
    checked_on: str,
    *,
    allow_live_fallback: bool = False,
) -> PublicFundFeeProfile | None:
    cached = _load_disk_profile(code, checked_on)
    if cached is not None:
        return cached
    if not allow_live_fallback:
        return None
    try:
        return fetch_public_fund_fees(code)
    except Exception:
        return None


def _build_otc_record(
    code: str,
    display_name: str,
    track_key: str,
    snapshot: dict[str, Any] | None,
    profile: PublicFundFeeProfile | None,
    target_amount: float,
) -> dict[str, Any]:
    if snapshot is None:
        return {
            "code": code,
            "name": display_name,
            "track": track_key,
            "fetched": False,
            "state": "unfetched",
            "status_cn": "销售页未取回",
            "is_open_today": False,
        }

    state = str(snapshot.get("state") or "unknown")
    status_cn = str(snapshot.get("status_cn") or "开放情况未核实")
    is_open_today = state in ("open", "limited")
    explicitly_unlimited = bool(snapshot.get("explicitly_unlimited"))
    raw_cap = snapshot.get("daily_cap_yuan")
    cap_val = (
        float(raw_cap)
        if type(raw_cap) in (int, float) and math.isfinite(raw_cap) and raw_cap > 0
        else None
    )
    min_raw = snapshot.get("minimum_yuan")
    minimum_yuan = (
        float(min_raw)
        if type(min_raw) in (int, float) and math.isfinite(min_raw) and min_raw > 0
        else None
    )

    today_unlimited = bool(is_open_today and explicitly_unlimited and cap_val is None)
    today_cap_yuan: float | None = (
        None if today_unlimited else (cap_val if is_open_today else 0.0)
    )
    last_known_cap_yuan: float | None = cap_val
    cap_below_minimum = bool(
        minimum_yuan is not None and cap_val is not None and cap_val < minimum_yuan
    )

    std_pct = _parse_pct(str(snapshot.get("standard_purchase_fee") or ""))
    disc_pct = _parse_pct(str(snapshot.get("purchase_fee_offer") or ""))
    buy_fee_source = "sales_page_discount" if disc_pct is not None else "missing"

    annual_run_pct_raw = snapshot.get("annual_run_pct")
    annual_run_pct = (
        round(float(annual_run_pct_raw), 2)
        if type(annual_run_pct_raw) in (int, float) and math.isfinite(annual_run_pct_raw)
        else None
    )
    mgmt_pct: float | None = None
    cust_pct: float | None = None
    serv_pct: float | None = None

    free_days = snapshot.get("free_redemption_days")
    free_label = str(snapshot.get("free_redemption_cn") or "")
    if free_days is None and snapshot.get("redemption_rows"):
        free_days, free_label = parse_free_redemption_hint(snapshot.get("redemption_rows"))
    if not free_label:
        free_label = "免赎回费持有期未核实"

    if profile is not None and profile.channel == "otc":
        mgmt_pct = round(float(profile.mgmt_pct), 4)
        cust_pct = round(float(profile.cust_pct), 4)
        serv_pct = round(float(profile.serv_pct), 4)
        annual_run_pct = round(float(profile.annual_run_pct), 2)
        if profile.subscriptions:
            amt_dec = Decimal(str(round(target_amount, 2)))
            _, prof_disc_pct, _ = _sub_fee(profile, amt_dec, use_discount=True)
            _, prof_std_pct, _ = _sub_fee(profile, amt_dec, use_discount=False)
            if prof_disc_pct is not None:
                disc_pct = round(float(prof_disc_pct), 4)
                buy_fee_source = "fee_profile_discount"
            if prof_std_pct is not None:
                std_pct = round(float(prof_std_pct), 4)
        if free_days is None and profile.redemptions:
            free_days, free_label = _free_redemption_from_profile(profile)

    if disc_pct is None and std_pct is not None:
        disc_pct = round(std_pct * 0.1, 4)
        buy_fee_source = "estimated_1zhe_from_standard"

    if disc_pct is not None:
        fee_txt = f"{disc_pct:.2f}%" if math.isclose(round(disc_pct, 2), disc_pct, abs_tol=1e-6) else f"{disc_pct:g}%"
        alipay_fee_cn = (
            f"{fee_txt}（按原费率1折估算）"
            if buy_fee_source == "estimated_1zhe_from_standard"
            else fee_txt
        )
    else:
        alipay_fee_cn = "待核"

    if today_unlimited:
        cap_display_cn = "不限额"
    elif is_open_today and today_cap_yuan is not None:
        cap_display_cn = f"单日限 {today_cap_yuan:g} 元"
        if cap_below_minimum:
            cap_display_cn += f"（低于申购起点 {minimum_yuan:g} 元）"
    elif is_open_today:
        cap_display_cn = "单日限额待核"
    elif last_known_cap_yuan is not None:
        cap_display_cn = f"今日暂停（最近已知限额 {last_known_cap_yuan:g} 元，非今日可买）"
    else:
        cap_display_cn = "今日暂停（最近已知限额待核）"

    return {
        "code": code,
        "name": display_name,
        "official_page_name": str(snapshot.get("name") or display_name),
        "track": track_key,
        "fetched": True,
        "state": state,
        "status_cn": status_cn,
        "is_open_today": is_open_today,
        "today_unlimited": today_unlimited,
        "today_cap_yuan": today_cap_yuan,
        "last_known_cap_yuan": last_known_cap_yuan,
        "cap_display_cn": cap_display_cn,
        "minimum_yuan": minimum_yuan,
        "cap_below_minimum": cap_below_minimum,
        "dca_supported": snapshot.get("dca_supported"),
        "alipay_1zhe_buy_fee_pct": disc_pct,
        "alipay_1zhe_buy_fee_cn": alipay_fee_cn,
        "standard_buy_fee_pct": std_pct,
        "buy_fee_source": buy_fee_source,
        "annual_run_pct": annual_run_pct,
        "mgmt_pct": mgmt_pct,
        "cust_pct": cust_pct,
        "serv_pct": serv_pct,
        "free_redemption_days": int(free_days) if free_days is not None else None,
        "free_redemption_cn": free_label,
        "source_url": snapshot.get("source_url"),
    }


def _candidate_rank_key(
    row: dict[str, Any],
    target_amount: float,
    *,
    use_last_known_cap: bool,
) -> tuple[Any, ...]:
    unlimited = (not use_last_known_cap) and bool(row.get("today_unlimited"))
    cap = row.get("last_known_cap_yuan") if use_last_known_cap else row.get("today_cap_yuan")
    cap_below_min = bool(row.get("cap_below_minimum"))

    if unlimited:
        cap_tier = 0
        effective_cap = float(target_amount)
        raw_cap_tie = float("inf")
    elif cap is not None and cap > 0 and not cap_below_min:
        cap_tier = 0
        effective_cap = min(float(cap), float(target_amount))
        raw_cap_tie = float(cap)
    elif cap is not None and cap > 0 and cap_below_min:
        cap_tier = 1
        effective_cap = min(float(cap), float(target_amount))
        raw_cap_tie = float(cap)
    else:
        cap_tier = 2
        effective_cap = 0.0
        raw_cap_tie = 0.0

    buy_fee = (
        float(row["alipay_1zhe_buy_fee_pct"])
        if row.get("alipay_1zhe_buy_fee_pct") is not None
        else 99.0
    )
    run_fee = (
        float(row["annual_run_pct"])
        if row.get("annual_run_pct") is not None
        else 99.0
    )
    total_fee = round(run_fee + buy_fee, 4)
    free_days = (
        int(row["free_redemption_days"])
        if row.get("free_redemption_days") is not None
        else 99_999
    )
    return (cap_tier, -effective_cap, total_fee, run_fee, free_days, -raw_cap_tie, str(row["code"]))


def _pick_summary(row: dict[str, Any] | None, *, use_last_known_cap: bool) -> dict[str, Any] | None:
    if row is None:
        return None
    cap = row.get("last_known_cap_yuan") if use_last_known_cap else row.get("today_cap_yuan")
    unlimited = (not use_last_known_cap) and bool(row.get("today_unlimited"))
    return {
        "code": row["code"],
        "name": row["name"],
        "status_cn": row["status_cn"],
        "unlimited": unlimited,
        "daily_cap_yuan": None if unlimited else cap,
        "cap_below_minimum": bool(row.get("cap_below_minimum")),
        "alipay_1zhe_buy_fee_pct": row.get("alipay_1zhe_buy_fee_pct"),
        "alipay_1zhe_buy_fee_cn": row.get("alipay_1zhe_buy_fee_cn"),
        "annual_run_pct": row.get("annual_run_pct"),
        "free_redemption_days": row.get("free_redemption_days"),
        "free_redemption_cn": row.get("free_redemption_cn"),
    }


def _describe_batch_split(
    target_amount: float,
    primary: dict[str, Any],
    backup: dict[str, Any] | None,
    p_cap: float,
    b_cap: float,
    *,
    is_hypothetical: bool,
    is_holiday_pause: bool = False,
) -> tuple[int, str]:
    pair_cap = round(p_cap + b_cap, 2)
    batches = math.ceil(target_amount / pair_cap)
    if is_hypothetical:
        prefix = "假设节后恢复至最近已知限额" if is_holiday_pause else "假设恢复至最近已知限额"
    else:
        prefix = "按今日实测开放限额"
    if p_cap >= target_amount:
        backup_note = (
            f"，备选 {backup['name']}（{backup['code']}，单日 {b_cap:g} 元）留作盘中缩额兜底"
            if backup and b_cap > 0
            else ""
        )
        text = (
            f"{prefix}，主力 {primary['name']}（{primary['code']}）单日 {p_cap:g} 元已覆盖目标 {target_amount:g} 元，"
            f"1 个交易日 1 批即可承接完成{backup_note}。"
        )
        return 1, text

    full_days = int(target_amount // pair_cap)
    remainder = round(target_amount - full_days * pair_cap, 2)
    if remainder <= 0.005:
        detail = f"每批合计 {pair_cap:g} 元，主力 {p_cap:g} 元" + (
            f" + 备选 {b_cap:g} 元" if backup and b_cap > 0 else ""
        )
    else:
        last_p = round(min(remainder, p_cap), 2)
        last_b = round(max(0.0, remainder - last_p), 2)
        last_parts = f"主力 {last_p:g} 元" + (f" + 备选 {last_b:g} 元" if last_b > 0 else "")
        last_detail = f"末批 {remainder:g} 元、{last_parts}"
        if full_days == 1:
            detail = f"第 1 批 {pair_cap:g} 元，{last_detail}"
        elif full_days > 1:
            detail = f"前 {full_days} 批每批 {pair_cap:g} 元，{last_detail}"
        else:
            detail = last_detail

    text = (
        f"{prefix}，「1 主力 + 1 备选」单日合计 {pair_cap:g} 元，目标 {target_amount:g} 元需拆成 "
        f"{batches} 个交易日 / {batches} 批同敞口滚换（{detail}），"
        "每批于 15:00 前同步申购新场外份额并等额赎回原持仓，避免全额卖出后因限额买不进而空仓。"
    )
    if batches > LONG_ROLLING_WARNING_DAYS:
        text += (
            f"（耗时提示：拆 {batches} 个交易日周期较长，建议持续留意高限额基金是否恢复开放，"
            "切勿因场外限额而去追高溢价超过 3% 的场内基金。）"
        )
    return batches, text


def _build_execution_plan(
    track_label: str,
    fetched_rows: list[dict[str, Any]],
    target_amount: float,
    *,
    is_holiday_pause: bool,
    next_us_trading_day_cn: str,
) -> dict[str, Any]:
    open_rows = [r for r in fetched_rows if r.get("is_open_today")]
    open_ranked = sorted(
        open_rows,
        key=lambda r: _candidate_rank_key(r, target_amount, use_last_known_cap=False),
    )

    if open_ranked:
        today_has_unlimited = any(r.get("today_unlimited") for r in open_ranked)
        usable_caps = [
            float(r["today_cap_yuan"])
            for r in open_ranked
            if r.get("today_cap_yuan") is not None and not r.get("cap_below_minimum")
        ]
        today_track_cap = None if today_has_unlimited else round(sum(usable_caps), 2)
        all_open_batches = (
            1
            if today_has_unlimited
            else (math.ceil(target_amount / today_track_cap) if today_track_cap and today_track_cap > 0 else None)
        )

        primary = open_ranked[0]
        backup = open_ranked[1] if len(open_ranked) >= 2 else None
        pair_unlimited = bool(
            primary.get("today_unlimited") or (backup is not None and backup.get("today_unlimited"))
        )
        if pair_unlimited:
            pair_cap_yuan: float | None = None
            pair_batches: int | None = 1
            roll_plan_cn = (
                f"按今日实测开放状态，推荐组合包含不限额基金，目标 {target_amount:g} 元可 1 个交易日 1 批全额承接，"
                "15:00 前同步完成同敞口置换即可避免空仓。"
            )
        else:
            p_cap = (
                float(primary["today_cap_yuan"])
                if primary.get("today_cap_yuan") is not None and not primary.get("cap_below_minimum")
                else 0.0
            )
            b_cap = (
                float(backup["today_cap_yuan"])
                if backup is not None
                and backup.get("today_cap_yuan") is not None
                and not backup.get("cap_below_minimum")
                else 0.0
            )
            pair_cap_yuan = round(p_cap + b_cap, 2)
            if pair_cap_yuan > 0:
                pair_batches, roll_plan_cn = _describe_batch_split(
                    target_amount, primary, backup, p_cap, b_cap, is_hypothetical=False
                )
            else:
                pair_batches = None
                roll_plan_cn = (
                    f"今日{track_label}虽有开放基金，但有效单日限额未核实或低于申购起点，"
                    "暂不估算拆批天数，下单前须核对支付宝确认页实时额度。"
                )

        return {
            "target_amount_yuan": round(float(target_amount), 2),
            "today_executable": True,
            "today_has_unlimited": today_has_unlimited,
            "today_otc_capacity_yuan": today_track_cap,
            "all_open_batches_needed": all_open_batches,
            "recommended_pair": {
                "mode": "today_open",
                "primary": _pick_summary(primary, use_last_known_cap=False),
                "backup": _pick_summary(backup, use_last_known_cap=False),
                "pair_unlimited": pair_unlimited,
                "pair_daily_capacity_yuan": pair_cap_yuan,
            },
            "pair_batches_needed": pair_batches,
            "rolling_plan_cn": roll_plan_cn,
            "post_holiday_preselection": None,
        }

    ranked_candidates = sorted(
        fetched_rows,
        key=lambda r: _candidate_rank_key(r, target_amount, use_last_known_cap=True),
    )
    pre_primary = ranked_candidates[0] if len(ranked_candidates) >= 1 else None
    pre_backup = ranked_candidates[1] if len(ranked_candidates) >= 2 else None

    p_ref = (
        float(pre_primary["last_known_cap_yuan"])
        if pre_primary is not None
        and pre_primary.get("last_known_cap_yuan") is not None
        and not pre_primary.get("cap_below_minimum")
        else 0.0
    )
    b_ref = (
        float(pre_backup["last_known_cap_yuan"])
        if pre_backup is not None
        and pre_backup.get("last_known_cap_yuan") is not None
        and not pre_backup.get("cap_below_minimum")
        else 0.0
    )
    assumed_pair_cap = round(p_ref + b_ref, 2)
    if pre_primary is not None and assumed_pair_cap > 0:
        assumed_batches, assumed_plan_cn = _describe_batch_split(
            target_amount,
            pre_primary,
            pre_backup,
            p_ref,
            b_ref,
            is_hypothetical=True,
            is_holiday_pause=is_holiday_pause,
        )
        recheck_lead = "节后首日" if is_holiday_pause else "恢复开放当日"
        assumed_plan_cn += (
            "（以上仅按暂停前页面最近已知限额作排程参考，非今日可买额度；"
            f"{recheck_lead}须按实测开放限额，以「目标金额 ÷ 实测单日合计限额」向上取整重算。）"
        )
    else:
        assumed_batches = None
        recheck_lead = "节后首日" if is_holiday_pause else "恢复开放当日"
        assumed_plan_cn = (
            f"候选基金缺少有效历史限额参考，{recheck_lead}重查实测额度后再按「目标金额 ÷ 实测单日合计限额」向上取整拆批。"
        )

    if is_holiday_pause:
        today_roll_cn = (
            f"今日因海外节假日休市，{track_label}场外合规可承接上限为 0 元（不编造今日可买额度），"
            f"请于节后首个美股交易日 {next_us_trading_day_cn} 优先重查下方预选「1 主力 + 1 备选」。"
        )
    else:
        today_roll_cn = (
            f"今日为正常交易日但{track_label}已核查场外 A 类全部暂停申购，当日合规可承接上限为 0 元；"
            "建议每日 14:00 前复查下方优先盯盘名单，切勿追高高溢价场内基金。"
        )

    return {
        "target_amount_yuan": round(float(target_amount), 2),
        "today_executable": False,
        "today_has_unlimited": False,
        "today_otc_capacity_yuan": 0.0,
        "all_open_batches_needed": None,
        "recommended_pair": None,
        "pair_batches_needed": None,
        "rolling_plan_cn": today_roll_cn,
        "post_holiday_preselection": {
            "mode": "post_holiday_recheck" if is_holiday_pause else "suspended_watchlist",
            "recheck_date_cn": next_us_trading_day_cn if is_holiday_pause else "下个交易日 14:00 前",
            "primary": _pick_summary(pre_primary, use_last_known_cap=True),
            "backup": _pick_summary(pre_backup, use_last_known_cap=True),
            "if_restored_reference": {
                "is_today_buyable": False,
                "assumed_pair_daily_capacity_yuan": assumed_pair_cap if assumed_pair_cap > 0 else None,
                "assumed_batches_needed": assumed_batches,
                "formula_cn": "节后实测拆批交易日数 = 向上取整（目标金额 ÷ 实测单日合计限额）",
                "plan_cn": assumed_plan_cn,
            },
        },
    }


def _normalize_premium_items(
    raw_items: list[dict[str, Any]],
    index_group: str,
) -> list[dict[str, Any]]:
    matched = [r for r in raw_items if r.get("index_group") == index_group]
    out: list[dict[str, Any]] = []
    for row in matched:
        prem = row.get("premium_pct")
        tier_key, tier_label_cn = classify_radar_premium_tier(prem)
        quote_date = row.get("quote_date")
        nav_date = row.get("nav_date")
        nav_lag = bool(row.get("nav_lag"))
        lag_td = row.get("nav_lag_trading_days")
        lag_cal = row.get("nav_lag_days")
        certainty_cn = str(row.get("certainty_cn") or "无法确认")
        adj = row.get("adjusted_premium_pct")

        if quote_date and nav_date and nav_lag:
            lag_span = f"{lag_td} 个交易日" if lag_td else f"{lag_cal} 个自然日"
            lag_note = (
                f"行情 {quote_date} 对比披露净值 {nav_date}（净值滞后 {lag_span}，滞后确信度：{certainty_cn}"
            )
            if type(adj) in (int, float) and math.isfinite(adj) and adj != prem:
                lag_note += f"，计入隔夜指数汇率折算约 {adj:+.2f}%"
            lag_note += "）"
        elif quote_date and nav_date:
            lag_note = f"行情 {quote_date} 对比同日披露净值 {nav_date}（确信度：{certainty_cn}）"
        else:
            lag_note = str(row.get("note_cn") or "行情或披露净值日期不完整，暂无法计算参考溢价。")

        out.append(
            {
                "code": row.get("code"),
                "name": row.get("name"),
                "index_group": index_group,
                "market_price": row.get("market_price"),
                "quote_date": quote_date,
                "official_nav": row.get("official_nav"),
                "nav_date": nav_date,
                "premium_pct": prem,
                "adjusted_premium_pct": adj,
                "tier_key": tier_key,
                "tier_label_cn": tier_label_cn,
                "certainty_state": row.get("certainty_state"),
                "certainty_cn": certainty_cn,
                "uncertainty_band_pct": row.get("uncertainty_band_pct"),
                "premium_low_pct": row.get("premium_low_pct"),
                "premium_high_pct": row.get("premium_high_pct"),
                "overnight_delta_pct": row.get("overnight_delta_pct"),
                "nav_lag": nav_lag,
                "nav_lag_days": lag_cal,
                "nav_lag_trading_days": lag_td,
                "subscribe_status": row.get("subscribe_status"),
                "lag_note_cn": lag_note,
            }
        )

    out.sort(
        key=lambda r: (
            1 if r["premium_pct"] is None else 0,
            float(r["premium_pct"]) if r["premium_pct"] is not None else 9999.0,
            str(r["code"] or ""),
        )
    )
    return out


def _validate_inputs(target_amount: float, track: str) -> tuple[float, list[str]]:
    if (
        isinstance(target_amount, bool)
        or not isinstance(target_amount, (int, float))
        or not math.isfinite(target_amount)
        or target_amount <= 0
    ):
        raise ValueError("目标金额必须为大于 0 的有限数字。")
    if track not in ("sp500", "ndx100", "all"):
        raise ValueError("赛道参数仅支持 sp500、ndx100 或 all。")
    track_keys = ["sp500", "ndx100"] if track == "all" else [track]
    return round(float(target_amount), 2), track_keys


def build_overseas_execution_radar(
    *,
    target_amount: float = 3000.0,
    track: str = "all",
    now: datetime | None = None,
    today: date | None = None,
    live_fetch: bool = True,
    cache_dir: Path | None = None,
    tiantian_loader: Callable[[str], dict[str, Any] | None] | None = None,
    fee_profile_loader: Callable[[str, str], PublicFundFeeProfile | None] | None = None,
    premium_loader: Callable[[tuple[dict[str, str], ...]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """构建美股场外额度与低溢价执行雷达的结构化结果。"""
    clean_amount, track_keys = _validate_inputs(target_amount, track)
    observed_now = (now.astimezone(_CN) if now and now.tzinfo else (now.replace(tzinfo=_CN) if now else datetime.now(_CN)))
    checked_date = today or observed_now.date()
    checked_on = checked_date.isoformat()
    checked_at_local = observed_now.strftime("%Y-%m-%d %H:%M:%S")

    selected_etf_groups = {TRACK_SPECS[k]["etf_index_group"] for k in track_keys}
    selected_etf_specs = tuple(
        spec for spec in CROSS_BORDER_WATCHLIST if spec.get("index_group") in selected_etf_groups
    )

    if tiantian_loader is not None:
        t_loader = tiantian_loader
    elif live_fetch:
        t_loader = _fetch_tiantian_snapshot
    else:
        t_loader = lambda _code: None

    if premium_loader is not None:
        p_loader = premium_loader
    elif live_fetch:
        p_loader = lambda specs: build_cross_border_premium(
            specs=specs, cache=cache_dir, persist=False
        )
    else:
        p_loader = lambda _specs: {"reference_date": checked_on, "items": [], "errors": []}

    otc_jobs: list[tuple[str, str, str]] = []
    for t_key in track_keys:
        for code, name in TRACK_SPECS[t_key]["otc_universe"]:
            otc_jobs.append((t_key, code, name))

    snapshots: dict[str, dict[str, Any] | None] = {}
    premium_doc: dict[str, Any] = {"reference_date": checked_on, "items": [], "errors": []}
    premium_errors: list[str] = []

    def _safe_fetch_tt(code: str) -> dict[str, Any] | None:
        try:
            return t_loader(code)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        fut_prem = pool.submit(p_loader, selected_etf_specs)
        fut_tt = {code: pool.submit(_safe_fetch_tt, code) for _, code, _ in otc_jobs}
        for _, code, _ in otc_jobs:
            snapshots[code] = fut_tt[code].result()
        try:
            loaded_prem = fut_prem.result()
            if isinstance(loaded_prem, dict):
                premium_doc = loaded_prem
                premium_errors.extend(str(e) for e in (loaded_prem.get("errors") or []))
        except Exception:
            premium_errors.append("场内跨境基金实时溢价读取失败，待重试。")

    all_otc_rows: list[dict[str, Any]] = []
    rows_by_track: dict[str, list[dict[str, Any]]] = {k: [] for k in track_keys}
    unfetched_sales_pages: list[dict[str, str]] = []

    for t_key, code, display_name in otc_jobs:
        snap = snapshots.get(code)
        profile: PublicFundFeeProfile | None = None
        if snap is not None:
            needs_fee_enrichment = (
                clean_amount >= LARGE_ORDER_TIER_THRESHOLD_YUAN
                or snap.get("annual_run_pct") is None
                or (
                    snap.get("purchase_fee_offer") is None
                    and snap.get("standard_purchase_fee") is None
                )
            )
            if fee_profile_loader is not None:
                try:
                    profile = fee_profile_loader(code, checked_on)
                except Exception:
                    profile = None
            else:
                profile = _default_fee_profile_loader(
                    code,
                    checked_on,
                    allow_live_fallback=live_fetch and needs_fee_enrichment,
                )
        row = _build_otc_record(code, display_name, t_key, snap, profile, clean_amount)
        all_otc_rows.append(row)
        rows_by_track[t_key].append(row)
        if not row["fetched"]:
            unfetched_sales_pages.append(
                {
                    "code": code,
                    "name": display_name,
                    "track": t_key,
                    "track_label_cn": TRACK_SPECS[t_key]["label_cn"],
                    "reason_cn": "天天基金销售页暂未取回",
                }
            )

    market_regime = evaluate_market_pause_regime(checked_date, all_otc_rows)
    raw_prem_items = list(premium_doc.get("items") or [])

    tracks_out: dict[str, Any] = {}
    for t_key in track_keys:
        spec = TRACK_SPECS[t_key]
        t_rows = rows_by_track[t_key]
        fetched_t = [r for r in t_rows if r["fetched"]]
        open_t = sorted(
            [r for r in fetched_t if r["is_open_today"]],
            key=lambda r: _candidate_rank_key(r, clean_amount, use_last_known_cap=False),
        )
        suspended_t = sorted(
            [r for r in fetched_t if not r["is_open_today"]],
            key=lambda r: _candidate_rank_key(r, clean_amount, use_last_known_cap=True),
        )
        unfetched_t = [u for u in unfetched_sales_pages if u["track"] == t_key]

        if open_t:
            otc_status_banner = (
                f"今日开放场外 A 类 {len(open_t)} 只（另暂停 {len(suspended_t)} 只"
                + (f"，未取回销售页 {len(unfetched_t)} 只" if unfetched_t else "")
                + "）。"
            )
        elif market_regime["is_holiday_pause"]:
            otc_status_banner = "今日无开放场外 A 类（因海外节假日休市）"
        else:
            otc_status_banner = "今日无开放场外 A 类（正常交易日全部暂停申购）"

        prem_rows = _normalize_premium_items(raw_prem_items, spec["etf_index_group"])
        considerable_count = sum(1 for r in prem_rows if r["tier_key"] == "considerable")
        caution_count = sum(1 for r in prem_rows if r["tier_key"] == "caution")
        high_risk_count = sum(1 for r in prem_rows if r["tier_key"] == "high_risk")
        if prem_rows and high_risk_count == len(prem_rows):
            prem_summary_cn = f"全部 {len(prem_rows)} 只场内跨境基金溢价均超过 3%，全线高风险禁追高。"
        elif considerable_count > 0:
            best = prem_rows[0]
            prem_summary_cn = (
                f"有 {considerable_count} 只处于 ≤2% 可考虑区间（最低为 {best['name']} {best['premium_pct']:+.2f}%），"
                f"另有 {caution_count} 只警示、{high_risk_count} 只高风险禁追高。"
            )
        elif caution_count > 0:
            prem_summary_cn = (
                f"无 ≤2% 可考虑标的；有 {caution_count} 只处于 2%–3% 警示区间、{high_risk_count} 只高风险禁追高。"
            )
        else:
            prem_summary_cn = "场内跨境基金参考溢价暂缺，买前请直接核对盘中实时参考净值。"

        exec_plan = _build_execution_plan(
            spec["label_cn"],
            fetched_t,
            clean_amount,
            is_holiday_pause=market_regime["is_holiday_pause"],
            next_us_trading_day_cn=market_regime["next_us_trading_day_cn"],
        )

        tracks_out[t_key] = {
            "track": t_key,
            "label_cn": spec["label_cn"],
            "otc": {
                "universe_count": len(spec["otc_universe"]),
                "fetched_count": len(fetched_t),
                "open_count": len(open_t),
                "suspended_count": len(suspended_t),
                "unfetched_count": len(unfetched_t),
                "status_banner_cn": otc_status_banner,
                "open_funds": open_t,
                "candidate_reference_funds": suspended_t if not open_t else [],
                "suspended_funds": suspended_t,
                "unfetched_funds": unfetched_t,
            },
            "exchange_premium": {
                "reference_date": premium_doc.get("reference_date"),
                "tier_rule_cn": "≤2% 可考虑；2%–3% 警示；>3% 高风险禁追高",
                "summary_cn": prem_summary_cn,
                "considerable_count": considerable_count,
                "caution_count": caution_count,
                "high_risk_count": high_risk_count,
                "items": prem_rows,
            },
            "execution_plan": exec_plan,
        }

    return {
        "schema_version": 1,
        "checked_at_local": checked_at_local,
        "checked_at_iso": observed_now.isoformat(timespec="seconds"),
        "checked_on": checked_on,
        "timezone": "Asia/Shanghai",
        "target_amount_yuan": clean_amount,
        "requested_track": track,
        "market_regime": market_regime,
        "tracks": tracks_out,
        "boundaries": {
            "checked_at_local_cn": f"{checked_at_local}（北京时间）",
            "unfetched_sales_pages": unfetched_sales_pages,
            "unfetched_sales_pages_count": len(unfetched_sales_pages),
            "premium_errors": premium_errors,
            "alipay_confirmation_notice_cn": ALIPAY_CONFIRMATION_NOTICE_CN,
        },
    }


def _fmt_cap_brief(item: dict[str, Any], *, is_reference: bool) -> str:
    if item.get("unlimited"):
        return "不限额"
    cap = item.get("daily_cap_yuan")
    if cap is None:
        return "最近已知限额待核" if is_reference else "单日限额待核"
    label = f"最近已知限额 {cap:g} 元（非今日可买）" if is_reference else f"单日限 {cap:g} 元"
    if item.get("cap_below_minimum"):
        label += "（低于申购起点）"
    return label


def _fmt_run_fee(val: float | None) -> str:
    return f"{val:.2f}%" if val is not None else "待核"


def render_execution_radar_text(payload: dict[str, Any]) -> str:
    """将结构化执行雷达结果渲染为面向用户的纯大白话文本。"""
    regime = payload["market_regime"]
    boundaries = payload["boundaries"]
    tracks = payload["tracks"]
    track_names = "、".join(t["label_cn"] for t in tracks.values())

    lines: list[str] = [
        f"美股场外额度与低溢价执行雷达（目标金额：{payload['target_amount_yuan']:g} 元｜覆盖赛道：{track_names}）",
        f"查询时刻：{boundaries['checked_at_local_cn']}",
        f"停申购定性：{regime['label_cn']}",
        f"定性依据：{regime['reason_cn']}",
    ]
    if regime.get("upcoming_holiday_notice_cn"):
        lines.append(regime["upcoming_holiday_notice_cn"])

    recheck = regime.get("recheck_plan")
    if recheck:
        lines.append(f"节后首个美股交易日重查：{recheck['next_us_trading_day_cn']}")
        lines.append("节后重查要点：")
        for idx, pt in enumerate(recheck["recheck_points_cn"], 1):
            lines.append(f"  {idx}. {pt}")

    for t_data in tracks.values():
        label = t_data["label_cn"]
        otc = t_data["otc"]
        prem = t_data["exchange_premium"]
        plan = t_data["execution_plan"]

        lines.append("")
        lines.append(f"【{label}】")
        lines.append(f"1. 场外 A 类开放与费率：{otc['status_banner_cn']}")
        if otc["open_funds"]:
            for item in otc["open_funds"]:
                lines.append(
                    f"  - {item['name']}（{item['code']}）｜{item['status_cn']}｜{item['cap_display_cn']}｜"
                    f"支付宝参考1折申购费 {item['alipay_1zhe_buy_fee_cn']}｜年运作费 {_fmt_run_fee(item['annual_run_pct'])}｜"
                    f"{item['free_redemption_cn']}"
                )
        else:
            ref_list = otc["candidate_reference_funds"]
            if ref_list:
                lines.append("  候选 A 类清单（常规费率与暂停前最近已知限额，仅供节后首日或恢复后核对，非今日可买）：")
                for item in ref_list:
                    if item.get("last_known_cap_yuan") is not None:
                        ref_cap = f"最近已知限额 {item['last_known_cap_yuan']:g} 元"
                        if item.get("cap_below_minimum"):
                            ref_cap += "（低于申购起点）"
                    else:
                        ref_cap = "最近已知限额待核"
                    lines.append(
                        f"  - {item['name']}（{item['code']}）｜{item['status_cn']}｜{ref_cap}｜"
                        f"支付宝参考1折申购费 {item['alipay_1zhe_buy_fee_cn']}｜年运作费 {_fmt_run_fee(item['annual_run_pct'])}｜"
                        f"{item['free_redemption_cn']}"
                    )

        lines.append(
            f"2. 场内跨境基金实时溢价（交易所上市指数基金，简称 ETF；分档：{prem['tier_rule_cn']}）：{prem['summary_cn']}"
        )
        for item in prem["items"]:
            prem_txt = f"{item['premium_pct']:+.2f}%" if item.get("premium_pct") is not None else "待核"
            price_txt = f"{item['market_price']:.4f}" if item.get("market_price") is not None else "待核"
            nav_txt = f"{item['official_nav']:.4f}" if item.get("official_nav") is not None else "待核"
            lines.append(
                f"  - {item['name']}（{item['code']}）｜现价 {price_txt}｜披露净值 {nav_txt}｜"
                f"参考溢价 {prem_txt}｜分档：{item['tier_label_cn']}｜{item['lag_note_cn']}"
            )

        if plan["today_has_unlimited"]:
            cap_str = "不限额（可一次性全额承接）"
        else:
            cap_str = f"{plan['today_otc_capacity_yuan']:g} 元"
        lines.append(f"3. 目标 {plan['target_amount_yuan']:g} 元承接方案：当日场外合规可承接上限 {cap_str}")

        rec_pair = plan.get("recommended_pair")
        if rec_pair:
            p_item = rec_pair["primary"]
            b_item = rec_pair["backup"]
            lines.append(
                f"  - 推荐主力：{p_item['name']}（{p_item['code']}）｜{_fmt_cap_brief(p_item, is_reference=False)}｜"
                f"支付宝参考1折申购费 {p_item['alipay_1zhe_buy_fee_cn']}｜年运作费 {_fmt_run_fee(p_item['annual_run_pct'])}｜"
                f"{p_item['free_redemption_cn']}"
            )
            if b_item:
                lines.append(
                    f"  - 推荐备选：{b_item['name']}（{b_item['code']}）｜{_fmt_cap_brief(b_item, is_reference=False)}｜"
                    f"支付宝参考1折申购费 {b_item['alipay_1zhe_buy_fee_cn']}｜年运作费 {_fmt_run_fee(b_item['annual_run_pct'])}｜"
                    f"{b_item['free_redemption_cn']}"
                )
            else:
                lines.append("  - 推荐备选：今日仅 1 只开放，暂无第二只备选。")
            lines.append(f"  - 拆批同敞口滚换：{plan['rolling_plan_cn']}")
        else:
            lines.append(f"  - 今日执行结论：{plan['rolling_plan_cn']}")
            pre = plan.get("post_holiday_preselection") or {}
            is_holiday_pre = pre.get("mode") == "post_holiday_recheck"
            primary_lbl = "节后首日优先重查主力" if is_holiday_pre else "恢复开放优先盯盘主力"
            backup_lbl = "节后首日优先重查备选" if is_holiday_pre else "恢复开放优先盯盘备选"
            est_lbl = "节后拆批测算口径" if is_holiday_pre else "恢复后拆批测算口径"
            p_item = pre.get("primary")
            b_item = pre.get("backup")
            if p_item:
                lines.append(
                    f"  - {primary_lbl}：{p_item['name']}（{p_item['code']}）｜"
                    f"{_fmt_cap_brief(p_item, is_reference=True)}｜支付宝参考1折申购费 {p_item['alipay_1zhe_buy_fee_cn']}｜"
                    f"年运作费 {_fmt_run_fee(p_item['annual_run_pct'])}｜{p_item['free_redemption_cn']}"
                )
            if b_item:
                lines.append(
                    f"  - {backup_lbl}：{b_item['name']}（{b_item['code']}）｜"
                    f"{_fmt_cap_brief(b_item, is_reference=True)}｜支付宝参考1折申购费 {b_item['alipay_1zhe_buy_fee_cn']}｜"
                    f"年运作费 {_fmt_run_fee(b_item['annual_run_pct'])}｜{b_item['free_redemption_cn']}"
                )
            ref_est = pre.get("if_restored_reference") or {}
            if ref_est.get("plan_cn"):
                lines.append(f"  - {est_lbl}：{ref_est['plan_cn']}")

    lines.append("")
    lines.append("【核对边界与风险提示】")
    lines.append(f"- 精确查询时刻：{boundaries['checked_at_local_cn']}")
    unfetched = boundaries["unfetched_sales_pages"]
    if unfetched:
        missing_txt = "、".join(f"{u['name']}（{u['code']}）" for u in unfetched)
        lines.append(f"- 未取回销售页基金（共 {len(unfetched)} 只，未计入今日额度）：{missing_txt}")
    else:
        total_otc = sum(t["otc"]["universe_count"] for t in tracks.values())
        lines.append(f"- 未取回销售页基金：无（本次核查的 {total_otc} 只场外基金销售页均已取回）。")
    if boundaries["premium_errors"]:
        lines.append(f"- 场内数据缺口：{'；'.join(boundaries['premium_errors'])}")
    lines.append(f"- 实盘提醒：{boundaries['alipay_confirmation_notice_cn']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """命令行入口。"""
    parser = argparse.ArgumentParser(
        description="节后美股场外额度与低溢价执行雷达"
    )
    parser.add_argument(
        "--target-amount",
        type=float,
        default=3000.0,
        help="目标承接金额（元，默认 3000）",
    )
    parser.add_argument(
        "--track",
        choices=("sp500", "ndx100", "all"),
        default="all",
        help="覆盖赛道：sp500、ndx100 或 all（默认 all）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以结构化格式输出结果",
    )
    args = parser.parse_args(argv)

    try:
        payload = build_overseas_execution_radar(
            target_amount=args.target_amount,
            track=args.track,
        )
    except ValueError as exc:
        print(f"参数有误：{exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_execution_radar_text(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
