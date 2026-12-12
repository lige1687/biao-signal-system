"""Reconcile the idea catalogue with current checks without rewriting its history."""

from __future__ import annotations

import json
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path

from .trusted_sources import TrustedSourcesDataError

_READY = {"免费现成可算", "系统已有存档待检验"}
_LABELS = {
    "reported": "已有原报告，先查原结论和限制，不重复开题。",
    "report_pending": "有完成记录，原报告或版本待核，暂不重做。",
    "active": "已经有相近的工作在做，先核对进度。",
    "blocked": "与已有研究重复或未通过核对，暂缓。",
    "incomplete": "查重资料未核全，暂缓。",
    "compare": "已有相近研究，只核对新问题和旧结果的差别。",
    "difference": "旧记录写过差异，先复核差异是否仍成立，暂不开题。",
    "check": "暂未发现相同题目，先核对资料和研究范围。",
    "data": "尚缺资料，暂缓。",
}


def _unique(pairs):
    data = dict(pairs)
    if len(pairs) != len(data):
        raise ValueError("同一项有多份记录。")
    return data


def _registry(root):
    path = root / "docs/experiments/registry.json"
    try:
        if path.resolve() != path or path.stat().st_size > 8_000_000:
            return None
        entries = json.loads(path.read_bytes(), object_pairs_hook=_unique)["entries"]
        return entries if isinstance(entries, dict) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _matches(root, entries, name):
    if not re.fullmatch(r"docs/experiments/[a-zA-Z0-9_-]+\.md", name):
        return False
    meta = entries.get(name)
    if not isinstance(meta, dict) or meta.get("execution_status") != "completed":
        return False
    path = root / name
    try:
        if path.resolve() != path or path.stat().st_size > 2_000_000 or not path.is_file():
            return False
        digest = sha256(path.read_bytes()).hexdigest()
        return (
            meta.get("report_sha256", meta.get("sha256")) == digest
            and meta.get("sha256", digest) == digest
        )
    except OSError:
        return False


def _check_difference(item, check):
    # A prior exception is only a reason to recheck the original comparison.
    # A new conflicting study must never inherit the exception.
    original = item.get("preflight_matched_anti_patterns")
    return bool(
        item.get("preflight_verdict") == "BLOCK_DUPLICATE"
        and str(item.get("preflight_override_reason") or "").strip()
        and original
        and original == check.get("matched_anti_patterns")
    )


def review_pool(candidates, base: Path, vet):
    """Only registered entries are eligible for review. No registration or launch."""
    root = base.resolve()
    entries = _registry(root)
    counts = Counter(item["id"] for item in candidates)
    if any(n != 1 for n in counts.values()):
        raise TrustedSourcesDataError("研究目录有重名编号，请先核对。")
    result = []
    for item in candidates:
        key = item["id"]
        audit = vet(item, base=base, ignore_existing_id=key, _pool_audit=True)
        check = audit["preflight"]
        verdict = check["verdict"]
        prior = check.get("self_reports", [])
        verified = [name for name in prior if entries and _matches(root, entries, name)]
        if prior or item.get("status") == "completed":
            state = "reported" if verified and len(verified) == len(prior) else "report_pending"
        elif entries is None or verdict not in {"BLOCK_DUPLICATE", "WARN_OVERLAP", "CLEAR_TO_RUN"}:
            state = "incomplete"
        elif check.get("duplicate_run") or audit["decision"] != "ADMIT":
            state = "blocked"
        elif check.get("active_work"):
            state = "active"
        elif item.get("status") != "queued" or item.get("data_readiness") not in _READY:
            state = "data"
        elif verdict == "BLOCK_DUPLICATE":
            state = "difference" if _check_difference(item, check) else "blocked"
        elif verdict == "WARN_OVERLAP":
            state = "compare"
        else:
            state = "check"
        result.append(
            dict(
                id=key,
                name=item["name"],
                state=state,
                reason_cn=_LABELS[state],
                review_next=item.get("priority") == "P0"
                and state in {"difference", "compare", "check"},
                hold=state in {"reported", "report_pending", "blocked", "incomplete", "active"},
                launch_allowed=False,
                reports=verified,
                changed=verdict != item.get("preflight_verdict"),
                live_verdict=verdict,
                stored_verdict=item.get("preflight_verdict"),
            )
        )
    return result


def close_health(cache: Path) -> dict:
    """Use the same checked close, receipt and missing-day logic as spoken follow-ups."""
    from datetime import UTC, datetime

    from lei_signal.research.observation_timing import (
        collection_note,
        observation_progress,
        read_local,
    )

    now = datetime.now(UTC)
    data = read_local(cache, now)
    markets, issues = observation_progress(data, {"CN": 11, "US": 9})
    last = data["last_collection"]
    if note := collection_note(last, now):
        issues.append(note)
    return {
        "checked_closes": {k: v.get("last_verified_date") for k, v in markets.items()},
        "latest_sessions": {k: v.get("latest_session") for k, v in markets.items()},
        "unverified_signals": sum(v["unverified_latest_signals"] for v in markets.values())
        if all("unverified_latest_signals" in v for v in markets.values())
        else None,
        "collection_state": last["state"],
        "notes": issues,
    }
