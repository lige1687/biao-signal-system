"""Descriptive context for one question. Never a timing criterion or an account instruction."""

from __future__ import annotations

import hashlib
import math
from bisect import bisect_left
from datetime import datetime

import pandas as pd

from lei_signal.api.close_sessions import adjacent_closes

from . import ndx_sources as src
from . import picture_inputs as inputs
from .picture_inputs import NY, check


def paired_values(pe, yields, end):
    # Only actual paired days. US bond holidays and missing China publication days are not filled.
    rows = [[k, pe[k], yields[k]] for k in sorted(pe.keys() & yields.keys())]
    check(
        rows
        and rows[-1][0] == end
        and all(
            math.isfinite(v) and v > 0 and math.isfinite(r) and -20 < r < 50 for _, v, r in rows
        )
    )
    return rows


def _before(day, years):
    return str((pd.Timestamp(day) - pd.DateOffset(years=years)).date())


def position(rows):
    """Mirror the desktop's usErpBands; the chart independently checks the values in TypeScript."""
    dates = [r[0] for r in rows]
    check(len(dates) >= 501 and dates == sorted(set(dates)))
    end = dates[-1]
    cutoff = _before(end, 3)
    past = rows[bisect_left(dates, cutoff) : -1]
    check(dates[0] <= cutoff and len(past) >= 500)
    values = [100 / pe - y for _, pe, y in past]
    mean = sum(values) / len(values)
    sigma = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
    check(math.isfinite(sigma) and sigma > 0)
    _, pe, y = rows[-1]
    value = 100 / pe - y
    a, b = mean - 2 * sigma, mean + 2 * sigma
    le = sum(t <= value for t in values)
    return dict(
        as_of=end,
        value=value,
        pe=pe,
        earnings=100 / pe,
        nominal=y,
        start=past[0][0],
        n=len(past),
        le=le,
        at_or_below_pct=round(100 * le / len(past), 2),
        middle=mean,
        upper=b,
        lower=a,
        from_lower=value - a,
        to_upper=b - value,
    )


def nearest(rows, real, credit, prices):
    """Select using contemporaneous observations alone. Never sort by the subsequent outcome."""
    end, pe, rate = rows[-1]
    target = 100 / pe - rate
    before = _before(end, 1)
    pool = []
    for day, old_pe, y in rows:
        dt = pd.Timestamp(day)
        if day < before and dt in real.index and dt in credit.index and dt in prices.index:
            gap = 100 / old_pe - y
            pool.append((round(abs(gap - target), 12), -dt.toordinal(), day, gap, y, old_pe))
    if not pool:
        return [], {}
    reference = real.loc[[pd.Timestamp(r[2]) for r in pool]]
    context = dict(
        first=pool[0][2],
        last=pool[-1][2],
        n=len(pool),
        high=float(reference.max()),
        low=float(reference.min()),
        high_day=str(reference.idxmax().date()),
    )
    chosen = []
    for _, _, day, gap, y, pe in sorted(pool):
        dt = pd.Timestamp(day)
        if any(abs((dt - pd.Timestamp(ex["day"])).days) < 183 for ex in chosen):
            continue
        chosen.append(
            dict(
                day=day,
                gap=gap,
                nominal=y,
                pe=pe,
                real=float(real.loc[dt]),
                credit=float(credit.loc[dt]),
            )
        )
        if len(chosen) == 2:
            break
    return chosen, context


def _examples(rows, real, credit, prices, verified_from):
    from .macro_historical_analogs import _compute_forward_window

    out = []
    selected, context = nearest(rows, real, credit, prices)
    for item in selected:
        dt = pd.Timestamp(item["day"])
        series = prices.loc[dt:].iloc[:64]
        days = series.index.date
        if len(days) != 64 or not all(
            adjacent_closes(a, b, NY.key) for a, b in zip(days[:-1], days[1:], strict=True)
        ):
            continue  # Do not replace an unavailable episode with one with a known outcome.
        result = _compute_forward_window(series, dt, 63)
        if result["status"] == "mature":
            out.append(
                {
                    **item,
                    "through": result["end_date"],
                    "change": result["return_pct"],
                    "start_close": float(series.iloc[0]),
                    "end_close": float(series.iloc[-1]),
                    "max_drawdown": result["max_drawdown_pct"],
                    "closes": [[str(k.date()), float(v)] for k, v in series.items()],
                    "credit_archived": dt < verified_from,
                }
            )
    return out, context


def read(cache, now, end, points, *, live=False, payload=None):
    if payload is None:
        payload = src.acquire(cache, now, end, live=live)
    stamp = datetime.fromisoformat(payload["at"])
    check(
        stamp.utcoffset() is not None
        and payload["end"] == str(end)
        and (stamp <= now or live)
        and src.last_completed(stamp, NY.key) == end
    )
    pe, counts = src.align(payload["rows"], stamp, end)
    rates, meta = src.nominal(cache, max(now, stamp), end, payload["nominal"])
    rows = paired_values(pe, rates, str(end))
    latest = position(rows)
    dates = pd.DatetimeIndex([day for day, *_ in rows])
    start = pd.Timestamp(end) - pd.DateOffset(months=6)
    # Require usable historical coverage at both ends of the rendered six months.
    curve = [[day, 100 / v - y] for day, v, y in rows if day >= str(start.date())]
    check(
        len(curve) >= 85
        and (pd.Timestamp(curve[0][0]) - start).days <= 12
        and dates.to_series().diff().loc[start - pd.DateOffset(years=3) :].max()
        <= pd.Timedelta(days=16)
    )
    position(rows[: len(rows) - len(curve) + 1])
    proof = dict(
        at=payload["at"],
        revision=payload["revision"],
        archive_sha256=payload["archive_sha256"],
        counts=counts,
        matched=len(rows),
        nominal=meta,
    )
    proof["last_label"] = next(
        str(datetime.fromtimestamp(ms / 1000, src.CN).date())
        for _, ms, created, v, _ in reversed(payload["rows"])
        if v == latest["pe"]
        and src.last_completed(datetime.fromtimestamp(created / 1000, NY), NY.key) == end
    )
    check(proof["last_label"] == str(end))
    examples, comparison = [], {}
    try:
        prices = src.price_table(payload["prices"], max(now, stamp), end)
        check(points and points[-1][0] == str(end))
        shared = [p for p in points if p[0] <= str(prices.index[-1].date())]
        check(
            len(shared) >= 110
            and all(
                abs(float(prices.loc[pd.Timestamp(day)]) - value) <= max(0.25, 0.00001 * value)
                for day, value in shared
            )
        )
        real, _ = inputs.real_rates(cache, now)
        credit, full = inputs.credit_cost(cache, now)
        examples, comparison = _examples(rows, real, credit, prices, full)
        proof["closes"] = hashlib.sha256(payload["prices"].encode()).hexdigest()
    except src._FAILED + (ImportError,):
        proof["examples_missing"] = True  # Keep the spread if only older prices are unavailable.
    # Keep paths out of the compact question, reviewer prompts and historical comparison.
    paths = {row["day"]: row.pop("closes") for row in examples}
    return dict(
        current=latest,
        rows=rows,
        curve=curve,
        examples=examples,
        comparison=comparison,
        paths=paths,
        proof=proof,
    )


def _dist(name, diff):
    if abs(diff) < 0.005:
        return "约等于" + name
    return f"{'低于' if diff > 0 else '高于'}{name}{abs(diff):.2f}个百分点"


def summary(p):
    return (
        f"滚动市盈率{p['pe']:.2f}倍，盈利折合{p['earnings']:.2f}%，减十年期美债{p['nominal']:.2f}%，"
        f"差{p['value']:+.2f}个百分点。此前三年{p['n']}个可比日中"
        f"{p['at_or_below_pct']:.1f}%不高于本次。"
        f"{_dist('上轨', p['to_upper'])}，{_dist('下轨', -p['from_lower'])}。"
    )


def retain_current(cache):
    """Explicit optional cache warmup. It can append one verified public observation per close."""
    from datetime import UTC

    now = datetime.now(UTC)
    end = src.last_completed(now, NY.key)
    check(end is not None)
    prices = inputs.closes(cache, now)
    points = [[str(d.date()), float(v)] for d, v in prices.items()]
    payload = src.acquire(cache, now, end, live=True)
    report = read(cache, datetime.now(UTC), end, points, payload=payload)
    check(
        report["examples"]
        and report["current"]["as_of"] == str(end)
        and src.last_completed(datetime.now(UTC), NY.key) == end
    )
    if not src._path(cache, end).exists():
        src.save_snapshot(cache, payload)
    check(src.acquire(cache, datetime.now(UTC), end, live=False) == payload)
    return report["current"]


if __name__ == "__main__":
    import argparse
    import sys
    from pathlib import Path

    parser = argparse.ArgumentParser(description="保留已核的纳指公开资料，供本机同一收盘日复用。")
    parser.add_argument("--keep-current", action="store_true", required=True)
    parser.parse_args()
    try:
        current = retain_current(Path.home() / ".lei_signal_lab" / "cache")
    except src._FAILED + (ImportError,):
        sys.exit("未核全本次公开资料，请保留之前的记录，不用旧日代替当天。")
    print(current["as_of"], summary(current))
