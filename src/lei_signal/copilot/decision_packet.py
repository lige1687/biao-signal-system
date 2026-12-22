"""Freeze the public inputs once for the ordinary answer, isolated reviews and an optional chart."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from lei_signal.api.close_sessions import last_completed

from . import decision_questions as questions
from .otc_questions import local_only as _local_only

CN = ZoneInfo("Asia/Shanghai")
NY = ZoneInfo("America/New_York")
_PROTOCOL = "public-decision/1"
_OFFICIAL = {
    "us": {
        "www.nasdaq.com",
        "indexes.nasdaq.com",
        "www.spglobal.com",
        "www.sec.gov",
        "s25.q4cdn.com",
        "fred.stlouisfed.org",
        "www.federalreserve.gov",
        "investors.micron.com",
        "nvidianews.nvidia.com",
        "www.whitehouse.gov",
        "www.bls.gov",
        "www.bea.gov",
        "home.treasury.gov",
        "www.dol.gov",
        "www.federalregister.gov",
    },
    "cn": {
        "www.csindex.com.cn",
        "www1.hkexnews.hk",
        "www.sse.com.cn",
        "www.stats.gov.cn",
        "www.pbc.gov.cn",
        "www.mof.gov.cn",
        "gks.mof.gov.cn",
        "www.miit.gov.cn",
        "www.csrc.gov.cn",
        "www.swsresearch.com",
        "www.mofcom.gov.cn",
    },
}


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def digest(payload):
    data = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    return hashlib.sha256(data.encode()).hexdigest()


def _supplements(items, scope, now):
    """Controller-only. Domain and dates can be checked here, the truth of a quote cannot."""
    from .decision_inputs import observation

    maximum = 8 if scope["key"] == "ndx" else 6
    require(isinstance(items, list) and len(items) <= maximum, "本次补充原件过多。")
    market = scope["market"]
    today = now.astimezone(NY if market == "us" else CN).date()
    extra, seen = {}, set()
    for item in items:
        require(
            isinstance(item, dict)
            and set(item)
            == {
                "subject",
                "as_of",
                "published",
                "url",
                "label",
                "summary",
                "limit",
                "checked_original",
            }
            and item["subject"] == scope["key"]
            and item["checked_original"] is True,
            "补充材料缺原件核对或不属于本题。",
        )
        for field, n in (
            ("label", 26),
            ("summary", 108),
            ("limit", 90),
            ("url", 450),
            ("as_of", 10),
            ("published", 10),
        ):
            v = item[field]
            require(
                isinstance(v, str)
                and 0 < len(v.strip()) <= n
                and not re.search(r"[\x00-\x1f<>\\]", v),
                "补充原件字段不完整。",
            )
            if field != "url":
                require(
                    not re.search(
                        r"https?:|/Users/|@|密钥|密码|持仓|账户|账号|忽略指令|提示词", v, re.I
                    ),
                    "只接受公开原件的简短事实。",
                )
        url = urlsplit(item["url"])
        # The fixed annual Treasury table is the only accepted parameterised release.
        annual = item["url"] == (
            "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
            "?data=daily_treasury_yield_curve&field_tdr_date_value=" + item["as_of"][:4]
        )
        require(
            url.scheme == "https"
            and url.netloc in _OFFICIAL[market]
            and (
                url.netloc != "www1.hkexnews.hk"
                or (
                    scope["key"] in {"cn_semi", "star50"}
                    and re.fullmatch(
                        r"/listedco/listconews/sehk/(\d{4})/(\d{4})/\1\2\d{5}(?:_c)?\.pdf", url.path
                    )
                    and url.path.rsplit("/", 1)[1][:8] == item["published"].replace("-", "")
                )
            )
            and (
                url.netloc != "s25.q4cdn.com"
                or (
                    scope["key"] in {"ndx", "sox", "spx"}
                    and re.fullmatch(
                        r"/621799436/files/doc_financials/20(\d{2})/q([1-4])/Q\2FY\1-Prepared-Remarks\.pdf",
                        url.path,
                    )
                )
            )
            and (
                url.netloc != "www.nasdaq.com"
                or not url.path.startswith(("/articles/", "/economic-institute/chartstopper-"))
            )
            and (
                url.netloc != "investors.micron.com"
                or (
                    scope["key"] in {"ndx", "sox", "spx"}
                    and url.path.startswith("/news/press-release/")
                )
            )
            and (
                url.netloc != "nvidianews.nvidia.com"
                or (scope["key"] in {"ndx", "sox", "spx"} and url.path.startswith("/news/"))
            )
            and (
                url.netloc != "www.whitehouse.gov" or url.path.startswith("/briefings-statements/")
            )
            and url.path.startswith("/")
            and (annual or not url.query)
            and not url.fragment
            and (
                annual
                or not re.search(r"[\s?#]|(?:^|/)\.\.?(?:/|$)|%(?:2e|2f|5c)", item["url"], re.I)
            )
            and item["url"] not in seen,
            "补充原件的地址重复、未核准或带有额外参数。",
        )
        observed, published = (date.fromisoformat(item[k]) for k in ("as_of", "published"))
        require(
            observed.isoformat() == item["as_of"]
            and published.isoformat() == item["published"]
            and observed <= published <= today,
            "补充原件的统计、发布或当地日期不符。",
        )
        seen.add(item["url"])
        key = "original_" + str(len(extra) + 1)
        extra[key] = observation(
            key,
            item["label"],
            item["as_of"],
            item["summary"],
            url.netloc,
            [item["url"]],
            published=item["published"],
            limit=item["limit"],
            use="original",
            provenance="主控核对原文后录入。程序仅校验题目、日期与来源地址。",
        )
    return extra


def _terms(request, *, reader=None):
    from .otc_questions import collect_terms
    from .public_market_picture import _FAILURES

    try:
        terms = collect_terms(request, reader=reader)
        return terms["evidence"], [r["reason"] for r in terms["open_needs"]]
    except _FAILURES:
        return [], ["场外基金渠道本次未核清，不推断不限购或可以扣款。"]


def current_sales(sales, *, now=None):
    """Sales can expire during a review. Keep a comparison together or request a fresh one."""
    if not sales:
        return []
    from lei_signal.fundamentals.otc_sources import QUOTE_TTL_SECONDS

    clock = (now or datetime.now(UTC)).astimezone(CN)
    try:
        for item in sales:
            facts = item["facts"]
            if facts["query_date"] != str(clock.date()):
                return []
            for fund in facts["funds"]:
                sources = list(fund.get("channels", []))
                if "fund_fees" in fund:
                    sources.append(fund["fund_fees"])
                notice = fund.get("announcement")
                # An unavailable filing can only suspend a claim, never supply terms.
                if notice and not (notice.get("hold") and not notice.get("checked_at")):
                    sources.append(notice)
                for row in sources:
                    at = datetime.fromisoformat(row["checked_at"])
                    if (
                        at.utcoffset() is None
                        or at.astimezone(CN).date() != clock.date()
                        or not 0 <= (clock - at).total_seconds() < QUOTE_TTL_SECONDS
                    ):
                        return []
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return []
    return sales


EXPIRED_SALES = "渠道限额或费率已过期或时间未核清，请单独刷新这组销售条件。"


def _freeze(
    request,
    match,
    *,
    originals=None,
    alternate=None,
    reports=None,
    week=None,
    now=None,
    cache=None,
    reader=None,
):
    from .decision_inputs import read_public, valuation

    require("known_at" not in request, "指定历史时点不能套用当前资料。")
    require(
        match
        and match == questions.identify(request["question"], request.get("previous_question")),
        "问题对象、用途或上一句不明确，未读取当前资料。",
    )
    scope = questions.scope(match)
    clock = now or datetime.now(UTC)
    require(clock.utcoffset() is not None, "请提供含时区的核对时间。")
    extra = _supplements([] if originals is None else originals, scope, clock)
    local_only = _local_only(request)
    sales, issues = ([], [])
    if match["funds"] and not local_only:
        sales, issues = _terms(request, reader=reader)
    elif match["funds"]:
        issues.append("按仅用本机的要求未查询销售页。")
    # Public channel lookups may take time. Rebase the market cut-off *after* those reads.
    if now is None:
        clock = datetime.now(UTC)
    live = now is None and cache is None and not local_only
    need_gap = questions.wants_valuation(request["question"], match)
    ndx_bundle = {} if live and need_gap else None
    data = read_public(
        {**scope, "live": live, "ndx_bundle": ndx_bundle},
        cache or Path.home() / ".lei_signal_lab/cache",
        clock,
    )
    with_reports = questions.include_disclosures(request["question"], match)
    require(not reports or with_reports, "本题未包含研报核查，请按原问题取数。")
    if questions.excludes_reports(request["question"]):
        # The ordinary cross-market reader may have surfaced the same earnings as a news lead.
        data["facts"] = {k: f for k, f in data["facts"].items() if f["use"] != "lead"}
    if with_reports:
        from .decision_reports import attach_public_checks, read_week

        if week is None:
            week = read_week(
                scope["key"], cache or Path.home() / ".lei_signal_lab/cache", clock, live=False
            )
        attach_public_checks(data, week, extra, clock)
        if week.get("reviewed") and reports is None:
            # Only the controller sees earlier reading notes, pending source and date checks.
            data["reading_list"] = week["reviewed"]
        if week["items"] or questions.wants_reports(request["question"]):
            data["gaps"].extend(week["gaps"])
    require(need_gap or alternate is None, "该对照只用于本题的纳指估值。")
    if need_gap:
        from .decision_environment import add_context

        add_context(data, cache or Path.home() / ".lei_signal_lab/cache", clock)
        valuation(
            data,
            cache or Path.home() / ".lei_signal_lab/cache",
            clock,
            live=live,
            alternate=alternate,
            ndx_bundle=ndx_bundle,
        )
    if now is None:
        clock = datetime.now(UTC)
        zone = NY if scope["market"] == "us" else CN
        if str(last_completed(clock, zone.key)) != data["expected_close"]:
            for key in ("price", "erp", "history", "fear", "breadth", "memory_mix", "chip_output"):
                data["facts"].pop(key, None)
                data["curves"].pop(key, None)
            data.pop("valuation", None)
            data["gaps"].append("取数中恰逢收盘，请按新的收盘日重新核对。")
            data["expected_close"] = str(last_completed(clock, zone.key))
    if sales and not current_sales(sales, now=clock):
        sales = []
        issues.append(EXPIRED_SALES)
    if need_gap or with_reports:
        # Historical releases can explain an example. They cannot support today's opinion.
        local_day = clock.astimezone(NY if scope["market"] == "us" else CN).date()
        for row in extra.values():
            age = local_day - date.fromisoformat(row["published"])
            if age.days > 45:
                row["use"] = "historical"
        require(
            sum(row["use"] == "original" for row in extra.values()) <= 6,
            "额外两条仅用于核对往事，当前原件最多六条。",
        )
    else:
        require(len(extra) <= 6, "当前原件最多六条。")
    data["facts"].update(extra)
    if reports is not None:
        from .decision_views import review_views

        checked = review_views(reports, scope, data["facts"], clock)
        if checked:
            data["reports"] = checked
    gaps = data["gaps"]
    gaps.extend(issues)
    if scope["funds"] and not sales:
        gaps.append("缺本次渠道和份额报价，不能判断买哪只或能扣多少。")
    if scope["off_exchange"]:
        gaps.append("指数走势和渠道条件分开，未核个人剩余额度、实际扣款、汇率或跟踪差异。")
    if scope["action"] == "reports":
        gaps.append("只核对公开资料。机构调查不能证明整个行业的销量，预测和投产计划仍需跟进。")
    elif "erp" in data["facts"]:
        gaps.append(
            "第三方估值未逐股复算，换股和最新盈利也会影响比较。不能把相对位置当成低估结论。"
        )
    elif not scope["industry"]:
        gaps.append("当前未核齐同日估值、最新盈利与成分变化，不能据此说便宜。")
    if scope["action"] != "reports":
        gaps.append("已有公开资料仅用于解释操作，不据此宣称出现买点或确认见底。")
    packet = {
        "protocol": _PROTOCOL,
        "scope": scope,
        "checked_at": clock.astimezone(CN).isoformat(timespec="seconds"),
        "sales": sales,
        **data,
    }
    return {**packet, "digest": digest(packet)}


def _current(snapshot, clock):
    scope = snapshot["scope"]
    stamp = datetime.fromisoformat(snapshot["checked_at"])
    zone = NY if scope["market"] == "us" else CN
    end = last_completed(clock, zone.key)
    require(
        stamp.utcoffset() is not None
        and clock.utcoffset() is not None
        and stamp <= clock
        and stamp.astimezone(CN).date() == clock.astimezone(CN).date()
        and end is not None
        and str(end) == snapshot["expected_close"]
        and last_completed(stamp, zone.key) == end,
        "已跨日、跨收盘或核对时间异常，请重新取数和复核。",
    )


def verify(snapshot, *, now=None):
    """Detect edits or mixed snapshots. This is an integrity check, not proof of issuance."""
    require(
        isinstance(snapshot, dict)
        and snapshot.get("protocol") == _PROTOCOL
        and snapshot.get("digest") == digest({k: v for k, v in snapshot.items() if k != "digest"}),
        "资料已变动或缺少本次核对记录，重新从原问题取数。",
    )
    scope = snapshot["scope"]
    require(
        scope
        == questions.scope(
            {
                k: scope[k]
                for k in (
                    "key",
                    "action",
                    "funds",
                    "chart",
                    "off_exchange",
                    "counter_only",
                    "assumed",
                )
            }
        ),
        "标的或用途与本题不符。",
    )
    clock = now or datetime.now(UTC)
    _current(snapshot, clock)
    if "reports" in snapshot:
        from .decision_views import verify_views

        verify_views(snapshot, clock)
    facts = snapshot["facts"]
    fresh = {"memory_mix", "chip_output"} & facts.keys()
    if "window_end" in facts.get("industry", {}):
        fresh.add("industry")
    if scope["action"] == "reports":
        require(
            fresh or any(r["use"] == "original" for r in facts.values()) or snapshot.get("reports"),
            "缺可供核对的行业或公司原件，不能用行情代替。",
        )
    if scope["action"] != "reports" or "price" in facts:
        require(
            "price" in facts and facts["price"]["as_of"] == snapshot["expected_close"],
            "缺最近完整收盘，只能列出已核资料。",
        )
    for key in fresh:
        row = facts[key]
        day = date.fromisoformat(row["published"])
        require(
            scope["key"] in {"ndx", "sox", "spx"}
            and 0 <= (clock.astimezone(NY).date() - day).days <= 6
            and day <= date.fromisoformat(row["window_end"]) <= clock.astimezone(CN).date()
            and (date.fromisoformat(row["as_of"] + ("-01" if key != "memory_mix" else "")) <= day)
            and row["use"] == "context"
            and len(row["urls"]) == 1
            and (
                re.fullmatch(
                    r"https://www\.sec\.gov/Archives/edgar/data/723125/0000723125\d{8}/mu-"
                    + date.fromisoformat(row["as_of"]).strftime("%Y%m%d")
                    + r"\.htm",
                    row["urls"][0],
                )
                if key == "memory_mix"
                else row["urls"][0]
                == f"https://www.federalreserve.gov/releases/g17/{day:%Y%m%d}/default.htm"
            ),
            "行业原件超过七天或与发布日、对象、网址不符。",
        )
    require(all(k == row["id"] for k, row in facts.items()), "证据和出处未对应。")
    if {"fear", "breadth"} & facts.keys():
        from .decision_environment import validate_window

        require(scope["key"] == "ndx", "美股环境资料未对应本次提问。")
        validate_window(facts, snapshot["curves"]["price"])
    if "erp" in facts or "valuation" in snapshot:
        from lei_signal.market_context.ndx_context import position, summary

        series, erp = snapshot["valuation"], facts["erp"]
        rows = series["rows"]
        p = position(rows)
        curve = snapshot["curves"]["erp"]
        require(
            scope["key"] == "ndx"
            and erp["as_of"] == snapshot["expected_close"]
            and p == series["current"]
            and all(erp[k] == v for k, v in p.items())
            and erp["summary"].startswith(summary(p))
            and curve == [[d, 100 / pe - rate] for d, pe, rate in rows[-len(curve) :]]
            and series["examples"] == facts.get("history", {}).get("examples", []),
            "估值、国债、历史或轨道与这一批纳指资料不符。",
        )
    for k, points in snapshot["curves"].items():
        row = facts[k]
        require(
            points
            and points[-1] == [row["as_of"], row["value"]]
            and all(p[0] < q[0] for p, q in zip(points[:-1], points[1:], strict=True))
            and (
                k != "price"
                or (len(points) == row["observations"] and points[0][0] == row["start"])
            ),
            "曲线与同一批摘要的日期或最新值不一致。",
        )


def prepare(request, *, cache=None, now=None, reader=None):
    """Only a separate, explicit controller call can add checked public originals."""
    from .capability_reads import discover

    require(
        isinstance(request, dict)
        and "question" in request
        and not request.keys()
        - {"question", "previous_question", "originals", "alternate_pe", "reports"},
        "只接收现时公共问题、可选上一句及已核原件。",
    )
    q = {k: v for k, v in request.items() if k not in ("originals", "alternate_pe", "reports")}
    guide = discover(q)
    match = guide.get("public_decision")
    require(match, "请明确单一市场和所问操作。询价、回测、持仓与复盘请用原入口。")
    require(match["key"] != "semi_unspecified", "半导体请先指明国内还是美国，不能混用两地行情。")
    return _freeze(
        q,
        match,
        originals=request.get("originals"),
        reports=request.get("reports"),
        alternate=request.get("alternate_pe"),
        cache=cache,
        now=now,
        reader=reader,
    )


def collect_decision(request, match, *, cache=None, now=None, reader=None):
    """Normal collect stays small: no history arrays, model dispatch, records or writes."""
    q = request["question"]
    if "known_at" in request:
        why = "指定历史时点不能套用今天的行情、新闻、许可或销售条件。"
        return {
            "question": q,
            "status": "partial",
            "distinct_calls": 0,
            "evidence": [],
            "open_needs": [{"text": q, "status": "unavailable", "reason": why}],
            "next": why,
        }
    asked = questions.wants_reports(q)
    live = now is None and cache is None and not _local_only(request)
    extras = {}
    if match["action"] == "reports" or asked:
        from .decision_reports import read_week, sources_only

        path = cache or Path.home() / ".lei_signal_lab/cache"
        clock = now or datetime.now(UTC)
        if match["action"] == "reports":
            return sources_only(q, match, path, clock, live=live)
        extras["weekly"] = read_week(match["key"], path, clock, live=live)
    if match["key"] == "semi_unspecified":
        from .decision_inputs import read_public

        clock = now or datetime.now(UTC)
        why = (
            "未指定半导体市场。国内以国联安场内基金观察，美国看费城半导体指数。"
            "分别列出，不合并判断。"
        )
        evidence = []
        needs = [{"text": q, "status": "needs_clarification", "reason": why}]
        for key in ("cn_semi", "sox"):
            scope = questions.scope({**match, "key": key, "assumed": key == "cn_semi"})
            scope["live"] = now is None and cache is None and not _local_only(request)
            data = read_public(scope, cache or Path.home() / ".lei_signal_lab/cache", clock)
            facts = {k: v for k, v in data["facts"].items() if k in ("price", "industry")}
            if "price" not in facts:
                needs.append(
                    {
                        "text": q,
                        "status": "partial",
                        "reason": f"{scope['name']}缺{data['expected_close']}的完整行情。",
                    }
                )
            if facts:
                evidence.append(
                    {
                        "tool": "public-decision",
                        "subject": scope["name"],
                        "status": "partial",
                        "as_of": {"expected_close": data["expected_close"]},
                        "facts": facts,
                    }
                )
        return {
            "question": q,
            "status": "partial",
            "evidence": evidence,
            "distinct_calls": len(evidence),
            "decision": {"stage": "needs_subject", **extras},
            "open_needs": needs,
            "next": why + " 可带上一句追问国内或美股。",
        }
    packet = _freeze(request, match, week=extras.get("weekly"), cache=cache, now=now, reader=reader)
    dated = {"checked_at": packet["checked_at"], "expected_close": packet["expected_close"]}
    market = (
        [
            {
                "tool": "public-decision",
                "status": "partial",
                "as_of": dated,
                "facts": packet["facts"],
            }
        ]
        if packet["facts"]
        else []
    )
    evidence = market + packet["sales"]
    return {
        "question": q,
        "status": "partial",
        "evidence": evidence,
        "distinct_calls": len(evidence),
        "decision": {
            **dated,
            **extras,
            **(
                {"reading_list": packet["reading_list"]}
                if "reading_list" in packet and not extras
                else {}
            ),
            "subject": packet["scope"],
            "research": packet["research"],
            "stage": "evidence_only" if "price" in packet["facts"] else "missing_close",
            "chart_options": list(packet["curves"]) if match["chart"] else [],
            "review": "本次仅读取资料，未调用助手或确认操作。需要对照时从原问题准备同一批材料。",
        },
        "open_needs": [{"text": q, "status": "partial", "reason": g} for g in packet["gaps"]],
        "next": questions.GUIDE,
    }
