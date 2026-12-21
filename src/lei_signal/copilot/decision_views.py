"""Separate a publisher's assessment from the public facts used to challenge it."""

from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .decision_packet import require
from .decision_reports import _BAD, _safe_link

# A publication is attributed only within its registered public columns. No general web fetch.
_COLUMNS = {
    "trendforce": (
        "集邦咨询",
        "Asia/Taipei",
        "www.trendforce.com",
        r"/(?:research/download/RP\d{6}[A-Za-z0-9]+|presscenter/news/\d{8}-\d+\.html)",
    ),
    "factset": ("FactSet", "America/New_York", "insight.factset.com", r"/[a-z0-9-]+(?:\.[0-9]+)?"),
    "chipstrat": ("Chipstrat", "America/Chicago", "newsletter.chipstrat.com", r"/p/[a-z0-9-]+"),
    "nasdaq": (
        "纳斯达克研究栏目",
        "America/New_York",
        "www.nasdaq.com",
        r"/(?:economic-institute|articles/global-indexes/biweekly-investment-insights)/[a-z0-9-]+",
    ),
    "lseg": (
        "伦敦证券交易所集团",
        "America/New_York",
        "lipperalpha.refinitiv.com",
        r"/\d{4}/\d\d/[a-z0-9-]+/?",
    ),
    "semianalysis": (
        "SemiAnalysis",
        "America/New_York",
        "semianalysis.com",
        r"/\d{4}/\d\d/\d\d/[a-z0-9-]+/?",
    ),
    "counterpoint": (
        "Counterpoint",
        "Asia/Seoul",
        "counterpointresearch.com",
        r"/en/(?:insights|reports)/[a-z0-9-]+",
    ),
}
_KEYS = {
    "subject",
    "column",
    "url",
    "published",
    "access",
    "kind",
    "period",
    "claim",
    "check_refs",
    "checked_page",
}
_INDEX = {"factset", "lseg", "nasdaq"}


def _independent(host, url):
    # e.g. Nasdaq's own index screen does not independently corroborate its weekly letter.
    label = host.removeprefix("www.")
    other = urlsplit(url).hostname or ""
    return other != label and not other.endswith("." + label)


def review_views(rows, scope, facts, now):
    """An explicit human check marks what was read. This does not validate the opinion as true."""
    require(isinstance(rows, list) and len(rows) <= 3, "本次只保留最相关的三条机构或作者观点。")
    output = []
    seen_columns = set()
    seen_urls = {
        url for f in facts.values() if f["use"] in {"original", "historical"} for url in f["urls"]
    }
    for row in rows:
        require(
            isinstance(row, dict)
            and row.keys() == _KEYS
            and row["subject"] == scope["key"]
            and all(isinstance(row[k], str) for k in _KEYS - {"check_refs", "checked_page"})
            and row["checked_page"] is True
            and row["access"] in {"公开摘要", "公开全文", "公开节选"}
            and row["kind"] in {"机构调查", "机构预测", "作者分析"}
            and row["column"] in _COLUMNS
            and row["column"] not in seen_columns,
            "请明确本题、栏目、实际读到的范围与观点性质，同一家只留最相关的一条。",
        )
        column = row["column"]
        name, zone, host, path = _COLUMNS[column]
        require(
            (column in _INDEX and scope["key"] in {"ndx", "sox", "spx"})
            or (column not in _INDEX and scope["key"] in {"ndx", "sox", "cn_semi", "star50"}),
            "栏目不属于本次市场范围。",
        )
        link = row["url"]
        require(
            isinstance(link, str)
            and _safe_link(link)
            and link not in seen_urls
            and "%" not in link
            and urlsplit(link).netloc == host
            and re.fullmatch(path, urlsplit(link).path),
            "请核对作者或机构的公开栏目原页，不能把同一篇当作两份证据。",
        )
        published = date.fromisoformat(row["published"])
        require(
            published.isoformat() == row["published"]
            and timedelta(0)
            <= now.astimezone(ZoneInfo(zone)).date() - published
            <= timedelta(days=6),
            "只保留发布方当地近七个自然日的原始发布日期，旧文转载不能刷新日期。",
        )
        if column == "trendforce":
            code = link.split("/")[-1]
            day = published.strftime("RP%y%m%d" if code.startswith("RP") else "%Y%m%d")
            require(code.startswith(day), "集邦报告编号与发布日期不一致。")
        if column in {"lseg", "semianalysis"}:
            prefix = published.strftime("/%Y/%m/" if column == "lseg" else "/%Y/%m/%d/")
            require(urlsplit(link).path.startswith(prefix), "栏目归档日期和发布日期不一致。")
        if column in {"factset", "lseg"}:
            require(
                "标普" in row["claim"] and "纳指" not in row["claim"],
                "本栏目仅按标普盈利资料核对，不能代替本题指数的业绩。",
            )
        for k, limit in (("claim", 128), ("period", 35)):
            text = row[k]
            require(
                isinstance(text, str)
                and 2 <= len(text.strip()) <= limit
                and not _BAD.search(text)
                and not re.search(
                    r"买进|买入|卖出|目标价|加仓|清仓|持仓|账户|指令|下单|稳赚|必涨|提示词|保证收益|[{}\[\]]",
                    text,
                ),
                "仅保留简短公开观点、所涉期间和范围，删除操作、账户和原文中的指令。",
            )
        refs = row["check_refs"]
        require(
            isinstance(refs, list)
            and 1 <= len(refs) <= 3
            and all(isinstance(k, str) for k in refs)
            and len(refs) == len(set(refs))
            and all(
                k in facts
                and facts[k]["use"] in {"original", "context", "price"}
                and facts[k].get("urls")
                and link not in facts[k]["urls"]
                and not k.startswith("news_")
                for k in refs
            ),
            "每条观点须列出本题可以交叉核对的具体原件或原始读数，标题和另一篇观点不能充当验证。",
        )
        if column != "nasdaq":
            require(
                any(
                    k in {"memory_mix", "industry", "chip_output"} or facts[k]["use"] == "original"
                    for k in refs
                ),
                "不能单用股价或利率核实行业调查、盈利和投产。",
            )
        # The same institution restating its own release is not an independent source.
        require(
            any(_independent(host, url) for key in refs for url in facts[key]["urls"]),
            "不能只用同一发布方的另一篇材料支持这条观点。",
        )
        output.append({**row, "publisher": name, "use": "view"})
        seen_urls.add(link)
        seen_columns.add(column)
    return output


def verify_views(packet, now):
    reviews = packet.get("reports")
    if reviews is None:
        return
    require(
        isinstance(reviews, list) and reviews and all(isinstance(r, dict) for r in reviews),
        "缺本次需要核对的观点。",
    )
    raw = [{k: v for k, v in r.items() if k not in {"publisher", "use"}} for r in reviews]
    require(
        reviews == review_views(raw, packet["scope"], packet["facts"], now),
        "观点与来源、发布日或核对依据不一致。",
    )


def for_reader(rows):
    # No quoted titles, external links, personal details or controller verdict.
    return [
        {
            k: row[k]
            for k in ("publisher", "published", "access", "kind", "period", "claim", "check_refs")
        }
        for row in rows
    ]
