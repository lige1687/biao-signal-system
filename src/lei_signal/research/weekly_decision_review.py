"""Read-only by default. Attach manual checks to actual first answers, never to a rehearsal.

No copy of a conversation, user plan or response time estimate is required. This
records explicit observations, not evidence of what a user thought or proof of
independent authorship. Nothing here promotes a goal or changes a trading rule.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime

from . import weekly_decision_record as record

QUESTIONS = ("choice", "opportunity", "risk", "comparison", "objection", "recheck")
REVIEW = (*QUESTIONS, "facts_checked", "independent", "major_error")
FEEDBACK = ("needed_search", "needed_explanation", "clear_choice", "knows_when", "within_ten")
FIELDS = {"review": REVIEW, "feedback": FEEDBACK, "absence": ("asked",)}


def _entry(kind, week, topic, answers, values, stamp):
    record._check(stamp.utcoffset() is not None, "需要带时区的时间")
    record._check(
        isinstance(values, dict)
        and values
        and set(values) <= set(FIELDS[kind])
        and (kind == "feedback" or set(values) == set(FIELDS[kind]))
        and all(type(value) is bool for value in values.values()),
        "只填已确认的是非项，逐答复核须完整，使用感受没提到的就留空",
    )
    if kind == "absence":
        record._check(
            "first" not in answers[topic] and week < str(stamp.astimezone(record.SH).date()),
            "只能在周末结束后说明缺答",
        )
        topics = ()
    else:
        topics = tuple(record.TOPICS) if kind == "feedback" else (topic,)
    refs = {}
    for key in topics:
        doc = answers[key].get("first")
        record._check(
            doc and datetime.fromisoformat(doc["recorded"]) <= stamp,
            "需要先有相应首答，一周反馈须三题都已留存",
        )
        refs[key] = doc["digest"]
    if kind == "review" and values["independent"]:
        record._check("counter" in answers[topic], "没有留存独立反例")
    return dict(
        kind=kind, week=week, topic=topic, refs=refs, values=values, recorded=stamp.isoformat()
    )


def _answers(root, week):
    return {topic: record._read(root, week, topic) for topic in record.TOPICS}


def _folder(root, week, topic, kind):
    return root / week / (topic or "week") / kind


def _read(root, week, topic, kind, answers, now):
    values = {key: set() for key in FIELDS[kind]}
    for path in _folder(root, week, topic, kind).glob("*.json"):
        doc = json.loads(path.read_bytes())
        stamp = datetime.fromisoformat(doc["recorded"])
        item = _entry(kind, week, topic, answers, doc["values"], stamp)
        record._check(
            doc == item and path.stem == record._digest(item) and stamp <= now,
            "复核记录或时间有变，请对照原答",
        )
        for key, value in doc["values"].items():
            values[key].add(value)
    if kind == "review":
        # Later objections remain visible. A material error cannot be voted away.
        return {
            key: (any(v) if key == "major_error" else all(v)) if v else None
            for key, v in values.items()
        }
    return {key: next(iter(v)) if len(v) == 1 else None for key, v in values.items()}, [
        key for key, v in values.items() if len(v) > 1
    ]


def append(root, week, topic, kind, values, now):
    record._check(week in record.WEEKS and kind in FIELDS, "试用周日或记录类型有误")
    record._check(
        topic is None if kind == "feedback" else topic in record.TOPICS, "核对本题或整周反馈"
    )
    answers = _answers(root, week)
    doc = _entry(kind, week, topic, answers, values, now)
    folder = _folder(root, week, topic, kind)
    _read(root, week, topic, kind, answers, now)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (record._digest(doc) + ".json")
    with path.open("x", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    record._check(json.loads(path.read_bytes()) == doc, "复核记录写后核对有误")
    return path.stem


def status(root, now):
    record._check(now.utcoffset() is not None, "需要带时区的时间")
    today = now.astimezone(record.SH).date()
    weeks = []
    for week in record.WEEKS:
        answers = _answers(root, week)
        rows = []
        for topic, items in answers.items():
            check = _read(root, week, topic, "review", answers, now)
            absent, conflict = _read(root, week, topic, "absence", answers, now)
            if "first" in items:
                label = "已复核" if check["major_error"] is not None else "已留首答待核"
            elif week < str(today):
                label = {False: "未问", True: "缺答", None: "未留首答，原因待核"}[absent["asked"]]
            else:
                label = "本周待记录" if (date.fromisoformat(week) - today).days <= 1 else "未到周末"
            clear = all(check[q] for q in QUESTIONS) if check["major_error"] is not None else None
            rows.append(
                dict(topic=topic, status=label, clear=clear, checks=check, conflicts=conflict)
            )
        feedback, conflicts = _read(root, week, None, "feedback", answers, now)
        smooth = None
        if None not in feedback.values():
            smooth = (
                not feedback["needed_search"]
                and not feedback["needed_explanation"]
                and feedback["clear_choice"]
                and feedback["knows_when"]
                and feedback["within_ten"]
            )
        state = "待反馈" if all("first" in a for a in answers.values()) else "未齐三答"
        if conflicts:
            state = "反馈冲突待核"
        elif smooth is not None:
            state = "反馈完整"
        elif any(v is not None for v in feedback.values()):
            state = "部分反馈"
        weeks.append(
            dict(
                week=week,
                answers=rows,
                feedback=feedback,
                feedback_status=state,
                conflicts=conflicts,
                smooth=smooth,
            )
        )
    rows = [r for w in weeks for r in w["answers"]]
    checked = [r for r in rows if r["clear"] is not None]
    return dict(
        weeks=weeks,
        planned=len(rows),
        reviewed=len(checked),
        clear=sum(r["clear"] for r in checked),
        verified_sources=sum(r["checks"]["facts_checked"] for r in checked),
        independent=sum(r["checks"]["independent"] for r in checked),
        material_errors=sum(r["checks"]["major_error"] for r in checked),
        known_weeks=sum(w["smooth"] is not None for w in weeks),
        smooth_weeks=sum(w["smooth"] is True for w in weeks),
    )


def main():
    parser = argparse.ArgumentParser(description="四周使用记录。未问、缺答、未反馈、未到期分开看")
    parser.add_argument("action", choices=["status", *FIELDS])
    parser.add_argument("--week", choices=record.WEEKS)
    parser.add_argument("--topic", choices=record.TOPICS)
    args = parser.parse_args()
    if args.action == "status":
        print(
            json.dumps(status(record.BASE, datetime.now(record.SH)), ensure_ascii=False, indent=2)
        )
        return
    if not args.week:
        parser.error("请指明试用周末")
    values = json.load(sys.stdin)
    print(append(record.BASE, args.week, args.topic, args.action, values, datetime.now(record.SH)))


if __name__ == "__main__":
    main()
