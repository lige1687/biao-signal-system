"""Refresh a newly published OECD edition without revising any archived signal.

A shorter revision query overlaps the last three saved editions; the current
comparison file still covers the full history. The importer owns version checks.
"""

from __future__ import annotations

import hashlib
import io
from datetime import datetime

import pandas as pd

from . import cycle_archive
from .china_release import day, digest, local

_OECD = "https://sdmx.oecd.org/public/rest/data/OECD.SDD.STES,"
VINTAGE = _OECD + "DSD_STES_REVISIONS@DF_STES_REVISIONS,/USA+CHN.M.LI_AA.IX.."
REFERENCE = _OECD + "DSD_STES@DF_CLI,/USA+CHN.M......."
DEBT = "https://fred.stlouisfed.org/graph/fredgraph.csv"
LINKS = {VINTAGE, REFERENCE, DEBT}


def _query(first):
    return {
        "startPeriod": str(first),
        "dimensionAtObservation": "AllDimensions",
        "format": "csvfilewithlabels",
    }


def _credit(cache, previous, now, get):
    # Allow a quote to be older than the survey, never newer than the observation.
    # A US bond delay cannot make a Chinese economic release disappear.
    from .cycle_archive import _rates

    marks = {}
    stamps = {}
    for area in ("CHN", "USA"):
        old = previous["markets"][area]["rates"]
        try:
            if area == "CHN":
                p = cache / "cn_macro_credit_liquidity/cn_bond_credit_spread.parquet"
                rows = pd.read_parquet(p, columns=["gov_3y", "mtn_aaa_3y"]).dropna()
                rows.columns = ["gov", "corp"]
            else:
                p = cache / "macro_context/us_yield_curve.parquet"
                gov = pd.read_parquet(p, columns=["dgs10"]).dgs10
                body = get(DEBT, {"id": "DBAA", "cosd": str(now.date() - pd.Timedelta(days=145))})
                q = pd.read_csv(io.BytesIO(body), na_values=["."])
                if list(q) != ["observation_date", "DBAA"]:
                    raise ValueError("美国企业债资料字段变化")
                incoming = q.set_index(
                    pd.to_datetime(q.observation_date, errors="raise")
                ).DBAA.astype(float)
                if not incoming.index.is_unique or not incoming.index.is_monotonic_increasing:
                    raise ValueError("企业债日期不符")
                rows = pd.concat([gov.rename("gov"), incoming.rename("corp")], axis=1).dropna()
            if not rows.index.is_monotonic_increasing or not rows.index.is_unique:
                raise ValueError("债券日期不符")
            rows = rows.loc[: str(now.date())]
            if rows.index.max() < pd.Timestamp(old["quote"]):
                raise ValueError("报价倒退")
            view = _rates(rows, now.date())
            if view["quote"] == old["quote"] and abs(view["corp"] - old["corp"]) > 0.005:
                raise ValueError("同日企业债利率有差异")
            marks[area] = rows
            stamps[area] = digest(view)
        except (ValueError, TypeError, KeyError, AttributeError, OSError, ImportError, IndexError):
            marks[area] = pd.DataFrame(
                {"gov": [old["prev_gov"], old["gov"]], "corp": [old["prev_corp"], old["corp"]]},
                index=pd.to_datetime([old["prev_quote"], old["quote"]]),
            )
            stamps[area] = previous["sources"][area]
    return marks, stamps


def fresh(cache, now: datetime, get):
    now = local(now)
    directory = cache / "macro_context/research_cycles"
    old = cycle_archive.read_archive(directory)
    last = pd.Period(old["markets"]["CHN"]["latest"], freq="M")
    want = pd.Period(now.date(), freq="M")
    if last > want or day(old["date"]) > now.date():
        raise ValueError("旧版来自未来")
    if last == want:
        return {"date": old["date"], "period": str(last), "unchanged": True}
    if (want - last).n > 12:
        raise ValueError("版本中断超过一年，需重新核实")
    vintage = get(VINTAGE, _query(last - 14))
    editions = pd.read_csv(io.BytesIO(vintage))
    if not editions.STRUCTURE_ID.str.startswith(
        "OECD.SDD.STES:DSD_STES_REVISIONS@DF_STES_REVISIONS("
    ).all():
        raise ValueError("发布版本来源不符")
    editions = editions[editions.EDITION.astype(str) >= (last - 2).strftime("%Y%m")]
    if not len(editions) or str(editions.EDITION.max()) != want.strftime("%Y%m"):
        raise ValueError("本月景气发布版尚未齐备")
    reference = get(REFERENCE, _query("1998-01"))
    full = pd.read_csv(io.BytesIO(reference))
    if not full.STRUCTURE_ID.str.startswith("OECD.SDD.STES:DSD_STES@DF_CLI(").all():
        raise ValueError("对照原件来源不符")
    rates, marks = _credit(cache, old, now, get)
    marks.update(
        vintage=hashlib.sha256(vintage).hexdigest(), reference=hashlib.sha256(reference).hexdigest()
    )
    record = cycle_archive.prepare(editions, full, rates, observed=now.date(), fingerprints=marks)
    for area, market in record["markets"].items():
        past = old["markets"][area]["history"]
        delta = market["history"]
        if (
            past.get(str(last)) != delta.get(str(last))
            or any(v != delta.get(k) for k, v in past.items() if k >= str(last - 2))
            or set(k for k in delta if k > str(last))
            != {str(t) for t in pd.period_range(last + 1, want, freq="M")}
        ):
            raise ValueError("新增版本与已留存月份不一致")
        market["history"] = {**past, **delta}
    cycle_archive.preserve(record, directory)
    # A failed optional monthly comparison must not hide either country's release.
    from .path_readings import retain_pairs
    from .review_inputs import ERRORS

    try:
        paired = retain_pairs(cache, now, record, rates["USA"])
    except ERRORS:
        paired = False
    return {"date": record["date"], "period": str(want), "unchanged": False, "paired": paired}
