"""Point-in-time report and close matching for the domestic review.

Separate reported comparisons from liquidity and price breadth. In particular, cash
from operations has a different meaning at financial companies.
"""

from __future__ import annotations

import json
from contextlib import suppress

import numpy as np
import pandas as pd

from . import china_release as pub
from .china_companies import KEYS, periods, report_roster, roster
from .china_groups import GROUP, GROUPS
from .observation_sessions import MarketClock
from .weekly_participation import _location, _sha, read_sample

ISSUES = (
    TypeError,
    ValueError,
    KeyError,
    OSError,
    AttributeError,
    LookupError,
    OverflowError,
    ImportError,
)
FINANCIAL = {"银行", "非银金融"}


def _rows(book, roster_names, now):
    keys = list(book["fields"])
    # An early import had a provider field with the wrong return horizon. It is discarded.
    if len(keys) == len(KEYS) and keys[14] == "twenty":
        keys[14] = "unused"
    if keys != list(KEYS) or book.get("preliminary") or not set(book["rows"]) <= set(roster_names):
        raise ValueError("行业资料字段或名单不对应")
    if book["roster_sha"] != pub.digest(roster_names) or len(roster_names) != book["roster_n"]:
        raise ValueError("上市公司名单已变化，等待重新配对")
    frame = pd.DataFrame.from_dict(book["rows"], orient="index", columns=keys).drop(
        columns="unused"
    )
    if not frame.index.is_unique or frame.empty:
        raise ValueError("公告有重复或缺失")
    for k in ("announced", "updated"):
        if frame[k].isna().any() or frame[k].map(pub.day).max() > now.date():
            raise ValueError("尚未公布的报表")
    if not frame.announced.gt(book["date"]).all() or not frame.updated.ge(frame.announced).all():
        raise ValueError("公告早于报告期")
    for k in ("sales", "profit", "net", "income", "cash", "day", "five", "close"):
        col = pd.to_numeric(frame[k], errors="raise")
        if not np.isfinite(col.dropna()).all():
            raise ValueError("价格或经营数据无效")
        frame[k] = col
    frame["group"] = frame["activity"].map(GROUP)
    frame = frame[frame.group.notna()].copy()
    if (
        len(frame) != book["classified"]
        or frame[["sales", "profit"]].dropna().shape[0] != book["paired"]
        or len(frame) < 0.85 * len(roster_names)
        or book["paired"] < 0.8 * len(roster_names)
    ):
        raise ValueError("可用公司数不足")
    return frame


def _calendar(cache, now):
    history = json.loads((cache / "a_share_ma_breadth_history.json").read_bytes())
    # An intraday placeholder is not a close. Require the previous full row
    # and its matching close packet if this session has not ended.
    if history and now.hour < 15 and history[-1]["date"] == str(now.date()):
        history = history[:-1]
    tail = history[-21:]
    dates = [r["date"] for r in tail]
    if len(tail) != 21 or dates != sorted(set(dates)) or pub.day(dates[-1]) > now.date():
        raise ValueError("收盘日期待核")
    try:
        clock = MarketClock("CN", now)
    except ValueError:
        # A new-year calendar cannot be invented from weekdays. A regular collector
        # can still confirm actual sessions; surface its last verified date separately.
        if (now.date() - pub.day(dates[-1])).days > 4:
            raise
        return dates, tail[-1], False
    confirmed = [d for d in dates if d >= clock.days[0]]
    if not confirmed or confirmed != clock.complete[-len(confirmed) :]:
        raise ValueError("行情与交易日历不符")
    return dates, tail[-1], True


def _closes(cache, row, dates, now):
    z = pub.read(cache, "closes", now)["value"]
    if (
        z["date"] != dates[-1]
        or z["observation"] != _sha(row)
        or z["anchors"] != [dates[j] for j in (0, -6, -2, -1)]
    ):
        raise ValueError("价格来自其他批次")
    q = pd.DataFrame.from_dict(
        z["rows"], orient="index", columns=["prior20", "prior5", "prior", "last"]
    )
    if (
        not q.index.is_unique
        or len(q) < 3500
        or not np.isfinite(q.stack()).all()
        or (q.stack() <= 0).any()
    ):
        raise ValueError("股票收盘价待核")
    return q


def _check_five(cache, row, frame, dates, now):
    if not read_sample(cache, "cn", row, now):
        return None
    z = json.loads(_location(cache, "cn", row).read_bytes())
    if _sha(z["data"]) != z["sha256"] or z["data"]["dates"][-2:] != [dates[-6], dates[-1]]:
        return None
    xs = z["data"]["prices"]
    matched = []
    for k, values in xs.items():
        if k in frame.index and None not in values[-2:] and pd.notna(frame.at[k, "five"]):
            x = 100 * (values[-1] / values[-2] - 1)
            matched.append(abs(x - frame.at[k, "five"]) <= 0.04)
    if len(matched) < 100:
        return None
    if sum(matched) < 0.95 * len(matched):
        raise ValueError("两份行情的五日涨跌不一致")
    return {"matched": int(sum(matched)), "total": len(matched)}


def _money(cache, dates):
    amounts = pd.read_parquet(
        cache / "cn_daily_amounts_tail.parquet", columns=["date", "code", "amount"]
    )
    amounts = amounts[amounts.date.isin(dates[-10:])]
    if (
        amounts.duplicated(["code", "date"]).any()
        or not amounts.amount.ge(0).all()
        or not np.isfinite(amounts.amount).all()
        or sorted(amounts.date.unique()) != dates[-10:]
    ):
        raise ValueError("成交金额缺少交易日或有重复记录")
    # A missing earlier amount prevents turnover comparisons. It cannot
    # make a zero-turnover final day count as a traded close.
    all_days = amounts.pivot(index="code", columns="date", values="amount")
    wide = all_days.dropna()
    money = pd.DataFrame(
        {
            "before": wide.iloc[:, :5].sum(axis=1),
            "recent": wide.iloc[:, 5:].sum(axis=1),
            "active": wide.iloc[:, -1].gt(0),
        }
    )
    if len(money) < 3500 or money.recent.sum() <= 0 or money.before.sum() <= 0:
        raise ValueError("沪深金额覆盖不足")
    money = money.reindex(all_days.index)
    money["active"] = all_days.iloc[:, -1].gt(0)
    return money


def _previous(cache, end, frame):
    # Independently captured filing snapshot for the same period; never use its old quote.
    p = cache.parent / "strategy_lab_bars/fundamentals_latest.parquet"
    df = pd.read_parquet(p, columns=["symbol", "industry", "report_date", "rev_yoy", "profit_yoy"])
    df = df[df.report_date.astype(str).str[:10].eq(end)].copy()
    df.index = df.symbol.str[-2:].map({"SS": "sh", "SZ": "sz"}) + df.symbol.str[:6]
    if df.empty or not df.index.is_unique:
        return None
    idx = frame.index.intersection(df.index)
    earlier = df.loc[idx]
    x = frame.loc[idx]
    changed = earlier.industry.ne(x.activity)
    corrected = (earlier.rev_yoy - x.sales).abs().gt(0.0001) | (
        earlier.profit_yoy - x.profit
    ).abs().gt(0.0001)
    return {
        "n": len(idx),
        "updated": int(corrected.sum()),
        "sub": int(changed.sum()),
        "broad": int(earlier.industry.map(GROUP).ne(x.group).sum()),
        "unstable": idx[changed | corrected].tolist(),
    }


def _preview(cache, names, now, end):
    z = pub.read(cache, "preview", now)["value"]
    if (
        not z["preliminary"]
        or z["date"] <= end
        or z["date"] not in periods(now.date())[1]
        or z["roster_sha"] != pub.digest(names)
        or not set(z["rows"]) <= set(names)
    ):
        return {}
    return {k: v for k, v in z.items() if k in ("date", "classified", "paired", "url")}


def assemble(cache, now):
    """Failures in one input cannot turn into bearish observations in another."""
    now = pub.local(now)
    roster_date, names = roster(cache, now)
    packet = pub.read(cache, "industry", now)
    z = packet["value"]
    if (
        z["date"] != periods(now.date())[0]
        or z["roster_day"] != roster_date
        or z["url"] != pub.FILINGS + z["date"].replace("-", "") + "/yjbb.html"
    ):
        raise ValueError("新财报或交易所名单尚待重新配对")
    matched = report_roster(z, names, roster_date)
    frame = _rows(z, matched, now)
    info = {
        "report": z["date"],
        "read_at": packet["read_at"],
        "listed": len(names),
        "first_day_additions": len(names) - len(matched),
        "classified": len(frame),
        "paired": z["paired"],
        "last_report": frame.announced.max(),
        "revised": frame.updated.max(),
        "first_report": frame.announced.min(),
        "roster": roster_date,
        "url": z["url"],
        "issues": [],
    }
    try:
        previous = _previous(cache, z["date"], frame)
    except ISSUES:
        previous = None
    frame["unstable"] = False
    if previous:
        frame.loc[previous.pop("unstable"), "unstable"] = True
        info["check"] = previous
    with suppress(ISSUES):
        info["preview"] = _preview(cache, names, now, z["date"])
    with suppress(ISSUES):
        recent = pub.read(cache, "health", now)["value"]["items"]
        if "industry" in recent and not recent["industry"]["ok"]:
            info["issues"].append("公司报表最新一轮未收齐，以下仍是上次核对的同一期。")
    frame["twenty"] = np.nan
    frame["active"] = True
    frame["recent"] = np.nan
    frame["before"] = np.nan
    try:
        dates, row, trusted = _calendar(cache, now)
        if dates[-1] != roster_date:
            raise ValueError("收盘日与上市名单不一致")
        additions = info["first_day_additions"]
        if additions and (not trusted or row["sample_counts"]["universe_count"] != len(names)):
            raise ValueError("补充的新股与同日收盘范围未核齐")
        if not trusted:
            info["issues"].append("新年度交易日历待核，行情按已收到的实际收盘日列示。")
        frame.loc[frame.quote.ne(dates[-1]) | frame.close.isna(), ["day", "five"]] = np.nan
        try:
            money = _money(cache, dates)
            traded = money.active.reindex(frame.index, fill_value=False)
            outside = frame.index.str.startswith("bj") & ~frame.index.isin(money.index)
            frame["active"] = traded | outside
            frame[["before", "recent"]] = money[["before", "recent"]]
            info["turnover"] = dict(
                before=float(frame.before.sum()),
                recent=float(frame.recent.sum()),
                n=int(frame.before.notna().sum()),
                first=dates[-10],
            )
        except ISSUES:
            info["issues"].append("两段沪深成交金额缺项，暂不解释关注度。")
        try:
            closes = _closes(cache, row, dates, now).reindex(frame.index)
            five = 100 * (closes["last"] / closes.prior5 - 1)
            disputed = five.sub(frame.five).abs().gt(0.15)
            frame["twenty"] = 100 * (closes["last"] / closes.prior20 - 1)
            frame["five"] = five.where(~disputed)
            frame["day"] = 100 * (closes["last"] / closes.prior - 1)
            info["disputed"] = int(disputed.sum())
            info["missing_start"] = int((closes["last"].notna() & closes.prior5.isna()).sum())
            info["price_source"] = "与大盘统计同批的逐只收盘价"
        except FileNotFoundError:
            if additions:
                raise
            info["price_source"] = "东方财富带收盘时刻的五日涨跌"
        except ISSUES:
            if additions:
                raise
            info["price_source"] = "东方财富五日涨跌。二十日的逐只收盘尚未配齐"
        listing = frame.index.map(names)
        frame.loc[(listing > dates[-6]) | ~frame.active, "five"] = np.nan
        frame.loc[(listing > dates[0]) | ~frame.active, "twenty"] = np.nan
        frame.loc[~frame.active, "day"] = np.nan
        if frame.five.notna().sum() < 0.8 * len(names) or (frame.five.dropna() <= -100).any():
            raise ValueError("价格覆盖不够")
        info["check5"] = _check_five(cache, row, frame, dates, now)
        info["dates"] = dates
    except ISSUES:
        frame[["five", "twenty", "day", "before", "recent"]] = np.nan
        info.pop("turnover", None)
        info["issues"].append("同一收盘或涨跌口径未核实，保留财报，暂停情绪判断。")
    return frame, info


def count(z):
    return int(z.sum())


def _tone(p, s, e, n):
    if n < 10:
        return "样本较少"
    if min(s, e) > n / 2:
        return "上涨、增收、利润改善各过半" if p > n / 2 else "增长较广，股价未跟上"
    if max(s, e) < n / 2:
        return "股价先涨，经营未跟上" if p > n / 2 else "股价与经营都偏弱"
    if s > n / 2 and e < n / 2:
        return "收入增长较广，利润落后"
    if e > n / 2 and s < n / 2:
        return "利润改善，收入未跟上"
    return "接近半数，方向未明"


def scope(frame, name):
    if name in GROUPS:
        return frame[frame.group.eq(name)]
    return frame[frame.activity.eq(name)]


def _cohort(f):
    return f.dropna(subset=["sales", "profit", "five"])


def describe(frame, info, name=""):
    group = scope(frame, name) if name else frame
    facts = group.dropna(subset=["sales", "profit"])
    match = _cohort(group)
    n = len(match)
    partial = n <= len(group) / 2
    basis = facts if partial else match
    price = count(match.five.gt(0))
    sales = count(basis.sales.gt(0))
    earnings = count(basis.profit.gt(0))
    both = count(basis.profit.gt(0) & basis.sales.gt(0))
    tone = "缺同期价格" if partial else _tone(price, sales, earnings, n)
    clean = match[~match.unstable]
    affected = bool(
        n >= 10
        and not partial
        and len(clean) != n
        and tone
        != _tone(
            count(clean.five.gt(0)), count(clean.sales.gt(0)), count(clean.profit.gt(0)), len(clean)
        )
    )
    if affected:
        tone = "分组变化会改变结论"
    result = dict(
        name=name,
        total=len(group),
        n=len(basis),
        matched=n,
        price=price,
        sales=sales,
        profit=earnings,
        both=both,
        flat=count(match.five.eq(0)),
        tone=tone,
        fragile=affected,
        median=float(match.five.median()) if n and not partial else None,
        changed=n - len(clean),
        past_n=int(match.twenty.notna().sum()),
        past_up=count(match.twenty.gt(0)),
    )
    for item in ("sales", "profit", "net", "cash", "margin", "roe"):
        sample = basis[item].dropna()
        if item in {"cash", "margin"} and (name in FINANCIAL or GROUP.get(name) in FINANCIAL):
            continue
        if not name and item == "cash":
            sample = basis.loc[~basis.group.isin(FINANCIAL), item].dropna()
        result[item + "_facts"] = {
            "n": len(sample),
            "positive": count(sample.gt(0)),
            "median": float(sample.median()) if len(sample) else None,
        }
    result["cash_supported"] = count(
        (basis.sales > 0)
        & (basis.profit > 0)
        & (basis.net > 0)
        & (basis.cash > 0)
        & ~basis.group.isin(FINANCIAL)
    )
    result["nonfinancial"] = count(
        ~basis.group.isin(FINANCIAL) & basis.cash.notna() & basis.net.notna()
    )
    result["net_positive"] = count(basis.profit.gt(0) & basis.net.gt(0))
    result["all_three"] = count(match.profit.gt(0) & match.sales.gt(0) & match.five.gt(0))
    if info.get("turnover") and len(group) and group.before.notna().any():
        result["share"] = [
            100 * float(group[col].sum()) / info["turnover"][col] for col in ("before", "recent")
        ]
        result["amount_n"] = count(group.before.notna())
    return result
