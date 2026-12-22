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


def weekly_alert_report(cache, now, markets):
    plan = "仅凭这些记录，没有依据改原定投。额外加买要另核价格、限额、费用和持仓重合。"
    caveat = "这是指标记录，不能证明本人收到提醒。价格对照未计分红、费用和汇率，不代表实际收益。"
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
    judged = [r["score"] for r in data["signals"].values() if r["score"]["firsts"]]
    progress = f"{n}项中有{changed}项既有触发记录也有未触发记录。" if dates else ""
    if judged:
        progress += f"有{len(judged)}项已有到期首报，不能把同一轮重复计功。"
        # Present a fixed order, never choose the best-looking historical result.
        for k, item in data["signals"].items():
            s = item["score"]
            if not s["firsts"]:
                continue
            progress += (
                f"例如{_NAMES[k]}，{s['firsts']}次首报里误报{s['false']}次，"
                f"{s['episodes']}段已核行情中漏了{s['missed_episodes']}段。"
            )
            if s["median_lead_sessions"] is not None:
                progress += f"命中时距跌满一成的中位数是{s['median_lead_sessions']:g}个交易日。"
            if s["median_vs_split_pct"] is not None:
                progress += f"相对分六次投的收益差中位数为{s['median_vs_split_pct']:+.2f}个百分点。"
            same = s["same_count"]
            if same["count"]:
                progress += (
                    f"同样选{same['count']}次，按过去20个交易日跌幅选中{same['simple_hits']}次，"
                    f"按提醒选中{same['first_hits']}次。"
                )
            break
    elif dates:
        progress += "尚无能评判提前效果的到期首报。"
    check = "风险看随后60个交易日会不会再跌一成。机会看120个交易日后一次投是否赚钱且胜过分六次投。"
    if (
        len(markets) == 2
        and len(dates) == 2
        and sum(r["side"] == "opportunity" for r in data["signals"].values()) == 3
    ):
        check += "三项机会观察都看大盘，未单测纳指或半导体。"
    if not dates:
        view = "、".join(gaps)
    text = [view, plan, (through + "。") if through else "", progress, *gaps, check, caveat]
    return dict(
        topic="alert_evidence",
        status="missing" if not dates else "partial" if gaps else "complete",
        checked_at=now.isoformat(),
        price_dates=dates,
        markets=[],
        industry=None,
        gaps=gaps,
        sources=["本机逐日保存的市场观察及对应收盘价"] if dates else [],
        limitations=[*gaps, caveat],
        basis="public_observation_only",
        alert_evidence=data,
        markdown="\n".join(dict.fromkeys(t for t in text if t)),
        four_questions=dict(
            q1_current_view_cn=view,
            q2_what_matters_most=dict(
                dominant_evidence_cn=progress,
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


def combine_weekly(report, check):
    """Keep the original market evidence in the structured answer, with a short first read."""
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
        plan,
        q["q1_current_view_cn"],
        (dates + "，本周只看已收盘部分。") if dates else "",
        view,
        evidence["strongest_counterevidence_cn"],
        q["q4_options_and_lean"]["what_would_change_view_cn"],
    ]
    if report["gaps"]:
        lines.append("。".join(g.rstrip("。") for g in report["gaps"]) + "。")
    report["markdown"] = "\n".join(dict.fromkeys(x for x in lines if x))
