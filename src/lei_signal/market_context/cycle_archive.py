"""Append-only, explicitly imported research snapshots. No network or daily feed."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date
from pathlib import Path

import pandas as pd

ROOT = Path.home() / ".lei_signal_lab" / "cache" / "macro_context" / "research_cycles"
AREAS = {"CHN": "中国", "USA": "美国"}
VERSION = 1


def _series(frame: pd.DataFrame, name: str) -> pd.Series:
    x = frame.loc[frame.MEASURE.eq(name) & frame.ADJUSTMENT.eq("AA")]
    required = {
        "FREQ": "M",
        "UNIT_MEASURE": "IX",
        "ACTIVITY": "_Z",
        "TRANSFORMATION": "IX",
        "TIME_HORIZ": "_Z",
        "METHODOLOGY": "H",
        "OBS_STATUS": "A",
        "UNIT_MULT": 0,
    }
    if x.empty or any(not x[col].eq(expected).all() for col, expected in required.items()):
        raise ValueError("需要经合组织同一口径的月度指数")
    values = x.set_index("TIME_PERIOD").OBS_VALUE.astype(float).sort_index()
    values.index = pd.PeriodIndex(values.index, freq="M")
    if not values.index.is_unique or not all(math.isfinite(v) and v > 0 for v in values):
        raise ValueError("指数有重复月份或无效读数")
    return values


def _confidence(company: pd.Series, consumer: pd.Series) -> dict:
    common = company.index.intersection(consumer.index)
    if common.empty:
        raise ValueError("企业与消费者没有可比月份")
    month = common.max()
    return {
        "month": str(month),
        "company": company.at[month],
        "consumer": consumer.at[month],
        "company_latest": [str(company.index.max()), company.iloc[-1]],
        "consumer_latest": [str(consumer.index.max()), consumer.iloc[-1]],
    }


def _rates(rates: pd.DataFrame, observed: date) -> dict:
    from lei_signal.strategy_lab.economic_cycle import financing

    if rates.index.max().date() > observed or not rates.index.equals(rates.index.normalize()):
        raise ValueError("债券报价应为采集日及以前的本地日期")
    row = financing(rates, month_ends=False).iloc[0]
    return {
        **{k: row[k].date().isoformat() for k in ("quote", "prev_quote")},
        **{k: float(row[k]) for k in ("gov", "corp", "prev_gov", "prev_corp", "dg", "dc", "ds")},
    }


def prepare(
    vintages: pd.DataFrame,
    current: pd.DataFrame,
    yields: dict[str, pd.DataFrame],
    *,
    observed: date,
    fingerprints: dict[str, str],
) -> dict:
    """Keep the archived monthly vintages independent of today's revised data."""
    from lei_signal.strategy_lab.economic_cycle import latest_per_edition

    if set(vintages.REF_AREA) != set(AREAS) or set(current.REF_AREA) != set(AREAS):
        raise ValueError("需要中美两地完整的发布和对照资料")
    if not {"vintage", "reference", *AREAS}.issubset(fingerprints) or not all(
        re.fullmatch(r"[0-9a-f]{64}", digest) for digest in fingerprints.values()
    ):
        raise ValueError("缺少来源文件校验记录")
    markets = {}
    for code in AREAS:
        editions = latest_per_edition(vintages.loc[vintages.REF_AREA.eq(code)])
        edition = editions.index.max()
        if edition > pd.Period(observed, freq="M"):
            raise ValueError("采集日早于发布版本")
        latest = editions.iloc[-1]
        area = current.loc[current.REF_AREA.eq(code)]
        cli, company, consumer = (_series(area, name) for name in ("LI", "BCICP", "CCICP"))
        if max(company.index.max(), consumer.index.max()) >= edition:
            raise ValueError("信心资料晚于所核对的发布版本")
        period = latest.period
        # The archive returns two decimal places. Never splice higher precision into older vintages.
        if cli.index.max() != period or any(
            when not in cli.index or abs(cli.at[when] - value) > 0.00501
            for when, value in ((period, latest.level), (period - 3, latest.prior))
        ):
            raise ValueError("现行表和发布版本的月份或读数不一致")
        history = {
            str(e): [str(row.period), row.level, row.prior] for e, row in editions.iterrows()
        }
        markets[code] = {
            "latest": str(edition),
            "history": history,
            "current": {str(t): v for t, v in cli.items()},
            "confidence": _confidence(company, consumer),
            "rates": _rates(yields[code], observed),
        }
    if len({v["latest"] for v in markets.values()}) != 1:
        raise ValueError("两个市场的最新发布版本未对齐")
    return {
        "version": VERSION,
        "date": observed.isoformat(),
        "sources": fingerprints,
        "markets": markets,
    }


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _validate(record: dict) -> None:
    """Check the snapshot before writing and again at use, even when the filename matches."""
    try:
        observed = date.fromisoformat(record["date"])
        markets, sources = record["markets"], record["sources"]
        if (
            record["version"] != VERSION
            or set(markets) != set(AREAS)
            or not {"vintage", "reference", *AREAS}.issubset(sources)
            or not all(re.fullmatch("[0-9a-f]{64}", v) for v in sources.values())
            or len({m["latest"] for m in markets.values()}) != 1
        ):
            raise ValueError("市场、版本或原件不符")
        for data in markets.values():
            history, current, edition = data["history"], data["current"], data["latest"]
            if max(history) != edition or edition > str(observed)[:7]:
                raise ValueError("最新版本与采集月份冲突")
            for e, (period, level, base) in history.items():
                if (
                    not all(re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", t) for t in (e, period))
                    or period >= e
                    or not all(math.isfinite(v) and v > 0 for v in (level, base))
                ):
                    raise ValueError("发布版本的年月或读数无效")
            period, level, base = history[edition]
            earlier = str(pd.Period(period, freq="M") - 3)
            if (
                max(current) != period
                or not all(math.isfinite(v) and v > 0 for v in current.values())
                or abs(current[period] - level) > 0.00501
                or abs(current[earlier] - base) > 0.00501
            ):
                raise ValueError("现行表与所标版本不符")
            c, rates = data["confidence"], data["rates"]
            if (
                not c["month"] < edition
                or not all(math.isfinite(c[k]) and c[k] > 0 for k in ("company", "consumer"))
                or not date.fromisoformat(rates["prev_quote"])
                < date.fromisoformat(rates["quote"])
                <= observed
                or not all(
                    math.isclose(rates[k], val, abs_tol=1e-7)
                    for k, val in (
                        ("dc", rates["corp"] - rates["prev_corp"]),
                        ("dg", rates["gov"] - rates["prev_gov"]),
                        ("ds", rates["dc"] - rates["dg"]),
                    )
                )
            ):
                raise ValueError("信心或债券资料日期与读数不一致")
    except (TypeError, KeyError, AttributeError, IndexError, OverflowError) as exc:
        raise ValueError("经济资料缺少必要字段") from exc


def read_archive(directory: Path = ROOT) -> dict:
    files = sorted(directory.glob("cycle-*.json"))
    if not files:
        raise FileNotFoundError("尚未核对本地景气资料")
    src = files[-1]
    raw = src.read_bytes()
    record = json.loads(raw)
    _validate(record)
    if src.name != f"cycle-{record['date']}-{_digest(raw)}.json" or (
        len(files) > 1 and files[-2].name.startswith(f"cycle-{record['date']}-")
    ):
        raise ValueError("本地经济资料校验失败")
    return record


def preserve(record: dict, directory: Path = ROOT) -> Path:
    """One source snapshot per collection day. Reject upstream rewrites to recorded editions."""
    _validate(record)
    raw = json.dumps(
        record, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()
    directory.mkdir(exist_ok=True, parents=True)
    when = date.fromisoformat(record["date"])
    dst = directory / f"cycle-{when.isoformat()}-{_digest(raw)}.json"
    if dst.is_file() and dst.read_bytes() == raw:
        return dst
    if any(directory.glob("cycle-*.json")):
        old = read_archive(directory)
        if when <= date.fromisoformat(old["date"]):
            raise ValueError("同日冲突或倒序写入，保留原资料")
        for code, prev in old["markets"].items():
            new = record["markets"][code]
            if any(new["history"].get(k) != v for k, v in prev["history"].items()):
                raise ValueError("旧发布版本缺失或发生变化，需先核实来源")
            if new["rates"]["quote"] < prev["rates"]["quote"]:
                raise ValueError("债券最新共同报价倒退，原资料保留")
    # Exclusive creation also prevents an identical concurrent request replacing anything.
    with dst.open("xb") as f:
        f.write(raw)
    if read_archive(directory) != record:
        raise ValueError("未能读回核对经济资料")
    return dst
