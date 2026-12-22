"""Read current public inputs at one time. Observations only, no price forecasts or orders."""

from __future__ import annotations

import json
import math
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

CREDIT = "BAMLH0A0HYM2"
NY = ZoneInfo("America/New_York")
CN = ZoneInfo("Asia/Shanghai")


def check(ok):
    if not ok:
        raise ValueError("请重新核对原表的日期、单位、数据连续性与来源。")


def validate(s, start, end, *, min_days, max_gap=5):
    check(
        isinstance(s.index, pd.DatetimeIndex)
        and s.index.tz is None
        and len(s) >= min_days
        and not s.index.hasnans
        and s.index.is_unique
        and s.index.is_monotonic_increasing
        and s.index.equals(s.index.normalize())
        and s.index[-1] == end
    )
    q = s.loc[start:end]
    check(
        len(q) >= min_days
        and (q.index[0] - start).days <= max_gap
        and q.map(math.isfinite).all()
        and q.index.to_series().diff().max() <= pd.Timedelta(days=max_gap)
    )
    return q


def close_window(raw, zone, expected):
    """One six-calendar-month window. Check sessions, including the left edge."""
    from lei_signal.api.close_sessions import adjacent_closes, last_possible_session

    check(expected is not None and raw is not None and len(raw))
    e = pd.Timestamp(expected)
    start = e - pd.DateOffset(months=6)
    q = validate(raw, start, e, min_days=110 if zone == CN else 115, max_gap=14)
    dates = q.index.date
    before = last_possible_session((start - pd.Timedelta(days=1)).date(), zone.key)
    check(
        adjacent_closes(before, dates[0], zone.key)
        and all(adjacent_closes(a, b, zone.key) for a, b in zip(dates[:-1], dates[1:], strict=True))
        and (q > 0).all()
        and q.pct_change(fill_method=None).abs().max() < 0.25
    )
    return q


def cached_closes(cache, now, *, symbol):
    """Verify the original observations and their collection time before checking freshness."""
    from lei_signal.market_context.completed_fund_bars import _complete

    zone = {"^NDX": NY, "^GSPC": NY, "^SOX": NY, "000300.SS": CN, "000688.SS": CN}[symbol]
    path = cache / (symbol + ".bars.parquet")
    companion = path.with_suffix(".meta.json")
    check(companion.is_file() and not companion.is_symlink())
    meta = json.loads(companion.read_bytes())
    fetched = datetime.fromisoformat(meta["fetched_at"])
    check(meta.get("kind") == "bars" and fetched.tzinfo and fetched <= now)
    raw = _complete(path, symbol, zone, now)
    check(not companion.is_symlink() and json.loads(companion.read_bytes()) == meta)
    return raw, zone


def closes(cache, now, *, symbol="^NDX"):
    from lei_signal.api.close_sessions import last_completed

    raw, zone = cached_closes(cache, now, symbol=symbol)
    return close_window(raw, zone, last_completed(now, zone.key))


def real_rates(cache, now):
    from lei_signal.market_context import treasury_real

    report, meta = treasury_real.background(cache / "macro_context", now)
    s = pd.Series(report["values"], dtype=float)
    s.index = pd.to_datetime(s.index)
    e = pd.Timestamp(meta["latest"])
    check(0 <= (now.astimezone(NY).date() - e.date()).days <= 6)
    return validate(s, e - pd.DateOffset(years=10) + pd.Timedelta(days=1), e, min_days=2400), report


def credit_cost(cache, now):
    from lei_signal.market_context import fed_tables

    root = cache / "macro_context"
    daily = json.loads((root / "fred_daily.json").read_bytes())
    status_file = root / "refresh_status.json"
    status = json.loads(status_file.read_bytes()) if status_file.is_file() else {}
    daily, *_ = fed_tables.checked_groups(root, daily, {}, {}, {}, status, now)
    row = daily["series"][CREDIT]
    raw = fed_tables.verified(root, CREDIT, row["proof"], now)
    e = raw.index[-1]
    check(
        CREDIT not in daily.get("errors", {})
        and row["latest_date"] == str(e.date())
        and math.isclose(raw.iloc[-1], row["latest_value"], abs_tol=0.00005)
        and 0 <= (now.astimezone(NY).date() - e.date()).days <= 6
    )
    stored = pd.read_parquet(root / ("fred_" + CREDIT + ".parquet"), columns=[CREDIT])[
        CREDIT
    ].dropna()
    s = validate(stored, e - pd.DateOffset(years=10) + pd.Timedelta(days=1), e, min_days=2400)
    recent = raw[raw.index >= s.index[0]]
    check(
        len(recent) >= 710
        and (s > 0).all()
        and s.loc[recent.index[0] :].equals(recent.astype(float))
    )
    return s, recent.index[0]


def money(cache, now):
    from lei_signal.market_context import fed_tables

    root = cache / "macro_context"
    weekly, daily = (
        json.loads((root / ("fred_" + k + ".json")).read_bytes()) for k in ("weekly", "daily")
    )
    info = fed_tables.strict_balance(root, weekly, daily, now)
    parts = {
        k: fed_tables.verified(
            root, k, (daily if k == "RRPONTSYD" else weekly)["series"][k]["proof"], now
        )
        for k in (*fed_tables.BALANCE, "RRPONTSYD")
    }
    f, recomputed = fed_tables.comparable_balance(parts)
    end = f.index[-1]
    check(info == recomputed and 0 <= (now.astimezone(NY).date() - end.date()).days <= 12)
    return f.loc[end - pd.Timedelta(weeks=13) :], info


_RELEASE_HOSTS = {
    "us": (
        "www.federalreserve.gov",
        "www.sec.gov",
        "www.bls.gov",
        "www.bea.gov",
        "home.treasury.gov",
        "www.nasdaq.com",
        "indexes.nasdaq.com",
    ),
    "cn": (
        "www.stats.gov.cn",
        "www.pbc.gov.cn",
        "gks.mof.gov.cn",
        "www.mof.gov.cn",
        "www.mofcom.gov.cn",
        "www.miit.gov.cn",
        "www.csrc.gov.cn",
        "www.sse.com.cn",
    ),
}


def dated_releases(cache, now, *, market="us"):
    from urllib.parse import urlsplit

    from lei_signal.public_events import snapshot

    doc, published = snapshot.current(cache.parent / "weekly-public-events/public/weekly.json", now)
    hosts = _RELEASE_HOSTS[market]
    local_day = published.astimezone(NY if market == "us" else CN).date()
    e = published.astimezone(CN).date()
    check(doc["as_of"] == str(e) and doc["window_end"] == str(e))
    sel = []
    for row in doc["events"]:
        url = row.get("url", "")
        link = urlsplit(url)
        if not (
            link.scheme == "https"
            and link.netloc in hosts
            and link.path.startswith("/")
            and not link.query
            and not link.fragment
        ):
            continue
        at = datetime.strptime(row["date"], "%Y-%m-%d").date()
        # Beijing can already be a day ahead of the publishing office.
        if str(at) < doc["window_start"] or at > min(e, local_day):
            continue
        if not row.get("title") or len(url) > 320 or any(c.isspace() for c in url):
            continue
        sel.append(
            {k: row[k][:320] for k in ("date", "title", "source", "url", "scope_tag") if k in row}
        )
    pubs = doc.get("publisher_news", {}).get("sources", {})
    return {
        "as_of": str(e),
        "events": sel[:6],
        "selected": len(sel),
        "coverage": {
            "checked": len(pubs),
            "limited": sum(v.get("status") != "complete" for v in pubs.values()),
        },
    }


def distribution(series, years):
    e = series.index[-1]
    q = series[series.index > e - pd.DateOffset(years=years)]
    check(years in (3, 10) and len(q) >= years * 230)
    return dict(
        start=str(q.index[0].date()),
        end=str(e.date()),
        n=len(q),
        le=int((q <= q.iloc[-1]).sum()),
        median=float(q.median()),
        high=float(q.max()),
        high_at=str(q.idxmax().date()),
        low=float(q.min()),
        low_at=str(q.idxmin().date()),
    )
