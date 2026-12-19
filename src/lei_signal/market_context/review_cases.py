"""Read counterexamples from the same non-overlapping periods as the main answer.

Keep the exact series and dates. No new search, matching, or estimates here.
"""

from __future__ import annotations

from .review_language import REGION, TYPES, _move


def case_kind(query: str) -> str:
    if query.endswith("基本面反例"):
        return "base"
    if query.endswith("情绪反例"):
        return "emotion"
    if "半导体复盘" in query:
        return "price"
    return "cycle" if "宏观复盘" in query else "joint"


def cycle_display(values: list, economy: dict) -> tuple[str, str]:
    """Show the same current number as in the brief, keeping archive rounding explicit."""
    level, delta = economy["综合领先指标"], economy["三个月变化（点）"]
    current = f"{economy['观察月']}景气{level:.2f}，同版三个月变化{delta:+.2f}点"
    if f"{values[1]:+.2f}" == f"{delta:+.2f}":
        return current, ""
    return current, (
        f"当天核对的原始读数相减为{delta:+.4f}点。发布历史表先把两个月的读数各保留两位小数，"
        f"再相减为{values[1]:+.2f}点。两者方向相同，历史只按方向分组。"
    )


def _distance(value: float, days: int) -> str:
    if not value:
        return f"与{days}日均价相同"
    side = "高" if value > 0 else "低"
    return f"比{days}日均价{side}{abs(value) * 100:.2f}%"


def _state(key: str, kind: str, ctx: dict, row: dict | None) -> str:
    """Describe either one historical observation, or today's readings with their dates."""
    then = row is not None
    values = row["conditions"] if then else ctx["histories"][kind]["today"]
    if kind == "cycle":
        if not then:
            return cycle_display(values, ctx["economy"])[0] + "。"
        return f"当时景气{100 + values[0]:.2f}，同版三个月变化{values[1]:+.2f}点。"
    if kind == "base":
        name = "申万半导体估算的净资产收益率" if key == "cn" else "半导体及其他电子元件产能利用率"
        month = "" if then else ctx["business"]["month"]
        return f"{month}{name}比上年同月变化{values[0]:+.2f}个百分点。"
    prefix = "" if then else ctx["day"] + "，"
    if kind == "price":
        return (
            f"{prefix}{_distance(values[0], 120)}，近20个交易日涨跌幅减去当地大盘"
            f"为{values[1] * 100:+.2f}个百分点。"
        )
    unit = "个百分点" if key == "cn" else "点"
    pressure = "近20日大跌股票平均占比" if key == "cn" else "期权反映的预期波动"
    diff = (
        "持平"
        if not values[2]
        else (("高" if values[2] > 0 else "低") + f"{abs(values[2]):.3f}{unit}")
    )
    text = (
        f"{prefix}{_distance(values[0], 200)}，近20个交易日{_move(values[1] * 100)}。"
        f"{pressure}与此前252个交易日的中位数相比{diff}。"
    )
    if kind == "joint":
        if then:
            p = row["published"]
            text += (
                f"{p['edition']}版的{p['month']}景气{p['level']:.2f}，"
                f"三个月变化{p['change']:+.2f}点。"
            )
        else:
            e = ctx["economy"]
            text += (
                f"{e['观察月']}景气{e['综合领先指标']:.2f}，"
                f"三个月变化{e['三个月变化（点）']:+.2f}点。"
            )
    return text


def _outcome(row: dict) -> str:
    return (
        f"{row['date']}观察，{row['start']}至{row['end']}期末{_move(row['return'])}，"
        f"途中从高点最多跌{abs(row['drawdown']):.2f}%。"
    )


def _market_cases(ctx: dict, key: str, kind: str) -> dict:
    record = ctx["histories"].get(kind)
    if not record:
        return {"说明": "所问条件没有足够资料，未换用其他条件凑例子。"}
    m = record["match"]
    result = {"对象": record["target"], "这次": _state(key, kind, ctx, None)}
    if not m["n"]:
        return {**result, "说明": "在可用年份里没有同类完整时期，无法比较。"}
    worst, low, best = m["worst"], m["lowest_end"], m["best"]
    if m["n"] == 1:
        result["唯一一段"] = _outcome(low)
        result["当时"] = _state(key, kind, ctx, low)
        result["说明"] = "只见过一段，没有第二段可比较，不能估计下次概率。"
        return result
    reverse = record["reverse"]
    result["比较范围"] = (
        f"从最早开始选，{m['n']}段中{m['up']}段收涨。"
        f"从最近往前选，{reverse['n']}段中{reverse['up']}段收涨。下列例子沿用第一种选法。"
    )
    if low["return"] >= 0:
        result["说明"] = "这些时期都没有以亏损收尾，仍要看中途跌了多少。"
    elif best["return"] <= 0:
        result["说明"] = "这些时期都没有以收涨结束。"
    result["期末表现最差"] = _outcome(low)
    result["这一段的起点"] = _state(key, kind, ctx, low)
    result["途中跌得最深"] = (
        "与期末表现最差的是同一段。" if worst["date"] == low["date"] else _outcome(worst)
    )
    if worst["date"] != low["date"]:
        result["跌得最深那段的起点"] = _state(key, kind, ctx, worst)
    if best["return"] != low["return"]:
        result["期末表现最好"] = _outcome(best)
    return result


def cases(book: dict, query: str) -> dict:
    kind = case_kind(query)
    info = {
        "只比较": TYPES[kind],
        "读法": (
            "只比较方向，幅度可以不同。从观察日的下一次收盘开始看60个交易日，重叠时期只留一段。"
            "期末涨跌和中途跌幅分开看。极端例子是事后选出的，不能当作预测。"
        ),
    }
    if kind == "base":
        info["资料限制"] = "只看事后整理的月报，统计月后第二个月才对照股价。当时没有这整版资料。"
    if kind in {"joint", "cycle"}:
        info["资料限制"] = "当前用已收到的景气版，历史用当时发布的表，延至下月才计入。"
    if kind in {"joint", "emotion"} and "cn" in book["markets"]:
        info["大跌范围"] = "每天统计沪深股票中跌至少5%的占比，再算20个交易日的平均值。"
    for key, ctx in book["markets"].items():
        info[REGION[key]] = _market_cases(ctx, key, kind)
    return info
