"""Make the existing price comparisons visible without treating them as forecasts."""

from __future__ import annotations

from lei_signal.market_context.market_relations import comparisons

from .weekly_summary import _day

_CAUTION = "各期限样本可不同，都是股价，不能算多份证据。"
_NEXT = "下次周收盘，再看能否有过半股票站上50日均价。只涨几天不能确认趋势。"


def _horizons(row, detailed):
    data = row["evidence"]
    levels = data["levels"]
    windows = ("20", "50", "200")
    if any(levels[k]["above"] * 2 == levels[k]["eligible"] for k in windows):
        return row["text_cn"]
    major = [k + "日" for k in windows if levels[k]["above"] * 2 > levels[k]["eligible"]]
    if len(major) == 3:
        view = "三个期限都过半"
    elif not major:
        view = "三个期限都没过半"
    else:
        view = "只有" + "、".join(major) + "过半"
    rates = "、".join(f"{levels[k]['pct']:.2f}%" for k in windows)
    details = "分别占" + rates + "，" if detailed else ""
    return f"{data['universe']}高于各自20日、50日、200日均价的股票，{details}{view}。"


def _coverage(row):
    data = row["evidence"]
    up, down, total = data["up"], data["down"], data["total"]
    missing = total - data["eligible"]
    if missing and 2 * max(up, down) > total:
        other = "跌" if up > down else "涨"
        return f"缺的{missing}只即使全{other}，也不改变多数方向。"
    return ""


def _reading(week, rows, detailed):
    market = week["market"]
    prices = rows.get((market, "participation"))
    levels = rows.get((market, "horizons"))
    if not (prices or levels):
        return ""
    start, end = week["dates"][-2:]
    when = f"{_day(start)}至{_day(end)}收盘" if prices and detailed else f"{_day(end)}收盘"
    lines = []
    if prices and detailed:
        lines.append(prices["text_cn"] + _coverage(prices))
    if levels:
        lines.append(_horizons(levels, detailed))
    return when + "，" + "".join(lines) if lines else ""


def add_breadth(report, weeks):
    """Keep the alerts' cutoff and outcome status independent of current price coverage."""
    standalone = report["topic"] == "alert_evidence"
    focused = report["topic"] == "participation"
    relations = report.get("indicator_relations")
    pairs = relations.values() if relations else comparisons(weeks, {})
    rows = {
        (r["market"], r["key"]): r
        for r in pairs
        if r["key"] in {"participation", "horizons"} and r["state"] != "unavailable"
    }
    if not rows or (standalone and report["status"] == "missing"):
        return
    parts = [_reading(w, rows, focused) for w in weeks]
    body = "\n".join(filter(None, parts))
    gaps, notes = [], []
    for w in weeks:
        market = w["market"]
        if (market, "horizons") not in rows:
            gaps.append(w["pool_cn"] + "的不同期限均价比例待核")
        if (market, "participation") not in rows:
            gaps.append(w["index_cn"] + "和逐只涨跌未核齐")
        if market == "us":
            notes.append("美国样本未核齐官方名单。")
    if standalone:
        report["markets"] = weeks
        for w in weeks:
            if w.get("dates") and any(m == w["market"] for m, _ in rows):
                report["price_dates"]["breadth_" + w["market"]] = w["dates"]
            gaps.extend(w["gaps"])
            sample = w.get("advancers") or {}
            missing = (sample.get("held_list") or sample).get("missing")
            if missing:
                gaps.append(f"{w['index_cn']}样本缺{missing}只可比价格")
        report["sources"] = list(
            dict.fromkeys(report["sources"] + [r["source_cn"] for r in rows.values()])
        )
    extra = [g for g in dict.fromkeys(gaps) if g not in report["gaps"]]
    report["gaps"] = report["gaps"] + extra
    if report["gaps"] and report["status"] == "complete":
        report["status"] = "partial"
    caution = _CAUTION + "".join(notes)
    if any(w["market"] == "cn" for w in weeks):
        caution = "沪深300与沪深北范围不同。" + caution
    report["limitations"] = list(dict.fromkeys([*report["limitations"], *extra, caution]))
    q = report["four_questions"]
    evidence = q["q2_what_matters_most"]
    lean = q["q4_options_and_lean"]
    if not body:
        if standalone and extra:
            report["markdown"] += "\n" + "。".join(extra) + "。"
        return
    evidence["breadth_cn"] = body
    evidence["strongest_counterevidence_cn"] += caution
    lean["what_would_change_view_cn"] = _NEXT + lean["what_would_change_view_cn"]
    lean["continue_observing_spec"].setdefault("revisit_triggers_cn", []).insert(0, _NEXT)
    if focused:
        counter = evidence["strongest_counterevidence_cn"]
        evidence["dominant_evidence_cn"] = body + "\n" + evidence["dominant_evidence_cn"]
        lines = [body, counter, _NEXT, "。".join(report["gaps"])]
    elif standalone:
        lines = [report["markdown"], body, _NEXT, caution, "。".join(extra)]
    else:
        return
    report["markdown"] = "\n".join(x.rstrip("。") + "。" for x in lines if x)
