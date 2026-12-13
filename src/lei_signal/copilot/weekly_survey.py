"""Re-read the latest monthly manufacturing release in the existing public archive."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from hashlib import sha256
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from lei_signal.market_context.observation_sessions import ZONES
from lei_signal.public_events.manufacturing_orders import COMPONENTS, TITLE, survey_reading

from .weekly_chip_release import _ERRORS, public_snapshot

_INDEX = "https://www.stats.gov.cn/sj/zxfb/"
_FILE = re.compile(r"https://www\.stats\.gov\.cn/sj/zxfb/(\d{6})/(t(\d{8})_\d+)\.html")
_HEADER = [
    "",
    "新出口订单",
    "进口",
    "采购量",
    "主要原材料购进价格",
    "出厂价格",
    "产成品库存",
    "在手订单",
    "生产经营活动预期",
]


def _rows(raw, periods):
    """Use the manufacturing table by its full header, never a service-sector namesake."""
    doc = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    matches = []
    base = []
    for table in doc.select("table"):
        rows = [
            [c.get_text("", strip=True) for c in tr.find_all(["td", "th"], recursive=False)]
            for tr in table.select("tr")
        ]
        # The publisher can repeat identical tables for its desktop and phone layouts.
        if COMPONENTS in rows and rows not in base:
            base.append(rows)
        if _HEADER in rows and rows not in matches:
            matches.append(rows)
    if len(base) > 1:
        raise ValueError("同一份月报的两张生产表不一致")
    if len(matches) != 1:
        return {}
    result = {}
    for row in matches[0][matches[0].index(_HEADER) + 1 :]:
        if not row or not (m := re.fullmatch(r"(\d{4})年(\d{1,2})月", row[0])):
            continue
        month = f"{m[1]}-{int(m[2]):02d}"
        if month not in periods:
            continue
        if month in result or len(row) != len(_HEADER):
            return {}
        values = row[5:8]
        if not all(re.fullmatch(r"\d+(?:\.\d+)?", v) and 0 <= float(v) <= 100 for v in values):
            return {}
        result[month] = dict(
            zip(("output_price", "finished_inventory", "backlog"), map(float, values), strict=True)
        )
    return result if set(result) == set(periods) else {}


def _latest(root, bundle, generated):
    health = bundle["source_health"]["nbs"]
    checked = datetime.fromisoformat(health["checked_at"])
    if (
        not checked.tzinfo
        or checked > generated
        or checked.date() != generated.date()
        or health["source_url"] != _INDEX
        or health["status"] not in ("匹配到当周披露", "所查范围无匹配披露")
    ):
        raise ValueError("统计局本次目录待核")
    proof = health["evidence"]
    if not re.fullmatch("nbs-[0-9a-f]{16}\\.raw", proof["snapshot"]):
        raise ValueError("统计局目录留存待核")
    path = root / "evidence" / bundle["as_of"] / proof["snapshot"]
    if path.is_symlink() or path.stat().st_size > 2_000_000:
        raise ValueError("目录文件待核")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != proof["sha256"]:
        raise ValueError("统计局目录已变")
    doc = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    candidates = {}
    for link in doc.select("a[href]"):
        title = link.get_text("", strip=True)
        if not (m := TITLE.fullmatch(title)):
            continue
        month = date(int(m[1]), int(m[2]), 1)
        candidates.setdefault(month, set()).add((title, urljoin(_INDEX, link["href"])))
    month = max(candidates)
    ((title, url),) = candidates[month]
    match = _FILE.fullmatch(url)
    if not match or match[1] != match[3][:6]:
        raise ValueError("月报链接待核")
    released = datetime.strptime(match[3], "%Y%m%d").date()
    if not (
        month <= released <= checked.date()
        and 0 <= (checked.date() - released).days <= 35
        and (released - month).days <= 38
    ):
        raise ValueError("月报时间待核")
    return match[2], dict(title=title, date=released.isoformat(), url=url)


def survey(root, bundle, generated):
    """Follow a dated release beyond the seven-day news window; never roll back past a new one."""
    slug, event = _latest(root, bundle, generated)
    released = date.fromisoformat(event["date"])
    for shift in range(7):
        day = released + timedelta(days=shift)
        if day > generated.astimezone(ZONES["CN"]).date():
            break
        original = root / "evidence" / day.isoformat() / f"nbs-manufacturing-{slug}.raw"
        if original.is_symlink() or not original.is_file() or original.stat().st_size > 2_000_000:
            continue
        try:
            archive, seen = public_snapshot(
                root / "history" / day.isoformat() / "weekly.json", generated
            )
        except _ERRORS:
            continue
        if seen.date() != day or archive["as_of"] != day.isoformat():
            continue
        rows = [
            e
            for e in archive["events"]
            if e.get("source") == "nbs" and all(e.get(k) == v for k, v in event.items())
        ]
        if len(rows) != 1 or rows[0].get("fundamental_reading", {}).get("status") != "已核原表":
            continue
        raw = original.read_bytes()
        reading = survey_reading(raw, event, seen)
        if reading["history"] != rows[0]["fundamental_reading"]["history"]:
            raise ValueError("月报与当时的取数不同")
        prev, cur = reading["history"][-2:]
        periods = [prev["period"], cur["period"]]
        extra = _rows(raw, periods)
        return dict(
            period=cur["period"],
            previous_period=prev["period"],
            url=event["url"],
            released=event["date"],
            checked_at=seen.isoformat(),
            sha256=sha256(raw).hexdigest(),
            current={**cur, **extra.get(cur["period"], {})},
            previous={**prev, **extra.get(prev["period"], {})},
        )
    raise ValueError("月报标题已核，未找到该期原表")
