"""Guard the existing observation book without revising past entries.

Live snapshots use a verified local close. The original book is dated by the
reference close, not by a hypothetical trade. The separate audit still measures
from the first session strictly after recording.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from math import isfinite
from pathlib import Path

from .observation_sessions import MarketClock, aware, closes, session_date

MARKETS = {"sh000300": "CN", "sh000905": "CN", "spy": "US", "qqq": "US"}


def _unique(pairs):
    out = dict(pairs)
    if len(pairs) != len(out):
        raise ValueError("原始记录有重复字段，暂停追加。")
    return out


def _invalid_number(value):
    raise ValueError("原始记录含非法数字，暂停追加。")


def read_book(path: Path):
    """Only a genuinely absent file may be initialized by the writer."""
    if path.is_symlink():
        raise ValueError("记录位置需要核实。")
    raw = json.loads(path.read_bytes(), object_pairs_hook=_unique, parse_constant=_invalid_number)
    if (
        not isinstance(raw, dict)
        or type(raw.get("version")) is not int
        or raw["version"] != 1
        or not isinstance(raw.get("entries"), dict)
    ):
        raise ValueError("原始记录版本或内容不完整，暂停追加。")
    session_date(raw.get("baseline_started_at"))
    for key, rows in raw["entries"].items():
        if not key or not isinstance(rows, dict):
            raise ValueError("原始记录没有可核实的日期分组。")
        for day, row in rows.items():
            if not isinstance(row, dict) or row.get("entry_date") != session_date(day):
                raise ValueError("原始记录日期不一致，暂停追加。")
            if (
                not {"recorded_at", "benchmark_key", "signal_as_of", "is_lit", "entry_price"}
                <= row.keys()
            ):
                raise ValueError("原始记录缺少必要字段，保留原件待核。")
            try:
                aware(datetime.fromisoformat(row["recorded_at"]))
            except (TypeError, ValueError):
                raise ValueError("记录时间无法核实，暂停追加。") from None
    return raw


@contextmanager
def writer_lock(path, persist):
    """Serialize the entire read/append/settle cycle, even across entry points.

    Readers take an atomic snapshot, never create a lock file and never wait
    for callbacks. The scheduler's broader lock has a distinct lifetime.
    """
    if not persist:
        yield
        return
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".write.lock").open("a+b") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        yield


def write_book(path, payload):
    # Validate the exact bytes to publish before a single replacement. Freeze
    # all existing fields other than the declared horizon/result pairs.
    buf = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False).encode()
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=path.name + ".", suffix=".pending", delete=False
    ) as f:
        staged = Path(f.name)
    try:
        staged.write_bytes(buf)
        if read_book(staged) != payload or path.is_symlink():
            raise ValueError("记录写入后与预期不一致，保留原账。")
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def group_date(signals, members):
    """Every contributing card is needed. A foreign group cannot supply the date."""
    selected = [row for row in signals if row.get("key") in members]
    if len(selected) != len(members) or {r["key"] for r in selected} != set(members):
        return ""
    try:
        return max(session_date(row.get("as_of")) for row in selected)
    except ValueError:
        return ""


class ObservationBook:
    def __init__(self, now: datetime, benchmarks: dict, baseline: str, target_refs: dict):
        self.now = aware(now)
        self.baseline = session_date(baseline)
        self.refs = target_refs
        self.clocks = {}
        self.prices = {}
        self.issues = {}
        for market in ("CN", "US"):
            try:
                self.clocks[market] = MarketClock(market, self.now)
            except ValueError:
                self.issues[market] = "calendar_unavailable"
        for symbol in MARKETS:
            series = benchmarks.get(symbol)
            if series is None:
                continue
            try:
                self.prices[symbol] = closes(series.to_frame(name=symbol), [symbol])[symbol]
            except (ValueError, TypeError, AttributeError):
                self.issues[symbol] = "invalid_quotes"

    def check_inputs(self, cards, groups):
        # Silence, missing observations and conflicting duplicates are distinct.
        counts = Counter(card.get("key") for card in cards)
        for card in cards:
            key = card.get("key")
            if (
                key not in self.refs
                or counts[key] != 1
                or card.get("observation_ready", True) is not True
                or card.get("status_tone")
                not in {"neutral", "supportive", "risk", "caution", "opportunity"}
                or not isinstance(card.get("is_lit"), bool)
            ):
                self.issues[key] = "unverified_signal"
                continue
            if "observation_sessions" in card:
                clock = self.clocks.get(MARKETS[self.refs[key]])
                days = card["observation_sessions"]
                if (
                    not clock
                    or not isinstance(days, list)
                    or not days
                    or days != clock.complete[-len(days) :]
                ):
                    self.issues[key] = "incomplete_history"
        for group, keys in groups.items():
            if any(counts[k] != 1 or k in self.issues for k in keys):
                self.issues[group] = "missing_member"

    def snapshot(self, key, ref, source_date):
        """Never borrow a previous quote, a substitute fund, or a future timestamp."""
        if key in self.issues:
            return None
        if self.refs.get(key) != ref:
            self.issues[key] = "different_benchmark"
            return None
        clock = self.clocks.get(MARKETS.get(ref))
        prices = self.prices.get(ref, {})
        if not clock or not clock.latest or clock.latest < self.baseline:
            self.issues[key] = "no_session"
            return None
        day = clock.latest
        local = self.now.astimezone(clock.zone)
        if (
            local.date().isoformat() in clock.positions
            and day != local.date().isoformat()
            and (local.hour, local.minute) >= (9, 30)
        ):
            # No catch-up using today's live indicator and yesterday's close.
            # An existing frozen row is still covered; this is not a write error.
            return None
        try:
            if session_date(source_date) > day:
                self.issues[key] = "later_source"
                return None
        except ValueError:
            self.issues[key] = "missing_source"
            return None
        if day not in prices or max(prices) > day:
            self.issues[key] = "missing_or_pending_close"
            return None
        price = round(prices[day], 4)
        if price <= 0:
            self.issues[key] = "missing_or_pending_close"
            return None
        return day, price

    def coverage(self, entries):
        latest = {m: clock.latest for m, clock in self.clocks.items()}
        missing = unverified = 0
        for key, ref in self.refs.items():
            if key.startswith("resonance-"):
                continue
            day = latest.get(MARKETS[ref])
            row = entries.get(key, {}).get(day)
            if row is None:
                missing += 1
            elif not self._window(key, day, row):
                unverified += 1
                self.issues[key] = "unverified_record"
        return {
            "latest_sessions": latest,
            "missing_signals": missing,
            "unverified_signals": unverified,
        }

    def checked_results(self, key, rows):
        """Exclude suspect prices or shifted settlements without rewriting them."""
        checked = []
        for record in rows:
            day = record["entry_date"]
            observed = self._window(key, day, record)
            if not observed:
                continue
            clock, prices = observed
            copy = dict(record)
            for n in (20, 60):
                k = f"ret_{n}d"
                score = record.get(k)
                endpoint = record.get(f"settled_{n}d_date")
                if score is None and endpoint is None:
                    continue
                check = clock.window(day, n, prices)
                if (
                    check["status"] != "complete"
                    or endpoint != check["due"]
                    or type(score) not in (int, float)
                    or not isfinite(score)
                    or abs(score - check["return_pct"]) > 0.0051
                ):
                    copy[k] = None
                    self.issues[f"{key}/{day}/{n}"] = "unverified_result"
            checked.append(copy)
        return checked

    def _window(self, key, day, row):
        ref = row.get("benchmark_key")
        if not isinstance(ref, str) or ref != self.refs.get(key) or ref not in MARKETS:
            return None
        clock = self.clocks.get(MARKETS[ref])
        prices = self.prices.get(ref, {})
        px = row.get("entry_price")
        if (
            not clock
            or day not in clock.complete
            or day < self.baseline
            or day not in prices
            or day != row.get("entry_date")
            or not isinstance(row.get("is_lit"), bool)
            or type(px) not in (int, float)
            or not isfinite(px)
            or px <= 0
            or abs(px - prices[day]) > 0.00005001
        ):
            return None
        try:
            stamp = aware(datetime.fromisoformat(row["recorded_at"]))
            if not clock.instants[clock.positions[day]] <= stamp <= self.now:
                return None
            if session_date(row.get("signal_as_of")) > day:
                return None
        except (ValueError, TypeError, KeyError):
            return None
        return clock, prices

    def settle(self, key, day, row):
        observed = self._window(key, day, row)
        if not observed:
            return False
        clock, prices = observed
        changed = False
        for n in (20, 60):
            score, endpoint = f"ret_{n}d", f"settled_{n}d_date"
            if row.get(score) is not None or row.get(endpoint) is not None:
                continue
            result = clock.window(day, n, prices)
            if result["status"] == "complete":
                row[score] = round((prices[result["due"]] / row["entry_price"] - 1) * 100, 2)
                row[endpoint] = result["due"]
                changed = True
            elif result["status"] == "missing_quote":
                self.issues[f"{key}/{day}/{n}"] = "missing_quote"
        return changed

    def first_elapsed(self, key, rows):
        """Elapsed sessions are capped at the first gap, never counting future prices."""
        for row in rows:
            day = row["entry_date"]
            observed = self._window(key, day, row)
            if observed:
                clock, prices = observed
                elapsed = 0
                for session in clock.complete[clock.positions[day] + 1 :]:
                    if session not in prices:
                        break
                    elapsed += 1
                return elapsed
        return None
