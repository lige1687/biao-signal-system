"""Rebuild the exact domestic breadth update from its bounded, local source records."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from .cn_trade_window import iso_day, number, parse_rows, unique

COLLECTOR = "direct_http_with_replay_v3"
_PRICES = "http-prices.jsonl.gz"
_STATUSES = "trading-status.json.gz"
_MAX_FILE = 100 * 1024**2
_MAX_ROW = 256 * 1024
_MAX_JSON = 4 * 1024**2


def check_calendar(calendar, previous, cutoff):
    """A dated index file must not skip an entire expected market session."""
    from .observation_sessions import YEARS, _sessions

    years = YEARS["CN"]
    start, end = iso_day(previous), iso_day(cutoff)
    if int(end[:4]) not in years:
        raise ValueError("等待核对新年度休市日。")
    # A missing past day also lengthens every affected moving average.
    if (start > end or start not in calendar or calendar != sorted(set(calendar))
            or calendar[-1] > end or any(iso_day(d) != d for d in calendar)):
        raise ValueError("指数历史与核对日期不符。")
    known = [d for d in _sessions("CN", years) if calendar[0] <= d <= end]
    if [d for d in calendar if int(d[:4]) in years] != known:
        raise ValueError("上证指数日期与已核交易日历不符。")


def verified_halts(symbol, rows):
    """Require an explicit nontrading status, correct identity and no contradictory volume."""
    if not isinstance(rows, list) or len(rows) > 300:
        raise ValueError("停牌查询的行数或格式不符。")
    seen = set()
    halted = set()
    for row in rows:
        day = iso_day(row["date"])
        if (day in seen or row["code"] != f"{symbol[:2]}.{symbol[2:]}"
                or row["tradestatus"] not in {"0", "1"}):
            raise ValueError("停牌日期、代码或交易状态冲突。")
        seen.add(day)
        if row["tradestatus"] == "0":
            if any(number(row[k] or "0") for k in ("volume", "amount")):
                raise ValueError("停牌记录与成交量额矛盾。")
            halted.add(day)
    return halted


def store_prices(output, receipt, index, series, failed):
    target = output / "raw" / _PRICES
    digest = hashlib.sha256()
    keys = sorted(series.keys() - failed.keys())
    with target.open("xb") as f:
        for key in ["sh000001", *keys]:
            rows = index if key == "sh000001" else series[key]
            blob = rows.compressed_record
            if f.tell() + len(blob) >= _MAX_FILE:
                raise ValueError("逐股原件达到本次保存上限。")
            f.write(blob)
            digest.update(blob)
    receipt["price_records"] = {"file": _PRICES, "sha256": digest.hexdigest(),
                                "bytes": target.stat().st_size, "securities": len(keys)}


def store_halts(output, receipt, status_rows):
    blob = json.dumps(status_rows, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    if len(blob) >= _MAX_JSON:
        raise ValueError("停牌核对超出本次保存范围。")
    with (output / "raw" / _STATUSES).open("xb") as f:
        f.write(gzip.compress(blob, mtime=0))
    receipt["trading_status_sha256"] = hashlib.sha256(blob).hexdigest()


def _path(directory, name):
    file = directory / name
    if (file.is_symlink() or file.resolve() != file or not file.is_file()
            or not 0 < file.stat().st_size < _MAX_FILE):
        raise ValueError("缺少原件或保存范围有变。")
    return file


def _raw(directory, name, digest):
    with gzip.open(_path(directory, name), "rb") as f:
        blob = f.read(_MAX_JSON)
    if len(blob) >= _MAX_JSON or hashlib.sha256(blob).hexdigest() != digest:
        raise ValueError("本批行情或成分原件有变化。")
    return blob


def _status(directory, receipt, listings):
    from .cn_breadth_refresh import parse_snapshot

    statuses = defaultdict(set)
    packet = _raw(directory, _STATUSES, receipt["trading_status_sha256"])
    by_code = json.loads(packet, object_pairs_hook=unique)
    if not by_code.keys() <= listings.keys():
        raise ValueError("停牌核对名单超出本次证券范围。")
    for symbol, rows in by_code.items():
        for day in verified_halts(symbol, rows):
            statuses[day].add(symbol)
    covered = set()
    for check in receipt.get("snapshots", []):
        if not re.fullmatch(r"snapshot-[0-9]{3}\.txt\.gz", check["raw"]):
            raise ValueError("报价原件位置不符。")
        tickers = check["symbols"]
        if len(tickers) != len(set(tickers)) or not set(tickers) <= listings.keys() or covered.intersection(tickers):
            raise ValueError("停牌核对范围重复或越界。")
        covered.update(tickers)
        data = _raw(directory, check["raw"], check["sha256"])
        day = receipt["cutoff"]
        statuses[day].update(parse_snapshot(data, day, tickers))
    return statuses


def _rebuild(directory, receipt, listings, calendar, index_source, summary):
    info = receipt["price_records"]
    file = _path(directory, _PRICES)
    if info["file"] != _PRICES or info["bytes"] != file.stat().st_size:
        raise ValueError("逐股原件位置或大小有变化。")
    failures = summary["failures"]
    if (failures != receipt.get("http_failures", {}) or not failures.keys() <= listings.keys()
            or info["securities"] != len(listings) - len(failures)):
        raise ValueError("缺失证券或数量不一致。")
    order = ["sh000001", *sorted(listings.keys() - failures.keys())]
    series = {symbol: [] for symbol in failures}
    sources = Counter()
    with file.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != info["sha256"]:
        raise ValueError("逐股原件有变化。")
    with gzip.open(file, "rb") as stream:
        for i, symbol in enumerate(order):
            raw = stream.readline(_MAX_ROW)
            if not raw.endswith(b"\n") or len(raw) >= _MAX_ROW:
                raise ValueError("逐股原件有缺失或超出范围。")
            record = json.loads(raw, object_pairs_hook=unique)
            if record["symbol"] != symbol:
                raise ValueError("行情与证券代码顺序不符。")
            rows, _ = parse_rows(record, receipt["cutoff"])
            if not i:
                if record["provider"] != index_source or [d for d, _ in rows] != calendar:
                    raise ValueError("交易日与指数日期不符。")
            else:
                series[symbol] = rows
                sources[record["provider"]] += 1
        if stream.read(1):
            raise ValueError("有额外未登记的证券。")
    if (dict(sources) != receipt["http_source_counts"]
            or dict(sources) != summary["source_counts"]
            or sum(len(s) for s in series.values()) != summary["total_rows"]
            or len(summary["prior_issues"]) != receipt["http_retry_or_fallback_count"]):
        raise ValueError("逐股提供方、重试或报价总数不一致。")
    return series


def replay(output, receipt, before, candidate):
    """No network, installed series or live state allowed. Recheck every accepted date."""
    from .cn_breadth_refresh import SYMBOL, qualify_tail

    directory = Path(output).resolve() / "raw"
    if receipt.get("collector") != COLLECTOR:
        raise ValueError("本次行情没有可复算的记录。")
    cutoff = iso_day(receipt["cutoff"])
    def read(name, key):
        return json.loads(_raw(directory, name, receipt[key]), object_pairs_hook=unique)
    listings = read("official-listings.json.gz", "official_listings_sha256")
    summary = read("http-kline-summary.json.gz", "http_summary_sha256")
    index = read("index-http.json.gz", "index_sha256")
    if (not len(listings) == summary["universe"] == receipt["official_universe_count"]
            or "sh000001" in listings or len(listings) > 20000
            or any(not SYMBOL.fullmatch(k) or not iso_day(v) for k, v in listings.items())):
        raise ValueError("交易所上市名单的证券或数量不符。")
    calendar = index["calendar"]
    check_calendar(calendar, before[-1]["date"], cutoff)
    status = _status(directory, receipt, listings)
    series = _rebuild(directory, receipt, listings, calendar, index["source"], summary)
    from .cn_breadth_suspensions import replay as replay_history

    if receipt["old_last_date"] != before[-1]["date"]:
        raise ValueError("历史续接日期和已保存结果不一致。")
    historical = replay_history(directory, receipt, listings, calendar, series, before[-1]["date"])
    new, audit = qualify_tail(before, listings, calendar, series, cutoff, status, allow_partial=True)
    dates = [r["date"] for r in new[len(before):]]
    complete = all(day in dates for day in calendar if before[-1]["date"] < day <= cutoff)
    if (new != candidate or audit != receipt["daily_audit"] or dates != receipt["new_dates"]
            or receipt["status"] != ("ready" if complete else "partial")):
        raise ValueError("逐股重算与待写入的比例、股票只数或日期不一致。")
    return {"securities": len(listings), "dates": dates, "historical_stoppages": historical,
            "price_records_sha256": receipt["price_records"]["sha256"]}
