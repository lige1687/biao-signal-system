"""On-demand evidence for indicator disagreement. No trading decisions or probability display."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import path_readings
from .review_inputs import ERRORS

ROOT = Path(__file__).resolve().parents[3]
REPORT = "docs/experiments/market-disagreement-paths-2026-12-21.md"
BOOK = "docs/research/market-disagreement-paths.v1.json"
DIGEST = "6d1c9e6757d56ad86d8ef92de920bbed697a4dcc0acf0b8bc27aecc66258c582"
SUMMARY = (
    "三项意见相反时，先看价格和近期波动。暂缓猜下月涨跌，也不把分歧直接当作大跌预警。"
    "在同样多的核查月份里，沪深300加入分歧后少找到两次下跌，标普500没有多找到。"
)
PERIOD = (
    "分别核对沪深300在2019年8月至2023年8月、标普500在2019年10月至2023年9月的价格。"
    "当地每月首个交易日收盘看三项。从第二个收盘起到下月第二个收盘，"
    "任意收盘比起点低至少5%算一次，向上同样计算。"
    "不含盘中高低点、分红或汇率。已看过的历史不能直接当作下一次的概率。"
)
MEASURE = (
    "看相对200日均价的位置、上月已发布的经济景气比三个月前的变化、"
    "企业债比国债多付的利息是否比三个月前减少。只比较三项都有方向的月份。"
    "200日均价包含判断当天。共同债券报价至少留七个自然日。"
)
WATCH = [
    "先看收盘和上涨家数是否都在改善，再看最近20个交易日的涨跌幅是否更不稳定。",
    "若债券利率差缩小，拆开看企业债与国债各自利率。国债利率涨得更快时，企业未必少付利息。",
    "若景气和价格相反，等下一期订单、消费和实际贷款核实需求。后来的反弹不能抹去途中下跌。",
]
BOUNDARY = "只核对公开资料。暂不判断不等于卖出、减持或持有。没有据此改变交易和通知。"
LINKS = {
    "经济景气版本": "https://data-explorer.oecd.org/s/da",
    "中国债券": "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more",
    "美国企业债": "https://fred.stlouisfed.org/series/DBAA",
    "美国国债": "https://fred.stlouisfed.org/series/DGS10",
    "标普500收盘": "https://fred.stlouisfed.org/series/SP500",
    "近期波动的研究": "https://www.nber.org/papers/w10914",
    "投资人分歧的研究，不能直接代替这里的三项分歧": "https://www.nber.org/papers/w7687",
}


def study(today: str, root: Path = ROOT):
    """Never attach numbers before their report exists, or after its evidence changes."""
    try:
        b = root / BOOK
        doc = root / REPORT
        if (
            b.is_symlink()
            or doc.is_symlink()
            or b.stat().st_size > 75000
            or doc.stat().st_size > 75000
        ):
            return None
        raw = b.read_bytes()
        if hashlib.sha256(raw).hexdigest() != DIGEST:
            return None
        s = json.loads(raw)
        reg = json.loads((root / "docs/experiments/registry.json").read_bytes())["entries"][REPORT]
        if (
            s["report"] != REPORT
            or not s["research_only"]
            or today < s["edition"]
            or reg["execution_status"] != "completed"
            or not s["report_sha256"]
            == reg["report_sha256"]
            == hashlib.sha256(doc.read_bytes()).hexdigest()
        ):
            return None
        return s
    except ERRORS:
        return None


def _evidence(x, view):
    a = x["summary"]
    w, m, c = a["all"], a["split"], a["agree"]
    h = x["attention"]
    if view == "反例":
        return [
            f"{s['asof']}多数看{'涨' if s['opinion'] == 1 else '跌'}，"
            f"从{s['start']}至{s['end']}，相比起点最低{s['low']:+.2%}，"
            f"最高{s['high']:+.2%}，到期{s['ret']:+.2%}。"
            for s in x["examples"]
        ]
    cost = (
        f"暂停{m['n']}次会少说错{m['wrong']}次，也会少说对{m['right']}次。"
        f"原本正确的判断中有{m['up_correct']}次猜对上涨、{m['down_correct']}次猜对下跌。"
        f"这{m['n']}个月里到期上涨{m['end_up']}次，途中曾涨至少5%的有{m['up']}次。"
    )
    coverage = (
        f"全体{w['n']}个月按多数猜对{w['right']}次（{w['right'] / w['n']:.1%}）。"
        f"只剩同向月份，{c['n']}次中对{c['right']}次（{c['right'] / c['n']:.1%}），"
        f"只覆盖{c['n'] / w['n']:.1%}的月份。"
    )
    count = (
        f"分歧的{m['n']}个月里，{m['down']}次跌到起点以下至少5%，{m['up']}次涨到起点以上至少5%。"
        f"同向的{c['n']}个月仍有{c['down']}次跌到起点以下至少5%。"
        f"分歧合起来只有{x['spans']}段。"
    )
    if view == "准确率":
        return {"暂停的代价": cost, "到期方向": coverage, "途中风险": count}
    result = {
        "途中涨跌": count,
        "相同次数的比较": (
            f"共{w['down']}次下跌至少5%。都挑{m['n']}个月核查，"
            f"只看近期波动找到{h['scale']['caught']}次，参考趋势和波动找到{h['base']['caught']}次，"
            f"再加分歧找到{h['full']['caught']}次。"
        ),
    }
    if view != "简版":
        result["暂停的代价"] = cost
    if view == "详细":
        p = x["skill"]
        lo, hi = x["interval"]
        result.update(
            {
                "到期方向": coverage,
                "预测误差": (
                    f"越小越好。早期发生率{p['constant']['error']:.4f}，"
                    f"用趋势和波动{p['base']['error']:.4f}，加分歧{p['full']['error']:.4f}。"
                    f"比趋势和波动改善{p['delta']:+.4f}，差异的95%范围{lo:+.4f}至{hi:+.4f}。"
                    "正负两种结果都不能排除。"
                ),
                "反例": _evidence(x, "反例"),
            }
        )
    return result


def review(key, view, cache, now):
    today = now.date().isoformat()
    x = study(today)
    issues = []
    out = {}
    closes = {}
    if view in ("", "详细", "这次不同", "更新", "下一步"):
        current, closes, missing = path_readings.current(cache, now)
        issues.extend(missing)
        out["按本月资料回看"] = current
    if view == "来源":
        out.update({"公开来源": LINKS, "比较方法": MEASURE})
    elif view == "更新":
        out["怎么更新"] = (
            "股指只读已收盘的交易日，月初三项按各自资料日期重看。"
            "美国债券沿用原有月度资料和已核过的原表，未齐时只说能核实的部分。"
            "历史检验固定，不自动改写。"
        )
    elif view == "下一步":
        out["下一步"] = WATCH
    if not x:
        issues.append("比较报告、公开记录或日期待核，暂不提供相关历史判断。")
    else:
        out["检验归档日"] = x["edition"]
        if view not in ("更新", "来源", "下一步"):
            if view == "反例":
                out["判断"] = "同样在2022年6月初出现分歧，两地多数都看跌，后来一个涨一个跌。"
                out["如何选例"] = (
                    "只列每地分歧后最低收盘最差及最高收盘最好的一段，不能代表常见结果。"
                )
            elif view == "准确率":
                out["判断"] = (
                    "沪深300只剩四成月份有判断。标普500跳过分歧月，会少错9次，也少说对15次。"
                )
            else:
                out["判断"] = SUMMARY
            if view == "这次不同":
                out["判断"] = (
                    "本月价格和经济证据分开看。月初三项根据当时版本回看，当前观察还没有完整走到下月。"
                )
                out["下一步"] = WATCH
            else:
                for c, label in (("CHN", "沪深300"), ("USA", "标普500")):
                    out[label] = _evidence(x["markets"][c], view)
                out["历史范围"] = PERIOD
                if view in ("", "详细"):
                    out["下一步"] = WATCH
            if view in ("详细", "准确率", "历史"):
                out["月份为何不同"] = (
                    "标普500原来有46次多数判断。2021年11月一项持平，另两项都看涨。"
                    "与分歧、全同两组比较时，剔除这一次，剩下45个月。"
                )
            if view in ("详细", "历史", ""):
                out["如何比较"] = MEASURE + (
                    "用早期资料估计风险，按估计值从高到低挑同样数量的月份。"
                    "只比较排序，未在当时发出预警。"
                )
    return {
        "view": "macro-sentiment-context",
        "research_use_only": True,
        "主题": key,
        "status": "partial" if issues else "available",
        "核对日": today,
        **({"收盘日": closes} if closes else {}),
        **out,
        **({"暂缺或过期": issues} if issues else {}),
        "可追问": [
            "那会错过多少上涨",
            "只看反例",
            "这次有什么不同",
            "下一步看什么",
            "展开",
            "来源",
        ],
        "sources": list(LINKS.values()),
        "用途": BOUNDARY,
    }
