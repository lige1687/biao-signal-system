"""Small, date-labelled responses for the explicit short review, from the same verified book."""

from __future__ import annotations

from .review_inputs import BROAD, CHIPS
from .review_language import _move, _pct, _sign, macro_watch, observation, quick_macro


def _past(record: dict | None, kind: str) -> str:
    if not record or not record["match"]["n"]:
        return f"{kind}未找到可核实的完整区间。"
    m, r, v = (record[k] for k in ("match", "reverse", "validation"))
    worst = abs(m["worst"]["drawdown"])
    if m["n"] == 1:
        row = record["examples"][0]
        return (
            f"{kind}只有{row['date']}一例，期末{_move(row['return'])}，途中最大跌幅{worst:.2f}%。"
        )
    text = f"{kind}有{m['n']}段，{m['up']}段收涨，途中最大跌幅{worst:.2f}%。"
    if m["n"] < 5:
        return text + "样本少。"
    text += f"期末涨跌中位数{_pct(m['median'])}。"
    if record["changes_sign"]:
        text += f"从最近倒推则为{_pct(r['median'])}，方向改变。"
    elif v["n"] and v["up"] == 0 and m["up"] > m["n"] / 2:
        text += f"后段复核的{v['n']}段全部没涨。"
    elif r["up"] != m["up"] or r["n"] != m["n"]:
        text += f"倒过来选则是{r['n']}段中{r['up']}段收涨。"
    elif record["fixed"]["sign_differs"]:
        text += "先固定对照日期，中位数会变号。"
    return text


def _week(ctx: dict) -> str:
    w = ctx.get("breadth", {}).get("week")
    if not w:
        return ""
    move = f"当周{_move(ctx['week_pct'])}，" if "week_pct" in ctx else ""
    return (
        f"截至{w['dates'][-1]}，{move}同批{w['common']}只股票中，周上涨家数"
        f"由{w['previous']['up']}家变为{w['current']['up']}家。"
    )


def _market(key: str, ctx: dict) -> str:
    idx, risk, hs = ctx.get("index"), ctx.get("pressure"), ctx["histories"]
    if not idx:
        return quick_macro(key, ctx) + "收盘日或价格待核，不做当前走势比较。"
    s = (
        f"{BROAD[key]}在{idx['day']}{_sign(idx['dev'])}200日均价，"
        f"近20个交易日{_move(idx['return20'] * 100)}。" + _week(ctx)
    )
    if risk:
        what = "近20日大跌股票占比均值" if key == "cn" else "期权反映的预期波动"
        s += f"{what}{_sign(risk['stress'])}此前一年中位数。"
    s += quick_macro(key, ctx)
    if hs.get("joint"):
        s += _past(hs["joint"], "走势、情绪和景气均相近时")
    elif hs.get("emotion"):
        s += _past(hs["emotion"], "只比较走势和情绪")
    else:
        s += "组合条件的历史资料不足。"
    return s + observation(key, ctx)


def _industry(key: str, ctx: dict, sample: dict | None) -> str:
    s = ""
    if ctx.get("sector"):
        q = ctx["sector"]
        s += (
            f"{q['day']}，{CHIPS[key]}近20日{_move(q['return20'] * 100)}，"
            f"与大盘的涨跌差为{q['relative'] * 100:+.2f}个百分点。"
        )
    m = ctx.get("members")
    if m:
        pool = "中证半导体" if key == "cn" else "美国上市半导体基金持股"
        s += (
            f"截至{m['dates'][-1]}，{pool}{m['universe']}只中，"
            f"{m['common']}只周度可比，{m['current']['up']}只上涨。"
        )
    if key == "cn" and sample and not sample.get("outdated"):
        a = sample["accounts"]
        s += (
            f"截至{a['period']}的年内报告，{a['n']}家中{a['profit_growth']}家利润同比增长，"
            f"其中{a['profit_growth_cash_negative']}家经营现金流为负。下期看回款和备货。"
        )
    if key == "us" and (b := ctx.get("business")) and not b.get("outdated"):
        s += (
            f"{b['month']}美国半导体及其他电子元件产能利用率从上月{b['previous']:.2f}%"
            f"变为{b['value']:.2f}%。下期核对开工和销售。"
        )
    return s + _past(ctx["histories"].get("price"), "只比较行业行情")


def brief(book: dict) -> list[str]:
    answer = []
    for key, ctx in book["markets"].items():
        if book["focus"] == "macro":
            note = quick_macro(key, ctx)
            note += _past(ctx["histories"].get("cycle"), BROAD[key] + "遇到相似景气时")
            note += macro_watch(key, ctx)
        elif book["focus"] == "industry":
            note = _industry(key, ctx, book.get("public"))
        else:
            note = _market(key, ctx)
        answer.append(("A股" if key == "cn" else "美股") + "。" + note)
    return answer
