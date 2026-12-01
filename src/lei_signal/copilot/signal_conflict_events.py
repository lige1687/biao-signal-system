"""Historical event windows for comparing two signals on the same trading calendar."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def event_windows(asset_prices: pd.Series, states: pd.Series, *, horizon: int) -> pd.DataFrame:
    """Record daily windows on the target's full session index, including missing closes.

    The first known day after a gap or at the start of the calendar is left-censored. A
    new episode requires an observed change from another state on the previous session.
    """
    if horizon < 1:
        raise ValueError("horizon must be positive")
    prices = pd.to_numeric(asset_prices, errors="coerce").sort_index()
    if prices.index.has_duplicates or states.index.has_duplicates:
        raise ValueError("session indexes must be unique")
    prices = prices.where(np.isfinite(prices) & (prices > 0))
    state = states.reindex(prices.index).astype("string")
    sessions = prices.index.to_series()
    previous = state.shift()
    entry = prices.shift(-1)
    exit_session = sessions.shift(-(horizon + 1))
    final = prices.shift(-(horizon + 1))
    low = prices.rolling(horizon + 1).min().shift(-(horizon + 1))
    forward_return = (final / entry - 1.0) * 100.0
    further_drop = (low / entry - 1.0) * 100.0
    complete_path = low.notna() & np.isfinite(forward_return) & np.isfinite(further_drop)
    return pd.DataFrame({
        "state": state,
        "position": np.arange(len(prices)),
        "episode_start": previous.notna() & state.ne(previous).fillna(False),
        "left_censored": previous.isna() & state.notna(),
        "entry_session": sessions.shift(-1),
        "exit_session": exit_session,
        "mature": exit_session.notna(),
        "return_pct": forward_return.where(complete_path),
        "further_drop_pct": further_drop.where(complete_path),
    }, index=prices.index)


def nonoverlapping_windows(windows: pd.DataFrame, *, horizon: int, cooldown_days: int = 0) -> pd.DataFrame:
    """Keep the earliest valid start, then skip windows sharing any session with it."""
    gap = max(horizon + 1, cooldown_days)
    eligible = windows.loc[windows["episode_start"] & windows["return_pct"].notna()]
    accepted = []
    next_position = 0
    for i, position in enumerate(eligible["position"]):
        if position >= next_position:
            accepted.append(i)
            next_position = position + gap
    return eligible.iloc[accepted]


def _result_stats(selected: pd.DataFrame) -> dict[str, float | None]:
    if selected.empty:
        return dict.fromkeys((
            "episode_mean_pct", "episode_median_pct", "episode_win_rate_pct", "episode_median_max_dd_pct",
        ))
    returns = selected["return_pct"]
    return {
        "episode_mean_pct": round(float(returns.mean()), 2),
        "episode_median_pct": round(float(returns.median()), 2),
        "episode_win_rate_pct": round(float((returns > 0).mean() * 100), 1),
        "episode_median_max_dd_pct": round(float(selected["further_drop_pct"].median()), 2),
    }


def summarize_state_windows(
    windows: pd.DataFrame, *, horizon: int, cooldown_days: int = 0,
) -> dict[str, Any]:
    """Give separate day, observed-start, complete, and disjoint-window counts for one state."""
    starts = windows.loc[windows["episode_start"]]
    selected = nonoverlapping_windows(windows, horizon=horizon, cooldown_days=cooldown_days)
    daily = windows["return_pct"].dropna()
    return {
        "days": len(windows),
        "left_censored_segments": int(windows["left_censored"].sum()),
        "episode_starts": len(starts),
        "mature_episodes": int(starts["mature"].sum()),
        "valid_episodes": int(starts["return_pct"].notna().sum()),
        "nonoverlapping_episodes": len(selected),
        "event_trigger_dates": [str(session)[:10] for session in selected.index],
        **_result_stats(selected),
        "all_days_valid_windows": len(daily),
        "all_days_mean_pct": round(float(daily.mean()), 2) if len(daily) else None,
    }


def evaluate_two_signal_conflict_2x2(
    asset_prices: pd.Series,
    sig_a: pd.Series,
    sig_b: pd.Series,
    *,
    label_a: str = "机会信号",
    label_b: str = "风险信号",
    horizon: int = 60,
    cooldown_days: int = 20,
    min_episodes: int = 5,
) -> dict[str, Any]:
    """Describe four states using next-session entry and disjoint return windows.

    A common chronological selection keeps comparison windows disjoint even across
    states. Passing the coverage floor only permits a descriptive comparison.
    """
    if cooldown_days < 0 or min_episodes < 1:
        raise ValueError("cooldown_days must be nonnegative and min_episodes must be positive")
    idx = asset_prices.index
    if sig_a.index.has_duplicates or sig_b.index.has_duplicates:
        raise ValueError("signal session indexes must be unique")
    a, b = (signal.where(signal.isin((True, False))).astype("boolean").reindex(idx) for signal in (sig_a, sig_b))
    states = {
        "A1_B0": (a & ~b, f"{label_a}出现，{label_b}未出现"),
        "A1_B1": (a & b, f"{label_a}与{label_b}同时出现"),
        "A0_B1": (~a & b, f"{label_a}未出现，{label_b}单独出现"),
        "A0_B0": (~a & ~b, f"{label_a}与{label_b}均未出现"),
    }
    state = pd.Series(pd.NA, index=idx, dtype="string")
    for code, (mask, _) in states.items():
        state.loc[mask.fillna(False)] = code
    windows = event_windows(asset_prices, state, horizon=horizon)
    common = nonoverlapping_windows(windows, horizon=horizon, cooldown_days=cooldown_days)

    quadrants = {}
    for code, (_, description) in states.items():
        own = summarize_state_windows(windows.loc[windows["state"].eq(code)], horizon=horizon, cooldown_days=cooldown_days)
        compared = common.loc[common["state"].eq(code)]
        quadrants[code] = {
            "desc_cn": description,
            **own,
            "independent_episodes": own["nonoverlapping_episodes"],  # Legacy field for existing readers.
            "comparison_nonoverlapping_episodes": len(compared),
            "comparison": _result_stats(compared),
        }

    enough = all(q["comparison_nonoverlapping_episodes"] >= min_episodes for q in quadrants.values())
    return {
        "horizon_days": horizon,
        "cooldown_days": cooldown_days,
        "min_episodes": min_episodes,
        "label_a": label_a,
        "label_b": label_b,
        "unknown_signal_days": int(state.isna().sum()),
        "quadrants": quadrants,
        "outcome": "HISTORICAL_DIFFERENCE_ONLY" if enough else "INSUFFICIENT_SAMPLE",
        "outcome_cn": (
            "四组均有走完且互不重叠的收益窗口，可比较历史表现，增量预警仍待另行验证。"
            if enough
            else f"证据不足。四组各需至少 {min_episodes} 个走完且互不重叠的收益窗口才做对照。"
        ),
        "boundary_note_cn": (
            "同一信号组合每段只取首日，次日收盘起算。缺信号的日子留空，缺收盘价的收益窗口排除。"
            "每组统计单独避开重叠，组间对照再按时间先后统一避开重叠。窗口不重叠仍可能受同一轮行情影响。"
        ),
    }
