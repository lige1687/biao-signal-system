"""Local, append-only first responses for the four approved review weekends.

No data fetch, agent call, grading, notification, personal plan or trading. One
Sunday slot covers the Beijing weekend. Recording does not prove independent
contexts, source quality, delivery, timeliness of publication or user feedback.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from lei_signal.market_context.observation_sessions import MarketClock

SH = ZoneInfo("Asia/Shanghai")
WEEKS = ("2026-12-27", "2027-01-03", "2027-01-10", "2027-01-17")
TOPICS = {"broad": ("CN", "US"), "nasdaq": ("US",), "semiconductor": ("CN",)}
ARMS = ("price", "full", "counter", "first")
BASE = (
    Path(__file__).resolve().parents[3]
    / "docs/experiments/raw"
    / "same-count-risk-review-2026-12-22/forward/answers"
)


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _week(now):
    _check(now.tzinfo is not None, "需要带时区的时间")
    today = now.astimezone(SH).date()
    key = str(today + timedelta(days=6 - today.weekday()))
    _check(today.weekday() in (5, 6) and key in WEEKS, "不在试用周末，不能事后补交")
    return key


def _digest(item):
    raw = json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def _validate(payload, topic, arm, stamp):
    base = {"model", "cutoff", "sources", "text"}
    _check(
        isinstance(payload, dict)
        and set(payload) == (base | ({"judgments"} if arm in ("price", "full") else set())),
        "只记模型、截止时间、来源、回答原文和两组判断",
    )
    _check(
        all(isinstance(payload[k], str) and payload[k].strip() for k in base), "来源及原文不能为空"
    )
    cutoff = datetime.fromisoformat(payload["cutoff"])
    _check(cutoff.tzinfo is not None and cutoff <= stamp, "资料截止时间不明或在记录之后")
    if arm in ("price", "full"):
        judgments = payload["judgments"]
        _check(
            isinstance(judgments, dict) and set(judgments) == set(TOPICS[topic]),
            "大盘两地分开，缺失的判断也要保留",
        )
        for row in judgments.values():
            _check(
                isinstance(row, dict)
                and set(row) == {"product", "risk", "gain"}
                and isinstance(row["product"], str)
                and row["product"].strip()
                and row["risk"] in ("提醒", "不提醒", "未判")
                and row["gain"] in ("盈利", "未盈利", "未判"),
                "写清标的、风险与盈利判断，缺失填未判",
            )


def _read(root, week, topic):
    records = {}
    for arm in ARMS:
        f = root / week / topic / (arm + ".json")
        if not f.exists():
            continue
        doc = json.loads(f.read_bytes())
        stamp = datetime.fromisoformat(doc["recorded"])
        _check(
            _week(stamp) == week
            and (doc["topic"], doc["arm"]) == (topic, arm)
            and doc["digest"] == _digest({k: v for k, v in doc.items() if k != "digest"}),
            "记录身份或内容有变，需要核对",
        )
        _validate(doc["payload"], topic, arm, stamp)
        records[arm] = doc
    if "first" in records:
        _check(
            records["first"]["inputs"]
            == {k: v["digest"] for k, v in records.items() if k != "first"},
            "首答之前的资料已发生改变",
        )
    return records


def _comparability(records):
    if "full" not in records or "price" not in records:
        return False
    a, b = (records[arm]["payload"] for arm in ("price", "full"))
    return (
        a["model"] == b["model"]
        and datetime.fromisoformat(a["cutoff"]) == datetime.fromisoformat(b["cutoff"])
        and all(
            a["judgments"][m]["product"] == b["judgments"][m]["product"] for m in a["judgments"]
        )
    )


def _append(root, topic, arm, payload, now):
    week = _week(now)
    _check(topic in TOPICS and arm in ARMS, "未登记的题目或答复")
    _validate(payload, topic, arm, now)
    target = root / week / topic
    target.mkdir(parents=True, exist_ok=True)
    # Serialize writers without altering earlier answers or leaving stale lock files.
    import fcntl

    with (target / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = _read(root, week, topic)
        _check("first" not in existing and arm not in existing, "已留首次答复，不能补填或覆盖")
        _check(
            all(datetime.fromisoformat(doc["recorded"]) <= now for doc in existing.values()),
            "时间顺序冲突",
        )
        starts = {}
        for market in TOPICS[topic]:
            try:
                starts[market] = MarketClock(market, now).first_after(now)
            except ValueError:
                starts[market] = None  # Never guess an unconfirmed holiday.
        doc = dict(
            week=week,
            topic=topic,
            arm=arm,
            recorded=now.isoformat(),
            payload=payload,
            next_close=starts,
            inputs={k: v["digest"] for k, v in existing.items()} if arm == "first" else {},
        )
        doc["digest"] = _digest(doc)
        with (target / (arm + ".json")).open("x", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        _check(_read(root, week, topic)[arm] == doc, "首答写后核对有误")
        return doc["digest"]


def status(root, now):
    rows = []
    for week in WEEKS:
        for topic in TOPICS:
            items = _read(root, week, topic)
            missing = [k for k in ARMS if k not in items]
            if "first" in items:
                stage = "首答已存，待核" if not missing else "首答已存，资料不全"
            elif week < str(now.astimezone(SH).date()):
                stage = "缺首答"
            else:
                stage = "待记录"
            rows.append(
                dict(
                    week=week,
                    topic=topic,
                    status=stage,
                    missing=missing,
                    same_model_cutoff_product=_comparability(items),
                    next_close=items["first"]["next_close"] if "first" in items else None,
                )
            )
    return rows


def main():
    parser = argparse.ArgumentParser(description="只存首次答复，未到、缺答、待核分开列")
    parser.add_argument("action", choices=["status", "record"])
    parser.add_argument("--topic", choices=TOPICS)
    parser.add_argument("--arm", choices=ARMS)
    args = parser.parse_args()
    if args.action == "status":
        print(json.dumps(status(BASE, datetime.now(SH)), ensure_ascii=False, indent=2))
        return
    if not args.topic or not args.arm:
        parser.error("留底需要题目和答复类型")
    payload = json.load(sys.stdin)
    print(_append(BASE, args.topic, args.arm, payload, datetime.now(SH)))


if __name__ == "__main__":
    main()
