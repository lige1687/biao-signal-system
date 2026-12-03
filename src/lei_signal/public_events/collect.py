"""Collect public official releases. Run with --offline to replay today's saved pages."""
import argparse
import calendar
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from . import data_root
SITES = {
    "fed": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    "nbs": "https://www.stats.gov.cn/sj/zxfb/",
    "nv": "https://nvidianews.nvidia.com/releases.xml",
    "nv_sec": "https://data.sec.gov/submissions/CIK0001045810.json",
    "bls_cpi": "https://www.bls.gov/feed/cpi.rss",
    "marvell": "https://investor.marvell.com/news-events/press-releases/rss",
    "bls_jobs": "https://www.bls.gov/feed/empsit.rss",
}
TZ = ZoneInfo("Asia/Shanghai")
US = ZoneInfo("America/New_York")


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def encode(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def dump(path, data):
    save(path, encode(data))


def immutable_save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError("批次存档内容冲突，保留原件")



def event(source, day, title, url, host=None):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != (host or urlsplit(SITES[source]).netloc)
            or parsed.query or parsed.fragment or len(title) > 220):
        raise ValueError("unexpected link or title")
    return dict(source=source, date=day.isoformat(), title=title, url=url)


def fed(data, now):
    soup = BeautifulSoup(data.decode(), "html.parser")
    today = now.astimezone(US).date()
    results, meetings, years = [], [], set()
    for panel in soup.select("div.panel"):
        heading = panel.select_one(".panel-heading")
        year_match = re.search(r"(\d{4}) FOMC Meetings", heading.get_text() if heading else "")
        if not year_match:
            continue
        year = int(year_match[1])
        if year not in (today.year - 1, today.year, today.year + 1):
            continue
        for row in panel.select(".fomc-meeting"):
            month_text = row.select_one(".fomc-meeting__month").get_text(strip=True)
            day_text = row.select_one(".fomc-meeting__date").get_text(strip=True)
            months = re.findall("|".join(calendar.month_name[1:]), month_text)
            days = re.findall(r"\d+", day_text)
            if not months or not days:
                raise ValueError("calendar row changed")
            end = date(year, list(calendar.month_name).index(months[-1]), int(days[-1]))
            years.add(year)
            if end >= today:
                meetings.append(end)
            for anchor in row.select("a[href]"):
                match = re.fullmatch(r"/newsevents/pressreleases/monetary(\d{8})[a-z]\.htm", anchor["href"])
                if (match and anchor.get_text(strip=True) == "HTML"
                        and "Statement:" in anchor.parent.get_text()):
                    day = datetime.strptime(match[1], "%Y%m%d").date()
                    if day <= today:
                        results.append(event("fed", day, "美联储议息会议正式声明", urljoin(SITES["fed"], anchor["href"])))
    if today.year not in years or not results:
        raise ValueError("unrecognized calendar")
    upcoming = min(meetings).isoformat() if meetings else None
    return results, None, upcoming


def nbs(data, now):
    soup = BeautifulSoup(data.decode(), "html.parser")
    dates, results = [], []
    subjects = r"中国采购经理指数|规模以上工业企业利润|居民消费价格|工业生产者出厂价格|国内生产总值|国民经济运行|规模以上工业增加值|社会消费品零售总额|全国固定资产投资"
    for anchor in soup.select("li a.pc_1600[title][href]"):
        url = urljoin(SITES["nbs"], anchor["href"])
        if not re.fullmatch(r"/sj/zxfb/\d{6}/t\d{8}_\d+\.html", urlsplit(url).path):
            continue
        day = date.fromisoformat(anchor.parent.select_one("span").get_text(strip=True))
        if day > now.date():
            continue
        dates.append(day)
        title = anchor["title"].strip()
        if re.match(r"^(?:\d{4}年|\d{1,2}月份)", title) and re.search(subjects, title) and not re.search("解读|解答|记者|讲话|访谈", title):
            results.append(event("nbs", day, title, url))
    if not dates:
        raise ValueError("unrecognized release list")
    return results, (min(dates), max(dates)), None


def nv(data, now):
    dates, results = [], []
    for item in ElementTree.fromstring(data).findall("./channel/item"):
        stamp = parsedate_to_datetime(item.findtext("pubDate"))
        if stamp > now:
            continue
        day = stamp.astimezone(US).date()
        dates.append(day)
        title = (item.findtext("title") or "").strip()
        quarter = r"(?:First|Second|Third|Fourth)[ -]Quarter"
        patterns = (rf"NVIDIA (?:Announces|Reports) Financial Results for {quarter}(?: and)? Fiscal(?: Year)? \d{{4}}",
                    rf"NVIDIA (?:Announces|Reports) {quarter} (?:and Fiscal \d{{4}} )?Financial Results(?: for Fiscal \d{{4}})?")
        if any(re.fullmatch(pattern, title, re.I) for pattern in patterns):
            results.append(event("nv", day, title, item.findtext("link")))
    if not dates:
        raise ValueError("unrecognized release feed")
    return results, (min(dates), max(dates)), None


def marvell(data, now):
    releases, dates = [], []
    for item in ElementTree.fromstring(data).findall("./channel/item"):
        stamp = parsedate_to_datetime(item.findtext("pubDate"))
        if stamp > now:
            continue
        day = stamp.astimezone(US).date()
        dates.append(day)
        title = (item.findtext("title") or "").strip()
        if re.search(r"\bReports\b.*\bFinancial Results\b", title, re.I):
            url = item.findtext("link") or ""
            if urlsplit(url).path.startswith("/news-events/press-releases/detail/"):
                releases.append(event("marvell", day, title, url))
    if not dates:
        raise ValueError("release feed empty")
    return releases, (min(dates), max(dates)), None


def nv_sec(data, now):
    company = json.loads(data)
    if int(company["cik"]) != 1045810:
        raise ValueError("unexpected issuer")
    recent = company["filings"]["recent"]
    dates, items = [], []
    form_titles = {"10-Q": "英伟达向美国证券监管机构提交季度报告",
                   "10-K": "英伟达向美国证券监管机构提交年度报告",
                   "8-K": "英伟达向美国证券监管机构披露经营业绩与财务状况"}
    for i, form in enumerate(recent["form"]):
        day = date.fromisoformat(recent["filingDate"][i])
        accepted = datetime.fromisoformat(recent["acceptanceDateTime"][i].replace("Z", "+00:00"))
        if accepted > now or day > now.astimezone(US).date():
            continue
        dates.append(day)
        if form not in form_titles or (form == "8-K" and "2.02" not in recent["items"][i].split(",")):
            continue
        accession = recent["accessionNumber"][i].replace("-", "")
        doc = recent["primaryDocument"][i]
        if not re.fullmatch(r"\d{18}", accession) or not re.fullmatch(r"[A-Za-z0-9._-]+\.htm", doc):
            continue
        url = f"https://www.sec.gov/Archives/edgar/data/1045810/{accession}/{doc}"
        items.append(event("nv_sec", day, form_titles[form], url, "www.sec.gov"))
    if not dates:
        raise ValueError("empty filing list")
    return items, (min(dates), max(dates)), None


def bls(key, data, now):
    series = "cpi" if key == "bls_cpi" else "empsit"
    events, dates = [], []
    for item in ElementTree.fromstring(data).findall("./channel/item"):
        stamp = parsedate_to_datetime(item.findtext("pubDate"))
        if stamp > now:
            continue
        url = item.findtext("link") or ""
        path = urlsplit(url).path
        if not re.fullmatch(rf"/news.release/(?:archives/{series}_\d{{8}}\.htm|{series}\.(?:nr0|nr0a)\.htm)", path):
            continue
        day = stamp.astimezone(US).date()
        if "/archives/" not in path:
            # The current-release URL changes in place. Retain only dated original links.
            continue
        dates.append(day)
        events.append(event(key, day, item.findtext("title").strip(), url))
    if not dates:
        raise ValueError("no verifiable dated release links")
    return events, (min(dates), max(dates)), None


def public_store(root, now, offline):
    directory = root / "evidence" / now.date().isoformat()
    snapshot = directory / "system-public.json"
    if offline:
        return json.loads(snapshot.read_text())
    rules = {
        "cn-nbs": ("nbs", "www.stats.gov.cn", r"/sj/zxfb/\d{6}/t\d{8}_\d+\.html", r"^(?:\d{4}年|\d{1,2}月份).*(?:采购经理指数|工业企业利润|居民消费价格|工业生产者出厂价格|国内生产总值|国民经济运行|工业增加值|社会消费品零售总额|固定资产投资)"),
        "us-fed-g17": ("美国工业产出", "www.federalreserve.gov", r"/releases/g17/\d{8}(?:/default\.htm|/)?", r"^G\.17 Data for .+ are now available$"),
        "tsmc-business": ("台积电经营数据", "pr.tsmc.com", r"/english/news/\d+", r"^TSMC (?:Reports .*(?:Quarter EPS of|Revenue)|.* Revenue Report)"),
        "nvidia-ai-hardware": ("nv", "nvidianews.nvidia.com", r"/news/[a-z0-9-]+", r"^NVIDIA (?:Announces|Reports) Financial Results for (?:First|Second|Third|Fourth) Quarter"),
        "us-bls-cpi": ("bls_cpi", "www.bls.gov", r"/news.release/archives/cpi_\d{8}\.htm", r"Consumer Price Index"),
    }
    database = root.parent / "lab-opportunity-news.sqlite3"
    # mode=ro allows reading the current committed view. Query only public columns.
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2) as conn:
        conn.execute("PRAGMA query_only = ON")
        end = now.date().isoformat()
        start = (now.date() - timedelta(days=6)).isoformat()
        placeholders = ", ".join("?" for _ in rules)
        latest = conn.execute(f"""
          SELECT MAX(published_at) FROM opportunity_news_events
          WHERE published_at <= ? AND source_id IN ({placeholders})
        """, (end, *rules)).fetchone()[0]
        rows = conn.execute(f"""
          SELECT source_id, published_at, json_extract(payload, '$.title'), json_extract(payload, '$.source_ref')
          FROM opportunity_news_events WHERE published_at BETWEEN ? AND ? AND source_id IN ({placeholders})
        """, (start, end, *rules)).fetchall()
    approved = {}
    for source, published, title, url in rows:
        if source not in rules or not title or not url:
            continue
        key, host, path_rule, title_rule = rules[source]
        parts = urlsplit(url)
        if (parts.netloc != host or not re.fullmatch(path_rule, parts.path)
                or not re.search(title_rule, title, re.I) or re.search(r"解读|答记者|讲话|访谈", title)):
            continue
        if key == "美国工业产出":
            url = url.rstrip("/").removesuffix("/default.htm") + "/default.htm"
        try:
            approved[url] = event(key, date.fromisoformat(published), title, url, host)
        except ValueError:
            continue
    result = dict(latest_public_original=latest, source_count_in_window=len(rows),
                  approved_count=len(approved), checked_at=datetime.now(TZ).isoformat(timespec="seconds"),
                  status="已读取专用公开库" if approved else "已读取公开库，本周未收录符合条件的原件",
                  events=list(approved.values()))
    dump(snapshot, result)
    return result


def fetch(key):
    cmd = ["curl", "-q", "--fail", "--silent", "--show-error", "--connect-timeout", "5",
           "--max-time", "12", "--max-filesize", "2000000", SITES[key]]
    return subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=14).stdout


def coverage_report(bundle):
    sources = {}

    def add(name, status, reason):
        sources[name] = {"status": status, "reason": reason}

    for name, health in bundle["source_health"].items():
        message = health["status"]
        if "checked_at" not in health:
            add(name, "unavailable", message)
        elif health.get("coverage_warning") or "无法核实" in message:
            add(name, "partial", health.get("coverage_warning") or message)
        else:
            add(name, "complete", message)

    for key, source in bundle.get("publisher_news", {}).get("sources", {}).items():
        add("publisher/" + key, source["status"], source["note"])

    for event_item in bundle.get("events", []):
        reading = event_item.get("fundamental_reading", {})
        if reading.get("status") == "原表分项未核实":
            add(event_item["url"], "partial", reading["note"])

    local = bundle["system_public_archive"]
    add("system_public_archive", "complete" if "approved_count" in local else "unavailable", local["status"])
    refresh = bundle["public_source_refresh"]
    refresh_status = refresh.get("status")
    try:
        checked = datetime.fromisoformat(refresh.get("checked_at") or "")
        same_day = checked.utcoffset() is not None and checked.astimezone(TZ).date().isoformat() == bundle["as_of"]
    except ValueError:
        same_day = False
    good = (refresh_status in {"fresh", "cached"} and refresh.get("coverage_status") == "complete"
            and refresh.get("as_of") == bundle["as_of"] and same_day)
    messages = {"partial": "系统公开来源有缺口", "busy": "系统公开来源正在由其他任务更新",
                "cooldown": "部分来源正等待下次重试", "cached": "系统缓存缺少当日完整核验",
                "fresh": "系统来源缺少当日完整核验"}
    checked_sources = refresh.get("checked_sources") or 0
    failed_sources = refresh.get("failed_sources") or 0
    has_verified_source = same_day and checked_sources > failed_sources
    add("public_source_refresh", "complete" if good else "partial" if has_verified_source else "unavailable",
        "系统来源均已核查" if good else refresh.get("reason") or messages.get(refresh_status, "系统公开来源未取到"))
    for failure in refresh.get("failures") or []:
        add("system/" + failure["source_id"], "unavailable", "本次未核实，原因见公开来源更新记录")

    chip = bundle["semiconductors"]
    industry = chip.get("industry", {})
    add("industry", "complete" if industry.get("status") == "ok" else "unavailable",
        industry.get("reason") or ("已核对行业月报" if industry.get("status") == "ok" else "本次未取得行业月报"))
    capex = chip.get("buyer_capex", {})
    add("buyer_capex", "complete" if capex.get("status") == "已核对申报" else "unavailable",
        capex.get("status") or "缺少本次微软申报")
    for item in chip.get("supplier_results", []):
        if "note" in item:
            add("marvell_results", "partial", item["note"])
    pricing = bundle["fed_pricing"]["status"]
    add("fed_pricing", "complete" if pricing.startswith("今日已存报价") else "unavailable", pricing)
    gaps = {key: info["reason"] for key, info in sources.items() if info["status"] != "complete"}
    # An empty, readable database alone gives no evidence of current source coverage.
    verified = bool(local.get("approved_count")) or any(
        info["status"] != "unavailable" for key, info in sources.items() if key != "system_public_archive"
    )
    status = ("partial" if verified else "unavailable") if gaps else "complete"
    return {"status": status, "sources": sources, "gaps": gaps}


def attach_handoff(bundle, generated):
    coverage = coverage_report(bundle)
    stamp = generated.isoformat(timespec="microseconds")
    metadata = dict(generated_at=stamp, coverage=coverage)
    if bundle.get("weekly_editor", {}).get("company_impact"):
        metadata["editorial_scope"] = bundle["weekly_editor"]["selection"] + " 企业原件逐条标明用途，核清行业影响再入选。"
    digest = hashlib.sha256(encode(dict(bundle=bundle, **metadata))).hexdigest()
    bundle["handoff"] = dict(schema_version=1, snapshot_id=digest, **metadata)


def collect(root, offline=False):
    now = datetime.now(TZ)
    today = now.date()
    start = today - timedelta(days=6)
    if offline:
        published = root / "public" / "weekly.json"
        if published.is_file():
            bundle = json.loads(published.read_text())
            if bundle.get("as_of") == str(today):
                if not bundle.get("handoff"):
                    # A later failed check may have left an earlier raw page on disk.
                    # Keep the legacy publisher's actual last observation in that case.
                    bundle["public_source_refresh"] = {
                        "status": "offline", "reason": "旧周包未记录系统公开来源的刷新情况"}
                    attach_handoff(bundle, datetime.now(TZ))
                return bundle
        refresh = {"status": "offline", "reason": "离线回放，未刷新系统公开来源"}
    else:
        from .upstream import refresh_public_sources
        try:
            refresh = refresh_public_sources(root, now)
        except Exception:
            refresh = {"status": "failed", "reason": "系统公开来源本次更新失败"}
    archive = root / "history" / "events.json"
    records = {e["url"]: e for e in json.loads(archive.read_text())} if archive.exists() else {}
    health, calendar_notes = {}, []
    for key, parser in (("fed", fed), ("nbs", nbs), ("nv", nv), ("nv_sec", nv_sec), ("marvell", marvell),
                        ("bls_cpi", lambda data, ts: bls("bls_cpi", data, ts)),
                        ("bls_jobs", lambda data, ts: bls("bls_jobs", data, ts))):
        directory = root / "evidence" / today.isoformat()
        index = directory / (key + ".json")
        try:
            if offline:
                meta = json.loads(index.read_text())
                data = (directory / meta["snapshot"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != meta["sha256"]:
                    raise ValueError("snapshot checksum")
            else:
                data = fetch(key)
            observed = datetime.fromisoformat(meta["observed"]) if offline else now
            items, dates, upcoming = parser(data, observed)
            if not offline:
                digest = hashlib.sha256(data).hexdigest()
                filename = key + "-" + digest[:16] + ".raw"
                if not (directory / filename).exists():
                    save(directory / filename, data)
                meta = dict(observed=now.isoformat(timespec="seconds"), snapshot=filename, sha256=digest)
                dump(index, meta)
            records.update({e["url"]: e for e in items})
            count = sum(start.isoformat() <= e["date"] <= today.isoformat() for e in items)
            status = "匹配到当周披露" if count else "所查范围无匹配披露"
            row = dict(status=status, checked_at=meta["observed"], source_url=SITES[key])
            row["evidence"] = dict(snapshot=meta["snapshot"], sha256=meta["sha256"])
            if dates:
                row.update(oldest_listed=str(dates[0]), newest_listed=str(dates[1]))
                if dates[0] > start:
                    row["coverage_warning"] = "列表未覆盖完整七天，较早披露可能遗漏"
                if dates[1] < start:
                    row["status"] = "列表最新日期早于本周，无法核实本周披露"
            if key == "nv_sec" and items:
                row["latest_company_result_filing"] = max(e["date"] for e in items)
            if upcoming:
                calendar_notes.append(dict(date=upcoming, title="美联储预定会议结束日（美国当地日期）", url=SITES[key]))
        except (OSError, ValueError, subprocess.SubprocessError, ElementTree.ParseError, AttributeError, TypeError, KeyError, IndexError):
            row = dict(status="来源缺失或页面格式异常，本次无法核实", source_url=SITES[key])
        health[key] = row
    try:
        local = public_store(root, now, offline)
        for item in local.pop("events"):
            records.setdefault(item["url"], item)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        local = dict(status="系统专用公开库缺失或无法读取")
    ordered = sorted(records.values(), key=lambda e: (e["date"], e["url"]), reverse=True)
    bundle = dict(as_of=str(today), window_start=str(start), window_end=str(today),
                  date_basis="取上海今日和前六个日期，按发布者当地日期筛选。标题与链接来自原始发布页，调查数据按发布者口径引用，因果解释需另核。",
                  events=[e for e in ordered if str(start) <= e["date"] <= str(today)],
                  source_health=health, system_public_archive=local, upcoming_calendar=calendar_notes)
    try:
        from .chip_week import industry_details
        bundle["semiconductors"] = industry_details(root, now, bundle["events"], offline, save, dump)
    except (ImportError, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        bundle["semiconductors"] = {"status": "半导体对照资料本次无法读取"}
    try:
        from .fed_pricing import observe
        bundle["fed_pricing"] = observe(now, offline=offline)
    except Exception:
        bundle["fed_pricing"] = {"status": "市场定价本次未取到"}
    from .manufacturing_orders import attach_survey
    from .publisher_news import collect_publisher_news, fetch_feed, include_publisher_reports
    from .publisher_review import read_review
    from .weekly_readings import attach_editorial_review, with_company_readings
    bundle["publisher_news"] = collect_publisher_news(root, now, offline=offline)
    bundle["events"] = include_publisher_reports(bundle["events"], bundle["publisher_news"])
    bundle["events"] = with_company_readings(bundle["events"], bundle["semiconductors"], str(start), str(today))
    attach_survey(bundle["events"], root, now, offline, fetch_feed, save)
    attach_editorial_review(bundle)
    bundle["publisher_review"] = read_review(root, today, for_weekly=True)
    bundle["public_source_refresh"] = refresh
    attach_handoff(bundle, datetime.now(TZ))
    coverage = bundle["handoff"]["coverage"]
    digest = bundle["handoff"]["snapshot_id"]
    if not offline:
        encoded = encode(bundle)
        immutable_save(root / "history" / "snapshots" / (digest + ".json"), encoded)
        dump(archive, ordered)
        daily = root / "history" / today.isoformat()
        if coverage["status"] == "complete":
            dump(daily / "last-successful.json", bundle)
        dump(daily / "weekly.json", bundle)
        save(root / "public" / "weekly.json", encoded)
    return bundle


def main(offline=False):
    root = data_root()
    if offline:
        return collect(root, offline=True)
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".collect.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return collect(root)


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--offline", action="store_true", help="replay today's successful snapshots, print only")
    args = p.parse_args()
    print(json.dumps(main(args.offline), ensure_ascii=False, indent=2))
    if not args.offline:
        from .publisher_review import review_if_due
        review_if_due(data_root(), datetime.now(TZ))
