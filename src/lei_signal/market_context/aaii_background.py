"""Confirm the AAII week-ending table for background only. Never extend trading histories."""
from __future__ import annotations

import csv
import math
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

URL = "https://www.aaii.com/sentimentsurvey/sent_results?adv=yes"
_ZONE = ZoneInfo("America/New_York")
_WEEKLY = Path(__file__).resolve().parents[3] / "data/sentiment/aaii.csv"
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_COLS = ("bull_pct", "neutral_pct", "bear_pct")


def _valid(triple):
    return all(0 <= x <= 100 for x in triple) and abs(sum(triple) - 100) < 0.16


def _aligns(a, b):
    return all(abs(x - y) <= 0.051 for x, y in zip(a, b, strict=True))


def dated_observations(now: datetime, path: Path = _WEEKLY) -> dict:
    """Only use independently timestamped issuer readings to identify years, never estimates."""
    out = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["source"] != "auto:aaii.com" or not row.get("first_fetched_at"):
                continue
            seen = datetime.fromisoformat(row["first_fetched_at"])
            monday = date.fromisoformat(row["survey_week"])
            end = monday + timedelta(days=2)
            if (not seen.tzinfo or seen > now or monday.weekday() != 0
                    or not end < seen.astimezone(_ZONE).date() < end + timedelta(days=8)):
                continue
            triple = tuple(float(row[col]) for col in ("bullish", "neutral", "bearish"))
            if not _valid(triple) or out.setdefault(end.isoformat(), triple) != triple:
                raise ValueError("同一周的个人投资者调查记录不一致")
    return out


def _week_end(now):
    today = now.astimezone(_ZONE).date()
    return today - timedelta(days=(today.weekday() - 3) % 7 + 1)


def parse_recent(html: str, anchors: dict, now: datetime) -> dict:
    """The site omits years. Require a contiguous calendar and at least two dated matches."""
    tables = []
    for t in BeautifulSoup(html, "html.parser").select("table"):
        rows = [[c.get_text(strip=True) for c in tr.find_all(["td", "th"], recursive=False)]
                for tr in t.select("tr")]
        if rows and rows[0] == ["Reported Date", "Bullish", "Neutral", "Bearish"]:
            tables.append(rows[1:])
    if len(tables) != 1 or not tables[0]:
        raise ValueError("缺少可唯一识别的调查表")
    end = _week_end(now)
    matched = 0
    observations = []
    for i, row in enumerate(tables[0]):
        day = end - timedelta(weeks=i)
        if (len(row) != 4 or row[0].split() not in ([_MONTHS[day.month-1], str(day.day)], [_MONTHS[day.month-1], f"{day.day:02d}"])
                or not all(re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?%", x) for x in row[1:])):
            raise ValueError("调查周有缺口，或本周数据尚未发布")
        triple = tuple(float(x[:-1]) for x in row[1:])
        if not _valid(triple):
            raise ValueError("调查比例合计异常")
        expected = anchors.get(day.isoformat())
        if expected is not None:
            if not _aligns(expected, triple):
                raise ValueError("同周调查比例与已记录的官方读数不符")
            matched += 1
        observations.append(triple)
    if matched < 2:
        raise ValueError("有日期的调查记录不足以核对年份")
    bull, neutral, bear = observations[0]
    return {"source_url": URL, "latest_date": end.isoformat(), "fetched_at": now.isoformat(),
            "confirmed_weeks": matched, "rows": len(observations),
            "metrics": dict(zip(_COLS, (bull, neutral, bear)), bull_bear_spread_pp=round(bull-bear, 1))}


def select_background(sheet: dict, recent: dict | None, now: datetime) -> tuple[dict, str]:
    """Use only the latest completed weekly release. Sheet dates are Thursdays."""
    end = _week_end(now)
    for doc, expected, page in ((sheet, end + timedelta(days=1), False), (recent, end, True)):
        if not isinstance(doc, dict) or doc.get("latest_date") != expected.isoformat():
            continue
        try:
            if page or doc.get("fetched_at"):
                seen = datetime.fromisoformat(doc["fetched_at"])
                if not seen.tzinfo or seen > now or seen.astimezone(_ZONE).date() <= end:
                    continue
            m = doc["metrics"]
            if not math.isfinite(m["bull_bear_spread_pp"]) or abs(m["bull_bear_spread_pp"]) > 100:
                continue
            if page or doc.get("source_url"):
                if not _valid([m[k] for k in _COLS]) or abs(m["bull_pct"] - m["bear_pct"] - m["bull_bear_spread_pp"]) > 0.151:
                    continue
            if page:
                if doc["source_url"] != URL or doc["confirmed_weeks"] < 2:
                    continue
                if round(m["bull_pct"] - m["bear_pct"], 1) != m["bull_bear_spread_pp"]:
                    continue
            return doc, ""
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return {}, f"美国个人投资者调查截至{end}这一周的结果待核，暂不引用旧值。"


def refresh_weekly(folder, now, timeout, session, *, weekly_path=_WEEKLY):
    """Fetch the same publisher's table only when the download is behind."""
    from .macro_context_refresh import _rjson, _wjson

    path = folder / "aaii_recent.json"
    primary = _rjson(folder / "aaii_sentiment.json") or {}
    current, _ = select_background(primary, _rjson(path), now)
    if current:
        return current
    anchors = dated_observations(now, weekly_path)
    response = session.get(URL, timeout=timeout)
    response.raise_for_status()
    if response.url != URL:
        raise ValueError("问卷来源发生变化，等待核对")
    recent = parse_recent(response.text, anchors, now)
    _wjson(path, recent)
    return recent


def context_reading(folder, sheet, snapshot_at=None):
    """Replay explicit snapshots at their captured time and otherwise use the real clock."""
    from .macro_context_refresh import _rjson

    try:
        now = datetime.fromisoformat(snapshot_at) if snapshot_at else datetime.now(_ZONE)
        if not now.tzinfo:
            raise ValueError
    except (ValueError, TypeError):
        return {}, "美国个人投资者调查的核对时间不明。"
    return select_background(sheet, _rjson(folder / "aaii_recent.json"), now)
