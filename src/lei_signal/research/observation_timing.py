"""Read-only audit of an existing indicator ledger. Never scores, publishes or rewrites a signal.

The first close strictly after recording is a timing comparison. It is not proof of when
a provider first released a value, or of the ability to trade at that price.
"""

from __future__ import annotations

import argparse
import json
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from math import isfinite
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from lei_signal.strategy_portfolios.ledger import sessions

_COMBOS = {"resonance-cn-6": "sh000300", "resonance-us-2": "spy"}
_REF_MARKET = {"sh000300": "CN", "sh000905": "CN", "spy": "US", "qqq": "US"}
_ZONES = {"CN": ZoneInfo("Asia/Shanghai"), "US": ZoneInfo("America/New_York")}
# Exchange schedule read on 2026-12-12: https://www.nyse.com/trade/hours-calendars
# Supplement for this read-only review only. Keep the live ledger and its calendar unchanged.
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
_YEARS = {"CN": (2026,), "US": (2026, 2027)}


def _review_sessions(market: str, years: tuple[int, ...]) -> list[str]:
    days = list(sessions(market, 2026))
    if market == "US" and 2027 in years:
        d = date(2027, 1, 1)
        while d.year == 2027:
            if d.weekday() < 5 and d.strftime("%m-%d") not in _US_2027_CLOSED:
                days.append(d.isoformat())
            d += timedelta(days=1)
    return days


def _date(text: str) -> str:
    if not isinstance(text, str) or date.fromisoformat(text).isoformat() != text:
        raise ValueError("需要完整的交易日")
    return text


def _aware(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("记录时间缺少时区")
    return value


class MarketClock:
    """Only calendars checked by the project may generate due dates."""

    def __init__(self, market: str, now: datetime, *, use_2026_only: bool = False):
        if market not in _ZONES:
            raise ValueError("不支持该市场")
        self.years = (2026,) if use_2026_only else _YEARS[market]
        self.zone = _ZONES[market]
        local = _aware(now).astimezone(self.zone)
        if local.year not in self.years:
            raise ValueError("下一年度的休市与提前收盘安排需要核实")
        self.days = _review_sessions(market, self.years)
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
        local = _aware(stamp).astimezone(self.zone)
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


def closes(frame: pd.DataFrame, columns: list[str]) -> dict:
    """Validate local dates before selecting prices. A blank is never a zero return."""
    if "date" in frame.columns:
        frame = frame.set_index("date")
    days = pd.to_datetime(frame.index, errors="raise")
    if (
        days.has_duplicates
        or days.hasnans
        or days.tz is not None
        or not days.equals(days.normalize())
        or frame.columns.has_duplicates
    ):
        raise ValueError("原行情存在重复或不明确的日期、列名")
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


def _row(key, day, entry, benchmark, clock, prices, baseline, now):
    if day not in clock.positions or entry.get("entry_date") != day:
        raise ValueError("基准日期不是当地有效交易日，或与记录不符")
    stamp = _aware(datetime.fromisoformat(entry["recorded_at"]))
    if stamp > now:
        raise ValueError("不得把之后才记录的内容放进本次核对")
    recorded = stamp.astimezone(clock.zone)
    source = entry.get("signal_as_of")
    stored = entry.get("entry_price")
    observed = prices.get(day) if day in clock.complete else None
    flags = []
    if day < baseline:
        flags.append("before_baseline")
    if recorded < clock.instants[clock.positions[day]]:
        flags.append("before_close")
    if entry.get("benchmark_key") != benchmark:
        flags.append("different_benchmark")
    elif observed is None:
        flags.append("missing_quote")
    elif (
        not isinstance(stored, (int, float))
        or isinstance(stored, bool)
        or not isfinite(stored)
        or abs(stored - observed) > 0.00005001
    ):
        flags.append("price_differs")
    if not source:
        flags.append("missing_signal_date")
    elif _date(source) > day:
        # Date disagreement may be caused by another time zone. It is not proof of leakage.
        flags.append("signal_later")
    if not isinstance(entry.get("is_lit"), bool):
        flags.append("missing_state")
    next_day = clock.first_after(stamp)
    invalid = any(
        f not in {"before_baseline", "signal_later", "missing_signal_date"} for f in flags
    )
    frozen, later = {}, {}
    for n in (20, 60):
        period = clock.window(day, n, prices, invalid)
        frozen[str(n)] = period
        later[str(n)] = clock.window(
            next_day,
            n,
            prices,
            invalid or "signal_later" in flags or "missing_signal_date" in flags,
        )
        value, settled = entry.get(f"ret_{n}d"), entry.get(f"settled_{n}d_date")
        if (value is not None or settled is not None) and (
            period["status"] != "complete"
            or settled != period["due"]
            or not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not isfinite(value)
            or abs(period["return_pct"] - value) > 0.0051
        ):
            flags.append(f"settlement_{n}_unverified")
    return dict(
        signal=key,
        day=day,
        recorded=recorded.isoformat(),
        signal_date=source,
        benchmark=benchmark,
        original_benchmark=entry.get("benchmark_key"),
        observed_close=observed,
        stored_price=stored,
        lit=entry.get("is_lit"),
        first_later_close=next_day,
        flags=flags,
        frozen=frozen,
        later=later,
    )


def _checked_windows(rows: list[dict], n: str) -> dict:
    """Check whether BOTH states exist far enough apart for this particular horizon.

    Rows were deduplicated and sorted by signal then start. An earlier window ending on
    the next start still shares a close, so count only strict separation. The dates here
    are scheduled dates, not a performance claim or proof of independence.
    """
    earliest_end, completed_end = {}, {}
    separate, complete_separate = set(), set()
    due_dates = []
    complete = 0
    for row in rows:
        name, start, state = row["signal"], row["first_later_close"], row["lit"]
        period = row["later"][n]
        due = period["due"]
        if (name, not state) in earliest_end and earliest_end[name, not state] < start:
            separate.add(name)
        if due:
            due_dates.append(due)
            earliest_end.setdefault((name, state), due)
        if period["status"] == "complete":
            complete += 1
            if (name, not state) in completed_end and completed_end[name, not state] < start:
                complete_separate.add(name)
            completed_end.setdefault((name, state), due)
    return dict(
        starts=len(rows),
        first_due=min(due_dates, default=None),
        unknown_due=len(rows) - len(due_dates),
        complete_starts=complete,
        separate_states=sorted(separate),
        complete_separate_states=sorted(complete_separate),
    )


def _controls(singles: list[dict]) -> dict:
    """Time eligibility only. A non-overlap count per signal is not independent evidence."""
    groups = defaultdict(list)
    raw_states = defaultdict(set)
    for row in singles:
        if isinstance(row["lit"], bool):
            raw_states[row["signal"]].add(row["lit"])
        if not row["flags"] and row["first_later_close"]:
            groups[(row["signal"], row["first_later_close"])].append(row)
    eligible = defaultdict(set)
    conflicts = 0
    checked = []
    stop = defaultdict(str)
    disjoint = {n: 0 for n in ("20", "60")}
    for (name, start), entries in sorted(groups.items()):
        if len({row["lit"] for row in entries}) != 1:
            conflicts += 1
            continue
        entry = entries[0]
        checked.append(entry)
        eligible[name].add(entry["lit"])
        for n in ("20", "60"):
            details = entry["later"][n]
            if details["status"] == "complete" and start > stop[name, n]:
                disjoint[n] += 1
                stop[name, n] = details["due"]
    return dict(
        both_states_raw=sorted(k for k, v in raw_states.items() if len(v) == 2),
        both_states_checked=sorted(k for k, v in eligible.items() if len(v) == 2),
        conflicting_starts=conflicts,
        nonoverlapping_by_signal=disjoint,
        checked={n: _checked_windows(checked, n) for n in ("20", "60")},
    )


def audit(raw: dict, taxonomy: dict, quotes: dict, now: datetime) -> dict:
    """Reproduce the December snapshot with its original calendar, including unknown dates.

    Frozen review scripts import this function. Use audit_current for the later supplement.
    """
    return audit_current(raw, taxonomy, quotes, now, use_2026_only=True)


def audit_current(
    raw: dict, taxonomy: dict, quotes: dict, now: datetime, *, use_2026_only: bool = False
) -> dict:
    """Reconcile readings with verified calendars. No changes to the recorded signal."""
    _aware(now)
    baseline = _date(raw["baseline_started_at"])
    records = raw["entries"]
    if not taxonomy or set(records) - set(taxonomy) - set(_COMBOS):
        raise ValueError("原始记录与指标清单不一致")
    if set(taxonomy) & set(_COMBOS):
        raise ValueError("不能把组合重复计入单项")
    refs = {k: v["benchmark_key"] for k, v in taxonomy.items()}
    refs.update({k: v for k, v in _COMBOS.items() if k in records})
    if set(refs.values()) - set(_REF_MARKET):
        raise ValueError("缺少原基准对应的市场")
    rows, summary, coverage = [], {}, {}
    for market in ("CN", "US"):
        names = [key for key, ref in refs.items() if _REF_MARKET[ref] == market]
        if not names:
            continue
        current_year = now.astimezone(_ZONES[market]).year
        if not use_2026_only and current_year not in _YEARS[market]:
            # A missing calendar in one market must never silently impair the other.
            summary[market] = dict(
                status="calendar_unavailable",
                year=current_year,
                as_of=None,
                common_close=None,
                checked_years=list(_YEARS[market]),
                unreviewed_entries=sum(len(records.get(name, {})) for name in names),
            )
            continue
        clock = MarketClock(market, now, use_2026_only=use_2026_only)
        calendar = [day for day in clock.complete if day >= baseline]
        common = [d for d in clock.complete if all(d in quotes.get(refs[k], {}) for k in names)]
        singles, combos = [], []
        for name in sorted(names):
            observations = records.get(name, {})
            ref = refs[name]
            values = quotes.get(ref, {})
            missing = [day for day in calendar if day not in observations]
            coverage[name] = dict(
                no_record=missing,
                no_price=[d for d in calendar if d not in values],
                count=len(observations),
                benchmark=ref,
            )
            for day, entry in sorted(observations.items()):
                r = _row(name, day, entry, ref, clock, values, baseline, now)
                (combos if name in _COMBOS else singles).append(r)
        rows.extend(singles + combos)
        starts = [(r["signal"], r["first_later_close"]) for r in singles if r["first_later_close"]]
        summary[market] = dict(
            **_controls(singles),
            checked_years=list(clock.years),
            sessions=calendar,
            as_of=clock.latest,
            common_close=common[-1] if common else None,
            signals=len(set(names) - set(_COMBOS)),
            entries=len(singles),
            combo_entries=len(combos),
            unique_signal_starts=len(set(starts)),
            repeated_starts=len(starts) - len(set(starts)),
            flags=dict(Counter(f for r in singles for f in r["flags"])),
            flagged_days={
                flag: sorted({r["day"] for r in singles if flag in r["flags"]})
                for flag in sorted({f for r in singles for f in r["flags"]})
            },
            later_sessions=sorted({day for _, day in starts}),
            matured={
                str(n): sum(r["later"][str(n)]["status"] == "complete" for r in singles)
                for n in (20, 60)
            },
        )
    return dict(
        checked_at=now.isoformat(),
        baseline=baseline,
        summary=summary,
        coverage=coverage,
        rows=rows,
        research_only=True,
    )


def read_local(cache, now=None):
    """Read only current public quotes and frozen observations. No writes, refresh or alerts."""
    from lei_signal.market_context.signal_forward_tracker import LEDGER_FILENAME, SIGNAL_TAXONOMY

    root = cache / "cn_macro_credit_liquidity"
    paths = [
        cache / LEDGER_FILENAME,
        root / "cn_style_indices.parquet",
        root / "ext_global_signals.parquet",
    ]

    def versions():
        stamps = [p.stat() for p in paths]
        return [(st.st_ino, st.st_size, st.st_mtime_ns) for st in stamps]

    prior = versions()
    raw = json.loads(paths[0].read_text())
    cn = closes(pd.read_parquet(paths[1]), ["sh000300", "sh000905"])
    us = closes(pd.read_parquet(paths[2]), ["spy", "qqq"])
    if prior != versions():
        raise ValueError("读取期间原始资料已更新，请重新核对。")
    return audit_current(raw, SIGNAL_TAXONOMY, cn | us, now or datetime.now(UTC))


def main():
    from lei_signal.api.config import cache_root

    parser = argparse.ArgumentParser(
        description="核对当地收盘、记录时间、原基准与到期日。仅供研究，不改旧账。"
    )
    parser.add_argument("--details", action="store_true", help="包括逐项核对结果")
    args = parser.parse_args()
    result = read_local(Path(cache_root()))
    if not args.details:
        result.pop("rows")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
