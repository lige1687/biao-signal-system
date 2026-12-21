"""Read audited research series without joining a display sample to a different universe.

The pre-2024 seals cover date and value (percentage points, or the ratio for term
structure). Appending a new day cannot alter the exploratory history. A changed
historical value requires source review. Nothing here writes caches or issues alerts.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import numpy as np
import pandas as pd

_LOG = logging.getLogger(__name__)
_END = "2023-12-31"
_FOCUS_SOURCE = "research_ext_data_r5/focus_momentum_authoritative_2015_2026.parquet"
_FOCUS_ARCHIVE = (
    "focus-dynamic-zero-20261104/"
    "focus-dynamic-zero-20261104-20261104T222850-704467f5048a/result/daily.json"
)
_APPROVED = {
    _FOCUS_SOURCE: "c83f8767fb1a48eacf281721b17f23a03a2d302871bb10160f58461a5dd6a007",
    _FOCUS_ARCHIVE: "8a267ea29293c5f522bbc0e0aa7a2804ffb22dcc1a670e8d0a4889525f52375a",
}
# Verified separately against the original dynamic daily archive, the certified
# turnover packet and Cboe primary data. The two missing turnover days stay absent.
_HISTORY = {
    "focus-momentum": "a2b714089e389ae167e8feac6e24d49ee04b4404f0b9469bd42525a9bd28388b",
    "cn-daily-amount-top5": "53fb3039ade348ea6e024dc25ddb1e50632bab9c7453e2a5226c597b053ad05b",
    "vix": "a2d2037a398e6d1c4d0840eb357b991b21fc9d68faaca8ee18fadb6603d20f18",
    "vix-term-structure": "75c45702e26e56e30a3de4e25465b0510ef4d71e418050ac5951608f771723d0",
}
_READING_ERRORS = (
    OSError,
    ArithmeticError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    ImportError,
)


def _verify(key: str, raw: pd.Series) -> pd.Series:
    dates = pd.DatetimeIndex(raw.index)
    if dates.hasnans or dates.tz is not None or not dates.equals(dates.normalize()):
        raise ValueError("需要当地交易日")
    if not dates.is_monotonic_increasing or not dates.is_unique:
        raise ValueError("日期重复或次序有误")
    series = pd.Series(raw.to_numpy(dtype=float), index=dates, name=key).dropna()
    if not np.isfinite(series.to_numpy()).all():
        raise ValueError("资料数值异常")
    rows = "".join(f"{d:%Y-%m-%d} {v:.10f}\n" for d, v in series.loc[:_END].items())
    if hashlib.sha256(rows.encode("ascii")).hexdigest() != _HISTORY[key]:
        raise ValueError("研究期历史与已核资料不同")
    return series


def _rows(data: list[dict], field: str) -> pd.Series:
    return pd.Series(
        [point[field] for point in data],
        index=pd.to_datetime([point["date"] for point in data], format="%Y-%m-%d"),
        dtype=float,
    )


def dynamic_focus(home: Path, archive: Path, explore: bool) -> pd.Series | None:
    """The legacy local file and the fixed 300-stock panel are never substitutes."""
    for root, relative in ((home, _FOCUS_SOURCE), (archive, _FOCUS_ARCHIVE)):
        path = root / relative
        if not path.is_file():
            continue
        try:
            # The sealed early segment suffices for exploration. Require a verified
            # whole-file identity if the caller requests the later dynamic series.
            if not explore and hashlib.sha256(path.read_bytes()).hexdigest() != _APPROVED[relative]:
                raise ValueError("焦点股资料版本未经核实")
            lower, upper = "2015-01-01", _END if explore else "2025-12-31"
            if relative == _FOCUS_SOURCE:
                raw = pd.read_parquet(path, columns=["focus"])["focus"].loc[lower:upper]
            else:
                points = [
                    row
                    for row in json.loads(path.read_bytes())
                    if lower <= row["date"] <= upper and row["signal_valid"]
                ]
                raw = _rows(points, "focus")
            return _verify("focus-momentum", raw * 100)
        except _READING_ERRORS as exc:
            _LOG.warning("未采用焦点股历史资料 %s (%s)", path.name, type(exc).__name__)
    return None


def exploration_history(home: Path) -> dict[str, pd.Series]:
    """Optional history for offline research only. Leave real-time inputs unchanged."""
    cache = home / "cache"
    history = {}
    turnover = cache / "turnover_concentration_daily_live.json"
    if turnover.is_file():
        try:
            key = "cn-daily-amount-top5"
            cards = json.loads(turnover.read_bytes())["cards"]
            (card,) = [c for c in cards if c["id"] == key]
            if card["unit"] != "%" or card["frequency"] != "daily":
                raise ValueError("成交额占比单位或频率有误")
            points = [r for r in card["points"] if r["date"] <= _END]
            history[key] = _verify(key, _rows(points, "value"))
        except _READING_ERRORS as exc:
            _LOG.warning("未采用成交额历史补充资料 (%s)", type(exc).__name__)
    cboe = cache / "macro_context" / "cboe_vol.parquet"
    if cboe.is_file():
        try:
            frame = pd.read_parquet(cboe, columns=["vix", "vix3m"]).loc[:_END]
            vol = _verify("vix", frame["vix"])
            ratio = _verify("vix-term-structure", frame["vix"] / frame["vix3m"])
            history.update({"vix": vol, "vix-term-structure": ratio})
        except _READING_ERRORS as exc:
            _LOG.warning("未采用期权波动历史补充资料 (%s)", type(exc).__name__)
    return history
