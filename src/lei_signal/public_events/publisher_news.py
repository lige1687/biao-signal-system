"""Read only the public subscriptions opted into the shared source directory."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from . import broadcom, commissioning
from .economic_releases import INDEX as ECONOMIC_INDEX, read_economic_release

DIRECTORY = Path(__file__).resolve().parents[3] / "docs/literature-learning/trusted-sources.v1.json"
PUBLISHER_READERS = {
    broadcom.INDEX: ("公司业绩公告", 120, broadcom.read_results),
    commissioning.SMIC_INDEX: ("公司业绩公告", 120, commissioning.read_smic),
    commissioning.EPOCH_INDEX: ("项目调查线索", 45, commissioning.read_epoch),
    commissioning.TI_INDEX: ("公司投产公告", None, commissioning.read_ti),
}


def include_publisher_reports(events, news):
    """Add dated first-party releases and statistical compilations to the existing event list."""
    merged = {item["url"]: item for item in events}
    for item in news["items"]:
        if item["evidence_type"] not in {"机构原始调查", "企业薪资样本", "官方经济数据", "机构盈利统计", "公司业绩公告", "公司投产公告"}:
            continue
        existing = merged.setdefault(item["url"], {
            "source": item["publisher"], "date": item["date"], "title": item["title"], "url": item["url"],
            "evidence_type": item["evidence_type"], "use": news["sources"][item["source_id"]]["use"],
        })
        if "facts" in item and existing["date"] == item["date"]:
            merged[item["url"]] = {**existing, "facts": item["facts"]}
    return sorted(merged.values(), key=lambda item: (item["date"], item["url"]), reverse=True)


def subscriptions(directory=DIRECTORY):
    catalog = json.loads(directory.read_bytes())
    result, gaps = {}, {}
    urls = set()
    for index, card in enumerate(catalog["sources"]):
        if not isinstance(card, dict) or not isinstance(card.get("id"), str):
            gaps[f"catalog/row-{index}"] = {"status": "unavailable", "note": "来源记录缺少名称标识"}
            continue
        feed = card.get("weekly_news")
        if not isinstance(feed, dict) or not feed.get("enabled"):
            continue
        key = card["id"]
        try:
            series = feed.get("economic_series")
            needed = ["feed_url", "publisher", "use", "evidence_type", "date_zone"]
            if series:
                if ECONOMIC_INDEX.get(series) != feed.get("feed_url") or feed.get("evidence_type") != "官方经济数据":
                    raise ValueError("经济数据与发布栏目未对应")
            elif feed.get("feed_url") in PUBLISHER_READERS:
                if feed.get("evidence_type") != PUBLISHER_READERS[feed["feed_url"]][0]:
                    raise ValueError("专栏的证据类型与发布者不符")
            elif feed.get("evidence_type") in {"公司业绩公告", "项目调查线索", "公司投产公告"}:
                raise ValueError("专栏尚无已验证的读取入口")
            else:
                needed.extend(("article_path", "include"))
            for field in needed:
                if not isinstance(feed.get(field), str) or not feed[field]:
                    raise ValueError("缺少新闻订阅资料")
            url = feed["feed_url"]
            if key in result or url in urls:
                raise ValueError("重复的新闻来源或订阅地址")
            ZoneInfo(feed["date_zone"])
            for field in ("article_path", "include", "exclude"):
                re.compile(feed.get(field) or "")
        except (ValueError, LookupError, TypeError, re.error):
            gaps["catalog/" + key] = {"status": "unavailable", "note": "订阅登记缺项、重复或格式异常"}
            continue
        result[key] = feed
        urls.add(url)
    if not result and not gaps:
        gaps["directory"] = {"status": "unavailable", "note": "优秀来源目录尚无已启用的新闻订阅"}
    return result, gaps


def fetch_feed(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.username or parts.password or not parts.hostname:
        raise ValueError("订阅地址无法核实")
    return subprocess.run(
        ["curl", "-q", "--fail", "--silent", "--show-error", "--proto", "=https",
         "--connect-timeout", "6", "--max-time", "16", "--retry", "1", "--retry-delay", "1",
         "--retry-max-time", "25", "--max-filesize", "6500000", url],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=35,
    ).stdout


def read_feed(payload, rule, now):
    """Use the original publication time, canonical article link and source-specific labels."""
    if len(payload) > 6_500_000 or b"<!ENTITY" in payload.upper() or b"<!DOCTYPE" in payload.upper():
        raise ValueError("订阅格式超出范围")
    items = ElementTree.fromstring(payload).findall("./channel/item")
    if not items:
        raise ValueError("未取得带日期的公开订阅条目")
    listed_urls, dates, articles = set(), [], {}
    skipped = 0
    zone = ZoneInfo(rule["date_zone"])
    publisher_host = urlsplit(rule["feed_url"]).netloc
    article_path = re.compile(rule["article_path"])
    include = re.compile(rule["include"], re.IGNORECASE)
    exclude = re.compile(rule["exclude"], re.IGNORECASE) if rule.get("exclude") else None
    for item in items:
        title = " ".join((item.findtext("title") or "").split())
        url = (item.findtext("link") or "").strip()
        parts = urlsplit(url)
        try:
            published = parsedate_to_datetime(item.findtext("pubDate") or "")
            if published.utcoffset() is None or not title:
                raise ValueError("缺少原始发布日期或标题")
        except (ValueError, TypeError, OverflowError):
            skipped += 1
            continue
        if published > now:
            continue
        if (parts.scheme != "https" or parts.netloc != publisher_host or parts.query
                or parts.fragment or not article_path.fullmatch(parts.path)):
            skipped += 1
            continue
        day = published.astimezone(zone).date().isoformat()
        listed_urls.add(url)
        dates.append(day)
        # Some authors put the editorial label in the subtitle. Do not retain any article body.
        description = (item.findtext("description") or "")[:180] if rule.get("use_subtitle") else ""
        text = f"{title} {description}".strip()
        if not include.search(text) or (exclude and exclude.search(text)):
            continue
        articles[url] = {"title": title, "url": url, "date": day, "published_at": published.isoformat()}
    if not dates:
        raise ValueError("未取得可核实的日期和自有原文地址")
    return articles, listed_urls, {
        "listed": len(items), "matched": len(articles), "invalid": skipped,
        "oldest_listed": min(dates), "latest_listed": max(dates),
        "feed_sha256": hashlib.sha256(payload).hexdigest(),
    }


def collect_publisher_news(root, now, *, offline=False, directory=DIRECTORY, fetcher=fetch_feed):
    start = (now.date() - timedelta(days=6)).isoformat()
    end = now.date().isoformat()
    stamp = now.isoformat(timespec="seconds")
    records = {}
    previous = root / "public" / "weekly.json"
    prior = {}
    missing_history = False
    if previous.is_file():
        try:
            prior = json.loads(previous.read_bytes()).get("publisher_news", {})
            if not isinstance(prior, dict) or not isinstance(prior.get("items", []), list):
                raise ValueError("上次来源记录格式异常")
        except (OSError, ValueError, AttributeError):
            prior = {}
            missing_history = True
    prior_health = prior.get("sources", {})
    if not isinstance(prior_health, dict):
        prior_health = {}
        missing_history = True
    directory_unavailable = False
    try:
        feeds, health = subscriptions(directory)
    except (OSError, KeyError, TypeError, ValueError):
        feeds = {}
        directory_unavailable = True
        health = {"directory": {"status": "unavailable", "note": "新闻订阅目录未取到"}}
        for key, old in prior_health.items():
            if isinstance(old, dict) and "use" in old:
                health[key] = {**old, "status": "unavailable", "note": "目录未取到，保留上次读取的原文"}
    signatures = {
        key: hashlib.sha256(json.dumps(rule, sort_keys=True).encode()).hexdigest()[:16]
        for key, rule in feeds.items()
    }
    for item in prior.get("items", []):
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in
                                                ("source_id", "date", "url", "title", "evidence_type", "publisher")):
            missing_history = True
            continue
        source = item["source_id"]
        current_rule = source in feeds and item.get("rule_id") == signatures[source]
        known_source = directory_unavailable and source in health and "use" in health[source]
        if start <= item["date"] <= end and (current_rule or known_source):
            records[item["url"]] = item

    for key, rule in feeds.items():
        url = rule["feed_url"]
        reader = PUBLISHER_READERS.get(url)
        row = {
            "publisher": rule["publisher"], "evidence_type": rule["evidence_type"],
            "feed_url": url, "use": rule["use"], "status": "unavailable",
        }
        health[key] = row
        last = prior_health.get(key, {})
        if isinstance(last, dict) and last.get("feed_url") == url and last.get("last_success_at"):
            row["last_success_at"] = last["last_success_at"]
            if last.get("latest_release"):
                row["latest_release"] = last["latest_release"]
        if offline:
            row["note"] = "离线回看，本日尚无这项订阅的新记录"
            continue
        row["checked_at"] = stamp
        try:
            if rule.get("economic_series"):
                articles, listed_urls, stats = read_economic_release(rule, now, fetcher)
            elif reader:
                articles, listed_urls, stats = reader[2](now, fetcher)
            else:
                articles, listed_urls, stats = read_feed(fetcher(url), rule, now)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, LookupError,
                ElementTree.ParseError, re.error, AttributeError):
            row["note"] = "本次未读到可核实的订阅，已有条目保留原发布日期"
            continue
        row.update(stats, last_success_at=stamp, status="complete", note="已读取发布者订阅")
        if rule.get("economic_series") or rule["evidence_type"] == "公司业绩公告":
            row["note"] = "已核对最新原件，跨周旧数据只作背景"
            if stats["invalid"]:
                row.update(status="partial", note="原件已取得，同口径数值对照未齐")
        elif url == commissioning.TI_INDEX:
            row["note"] = "已检查公司项目页，工厂投产公告不定期发布"
            if stats["invalid"]:
                row.update(status="partial", note="一处基地未能核实，另一处已有记录")
        elif missing_history or stats["invalid"] or stats["oldest_listed"] > start:
            row.update(status="partial", note="部分条目或七天内较早的日期未能从当前列表完整核实")
        if (url == commissioning.EPOCH_INDEX or (url == commissioning.TI_INDEX and not stats["invalid"])) and "latest_release" not in stats:
            row.pop("latest_release", None)
        stale_days = reader[1] if reader else 45
        if stale_days is not None and date.fromisoformat(stats["latest_listed"]) < now.date() - timedelta(days=stale_days):
            row.update(status="partial", note=f"订阅可读，最近一条已超过 {stale_days} 天，需核对发布者是否换址")
        for link in listed_urls - articles.keys():
            records.pop(link, None)
        for link, item in articles.items():
            if not start <= item["date"] <= end:
                continue
            old = records.get(link, {})
            records[link] = {
                **item, "source_id": key, "publisher": rule["publisher"], "feed_url": url,
                "rule_id": signatures[key],
                "evidence_type": rule["evidence_type"],
                "first_seen_at": old.get("first_seen_at", stamp) if old.get("date") == item["date"] else stamp,
            }
    entries = sorted(records.values(), key=lambda item: (item["date"], item["url"]), reverse=True)
    return {"sources": health, "items": entries}
