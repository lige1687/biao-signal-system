"""Read-only forward review of existing signals. No new recommendation or notification.

The observation date is not a fill. Keep exploratory rows out of the prospective
score. A comparison is a price-only illustration, never a person's DCA result.
"""

from __future__ import annotations

from collections import Counter
from statistics import mean, median

from lei_signal.market_context.observation_sessions import MarketClock
from lei_signal.research.observation_timing import read_local

# First *market date* after the goal and the outcome definitions were registered.
# Never use a change to this cut to clear previous evidence.
START = "2026-12-23"


def outcome(clock, prices, day, side):
    """Measure a fresh loss from the next close, not from a peak preceding it."""
    i = clock.positions[day]
    risk = side == "defense"
    horizon = 60 if risk else 120
    start = clock.days[i + 1] if i + 1 < len(clock.days) else None
    w = clock.window(start, horizon, prices)
    result = dict(start=start, due=w["due"], status=w["status"])
    if w["status"] != "complete":
        return result
    dates = clock.days[i + 1 : i + 2 + horizon]
    path = [prices[d] for d in dates]
    previous = clock.days[max(i - 20, 0) : i + 1]
    if len(previous) == 21 and all(d in prices for d in previous):
        result["prior_return"] = prices[day] / prices[previous[0]] - 1
    low = min(path) / path[0] - 1
    result.update(price_change_pct=w["return_pct"], low_pct=round(low * 100, 4))
    if risk:
        past = clock.days[max(i - 59, 0) : i + 1]
        if len(past) != 60 or not all(d in prices for d in past):
            return dict(result, status="history_missing")
        peak = max(prices[d] for d in past)
        late = min(prices[day], path[0]) <= peak * 0.90
        breach = next((j for j, p in enumerate(path) if p <= path[0] * 0.90), None)
        result.update(
            late=late,
            event=breach is not None,
            lead_sessions=breach,
            breach=dates[breach] if breach is not None else None,
        )
    else:
        # Same available cash, six equal payments, zero interest, no selling.
        split = mean(path[-1] / path[j] for j in range(0, 120, 20))
        gap = path[-1] / path[0] - split
        result.update(
            event=gap > 1e-12 and path[-1] > path[0], versus_split_pct=round(100 * gap, 4)
        )
    return result


def evaluate(rows, clock, prices, side, baseline):
    """Do not turn missing, backdated, conflicting or continuing states into new alerts."""
    counts = Counter(t["first_later_close"] for t in rows)
    result = []
    prior = {}
    for r in sorted(rows, key=lambda x: x["day"]):
        d = r["day"]
        i = clock.positions[d]
        nxt = r["first_later_close"]
        if r["flags"] or (nxt and (counts[nxt] > 1 or clock.positions[nxt] != i + 1)):
            continue
        prev = prior.get(i - 1)
        prior[i] = r["lit"]
        state = (
            "off"
            if not r["lit"]
            else "unknown"
            if prev is None
            else "continued"
            if prev
            else "first"
        )
        if d >= baseline:
            result.append(
                dict(
                    day=d,
                    state=state,
                    source_day=r["signal_date"],
                    **outcome(clock, prices, d, side),
                )
            )
    return result


def summarize(rows):
    """Show origin errors and coalesced events separately; no precision claims.

    Random expectation uses the same number of firsts among eligible origins.
    An event can span many overlapping origins. Never sum counts across signals.
    """
    completed = [r for r in rows if r["status"] == "complete"]
    usable = [r for r in completed if r["state"] != "unknown" and not r.get("late")]
    firsts = [r for r in usable if r["state"] == "first"]
    correct = [r for r in firsts if r["event"]]
    leads = [r["lead_sessions"] for r in correct if r.get("lead_sessions")]
    gaps = [r["versus_split_pct"] for r in firsts if "versus_split_pct" in r]
    events = [r for r in usable if r["event"]]
    # Distinct firsts can still share a price path. Display a second estimate
    # using strictly disjoint windows, and show the cost of the best episode.
    disjoint = []
    for r in firsts:
        if not disjoint or disjoint[-1]["due"] < r["start"]:
            disjoint.append(r)
    split_gaps = sorted(r["versus_split_pct"] for r in disjoint if "versus_split_pct" in r)
    # Retrospective same-count ranking on common origins, never a trading rule.
    paired = [r for r in usable if "prior_return" in r]
    alerts = [r for r in paired if r["state"] == "first"]
    simple = sorted(paired, key=lambda r: (r["prior_return"], r["day"]))[: len(alerts)]
    baseline_hits = sum(r["event"] for r in simple)
    observed_hits = sum(r["event"] for r in alerts)
    simple_leads = [r["lead_sessions"] for r in simple if r.get("lead_sessions")]
    paired_leads = [r["lead_sessions"] for r in alerts if r.get("lead_sessions")]
    episodes = []
    for r in events:
        # First breach ends the risk interval. Opportunity needs the whole horizon.
        end = r.get("breach") or r["due"]
        if not episodes or episodes[-1]["through"] < r["start"]:
            episodes.append(dict(through=end, first=None, low_pct=r["low_pct"]))
        e = episodes[-1]
        e["through"] = max(end, e["through"])
        e["low_pct"] = min(e["low_pct"], r["low_pct"])
        if r["state"] == "first" and not e["first"]:
            e["first"] = r["day"]
    missed = [e for e in episodes if not e["first"]]
    return dict(
        firsts=len(firsts),
        hit=len(correct),
        false=len(firsts) - len(correct),
        missed_starts=len(events) - len(correct),
        comparable=len(usable),
        episodes=len(episodes),
        missed_episodes=len(missed),
        separate_firsts=len(disjoint),
        separate_hits=sum(r["event"] for r in disjoint),
        separate_mean_gap_ex_best_pct=round(mean(split_gaps[:-1]), 4)
        if len(split_gaps) > 1
        else None,
        biggest_missed_split_gain_pct=max(
            (
                r["versus_split_pct"]
                for r in events
                if r["state"] != "first" and "versus_split_pct" in r
            ),
            default=None,
        ),
        worst_missed_pct=min((e["low_pct"] for e in missed), default=None),
        same_count=dict(
            eligible=len(paired),
            count=len(alerts),
            first_hits=observed_hits,
            simple_median_lead=median(simple_leads) if simple_leads else None,
            observed_median_lead=median(paired_leads) if paired_leads else None,
            simple_hits=baseline_hits,
            extra_hits=observed_hits - baseline_hits if alerts else None,
        ),
        random_expected_hits=round(len(firsts) * len(events) / len(usable), 3) if usable else None,
        median_lead_sessions=median(leads) if leads else None,
        median_vs_split_pct=median(gaps) if gaps else None,
        worst_after_first_pct=min((r["low_pct"] for r in firsts), default=None),
        late_firsts=sum(r["state"] == "first" and r.get("late", False) for r in completed),
        continued=sum(r["state"] == "continued" for r in rows),
        pending=sum(r["status"] == "waiting" for r in rows),
        calendar_pending=sum(r["status"] == "calendar_unavailable" for r in rows),
        unverified=sum(r["status"] in {"missing_quote", "history_missing"} for r in rows),
    )


def review(cache, now, markets=("cn", "us"), *, details=False):
    from lei_signal.market_context.signal_forward_tracker import SIGNAL_TAXONOMY

    data = read_local(cache, now, include_quotes=True)
    result = dict(
        cut=START,
        markets={},
        signals={},
        research_only=True,
        gaps=[],
        plan_comparison="not_evaluated",
        delivery="not_verified",
    )
    for market in markets:
        summary = data["summary"][market.upper()]
        label = "国内" if market == "cn" else "美国"
        if not summary.get("as_of"):
            result["gaps"].append(label + "交易日历待核，不能按普通工作日计算。")
            continue
        clock = MarketClock(market.upper(), now)
        names = [k for k in SIGNAL_TAXONOMY if k.startswith(market + "-")]
        latest = summary["as_of"]
        if len(names) != summary["signals"]:
            raise ValueError("指标与市场清单不符")
        current, changes = 0, []
        for k in names:
            spec = SIGNAL_TAXONOMY[k]
            side = spec["signal_side"]
            rows = [r for r in data["rows"] if r["signal"] == k]
            valid = evaluate(
                rows, clock, data["quotes"].get(spec["benchmark_key"], {}), side, data["baseline"]
            )
            frozen = [r for r in valid if r["day"] >= START]
            latest_row = valid[-1] if valid and valid[-1]["day"] == latest else None
            if latest_row:
                current += 1
            recent = [
                r["day"] for r in valid if r["state"] == "first" and r["day"] in clock.complete[-5:]
            ]
            changes.extend((d, k) for d in recent)
            result["signals"][k] = dict(
                benchmark=spec["benchmark_name"],
                side=side,
                latest=latest_row,
                first_in_five=recent,
                score=summarize(frozen),
                no_record=len(data["coverage"][k]["no_record"]),
                recent_missing=sum(
                    d not in {row["day"] for row in valid[-5:]} for d in clock.complete[-5:]
                ),
                excluded=len(rows) - len(valid),
                **({"origins": valid} if details else {}),
            )
        if any(result["signals"][k]["recent_missing"] for k in names):
            result["gaps"].append(label + "最近五个交易日有记录缺失或日期待核，首报可能漏记。")
        if current < len(names):
            result["gaps"].append(
                f"{label}最近收盘有{len(names) - current}项缺记录或待核，不能视为没有风险或机会。"
            )
        if summary["checked"]["60"]["unknown_due"]:
            result["gaps"].append(label + "部分到期日尚无核实过的跨年交易日历。")
        result["markets"][market] = dict(
            through=latest,
            recorded=summary["entries"],
            current=current,
            both_states=len(summary["both_states_checked"]),
            firsts=sorted(changes),
            count=len(names),
            mature_20=summary["checked"]["20"]["complete_starts"],
            next_20=summary["checked"]["20"]["first_due"],
        )
    return result
