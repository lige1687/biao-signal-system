"""Research-only December 2026 NDX comparison. No remote fetch or scheduled job.

Use independently checked, dated securities files. Do not substitute a fund's holdings,
an undated list, or the SP500 observation matrix for an official index roster.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from lei_signal.research.observation_timing import MarketClock

# Nasdaq Dec 11, 2026 8:00 p.m. EST reconstitution release. Use security counts, not weights.
ADD = frozenset(["ANT", "GM", "HLT", "KMB", "MDLN"])
DROP = frozenset(["ALNY", "CRWV", "DXCM", "MCHP", "ODFL"])
PRIOR, AFTER = "2026-12-18", "2026-12-21"
WINDOWS = (20, 50, 200)
ANT_LISTED = "2026-11-19"  # date in the Dec 8 observation plan. Reconfirm with the dated listing.


def readiness(now: datetime) -> dict:
    clock = MarketClock("US", now)
    days = clock.days
    phase = (
        "waiting_for_prior_close"
        if PRIOR not in clock.complete
        else "waiting_for_first_close"
        if AFTER not in clock.complete
        else "check_sources"
    )
    return dict(
        phase=phase,
        as_of_completed=clock.latest,
        close_beijing={
            dt: clock.instants[clock.positions[dt]]
            .astimezone(ZoneInfo("Asia/Shanghai"))
            .isoformat()
            for dt in (PRIOR, AFTER)
        },
        window_starts={
            d: {n: days[clock.positions[d] + 1 - n] for n in WINDOWS} for d in (PRIOR, AFTER)
        },
        ant_session_limits=[
            sum(ANT_LISTED <= day <= d for day in days) if d else 0
            for d in [clock.latest, PRIOR, AFTER]
        ],
        session_limits_not_prices=True,
        listing_date_assumed=ANT_LISTED,
    )


def _validate(data: dict, day: str, clock: MarketClock, now: datetime):
    if day not in clock.complete:
        raise ValueError("当日美股尚未收盘")
    if (
        data.get("index") != "NDX"
        or data.get("as_of") != day
        or data.get("roster_as_of") != day
        or data.get("roster_kind") != "official"
    ):
        raise ValueError("需要对应收盘日的纳斯达克100正式证券名单")
    source = urlparse(data.get("roster_source", ""))
    host = source.hostname or ""
    if source.scheme != "https" or (host != "nasdaq.com" and not host.endswith(".nasdaq.com")):
        raise ValueError("需复核原发行方的名单与日期")
    captured = datetime.fromisoformat(data.get("captured_at", ""))
    if (
        captured.utcoffset() is None
        or captured > now
        or captured < clock.instants[clock.positions[day]]
    ):
        raise ValueError("取得时刻必须带时区，且不能早于收盘或晚于核对时间")
    if not data.get("provider") or data.get("price_basis") != "USD_adjusted_close":
        raise ValueError("需要同口径美元调整收盘，并保留来源")
    symbols = data.get("members")
    if (
        not isinstance(symbols, list)
        or not symbols
        or any(not isinstance(x, str) or not x or x.strip().upper() != x for x in symbols)
        or len(symbols) != len(set(symbols))
        or len(symbols) != data.get("security_count")
    ):
        raise ValueError("官方证券总数与逐只名单不符，或有重复")
    roster = set(symbols)
    if day == PRIOR and (roster & ADD or not roster > DROP):
        raise ValueError("旧名单与公告变动不符")
    prices = data.get("prices")
    if not isinstance(prices, dict):
        raise ValueError("缺收盘资料")
    if any(not isinstance(series, dict) for series in prices.values()):
        raise ValueError("收盘价须按证券和交易日分列")
    if any(
        date.fromisoformat(dt).isoformat() != dt or dt > day
        for series in prices.values()
        for dt in series
    ):
        raise ValueError("日期无效或包含未来日期，不能用于换样核对")
    if data.get("listed", {}).get("ANT") != ANT_LISTED:
        raise ValueError("需核对新股上市日")
    for s in roster | ADD:
        since = data.get("listed", {}).get(s)
        if since and date.fromisoformat(since).isoformat() != since:
            raise ValueError("上市日格式错误")
        if since and since > day:
            raise ValueError("需确认上市与首日数据")
    return roster


def _status(data, universe, dates):
    """Name -> True/False if measured, or reason when no full contiguous series."""
    valid = {}
    excluded = {}
    unknown = set()
    for s in sorted(universe):
        listed = data.get("listed", {}).get(s)
        if listed and listed > dates[0]:
            excluded[s] = dict(reason="too_short", first_trade=listed)
            continue
        row = data["prices"].get(s, {})
        halts = set(data.get("halts", {}).get(s, []))
        holes = []
        values = []
        halted = []
        for day in dates:
            try:
                px = Decimal(str(row.get(day)))
                good = px.is_finite() and px > 0
            except (InvalidOperation, ValueError):
                good = False
            if day in halts:
                if good:
                    raise ValueError(f"{s} 同日同时有停牌和有效收盘信息，请复核")
                halted.append(day)
            elif good:
                values.append(px)
            else:
                holes.append(day)
        if holes:
            unknown.add(s)
            excluded[s] = dict(reason="missing_quote", dates=holes, halts=halted)
        elif halted:
            excluded[s] = dict(reason="halt", dates=halted)
        else:
            valid[s] = len(dates) * values[-1] > sum(values)
    return valid, excluded, unknown


def _counts(status, symbols):
    valid, excluded, unknown = status
    n = len(symbols & valid.keys())
    high = sum(valid[s] for s in symbols & valid.keys())
    gaps = unknown & symbols
    return dict(
        above=high,
        eligible=n,
        total=len(symbols),
        pct=100 * high / n if n and not gaps else None,
        unknown=sorted(gaps),
        excluded={k: excluded[k] for k in sorted(symbols & excluded.keys())},
    )


def _delta(first, second):
    if first["pct"] is not None and second["pct"] is not None:
        return second["pct"] - first["pct"]


def check(now: datetime, prior: dict | None = None, after: dict | None = None) -> dict:
    clock = MarketClock("US", now)
    result = dict(readiness(now), baseline=None, comparison=None, research_only=True)
    if prior is None:
        if after is not None:
            raise ValueError("需要先核生效前的正式名单和价格")
        return result
    old = _validate(prior, PRIOR, clock, now)
    new = (old - DROP) | ADD
    keep = old & new
    result["baseline"] = {}
    if after is not None:
        if _validate(after, AFTER, clock, now) != new:
            raise ValueError("公告和实际名单不一致，请核对临时调整")
        if prior["provider"] != after["provider"]:
            raise ValueError("两天报价来源不一致，先核对价格口径")
        for s in new:
            if prior.get("listed", {}).get(s) != after.get("listed", {}).get(s):
                raise ValueError("同一股票的上市日不一致，先核对证券身份")
        result["comparison"] = {}
    for n in WINDOWS:
        windows = result["window_starts"]
        early = _status(
            prior, old | new, [d for d in clock.days if windows[PRIOR][n] <= d <= PRIOR]
        )
        original = _counts(early, old)
        alternate = _counts(early, new)
        result["baseline"][n] = dict(
            original=original,
            new_members_same_prices=alternate,
            added=_counts(early, ADD),
            removed=_counts(early, DROP),
            change_pp=_delta(original, alternate),
        )
        if after is None:
            continue
        late = _status(after, new, [d for d in clock.days if windows[AFTER][n] <= d <= AFTER])
        actual = _counts(late, new)
        same = keep & early[0].keys() & late[0].keys()
        rises = sorted(s for s in same if not early[0][s] and late[0][s])
        falls = sorted(s for s in same if early[0][s] and not late[0][s])
        unknown_common = (early[2] | late[2]) & keep
        result["comparison"][n] = dict(
            new_actual=actual,
            total_change_pp=_delta(original, actual),
            fixed_new_roster_change_pp=_delta(alternate, actual),
            common_both=len(same),
            common_total=len(keep),
            common_excluded=sorted(keep - same),
            common_unknown=sorted(unknown_common),
            common_before_above=sum(early[0][s] for s in same),
            common_after_above=sum(late[0][s] for s in same),
            crossed_up=rises,
            crossed_down=falls,
            common_change_pp=100 * (len(rises) - len(falls)) / len(same)
            if same and not unknown_common
            else None,
        )
    return result


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("输入中存在重复字段或同日重复报价")
    return obj


def main():
    parser = argparse.ArgumentParser(description="按公告核对换股影响。只读，不联网。")
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--after", type=Path)
    args = parser.parse_args()
    inputs = {name: path.read_bytes() for name, path in vars(args).items() if path}
    snapshots = {
        k: json.loads(v, object_pairs_hook=_unique, parse_float=Decimal) for k, v in inputs.items()
    }
    result = check(datetime.now(UTC), **snapshots)
    result["input_sha256"] = {k: hashlib.sha256(v).hexdigest() for k, v in inputs.items()}
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
