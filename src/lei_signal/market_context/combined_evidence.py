"""Predeclared monthly comparisons. Historical outcomes never select today's readings.

Every row has a decision day, a later first executable close and a non-overlapping
end. A daily signal is not a decision. An undecided month is never called a win.
"""

from __future__ import annotations

import math
from itertools import product

import numpy as np
import pandas as pd

SEED = 20261220
BASIC = ("trend", "cycle", "funding")
RULES = ("always", *BASIC, "majority", "agree", "no_trend", "no_cycle", "no_funding")
TRIALS = 3807


def sign(x):
    return (
        None if x is None or not math.isfinite(float(x)) else (1 if x > 0 else -1 if x < 0 else 0)
    )


def decide(a, b, c):
    """A single item cannot supply missing information. Ties cannot break ties."""
    values = (a, b, c)
    if any(v not in (None, 0, 1, -1) for v in values):
        raise ValueError("方向只能按正、负、持平和缺失区分")
    complete = None not in values
    yes, no = values.count(1), values.count(-1)

    def both(x, y):
        return x if x and x == y else 0

    return dict(
        always=1,
        trend=a or 0,
        cycle=b or 0,
        funding=c or 0,
        majority=(1 if yes >= 2 else -1 if no >= 2 else 0) if complete else 0,
        agree=a if a and a == b == c else 0,
        no_trend=both(b, c),
        no_cycle=both(a, c),
        no_funding=both(a, b),
        kind="missing"
        if not complete
        else "split"
        if yes and no
        else "agree"
        if yes == 3 or no == 3
        else "flat",
        pattern="".join({1: "+", -1: "-", 0: "=", None: "?"}[x] for x in values),
    )


def months(sessions):
    """Start at the calendar's actual first session, even when a fund opened mid-month."""
    if sessions.empty or not sessions.is_unique or not sessions.is_monotonic_increasing:
        raise ValueError("交易日期重复或顺序不对")
    heads = np.flatnonzero(~sessions.to_period("M").duplicated())
    if len(heads) < 2:
        return []
    return [
        (sessions[a], sessions[a + 1], sessions[b + 1])
        for a, b in zip(heads[:-1], heads[1:], strict=True)
        if a + 1 < b
        and b + 1 < len(sessions)
        and sessions[b].to_period("M") == sessions[a].to_period("M") + 1
    ]


def outcome(prices, start, end):
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    path = prices.loc[start:end]
    if (
        len(path) < 2
        or path.index[0] != start
        or path.index[-1] != end
        or path.isna().any()
        or not np.isfinite(path).all()
        or path.min() <= 0
    ):
        raise ValueError("缺少同一期间的完整行情")
    ret = float(path.iloc[-1] / path.iloc[0] - 1)
    return dict(result=sign(ret), ret=ret, drawdown=float((path / path.cummax() - 1).min()))


def prior_change(credit, day):
    """Move back seven calendar days before reading, using an as-of join at both ends."""
    target = day - pd.Timedelta(days=7)
    i = credit.index.searchsorted(target, side="right") - 1
    if i < 0 or (target - credit.index[i]).days > 7:
        return {}
    tip = credit.index[i]
    earlier = tip - pd.DateOffset(months=3)
    j = credit.index.searchsorted(earlier, side="right") - 1
    if j < 0 or (earlier - credit.index[j]).days > 7:
        return {}
    delta = round(float(credit.iat[i] - credit.iat[j]), 8)
    return {"quote": str(tip.date()), "previous": str(credit.index[j].date()), "extra": delta}


def macro_rows(index, prices, archive, credit, *, window=200, lag=1, foreign=False):
    """Never fall back to the revised series for a missing original edition."""
    from lei_signal.strategy_lab import validation

    calendar = months(index)
    changes = prices / prices.rolling(window).mean() - 1
    dates = pd.DatetimeIndex([c[0] for c in calendar])
    seen = dates
    if foreign:
        raw = pd.Series(prices.index.strftime("%Y%m%d").astype(int), index=prices.index)
        aligned = validation.align_cross_timezone_asof(dates, raw, source_tz="US", target_tz="CN")
        seen = pd.DatetimeIndex(pd.to_datetime(aligned, format="%Y%m%d", errors="coerce"))
        if not all(pd.isna(q) or q < d for d, q in zip(dates, seen, strict=True)):
            raise ValueError("跨时区资料晚于当地决策")
    rows = []
    for (d, start, end), prior in zip(calendar, seen, strict=True):
        if pd.isna(prior):
            continue
        deviation = changes.get(prior)
        # Edition content is known only by month. A US edition ending the night
        # before a Chinese session is lagged at least one civil day.
        edition = str(d.to_period("M") - lag)
        observation = archive.get(edition)
        if observation and observation[0] >= edition:
            raise ValueError("经济调查月份晚于发布")
        cycle = round(observation[1] - observation[2], 8) if observation else None
        data = prior_change(credit, prior)
        x = decide(sign(deviation), sign(cycle), sign(-data["extra"]) if data else None)
        if not rows and x["kind"] == "missing":
            continue
        rows.append(
            {
                "asof": str(d.date()),
                "start": str(start.date()),
                "end": str(end.date()),
                "close": str(prior.date()),
                "edition": edition,
                "survey": observation[0] if observation else None,
                "growth": cycle,
                "deviation": float(deviation) if sign(deviation) is not None else None,
                **data,
                **x,
            }
        )
    return rows


def common_slice(rows, dates):
    first, last = str(dates[0].date()), str(dates[-1].date())
    return [x for x in rows if first <= x["asof"] < x["start"] < x["end"] <= last]


def labels(rows, prices):
    return [{**r, **outcome(prices, r["start"], r["end"])} for r in rows]


def _div(a, b):
    return float(a / b) if b else None


def score(rows, rule):
    eligible = [r for r in rows if r.get("result") in {1, -1}]
    paired = [r for r in eligible if r[rule]]
    up = sum(r["result"] > 0 for r in paired)
    down = len(paired) - up
    right_up = sum(r["result"] == r[rule] == 1 for r in paired)
    right_down = sum(r["result"] == r[rule] == -1 for r in paired)
    n = len(paired)
    return {
        "all": len(rows),
        "flat": sum(r.get("result") == 0 for r in rows),
        "unknown": sum(r.get("result") is None for r in rows),
        "n": n,
        "up": up,
        "down": down,
        "right_up": right_up,
        "right_down": right_down,
        "hit": right_down + right_up,
        "missed_rise": up - right_up,
        "missed_fall": down - right_down,
        "coverage": _div(n, len(eligible)),
        "accuracy": _div(right_up + right_down, n),
        "balanced": (right_up / up + right_down / down) / 2 if up and down else None,
    }


def blocks(n, repeats=4000):
    if n < 1:
        raise ValueError("无可比较月份")
    rng = np.random.default_rng(SEED)
    starts = rng.integers(0, n, (repeats, (n + 2) // 3))
    return ((starts[:, :, None] + np.arange(3)) % n).reshape(repeats, -1)[:, :n]


def paired(rows, rule="majority", baseline="trend", *, split=False, uncertainty=True):
    """Resample calendar months, not constituent companies or overlapping horizons."""
    count = {}
    pairs = []
    for r in rows:
        key = r["asof"][:7]
        result = r.get("result")
        if key not in count:
            count[key] = [0, 0]
        if (split and r["kind"] != "split") or not (result and r[rule] and r[baseline]):
            continue
        delta = int(r[rule] == result) - int(r[baseline] == result)
        count[key][0] += delta
        count[key][1] += 1
        pairs.append((r[rule] == result, r[baseline] == result, delta))
    diff = sum(v[2] for v in pairs)
    out = dict(
        n=len(pairs),
        right=sum(v[0] for v in pairs),
        base=sum(v[1] for v in pairs),
        fixed=sum(v[2] > 0 for v in pairs),
        spoiled=sum(v[2] < 0 for v in pairs),
        difference=_div(diff, len(pairs)),
        months=sum(v[1] > 0 for v in count.values()),
    )
    if uncertainty and out["months"] >= 6:
        sample = np.array(list(count.values()), dtype=np.int32)[blocks(len(count))].sum(axis=1)
        sample = sample[sample[:, 1] > 0]
        out["ci"] = np.quantile(sample[:, 0] / sample[:, 1], [0.025, 0.975]).tolist()
    return out


def summary(rows, *, full=True):
    base = {k: score(rows, k) for k in RULES}
    core = {k: paired(rows, baseline=k, uncertainty=full) for k in ("always", *BASIC)}
    by = {}
    for kind in ("agree", "split", "flat", "missing"):
        section = [r for r in rows if r["kind"] == kind]
        by[kind] = {k: score(section, k) for k in ("always", *BASIC, "majority", "agree")}
    patterns = {}
    for tup in product("+-", repeat=3):
        q = "".join(tup)
        tmp = [r for r in rows if r["pattern"] == q and r.get("ret") is not None]
        if tmp:
            patterns[q] = {
                **score(tmp, "majority"),
                "median": float(np.median([x["ret"] for x in tmp])),
                "worst": min(x["drawdown"] for x in tmp),
                "bad": [
                    {k: x[k] for k in ["asof", "start", "end", "ret", "drawdown"]}
                    for x in sorted(tmp, key=lambda t: t["majority"] * t["ret"])
                    if x["result"] and x["result"] != x["majority"]
                ][:2],
            }
    return {
        "first": rows[0]["asof"] if rows else None,
        "last": rows[-1]["end"] if rows else None,
        "rules": base,
        "over": core,
        "split": paired(rows, split=True, uncertainty=full),
        "by": by,
        "patterns": patterns,
    }
