"""Join a registered report to its current, read-only evidence without upgrading its use.

The report is historical. An observation may move forward independently of the
decision to stop a strategy. Passing a scheduled date never proves collection.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .research_topics import REVIEW, ROOT, _uniq, topics

_REGISTRY = "docs/experiments/registry.json"
_USES = ("agent", "daily")
_SCOPE = "只供研究接续。观察的涨跌不等于账户收益，查到报告也不能据此改变买卖。"


def _document(root, spec):
    """A digest mismatch, changed section or missing registration invalidates the join."""
    root = Path(root).resolve()
    if not re.fullmatch(r"docs/experiments/[a-zA-Z0-9_-]+\.md", spec["report"]):
        raise ValueError("只读取登记的研究报告。")
    file = root / spec["report"]
    index = root / _REGISTRY
    if any(p.resolve() != p or p.is_symlink() or not p.is_file() for p in (file, index)):
        raise ValueError("资料原件待核。")
    if file.stat().st_size > 2_000_000 or index.stat().st_size > 8_000_000:
        raise ValueError("资料超出当前只读范围。")
    record = json.loads(index.read_bytes(), object_pairs_hook=_uniq)["entries"][spec["report"]]
    digest = spec["report_sha256"]
    raw = file.read_bytes()
    if (
        record.get("report_sha256", record.get("sha256")) != digest
        or record.get("sha256", digest) != digest
        or hashlib.sha256(raw).hexdigest() != digest
        or record.get("execution_status") != "completed"
    ):
        raise ValueError("登记与原始报告不一致，暂缓引用。")
    lines = raw.decode("utf-8").splitlines()
    matches = [n for n, line in enumerate(lines) if line.strip() == "## " + spec["heading"]]
    if len(matches) != 1 or not lines[0].startswith("# "):
        raise ValueError("资料章节无法唯一核实。")
    start = matches[0] + 1
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start >= len(lines) or lines[start].startswith("#") or len(lines[start]) > 1200:
        raise ValueError("缺少可核实的原文。")
    return dict(
        title=lines[0][2:].strip(),
        name=spec["report"],
        sha256=digest,
        heading=spec["heading"],
        line=start + 1,
        excerpt=lines[start].strip(),
        observed_through=spec["observed_through"],
        registered_at=record.get("updated_at"),
    )


def _event_link(root, spec):
    """Return only the source explicitly cited in the registered parent report."""
    url = spec["event"].get("announcement_url")
    if not url or not re.fullmatch(r"https://(?:www\.sse\.com\.cn|www\.nasdaq\.com)/[A-Za-z0-9/_-]+(?:\.shtml)?", url):
        return None
    data = (Path(root) / spec["report"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != spec["report_sha256"]:
        raise ValueError("公告所对应的报告已经变化。")
    return url if f"]({url})" in data.decode("utf-8") else None


def _event_report(root, spec, now):
    """A scheduled date can only open a check; the dated successor must be registered."""
    event = spec["event"]
    start = datetime.fromisoformat(event["earliest_at"])
    if now < start or "followup_report" not in event:
        return None
    next_spec = event["followup_report"]
    if (
        next_spec["prior_sha256"] != spec["report_sha256"]
        or next_spec["report"] == spec["report"]
        or next_spec["report_sha256"] == spec["report_sha256"]
        or next_spec["observed_through"] != start.date().isoformat()
    ):
        raise ValueError("接续报告的来源或日期不符。")
    doc = _document(root, next_spec)
    published = datetime.fromisoformat(doc["registered_at"])
    if published.utcoffset() is None or not start <= published <= now:
        raise ValueError("接续记录时间不符。")
    return doc


def _check_case(case, spec, now):
    day = date.fromisoformat(case["as_of"])
    if (
        case["status"] != "read"
        or case["signal_date"] != spec["release"]["signal_date"]
        or day <= date.fromisoformat(case["signal_date"])
        or day > now.astimezone(ZoneInfo("Asia/Shanghai")).date()
        or type(case["elapsed_sessions"]) is not int
        or case["elapsed_sessions"] < 0
    ):
        raise ValueError("观察起点或截至日期需要复核。")
    lengths = [row["sessions"] for row in case["windows"]]
    if (
        not lengths
        or sorted(set(lengths)) != lengths
        or any(type(n) is not int or n <= 0 or n not in spec["horizons"] for n in lengths)
    ):
        raise ValueError("观察期限与登记不符。")
    for item in case["windows"]:
        elapsed = item["sessions"] <= case["elapsed_sessions"]
        end = date.fromisoformat(item["end_date"]) if item.get("end_date") else None
        if (
            item["status"] != ("settled" if elapsed else "pending")
            or (
                end is not None
                and ((end <= day) != elapsed or end <= date.fromisoformat(case["signal_date"]))
            )
            or (not elapsed and item.get("return_pct") is not None)
        ):
            raise ValueError("观察期限与实际收盘不一致。")


def _read_observations(now):
    from lei_signal.api.config import cache_root
    from lei_signal.research.observation_timing import read_local

    return read_local(Path(cache_root()), now)


def _release_evidence(spec, read_release, now):
    ref = spec["release"]
    row = read_release(ref["id"], ref["version"])
    if not isinstance(row, dict) or (row.get("id"), row.get("version")) != (
        ref["id"],
        ref["version"],
    ):
        raise ValueError("未找到已绑定的项目和版本。")
    if row.get("evidence_state") != "current":
        raise ValueError("研究所用原始资料已变动或状态待核。")
    out = {
        k: row.get(k)
        for k in (
            "id",
            "version",
            "title",
            "stage_label",
            "next_step",
            "blocker_cn",
            "evidence_state",
        )
    }
    if ref.get("signal_date"):
        case = row.get("case_followup") or {}
        _check_case(case, spec, now)
        out["case_followup"] = case
    verified = row.get("online_permissions_verified") is True
    states = row.get("permission_states") or {}
    use = {
        k: states[k]
        if verified
        and states.get(k) in {"approved", "paused", "unapproved", "revoked", "superseded"}
        else "unknown"
        for k in _USES
    }
    out["verified_uses"] = dict(use) if verified else None
    return out, use


def _read_review(root, now):
    from lei_signal.api.research_intake import current_review
    from lei_signal.api.trusted_sources import CANDIDATES_REL_PATH, TrustedSourcesDataError

    data = dict(query=REVIEW, search_scope="followup", as_of={"checked_at": now.isoformat()})
    out = dict(
        view="research_search",
        available=False,
        research_use_only=True,
        data=data,
        limitations=["仅核对已登记的研究题目。已有报告不代表方法有效，核对清单不代表已开题。"],
    )
    try:
        catalogue, rows = current_review(Path(root))
        day = date.fromisoformat(catalogue["updated_at"])
        if not rows or day > now.date() or any(r["launch_allowed"] is not False for r in rows):
            raise ValueError("研究清单范围待核。")

        def item(r):
            return dict(name=r["name"], reason_cn=r["reason_cn"], reports=list(r["reports"]))

        held = [item(r) for r in rows if r["hold"]]
        first = [item(r) for r in rows if r["review_next"]]
        gap = any(r["state"] in {"report_pending", "incomplete"} for r in rows)
        data["as_of"]["catalogue_updated_on"] = day.isoformat()
        data.update(
            facts=dict(
                subject=REVIEW,
                research_use_only=True,
                launch_allowed=False,
                total=len(rows),
                changed=sum(r["changed"] for r in rows),
                do_not_repeat=held,
                review_first=first,
            ),
            sources=[
                str(CANDIDATES_REL_PATH),
                _REGISTRY,
                *(name for r in held for name in r["reports"]),
            ],
            status="partial" if gap else "available",
        )
        if gap:
            out["limitations"].append("有原件或查重资料待核，不能按目录旧标签重做。")
        out["available"] = True
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        TrustedSourcesDataError,
    ):
        out["limitations"].append("清单或原始记录无法核对，暂不列出优先项。")
    return out


def read_followup(
    label, *, root=ROOT, now=None, read_release=None, read_observations=_read_observations
):
    """Use only bound selectors with an exact-version reader."""
    now = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    if now.utcoffset() is None:
        raise ValueError("核查时刻需带时区。")
    from .research_origins import read_origins, selector

    if label == REVIEW:
        return _read_review(root, now)
    if selector(label):
        return read_origins(label, root, now, _document)
    table = topics(root)
    if not label:
        return dict(
            research_use_only=True,
            available=True,
            data={
                "search_scope": "followup",
                "topics": list(table),
                "scope_cn": "只列可接续的研究题目，不代表本人关注、审批或正在执行。",
            },
        )
    if label not in table:
        raise ValueError("题目没有唯一对应的接续资料，先核对原题目。")
    spec = table[label]
    result = dict(
        view="research_search",
        research_use_only=True,
        available=False,
        data=dict(query=label, search_scope="followup"),
        limitations=[_SCOPE],
    )
    try:
        report = _document(root, spec)
        if spec["reader"] == "event":
            listed = datetime.fromisoformat(report["registered_at"])
            if (listed.utcoffset() is None or listed > now
                    or listed.astimezone(ZoneInfo("Asia/Shanghai")).date()
                    < date.fromisoformat(report["observed_through"])):
                raise ValueError("原报告尚未登记，或登记时间早于所引用的观察。")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        result["limitations"].append("原报告、登记或引用位置有变化。暂停引用，先核对来源。")
        return result
    stamp = now.isoformat()
    dates = dict(checked_at=stamp, report_through=spec["observed_through"])
    facts = dict(
        subject=label,
        research_use_only=True,
        report=report,
        permission_states={k: "not_bound" for k in _USES},
    )
    sources = [spec["report"], _REGISTRY]
    limits = result["limitations"]
    errors = []
    kind = spec["reader"]
    try:
        if kind == "release":
            release, use = _release_evidence(spec, read_release, now)
            facts.update(release=release, permission_states=use)
            if "unknown" in use.values():
                errors.append("本次没有完整核实助手和看板各自的许可，不能按已批准处理。")
            case = release.get("case_followup")
            if case:
                dates["observation_through"] = case["as_of"]
                pending = [x for x in case["windows"] if x["status"] != "settled"]
                facts["observation_state"] = "waiting" if pending else "recorded"
                facts["next"] = (
                    dict(
                        kind="observation",
                        sessions=pending[0]["sessions"],
                        earliest_date=pending[0].get("end_date"),
                        action_cn="只按登记的原基准续核单次行情，策略是否继续另看原裁定。",
                    )
                    if pending
                    else {"kind": "review", "action_cn": "核对到期记录，保持原版本裁定。"}
                )
            else:
                facts["next"] = dict(kind="release", action_cn=release["next_step"])
            sources.append("研究进度中的指定版本和原口径收盘")
        elif kind == "observations":
            from lei_signal.research.observation_timing import collection_note, observation_progress

            readings = read_observations(now)
            markets, issues = observation_progress(readings, spec["signals"])
            last = readings.get("last_collection", {"state": "not_recorded"})
            if note := collection_note(last, now):
                issues.append(note)
            facts["last_collection"] = last
            errors.extend(issues)
            facts["markets"] = markets
            dates["observation_through"] = {m: r["as_of"] for m, r in markets.items()}
            windows = [v for r in markets.values() for v in r.get("windows", {}).values()]
            ready = any(w["complete_pairs_exist"] for w in windows)
            facts["observation_state"] = (
                "check_coverage" if issues else "review_pairs" if ready else "waiting"
            )
            facts["next"] = dict(
                kind="observations",
                action_cn=(
                    "先核对缺项、日期和原始收盘。保留旧记录，无法核实的日期不补作当时已知。"
                    if issues
                    else "逐项检查两种状态下可分开比较的结果是否足够，不能据此直接判定有效。"
                    if ready
                    else "等待记录后走满期限、价格齐全且互不重叠的提醒期和安静期。"
                ),
            )
            sources.append("保存的各项提醒、原基准收盘、当地交易日历和最近的收集状态")
            limits.append(
                "行情日期、当日全部记录齐备、逐项核清分开标注。最新核清日不代表此前没有断档。漏记不算安静，盘中价不算收盘。"
            )
        else:
            event = spec["event"]
            if link := _event_link(root, spec):
                sources.append(link)
            early = datetime.fromisoformat(event["earliest_at"])
            facts["observation_state"] = "waiting" if now < early else "evidence_required"
            facts["next"] = dict(
                kind="event", earliest_at=event["earliest_at"], action_cn=event["next_cn"]
            )
            limits.append(
                "时间只说明最早何时能核查。原报告用同一批价格换名单，不能用它代替首日实际结果。"
            )
            if later := _event_report(root, spec, now):
                facts["observation_state"] = "report_received"
                facts["event_report"] = later
                facts = {"event_report": facts.pop("event_report"), **facts}
                sources.insert(0, later["name"])
                dates["observation_through"] = later["observed_through"]
                facts["next"] = dict(
                    kind="review",
                    action_cn="按新报告核对实际收到的证据与缺口，不能仅凭登记判断已经验证。",
                )
            elif now >= early:
                errors.append("已到可核查时间，此记录尚未接入首日正式名单和收盘凭据。")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        AttributeError,
        IndexError,
        ImportError,
    ):
        for key in ("markets", "release", "event_report", "last_collection"):
            facts.pop(key, None)
        dates.pop("observation_through", None)
        if kind == "event":
            sources = [spec["report"], _REGISTRY]
        facts["observation_state"] = "needs_review"
        facts["report"].pop("excerpt", None)
        facts["next"] = dict(kind="verify", action_cn="核对原始记录、版本和最近一日收盘。")
        if kind == "release":
            facts["permission_states"] = {k: "unknown" for k in _USES}
        errors.append("未能核实最新资料。原报告仅供追溯，不能沿用其中的旧进度或推定用途。")
    if kind != "release":
        limits.append("这份报告没有绑定采用版本，不能凭报告给助手或看板授权。")
    result["available"] = True
    result["data"].update(
        facts=facts, as_of=dates, sources=sources, status="partial" if errors else "available"
    )
    limits.extend(errors)
    return result


def _validate_kind(root, spec, data):
    facts, dates = data["facts"], data["as_of"]
    state = facts.get("observation_state")
    now = datetime.fromisoformat(dates["checked_at"])
    if now.utcoffset() is None:
        raise ValueError("接续检查缺少时区。")
    kind = spec["reader"]
    present = {"release", "markets", "event_report", "last_collection"} & facts.keys()
    through = dates.get("observation_through")
    if state == "needs_review":
        if present or through is not None:
            raise ValueError("待复核材料不能带回实际读数。")
        return
    if kind == "release":
        if present != {"release"}:
            raise ValueError("缺少唯一的登记版本。")
        if spec["release"].get("signal_date"):
            case = facts["release"]["case_followup"]
            _check_case(case, spec, now)
            expected = (
                "recorded"
                if all(item["status"] == "settled" for item in case["windows"])
                else "waiting"
            )
            if state != expected or through != case["as_of"]:
                raise ValueError("观察状态与截至日期不符。")
    elif kind == "observations":
        markets = facts["markets"]
        if (
            present != {"markets", "last_collection"}
            or set(markets) != set(spec["signals"])
            or state not in {"check_coverage", "review_pairs", "waiting"}
            or {m: s["as_of"] for m, s in markets.items()} != through
        ):
            raise ValueError("核对的市场或截至日期不一致。")
        for m, v in markets.items():
            if v["state"] == "calendar_unavailable" and v["as_of"] is None:
                continue
            zone = ZoneInfo("Asia/Shanghai" if m == "CN" else "America/New_York")
            if v["signals"] != spec["signals"][m] or (
                v["as_of"]
                and (
                    v["as_of"] > v["latest_session"]
                    or date.fromisoformat(v["as_of"]) > now.astimezone(zone).date()
                )
            ):
                raise ValueError("实际覆盖的市场、日期或条目数不一致。")
            if (
                v["state"]
                not in {"read", "incomplete_records", "incomplete_quotes", "unverified_records"}
                or (v["quote_through"] and v["quote_through"] > v["latest_session"])
                or (v["as_of"] and (not v["quote_through"] or v["as_of"] > v["quote_through"]))
                or (
                    v["last_verified_date"]
                    and (not v["as_of"] or v["last_verified_date"] > v["as_of"])
                )
                or not 0
                <= v["missing_latest_signals"] + v["unverified_latest_signals"]
                <= v["signals"]
                or (
                    v["state"] == "read"
                    and (v["missing_latest_signals"] or v["unverified_latest_signals"])
                )
            ):
                raise ValueError("收盘、记录和逐项核对日期不一致。")
            for window in v["windows"].values():
                if not 0 <= window["complete_starts"] <= window["recorded_starts"]:
                    raise ValueError("到期记录超出核对范围。")
        ready = any(
            w["complete_pairs_exist"]
            for v in markets.values()
            for w in v.get("windows", {}).values()
        )
        from lei_signal.research.observation_timing import collection_note

        note = collection_note(facts["last_collection"], now)
        expected = (
            "check_coverage"
            if note or any(v["state"] != "read" for v in markets.values())
            else "review_pairs"
            if ready
            else "waiting"
        )
        if state != expected or state == "check_coverage" and data["status"] != "partial":
            raise ValueError("已有市场的记录与复核状态不一致。")
    else:
        early = datetime.fromisoformat(spec["event"]["earliest_at"])
        later = _event_report(root, spec, now)
        expected_sources = [spec["report"], _REGISTRY]
        if link := _event_link(root, spec):
            expected_sources.append(link)
        if later:
            expected_sources.insert(0, later["name"])
        if data["sources"] != expected_sources:
            raise ValueError("实际名单、公告或报告与该次换股不一致。")
        expected = "report_received" if later else "waiting" if now < early else "evidence_required"
        if (
            state != expected
            or present != ({"event_report"} if later else set())
            or facts.get("event_report") != later
            or through != (later["observed_through"] if later else None)
            or (later and later["name"] not in data["sources"])
            or (state == "evidence_required" and data["status"] != "partial")
        ):
            raise ValueError("不能仅凭日历确认首日结果。")


def normalize_followup(raw, args, *, root=ROOT):
    """Check the reply is still bound to the topic and exact registered report."""
    data = raw.get("data") or {}
    if (
        raw.get("research_use_only") is not True
        or raw.get("view") != "research_search"
        or data.get("query") != args["query"]
        or data.get("search_scope") != "followup"
    ):
        raise ValueError("研究题目、范围或用途不符。")
    from .research_origins import normalize_origins, selector

    if args["query"] == REVIEW:
        stamp = datetime.fromisoformat(data["as_of"]["checked_at"])
        if stamp.utcoffset() is None or raw != _read_review(root, stamp):
            raise ValueError("研究清单或已核结果已变化，请重新读取。")
        if raw["available"]:
            return {
                **{k: data[k] for k in ("status", "facts", "sources", "as_of")},
                "limitations": raw["limitations"],
            }
    if selector(args["query"]):
        return normalize_origins(raw, args["query"], root, _document)
    limits = raw["limitations"]
    if raw.get("available") is not True:
        return dict(status="unavailable", facts={}, as_of={}, sources=[], limitations=limits)
    spec = topics(root)[args["query"]]
    facts = data["facts"]
    if spec["reader"] == "event":
        stamp = datetime.fromisoformat(data["as_of"]["checked_at"])
        if stamp.utcoffset() is None or raw != read_followup(args["query"], root=root, now=stamp):
            raise ValueError("换股日期、资料或接续说明已变化，请重新读取。")
    doc = _document(root, spec)
    if facts.get("observation_state") == "needs_review":
        if data["status"] != "partial" or any(k in facts for k in ("release", "markets")):
            raise ValueError("来源待核时不能带回结论。")
        doc.pop("excerpt")
    if (
        facts.get("research_use_only") is not True
        or facts.get("subject") != args["query"]
        or facts.get("report") != doc
        or data["as_of"].get("report_through") != spec["observed_through"]
        or spec["report"] not in data["sources"]
        or data.get("status") not in {"partial", "available"}
    ):
        raise ValueError("题目与登记原文或时间不一致。")
    _validate_kind(root, spec, data)
    if release := facts.get("release"):
        if not spec.get("release") or any(
            release[k] != spec["release"][k] for k in ("id", "version")
        ):
            raise ValueError("返回了其他项目或版本。")
        verified = release.get("verified_uses") or {k: "unknown" for k in _USES}
        if verified != facts["permission_states"] or set(verified) != set(_USES):
            raise ValueError("许可与该版本对应的实际核对结果不符。")
    elif facts["permission_states"] != {
        k: ("unknown" if spec["reader"] == "release" else "not_bound") for k in _USES
    }:
        raise ValueError("没有对应版本，不接受用途声明。")
    return dict(
        status=data["status"],
        facts=facts,
        as_of=data["as_of"],
        sources=data["sources"],
        limitations=limits,
    )
