"""Compare industry months already in the approved daily collection.

A previous release is only background. A failed refresh must match its original
successful snapshot with the same period and observations. Never infer a monthly
release date from a calendar month, or volume from the value of exports.
"""

from __future__ import annotations

import re
from contextlib import suppress
from datetime import date, datetime
from math import isfinite
from pathlib import Path

from lei_signal.public_events import data_root
from lei_signal.public_events.authority_sources import FED_SEMI_IP_INDEX
from lei_signal.public_events.economic_releases import INDEX
from lei_signal.public_events.publisher_news import subscriptions

from . import weekly_filing_checks as checks
from .weekly_chip_release import _ERRORS, _prior_month, public_snapshot

_KR = "kr-chip-exports"
_US = "us-fed-semi-production"
_EXPORT = re.compile(r"https://www\.motir\.go\.kr/kor/article/ATCL3f49a5a8c/\d+/view")
_FED = re.compile(
    r"https://www\.federalreserve\.gov/releases/g17/(?:Revisions/(\d{8})/DefaultRev|current/default)\.htm",
    re.I,
)


def _original(root: Path, sources, generated, now, key, feed):
    row = sources[key]
    checked = datetime.fromisoformat(row["last_success_at"])
    separate = bool(row.get("separate_recheck"))
    if not checked.tzinfo or checked > (now if separate else generated) or row["feed_url"] != feed:
        raise ValueError("来源或成功日期未核到")
    historical = row["status"] == "unavailable"
    if historical:
        day = checked.date().isoformat()
        archive, saved = public_snapshot(root / "history" / day / "weekly.json", generated)
        old = archive["publisher_news"]["sources"][key]
        if (
            saved < checked
            or old["last_success_at"] != row["last_success_at"]
            or old["feed_url"] != feed
            or old["latest_release"] != row["latest_release"]
        ):
            raise ValueError("当前资料与上一次核对的记录不一致")
        row = old
    if (
        row["status"] != "complete"
        or row["invalid"] != 0
        or row["checked_at"] != row["last_success_at"]
        or not re.fullmatch("[0-9a-f]{64}", row["feed_sha256"])
    ):
        raise ValueError("原件或前期不完整")
    doc = row["latest_release"]
    facts = doc["facts"]
    published = date.fromisoformat(doc["date"])
    first = date.fromisoformat(facts["period"] + "-01")
    prior = _prior_month(first)
    if (
        published > checked.date()
        or _prior_month(published) != facts["period"]
        or facts["previous_period"] != prior
    ):
        raise ValueError("报告期或发布日期不连续")
    return dict(
        period=facts["period"],
        previous_period=prior,
        released=doc["date"],
        url=doc["url"],
        checked_at=checked.isoformat(),
        background_only=historical or separate,
        separate_recheck=separate,
    ), facts


def _pair(facts, name, unit):
    [row] = [m for m in facts["measures"] if m["name"] == name]
    pair = (row["previous"], row["value"])
    if row["unit"] != unit or not all(
        type(v) in (int, float) and isfinite(v) and v > 0 for v in pair
    ):
        raise ValueError("两期数据缺失或单位有变")
    return pair


def _exports(proof, facts, company):
    if (
        not _EXPORT.fullmatch(proof["url"])
        or proof["period"] != company["period"]
        or facts["comparison_status"] != "同口径前期已核实"
        or not _EXPORT.fullmatch(facts["comparison_url"])
        or facts["comparison_url"] == proof["url"]
        or not re.fullmatch("[0-9a-f]{64}", facts["original_sha256"])
    ):
        raise ValueError("缺少与本次公司报告同月的韩国出口对照")
    previous, current = _pair(facts, "半导体出口额", "亿美元")
    return dict(
        **proof,
        previous=previous,
        current=current,
        unit="亿美元",
        comparison_url=facts["comparison_url"],
    )


def _output(proof, facts, capacity):
    doc = _FED.fullmatch(proof["url"])
    before, after = _pair(facts, "美国半导体产能利用率", "%")
    if (
        not doc
        or (doc[1] and doc[1] != proof["released"].replace("-", ""))
        or proof["period"] != capacity["data_date"]
        or proof["previous_period"] != capacity["previous"]["data_date"]
        or (before, after) != (round(capacity["previous"]["value"], 2), round(capacity["value"], 2))
    ):
        raise ValueError("两份资料的开工记录或日期不一致")
    previous, current = _pair(facts, "美国半导体工业产出指数", "")
    return dict(**proof, revision=bool(doc[1]), previous=previous, current=current)


def industry_context(now, company, capacity, cache=None, *, gaps=None):
    out = {}
    try:
        root = data_root()
        bundle, generated = public_snapshot(root / "public/weekly.json", now)
        sources = bundle["publisher_news"]["sources"]
        enabled = subscriptions()[0]
        sources = checks.with_rechecks(cache, now, sources, enabled)
    except _ERRORS:
        if gaps is not None and (company or capacity):
            gaps.append("行业原表的收集日期待核")
        return out
    if company:
        with suppress(_ERRORS):
            feed = enabled[_KR]["feed_url"]
            if feed == INDEX["kr_chips"] and enabled[_KR]["economic_series"] == "kr_chips":
                try:
                    out["exports"] = _exports(
                        *_original(root, sources, generated, now, _KR, feed), company
                    )
                except _ERRORS:
                    if gaps is not None:
                        gaps.append("韩国半导体出口与公司营收的同月对照待核")
    if capacity:
        with suppress(_ERRORS):
            feed = enabled[_US]["feed_url"]
            if feed == FED_SEMI_IP_INDEX:
                try:
                    out["production"] = _output(
                        *_original(root, sources, generated, now, _US, feed), capacity
                    )
                except _ERRORS:
                    if gaps is not None:
                        gaps.append("美国半导体产出与开工情况的同月对照待核")
    with suppress(_ERRORS):
        key = checks.EARNINGS
        if enabled[key]["feed_url"] == checks.FEEDS[key]:
            row = sources[key]
            if (
                row.get("separate_recheck")
                or datetime.fromisoformat(row["checked_at"]) <= generated
            ):
                try:
                    out["earnings"] = checks.recent_earnings(row, now)
                except _ERRORS:
                    # Only flag a known recent announcement. A quarter without news is normal.
                    if gaps is not None and checks.recent_notice(row, now):
                        gaps.append("博通本季与上季的实际收入待核")
    return out
