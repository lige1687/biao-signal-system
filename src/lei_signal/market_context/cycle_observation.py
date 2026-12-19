"""Read a requested economic-cycle edition. No published research, alert or portfolio action."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from .cycle_archive import AREAS, ROOT, read_archive
from .review_queries import cycle_query

_DATA = "https://data-explorer.oecd.org/s/da"
_METHOD = "https://www.oecd.org/en/data/datasets/oecd-composite-leading-indicators-clis.html"
_SCOPE = "只供研究。景气反映经济相对长期趋势的位置，不能据此买卖。美国指标已含股价和利率信息。"


def _rate_view(code: str, row: dict, today: date) -> dict:
    note = (
        "中国为中债三年期高等级中期票据和同期限国债。"
        if code == "CHN"
        else "美国为穆迪中等评级长期企业债和十年期国债，期限不同，差额也受期限影响。"
    )
    out = {
        "口径": note + "债券报价不代表所有企业的实际贷款成本。",
        "同期报价日": [row["prev_quote"], row["quote"]],
        "国债收益率（%）": [row["prev_gov"], row["gov"]],
        "企业债收益率（%）": [row["prev_corp"], row["corp"]],
        "国债变化（百分点）": row["dg"],
        "企业债变化（百分点）": row["dc"],
        "企业债减国债的差额变化（百分点）": row["ds"],
    }
    if row["dg"] < 0 < row["dc"]:
        out["拆开看"] = "国债利率下降，企业债收益率上升。" + (
            "差额扩大主要来自国债利率下降。" if -row["dg"] > row["dc"] else ""
        )
    if (today - date.fromisoformat(row["quote"])).days > 7:
        out["时效"] = "报价距今超过一周，只作历史对照。"
    if code == "USA":
        out["来源"] = "https://fred.stlouisfed.org/series/DBAA"
    return out


def _published(row: list) -> dict:
    from lei_signal.strategy_lab.economic_cycle import describe

    month, level, earlier = row
    change = round(level - earlier, 8)
    return {
        "观察月": month,
        "当时读数": level,
        "同一版三个月前": earlier,
        "三个月变化（点）": change,
        "景气方向": describe(level, change),
    }


def _comparison(area: dict, row: list) -> dict:
    month, level, earlier = row
    period = pd.Period(month, freq="M")
    current = area["current"]
    if month not in current or str(period - 3) not in current:
        return {"说明": "现行表没有完整的同月对照，留空。"}
    now = current[month]
    delta = round(now - current[str(period - 3)], 8)
    return {
        "版本": area["latest"],
        "同一观察月读数": now,
        "三个月变化（点）": delta,
        "方向相反": bool((level - earlier) * delta < 0),
        "说明": "事后资料，可能含编制方法变化，不能放回当时使用。",
    }


def _present(area: dict, code: str, row: list, today: date) -> dict:
    from lei_signal.strategy_lab.economic_cycle import describe

    latest = _comparison(area, row)
    c = area["confidence"]
    result = {
        "观察月": row[0],
        "综合领先指标": latest["同一观察月读数"],
        "三个月变化（点）": latest["三个月变化（点）"],
        "景气方向": describe(latest["同一观察月读数"], latest["三个月变化（点）"]),
        "同月信心指数": {
            "月份": c["month"],
            "企业": c["company"],
            "消费者": c["consumer"],
            "企业最新月份和数值": c["company_latest"],
            "消费者最新月份和数值": c["consumer_latest"],
            "含义": "各自与长期水平100比，不能当作看好的人数占比。",
        },
        "最近三个月企业融资": _rate_view(code, area["rates"], today),
    }
    # Do not compare across a skipped release or two releases referring to the same month.
    old = area["history"].get(str(pd.Period(area["latest"], freq="M") - 1))
    if old and old[0] == str(pd.Period(row[0], freq="M") - 1) and old[0] in area["current"]:
        updated = area["current"][old[0]]
        result["区分新数据和旧数修订"] = {
            "上月": old[0],
            "上次读数（发布表保留两位小数）": old[1],
            "本次重算上月": updated,
            "本版相邻两月变化（点）": round(area["current"][row[0]] - updated, 8),
            "上月修订约（点）": round(updated - old[1], 2),
        }
    return result


def read_cycle(
    query: str, *, surface: str = "research", directory: Path = ROOT, today: date | None = None
) -> dict:
    if surface != "research":
        raise ValueError("此资料只供明确发起的研究查询。")
    key = cycle_query(query)
    if not key:
        raise ValueError("请查中美经济周期，或指定发布月份，如经济周期修订 2008-08。")
    result = {"view": "macro-sentiment-context", "用途": _SCOPE, "research_use_only": True}
    today = today or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    if key == "大盘研究目标":
        from .review_goals import goals

        return {**result, **goals(directory, today)}
    try:
        record = read_archive(directory)
        if date.fromisoformat(record["date"]) > today:
            raise ValueError("资料采集日在未来")
        markets = record["markets"]
        latest = markets["CHN"]["latest"]
        parts = key.split()
        historical = len(parts) > 1
        requested = parts[-1] if historical else latest
        result.update({"发布版本月": requested, "来源": _DATA, "方法和日历": _METHOD})
        if historical:
            result["范围"] = "只读指定发布月的资料。仅能确认版本月，未确认当天几点可见。"
        else:
            result["本地核对日"] = record["date"]
            result["时效"] = (
                "这是已核对的本地快照，不保证实时更新。"
                if latest == today.strftime("%Y-%m")
                else "本地快照早于本月，只能回看。新一期尚未核实。"
            )
        present = 0
        for code, label in AREAS.items():
            area = markets[code]
            row = area["history"].get(requested)
            if row is None:
                result[label] = {"说明": "该发布月没有记录，不用其他月份代替。"}
                continue
            present += 1
            result[label] = _published(row) if historical else _present(area, code, row, today)
            if "修订" in key:
                result[label]["事后核对"] = _comparison(area, row)
        result["status"] = "available" if present == 2 else "partial" if present else "unavailable"
        if not historical:
            gaps = []
            if latest != today.strftime("%Y-%m"):
                gaps.append("本月的经济景气发布版尚未核到。所列读数只作回看。")
            for label in AREAS.values():
                if result[label].get("最近三个月企业融资", {}).get("时效"):
                    gaps.append(f"{label}企业债与国债的共同报价超过一周，只列原来的日期。")
            if gaps:
                result.update(status="partial", 暂缺或过期=gaps)
        return result
    except (OSError, TypeError, ValueError, KeyError, IndexError, AttributeError, ImportError):
        return {
            "view": "macro-sentiment-context",
            "status": "unavailable",
            "用途": _SCOPE,
            "research_use_only": True,
            "说明": "本地经济资料缺失或未通过核对，暂不给读数。",
        }


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="查中美经济周期的本地研究资料")
    parser.add_argument("query", nargs="+")
    print(json.dumps(read_cycle(" ".join(parser.parse_args().query)), ensure_ascii=False, indent=2))
