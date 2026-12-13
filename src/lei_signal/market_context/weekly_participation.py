"""Stock counts at three exchange closes. A missing security is never a flat return.

The collector retains just three prices per name. Public reads verify the batch,
then recompute both weeks over exactly the same end-of-period list. These are
observation samples, not portfolio returns or historical constituent attribution.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from statistics import median

import pandas as pd

from .observation_sessions import ZONES, MarketClock, session_date

CSI_LIST = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons/000300cons.xls"
PROVIDERS = {
    "westock": "腾讯自选股",
    "cn-batch": "沪深北收盘统计使用的逐只行情",
    "yahoo": "雅虎财经",
}


def anchors(market: str, end: str) -> tuple[list[str], bool]:
    """Use calendar weeks, including short holiday weeks, never row offsets."""
    day = date.fromisoformat(session_date(end))
    venue = market.upper()
    clock = MarketClock(venue, datetime.combine(day, time.max, tzinfo=ZONES[venue]))
    if end not in clock.positions:
        raise ValueError("非交易日")
    monday = day - timedelta(days=day.weekday())
    dates = []
    for offset in (-2, -1, 0):
        start = monday + timedelta(weeks=offset)
        stop = start + timedelta(days=6)
        available = [d for d in clock.days if start.isoformat() <= d <= stop.isoformat()]
        if (
            not available
            or start.year not in clock.years
            or (start + timedelta(days=4)).year not in clock.years
        ):
            raise ValueError("缺少完整的相邻交易周日历")
        dates.append(available[-1])
    return [*dates[:2], end], dates[-1] == end


def _price(v):
    return type(v) in (int, float) and math.isfinite(v) and v > 0


def changes(prices: dict) -> dict:
    common = []
    for triple in prices.values():
        if (
            not isinstance(triple, list)
            or len(triple) != 3
            or not all(v is None or _price(v) for v in triple)
        ):
            raise ValueError("收盘价或日期不明确")
        if None not in triple:
            common.append(triple)
    if not common:
        raise ValueError("没有三次收盘都可比的股票")

    def counts(i):
        up = sum(row[i] > row[i - 1] for row in common)
        down = sum(row[i] < row[i - 1] for row in common)
        middle = median((row[i] / row[i - 1] - 1) * 100 for row in common)
        if not math.isfinite(middle):
            raise ValueError("涨跌幅超出范围")
        return dict(up=up, flat=len(common) - up - down, down=down, middle_pct=round(middle, 4))

    return dict(
        total=len(prices),
        common=len(common),
        missing=len(prices) - len(common),
        previous=counts(1),
        current=counts(2),
    )


def cn_members(content: bytes, end: str) -> list[str]:
    """Never roll a composition list with an earlier/later effective date."""
    sheet = pd.read_excel(io.BytesIO(content), dtype=str)
    if (
        len(sheet) != 300
        or sheet.shape[1] < 8
        or set(sheet.iloc[:, 0]) != {end.replace("-", "")}
        or set(sheet.iloc[:, 1]) != {"000300"}
        or sheet.iloc[:, 4].nunique() != 300
    ):
        raise ValueError("沪深300名单日期、指数或数量不符")
    members = []
    for code, venue in zip(sheet.iloc[:, 4], sheet.iloc[:, 7], strict=True):
        if not isinstance(code, str) or not re.fullmatch("[036][0-9]{5}", code):
            raise ValueError("股票代码待核")
        sh = code.startswith("6")
        if venue != ("上海证券交易所" if sh else "深圳证券交易所"):
            raise ValueError("股票代码和市场不对应")
        members.append(("sh" if sh else "sz") + code)
    return sorted(members)


def _sha(value) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def _ending_returns(prices: dict, end: int) -> str:
    # Compare changes name by name. A split that scales both closes equally is harmless.
    return _sha(
        {
            name: round((triple[end] / triple[end - 1] - 1) * 100, 4)
            for name, triple in prices.items()
            if None not in triple
        }
    )


def _location(cache: Path, market: str, row: dict) -> Path:
    if market not in ("cn", "us"):
        raise ValueError("市场不明确")
    parent = cache / "weekly-participation"
    if parent.is_symlink():
        raise ValueError("观察目录待核")
    return parent / f"{market}-{session_date(row['date'])}-{_sha(row)}.json"


def _check(data: dict, market: str, row: dict, now: datetime) -> dict:
    dates, complete = anchors(market, row["date"])
    prices = data["prices"]
    origin = data["source"]
    when = datetime.fromisoformat(data["collected_at"])
    if (
        data["version"] != 1
        or data["market"] != market
        or data["observation"] != _sha(row)
        or data["dates"] != dates
        or not isinstance(prices, dict)
        or not when.tzinfo
        or when > now
        or MarketClock(market.upper(), when).latest != dates[-1]
    ):
        raise ValueError("股票记录与行情的批次或收盘时间不一致")
    if market == "cn":
        if (
            origin not in {"cn-batch", "westock"}
            or len(prices) != 300
            or not all(re.fullmatch(r"sh6\d{5}|sz[03]\d{5}", name) for name in prices)
            or not re.fullmatch("[a-f0-9]{64}", data["list_sha256"])
        ):
            raise ValueError("沪深300名单待核")
    elif (
        origin != "yahoo"
        or len(prices) != row["sample_counts"]["universe_count"]
        or not all(re.fullmatch(r"[A-Z0-9.-]{1,16}", name) for name in prices)
    ):
        raise ValueError("美国登记样本与本批观察不符")
    removed = data.get("departures", {})
    if removed:
        if (
            market != "cn"
            or not isinstance(removed, dict)
            or len(removed) > 300
            or prices.keys() & removed.keys()
            or not all(re.fullmatch(r"sh6\d{5}|sz[03]\d{5}", name) for name in removed)
        ):
            raise ValueError("调出名单无法核实")
        changes({**prices, **removed})
    index = data.get("index_closes")
    if index is not None and (market != "us" or len(index) != 3 or not all(map(_price, index))):
        raise ValueError("标普500日期或价格待核")
    return {
        **changes(prices),
        "dates": dates,
        "full_week": complete,
        "index_closes": index,
        "collected_at": data["collected_at"],
        "price_source_cn": PROVIDERS[origin],
        "common_sha256": _sha(sorted(k for k, v in prices.items() if None not in v)),
        "sample_sha256": _sha(sorted(prices)),
        "previous_returns": _ending_returns(prices, 1),
        "current_returns": _ending_returns(prices, 2),
        "list_sha256": data.get("list_sha256"),
    }


def save_sample(
    cache: Path,
    market: str,
    row: dict,
    prices: dict,
    *,
    source: str,
    now: datetime,
    roster: bytes | None = None,
    index_closes: list | None = None,
    departures: dict | None = None,
) -> Path:
    """One immutable attachment per accepted observation, outside the live history."""
    dst = _location(cache, market, row)
    dates, _ = anchors(market, row["date"])
    if market == "cn" and (not roster or sorted(prices) != cn_members(roster, dates[-1])):
        raise ValueError("价格和当期名单无法配对")
    data = dict(
        version=1,
        market=market,
        dates=dates,
        prices=prices,
        source=source,
        observation=_sha(row),
        collected_at=now.isoformat(),
        index_closes=index_closes,
        list_sha256=hashlib.sha256(roster).hexdigest() if roster else None,
    )
    if departures:
        data["departures"] = departures
    _check(data, market, row, now)
    packed = json.dumps(
        dict(data=data, sha256=_sha(data)), sort_keys=True, allow_nan=False
    ).encode()
    if len(packed) > 256_000:
        raise ValueError("股票样本超出可核范围")
    dst.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, prefix=".participation-") as out:
        out.write(packed)
        out.flush()
        os.fsync(out.fileno())
        try:
            os.link(out.name, dst)
        except FileExistsError:
            if dst.is_symlink() or dst.stat().st_size != len(packed) or dst.read_bytes() != packed:
                raise
    if read_sample(cache, market, row, now) is None:
        raise ValueError("无法核实当期股票样本")
    return dst


def read_sample(
    cache: Path,
    market: str,
    row: dict,
    now: datetime,
    *,
    names=False,
    fixed_list: list[str] | None = None,
) -> dict | None:
    try:
        path = _location(cache, market, row)
        if path.is_symlink() or path.stat().st_size > 256_000:
            return None
        packet = json.loads(path.read_bytes())
        if _sha(packet["data"]) != packet["sha256"]:
            return None
        data = packet["data"]
        result = _check(data, market, row, now)
        if names:
            result["members"] = sorted(data["prices"])
        if fixed_list and market == "cn" and len(set(fixed_list)) == len(fixed_list) == 300:
            combined = {**data["prices"], **data.get("departures", {})}
            fixed = {name: combined.get(name, [None, None, None]) for name in fixed_list}
            if any(None not in triple for triple in fixed.values()):
                result["held_list"] = changes(fixed)
                result["held_list"]["common_sha256"] = _sha(
                    sorted(k for k, v in fixed.items() if None not in v)
                )
                result["held_list"]["previous_returns"] = _ending_returns(fixed, 1)
                result["swaps"] = len(set(fixed_list) - data["prices"].keys())
        return result
    except (
        ValueError,
        OSError,
        TypeError,
        LookupError,
        OverflowError,
        AttributeError,
        RecursionError,
    ):
        return None
