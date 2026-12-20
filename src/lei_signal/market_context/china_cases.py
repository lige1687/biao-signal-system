"""Reproduce the registered comparisons from their signed, read-only summary."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd

from . import china_conflicts as conflict
from .combined_evidence import decide, prior_change, sign
from .cycle_archive import read_archive
from .review_inputs import ERRORS, current_index
from .us_publications import ROOT

PROOF = "7396609a3190e2a7a6b4116d223e5001bb9a354b3d4020d806d346d180f9f23a"
REPORT = "docs/experiments/cn-economy-industry-review-2026-12-20.md"
NAMES = {"510300": "沪深300", "510500": "中证500", "513500": "标普500", "513100": "纳斯达克100"}
MARKET = (
    "每月首个交易日收盘后看三项。指数是否高于200日均价，上月发布版的景气是否比三个月前高，"
    "企业债与国债的收益率差额是否缩小。债券报价至少滞后7天。三项齐备且至少两项同向才判断。"
)
INDUSTRY = (
    "每月首个交易日收盘后，分别看过去20个交易日上涨、最近统一披露期内收入增长、"
    "归属母公司股东的利润改善是否各过半。三项齐备且至少两项同向才判断。另把20天换5天复查。"
    "合计31个行业，同一个月各行业可能一起涨跌，实际只有23个月。"
)
HORIZON = "按下一次收盘到下月第二个交易日收盘的涨跌核对。相互比较只用两边都判断的月份。"
LIMIT = (
    "2024年起的价格未用于这次历史检验。旧资料已多次看过。"
    "只验证上述可重复的判断，不能把准确率套到整篇经济解读或下一次行情。"
)
COST = (
    "初始持有，月初首个交易日收盘判断，下次收盘执行，未判断时不动。换手每边扣0.10%，空闲资金不计息。"
    "同等投入指以策略的平均投入比例乘每天基金收益，仅作对照，未扣每天调回该比例的费用。"
    "未考虑每笔最低费用、成交限制与个人税费。"
)


def load_study(today: str, root: Path = ROOT):
    try:
        raw = (root / "docs/research/cn-market-evidence.v1.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != PROOF:
            return None
        z = json.loads(raw)
        if (
            z["study"] > today
            or z["holdout_from"] != "2024-01-01"
            or z["report"] != REPORT
            or not z["research_use_only"]
            or z["months"] != 1
            or not z.get("extra_review")
            or hashlib.sha256((root / REPORT).read_bytes()).hexdigest() != z["report_sha256"]
        ):
            return None
        return z
    except ERRORS:
        return None


def _record(hit, n):
    return f"{n}次中猜对{hit}次（{hit / n:.1%}）" if n else "缺少共同记录"


def _against(row):
    n = row["n"]
    if not n:
        return "没有同一批记录。"
    lo, hi = row["ci"]
    return (
        f"{n}次都判断，组合对{row['right']}次（{row['right'] / n:.1%}），"
        f"单看这项对{row['base']}次（{row['base'] / n:.1%}）。"
        f"差{100 * (row['right'] - row['base']) / n:+.1f}个百分点，"
        f"按月份重抽的95%范围为{100 * lo:+.1f}至{100 * hi:+.1f}个百分点。"
    )


def _split(row):
    if not row["n"]:
        return "未找到双方都有方向且三项有分歧的记录。"
    return (
        f"{row['n']}次意见不同，组合把价格判断改对{row['fixed']}次、改错{row['spoiled']}次。"
        f"其余{row['n'] - row['fixed'] - row['spoiled']}次没有改变价格的方向。"
        f"组合总共对{row['right']}次，只看价格对{row['base']}次。"
    )


def _score(z, sector, detail=False):
    s = z["main"]
    r = z["others"]
    a = z["same"]
    names = (
        ["只看上涨家数", "只看收入", "只看利润"]
        if sector
        else ["只看趋势", "只看景气", "只看企业债和国债的差额"]
    )
    out = {
        "区间": z["first"] + "至" + z["last"],
        "组合": f"共{s['all']}次，有判断的{_record(s['hit'], s['n'])}，"
        f"其余{s['all'] - s['n']}次未计入命中率。",
        "分别看涨跌": (
            f"实际上涨{s['up']}次中对{s['right_up']}次，下跌{s['down']}次中对{s['right_down']}次。"
            f"两类正确率平均{s['balanced']:.1%}。"
        ),
        "每次都看涨": _against(r["always"]),
        names[0]: _against(r["trend"]),
        "意见不同时": _split(z["split"]),
        "只看三项完全一致": _record(a["hit"], a["n"]) + "，其余时候没有给方向。",
    }
    if detail:
        out.update(
            {name: _against(r[k]) for name, k in zip(names[1:], ("cycle", "funding"), strict=True)}
        )
        out["去掉一项，剩下两项同向才判断"] = {
            "去掉" + name[2:]: _record(*z["omitted"]["no_" + k])
            for name, k in zip(names, ("trend", "cycle", "funding"), strict=True)
        }
    return out


def _fund(z, full=False):
    x = z["data"]
    a, b, c, d, e = (x[k] for k in ("always", "trend", "majority", "equal", "agree"))
    lo, hi = z["ci"]
    summary = (
        f"扣费年均，持有{a['annual']:.2%}，只看价格{b['annual']:.2%}，组合{c['annual']:.2%}，"
        f"同等投入{d['annual']:.2%}，一致才动{e['annual']:.2%}。"
        f"组合比持有{100 * (c['annual'] - a['annual']):+.2f}个百分点。"
        f"持有和组合的最大跌幅分别为{abs(a['worst']):.1%}、{abs(c['worst']):.1%}。"
    )
    if not full:
        return f"{z['first']}至{z['end']}。" + summary + f"组合买卖{c['trades']}次。"
    out = {
        "观察期": z["first"] + "至" + z["end"],
        "比较": summary,
        "不确定性": "组合比持有的年均差异按月重抽，"
        f"95%范围{100 * lo:+.1f}到{100 * hi:+.1f}个百分点。",
    }
    for label, v in (
        ("一直持有", a),
        ("只看价格", b),
        ("组合", c),
        ("同等投入", d),
        ("一致才动", e),
    ):
        out[label] = (
            f"年波动{v['vol']:.1%}，最大跌幅{abs(v['worst']):.1%}，"
            f"{v['months']}个自然月有{v['positive']}个月赚钱，买卖共{v['trades']}次。"
        )
    return out


def trading(z, sector=False, name="", detail=False):
    lines = {}
    if not sector:
        for k, b in z["funds"].items():
            lines[NAMES[k] + "场内基金" + k] = _fund(b, detail)
        x = z["funds"]["510300"]
        old = x["dev"]
        a = x["data"]
        p = x["random"]["agree"]
        lines.update(conflict.attribution(z, detail))
        lines["容易误判的例子"] = (
            f"沪深300三项都一致才变动，复核段年均{a['agree']['annual']:.2%}，"
            f"这段仅买卖{a['agree']['trades']}次。早一段只有{old['agree']:.2%}，当时持有为{old['always']:.2%}。"
            f"将买卖日期整体错开，{p:.1%}的结果不比原来差。还不足以据此变动持仓。"
        )
        lines["口径"] = (
            "两地基金都按人民币收盘计，包含已核对的分红与拆分。美国信息至少晚一天使用。" + COST
        )
    else:
        for k, b in z["industry_funds"].items():
            if name and b["name"] != name:
                continue
            if not (b["total"] or detail or name):
                continue
            label = "含已核分红" if b["total"] else "只比价格，未核齐分红"
            lines[b["name"] + "场内基金" + k + "（" + label + "）"] = _fund(
                b, detail and bool(name)
            )
        if not lines:
            return {"范围": "该细分没有可靠的对应场内基金收益对照。不能借用所属行业收益。"}
        lines["口径"] = (
            "行业基金按20个交易日的上涨家数与财报合用，和日常5日观察分开。基金成分和公司样本有差别。"
            + COST
        )
        if not detail and not name:
            lines["范围"] = "这里只列有分红核对的3只，另7只只有价格，展开可看。"
    return lines


def verdict(z, sector, view):
    detail = view in {"详细", "准确率", "收益"}
    conclusion = (
        "复核期内，行业三项合用的涨跌准确率低于全看涨。收入与利润往往说的是同一家企业，不能当成两份独立证据。"
        if sector
        else (
            "没有证据表明多数意见能稳定提高准确率或扣费收益。"
            "沪深300只比趋势多猜对一次，标普500少猜对两次。"
        )
    )
    if view == "收益":
        return {
            "判断": conclusion,
            "依据": INDUSTRY if sector else MARKET,
            "交易比较": trading(z, sector, detail=True),
            "边界": LIMIT,
        }
    out = {"判断": conclusion, "验证范围": (INDUSTRY if sector else MARKET) + HORIZON}
    if sector:
        s = z["sectors"]
        m = s["review-20"]
        u = m["conflict"]["fundamentals_diverge"]
        t = m["conflict"]["fundamentals_override"]
        out["按二十日上涨家数"] = _score(m, True, detail)
        out["遇到分歧怎么办"] = (
            f"收入与利润同向、价格反向时，改对{t['fixed']}次，改错{t['spoiled']}次。"
            f"早一段{_split(s['dev-20']['split'])}收入与利润互相矛盾时，"
            f"组合跟随股价，{_record(u['right'], u['n'])}。"
            "先区分价格和已公布经营，不把两份财报数据重复算票。"
        )
        out["改用五日上涨家数"] = _score(s["review-5"], True, detail)
        out["行业限制"] = (
            "同一行业的公司按相同金额计算。旧股价偏向仍有记录的沪深上市公司，报表可能有后续更正，当前还含北交所。"
        )
    else:
        for k, title in (("CHN", "沪深300"), ("USA", "标普500")):
            s = z["markets"][k]
            out[title] = _score(s, False, detail)
            if view == "反例" or detail:
                out[title]["三项都弱仍反涨的例子"] = example(s["patterns"].get("---"))
        out["遇到分歧怎么办"] = (
            "价格用来判断市场已经怎么走，景气看企业需求，债券看融资压力。都要说清截至日期。它们分歧时只列能改变认识的下一条证据，暂停涨跌推断。"
        )
    if sector or view in {"分歧", "详细"}:
        out["行业和大盘意见相反时"] = conflict.sectors(z, "摘要" if view != "详细" else view)
    if view not in {"简版", "分歧", "反例", "准确率"}:
        out["扣费后"] = trading(z, sector, detail=detail)
    out["边界"] = LIMIT
    return out


def example(data):
    if not data or not data[4]:
        return "没有可列的反向例子，不能据此排除风险。"
    first, last, ret, loss = data[4][0]
    return f"{first}至{last}，期末{ret:+.2%}，途中最大跌幅{abs(loss):.2%}。"


def pattern_line(v):
    if not v:
        return "没有三项方向都可比的旧记录，不估计上涨概率。"
    n, up, median, worst, _ = v
    return (
        f"找到{n}次，{up}次收涨，涨跌中位数{median:+.2%}，途中最大跌幅{abs(worst):.2%}。"
        "这些是旧样本，不能当作这次上涨的概率。"
    )


def sector_history(z, info, b, view=""):
    key = b["name"]
    if not z:
        return {"范围": "历史原件待核。"}
    if not key:
        s = z["sectors"]["review-5"]
        return {
            "五日涨跌和两项经营合用": _score(s, True, view == "详细"),
            "范围": INDUSTRY + HORIZON,
        }
    saved = z["groups"].get(key)
    if not saved:
        return {"范围": "这个细分没有单独检验过，不能拿上一级行业的历史替代。"}
    hit, n = saved["joint"]
    pairs = saved["over"]
    base = {
        "五日与财报合用": _record(hit, n)
        + f"。与只看股价都判断的{pairs['n']}次，合用对{pairs['right']}次，股价对{pairs['base']}次。"
    }
    if view in {"准确率", "详细", "分歧"} and "compare" in saved:
        base["同行业同月份"] = {
            label: _against(saved["compare"][k])
            for label, k in (
                ("每次都看涨", "always"),
                ("只看收入", "cycle"),
                ("只看利润", "funding"),
            )
        }
        base["分歧时"] = _split(saved["split"])
        base["限度"] = "历史最多23个月。单个行业的几次差异不能可靠比较方法优劣。"
    if b["fragile"] or b["matched"] < 10 or b["matched"] <= b["total"] / 2 or not info.get("dates"):
        return {**base, "本次": "分组不稳或共同样本不足，暂停相似月份比较。"}
    a = b["matched"]
    k = decide(*(sign(2 * b[x] - a) for x in ("price", "sales", "profit")))["pattern"]
    v = saved["patterns"].get(k)
    return {
        **base,
        "上涨、增收、利润改善的覆盖面都相似时": pattern_line(v),
        "反例": example(v),
        "比较范围": "只比这三项过半、低于半数或持平的状态。历史按月初，"
        "2021年9月至2023年8月，每家公司同等金额。"
        "当前为最新收盘，含北交所。过去偏向仍有行情的沪深公司，报表可能有更正。" + HORIZON,
    }


def month_status(z, cache, ctx):
    """The registered month-start observation is distinct from a daily or revised reading."""
    if not z or not ctx.get("index"):
        return {}
    try:
        close = ctx["index"]["day"]
        px = current_index(cache, "cn", close)
        first = px.loc[close[:7] :].index[0]
        if first.day > 15 or len(px.loc[:first]) < 200:
            raise ValueError("月初交易日待核")
        dev = float(px.at[first] / px.loc[:first].tail(200).mean() - 1)
        edition = str(first.to_period("M") - 1)
        snap = read_archive(cache / "macro_context/research_cycles")
        changes = snap["markets"]["CHN"]["history"][edition]
        if snap["date"] > ctx.get(
            "verified_date", str(pd.Timestamp.now(tz="Asia/Shanghai").date())
        ):
            return {}
        change = round(changes[1] - changes[2], 8)
        f = pd.read_parquet(
            cache / "cn_macro_credit_liquidity/cn_bond_credit_spread.parquet",
            columns=["gov_3y", "mtn_aaa_3y"],
        )
        if not f.index.is_monotonic_increasing or not f.index.is_unique:
            raise ValueError("债券报价日期不符")
        row = prior_change((f.mtn_aaa_3y - f.gov_3y).dropna(), first)
        signs = sign(dev), sign(change), sign(-row["extra"])
        if None in signs:
            raise ValueError("资料不足")
        votes = decide(*signs)
        pattern = votes["pattern"]
        conflict = {
            "split": "月初的三项有分歧。只对照历史，不按多数意见交易。",
            "agree": "月初三项方向相同，旧记录中也可能反向，不能据此判断本次涨跌。",
        }.get(votes["kind"], "存在持平或未定项目，不把缺数算成看跌。")
        observed = z["markets"]["CHN"]["patterns"].get(pattern)
        return {
            "按月初资料回看": (
                f"{first.date()}沪深300相对200日均价{dev:+.2%}，{edition}发布版的景气较三个月前"
                f"{change:+.2f}点，{row['quote']}企业债比国债多付的利息较{row['previous']}变化{row['extra']:+.2f}个百分点。"
            ),
            "三项关系": conflict,
            "同方向的历史月份": pattern_line(observed),
            "方向相反的例子": example(observed),
            "比较范围": "2019年8月至2023年8月。本次回看不代表事前预测。"
            "只看月初三项的方向，不要求政策、订单或今日收盘相同。" + HORIZON,
        }
    except ERRORS:
        return {"限制": "本月初三项资料不全，暂停按月初找相似月份。"}
