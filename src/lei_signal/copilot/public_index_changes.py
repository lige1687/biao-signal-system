"""Read the published price comparisons only. Never grant general research access."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .research_topics import ROOT, scenarios, topics

# Explicit approval of the exact public sections below, independently of a
# research report's status, permissions, watch list and private attachments.
# Updating the registry alone cannot expose a new report over public_question.
_CN = "科创50换股"
_US = "纳斯达克100换股"
_PUBLIC = {
    _CN: (
        "7f85152d685bb587d59c7b9889c168c08f3e45378fc1f34b25a917a9d52ca940",
        "2026-12-11", "2026-12-14T15:00:00+08:00", "2026-11-27",
        "https://www.sse.com.cn/market/sseindex/diclosure/c/c_20261127_10839235.shtml",
        "https://github.com/shansb/cn-market-data-archive/commit/85fc7490b01",
    ),
    _US: (
        "b5c79a898d5ff979de75c5b7df00c3974b425aa9b860fbe1b14bf4dd9afc7a91",
        "2026-12-18", "2026-12-21T16:00:00-05:00", "2026-12-11",
        "https://www.nasdaq.com/press-release/nasdaq-announces-annual-reconstitution-nasdaq-100-indexr-2026-12-12",
        "https://api.nasdaq.com/api/quote/list-type/nasdaq100",
    ),
}
_BAD = (ValueError, TypeError, KeyError, IndexError, AssertionError, AttributeError, OSError)


def public_indices(request, guide):
    """Re-derive the exact scope from the original utterance, including follow-ups."""
    if ("known_at" in request or guide.get("research_review") or guide.get("public_plan")
            or [r.get("id") for r in guide.get("routes", [])] != ["research-search"]):
        return ()
    question, prior = request["question"], request.get("previous_question")
    subjects = []
    for need in guide.get("needs", []):
        text = need["text"]
        options = scenarios(text, question, prior)
        if (not options or options != need.get("read_scenarios")
                or need.get("candidate_ids") != ["research-search"]
                or need.get("status") != "candidates" or need.get("other_candidates")
                or need.get("read_action") == "do_not_call"):
            return ()
        for part in options:
            label = part["query"]
            if label == "换股公告来源" and "科创" in text:
                label = _CN
            if label not in _PUBLIC or part["research_scope"] != "followup":
                return ()
            if label not in subjects:
                subjects.append(label)
    return tuple(subjects)


def _counts(value):
    match = re.fullmatch(r"(\d+)只，共(\d+)只", value)
    if not match or not 0 <= int(match[1]) <= int(match[2]) or int(match[2]) == 0:
        raise ValueError("站上均线的只数或可计算总数不明。")
    return {"above": int(match[1]), "eligible": int(match[2])}


def _table(text, actual):
    """Always expose the eligible count. An ineligible newcomer is never counted as a miss."""
    rows = []
    for line in text.splitlines():
        match = re.match(r"^\|(20|50|200)个交易日\|", line)
        if not match:
            continue
        cells = line.strip("|").split("|")
        if len(cells) != (6 if actual else 4):
            raise ValueError("名单对照表的口径变化。")
        item = dict(sessions=int(match[1]), prior=_counts(cells[1]),
                    same_prices=_counts(cells[2]), membership_change_cn=cells[-2 if actual else -1])
        if actual:
            item.update(first_close=_counts(cells[3]), price_change_cn=cells[-1])
        rows.append(item)
    if [r["sessions"] for r in rows] != [20, 50, 200]:
        raise ValueError("缺少已核验的均线期限。")
    return rows


def _one(label, now, root):
    from .research_followup import read_followup, normalize_followup

    digest, through, first, announced, notice, members = _PUBLIC[label]
    spec = topics(root)[label]
    if (spec["reader"] != "event" or spec["observed_through"] != through
            or spec["event"]["earliest_at"] != first or spec["event"]["announced_on"] != announced):
        raise ValueError("公告日、对照日或首日收盘不符。")
    raw = read_followup(label, root=root, now=now)
    record = normalize_followup(raw, {"query": label}, root=root)
    facts = record["facts"]
    actual = facts["observation_state"] == "report_received"
    doc = facts["event_report"] if actual else facts["report"]
    if (facts["observation_state"] not in {"waiting", "evidence_required", "report_received"}
            or notice not in record["sources"] or doc["sha256"] != digest):
        raise ValueError("尚无对应的公开对照。")
    data = (root / doc["name"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("记录已变化。")
    text = data.decode("utf-8")
    if not all(f"]({link})" in text for link in (notice, members)):
        raise ValueError("缺少公告或成分原件。")
    limits = ["只用来分清名单与价格的影响。收盘须严格高于均价，各期限能计算的股票总数可能变化。不能推出买卖或账户收益。"]
    if actual:
        limits.append("首日成分取自当日存档副本，事后才补核价格及名单。")
    else:
        limits.append("同价换股只是假设。即使已过预计收盘时刻，也须核对当天的实际名单与收盘。")
    return {
        "tool": "research-search", "status": "available" if actual else "partial",
        "facts": {
            "subject": label, "research_use_only": True, "observation_state": facts["observation_state"],
            "summary_cn": doc["excerpt"].replace("**", ""), "comparison": _table(text, actual),
        },
        "as_of": {
            "checked_at": now.isoformat(), "announced_on": announced, "prior_close": through,
            "first_close_at": first,
            "first_close_beijing": datetime.fromisoformat(first).astimezone(ZoneInfo("Asia/Shanghai")).isoformat(),
            "observed_through": doc["observed_through"], "recorded_at": doc["registered_at"],
        },
        "sources": [notice, members], "limitations": limits,
    }


def read_comparisons(question, subjects, *, now=None, root=ROOT):
    now = now or datetime.now(timezone.utc)
    records, gaps = [], []
    for label in subjects:
        try:
            record = _one(label, now, root)
        except _BAD:
            reason = "本次名单、公告或收盘对照未能逐项核实，未引用旧结论。"
        else:
            records.append(record)
            if record["status"] == "available":
                continue
            reason = ("尚未到新名单首个收盘，只能对照换股前的价格。"
                      if record["facts"]["observation_state"] == "waiting"
                      else "已到首个收盘时间，仍缺已核实的新名单与收盘对照。")
        gaps.append({"text": label, "status": "partial", "reason": reason})
    return {
        "question": question, "status": "partial" if gaps else "complete",
        "research_use_only": True, "research_evidence": records, "evidence": [],
        "distinct_calls": len(subjects), "open_needs": gaps,
        "next": "分别说清原名单、股价固定只换名单、首日实际收盘。公告不能证明首日结果。只供研究。",
    }
