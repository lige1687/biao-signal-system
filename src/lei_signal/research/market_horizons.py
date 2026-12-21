"""Past-only comparisons for the monthly research exercise. No positions or alert routing."""

from __future__ import annotations

import math
from datetime import date

import numpy as np


def _day(value: str) -> date:
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("请使用完整年月日")
    return parsed


def _horizon(begin: date, end: date) -> int:
    return 12 * (end.year - begin.year) + end.month - begin.month


def histories(
    known: list[dict],
    asof: str,
    months: int,
    trend: bool,
    extra: str,
    value: bool | None,
    *,
    minimum: int = 12,
) -> dict[str, list[dict]]:
    """Require completed histories and reject forward rows.

    Each row is one local monthly observation. Compare all four distributions on the
    same eligible history. Missing information is never a negative observation.
    """
    if type(months) is not int or months < 1 or type(minimum) is not int or minimum < 1:
        raise ValueError("期限和历史数量应为正整数")
    if type(trend) is not bool or (value is not None and type(value) is not bool):
        raise ValueError("状态必须明确，缺少资料请保留为空")
    if extra not in ("cycle", "cheap", "active", "concentrated"):
        raise ValueError("未知的分组条件")
    cutoff = _day(asof)
    eligible = []
    previous = None
    for item in known:
        observed, start, end = (_day(item[k]) for k in ("asof", "start", "end"))
        if not (observed < start < end < cutoff and _horizon(start, end) == months):
            raise ValueError("只允许使用同一期限且已经走完的历史")
        if previous is not None and _horizon(previous, start) <= 0:
            raise ValueError("月份重复或乱序")
        previous = start
        if type(item["trend"]) is not bool or (
            item[extra] is not None and type(item[extra]) is not bool
        ):
            raise ValueError("历史状态异常")
        if item[extra] is not None:
            eligible.append(item)
    if len(eligible) < minimum:
        return {}
    same_trend = [x for x in eligible if x["trend"] == trend]
    result = {"all": eligible, "trend": same_trend}
    if value is not None:
        result["extra"] = [x for x in eligible if x[extra] == value]
        result["both"] = [x for x in same_trend if x[extra] == value]
    return result


def separate(rows: list[dict], *, recent: bool = False) -> list[dict]:
    """Never count any daily return twice. Two intervals can share a boundary price."""
    for i, row in enumerate(rows):
        if _day(row["start"]) >= _day(row["end"]) or (i and rows[i - 1]["start"] >= row["start"]):
            raise ValueError("起止日期或记录顺序有误")
    result = []
    for row in reversed(rows) if recent else rows:
        if not result or (
            row["end"] <= result[-1]["start"] if recent else row["start"] >= result[-1]["end"]
        ):
            result.append(row)
    return list(reversed(result)) if recent else result


def _numbers(values) -> np.ndarray:
    array = np.asarray(values, dtype=float)
    if array.ndim != 1 or not len(array) or not np.isfinite(array).all():
        raise ValueError("需要至少一条有效历史")
    return array


def distribution_loss(values, observed: float) -> float:
    """Empirical continuous ranked probability score in the same units as the input.

    Equivalent to mean(abs(X-y)) - 0.5*mean(abs(X-X')), drawing independently
    with replacement. The sorted form avoids allocating a full pairwise matrix.
    """
    if not math.isfinite(observed):
        raise ValueError("需要完整的实际结果")
    array = np.sort(_numbers(values))
    n = len(array)
    spread = np.dot(2 * np.arange(n) + 1 - n, array) / (n * n)
    return float(np.abs(array - observed).mean() - spread)


def describe(rows: list[dict], target: str) -> dict | None:
    if not rows:
        return None
    if target not in {"net", "low"}:
        raise ValueError("请区分期末净收益和期间低点")
    values = _numbers([r[target] for r in rows])
    q1, mid, q3 = np.percentile(values, [25, 50, 75])
    events = int((values > 0).sum() if target == "net" else (values <= -0.05).sum())
    bad = min(rows, key=lambda item: item["low"])
    return dict(
        n=len(rows),
        events=events,
        rate=events / len(rows),
        mean=float(values.mean()),
        q1=float(q1),
        median=float(mid),
        q3=float(q3),
        worst=float(values.min()),
        worst_low=bad["low"],
        worst_start=bad["start"],
        worst_end=bad["end"],
        worst_net=bad["net"],
        last_end=rows[-1]["end"],
    )


def _decision(prob: float, reference: float, profit: bool) -> bool | None:
    if not (0 <= prob <= 1 and 0 <= reference <= 1):
        raise ValueError("概率超出范围")
    if profit and prob == 0.5:
        return None
    return prob > (0.5 if profit else reference)


def agreement(
    answers: list[float],
    all_states: list[float],
    reference: float,
    *,
    profit: bool,
) -> dict:
    """A disagreement can withhold a judgment but can never replace the first answer.

    Both the reference and the simulated answers must be available before the
    actual result. An invariably bullish rule has no directional discrimination.
    """
    if len(answers) != 3 or len(all_states) != 32:
        raise ValueError("需要首答、原样复问、等值改写和全部完整情形")
    guesses = [_decision(x, reference, profit) for x in answers]
    signs = {_decision(x, reference, profit) for x in all_states}
    separates = {False, True} <= signs
    consistent = guesses[0] is not None and len(set(guesses)) == 1
    return {
        "answers": answers,
        "rate": reference,
        "guesses": guesses,
        "spread": max(answers) - min(answers),
        "consistent": consistent,
        "separates": separates,
        "retained": guesses[0] if consistent and separates else None,
    }


def realized(closes, *, cost: float) -> dict:
    """One holding period. Fees are one-way, and the low is from entry, not from the peak."""
    values = _numbers(closes)
    if values.size < 2 or np.any(values <= 0) or not 0 <= cost < 1:
        raise ValueError("价格或交易费用有误")
    levels = values / values[0]
    return {
        "net": float(levels[-1] * (1 - cost) / (1 + cost) - 1),
        "low": float(levels.min() - 1),
        "high": float(levels.max() - 1),
        "drawdown": float((levels / np.maximum.accumulate(levels) - 1).min()),
        "fell_ten": bool(np.any(levels <= 0.90)),
        "moved_five": bool(np.any((levels <= 0.95) | (levels >= 1.05))),
    }
