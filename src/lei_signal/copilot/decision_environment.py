"""Same-close US background for the Nasdaq question. No aggregate score or trade triggers."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from pathlib import Path

from lei_signal.api.close_sessions import adjacent_closes, last_completed
from lei_signal.market_context.picture_inputs import NY, check

from .decision_inputs import observation
from .public_market_picture import _FAILURES

VIX = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
BREADTH = "https://chartschool.stockcharts.com/table-of-contents/market-indicators/percent-above-moving-average"
# The existing macro_historical_analogs._us_regime_traits and desktop breadth definitions
# are presentation references only. Parity tests cover both cut points and equality.
CUTS = {"real_rate": (0.5, 1.8), "credit": (4.5, 5.5), "fear": (15, 20), "breadth": (30, 70)}
LABELS = {
    "real_rate": ("较低", "居中", "偏高"),
    "credit": ("未明显收紧", "趋紧", "偏紧"),
    "fear": ("平静", "温和", "偏高"),
    "breadth": ("偏弱", "居中", "强势"),
}
JOINT = frozenset(("price", "erp", *CUTS))


def band(key, value):
    check(type(value) in (int, float) and math.isfinite(value))
    low, high = CUTS[key]
    level = 1
    if value < low or (key != "breadth" and value == low):
        level = 0
    if value > high or (key != "breadth" and value == high):
        level = 2
    return dict(low=low, high=high, index=level, labels=list(LABELS[key]))


def _timestamp(value, now, day):
    ts = datetime.fromisoformat(value)
    check(ts.utcoffset() is not None and ts <= now)
    check(str(last_completed(ts, NY.key)) == day)


def _fear(cache: Path, now, days):
    """Same source as the daily market review. VIX is a broad-market proxy, never NDX itself."""
    from lei_signal.market_context.review_inputs import _pressure_input, load_json

    end = days[-1]
    root = cache / "macro_context"
    report = load_json(root / "cboe_vol.json")
    status = load_json(root / "refresh_status.json")["feeds"]["cboe_vol"]
    check(
        report["feed"] == "cboe_vol"
        and report["status"] == "ok"
        and status["status"] in {"fresh_cached", "ok", "refreshed"}
        and status["latest_date"] == report["latest_date"] == end
        and status["fetched_at"] == report["fetched_at"]
        and report["unit"] == "points_and_ratio"
        and report["source_url"] == VIX
    )
    _timestamp(report["fetched_at"], now, end)
    series = _pressure_input(cache, "us").tail(len(days))
    check([str(d.date()) for d in series.index] == days)
    values = [float(x) for x in series]
    check(all(0 < v < 500 for v in values) and values[-1] == report["metrics"]["vix"])
    return observation(
        "fear",
        "美股预期波动",
        end,
        f"标普期权反映的未来三十天波动预期从{days[0]}的{values[0]:.2f}点"
        f"变为{values[-1]:.2f}点。系统观察分界为15和20点。",
        "芝加哥期权交易所",
        [VIX, "https://fred.stlouisfed.org/series/VIXCLS"],
        value=values[-1],
        unit="点",
        first=[days[0], values[0]],
        window=[[day, value] for day, value in zip(days, values, strict=True)],
        limit="反映美股大盘对波动的担心，不预测涨跌方向，也不是纳指本身的波动。",
    )


def _breadth(cache: Path, now, days):
    """Use actual counts for all six closes. Never infer counts from the historical percent."""
    from lei_signal.market_context import breadth_reading as breadth
    from lei_signal.market_context.review_inputs import load_json

    end = days[-1]
    path = cache / "sp500_ma_breadth_history.json"
    latest = breadth.read(path, "US", now=now)
    check(latest["current"] and latest["as_of"] == end and latest["compared_with"] == days[0])
    receipt = load_json(cache / "market_observation_refresh_status.json")["breadth-us"]
    raw = path.read_bytes()
    install = receipt["last_install"]
    check(
        install["date"] == end
        and install["sha256"] == hashlib.sha256(raw).hexdigest()
        and receipt["as_of"] == end
        and receipt["status"] in {"updated", "up_to_date"}
    )
    _timestamp(install["installed_at"], now, end)
    data = json.loads(raw)[-len(days) :]
    check([r["date"] for r in data] == days)
    rows = []
    for row in data:
        counts = row["sample_counts"]
        n = counts["eligible"]["50"]
        above = counts["above"]["50"]
        ratio = row["breadth_50"]
        check(breadth.matches_observed_count(ratio, n, counts["universe_count"], 4, above))
        rows.append([row["date"], ratio, above, n])
    check(rows[-1][1] == latest["breadth_50"])
    _, pct, above, n = rows[-1]
    return observation(
        "breadth",
        "美股大盘参与面",
        end,
        f"本机标普样本里站上五十日均价的占比从{days[0]}的{rows[0][1]:.2f}%"
        f"变为{pct:.2f}%，本次有{n}只可核算，其中{above}只站上。"
        "低于30%算偏弱，高于70%算强势，过半只说明多数在均价之上。",
        "雷系统标普样本逐日统计",
        [BREADTH],
        value=pct,
        unit="%",
        first=rows[0][:2],
        window=rows,
        eligible=n,
        above=above,
        limit="仅为美股大盘背景。样本不等于完整成分名单或纳指公司，站上均线和本周上涨是两件事。",
    )


def add_context(data, cache, now):
    """Each input can fail independently, leaving useful dated facts available."""
    prices = data["curves"].get("price", [])
    if len(prices) < 6:
        return
    days = [q[0] for q in prices[-6:]]
    for key, read, label in (
        ("fear", _fear, "大盘预期波动"),
        ("breadth", _breadth, "大盘站上五十日均价的比例"),
    ):
        try:
            check(days[-1] == data["expected_close"])
            data["facts"][key] = read(cache, now, days)
        except _FAILURES:
            data["gaps"].append(f"{label}未核齐同一周的记录，暂不判断这项压力。")


def validate_window(facts, prices):
    """Do not let a stale or internally contradictory reading into a cross-market interpretation."""
    days = [r[0] for r in prices[-6:]]
    if {"fear", "breadth"} & facts.keys():
        check(len(days) == 6)
        for before, after in zip(days[:-1], days[1:], strict=True):
            check(adjacent_closes(date.fromisoformat(before), date.fromisoformat(after), NY.key))
    for key in ("fear", "breadth"):
        if key not in facts:
            continue
        fact = facts[key]
        rows = fact["window"]
        check(
            len(rows) == 6
            and [r[0] for r in rows] == days
            and rows[-1][0] == fact["as_of"]
            and rows[-1][1] == fact["value"]
            and rows[0][:2] == fact["first"]
            and fact["unit"] == ("点" if key == "fear" else "%")
            and all(type(r[1]) in (int, float) and math.isfinite(r[1]) for r in rows)
        )
        if key == "fear":
            check(all(len(x) == 2 and 0 < x[1] < 500 for x in rows))
        else:
            check(rows[-1][2:] == [fact["above"], fact["eligible"]])
            for _, value, count, n in rows:
                check(
                    type(n) is int
                    and type(count) is int
                    and 0 <= count <= n
                    and n > 0
                    and abs(100 * count / n - value) <= 0.000050001
                )


def verify_path(path, example):
    check(
        len(path) == 64
        and path[0] == [example["day"], example["start_close"]]
        and path[-1] == [example["through"], example["end_close"]]
    )
    high, worst, prior = 0, 0, None
    for label, close in path:
        day = date.fromisoformat(label)
        check(math.isfinite(close) and close > 0)
        if prior is not None:
            check(adjacent_closes(prior, day, NY.key))
        high = max(high, close)
        worst = min(worst, 100 * (close / high - 1))
        prior = day
    check(
        round(worst, 2) == example["max_drawdown"]
        and round(100 * (path[-1][1] / path[0][1] - 1), 2) == example["change"]
    )
