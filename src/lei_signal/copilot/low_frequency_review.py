"""Weekly public context and a separate, explicit account read."""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

_MARKET = re.compile(
    r"纳指|纳斯达克|标普|半导体|芯片|沪深\s*300|创业板|宽基|美股|A股|中美|大盘|宏观|恐贪|市场情绪|低频投资|投资复盘|市场复盘|QQQ|SPY|SMH",
    re.I,
)
_REVIEW = re.compile(
    r"半年|一年|中长期|大周期|三至五年|风险|机会|复盘|环境|怎么看|定投|加买|加仓|额外|值不值|入场|能否买|值得买|适合买|买入|第一笔|减仓|择时|过热|恐慌|情绪|恐贪|重合|重复|集中|重仓|持有"
)
_WEEKLY = re.compile(
    r"(?:这周|本周|这星期|这个星期)(?:市场|投资)?(?:有(?:什么|哪些|啥))?"
    r"(?:值得关注的|要关注的|要看的)?(?:机会[和与及、跟]?风险|风险[和与及、跟]?机会)"
    r"(?:有(?:什么|哪些|啥)|怎么看)?[？?。]?"
)
_ACCOUNT_CLAUSE = re.compile(
    r"(?:结合|看看|核对)(?:一下)?我的(?:持仓|投资组合|账户)(?:看看|看一下)?[？?。]?"
)
_INSTITUTION = re.compile(
    r"(?:对冲基金|机构|13F).{0,18}(?:持有|持仓|行业|科技|配置|仓位|增持|减持|加仓|调仓)|(?:行业|科技股).{0,8}机构占比",
    re.I,
)
_HISTORICAL = re.compile(
    r"当时|当年|那时|那天|回到|历史时点|还原|上周|去年|上个月|20\d{2}[-年./]|\d{1,2}月\d{1,2}[日号]|此前|之前|过去的"
)
_PERSON = re.compile(
    r"(?:我的|本人|自己|手里|手上)[^，。！？,!?]{0,16}(?:持有|持仓|仓位|原计划|组合|重仓|主动(?:型)?基)|"
    r"我(?:当前|目前|现在|已经|是不是已经|现有)?的?(?:重复)?(?:持有|持仓|仓位|投资组合|账户|买了|买过|加过|重仓)|"
    r"(?:我的|本人|我已登记的|我原来的|我原有的)[^，。！？,!?]{0,12}(?:原定投|定投计划|定投记录|定投扣款|已登记定投)|"
    r"我的(?:纳指|纳斯达克(?:100)?)?定投"
)
_NO_PRIVATE = re.compile(
    r"勿|免查|不必|不可以|不允许|不想|不授权|别.{0,6}(?:查|看|读|用|结合|调取)|"
    r"不(?:要|得|能|再|去|用|应|可|必|希望)?.{0,4}(?:访问|动用|读取|查询|查看|调取|调用|参考|结合|使用|打开|分析)我的|"
    r"(?<!要)不要|不必|不用|不查|不看|不读|别查|别看|别读|无需|禁止|不含|不结合|跳过|不许|拒绝|"
    r"不准|忽略|不访问|不涉及|不使用|(?<!需)不需要|除外|排除|只谈|只看|只查|仅看|公开|假设|假如|举例|"
    r"模拟|别人|他人|朋友|代问|第三方|原文|引用|转述|比如|如果我|[“”「」『』\"‘’]|(?<![0-9])[0-9]{6}(?![0-9])"
)
_FAIL = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    IndexError,
    RuntimeError,
    ArithmeticError,
    ImportError,
)
_US = re.compile(r"美国|美股|标普|纳指|纳斯达克|QQQ|SMH|SPY", re.I)
_CN = re.compile(r"A股|沪深|创业板|国内|中国|境内|中证|科创", re.I)
_CHIP = re.compile(r"半导体|芯片|SMH", re.I)
_NDX = re.compile(r"纳指|纳斯达克|QQQ", re.I)

# Keep each reading's own date. Never turn a broad market observation into a product signal.
_SERIES = {
    "us": (
        ("us_10y_real_yield", "美国十年期国债扣除通胀后的利率"),
        ("us_10y_2y_spread", "美国十年期与两年期国债利率之差"),
        ("us_acm_term_premium", "长期持有美债所需的额外补偿估算"),
        ("us_hy_credit_spread", "低评级企业相对美国国债多付的利息"),
        ("us_vix_term_structure", "标普500近月与三个月预期波动之比"),
        ("us_sp500_breadth_50", "标普500样本中高于50日均价的比例"),
        ("us_aaii_retail_sentiment", "美国个人投资者调查中看涨与看跌的比例差"),
    ),
    "cn": (
        ("cn_pmi_orders_minus_inventory", "制造业新订单指数减库存指数"),
        ("cn_interbank_repo_7d", "银行间七天资金利率"),
        ("cn_all_a_breadth_50", "国内股票样本中高于50日均价的比例"),
        ("cn_crash5_density", "国内样本中单日跌幅超过5%的比例"),
    ),
    "semi": (
        ("tsmc_monthly_revenue_yoy", "台积电月营收同比变化"),
        ("sox_ma120_deviation", "美国费城半导体指数相对120日均价的变化"),
    ),
}
_CHECKS = {
    "nasdaq": (
        "原定投按原条件核对，额外投入单独比较同日不加买。缺少原计划或产品资料时不推定已经扣款、暂停或加买。",
        "把纳指自身的价格、盈利预期和估值与借款成本对照，再核对实际产品的限额、费用和成交价。",
    ),
    "semi": (
        "行业有机会和本人是否需要增加投入分开判断。未约定行业上限，不能据持有比例断言超限。",
        "核对订单能否转成利润、估值是否已反映增长。看新增投入是否仍集中在相同公司。",
    ),
    "active": (
        "同基金不同收费份额合并看集中程度，分开比较费用。净值中已扣的管理费等不可再扣。",
        "核对相同日期、币种、分红和投资方向的低费替代品。对照扣费表现、最大跌幅和实际持有期，再计换出成本。",
    ),
    "overview": (
        "分开说明市场环境、风险、机会，以及新证据能否改变原计划。原定投与额外投入分别核对。",
        "核对盈利、估值与市场涨跌是否互相支持。补齐费用和个人计划前，不推定账户收益或操作。",
    ),
}


def _topic(q):
    topics = [
        key
        for key, pattern in (
            ("semi", _CHIP),
            ("nasdaq", _NDX),
            ("active", re.compile("主动基|主动权益|主动型|基金.*(?:费用|费率)")),
        )
        if pattern.search(q)
    ]
    return topics[0] if len(topics) == 1 else "overview"


def _scope(q):
    us, cn = bool(_US.search(q)), bool(_CN.search(q))
    if not (us or cn) or "中美" in q or (us and cn):
        return "all"
    return "us" if us else "cn"


def _latest(item, today):
    stamp = str(item.get("as_of") or "")
    try:
        as_of = date.fromisoformat(stamp + ("-01" if len(stamp) == 7 else ""))
    except ValueError:
        return False
    val = item.get("value")
    return (
        as_of <= today
        and item.get("status") == "ok"
        and type(val) in (int, float)
        and math.isfinite(val)
    )


def _readings(scope, include_chip, gaps):
    from lei_signal.market_context.macro_sentiment_context import build_macro_sentiment_context

    pack = build_macro_sentiment_context(market=scope, include_analog_snapshot=False)
    items = {k: item for lens in pack["lenses"].values() for k, item in lens["indicators"].items()}
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    out = []
    for region, pairs in _SERIES.items():
        if (region == "semi" and not include_chip) or (
            region != "semi" and scope not in ("all", region)
        ):
            continue
        for key, label in pairs:
            row = items.get(key) or {}
            if not _latest(row, today):
                gaps.append(label + "待核。")
                continue
            unit = (
                "个百分点" if key in {"us_hy_credit_spread", "us_acm_term_premium"} else row["unit"]
            )
            out.append(
                {
                    "label_cn": label,
                    "value": row["value"],
                    "unit": unit,
                    "as_of": row["as_of"],
                    "source_cn": row["label_cn"],
                }
            )
    return out


def _valuation(scope, include_chip):
    from lei_signal.market_context.long_horizon_checkup import build_long_horizon_checkup

    report = build_long_horizon_checkup()
    us, semi = report["us_cycle"], report["semi_industry_cycle"]
    # Historical rates must not displace a newer dated Treasury reading.
    out = []
    if scope != "cn":
        out.append(
            (
                "美国大盘按过去十年平均实际盈利计算的市盈率",
                us["cape"],
                us["cape_as_of"],
                "倍",
                us["cape_20y_pctl"],
                "近二十年",
            )
        )
    if include_chip and scope != "us":
        out.append(
            (
                "国内半导体行业市价相对净资产",
                semi["sw_semi_pb"],
                semi["sw_semi_as_of"],
                "倍",
                semi["sw_semi_pb_pctl"],
                None,
            )
        )
    return [
        {
            "label_cn": k,
            "value": v,
            "as_of": stamp,
            "unit": unit,
            **(
                {"history_percentile": pct, "window_cn": window}
                if window and pct is not None
                else {}
            ),
        }
        for k, v, stamp, unit, pct, window in out
        if _latest(
            {"as_of": stamp, "status": "ok", "value": v},
            datetime.now(ZoneInfo("Asia/Shanghai")).date(),
        )
    ]


def _windows(near, code):
    out = {}
    for key, label in (("120d", "半年"), ("252d", "一年")):
        values = near["summary"].get(code, {}).get(key, {})
        retained = set(values.get("nonoverlap_dates", ()))
        rows = [r["forward_outcomes"][code][key] for r in near["episodes"] if r["date"] in retained]
        base = values.get("unconditional_base_rate") or {}
        if not rows or not base.get("base_count") or base.get("positive_count") is None:
            continue
        if len(rows) != values["nonoverlapping_count"] or any(
            row.get("status") != "mature" for row in rows
        ):
            continue
        worst = min(rows, key=lambda x: x["max_drawdown_pct"])
        out[label] = {
            "n": len(rows),
            "up": values["nonoverlap_positive_count"],
            "median_pct": values["nonoverlap_median_pct"],
            "worst_end_pct": values["nonoverlap_worst_return_pct"],
            "worst_drawdown_pct": worst["max_drawdown_pct"],
            "drawdown_window": [worst["anchor_date"], worst["end_date"]],
            "ordinary_n": base["base_count"],
            "ordinary_up": base["positive_count"],
            "ordinary_median_pct": base["median_return_pct"],
            "overlaps_excluded": values["overlap_exclusions"],
        }
    return out


def _history(q, scope, gaps):
    from lei_signal.market_context.macro_historical_analogs import build_macro_historical_analogs

    data = build_macro_historical_analogs(market=scope)["markets"]
    results = []
    for market, block in data.items():
        title = "美国" if market == "us" else "国内"
        if block.get("status") != "ok":
            gaps.append(title + "相似历史资料未核齐。")
            continue
        fresh = block["freshness"]
        if not fresh["current"]:
            gaps.append(title + "历史对照仅到" + block["as_of"] + "，与最近收盘分开看。")
        if market == "us":
            codes = (["QQQ"] if _NDX.search(q) else []) + (["SMH"] if _CHIP.search(q) else [])
            if not codes or "标普" in q:
                codes.append("SPY")
        else:
            codes = (["399006"] if "创业板" in q else []) + (["512480"] if _CHIP.search(q) else [])
            if not codes or "沪深" in q:
                codes.append("000300")
        for code in codes:
            meta = block["targets_meta"][code]
            windows = _windows(block["nearest_analogs"], code)
            if len(windows) != 2:
                gaps.append(meta["label_cn"] + "缺少部分走完期限且能与普通时期比较的样本。")
            if windows:
                results.append(
                    {
                        "name_cn": meta["label_cn"],
                        "as_of": block["as_of"],
                        "current": fresh["current"],
                        "basis_cn": meta["basis_cn"],
                        "windows": windows,
                    }
                )
    return results


def _public(q, topic):
    scope = _scope(q)
    chip = bool(_CHIP.search(q))
    checks, follow = _CHECKS[topic]
    gaps = []
    context = {
        "horizons_cn": ["半年", "一年"],
        "plan_check_cn": checks,
        "revisit_cn": follow,
        "use_cn": "用宏观、情绪和机构季报解释市场，逐项看日期。"
        "风险和机会分别列证据、最强反例与代价。三至五年只看长期环境。",
        "history_limit_cn": "按现有资料回看，可能含修订。相似时期去除重叠，对照同期限普通时期。"
        "样本少，只比价格，不代表含分红和费用的账户收益或预测概率。",
        "gaps_cn": gaps,
    }
    # The Dec 24 paper checks and local weekend replay tested different outcomes.
    # Keep those limits with the dated observations, never as a buy/sell condition.
    context["research_limits_cn"] = [
        "多段历史能帮助估计波动大小，无法凭波动大小判断接下来会涨还是跌。",
        "指数在均价之上和多数股票在各自均价之上是两个问题。"
        "按截至2023年8月的周末回看，单凭站上均价的股票变少，误报很多。",
    ]
    if chip:
        context["research_limits_cn"].append(
            "比较半导体公司业绩与市场预期，要用公告前已有的同一季度预测。公司自己的预估另列。"
        )
    if "定投" in q or topic in ("nasdaq", "overview"):
        context["research_limits_cn"].append(
            "比较按期投入和推迟投入时，只算当时已到账的新钱。一次已有整笔资金的结果不能代用。"
        )
    for key, getter in (
        ("conditions", lambda: _readings(scope, chip, gaps)),
        ("valuation", lambda: _valuation(scope, chip)),
        ("history", lambda: _history(q, scope, gaps)),
    ):
        try:
            context[key] = getter()
        except _FAIL:
            context[key] = []
            gaps.append(
                {
                    "conditions": "市场与情绪资料待核。",
                    "valuation": "估值资料待核。",
                    "history": "相似历史资料待核。",
                }[key]
            )
    if scope != "cn":
        from .manager_sector_history import manager_sector_context

        managers = manager_sector_context()
        if not _INSTITUTION.search(q):
            managers = {
                k: managers[k]
                for k in ("status", "as_of", "summary_cn", "scope_cn", "limitations_cn")
                if k in managers
            }
        context["institutions"] = {
            k: v for k, v in managers.items() if k not in ("source", "comparison_source")
        }
        if managers["status"] != "ok":
            gaps.append("最近可比的机构行业季报待核。")
    if chip:
        gaps.append("科技行业季报无法单独说明半导体配置。台积电营收与全行业利润也有区别。")
    if topic == "nasdaq":
        gaps.append("标普500的波动与估值仅作市场参照，不能代替纳指自身的估值或盈利预期。")
    context["status"] = "partial" if gaps else "available"
    return context


def _historical(request):
    return "known_at" in request or any(
        _HISTORICAL.search(request.get(k) or "") for k in ("question", "previous_question")
    )


def _personal_topic(request):
    q = request.get("question") if isinstance(request, dict) else None
    if (
        not isinstance(q, str)
        or set(request) != {"question"}
        or not q.strip()
        or len(q) > 800
        or not _PERSON.search(q)
        or _NO_PRIVATE.search(q)
        or _historical(request)
    ):
        return None
    topic = _topic(q)
    if topic == "overview" and not re.search(
        r"(?:结合|按照|根据|看看|核对|查|读|看|分析|复盘|检查|评估|梳理|帮我看)(?:看|一下)?"
        r"(?:我的|本人|我(?:目前|现在)的)(?:持仓|投资组合|组合|账户)|"
        r"^(?:我的|本人)(?:持仓|投资组合|组合|账户).{0,18}"
        r"(?:风险|重合|重复|机会|怎样|如何|怎么样|哪些|怎么看|多少|复盘)",
        q,
    ):
        return None
    if topic == "active" and not re.search(r"主动基|主动型|主动权益", q):
        return None
    return topic


def public_supplement(request, result, *, briefing=False):
    """Keep the original decision, source limitations and unresolved parts intact."""
    if _historical(request):
        return result
    q = request["question"]
    if re.search(
        r"只(?:查|看|要|读|报)|不要补充|不用分析|别分析|不要分析|仅(?:查|看|要)|查研究|查进度|审批|回测",
        q,
    ):
        return result
    weekly = not briefing and any(
        _WEEKLY.fullmatch(part.strip()) for part in re.split(r"[，,；;。]", q)
    )
    if not briefing and _personal_topic(request):
        result["status"] = "partial"
        result.setdefault("open_needs", []).append(
            {
                "text": q,
                "status": "private_only",
                "reason": "公开资料不能说明本人持仓。原话明确要求的账户部分应单独在本机核对。",
            }
        )
        result["personal_read"] = "personal-review"
    if (
        not briefing
        and _INSTITUTION.search(q)
        and not _CN.search(q)
        and not (_REVIEW.search(q) and _MARKET.search(q))
    ):
        from .manager_sector_history import manager_sector_context

        report = {
            k: v
            for k, v in manager_sector_context().items()
            if k not in ("source", "comparison_source")
        }
        item = {
            "tool": "manager-sector-history",
            "status": "complete" if report["status"] == "ok" else "partial",
            "as_of": report.get("as_of"),
            "facts": report,
        }
        # Resolve only a single, fully scoped question. Never remove gaps for a compound question.
        if (
            not result.get("evidence")
            and len(result.get("open_needs", [])) == 1
            and result["open_needs"][0]["status"] == "unmatched"
            and re.fullmatch(
                r"(?:美国|美股)?(?:机构|对冲基金)(?:的)?(?:科技股?|行业|科技行业)?(?:持仓|配置|仓位)(?:比例|占比)?(?:怎么变了|变化|是多少|如何变化|怎么样)?[?？]?",
                q.strip(),
            )
            and item["status"] == "complete"
        ):
            result["open_needs"] = []
            result["status"] = "complete"
            result["next"] = "列出样本范围、季度、占比变化，以及剔除伯克希尔后的对照。"
        result.setdefault("evidence", []).append(item)
        result["distinct_calls"] = result.get("distinct_calls", 0) + 1
    elif weekly or briefing or (_MARKET.search(q) and _REVIEW.search(q)):
        result["low_frequency"] = _public(q, _topic(q))
        if weekly:
            _weekly_evidence(result)
        if (
            not briefing
            and result["low_frequency"]["gaps_cn"]
            and result.get("status") == "complete"
        ):
            result["status"] = "partial"
            result.setdefault("open_needs", []).append(
                {
                    "text": q,
                    "status": "partial",
                    "reason": " ".join(result["low_frequency"]["gaps_cn"]),
                }
            )
    return result


def _weekly_evidence(result):
    """Resolve the market clause only. Keep all unrelated and private needs."""
    facts = result["low_frequency"]
    gaps = facts["gaps_cn"]
    populated = any(facts.get(k) for k in ("conditions", "valuation", "history"))
    pending = []
    for need in result.get("open_needs", []):
        text = need.get("text", "").strip()
        if need.get("status") == "unmatched":
            if _WEEKLY.fullmatch(text):
                continue
            if result.get("personal_read") and _ACCOUNT_CLAUSE.fullmatch(text):
                continue
        pending.append(need)
    if gaps or not populated:
        pending.append(
            {
                "text": "本周市场机会和风险",
                "status": "partial",
                "reason": " ".join(gaps) or "市场资料待核。",
            }
        )
    result["open_needs"] = pending
    result["status"] = "partial" if pending else "complete"
    result.setdefault("evidence", []).append(
        {
            "tool": "weekly-market-review",
            "status": "complete" if populated and not gaps else "partial",
            "facts": {k: facts[k] for k in ("conditions", "valuation", "history") if k in facts},
        }
    )
    result["distinct_calls"] = result.get("distinct_calls", 0) + 1
    result["next"] = "按各自日期分别列出机会、风险和反例，再核对是否有依据改变原计划。"
    if result.get("personal_read"):
        result["next"] += "持仓部分仅在本机单独核对，区分原定投和额外投入。"


def personal_review(request):
    """Private companion. Never called by public_supplement or the public question collector."""
    topic = _personal_topic(request)
    if not topic:
        raise ValueError(
            "仅当本人明确要求核对当前持仓时，单独提供原问题。历史问题和公开查询不读账户。"
        )
    q = request["question"]
    from lei_signal.portfolio.private_review_evidence import private_review_evidence

    account = private_review_evidence(topic=topic)
    result = {
        "question": q,
        "status": "partial",
        "account": account,
        "scope_cn": "本人主动核对，仅读本机登记。没有核实的计划或实际成交不能推断为已执行。",
    }
    if topic == "active":
        result["plan_check_cn"], result["revisit_cn"] = _CHECKS[topic]
    else:
        result["low_frequency"] = _public(q, topic)
    return result
