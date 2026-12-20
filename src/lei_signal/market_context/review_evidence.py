"""Assemble live research facts; failed inputs take down only their own interpretation."""

from __future__ import annotations

import math
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from . import review_inputs as src
from .cycle_archive import AREAS, read_archive
from .cycle_observation import read_cycle
from .industry_observation import participation, sector_sample
from .observation_sessions import MarketClock
from .review_backdrop import read_backdrop
from .review_coincidence import fixed_dates, simultaneous

DEFAULT = Path.home() / ".lei_signal_lab" / "cache"
SH = ZoneInfo("Asia/Shanghai")


def _attempt(issues: list, message: str, fn):
    try:
        return fn()
    except src.ERRORS:
        issues.append(message)
        return None


def _captured(info: dict, now: datetime) -> date:
    stamp = datetime.fromisoformat(info["fetched_at"])
    if not stamp.tzinfo or stamp > now:
        raise ValueError("资料获取时间不明确")
    return stamp.astimezone(SH).date()


def _survey(cache: Path, now: datetime) -> dict:
    today = now.astimezone(SH).date()
    entry = src.load_json(cache / "macro_context/aaii_recent.json")
    obs = date.fromisoformat(entry["latest_date"])
    bull, neutral, bear = (float(entry["metrics"][k + "_pct"]) for k in ("bull", "neutral", "bear"))
    if (
        _captured(entry, now) < obs
        or not 0 <= (today - obs).days <= 10
        or not all(0 <= v <= 100 for v in (bull, neutral, bear))
        or abs(bull + neutral + bear - 100) > 0.2
        or not entry["source_url"].startswith("https://www.aaii.com/")
    ):
        raise ValueError("个人投资者问卷数据待核")
    return {"date": str(obs), "bull": bull, "bear": bear, "source": entry["source_url"]}


def _orders(cache: Path, now: datetime) -> dict:
    today = now.astimezone(SH).date()
    raw = src.load_json(cache / "macro_context/cn_pmi.json")
    vintage = raw["latest_date"]
    when = date.fromisoformat(vintage + "-01")
    row = raw["metrics"]
    if (
        _captured(raw, now) < (pd.Timestamp(when) + pd.offsets.MonthEnd()).date()
        or not 0 <= (today - when).days <= 75
        or raw["status"] != "ok"
        or raw.get("feed") != "cn_pmi"
        or raw.get("unit") != "index_points"
    ):
        raise ValueError("制造业调查待更新")
    df = pd.read_parquet(cache / "macro_context/cn_pmi_subindices.parquet").set_index("stat_month")
    if df.index.has_duplicates or df.index.max() != vintage:
        raise ValueError("调查月份有冲突")
    monthly = df.loc[vintage]
    for col in ("pmi", "new_orders", "finished_inventory"):
        if not 0 < float(row[col]) < 100 or row[col] != monthly[col]:
            raise ValueError("调查数据需要复核")
    return {
        "month": vintage,
        "orders": row["new_orders"],
        "inventory": row["finished_inventory"],
        "manufacturing": row["pmi"],
    }


def _vol_term(cache: Path, end: str) -> dict:
    series = pd.read_parquet(cache / "macro_context/cboe_vol.parquet")
    row = series.loc[pd.Timestamp(end)]
    short, long = float(row.vix), float(row.vix3m)
    if not all(math.isfinite(x) and x > 0 for x in (short, long)):
        raise ValueError("期权价格缺失")
    return {"date": end, "short": short, "long": long}


def _us_rates(cache: Path, end: str) -> dict:
    actual = pd.read_parquet(cache / "macro_context/fred_DFII10.parquet").DFII10
    high_yield = pd.read_parquet(cache / "macro_context/fred_BAMLH0A0HYM2.parquet").BAMLH0A0HYM2
    x = pd.concat({"real": actual, "extra": high_yield}, axis=1).loc[:end].dropna()
    if (
        not x.index.is_monotonic_increasing
        or not x.index.is_unique
        or len(x) < 21
        or (pd.Timestamp(end) - x.index[-1]).days > 7
        or not x.tail(21).abs().le(100).all().all()
    ):
        raise ValueError("美国利率缺报")
    return {
        "from": str(x.index[-21].date()),
        "date": str(x.index[-1].date()),
        "real": float(x.real.iloc[-1]),
        "real_before": float(x.real.iloc[-21]),
        "extra": float(x.extra.iloc[-1]),
        "extra_before": float(x.extra.iloc[-21]),
    }


def _company(cache: Path, today: date) -> dict:
    wd = src.load_json(cache.parent / "weekly-public-events/public/weekly.json")
    row = wd["publisher_news"]["sources"]["tsmc-sec-monthly-revenue"]["latest_release"]
    f = row["facts"]
    m = {v["name"]: v for v in f["measures"]}
    released = date.fromisoformat(row["date"])
    if (
        not 0 <= (today - released).days <= 48
        or not row["url"].startswith("https://www.sec.gov/")
        or f["period"] != str(pd.Period(released, freq="M") - 1)
        or len(m) != len(f["measures"])
        or m["月度营收同比"]["unit"] != "%"
        or m["月度营收环比"]["unit"] != "%"
        or m["月度营收同比"]["basis"] != "较上年同月合并营收"
        or m["月度营收环比"]["basis"] != "较上月合并营收"
    ):
        raise ValueError("台积电披露需更新")
    yoy, mom = float(m["月度营收同比"]["value"]), float(m["月度营收环比"]["value"])
    if not math.isfinite(yoy) or not math.isfinite(mom) or min(yoy, mom) < -100:
        raise ValueError("缺少同比和环比")
    return {
        "month": f["period"],
        "published": row["date"],
        "url": row["url"],
        "yoy": yoy,
        "mom": mom,
    }


def _sales(cache: Path, now: datetime) -> dict:
    today = now.astimezone(SH).date()
    source = src.load_json(cache / "macro_context/wsts_billings.json")
    d = source["metrics"]
    period = d["latest_month"]
    if (
        str(_captured(source, now))[:7] <= period
        or source["status"] != "ok"
        or source.get("feed") != "wsts_billings"
        or source.get("unit") != "Billions USD"
        or source["latest_date"] != period
        or not source["source_url"].startswith("https://www.wsts.org/")
        or not 0 < (today - date.fromisoformat(period + "-01")).days <= 105
    ):
        raise ValueError("全球销售统计需重新核实")
    values = {
        k: float(d["worldwide_" + k])
        for k in ("monthly_busd", "monthly_yoy_pct", "3mma_busd", "3mma_yoy_pct")
    }
    if (
        not all(math.isfinite(v) for v in values.values())
        or min(values["monthly_busd"], values["3mma_busd"]) <= 0
        or min(values["monthly_yoy_pct"], values["3mma_yoy_pct"]) < -100
    ):
        raise ValueError("销售读数不完整")
    return {**values, "month": period, "url": source["source_url"]}


def _live_prices(cache: Path, key: str, clock: MarketClock) -> pd.Series:
    px = src.current_index(cache, key, clock.latest)
    # Match every session for which this project has a verified calendar, not
    # just the final timestamp. Missing closes otherwise shift the 20-day change.
    observed = px.index.strftime("%Y-%m-%d").tolist()
    known = [d for d in clock.complete if d >= observed[0]]
    if not known or [d for d in observed if d >= clock.days[0]] != known:
        raise ValueError("交易日历与收盘日期不一致")
    return px


def evidence(
    cache: Path = DEFAULT,
    *,
    now: datetime | None = None,
    markets=("cn", "us"),
    focus="all",
    include_market=False,
) -> dict:
    now = now or datetime.now(SH)
    if not now.tzinfo or not markets or not set(markets) <= set(src.BROAD):
        raise ValueError("需要指定本地时区和市场")
    if focus not in {"all", "macro", "industry"}:
        raise ValueError("请选择完整复盘、宏观或行业")
    now = now.astimezone(SH)
    today = now.date()
    cycle_dir = cache / "macro_context" / "research_cycles"
    shared = []
    result = {"date": str(today), "markets": {}, "issues": shared, "focus": focus}
    archive = (
        None
        if focus == "industry"
        else _attempt(
            shared, "缺少经合组织发布版本，暂停经济对照。", lambda: read_archive(cycle_dir)
        )
    )
    cycle = read_cycle("经济周期", directory=cycle_dir, today=today) if archive else {}
    if archive and (
        cycle.get("status") not in {"available", "partial"}
        or cycle.get("本地核对日") != archive["date"]
        or not all("综合领先指标" in cycle.get(label, {}) for label in AREAS.values())
    ):
        archive = None
        shared.append("景气快照日期或内容冲突，暂不解释。")
    if archive:
        result["cycle_info"] = {
            "as_of": archive["date"],
            "edition": cycle["发布版本月"],
            "source": cycle["来源"],
            "note": cycle["时效"],
        }
        if cycle["发布版本月"] != str(today)[:7]:
            shared.append("景气资料为上次快照，暂不与本期行情合并。")
    public = _attempt(
        shared if focus != "macro" else [],
        "行业名单或季报未核实，不能补算公司家数。",
        lambda: sector_sample(cache, today),
    )
    result["public"] = public
    result["sales"] = (
        None
        if focus == "macro"
        else _attempt(shared, "全球芯片销量金额暂缺或过期。", lambda: _sales(cache, now))
    )
    result["company"] = (
        None
        if focus == "macro"
        else _attempt(shared, "台积电月度营收未核实。", lambda: _company(cache, today))
    )
    if public:
        if (
            "cn" in markets
            and focus != "macro"
            and (today - date.fromisoformat(public["accounts"]["published"][-1])).days > 100
        ):
            public["outdated"] = True
            shared.append("国内行业公司报告已超过100天，只列上次资料，不用于当前判断。")
        for key, item, metric in [("tsmc", "company", "yoy"), ("sia", "sales", "3mma_yoy_pct")]:
            local, official = result[item], public["primary"][key]
            if (
                local
                and local["month"] == official["period"]
                and abs(local[metric] - official["yoy"]) > 0.11
            ):
                result[item] = None
                shared.append("产业月报与同月原件冲突，暂不解释。")
    for key in markets:
        result["markets"][key] = _market(
            key, cache, now, focus, public, archive, cycle, include_market
        )
    return result


def _market(key, cache, now, focus, public, archive, cycle, include_market=False) -> dict:
    today = now.date()
    issues = []
    ctx = {"issues": issues, "histories": {}}

    def take(msg, fn):
        return _attempt(issues, msg, fn)

    comparable = bool(archive and cycle["发布版本月"] == str(today)[:7])
    if comparable:
        ctx["economy"] = cycle[AREAS[src.CODES[key]]]
        if ctx["economy"]["最近三个月企业融资"].get("时效"):
            issues.append("企业债与国债的共同报价超过一周，不能视为当前融资成本。")
    clock = take("当地交易日历待核，暂不判断行情。", lambda: MarketClock(key.upper(), now))
    if not clock:
        return ctx
    end = clock.latest
    if not end:
        issues.append("暂未找到已经完成的收盘日。")
        return ctx
    ctx["day"] = end
    px = take("大盘收盘价日期或连续性待核。", lambda: _live_prices(cache, key, clock))
    old = take("指数历史资料未核实，暂停类比。", lambda: src.old_index(cache, key))
    if px is not None:
        ctx["index"] = src.trend(px, 200)
        ctx["pressure"] = (
            None
            if focus == "industry"
            else take("压力资料日期不足，暂不匹配情绪。", lambda: src.pressure(px, cache, key))
        )
        sec = (
            None
            if focus == "macro"
            else take(
                "行业收盘、拆分或交易日未核对，暂不类比。",
                lambda: src.current_sector(cache, key, px),
            )
        )
        if sec is not None:
            ctx["sector"] = src.trend(sec, 120)
            ctx["sector"]["relative"] = ctx["sector"]["return20"] - ctx["index"]["return20"]
    participation_data = (
        None
        if focus == "macro" and not include_market
        else take("均线上方家数或分母待核。", lambda: src.stock_participation(cache, key, end, now))
    )
    if participation_data:
        ctx["breadth"], weekly = participation_data
        if not weekly:
            issues.append("未齐最近完整周的同批股票收盘。")
        else:
            if px is not None:
                weekly_prices = px.reindex(pd.to_datetime(weekly["dates"]))
                if weekly_prices.notna().all():
                    ctx["week_pct"] = 100 * (weekly_prices.iloc[-1] / weekly_prices.iloc[-2] - 1)
            if public:
                ctx["members"] = take(
                    "行业名单与本周价格未对齐，覆盖待复核。",
                    lambda: participation(public, key, weekly),
                )
    if focus != "industry":
        ctx["backdrop"], gaps = read_backdrop(cache, now, key, end)
        issues.extend(gaps)
    if focus != "industry" and key == "cn":
        ctx["orders"] = take("制造业新订单待更新。", lambda: _orders(cache, now))
        if public and ctx["orders"]:
            orders, check = ctx["orders"], public["primary"]["nbs"]
            if orders["month"] == check["period"] and (
                orders["orders"] != check["new_orders"]
                or orders["manufacturing"] != check["manufacturing"]
            ):
                issues.append("制造业调查与同月原件冲突，待复核。")
                ctx["orders"] = None
    elif (focus == "all" or include_market) and key == "us":
        ctx["survey"] = take("个人投资者问卷过期或无法核对。", lambda: _survey(cache, now))
        ctx["term"] = take("美国期权远近两期读数不齐。", lambda: _vol_term(cache, end))
    if focus != "industry" and key == "us":
        ctx["rates"] = take("实际利率或低评级债券差额有缺口。", lambda: _us_rates(cache, end))
    if comparable:
        area = archive["markets"][src.CODES[key]]
        _, shown, prior = area["history"][area["latest"]]
        # The old edition tables use two decimals. A rounded zero must not be used to
        # find "flat" history when today's unrounded value actually points elsewhere.
        current = ctx["economy"]
        for rounded, precise in (
            (shown - 100, current["综合领先指标"] - 100),
            (shown - prior, current["三个月变化（点）"]),
        ):
            if (rounded > 0, rounded < 0) != (precise > 0, precise < 0):
                comparable = False
                issues.append("景气版本的小数位差异影响方向，暂不查找相同历史。")
                break
    facts = (
        None
        if focus == "macro"
        else take("行业盈利或开工数据未核实。", lambda: src.fundamentals(cache, key, now))
    )
    if facts:
        ctx["business"] = facts[0]
        if (pd.Period(today, freq="M") - pd.Period(facts[0]["month"], freq="M")).n > 2:
            issues.append("行业月度资料超过两个月，只作回看。")
            ctx["business"]["outdated"] = True
    if old is None:
        return ctx
    hs = ctx["histories"]
    if ctx.get("pressure"):
        hs["emotion"] = take(
            "市场压力历史不可比。",
            lambda: src.market_history(cache, key, old, ctx["index"], ctx["pressure"]),
        )
    if comparable:
        hs["cycle"] = take("景气发布版本历史不足。", lambda: src.cycle_history(key, old, area))
        if hs.get("emotion") and hs.get("cycle"):
            hs["joint"] = take(
                "无法确认同时满足的历史。",
                lambda: simultaneous(cache, key, old, ctx["index"], ctx["pressure"], area),
            )
    if ctx.get("sector"):
        hs["price"] = take(
            "行业行情历史连续性待核。", lambda: src.sector_history(cache, key, old, ctx["sector"])
        )
    if facts and not facts[0].get("outdated"):
        hs["base"] = take(
            "行业同期月报未核全。", lambda: src.fundamental_history(cache, key, old, *facts)
        )
    for item in hs.values():
        if item is not None:
            item["fixed"] = fixed_dates(item)
    return ctx


def check_historical_use(as_of: str, markets, root: Path | None = None) -> dict | None:
    """Return the frozen same-week evaluation, not a probability for today's situation."""
    import hashlib

    root = root or Path(__file__).resolve().parents[3]
    try:
        data = src.load_json(root / "docs/research/market-review-evidence.v1.json")
        report = "docs/experiments/market-review-context-2026-12-20.md"
        content = (root / report).read_bytes()
        if (
            data["schema"] != 1
            or data["research_use_only"] is not True
            or data["report"] != report
            or data["report_sha256"] != hashlib.sha256(content).hexdigest()
            or data["holdout_from"] != "2024-01-01"
            or data["horizon"] != 60
            or data["drawdown_pct"] != 10
            or data["study_date"] != "2026-12-20"
            or data["study_date"] > as_of
        ):
            return None
        checked = {
            "核对日": data["study_date"],
            "问题": "把过去相似时的次数当成比例，能否预报随后60个交易日内从高点跌至少10%？",
            "口径": (
                "逐周只看当时已经走完的记录。在同一批周，比较已有走势和压力、再加经济景气。"
                "比例与实际结果的平均平方误差越小越好。"
            ),
        }
        for key in markets:
            row = data["markets"][key]
            before, after = row["scores"]["mood"], row["scores"]["joint"]
            n, eligible = row["n"], row["eligible"]
            separate = row["separate"]
            bounds, val = row["CI"], row["val"]
            # Match this market's specific report row, including the denominator.
            label = src.BROAD[key]
            line = (
                f"| {label} | 已有走势和压力 → 再加景气 | {n}周，共{eligible}周 | "
                f"{before:.4f} | {after:.4f} |"
            )
            controls = (
                f"| {label} | 跌幅 | 已有走势和压力 → 再加景气 | {n} | {row['gain']:+.4f} | "
                f"{bounds[0]:+.4f} 至 {bounds[1]:+.4f} | {bounds[2]:+.4f} 至 {bounds[3]:+.4f} | "
                f"{val['n']} | {val['gain']:+.4f} | {separate['n']} | {separate['gain']:+.4f} |"
            )
            if (
                line.encode() not in content
                or controls.encode() not in content
                or not 0 < n <= eligible
                or not 0 <= before <= 1
                or not 0 <= after <= 1
                or not math.isclose(before - after, row["gain"], abs_tol=1e-9)
                or not 0 < separate["n"] <= n
                or not all(0 <= separate["scores"][k] <= 1 for k in ("mood", "joint"))
                or not math.isclose(
                    separate["scores"]["mood"] - separate["scores"]["joint"],
                    separate["gain"],
                    abs_tol=1e-9,
                )
            ):
                return None
            verb = "变大" if after > before else "变小" if after < before else "持平"
            other = "变小" if separate["gain"] > 0 else "变大" if separate["gain"] < 0 else "持平"
            checked[label] = (
                f"{eligible}周中仅{n}周资料足够。加景气前{before:.4f}，加后{after:.4f}，误差{verb}。"
                f"只保留互不重叠的{separate['n']}段，误差{other}。"
            )
        checked["用途"] = "没有确认预测更准。只解释历史，不能推断本次涨跌概率。"
        return checked
    except src.ERRORS:
        return None
