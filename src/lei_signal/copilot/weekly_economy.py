"""Point-in-time guards on the already collected public releases for this review.

This is a current read, not a historical replay. No stock positions, network
requests or changes to the published files, permissions or collection schedule.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from math import isfinite

from lei_signal.market_context.observation_sessions import ZONES, MarketClock
from lei_signal.public_events import data_root
from lei_signal.public_events.authority_sources import US_HY_SPREAD_INDEX
from lei_signal.public_events.economic_releases import INDEX
from lei_signal.public_events.macro_ai_sources import DOL_CLAIMS_INDEX
from lei_signal.public_events.policy_sources import (
    CN_MARGIN_INDEX,
    CN_MARGIN_PUBLIC_URL,
    SZSE_MARGIN_PUBLIC_URL,
)
from lei_signal.public_events.publisher_news import subscriptions

from .weekly_chip_release import _ERRORS, _prior_month, public_snapshot
from .weekly_manufacturing import _original
from .weekly_market import _cache_index
from .weekly_survey import survey

_MARGIN = "cn-exchange-margin-daily"
_CREDIT = "s-pbc-nbs-official"
_CONSUMPTION = "bea-personal-outlays"
_CLAIMS = "us-dol-weekly-claims"
_SPREAD = "us-hy-credit-spread"
_FRED = "https://fred.stlouisfed.org/series/"
_CN_REPORT = re.compile(
    r"https://www\.pbc\.gov\.cn/diaochatongjisi/116219/116225/([0-9]{8})[0-9]+/index\.html"
)
_US_REPORT = re.compile(
    r"https://www\.bea\.gov/news/(\d{4})/personal-income-and-outlays-([a-z]+-\d{4})"
)


def _number(x):
    if type(x) not in {float, int} or not isfinite(x):
        raise ValueError("数值待核")
    return x


def _measure(facts, name, unit):
    (row,) = [m for m in facts["measures"] if m["name"] == name]
    if row["unit"] != unit:
        raise ValueError("单位不符")
    return _number(row["value"]), _number(row["previous"])


def _source(key, feed, sources, enabled, generated):
    row = sources[key]
    checked = datetime.fromisoformat(row["checked_at"])
    valid = row["status"] == "complete" and row["invalid"] == 0
    if key == _MARGIN and row["status"] == "partial" and row["invalid"] == 1:
        # This case still needs a complete paired history and an explicit lag
        # before any historical comparison is allowed; see _margin.
        valid = True
    if (
        enabled[key]["feed_url"] != feed
        or row["feed_url"] != feed
        or not valid
        or row["last_success_at"] != row["checked_at"]
        or not checked.tzinfo
        or not generated - timedelta(days=1) < checked <= generated
        or not re.fullmatch("[a-f0-9]{64}", row["feed_sha256"])
    ):
        raise ValueError("本期收集未核齐")
    return row["latest_release"], checked


def _monthly(key, series, sources, enabled, root, generated, now):
    feed = INDEX[series]
    _, checked = _source(key, feed, sources, enabled, generated)
    meta, facts = _original(root, sources, generated, now, key, feed)
    zone = ZONES["CN" if key == _CREDIT else "US"]
    day = now.astimezone(zone).date()
    recent = _prior_month(day)
    if (
        enabled[key]["economic_series"] != series
        or meta["period"] not in {recent, _prior_month(date.fromisoformat(recent + "-01"))}
        or date.fromisoformat(meta["released"]) > checked.astimezone(zone).date()
        or not re.fullmatch("[0-9a-f]{64}", facts["original_sha256"])
        or facts.get("date_basis")
        or meta["background_only"]
    ):
        raise ValueError("月报的时间或原件未核实")
    if key == _CREDIT:
        current = _CN_REPORT.fullmatch(meta["url"])
        previous = _CN_REPORT.fullmatch(facts["comparison_url"])
        if (
            not current
            or not previous
            or current[1] != meta["released"].replace("-", "")
            or _prior_month(datetime.strptime(previous[1], "%Y%m%d").date())
            != meta["previous_period"]
        ):
            raise ValueError("两期融资报告日期不对应")
        names = {"financing": "社会融资规模存量", "loans": "对实体经济发放的人民币贷款余额"}
        base = "月末余额比上年同月"
    else:
        doc = _US_REPORT.fullmatch(meta["url"])
        if (
            not doc
            or doc[1] != meta["released"][:4]
            or meta["url"] != facts["comparison_url"]
            or datetime.strptime(doc[2], "%B-%Y").strftime("%Y-%m") != meta["period"]
        ):
            raise ValueError("消费报告与月份不对应")
        names = {"real_spending": "扣除物价后的个人消费", "prices": "个人消费价格"}
        base = "较上月，采用同一版表的一位小数"
    out = {}
    for field, name in names.items():
        current, previous = _measure(facts, name, "%")
        if min(current, previous) < -100 or any(
            m.get("basis") != base for m in facts["measures"] if m["name"] == name
        ):
            raise ValueError("月度数据的比较口径待核")
        out[field] = {"previous": previous, "current": current}
    return {
        **meta,
        "sha256": facts["original_sha256"],
        "comparison_url": facts["comparison_url"],
        **out,
    }


def _series(cache, key, unit, now):
    path = cache / "us_macro_live.json"
    if (
        path.is_symlink()
        or path.stat().st_size > 5_000_000
        or path.stat().st_mtime > now.timestamp()
    ):
        raise ValueError("本地记录时间或大小待核")
    group = json.loads(path.read_bytes())
    updated = datetime.fromisoformat(group["updated_at"])
    series = group["series"][key]
    (latest,) = [r for r in group["items"] if r["key"] == key]
    days = series["dates"]
    if (
        not updated.tzinfo
        or updated > now
        or now - updated > timedelta(days=7)
        or days != sorted(set(days))
        or series["unit"] != unit
        or latest["date"] != days[-1]
        or _number(latest["value"]) != series["values"][-1]
        or date.fromisoformat(days[-1]) > updated.astimezone(ZONES["US"]).date()
    ):
        raise ValueError("公开序列的时间或单位不一致")
    return dict(zip(days, series["values"], strict=True)), updated.isoformat()


def _labor(sources, enabled, generated, cache, now):
    release, checked = _source(_CLAIMS, DOL_CLAIMS_INDEX, sources, enabled, generated)
    facts = release["facts"]
    period, published = date.fromisoformat(facts["period"]), date.fromisoformat(release["date"])
    today = now.astimezone(ZONES["US"]).date()
    if (
        release["url"] != DOL_CLAIMS_INDEX
        or period.weekday() != 5
        or not 1 <= (published - period).days <= 7
        or not 0 <= (today - published).days <= 8
        or published > checked.astimezone(ZONES["US"]).date()
    ):
        raise ValueError("初请失业救济的统计周或发布日待核")
    current, prior = _measure(facts, "美国初请失业金人数", "万人")
    (average,) = [m for m in facts["measures"] if m["name"] == "四周移动平均"]
    rows, updated = _series(cache, "icwa", "人", now)
    last_week = (period - timedelta(days=7)).isoformat()
    avg, prior_avg = _number(rows[str(period)]), _number(rows[last_week])
    if (
        average["unit"] != "万人"
        or min(current, prior, avg, prior_avg) <= 0
        or max(rows) != str(period)
        or round(avg / 10000, 2) != _number(average["value"])
    ):
        raise ValueError("四周平均与劳工部公告不一致")
    return dict(
        period=str(period),
        previous_period=last_week,
        released=str(published),
        url=release["url"],
        comparison_url=_FRED + "IC4WSA",
        checked_at=checked.isoformat(),
        updated_at=updated,
        claims=round(current * 10000),
        prior_claims=round(prior * 10000),
        average=avg,
        prior_average=prior_avg,
    )


def _aligned_price(week, cache, now, end):
    start, close = week["dates"][-2:]
    clock = MarketClock(week["market"].upper(), now)
    if (
        not start < end <= close == clock.latest
        or clock.positions[close] - clock.positions[end] > 1
    ):
        raise ValueError("共同收盘日尚未核到")
    index = week["index"]
    if not index:
        raise ValueError("股指收盘未核到")
    if end == close:
        prices = index["closes"][-2:]
        source = index["source_cn"]
    else:
        dates = [start, end, close]
        prices, source = _cache_index(cache, week["market"], dates, now)
        if any(abs(a - b) > 0.0051 for a, b in zip(prices[::2], index["closes"][-2:], strict=True)):
            raise ValueError("股指两次读取的价格不一致")
        prices = prices[:2]
    return prices, source


def _margin(sources, enabled, generated, cache, now, week):
    release, checked = _source(_MARGIN, CN_MARGIN_INDEX, sources, enabled, generated)
    official = sources[_MARGIN]
    f = release["facts"]
    end = f["period"]
    start, close = week["dates"][-2:]
    clock = MarketClock("CN", now)
    incomplete = official["status"] == "partial"
    if (
        release["url"] != CN_MARGIN_PUBLIC_URL
        or f["szse_url"] != SZSE_MARGIN_PUBLIC_URL
        or end != release["date"]
        or end != official["latest_listed"]
        or MarketClock("CN", checked).latest < end
        or f.get("calendar_checked") is False
        or (incomplete and (end >= close or f.get("missing_trade_dates", [close]) != [close]))
    ):
        raise ValueError("沪深两市与指数的日期不一致")
    prices, source = _aligned_price(week, cache, now, end)
    history = f["history"]
    days = [r["date"] for r in history]
    if (
        days != clock.days[clock.positions[days[0]] : clock.positions[end] + 1]
        or len(days) > 6
        or len(days) != official["listed"]
        or start not in days
        or f["previous_period"] != days[-2]
    ):
        raise ValueError("融资余额缺少相邻交易日")
    totals = {}
    for row in history:
        sh, sz, total = (_number(row[k]) for k in ("sse_rzye_yi", "szse_rzye_yi", "total_rzye_yi"))
        if min(sh, sz) <= 0 or round(sh + sz, 2) != total:
            raise ValueError("两市余额合计不一致")
        totals[row["date"]] = total
    current, prior = _measure(f, "沪深两市融资余额", "亿元")
    if current != totals[end] or prior != totals[days[-2]]:
        raise ValueError("融资余额与两市原表不一致")
    return dict(
        period=end,
        previous_period=start,
        url=CN_MARGIN_PUBLIC_URL,
        comparison_url=SZSE_MARGIN_PUBLIC_URL,
        checked_at=checked.isoformat(),
        stock_source=source,
        stock_last=close,
        closes=prices,
        source_status=official["status"],
        total_yi=totals[end],
        prior_yi=totals[start],
        change_yi=round(totals[end] - totals[start], 2),
        index_change_pct=round((prices[1] / prices[0] - 1) * 100, 4),
    )


def _risk(sources, enabled, generated, cache, now, week):
    release, checked = _source(_SPREAD, US_HY_SPREAD_INDEX, sources, enabled, generated)
    facts = release["facts"]
    clock = MarketClock("US", now)
    start, close = week["dates"][-2:]
    end = facts["period"]
    # The publisher's comparison uses five observations and its 'previous'
    # quote is *yesterday*. Neither is necessarily the previous equity Friday.
    rows, updated = _series(cache, "hy_oas", "%", now)
    last, _ = _measure(facts, "美国高收益企业债信用利差", "%")
    if (
        release["url"] != _FRED + "BAMLH0A0HYM2"
        or release["date"] != end
        or not start < end <= close
        or close != clock.latest
        or end != max(rows)
        or clock.positions[close] - clock.positions[end] > 1
        or MarketClock("US", checked).latest < end
        or MarketClock("US", datetime.fromisoformat(updated)).latest < end
        or last != _number(rows[end])
        or min(last, _number(rows[start])) <= 0
    ):
        raise ValueError("缺同一段的债券与股票收盘")
    prices, source = _aligned_price(week, cache, now, end)
    return dict(
        period=end,
        previous_period=start,
        url=release["url"],
        checked_at=checked.isoformat(),
        updated_at=updated,
        stock_source=source,
        stock_last=close,
        closes=prices,
        spread=last,
        prior_spread=rows[start],
        index_change_pct=round((prices[1] / prices[0] - 1) * 100, 4),
    )


def read_context(weeks, cache, now, *, live):
    """Each independent source fails closed. A fixture never reaches the user's public store."""
    from contextlib import suppress

    root = data_root() if live else cache / "weekly-public-events"
    result = {}
    try:
        bundle, generated = public_snapshot(root / "public" / "weekly.json", now)
        if bundle["as_of"] != generated.astimezone(
            ZONES["CN"]
        ).date().isoformat() or now - generated > timedelta(days=2):
            return result
        sources = bundle["publisher_news"]["sources"]
        enabled = subscriptions()[0]
    except _ERRORS:
        return result
    for week in weeks:
        if week["market"] == "cn":
            with suppress(*_ERRORS):
                result["margin"] = _margin(sources, enabled, generated, cache, now, week)
            with suppress(*_ERRORS):
                result["survey"] = survey(root, bundle, generated)
            with suppress(*_ERRORS):
                result["credit"] = _monthly(
                    _CREDIT, "cn_credit", sources, enabled, root, generated, now
                )
        else:
            with suppress(*_ERRORS):
                result["risk"] = _risk(sources, enabled, generated, cache, now, week)
            with suppress(*_ERRORS):
                result["labor"] = _labor(sources, enabled, generated, cache, now)
            with suppress(*_ERRORS):
                result["consumption"] = _monthly(
                    _CONSUMPTION, "us_consumption", sources, enabled, root, generated, now
                )
    return result
