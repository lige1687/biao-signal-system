"""Separate the weekly change in quoted chip assets from issuer and industry months."""

from __future__ import annotations

import contextlib
from datetime import date, datetime
from pathlib import Path

from . import semiconductor_brief as sector
from .weekly_chip_release import company_release
from .weekly_manufacturing import industry_context
from .weekly_market import _ERRORS, price_change, selected_prices, week_window


def _price(market, now):
    window = week_window(market, now)
    dates = window["dates"]
    if market == "cn":
        series, source = sector._domestic_closes(date.fromisoformat(dates[-1]))
        name = "国内半导体场内基金（512480）"
        source_cn = sector_source(source)
    else:
        series = sector._us_closes()
        name = "美国费城半导体指数"
        source_cn = "费城半导体指数收盘记录"
    values = selected_prices(series.to_frame("close"), "close", dates)
    return {
        **window,
        "market": market,
        "name_cn": name,
        "source_cn": source_cn,
        **price_change(values),
    }


def sector_source(source):
    from .sector_evidence import _CN_PRICE_SOURCES

    return _CN_PRICE_SOURCES.get(source, "本机已核对的基金收盘记录")


def _monthly(markets, now):
    latest, issues = {}, {}
    sector._monthly_capacity(latest, issues)
    brief = sector.build_sector_brief(
        {"latest": latest, "fact_issues": issues},
        None,
        now=now,
        market="cn" if "cn" in markets else "us",
    )
    # Keep only consecutive, dated month pairs with the exact source and scope.
    return {
        row["key"]: row
        for row in brief["facts"] + brief["industry_facts"]
        if row["key"] == "capu_pct" and row["status"] == "observed" and row.get("previous")
    }


def read_sector_week(markets: tuple[str, ...], cache: Path, now: datetime, *, live: bool) -> dict:
    # Explicitly injected cache roots must never pick up production observations.
    prices, monthly, company, gaps = [], {}, None, []
    if live:
        for market in markets:
            try:
                prices.append(_price(market, now))
            except _ERRORS:
                gaps.append(("国内" if market == "cn" else "美国") + "半导体收盘待核")
        with contextlib.suppress(_ERRORS):
            monthly = _monthly(markets, now)
        company = company_release(cache, now)
    else:
        gaps.append("未载入半导体收盘记录")
    contextual = (
        industry_context(now, company, monthly.get("capu_pct"), cache, gaps=gaps) if live else {}
    )
    if not company:
        gaps.append("公司月报原件待核")
    if not monthly.get("capu_pct"):
        gaps.append("美国开工情况的相邻两月资料未核齐")
    status = "complete" if not gaps else ("partial" if prices or monthly or company else "missing")
    return dict(
        prices=prices,
        monthly=monthly,
        company=company,
        context=contextual,
        gaps=gaps,
        status=status,
    )
