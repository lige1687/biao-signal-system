"""Resolve local, previously verified Notebook sources. No browser or network access."""

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

BASE = Path.home() / ".local/state/lei-review"
INDEX = BASE / "macro-notebook-20261223/verified-sources.json"
PROJECT = Path(__file__).resolve().parents[3]
ROOTS = (BASE, Path.home() / "Documents/ChatGPT", PROJECT / "docs")
LINK = re.compile(r"\]\((https://[^)\s]+)\)")


def normal(t):
    return re.sub(r"[\s\-，。？｜|、/]", "", unicodedata.normalize("NFKC", t).casefold())


def original(url):
    u = urlsplit(url)
    if (
        u.scheme != "https"
        or not u.hostname
        or u.username
        or u.password
        or u.port
        or u.query
        or u.hostname in {"localhost", "127.0.0.1", "::1"}
        or u.hostname.endswith((".local", ".internal"))
        or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", u.hostname)
        or re.search(r"[\s\x00-\x1f]", url)
        or (u.fragment and not re.fullmatch(r"page=\d+", u.fragment))
    ):
        raise ValueError("非公开或未识别的出处")
    return (u.hostname, unquote(u.path))


def verified(ref, docs):
    # Only restore a link still present on the same verified evidence line.
    try:
        if not ref.get("at") or not ref.get("evidence"):
            return False
        key = original(ref["url"])
        path = Path(ref["evidence"]).expanduser().resolve()
        if not any(root.resolve() in path.parents for root in ROOTS) or path.suffix != ".md":
            return False
        if path not in docs:
            if path.stat().st_size > 8_000_000:
                return False
            docs[path] = {
                hashlib.sha256(line.encode()).hexdigest(): line
                for line in path.read_text().splitlines()
            }
        line = docs[path].get(ref["line_sha256"], "")
        return any(
            original(link) == key
            and (
                not urlsplit(link).fragment
                or urlsplit(link).fragment == urlsplit(ref["url"]).fragment
            )
            for link in LINK.findall(line)
            if not urlsplit(link).query
        )
    except (ValueError, KeyError, OSError, TypeError):
        return False


def markets(text):
    """Avoid using a differently named index as a source for a targeted query."""
    t = normal(text)
    # A trading board and an index of 50 components are different universes.
    if t == "科创板":
        return set()  # Broad lookup only, never treat the board as the index.
    names = (
        ("科创50", "科创五十", "科创板50", "科创板五十", "588000"),
        ("科创板",),
        ("沪深300", "沪深三百", "csi300", "510300"),
        ("标普", "标准普尔", "s&p500", "sp500", "513500"),
        ("纳指", "纳斯达克", "纳斯达克100", "qqq", "513100"),
        ("日经225", "日经指数", "nikkei225"),
    )
    found = {i for i, row in enumerate(names) if any(k in t for k in row)}
    for group, region in (
        ({0, 1, 2}, r"a股|中国股市|中国股票|中美"),
        ({3, 4}, r"美股|美国股市|美国大盘|美国股票|中美"),
    ):
        if not (found & group) and re.search(region, t):
            found.update(group)
    return found


def local_studies(versions, folder=ROOTS[-1] / "experiments"):
    """Only return reviewed catalogue titles. A report is not a Notebook source."""
    found = []
    warn = False
    if not versions:
        return found, warn
    if not isinstance(versions, dict) or len(versions) > 32:
        return [], True
    try:
        catalog = folder / "registry.json"
        if catalog.resolve() != catalog or catalog.stat().st_size > 10000000:
            raise ValueError
        rows = json.loads(catalog.read_text())["entries"]
    except (TypeError, KeyError, ValueError, OSError, RuntimeError):
        return [], True
    for slug, digest in versions.items():
        try:
            if not re.fullmatch(r"[a-z][a-z0-9-]{2,110}-(?:19|20)\d\d-\d\d-\d\d", slug):
                raise ValueError
            f = folder / (slug + ".md")
            entry = rows["docs/experiments/" + f.name]
            if (
                entry.get("execution_status") != "completed"
                or digest != entry["report_sha256"]
                or f.resolve() != f
                or not f.is_file()
                or f.stat().st_size > 2000000
            ):
                raise ValueError
            body = f.read_bytes()
            if hashlib.sha256(body).hexdigest() != digest:
                raise ValueError
            headline = body.decode().splitlines()[0]
            if not re.fullmatch(r"# [\u3400-\u9fff0-9 ，、？]{3,68}", headline):
                raise ValueError
            found.append(
                {"title": headline[2:], "date": dt.date.fromisoformat(slug[-10:]).isoformat()}
            )
        except (KeyError, IndexError, ValueError, TypeError, AttributeError, OSError, RuntimeError):
            warn = True
    return found, warn


def lookup(db, topic=None, notes=(), book="宏观模型"):
    if not book or db.get("book") != book or db.get("schema") != 1:
        return {"state": "未核对该本", "matches": []}
    rows = db["records"]
    index = {r["title"]: r for r in rows}
    if len(index) != len(rows):
        return {"state": "来源同名，需核版本", "matches": []}
    misses = 0
    if notes:
        selected = [index[t] for t in dict.fromkeys(notes) if t in index]
        misses = len(set(notes) - set(index))
    else:
        q = normal(topic or "")
        # A short model name like SHAR must not match "Sharpe" or "shares".
        words = set(re.findall("[a-z]+", unicodedata.normalize("NFKC", topic or "").casefold()))
        targets = markets(q)
        years = {
            int(y)
            for y in re.findall(
                r"(?<![0-9])(?:19|20)[0-9]{2}(?![0-9])", unicodedata.normalize("NFKC", topic or "")
            )
        }

        def score(r):
            if q == normal(r["title"]):
                return 10000
            named = markets(r["title"] + " " + r["scope"])
            if targets and named and targets.isdisjoint(named):
                return 0
            if years and not years.intersection(r.get("years", [])):
                return 0
            terms = {
                normal(v)
                for v in r["terms"]
                if not (v.isascii() and v.isalpha()) or v.casefold() in words
            }
            return sum(min(12, len(k)) for k in terms if k and k in q)

        selected = sorted([r for r in rows if score(r)], key=score, reverse=True)[:3]
    docs = {}
    found = []
    for r in selected:
        dt.date.fromisoformat(r["checked"])
        refs = [{"at": x["at"], "url": x["url"]} for x in r["refs"] if verified(x, docs)]
        ok = bool(refs) and len(refs) == len(r["refs"])
        if not ok:
            misses += 1
        found.append(
            {
                "source": r["title"],
                "checked": r["checked"],
                "scope": r["scope"] if ok else "原记录变化或缺失，须重核",
                "refs": refs if ok else [],
            }
        )
    state = (
        "未命中，查原本"
        if not found
        else (
            "部分未核，查原本"
            if misses
            else ("历史核对，非实时读本" if notes else "主题候选，须核对日期和对象")
        )
    )
    return {"state": state, "matches": found, "unresolved": misses}


def prior_work(topic, book="宏观模型", index=INDEX, *, pinned=None, overview=False):
    """Read only dated, local pointers. Never return a URL, prompt, owner, or raw data."""
    if book != "宏观模型" or not topic:
        return []
    home = BASE.resolve()
    warnings = []
    matches = []
    seen = set()
    try:
        route = index.with_name("entry.md")
        if route.is_symlink() or route.stat().st_size > 1_000_000:
            raise ValueError
        routes = route.read_text().splitlines()
        for line in dict.fromkeys(routes):
            if not line.endswith("/working.json"):
                continue
            p = Path(line)
            if (
                p.parent.parent != home
                or p.resolve() != p
                or not re.fullmatch("[a-z0-9][a-z0-9-]{1,72}", p.parent.name)
                or p.stat().st_size > 250000
            ):
                raise ValueError
            job = json.loads(p.read_text())
            if job.get("receipt_book") != book:
                continue
            for key, item in job["topic_checkpoints"].items():
                if not re.fullmatch("[a-z][a-z0-9_]{0,31}", key):
                    raise ValueError

                def match(term):
                    if not isinstance(term, str) or not normal(term):
                        raise ValueError
                    q = unicodedata.normalize("NFKC", topic).casefold()
                    return (
                        bool(
                            re.search(r"(?<![a-z])" + re.escape(term.casefold()) + r"(?![a-z])", q)
                        )
                        if term.isascii()
                        else normal(term) in normal(q)
                    )

                def related(groups):
                    if not isinstance(groups, list) or len(groups) < 2:
                        raise ValueError
                    if not all(isinstance(g, list) and g for g in groups):
                        raise ValueError
                    return all(any(map(match, g)) for g in groups)

                if not (
                    overview
                    or any(map(match, item["terms"]))
                    or any(map(related, item.get("all_of", [])))
                    or any(normal(topic) == normal(term) for term in item.get("exact_terms", []))
                ):
                    continue
                title = item["topic"]
                if not re.fullmatch(
                    r"(?=.{2,32}$)[\u3400-\u9fff]+(?:[0-9]{1,4}[\u3400-\u9fff]+)*(?:[0-9]{1,4})?",
                    title,
                ):
                    raise ValueError
                when = dt.datetime.fromisoformat(item["checked"])
                if not when.tzinfo or when > dt.datetime.now().astimezone():
                    raise ValueError
                stage = {
                    "planning": "已提交，等待核对研究计划",
                    "pending": "已确认启动，核对时未见成稿",
                    "declined": "谷歌未给计划，研究没有启动，勿重复提交",
                    "busy": "谷歌提示服务器繁忙，尚未启动，保留原题",
                    "limited": "谷歌提示额度或并发受限，未核到新成稿，勿重投",
                    "stopped": "研究中断，未取回成稿，查原会话",
                    "received": "成稿已读，归本待核",
                    "book_verified": "已入本并读回",
                    "unknown": "需核原会话",
                }[item["stage"]]
                loc = job[key]["url"]
                if (
                    not re.fullmatch(
                        r"https://gemini\.google\.com/(?:u/[0-9]+/)?app/[0-9a-f]{12,32}", loc
                    )
                    or loc in seen
                ):
                    raise ValueError
                seen.add(loc)
                reports = item.get("studies", {})
                if not isinstance(reports, dict) or len(reports) > 12:
                    raise ValueError
                if pinned is not None:
                    for name, digest in reports.items():
                        if name in pinned and pinned[name] != digest:
                            digest = None
                        pinned[name] = digest
                row = dict(
                    topic=title,
                    checked=when.isoformat(timespec="minutes"),
                    stage=stage,
                    record=p.parent.name,
                    slot=key,
                )
                if item["stage"] in ("received", "book_verified") or item.get("receipt_sha256"):
                    from .deep_research import check_bound_receipt

                    receipt = check_bound_receipt(item, home / "gemini-receipts")
                    if receipt and item["stage"] in ("received", "book_verified"):
                        row["saved"] = receipt
                    else:
                        row["stage"] = "本机成稿与原记录待核，勿重投"
                matches.append(row)
    except (
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        OSError,
        OverflowError,
        RuntimeError,
        RecursionError,
    ):
        warnings = [{"stage": "记录不明，回原任务查重，勿重投"}]
    return matches + warnings


# These are questions to investigate, never evidence or permission to send a prompt.
PAPER_TASKS = {
    "breadth": (
        "市场宽度",
        r"宽度|参与面|股.{0,8}站[上在].{0,10}(均价|均线).{0,6}(比例|占比)|百分比.{0,6}均线|\bbreadth\b",
        "区分成分股站上各自均线的占比、涨跌家数和指数自身均线。找使用当时成分、覆盖退市股的研究，并追查后续复验和失效时期。",
        "极低与回升分测。把指数跌幅、波动和等待日数配平，区分较少跌回和期末多赚。",
        (),
    ),
    "spread": (
        "股债利差",
        r"股债利差|股债性价比|股[权票]风险溢价|盈利收益率|\bequity risk premium\b",
        "区分已公布盈利除以股价减十年债息、未来盈利估算与事后股票超额回报。追查首次公开日期、修订和不同期限的反例。",
        "拆开盈利、股价和债息，与只用估值、只用利率和原判断分开比。长年回报不能代替下月新钱的比较。",
        (),
    ),
    "revisions": (
        "盈利预期变化",
        r"盈利(预期|预测|修订|下调|上调|上修|下修)|分析师.{0,6}(预期|调低)|earnings revisions?",
        "找当时已公开的两版同一预测期数据，列发布时间、覆盖公司、换样与口径。区分上调公司占比、指数预测总额和最后公布的盈利。",
        "只用当日已知的版本，与价格已反映的部分比较。缺原始发布日期不做提前提醒检验。",
        (),
    ),
    "contributions": (
        "逐月到账",
        r"定投|每月新钱|月度入金|逐月到账|每月新增|按月投入|monthly cash contributions?",
        "找每月新钱到账、不借钱、不卖出已有份额的研究。"
        "检索 monthly cash contributions、no borrowing、no selling。"
        "单列已有整笔现金或可预知未来的对照。",
        "同一到账、同一截止日，先比按时投入和每次固定等待，再比信号等待。计入闲钱利息、费用、可买日期。科创板和科创50分开。",
        (),
    ),
    "vol_forecast": (
        "预测波动大小",
        r"\bcorsi\b|har[ -]?rv|多周期波动预测|波动率预测|波动预测|"
        r"预测波动|预报波动|realized volatility",
        "从 Corsi 2009 年论文核对原式、样本、日内资料、比较方法和预测误差。"
        "找只用每日收盘价的独立复验，没检验下跌方向就明确标出。",
        "只在相同数据和日期下与简单历史波动比较。波动大小、跌幅方向和改变投资计划分开核实。",
        (),
    ),
    "volatility": (
        "按波动调仓",
        r"波动率|按波动|波动.{0,5}(调仓|仓位|减仓|降仓|管理)|volatility.managed|cederburg|moreira",
        "追查原论文及后续复验。原策略直接调风险和用当时数据估计组合各与谁比？是否允许借款？分开列大盘一列和其他策略。",
        "固定可用信息和风险预算，分别比较风险提醒、调仓和只调当月新钱。事后最优、多个策略表现更好均不作定投胜率。",
        ("moreira2017", "cederburg2020"),
    ),
    "forecast": (
        "合并预测",
        r"组合预测|合并预测|预测组合|预测平均|等权打分|等权平均|指标平均|"
        r"rapach|combination forecasts?|forecast combinations?",
        "查 Rapach 等（2010，10.1093/rfs/hhp063）的原表和后续反例。"
        "平均的是同一期的预测值、原始分数还是仓位？列明历史均值对照和原始误差单位。",
        "先独立验证，再用同样的训练历史、预测期和时点比较简单平均与原方案。"
        "误差下降、按风险折算的收益和实际到账收益分列。",
        (),
    ),
    "trend": (
        "趋势规则",
        r"趋势跟踪|趋势追踪|双均线|均线交叉|技术交易规则|trend.follow|time series momentum",
        "找原始规则、公布后的不同市场复验与检验过多少种参数。分清个股排序、可做空期货和只买入宽基的研究。",
        "同市场、同区间、相近持仓比例，计费用和错过的反弹。已有持仓和每月新钱分别比较。",
        ("brock1992", "sullivan1999", "fang2014", "wang2015", "moskowitz2012"),
    ),
}


def question_review(checks, records):
    """Advice only. Do not transmit the question or infer why a model did not respond."""
    if any("没有启动" in r["stage"] for r in records):
        return "未作答的原题不重发。查已知论文与本机结果，不能推断拒答原因或把未回答当作没有证据。"
    if len(checks) > 1:
        return "各题分别核实，勿合并发送或成批重投。先查重，只补一项能改变判断的公开证据。"
    if records:
        return "先核已有原题和出处，不重发。网页进度、成稿、归本和原件结论分别核对。"
    return "先查重。说明用途、期间、出处、缺的比较和反例。查不到留空。个人资料留在本机。"


def paper_review(topic, records, seed=ROOTS[-1] / "literature-learning/learning-seed.json"):
    """Bounded, offline reading leads. Never use the question as a public prompt."""
    q = unicodedata.normalize("NFKC", topic).casefold()
    live = {r.get("slot") for r in records}
    checks = []
    ids = set()
    direct = set()
    for key, (label, pat, ask, control, pids) in PAPER_TASKS.items():
        if (
            key == "volatility"
            and any(c["focus"] == "vol_forecast" for c in checks)
            and not re.search("调仓|减仓|管理|仓位|cederburg|moreira", q)
        ):
            continue
        if (
            key in live
            or re.search(pat, q)
            or (key == "spread" and re.search(r"(?<![a-z])erp(?![a-z])", q))
        ):
            ids.update(pids)
            checks.append(dict(focus=key, label=label, ask=ask, compare=control))
    result = dict(
        checks=checks,
        literature=[],
        next_step="先沿同题记录查已交付或在途资料，勿重投。"
        if records
        else "先查既有登记和原件。没有命中不表示没有旧题。",
        required="先找原研究、较新复验和最强反例。核对发表和修订、页表行列、比较对象、数字单位与当时可知条件。仅摘要则保留缺项。",
    )
    try:
        if seed.resolve() != seed or seed.stat().st_size > 2000000:
            raise ValueError
        papers = json.loads(seed.read_text())["papers"]
        if not isinstance(papers, list):
            raise ValueError
        seen = set()
        for r in papers:
            if r.get("publication_kind") != "journalArticle" or not r.get("doi"):
                continue
            title = r["title"]
            doi = r["doi"].lower()
            if r.get("id") not in ids and doi not in q and title.casefold() not in q:
                continue
            if (
                not re.fullmatch(r"10\.\d{4,9}/[a-z0-9._()/-]{1,130}", doi)
                or not re.fullmatch(r"[A-Za-z0-9 ,.:?'()&–—\-]{5,180}", title)
                or type(r.get("year")) is not int
                or not 1800 <= r["year"] <= dt.date.today().year
            ):
                raise ValueError
            if doi in q or title.casefold() in q:
                direct.add(r["id"])
            ids.discard(r["id"])
            if doi in seen:
                continue
            seen.add(doi)
            at = dt.date.fromisoformat(r["checked_at"])
            if at > dt.date.today():
                raise ValueError
            result["literature"].append(
                dict(
                    title=title,
                    year=r["year"],
                    doi=doi,
                    checked=at.isoformat(),
                    scope="原目录仅核到摘要"
                    if "摘要" in r.get("reading_level", "")
                    else "阅读范围回论文库核实",
                )
            )
        if ids:
            raise ValueError
        for key, (label, _, ask, control, pids) in PAPER_TASKS.items():
            if direct.intersection(pids) and all(c["focus"] != key for c in checks):
                checks.append(dict(focus=key, label=label, ask=ask, compare=control))
        result["literature"] = result["literature"][:6]
    except (OSError, ValueError, KeyError, AttributeError, TypeError, RuntimeError):
        result.update(
            literature=[], warning="本机论文目录或对应条目待核。请回原目录查，不能判定无研究。"
        )
    result["question_review"] = question_review(checks, records)
    return result


def show_paper_review(review):
    print("论文核查，以下是待查问题和本机比较办法，不能当成已验证结果。")
    print(review["next_step"])
    print(review["question_review"])
    if review.get("warning"):
        print(review["warning"])
    for r in review["literature"]:
        print(" ", r["year"], r["title"], "https://doi.org/" + r["doi"], r["scope"], r["checked"])
    for row in review["checks"]:
        print(" ", row["label"], row["ask"])
        print("  本机复核", row["compare"])
    print(review["required"])


def topic_words(topic):
    """Keep explicit securities and dates. Expand only unambiguous finance phrases."""
    if not topic:
        return topic
    q = unicodedata.normalize("NFKC", topic)
    if re.search(r"企业管理|企业资源计划|企业软件|进销存|[eE][rR][pP].{0,3}软件", q):
        q = re.sub(r"(?i)(?<![a-z])erp(?![a-z])", " ", q)
    q = re.sub(r"(?i)(?<=[a-z])erp|erp(?=[a-z])", " ", q)
    if re.search(r"(?:成分股|股票|个股).{0,8}站[上在].{0,12}(?:均价|均线).{0,6}(?:比例|占比)", q):
        q += " 市场宽度"
    if re.search(
        r"(?:分析师|机构).{0,8}(?:上调|下调|调高|调低).{0,8}(?:每股盈利|盈利|利润|业绩|EPS)",
        q,
        re.I,
    ):
        q += " 盈利预期修订"
    if re.search(r"科技(?:行业|板块|股)?(?:的)?盈利(?:预期|修订|预测|调整|变化)", q):
        q += " 科技盈利"
    if (
        re.search(
            r"^(?:请|帮我|接续|继续|看看|验证|核对|查一下|研究|复核|上次的?|上一次的?|这次的?| )*"
            r"(?:周末|大盘|股市|市场|股票市场)?(?:的)?风险预警",
            q,
        )
        and re.search(r"验证|研究|增量|复核|接续|深研|论文|进度", q)
        and not re.search(r"宽度|波动|利差|信贷|估值|成交量", q)
    ):
        q += " 市场宽度 波动预测"
    return q


def search(topic, notes=(), book="宏观模型", papers=False, *, overview=False):
    topic = topic_words(topic)
    try:
        if INDEX.is_symlink() or INDEX.stat().st_size > 2_000_000:
            raise ValueError
        data = lookup(json.loads(INDEX.read_text()), topic, notes, book)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        data = {"state": "核对记录不可读，需查原本", "matches": []}
    if topic:
        pinned = {}
        records = prior_work(topic, book, pinned=pinned, overview=overview)
        if records:
            studies, warning = local_studies(pinned)
            if studies:
                data["local_studies"] = sorted(studies, key=lambda r: r["date"], reverse=True)
            if warning:
                data["library_warning"] = "本机报告缺失或版本变化，先核研究库"
            data["prior_work"] = records
            if not data["matches"] and data["state"] == "未命中，查原本":
                data["state"] = "有同题记录，尚未匹配已核原文。核对本机研究库和原会话，勿重投"
        study = papers or re.search(r"论文|学术|文献|复现|复验|原表|研究方法", topic)
        if study and book == "宏观模型":
            data["paper_review"] = paper_review(topic, records)
    return data


def main():
    p = argparse.ArgumentParser(
        description="按主题或笔记原名找回本机核过的公开原文。不联网、不改本。"
    )
    p.add_argument("topic", nargs="?")
    p.add_argument("--note", action="append", default=[], help="书内来源的完整原名，可重复指定")
    p.add_argument("--book", default="宏观模型")
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--papers",
        action="store_true",
        help="补查本机论文目录，列出可推翻观点的证据和要做的对照，不自动外发",
    )
    args = p.parse_args()
    if args.papers and args.note:
        p.error("论文查询只用主题。按笔记原名查出处请单独使用 --note。")
    if bool(args.note) == bool(args.topic):
        p.error("用主题或 --note 原名查询，两者选一。")
    data = search(args.topic, args.note, args.book, args.papers)
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        if data.get("local_studies"):
            print("可在本机研究库按标题查看。与谷歌成稿分开，只限本机。")
            for row in data["local_studies"]:
                print(" ", row["date"], row["title"])
        if data.get("library_warning"):
            print(data["library_warning"])
        print(data["state"])
        if data.get("prior_work"):
            print("同题旧记录，非实时进度。先核原会话，勿重复提交。")
            for job in data["prior_work"]:
                print(job.get("topic", ""), job.get("checked", ""), job["stage"])
                if receipt := job.get("saved"):
                    print("   已核对本机版本，采用来源", receipt["references"], "条。原文另核。")
        for r in data["matches"]:
            print(r["source"], r["checked"] if r["checked"] not in r["source"] else "")
            print(r["scope"])
            for ref in r["refs"]:
                print(" ", ref["at"], ref["url"])
        if "paper_review" in data:
            show_paper_review(data["paper_review"])
    return 0 if data["matches"] and not data.get("unresolved") else 2


if __name__ == "__main__":
    sys.exit(main())
