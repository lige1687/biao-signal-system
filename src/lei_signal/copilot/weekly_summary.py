"""A review describes the evidence that changed. It does not infer a position or an order."""

from __future__ import annotations

from datetime import date


def _day(d):
    day = date.fromisoformat(d)
    return f"{day.month}月{day.day}日"


def _month(m):
    return f"{int(m[:4])}年{int(m[5:7])}月"


def _change(value):
    if value == 0:
        return "持平"
    if abs(value) < 0.01:
        return ("上涨" if value > 0 else "下跌") + "不足0.01%"
    return ("涨" if value > 0 else "跌") + f"{abs(value):.2f}%"


def _window(items):
    windows = {tuple(item["dates"]) for item in items if item.get("dates")}
    if not windows:
        return ""
    a, b, c = max(windows)
    head = (
        f"对照{a[:4]}年{_day(a)}、{_day(b)}、{_day(c)}收盘"
        if len(windows) == 1
        else "各市场按当地收盘日分别比较"
    )
    if any(r.get("before_first_close") for r in items):
        head += "，本周尚未收盘的市场看最近一整周"
    if any(not r["full_week"] for r in items if r.get("dates")):
        head += "，未收完的一周只算至已收盘日"
    return head + "。"


def _sample(row):
    observed = row.get("advancers")
    return (observed.get("held_list") or observed) if observed else None


def _market_view(r, detailed):
    name = r["index_cn"]
    index, stocks = r["index"], _sample(r)
    if index is None:
        return name + "涨跌待核"
    change = index["current_pct"]
    direction = "上涨" if change > 0 else "下跌" if change < 0 else "持平"
    if not stocks:
        return name + direction + "，逐只涨跌还不清楚"
    current = stocks["current"]
    label = (
        "周初名单中"
        if stocks is not r["advancers"]
        else "期末名单里"
        if r["market"] == "cn"
        else "登记样本里"
    )
    # Missing securities cannot decide a majority or the direction of a change.
    growing = current["up"] > stocks["previous"]["up"] + stocks["missing"]
    shrinking = current["up"] + stocks["missing"] < stocks["previous"]["up"]
    if detailed:
        if current["up"] * 2 > stocks["total"]:
            return name + direction + ("，但" if change <= 0 else "，") + label + "过半上涨"
        if current["down"] * 2 > stocks["total"]:
            return name + direction + ("，但" if change >= 0 else "，") + label + "过半下跌"
        return name + direction + "，没有足够证据说涨跌集中在哪一边"
    if growing and r["full_week"]:
        return name + direction + ("，但" if change <= 0 else "，") + label + "上涨的股票增多"
    if shrinking and r["full_week"]:
        return name + direction + ("，但" if change >= 0 else "，") + label + "上涨的股票减少"
    return _market_view(r, True)


def _numbers(r, show_dates, detailed):
    label, sample, index = r["index_cn"], _sample(r), r["index"]
    if show_dates and r.get("dates"):
        label += f"（{'、'.join(_day(d) for d in r['dates'])}）"
    parts = []
    if index:
        previous = "前一周" if r["before_first_close"] else "上周"
        current = (
            "最近一周" if r["before_first_close"] else "本周" if r["full_week"] else "本周至今"
        )
        parts.append(
            f"{label}{previous}{_change(index['previous_pct'])}，{current}{_change(index['current_pct'])}"
        )
    else:
        parts.append(label + "收盘未核齐")
    if sample:
        total, n = sample["total"], sample["common"]
        fixed = sample is not r["advancers"]
        pool = "周初名单" if fixed else "期末名单" if r["market"] == "cn" else "登记样本"
        count = f"同一批{n}只" if total == n else f"共{total}只，同一批{n}只可比"
        prior, current = sample["previous"], sample["current"]
        if r["full_week"]:
            parts.append(f"按{pool}，{count}，上涨从{prior['up']}只变为{current['up']}只")
        else:
            parts.append(
                f"按{pool}回看，{count}，上个整周{prior['up']}只涨，本周至今{current['up']}只涨"
            )
        if detailed:
            parts.append(
                f"按涨跌排序，居中的从{_change(prior['middle_pct'])}变为{_change(current['middle_pct'])}"
            )
        if fixed and r["advancers"]["swaps"]:
            end = r["advancers"]
            parts.append(
                f"本周已换{end['swaps']}只，改用期末名单是{end['common']}只中{end['current']['up']}只涨"
            )
        if before := r.get("prior_observation"):
            if (
                before["prior_up"] != prior["up"]
                or before["prior_common"] != n
                or not before["same_comparable_stocks"]
                or (not fixed and not before["same_list"])
            ):
                parts.append(
                    f"上周原记{before['prior_common']}只中{before['prior_up']}只涨，名单或资料有变"
                )
            elif before.get("review") == "revised":
                parts.append("重算的上周涨跌与原记录有差异，暂不判断能否延续")
            elif before.get("review") in {"continued", "reversed"} and not detailed:
                direction = "涨" if before["prior_middle_pct"] > 0 else "跌"
                new_direction = "涨" if current["middle_pct"] > 0 else "跌"
                parts.append(f"同一批股票按涨跌排序，居中的上周{direction}，本周{new_direction}")
    return "。".join(parts) + "。"


def _breadth_text(weeks):
    statements = []
    for row in weeks:
        if b := row.get("breadth"):
            statements.append(
                f"{row['pool_cn']}从{b['previous_pct']:.2f}%变为{b['current_pct']:.2f}%"
            )
    if not statements:
        return "缺少连续两期的价格位置，无法交叉核对。"
    return "高于50日均价的比例，" + "，".join(statements) + "。"


def _divergence(weeks):
    return next(
        (
            r
            for r in weeks
            if r["index"]
            and _sample(r)
            and r["index"]["current_pct"] < 0
            and _sample(r)["current"]["up"] * 2 > _sample(r)["total"]
        ),
        None,
    )


def _market_summary(weeks, detailed, different):
    view = "。".join(_market_view(r, detailed) for r in weeks) + "。"
    facts = "\n".join(_numbers(r, different, detailed) for r in weeks)
    counter = _breadth_text(weeks)
    if detailed:
        counter += (
            "站上均价和本周上涨是两件事。分清大公司带动多少，还需核对逐日名单、权重和分红拆股。"
        )
    elif _divergence(weeks):
        counter += "这些都来自股价，无法单独确认企稳。"
    else:
        counter += "这些数据同样来自股价，缺少盈利或需求变化的独立印证。"
    return view, facts, counter


def _sector_summary(industry, different=False, *, short=False):
    prices = industry["prices"]
    facts = "".join(
        p["name_cn"]
        + (f"（{'、'.join(_day(d) for d in p['dates'])}）" if different else "")
        + f"前一周{_change(p['previous_pct'])}，"
        f"{'最近一周' if p['full_week'] else '本周至今'}{_change(p['current_pct'])}。"
        for p in prices
    )
    if not prices:
        view = "半导体这周的价格变化待核。"
    else:
        moves = [p["current_pct"] for p in prices]
        trend = (
            "回落"
            if max(moves) < 0
            else "上涨"
            if min(moves) > 0
            else "持平"
            if not any(moves)
            else "方向不同"
        )
        subject = (
            "半导体行情"
            if len(prices) > 1
            else ("国内半导体基金价格" if prices[0]["market"] == "cn" else "美国费城半导体指数")
        )
        view = f"{subject}{trend}，行业需求是否转向还不能确定。"
    if report := industry.get("company"):
        facts += (
            f"{_day(report['filed'])}披露的台积电{_month(report['period'])}营收比去年同期"
            f"{_change(report['year_pct'])}，比上月{_change(report['month_pct'])}。"
        )
    context = industry.get("context", {})
    if not short and (quarter := context.get("earnings")):
        facts += (
            f"{_day(quarter['released'])}博通披露，{quarter['year']}财年第{quarter['quarter']}季"
            f"人工智能半导体实际收入从上季的{quarter['previous'] * 10:g}亿美元"
            f"变为{quarter['current'] * 10:g}亿美元。"
        )
    counter = ""
    if exports := context.get("exports"):
        counter += (
            f"韩国{_day(exports['released'])}公布，半导体出口额从{_month(exports['previous_period'])}"
            f"约{exports['previous']:g}亿美元变为{_month(exports['period'])}约{exports['current']:g}亿美元。"
            "金额受价格影响，不能推算销量。"
        )
    if short and context.get("exports"):
        return view, facts, counter + "一家公司的营收也不代表全行业。"
    if capacity := industry["monthly"].get("capu_pct"):
        prev = _month(capacity["previous"]["data_date"])
        last = _month(capacity["data_date"])
        if output := context.get("production"):
            version = "修订" if output["revision"] else "发布"
            counter += (
                f"按美联储{_day(output['released'])}{version}的数据，{prev}至{last}，"
                f"美国半导体及其他电子元件产出指数从{output['previous']:.2f}变为{output['current']:.2f}，"
                f"产能利用率从{capacity['previous']['value']:.2f}%变为{capacity['value']:.2f}%。"
            )
        else:
            counter += (
                f"美国半导体及其他电子元件产能利用率从{prev}"
                f"的{capacity['previous']['value']:.2f}%变为{last}的{capacity['value']:.2f}%。"
            )
    else:
        counter += "缺少美国工厂连续两个月的开工情况。"
    counter += "生产情况和单家公司营收都不能代表全行业的订单和利润。"
    return view, facts or "本期公司与价格资料未核齐。", counter


def _next(topic, incomplete, attribution, weeks):
    chip = topic == "semiconductor"
    if incomplete:
        why = "先补缺失的读数，已有资料只解释能核对的部分。"
        wait = "等所缺的同一时期原始资料，再重看这次判断。"
        trigger = "同一天的收盘和名单或对应月份的原件补齐后重看。"
    elif attribution:
        why = "先看涨跌是否扩散，暂时不能把指数变化归到少数公司。"
        wait = "等逐日权重、分红拆股和股票名单核齐。"
        trigger = "逐只计算后，再看少数公司到底带动了多少。"
    elif chip:
        why = "我倾向先看订单和利润，单周股价解释不了需求变化。"
        wait = "等下份销售与订单报告，核对厂商盈利是否跟上。"
        trigger = "多家厂商的订单和利润一起改善或转弱时，重看需求方向。"
    else:
        why = "先观察，这周的变化还不足以调整买卖计划。"
        wait = "下次周收盘按原名单再算。"
        trigger = "若上涨家数增加且指数转强，进一步查机会。两者一起走弱，先复查风险。"
        split = _divergence(weeks)
        if split and split["full_week"]:
            index = split["index_cn"]
            trigger = f"若{index}再跌且过半股票也跌，回升就没延续。指数和多数股票一起涨，再查机会。"
            if any(
                r is not split
                and r.get("full_week")
                and r.get("index")
                and r["index"]["current_pct"] < 0
                and r["market"] == "us"
                and _sample(r)
                and _sample(r)["current"]["down"] * 2 > _sample(r)["total"]
                for r in weeks
            ):
                trigger += "美国样本若仍过半下跌，先查风险。"
        elif topic == "participation":
            trigger = "若指数和多数股票持续反向，优先核对大公司各自的影响。"
        if topic == "market_and_sector":
            trigger += "行业另核新订单和利润。"
    cost = "可能错过最早一段变化。"
    observe = dict(
        waiting_for_cn=wait,
        why_worth_waiting_cn="分清短期波动与持续变化。",
        waiting_cost_cn=cost,
        revisit_triggers_cn=[trigger],
    )
    options = [
        dict(
            option_id="observe", title_cn="先观察", is_ai_preferred=True, fit_cn=wait, cost_cn=cost
        ),
        dict(
            option_id="inspect",
            title_cn="现在核对依据",
            is_ai_preferred=False,
            fit_cn="核对原厂订单和行业销售。" if chip else "核对成分变化与大公司对指数涨跌的贡献。",
            cost_cn="需要更完整的原始资料，不能由现有读数直接推出。",
        ),
    ]
    return dict(
        ai_preferred_option_id="observe",
        ai_lean_reason_cn=why,
        options=options,
        continue_observing_spec=observe,
        what_would_change_view_cn=trigger,
    )


def summarize(topic, weeks, industry, now, *, attribution=False, unnamed=False, sample_only=False):
    parts = weeks + ([industry] if industry else [])
    gaps = [msg for p in parts for msg in p["gaps"]]
    missing = all(p["status"] == "missing" for p in parts)
    status = "missing" if missing else "partial" if gaps else "complete"
    prices = industry["prices"] if industry else []
    readings = weeks + prices
    different = len({tuple(r["dates"]) for r in readings if "dates" in r}) > 1
    if weeks:
        view, facts, counter = _market_summary(weeks, topic == "participation", different)
        if industry:
            sv, sf, sc = _sector_summary(industry, different, short=True)
            view += sv
            facts += "\n" + sf
            counter += sc
    else:
        view, facts, counter = _sector_summary(industry, different)
    lean = _next(topic, bool(gaps), attribution, weeks)
    obs = lean["continue_observing_spec"]
    meaning = lean["ai_lean_reason_cn"]
    questions = {
        "q1_current_view_cn": view,
        "q2_what_matters_most": dict(
            dominant_evidence_cn=facts,
            strongest_counterevidence_cn=counter,
            temporarily_ignore_cn=["同一份价格衍生的多个读数不重复计算。"],
            approved_research=[],
        ),
        "q3_meaning_for_you_cn": meaning,
        "q4_options_and_lean": lean,
    }
    if attribution:
        gaps.append("未核齐当期逐股贡献")
        if not missing:
            status = "partial"
    notes = []
    if topic == "participation":
        notes.append("指数看收盘点位，股票按分红拆股调整后的价格比较。")
    if sample_only:
        gaps.append("上涨家数只覆盖所列样本，全市场家数待核")
        if not missing:
            status = "partial"
    if unnamed or sample_only:
        view = "以" + "和".join(r["index_cn"] for r in weeks) + "为例。" + view
        questions["q1_current_view_cn"] = view
    if any(w["market"] == "us" and (w["breadth"] or w["advancers"]) for w in weeks):
        notes.append("美国样本未核齐官方名单。")
    context = industry.get("context", {}) if industry else {}
    if weeks:
        context = {k: v for k, v in context.items() if k != "earnings"}
        if "exports" in context:
            context = {"exports": context["exports"]}
    if (
        industry
        and industry["monthly"]
        and "production" not in context
        and not (weeks and "exports" in context)
    ):
        notes.append("开工情况按统计月份比较，发布时间待核。")
    background = {}
    if industry and (report := industry.get("company")) and report.get("separate_recheck"):
        background[(report["checked_at"][:10], True)] = ["台积电月报"]
    for key, label in [
        ("exports", "韩国出口"),
        ("production", "美国生产"),
        ("earnings", "博通季报"),
    ]:
        rec = context.get(key, {})
        if rec.get("background_only"):
            proof = (rec["checked_at"][:10], rec.get("separate_recheck", False))
            background.setdefault(proof, []).append(label)
    for (day, separate), labels in background.items():
        checked = _day(day)
        note = f"{checked}已另查原件" if separate else f"沿用{checked}核过的原表作背景"
        gaps.append(f"{'、'.join(labels)}自动更新未核到，{note}")
        if not missing:
            status = "partial"
    sources = []
    for week in weeks:
        if week["index"]:
            sources.append(week["index"]["source_cn"])
        if sample := week["advancers"]:
            if week["market"] == "cn":
                sources.append("中证指数公司名单")
            sources.append(sample["price_source_cn"])
        if week["breadth"]:
            sources.append(week["pool_cn"] + "日线汇总")
    if industry:
        sources.extend(p["source_cn"] for p in prices)
        if industry["company"]:
            sources.append("台积电月报原件")
        if context.get("exports"):
            sources.append("韩国产业通商部")
        if context.get("earnings"):
            sources.append("博通季报")
        if industry["monthly"].get("capu_pct"):
            sources.append("美联储月报")
    sources = list(dict.fromkeys(sources))
    lines = [
        view,
        _window(readings) + facts,
        counter,
        meaning,
        obs["waiting_for_cn"] + lean["what_would_change_view_cn"] + "等待" + obs["waiting_cost_cn"],
    ]
    omitted = [g for g in gaps if g != "未核齐当期逐股贡献"]
    if omitted:
        lines.append("、".join(dict.fromkeys(omitted)) + "。")
    if notes:
        lines.append("".join(notes))
    if sources and topic != "market_and_sector":
        lines.append("资料来自" + "、".join(sources) + "。")
    return {
        "topic": topic,
        "status": status,
        "checked_at": now.isoformat(),
        "price_dates": {
            ("sector_" if "name_cn" in item else "") + item["market"]: item["dates"]
            for item in readings
            if item.get("dates")
            and (
                item.get("index")
                or item.get("advancers")
                or item.get("breadth")
                or "closes" in item
            )
        },
        "markets": weeks,
        "industry": industry,
        "gaps": gaps,
        "sources": sources,
        "limitations": list(dict.fromkeys([*gaps, *notes])),
        "basis": "public_observation_only",
        "four_questions": questions,
        "markdown": "\n\n".join(lines),
    }
