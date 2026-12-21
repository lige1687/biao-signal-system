"""Current reporting companies. Calendar, filings and price cutoffs are independent."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import date, datetime, time

from .china_groups import GROUP, activity, symbol
from .china_release import FILINGS, SH, day, digest, local, number

INFO = (
    "SECURITY_CODE,SECURITY_NAME_ABBR,REPORTDATE,NOTICE_DATE,BASIC_EPS,WEIGHTAVG_ROE,"
    "YSTZ,SJLTZ,MGJYXJJE,XSMLL,PUBLISHNAME,PARENT_NETPROFIT,TOTAL_OPERATE_INCOME,"
    "UPDATE_DATE,SECUCODE,SECURITY_TYPE,ORG_CODE"
)
QUOTES = (
    "f2~01~SECURITY_CODE~CLOSE_PRICE,f3~01~SECURITY_CODE~CHANGE_RATE_QUOTES,"
    "f124~01~SECURITY_CODE~QUOTE_TIME,f109~01~SECURITY_CODE~CHANGE_5D"
)
KEYS = (
    "activity",
    "announced",
    "updated",
    "sales",
    "profit",
    "cash",
    "eps",
    "margin",
    "roe",
    "income",
    "net",
    "quote",
    "close",
    "five",
    "unused",
    "day",
)


def roster(cache, now):
    path = cache / "cn_official_listings_daily.json"
    if path.is_symlink() or path.stat().st_size > 2_000_000:
        raise ValueError("上市名单待核")
    data = json.loads(path.read_bytes())
    names = data["listings"]
    d = day(data["date"])
    if not 0 <= (local(now).date() - d).days <= 15 or not 3500 < len(names) < 15000:
        raise ValueError("上市名单缺项或过期")
    for k, v in names.items():
        if symbol(k[2:]) != k or day(v) > d:
            raise ValueError("上市日期或证券代码待核")
    return data["date"], names


def report_roster(book, names, as_of):
    """Require a complete match, apart from provably ineligible first-day additions."""
    if book["roster_day"] != as_of or not book["rows"].keys() <= names.keys():
        raise ValueError("财报与上市名单不在同一批")
    if book["roster_n"] == len(names) and book["roster_sha"] == digest(names):
        return names
    # An exchange can add first-day listings to a prior close during the next session.
    # They have no five-session return. No deletions, recodes or backdated listings.
    if not 0 < book["roster_n"] < len(names):
        raise ValueError("名单范围有变动")
    old = {k: d for k, d in names.items() if d != as_of or k in book["rows"]}
    if len(old) != book["roster_n"] or digest(old) != book["roster_sha"]:
        raise ValueError("名单变动不只涉及收盘当日新上市的公司")
    return old


def periods(today: date):
    """Last completed quarter and most recent quarter past its common deadline."""
    result = []
    for y in (today.year - 1, today.year):
        for m, d, due in [
            (3, 31, date(y, 4, 30)),
            (6, 30, date(y, 8, 31)),
            (9, 30, date(y, 10, 31)),
            (12, 31, date(y + 1, 4, 30)),
        ]:
            end = date(y, m, d)
            if end < today:
                result.append((end, due))
    ready = max(end for end, due in result if due < today)
    return str(ready), [str(end) for end, due in result if end > ready]


def params(end, page):
    return dict(
        reportName="RPT_LICO_FN_CPD",
        columns=INFO,
        filter=f"(REPORTDATE='{end}')",
        pageNumber=page,
        pageSize=500,
        sortColumns="SECURITY_CODE",
        sortTypes="1",
        quoteColumns=QUOTES,
    )


def _opt(v):
    if v in (None, "", "-", "--"):
        return None
    return number(v, -1e17, 1e17)


def _project(row, end, now):
    announced = row["NOTICE_DATE"][:10]
    updated = (row.get("UPDATE_DATE") or announced)[:10]
    if day(row["REPORTDATE"][:10]) != day(end) or day(announced) <= day(end):
        raise ValueError("报告期间和公告日不符")
    if day(announced) > now.date() or day(updated) > now.date():
        return None
    qtime = row.get("QUOTE_TIME")
    quote = [None] * 5
    if qtime and str(qtime).isdigit():
        dt = datetime.fromtimestamp(int(qtime), SH)
        if dt <= now and dt.time() >= time(15) and dt.weekday() < 5:
            close = _opt(row.get("CLOSE_PRICE"))
            if close and close > 0:
                quote = [
                    str(dt.date()),
                    close,
                    _opt(row.get("CHANGE_5D")),
                    None,  # Retired field. Never read a provider return as 20 sessions.
                    _opt(row.get("CHANGE_RATE_QUOTES")),
                ]
                if any(v is not None and v <= -100 for v in quote[2:]):
                    quote = [None] * 5
    return [
        activity(row["PUBLISHNAME"]),
        announced,
        updated,
        *(
            _opt(row[x])
            for x in (
                "YSTZ",
                "SJLTZ",
                "MGJYXJJE",
                "BASIC_EPS",
                "XSMLL",
                "WEIGHTAVG_ROE",
                "TOTAL_OPERATE_INCOME",
                "PARENT_NETPROFIT",
            )
        ),
        *quote,
    ]


def collect_reports(get, cache, end, now, *, partial=False):
    today = local(now)
    as_of, names = roster(cache, now)
    pages = None
    count = None
    hashes = []
    records = {}
    seen = set()
    for n in range(1, 27):
        raw = get(params(end, n))
        packet = json.loads(raw)
        if packet.get("success") is not True:
            raise ValueError("报表尚未发布或查询失败")
        data = packet["result"]
        if n == 1:
            pages, count = int(data["pages"]), int(data["count"])
            if not 0 < pages <= 26 or not 500 * (pages - 1) < count <= 500 * pages:
                raise ValueError("报表分页待核")
        if (pages, count) != (int(data["pages"]), int(data["count"])):
            raise ValueError("核对期间新增公告，等待下次完整采集")
        hashes.append(hashlib.sha256(raw).hexdigest())
        for r in data["data"]:
            key = r["SECUCODE"]
            if not key or key in seen:
                raise ValueError("同份报表重复")
            seen.add(key)
            name = symbol(r["SECURITY_CODE"])
            if name not in names:
                continue
            if (
                not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", key)
                or key[:6] != name[2:]
                or key[-2:].lower() != name[:2]
            ):
                raise ValueError("股票交易所标识待核")
            if name in records:
                raise ValueError("重复公司")
            values = _project(r, end, today)
            if values:
                records[name] = values
        if n == pages:
            break
    if len(seen) != count or not records:
        raise ValueError("缺少部分报告页")
    grouped = Counter(row[0] for row in records.values())
    recognized = sum(n for k, n in grouped.items() if k in GROUP)
    complete = sum(1 for r in records.values() if r[0] in GROUP and None not in r[3:5])
    if not partial and (recognized < 0.85 * len(names) or complete < 0.80 * len(names)):
        raise ValueError("同一季报覆盖不足，不能更换整期")
    return dict(
        date=end,
        roster_day=as_of,
        roster_sha=digest(names),
        roster_n=len(names),
        rows=records,
        classified=recognized,
        paired=complete,
        fields=list(KEYS),
        hashes=hashes,
        raw_rows=count,
        url=FILINGS + end.replace("-", "") + "/yjbb.html",
        preliminary=partial,
    )


def retain_closes(cache, row, series, calendar, now):
    """Use only public closing data already seen in the full-market breadth collector."""
    from .china_release import save
    from .weekly_participation import _sha

    dates = [v["date"] for v in calendar if v["date"] < row["date"]][-20:] + [row["date"]]
    if len(dates) != 21 or sorted(set(dates)) != dates or day(row["date"]) > local(now).date():
        raise ValueError("无法把股价与同批交易日核对")
    if len(series) != row["sample_counts"]["universe_count"] or len(series) < 3500:
        raise ValueError("名单与股价覆盖不符")
    closes = {}
    anchors = [dates[i] for i in (0, -6, -2, -1)]
    for key, values in series.items():
        if symbol(key[2:]) != key:
            continue
        quotes = {d: number(float(p), 0.000001, 1e8) for d, p in values if d in anchors}
        if quotes.get(dates[-1]) is not None:
            closes[key] = [quotes.get(d) for d in anchors]
    if len(closes) < 0.85 * len(series):
        raise ValueError("收盘行情不足")
    save(
        cache,
        "closes",
        dict(date=row["date"], anchors=anchors, observation=_sha(row), rows=closes),
        now,
    )
