"""Prepare the optional, controller-checked single image from the very same public case."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from .decision_packet import NY, require
from .decision_review import _VALUATION, _plain


def _environment(facts, view):
    return ({"fear", "breadth"} & facts.keys()).union(view.get("assessment", {}).get("refs", ()))


def figure_plan(packet, view):
    """Suggest a first arrangement only. Dates don't prove relevance or controller approval."""
    from .decision_environment import JOINT

    facts = packet["facts"]
    core = {"price", "erp", "credit", "real_rate"}
    if not core <= packet["curves"].keys() or any(
        facts[k]["as_of"] != packet["expected_close"] for k in core
    ):
        return {"ready": False, "reason": "估值与两项利率未对齐，先用已核正文或单项图。"}
    news = [key for key, row in facts.items() if row["use"] == "original"]
    old = {key: row["published"] for key, row in facts.items() if row["use"] == "historical"}
    examples = packet["valuation"]["examples"]
    events, later = {}, {}
    for example in examples:
        day = example["day"]
        start = date.fromisoformat(day)
        before = [k for k, v in old.items() if 0 <= (start - date.fromisoformat(v)).days <= 31]
        during = [k for k, v in old.items() if day < v <= example["through"]]
        if len(before) == 1:
            events[day] = before[0]
        if len(during) == 1:
            later[day] = during[0]
    news = sorted(news, key=lambda k: facts[k]["published"])[-4:]
    refs = core.union(
        view["evidence"], news, events.values(), later.values(), _environment(facts, view)
    )
    joint = {}
    if (
        not view.get("assessment")
        and facts.keys() >= JOINT
        and all(facts[k]["as_of"] == packet["expected_close"] for k in JOINT)
    ):
        joint = {
            "review_assessment": {
                "case": packet["digest"],
                "risk": "",
                "stress": "",
                "together": "",
                "watch": "",
                "checked_refs": [],
            },
            "assessment_to_check": sorted(JOINT),
        }
    if examples:
        refs.add("history")
    return {
        "ready": True,
        **joint,
        "to_check": sorted(refs),
        "illustration": {
            "checked_refs": [],
            "news": news,
            "events": events,
            "later": later,
            "notes": {},
        },
        "note": (
            "先说哪种风险有多大，区分估值压力和大范围融资困难。"
            "核清六项及引用的原件，说明几项合起来对本题的意义和复查条件。"
            "有草稿时填入主控复核的风险说明。未核齐不下综合判断。"
        ),
    }


def public_figure(result, packet, notes):
    """Validate explanatory details separately. Neither reader can add facts to the other's vote."""
    view = result.get("display")
    scope = packet["scope"]
    require(
        result["status"] == "reviewed"
        and view
        and result["audit"]["case"] == packet["digest"]
        and scope["chart"]
        and scope["key"] == "ndx"
        and "valuation" in packet,
        "纳指图需要同一份完整的估值、日期和复核记录。",
    )
    require(
        isinstance(notes, dict)
        and set(notes) - {"later"} == {"checked_refs", "news", "events", "notes"},
        "缺少逐项核对过的配图资料。",
    )
    facts = packet["facts"]
    end = packet["expected_close"]
    today = datetime.fromisoformat(packet["checked_at"]).astimezone(NY).date()
    keys = {"price", "erp", "real_rate", "credit"}
    news, events, later = notes["news"], notes["events"], notes.get("later", {})
    require(
        isinstance(news, list)
        and len(news) <= 4
        and isinstance(events, dict)
        and isinstance(later, dict)
        and all(isinstance(x, str) for x in [*news, *events.values(), *later.values()])
        and len(set([*news, *events.values(), *later.values()]))
        == len(news) + len(events) + len(later),
        "每条新闻只引用一次，当前和历史分开。",
    )
    examples = packet["valuation"]["examples"]
    checked = notes["checked_refs"]
    background = _environment(facts, view)
    needed = keys.union(news, events.values(), later.values(), view["evidence"], background)
    if examples:
        needed.add("history")
    require(
        isinstance(checked, list)
        and sorted(checked) == sorted(needed)
        and needed <= facts.keys()
        and all(facts[k]["as_of"] == end for k in keys)
        and all(k in packet["curves"] for k in keys),
        "请逐条核对图上的原表、完整收盘和相同日期。",
    )
    for k in ("real_rate", "credit"):
        item = facts[k]
        for years in ("3", "10"):
            w = item["windows"][years]
            require(
                w["n"] >= 230 * int(years)
                and 1 <= w["le"] <= w["n"]
                and w["at_or_below_pct"] == round(100 * w["le"] / w["n"], 2),
                "历史分布的日数与比例未对应。",
            )
        require(
            [item["prior20"]["date"], item["prior20"]["value"]] == packet["curves"][k][-21],
            "近期变化与原始曲线未对应。",
        )
    remarks = notes["notes"]
    ancillary = background & {"breadth", "fear"}
    allowed = {"price", "erp", "real_rate", "credit", *ancillary, *news}
    if examples:
        allowed.add("history")
    require(
        isinstance(remarks, dict) and not remarks.keys() - allowed, "文字说明必须对应图中资料。"
    )
    for remark in remarks.values():
        _plain(remark, scope)
        require(not _VALUATION.search(remark), "图中不能断言价格高低。")
    original = []
    for ref in news:
        row = facts[ref]
        require(
            row["use"] == "original"
            and 0 <= (today - date.fromisoformat(row["published"])).days <= 45,
            "只列近期已核原件，旧闻不能解释成今天的消息。",
        )
        original.append(
            {
                "published": row["published"],
                "as_of": row["as_of"],
                "summary": row["summary"],
                "label": row["label"],
                "impact": remarks.get(ref, row["limit"]),
            }
        )
    require(
        (events.keys() | later.keys()) <= {r["day"] for r in examples},
        "历史新闻未对应到选定的参考日。",
    )
    history = []
    for row in examples:
        example = dict(row)
        path = packet["valuation"].get("paths", {}).get(row["day"])
        if path is not None:
            from .decision_environment import verify_path

            verify_path(path, row)
            example["path"] = path
        if row["day"] in events:
            article = facts[events[row["day"]]]
            require(
                article["use"] == "historical"
                and 0
                <= (date.fromisoformat(row["day"]) - date.fromisoformat(article["published"])).days
                <= 31,
                "当时尚未发表或相距过远的新闻不能解释当天环境。",
            )
            example.update(published=article["published"], summary=article["summary"])
        if row["day"] in later:
            entry = facts[later[row["day"]]]
            require(
                entry["use"] == "historical" and row["day"] < entry["published"] <= row["through"],
                "后续消息必须在参考日之后、所列价格区间内公开。",
            )
            example.update(later=entry["published"], update=entry["summary"])
        history.append(example)
    from .decision_environment import CUTS, band, validate_window

    validate_window(facts, packet["curves"]["price"])
    selected = keys | ancillary
    bands = {k: band(k, facts[k]["value"]) for k in CUTS if k in selected and "value" in facts[k]}
    # Only public display fields leave Python. No hidden receipts, channel data or raw snapshots.
    return {
        "day": end,
        "checked": packet["checked_at"][:16],
        "choice": view["headline"],
        "assumption": view["assumption"],
        "execution": view["execution"],
        "answer": view["resolution"],
        "recheck": view["recheck"],
        "limit": view["limit"],
        "other": view["readings"]["counter"]["reason"],
        "cost": view["alternative"],
        "purpose": scope["action"],
        "bands": bands,
        "assessment": {k: v for k, v in view.get("assessment", {}).items() if k != "refs"},
        "facts": {
            k: {
                field: value
                for field, value in facts[k].items()
                if field not in ("urls", "limit", "summary", "source")
            }
            for k in sorted(selected)
        },
        "curves": {k: packet["curves"][k] for k in sorted(keys)},
        "observations": packet["valuation"]["rows"],
        "news": original,
        "examples": history,
        "comparison": packet["valuation"].get("comparison", {}),
        "notes": {k: text for k, text in remarks.items() if k not in news},
    }


def photograph(html, *, still):
    """Capture a freshly composed, offline report. No existing browser profile or network."""
    from playwright.sync_api import Error, sync_playwright

    installed = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path=str(installed) if installed.is_file() else None,
                args=[
                    "--disable-background-networking",
                    "--disable-sync",
                    "--disable-component-update",
                ],
                headless=True,
            )
            try:
                page = browser.new_page(
                    viewport={"width": 1080, "height": 1800},
                    device_scale_factor=2,
                    offline=True,
                    java_script_enabled=True,
                )
                failures = []
                page.on("pageerror", lambda *_: failures.append(True))
                page.route("**/*", lambda route: route.abort())
                if not still:
                    # The one-curve print layout hides its controls.
                    page.emulate_media(media="print")
                page.set_content(html, wait_until="load", timeout=12000)
                page.wait_for_function("window.__CHART_READY__ === true", timeout=8000)
                page.evaluate("document.fonts.ready")
                checks = page.evaluate("window.__CHART_AUDIT__()")
                require(
                    not failures
                    and not (checks.get("checks") if isinstance(checks, dict) else checks),
                    "图上存在遮挡或与原表不符，请先核对。",
                )
                return page.locator("#figure-root").screenshot(type="png", timeout=8000)
            finally:
                browser.close()
    except Error as exc:
        raise ValueError("未能在本机生成完整静态图，请保留已核文字。") from exc
