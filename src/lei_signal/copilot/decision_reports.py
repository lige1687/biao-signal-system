"""Shortlist relevant weekly materials. Keep issuer facts, estimates and leads separate."""

from __future__ import annotations

import hashlib
import math
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError
from zoneinfo import ZoneInfo

from lei_signal.market_context.picture_inputs import CN, NY, check

from .public_market_picture import _FAILURES

# Selection concerns a question, not how important, correct or bullish a publisher is.
FACTS = {
    "sox": (
        "us-storage-mix",
        "us-fed-semi-production",
        "us-federal-register-rules",
        "kr-chip-exports",
    ),
    "ndx": ("us-storage-mix", "us-fed-semi-production", "us-federal-register-rules"),
    "spx": ("us-storage-mix", "us-fed-semi-production"),
    "cn_semi": ("cn-chip-output", "us-federal-register-rules", "kr-chip-exports"),
    "star50": ("cn-chip-output", "us-federal-register-rules"),
    "semi_unspecified": (
        "us-storage-mix",
        "cn-chip-output",
        "us-fed-semi-production",
        "kr-chip-exports",
        "us-federal-register-rules",
    ),
}
CHIP = {"sox", "cn_semi", "semi_unspecified", "ndx", "star50"}
DESKS = {
    "trendforce-chip-news": (
        "集邦咨询",
        "https://www.trendforce.com/research/dram",
        "核对存储、代工的分项调查和预测，只有公开摘要就注明。",
    ),
    "blog-factset-transcript": (
        "FactSet",
        "https://insight.factset.com/topic/earnings",
        "标普盈利预期，不代表纳指或已实现利润。",
    ),
    "lseg-sp500-earnings-dashboard": (
        "伦敦证券交易所集团",
        "https://lipperalpha.refinitiv.com/",
        "按数据截止日核对标普盈利统计。",
    ),
}
CHIP_AUTHORS = ("chipstrat-austin-lyons", "blog-semianalysis-fab", "culpium-tim-culpan")
RELEASES = {
    "asml-sec-quarterly-results": "https://www.sec.gov/Archives/edgar/data/937966/",
    "tsmc-sec-monthly-revenue": "https://www.sec.gov/Archives/edgar/data/1046179/",
    "broadcom-ai-earnings": "https://www.prnewswire.com/news-releases/broadcom-inc-",
    "smic-foundry-operations": "https://smic.cdn.shwebspace.com/uploads/",
    "ti-fab-production": "https://www.ti.com/en-us/about-ti/newsroom/news-releases/",
    "epoch-ai-data-center-updates": "https://epoch.ai/data/ai-data-centers/",
}
# Exact measures from the existing company readers. These rows are comparison material
# for the controller only, irrespective of when a publisher was last checked.
_ISSUERS = {
    "smic-foundry-operations": (
        ("月产能", "片八英寸等值晶圆/月"),
        ("当季晶圆出货", "片八英寸等值晶圆"),
        ("产能利用率", "%"),
    ),
    "tsmc-sec-monthly-revenue": (("月度营收环比", "%"), ("月度营收同比", "%")),
    "broadcom-ai-earnings": (("AI 半导体收入", "十亿美元"),),
    "asml-sec-quarterly-results": (
        ("阿斯麦单季总净销售额", "十亿欧元"),
        ("新光刻机单季销量", "台"),
    ),
}
EARNINGS = "blog-factset-transcript"
EARNINGS_FEED = "https://insight.factset.com/topic/earnings/rss.xml"
_EDITORIAL = (
    r"(?=.*\bS&P 500\b)(?=.*\b(?:Earnings Preview|Earnings Insight|Earnings Growth"
    r"|EPS Estimates?)\b)"
)
_BAD = re.compile(
    r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069<>\\]|https?:|/users/|@|"
    r"ignore (previous|the)|system prompt|忽略指令|提示词|密钥|密码",
    re.I,
)


def _safe_link(link):
    if not isinstance(link, str) or not link.startswith("https://") or not link.isascii():
        return False
    parts = urlsplit(link)
    return (
        link == link.strip()
        and len(link) <= 420
        and parts.scheme == "https"
        and parts.hostname
        and parts.netloc == parts.hostname
        and not parts.query
        and not parts.fragment
        and not re.search(r"[\s\\\x00-\x1f\x7f<>?#]|(?:^|/)\.\.?(?:/|$)", link)
    )


def _issuer(root, bundle, at, row):
    """Read the saved SEC index and filing, including amendments and period length."""
    from lei_signal.public_events import storage_prices

    entry = bundle["semiconductors"]["storage_prices"]
    stamp = datetime.fromisoformat(entry["checked_at"])
    check(stamp.utcoffset() is not None and stamp <= at and entry["status"] == "verified")
    folder = root / "evidence" / bundle["as_of"]
    check(not (root / "evidence").is_symlink() and not folder.is_symlink())

    def raw(kind):
        digest = entry[f"{kind}_sha256"]
        check(re.fullmatch("[a-f0-9]{64}", digest))
        file = folder / f"storage-{kind}-{digest}.raw"
        check(not file.is_symlink() and file.is_file() and 0 < file.stat().st_size <= 6_500_000)
        data = file.read_bytes()
        check(hashlib.sha256(data).hexdigest() == digest)
        return data

    filing = storage_prices._latest(raw("index"), stamp)
    numbers = storage_prices._quarter_numbers(raw("filing"), filing)
    check(all(entry[k] == v for k, v in {**filing, **numbers}.items()))
    fresh = storage_prices.reading(entry, at.astimezone(CN))
    check(
        fresh
        and all(row[k] == fresh[k] for k in ("topic", "period", "date", "url", "fact", "limit"))
    )
    days = (
        date.fromisoformat(entry["fiscal_end"]) - date.fromisoformat(entry["sales_start"])
    ).days + 1
    note = "已核公司季度原文及申报日期。"
    if entry["prior_14_weeks"]:
        check(days == 91)
        note += f"本季少一周。整季出货若下降不到{100 * (1 - days / 98):.2f}%，平均每周反而更多。"
    return note


def _output(cache, bundle, now, row):
    """The weekly edition and the more recent monthly copy must still agree."""
    from lei_signal.fundamentals.semiconductor_release import load, production_pair

    before = bundle["semiconductors"]["industry"]["production"]
    fresh = production_pair(load(cache, now))
    check(
        all(
            fresh[k] == before[k]
            for k in (
                "period",
                "previous_period",
                "released",
                "url",
                "current",
                "previous",
                "previous_utilization",
                "utilization",
                "capacity_change_pp",
                "change_pct",
            )
        )
        and (row["date"], row["period"], row["url"])
        == (fresh["released"], fresh["period"], fresh["url"])
    )
    return "已与美联储月报核对。还包括其他电子元件，不能推算单家公司销量。"


def _weekly(cache, now, key):
    from lei_signal.public_events import reader_brief, snapshot

    root = cache.parent / "weekly-public-events"
    bundle, stamp = snapshot.current(root / "public" / "weekly.json", now)
    edition = reader_brief.read_brief("weekly", now=now, root=root, subject="semiconductor")
    gaps = []
    if edition["status"] == "unavailable":
        edition = edition["previous_edition"]
        gaps.append(f"仅回看{edition['as_of']}保存的周资料，之后的新增和更正另核。")
    check(
        edition["as_of"] == bundle["window_end"]
        and datetime.fromisoformat(edition["checked_at"]) == stamp
    )
    if edition["status"] != "complete" or edition.get("gaps"):
        gaps.append("周资料有缺项，不能据此认定没有其他变化。")
        if key in {"sox", "ndx", "spx", "semi_unspecified"}:
            for item in edition.get("gaps", ()):
                if isinstance(item, str) and re.fullmatch(
                    r"(英伟达新闻|迈威尔公告)官网与订阅均到\d\d-\d\d", item
                ):
                    gaps.append(item + "，此后是否还有发布未核全。")
    verified, background = [], []
    for topic in FACTS[key]:
        for row in edition["items"]:
            if row["topic"] != topic:
                continue
            try:
                check(
                    bundle["window_start"] <= row["date"] <= bundle["window_end"]
                    and _safe_link(row["url"])
                )
                reason = "本期已核的公开资料，具体影响另查。"
                if topic == "us-storage-mix":
                    reason = _issuer(root, bundle, stamp, row)
                elif topic == "us-fed-semi-production":
                    reason = _output(cache, bundle, now, row)
                zone = (
                    CN
                    if topic.startswith("cn-")
                    else ZoneInfo("Asia/Seoul")
                    if topic.startswith("kr-")
                    else NY
                )
                age = (now.astimezone(zone).date() - date.fromisoformat(row["date"])).days
                check(
                    age >= 0
                    and all(
                        not _BAD.search(row[k])
                        for k in ("fact", "publisher", "limit", "next_check")
                    )
                )
                keep = (
                    "topic",
                    "publisher",
                    "period",
                    "date",
                    "url",
                    "fact",
                    "limit",
                    "next_check",
                )
                if age <= 6:
                    verified.append({**{k: row[k] for k in keep}, "checked": reason})
                else:
                    background.append(
                        {**{k: row[k] for k in keep}, "checked": "已超出最近七天，只作上期背景。"}
                    )
            except _FAILURES:
                gaps.append("周报中的一条原件与现有档案未核齐，暂不引用。")
    return bundle, stamp, verified, background, gaps


def _candidate(record, group, rule, now):
    url, title = record["url"], record["title"]
    parts = urlsplit(url)
    stamp = datetime.fromisoformat(record["published_at"])
    local = date.fromisoformat(record["date"])
    office = ZoneInfo(rule["date_zone"])
    check(stamp.tzinfo and stamp <= now and stamp.astimezone(office).date() == local)
    if not timedelta(0) <= (now.astimezone(office).date() - local) <= timedelta(days=6):
        return None
    valid_slug = re.fullmatch(rule["article_path"], parts.path) or (
        group == EARNINGS and re.fullmatch(r"/[a-z0-9-]+-[0-9]+\.[0-9]+", parts.path)
    )
    check(
        _safe_link(url)
        and parts.netloc == urlsplit(rule["feed_url"]).netloc
        and valid_slug
        and isinstance(title, str)
        and 2 <= len(title) <= 210
        and not _BAD.search(title)
    )
    return dict(
        publisher=rule["publisher"],
        date=str(local),
        title=title,
        url=url,
        source_id=group,
        use="lead",
        scope="先核原文和样本。标题与机构预测均不能直接作事实。",
    )


def _earned(rule, now, fetcher):
    """A public forecast column intentionally omitted from the factual daily feed."""
    from lei_signal.public_events.publisher_news import read_feed

    check(rule["feed_url"] == EARNINGS_FEED)
    if fetcher is None:
        # Fetch only this fixed public index. No query text, user context, login or redirects.
        from lei_signal.market_context.ndx_sources import _get

        body = _get(EARNINGS_FEED, 1_000_000, timeout=3)
    else:
        body = fetcher(EARNINGS_FEED)
    selection = {**rule, "include": _EDITORIAL, "exclude": r"^Podcast|^Webcast|\?"}
    rows, _, status = read_feed(body, selection, now)
    check(not status["invalid"])
    return list(rows.values())


def _issuer_lead(group, rule, health, now, stamp, *, max_age=6):
    """In-week company or project leads remain unverified until checked against the release."""
    if health.get("status") != "complete" or not health.get("latest_release"):
        return None
    row = health["latest_release"]
    day = date.fromisoformat(row["date"])
    zone = ZoneInfo(rule["date_zone"])
    age = (now.astimezone(zone).date() - day).days
    if not 0 <= age <= max_age:
        return None
    checked = datetime.fromisoformat(health["checked_at"])
    check(
        health["feed_url"] == rule["feed_url"]
        and health["publisher"] == rule["publisher"]
        and day <= checked.astimezone(zone).date()
        and health["last_success_at"] == health["checked_at"]
        and not health.get("retrieval_failed")
        and health["invalid"] == 0
        and health["latest_listed"] == row["date"]
        and timedelta(0) <= stamp - checked <= timedelta(hours=24)
        and timedelta(0) <= now - checked <= timedelta(hours=48)
        and re.fullmatch("[0-9a-f]{64}", health["feed_sha256"])
        and _safe_link(row["url"])
        and row["url"].startswith(RELEASES[group])
        and 2 <= len(row["title"]) <= 210
        and not _BAD.search(row["title"])
    )
    if row.get("published_at"):
        at = datetime.fromisoformat(row["published_at"])
        check(at <= checked and day == at.astimezone(zone).date())
    if age > 6:
        f = row["facts"]
        check(
            re.fullmatch(r"[FYQ0-9 -]{5,15}", f["period"])
            and re.fullmatch(r"[FYQ0-9 -]{5,15}", f["previous_period"])
            and f["period"] != f["previous_period"]
            and re.fullmatch("[0-9a-f]{64}", f["original_sha256"])
        )
        values = {v["name"]: v for v in f["measures"]}
        check(len(values) == len(f["measures"]))
        pairs = []
        for label, unit in _ISSUERS[group]:
            m = values[label]
            check(unit == m["unit"])
            pair = {k: m[k] for k in ("previous", "value") if k in m}
            check(
                "value" in pair
                and all(
                    type(x) in (int, float)
                    and math.isfinite(x)
                    and (x >= -100 if label.startswith("月度营收") else x >= 0)
                    and (label != "产能利用率" or x <= 100)
                    for x in pair.values()
                )
            )
            pairs.append(dict(name=label, unit=unit, **pair))
        return dict(
            publisher=rule["publisher"],
            date=str(day),
            period=f["period"],
            previous_period=f["previous_period"],
            url=row["url"],
            source_id=group,
            use="background",
            measures=pairs,
            scope="上次披露，仅供对照。先核原件和统计期，不当作本周新增或指数整体表现。",
        )
    return dict(
        publisher=rule["publisher"],
        date=str(day),
        title=row["title"],
        url=row["url"],
        source_id=group,
        use="lead",
        scope="核对公司和项目原件，开工与设备进厂不等于量产。",
    )


def _leads(bundle, stamp, key, now, live, fetcher):
    from lei_signal.public_events.publisher_news import PUBLISHER_READERS, subscriptions

    catalog, _ = subscriptions()
    groups = list(CHIP_AUTHORS) if key in CHIP else []
    desks = ["trendforce-chip-news"] if key in CHIP else []
    if key in {"spx", "ndx"}:
        desks.extend([EARNINGS, "lseg-sp500-earnings-dashboard"])
    groups.extend(desks)
    reading, pages, gaps, older = [], [], [], []
    news = bundle.get("publisher_news", {})
    if key in CHIP or key == "spx":
        for group in RELEASES:
            if (
                not catalog.get(group, {}).get("enabled")
                or (key in {"cn_semi", "star50"} and group != "smic-foundry-operations")
                or (key == "spx" and group != "broadcom-ai-earnings")
                or (key in {"ndx", "sox"} and group == "smic-foundry-operations")
            ):
                continue
            try:
                interval = (
                    PUBLISHER_READERS[catalog[group]["feed_url"]][1] if group in _ISSUERS else 6
                )
                item = _issuer_lead(
                    group,
                    catalog[group],
                    news.get("sources", {}).get(group, {}),
                    now,
                    stamp,
                    max_age=interval or 6,
                )
                if item:
                    (older if item["use"] == "background" else reading).append(item)
            except _FAILURES:
                gaps.append(catalog[group]["publisher"] + "的发布或投产日期未核齐。")
    for group in groups:
        rule = catalog.get(group)
        if not rule or not rule.get("enabled"):
            continue
        if group in desks:
            name, url, use = DESKS[group]
            pages.append(dict(publisher=name, url=url, scope=use))
        chosen = []
        for record in news.get("items", ()):
            if record.get("source_id") != group:
                continue
            try:
                seen = datetime.fromisoformat(record["first_seen_at"])
                pub = datetime.fromisoformat(record["published_at"])
                check(
                    pub <= seen <= stamp
                    and rule["feed_url"] == record["feed_url"]
                    and rule["publisher"] == record["publisher"]
                )
                item = _candidate(record, group, rule, now)
                if item:
                    chosen.append(item)
            except _FAILURES:
                gaps.append(rule["publisher"] + "有条目未通过日期或来源核对。")
        if group == EARNINGS and live:
            try:
                for record in _earned(rule, now, fetcher):
                    item = _candidate(record, group, rule, now)
                    if item:
                        chosen.append(item)
            except _FAILURES + (ParseError, re.error):
                gaps.append("未核齐标普业绩预告栏目，不代表没有新报告。")
        if chosen:
            # A syndicated headline cannot displace a second publisher from the shortlist.
            best = max(chosen, key=lambda v: (v["date"], v["url"]))
            if all(
                best["url"] != prior["url"] and best["title"] != prior["title"] for prior in reading
            ):
                reading.append(best)
    reading.sort(
        key=lambda r: (r["source_id"] in RELEASES, r["source_id"] in desks, r["date"]), reverse=True
    )
    return (
        reading[:3],
        pages,
        list(dict.fromkeys(gaps)),
        sorted(older, key=lambda r: r["date"], reverse=True),
    )


def read_week(key, cache, now, *, live=False, fetcher=None):
    """No fetch for ordinary questions. A missing saved issue must be visible."""
    cache = Path(cache)
    result = {
        "items": [],
        "background": [],
        "company_background": [],
        "leads": [],
        "desks": [],
        "gaps": [],
        "use": "周资料按保存时点列事实。研报查最近七天的原始发布日期，转载只作线索。"
        "公司计划、设备进厂、实际产出与批量交付分开。",
    }
    if key not in FACTS:
        return result
    bundle, stamp = {}, None
    try:
        bundle, stamp, result["items"], result["background"], gaps = _weekly(cache, now, key)
        result.update(
            start=bundle["window_start"], end=bundle["window_end"], checked_at=stamp.isoformat()
        )
        result["gaps"].extend(gaps)
    except _FAILURES:
        result["gaps"].append("缺可核对的本期或上期周资料，不能把旧闻当作最新消息。")
    try:
        leads, pages, gaps, result["company_background"] = _leads(
            bundle, stamp, key, now, live, fetcher
        )
        result.update(leads=leads, desks=pages)
        result["gaps"].extend(gaps)
    except _FAILURES:
        result["gaps"].append("行业报告目录或发布者暂未核齐。")
    try:
        from .decision_clippings import recent

        result["reviewed"] = recent(cache, key, now, result)
        seen = {note["article"]["url"] for note in result["reviewed"]}
        result["leads"] = [row for row in result["leads"] if row["url"] not in seen]
    except _FAILURES:
        result["gaps"].append("先前读过的行业资料暂时无法核对。")
    return result


def sources_only(question, match, cache, now, *, live):
    """The research question must not imply an order or require a price for either market."""
    from .decision_questions import ASSETS

    key = match["key"]
    subject = ASSETS[key].name if key in ASSETS else "半导体行业，中美分开核对"
    if key == "cn_semi" and match["assumed"]:
        subject = "国内半导体行业"
    week = read_week(key, cache, now, live=live)
    status = "partial" if week["items"] or week["leads"] or week.get("reviewed") else "unavailable"
    if status == "unavailable" and not week["gaps"]:
        week["gaps"].append("本周未取到可核对的行业资料，不能据此认定没有变化。")
    return dict(
        question=question,
        status=status,
        distinct_calls=1,
        evidence=[
            {"tool": "public-decision", "subject": subject, "status": status, "weekly": week}
        ],
        decision={"stage": "sources_only", "can_trade": False, "subject": subject},
        open_needs=[dict(text=question, status="partial", reason=g) for g in week["gaps"]],
        next="先说什么被证实、什么还不能确认。核对研报原文或公开摘要，同一财报的转载合并，标明日期和能推翻观点的下一项数据。",
    )


def attach_public_checks(data, week, extra, now):
    """Only underlying disclosures checked twice may enter the two public readings directly."""
    from .decision_inputs import observation

    known_urls = {
        link
        for item in [*data["facts"].values(), *extra.values()]
        if item["use"] != "lead"
        for link in item.get("urls", ())
    }
    added = set()
    for item in week["items"]:
        topic = item["topic"]
        if topic not in {"us-storage-mix", "us-fed-semi-production"}:
            continue
        age = (now.astimezone(NY).date() - date.fromisoformat(item["date"])).days
        if not 0 <= age <= 6:
            continue
        if item["url"] in known_urls:
            industry = data["facts"].get("industry", {})
            if (
                topic == "us-fed-semi-production"
                and industry.get("urls") == [item["url"]]
                and (industry.get("as_of"), industry.get("published"))
                == (item["period"], item["date"])
            ):
                # Production and utilisation are two observations from one release.
                prior = re.search(r"上年同期\d+(?:\.\d+)?%。", industry["summary"])
                industry["summary"] = item["fact"] + ("产能利用率" + prior[0] if prior else "")
                industry["label"] = "美国半导体及其他电子元件产出与产能利用率"
                industry["window_end"] = week["end"]
            added.add(item["url"])
            continue
        key = "memory_mix" if topic == "us-storage-mix" else "chip_output"
        data["facts"][key] = observation(
            key,
            item["publisher"],
            item["period"],
            item["fact"],
            item["publisher"],
            [item["url"]],
            published=item["date"],
            window_end=week["end"],
            limit=item["limit"] + item["checked"],
        )
        added.add(item["url"])
    if added:
        data["facts"] = {
            k: v
            for k, v in data["facts"].items()
            if v["use"] != "lead" or not (set(v.get("urls", ())) & added)
        }
