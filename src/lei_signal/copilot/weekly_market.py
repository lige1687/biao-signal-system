"""Dated public weekly observations. No account, forecast, score or research result."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from math import isfinite
from pathlib import Path

import pandas as pd

from lei_signal.data.cache import ParquetCache
from lei_signal.market_context import breadth_sample, weekly_participation
from lei_signal.market_context.breadth_count import matches_observed_count
from lei_signal.market_context.observation_sessions import ZONES, MarketClock, daily_rows

MARKETS = {"cn": ("000300.SS", "沪深300", "沪深北"), "us": ("^GSPC", "标普500", "标普500登记样本")}
_ERRORS = (
    ValueError,
    TypeError,
    LookupError,
    OSError,
    OverflowError,
    AttributeError,
    RecursionError,
)
_PROVIDERS = {
    "tencent": "腾讯财经",
    "sina": "新浪财经",
    "eastmoney": "东方财富",
    "yahoo_v8": "雅虎财经",
    "yahoo_v8+tencent_rt": "雅虎财经和腾讯行情",
    "yahoo": "雅虎财经",
    "yfinance": "雅虎财经",
}


def week_window(market: str, now: datetime) -> dict:
    clock = MarketClock(market.upper(), now)
    dates, full = weekly_participation.anchors(market, clock.latest)
    end = date.fromisoformat(dates[-1])
    shanghai = now.astimezone(ZONES["CN"]).date()
    previous = end < shanghai - timedelta(days=shanghai.weekday())
    return {"dates": dates, "full_week": full, "before_first_close": previous}


def selected_prices(frame: pd.DataFrame, column: str, dates: list[str]) -> list[float]:
    frame = daily_rows(frame)
    if not frame.index.is_monotonic_increasing:
        raise ValueError("行情顺序不符")
    series = frame.loc[pd.to_datetime(dates), column]
    if (
        not pd.api.types.is_numeric_dtype(series)
        or pd.api.types.is_bool_dtype(series)
        or not all(isfinite(v) and v > 0 for v in series)
    ):
        raise ValueError("缺少同口径收盘")
    return [float(v) for v in series]


def price_change(closes: list[float]) -> dict:
    a, b, c = closes
    return {
        "closes": closes,
        "previous_pct": round(100 * (b / a - 1), 4),
        "current_pct": round(100 * (c / b - 1), 4),
    }


def _cache_index(cache: Path, market: str, dates: list[str], now: datetime):
    symbol = MARKETS[market][0]
    if not cache.is_dir():
        return None
    store = ParquetCache(cache)
    meta = store.read_meta(symbol)
    if (
        not meta
        or meta.get("symbol") != symbol
        or meta.get("kind") != "bars"
        or meta.get("provider") not in _PROVIDERS
    ):
        return None
    fetched = datetime.fromisoformat(meta["fetched_at"])
    if (
        not fetched.tzinfo
        or fetched > now
        or MarketClock(market.upper(), fetched).latest != dates[-1]
    ):
        return None
    frame = store.read(symbol, required_columns=("close",))
    if (
        frame is None
        or store.read_meta(symbol) != meta
        or len(frame) != meta["rows"]
        or str(frame.index[-1]) != meta["last_date"]
        or frame.index[-1] != pd.Timestamp(dates[-1])
    ):
        return None
    if "quote_identity" in frame.attrs and store.instrument_type(frame, symbol) != "INDEX":
        return None
    return selected_prices(frame, "close", dates), _PROVIDERS[meta["provider"]]


def _index(market, cache, dates, now, sample):
    try:
        cached = _cache_index(cache, market, dates, now)
    except _ERRORS:
        cached = None
    confirmed = None
    if market == "cn":
        try:
            source = cache / "cn_macro_credit_liquidity" / "cn_style_indices.parquet"
            if (
                source.is_file()
                and not source.is_symlink()
                and source.stat().st_mtime <= now.timestamp()
            ):
                frame = daily_rows(pd.read_parquet(source))
                if frame.index.max() == pd.Timestamp(dates[-1]):
                    confirmed = selected_prices(frame, "sh000300", dates), "本机沪深300收盘记录"
        except _ERRORS:
            pass
    elif sample and sample.get("index_closes"):
        confirmed = sample["index_closes"], "雅虎财经"
    # One feed publishes rounded hundredths. A larger discrepancy needs review.
    if (
        cached
        and confirmed
        and any(abs(x - y) > 0.0051 for x, y in zip(cached[0], confirmed[0], strict=True))
    ):
        return None, "两份指数收盘价不一致"
    source = cached or confirmed
    if not source:
        return None, "指数收盘日期或来源未核齐"
    return {**price_change(source[0]), "source_cn": source[1]}, None


def _breadth(row, key, precision, window="50"):
    value = row[key]
    if type(value) not in {float, int} or not 0 <= value <= 100:
        raise ValueError("均线比例有误")
    if "sample_counts" in row:
        sample = row["sample_counts"]
        if not matches_observed_count(
            value,
            sample["eligible"][window],
            sample["universe_count"],
            precision,
            sample["above"][window],
        ):
            raise ValueError("均线家数与比例不一致")
    return value


def _history(market, cache, window, now):
    dates = window["dates"]
    target, content, last = breadth_sample.installed_history(market, cache)
    if target.is_symlink() or target.stat().st_mtime > now.timestamp():
        raise ValueError("样本待核")
    if last["date"] != dates[-1]:
        return None, None, None, ["股票统计未对应本次收盘"]
    rows = json.loads(content)
    # Never deduplicate two contradictory readings or substitute a nearby day.
    tail = rows[-22:]
    days = [r["date"] for r in tail]
    if days != sorted(set(days)) or days[-1] != dates[-1]:
        raise ValueError("股票统计日期不唯一")
    by_date = {r["date"]: r for r in tail}
    prior, saved = None, None
    if dates[1] in by_date:
        saved = weekly_participation.read_sample(cache, market, by_date[dates[1]], now, names=True)
    sample = weekly_participation.read_sample(
        cache, market, last, now, fixed_list=(saved or {}).get("members")
    )
    if saved and sample:
        common = sample.get("held_list", sample)
        same = saved["common_sha256"] == common["common_sha256"]
        prior = {
            "prior_up": saved["current"]["up"],
            "prior_common": saved["common"],
            "prior_middle_pct": saved["current"]["middle_pct"],
            "same_comparable_stocks": same,
            "same_list": saved["sample_sha256"] == sample["sample_sha256"],
            "collected_at": saved["collected_at"],
        }
        if same and window["full_week"] and saved["full_week"]:
            original = saved["current"]["middle_pct"]
            latest = common["current"]["middle_pct"]
            if saved["current"] != common["previous"] or (
                saved["current_returns"] != common["previous_returns"]
            ):
                prior["review"] = "revised"
            elif original and latest:
                prior["review"] = "continued" if (original > 0) == (latest > 0) else "reversed"
            else:
                prior["review"] = "flat"
    issues = [] if sample else ["三次收盘的逐只涨跌尚未核齐"]
    _, key, precision, scope = breadth_sample.SCOPES[market]
    try:
        values = [_breadth(by_date[d], key, precision) for d in dates[1:]]
        counts = last.get("sample_counts") or {}
        breadth = {
            "previous_pct": values[0],
            "current_pct": values[1],
            "scope_cn": scope,
            "above": counts.get("above", {}).get("50"),
            "eligible": counts.get("eligible", {}).get("50"),
        }
        # These are three populations of eligible securities, not three independent
        # signals. Keep the existing 50-day read usable if another horizon fails.
        if counts:
            try:
                levels = {}
                for horizon in ("20", "50", "200"):
                    column = key.replace("50", horizon)
                    levels[horizon] = {
                        "pct": _breadth(last, column, precision, horizon),
                        "above": counts["above"][horizon],
                        "eligible": counts["eligible"][horizon],
                    }
                if (
                    levels["20"]["eligible"]
                    >= levels["50"]["eligible"]
                    >= levels["200"]["eligible"]
                ):
                    breadth["levels"] = levels
            except _ERRORS:
                pass
    except _ERRORS:
        issues.append("两次站上50日均价的比例待核")
        breadth = None
    return sample, prior, breadth, issues


def read_market_week(market: str, cache: Path, now: datetime) -> dict:
    symbol, label, pool = MARKETS[market]
    base = {
        "market": market,
        "index_cn": label,
        "symbol": symbol,
        "pool_cn": pool,
        "index": None,
        "breadth": None,
        "advancers": None,
        "prior_observation": None,
    }
    try:
        window = week_window(market, now)
    except _ERRORS:
        return {**base, "status": "missing", "gaps": ["相邻交易周日历待核"]}
    try:
        sample, prior, breadth, gaps = _history(market, cache, window, now)
    except _ERRORS:
        sample, prior, breadth, gaps = None, None, None, ["未核到对应日期的股票统计"]
    index, issue = _index(market, cache, window["dates"], now, sample)
    if issue:
        gaps.append(issue)
    status = "complete" if not gaps else ("partial" if index or sample or breadth else "missing")
    return {
        **base,
        **window,
        "index": index,
        "breadth": breadth,
        "advancers": sample,
        "prior_observation": prior,
        "gaps": gaps,
        "status": status,
    }
