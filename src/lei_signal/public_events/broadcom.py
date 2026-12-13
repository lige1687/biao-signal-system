"""Read Broadcom's own quarterly statements from its press distribution account."""
from __future__ import annotations

import hashlib
import re
import subprocess
from datetime import datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup


INDEX = "https://www.prnewswire.com/news/broadcom-inc./?page=1"
QUARTERS = ("first", "second", "third", "fourth")
PATH = re.compile(r"/news-releases/broadcom-inc-announces-(first|second|third|fourth)-quarter-(?:and-)?"
                  r"fiscal-year-(\d{4})-financial-results(?:-[a-z0-9]+)*-\d+\.html")


def read_report(period, url, now, fetcher):
    year, quarter = period
    raw = fetcher(url)
    page = BeautifulSoup(raw, "html.parser")
    author = page.select_one('meta[name="author"]')
    canonical = page.select_one('meta[property="og:url"]')
    stamp = page.select_one('meta[name="date"]')
    if not (author and author.get("content") == "Broadcom Inc." and canonical
            and canonical.get("content") == url and stamp and page.h1):
        raise ValueError("原稿署名、发布日期或地址无法核对")
    title = " ".join(page.h1.stripped_strings)
    expected = rf"Broadcom Inc\. Announces {QUARTERS[quarter - 1]} Quarter (?:and )?Fiscal Year {year} Financial Results\b"
    published = datetime.fromisoformat(stamp.get("content", ""))
    if not re.match(expected, title, re.I) or published.utcoffset() is None or published > now:
        raise ValueError("公告尚未发布或财季不符")
    # Only a statement about the reported quarter can supply an actual. A change
    # in wording still leaves the dated original available for reading.
    actual = re.compile(
        rf'(?:^|[.!?]\s+)[\s"“]*(?:Q{quarter}\s+|In\s+Q{quarter},\s+)'
        r'(?:AI semiconductor revenue|semiconductor revenue from AI)\s+'
        r'(?P<verb>of|was|totaled|reached)\s+\$\s*(?P<amount>\d+(?:\.\d+)?)\s+billion\b',
        re.I,
    )
    # "of $X billion" alone can introduce a forecast. In that construction
    # require the issuer to describe a change that already took place.
    change = re.compile(r"^(?:grew|increased|rose|declined|decreased|fell|dropped)\b", re.I)
    values = set()
    for paragraph in page.select("p"):
        text = " ".join(paragraph.stripped_strings)
        for match in actual.finditer(text):
            rest = text[match.end():].lstrip()
            if match["verb"].lower() == "of":
                if not change.match(rest):
                    continue
            elif rest and rest[0] not in '.,;"”' and not change.match(rest):
                continue
            value = float(match["amount"])
            if 0 < value < float("inf"):
                values.add(value)
    facts = {"period": f"FY{year} Q{quarter}", "original_sha256": hashlib.sha256(raw).hexdigest(), "measures": []}
    if len(values) == 1:
        facts["measures"] = [{"name": "AI 半导体收入", "value": values.pop(), "unit": "十亿美元",
                              "basis": "公司披露的本财季实际收入"}]
    else:
        facts["note"] = "已取得本季业绩公告，AI 半导体实际收入需核对原文。"
    return {"title": title, "url": url, "date": published.astimezone(ZoneInfo("America/New_York")).date().isoformat(),
            "published_at": published.isoformat(), "facts": facts}


def read_results(now, fetcher):
    raw = fetcher(INDEX)
    reports = {}
    for a in BeautifulSoup(raw, "html.parser").select("a[href]"):
        url = urljoin(INDEX, a["href"])
        parts = urlsplit(url)
        match = PATH.fullmatch(parts.path)
        if parts.scheme != "https" or parts.netloc != "www.prnewswire.com" or parts.query or parts.fragment or not match:
            continue
        period = int(match[2]), QUARTERS.index(match[1]) + 1
        if reports.setdefault(period, url) != url:
            raise ValueError("同一财季有多份公告，需核对版本")
    if not reports:
        raise ValueError("公司发布账号缺少季度业绩公告")
    year, quarter = max(reports)
    latest = read_report((year, quarter), reports[(year, quarter)], now, fetcher)
    previous = (year, quarter - 1) if quarter > 1 else (year - 1, 4)
    facts = latest["facts"]
    if previous in reports and facts["measures"]:
        try:
            prior = read_report(previous, reports[previous], now, fetcher)
        except (ValueError, OSError, subprocess.SubprocessError):
            prior = None
        if prior and prior["date"] < latest["date"] and prior["facts"]["measures"]:
            facts["measures"][0]["previous"] = prior["facts"]["measures"][0]["value"]
            facts.update(previous_period=prior["facts"]["period"], comparison_url=prior["url"])
    return {latest["url"]: latest}, {latest["url"]}, {
        "listed": len(reports), "matched": 1, "invalid": int("comparison_url" not in facts),
        "oldest_listed": latest["date"], "latest_listed": latest["date"], "latest_release": latest,
        "feed_sha256": hashlib.sha256(raw).hexdigest(),
    }
