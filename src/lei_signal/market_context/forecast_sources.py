"""Read scheduled forecasts only. Provider schedules do not certify actual publication times."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Any

import requests

WEEKLY_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
WEEKLY = "Forex Factory"
BRIDGE = "Longbridge"
SURVEYS = {
    "30771467": ("CN", "CNY", "国家统计局制造业采购经理指数"),
    "30771942": ("US", "USD", "美国供应管理协会制造业采购经理指数"),
}
MAX_SIZE = 1_000_000
QUOTE = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:%|[KMBT])?", re.ASCII)


def instant(value: datetime | str) -> datetime:
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError("timestamp requires a UTC offset")
    return stamp.astimezone(UTC)


def stamp(value: datetime | str) -> str:
    return instant(value).isoformat(timespec="microseconds")


def _quote(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if len(text) <= 32 and QUOTE.fullmatch(text) else None


def _clean(title: Any) -> bool:
    return (
        isinstance(title, str)
        and 0 < len(title) <= 140
        and title.strip() == title
        and title.isprintable()
    )


def _signature(raw: bytes) -> str:
    if not (0 < len(raw) <= MAX_SIZE):
        raise ValueError("invalid source size")
    return hashlib.sha256(raw).hexdigest()


def _server_time(value: str | None, received: datetime, max_age: timedelta) -> str | None:
    if not value:
        return None
    published = instant(parsedate_to_datetime(value))
    if not -timedelta(minutes=5) <= received - published <= max_age:
        raise ValueError("stale response or clocks disagree")
    return stamp(published)


def weekly_receipt(
    raw: bytes,
    *,
    received_at: datetime,
    server_date: str,
    modified: str | None = None,
) -> dict:
    """Keep the forecast as supplied, including units. Do not infer a survey month."""
    received = instant(received_at)
    server = _server_time(server_date, received, timedelta(minutes=30))
    issued = _server_time(modified, received, timedelta(days=8))
    if not server:
        raise ValueError("no server time")
    # An offset clock cannot move the cut-off back to before a release.
    cutoff = max(received, instant(server), instant(issued) if issued else received)
    checksum = _signature(raw)
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows or len(rows) > 2000:
        raise ValueError("missing weekly calendar")
    counts: Counter = Counter()
    events: list[dict] = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not {"title", "country", "date", "forecast"} <= row.keys():
            raise ValueError("calendar layout changed")
        currency = row["country"]
        if currency not in ("CNY", "USD"):
            counts["other_currency"] += 1
            continue
        title = row["title"]
        if not _clean(title):
            counts["unknown_title"] += 1
            continue
        try:
            due = instant(row["date"])
        except (ValueError, TypeError, OverflowError):
            counts["unknown_time"] += 1
            continue
        if due <= cutoff:
            counts["elapsed"] += 1
            continue
        if due > received + timedelta(days=8):
            raise ValueError("calendar outside the current week")
        if any(row.get(key) not in ("", None) for key in ("actual", "actual_value")):
            counts["already_reported"] += 1
            continue
        key = (currency, title, due)
        if key in seen:
            raise ValueError("conflicting event identifiers")
        seen.add(key)
        forecast = _quote(row["forecast"])
        if forecast is None:
            counts["unpriced"] += 1
            continue
        events.append(
            dict(
                title=title,
                currency=currency,
                scheduled=stamp(due),
                original_time=row["date"],
                period=None,
                forecast=forecast,
                previous=_quote(row.get("previous")),
            )
        )
    # Weekend exports can contain no future releases. Do not accept a stale calendar.
    if not any(_in_week(r["date"], received) for r in rows):
        raise ValueError("calendar outside the current week")
    if counts["unknown_time"] and not events and not counts["elapsed"]:
        raise ValueError("no usable publication clocks")
    return dict(
        source=WEEKLY,
        received=stamp(received),
        server=server,
        modified=issued,
        location=WEEKLY_URL,
        checksum=checksum,
        events=events,
        excluded=dict(counts),
        total=len(rows),
    )


def _in_week(value: Any, received: datetime) -> bool:
    try:
        return abs(instant(value) - received) <= timedelta(days=7)
    except (ValueError, TypeError, OverflowError):
        return False


def bridge_receipt(raw: bytes, *, received_at: datetime, recorded_hash: str) -> dict:
    """Use an already timestamped local provider receipt, never a reconstructed history."""
    received = instant(received_at)
    if recorded_hash != _signature(raw):
        raise ValueError("source does not match the original receipt")
    envelope = json.loads(raw)
    if envelope.get("ok") is not True or envelope.get("error"):
        raise ValueError("incomplete source response")
    payload = envelope["payload"]
    meta = payload["info"]
    code = meta["indicator_code"]
    market, currency, title = SURVEYS[code]
    if market != meta["country"] or meta["periodicity"] != "month":
        raise ValueError("incompatible survey")
    rows = payload["data"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("missing survey")
    events: list[dict] = []
    excluded: Counter = Counter()
    periods, dates = set(), set()
    for row in rows:
        due = instant(row["release_at"])
        if due <= received:
            excluded["elapsed"] += 1
            continue
        period = date.fromisoformat(row["period"])
        if period.day != 1 or due.date() < period or (due.date() - period).days > 62:
            raise ValueError("unknown survey period")
        if period in periods or due in dates:
            raise ValueError("conflicting survey entries")
        periods.add(period)
        dates.add(due)
        forecast = _quote(row.get("forecast_value"))
        if "actual_value" not in row or row["actual_value"] not in ("", None):
            excluded["reported_or_unknown"] += 1
            continue
        if not forecast:
            excluded["unpriced"] += 1
            continue
        if not re.fullmatch(r"\d+(?:\.\d+)?", forecast, re.ASCII) or Decimal(forecast) > 100:
            raise ValueError("incompatible index units")
        events.append(
            dict(
                title=title,
                currency=currency,
                scheduled=stamp(due),
                original_time=row["release_at"],
                period=period.isoformat()[:7],
                forecast=forecast,
                previous=_quote(row.get("previous_value")),
            )
        )
    return dict(
        source=BRIDGE,
        received=stamp(received),
        location=code,
        checksum=recorded_hash,
        events=events,
        excluded=dict(excluded),
        total=len(rows),
    )


def download_week() -> tuple[bytes, str, str | None]:
    """One public request, no redirects, account, retries or local input in the URL."""
    with requests.get(
        WEEKLY_URL,
        stream=True,
        timeout=(4, 10),
        allow_redirects=False,
        headers={"Accept": "application/json"},
    ) as res:
        media = res.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if res.status_code != 200 or res.url != WEEKLY_URL or media != "application/json":
            raise ValueError("unavailable calendar")
        body = res.raw.read(MAX_SIZE + 1, decode_content=True)
        return body, res.headers.get("Date", ""), res.headers.get("Last-Modified")
