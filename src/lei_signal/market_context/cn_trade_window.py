"""Strict daily stock windows and replay inputs. No time-series or cache writes here."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from bisect import bisect_right
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import lru_cache
from urllib.parse import parse_qs, urlsplit

_SOURCES = {"sina_qfq", "tencent_proxy", "eastmoney"}
_NUMBER = re.compile(r"[0-9]{1,22}(?:\.[0-9]{1,24})?")
_SYMBOL = re.compile(r"(?:sh|sz|bj)[0-9]{6}")
_SUM = re.compile(r"[a-f0-9]{64}")
_ONE = Decimal("1")
_SCALE = Decimal("0.0001")


def unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("原件含重复字段。")
    return data


@lru_cache(maxsize=4096)
def iso_day(text):
    if not isinstance(text, str) or date.fromisoformat(text).isoformat() != text:
        raise ValueError("日期格式不完整。")
    return text


def number(value):
    text = str(value)
    if not _NUMBER.fullmatch(text):
        raise ValueError("行情或复权数字无效。")
    return Decimal(text)


def body_bytes(response):
    response.raise_for_status()
    if response.status_code != 200 or not 1 <= len(response.content) <= 512 * 1024:
        raise ValueError("原始响应状态或长度异常。")
    return response.content


def quoted_response(response, endpoint, params):
    """Sina daily rows do not repeat the symbol. Bind the final request to it."""
    source = urlsplit(response.url)
    query = parse_qs(source.query, keep_blank_values=True, strict_parsing=True)
    wanted = {key: [str(value)] for key, value in params.items()}
    if (source.scheme != "https" or source._replace(query="").geturl() != endpoint
            or query != wanted or getattr(response, "history", ())):
        raise ValueError("行情来源、证券代码或价格口径与请求不符。")
    return body_bytes(response)


def validate_actions(data):
    if (not isinstance(data, dict) or set(data) != {"total", "data"}
            or type(data["total"]) is not int or not isinstance(data["data"], list)
            or data["total"] != len(data["data"]) or data["total"] > 1024):
        raise ValueError("除权记录数与原件不一致。")
    out = []
    for item in data["data"]:
        if not isinstance(item, dict) or set(item) != {"d", "f"}:
            raise ValueError("除权记录包含未核实的字段。")
        day, factor = iso_day(item["d"]), number(item["f"])
        if factor <= 0 or (out and day >= out[-1][0]):
            raise ValueError("除权日期重复、次序或系数异常。")
        out.append((day, factor))
    if out and (out[-1][0] != "1900-01-01" or out[0][1] != _ONE):
        raise ValueError("缺少除权起点或最后一期系数不符。")
    return list(reversed(out))


def sina_actions(content: bytes, symbol: str):
    """Only an explicit empty list with total=0 counts as no adjustment."""
    if not _SYMBOL.fullmatch(symbol):
        raise ValueError("除权证券代码不符。")
    first = content.split(b"\n", 1)[0].strip().rstrip(b";")
    prefix = f"var {symbol}qfq=".encode("ascii")
    if not first.startswith(prefix):
        raise ValueError("除权原件与证券不匹配。")
    data = json.loads(first[len(prefix):], object_pairs_hook=unique)
    validate_actions(data)
    return data


def _sina_rows(content):
    match = re.fullmatch(rb"\s*(?:/\*.*?\*/\s*)?var\((.*)\);?\s*", content, re.S)
    if not match:
        raise ValueError("日线格式不符。")
    items = json.loads(match[1], object_pairs_hook=unique)
    if not isinstance(items, list):
        raise ValueError("日线记录不完整。")
    return [[item[k] for k in ("day", "open", "close", "high", "low", "volume")] for item in items]


def _adjusted_rows(content, symbol, source):
    doc = json.loads(content, object_pairs_hook=unique)
    if source == "tencent_proxy":
        if type(doc.get("code")) is not int or doc["code"] != 0:
            raise ValueError("腾讯行情状态异常。")
        node = doc["data"][symbol]
        # Some qfq requests return only ordinary 'day' records, e.g. a new
        # listing. The raw series is not evidence that no action took place.
        field = "day" if symbol == "sh000001" and "qfqday" not in node else "qfqday"
        if field not in node or not isinstance(node[field], list):
            raise ValueError("缺少已确认口径的腾讯收盘价。")
        return [row[:6] if isinstance(row, list) else None for row in node[field]]
    payload = doc["data"]
    if (type(doc.get("rc")) is not int or doc["rc"] != 0 or payload["code"] != symbol[2:]
            or str(payload["market"]) != ("1" if symbol.startswith("sh") else "0")
            or not isinstance(payload["klines"], list)):
        raise ValueError("东方财富证券或日线不匹配。")
    return [bar.split(",")[:7] for bar in payload["klines"]]


class SourcedCloses(list):
    """Normal list for existing readers plus a bounded, compressed per-symbol receipt."""

    def __init__(self, rows, record):
        super().__init__(rows)
        data = json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        self.compressed_record = gzip.compress((data + "\n").encode(), compresslevel=3, mtime=0)


def parse_rows(record, cutoff):
    """Rebuild daily adjusted closes from source fields, keeping only days with turnover."""
    symbol = record["symbol"]
    source = record["provider"]
    rows = record["bars"]
    if (not _SYMBOL.fullmatch(symbol) or source not in _SOURCES
            or not isinstance(rows, list) or len(rows) > 300
            or not _SUM.fullmatch(record["prices_sha256"])
            or datetime.fromisoformat(record["received_at"]).utcoffset() is None):
        raise ValueError("报价记录或证券范围有误。")
    is_sina = source == "sina_qfq"
    if is_sina:
        if not _SUM.fullmatch(record["actions_sha256"]):
            raise ValueError("缺少除权原件核对记录。")
        actions = validate_actions(record["actions"])
    else:
        if "actions" in record or "actions_sha256" in record:
            raise ValueError("已调整的日线不可重复处理除权。")
        actions = []
    effective = [item[0] for item in actions]
    prior = ""
    latest = None
    closes = []
    width = 7 if source == "eastmoney" else 6
    for bar in rows:
        if not isinstance(bar, list) or len(bar) != width:
            raise ValueError("报价字段缺失。")
        day = iso_day(bar[0])
        if day <= prior:
            raise ValueError("单只证券的报价日期重复或倒序。")
        prior = day
        o, c, h, low, vol = (number(x) for x in bar[1:6])
        if width == 7 and (number(bar[6]) == 0) != (vol == 0):
            raise ValueError("成交额和成交量矛盾。")
        if low > min(o, c) or h < max(o, c) or (low <= 0 and (vol or h)):
            raise ValueError("报价的高低或成交量异常。")
        if not vol:
            # Stored in the receipt. Never treat this alone as proof of a halt.
            continue
        latest = day
        if day > cutoff:
            continue
        if is_sina:
            index = bisect_right(effective, day) - 1
            if actions and index < 0:
                raise ValueError("有交易日缺少适用的除权系数。")
            divisor = actions[index][1] if actions else _ONE
            c = (c / divisor).quantize(_SCALE)
            if c <= 0:
                raise ValueError("调整后的收盘价无效。")
        closes.append((day, c))
    return closes, latest


def make_series(symbol, cutoff, source, content, actions=None, *, limit=300):
    record = {
        "symbol": symbol, "provider": source,
        "received_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prices_sha256": hashlib.sha256(content).hexdigest(),
    }
    if source == "sina_qfq":
        record.update(
            bars=_sina_rows(content), actions=sina_actions(actions, symbol),
            actions_sha256=hashlib.sha256(actions).hexdigest(),
        )
    else:
        record.update(bars=_adjusted_rows(content, symbol, source))
    if len(record["bars"]) > limit:
        raise ValueError("收盘数量超出请求范围。")
    rows, last = parse_rows(record, iso_day(cutoff))
    return SourcedCloses(rows, record), last
