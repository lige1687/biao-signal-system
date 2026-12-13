"""Read an approved public issuer's filing. Never promote a headline into a number."""

from __future__ import annotations

import contextlib
import json
import re
from datetime import date, datetime, timedelta
from hashlib import sha256
from math import isfinite
from pathlib import Path

from lei_signal.public_events import data_root
from lei_signal.public_events.policy_sources import NEW_YORK, TSMC_SEC_INDEX

_ID = "tsmc-sec-monthly-revenue"
_FILING = re.compile(
    r"https://www\.sec\.gov/Archives/edgar/data/1046179/[0-9]{18}/tsm-revenue([0-9]{8})\.htm"
)
_ERRORS = (
    LookupError,
    OSError,
    ValueError,
    TypeError,
    AttributeError,
    OverflowError,
    RecursionError,
)


def _prior_month(day):
    return (day.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def _verified_item(item: dict, checked: datetime, now: datetime) -> dict:
    filed = date.fromisoformat(item["date"])
    f = item["facts"]
    doc = _FILING.fullmatch(item["url"])
    if (
        not doc
        or filed.strftime("%Y%m%d") != doc[1]
        or not checked.tzinfo
        or checked > now
        or checked.astimezone(NEW_YORK).date() < filed
        or f["period"] != _prior_month(filed)
        or not re.fullmatch("[a-f0-9]{64}", f["original_sha256"])
    ):
        raise ValueError("月报原件、月份或发布时间不一致")
    measures = {r["name"]: (r["value"], r["unit"]) for r in f["measures"]}
    mom, unit = measures["月度营收环比"]
    yoy, yoy_unit = measures["月度营收同比"]
    if (
        unit != "%"
        or yoy_unit != "%"
        or len(measures) != len(f["measures"])
        or not all(type(v) in (float, int) and isfinite(v) and v >= -100 for v in [mom, yoy])
    ):
        raise ValueError("月度比较口径不一致")
    return {
        "filed": filed.isoformat(),
        "period": f["period"],
        "url": item["url"],
        "checked_at": checked.isoformat(),
        "month_pct": mom,
        "year_pct": yoy,
        "original_sha256": f["original_sha256"],
    }


def public_snapshot(public_file: Path, now: datetime):
    """The saved weekly bundle can retain a failed source's earlier release."""
    if public_file.is_symlink() or public_file.stat().st_size > 4_000_000:
        raise ValueError("周资料待核")
    bundle = json.loads(public_file.read_bytes())
    handoff = bundle.pop("handoff")
    fingerprint = handoff.pop("snapshot_id")
    if handoff.pop("schema_version") != 1:
        raise ValueError("周资料版本待核")
    original = (
        json.dumps(dict(bundle=bundle, **handoff), ensure_ascii=False, indent=2, allow_nan=False)
        + "\n"
    ).encode()
    generated = datetime.fromisoformat(handoff["generated_at"])
    if not generated.tzinfo or generated > now or sha256(original).hexdigest() != fingerprint:
        raise ValueError("周资料日期或内容待核")
    return bundle, generated


def _weekly(public_file: Path, now: datetime):
    bundle, generated = public_snapshot(public_file, now)
    announcements = [
        e["date"]
        for e in bundle.get("events", [])
        if e.get("source") == "台积电经营数据"
        and re.fullmatch(r"https://pr\.tsmc\.com/english/news/\d+", e.get("url", ""))
        and re.fullmatch(r"TSMC [A-Za-z]+ \d{4} Revenue Report", e.get("title", ""))
        and date.fromisoformat(e["date"]) <= generated.date()
    ]
    row = bundle["publisher_news"]["sources"].get(_ID, {})
    recent = max(announcements, default="")
    if row.get("status") != "complete" or row.get("feed_url") != TSMC_SEC_INDEX:
        return None, recent
    return _verified_item(
        row["latest_release"], datetime.fromisoformat(row["last_success_at"]), generated
    ), recent


def _document(folder: Path, period: str, now: datetime):
    """A separately rechecked original can fill a missed monthly release, for that month only."""
    from lei_signal.public_events.policy_sources import _parse_tsmc_revenue_doc

    meta = folder / (period + ".json")
    if meta.is_symlink() or meta.stat().st_size > 2_000:
        raise ValueError("原件标记待核")
    receipt = json.loads(meta.read_bytes())
    document = folder / (period + ".htm")
    if document.is_symlink() or document.stat().st_size > 2_000_000:
        raise ValueError("申报原件待核")
    raw = document.read_bytes()
    if sha256(raw).hexdigest() != receipt["sha256"]:
        raise ValueError("申报原件已变")
    item = _parse_tsmc_revenue_doc(raw, date.fromisoformat(receipt["filed"]), receipt["url"])
    if item["facts"]["period"] != period:
        raise ValueError("报告月份与原件不符")
    return _verified_item(item, datetime.fromisoformat(receipt["checked_at"]), now)


def company_release(cache: Path, now: datetime) -> dict | None:
    """Only read an enabled subscription. No fetch, write or notification."""
    try:
        from lei_signal.public_events.publisher_news import subscriptions

        if subscriptions()[0][_ID]["feed_url"] != TSMC_SEC_INDEX:
            return None
    except _ERRORS:
        return None
    today = now.astimezone(NEW_YORK).date()
    month = _prior_month(today)
    allowed = (month, _prior_month(date.fromisoformat(month + "-01")))
    options = []
    try:
        item, latest = _weekly(data_root() / "public" / "weekly.json", now)
        if item and item["period"] in allowed:
            options.append(item)
    except _ERRORS:
        latest = ""
    for period in allowed:
        # Earlier originals can confirm the same verified edition. On their own
        # they do not establish that the latest reporting month is unavailable.
        if period != month and not any(q["period"] == period for q in options):
            continue
        with contextlib.suppress(_ERRORS):
            proof = _document(cache / "weekly-filings", period, now)
            options.append({**proof, "separate_recheck": True})
    if not options:
        return None
    best = max(options, key=lambda rec: rec["filed"])
    if latest > best["filed"] or any(
        item["period"] == best["period"]
        and (item["year_pct"], item["month_pct"]) != (best["year_pct"], best["month_pct"])
        for item in options
    ):
        return None
    return best
