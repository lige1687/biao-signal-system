"""Existing macro feeds, with date and unit checks for context only. No past-state matching."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd

from .review_inputs import ERRORS, load_json


def _publication(cache: Path, name: str, host: str, today: date, max_age: int):
    sources = load_json(cache.parent / "weekly-public-events/public/weekly.json")["publisher_news"][
        "sources"
    ]
    item = sources[name]["latest_release"]
    link = urlsplit(item["url"])
    day = date.fromisoformat(item["date"])
    if (
        link.scheme != "https"
        or link.netloc != host
        or link.query
        or link.fragment
        or not 0 <= (today - day).days <= max_age
    ):
        raise ValueError("公告来源或日期待核实")
    facts = item["facts"]
    fields = {m["name"]: m for m in facts["measures"]}
    if len(fields) != len(facts["measures"]):
        raise ValueError("公告项目重复")
    return day, facts, fields, item["url"]


def _credit(cache: Path, now: datetime, end: str) -> dict:
    published, f, measures, url = _publication(
        cache, "s-pbc-nbs-official", "www.pbc.gov.cn", now.date(), 48
    )
    period = pd.Period(f["period"], freq="M")
    total = measures["社会融资规模存量"]
    loans = measures["对实体经济发放的人民币贷款余额"]
    if (
        f["previous_period"] != str(period - 1)
        or published.strftime("%Y-%m") != str(period + 1)
        or not all(
            m["basis"] == "月末余额比上年同月"
            and m["unit"] == "%"
            and all(math.isfinite(m[k]) and -100 < m[k] < 100 for k in ("value", "previous"))
            for m in (total, loans)
        )
    ):
        raise ValueError("社会融资存量和贷款余额期次或单位有变")
    return {
        "url": url,
        "as_of": str(period),
        "published": str(published),
        "text": (
            f"央行{published}公布，{period}社会融资余额同比增速从上月的{total['previous']:.1f}%变为"
            f"{total['value']:.1f}%，其中对实体经济发放的人民币贷款余额同比增速从"
            f"{loans['previous']:.1f}%变为{loans['value']:.1f}%。"
            "看融资增长有没有跟上，不能只凭贷款余额区分银行惜贷和企业少借。"
        ),
    }


def _jobs(cache: Path, now: datetime, end: str) -> dict:
    published, f, measures, url = _publication(
        cache, "us-dol-weekly-claims", "www.dol.gov", now.date(), 10
    )
    when = date.fromisoformat(f["period"])
    release = datetime.fromisoformat(f["release_time"])
    current, average = measures["美国初请失业金人数"], measures["四周移动平均"]
    raw = pd.read_parquet(cache / "macro_context/fred_ICSA.parquet").ICSA.dropna().tail(4)
    if (
        not release.tzinfo
        or release.date() != published
        or release > now
        or not when < published
        or (published - when).days > 10
        or when.weekday() != 5
        or current["unit"] != "万人"
        or average["unit"] != "万人"
        or raw.index.date.tolist() != [when - timedelta(days=d) for d in (21, 14, 7, 0)]
        or not raw.between(1, 10_000_000).all()
        or abs(raw.iloc[-1] / 1e4 - current["value"]) > 0.005
        or abs(raw.iloc[-2] / 1e4 - current["previous"]) > 0.005
        or abs(raw.mean() / 1e4 - average["value"]) > 0.005
        or not all(
            math.isfinite(x) for x in (current["value"], current["previous"], average["value"])
        )
    ):
        raise ValueError("劳工部公告与周度记录不一致")
    return {
        "url": url,
        "as_of": str(when),
        "published": str(published),
        "first_claims": current["value"],
        "avg_claims": average["value"],
        "text": (
            f"美国劳工部{published}公布，截至{when}当周首次申领失业金"
            f"{current['value']:.2f}万人，上周修订后{current['previous']:.2f}万人，"
            f"四周平均{average['value']:.2f}万人。看新增失业压力，需等后续修订和连续几周确认。"
        ),
    }


def _daily(cache: Path, now: datetime, name: str, host: str):
    record = load_json(cache / "macro_context" / name)
    stamp = datetime.fromisoformat(record["fetched_at"])
    source = urlsplit(record["source_url"])
    if (
        not stamp.tzinfo
        or stamp > now
        or record["status"] != "ok"
        or source.scheme != "https"
        or source.netloc != host
    ):
        raise ValueError("读数时间或来源未核对")
    return record


def _repo(cache: Path, now: datetime, end: str) -> dict:
    saved = _daily(cache, now, "cn_repo.json", "www.chinamoney.com.cn")
    row = saved["metrics"]
    px = pd.read_parquet(cache / "macro_context/cn_interbank_repo.parquet").FDR007.dropna().tail(20)
    if (
        saved["latest_date"] != end
        or len(px) != 20
        or not px.index.is_unique
        or not px.index.is_monotonic_increasing
        or str(px.index[-1].date()) != end
        or not px.between(-5, 50).all()
        or not math.isclose(row["fdr007_pct"], px.iloc[-1], abs_tol=0.0001)
        or not math.isclose(row["fdr007_20d_avg_pct"], px.mean(), abs_tol=0.00051)
    ):
        raise ValueError("短期资金同日和近20次利率冲突")
    return {
        "url": saved["source_url"].split("?")[0],
        "as_of": end,
        "text": (
            f"{end}存款类机构间的7天回购定盘利率{px.iloc[-1]:.2f}%，近20次均值{px.mean():.2f}%。"
            "看银行间短期借钱成本，不能代表企业贷款利率。"
        ),
    }


def _inflation(cache: Path, now: datetime, end: str) -> dict:
    """Keep the original date on a failed feed. Never replace a conflicting live quote."""
    receipt = _daily(cache, now, "fred_daily.json", "fred.stlouisfed.org")
    series = pd.read_parquet(cache / "macro_context/fred_T10YIE.parquet").T10YIE.dropna().tail(21)
    if (
        len(series) != 21
        or not series.index.is_unique
        or not series.index.is_monotonic_increasing
        or not series.index.equals(series.index.normalize())
        or not series.between(-15, 50).all()
    ):
        raise ValueError("十年期通胀补偿历史不完整")
    when = series.index[-1].date()
    if (
        not 0 <= (date.fromisoformat(end) - when).days <= 7
        or datetime.fromisoformat(receipt["fetched_at"]).date() < when
    ):
        raise ValueError("十年期通胀补偿日期不符")
    note = ""
    if "T10YIE" in receipt["series"]:
        saved = receipt["series"]["T10YIE"]
        if (
            date.fromisoformat(saved["latest_date"]) != when
            or saved["unit"] != "Percent"
            or not math.isclose(saved["latest_value"], series.iloc[-1], abs_tol=0.0001)
            or not math.isclose(
                saved["change_20d"], series.iloc[-1] - series.iloc[0], abs_tol=0.00501
            )
        ):
            raise ValueError("市场通胀补偿与历史记录不符")
    else:
        # This local panel comes from the same provider and may carry values forward
        # on holidays. Anchor on actual dated quotes and require the final session.
        if (
            not isinstance(receipt["series"], dict)
            or receipt.get("feed") != "fred_daily"
            or not isinstance(receipt.get("errors"), dict)
            or "T10YIE" not in receipt["errors"]
            or when.isoformat() != end
        ):
            raise ValueError("上游本期缺报，未收到当日原始报价")
        panel = pd.read_parquet(
            cache / "macro_context/us_macro_history_daily.parquet", columns=["t10yie"]
        )["t10yie"]
        if (
            not panel.index.is_unique
            or not panel.index.is_monotonic_increasing
            or not panel.reindex(series.index).sub(series).abs().le(1e-8).fillna(False).all()
        ):
            raise ValueError("原始日期与合并表读数不一致")
        note = (
            f"十年期通胀补偿本次下载缺项。沿用已收到的{when}报价，"
            "按原始报价日与同一来源的本地历史表核对了最近21次读数。"
        )
    return {
        "url": "https://fred.stlouisfed.org/series/T10YIE",
        "as_of": str(when),
        **({"reuse": note} if note else {}),
        "text": (
            f"美国普通国债与抗通胀国债的十年期收益率差从{series.index[0].date()}的"
            f"{series.iloc[0]:.2f}%变为{when}的{series.iloc[-1]:.2f}%。"
            "它反映市场要求的通胀补偿，也受交易难易影响，不能当成实际物价涨幅。"
        ),
    }


def read_backdrop(cache: Path, now: datetime, key: str, end: str) -> tuple[list[dict], list[str]]:
    readings, issues = [], []
    checks = (
        (("央行社会融资与实体贷款", _credit), ("银行间7天资金成本", _repo))
        if key == "cn"
        else (("首次申领失业金", _jobs), ("十年期通胀补偿", _inflation))
    )
    for name, fn in checks:
        try:
            readings.append({"label": name, **fn(cache, now, end)})
        except ERRORS:
            issues.append(name + "未核实或需更新，只保留其他资料。")
    return readings, issues
