"""Trade-date and publication checks shared by sector-dependent readers.

Old market snapshots remain readable as history. Only a dated, completed close may
feed the existing current-day annotations. A later file write cannot renew a quote.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from math import isfinite

from .observation_sessions import ZONES, MarketClock


def number(value, *, minimum=None, maximum=None):
    try:
        return (
            type(value) in (int, float)
            and isfinite(value)
            and (minimum is None or value >= minimum)
            and (maximum is None or value <= maximum)
        )
    except OverflowError:
        return False


def _date(value):
    try:
        return (
            value
            if isinstance(value, str) and date.fromisoformat(value).isoformat() == value
            else None
        )
    except ValueError:
        return None


def _read_time(value):
    # Legacy snapshots used naive local YYYY-MM-DD HH:MM. Date-only strings
    # cannot establish whether the day's close had been reached.
    if not isinstance(value, str) or len(value) < 16 or value[10] not in ("T", " "):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.utcoffset() is not None else stamp.replace(tzinfo=ZONES["CN"])
    except (TypeError, ValueError, OverflowError):
        return None


def inspect(snapshot, now=None):
    raw = snapshot if isinstance(snapshot, dict) else {}
    ref = now or datetime.now(UTC)
    present = [raw[k] for k in ("trading_day", "date", "data_as_of") if raw.get(k) is not None]
    day = _date(present[0]) if present and all(v == present[0] for v in present) else None
    written = raw.get("generated_at") or raw.get("as_of")
    stamp = _read_time(written)
    try:
        clock = MarketClock("CN", ref)
        target = clock.latest
    except (TypeError, ValueError, OSError, LookupError):
        target = None
    if not day:
        note = "行业行情缺少一致的交易日期，本次不采用。"
    elif not target:
        note = f"行业行情标注为{day}，最近收盘日待核，本次不判断。"
    elif day > target:
        note = f"行业日期{day}晚于最近完成的收盘日{target}，本次不采用。"
    elif day < target:
        note = f"行业行情只到{day}，最近收盘日是{target}。旧资料只供回看，不用于今天的操作。"
    elif not stamp or stamp < clock.instants[clock.positions[day]] or stamp > ref:
        note = f"没有核实{day}收盘后取得的行业资料，本次不判断。"
    else:
        note = ""
    return dict(
        current=not note,
        as_of=day,
        data_as_of=day,
        generated_at=written if stamp else None,
        latest_completed=target,
        date_note_cn=note,
    )


def unique_rows(snapshot):
    rows = snapshot.get("boards") if isinstance(snapshot, dict) else None
    if not isinstance(rows, list):
        return []
    found = {}
    duplicates = set()
    for row in rows:
        code = row.get("code") if isinstance(row, dict) else None
        if not isinstance(code, str) or not code or not isinstance(row.get("name"), str):
            continue
        if code in found:
            duplicates.add(code)
        found[code] = row
    return [r for code, r in found.items() if code not in duplicates and r["name"].strip()]


def checked_heat(snapshot, root, now=None):
    """Require the published lookback on the same sessions as the stated close."""
    now = now or datetime.now(UTC)
    info = inspect(snapshot, now)
    if not info["current"]:
        return info, []
    meta = snapshot.get("heat") or {}
    try:
        window = meta["window_days"]
        if type(window) is not int or window < 1 or meta["metric"] != "diverge":
            raise ValueError
        dates = MarketClock("CN", now).complete[-window:]
        if len(dates) != window:
            raise ValueError
        flows = json.loads((root / "sector_flow_history.json").read_text(encoding="utf-8"))
        if not isinstance(flows, dict):
            raise ValueError
        candidates = [b for b in unique_rows(snapshot) if b.get("heat_pctile") is not None]
        if not candidates or meta.get("n_valid") != len(candidates):
            raise ValueError
        for row in candidates:
            points = flows.get(row["code"])
            if not isinstance(points, list) or not number(
                row["heat_pctile"], minimum=0, maximum=100
            ):
                raise ValueError
            subset = points[-window:]
            if [p.get("date") for p in subset] != dates or not all(
                number(p.get(name))
                for p in subset
                for name in ("small_yi", "medium_yi", "super_large_yi")
            ):
                raise ValueError
        return info, candidates
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        note = "行业资金日期、排名范围或交易日不齐，本次不比较各行业的资金变化。"
        return dict(info, current=False, date_note_cn=note), []
