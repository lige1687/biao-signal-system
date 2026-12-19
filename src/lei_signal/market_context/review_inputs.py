"""Read public local observations, retaining source dates and separating equity history."""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import review_history as hist
from .weekly_participation import _location, _sha, anchors, read_sample

MACRO = "cn_macro_credit_liquidity"
US_SEMI = "cn_macro_credit_liquidity/ext_global_signals.parquet"
BROAD = {"cn": "沪深300", "us": "标普500"}
CHIPS = {"cn": "国联安半导体场内基金", "us": "费城半导体指数"}
CODES = {"cn": "CHN", "us": "USA"}
ERRORS = (
    OSError,
    ImportError,
    ValueError,
    KeyError,
    IndexError,
    TypeError,
    AttributeError,
    OverflowError,
)


def load_json(path: Path):
    return json.loads(path.read_bytes())


def current_index(cache: Path, key: str, end: str) -> pd.Series:
    f = "000300.SS.bars.parquet" if key == "cn" else "^GSPC.bars.parquet"
    px = pd.read_parquet(cache / f, columns=["close"]).close.loc[:end].tail(500)
    return _current(px, end, 300)


def old_index(cache: Path, key: str) -> pd.Series:
    if key == "cn":
        return hist.read_history(cache / "timing/000300.parquet", "close", start="2005-04-08")
    return hist.read_history(
        cache.parent / "research_ext_data_r5/us_gspc_daily.parquet", "gspc", "Date"
    )


def _current(px: pd.Series, end: str, required: int) -> pd.Series:
    hist.check_prices(px)
    if (
        str(px.index[-1].date()) != end
        or len(px) < required
        or px.pct_change(fill_method=None).abs().tail(required - 1).max() > 0.25
    ):
        raise ValueError("行情过期、天数不足或有未核实的拆分")
    return px


def _pressure_series(cache: Path, key: str) -> tuple[pd.Series, pd.Series | None]:
    counts = None
    if key == "cn":
        x = pd.read_parquet(cache / MACRO / "cn_all_a_crash_density.parquet")
        # Older local history stores verified percentages only. Do not invent a denominator.
        legacy = x.source.eq("local_full_panel") & x.n_valid.isna()
        counts = x.n_valid
        # The live collector requires at least 1500 closes and rounds to four decimals.
        # Check these two stored figures before deriving a count, never from the display value.
        implied = (x.crash5_pct * counts / 100).round()
        paired = (
            counts.between(1500, 1_000_000)
            & counts.eq(counts.round())
            & (100 * implied / counts - x.crash5_pct).abs().le(0.0000500001)
        )
        raw = x.crash5_pct.where((paired | legacy) & x.crash5_pct.between(0, 100))
    else:
        raw = pd.read_parquet(cache / "macro_context" / "cboe_vol.parquet").vix
        raw = raw.where(raw.gt(0) & np.isfinite(raw))
    if not raw.index.is_unique or not raw.index.is_monotonic_increasing:
        raise ValueError("市场压力日期不一致")
    return raw, counts


def _pressure_input(cache: Path, key: str) -> pd.Series:
    return _pressure_series(cache, key)[0]


def trend(px: pd.Series, span: int) -> dict:
    s = px.iloc[-span:]
    if len(s) != span or s.isna().any() or not np.isfinite(s).all():
        raise ValueError("均价期间缺报价")
    return {
        "day": str(s.index[-1].date()),
        "close": float(s.iloc[-1]),
        "return20": float(s.iloc[-1] / s.iloc[-21] - 1),
        "mean": float(s.mean()),
        "days": span,
        "dev": float(s.iloc[-1] / s.mean() - 1),
        "from_high": float(s.iloc[-1] / s.max() - 1),
    }


def pressure(px: pd.Series, cache: Path, key: str) -> dict:
    signal, counts = _pressure_series(cache, key)
    now = hist.pressure_features(px, signal, key == "cn")
    if now.iloc[-1].isna().any():
        raise ValueError("当期压力或此前一年资料不足")
    row = now.iloc[-1]
    result = {
        "day": str(row.name.date()),
        "value": float(row.level),
        "reference": float(row.reference),
        "current": float(signal.at[row.name]),
        "stress": float(row.stress),
        "units": "%" if key == "cn" else "点",
    }
    if counts is not None and pd.notna(counts.at[row.name]):
        eligible = int(counts.at[row.name])
        # A wider interval would allow multiple numerators for a rounded percentage.
        if eligible < 1_000_000:
            result["eligible"] = eligible
            result["fell"] = round(result["current"] * eligible / 100)
    return result


def current_sector(cache: Path, key: str, equity: pd.Series) -> pd.Series:
    end = equity.index[-1]
    if key == "cn":
        from lei_signal.strategy_lab.candidate_close_data import read_candidate_bars
        from lei_signal.strategy_lab.data_portal import DataPortal

        bars = read_candidate_bars(DataPortal(lab_home=cache.parent), "512480.SS", as_of=end.date())
        if bars.attrs.get("fund_tick") != 0.001 or bars.attrs.get("fund_basis") != 2:
            raise ValueError("基金的份额折算或收盘精度待核")
        s = bars.close
        # A raw exchange close can cross-check today's value, not the split-adjusted history.
        raw_file = cache / "industry_exchange_closes/512480.SS.json"
        if raw_file.is_file():
            r = load_json(raw_file)
            if r["symbol"] != "512480.SS" or r["basis"] != "unadjusted":
                raise ValueError("核对基金收盘需要同一只基金")
            quotes = dict(r["closes"])
            k = end.strftime("%Y-%m-%d")
            if k in quotes and abs(float(s.at[end]) - quotes[k] / 1000) > 0.00001:
                raise ValueError("收盘价与交易所不符")
    else:
        s = pd.read_parquet(cache / US_SEMI, columns=["sox"]).sox
    return _current(s.reindex(equity.index[-120:]), str(end.date()), 120)


def _checked_count(ratio, n, total, decimals, above) -> bool:
    if (
        type(ratio) not in (float, int)
        or not all(type(x) is int for x in (n, total, above))
        or not 0 < n <= total <= 1_000_000
        or not 0 <= above <= n
    ):
        return False
    try:
        from .breadth_count import matches_observed_count
    except ModuleNotFoundError as exc:
        if exc.name != __package__ + ".breadth_count":
            raise
        # Older local releases lack the rounding-interval helper. Accept only an
        # exact rounded match with the two actual counts, never inferred counts.
        return ratio == round(100 * above / n, decimals)
    return matches_observed_count(ratio, n, total, decimals, above)


def stock_participation(cache: Path, key: str, end: str, now: datetime) -> tuple[dict, dict | None]:

    is_cn = key == "cn"
    path = cache / ("a_share_ma_breadth_history.json" if is_cn else "sp500_ma_breadth_history.json")
    source = load_json(path)
    dates = [r["date"] for r in source]
    if dates != sorted(set(dates)) or end not in dates:
        raise ValueError("市场均线统计与收盘日不一致")
    df = source[dates.index(end)]
    counts = df["sample_counts"]
    n = counts["universe_count"]
    result = {"day": end, "universe": n, "group": "沪深北登记股票" if is_cn else "本地标普登记样本"}
    for k in ("20", "50", "200"):
        ratio = df["ma" + k + "_pct" if is_cn else "breadth_" + k]
        denominator, above = counts["eligible"][k], counts["above"][k]
        if not _checked_count(ratio, denominator, n, 6 if is_cn else 4, above):
            raise ValueError("均线比例、家数与样本不一致")
        result[k] = {"value": ratio, "above": above, "total": denominator}
    try:
        candidate, complete = anchors(key, end)
        week = end if complete else candidate[1]
        record = source[dates.index(week)]
        checked = read_sample(cache, key, record, now, names=True)
        if not checked or not checked["full_week"]:
            return result, None
        raw = load_json(_location(cache, key, record))
        data = raw["data"]
        if (
            _sha(data) != raw["sha256"]
            or data["observation"] != _sha(record)
            or data["dates"] != checked["dates"]
            or sorted(data["prices"]) != checked["members"]
            or _sha(sorted(name for name, v in data["prices"].items() if None not in v))
            != checked["common_sha256"]
        ):
            return result, None
        result["week"] = {
            k: checked[k] for k in ("dates", "common", "current", "previous", "total", "missing")
        }
        return result, data
    except ERRORS:
        return result, None


def market_history(cache: Path, key: str, px: pd.Series, idx: dict, risk: dict) -> dict:
    cn = key == "cn"
    raw = _pressure_input(cache, key).loc[: px.index[-1]]
    signals = hist.weekly(hist.pressure_features(px, raw, cn)[["trend", "recent", "stress"]])
    return hist.compare(
        px,
        px,
        signals,
        hist.Comparison(
            BROAD[key],
            "相对200日均价的位置、20日涨跌方向相同",
            ("沪深每日跌至少5%的股票占比的20日均值" if cn else "标普期权反映的未来30天预期波动")
            + "也处在各自此前252个交易日中位水平的同一侧",
            (idx["dev"], idx["return20"], risk["stress"]),
            (
                "历史股票范围及采集渠道有变化，旧资料仅有占比，不能复原每天家数。"
                if cn
                else "期权定价包含保险需求。"
            )
            + "历史没有匹配今天的单个公司名单、周上涨家数或调查。",
        ),
    )


def cycle_history(key: str, px: pd.Series, archive: dict) -> dict:
    current = archive["history"][archive["latest"]]
    signals = hist.macro_states(archive, px.index)
    return hist.compare(
        px,
        px,
        signals,
        hist.Comparison(
            BROAD[key],
            "当时公布的经济景气与当前同在长期趋势的同一侧",
            "相对同版三个月前的方向也相同",
            (current[1] - 100, round(current[1] - current[2], 8)),
            "只用当时的发布月，延到下月首个收盘。没有要求债券、消费信心、估值和今天一样。",
        ),
    )


def sector_history(cache: Path, key: str, px: pd.Series, sector: dict) -> dict:
    if key == "cn":
        old = hist.read_history(cache.parent / "backtest_pool" / "512480.SS.bars.parquet", "close")
    else:
        old = hist.read_history(cache / US_SEMI, "sox")
    if old.pct_change(fill_method=None).abs().max() > 0.25:
        raise ValueError("历史价格有未核实折算")
    return hist.compare(
        px,
        old,
        hist.weekly(hist.industry_features(old, px)),
        hist.Comparison(
            CHIPS[key],
            "相对120日均价的位置相同",
            "过去20日涨跌与" + BROAD[key] + "相比强弱相同",
            (sector["dev"], sector["relative"]),
            "行业价格代表与当前公司的周度样本口径有别。未把今天的行业名单套回过去。",
        ),
    )


def fundamentals(cache: Path, key: str, now: datetime) -> tuple[dict, pd.DataFrame]:
    if key == "cn":
        raw = load_json(cache / MACRO / "sw_semi_monthly_val.json")
        if raw["code"] != "801081" or not 0 < raw["checked_epoch"] <= now.timestamp():
            raise ValueError("申万半导体估值来源或时间错误")
        frame = pd.DataFrame(raw["rows"]).sort_values("date")
        # Some old rows are intramonth observations. Require the exact last exchange close.
        calendar = pd.read_parquet(cache / "timing/000300.parquet", columns=[]).index
        if not calendar.is_monotonic_increasing or not calendar.is_unique:
            raise ValueError("行业月底的交易日历不清楚")
        ends = calendar[~calendar.to_period("M").duplicated(keep="last")]
        # Ignore a still-open month: the last cached close need not be month-end.
        ends = ends[ends.to_period("M") < pd.Period(now.date(), freq="M")]
        frame = frame.loc[pd.to_datetime(frame.date).isin(ends)].copy()
        frame.index = pd.PeriodIndex(pd.to_datetime(frame.date), freq="M")
        values = (100 * frame.pb / frame.pe).where(
            frame.pe.gt(0) & frame.pb.gt(0) & np.isfinite(frame.pe) & np.isfinite(frame.pb)
        )
        detail = {
            "scope": "申万半导体",
            "name": "由市净率除以市盈率推算的净资产收益率",
            "pb": float(frame.pb.iloc[-1]),
            "pe": float(frame.pe.iloc[-1]),
            "share": float(frame.amount_share_pct.iloc[-1]),
            "date": str(frame.date.iloc[-1]),
        }
    else:
        from lei_signal.fundamentals.semiconductor_release import load as fed_release

        raw = fed_release(cache, now)
        if not raw:
            raise ValueError("美联储月报待核实")
        values = pd.Series(raw["series"]["utl"], dtype=float).sort_index()
        values.index = pd.PeriodIndex(values.index, freq="M")
        detail = {
            "scope": "美国半导体及其他电子元件",
            "name": "产能利用率",
            "published": raw["published_at"][:10],
            "url": raw["url"],
        }
        for col in ("ip", "cap"):
            series = raw["series"][col]
            detail[col] = (series[raw["period"]] / series[str(values.index[-1] - 12)] - 1) * 100
    period = values.index[-1]
    if period >= pd.Period(now.date(), freq="M"):
        raise ValueError("尚未走完的统计月")
    detail.update(
        {
            "month": str(period),
            "value": float(values.at[period]),
            "previous": float(values.at[period - 1]),
            "year_back": float(values.at[period - 12]),
        }
    )
    if not all(math.isfinite(detail[k]) for k in ("value", "previous", "year_back")):
        raise ValueError("基本面同期不足")
    return detail, hist.annual_move(values)


def fundamental_history(
    cache: Path, key: str, px: pd.Series, data: dict, annual: pd.DataFrame
) -> dict:
    if key == "cn":
        prices = hist.read_history(cache / "semi_audit_20261130/sw_801081_daily.parquet", "close")
    else:
        prices = hist.read_history(cache / US_SEMI, "sox")
    return hist.compare(
        px,
        prices,
        hist.monthly(annual, px.index, 2),
        hist.Comparison(
            "申万半导体指数" if key == "cn" else CHIPS[key],
            "有同口径数据的历史月份",
            data["name"] + "较上年同月变化方向相同",
            (data["value"] - data["year_back"],),
            "仅事后描述，所用整版历史在当时不可见。推迟两个月对齐仍不能消除修订影响，不能用来择时。",
        ),
    )
