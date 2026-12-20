"""What the market review can and cannot answer, verified against the dated research record."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

from .cycle_archive import read_archive
from .industry_observation import sector_sample

_NOTES = (
    (
        "market-disagreement-paths-2026-12-21",
        "e94bc4e20a3b0fd3bb6558b20a9a15a4aef997c5368f8ced6a63864f5177fc3f",
        "大盘分歧和月内风险",
        "看从次日收盘起是否曾跌5%。相同核查次数，趋势与波动再加三项分歧，"
        "沪深300找到8次变为6次，标普500仍为10次。分歧也可能伴随反弹。",
    ),
    (
        "cn-economy-industry-review-2026-12-20",
        "cca61b772868e7e023726b6115ad2d6e42324ea2260c566be3539f8bd53c73a4",
        "国内经济和行业的组合判断",
        "沪深300有判断的47个月猜对22次，与每月都看涨相同，只比趋势多对1次。"
        "行业和大盘方向相反的438次只跨23个月，行业多对20次，较早时反倒少对4次。"
        "四只宽基按多数意见都没多赚。沪深300等三项一致才动，优势只靠一次避跌。",
    ),
    (
        "us-economic-policy-review-2026-12-20",
        "ce055aed5fa60f820603aaba8c9ef354a97808b9f8a6083c2295af197742a3ab",
        "美国经济和联储政策",
        "同样加息0.25个百分点且景气相近的7段只跨两轮，6段在同一轮。"
        "5段利率更高，5段股指收涨，两件事同时出现只有3段，不能据此估计下次概率。",
    ),
    (
        "market-review-context-2026-12-20",
        "0cedb056b11b473e11372d5e9f27129efa5202a416fe1fa4fc8791182778a853",
        "相似历史",
        "逐周与只看走势和压力相比，加入景气后两地预报大跌的误差都变大。"
        "沪深300去掉重叠期则略有改善，结果不稳。相似次数不能当成下次概率。",
    ),
    (
        "market-cycle-borrowing-2026-12-20",
        "ee14e74b6e44ebb9a5509c01b0be82af3f62e8b78ae6e269409b39b94d60a96d",
        "经济景气与企业借款",
        "按月看，保持核查次数相同，加入景气后两地在高点前发现的大跌都从7轮降到6轮。"
        "已对照当时与后来重算的方向。发布后多久会改向，尚未完成两地核对。",
    ),
    (
        "ss-timing-audit-and-pit-nfci-2026-12-14",
        "aa5805cd929da6dc79e6219845f4fade9f0390df1b139d95242f49abe3012017",
        "芝加哥联储金融条件",
        "已用801期首次发布的周报核过预警和扣费后的防守效果，未达到目标。"
        "标普500试验中用后来重算的数据回看，年均相对收益比用原版高1.28个百分点。"
        "看见旧清单中的待研究标记时，以这次核实的报告为准。",
    ),
    (
        "cn-us-market-gaps-2026-12-20",
        "b954aa51ae5714d521a28d3a50a4b86a646cbdda5ed4d3c3ddc8b151012e2841",
        "盈利预测覆盖",
        "标普500第四季度整体盈利预测上升，11个行业只有4个上调。"
        "国内两份科创名单中，129家公司有预测，仅75家有同一团队两天的记录。"
        "这不能算成全指数上调家数。",
    ),
)
_ERRORS = (OSError, KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError)


def verified_notes(root: Path, today: date) -> tuple[list[str], list[str]]:
    """Avoid treating an old candidate queue as a log of which studies actually finished."""
    statements, gaps = [], []
    try:
        registry = json.loads((root / "docs/experiments/registry.json").read_bytes())["entries"]
    except _ERRORS:
        return [], ["研究总登记缺失，暂停引用旧结论。"]
    for slug, digest, topic, finding in _NOTES:
        path = f"docs/experiments/{slug}.md"
        when = slug[-10:]
        if when > today.isoformat():
            continue
        try:
            row = registry[path]
            if (
                row["execution_status"] != "completed"
                or row["report_sha256"] != digest
                or hashlib.sha256((root / path).read_bytes()).hexdigest() != digest
            ):
                raise ValueError("报告版本有变化")
        except _ERRORS:
            gaps.append(f"{topic}的报告与登记需要重新核对，暂不引用。")
            continue
        statements.append(f"{when}核对了{topic}。{finding}")
    return statements, gaps


def goals(directory: Path, today: date, *, root: Path | None = None) -> dict:
    notes, gaps = verified_notes(root or Path(__file__).resolve().parents[3], today)
    coverage = []
    try:
        a = read_archive(directory)
        if date.fromisoformat(a["date"]) > today:
            raise ValueError("尚未采集")
        cn, us = (a["markets"][k] for k in ("CHN", "USA"))
        coverage.append(
            f"经合组织资料核到{cn['latest']}发布版，中国有{len(cn['history'])}期，"
            f"美国有{len(us['history'])}期。历史缺月留空。"
        )
        if cn["latest"] != str(today)[:7]:
            gaps.append("未核到本月景气发布版，先补发布原表。")
    except _ERRORS:
        gaps.append("经合组织发布记录未核实。")
    try:
        if directory.parts[-2:] != ("macro_context", "research_cycles"):
            raise ValueError("无法定位同一份本机行业资料")
        sample = sector_sample(directory.parent.parent, today)
        company, us = sample["accounts"], sample["primary"]["smh"]
        coverage.append(
            f"中证半导体{sample['cn_date']}名单有{company['n']}家，"
            f"已核到截至{company['period']}的报告。美国上市半导体基金{us['date']}持有"
            f"{len(us['stocks'])}只股票。能比较周涨跌的家数另按三次收盘核实。"
        )
        if any((today - date.fromisoformat(d)).days > 31 for d in (us["date"], sample["cn_date"])):
            gaps.append("行业名单离核对日超过一个月，需更新后再核公司覆盖。")
    except _ERRORS:
        gaps.append("未核到行业原件，不能判断公司覆盖是否改善。")
    return {
        "status": "partial" if gaps else "available",
        "核对日": str(today),
        "目标": (
            "分别看沪深300和标普500的情绪、经济和行业经营情况。"
            "检验相同核查次数下，能否比原有走势和波动判断更早发现"
            "未来60个交易日内从高点跌至少10%的风险，少误报、少漏报。"
        ),
        "已核实的结论": notes,
        "已收资料": coverage,
        "接下来先补": [
            "上涨家数和大跌家数都保留当时名单、实际有报价的家数和收盘日。优先补齐行业周度缺价，未覆盖的股票不算持平。",
            "逐期核对经济原表、实际发布日期和联储决定，区分会前资料与会后公布。股指再过60个交易日、政策再过90天，均不提前填结果。",
            "逐家公司按同一报告期、同一研究团队比盈利预测，再与实际利润、经营现金流核对。缺覆盖时只列已经核实的范围。",
        ],
        "进度": "原有采集会核对国内新公告和财报，提问时按实际收到的资料重新判断。未设置买卖提醒。",
        "可追问": [
            "中美大盘复盘简版",
            "中国经济和央行政策",
            "A股行业全景",
            "组合判断准确率",
            "美国宏观综合解读",
            "美联储政策解读历史",
            "宏观复盘",
            "半导体复盘",
            "中美大盘复盘来源",
        ],
        **({"暂缺或过期": gaps} if gaps else {}),
    }
