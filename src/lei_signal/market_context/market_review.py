"""On-demand Codex review. Build a dated, public, read-only answer with optional evidence."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .review_brief import brief
from .review_cases import cases, cycle_display
from .review_evidence import DEFAULT, check_historical_use, evidence
from .review_language import (
    ORDER,
    REGION,
    TYPES,
    _pct,
    history_line,
    macro_facts,
    macro_watch,
    market_facts,
    observation,
    quick_macro,
    sector_facts,
    situation,
)
from .review_queries import review_query

BOUNDARY = (
    "历史只用2024年前的股价。两地的相似次数都不能当成下次概率，未计分红、费用或汇率。"
    "复盘不改买卖，也不自动发提醒。"
)
METHOD = (
    "每段从观察日的下一次当地收盘开始，向后60个交易日。重叠的区间从早到晚只留首段。"
    "收涨看期末，最深跌幅看期间从高点到后续低点。对照与相似组按各自日期去重，不能把差额当成收益改善。"
)


def _case(row: dict) -> str:
    return (
        f"{row['date']}观察，{row['start']}至{row['end']}收盘涨跌{_pct(row['return'])}，"
        f"期间最大跌幅{abs(row['drawdown']):.2f}%。"
    )


def _case_context(key: str, kind: str, values: list, row: dict | None = None) -> str:
    """State the magnitudes as well as the direction. No fitted nearest-neighbour weights."""
    if kind == "cycle":
        return f"景气{100 + values[0]:.2f}，当时同版三个月变化{values[1]:+.2f}点"
    if kind == "base":
        return f"较上年同月变化{values[0]:+.2f}个百分点"
    period = 120 if kind == "price" else 200
    where = "高于" if values[0] > 0 else "低于" if values[0] < 0 else "等于"
    position = f"{where}{period}日均价" + (f"{abs(values[0]) * 100:.2f}%" if values[0] else "")
    if kind == "price":
        return f"{position}，近20日相对大盘{100 * values[1]:+.2f}个百分点"
    unit = "个百分点" if key == "cn" else "点"
    note = (
        f"{position}，近20日{_pct(100 * values[1])}，"
        f"压力值相对此前252个交易日的中位数{values[2]:+.3f}{unit}"
    )
    if row and row.get("published"):
        pub = row["published"]
        note += (
            f"，用{pub['edition']}版的{pub['month']}景气{pub['level']:.2f}，"
            f"三个月变化{pub['change']:+.2f}点"
        )
    return note


def _history_details(
    key: str, kind: str, record: dict, *, dates: bool, economy: dict | None = None
) -> dict:
    comp, rev, check, fixed = (record[k] for k in ("match", "reverse", "validation", "fixed"))
    extra = {
        "当前情况": _case_context(key, kind, record["today"]),
        "对照条件": record["baseline_filter"],
        "再要求": record["extra_filter"],
        "见到的结果": history_line(record),
        "范围": record["qualifiers"],
    }
    if kind == "cycle" and economy:
        extra["当前情况"], rounding = cycle_display(record["today"], economy)
        if rounding:
            extra["小数位说明"] = rounding
    if kind == "joint" and economy:
        extra["当前情况"] += (
            f"，{economy['观察月']}景气{economy['综合领先指标']:.2f}，"
            f"同版三个月变化{economy['三个月变化（点）']:+.2f}点"
        )
    start, finish = record["split"]["val_range"]
    extra["后段复核日期"] = f"{start}至{finish}。前后各空出80个交易日，不跨期计算。"
    extra["查找范围"] = (
        f"资料和后续行情都齐的观察日有{record['coverage']['full']}个，"
        f"符合所有条件的有{record['coverage']['match']}个。重叠的时期只留一段。"
    )
    if not comp["n"]:
        return extra
    extra.update(
        {
            "先后顺序": (
                f"从最早开始，{comp['n']}段中{comp['up']}段上涨。"
                f"从最近倒推，{rev['n']}段中{rev['up']}段上涨。"
            ),
            "中途风险": f"{comp['down10']}段曾从高点回落至少10%。",
            "最差过程": _case(comp["worst"]),
            "最好结局": _case(comp["best"]),
            "最近例子": _case(record["examples"][-1]),
            "后段复核": (
                f"留出的后段有{check['n']}段，{check['up']}段收涨。"
                if check["n"]
                else "留出的后段没有同类区间。"
            ),
            "日期差异": (
                f"相似组和对照组同日起算的有{fixed['shared_count']}段。"
                f"先定对照日期再筛条件，留下{fixed['matched']['n']}段。"
            ),
        }
    )
    b = record["baseline"]
    for name, group in (("相似时期", comp), ("对照时期", b)):
        if group["n"] >= 5:
            extra[name + "的涨跌差异"] = (
                f"平均涨跌{_pct(group['average'])}，各段涨跌幅的标准差为{group['dispersion']:.2f}"
                "个百分点。标准差越大，几次结果相差通常越大。"
            )
    if b["n"]:
        extra["对照情况"] = (
            f"{b['n']}段中{b['up']}段上涨，途中最深跌幅{abs(b['worst']['drawdown']):.2f}%。"
            + (f"涨跌中位数{_pct(b['median'])}。" if b["n"] >= 5 else "样本很少。")
        )
    extra["最差结局"] = _case(comp["lowest_end"])
    if fixed["matched"]["n"] >= 5:
        extra["先固定对照日期"] = (
            f"只看这些日期中也符合新增条件的区间，涨跌中位数{_pct(fixed['matched']['median'])}。"
        )
    if rev["n"] >= 5:
        extra["倒序结果"] = f"从最近向前选，涨跌中位数{_pct(rev['median'])}。"
    if record["discarded_windows"]:
        extra["缺价"] = f"有{record['discarded_windows']}个候选时点因报价不全或异常未采用。"
    worst = comp["worst"]
    extra["最差过程的起点"] = _case_context(key, kind, worst["conditions"], worst)
    if dates:
        extra["每段经过"] = [
            _case(row) + _case_context(key, kind, row["conditions"], row) + "。"
            for row in record["examples"]
        ]
        extra["对照观察日"] = [row["date"] for row in record["benchmark_examples"]]
    return extra


def _combination(record: dict) -> str:
    sample = record["match"]
    if not sample["n"]:
        return "没有同类完整区间。"
    if sample["n"] < 5:
        before = "只找到一段。" if sample["n"] == 1 else f"只找到{sample['n']}段。例如"
        return before + _case(record["examples"][0]) + "样本太少，不能据此估计概率。"
    r, v = record["reverse"], record["validation"]
    return (
        f"{sample['n']}段中{sample['up']}段收涨，涨跌中位数{_pct(sample['median'])}，"
        f"最深跌幅{abs(sample['worst']['drawdown']):.2f}%。"
        f"改从最近倒推为{r['n']}段中{r['up']}段收涨，不能据此推算概率。"
        + (f"留到后面复核的有{v['n']}段。" if v["n"] else "后段没有可复核的样本。")
    )


def _sources(book: dict) -> dict:
    # The source list describes the requested question only. A method link does
    # not imply the local observation has passed its date or coverage checks.
    focus = book.get("focus", "all")
    rows = {
        "本地收盘和家数": "按当地已完成的交易日读取行情。同批周度使用三次收盘都齐全的股票。",
        "说明": "下列为核对口径与资料出处。以实际读数的日期为准，未核实或过期会单列。",
    }
    if focus != "industry":
        rows.update(
            {
                "当时发布的月度原表": "https://data-explorer.oecd.org/s/da",
                "经合组织编制和更新日历": "https://www.oecd.org/en/data/datasets/oecd-composite-leading-indicators-clis.html",
            }
        )
    if "cn" in book["markets"]:
        if focus != "industry":
            rows["中债"] = "三年期国债和高等级中期票据均用同日市场报价。"
        if focus != "macro":
            rows["国内行业成分"] = (
                "https://oss-ch.csindex.com.cn/static/html/csindex"
                "/public/uploads/file/autofile/cons/H30184cons.xls"
            )
            rows["行业公司"] = (
                "东方财富公开财报汇总及腾讯收盘，按中证样本逐家配对，估值另取申万口径。"
            )
    if "us" in book["markets"]:
        if focus != "industry":
            rows.update(
                {
                    "美股期权": "https://www.cboe.com/tradable_products/vix/faqs",
                    "美国企业债": "https://fred.stlouisfed.org/series/DBAA",
                    "美国低评级企业债要求的额外补偿": "https://fred.stlouisfed.org/series/BAMLH0A0HYM2",
                    "美国十年期扣除通胀影响的国债收益率": "https://fred.stlouisfed.org/series/DFII10",
                }
            )
        us = book["markets"]["us"]
        if us.get("survey"):
            rows["美国个人投资者调查"] = us["survey"]["source"]
        if us.get("business"):
            rows["美国电子元件生产和产能"] = us["business"]["url"]
    if book.get("public"):
        p = book["public"]["primary"]
        if "cn" in book["markets"] and focus != "industry":
            rows[f"中国制造业调查（{p['nbs']['period']}）"] = p["nbs"]["url"]
        if focus != "macro":
            if "cn" in book["markets"]:
                rows["行业指数方法"] = p["cn_members"]
            if "us" in book["markets"]:
                rows[f"美国上市半导体基金持股（{p['smh']['date']}）"] = p["smh"]["canonical"]
            rows[f"美国半导体协会销售统计（{p['sia']['period']}）"] = p["sia"]["url"]
            rows[f"台积电公告（{p['tsmc']['period']}）"] = p["tsmc"]["url"]
    if book.get("sales"):
        rows["全球销售原表"] = book["sales"]["url"]
    if book.get("company"):
        rows["台积电美国披露"] = book["company"]["url"]
    for ctx in book["markets"].values():
        rows.update({r["label"]: r["url"] for r in ctx.get("backdrop", [])})
    return rows


def _chip_context(book: dict) -> list:
    c, s = book.get("company"), book.get("sales")
    rows = []
    if s:
        rows.append(
            f"全球芯片销售截至{s['month']}的三个月月均{s['3mma_busd'] * 10:.1f}亿美元，"
            f"同比{s['3mma_yoy_pct']:+.1f}%。当月单月{s['monthly_busd'] * 10:.1f}亿美元，"
            f"同比{s['monthly_yoy_pct']:+.1f}%。两种口径分开。"
        )
    if c:
        rows.append(
            f"台积电{c['month']}营收同比{c['yoy']:+.1f}%，环比{c['mom']:+.1f}%，"
            f"于{c['published']}公布。单家公司不能代表所有芯片企业。"
        )
    return rows


def _watch_sector(book: dict) -> str:
    public = book.get("public")
    parts = []
    if "cn" in book["markets"] and public and not public.get("outdated"):
        a = public["accounts"]
        parts.append(
            f"国内样本{a['n']}家中，截至{a['period']}有{a['profit_growth']}家利润同比增长，"
            f"其中{a['profit_growth_cash_negative']}家经营现金流为负。下期核对回款和备货变化。"
        )
    if "us" in book["markets"]:
        m = book["markets"]["us"].get("members")
        b = book["markets"]["us"].get("business")
        if m and b and not b.get("outdated"):
            direction = (
                "上升"
                if b["value"] > b["previous"]
                else "下降"
                if b["value"] < b["previous"]
                else "持平"
            )
            parts.append(
                f"美国上市半导体基金的{m['universe']}只股票中，周度可比{m['common']}只，"
                f"{m['current']['up']}只上涨。美国相关工厂{b['month']}产能利用率比上月{direction}，"
                "下期核对开工和销售能否相互印证。"
            )
    return "".join(parts) or "行业覆盖未齐，先核对名单和公告日期。"


def format_review(book: dict, query: str) -> dict:
    sector_only = "半导体复盘" in query
    macro_only = "宏观复盘" in query
    deep = query.endswith(("明细", "逐段", "历史"))
    by_date = query.endswith("逐段")
    history_only = query.endswith(("历史", "逐段"))
    issues = [*book["issues"]]
    for k, ctx in book["markets"].items():
        issues.extend(f"{REGION[k]}{i}" for i in ctx["issues"])
    packet = {
        "view": "macro-sentiment-context",
        "research_use_only": True,
        "status": "partial" if issues else "available",
        "主题": query,
        "核对日": book["date"],
        "用途": BOUNDARY,
    }
    if not any(
        ctx.get("index") or ctx.get("economy") or ctx.get("business") or ctx.get("backdrop")
        for ctx in book["markets"].values()
    ) and (macro_only or not book.get("public")):
        packet["status"] = "unavailable"
    if issues:
        packet["暂缺或过期"] = issues
    if query.endswith("来源"):
        return {**packet, "资料": _sources(book)}
    packet["收盘日"] = {
        REGION[key]: s.get("index", {}).get("day") for key, s in book["markets"].items()
    }
    if "cycle_info" in book and not sector_only:
        packet["景气资料"] = (
            f"按{book['cycle_info']['edition']}版，核对日{book['cycle_info']['as_of']}。"
            + book["cycle_info"]["note"]
        )
    prefix = query[: query.index("复盘") + 2]
    packet["可追问"] = [
        prefix + part for part in ("简版", "反例", "明细", "逐段", "来源") if prefix + part != query
    ]
    if query.endswith("反例"):
        if sector_only:
            alt = prefix + "基本面反例"
        elif not macro_only:
            alt = prefix + "情绪反例"
        else:
            alt = prefix.replace("宏观", "大盘") + "反例"
        if alt != query:
            packet["可追问"].append(alt)
        return {**packet, **cases(book, query)}
    if query.endswith("简版"):
        packet["这次先看"] = brief(book)
        packet["历史读法"] = (
            "从观察日的下个收盘向后看60个交易日。从早到晚去掉重叠期，"
            "期间最大跌幅从高点算到后续低点。"
        )
        return packet
    if not history_only:
        packet["这次先看"] = []
        for k, v in book["markets"].items():
            if macro_only:
                packet["这次先看"].append(quick_macro(k, v) + macro_watch(k, v))
            elif not sector_only:
                packet["这次先看"].append(
                    REGION[k] + "。" + situation(k, v) + quick_macro(k, v) + observation(k, v)
                )
        if not macro_only:
            packet["这次先看"].append("半导体。" + _watch_sector(book))
    packet["历史读法"] = METHOD
    packet["观察日期"] = (
        ("股价和压力用最近一次已核实的收盘，历史取每周最后一次收盘。" if not macro_only else "")
        + (
            ""
            if sector_only
            else "景气用已收到的当期发布版。历史到发布月结束才采用，同月原表只保留两位小数。"
        )
        + ("" if macro_only else "行业经营资料按统计月后第二个月首个收盘对齐，仍可能有事后修订。")
    )
    if deep:
        why = []
        if not macro_only:
            why.append(
                "指数按权重计算，少数大公司也能拉动指数。每只股票只数一次，可以看上涨是否扩散。"
                "两周比较只用三次收盘都有价格的同一批股票。"
            )
        if not sector_only:
            why.append(
                "经济景气衡量经济活动相对长期趋势的位置和变化。企业债比国债多出的收益也会因国债利率下降而增大，"
                "要分别看两种利率。"
            )
            if "cn" in book["markets"]:
                why.append(
                    "沪深每日大跌的股票占比反映下跌波及的范围。近期平均值能区分单日冲击与持续压力。"
                )
            if "us" in book["markets"]:
                why.append(
                    "美国期权价格反映为应对未来波动愿付的代价。预期波动和实际涨跌方向是两件事。"
                )
        if not macro_only:
            why.append(
                "半导体跑赢大盘说明股价相对更强。利润增长仍需与经营现金流对照，"
                "工厂产能利用率还会受新厂投产影响，不能互相替代。"
            )
        packet["这些读数能说明什么"] = why
    packet["怎样算相似"] = (
        ""
        if sector_only
        else "大盘看是否高于200日均价、近20日涨跌方向，"
        "以及市场压力是否高于此前252个交易日的中位数。"
        "压力在国内看个股大跌占比的20日均值，美国看标普期权反映的预期波动。"
        "经济看当时发布的景气与100相比的位置和三个月变化方向。"
    ) + (
        ""
        if macro_only
        else "半导体行情看120日均价上下和近20日相对当地大盘的强弱，"
        "经营状况只比盈利或开工较上年同月的变化方向。"
    )
    for key, ctx in book["markets"].items():
        area = {}
        if not history_only:
            if not sector_only:
                if not macro_only:
                    area["市场情绪"] = market_facts(key, ctx)
                area["宏观环境"] = macro_facts(key, ctx)
            if not macro_only:
                area["行业内部和经营"] = sector_facts(key, ctx, book.get("public"))
        hs = ctx["histories"]
        for k in ORDER:
            if (
                not hs.get(k)
                or (sector_only and k not in {"price", "base"})
                or (macro_only and k not in {"cycle", "joint"})
            ):
                continue
            r = hs[k]
            if deep:
                area[TYPES[k]] = _history_details(
                    key, k, r, dates=by_date, economy=ctx.get("economy")
                )
            elif k == "joint":
                area[TYPES[k]] = _combination(r)
                if len(r["examples"]) > 1:
                    area["同时相近时的最差结局"] = _case(r["match"]["lowest_end"])
            else:
                area[TYPES[k]] = history_line(r)
        packet[REGION[key]] = area
    if not sector_only and packet["status"] != "unavailable":
        checked = check_historical_use(book["date"], book["markets"])
        if checked:
            packet["用相似记录能预报大跌吗"] = checked
        else:
            packet["预测能力"] = "未能核实过去的对照结果，不能把相似时期的涨跌次数当成预测。"
    if not history_only and not macro_only:
        packet["全球产业资料"] = _chip_context(book)
    packet["未用于查找相似时期"] = (
        "" if sector_only else "利率、问卷、新订单、贷款和失业资料只作当下参考。"
    ) + (
        ""
        if macro_only
        else "公司名单、周上涨家数、季报和全球销售只解释当下。"
        "行业经营情况另按事后整理的月报回看，当时没有这一整版。"
    )
    if not macro_only and not sector_only:
        packet["可追问"].extend([prefix.replace("大盘", t) for t in ("宏观", "半导体")])
    if not sector_only:
        packet["可追问"].extend(["经济周期修订 2008-08", "大盘研究缺口"])
    return packet


def market_review(
    text: str = "中美大盘复盘",
    *,
    surface: str = "research",
    cache: Path = DEFAULT,
    now: datetime | None = None,
) -> dict:
    q = review_query(text)
    if not q or surface != "research":
        raise ValueError("请单独查询中美大盘复盘或半导体复盘。此处只读公开研究资料。")
    markets = ("cn",) if q.startswith("A股") else ("us",) if q.startswith("美股") else ("cn", "us")
    focus = "industry" if "半导体复盘" in q else "macro" if "宏观复盘" in q else "all"
    book = evidence(cache, now=now, markets=markets, focus=focus)
    packet = format_review(book, q)
    packet["sources"] = list(
        dict.fromkeys(
            v for v in _sources(book).values() if isinstance(v, str) and v.startswith("https://")
        )
    )
    notes = [
        d["reuse"]
        for ctx in book["markets"].values()
        for d in ctx.get("backdrop", [])
        if d.get("reuse")
    ]
    if notes:
        packet["资料核对"] = notes
    if focus == "macro" and q.endswith(("宏观复盘", "宏观复盘明细")):
        from .economic_outlook import integrate

        return integrate(packet, book, cache, now)
    return packet


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="读取中美大盘复盘及相似历史")
    parser.add_argument("query", nargs="*", default=["中美大盘复盘"])
    from .review_queries import research_lookup

    query = " ".join(parser.parse_args().query)
    output = research_lookup(query)
    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
