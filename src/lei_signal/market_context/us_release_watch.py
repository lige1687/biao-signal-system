"""Consult the existing publisher archive without network access.

The Labor Department's short bulletins do not contain wage revisions or all
inflation measures. Show only verifiable monthly facts, separately from reviewed
full releases. An announcement date never substitutes for an intraday time.
"""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .review_inputs import ERRORS

NY = ZoneInfo("America/New_York")
BULLETINS = {"prices": ("bls_cpi", "cpi"), "jobs": ("bls_jobs", "empsit")}
FED = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
ATOM = "{http://www.w3.org/2005/Atom}"
MONTHS = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _read(p, limit):
    if p.is_symlink() or p.stat().st_size > limit:
        raise ValueError("公告原件待核")
    return p.read_bytes()


def _source(folder, book, name, url, now):
    item = book["source_health"][name]
    seen = datetime.fromisoformat(item["checked_at"])
    day = date.fromisoformat(book["as_of"])
    proof = item["evidence"]
    digest = proof["sha256"]
    if (
        item["source_url"] != url
        or seen.utcoffset() is None
        or not timedelta(0) <= now - seen <= timedelta(hours=48)
        or day > seen.date()
        or not re.fullmatch("[a-f0-9]{64}", digest)
        or proof["snapshot"] != name + "-" + digest[:16] + ".raw"
    ):
        raise ValueError("公告来源或时间待复核")
    raw = _read(folder / "evidence" / str(day) / proof["snapshot"], 500000)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("原件有变化")
    return raw, seen.astimezone(NY)


def _month(body, period):
    want = MONTHS[period.month]
    if set(re.findall(r"\b(?:" + "|".join(MONTHS[1:]) + r")\b", body)) != {want}:
        raise ValueError("统计月份待核")
    return want


def _prices(body, period):
    first = body.split(". ", 1)[0]
    month = _month(first, period)
    number = r"(\d{1,2}\.\d) percent"
    m = re.fullmatch(
        rf"In {month}, the Consumer Price Index for All Urban Consumers "
        rf"(rose|fell|increased|decreased) {number}, seasonally adjusted(?: \(SA\))?"
        rf"(?:, and (?:rose|fell|increased|decreased) \d{{1,2}}\.\d percent "
        rf"over the last 12 months, not seasonally adjusted(?: \(NSA\))?)?\.?",
        first,
    )
    if not m:
        raise ValueError("美国消费价格月变化待核")
    move = float(m[2]) * (1 if m[1] in {"rose", "increased"} else -1)
    return {
        "price_mom": move
    }, f"季节调整后的居民消费价格环比{move:+.1f}%。未核到完整分项，不能代替联储关注的个人消费价格。"


def _jobs(body, period):
    first = body.split(". ", 1)[0]
    month = _month(first, period)
    size = r"([0-9]{1,3}(?:,[0-9]{3}){1,2})"
    simple = re.match(
        rf"Total nonfarm payroll employment (rose|fell|increased|declined|decreased) "
        rf"by {size} in {month}, and the unemployment rate ",
        first,
    )
    flat = re.match(
        rf"Total nonfarm payroll employment (?:was essentially unchanged|changed "
        rf"little) in {month} \(([+-]){size}\), and the unemployment rate ",
        first,
    )
    both = re.fullmatch(
        rf"Both (?:total )?nonfarm payroll employment \(([+-]){size}\) and the "
        rf"unemployment rate \((\d{{1,2}}\.\d) percent\) changed little in {month}\.?",
        first,
    )
    direction = simple or flat or both
    if not direction:
        raise ValueError("就业变动待核")
    count = int(direction[2].replace(",", "")) * (
        1 if direction[1] in {"rose", "increased", "+"} else -1
    )
    if both:
        rate = float(both[3])
    else:
        item = re.fullmatch(
            r"(?:changed little at|was (?:little changed|unchanged) "
            r"at|(?:increased|decreased|rose|fell|declined) to) (\d{1,2}\.\d) percent\.?",
            first[direction.end() :],
        )
        if not item:
            raise ValueError("失业率待核")
        rate = float(item[1])
    if count % 1000 or abs(count) > 40_000_000 or not 0 <= rate <= 100:
        raise ValueError("就业单位待核")
    return {"payroll_k": count // 1000, "unemployment": rate}, (
        f"非农就业当月{'增加' if count >= 0 else '减少'}{abs(count):,}人，失业率{rate:.1f}%。"
        "这是当月简报，先前月份修订和工资仍需核对。"
    )


def _bulletin(raw, code, seen, now):
    if b"<!" in raw.upper().replace(b"<![CDATA[", b"") or b"\x00" in raw:
        raise ValueError("无法核实公告格式")
    root = ET.fromstring(raw)
    if root.tag != ATOM + "feed" or root.findtext(ATOM + "id") != "bls.gov:feed:" + code:
        raise ValueError("来源待核")
    records = {}
    for item in root.findall(ATOM + "entry"):
        stamp = datetime.fromisoformat(item.findtext(ATOM + "published"))
        when = stamp.date()
        if (
            stamp.utcoffset() is None
            or stamp.utcoffset() != stamp.astimezone(NY).utcoffset()
            or stamp > seen
            or when in records
        ):
            raise ValueError("公布时间待核")
        url = f"https://www.bls.gov/news.release/archives/{code}_{when:%m%d%Y}.htm"
        links = item.findall(ATOM + "link")
        if len(links) != 1 or links[0].attrib["href"] != url:
            raise ValueError("原件日期有变化")
        records[when] = (url, " ".join(item.findtext(ATOM + "content").split()))
    day = max(records)
    if day >= now.date() or now.date() - day > timedelta(days=31):
        raise ValueError("尚未到可用时间或已过期")
    # Some bulletins are timestamped before 08:30 ET. Wait for a later US date
    # as well as an archive receipt after the official publication window.
    if seen.date() == day and (seen.hour, seen.minute) < (8, 30):
        raise ValueError("简报收取时间过早")
    url, body = records[day]
    return day, url, body


def reconcile(cache, now, present, active, gaps, notices):
    now = now.astimezone(NY)
    folder = cache.parent / "weekly-public-events"
    try:
        book = json.loads(_read(folder / "public/weekly.json", 2_000_000))
    except ERRORS:
        return
    if "policy" in active:
        try:
            raw, seen = _source(folder, book, "fed", FED, now)
            issue = datetime.fromisoformat(active["policy"]["released_at"]).date()
            days = [
                datetime.strptime(x.decode(), "%Y%m%d").date()
                for x in re.findall(rb'/newsevents/pressreleases/monetary(\d{8})a\.htm["\x27]', raw)
            ]
            if any(issue < d <= seen.date() and d < now.date() for d in days):
                active.pop("policy")
                active.pop("outlook", None)
                gaps.append("联储日历已列出新决定。利率与预测须核对新原文，暂不沿用上次数字。")
        except ERRORS:
            pass
    for k, (name, code) in BULLETINS.items():
        old = present.get(k)
        if not old:
            continue
        label = "就业" if k == "jobs" else "消费价格"
        try:
            raw, seen = _source(folder, book, name, f"https://www.bls.gov/feed/{code}.rss", now)
            day, url, body = _bulletin(raw, code, seen, now)
        except (*ERRORS, ET.ParseError):
            continue
        before = datetime.fromisoformat(old["released_at"]).date()
        if day < before:
            continue
        if day > before and active.pop(k, None):
            gaps.append(f"美国{label}已有新公告，先停用旧的完整解读。")
        period = day.replace(day=1) - timedelta(days=1)
        month = str(period)[:7]
        try:
            facts, line = (_jobs if k == "jobs" else _prices)(body, period)
        except ERRORS:
            continue
        if day == before:
            if (
                month != old["period"] or any(old["values"][name] != v for name, v in facts.items())
            ) and active.pop(k, None):
                gaps.append(f"美国{label}简报与同日原表不一致，暂停引用。")
        elif month > old["period"] and notices is not None:
            notices[label] = {
                "url": url,
                "date": str(day),
                "period": month,
                "text": f"美国当地{day}公布，{month}" + line,
            }
