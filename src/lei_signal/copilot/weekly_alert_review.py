"""Public weekly review of observations only. Never send notices or read accounts."""

from __future__ import annotations

_NAMES = {
    "cn-offshore-fxi-ma120": "在美上市的中国大盘基金走势",
    "cn-us-10y-spread": "中美十年期国债利率差",
    "cn-emb-ma120": "新兴市场美元债基金走势",
    "cn-dividend-lead": "国内高股息股票相对大盘表现",
    "cn-broad-etf-12w-flow": "国内宽基基金份额变化",
    "cn-downside-vol": "国内股市下跌时的波动",
    "cn-credit-spread-3y": "国内企业与政府发债利率差",
    "cn-credit-pulse": "国内新增融资的变化",
    "cn-50-option-panic": "上证50期权反映的担忧",
    "cn-crash-cascade-5d": "国内大跌股票占比",
    "cn-usdcny-stress": "人民币汇率变化",
    "us-krw-stress": "韩元汇率变化",
    "us-ks11-ma120": "韩国股指走势",
    "us-panic-bottom": "美国市场恐慌后的变化",
    "us-thrust": "美股快速上涨",
    "us-spy-month-end-ma200": "标普500基金月末与200日均价比较",
    "us-xly-xlp-ma120": "美国可选消费与必需消费的相对表现",
    "us-sox-ma120": "美国半导体指数与半年均价比较",
    "us-dxy-6m-surge": "美元指数半年变化",
    "us-2y-yield-hike": "美国两年期国债利率变化",
}


def _side(data, side):
    label = "风险" if side == "defense" else "机会"
    chosen = {k: r for k, r in data["signals"].items() if r["side"] == side}
    if not chosen:
        return label + "资料待核。"
    firsts = sorted(((d, k) for k, r in chosen.items() for d in r["first_in_five"]), reverse=True)
    observations = []
    if not any(r["latest"] for r in chosen.values()):
        return label + "最新资料不足。"
    if not firsts and any(r["recent_missing"] for r in chosen.values()):
        return label + "观察未核齐，暂不统计新触发。"
    for day, k in firsts[:2]:
        latest = chosen[k]["latest"]
        note = (
            "最近状态待核"
            if not latest
            else ("最近已解除" if latest["state"] == "off" else "最近仍符合")
        )
        name = _NAMES[k]
        if k == "cn-credit-spread-3y":
            name += "进入近五年最高的15%"
        else:
            name += "达到观察条件"
        observations.append(f"{day[5:7]}月{day[8:]}日{name}（{note}）")
    if observations:
        text = "、".join(observations)
        if len(firsts) > 2:
            text += f"等{len(firsts)}次"
        return f"{label}方面，{text}。"
    return f"已核的{label}观察中，近五个交易日没有可确认的新触发。"


def _monthly_comparisons(tracking):
    """One dated source per question. Only compare signs when both have matured."""
    stats = tracking.get("by_observation", {})
    lines = []
    for key, high, low in (
        ("shipments_up", "出货额增加", "未增加"),
        ("inventory_down", "库存下降", "未下降"),
    ):
        for tag, result in (("business", "下三个月出货增加"), ("relative", "半导体跑赢大盘")):
            if key not in stats:
                continue
            yes, no = (stats[key][sign][tag] for sign in ("yes", "no"))
            if yes["n"] and no["n"]:
                lines.append(
                    f"{high}的{yes['n']}个月末，有{yes['hits']}次{result}，"
                    f"{low}的{no['n']}个月末有{no['hits']}次。"
                )
    if lines:
        lines.append("比较期可能重合，未证明额外预测能力。")
    return "".join(lines)


def _industry_note(tracking):
    fact = tracking.get("latest")
    if not fact:
        return "美国电子业出货额和库存的同期原表待核，暂不判断行业机会。"

    def month(key):
        x = fact[key]
        year = x[:4] + "年" if x[:4] != fact["published_on"][:4] else ""
        return year + str(int(x[-2:])) + "月"

    def change(x):
        if x == 0:
            return "持平"
        return ("增加" if x > 0 else "减少") + f"{abs(x):.2f}%"

    fact_text = (
        f"美国计算机及电子产品（含芯片），{fact['published_on']}公布。"
        f"{month('recent_start')}至{month('period')}出货额比"
        f"{month('prior_start')}至{month('prior_end')}{change(fact['shipments_pct'])}，"
        f"{month('period')}末库存比{month('prior_end')}末{change(fact['inventory_pct'])}。"
    )
    text = [fact_text + "出货额还会受售价影响。"]
    items = [r for r in tracking["rows"] if r["status"] == "observed"]
    missing = len(tracking["rows"]) - len(items)
    if missing:
        text.append(f"有{missing}个月末缺当时可查的月报。")
    if items:
        ready = [r for r in items if r["relative"] is not None]
        business = [r for r in items if r["business"] is not None]
        at = items[-1]
        text.append(
            f"共{len(items)}个月末，出货变化已核{len(business)}次，行业相对大盘已核{len(ready)}次。"
        )
        if business:
            b = business[-1]
            text.append(
                f"从{b['date']}看，随后三个月出货额比前三个月{b['business']['change_pct']:+.2f}%。"
            )
        if ready:
            r = ready[-1]
            res = r["relative"]
            text.append(
                f"从{r['start']}起120个交易日，美国半导体基金涨跌{res['sector_pct']:+.2f}%，"
                f"与标普500基金相差{res['vs_market_pct']:+.2f}个百分点。"
                f"同期从高点最多回落{abs(res['drawdown_pct']):.2f}%。各月可能重叠。"
            )
        elif at["sector_status"] == "waiting" and at["due"]:
            text.append(f"最近一次要等到{at['due']}收盘。")
        else:
            text.append("行业基金与大盘的同日价格或到期日待核。")
    elif tracking.get("next_observation"):
        text.append(f"{tracking['next_observation']}收盘后首次按月对照，尚无到期结果。")
    return "".join(text) + _monthly_comparisons(tracking)


def _risk_result(name, score):
    """Never score a second alert on the same decline as another crisis."""
    parts = [f"{name}，"]
    if score["episodes"]:
        parts.append(f"{score['episodes']}段已核下跌中漏了{score['missed_episodes']}段。")
    else:
        parts.append("可提前判断的日期里没有已核实的下跌。")
    if score["firsts"]:
        parts.append(f"可评的{score['firsts']}次首报中误报{score['false']}次。")
    if score["late_firsts"]:
        parts.append(f"另有{score['late_firsts']}次已晚，单列。")
    if score["repeat_hits"]:
        parts.append(f"{score['repeat_hits']}次报在同一段，不重复记功。")
    if score["worst_missed_pct"] is not None:
        parts.append(f"漏掉的下跌中最深比起点低{abs(score['worst_missed_pct']):.2f}%。")
    if score["first_lead_per_episode"] is not None:
        parts.append(
            f"每段首次报对距跌满一成的中位数是{score['first_lead_per_episode']:g}个交易日。"
        )
    same = score["same_count"]
    if same["count"]:
        parts.append(
            f"事后同选{same['count']}次，按20日跌幅找到{same['simple_episodes']}段，"
            f"误报{same['simple_false']}次。按提醒找到{same['observed_episodes']}段，"
            f"误报{same['observed_false']}次。"
        )
    if same["common_episodes"]:
        parts.append(
            f"都找到的{same['common_episodes']}段里，提醒更早{same['observed_earlier']}段，"
            f"看跌幅更早{same['simple_earlier']}段。"
        )
    return "".join(parts)


def _misses(score):
    return score.get("missed_episodes", 0) or score.get("late_firsts", 0)


def weekly_alert_report(cache, now, markets):
    plan = "仅凭这些记录，没有依据改原定投。额外加买要另核价格、限额、费用和持仓重合。"
    caveat = "指标记录不能证明本人看到提醒。价格比较未另核分红、费用和汇率，个人效果待核。"
    try:
        from lei_signal.research.alert_evidence import review

        data = review(cache, now, markets)
        if not set(data["signals"]).issubset(_NAMES):
            raise ValueError("待核对指标含义")
    except (ImportError, ValueError, TypeError, KeyError, OSError, AttributeError, OverflowError):
        data = dict(
            markets={}, signals={}, gaps=["本次无法核实原始观察记录，不判断风险和机会是否出现。"]
        )
    gaps = data["gaps"]
    industry_text = ""
    sources = []
    if "us" in markets:
        from lei_signal.research.industry_followup import audit

        tracking = audit(cache, now)
        data["industry_observations"] = tracking
        industry_text = _industry_note(tracking)
        if tracking["latest"]:
            sources.append(tracking["source"])
            if any(row.get("relative") for row in tracking["rows"]):
                sources.append("本机美国半导体、标普500和纳指100基金的收盘价")
        elif data["markets"]:
            gaps.append(industry_text)
    dates = {k: [v["through"]] for k, v in data["markets"].items()}
    labels = {"cn": "国内", "us": "美国"}
    through = "、".join(labels[m] + "截至" + ds[0] for m, ds in dates.items())
    view = _side(data, "defense") + _side(data, "opportunity") if dates else gaps[0]
    if (
        dates
        and (data["signals"].get("us-sox-ma120", {}).get("latest") or {}).get("state")
        == "continued"
    ):
        view += "美国半导体走势偏弱仍在持续，不能据此推断纳指会大跌。"
    n = sum(s["count"] for s in data["markets"].values())
    changed = sum(s["both_states"] for s in data["markets"].values())
    judged = [r for r in data["signals"].values() if r["score"]["firsts"]]
    progress = f"{n}项中有{changed}项既有触发记录也有未触发记录。" if dates else ""
    has_misses = any(
        _misses(r["score"]) for r in data["signals"].values() if r["side"] == "defense"
    )
    if judged or has_misses:
        if judged:
            progress += f"有{len(judged)}项已有到期首报，日期可能重合，不跨指标相加。"
        else:
            progress += "尚无可评价的及时首报，仍核对漏报和迟报。"
        # Show one example per purpose in stable order, independent of performance.
        for side in ("defense", "opportunity"):
            entry = next(
                (
                    (k, r)
                    for k, r in data["signals"].items()
                    if r["side"] == side
                    and (r["score"]["firsts"] or (side == "defense" and _misses(r["score"])))
                ),
                None,
            )
            if entry is None:
                continue
            k, item = entry
            s = item["score"]
            if side == "defense":
                progress += _risk_result(_NAMES[k], s)
                continue
            else:
                progress += (
                    f"{_NAMES[k]}，{s['firsts']}次首报后有{s['hit']}次收涨，"
                    f"全部可比日期收涨比例为{s['ordinary_rate_pct']:.1f}%。"
                )
                if s["first_minus_other_pct"] is not None:
                    gap = s["first_minus_other_pct"]
                    progress += f"首报与其他日期的平均涨跌相差{gap:+.2f}个百分点。"
                progress += f"期间从高点最多回落{abs(s['worst_drawdown_pct']):.2f}%。"
            same = s["same_count"]
            if same["count"]:
                progress += (
                    f"事后同样选{same['count']}次，按过去20个交易日跌幅选中{same['simple_hits']}次，"
                    f"按提醒选中{same['first_hits']}次。"
                )
            if cash := item["prepaid_cash_example"]:
                gap = cash["median_vs_split_pct"]
                if gap is not None:
                    progress += (
                        f"另看已备好的钱，一次投相对分六次投的收益差中位数为{gap:+.2f}个百分点。"
                    )
    elif dates:
        progress += "尚无能评判提前效果的到期首报。"
    check = (
        "风险看60个交易日内会不会再跌一成。大盘机会看120个交易日后比平时好多少，"
        "行业另比同期大盘。一次投和分六次投只比较已经备好的钱。"
    )
    if sum(r["side"] == "opportunity" for r in data["signals"].values()) == 3:
        check += "三项机会提醒只看大盘，纳指和半导体没有专属机会提醒。"
    if not dates:
        view = "、".join(gaps)
    data["checks"] = {
        "understanding": "check_sources_and_scope",
        "risk": "compare_first_warning_and_misses",
        "opportunity": "compare_ordinary_dates_and_market",
        "personal_effect": data.get("plan_comparison", "not_evaluated"),
    }
    text = [
        view,
        plan,
        (through + "。") if through else "",
        progress,
        industry_text,
        *gaps,
        check,
        caveat,
    ]
    return dict(
        topic="alert_evidence",
        status="missing" if not dates else "partial" if gaps else "complete",
        checked_at=now.isoformat(),
        price_dates=dates,
        markets=[],
        industry=None,
        gaps=gaps,
        sources=(["本机逐日保存的市场观察及对应收盘价"] if dates else []) + sources,
        limitations=[*gaps, caveat],
        basis="public_observation_only",
        alert_evidence=data,
        markdown="\n".join(dict.fromkeys(t for t in text if t)),
        four_questions=dict(
            q1_current_view_cn=view,
            q2_what_matters_most=dict(
                dominant_evidence_cn=progress,
                industry_review_cn=industry_text,
                strongest_counterevidence_cn=caveat,
                temporarily_ignore_cn=[],
                approved_research=[],
            ),
            q3_meaning_for_you_cn=plan,
            q4_options_and_lean=dict(
                ai_preferred_option_id="observe",
                ai_lean_reason_cn=plan,
                options=[],
                continue_observing_spec=dict(
                    waiting_for_cn="等待完整结果。", waiting_cost_cn="可能错过上涨。"
                ),
                what_would_change_view_cn="不同阶段都比同次数的简单对照更早或更准，再评估是否值得改。",
            ),
        ),
    )


def four_checks(report):
    """Short answer for the acceptance question. Detailed evidence stays attached."""
    data = report["alert_evidence"]
    if not data["markets"]:
        return
    item = data.get("industry_observations", {})
    fact = item.get("latest")
    through = "、".join(
        ("国内" if k == "cn" else "美国") + v["through"] for k, v in data["markets"].items()
    )
    known = (
        f"截至{fact['period']}，美国电脑与电子业近三个月出货额比前三个月"
        f"{fact['shipments_pct']:+.2f}%，库存比三个月前{fact['inventory_pct']:+.2f}%。"
        "金额受售价影响，不能推出芯片销量。"
        if fact
        else "电子业报告日期或版本待核。"
    )
    observed = item.get("by_observation", {})
    business = observed.get("ordinary", {}).get("business", {})
    if business.get("n"):
        known += (
            f"已有{business['n']}个月末能核实后三个月，"
            f"其中{business['hits']}次出货额增加，月份可能重叠。"
        )
    elif fact:
        known += "后续三个月还待核对。"
    if observed.get("missing"):
        known += f"另有{observed['missing']}个月末缺当时月报。"
    risk = [r["score"] for r in data["signals"].values() if r["side"] == "defense"]
    opp = [r["score"] for r in data["signals"].values() if r["side"] == "opportunity"]

    def status(scores):
        done = sum(r["firsts"] > 0 for r in scores)
        if not scores:
            return "没有可核的记录。"
        if not done:
            return f"{len(scores)}项中尚无可评价的到期首报。"
        return f"{len(scores)}项中已有{done}项可查到期首报，同一轮行情可能重复。"

    rel = [r for r in item.get("rows", []) if r.get("relative")]
    if rel:
        last = rel[-1]
        relative = last["relative"]
        extra = (
            f"从{last['start']}起120个交易日，美国半导体基金涨跌"
            f"{relative['sector_pct']:+.2f}%，相对标普500基金{relative['vs_market_pct']:+.2f}个百分点。"
            f"期间从高点最多回落{abs(relative['drawdown_pct']):.2f}%。"
        )
    elif item.get("next_observation") and not item["rows"]:
        extra = f"{item['next_observation']}收盘后首次对照美国半导体和大盘，等120个交易日再看。"
    else:
        extra = "美国半导体与大盘尚无完整的同期结果。"
    data["checks"].update(
        understanding="source_checked" if fact else "unverified",
        risk=dict(monitored=len(risk), with_mature_firsts=sum(x["firsts"] > 0 for x in risk)),
        opportunity=dict(
            monitored=len(opp),
            with_mature_firsts=sum(x["firsts"] > 0 for x in opp),
            industry_windows=len(rel),
        ),
    )
    lines = [
        "目前没有足够依据改变投法。" + through + "收盘。",
        "① 市场事实　" + known,
        "② 风险　" + status(risk) + "按60个交易日内再跌一成核对提前和漏报。",
        "③ 大盘机会　" + status(opp) + extra,
        "④ 操作　一次投和分六次投只比已备好的钱。按月到账的原定投另对账，公开问答不读账户。",
    ]
    if any(r["firsts"] for r in risk + opp) or any(map(_misses, risk)):
        lines.append(report["four_questions"]["q2_what_matters_most"]["dominant_evidence_cn"])
    if rel:
        lines.append("按收盘价比较，未另核分红、汇率和费用。")
    if comparison := _monthly_comparisons(item):
        lines.append(comparison)
    lines.extend(g for g in report["gaps"] if g not in lines)
    report["markdown"] = "\n".join(lines)
    report["four_questions"]["q1_current_view_cn"] = lines[0]
    report["four_questions"]["q2_what_matters_most"]["acceptance_cn"] = report["markdown"]


def _company_and_production(industry):
    if not industry:
        return ""
    company = industry.get("company")
    production = (industry.get("context") or {}).get("production")
    if not company or not production or production.get("background_only"):
        return ""
    if not company.get("period") or company["period"] != production.get("period"):
        return ""
    if not all(
        type(value) in (int, float)
        for value in (
            company.get("year_pct"),
            company.get("month_pct"),
            production.get("change_pct"),
            production.get("capacity_change_pp"),
        )
    ):
        return ""
    return (
        f"{company['period']}台积电营收同比{company['year_pct']:+.1f}%，"
        f"环比{company['month_pct']:+.1f}%。同月美国半导体及其他电子元件产出"
        f"环比{production['change_pct']:+.2f}%，产能利用率变化"
        f"{production['capacity_change_pp']:+.2f}个百分点。两者覆盖范围不同。"
    )


def combine_weekly(report, check):
    """Keep the original market evidence in the structured answer, with a short first read."""
    from .weekly_breadth import add_breadth

    add_breadth(report, report["markets"])
    q = report["four_questions"]
    facts = check["four_questions"]
    evidence = q["q2_what_matters_most"]
    view = facts["q1_current_view_cn"]
    plan = facts["q3_meaning_for_you_cn"]
    dates = "、".join(
        ("国内" if market == "cn" else "美国") + "截至" + days[0]
        for market, days in check["price_dates"].items()
    )
    evidence["alert_review_cn"] = check["markdown"]
    report["price_dates"].update({"observations_" + k: v for k, v in check["price_dates"].items()})
    lines = [
        q["q1_current_view_cn"],
        evidence.get("breadth_cn", ""),
        _company_and_production(report.get("industry")),
        (dates + "，本周只看已收盘部分。") if dates else "",
        view,
        plan,
        evidence["strongest_counterevidence_cn"],
        q["q4_options_and_lean"]["what_would_change_view_cn"],
    ]
    if report["gaps"]:
        lines.append("。".join(g.rstrip("。") for g in report["gaps"]) + "。")
    report["markdown"] = "\n".join(dict.fromkeys(x for x in lines if x))
