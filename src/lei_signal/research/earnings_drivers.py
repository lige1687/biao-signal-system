"""What survives removal of the main earnings drivers? Descriptive research only.

A contribution in percentage points uses the original aggregate base. An
ex-company growth rate uses a different base. Never subtract the latter as
if it were a contribution, nor infer a security's return from either.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from itertools import pairwise
from pathlib import Path

import pandas as pd

from lei_signal.market_context.china_industry import FINANCIAL

EDITION = "earnings-drivers-2026-12-22.json"
EDITION_HASH = "baf87bb440d3a90a6832c5f76aa2953faef40b42657a7ca05ac9f37de791fa3e"


def _numbers(*values: float) -> None:
    if any(type(x) not in (float, int) or not math.isfinite(x) for x in values):
        raise ValueError("金额、单位或日期待核对")


def contributions(total: float, electronics: float, metals: float | None = None) -> dict:
    """Only published, disjoint contributions with a common base, one-decimal inputs."""
    _numbers(total, electronics)
    out = {"other_than_electronics_pp": round(total - electronics, 4)}
    if metals is not None:
        _numbers(metals)
        rest = total - electronics - metals
        out["other_than_both_pp"] = round(rest, 4)
        out["rounding_pp"] = 0.15  # max effect of three independently rounded 0.1 pp figures
        if total > 0:
            out["share_of_increase_pct"] = round(100 * (electronics + metals) / total, 2)
    return out


def remainder(total: list, tech: list, energy: list) -> dict:
    """One quarter, USD billions. A later estimate may already include some actual results."""
    if any(len(s) != 2 for s in (total, tech, energy)):
        raise ValueError("起止金额不全")
    _numbers(*total, *tech, *energy)
    other = [round(a - b - c, 4) for a, b, c in zip(total, tech, energy, strict=True)]
    if min(*total, *tech, *energy, *other) <= 0:
        raise ValueError("核对相同期间和分组的金额")
    return {
        "other": other,
        "changes": {
            name: round(values[1] - values[0], 4)
            for name, values in [
                ("total", total),
                ("technology", tech),
                ("energy", energy),
                ("other", other),
            ]
        },
        "other_change_pct": round(100 * (other[1] / other[0] - 1), 4),
        "rounding_bn": 0.3,
    }


def earnings_sensitivity(pe: float, reference: float) -> float:
    """Signed change in forecast earnings to match reference PE at today's fixed price."""
    _numbers(pe, reference)
    if min(pe, reference) <= 0:
        raise ValueError("市盈率需要为正")
    return round(100 * (pe / reference - 1), 4)


def published(now: datetime) -> dict:
    """Only the checked edition, with a date title. Never pass this off as a live forecast."""
    path = Path(__file__).resolve().parents[3] / "docs/research" / EDITION
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != EDITION_HASH:
        raise ValueError("报告版本变了，需要重新核对原文")
    book = json.loads(raw)
    checked = datetime.fromisoformat(book["checked_at"])
    if now.utcoffset() is None or checked > now or not book["research_use_only"]:
        raise ValueError("不能使用当时还未核对的资料")
    cn, us = book["cn"], book["us"]
    periods = cn["industrial"]
    a, q = us["annual"], us["quarter"]
    for x in [*periods, cn["demand"], cn["retail"], a, q, us["fed"]]:
        if date.fromisoformat(x["published"]) > checked.date():
            raise ValueError("资料时间不一致")
    if not all(x["period"] < y["period"] for x, y in pairwise(periods)):
        raise ValueError("累计期间顺序不一致")
    pieces = []
    for x in periods:
        derived = contributions(
            x["total_growth_pct"],
            x["electronics_impact_pp"],
            x.get("nonferrous_mines_smelting_impact_pp"),
        )
        pieces.append({**x, **derived})
    estimates = remainder(q["total"], q["technology"]["earnings"], q["energy"]["earnings"])
    return {
        "checked_at": checked.isoformat(),
        "historical_example_only": True,
        "cn": {**cn, "industrial": pieces},
        "us": {
            **us,
            "quarter": {**q, **estimates},
            "fixed_price_eps_to_10y_pct": earnings_sensitivity(
                q["forward_pe"][1], q["mean_pe_10y"]
            ),
            "fixed_price_eps_to_5y_pct": earnings_sensitivity(q["forward_pe"][1], q["mean_pe_5y"]),
        },
    }


def bounds(total: int, eligible: int, above: int, remove: int) -> list[float]:
    """Extremal fractions after unknown readings AND any k removals, not an interval estimate."""
    if (
        not all(type(n) is int for n in (total, eligible, above, remove))
        or not 0 <= above <= eligible <= total
        or not 0 <= remove < total
    ):
        raise ValueError("样本数量不一致")
    n = total - remove
    return [
        round(100 * max(0, above - remove) / n, 4),
        round(100 * min(n, above + total - eligible) / n, 4),
    ]


def filing_counts(group: pd.DataFrame) -> dict:
    """Positive cash means positive per-share operating cash flow, not cash growth."""
    if group.group.isin(FINANCIAL).any() or not group.index.is_unique:
        raise ValueError("金融企业、重复记录不能混在普通公司的现金比较里")
    facts = group.dropna(subset=["sales", "profit", "net", "cash"])
    rising = facts.sales.gt(0) & facts.profit.gt(0)
    profitable = rising & facts.net.gt(0)
    supported = profitable & facts.cash.gt(0)
    prices = facts["change20"].notna()
    up = facts["change20"].gt(0)
    return {
        "total": len(group),
        "n": len(facts),
        "unknown": len(group) - len(facts),
        "sales_up": int(facts.sales.gt(0).sum()),
        "profit_up": int(facts.profit.gt(0).sum()),
        "both": int(rising.sum()),
        "profitable": int(profitable.sum()),
        "cash_positive": int(supported.sum()),
        "cash_negative": int((profitable & facts.cash.lt(0)).sum()),
        "cash_zero": int((profitable & facts.cash.eq(0)).sum()),
        "price_n": int(prices.sum()),
        "price_up": int(up.sum()),
        "supported_with_prices": int((supported & prices).sum()),
        "supported_up": int((supported & up).sum()),
    }


def groups(frame: pd.DataFrame, members: list[str] | None) -> dict:
    """Company counts. The narrow chip group is a subset of electronics, not a fund roster."""
    subset = frame.loc[~frame.group.isin(FINANCIAL)]
    other = ~subset.group.eq("电子")
    masks = {
        "非金融": subset.index.notna(),
        "电子": ~other,
        "非金融中除电子外": other,
        "半导体": subset.activity.eq("半导体"),
        "公用事业": subset.group.eq("公用事业"),
    }
    if members is not None:
        if len(set(members)) != 300 or len(members) != 300:
            raise ValueError("没有完整的沪深300名单")
        index = subset.index.isin(members)
        masks.update({"沪深300非金融": index, "沪深300非金融中除电子外": index & other})
    return {name: filing_counts(subset.loc[select]) for name, select in masks.items()}


def _prior_financials(path: Path, period: str, by: str) -> pd.DataFrame:
    from lei_signal.market_context.china_groups import activity, symbol

    if path.is_symlink() or not 0 < path.stat().st_size < 4_000_000:
        raise ValueError("同期财报文件待核")
    cols = [
        "SECURITY_CODE",
        "REPORTDATE",
        "NOTICE_DATE",
        "PUBLISHNAME",
        "YSTZ",
        "SJLTZ",
        "BASIC_EPS",
        "MGJYXJJE",
    ]
    f = pd.read_parquet(path, columns=cols)
    if f.empty or f.REPORTDATE.isna().any() or not f.REPORTDATE.str[:10].eq(period).all():
        raise ValueError("混入其他财务期间")
    f = f.loc[f.SECURITY_CODE.str.fullmatch(r"(?:00|30|60|68)[0-9]{4}", na=False)].copy()
    if not f.SECURITY_CODE.is_unique:
        raise ValueError("同期报表公司重复")
    f.index = f.SECURITY_CODE.map(symbol)
    announced = pd.to_datetime(f.NOTICE_DATE, errors="coerce")
    f["activity"] = f.PUBLISHNAME.fillna("").map(activity)
    f = f.loc[
        announced.gt(pd.Timestamp(period)) & announced.lt(pd.Timestamp(by) + pd.Timedelta(days=1))
    ]
    return f.rename(
        columns={"YSTZ": "sales", "SJLTZ": "profit", "BASIC_EPS": "eps", "MGJYXJJE": "cash"}
    )


def _matched(snapshots, names, members, *, stable: bool) -> dict:
    """Same survivors across periods. Net income sign proxy is basic EPS, on both sides."""
    first, *_, last = sorted(snapshots)
    today = snapshots[last]
    if not today.index.is_unique:
        raise ValueError("有重复公司")
    listed = pd.Series(today.index.map(names), index=today.index)
    mask = (
        today.index.str.match(r"(?:sh6|sz[03])\d{5}$")
        & listed.lt(first[:4] + "-01-01")
        & ~today.group.isin(FINANCIAL)
    )
    cols = ["sales", "profit", "eps", "cash"]
    for f in snapshots.values():
        aligned = f.reindex(today.index)
        values = aligned[cols].apply(pd.to_numeric, errors="raise")
        mask &= values.abs().lt(float("inf")).all(axis=1)
        if stable:
            mask &= aligned.activity.eq(today.activity)
    base = today.loc[mask]
    if base.empty:
        raise ValueError("没有同季可比公司")
    cuts = {
        "非金融": base.index.notna(),
        "电子": base.group.eq("电子"),
        "非金融中除电子外": base.group.ne("电子"),
        "半导体": base.activity.eq("半导体"),
        "公用事业": base.group.eq("公用事业"),
    }
    if members is not None:
        if len(set(members)) != 300 or len(members) != 300:
            raise ValueError("沪深300名单待核")
        included = base.index.isin(members)
        cuts.update(
            {"沪深300非金融": included, "沪深300非金融中除电子外": included & base.group.ne("电子")}
        )
    result = {}
    for name, selected in cuts.items():
        codes = base.index[selected]
        values = {}
        supported = {}
        profitable = {}
        for day, f in sorted(snapshots.items()):
            x = f.loc[codes]
            both = x.sales.gt(0) & x.profit.gt(0)
            positive = both & x.eps.gt(0)
            support = positive & x.cash.gt(0)
            supported[day] = support
            profitable[day] = positive
            values[day] = {
                "sales_up": int(x.sales.gt(0).sum()),
                "profit_up": int(x.profit.gt(0).sum()),
                "both": int(both.sum()),
                "positive_eps": int(positive.sum()),
                "cash_positive": int(support.sum()),
                "cash_all": int(x.cash.gt(0).sum()),
            }
        continuous = profitable[first] & profitable[last]
        enter = profitable[last] & ~profitable[first]
        leave = profitable[first] & ~profitable[last]
        then, now = supported[first], supported[last]
        result[name] = {
            "endpoints": {
                "same": int(continuous.sum()),
                "cash_first": int((then & continuous).sum()),
                "cash_last": int((now & continuous).sum()),
                "turned_positive": int((~then & now & continuous).sum()),
                "ceased_positive": int((then & ~now & continuous).sum()),
                "entered": int(enter.sum()),
                "entered_positive": int((now & enter).sum()),
                "left": int(leave.sum()),
                "left_positive": int((then & leave).sum()),
            },
            "n": len(codes),
            "periods": values,
            "gained": int((supported[last] & ~supported[first]).sum()),
            "lost": int((~supported[last] & supported[first]).sum()),
        }
    return result


def same_period(root, period, by, frame, names, members):
    """Read optional same-season comparisons without using today's names to simulate past trades."""
    end = date.fromisoformat(period)
    previous = end.replace(year=end.year - 1).isoformat()
    earliest = end.replace(year=end.year - 2).isoformat()

    def load(when):
        return _prior_financials(root / f"rpt_{when}.parquet", when, by)

    pair = {previous: load(previous), period: frame}
    result = {
        "matched": _matched(pair, names, members, stable=True),
        "present_groups": _matched(pair, names, members, stable=False),
    }
    if (root / f"rpt_{earliest}.parquet").exists():
        result["three_dates"] = _matched(
            {earliest: load(earliest), **pair}, names, members, stable=True
        )
    return result
