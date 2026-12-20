"""Read already-audited historical comparisons. Presentation never reruns a search."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .policy_history import direction
from .review_inputs import ERRORS
from .review_language import _move
from .us_publications import ROOT

EVIDENCE = "a20f63a6a85b250a749e9816c3b45576ae6add32f0f73e931f691bc61e34ca0c"
REPORT = "docs/experiments/us-economic-policy-review-2026-12-20.md"
METHOD = (
    "以联储公布的利率变动表日期或月初首个收盘为起点。"
    "利率看90个自然日后目标上限的净变化，不代表下次会议。"
    "景气看三个月后同一版中近三个月的方向，不能代替经济实际增速。"
    "标普500从起点的下次收盘再看60个交易日，未计股息和费用。"
    "每段都等上述观察期结束才取下一段，旧股价只用到2023年。"
)
URLS = {
    "联储目标变动表": "https://www.federalreserve.gov/monetarypolicy/openmarket.htm",
    "未扣季节因素的消费价格历史": "https://fred.stlouisfed.org/data/CPIAUCNS.txt",
    "劳工统计局同比核对": (
        "https://www.bls.gov/regions/mid-atlantic/data/consumerpriceindexhistorical_us_table.htm"
    ),
    "首次申领失业金": "https://fred.stlouisfed.org/series/ICSA",
}


def read_study(today: str, root: Path = ROOT) -> dict | None:
    try:
        raw = (root / "docs/research/us-economic-policy-evidence.v1.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != EVIDENCE:
            return None
        z = json.loads(raw)
        if (
            z["study"] > today
            or not z["research_use_only"]
            or z["report"] != REPORT
            or z["horizon"] != 60
            or z["rate_days"] != 90
            or z["holdout_from"] != "2024-01-01"
            or not z["split"]["holdout_sealed"]
            or hashlib.sha256((root / REPORT).read_bytes()).hexdigest() != z["report_sha256"]
        ):
            return None
        return z
    except ERRORS:
        return None


def same_decision(data: dict, official: dict) -> bool:
    ref = data["reference"]
    policy = official.get("policy")
    return bool(
        policy
        and policy["period"] == ref["effective"]
        and all(
            policy["values"][key] == ref[k]
            for key, k in (("low", "low"), ("high", "high"), ("change_bp", "up"))
        )
    )


def same_activity(data: dict, ctx: dict) -> bool:
    c = ctx.get("economy")
    return bool(
        c
        and data["latest"]["state"]
        == [direction(c["综合领先指标"] - 100), direction(c["三个月变化（点）"])]
    )


def _case(item: dict) -> str:
    rate = item["rate"]
    rate_text = f"{'上升' if rate > 0 else '下降'}{abs(rate) / 100:.2f}个百分点" if rate else "持平"
    return (
        f"{item['day']}起，90天后利率上限{rate_text}。"
        f"标普500从{item['start']}收盘到{item['close']}收盘{_move(item['ret'])}，"
        f"中途从高点最多跌{abs(item['draw']):.2f}%。"
    )


def _row(g: dict, key: str) -> dict:
    return next(x for x in g["cases"] if x["day"] == g["match"][key])


def distinction(study: dict) -> str:
    ref = study["reference"]["yields"]
    g = study["groups"]["hike_matched"]
    _, middle, high = g["real"]
    return (
        f"同样按加息表列日期往前至少三天取数，{ref['as_of']}美国十年期扣除通胀影响的国债"
        f"收益率为{ref['real']:.2f}%，高于过去{g['match']['n']}段的最高{high:.2f}%"
        f"和中位数{middle:.2f}%。国债能提供更高的实际回报，"
        "要让投资者接受同样的股价，未来利润需要更有把握。"
    )


def policy_summary(study: dict) -> str:
    g = study["groups"]["hike_matched"]
    m = g["match"]
    return (
        f"同样加息0.25个百分点，且此前景气高于长期趋势、近三个月改善的{m['n']}段里，"
        f"{m['rate']['up']}段在90天后利率上限更高，{m['up']}段标普500在随后60个交易日收涨，"
        f"同时发生只有{g['both']}段。"
        f"其中{max(g['rounds'])}段来自同一轮加息，全部只跨{m['hikes']}轮。"
        f"期末涨跌中位数{m['median']:+.2f}%，中途最多跌{abs(_row(g, 'worst')['draw']):.2f}%。"
        "无法据此估计这次的概率。"
    )


def economic_summary(study: dict) -> str:
    g = study["groups"]["month_matched"]
    m = g["match"]
    c = m["activity"]
    a = g["reverse"]["activity"]
    return (
        f"单看景气高于趋势、近三个月改善，{m['n']}个不重叠时期中，三个月后景气"
        f"{c['up']}段增强、{c['down']}段减弱。"
        f"从近往远选，有结果的{a['n']}段中{a['up']}段增强，"
        f"另有{g['reverse']['n'] - a['n']}段缺少三个月后可比较的资料。"
        "现在景气偏强，无法单凭它断定下季度会加速。"
    )


def _line(group: dict) -> str:
    m = group["match"]
    return (
        f"{m['n']}段中，90天后利率上限较高{m['rate']['up']}段、相同{m['rate']['same']}段、"
        f"较低{m['rate']['down']}段。标普500期末上涨{m['up']}段，"
        f"涨跌中位数{m['median']:+.2f}%，中途最大跌幅{abs(_row(group, 'worst')['draw']):.2f}%。"
    )


def history(study: dict, *, economic: bool, current: bool, detail=False, all_dates=False) -> dict:
    groups = study["groups"]
    strict = groups["hike_matched"]
    same = groups["hike_same"]
    months = groups["month_matched"]
    z = {}
    if economic:
        z["只看景气"] = economic_summary(study)
    if current:
        z["同幅加息且景气相近"] = policy_summary(study)
        z["后来的景气"] = (
            f"这{strict['match']['n']}段里，三个月后景气有{strict['match']['activity']['down']}段转弱。"
            f"从近往远选则有{strict['reverse']['activity']['down']}段转弱。"
            "没有要求当时的就业、通胀、盈利和股价也一样。"
        )
        z["同类中的反例"] = _case(_row(strict, "worst"))
    else:
        z["范围"] = "本期政策与研究时的加息条件未核对一致。以下只回看旧的加息事件。"
    recent = same["late"]
    z["放宽为只看加息0.25个百分点"] = _line(same) + (
        f"单看后段复核的{recent['n']}段，只有{recent['up']}段收涨。"
    )
    z["怎么算"] = METHOD
    if detail or all_dates:
        z["每次加息不论幅度"] = _line(groups["hike_all"])
        z["只看同幅度时的下跌例子"] = _case(_row(same, "lowest"))
        if current:
            z["相同经济和加息条件"] = _line(strict)
            v = study["reference"]["cycle"]
            z["当日能比什么"] = (
                f"以前一整月可读的版本比较。本次用{v['edition']}版，观察的是{v['period']}，"
                f"景气{v['level']:.2f}，较三个月前上升{v['change']:.2f}点。"
                "会后新公布的物价与最新景气均未回填。"
            )
            z["换个选法"] = (
                f"按最近的时间往前选，{strict['reverse']['n']}段中{strict['reverse']['up']}段收涨。"
                f"先把全部加息分开再选相似情况，则{strict['fixed']['n']}段中{strict['fixed']['up']}段收涨。"
                f"每轮仅取首次符合者，{strict['limits']['first']['n']}次里只有"
                f"{strict['limits']['first']['equity_up']}次收涨。后段复核没有严格同类。"
            )
            prices = groups["hike_prices"]["match"]
            z["把通胀也考虑进去"] = (
                "另用事后核对的居民消费价格表，各期都往前退三个月，比较当月同比与一年前的同比。"
                f"同样加快的只剩{prices['n']}段，全部出自一轮，无法判断是否有帮助。"
                "未还原每次初发时间。"
            )
        if economic:
            z["同样景气下的股市"] = _line(months)
            z["月初不挑景气"] = _line(groups["month_all"])
            old = study["former_equity_only"]
            z["和只查宏观复盘的区别"] = (
                f"原先只跟股价60个交易日，有{old['n']}段、{old['up']}段上涨。"
                f"这里还要等满90天看政策，{old['shifted']}个起点后移一个月。"
                "共同日期的股价结果相同。"
            )
    if all_dates:
        z["只看同幅加息逐次"] = [_case(row) for row in same["cases"]]
        if current:
            z["同时景气相似逐次"] = [_case(row) for row in strict["cases"]]
        if economic:
            z["只看景气逐段"] = [_case(row) for row in months["cases"]]
    return z


def counterexamples(study: dict, *, current: bool, economic: bool) -> dict:
    g = study["groups"]
    ans = {}
    if current:
        ans["同幅加息且景气相近，期末下跌"] = [
            _case(r) for r in g["hike_matched"]["cases"] if r["ret"] < 0
        ]
        ans["这次的区别"] = distinction(study)
    if economic:
        ans["景气相近，不限政策，期间跌幅最大"] = _case(_row(g["month_matched"], "worst"))
    ans["只要求加息0.25个百分点，期间跌幅最大"] = _case(_row(g["hike_same"], "worst"))
    ans["只要求加息0.25个百分点，期末跌幅最大"] = _case(_row(g["hike_same"], "lowest"))
    ans["怎么算"] = METHOD + "放宽条件的反例与严格相似的时期分开看。"
    return ans
