"""One public set of comparisons for the usual brief, a direct question or a follow-up."""

from __future__ import annotations

from lei_signal.market_context.market_relations import comparisons

from .weekly_economy import read_context
from .weekly_summary import _day

_REGION = {"cn": "国内", "us": "美国"}
_CAUTION = "均价和指数都来自股价，各期限可比股票可能不同。月报只作背景。"
_LIMIT = "不按指标个数投票，也不据此改变买卖。"


def _headline(rows):
    lines = []
    cn = rows.get(("cn", "survey"))
    if cn:
        readings = cn["evidence"]["current"]
        if readings["production"] > 50 > readings["new_orders"]:
            lines.append("国内生产扩张，新订单没跟上。")
        elif readings["production"] < 50 < readings["new_orders"]:
            lines.append("国内新订单扩张，生产没跟上。")
        elif cn["state"] == "aligned":
            verb = "扩张" if readings["production"] > 50 else "收缩"
            lines.append(f"国内生产和新订单都在{verb}。")
    risk = rows.get(("us", "risk"))
    if risk and risk["state"] == "aligned":
        verb = "增加" if risk["evidence"]["index_change_pct"] < 0 else "减轻"
        lines.append(f"美国股债在共同日期内都显示压力{verb}。")
    elif risk and risk["state"] == "opposed":
        lines.append("美股和企业债反映的压力方向相反。")
    for market, name in _REGION.items():
        if (market, "survey" if market == "cn" else "risk") in rows:
            continue
        if price := rows.get((market, "participation")):
            if price["state"] == "opposed":
                lines.append(f"{name}指数与多数股票方向相反。")
            elif price["state"] == "aligned":
                lines.append(f"{name}指数与多数股票方向一致。")
    return "".join(lines) or "现有资料只能分项看，暂不判断大盘和经济是否相互印证。"


def _window(week):
    if not week.get("dates"):
        return "收盘待核"
    start, end = week["dates"][-2:]
    partial = "，本周尚未收完" if not week["full_week"] else ""
    return f"{_day(start)}至{_day(end)}{partial}"


def _plan(rows, markets):
    actions = []
    for market in markets:
        if market == "cn":
            survey = rows.get(("cn", "survey"))
            if survey:
                prod = survey["evidence"]["current"]["production"]
                orders = survey["evidence"]["current"]["new_orders"]
                if min(prod, orders) > 50:
                    actions.append("下月若订单或生产转为收缩，重看需求")
                else:
                    actions.append("下月若生产和订单都扩张，重看需求")
            else:
                actions.append("先补国内生产和订单原表")
        else:
            risk = rows.get(("us", "risk"))
            if risk:
                change = risk["evidence"]["index_change_pct"]
                if risk["state"] == "aligned" and change < 0:
                    actions.append("美股回升且企业债额外收益缩小时，再看压力是否缓解")
                else:
                    actions.append("美股下跌且企业债额外收益上升时，重查风险")
            else:
                actions.append("先等美国股债都有报价再比较")
    return "。".join(actions) + "。"


def _inventory(rows, week):
    market = week["market"]

    def found(k):
        return rows.get((market, k))

    lines = []
    if found("participation"):
        lines.append(f"{_window(week)}看指数涨跌有没有多数股票跟随。")
    if row := found("horizons"):
        lines.append(row["text_cn"])
    if row := found("margin"):
        lines.append(f"沪深300和两市融资余额只比到{_day(row['evidence']['period'])}。")
    if row := found("survey"):
        lines.append(f"{_day(row['evidence']['released'])}公布的" + row["text_cn"])
        if extra := found("inventory"):
            lines.append(extra["text_cn"])
    if row := found("credit"):
        lines.append(f"{_day(row['evidence']['released'])}公布融资总量和其中的贷款，核对两者增速。")
    if row := found("risk"):
        lines.append(
            f"对照标普500与高风险企业债，最近共同日期为{_day(row['evidence']['period'])}。"
        )
    if row := found("labor"):
        lines.append(
            f"{_day(row['evidence']['released'])}公布初次申请失业救济人数，单周和四周趋势分开看。"
        )
    if row := found("consumption"):
        lines.append(f"{_day(row['evidence']['released'])}公布的" + row["text_cn"])
    return "\n".join(["".join(lines[:2]), "".join(lines[2:])]).strip()


def _coverage(rows):
    gaps = []
    for market, region in _REGION.items():
        missing = [
            r["label_cn"] for r in rows if r["market"] == market and r["state"] == "unavailable"
        ]
        if missing:
            gaps.append(region + "、".join(missing) + "待核")
    for row in rows:
        e = row["evidence"]
        if e.get("stock_last") and e["stock_last"] != e["period"]:
            what = "沪深融资余额" if row["key"] == "margin" else "美国企业债数据"
            gaps.append(_day(e["stock_last"]) + what + "待核")
    return gaps


def _specific(report, valid):
    overlap = report["topic"] == "overlap"
    if overlap:
        notes = []
        shared = [
            region
            for m, region in _REGION.items()
            if (m, "participation") in valid and (m, "horizons") in valid
        ]
        if shared:
            notes.append("、".join(shared) + "的指数、上涨家数和均价比例都来自股价。")
        if ("cn", "survey") in valid:
            notes.append("国内生产、新订单等来自同一份制造业调查。")
        if ("cn", "credit") in valid:
            notes.append("社会融资总量已经包含实体人民币贷款。")
        if ("us", "labor") in valid:
            notes.append("美国单周申请失业救济人数已计入同一期的四周平均。")
        if ("us", "risk") in valid:
            notes.append("企业债来自另一市场，但和股价可能受同一事件影响。")
        return (
            "先把重复的信息合并，再判断有没有分歧。" if notes else "可比资料待核。",
            "\n".join(notes),
            "只比较同一时间段，月报和周行情分开核对。",
        )
    text = []
    for (market, key), row in valid.items():
        day = row["evidence"].get("released")
        label = _REGION[market] + "　"
        if day:
            label += _day(day) + "公布。"
        if key == "horizons":
            label += _day(row["evidence"]["period"]) + "收盘。"
        text.append(label + row["text_cn"])
    if not text:
        return "所问的两项缺少可比资料。", "", "等同一时期的原表齐全再看。"
    states = {r["state"] for r in valid.values() if r["state"] != "context"}
    verdict = {
        "aligned": "方向一致，不能由此推断因果。",
        "opposed": "两项给出的方向不同。",
        "different_horizons": "一个时间段的变化还没得到另一个时间段的确认。",
        "inconclusive": "两项还不能确定方向。",
    }
    title = (
        verdict.get(next(iter(states)), "分开看各项对照。")
        if len(states) == 1
        else "分开看各项对照。"
    )
    return (
        title,
        "\n".join(text),
        "".join(dict.fromkeys(r["next_check_cn"] for r in valid.values())),
    )


def _detailed(report, relations, valid, focus):
    watch = report["topic"] == "monitoring"
    markets = [w["market"] for w in report["markets"]]
    view = "每周看大盘和融资，经济数据按公布日更新。" if watch else _headline(valid)
    paragraphs, gaps = [], report["comparison_gaps"]
    for week in report["markets"]:
        market = week["market"]
        if watch:
            body = _inventory(valid, week)
        else:
            # A shorter first answer. All details, dates, groups and omitted
            # counterexamples remain available for the follow-up.
            lines = []
            for key in ("participation", "margin", "survey", "credit", "risk", "labor"):
                if row := valid.get((market, key)):
                    line = row["text_cn"]
                    if key == "participation":
                        line = _window(week) + "，" + line
                    lines.append(line)
            body = "\n".join(["".join(lines[:2]), "".join(lines[2:])]).strip()
        if body:
            paragraphs.append(_REGION[market] + "　" + body)
    note = _CAUTION if watch else "指数和上涨家数都来自股价。月报只作背景。"
    if "us" in markets:
        note += "美国样本未核齐官方名单。"
    if watch:
        note += "此处尚未接入同一批公司同一财年的盈利预测变化。"
    body = "\n\n".join(paragraphs)
    if focus or report["topic"] == "overlap":
        view, body, trigger = _specific(report, valid)
        note = "不同期限分开看。" if "horizons" in focus else ""
        if "horizons" in focus and "us" in markets:
            note += "美国样本未核齐官方名单。"
    else:
        trigger = _plan(valid, markets)
    # Existing price checks may have a more specific reason, e.g. inconsistent
    # index sources. Preserve that detail on the evidence path as well.
    gaps = list(dict.fromkeys(gaps))
    report["limitations"] = list(dict.fromkeys(filter(None, [*report["limitations"], *gaps, note])))
    report["gaps"] = list(dict.fromkeys([*report["gaps"], *gaps]))
    report["status"] = "missing" if not valid else "partial" if report["gaps"] else "complete"
    q = report["four_questions"]
    q["q1_current_view_cn"] = view
    q["q2_what_matters_most"].update(
        dominant_evidence_cn=body or "、".join(gaps),
        strongest_counterevidence_cn="".join(
            r["text_cn"] for r in relations if r["state"] in {"opposed", "different_horizons"}
        )
        or note
        or "分歧和一致都不能证明因果。",
        temporarily_ignore_cn=["同一总量和分项、同一调查的多个数字不作多次确认。"],
    )
    q["q3_meaning_for_you_cn"] = _LIMIT
    lean = q["q4_options_and_lean"]
    lean["ai_lean_reason_cn"] = _LIMIT
    lean["what_would_change_view_cn"] = trigger
    wait = "等缺项补齐再核对。" if gaps else "下次收盘和月报分别重看。"
    lean["continue_observing_spec"].update(waiting_for_cn=wait, revisit_triggers_cn=[trigger])
    lean["options"][0]["fit_cn"] = wait
    lean["options"][1]["fit_cn"] = "核对同一时段的报价、原表及相反证据。"
    lines = [view, body, "，".join(gaps) + "。" if gaps else "", note + _LIMIT, trigger]
    report["markdown"] = "\n\n".join(v for v in lines if v)


def attach_comparisons(report, cache, now, *, live, focus=()):
    weeks = report["markets"]
    economy = read_context(weeks, cache, now, live=live)
    rows = comparisons(weeks, economy)
    if focus:
        selected = set(focus)
        if "survey" in selected:
            selected.add("inventory")
        rows = [row for row in rows if row["key"] in selected]
        report["gaps"] = []
        report["limitations"] = []
        report["sources"] = []
        if not selected.intersection({"margin", "risk", "horizons"}):
            report["price_dates"] = {}
            report["markets"] = []
    valid = {(r["market"], r["key"]): r for r in rows if r["state"] != "unavailable"}
    # These are named observations, not a ranked list. The default brief truncates
    # lists to six items, which would drop every US comparison in a combined review.
    report["indicator_relations"] = {r["market"] + "_" + r["key"]: r for r in rows}
    report["comparison_gaps"] = _coverage(rows)
    report["sources"] = list(
        dict.fromkeys([*report["sources"], *(r["source_cn"] for r in valid.values())])
    )
    if report["topic"] in {"market", "market_and_sector"}:
        report["limitations"] = list(
            dict.fromkeys([*report["limitations"], *report["comparison_gaps"]])
        )
        # Keep the ordinary market brief concise. No mandatory macro dependency
        # for its original price question, and no silently treating missing as calm.
        chosen = [valid[key] for key in [("cn", "margin"), ("us", "risk")] if key in valid]
        if not chosen:
            return
        addition = "".join(r["text_cn"] for r in chosen)
        if any(r["evidence"]["period"] != r["evidence"]["stock_last"] for r in chosen):
            addition += "较晚的股指收盘没有配对数据。"
        if len(addition) + len(report["markdown"]) + 2 <= 650:
            parts = report["markdown"].split("\n\n")
            parts.insert(2, addition)
            report["markdown"] = "\n\n".join(parts)
            report["four_questions"]["q2_what_matters_most"]["dominant_evidence_cn"] += (
                "\n" + addition
            )
    else:
        _detailed(report, rows, valid, focus)
