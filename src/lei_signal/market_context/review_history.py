"""Descriptive local-market comparisons for an explicitly requested review.

Conditions are selected without consulting future outcomes. State matching never pools the
two exchanges, changes the user's portfolio, or consumes the sealed equity evaluation set.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

HORIZON = 60
HOLD = pd.Timestamp("2024-01-01")


@dataclass(frozen=True)
class Comparison:
    name: str
    baseline: str
    extra: str
    fields: tuple[float, ...]
    note: str


def read_history(path: Path, field: str, index: str = "date", *, start: str = "1990") -> pd.Series:
    """Apply the date predicate at the parquet scanner, before calculating outcomes."""
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(path)
    names = pf.schema.names
    if index not in names or field not in names:
        raise ValueError("价量表日期或读数缺失")
    series = pd.read_parquet(path, columns=[field], filters=[(index, "<", HOLD)])[field]
    series = series.loc[start:].dropna().astype(float)
    check_prices(series)
    if series.index.max() >= HOLD:
        raise ValueError("历史起止日期需要重新核实")
    return series


def check_prices(series: pd.Series) -> None:
    if (
        not isinstance(series.index, pd.DatetimeIndex)
        or series.empty
        or series.index.hasnans
        or not series.index.is_unique
        or not series.index.is_monotonic_increasing
        or not series.index.equals(series.index.normalize())
        or series.index.tz is not None
        or not np.isfinite(series).all()
        or series.le(0).any()
    ):
        raise ValueError("收盘序列缺失、倒序、重复或数值无效")


def pressure_features(equity: pd.Series, risk: pd.Series, cn: bool) -> pd.DataFrame:
    """Market position, recent direction and stress compared with its own prior year."""
    z = risk.reindex(equity.index)
    if cn:
        z = z.rolling(20).mean()
    previous = z.shift(1).rolling(252).median()
    return pd.DataFrame(
        {
            "trend": equity / equity.rolling(200).mean() - 1,
            "recent": equity.pct_change(20, fill_method=None),
            "stress": z - previous,
            "level": z,
            "reference": previous,
        }
    )


def industry_features(sector: pd.Series, equity: pd.Series) -> pd.DataFrame:
    x = sector.reindex(equity.index)
    # Both numerator and benchmark follow the same trading sessions.
    diff = x.pct_change(20, fill_method=None) - equity.pct_change(20, fill_method=None)
    return pd.DataFrame({"trend": x / x.rolling(120).mean() - 1, "relative": diff})


def weekly(frame: pd.DataFrame) -> pd.DataFrame:
    """Keep the calendar's final session even if its observation is missing."""
    return frame.loc[~frame.index.to_period("W-FRI").duplicated(keep="last")]


def monthly(conditions: pd.DataFrame, sessions: pd.DatetimeIndex, lag: int) -> pd.DataFrame:
    """Use the first exchange close in the specified later month. Do not roll missing editions."""
    if (
        not isinstance(conditions.index, pd.PeriodIndex)
        or not conditions.index.is_unique
        or lag < 1
    ):
        raise ValueError("需要不重复的月份和正的滞后期")
    dates = sessions[~sessions.to_period("M").duplicated()]
    result = conditions.reindex(dates.to_period("M") - lag)
    result.index = dates
    return result


def macro_states(archive: dict, sessions: pd.DatetimeIndex) -> pd.DataFrame:
    seen = set()
    obs = {}
    for edition, (month, level, prior) in sorted(archive["history"].items()):
        if month in seen:
            continue
        seen.add(month)
        if month >= edition or not np.isfinite([level, prior]).all():
            raise ValueError("领先指标月份或读数不符")
        obs[pd.Period(edition, freq="M")] = (level - 100, round(level - prior, 8))
    f = pd.DataFrame.from_dict(obs, orient="index", columns=["side", "direction"])
    return monthly(f, sessions, 1)


def annual_move(values: pd.Series) -> pd.DataFrame:
    if values.empty or not isinstance(values.index, pd.PeriodIndex) or not values.index.is_unique:
        raise ValueError("行业月份需要逐月核对")
    a = values.sort_index()
    return pd.DataFrame({"change": a - a.reindex(a.index - 12).to_numpy()})


def _independent(eligible: list[dict], reverse: bool = False) -> list[dict]:
    result = []
    for row in reversed(eligible) if reverse else eligible:
        if result and not (
            row["end"] < result[-1]["start"] if reverse else row["start"] > result[-1]["end"]
        ):
            continue
        result.append(row)
    return result[::-1] if reverse else result


def _stats(items: list[dict]) -> dict:
    n = len(items)
    if not n:
        return {"n": 0, "quality": "没有满足条件的完整区间"}
    returns = np.asarray([r["return"] for r in items])
    return {
        "n": n,
        "up": int((returns > 0).sum()),
        "down10": sum(r["drop10"] for r in items),
        "up_pct": round(float(100 * (returns > 0).mean()), 1) if n >= 5 else None,
        "median": round(float(np.median(returns)), 2),
        "average": round(float(returns.mean()), 2),
        "dispersion": round(float(returns.std(ddof=1)), 2) if n > 1 else None,
        "worst": min(items, key=lambda r: r["drawdown"]),
        "best": max(items, key=lambda r: r["return"]),
        "lowest_end": min(items, key=lambda r: r["return"]),
        "first": items[0]["date"],
        "last": items[-1]["date"],
        "quality": "不足五段，只列所见，不估计概率" if n < 5 else "旧样本描述，不能外推下次概率",
    }


def _periods(dates: pd.DatetimeIndex) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex, dict]:
    """Use the project's split, or its original purged-fold implementation on older installs."""
    from lei_signal.strategy_lab import validation

    if dates.empty or dates[-1] >= HOLD or pd.Timestamp(validation.HOLDOUT_START) != HOLD:
        raise ValueError("封存起点不符，历史暂不可用")
    gap, length = HORIZON + 20, 2 * 252
    n = len(dates) - 2 * gap - length
    if n <= HORIZON:
        raise ValueError("没有足够历史同时留出两年核对和两个间隔")
    dev, review = dates[:n], dates[n + gap : -gap]
    if hasattr(validation, "build_four_way_split"):
        split = validation.build_four_way_split(
            dates, val_years=2, purge_days=HORIZON, embargo_days=20, unlock_holdout=False
        )
        if (
            not split.holdout_dates.empty
            or split.holdout_unlocked
            or not split.dev_dates.equals(dev)
            or not split.val_dates.equals(review)
        ):
            raise ValueError("复核区间与项目规定不一致")
        return dev, review, split.summary
    # The previous release exposes only the walk-forward API. Exclude the final
    # gap before calling it, and require the exact same start/end dates and sizes.
    folds = validation.build_purged_walk_forward_folds(
        dates[:-gap], train_min_days=n, test_days=length, purge_days=gap
    )
    if len(folds) != 1:
        raise ValueError("时间分隔未通过核对")
    f = folds[0]
    dev_range = [str(dev[0].date()), str(dev[-1].date())]
    val_range = [str(review[0].date()), str(review[-1].date())]
    if (
        [f.train_start, f.train_end] != dev_range
        or [f.test_start, f.test_end] != val_range
        or f.n_train_days != n
        or f.n_test_days != length
    ):
        raise ValueError("复核期或间隔日期不符")
    return (
        dev,
        review,
        {
            "dev_range": dev_range,
            "val_range": val_range,
            "holdout_range": [],
            "dev_days": n,
            "val_days": length,
            "holdout_days": 0,
            "holdout_sealed": True,
            "seam_gap_days": gap,
        },
    )


def compare(equity: pd.Series, target: pd.Series, history: pd.DataFrame, spec: Comparison) -> dict:
    """Last field defines the incremental condition. Select by sign, never by future result."""
    check_prices(equity)
    if (
        equity.index[-1] >= HOLD
        or not history.index.is_unique
        or not history.index.is_monotonic_increasing
        or not history.index.isin(equity.index).all()
        or len(spec.fields) != history.shape[1]
        or not len(spec.fields)
        or not np.isfinite(spec.fields).all()
    ):
        raise ValueError("目标日期或组成条件不完整")
    check_prices(target)
    if target.index[-1] >= HOLD:
        raise ValueError("未获准评价最近的股票结果")
    dev, review, split_summary = _periods(equity.index)
    split_ids = pd.Series("", index=equity.index)
    split_ids.loc[dev] = "earlier"
    split_ids.loc[review] = "validation"
    price = target.reindex(equity.index).to_numpy(float)
    dates = equity.index.strftime("%Y-%m-%d").to_numpy()
    sides = np.sign(np.asarray(spec.fields))
    obs = history.replace([np.inf, -np.inf], np.nan).dropna()
    positions = equity.index.get_indexer(obs.index)
    groups = {"full": [], "baseline": [], "match": [], "other": []}
    missing = 0
    for i, condition in zip(positions, obs.to_numpy(float), strict=True):
        first, last = i + 1, i + HORIZON + 1
        if last >= len(equity) or not split_ids.iat[i] or split_ids.iat[i] != split_ids.iat[last]:
            continue
        window = price[first : last + 1]
        if (
            not np.isfinite(price[i : last + 1]).all()
            or np.abs(window[1:] / window[:-1] - 1).max() > 0.25
        ):
            missing += 1
            continue
        hit = np.sign(condition) == sides
        dd = (window / np.maximum.accumulate(window) - 1).min()
        tr = window[-1] / window[0] - 1
        item = {
            "date": dates[i],
            "start": dates[first],
            "end": dates[last],
            "period": split_ids.iat[i],
            "return": round(float(tr * 100), 6),
            "drawdown": round(float(dd * 100), 6),
            "drop10": int(dd <= -0.10),
            "conditions": [round(float(x), 8) for x in condition],
        }
        groups["full"].append(item)
        if hit[:-1].all():
            groups["baseline"].append(item)
            groups["match" if hit[-1] else "other"].append(item)
    independent = {k: _independent(v) for k, v in groups.items()}
    stats = {k: _stats(v) for k, v in independent.items()}
    reverse = _stats(_independent(groups["match"], reverse=True))
    val = _stats([r for r in independent["match"] if r["period"] == "validation"])
    different = (
        bool(np.sign(stats["match"]["median"]) != np.sign(reverse["median"]))
        if reverse["n"]
        else None
    )
    return {
        "target": spec.name,
        "baseline_filter": spec.baseline,
        "extra_filter": spec.extra,
        "qualifiers": spec.note,
        "today": list(map(float, spec.fields)),
        "units": "百分比",
        "horizon": HORIZON,
        "coverage": {k: len(v) for k, v in groups.items()},
        "discarded_windows": missing,
        "split": split_summary,
        **stats,
        "validation": val,
        "reverse": reverse,
        "changes_sign": different,
        "examples": independent["match"],
        "benchmark_examples": independent["baseline"],
    }
