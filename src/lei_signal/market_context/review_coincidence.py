"""Joint states use the previous edition month, never the last available future revision."""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import review_history as hist
from .review_inputs import BROAD, _pressure_input


def simultaneous(
    cache, key: str, px: pd.Series, index: dict, pressure: dict, archive: dict
) -> dict:
    risk = _pressure_input(cache, key).loc[: px.index[-1]]
    weeks = hist.weekly(
        hist.pressure_features(px, risk, key == "cn")[["trend", "recent", "stress"]]
    )
    data = archive["history"]
    last = data[archive["latest"]]
    target = np.sign((last[1] - 100, round(last[1] - last[2], 8)))
    seen = {}
    for edition, (month, level, prior) in data.items():
        if month >= edition or not np.isfinite([level, prior]).all():
            raise ValueError("景气版本待核实")
        # A single Boolean category retains both economic conditions. No continuous score.
        same = np.array_equal(np.sign((level - 100, round(level - prior, 8))), target)
        seen[pd.Period(edition, freq="M")] = int(same)
    historical = pd.Series(seen, dtype=float)
    weeks["cycle"] = historical.reindex(weeks.index.to_period("M") - 1).to_numpy()
    result = hist.compare(
        px,
        px,
        weeks,
        hist.Comparison(
            BROAD[key],
            "股价趋势、20日涨跌和市场压力都同类，且有上月发布版本",
            "上月发布的经济景气位置和三个月方向也同类",
            (index["dev"], index["return20"], pressure["stress"], 1.0),
            "只要求方向和分组相同，距离均线、压力大小、估值、盈利和政策可能很不同。"
            "当前取已收到的月报，历史统一推迟到发布月结束后。缺月不延用旧版。",
        ),
    )
    for row in result["examples"]:
        month = str(pd.Period(row["date"], freq="M") - 1)
        period, v, p = data[month]
        row["published"] = {
            "edition": month,
            "month": period,
            "level": v,
            "change": round(v - p, 8),
        }
    return result


def fixed_dates(comparison: dict) -> dict:
    """First freeze the benchmark schedule, then separate the additional condition."""
    expected = np.sign(comparison["today"][-1])
    rows = comparison["benchmark_examples"]
    overlap = {r["date"] for r in rows}.intersection(r["date"] for r in comparison["examples"])
    yes, no = [], []
    for row in rows:
        (yes if np.sign(row["conditions"][-1]) == expected else no).append(row)
    return {
        "shared_count": len(overlap),
        "shared_dates": sorted(overlap),
        "matched": hist._stats(yes),
        "unmatched": hist._stats(no),
        "matched_dates": [r["date"] for r in yes],
        "sign_differs": (
            np.sign(comparison["match"]["median"]) != np.sign(hist._stats(yes)["median"])
        ).item()
        if yes
        else None,
    }
