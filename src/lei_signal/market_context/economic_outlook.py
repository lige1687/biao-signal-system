"""Research-only, conclusion-first public market interpretation for the installed chat entry."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import china_macro as domestic
from . import economic_reading as explain
from . import outlook_questions as query
from . import policy_cases as cases
from .policy_inputs import FRED, context
from .review_brief import _past
from .review_cases import _market_cases
from .review_evidence import DEFAULT, SH, evidence
from .review_language import REGION, _sign, macro_facts, market_facts, quick_macro
from .us_publications import SPECS, publications

BOUNDARY = (
    "只供主动研究。机会指值得核对的经营变化。历史按价格指数观察，不能推算下次概率、买点或仓位。"
)


def _china(ctx: dict, view: str) -> dict:
    economy = ctx.get("economy")
    order = ctx.get("orders")
    hs = ctx["histories"]
    if economy and order:
        value = order["orders"]
        if economy["综合领先指标"] < 100 and economy["三个月变化（点）"] < 0 and value < 50:
            headline = "国内需求偏弱。景气低于趋势且继续下降，制造业新订单仍在收缩。"
        elif economy["综合领先指标"] > 100 and economy["三个月变化（点）"] > 0 and value > 50:
            headline = "国内景气与新增订单一起改善，再看融资和盈利能否跟上。"
        else:
            headline = "国内景气和订单还不能确认同一方向，需要分开看。"
        headline += f"{order['month']}新订单为{value:.1f}，50是扩张和收缩的分界。"
    else:
        headline = "景气或新订单暂缺，不能用这两项判断需求方向。"
    b = (ctx.get("breadth") or {}).get("50")
    if order and order["orders"] < 50:
        priority = (
            "先跟踪订单和利润已改善的企业。若新订单回到50以上，"
            "贷款增速也回升，普遍复苏的证据会更充分。"
        )
    else:
        priority = (
            "先核实订单改善能否持续、企业能否收到现金。融资增速回落时要区分企业需求与银行供给。"
        )
    if b and b["value"] < 50:
        priority += "多数股票仍在50日均价下方，少数股票上涨可能掩盖市场疲弱。"
    hist = {
        "仅景气相似": _past(hs.get("cycle"), "过去景气相似时"),
        "口径": "从观察日的下次收盘再过60个交易日，沪深300价格涨跌，不含费用和股息。",
    }
    if hs.get("joint"):
        hist["连同大盘和情绪"] = _past(hs["joint"], "走势、下跌压力和景气也相似时")
    if view == "逐段" and hs.get("cycle"):
        hist["景气相似各段"] = [
            f"{x['date']}，期末{x['return']:+.2f}%，途中最大跌幅{abs(x['drawdown']):.2f}%。"
            for x in hs["cycle"]["examples"]
        ]
    if view in {"历史", "逐段"}:
        return hist
    if view == "这次不同":
        return {
            "只看景气，与历史最差时相比": _market_cases(ctx, "cn", "cycle"),
            "同时比较股市和景气": _market_cases(ctx, "cn", "joint"),
            "不要混用": "两组都从下次收盘再看60个交易日。没有要求当时的订单和融资也相同。",
            "下次核对": priority,
        }
    if view == "反例":
        return {
            label: [
                f"{x['date']}，期末{x['return']:+.2f}%，途中最大跌幅{abs(x['drawdown']):.2f}%。"
                for x in hs[k]["examples"]
                if x["return"] < 0
            ]
            or ["可比记录中没有期末下跌，不能排除风险。"]
            for k, label in (("cycle", "景气相似"), ("joint", "走势、压力和景气相似"))
            if hs.get(k)
        }
    if view == "下一步":
        return {"重点观察": priority}
    z = {"判断": headline, "市场": explain.market(ctx, "cn"), "机会与风险": priority}
    if view not in {"简版", "机会与风险"}:
        z.update(
            依据=[quick_macro("cn", ctx), *[i["text"] for i in ctx.get("backdrop", [])]], 历史=hist
        )
    if view == "详细":
        z.update(市场依据=market_facts("cn", ctx), 经济依据=macro_facts("cn", ctx))
    return z


def _basis(official: dict, extra: dict, ctx: dict) -> list[str]:
    lines = []
    if row := official.get("output"):
        v = row["values"]
        lines.append(
            f"{row['period'][:4]}年第{row['period'][-1]}季度实际经济增长按季折成年率"
            f"{v['real_growth']:.1f}%，前季{v['prior']:.1f}%。消费与私人固定投资合计增长{v['private_sales']:.1f}%。"
        )
    if row := official.get("jobs"):
        v = row["values"]
        new = v["payroll_k"]
        current = f"{'减少' if new < 0 else '增加'}{abs(new) * 1000:,.0f}人" if new else "持平"
        claim = next((i for i in ctx.get("backdrop", []) if i["label"] == "首次申领失业金"), None)
        line = f"{explain._month(row)}非农就业{current}，失业率{v['unemployment']:.1f}%。"
        if claim:
            line += claim["text"]
        lines.append(line)
    if row := official.get("spending"):
        lines.append(explain._consumer(row))
    elif r := extra.get("new_spending"):
        lines.append(r["text"])
    if ctx.get("economy"):
        line = quick_macro("us", ctx)
        if w := extra.get("weekly"):
            line += f"截至{w['day']}当周，周度经济指数从{w['prior']:.2f}变为{w['value']:.2f}。"
        lines.append(line)
    return lines


def _mood(ctx: dict) -> str:
    z = []
    if w := (ctx.get("breadth") or {}).get("week"):
        z.append(
            f"截至{w['dates'][-1]}的两个完整周，同一批{w['common']}只股票的周上涨家数从"
            f"{w['previous']['up']}家变为{w['current']['up']}家。"
        )
    if p := ctx.get("pressure"):
        z.append(
            f"{p['day']}期权反映的预期波动为{p['value']:.2f}，"
            f"{_sign(p['stress'])}此前一年的中位数{p['reference']:.2f}。"
        )
    if s := ctx.get("survey"):
        z.append(f"{s['date']}美国个人投资者问卷看涨{s['bull']:.1f}%，看跌{s['bear']:.1f}%。")
    return "".join(z)


def _us(topic: str, view: str, ctx: dict, official: dict, extra: dict, study: dict | None) -> dict:
    same = bool(study and cases.same_decision(study, official))
    economic = bool(study and cases.same_activity(study, ctx))
    history = {}
    if study:
        history = cases.history(
            study,
            economic=economic and topic != query.FED,
            current=same,
            detail=view in {"详细", "历史", "逐段"},
            all_dates=view == "逐段",
        )
    if view in {"历史", "逐段", "反例"}:
        if not study:
            return {"历史": "未能核对研究原件，不给出次数或概率。"}
        if view == "反例":
            return cases.counterexamples(
                study, current=same, economic=economic and topic != query.FED
            )
        if topic == query.FED and view == "历史":
            return {"先看所有加息": history.pop("每次加息不论幅度"), **history}
        return history
    if view == "下一步":
        return {"会改变判断的条件": explain.watch(official, ctx)}
    different = []
    if same:
        different.append(cases.distinction(study))
    elif study:
        different.append("本次未核到与旧研究相同的利率决定，不沿用上次的历史比较。")
    if other := explain.prices_explanation(official):
        different.append(other)
    if view == "这次不同":
        delta = {"差异": different, "资料先后": explain.chronology(official)}
        if topic in {query.ECON, query.US, query.BOTH, query.MARKET} and ctx.get("histories"):
            kind = "joint" if topic == query.MARKET else "cycle"
            delta["另看股市历史，不限政策"] = _market_cases(ctx, "us", kind)
            delta["比较口径"] = (
                "这组从下次收盘再看60个交易日，不要求同样加息。与同时观察90天政策变化的组分开看。"
            )
        return delta
    markets = explain.market(ctx, "us")
    opp = explain.opportunity(extra, ctx)
    risk = explain.risk(ctx, official)
    decision = explain.policy(official)
    economy = explain.economy(official, extra, ctx)
    if view == "机会与风险":
        return {
            "判断": markets,
            "机会": opp,
            "风险": risk,
            "观察": explain.watch(official, ctx)[:2],
        }
    if topic == query.FED:
        answer = {"判断": decision, "经济背景": economy}
    elif topic == query.MARKET:
        answer = {"判断": markets, "经济和政策": economy + decision}
    else:
        answer = {"判断": economy, "货币政策": decision}
    if topic != query.MARKET:
        answer["股市"] = markets
    if conclusion := explain.implication(official, extra, ctx):
        answer["对市场意味着什么"] = conclusion
    answer.update(机会=opp, 风险=risk)
    if view == "简版":
        if same:
            answer["历史提醒"] = cases.policy_summary(study)
        answer["近期先看"] = explain.watch(official, ctx)[:2]
        return answer
    answer["这次哪里不同"] = different
    answer["经济依据"] = _basis(official, extra, ctx)
    if topic != query.ECON and (projection := official.get("outlook")):
        answer["预测与决定"] = explain._projection(projection)
    if f := explain.chronology(official):
        answer["会前会后"] = f
    if m := _mood(ctx):
        answer["情绪"] = m
    if topic in {query.US, query.FED, query.BOTH}:
        answer["资金和融资"] = explain.transmission(extra, ctx)
    answer["历史"] = history
    if topic == query.MARKET and (r := ctx["histories"].get("joint")):
        answer["股市与景气一起相似"] = (
            _past(r, "只比走势、期权波动与景气，不要求同样加息，")
            + "这里单独从下次收盘看60个交易日。"
        )
    answer["会改变判断的条件"] = explain.watch(official, ctx)
    if view == "详细":
        answer.update(
            各项事实=explain.facts(official, extra, ctx),
            资金和融资=explain.transmission(extra, ctx),
            市场依据=market_facts("us", ctx),
        )
    return answer


def _source_map(book: dict, official: dict, extra: dict) -> dict:
    from .market_review import _sources

    sources = _sources(book)
    if "us" not in book["markets"]:
        return sources
    sources.update(cases.URLS)
    for name, v in extra.get("bulletins", {}).items():
        sources[name + "简报"] = v["url"]
    for k, row in official.items():
        sources[f"{SPECS[k][0]}，美国当地{row['released_at'][:10]}发布"] = row["url"]
        if k == "policy":
            sources.update(执行安排=row["instructions"], 议息日历=row["calendar"])
    for k, name in (
        ("new_spending", "消费月报更新"),
        ("capital", "企业设备订单"),
        ("chip", "美国半导体生产"),
        ("weekly", "周度经济指数"),
        ("overnight", "隔夜融资"),
        ("curve", "长期国债"),
        ("reserves", "联储资产"),
        ("premium", "纽约联储长期利率模型"),
        ("futures", "月平均利率报价"),
    ):
        if k in extra:
            sources[name] = extra[k]["url"]
    if "curve" in extra:
        sources["短期国债"] = FRED + "DGS2"
    if "reserves" in extra:
        sources.update(财政部存款=FRED + "WTREGEN", 隔夜逆回购=FRED + "RRPONTSYD")
    if "overnight" in extra:
        sources["准备金利率"] = FRED + "IORB"
    return sources


def outlook_review(
    key: str, *, surface: str = "research", cache: Path = DEFAULT, now: datetime | None = None
) -> dict:
    parts = query.split(key)
    if not parts or surface != "research":
        raise ValueError("仅在主动查询时解读经济与市场。")
    now = now or datetime.now(SH)
    if not now.tzinfo:
        raise ValueError("需按带时区的时间核对资料。")
    now = now.astimezone(SH)
    topic, view = parts
    markets = (
        ("cn", "us")
        if topic == query.BOTH
        else ("cn",)
        if topic in {query.ASHARES, query.CN}
        else ("us",)
    )
    book = evidence(cache, markets=markets, now=now, focus="macro", include_market=True)
    issues = list(book["issues"])
    answers = {}
    official, extra, cn = {}, {}, {}
    for k, ctx in book["markets"].items():
        issues.extend(f"{REGION[k]}。{s}" for s in ctx["issues"])
        if k == "cn":
            answer = _china(ctx, view)
            if view in {"", "简版", "详细", "机会与风险", "下一步", "来源", "依据"}:
                cn = domestic.read_inputs(cache, now, ctx)
                issues.extend(cn["issues"])
                if view == "下一步":
                    answer["国内下一期"] = domestic.watch(cn)
                else:
                    funding = domestic.policy(cn)
                    demand = domestic.demand(cn)
                    answer["生产与需求"] = demand["判断"]
                    answer["央行与贷款"] = funding["判断"]
                    if view == "详细":
                        answer.update(生产与物价详情=demand, 货币政策详情=funding)
            answers["中国"] = answer
        else:
            bulletins = {}
            official, gaps = publications(cache, now, notices=bulletins)
            extra, misses = context(cache, now, ctx, official)
            extra["bulletins"] = bulletins
            issues.extend(gaps + misses)
            study = cases.read_study(book["date"])
            if not study:
                issues.append("利率与景气的历史对照原件未核实，暂停采用。")
            answers["美国"] = _us(topic, view, ctx, official, extra, study)
            if bulletins and view not in {"历史", "逐段", "反例", "来源", "依据", "下一步"}:
                answers["美国"]["新公布，部分数字待核"] = [v["text"] for v in bulletins.values()]
    notes = [
        d["reuse"]
        for ctx in book["markets"].values()
        for d in ctx.get("backdrop", [])
        if d.get("reuse")
    ]
    sources = _source_map(book, official, extra)
    sources.update(cn.get("sources", {}))
    if view in {"来源", "依据"}:
        output = {
            "来源与口径": sources,
            "提示": "就业和物价报告的常用链接会更新，核对时请认准发布日期。",
        }
    elif len(answers) == 1:
        output = next(iter(answers.values()))
    else:
        output = answers
        if view in {"", "简版", "详细", "机会与风险"} and (
            comparison := explain.together(book["markets"])
        ):
            output = {"两地合看": comparison, **answers}
    return {
        "view": "macro-sentiment-context",
        "research_use_only": True,
        "status": "partial" if issues else "available",
        "主题": key,
        "核对日": book["date"],
        "收盘日": {REGION[k]: v.get("index", {}).get("day") for k, v in book["markets"].items()},
        **output,
        **({"资料核对": notes} if notes else {}),
        "用途": BOUNDARY,
        "可追问": [
            *[
                topic + x
                for x in ("历史", "这次不同", "反例", "下一步", "详细", "来源")
                if view != x
            ],
            *(["中国经济和央行政策", "A股行业全景"] if "cn" in markets else []),
            "中美大盘组合判断检验",
        ],
        **({"暂缺或过期": list(dict.fromkeys(issues))} if issues else {}),
        "sources": list(
            dict.fromkeys(
                x for x in sources.values() if isinstance(x, str) and x.startswith("https://")
            )
        ),
    }


def integrate(packet: dict, book: dict, cache: Path, now: datetime | None) -> dict:
    """Enrich the established macro review in place, keeping its equity-only history intact."""
    if packet["status"] == "unavailable":
        return packet
    now = now or datetime.now(SH)
    if not now.tzinfo:
        raise ValueError("需要带时区的时间")
    now = now.astimezone(SH)
    highlights = {}
    for key, ctx in book["markets"].items():
        if key == "cn":
            cn = _china(ctx, "简版")
            items = domestic.read_inputs(cache, now, ctx)
            highlights["中国"] = [
                cn["判断"],
                domestic.demand(items)["判断"],
                domestic.policy(items)["判断"],
                cn["机会与风险"],
            ]
            if items["issues"]:
                packet["暂缺或过期"] = list(
                    dict.fromkeys([*packet.get("暂缺或过期", []), *items["issues"]])
                )
                packet["status"] = "partial"
            packet["sources"] = list(
                dict.fromkeys([*packet["sources"], *items["sources"].values()])
            )
            packet["可追问"].extend(["中国经济和央行政策", "A股行业全景", "中美大盘组合判断检验"])
            continue
        bulletins = {}
        official, gaps = publications(cache, now, notices=bulletins)
        extra, more = context(cache, now, ctx, official)
        extra["bulletins"] = bulletins
        if gaps or more:
            packet["暂缺或过期"] = list(
                dict.fromkeys([*packet.get("暂缺或过期", []), *gaps, *more])
            )
            packet["status"] = "partial"
        highlights["美国"] = [
            explain.economy(official, extra, ctx),
            explain.policy(official),
            explain.opportunity(extra, ctx),
            explain.risk(ctx, official),
        ]
        highlights["美国"].extend(v["text"] for v in bulletins.values())
        if line := explain.prices_explanation(official):
            highlights["美国"].append(line)
        packet["可追问"].extend([query.US, query.FED + "历史", query.US + "下一步"])
        packet["sources"] = list(
            dict.fromkeys(
                [
                    *packet["sources"],
                    *[
                        v
                        for v in _source_map(book, official, extra).values()
                        if isinstance(v, str) and v.startswith("https://")
                    ],
                ]
            )
        )
    return {"综合判断": highlights, **packet}
