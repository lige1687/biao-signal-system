"""Production evidence from foundry reports, plant announcements and Epoch AI's project updates."""
from __future__ import annotations

import calendar
import hashlib
import re
import subprocess
from datetime import date, datetime
from io import BytesIO
from urllib.parse import quote, urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PyPdfError

SMIC_INDEX = "https://www.smics.com/en/site/company_financialSummary"
EPOCH_INDEX = "https://epoch.ai/data/ai-data-centers/updates"
TI_INDEX = "https://www.ti.com/en-us/about-ti/worldwide-manufacturing"
QUARTERS = ("First", "Second", "Third", "Fourth")


def _smic_links(raw):
    reports = {}
    for a in BeautifulSoup(raw, "html.parser").select("table a[href]"):
        if a.get_text(" ", strip=True) != "Earnings Release":
            continue
        row = a.find_parent("tr")
        label_row = row.find_previous_sibling("tr") if row else None
        label = label_row.select_one("td.td_title") if label_row else None
        period = re.fullmatch(r"(\d{4}) (First|Second|Third|Fourth) Quarter", label.get_text(" ", strip=True)) if label else None
        if not period:
            raise ValueError("季报链接没有对应的财季")
        link = urlsplit(urljoin(SMIC_INDEX, a["href"].strip()))
        if (link.scheme != "https" or link.netloc not in {"smic.cdn.shwebspace.com", "www.smics.com"}
                or not link.path.startswith("/uploads/") or not link.path.lower().endswith(".pdf") or link.query):
            raise ValueError("季报文件与公司发布栏目不符")
        url = link._replace(path=quote(link.path, safe="/%"), fragment="").geturl()
        key = int(period[1]), QUARTERS.index(period[2]) + 1
        if reports.setdefault(key, url) != url:
            raise ValueError("同一财季公告有多个版本")
    if not reports:
        raise ValueError("公司栏目没有可核实的季度业绩")
    return reports


def smic_measures(front, operating, period, now):
    year, quarter = period
    month = 3 * quarter
    end = date(year, month, calendar.monthrange(year, month)[1])
    cover = " ".join(front.split())
    dated = re.search(r"Shanghai,\s*China\s*[–—-]\s*([A-Z][a-z]+\s+\d{1,2},\s*\d{4})", cover, re.I)
    heading = (r"SMIC REPORTS UNAUDITED RESULTS FOR THE THREE MONTHS"
               r"(?: AND (?:THE )?(?:TWELVE MONTHS|YEAR))? ENDED " + re.escape(end.strftime("%B %d, %Y")))
    if ("SEMICONDUCTOR MANUFACTURING INTERNATIONAL CORPORATION" not in cover.upper()
            or not re.search(heading, cover, re.I) or not dated):
        raise ValueError("报告未核实公司、财季或发布日期")
    released = datetime.strptime(dated[1], "%B %d, %Y").date()
    if not end < released <= now.astimezone(ZoneInfo("Asia/Shanghai")).date():
        raise ValueError("季报日期不在观察范围")
    current = f"{quarter}Q{year % 100:02d}"
    previous = f"{quarter - 1}Q{year % 100:02d}" if quarter > 1 else f"4Q{(year - 1) % 100:02d}"
    text = " ".join(operating.split())
    count = r"(\d[\d,]*)"
    unit = r"standard\s+logic\s+8-inch\s+equivalent\s+wafers?"
    measures = []
    capacity = re.search(r"Monthly capacity (?:increased|decreased) to " + count + " " + unit
                         + " in " + current + " from " + count + " " + unit + " in " + previous, text, re.I)
    if capacity:
        measures.append({"name": "月产能", "unit": "片八英寸等值晶圆/月", "basis": "公司季报披露月产能",
                         "value": int(capacity[1].replace(",", "")), "previous": int(capacity[2].replace(",", ""))})
    header = re.search(rf"\b{current}\s+{previous}\s+QoQ\s+{quarter}Q{(year - 1) % 100:02d}\s+YoY\b", text, re.I)
    if header and re.search(r"Based on " + unit, text, re.I):
        table = text[header.end():]
        shipments = re.search(r"Wafer shipments\s*\(1\)\s+" + count + r"\s+" + count, table, re.I)
        utilization = re.search(r"Utilization rate\s*\(2\)\s+(\d+(?:\.\d+)?)%\s+(\d+(?:\.\d+)?)%", table, re.I)
        if shipments:
            measures.append({"name": "当季晶圆出货", "unit": "片八英寸等值晶圆", "basis": "公司当季出货",
                             "value": int(shipments[1].replace(",", "")), "previous": int(shipments[2].replace(",", ""))})
        if utilization:
            measures.append({"name": "产能利用率", "unit": "%", "basis": "公司披露的当季产能利用率",
                             "value": float(utilization[1]), "previous": float(utilization[2])})
    return released, measures


def read_smic(now, fetcher):
    raw = fetcher(SMIC_INDEX)
    reports = _smic_links(raw)
    year, quarter = max(reports)
    url = reports[(year, quarter)]
    pdf = fetcher(url)
    try:
        pages = PdfReader(BytesIO(pdf)).pages
        texts = [p.extract_text(extraction_mode="layout") for p in pages[:10]]
    except (PyPdfError, EOFError, IndexError, KeyError, TypeError, RecursionError) as error:
        raise ValueError("公司业绩原件未能读取") from error
    released, measures = smic_measures(" ".join(texts[:2]), " ".join(texts), (year, quarter), now)
    prior = (year, quarter - 1) if quarter > 1 else (year - 1, 4)
    facts = {"period": f"{year} Q{quarter}", "previous_period": f"{prior[0]} Q{prior[1]}",
             "comparison_url": url, "original_sha256": hashlib.sha256(pdf).hexdigest(), "measures": measures,
             "scope": "公司整体按八英寸等值换算。前值取本次发布同一口径，不能据此认定某一座厂已投产。"}
    if prior in reports:
        facts["previous_report_url"] = reports[prior]
    item = {"title": f"中芯国际 {year} 年第 {quarter} 季度产能与出货", "date": str(released), "url": url, "facts": facts}
    return {url: item}, {url}, {"listed": len(reports), "matched": 1, "invalid": int(len(measures) != 3),
                                "oldest_listed": str(released), "latest_listed": str(released), "latest_release": item,
                                "feed_sha256": hashlib.sha256(raw).hexdigest()}


def read_epoch(now, fetcher):
    raw = fetcher(EPOCH_INDEX)
    entries = BeautifulSoup(raw, "html.parser").select("#updates-log article.update-entry")
    seen, updates, revised, dates = set(), {}, {}, []
    invalid = 0
    for entry in entries:
        stamp = entry.select_one(".eyebrow")
        if not stamp:
            raise ValueError("项目更新缺少版本日期")
        month, rest = stamp.get_text(strip=True).split(" ", 1)
        day = datetime.strptime(month[:3] + " " + rest, "%b %d, %Y").date()
        if day > now.astimezone(ZoneInfo("UTC")).date():
            continue
        dates.append(day.isoformat())
        for section in entry.select(".update-section"):
            badge, rows = section.select_one(".badge-text"), section.find("ul")
            if not badge or not rows:
                invalid += 1
                continue
            kind = badge.get_text(strip=True)
            for li in rows.find_all("li", recursive=False):
                a = li.find("a", href=True)
                if not a or not re.fullmatch(r"/data/ai-data-centers/directory/[a-z0-9-]+", a["href"]):
                    invalid += 1
                    continue
                url = urljoin(EPOCH_INDEX, a["href"])
                seen.add(url)
                name = a.get_text(" ", strip=True)
                observation = li.get_text(" ", strip=True).removeprefix(name).lstrip(" :")
                # Corrections to the current estimate supersede an older progress note.
                physical = re.search(r"(?:^|\.\s+)(?:Compute|Power) (?:increased|decreased) from ", observation)
                if kind == "Revisions" and (physical or re.search(r"operational status|status changed", observation, re.I)):
                    revised[url] = max(day.isoformat(), revised.get(url, ""))
                if kind != "Buildout progress":
                    continue
                if re.match(r"became (?:newly )?operational\b", observation, re.I):
                    stage = "研究方判断开始运行"
                elif physical:
                    stage = "研究方更新运行规模估计"
                else:
                    continue
                if url not in updates or day.isoformat() > updates[url]["date"]:
                    updates[url] = {"title": f"{name} · {stage}", "date": day.isoformat(), "url": url,
                                    "facts": {"stage": stage, "update_url": EPOCH_INDEX,
                                              "date_basis": "研究方更新记录日期，实际投运日需核运营商公告。"}}
    if not dates or not seen:
        raise ValueError("公开日志没有可核对的日期和项目")
    updates = {u: row for u, row in updates.items() if row["date"] > revised.get(u, "")}
    stats = {"listed": len(seen), "matched": len(updates), "invalid": invalid, "oldest_listed": min(dates),
             "latest_listed": max(dates), "feed_sha256": hashlib.sha256(raw).hexdigest()}
    if updates:
        stats["latest_release"] = max(updates.values(), key=lambda item: (item["date"], item["url"]))
    return updates, seen, stats


def _ti_fab(raw, site, today):
    page = BeautifulSoup(raw, "html.parser")
    cards = page.select("ti-card")
    items, listed, dates = {}, set(), []
    for card in cards:
        a, stamp = card.select_one("h3 a[href]"), card.select_one(".text-label")
        if not a or not stamp:
            continue
        url = urlsplit(urljoin(site, a["href"]))
        if (url.scheme != "https" or url.netloc != "www.ti.com" or url.query or url.fragment
                or not url.path.startswith(("/en-us/about-ti/newsroom/", "/en-us/about-ti/behind-chip/"))):
            continue
        match = re.search(r"\b(\d{1,2} [a-z]{3} \d{4})\b", stamp.get_text(" ", strip=True), re.I)
        if not match:
            continue
        day = datetime.strptime(match[1], "%d %b %Y").date()
        if day > today:
            continue
        listed.add(url.geturl())
        dates.append(str(day))
        title = " ".join(a.stripped_strings)
        if (not re.search(r"\b(?:(?:begins|starts|began|started|has begun) (?:volume |mass )?production"
                          r"|is in production|production (?:begins|began|has begun|has started))\b", title, re.I)
                or re.search(r"\b(?:plans?|expects?|expected|scheduled|aims?|will|pilot|sample|trial|qualification|when|before)\b", title, re.I)):
            continue
        items[url.geturl()] = {"title": title, "url": url.geturl(), "date": str(day),
                               "facts": {"stage": "公司宣布开始生产", "site_url": site,
                                         "scope": "开始生产的日期不代表已经满产或达到指定销量。"}}
    if not dates:
        raise ValueError("项目页缺少带日期的公司文章")
    # Timelines often give only a year. Their captions remain context, never a newly dated event.
    milestones = []
    for heading in page.select(".trackingHorizontalScrollingStoryContent h4"):
        text = heading.get_text(" ", strip=True)
        year = re.search(r"\b(20\d{2})\b", heading.parent.get_text(" ", strip=True))
        if text and year and int(year[1]) <= today.year:
            milestones.append({"year": int(year[1]), "description": text[:180]})
    return items, listed, dates, milestones[-1:]


def read_ti(now, fetcher):
    index = fetcher(TI_INDEX)
    digest = hashlib.sha256(index)
    links = {urljoin(TI_INDEX, a["href"]).rstrip("/") for a in BeautifulSoup(index, "html.parser").select("a[href]")}
    today = now.astimezone(ZoneInfo("America/Chicago")).date()
    items, listed, dates, sites = {}, set(), [], {}
    for fab in ("sherman", "lehi"):
        site = TI_INDEX + "/" + fab
        try:
            if site not in links:
                raise ValueError("基地入口未在制造目录找到")
            raw = fetcher(site)
            found, site_links, days, milestones = _ti_fab(raw, site, today)
        except (OSError, subprocess.SubprocessError, ValueError):
            sites[fab] = {"status": "unavailable", "url": site}
            continue
        digest.update(raw)
        items.update(found)
        listed.update(site_links)
        dates.extend(days)
        sites[fab] = {"status": "complete", "url": site, "latest_dated_article": max(days),
                      "timeline": milestones}
    if not dates:
        raise ValueError("两处官方基地均无法核实")
    stats = {"listed": len(dates), "matched": len(items), "invalid": sum(s["status"] != "complete" for s in sites.values()),
             "oldest_listed": min(dates), "latest_listed": max(dates), "sites": sites, "feed_sha256": digest.hexdigest()}
    if items:
        stats["latest_release"] = max(items.values(), key=lambda item: (item["date"], item["url"]))
    return items, listed, stats
