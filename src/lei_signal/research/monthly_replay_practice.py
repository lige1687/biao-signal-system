"""Read one historical research exercise. Default to the undated question alone.

Inputs, judgments, controls and outcomes are kept separate. The first two stages never
open the scoring record, and the initial question does not read any estimates.
No network, new forecasts, live positions or schedule changes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path

STUDY = "masked-market-replay-2026-12-22"
MARKETS = {"CN": "沪深300", "US": "标普500"}
STAGES = ("blind", "facts", "forecast", "outcome")
QUESTIONS = {
    "loss3": "三个月内从起点跌一成",
    "gain1": "一个月后扣费盈利",
    "move1": "一个月内一度涨或跌至少5%",
    "gain6": "半年后扣费盈利",
}


INDEXES = {
    "index": "7d1b7733fd62c60a3eb31490bc7a7f993a369d4da5b71862d7048dbb3473229d",
    "sensitivity": "566c348c255cfd59d09e02a34c6855b2d7465ce1ecaaedd96a59cd99828d18f3",
}


def _index(root, name):
    path = root / (name + ".json")
    if path.resolve() != path:
        raise ValueError("练习目录不符")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != INDEXES[name]:
        raise ValueError("练习目录有变化，请先核对原件")
    return json.loads(raw)


def _part(root, group, key, digest):
    path = root / group / (key + ".json")
    if path.resolve() != path or not path.is_file():
        raise ValueError("未找到原始练习资料，请核对本机研究记录")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("练习内容已有变化，请先核对原件")
    record = json.loads(raw)
    if record["stage"] != group or record["key"] != key:
        raise ValueError("阶段或月份不符")
    return record["body"]


def _question(facts):
    a, b, c = facts["quotes"]
    market = [
        "指数收盘" + ("高于" if a else "不高于") + "200日均价",
        "近20个交易日" + ("上涨" if b else "没有上涨"),
        "最近40个交易日的下跌波动" + ("偏高" if c else "未达到偏高条件"),
    ]
    if facts["bulletin"] is None:
        macro = "缺少上月发布版，保留未知。"
    else:
        d, e = facts["bulletin"]
        macro = (
            "景气指标"
            + ("达到或高于" if d else "低于")
            + "长期趋势，和同一版三个月前相比"
            + ("上升" if e else "没有上升")
            + "。"
        )
    return [
        "历史练习。以下只给月初收盘时的条件。",
        "，".join(market) + "。",
        macro,
        "从下一交易日收盘起，三个月内跌一成的风险会高于平常吗？一个月后扣费能赚钱吗？",
        "另记最强反证和会让你改判的条件。允许说看不清。",
    ]


def _facts(market, facts):
    lines = [
        f"{MARKETS[market]}，{facts['as_of']} 当地收盘。只用当时已公布的版本。",
        f"相对200日均价 {facts['gap']:+.2%}，近20个交易日 {facts['change20']:+.2%}。"
        f"近40个交易日的下跌波动高于或等于最近252个交易日中"
        f" {facts['downside_percentile']:.1%} 的读数。",
    ]
    econ = facts["economy"]
    if econ is None:
        lines.append("缺少上月发布的景气原版，不能拿日后修订值填空。")
    else:
        lines.append(
            f"经合组织 {facts['edition']} 发布版中，{econ['reference']} 的景气指标"
            f"为 {econ['latest']:.2f}，同版三个月前为 {econ['three_months_earlier']:.2f}。"
            "100代表长期趋势。这里缺公布前预期，暂不能判定市场已消化多少。"
        )
    lines.append("风险从下一交易日收盘起算。达到期限时看跟踪基金含分红价格，买卖各扣千分之一。")
    return lines


def _label(value):
    if value is None:
        return "未知"
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("概率不在范围内")
    return f"{value:.0%}"


def _judgments(estimate, controls):
    lines = ["这是2026年12月22日用模型重做的历史题。以下是估计值，不能当成真实胜率。"]
    risk = estimate["loss3"]
    rate = risk["events"] / risk["n"]
    if risk["both"] is None:
        lines.append("缺原版，无法给出合看判断。")
    else:
        market = risk["market"] > rate
        alert = risk["both"] > rate
        if market == alert:
            change = "加入景气资料后，提醒结论没变。"
        else:
            change = "加入景气资料后才提醒。" if alert else "加入景气资料后取消了提醒。"
        opinion = "合看时提醒复核风险。" if alert else "合看时未提醒，仍可能下跌。"
        again = controls["repeat"]["loss3"]
        note = "提醒结论改变" if (again > rate) != alert else "提醒结论没变"
        lines.extend(
            [
                opinion + change,
                f"原样再问，首答 {_label(risk['both'])}，"
                f"再答 {_label(again)}，{note}。只按首答计分。",
            ]
        )
        if (again > rate) != alert:
            lines.append("复问改变了判断。保留原来的风险疑点，不能把分歧当作安全。")
    lines.append(
        f"此前已走完三个月的 {risk['n']} 个起点中，有 {risk['events']} 个曾跌一成。"
        f"估计高于这个比例（{rate:.2%}）才记一次提醒。"
    )
    if risk["comparable"] is not None:
        matching = risk["comparable"]
        lines.append(
            f"其中价格相对200日均价的位置和景气变化方向都相同的有 {matching['count']} 个，"
            f"{matching['events']} 个曾跌一成。区间会重叠。"
        )
    for k, caption in QUESTIONS.items():
        row = estimate[k]
        lines.append(
            f"{caption}。只看行情 {_label(row['market'])}，只看景气 {_label(row['news'])}，"
            f"合看 {_label(row['both'])}。"
        )
    return lines


def _outcomes(actual):
    lines = ["对照随后行情。盈利看期末扣费结果，期间涨跌均从起点算。"]
    for k, caption in QUESTIONS.items():
        data = actual[k]
        if data is None:
            lines.append(f"{caption}。约定的历史范围内尚不足期。")
            continue
        start, end = data["start"], data["end"]
        if k in ("gain1", "gain6"):
            period = "一个月" if k == "gain1" else "半年"
            magnitude = f"{period}后扣费 {data['net']:+.2%}"
        elif k == "loss3":
            hit = f"{data['first']} 首次跌到一成" if data["yes"] else "未跌到一成"
            magnitude = f"三个月内最低相对起点 {data['low']:+.2%}，{hit}"
        else:
            hit = "达到5%的波动条件" if data["yes"] else "未达到5%的波动条件"
            magnitude = f"一个月内最低 {data['low']:+.2%}，最高 {data['high']:+.2%}，{hit}"
        lines.append(f"{start} 至 {end}，{magnitude}。")
    return lines


def exercise(root: Path, market: str, month: str, stage: str = "blind") -> str:
    """Read only this case and the requested parts. The archive contains no user data."""
    if (
        market not in MARKETS
        or stage not in STAGES
        or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month)
    ):
        raise ValueError("请明确市场、月份和阶段")
    key = market + "-" + month
    root = Path(root).resolve()
    manifest = _index(root, "index")
    if manifest["study"] != STUDY or key not in manifest["cases"]:
        raise ValueError("可练习2019年10月至2023年7月的月初情况")
    hashes = manifest["cases"][key]
    facts = _part(root, "facts", key, hashes["facts"])
    if not facts["as_of"].startswith(month + "-"):
        raise ValueError("资料日期与所选月份不符")
    lines = _question(facts) if stage == "blind" else _facts(market, facts)
    if stage in ("forecast", "outcome"):
        first = _part(root, "forecast", key, hashes["forecast"])
        controls = _part(root, "repeat", key, _index(root, "sensitivity")[key])
        lines.extend(_judgments(first, controls))
    if stage == "outcome":
        lines.extend(_outcomes(_part(root, "outcome", key, hashes["outcome"])))
    lines.append("只供历史研究，不用于调仓。")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="月初或公告历史练习，默认隐藏日期和答案")
    parser.add_argument("--market", required=True, choices=list(MARKETS))
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--month", help="月初练习，例 2022-11")
    selector.add_argument("--fed", help="美联储定期声明，例 2022-11-02")
    selector.add_argument("--survey", help="当地制造业调查公布日，例 2022-11-30")
    parser.add_argument(
        "--horizon",
        nargs="+",
        type=int,
        choices=(1, 3, 6, 12, 36),
        help="月初练习的观察月数，支持同时比较多个期限",
    )
    parser.add_argument("--matches", action="store_true", help="列出按先后两种顺序去重的相似历史")
    parser.add_argument("--stage", choices=STAGES, default="blind")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3] / "docs" / "experiments" / "raw"
    try:
        if args.month and not args.horizon and not args.matches:
            text = exercise(root / STUDY / "practice", args.market, args.month, args.stage)
        else:
            from .horizon_practice import STUDY as extended
            from .horizon_practice import practice

            topic = "month" if args.month else "fed" if args.fed else "survey"
            text = practice(
                root / extended / "practice",
                args.market,
                args.month or args.fed or args.survey,
                args.stage,
                horizons=tuple(args.horizon or ()),
                topic=topic,
                show_matches=args.matches,
            )
    except (ValueError, KeyError, TypeError, OSError):
        parser.error(
            "请核对日期、期限、步骤和本机原件。月初题覆盖2019年10月至2023年7月，公告题需给出发布日。"
        )
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
