"""Read-only audit of an existing indicator ledger. Never scores, publishes or rewrites a signal.

The first close strictly after recording is a timing comparison. It is not proof of when
a provider first released a value, or of the ability to trade at that price.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path

from lei_signal.market_context.observation_sessions import YEARS as _YEARS
from lei_signal.market_context.observation_sessions import ZONES as _ZONES
from lei_signal.market_context.observation_sessions import MarketClock, closes
from lei_signal.market_context.observation_sessions import aware as _aware
from lei_signal.market_context.observation_sessions import session_date as _date

_COMBOS = {"resonance-cn-6": "sh000300", "resonance-us-2": "spy"}
_REF_MARKET = {"sh000300": "CN", "sh000905": "CN", "spy": "US", "qqq": "US"}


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


_SCOPES = {
    "funding-cn": "国内融资交易",
    "erp-cn": "国内股票与债券收益率差",
    "erp-us": "美国股票与债券收益率差",
    "breadth-cn": "国内上涨覆盖面",
    "breadth-us": "美国上涨覆盖面",
}


def _collection(path, now, summary):
    """Project only control fields. A receipt cannot override the independent row audit."""
    absent = {"state": "not_recorded"}
    invalid = {"state": "unverified"}
    try:
        from lei_signal.market_context.observation_book import _unique

        if path.is_symlink() or path.stat().st_size > 2_000_000:
            return invalid
        state = json.loads(path.read_bytes(), object_pairs_hook=_unique)
        if "signal-observations" not in state:
            return absent
        receipt = state["signal-observations"]
        stamp = _aware(datetime.fromisoformat(receipt["checked_at"]))
        pending = receipt["pending_scopes"]
        if (
            stamp > now
            or receipt["status"] not in {"checked", "partial"}
            or not isinstance(receipt["recording_updated"], bool)
            or not isinstance(pending, list)
            or len(set(pending)) != len(pending)
            or set(pending).difference(_SCOPES)
        ):
            return invalid
        days = {m: summary[m].get("as_of") for m in ("CN", "US")}
        if days != receipt.get("latest_sessions") or any(
            not day or MarketClock(m, stamp).latest != day for m, day in days.items()
        ):
            return {"state": "stale"}
        if receipt["status"] == "checked" and (
            pending
            or receipt.get("collection") not in ("checked", "up_to_date")
            or any(k.endswith("_error") for k in receipt)
            or any(
                type(receipt.get(k)) is not int or receipt[k] != 0
                for k in ("missing_signals", "unverified_signals", "recording_issues")
            )
            or any(state.get(k, {}).get("status") == "retry_pending" for k in _SCOPES)
        ):
            return invalid
        return dict(
            state=receipt["status"],
            checked_at=stamp.isoformat(),
            recording_updated=receipt["recording_updated"],
            pending_cn=[_SCOPES[k] for k in pending],
        )
    except FileNotFoundError:
        return absent
    except (KeyError, OSError, ValueError, TypeError, AttributeError, OverflowError):
        return invalid


def collection_note(last, now):
    """An extra check on the public projection, never a source of trading evidence."""
    if last == {"state": "not_recorded"}:
        return "没有本次收集的记录，不能据此确认收集已完成。"
    if last == {"state": "stale"}:
        return "上次收集的时间或范围与最新收盘不一致，需复核。"
    if last == {"state": "unverified"}:
        return "上次收集的状态无法核实，按实际读到的资料逐项核对。"
    if (
        set(last) != {"state", "pending_cn", "checked_at", "recording_updated"}
        or last["state"] not in {"checked", "partial"}
        or _aware(datetime.fromisoformat(last["checked_at"])) > now
        or not isinstance(last["pending_cn"], list)
        or not set(last["pending_cn"]).issubset(_SCOPES.values())
        or not isinstance(last["recording_updated"], bool)
        or (last["state"] == "checked" and last["pending_cn"])
    ):
        raise ValueError("收集状态或时间未核实。")
    if last["pending_cn"]:
        return "上次收集没有全部完成，" + "、".join(last["pending_cn"]) + "仍待补核。"
    return "上次收集或记录还有未核实的部分。" if last["state"] == "partial" else ""


def observation_progress(data, expected):
    """Keep session, observation, verified close and collection distinct for every reader."""
    markets = {}
    issues = []
    for m in ("CN", "US"):
        s = data["summary"][m]
        if s.get("status") == "calendar_unavailable":
            markets[m] = {"state": "calendar_unavailable", "as_of": None}
            issues.append("该市场跨年日历尚未核完，不能以工作日代替。")
            continue
        if s["signals"] != expected[m]:
            raise ValueError("实际指标范围改变，需重新核对登记。")
        windows = {}
        for horizon in ("20", "60"):
            p = s["checked"][horizon]
            windows[horizon] = {
                "first_due": p["first_due"],
                "missing_due_count": p["unknown_due"],
                "recorded_starts": p["starts"],
                "complete_starts": p["complete_starts"],
                "separate_pairs_exist": bool(p["separate_states"]),
                "complete_pairs_exist": bool(p["complete_separate_states"]),
            }
        items = {
            key: item
            for key, item in data["coverage"].items()
            if not key.startswith("resonance-")
            and item["benchmark"] in (("sh000300", "sh000905") if m == "CN" else ("spy", "qqq"))
        }
        coverage = list(items.values())
        if len(coverage) != expected[m]:
            raise ValueError("缺少逐项覆盖凭据。")
        no_entry = sorted(set.intersection(*(set(r["no_record"]) for r in coverage)))
        gaps = sorted(set.union(*(set(r["no_price"]) for r in coverage)))
        stale = not s["common_close"] or s["common_close"] != s["as_of"]
        missing_latest = sum(s["as_of"] in r["no_record"] for r in coverage)
        # A market price, a saved row and a verified row can have three different dates.
        # All three dates are scoped to the exact registered set of individual indicators.
        missing_days = set.union(*(set(r["no_record"]) for r in coverage))
        days = [
            day
            for day in s.get("sessions", [])
            if s["common_close"]
            and day <= s["common_close"]
            and day not in missing_days
            and day not in gaps
        ]
        checked = defaultdict(set)
        flagged = set()
        flags = Counter()
        for row in data.get("rows", []):
            if row["signal"] not in items:
                continue
            if not row["flags"]:
                checked[row["day"]].add(row["signal"])
            elif row["day"] == s["as_of"]:
                flagged.add(row["signal"])
                flags.update(row["flags"])
        latest = days[-1] if days else None
        verified = next((day for day in reversed(days) if checked[day] == items.keys()), None)
        name = "国内" if m == "CN" else "美国"
        if missing_latest:
            issues.append(f"{name}最近交易日仍有 {missing_latest} 项未记录，不能将缺项当作安静。")
        if flagged:
            reason = (
                "资料日期晚于对应收盘日"
                if set(flags) == {"signal_later"}
                else "记录时间、状态或收盘价待核对"
            )
            issues.append(f"{name}{s['as_of']} 有 {len(flagged)} 项{reason}，暂不计入比较。")
        if stale:
            issues.append("相关基准的最近收盘尚未全部到齐，不能把表尾日期当作可用收盘。")
        markets[m] = dict(
            state="incomplete_quotes"
            if stale
            else "incomplete_records"
            if missing_latest
            else "unverified_records"
            if flagged
            else "read",
            missing_latest_signals=missing_latest,
            unverified_latest_signals=len(flagged),
            latest_flags=dict(flags),
            quote_through=s["common_close"],
            last_verified_date=verified,
            as_of=latest,
            latest_session=s["as_of"],
            signals=s["signals"],
            pre_close_dates=s["flagged_days"].get("before_close", []),
            missing_record_dates=no_entry,
            missing_quote_dates=gaps,
            pre_close_records=s["flags"].get("before_close", 0),
            recorded_both_states=len(s["both_states_checked"]),
            windows=windows,
        )
    return markets, issues


class ObservationChanged(ValueError):
    """A writer changed an input while the observations were being checked."""


def read_local(cache, now=None, *, include_quotes=False):
    """Read only current public quotes and frozen observations. No writes, refresh or alerts."""
    from lei_signal.market_context.observation_book import read_book
    from lei_signal.market_context.observation_sources import reference_files, references
    from lei_signal.market_context.signal_forward_tracker import LEDGER_FILENAME, SIGNAL_TAXONOMY

    status = cache / "market_observation_refresh_status.json"
    paths = [cache / LEDGER_FILENAME, *reference_files(cache), status]

    def versions():
        result = []
        for path in paths:
            try:
                st = path.stat()
            except FileNotFoundError:
                result.append(None)
            else:
                result.append((st.st_ino, st.st_size, st.st_mtime_ns))
        return result

    prior = versions()
    raw = read_book(paths[0])
    quotes = {
        name: closes(series.to_frame(), [name])[name] for name, series in references(cache).items()
    }
    stamp = now or datetime.now(UTC)
    result = audit_current(raw, SIGNAL_TAXONOMY, quotes, stamp)
    result["last_collection"] = _collection(status, stamp, result["summary"])
    if include_quotes:  # Same checked source snapshot for path-dependent follow-up.
        result["quotes"] = quotes
    if prior != versions():
        raise ObservationChanged("读取期间原始资料已更新，请重新核对。")
    return result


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
