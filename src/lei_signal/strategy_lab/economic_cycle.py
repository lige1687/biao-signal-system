"""Research-only, vintage-aware monthly economic observations. Never infer publication days."""

from __future__ import annotations

import numpy as np
import pandas as pd


def _check(frame: pd.DataFrame, keys: list[str], values: list[str]) -> None:
    if frame.empty or frame[keys].isna().any().any() or frame.duplicated(keys).any():
        raise ValueError("缺少记录或同一时点有多条记录")
    if not np.isfinite(frame[values].to_numpy(dtype=float)).all():
        raise ValueError("缺少可核对的读数")


def latest_per_edition(frame: pd.DataFrame) -> pd.DataFrame:
    """For one country, read the last month and its three-month change within each edition."""
    if (
        frame.REF_AREA.nunique(dropna=False) != 1
        or not (
            frame.FREQ.eq("M")
            & frame.MEASURE.eq("LI_AA")
            & frame.UNIT_MEASURE.eq("IX")
            & frame.ACTIVITY.eq("_T")
            & frame.UNIT_MULT.eq(0)
            & frame.OBS_STATUS.eq("A")
        ).all()
    ):
        raise ValueError("需要同一市场的月度领先指标原始版本")
    _check(frame, ["EDITION", "TIME_PERIOD"], ["OBS_VALUE"])
    observations = pd.DataFrame(
        {
            "edition": pd.to_datetime(frame.EDITION.astype(str), format="%Y%m").dt.to_period("M"),
            "period": pd.PeriodIndex(frame.TIME_PERIOD, freq="M"),
            "value": frame.OBS_VALUE.astype(float),
        }
    )
    _check(observations, ["edition", "period"], ["value"])
    if (observations.period >= observations.edition).any():
        raise ValueError("观察月必须早于版本月")
    matrix = observations.pivot(index="edition", columns="period", values="value").sort_index()
    rows = []
    for edition, series in matrix.iterrows():
        period = series.last_valid_index()
        same = series.reindex(pd.period_range(period - 3, period, freq="M"))
        if same.isna().any():
            raise ValueError("该版本缺少完整的季度对照")
        level, prior = same.iloc[-1], same.iloc[0]
        rows.append((edition, period, level, prior, round(level - prior, 8)))
    return pd.DataFrame(rows, columns=["edition", "period", "level", "prior", "change"]).set_index(
        "edition"
    )


def financing(quoted: pd.DataFrame, *, month_ends: bool = True) -> pd.DataFrame:
    """Match sovereign and corporate yields to the same dates. Changes in percentage points."""
    if not isinstance(quoted.index, pd.DatetimeIndex) or not quoted.index.is_monotonic_increasing:
        raise ValueError("债券报价必须按日期升序")
    _check(quoted.rename_axis("date").reset_index(), ["date"], ["gov", "corp"])
    today = quoted[["gov", "corp"]].copy()
    today["quote"] = today.index
    if month_ends:
        today = today.groupby(today.index.to_period("M"), sort=True).last()
        # A missing month must never change a three-month difference into a four-month one.
        previous = today.reindex(today.index - 3)
        previous.index = today.index
    else:
        today = today.tail(1)
        target = today.index[-1] - pd.DateOffset(months=3)
        previous = quoted.loc[:target, ["gov", "corp"]].tail(1).copy()
        if previous.empty or (target - previous.index[-1]).days > 7:
            raise ValueError("三个月前两种债券没有同期报价")
        previous["quote"] = previous.index
        previous.index = today.index
    for col in ("gov", "corp", "quote"):
        today["prev_" + col] = previous[col]
    today["spread"] = (today.gov - today["corp"]).mul(-1).round(8)
    today["dg"] = (today.gov - today.prev_gov).round(8)
    today["dc"] = (today["corp"] - today.prev_corp).round(8)
    today["ds"] = (today.dc - today.dg).round(8)
    today["opposite"] = ((today.dg < 0) & (today.dc > 0)).astype(float).where(today.ds.notna())
    return today


def describe(level: float, change: float) -> str:
    if not np.isfinite([level, change]).all():
        raise ValueError("缺少景气数据")
    where = "高于" if level > 100 else "低于" if level < 100 else "处在"
    direction = "上升" if change > 0 else "下降" if change < 0 else "持平"
    return f"{where}长期趋势，较三个月前{direction}"
