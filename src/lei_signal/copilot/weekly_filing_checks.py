"""Recent public rechecks. Never replace a publisher's automatic history or send news."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from lei_signal.public_events import broadcom
from lei_signal.public_events.authority_sources import FED_SEMI_IP_INDEX
from lei_signal.public_events.economic_releases import INDEX

from .weekly_chip_release import _ERRORS

EARNINGS = "broadcom-ai-earnings"
FEEDS = {
    EARNINGS: broadcom.INDEX,
    "kr-chip-exports": INDEX["kr_chips"],
    "us-fed-semi-production": FED_SEMI_IP_INDEX,
}
_ZONE = ZoneInfo("Asia/Shanghai")


def _digest(rows):
    raw = json.dumps(rows, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def _path(cache, day):
    parent = cache / "weekly-filings"
    if parent.is_symlink():
        raise ValueError("核对目录有变")
    return parent / f"rechecked-{day.isoformat()}.json"


def _validate(row, feed, now):
    checked = datetime.fromisoformat(row["last_success_at"])
    if (
        row["status"] != "complete"
        or row["invalid"] != 0
        or row["feed_url"] != feed
        or row["last_success_at"] != row["checked_at"]
        or not checked.tzinfo
        or checked > now
        or not re.fullmatch("[a-f0-9]{64}", row["feed_sha256"])
        or row["latest_release"]["date"] > checked.date().isoformat()
    ):
        raise ValueError("复查来源、日期或前值不完整")
    return checked


def save_recheck(cache: Path, sources, now: datetime):
    """Explicit verified collection only. One immutable local record per check day."""
    from lei_signal.public_events.publisher_news import subscriptions

    enabled = subscriptions()[0]
    rows = {}
    day = now.astimezone(_ZONE).date()
    for key, feed in FEEDS.items():
        if key not in sources or sources[key].get("status") != "complete":
            continue
        when = _validate(sources[key], feed, now)
        if when.astimezone(_ZONE).date() != day or enabled[key]["feed_url"] != feed:
            raise ValueError("来源未启用或不属于本次复查")
        rows[key] = sources[key]
    raw = json.dumps(
        dict(rows=rows, sha256=_digest(rows)), ensure_ascii=False, allow_nan=False
    ).encode()
    if not rows or len(raw) > 100_000:
        raise ValueError("未确认可复核的原件")
    dst = _path(cache, day)
    dst.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, dst)
    if dst.read_bytes() != raw:
        raise ValueError("复查资料与原件不符")
    return dst


def with_rechecks(cache, now, sources, enabled):
    """Only supplement a failed update. A newer or conflicting official release wins."""
    if cache is None:
        return sources
    combined = dict(sources)
    today = now.astimezone(_ZONE).date()
    for days in range(7):
        day = today - timedelta(days=days)
        try:
            path = _path(cache, day)
            if path.is_symlink() or path.stat().st_size > 100_000:
                continue
            doc = json.loads(path.read_bytes())
            if doc["sha256"] != _digest(doc["rows"]):
                continue
            for key, row in doc["rows"].items():
                if key not in FEEDS or key not in enabled or key not in combined:
                    continue
                current = combined[key]
                if (
                    current["status"] != "unavailable"
                    or enabled[key]["feed_url"] != FEEDS[key]
                    or current["feed_url"] != FEEDS[key]
                ):
                    continue
                checked = _validate(row, FEEDS[key], now)
                if checked.astimezone(_ZONE).date() != day:
                    continue
                if current.get("last_success_at") and checked <= datetime.fromisoformat(
                    current["last_success_at"]
                ):
                    continue
                prior = current.get("latest_release") or {}
                release = row["latest_release"]
                if prior.get("date", "") > release["date"]:
                    continue
                if prior.get("date") == release["date"] and (
                    prior["url"] != release["url"]
                    or prior["facts"]["period"] != release["facts"]["period"]
                    or prior["facts"]["measures"] != release["facts"]["measures"]
                ):
                    continue
                combined[key] = {**row, "separate_recheck": True}
        except _ERRORS:
            continue
    return combined


def _report_period(url):
    match = re.fullmatch(r"https://www\.prnewswire\.com(/news-releases/[a-z0-9-]+\.html)", url)
    link = broadcom.PATH.fullmatch(match[1]) if match else None
    if not link:
        raise ValueError("季报发布地址不符")
    return int(link[2]), broadcom.QUARTERS.index(link[1]) + 1


def recent_notice(row, now):
    """A known reporting date alone allows a gap note, never an amount."""
    if row["feed_url"] != broadcom.INDEX:
        raise ValueError("季报来源有变")
    doc = row["latest_release"]
    period = _report_period(doc["url"])
    checked = datetime.fromisoformat(row["checked_at"])
    stamp = datetime.fromisoformat(doc["published_at"])
    ny = ZoneInfo("America/New_York")
    if (
        not checked.tzinfo
        or not stamp.tzinfo
        or not stamp <= checked <= now
        or stamp.astimezone(ny).date().isoformat() != doc["date"]
        or (now.astimezone(ny).date() - stamp.astimezone(ny).date()).days > 6
    ):
        raise ValueError("季报时间不在这次观察范围")
    return period


def recent_earnings(row, now):
    """Keep a recent quarterly actual distinct from a forecast or a month."""
    checked = _validate(row, broadcom.INDEX, now)
    doc = row["latest_release"]
    facts = doc["facts"]
    year, q = recent_notice(row, now)
    previous = (year, q - 1) if q > 1 else (year - 1, 4)
    [amount] = facts["measures"]
    if (
        not re.fullmatch("[0-9a-f]{64}", facts["original_sha256"])
        or facts["period"] != f"FY{year} Q{q}"
        or _report_period(facts["comparison_url"]) != previous
        or facts["previous_period"] != f"FY{previous[0]} Q{previous[1]}"
        or amount["name"] != "AI 半导体收入"
        or amount["unit"] != "十亿美元"
        or amount["basis"] != "公司披露的本财季实际收入"
        or not all(
            type(v) in (int, float) and 0 < v < float("inf")
            for v in [amount["value"], amount["previous"]]
        )
    ):
        raise ValueError("本季和上季的实际收入未核齐")
    return dict(
        period=facts["period"],
        previous_period=facts["previous_period"],
        released=doc["date"],
        year=year,
        quarter=q,
        url=doc["url"],
        comparison_url=facts["comparison_url"],
        checked_at=checked.isoformat(),
        separate_recheck=bool(row.get("separate_recheck")),
        current=amount["value"],
        previous=amount["previous"],
        unit=amount["unit"],
        background_only=bool(row.get("separate_recheck")),
    )
