"""Check historical holes in the actual price windows, separately from today's trading status."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .cn_trade_window import iso_day, unique

_FILE = "history-stoppages.json.gz"
_NOTICES = Path(__file__).resolve().parents[3] / "configs/cn-suspension-notices.v1.json"
_NOTICE_SHA = "5dc0cb265fc83ef055d1a3ead752f7085cb477b9201a548a12c6b50aa5ae4992"
_EM_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_EXCHANGES = {"SH": "069001001", "SZ": "069001002", "BJ": "069001017"}
_MAX = 4 * 1024**2


def required(listings, calendar, series, previous, cutoff):
    """Only historical holes affecting a computed mean count.

    The 200-price mean uses each security's own 200 most recent sessions
    with trades. The beginning therefore differs across names. For missing
    *new* dates qualify_tail already requires separate same-day evidence.
    """
    if len(calendar) < 200:
        raise ValueError("上证指数交易日不足，不能核对200次成交之间的缺口。")
    known = set(calendar)
    required_days = {}
    for symbol, ipo in listings.items():
        dates = [day for day, _ in series[symbol] if ipo <= day <= cutoff]
        first = bisect_right(dates, previous)
        if first == len(dates):
            continue
        start = dates[first - 199] if first >= 199 else ipo
        if start < calendar[0]:
            raise ValueError("指数交易日没有覆盖个股实际回看区间。")
        # All price dates counted by any new mean must be exchange dates.
        observed = set(dates[max(0, first - 199):])
        if not observed <= known:
            raise ValueError("收盘价出现在指数交易日以外。")
        gaps = set(calendar[bisect_left(calendar, start):bisect_right(calendar, previous)]) - observed
        if gaps:
            required_days[symbol] = gaps
    return required_days


def _notices(needs):
    """Closed intervals with the actual resumption date, reviewed against issuer PDFs."""
    if not any(s.startswith("bj") for s in needs):
        return {}
    raw = _NOTICES.read_bytes()
    if hashlib.sha256(raw).hexdigest() != _NOTICE_SHA:
        raise ValueError("停复牌公告汇总已有改动，需重新核验原公告。")
    result = defaultdict(set)
    for row in json.loads(raw, object_pairs_hook=unique)["notices"]:
        symbol = row["symbol"]
        first, end = iso_day(row["suspended_from"]), iso_day(row["resumed_on"])
        if (end <= first or not row["sources"]
                or any(d["code"] != symbol[2:] or iso_day(d["date"]) >= end for d in row["sources"])):
            raise ValueError("停复牌公告身份或日期不匹配。")
        result[symbol].update(d for d in needs.get(symbol, ()) if first <= d < end)
    return {k: v for k, v in result.items() if v}


def _remaining(needs, covered):
    return {s: d - covered.get(s, set()) for s, d in needs.items() if d - covered.get(s, set())}


def _periods(session, needs):
    """The provider may show only the most recent halt. Absence is never evidence."""
    if not needs:
        return {}
    day = min(min(days) for days in needs.values())
    response = session.get(_EM_URL, params={
        "sortColumns": "SUSPEND_START_DATE", "sortTypes": "-1", "pageSize": 1000, "pageNumber": 1,
        "reportName": "RPT_CUSTOM_SUSPEND_DATA_INTERFACE", "columns": "ALL",
        "source": "WEB", "client": "WEB", "filter": f"""(MARKET="全部")(DATETIME='{day}')""",
    }, timeout=12)
    response.raise_for_status()
    content = response.content
    if response.status_code != 200 or not 0 < len(content) < _MAX:
        raise ValueError("停复牌记录响应异常。")
    data = json.loads(content, object_pairs_hook=unique)
    table = data["result"]["data"]
    if (data["success"] is not True or data["code"] != 0 or not isinstance(table, list)
            or len(table) > 1000):
        raise ValueError("停复牌记录格式不完整。")
    keys = ("SECURITY_CODE", "SECUCODE", "SECURITY_TYPE_CODE", "TRADE_MARKET_CODE",
            "SUSPEND_START_DATE", "SUSPEND_START_TIME", "SUSPEND_END_TIME")
    wanted = {k[2:] for k in needs}
    return {"sha256": hashlib.sha256(content).hexdigest(), "from": day,
            "rows": [{k: row.get(k) for k in keys} for row in table if row.get("SECURITY_CODE") in wanted]}


def _closed_days(raw, needs, cutoff):
    """Refuse to infer a full day from an intraday stop or an expected reopening."""
    if not raw:
        return {}
    if (not re.fullmatch(r"[a-f0-9]{64}", raw["sha256"]) or not needs
            or raw["from"] != min(min(d) for d in needs.values()) or len(raw["rows"]) > 1000):
        raise ValueError("停复牌资料的日期或范围不一致。")
    covered = defaultdict(set)
    for row in raw["rows"]:
        ticker = row["SECURITY_CODE"]
        exchange = str(row["SECUCODE"])[-2:]
        symbol = exchange.lower() + ticker
        if (symbol not in needs or exchange not in _EXCHANGES or row["SECUCODE"] != ticker + "." + exchange
                or row["SECURITY_TYPE_CODE"] != "058001001"
                or not re.fullmatch(_EXCHANGES[exchange] + ("" if exchange == "BJ" else "[0-9]{3}"),
                                    str(row["TRADE_MARKET_CODE"]))):
            continue
        first = row["SUSPEND_START_TIME"] or ""
        end = row["SUSPEND_END_TIME"] or ""
        if (len(first) != 19 or len(end) != 19 or first[10:] != " 09:30:00" or end[10:] != " 15:00:00"
                or row["SUSPEND_START_DATE"] != first[:10] + " 00:00:00"):
            continue
        begin, last = iso_day(first[:10]), iso_day(end[:10])
        if begin <= last <= cutoff:
            covered[symbol].update(d for d in needs[symbol] if begin <= d <= last)
    return {s: dates for s, dates in covered.items() if dates}


def _select(needs, periods, cutoff):
    first = _notices(needs)
    rest = _remaining(needs, first)
    if not rest:
        if periods:
            raise ValueError("停复牌记录超出需核范围。")
        return first, {}, rest
    second = _closed_days(periods, rest, cutoff)
    return first, second, _remaining(rest, second)


def _count(days):
    return sum(map(len, days.values()))


def _verify(needs, data, cutoff):
    from .cn_breadth_evidence import verified_halts

    first, second, rest = _select(needs, data["periods"], cutoff)
    if (set(data["baostock"]) != rest.keys() or data["cutoff"] != cutoff
            or data["notice_sha256"] != (_NOTICE_SHA if first else None)
            or datetime.fromisoformat(data["received_at"]).utcoffset() is None):
        raise ValueError("历史缺口的核查对象或时间与本次收盘不符。")
    for symbol, days in rest.items():
        if symbol.startswith("bj") or not days <= verified_halts(symbol, data["baostock"][symbol]):
            raise ValueError("个股历史收盘有缺失，无法证实全天停牌。")
    return {"symbols": len(needs), "days": _count(needs), "notice_days": _count(first),
            "closed_period_days": _count(second), "status_days": _count(rest)}


def collect(output, receipt, session, listings, calendar, series, *, status_query):
    """Record and verify only the dates actually needed by computed means."""
    cutoff = receipt["cutoff"]
    needs = required(listings, calendar, series, receipt["old_last_date"], cutoff)
    data = {"cutoff": cutoff, "periods": {}, "baostock": {}, "notice_sha256": None}
    first = _notices(needs)
    if first:
        data["notice_sha256"] = _NOTICE_SHA
    other = _remaining(needs, first)
    try:
        data["periods"] = _periods(session, other)
        known = _closed_days(data["periods"], other, cutoff)
    except Exception as exc:
        # Independent daily trading statuses can close gaps even when the table is offline.
        data["unavailable"] = type(exc).__name__
        data["periods"], known = {}, {}
    rest = _remaining(other, known)
    if len(rest) > 400 or any(s.startswith("bj") for s in rest):
        receipt["unconfirmed_history"] = {k: sorted(v) for k, v in rest.items()}
        raise ValueError("待核个股历史成交日超出可核范围，保留上次结果。")
    if rest:
        queries = [{"symbol": s, "start": min(days), "end": max(days)} for s, days in sorted(rest.items())]
        result, errors = status_query(queries)
        if errors or result.keys() != rest.keys():
            receipt["unconfirmed_history"] = sorted(errors.keys() | (rest.keys() - result.keys()))
            raise ValueError("个股的历史交易状态未查全。")
        data["baostock"] = {s: [r for r in rows if r["date"] in rest[s]] for s, rows in result.items()}
    data["received_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) >= _MAX:
        raise ValueError("历史停牌依据超过保存上限。")
    with (Path(output) / "raw" / _FILE).open("xb") as stream:
        stream.write(gzip.compress(encoded, mtime=0))
    receipt["history_status_sha256"] = hashlib.sha256(encoded).hexdigest()
    receipt["history_status"] = _verify(needs, data, cutoff)


def replay(directory, receipt, listings, calendar, series, previous):
    from .cn_breadth_evidence import _raw

    needs = required(listings, calendar, series, previous, receipt["cutoff"])
    data = json.loads(_raw(directory, _FILE, receipt["history_status_sha256"]), object_pairs_hook=unique)
    summary = _verify(needs, data, receipt["cutoff"])
    if summary != receipt["history_status"]:
        raise ValueError("历史成交缺口重算与记录不一致。")
    return summary
