"""Read the locally verified US institutional-sector series.

An explicit successor beside the baseline as ``manager-sector-history.YYYYQn.v1.json``
takes precedence over local raw files in the manager_sector cache.
Use the baseline's schema with exactly one quarter and record the original
artifact, section, digest and snapshot date. The roster digest is SHA-256 of the
sorted, unpadded decimal US SEC manager identifiers separated by newlines (no
trailing newline). It attests the roster of institutions with classified stock
holdings. The reader validates that declaration against the baseline. Preparing
and checking the upstream data remains a separate step.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

_BASELINE = Path(__file__).resolve().parents[3] / "configs/manager-sector-history.v1.json"
_METHOD = "ziplime_13f_classified_single_stock_market_value_v1"
_SAMPLE = {
    "n_managers": 26,
    "roster_sha256": "c6e35f02b6ed2a20fab174e9bfd1761c922f20102be1ef215b016b5dde0f02d1",
}
_SECTORS = {
    "Technology": "科技",
    "Industrials": "工业",
    "Financials": "金融",
    "Health Care": "医疗健康",
    "Consumer Cyclical": "可选消费",
    "Consumer Defensive": "必选消费",
    "Energy": "能源",
    "Telecom & Media": "通信传媒",
    "Other": "材料、公用事业和房地产",
}
_QUARTER_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))
_QUARTER_CN = ("一", "二", "三", "四")
_SCOPE_CN = (
    "只按这组美国机构已收录且已归类的个股市值计算，剔除了交易型基金和信托份额。"
    "归类比例只说明收录的个股有多少能确定行业。"
)
_LIMITS_CN = (
    "这组资料缺少美国全市场、中国机构以及半导体行业单独的同口径持仓。",
    "现金、做空和其他未纳入的资产，缺少同一份组合里的对应数据。",
    "股票价格变化和机构买卖都能改变占比，只看比例分不出各自影响。",
    "更早的部分季度换过机构名单。这里的变化只在相邻且名单相同的季度之间计算。",
    "仅在本机有同口径原始资料或季度汇总时更新。没有收录的持仓不能当成零。",
)


def _quarter(end: date) -> str:
    return f"{end.year:04d}Q{(end.month - 1) // 3 + 1}"


def _quarter_cn(end: date) -> str:
    return f"{end.year}年第{_QUARTER_CN[(end.month - 1) // 3]}季度"


def _next_end(end: date) -> date:
    month, day = _QUARTER_ENDS[(end.month // 3) % 4]
    return date(end.year + (month == 3), month, day)


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("重复字段")
    return result


def _day(raw: str) -> date:
    parsed = date.fromisoformat(raw)
    if parsed.isoformat() != raw:
        raise ValueError("日期格式无效")
    return parsed


def _percent(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100


def _read(path: Path, expected: tuple[date, ...], *, today: date) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32_768:
        raise ValueError("文件无效")
    doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    return _validate(doc, expected, today=today)


def _validate(doc: dict, expected: tuple[date, ...], *, today: date) -> dict:
    if not isinstance(doc, dict) or type(doc.get("schema_version")) is not int:
        raise ValueError("格式无效")
    sample = doc.get("sample")
    if (
        doc["schema_version"] != 1
        or doc.get("method") != _METHOD
        or sample != _SAMPLE
        or type(sample["n_managers"]) is not int
    ):
        raise ValueError("样本或计算方式不一致")
    source = doc["source"]
    if (
        not isinstance(source, dict)
        or set(source) != {"artifact", "section", "sha256", "as_of"}
        or any(not isinstance(value, str) for value in source.values())
        or not 1 <= len(source["artifact"].strip()) <= 500
        or not 1 <= len(source["section"].strip()) <= 100
        or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"])
    ):
        raise ValueError("原资料出处无效")
    observed = _day(source["as_of"])
    if not expected[-1] < observed <= today:
        raise ValueError("资料日期不在可用范围")
    rows = doc["quarters"]
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError("季度数无效")
    for row, end in zip(rows, expected, strict=True):
        if _day(row["period_end"]) != end or not _percent(row["coverage_pct"]):
            raise ValueError("季度或覆盖比例无效")
        if not row["coverage_pct"]:
            raise ValueError("没有可归类的股票")
        count = row.get("incomplete_manager_count")
        if count is not None and (
            type(count) is not int or not 0 <= count <= _SAMPLE["n_managers"]
        ):
            raise ValueError("收录不足的机构数量无效")
        for key in ("weights", "weights_without_berkshire"):
            weights = row[key]
            if (
                not isinstance(weights, dict)
                or weights.keys() != _SECTORS.keys()
                or not all(_percent(value) for value in weights.values())
                # The source rounds each of the nine parts to two decimal places.
                or abs(sum(weights.values()) - 100) > 0.05
            ):
                raise ValueError("行业比例无效")
    return doc


def _move(change: float) -> str:
    if change == 0:
        return "基本持平"
    direction = "上升" if change > 0 else "下降"
    return f"{direction}{abs(change):.2f}个百分点"


def _raw_successor(end: date, today: date, cache_dir: Path | None, baseline: dict) -> dict | None:
    if cache_dir is None:
        from lei_signal.api.config import cache_root

        cache_dir = Path(cache_root()) / "manager_sector"
    snapshot = cache_dir / _quarter(end)
    if not snapshot.exists():
        return None
    from .manager_sector_import import build_quarter

    if snapshot.is_symlink():
        raise ValueError("原始资料目录待核对")
    receipt = _read(snapshot / "receipt.json", (end,), today=today)
    update = build_quarter(snapshot, end, _day(receipt["source"]["as_of"]))
    if update != receipt or not _comparable_sample(update["quarters"][0], baseline):
        raise ValueError("机构申报与本机保存的汇总或样本范围不一致")
    return receipt


def _comparable_sample(row: dict, baseline: dict) -> bool:
    """Automatic continuation requires at least the poorer coverage of the two checked quarters."""
    prior = baseline["quarters"]
    count = row.get("incomplete_manager_count")
    weight = row.get("minimum_recorded_pct")
    return (
        type(count) is int
        and _percent(weight)
        and count <= max(x["incomplete_manager_count"] for x in prior)
        and weight >= min(x["minimum_recorded_pct"] for x in prior)
        and row["coverage_pct"] >= min(x["coverage_pct"] for x in prior)
    )


def manager_sector_context(*, today: date | None = None, cache_dir: Path | None = None) -> dict:
    """Return a comparable observation or indicate the local evidence gap."""
    checked_today = today or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    previous_end, end = date(2026, 6, 30), date(2026, 9, 30)
    try:
        doc = _read(_BASELINE, (previous_end, end), today=today)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {
            "status": "unavailable",
            "summary_cn": "本机暂时没有可核对的美国机构同口径行业季报资料。",
            "as_of": None,
            "quarter": None,
            "comparison_quarter": None,
            "source_as_of": None,
            "limitations_cn": list(_LIMITS_CN),
            "sectors": [],
        }

    previous, current = doc["quarters"]
    audit = doc.get("position_count_source")
    if (
        not isinstance(audit, dict)
        or not isinstance(audit.get("checked_on"), str)
        or checked_today.isoformat() < audit["checked_on"]
    ):
        for row in (previous, current):
            row.pop("incomplete_manager_count", None)
    source = doc["source"]
    comparison_source = source
    next_end = _next_end(end)
    next_invalid = False
    while next_end < today:
        followup = _BASELINE.with_name(f"manager-sector-history.{_quarter(next_end)}.v1.json")
        try:
            try:
                followup.lstat()
            except FileNotFoundError:
                if today < next_end + timedelta(days=48):
                    break
                update = _raw_successor(next_end, today, cache_dir, doc)
                if update is None:
                    break
            else:
                update = _read(followup, (next_end,), today=today)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            RecursionError,
            ImportError,
            OverflowError,
        ):
            next_invalid = True
            break
        previous_end, end = end, next_end
        previous, current = current, update["quarters"][0]
        comparison_source, source = source, update["source"]
        next_end = _next_end(end)

    # This is a local review checkpoint, allowing a few days beyond the ordinary
    # quarter-end filing interval for weekends and holidays. It proves no filing.
    review_on = next_end + timedelta(days=48)
    pending = next_invalid or today >= review_on
    sectors = []
    for key, label in _SECTORS.items():
        now, prior = current["weights"][key], previous["weights"][key]
        without_now = current["weights_without_berkshire"][key]
        without_prior = previous["weights_without_berkshire"][key]
        sectors.append(
            {
                "key": key,
                "label_cn": label,
                "weight_pct": now,
                "previous_weight_pct": prior,
                "change_pp": round(now - prior, 2),
                "without_berkshire_pct": without_now,
                "previous_without_berkshire_pct": without_prior,
                "without_berkshire_change_pp": round(without_now - without_prior, 2),
            }
        )
    tech = sectors[0]
    summary = (
        f"从本机收录的{_SAMPLE['n_managers']}家美国机构季报看，{_quarter_cn(end)}科技占已归类个股市值的"
        f"{tech['weight_pct']:.2f}%，较{_quarter_cn(previous_end)}{_move(tech['change_pp'])}。"
        f"去掉伯克希尔后，科技占{tech['without_berkshire_pct']:.2f}%，"
        f"较上季{_move(tech['without_berkshire_change_pp'])}。"
    )
    if pending:
        summary = f"{_quarter_cn(next_end)}的本机同口径资料待核。{summary}"
    count = current.get("incomplete_manager_count")
    if count:
        summary += f"本季有{count}家机构收录的持仓条数少于资料所列总数。"
    summary += "市值占比上升也可能来自股价上涨，不能据此认定机构加仓。"
    return {
        "status": "pending" if pending else "ok",
        "summary_cn": summary,
        "as_of": end.isoformat(),
        "source_as_of": source["as_of"],
        "quarter": _quarter(end),
        "comparison_quarter": _quarter(previous_end),
        "comparison_as_of": previous_end.isoformat(),
        "sample_size": _SAMPLE["n_managers"],
        "scope_cn": _SCOPE_CN,
        "coverage_pct": current["coverage_pct"],
        "incomplete_manager_count": count,
        "previous_incomplete_manager_count": previous.get("incomplete_manager_count"),
        "limitations_cn": list(_LIMITS_CN),
        "pending_quarter": _quarter(next_end) if pending else None,
        "next_review_on": review_on.isoformat(),
        "sectors": sectors,
        "source_cn": "由研究资料整理的美国证监会机构季度持仓申报，沿用原资料的行业分类。",
        "source": source,
        "comparison_source": comparison_source,
    }
