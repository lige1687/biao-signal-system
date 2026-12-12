"""Common session boundaries for source checks, observation recording and read-only audit."""

from __future__ import annotations

from bisect import bisect_right
from datetime import date, datetime, time, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

import pandas as pd

from lei_signal.strategy_portfolios.ledger import sessions

ZONES = {"CN": ZoneInfo("Asia/Shanghai"), "US": ZoneInfo("America/New_York")}
# Exchange schedule read on 2026-12-12: https://www.nyse.com/trade/hours-calendars
# The dated audit still uses its original 2026-only calendar.
_EARLY_US = {"2026-11-27", "2026-12-24", "2027-11-26"}
_US_2027_CLOSED = {
    "01-01",
    "01-18",
    "02-15",
    "03-26",
    "05-31",
    "06-18",
    "07-05",
    "09-06",
    "11-25",
    "12-24",
}
YEARS = {"CN": (2026,), "US": (2026, 2027)}


def _sessions(market: str, years: tuple[int, ...]) -> list[str]:
    days = list(sessions(market, 2026))
    if market == "US" and 2027 in years:
        d = date(2027, 1, 1)
        while d.year == 2027:
            if d.weekday() < 5 and d.strftime("%m-%d") not in _US_2027_CLOSED:
                days.append(d.isoformat())
            d += timedelta(days=1)
    return days


def session_date(text: str) -> str:
    if not isinstance(text, str) or date.fromisoformat(text).isoformat() != text:
        raise ValueError("需要完整的交易日")
    return text


def aware(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("记录时间缺少时区")
    return value


class MarketClock:
    """Only calendars checked by the project may generate due dates."""

    def __init__(self, market: str, now: datetime, *, use_2026_only: bool = False):
        if market not in ZONES:
            raise ValueError("不支持该市场")
        self.years = (2026,) if use_2026_only else YEARS[market]
        self.zone = ZONES[market]
        local = aware(now).astimezone(self.zone)
        if local.year not in self.years:
            raise ValueError("下一年度的休市与提前收盘安排需要核实")
        self.days = _sessions(market, self.years)
        self.positions = {s: i for i, s in enumerate(self.days)}
        self.instants = [
            datetime.combine(
                date.fromisoformat(day),
                time(15 if market == "CN" else 13 if day in _EARLY_US else 16),
                tzinfo=self.zone,
            )
            for day in self.days
        ]
        self.complete = self.days[: bisect_right(self.instants, local)]
        self.latest = self.complete[-1] if self.complete else None

    def first_after(self, stamp: datetime) -> str | None:
        local = aware(stamp).astimezone(self.zone)
        if local.year not in self.years:
            raise ValueError("记录时间超出已核实的交易日历")
        n = bisect_right(self.instants, local)
        return self.days[n] if n < len(self.days) else None

    def window(self, start, length, prices, needs_review=False):
        pos = self.positions.get(start)
        end = pos + length if pos is not None else len(self.days)
        due = self.days[end] if end < len(self.days) else None
        result = dict(due=due, status="waiting", return_pct=None)
        if needs_review:
            result["status"] = "review"
        elif due is None:
            result["status"] = "calendar_unavailable"
        elif end < len(self.complete):
            # Do not skip missing data and silently move the endpoint to a later quote.
            gap = next((d for d in self.days[pos : end + 1] if d not in prices), None)
            if gap:
                result.update(status="missing_quote", missing=gap)
            else:
                result.update(
                    status="complete", return_pct=round((prices[due] / prices[start] - 1) * 100, 6)
                )
        return result


def daily_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """Validate unambiguous exchange dates before selecting or merging any prices."""
    if "date" in frame.columns:
        frame = frame.set_index("date")
    if pd.api.types.is_numeric_dtype(frame.index):
        raise ValueError("缺少明确的交易日")
    days = pd.to_datetime(frame.index, errors="raise")
    if (
        days.has_duplicates
        or days.hasnans
        or days.tz is not None
        or not days.equals(days.normalize())
        or frame.columns.has_duplicates
    ):
        raise ValueError("原行情存在重复或不明确的日期、列名")
    return frame.set_axis(days)


def closes(frame: pd.DataFrame, columns: list[str]) -> dict:
    """A blank is never a zero return."""
    frame = daily_rows(frame)
    days = frame.index
    return {
        column: {
            day: float(px)
            for day, px in zip(
                days.strftime("%Y-%m-%d"),
                pd.to_numeric(frame[column], errors="coerce"),
                strict=True,
            )
            if pd.notna(px) and isfinite(px) and px > 0
        }
        for column in columns
    }


def collection_cutoffs(now: datetime, original: dict[str, str]) -> dict[str, str]:
    """Keep existing publication delays. Within checked years, skip exchange holidays too.

    Do not stop unrelated data collection for a year without a verified calendar.
    Ledger eligibility always requires a checked session, separately.
    """
    cutoffs = original.copy()
    for name in ("cn", "us"):
        market = name.upper()
        if now.astimezone(ZONES[market]).year not in YEARS[market]:
            continue
        valid = MarketClock(market, now).complete
        n = bisect_right(valid, original[name])
        if n:
            cutoffs[name] = valid[n - 1]
    return cutoffs
