"""Read public links by purpose. A source listing is never an investment authorization.

No network requests, automatic subscriptions, or disclosure of approval notes.
Topic links come from a pinned report or from the existing source directories.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from .research_topics import CONFIG, _uniq, topics

ALL = "复盘资料来源"
_TOPICS = ("换股公告来源", "研究方法来源", "基金季报来源")
_NAME = re.compile(r"查来源[ :：]+([\w·&（）()\u4e00-\u9fff -]{3,72})")
_SOURCE_ASK = re.compile(
    r"(?:这轮|本轮|这次)?(?:复盘|研究和信息|研究与信息|研究及信息|研究|信息)(?:的)?(?:有哪些|查哪些|能查哪些|有啥|看哪些)?(?:一手|资料|信息|研究)?来源(?:有哪些|有什么(?:新的)?|从哪里查|在哪查|有新的?吗|的?拓展|有什么进展)?"
)
_FIND = r"(?:原文|来源|出处|一手资料|研究来源|资料来源|公告来源|原始公告|资料|一手来源)"
_LINK_ASK = re.compile(
    r"(?P<topic>(?:科创(?:50|五十))?换股(?:公告)?|(?:易方达)?基金季报|研究方法)"
    rf"(?:的)?(?:去哪里找|在哪看|有哪些|有什么)?{_FIND}"
    r"(?:呢|有哪些|在哪里|在哪|从哪来|在哪里看|在哪看|哪里找|去哪查|去哪看|哪里查|在哪查|在哪里查|怎么查|是哪里看的)?"
)
_SCOPE = "仅供找原始资料。列入目录、等待审核和研究获准使用是三件事。没有据此开通订阅或改变买卖。"
_BAD = (ValueError, KeyError, AttributeError, IndexError, TypeError, OSError, ImportError)


def origin_question(text):
    """Only explicit reference questions may consult the public source directories."""
    text = unicodedata.normalize("NFKC", text).strip().rstrip("?!。.！")
    if match := _NAME.fullmatch(text):
        name = match[1].strip()
        if re.search(r"我[的在]|持仓|账户|批准|许可|订阅|付费|买入|卖出|删除|添加|提醒|关注", name):
            return None
        return "查来源 " + name
    term = re.sub(r"\s+", "", text)
    term = re.sub(r"^(?:看看|看下|查下|查一下|帮我查下)", "", term)
    if term in (ALL, *_TOPICS):
        return term
    if _SOURCE_ASK.fullmatch(term) or term in {
        "一手资料去哪查",
        "本轮一手资料",
        "这轮复盘的依据在哪",
    }:
        return ALL
    if match := _LINK_ASK.fullmatch(term):
        title = match["topic"]
        return (
            "基金季报来源"
            if "季报" in title
            else "研究方法来源"
            if "研究" in title
            else "换股公告来源"
        )
    return None


def selector(label):
    return bool(
        label
        and (
            label in (ALL, *_TOPICS)
            or (label.startswith("查来源 ") and origin_question(label) == label)
        )
    )


def _checked_json(root, rel):
    path = root / rel
    if path.resolve() != path or path.stat().st_size > 4_000_000:
        raise ValueError("来源目录位置或大小异常。")
    return json.loads(path.read_bytes(), object_pairs_hook=_uniq)


def _directory(root):
    from lei_signal.api.intake_staging import PENDING_REVIEW_REL_PATH
    from lei_signal.api.trusted_sources import SOURCES_REL_PATH

    # Read the two public arrays only. Raw decision notes, user questions and
    # the rest of the staging document must not go into the assistant reply.
    def stamp(path):
        s = path.stat()
        return (s.st_ino, s.st_size, s.st_mtime_ns)

    paths = [root / k for k in (SOURCES_REL_PATH, PENDING_REVIEW_REL_PATH)]
    before = list(map(stamp, paths))
    accepted = _checked_json(root, SOURCES_REL_PATH)["sources"]
    pending = _checked_json(root, PENDING_REVIEW_REL_PATH)["pending_sources"]
    if (
        not isinstance(accepted, list)
        or not isinstance(pending, list)
        or before != list(map(stamp, paths))
    ):
        raise ValueError("资料目录变化，需重新核对。")
    rows = [("listed", row) for row in accepted]
    for p in pending:
        row = p["item"]
        if (
            p.get("status") != "pending_user_approval"
            or row["id"] != p["id"]
            or row["name"] != p["name"]
        ):
            raise ValueError("待审来源与原题名不符。")
        rows.append(("pending_review", row))
    return rows


def _link(url, host=None):
    from lei_signal.api.research_intake import _is_valid_public_https_url

    if not _is_valid_public_https_url(url):
        raise ValueError("缺少可核实的公开网址。")
    parsed = urlsplit(url)
    if (
        parsed.query
        or parsed.fragment
        or parsed.port
        or "\\" in url
        or any(ord(c) < 32 for c in url)
        or host
        and parsed.hostname != host
    ):
        raise ValueError("公开原文位置有变化。")
    return url


def _fold(name):
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


def _entry(directory, item, today):
    name = item.get("exact_name")
    if name:
        selected = [(k, r) for k, r in directory if _fold(r["name"]) == _fold(name)]
    else:
        selected = [(k, r) for k, r in directory if r["id"] == item["directory_id"]]
    ((status, row),) = selected
    if (
        row["cost_tier"] != "free"
        or row["tier"] not in {"S", "A", "B"}
        or row["outcome_tag"] == "warning"
        or row.get("category") == "pitfall_watch"
        or sum(r["id"] == row["id"] for _, r in directory) != 1
    ):
        raise ValueError("只返回可单独核对的免费公开来源。")
    field = item.get("section", "url")
    if field not in {"url", "secondary_url"}:
        raise ValueError("只读取公开的网址字段。")
    url = _link(row[field], item.get("host"))
    if item.get("url_sha256") and hashlib.sha256(url.encode()).hexdigest() != item["url_sha256"]:
        raise ValueError("指定原件与已核对的版本不对应。")
    traces = [
        t
        for t in row["traces"]
        if t.get("date")
        and date.fromisoformat(t["date"]) <= today
        and (field == "url" or t.get("url") == url)
    ]
    recent = max(traces, key=lambda t: t["date"])
    out = dict(
        name=row["name"],
        url=url,
        status=status,
        status_cn="已在来源目录" if status == "listed" else "待审，未列入正式目录",
        checked_on=recent["date"],
        use_cn=item.get("use_cn", "按完整名称找到公开资料入口，使用前核原文日期。"),
    )
    if field == "secondary_url":
        out["evidence_cn"] = recent["summary"]
    return out


def _announcement(root, item, document, today):
    ref = topics(root)[item["report_topic"]]
    doc = document(root, ref)
    contents = (root / doc["name"]).read_bytes()
    if hashlib.sha256(contents).hexdigest() != doc["sha256"]:
        raise ValueError("报告发生变化。")
    title = item["anchor"]
    (url,) = re.findall(r"\[" + re.escape(title) + r"\]\((https://[^\s)]+)\)", contents.decode())
    issued = date.fromisoformat(item["published_on"])
    if not issued <= date.fromisoformat(ref["observed_through"]) <= today:
        raise ValueError("公告日期和观察日期不一致。")
    return dict(
        name=title,
        url=_link(url, item["host"]),
        status="cited",
        status_cn="已核对登记报告中的引用，未重新下载",
        published_on=issued.isoformat(),
        use_cn=item["use_cn"],
    )


def read_origins(label, root, now, document):
    root = Path(root).resolve()
    data = dict(search_scope="followup", query=label, as_of={"checked_at": now.isoformat()})
    out = dict(
        view="research_search",
        available=False,
        research_use_only=True,
        data=data,
        limitations=[_SCOPE],
    )
    try:
        if label.startswith("查来源 "):
            targets = [dict(subject=label, exact_name=label[4:])]
        else:
            entries = _checked_json(root, CONFIG)["origins"]
            subjects = {i["subject"] for i in entries}
            if (
                not isinstance(entries, list)
                or len(subjects) != len(entries)
                or not subjects.issubset(_TOPICS)
            ):
                raise ValueError("本轮来源无法唯一确认。")
            targets = [i for i in entries if label in (i["subject"], ALL)]
        if not targets:
            raise ValueError("来源范围不明。")
    except _BAD:
        out["limitations"].append("来源范围未核实，保留缺口。")
        return out
    links = []
    missing = []
    directory = None
    for item in targets:
        try:
            if "report_topic" in item:
                row = _announcement(root, item, document, now.date())
            else:
                if directory is None:
                    directory = _directory(root)
                row = _entry(directory, item, now.date())
            links.append({"subject": item["subject"], **row})
            if item.get("lead_note_cn"):
                out["limitations"].append(item["lead_note_cn"])
        except _BAD:
            missing.append(item["subject"])
    if missing:
        out["limitations"].append("资料未能唯一核对，或缺少可用的免费原件。未按近似名称代选。")
    if links:
        data.update(
            status="partial" if missing else "available",
            facts=dict(subject=label, research_use_only=True, origins=links, unverified=missing),
            sources=[r["url"] for r in links],
        )
        out["available"] = True
    return out


def normalize_origins(raw, label, root, document):
    now = datetime.fromisoformat(raw["data"]["as_of"]["checked_at"])
    if now.utcoffset() is None or raw != read_origins(label, root, now, document):
        raise ValueError("原文位置、出处或待审状态已变化，请重新核对。")
    if not raw["available"]:
        return dict(
            status="unavailable", facts={}, sources=[], as_of={}, limitations=raw["limitations"]
        )
    return {
        **{k: raw["data"][k] for k in ("status", "facts", "as_of", "sources")},
        "limitations": raw["limitations"],
    }
