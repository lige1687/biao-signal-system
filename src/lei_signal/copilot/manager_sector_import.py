"""Build one local 13F sector quarter from the ZipLime Parquet cache.

Pass the cache root with ``13f_managers/YYYY.parquet`` files partitioned by
knowledge year in UTC, plus the three security and sector lookup files. The
snapshot date is an inclusive UTC date. The source digest hashes a sorted
manifest of ``relative path<TAB>file SHA-256<LF>`` for the files read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from datetime import date
from io import BytesIO
from pathlib import Path

import pandas as pd
from pandas.api.types import infer_dtype, is_bool_dtype, is_numeric_dtype
from pyarrow import ArrowException, parquet

from lei_signal.copilot.manager_sector_history import (
    _METHOD,
    _QUARTER_ENDS,
    _SAMPLE,
    _SECTORS,
    _day,
)

_POSITIONS = (
    "knowledge_date",
    "period_of_report",
    "manager",
    "manager_cik",
    "cusip",
    "ticker",
    "ticker_at_filing",
    "value_usd",
    "value_flagged",
    "is_etf",
    "status",
)
_OTHER = ("Materials", "Utilities", "Real Estate")
_EXCLUDED = ("Funds & Trusts", "Shell & Blank Check", "Government", "Unclassified")
_STATUS = ("ADDED", "NEW", "REDUCED", "EXITED", "UNCHANGED", "SNAPSHOT")
_BERKSHIRE_CIK = 1067983
_SOURCE_SECTION = (
    "13f_managers/*.parquet + cusip_map.parquet + "
    "ind_classification.parquet + ind_by_ticker.parquet"
)


def _utc_times(series: pd.Series) -> pd.Series:
    if not isinstance(series.dtype, pd.DatetimeTZDtype) or series.isna().any():
        raise ValueError(f"缺少有效的原资料时间（{series.name}）")
    return series.dt.tz_convert("UTC")


def _position_count(rows: pd.DataFrame, positive: pd.DataFrame, managers: pd.Series) -> int | None:
    """Count underrepresentation against the latest disclosed position counts."""
    if not is_numeric_dtype(rows["n_positions"]) or is_bool_dtype(rows["n_positions"]):
        return None
    rows = rows.loc[rows["manager"].isin(managers)]
    latest = rows.groupby("manager")["knowledge_date"].transform("max")
    counts = rows.loc[rows["knowledge_date"].eq(latest)].groupby("manager")["n_positions"]
    expected = counts.max()
    actual = positive.groupby("manager").size().reindex(expected.index)
    if (
        not counts.nunique().eq(1).all()
        or not expected.map(math.isfinite).all()
        or not (expected.gt(0) & expected.mod(1).eq(0)).all()
        or actual.gt(expected).any()
    ):
        return None
    return int(actual.lt(expected).sum())


def _weights(positions: pd.DataFrame) -> dict[str, float]:
    totals = positions.groupby("sector")["value_usd"].sum()
    denominator = float(totals.sum())
    totals["Other"] = totals.reindex(_OTHER, fill_value=0).sum()
    return {
        sector: round(float(totals.get(sector, 0)) / denominator * 100, 2) for sector in _SECTORS
    }


def build_quarter(cache_dir: Path, period_end: date, as_of: date) -> dict:
    """Return one compatible quarter without altering the source or destination."""
    if type(period_end) is not date or (period_end.month, period_end.day) not in _QUARTER_ENDS:
        raise ValueError("报告日期必须是季度最后一天")
    if type(as_of) is not date or as_of <= period_end:
        raise ValueError("资料日期必须晚于报告季度末")

    digests: dict[str, str] = {}

    def read(name: str, columns: tuple[str, ...], optional: tuple[str, ...] = ()) -> pd.DataFrame:
        try:
            content = (cache_dir / name).read_bytes()
            source = parquet.ParquetFile(BytesIO(content))
            available = {*source.schema_arrow.names}
            if not available.issuperset(columns):
                raise ValueError("缺少原资料字段")
            table = source.read(columns=[*columns, *(col for col in optional if col in available)])
            frame = table.to_pandas().reindex(columns=[*columns, *optional])
        except (OSError, ValueError, TypeError, ArrowException) as exc:
            raise ValueError(f"无法读取原资料（{name}）") from exc
        digests[name] = hashlib.sha256(content).hexdigest()
        return frame

    positions = []
    for path in sorted((cache_dir / "13f_managers").glob("*.parquet")):
        if not re.fullmatch(r"[0-9]{4}", path.stem):
            continue
        year = int(path.stem)
        if not period_end.year <= year <= as_of.year:
            continue
        frame = read(f"13f_managers/{path.name}", _POSITIONS, ("n_positions", "weight"))
        reports = pd.to_datetime(frame["period_of_report"], errors="coerce")
        if reports.isna().any():
            raise ValueError("持仓记录缺少有效的报告日期")
        frame = frame.loc[reports.dt.date.eq(period_end)].copy()
        published = _utc_times(frame["knowledge_date"])
        if not published.dt.year.eq(year).all() or published.dt.date.le(period_end).any():
            raise ValueError("持仓记录申报日期与季度或资料分年不一致")
        positions.append(frame.loc[published.dt.date.le(as_of)])
    if not positions or all(frame.empty for frame in positions):
        raise ValueError("本机缺少该季度在资料日期内已披露的持仓")

    rows = pd.concat(positions, ignore_index=True)
    if not rows["status"].isin(_STATUS).all():
        raise ValueError("原资料包含未知的持仓记录状态")
    holdings = rows.loc[rows["status"].ne("SNAPSHOT"), [*_POSITIONS, "weight"]].drop_duplicates()
    active_values = holdings.loc[holdings["status"].ne("EXITED"), "value_usd"]
    if (
        infer_dtype(holdings["manager"]) != "string"
        or not holdings["manager"].str.strip().str.len().gt(0).fillna(False).all()
        or infer_dtype(holdings["cusip"]) != "string"
        or not holdings["cusip"].str.fullmatch(r"[0-9A-Z*@#]{9}", na=False).all()
        or not is_numeric_dtype(holdings["value_usd"])
        or is_bool_dtype(holdings["value_usd"])
        or active_values.isna().any()
        or not active_values.map(math.isfinite).all()
    ):
        raise ValueError("持仓记录缺少有效的机构、证券编号或市值")
    holdings["dotted"] = (
        holdings["ticker"].astype("string").str.contains(".", regex=False, na=False)
    )
    identity = ["manager", "cusip"]
    priority = ["knowledge_date", "dotted"]
    if holdings.duplicated([*identity, *priority]).any():
        raise ValueError("同一机构同一申报时刻的证券记录无法去重")
    latest = holdings.sort_values(priority, ascending=[True, False]).drop_duplicates(
        identity, keep="last"
    )
    positive = latest.loc[latest["value_usd"].gt(0) & latest["status"].ne("EXITED")]
    if any(
        infer_dtype(positive[key], skipna=False) != "boolean" for key in ("value_flagged", "is_etf")
    ):
        raise ValueError("持仓记录缺少市值或交易型基金标记")
    clean = positive.loc[~positive["value_flagged"].astype(bool)].copy()

    def lookup(name: str, keys: tuple[str, ...], date_fields: tuple[str, ...]) -> pd.DataFrame:
        table = read(name, (*keys, *date_fields, "inserted_at"))
        timestamp = _utc_times(table["inserted_at"])
        if table.empty or timestamp.dt.date.gt(as_of).any():
            raise ValueError(f"参考资料为空或晚于资料日期（{name}）")
        for field in date_fields:
            dates = pd.to_datetime(table[field].dropna(), errors="coerce")
            if dates.isna().any() or dates.dt.date.gt(as_of).any():
                raise ValueError(f"参考资料日期无效（{name}）")
        return table

    cusips = lookup("cusip_map.parquet", ("cusip", "cik", "ticker"), ("first_seen", "last_seen"))
    companies = lookup("ind_classification.parquet", ("cik", "sector"), ("first_seen", "stated_on"))
    tickers = lookup("ind_by_ticker.parquet", ("ticker", "sector"), ("valid_from", "valid_to"))

    def mapping(frame: pd.DataFrame, key: str, field: str) -> pd.Series:
        pairs = frame[[key, field]].dropna()
        if any(infer_dtype(pairs[column]) not in {"string", "empty"} for column in pairs):
            raise ValueError("参考资料的证券编号或行业格式无效")
        return pairs.drop_duplicates(key, keep="last").set_index(key)[field]

    companies_by_cik = mapping(companies, "cik", "sector")
    sectors_by_ticker = mapping(tickers, "ticker", "sector")
    sector = clean["cusip"].map(mapping(cusips, "cusip", "cik")).map(companies_by_cik)
    sector = sector.fillna(clean["ticker"].map(sectors_by_ticker))
    sector = sector.fillna(clean["ticker_at_filing"].map(sectors_by_ticker))
    cusip_tickers = clean["cusip"].map(mapping(cusips, "cusip", "ticker"))
    clean["sector"] = sector.fillna(cusip_tickers.map(sectors_by_ticker))
    eligible = clean.loc[~clean["is_etf"].astype(bool) & ~clean["sector"].isin(_EXCLUDED)].copy()
    if (
        infer_dtype(eligible["manager_cik"]) != "string"
        or not eligible["manager_cik"].str.fullmatch(r"[0-9]{1,10}", na=False).all()
    ):
        raise ValueError("持仓记录缺少有效的机构申报编号")
    eligible["manager_cik"] = eligible["manager_cik"].astype(int)
    classified = eligible.dropna(subset=["sector"])
    identifiers = sorted(classified["manager_cik"].unique())
    roster = hashlib.sha256("\n".join(map(str, identifiers)).encode("ascii")).hexdigest()
    if (
        len(identifiers) != _SAMPLE["n_managers"]
        or roster != _SAMPLE["roster_sha256"]
        or len(eligible[["manager", "manager_cik"]].drop_duplicates()) != len(identifiers)
        or eligible["manager"].nunique() != len(identifiers)
    ):
        raise ValueError("该季度已归类个股的机构名单与已核的26家不一致")
    if not classified["sector"].isin((set(_SECTORS) - {"Other"}).union(_OTHER)).all():
        raise ValueError("该季度个股使用了未核对的行业分类")

    total = float(eligible["value_usd"].sum())
    mapped_total = float(classified["value_usd"].sum())
    if not math.isfinite(total) or not 0 < mapped_total <= total:
        raise ValueError("原资料个股总市值无效")
    coverage = round(mapped_total / total * 100, 2)
    if coverage == 0:
        raise ValueError("个股归类覆盖率不足以按现有口径发布")
    without_berkshire = classified.loc[classified["manager_cik"].ne(_BERKSHIRE_CIK)]
    # This is reported position weight before excluding funds, not the
    # classification rate within the much smaller set of eligible stocks.
    minimum = None
    w = clean["weight"]
    if is_numeric_dtype(w) and not is_bool_dtype(w) and w.between(0, 1).fillna(False).all():
        recorded = clean.groupby("manager")["weight"].sum()
        if recorded.between(0, 1.00001).all():
            minimum = round(float(recorded.min()) * 100, 2)
    artifact = str(cache_dir.resolve())
    if len(artifact) > 500:
        raise ValueError("原资料目录路径过长")
    manifest = "".join(f"{name}\t{digest}\n" for name, digest in sorted(digests.items()))
    return {
        "schema_version": 1,
        "method": _METHOD,
        "sample": {"n_managers": len(identifiers), "roster_sha256": roster},
        "source": {
            "artifact": artifact,
            "section": _SOURCE_SECTION,
            "sha256": hashlib.sha256(manifest.encode("utf-8")).hexdigest(),
            "as_of": as_of.isoformat(),
        },
        "quarters": [
            {
                "period_end": period_end.isoformat(),
                "coverage_pct": coverage,
                "minimum_recorded_pct": minimum,
                "weights": _weights(classified),
                "weights_without_berkshire": _weights(without_berkshire),
                "incomplete_manager_count": _position_count(rows, positive, classified["manager"]),
            }
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="从本机原资料复算一季机构个股行业占比")
    parser.add_argument("--cache-dir", required=True, type=Path)
    parser.add_argument("--period-end", required=True)
    parser.add_argument("--as-of", required=True)
    args = parser.parse_args()
    try:
        result = build_quarter(args.cache_dir, _day(args.period_end), _day(args.as_of))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
