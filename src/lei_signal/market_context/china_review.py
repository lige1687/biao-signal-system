"""Dated China research explanation. No network, account, order or notification path."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import china_cases as tests
from . import china_conflicts as conflicts
from . import china_display as display
from . import china_history as archive
from . import china_industry as sector
from . import china_macro as macro
from . import china_questions as q
from . import china_release as pub
from .review_evidence import DEFAULT, evidence
from .review_inputs import ERRORS

BOUNDARY = (
    "仅供主动研究。说明机会、风险与需要核实的条件。历史涨跌不能作为买卖指令，未改动账户和提醒。"
)
WAIT = "历史对照原件或日期待核，暂不列准确率、收益或相似月份。"
PREVIOUS = (
    "央行从2026年11月2日起以隔夜固定利率操作为主。此前7天操作不可拼成同一项。"
    "旧股价复核截至2023年，不包含这套操作方式，不能给出这类政策后股市的可靠涨跌概率。"
)
SYNC = (
    "沿用本机已有采集。电脑在线且任务成功时更新，提问时按各项自己的公布日重读并重新判断。"
    "贷款报价每月20日上午9点起核对，节假日顺延。隔夜操作按实际公告，经济统计按原表。"
    "新财报先列覆盖，统一披露期结束、名单和收盘核对后再换期。"
    "不能保证发布即到，来源失败或过期单列。固定的历史检验不随行情改写，不自动交易或推送。"
)


def _alerts(inputs):
    x = inputs["values"]
    out = []
    if "operations" in x and "rates" in x:
        out.append(
            "央行直接决定隔夜操作利率，贷款报价由报价行给出。若两者不同，分别记录，等下一期实际贷款数据。"
        )
    if "bonds" in x and "credit" in x:
        out.append(
            "融资价格看企业债本身，融资数量看实体贷款余额的增速。利率差扩大也可能只是国债利率下降。"
        )
    if "economy" in x and "orders" in x:
        out.append(
            "工业增长与订单收缩可以同时出现。工业看已生产的数量变化，订单看后续需求，先等下一期订单与消费核实。"
            if x["economy"]["industry"] > 0 and x["orders"]["orders"] < 50
            else "工业看生产，订单看后续需求。月份不同或方向不同时，等同月消费与投资核实。"
        )
    return out


def _study_links(sectors=False):
    return (
        {"报表汇总": pub.FILINGS, "行业分类框架": display.SCHEME}
        if sectors
        else {
            "景气发布资料": macro.OECD,
            "中债报价": macro.BOND,
            "美国企业债": "https://fred.stlouisfed.org/series/DBAA",
            "十年期美国国债": "https://fred.stlouisfed.org/series/DGS10",
        }
    )


def _health(cache, now):
    try:
        values = pub.read(cache, "health", now)
        return {
            "最近采集核对": values["read_at"][:16].replace("T", " "),
            "采集进度": {
                title: f"{v['checked'][:16].replace('T', ' ')}核过，"
                + (f"资料日期{v['date']}" if v["ok"] else "本次暂缺")
                for k, title in {
                    **macro.TOPICS,
                    "cycle": "景气版本",
                    "industry": "公司报表",
                    "preview": "下期报表预览",
                }.items()
                if (v := values["value"]["items"].get(k))
            },
        }
    except ERRORS:
        return {"最近采集核对": "尚无可核对的成功记录。"}


def separation(ctx):
    b = ctx.get("breadth") or {}
    short, long = b.get("20"), b.get("50")
    if not short or not long:
        return ""
    text = (
        f"{b.get('day', '')}收在20日均价之上的股票占{short['value']:.1f}%，"
        f"收在50日均价之上的占{long['value']:.1f}%。"
    )
    if short["value"] > 50 >= long["value"]:
        return text + "短期改善的公司多，中期走强的仍少。先看50日线上家数能否也过半。"
    if long["value"] > 50 >= short["value"]:
        return text + "短期转弱，较长时间仍有过半公司在均价上方。先核实近期压力是否延续。"
    if max(short["value"], long["value"]) <= 50:
        return text + "短期和中期都缺少多数公司走强的支持。"
    return text + "两个时段站在均价上方的公司各过半，不能推断是同一批公司。"


PERIODS = (
    "月初看指数、景气和债券，核对约一个月。另一组从最新收盘看股价走势、下跌压力和景气，"
    "核对60个交易日。起点、条件与期限都不同，不能把两个上涨比例相加或挑一个当预测。"
)


def _answer(topic, view, inputs, ctx, study, cache):
    from .economic_outlook import _china
    from .review_language import quick_macro

    policy = macro.policy(inputs)
    econ = macro.demand(inputs)
    brief = topic == q.POLICY
    check = macro.watch(inputs)
    if view == "更新":
        return {"各项资料日期": inputs["dates"], "更新方式": SYNC}
    if view == "下一步":
        return {"重点观察": check[1:] if brief else check}
    if topic == q.POLICY:
        if view in {"历史", "反例", "这次不同"}:
            return {"可比范围": PREVIOUS, **policy, "下一步": check[1:]}
        result = policy
        if view == "简版":
            result = {
                k: v for k, v in policy.items() if k in ("判断", "央行实际操作", "银行贷款报价")
            }
        if view == "分歧":
            result = {**result, "分开核对": _alerts(inputs)}
        return {**result, "下一步": check[1:]}
    recent = tests.month_status(study, cache, {**ctx, "verified_date": inputs["date"]})
    old = _china(ctx, view if view in ("历史", "反例", "这次不同") else "简版") if ctx else {}
    orders = conflicts.context(study, inputs["values"].get("orders"), ctx.get("economy"))
    if view in {"历史", "反例", "这次不同"}:
        return (
            {
                "政策能否照搬": PREVIOUS,
                "月初三项同向或分歧": recent,
                **({"订单与景气的方向": orders} if orders else {}),
                "再看六十个交易日": old,
                "两种结果为何会不同": PERIODS,
                "本次重点": check,
            }
            if view != "反例"
            else {
                "按月初三项判断的反例": recent.get("方向相反的例子", "资料不足。"),
                **(
                    {"订单与景气相似却有不同结果": orders["两个结果"]}
                    if orders.get("两个结果")
                    else {}
                ),
                "六十个交易日后下跌的例子": old,
                "边界": PREVIOUS,
            }
        )
    result = {"判断": econ["判断"] + policy["判断"]}
    if old:
        result.update({"大盘情绪": old["市场"], "机会与风险": old["机会与风险"]})
        if cue := separation(ctx):
            result["短期和中期"] = cue
    if view == "简版":
        return {**result, "下一步": check[:2]}
    if ctx and ctx.get("economy"):
        result["经济景气"] = quick_macro("cn", ctx)
    result["经济事实"] = {k: v for k, v in econ.items() if k != "判断"}
    result["政策与融资"] = {k: v for k, v in policy.items() if k != "判断"}
    result["如何看分歧"] = _alerts(inputs)
    if orders and (view in {"分歧", "详细"} or topic == q.CN):
        result["订单与景气的方向"] = orders
    if recent and ctx.get("histories", {}).get("joint"):
        result["如何看分歧"].append(PERIODS)
    if study:
        s = study["markets"]["CHN"]["main"]
        result["能否用来择时"] = (
            f"复核沪深300次月方向，三项按多数判断，{s['n']}次只对{s['hit']}次。"
            "同批每月都看涨也一样。分歧时暂停涨跌推断。"
        )
    if view != "分歧":
        if recent:
            result["历史月初组合"] = recent
        if ctx:
            result["历史六十个交易日"] = _china(ctx, "历史")
        result["政策比较限制"] = PREVIOUS
    result["下一步"] = check
    return result


def _follow(topic, name, view):
    if topic in {q.QUALITY, q.SECTOR_QUALITY}:
        return [
            t
            for t in (
                "组合判断准确率",
                "指标打架时听谁",
                "组合判断能提高交易收益吗",
                "行业和大盘打架时谁更准",
                "三项一致才动为什么收益高",
                "指标打架时要担心大跌吗",
                "A股行业组合判断准确率",
            )
            if t != topic
        ]
    follow = ["历史上呢", "这次哪里不一样", "只看反例", "下一步看什么", "数据更新到哪天", "来源"]
    if topic == q.CROSS:
        return [
            "行业和大盘打架时谁更准",
            "A股行业全景",
            "行业组合判断准确率",
            "数据更新到哪天",
            "来源",
        ]
    if topic == q.SECTORS:
        follow = ["展开", "只看反例", "数据更新到哪天", "下一步看什么", "A股行业组合判断准确率"]
        if not name:
            follow.insert(0, "半导体的情绪和基本面怎么样")
            follow.append(q.CROSS)
    if topic in (q.OVERVIEW, q.CN):
        follow.extend(
            [
                "订单和景气相反怎么办",
                "A股行业全景",
                "中美大盘组合判断检验",
                "指标打架时要担心大跌吗",
            ]
        )
    return [t for t in follow if q._view(t) != view or not view]


def review(key, *, surface="research", cache: Path = DEFAULT, now: datetime | None = None):
    parts = q.parts(key)
    if surface != "research" or not parts:
        raise ValueError("只在主动研究时核对国内经济和行业。")
    now = pub.local(now or datetime.now(pub.SH))
    topic, name, view = parts
    if topic == q.PATH and view != "收益":
        from .path_review import review as path_review

        return path_review(key, view, cache, now)
    if view in {"收益", "准确率"} and not name and topic != q.CROSS:
        topic = q.SECTOR_QUALITY if topic in {q.SECTORS, q.SECTOR_QUALITY} else q.QUALITY
    today = str(now.date())
    issues = []
    links = {}
    close = {}
    output = {}
    study = tests.load_study(today)
    if not study and view not in {"来源", "更新", "下一步", "简版"} and topic != q.POLICY:
        issues.append(WAIT)
    if topic in {q.QUALITY, q.SECTOR_QUALITY}:
        sectors = topic == q.SECTOR_QUALITY
        links = _study_links(sectors)
        output = tests.verdict(study, sectors, view) if study else {"说明": WAIT}
        if study:
            output["检验归档日"] = study["study"]
    if topic in {q.CN, q.POLICY, q.OVERVIEW}:
        from .market_review import _sources

        ctx = {}
        if topic != q.POLICY:
            b = evidence(cache, markets=("cn",), focus="macro", include_market=True, now=now)
            issues += b["issues"]
            ctx = b["markets"].get("cn", {})
            issues.extend(ctx.get("issues", []))
            if ctx.get("index"):
                close["中国"] = ctx["index"]["day"]
            links.update(_sources(b))
        inputs = macro.read_inputs(cache, now, ctx, policy_only=topic == q.POLICY)
        issues.extend(inputs["issues"])
        links.update(inputs["sources"])
        output = _answer(topic, view, inputs, ctx, study, cache)
        if topic != q.POLICY and view in ("", "详细", "这次不同"):
            try:
                if revisions := archive.revisions(cache, now, inputs):
                    output["前后两次公布"] = revisions
            except ERRORS:
                issues.append("上一次原表待核实，暂不比较读数变化。")
    if topic == q.CROSS and view in {"历史", "准确率", "反例", "收益"}:
        links = {**_study_links(True), "景气发布资料": macro.OECD, "中债报价": macro.BOND}
        output = conflicts.sectors(study, view) if study else {"说明": WAIT}
    elif topic in {q.SECTORS, q.OVERVIEW, q.CROSS}:
        links["行业分类框架"] = display.SCHEME
        try:
            frame, info = sector.assemble(cache, now)
            links["公司业绩"] = info["url"]
            if step := info.get("preview"):
                links["下一期已报公司"] = step["url"]
            if info.get("dates"):
                stamp = info["dates"][-1]
                if close and close.get("中国") != stamp:
                    raise ValueError("大盘与行业收盘不一致")
                close["中国"] = stamp
            issues += info["issues"]
            if name and sector.scope(frame, name).empty:
                issues.append(f"{name}缺该期上市公司资料。")
            view_for_group = "简版" if topic == q.OVERVIEW and view == "" else view
            if topic == q.CROSS and view not in {"来源", "更新"}:
                index = display.same_dates(cache, info)
                if not index and view not in {"收益", "准确率", "历史", "反例"}:
                    issues.append("沪深300的相同交易日未配齐，只核对公司家数。")
                answer = display.disagreement(frame, info, index, view)
                if study and view != "下一步":
                    answer["只看旧记录，次月行业方向"] = conflicts.sectors(
                        study, view if view == "详细" else "摘要"
                    )
            else:
                answer = display.industry(frame, info, study, name, view_for_group)
            if view_for_group in ("", "简版", "详细", "更新", "这次不同") and info.get("dates"):
                if added := info.get("first_day_additions"):
                    answer["上市名单"] = (
                        f"全市场名单补入{added}家在{info['roster']}首次上市的公司，"
                        "没有五个交易日的涨跌，未计入比较。原名单已逐一核对。"
                    )
                if not name and (missing := info.get("missing_start")):
                    answer["价格缺项"] = (
                        f"已归类公司中有{missing}家缺少五个交易日前的收盘，未计入涨跌比较。"
                    )
                try:
                    if change := archive.same_close(cache, now, info, name, frame):
                        answer["同日资料变化"] = change
                    if view_for_group != "简版":
                        answer["上次与这次"] = archive.compare(cache, now, info, name, frame)
                except ERRORS:
                    issues.append("上次行业名单或收盘记录待核，只列本次。")
        except sector.ISSUES:
            issues.append("交易所名单、统一报告期或行业资料尚未配齐，暂停行业结论。")
            answer = {"说明": issues[-1]}
        if topic == q.OVERVIEW:
            output["行业观察"] = answer
        else:
            output = answer
        if view == "更新":
            output["更新方式"] = SYNC
    if view == "更新":
        output.update(_health(cache, now))
    if view == "来源":
        output = {
            "来源与口径": links,
            "核对方法": display.METHOD
            if topic in {q.SECTORS, q.CROSS}
            else "按正式公布日区分政策决定与借款价格。已发布的经济观察和历史条件分开核对。",
        }
    return {
        "view": "macro-sentiment-context",
        "research_use_only": True,
        "主题": key,
        "status": "partial" if issues else "available",
        "核对日": today,
        **({"收盘日": close} if close else {}),
        **output,
        "用途": BOUNDARY,
        "可追问": _follow(topic, name, view),
        **({"暂缺或过期": list(dict.fromkeys(issues))} if issues else {}),
        "sources": list(
            dict.fromkeys(
                v for v in links.values() if isinstance(v, str) and v.startswith("https://")
            )
        ),
    }
