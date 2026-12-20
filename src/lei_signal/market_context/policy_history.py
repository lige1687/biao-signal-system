"""Offline, bounded evidence for the US economic and policy review.

A change in target is an event. A calendar date without a change says nothing
about whether a meeting took place. Macro editions, not reference months in the
latest data file, determine availability. No signals or portfolio weights here.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from pathlib import Path
from statistics import mean, median, stdev

import pandas as pd

from .review_history import HOLD, HORIZON, _periods, check_prices
from .review_inputs import load_json

COLUMNS = ("rate", "activity", "claims")
DAYS = 90
MOVE = 25


def direction(x: float) -> int:
    return int(x > 0) - int(x < 0)


def edition(archive: dict, month: pd.Period) -> dict | None:
    """The previous full calendar month avoids relying on an unknown publication day."""
    if str(month) not in archive:
        return None
    obs, value, three_months_ago = archive[str(month)]
    if not pd.Period(obs, "M") < month or min(value, three_months_ago) <= 0:
        raise ValueError("景气月份或读数不符")
    change = round(value - three_months_ago, 2)
    return dict(
        edition=str(month),
        period=obs,
        level=value,
        change=change,
        state=[direction(value - 100), direction(change)],
    )


def inflation(cpi: dict, month: pd.Period) -> dict | None:
    levels = [cpi.get(str(month - offset)) for offset in (0, 12, 24)]
    if None in levels:
        return None
    x, y, z = levels
    a, b = round(100 * (x / y - 1), 1), round(100 * (y / z - 1), 1)
    return dict(month=str(month), yoy=a, previous=b, state=direction(a - b))


def conditions(day: pd.Timestamp, archive: dict, cpi: dict, rates: pd.DataFrame) -> dict:
    m = day.to_period("M")
    spot = rates.loc[: day - pd.Timedelta(days=3)].tail(21)
    extra = None
    if len(spot) == 21 and 3 <= (day - spot.index[-1]).days <= 10:
        extra = {
            "as_of": str(spot.index[-1].date()),
            "first": str(spot.index[0].date()),
            **{k: float(spot[k].iloc[-1]) for k in spot},
            **{k + "_change": round(float(spot[k].iloc[-1] - spot[k].iloc[0]), 3) for k in spot},
        }
    return {
        "cycle": edition(archive, m - 1),
        "inflation": inflation(cpi, m - 3),
        "yields": extra,
    }


def finish(day: pd.Timestamp, prices: pd.Series) -> tuple[int, pd.Timestamp] | None:
    start = prices.index.searchsorted(day, side="right")
    if start + HORIZON >= len(prices):
        return None
    publication_end = (day.to_period("M") + 2).end_time.normalize()
    return start, max(day + pd.Timedelta(days=DAYS), prices.index[start + HORIZON], publication_end)


def after(
    day: pd.Timestamp,
    prices: pd.Series,
    start: int,
    end: pd.Timestamp,
    moves: list[dict],
    archive: dict,
    cycle: dict | None,
    weekly: pd.Series,
) -> dict:
    """Independent denominators: missing macro outcomes never remove equity losses."""
    span = prices.iloc[start : start + HORIZON + 1]
    if end >= HOLD or len(span) != HORIZON + 1 or span.index[0] <= day or span.index[-1] > end:
        raise ValueError("价格窗口越界")
    final = day + pd.Timedelta(days=DAYS)
    dates = [m["effective"] for m in moves]

    def upper(at: pd.Timestamp) -> float:
        i = bisect_right(dates, str(at.date())) - 1
        if i < 0 or at > pd.Timestamp(dates[-1]):
            raise ValueError("政策记录不足")
        return moves[i]["high"]

    later = edition(archive, day.to_period("M") + 2)
    if (
        not cycle
        or not later
        or pd.Period(cycle["period"], "M") + 3 != pd.Period(later["period"], "M")
    ):
        later = None
    week = day - pd.Timedelta(days=14 + (day.weekday() - 5) % 7)
    a, b = weekly.get(week), weekly.get(week + pd.Timedelta(weeks=13))
    valid = pd.notna(a) and pd.notna(b)
    return dict(
        end=str(end.date()),
        start=str(span.index[0].date()),
        close=str(span.index[-1].date()),
        target_date=str(final.date()),
        upper=upper(day),
        rate=round(100 * (upper(final) - upper(day))),
        activity=later["change"] if later else None,
        later=later,
        initial_claims=[str(week.date()), int(a), int(b)] if valid else None,
        claims=int(b - a) if valid else None,
        ret=round(float(span.iloc[-1] / span.iloc[0] - 1) * 100, 5),
        draw=round(float((span / span.cummax() - 1).min()) * 100, 5),
        vol=round(float(span.pct_change(fill_method=None).std() * 252**0.5 * 100), 5),
    )


def _checked(path: Path, key: str) -> pd.Series:
    s = pd.read_parquet(path / f"fred_{key}.parquet")[key].dropna()
    if (
        not s.index.is_unique
        or not s.index.is_monotonic_increasing
        or not s.index.normalize().equals(s.index)
        or not s.between(-100, 1e7 if key == "ICSA" else 100).all()
    ):
        raise ValueError("日期或数值异常")
    return s


def build(path: Path) -> dict:
    """One reproducible run on inputs frozen before any forward returns are read."""
    inputs = load_json(path / "tables.json")
    prices = pd.read_parquet(path / "equity.parquet")["close"]
    check_prices(prices)
    dev, verify, split = _periods(prices.index)
    moves, cpi, archive = inputs["moves"], inputs["cpi"], load_json(path / "oecd.json")
    for a, b in zip(moves, moves[1:], strict=False):
        if (
            a["effective"] >= b["effective"]
            or (b["high"] - a["high"]) * 100 != b["up"] - b["down"]
            or not 0 <= b["low"] <= b["high"]
            or bool(b["up"]) == bool(b["down"])
        ):
            raise ValueError("政策变动记录不连续")
    rates = pd.concat(
        {"real": _checked(path, "DFII10"), "credit": _checked(path, "BAMLH0A0HYM2")}, axis=1
    ).dropna()
    claims = _checked(path, "ICSA").asfreq("W-SAT").rolling(4).mean()
    events, origin = [], None
    for m in moves:
        if not m["up"]:
            origin = None
            continue
        if not origin:
            origin = m["effective"]
        events.append((pd.Timestamp(m["effective"]), m["up"], origin))
    sessions = prices.index
    monthly = sessions[~sessions.to_period("M").duplicated()]
    events.extend((d, 0, None) for d in monthly if d >= pd.Timestamp("2003-07-01"))
    rows, skipped = [], []
    for day, size, group in events:
        if day >= HOLD:
            continue
        limit = finish(day, prices)
        fold = next(
            (
                label
                for label, area in (("early", dev), ("late", verify))
                if limit and area[0] <= day and limit[1] <= area[-1]
            ),
            None,
        )
        if not fold:
            skipped.append({"day": str(day.date()), "size": size})
            continue
        start, end = limit
        state = conditions(day, archive, cpi, rates)
        row = dict(day=str(day.date()), size=size, group=group, fold=fold, **state)
        row.update(after(day, prices, start, end, moves, archive, state["cycle"], claims))
        rows.append(row)
    ref = moves[-1]
    current = conditions(pd.Timestamp(ref["effective"]), archive, cpi, rates)
    return {
        "split": split,
        "covered_to": ref["effective"],
        "reference": {**ref, **current},
        "latest": edition(archive, pd.Period(max(archive), "M")),
        "rows": rows,
        "skipped": skipped,
    }


def select(rows: list[dict], reverse: bool = False) -> list[dict]:
    """Require disjoint windows across ALL reported horizons, in either order."""
    kept = []
    for r in reversed(rows) if reverse else rows:
        if kept and not (r["end"] < kept[-1]["day"] if reverse else kept[-1]["end"] < r["day"]):
            continue
        kept.append(r)
    return kept[::-1] if reverse else kept


def summarize(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0}
    ends = [r["ret"] for r in rows]
    stats = dict(
        n=len(rows),
        hikes=len({r["group"] for r in rows if r["group"]}),
        up=sum(r > 0 for r in ends),
        average=round(mean(ends), 2),
        median=round(median(ends), 2),
        sd=round(stdev(ends), 2) if len(rows) > 1 else None,
        vol=round(median(r["vol"] for r in rows), 2),
        worst=min(rows, key=lambda r: r["draw"]),
        lowest=min(rows, key=lambda r: r["ret"]),
        best=max(rows, key=lambda r: r["ret"]),
        first=rows[0]["day"],
        last=rows[-1]["day"],
    )
    for name in COLUMNS:
        observed = [r[name] for r in rows if r[name] is not None]
        counts = Counter(map(direction, observed))
        stats[name] = {
            "n": len(observed),
            "up": counts[1],
            "same": counts[0],
            "down": counts[-1],
            "median": median(observed) if observed else None,
        }
    return stats


def compare(book: dict) -> dict:
    r, current = book["reference"], book["latest"]
    if r["up"] != MOVE or not (r["cycle"] and r["inflation"] and current):
        raise ValueError("本期缺少与既定条件相符的参照")
    output = {}
    for kind, ref in (("month", current), ("hike", r["cycle"])):
        full = [x for x in book["rows"] if bool(x["size"]) == (kind == "hike")]
        if full != sorted(full, key=lambda x: x["day"]):
            raise ValueError("按日期排列后再分段")
        fixed = {x["day"] for x in select(full)}
        size = [x for x in full if x["size"] == MOVE] if kind == "hike" else full
        matched = [x for x in size if x["cycle"] and x["cycle"]["state"] == ref["state"]]
        groups = {"all": full, "matched": matched}
        if kind == "hike":
            groups["same"] = size
            groups["prices"] = [
                x
                for x in matched
                if x["inflation"] and x["inflation"]["state"] == r["inflation"]["state"]
            ]
        for key, g in groups.items():
            chosen, backwards = select(g), select(g, True)
            output[f"{kind}_{key}"] = dict(
                eligible=len(g),
                missed=sum(not x["cycle"] for x in g),
                match=summarize(chosen),
                reverse=summarize(backwards),
                fixed=summarize([x for x in g if x["day"] in fixed]),
                early=summarize([x for x in chosen if x["fold"] == "early"]),
                late=summarize([x for x in chosen if x["fold"] == "late"]),
                dates=[x["day"] for x in chosen],
                backward_dates=[x["day"] for x in backwards],
            )
    return output
