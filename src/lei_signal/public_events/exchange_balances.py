"""Validate the two official margin totals before comparing neighboring sessions."""

from __future__ import annotations

import math
import re
from datetime import date


def _amount(value: object) -> float:
    if type(value) not in (str, int, float):
        raise ValueError("缺少融资余额")
    if isinstance(value, str):
        value = value.strip()
        if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:[.][0-9]+)?", value):
            raise ValueError("融资余额的格式不明确")
        value = value.replace(",", "")
    try:
        amount = float(value)
    except OverflowError as exc:
        raise ValueError("融资余额超出范围") from exc
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("交易所汇总金额无效")
    return amount


def shanghai_totals(rows: list[dict], today: date) -> dict[str, float]:
    out = {}
    for row in rows:
        label = str(row.get("opDate") or "")
        if not re.fullmatch(r"[0-9]{8}", label) or row.get("rzye") is None:
            continue
        day = date.fromisoformat(f"{label[:4]}-{label[4:6]}-{label[6:]}")
        if day > today:
            continue
        if row.get("stockCode") or day.isoformat() in out:
            raise ValueError("沪市汇总表混入个股或同日多条记录")
        rounded = round(_amount(row["rzye"]) / 1e8, 2)
        if rounded <= 0:
            raise ValueError("沪市汇总金额过小，需核对单位")
        out[day.isoformat()] = rounded
    return out


def shenzhen_total(groups: list, requested: str) -> float:
    # The query parameter is not evidence of the returned day. The exchange
    # labels the result in subname, and leaves it blank before publication.
    if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], dict):
        raise ValueError("深市汇总表不唯一")
    group = groups[0]
    meta = group["metadata"]
    rows = group["data"]
    if (
        group.get("error")
        or not isinstance(meta, dict)
        or meta["subname"] != requested
        or meta["catalogid"] != "1837_xxpl"
        or meta["tabkey"] != "tab1"
        or not re.fullmatch(
            r"融资余额\s*(?:<br\s*/?>)?\s*[（(]亿元[）)]", meta["cols"]["jrrzye"], re.I
        )
        or not isinstance(rows, list)
        or len(rows) != 1
    ):
        raise ValueError("深市融资余额的日期、单位或汇总范围不符")
    rounded = round(_amount(rows[0]["jrrzye"]), 2)
    if rounded <= 0:
        raise ValueError("深市汇总金额过小，需核对单位")
    return rounded


def session_window(days: list[str]) -> tuple[list[str], bool, bool]:
    """Verify sessions across holidays. Unknown calendars allow levels only."""
    from lei_signal.strategy_portfolios.ledger import sessions

    first, last = days[0], days[-1]
    try:
        dates = [
            d
            for year in range(int(first[:4]), int(last[:4]) + 1)
            for d in sessions("CN", year)
            if first <= d <= last
        ]
    except ValueError:
        # An old unknown year should only block the long comparison when the
        # last six observations already lie inside a verified year.
        try:
            short = days[-6:]
            if short[0][:4] != last[:4]:
                return short, False, False
            dates = [d for d in sessions("CN", int(last[:4])) if short[0] <= d <= last]
        except ValueError:
            return days[-6:], False, False
        if not set(short).issubset(dates):
            raise ValueError("沪市数据有非交易日，需确认日期") from None
        return dates[-6:], True, False
    if not set(days).issubset(dates):
        raise ValueError("沪市数据有非交易日，需确认日期")
    return dates[-6:], True, days == dates


def adjacent_tail(rows: list[dict], days: list[str], calendar_checked: bool):
    """Finish at the latest common date, and stop at the first hole working back."""
    table = {row["date"]: row for row in rows}
    missing = [d for d in days if d not in table]
    tail = []
    for day in reversed(days):
        if day in table:
            tail.append(table[day])
            if not calendar_checked:
                break
        elif tail:
            break
    return list(reversed(tail)), missing
