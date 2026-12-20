"""Validate public research packages locally and append only on explicit request.

The collector and data-source policy remain outside this module. No network access,
scheduled jobs, updates to shared market prices, or writes to trading services.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pandas as pd

from .cycle_archive import prepare, preserve
from .industry_observation import import_industry, sector_sample

SH = ZoneInfo("Asia/Shanghai")


def _fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _received(stamp: str, now: datetime) -> date:
    when = datetime.fromisoformat(stamp)
    if when.utcoffset() is None or when > now:
        raise ValueError("来源收取时间不完整或晚于当前时点")
    return when.astimezone(SH).date()


def _published_bond(
    path: Path, treasury: pd.Series, paired: pd.DataFrame, now: datetime
) -> pd.DataFrame:
    bulletin = json.loads(path.read_bytes())
    c, sp = bulletin["DBAA"], bulletin["BAA10Y"]
    for key, row, unit in (("DBAA", c, "percent"), ("BAA10Y", sp, "percentage points")):
        if (
            row["url"] != "https://fred.stlouisfed.org/series/" + key
            or row["unit"] != unit
            or date.fromisoformat(row["day"]) > _received(row["updated"], now)
            or not math.isfinite(row["value"])
        ):
            raise ValueError("企业债公告来源、单位或发布日期需要核对")
    day = pd.Timestamp(date.fromisoformat(c["day"]))
    if (
        c["day"] != sp["day"]
        or day not in treasury.index
        or not math.isclose(c["value"] - treasury.at[day], sp["value"], abs_tol=0.00501)
    ):
        raise ValueError("美国国债和企业债公告无法在同日核对")
    if day in paired.index and not math.isclose(paired.at[day, "corp"], c["value"], abs_tol=1e-7):
        raise ValueError("企业债历史与当日公告冲突")
    if day > paired.index.max():
        paired.loc[day] = [treasury.at[day], c["value"]]
    return paired


def economic_package(sources: Path, receipts: Path, bonds: Path, now: datetime) -> dict:
    """Use the same two monthly vintages and same-day yields that the study inspected."""
    known = json.loads(receipts.read_bytes())
    hashes = {}
    dates = set()
    for key in ("vintage", "reference", "now"):
        if key == "now" and key not in known:
            continue
        raw = sources / (key + ".csv")
        metadata = known[key]
        digest = _fingerprint(raw)
        link = urlsplit(metadata["url"])
        dataset = "DSD_STES_REVISIONS@DF_STES_REVISIONS" if key == "vintage" else "DSD_STES@DF_CLI"
        if (
            metadata["sha256"] != digest
            or metadata["status"] != 200
            or metadata["bytes"] != raw.stat().st_size
            or link.scheme != "https"
            or link.netloc != "sdmx.oecd.org"
            or dataset not in link.path
        ):
            raise ValueError("经合组织表格和采集记录不相符")
        dates.add(_received(metadata["at"], now))
        hashes[key] = digest
    if len(dates) != 1:
        raise ValueError("当时版和现行表格需要同日核对")
    collected = dates.pop()
    mapping = {
        "CHN": "cn_bond_credit_spread.parquet",
        "USA": "fred_dbaa.parquet",
        "UST": "us_yield_curve.parquet",
    }
    hashes.update({code: _fingerprint(bonds / file) for code, file in mapping.items()})
    china = pd.read_parquet(bonds / mapping["CHN"], columns=["gov_3y", "mtn_aaa_3y"]).dropna()
    china.columns = ["gov", "corp"]
    gov = pd.read_parquet(bonds / mapping["UST"]).dgs10
    corp = pd.read_parquet(bonds / mapping["USA"]).baa
    us = pd.concat([gov.rename("gov"), corp.rename("corp")], axis=1).dropna()
    bulletin = sources / "fred-bulletin.json"
    if bulletin.is_file():
        hashes["bulletin"] = _fingerprint(bulletin)
        us = _published_bond(bulletin, gov, us, now)
    return prepare(
        pd.read_csv(sources / "vintage.csv"),
        pd.read_csv(sources / "reference.csv"),
        {"CHN": china, "USA": us},
        observed=collected,
        fingerprints=hashes,
    )


def process(
    kind: str,
    sources: Path,
    cache: Path,
    *,
    receipts: Path | None = None,
    bonds: Path | None = None,
    record: bool = False,
    now: datetime | None = None,
) -> dict:
    """By default validate the entire package in a separate temporary directory."""
    now = now or datetime.now(SH)
    if now.utcoffset() is None:
        raise ValueError("请使用带时区的核对时间")
    if kind == "policy":
        from .us_publications import import_releases

        return import_releases(sources, cache, now, record)
    if kind == "cycle":
        if not bonds or not receipts:
            raise ValueError("景气核对需要来源清单和同日债券公开报价")
        data = economic_package(sources, receipts, bonds, now)
        if record:
            preserve(data, cache / "macro_context/research_cycles")
        return {
            "用途": "主动研究",
            "核对日": data["date"],
            "保存已核对的资料": record,
            "发布月": data["markets"]["CHN"]["latest"],
            "版本数": {k: len(area["history"]) for k, area in data["markets"].items()},
        }
    if kind != "industry":
        raise ValueError("需要指定行业或经济发布版本")
    with TemporaryDirectory() as folder:
        import_industry(sources, Path(folder), now=now)
        checked = sector_sample(Path(folder), now.astimezone(SH).date())
        if record:
            import_industry(sources, cache, now=now)
            if sector_sample(cache, now.astimezone(SH).date()) != checked:
                raise ValueError("资料与预览不一致，暂不引用")
    return {
        "用途": "主动研究",
        "核对日": checked["primary"]["captured"],
        "保存已核对的资料": record,
        "中国样本": checked["accounts"]["n"],
        "美国基金样本": len(checked["primary"]["smh"]["stocks"]),
    }


def main():
    p = argparse.ArgumentParser(
        description="检查本地公开研究资料。默认只核对，经明确要求才保留新版本。"
    )
    p.add_argument("kind", choices=("cycle", "industry", "policy"))
    p.add_argument("--sources", type=Path, required=True)
    p.add_argument("--cache", type=Path, default=Path.home() / ".lei_signal_lab/cache")
    p.add_argument("--receipts", type=Path)
    p.add_argument("--bonds", type=Path)
    p.add_argument("--record", action="store_true")
    try:
        print(json.dumps(process(**vars(p.parse_args())), ensure_ascii=False, allow_nan=False))
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OSError,
        AttributeError,
        ImportError,
    ) as exc:
        p.error("原件、日期、版本或运行条件未核实，未确认导入结果。" + type(exc).__name__)


if __name__ == "__main__":
    main()
