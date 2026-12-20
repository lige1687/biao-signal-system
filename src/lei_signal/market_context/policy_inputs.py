"""Cross-check local public feeds used to interpret releases, never to fill old conditions."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from .review_backdrop import _daily, _publication
from .review_inputs import ERRORS, load_json
from .us_publications import latest_monthly_change

FRED = "https://fred.stlouisfed.org/series/"


def _weekly(cache: Path, now: datetime) -> dict:
    raw = load_json(cache / "us_macro_live.json")
    dated = datetime.fromisoformat(raw["updated_at"])
    (row,) = [e for e in raw["items"] if e["key"] == "wei"]
    s = raw["series"]["wei"]
    week = date.fromisoformat(row["date"])
    a, b = s["values"][-2:]
    if (
        not dated.tzinfo
        or dated > now
        or dated.date() < week
        or not 0 <= (now.date() - week).days <= 14
        or week.weekday() != 5
        or len(s["dates"]) != len(s["values"])
        or row["freq"] != "周"
        or s["dates"][-2:] != [str(week - timedelta(days=7)), str(week)]
        or not -100 < a < 100
        or not -100 < b < 100
        or row["value"] != b
    ):
        raise ValueError("周度经济资料未核实")
    return dict(day=str(week), value=b, prior=a, url=FRED + "WEI")


def _business(cache: Path, now: datetime, chips=False) -> dict:
    feed, host, keys = (
        (
            "us-fed-semi-production",
            "www.federalreserve.gov",
            ("美国半导体工业产出指数", "美国半导体产能利用率"),
        )
        if chips
        else (
            "us-core-capgoods-orders",
            "www.census.gov",
            ("美国核心资本品新订单", "美国核心资本品出货"),
        )
    )
    when, meta, fields, url = _publication(cache, feed, host, now.date(), 48)
    x, y = (fields[k] for k in keys)
    period = pd.Period(meta["period"], "M")
    if (
        meta["previous_period"] != str(period - 1)
        or (pd.Period(when, "M") - period).n not in {1, 2}
        or any(not 0 < e[k] < 1e9 for e in (x, y) for k in ("value", "previous"))
        or (chips and (x["unit"] != "" or y["unit"] != "%" or max(y["value"], y["previous"]) > 100))
        or (
            not chips
            and any(
                m["unit"] != "百万美元"
                or m["basis"] != "非国防资本品，不含飞机，剔除季节性，未扣价格变化"
                for m in (x, y)
            )
        )
    ):
        raise ValueError("设备或行业数据不同期")
    if chips:
        release = datetime.fromisoformat(meta["release_time"])
        if not release.tzinfo or release > now or release.date() != when:
            raise ValueError("产出发布日期待核")
    return dict(
        month=str(period),
        released=str(when),
        a=x["value"],
        b=y["value"],
        a0=x["previous"],
        b0=y["previous"],
        url=url,
    )


def _funding(cache: Path, now: datetime, end: str, key: str) -> dict:
    cfg = {
        "plumbing_sofr_iorb": ("fred.stlouisfed.org", ["sofr", "iorb", "spread_bp"]),
        "us_yield_curve": ("fred.stlouisfed.org", ["dgs2", "dgs10", "spread_10y_2y"]),
        "us_acm_term_premium": ("www.newyorkfed.org", ["acmy10", "acmrny10", "acmtp10"]),
    }
    host, names = cfg[key]
    receipt = _daily(cache, now, key + ".json", host)
    day = receipt["latest_date"]
    snap = pd.read_parquet(cache / "macro_context" / (key + ".parquet"))
    if (
        not 0 <= (date.fromisoformat(end) - date.fromisoformat(day)).days <= 7
        or not snap.index.is_unique
        or not snap.index.is_monotonic_increasing
        or str(snap.dropna().index[-1].date()) != day
        or datetime.fromisoformat(receipt["fetched_at"]).date() < date.fromisoformat(day)
    ):
        raise ValueError("核对资金读数日期")
    row = snap.loc[pd.Timestamp(day)]
    vals = receipt["metrics"]
    if not all(
        -100 < row[c] < 100 and math.isclose(row[c], vals[c], abs_tol=0.0001) for c in names
    ):
        raise ValueError("同日利率不一致")
    a, b, c = [float(row[n]) for n in names]
    target = (
        (a - b) * 100
        if key.startswith("plumbing")
        else (b - a if key == "us_yield_curve" else a - b)
    )
    if not math.isclose(target, c, abs_tol=0.005):
        raise ValueError("两项利率之差不一致")
    return dict(
        day=day,
        **{k: vals[k] for k in names},
        url=FRED + "SOFR"
        if key.startswith("plumbing")
        else FRED + "DGS10"
        if key == "us_yield_curve"
        else "https://www.newyorkfed.org/research/data_indicators/term-premia-tabs",
    )


def _reserves(cache: Path, now: datetime, end: str) -> dict:
    record = _daily(cache, now, "fred_weekly.json", "fred.stlouisfed.org")
    info = record["derived"]["fed_net_liquidity"]
    day = date.fromisoformat(info["latest_date"])
    if not 0 <= (date.fromisoformat(end) - day).days <= 10 or day.weekday() != 2:
        raise ValueError("联储资产负债表月份待核")
    directory = cache / "macro_context"
    keys = ("WALCL", "WTREGEN", "RRPONTSYD")
    raw = {k: pd.read_parquet(directory / ("fred_" + k + ".parquet"))[k] for k in keys}

    def point(when):
        a, b, c = (float(raw[k].at[pd.Timestamp(when)]) for k in keys)
        if not 0 <= b < a < 5e7 or not 0 <= c < 1e5:
            raise ValueError("周度资金单位待核")
        return (a - b) / 1000 - c

    amount = point(day)
    change = amount - point(day - timedelta(weeks=4))
    if not all(
        math.isclose(info[k], v, abs_tol=0.011)
        for k, v in (("net_liq_wtregen_busd", amount), ("change_4w_busd", change))
    ):
        raise ValueError("联储资产和账户变动不符")
    return dict(day=str(day), value=amount, change=change, url=FRED + "WALCL")


def _futures(cache: Path, now: datetime, row: dict) -> dict:
    """Month-average effective rate only. No probabilities from stale event contracts."""
    doc = load_json(cache.parent / "weekly-public-events/public/weekly.json")["fed_pricing"]
    entry = doc["cbot_fed_funds_futures"]
    meeting = date.fromisoformat(doc["meeting_date"])
    quote = datetime.fromisoformat(entry["quoted_at_shanghai"])
    code = "ZQ" + "FGHJKMNQUVXZ"[meeting.month - 1] + meeting.strftime("%y")
    price = float(entry["price"])
    url = entry["source_url"]
    if (
        not quote.tzinfo
        or quote.utcoffset() != timedelta(hours=8)
        or not timedelta(0) <= now - quote <= timedelta(days=4)
        or quote < datetime.fromisoformat(row["released_at"])
        or meeting <= quote.date()
        or str(meeting) != row["next_end"]
        or not re.fullmatch(r"ZQ[A-Z][0-9]{2}", code)
        or entry["contract"] != code
        or url != f"https://finance.yahoo.com/quote/{code}.CBT"
        or not 50 < price < 110
        or not math.isclose(100 - price, entry["implied_month_avg_effr_pct"], abs_tol=0.005)
    ):
        raise ValueError("利率期货到期月或日期不合")
    return dict(
        day=str(quote.date()),
        stamp=entry["quoted_at_shanghai"],
        month=str(meeting)[:7],
        value=100 - price,
        url=url,
    )


def context(cache: Path, now: datetime, ctx: dict, official: dict) -> tuple[dict, list[str]]:
    """A missing model cannot change a policy fact. Quarantine conflicting policy inputs."""
    signals = {}
    missing = []

    def read(key, label, get):
        try:
            signals[key] = get()
        except ERRORS:
            missing.append(label + "暂缺或需要核对。")

    read("weekly", "美国周度经济指数", lambda: _weekly(cache, now))
    read("capital", "美国设备订单与出货", lambda: _business(cache, now))
    read("chip", "美国半导体产出", lambda: _business(cache, now, True))
    if "spending" not in official and (latest := latest_monthly_change(cache, now)):
        signals["new_spending"] = latest
    end = ctx.get("index", {}).get("day")
    if end:
        for key, label, source in (
            ("overnight", "隔夜融资", "plumbing_sofr_iorb"),
            ("curve", "美国国债短期和长期利率", "us_yield_curve"),
            ("premium", "纽约联储长期债券风险补偿估算", "us_acm_term_premium"),
        ):
            read(key, label, lambda source=source: _funding(cache, now, end, source))
        read("reserves", "联储资产与财政资金", lambda: _reserves(cache, now, end))
    fed = official.get("policy")
    overnight = signals.get("overnight")
    if (
        fed
        and overnight
        and overnight["day"] >= fed["period"]
        and not math.isclose(overnight["iorb"], fed["values"]["reserves"], abs_tol=0.0001)
    ):
        signals.pop("overnight")
        official.pop("policy")
        official.pop("outlook", None)
        missing.append("利率决定与之后实际支付的准备金利率不一致，先核对是否有新公告。")
    elif fed:
        read("futures", "会议当月的隔夜利率期货报价", lambda: _futures(cache, now, fed))
    return signals, missing
