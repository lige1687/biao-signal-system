"""Research only. Pair *saved* US electronics editions and later sector returns.

No accounts, predictions, trading, notices, scheduler or storage on read. The
full Census editions retained here differ from first advance ALFRED estimates.
We do not pool them, or claim that a person saw an observation on its date.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from lei_signal.market_context.observation_sessions import MarketClock, closes
from lei_signal.research.alert_evidence import START, outcome


def _fact(item):
    """Use a single edition throughout. US electronics shipments include more than chips."""
    m = pd.Period(item["period"], "M")
    ship = item["series"]["A34SVS"]
    stock = item["series"]["A34STI"]
    months = [str(m - i) for i in range(6)]
    before, after = (sum(ship[t] for t in batch) for batch in (months[3:], months[:3]))
    return dict(
        period=str(m),
        published_on=item["published_on"],
        received_at=item["checked_at"],
        recent_start=months[2],
        prior_start=months[5],
        prior_end=months[3],
        shipments_pct=round(100 * (after / before - 1), 4),
        inventory_pct=round(100 * (stock[str(m)] / stock[months[3]] - 1), 4),
        shipments_up=after > before,
        inventory_down=stock[str(m)] < stock[months[3]],
    )


def _monthends(clock):
    return [
        day
        for i, day in enumerate(clock.days)
        if day >= START and i + 1 < len(clock.days) and day[:7] != clock.days[i + 1][:7]
    ]


def next_observation(clock):
    return next((d for d in _monthends(clock) if d not in clock.complete), None)


def _after(month, editions):
    # The first locally saved complete release for the exact due month.
    # A later revision or a later month's history cannot replace a missed release.
    final = month + 3
    rec = next((r for r in editions if r["period"] == str(final)), None)
    if not rec:
        return None
    sales = rec["series"]["A34SVS"]
    before = sum(sales[str(month - i)] for i in range(3))
    after = sum(sales[str(month + i)] for i in (1, 2, 3))
    return dict(
        higher=after > before,
        change_pct=round(100 * (after / before - 1), 4),
        received_at=rec["checked_at"],
        published_on=rec["published_on"],
    )


def _returns(clock, day, quotes):
    start = clock.days[clock.positions[day] + 1]
    result = outcome(clock, quotes.get("smh", {}), day, "opportunity")
    broad = clock.window(start, 120, quotes.get("spy", {}))
    growth = clock.window(start, 120, quotes.get("qqq", {}))
    row = dict(
        start=start,
        due=result["due"],
        sector_status=result["status"],
        market_status=broad["status"],
        growth_status=growth["status"],
        relative=None,
        cash=None,
    )
    if result["status"] != "complete":
        return row
    ret = result["price_change_pct"]
    row["cash"] = dict(profitable_and_ahead=result["event"], vs_six_pct=result["versus_split_pct"])
    if broad["status"] == "complete":

        def ratio(k):
            return quotes[k][result["due"]] / quotes[k][start]

        row["relative"] = dict(
            ahead=ratio("smh") > ratio("spy"),
            positive=result["positive"],
            sector_pct=ret,
            vs_market_pct=round(100 * (ratio("smh") - ratio("spy")), 4),
            vs_growth_pct=round(100 * (ratio("smh") - ratio("qqq")), 4)
            if growth["status"] == "complete"
            else None,
            low_pct=result["low_pct"],
            drawdown_pct=result["drawdown_pct"],
        )
    return row


def monthly_rows(clock, editions, quotes):
    ordered = sorted(editions, key=lambda r: datetime.fromisoformat(r["checked_at"]))
    rows = []
    for day in _monthends(clock):
        if day not in clock.complete:
            break
        month = pd.Period(day[:7], "M")
        # Only editions already archived by the previous local date. The
        # checked_at of a later re-fetch must never masquerade as first arrival.
        visible = [
            e
            for e in ordered
            if datetime.fromisoformat(e["checked_at"]).astimezone(clock.zone).date().isoformat()
            < day
            and e["published_on"] < day
            and str(month - 3) <= e["period"] < str(month)
        ]
        if not visible:
            rows.append(dict(date=day, status="source_missing"))
            continue
        last = max(visible, key=lambda e: (e["period"], datetime.fromisoformat(e["checked_at"])))
        rows.append(
            dict(
                date=day,
                status="observed",
                **_fact(last),
                target_month=str(month + 3),
                business=_after(month, ordered),
                **_returns(clock, day, quotes),
            )
        )
    return rows


def by_observation(rows):
    """Descriptive pairs, never count incomplete outcomes or merge related signs.

    Compare each premise to its complement and to all comparable months.
    Calendar windows can overlap, so also retain the number of disjoint
    opportunities. No percentage change is evidence of skill by itself.
    """

    def counts(group, target, flag):
        known = [r for r in group if r.get(target) is not None]
        y = sum(bool(r[target][flag]) for r in known)
        distinct, end = 0, ""
        for r in known:
            start = r["date"] if target == "business" else r["start"]
            if start > end:
                distinct += 1
                # Consecutive business comparisons can share all six months.
                end = (
                    (pd.Period(start[:7], "M") + 5).end_time.date().isoformat()
                    if target == "business"
                    else r["due"]
                )
        return dict(
            n=len(known),
            hits=y,
            disjoint=distinct,
            rate_pct=round(100 * y / len(known), 2) if known else None,
        )

    def compare(group):
        return dict(
            business=counts(group, "business", "higher"),
            relative=counts(group, "relative", "ahead"),
        )

    seen = [r for r in rows if r["status"] == "observed"]
    targets = {"ordinary": compare(seen), "missing": len(rows) - len(seen)}
    for k in ("shipments_up", "inventory_down"):
        targets[k] = {
            "yes": compare([r for r in seen if r[k]]),
            "no": compare([r for r in seen if not r[k]]),
        }
    return targets


def _editions(cache, now, census):
    versions = []
    path = (cache / census.FILE).parent / "electronics-editions"
    if path.is_symlink():
        raise ValueError("电子业存档位置待核")
    for f in sorted(path.glob("*/receipt.json")):
        if f.is_symlink() or f.parent.is_symlink() or f.stat().st_size > 200_000:
            raise ValueError("电子业月报原件标记待核")
        envelope = json.loads(f.read_bytes())
        rec = envelope["data"]
        if datetime.fromisoformat(rec["checked_at"]) > now:
            continue
        census._validate(rec, now)
        if envelope["sha256"] != census._digest(rec) or f.parent.name != census._digest(
            rec["digests"]
        ):
            raise ValueError("电子业原始报告版本有变动")
        for key, expected in rec["digests"].items():
            table = f.parent / (key + ".xlsx")
            if (
                table.is_symlink()
                or table.stat().st_size > 16_000_000
                or census._digest(table.read_bytes()) != expected
            ):
                raise ValueError("电子业原始表格待核")
        versions.append(rec)
    # Two different reports with no ordering evidence cannot be arbitrated by file name.
    if len({(x["period"], datetime.fromisoformat(x["checked_at"])) for x in versions}) != len(
        versions
    ):
        raise ValueError("电子业同一时间留存了不同版本")
    return versions


def audit(cache: Path, now: datetime):
    """Return observable facts and dated follow-up, never a trading recommendation."""
    empty = dict(status="unavailable", rows=[], latest=None, next_observation=None)
    try:
        from lei_signal.fundamentals import electronics_inventory as census

        cache = Path(cache)
        clock = MarketClock("US", now)
        editions = _editions(cache, now, census)
        if not editions:
            return empty
        current = census.load(cache, now)
        last = max(editions, key=lambda x: (x["period"], datetime.fromisoformat(x["checked_at"])))
        matched = current and all(current[k] == last[k] for k in ("period", "series", "digests"))
        fresh = matched and str(pd.Period(now.astimezone(clock.zone), "M") - 3) <= last["period"]
        quotes = {}
        if any(clock.positions[d] + 121 < len(clock.complete) for d in _monthends(clock)):
            for k in ("spy", "smh", "qqq"):
                try:
                    frame = pd.read_parquet(cache / "timing" / (k.upper() + ".parquet"))
                    quotes[k] = closes(frame, ["close"])["close"]
                except (ImportError, KeyError, OSError, TypeError, ValueError):
                    quotes[k] = {}
        rows = monthly_rows(clock, editions, quotes)
        return dict(
            status="observed" if fresh else "stale_or_unverified",
            latest=_fact(last) if fresh else None,
            rows=rows,
            by_observation=by_observation(rows),
            next_observation=next_observation(clock),
            no_trading=True,
            source="美国普查局计算机及电子产品月报的出货额和库存额，均含芯片",
            basis="first_archived_full_reports",
            overlap=True,
        )
    except (
        ImportError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        IndexError,
        OSError,
        OverflowError,
    ):
        return empty
