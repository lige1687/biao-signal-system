"""Dated monthly and policy exercises. No live feeds, trading rules or model requests.

Cohorts are evaluated at the selected month, never at the end of the archive.
First reactions, broader communication and returns after the available close
are distinct. The default stage reads no predictions or outcomes.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path

from . import monthly_replay_practice as base

STUDY = "market-observation-horizons-2026-12-22"
INDEX = "7feac2511d5f74916195894968edc9f80b2d28789c35241335b87728afc1e3e9"
PERIODS = {1: "一个月", 3: "三个月", 6: "半年", 12: "一年", 36: "三年"}


def _index(root: Path, key: str) -> dict:
    page = root / "index.json"
    if page.resolve() != page:
        raise ValueError("请先核对练习目录")
    raw = page.read_bytes()
    if hashlib.sha256(raw).hexdigest() != INDEX:
        raise ValueError("练习目录有变化")
    manifest = json.loads(raw)
    if manifest["study"] != STUDY or key not in manifest["cases"]:
        raise ValueError("没有这一期的练习，不能借用其他月份")
    return manifest["cases"][key]


def _signed(value: float) -> str:
    return "0.00%" if abs(value) < 0.00005 else f"{value:+.2%}"


def _change(value: float) -> str:
    if abs(value) <= 1e-9:
        return "未变"
    text = f"{abs(value):.4f}".rstrip("0").rstrip(".")
    return ("上升" if value > 0 else "下降") + text + "个百分点"


def _count(row: dict) -> str:
    return f"{row['n']}个起点中{row['events']}个盈利"


def _historical(h: int, summary: dict, day: str, show: bool) -> list[str]:
    lines = [f"【{PERIODS[h]}】只查 {day} 之前已走完的同期限历史。"]
    all_past, trend, same = (summary[k] for k in ("all", "trend", "both"))
    for record in (all_past, trend, same):
        if record and record["last_end"] >= day:
            raise ValueError("相似历史尚未走完")
    if all_past and trend:
        lines.append(f"有当时版景气资料的{_count(all_past)}。只要求走势相似时，{_count(trend)}。")
    if not same:
        lines.append("原版缺失或没有符合条件的历史。无法进一步比较。")
        return lines
    lines.append(
        f"走势和景气变化都相似时，{_count(same)}。"
        f"扣费后中位数{_signed(same['median'])}，中间一半在{_signed(same['q1'])}至{_signed(same['q3'])}之间。"
    )
    lines.append(
        f"期间跌得最深的是 {same['worst_start']} 至 {same['worst_end']}，"
        f"一度较起点{_signed(same['worst_low'])}，最后扣费{_signed(same['worst_net'])}。"
    )
    groups = []
    labels = ("从最早往后选", "从最近往前选")
    for method in ("early", "recent"):
        rows = same["cohorts"][method]
        if any(not (x["asof"] < x["start"] < x["end"] < day) for x in rows):
            raise ValueError("历史期限与判断日不符")
        if any(a["end"] > b["start"] for a, b in zip(rows, rows[1:], strict=False)):
            raise ValueError("历史期间重复")
        groups.append((len(rows), sum(x["net"] > 0 for x in rows), rows))
    (n, a, _), (m, b, _) = groups
    lines.append(f"去掉重叠期间，{labels[0]}有{n}段、{a}段盈利。{labels[1]}有{m}段、{b}段盈利。")
    if (2 * a - n) * (2 * b - m) < 0:
        lines.append("仅仅改变挑选先后，盈利是否过半就反过来了。方向不可靠。")
    elif 2 * a == n or 2 * b == m:
        lines.append("至少一种选法盈亏各半，方向不清楚。")
    else:
        lines.append("去重后方向一致，仍可能集中在同一轮经济变化中。")
    if h == 36:
        lines.append("三年期间很长，可独立比较的次数很少。只看例子。")
    if show:
        for label, (_, _, records) in zip(labels, groups, strict=True):
            lines.append(label + "的完整明细")
            for row in records:
                lines.append(
                    f"{row['start']} 至 {row['end']}，期末{_signed(row['net'])}，"
                    f"最低较起点{_signed(row['low'])}。"
                )
    return lines


def _review_model(h: int, model: dict) -> list[str]:
    selected = {1: ["gain1", "move1"], 3: ["loss3"], 6: ["gain6"]}.get(h, [])
    if not selected:
        return ["这个期限没有预先留存的模型判断。"]
    lines = []
    for task in selected:
        q = model.get(task)
        if not q:
            lines.append("缺完整公报或到期历史，模型合看没有答案。")
            continue
        first, again, formatted = q["answers"]
        label = base.QUESTIONS[task]
        risk = task in ("loss3", "move1")
        boundary = (
            f"高于此前的{q['rate']:.2%}才提醒" if risk else "超过一半才算看盈利，恰好一半不作判断"
        )
        lines.append(
            f"模型估计{label}的可能性，首答{first:.0%}，原样复问{again:.0%}，"
            f"只改数字写法{formatted:.0%}。{boundary}。"
        )
        threshold = q["rate"] if risk else 0.5
        if (q["market"] > threshold) != (q["news"] > threshold) and (
            risk or (q["market"] != 0.5 and q["news"] != 0.5)
        ):
            lines.append(
                f"只给行情时估计{q['market']:.0%}，只给景气时估计{q['news']:.0%}。"
                "两者意见相反。先核对公告前市场预期与实际反应。"
            )
        if not q["separates"]:
            lines.append("在预先列好的32种完整情形中，首答不能区分两个方向。只保留原估计供复查。")
        if not q["consistent"]:
            note = "仍要查风险，不能把分歧当安全。" if risk else "不能靠挑一次答案定方向。"
            lines.append("三次没有给出一致且明确的判断。" + note)
        if q["retained"] is not None:
            result = (
                ("提醒检查风险" if q["retained"] else "未发出提醒")
                if risk
                else ("预计盈利" if q["retained"] else "预计不盈利")
            )
            lines.append("三次方向相同，" + result + "。重复一致也可能答错。")
    return lines


def _month(market, stage, facts, horizons, load, show):
    if stage == "blind":
        label = "、".join(PERIODS[h] for h in horizons)
        return base._question(facts)[:3] + [
            f"从下一交易日收盘算，{label}后扣费能赚钱吗？期间最担心什么？",
            "先写理由、反证和改变判断的条件。允许说看不清。",
        ]
    lines = base._facts(market, facts)
    if stage == "facts":
        return lines
    prior = load("forecast")
    lines.append(
        "走势按收盘是否高于200日均价分组。景气按上月发布版与同版三个月前相比有无回升分组。"
        "模型数字来自后来重做的匿名练习，不能当成真实胜率。"
    )
    for h in horizons:
        lines += _historical(h, prior["summary"][str(h)], facts["as_of"], show)
        lines += _review_model(h, prior["model"])
    if stage == "outcome":
        record = load("outcome")
        lines.append("揭晓当时之后的实际走势。")
        for h in horizons:
            x = record["outcomes"][str(h)]
            if not x:
                lines.append(f"研究截止时还没走完{PERIODS[h]}，不借用以后的行情。")
                continue
            if x["start"] <= facts["as_of"] or x["end"] <= x["start"]:
                raise ValueError("结果与判断日期不符")
            lines.append(
                f"{PERIODS[h]}，{x['start']} 至 {x['end']}。扣费{_signed(x['net'])}，"
                f"最低较起点{_signed(x['low'])}，从期间高点最多回落{abs(x['drawdown']):.2%}。"
            )
            if h == 3:
                lines.append(
                    "期间从起点跌到一成。" if x["fell_ten"] else "期间从起点没有跌到一成。"
                )
            task = {1: "gain1", 3: "loss3", 6: "gain6"}.get(h)
            model = prior["model"].get(task)
            if model and model["guesses"][0] is not None:
                event = x["fell_ten"] if h == 3 else x["net"] > 0
                result = "答对" if model["guesses"][0] == event else "答错"
                question = "是否跌到一成" if h == 3 else "是否盈利"
                lines.append(f"模型首答对“{question}”这道题{result}。")
        if market == "CN" and 1 in horizons:
            ac = record["activity"]
            lines.append("另查事后重建的交易活跃度。不能证明当时已收到整份历史。")
            if ac["focus"]:
                f = ac["focus"]
                lines.append(
                    f"按近20日平均成交额选出的{f['group']}只活跃股同期平均{_signed(f['focus'])}，"
                    f"可比较的全部{f['stocks']}只平均{_signed(f['pool'])}。"
                )
            if ac["amount"]:
                v = ac["amount"]
                lines.append(
                    f"沪深当日成交额前5%股票占成交额{v['value']:.2f}%，"
                    f"此前一年有效日中位数{v['median']:.2f}%。成交集中看不出买卖方向。"
                )
        if any(h >= 12 for h in horizons) and record["valuation"]:
            v = record["valuation"]
            lines.append(
                f"补看 {v['when']} 的股票盈利收益率与国债利率之差，"
                f"高于或等于当时近十年内{v['rank']:.1f}%的记录。缺逐期公布原件，仅供回顾。"
            )
    return lines


def _announcement(market, topic, stage, facts, load):
    fed = topic == "fed"
    if stage == "blind":
        if fed:
            direction = (
                "上调" if facts["MP2"] > 1e-9 else "下调" if facts["MP2"] < -1e-9 else "未变"
            )
            body = f"声明前后，市场对下次会议的利率预期{direction}。"
        else:
            direction = (
                "高于" if facts["surprise"] > 0 else "低于" if facts["surprise"] < 0 else "符合"
            )
            body = f"制造业调查结果{direction}日历记录的预测。缺少发布前原件。"
        return [body, "先说消息怎样影响股价。等首次反应后的下个收盘，随后21个交易日还有机会吗？"]
    if fed:
        lines = [
            f"美联储 {facts['release']} 声明。只看声明前10分钟至后20分钟。",
            f"期货反映的本次会议利率预期{_change(facts['MP1'])}。"
            f"市场对下次会议利率的预期{_change(facts['MP2'])}。"
            f"标普500在这段时间{facts['SP500']:+.2f}%。",
            "这里看利率期货反映的变化。无法据此计算股票已消化了几成消息。",
        ]
    else:
        lines = [
            f"{facts['release']} 公布 {facts['m']} 的制造业调查。"
            f"日历预测{facts['forecast']:.1f}，公布{facts['actual']:.1f}。",
            "日历是后来整理的，缺少公布前留存的预测。无法确认当时股价包含的预期。",
        ]
    if stage == "facts":
        return lines
    after = load("forecast")
    if after["reaction"] < facts["release"]:
        raise ValueError("消息日期不符")
    if fed and after["later"]["conference"]:
        late = after["later"]
        lines.append(
            f"把记者会也算进来，整段下次会议利率预期{_change(late['combinedMP2'])}，"
            f"标普500整段{late['overall']:+.2f}%。"
        )
        if late["overall"] * facts["SP500"] < 0:
            lines.append("整段股价方向与最初相反。")
        if late["combinedMP2"] * facts["MP2"] < 0:
            lines.append("下次利率预期变化的方向也要重新核对。")
    if not fed or market == "CN":
        lines.append(
            f"{base.MARKETS[market]} 从 {after['previous']} 至首次可见的 {after['reaction']} 收盘"
            f"{_signed(after['initial'])}。这段涨跌还可能包含其他消息。"
        )
    claim = "没有明确方向" if after["up"] is None else "预计盈利" if after["up"] else "预计不盈利"
    rule = "按声明时下次利率预期下降看涨、上升看跌" if fed else "按高于预测看涨、低于预测看跌"
    lines.append(f"原练习{rule}，对{base.MARKETS[market]}给出“{claim}”。已发生的涨跌不算可拿收益。")
    if stage == "outcome":
        x = load("outcome")
        if not after["reaction"] < x["start"] < x["end"]:
            raise ValueError("反应和成交先后有误")
        lines.append(
            f"再等一次当地收盘，从 {x['start']} 到 {x['end']} 的21个交易日，"
            f"跟踪基金含分红、买卖各扣千分之一后{_signed(x['net'])}，最低较起点{_signed(x['low'])}。"
        )
        if after["up"] is not None:
            lines.append("这次方向答对。" if after["up"] == x["profit"] else "这次方向答错。")
    return lines


def practice(
    root: Path,
    market: str,
    period: str,
    stage: str = "blind",
    *,
    horizons: tuple[int, ...] = (),
    topic: str = "month",
    show_matches: bool = False,
) -> str:
    if (
        market not in base.MARKETS
        or stage not in base.STAGES
        or topic not in {"month", "fed", "survey"}
    ):
        raise ValueError("请核对练习市场、问题和步骤")
    if topic == "month":
        if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", period):
            raise ValueError("请给出年份和月份")
        if not horizons or any(type(n) is not int or n not in PERIODS for n in horizons):
            raise ValueError("请选择一个月、三个月、半年、一年或三年")
        if show_matches and stage not in {"forecast", "outcome"}:
            raise ValueError("查相似历史需选对照或揭晓步骤")
        key = f"{market}-{period}"
    else:
        if horizons or show_matches or date.fromisoformat(period).isoformat() != period:
            raise ValueError("公告练习请只指定完整日期")
        key = f"{market}-{topic}-{period}"
    root = Path(root).resolve()
    manifest = _index(root, key)

    def load(kind):
        return base._part(root, kind, key, manifest[kind])

    facts = load("facts")
    if topic == "month":
        if not facts["monthly"]["as_of"].startswith(period + "-"):
            raise ValueError("月份不符")
        lines = _month(
            market, stage, facts["monthly"], tuple(dict.fromkeys(horizons)), load, show_matches
        )
    else:
        if facts["release"] != period:
            raise ValueError("公布日不符")
        lines = _announcement(market, topic, stage, facts, load)
    return "\n".join([*lines, "仅供历史练习，不据此调整仓位。"])
