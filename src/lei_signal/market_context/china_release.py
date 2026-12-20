"""Validation shared by the existing public data refresh and the read-only review."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import tempfile
import zlib
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

SH = ZoneInfo("Asia/Shanghai")
BASE = "macro_context/cn_public"
LPR_PAGE = "https://www.chinamoney.com.cn/r/cms/chinese/chinamoney/html/currency/lpr-shibor-history-download.html"
LPR = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/LprHis"
NBS = "https://www.stats.gov.cn/sj/zxfb/"
PBC = "https://www.pbc.gov.cn/zhengcehuobisi/125207/125213/125431/"
FIN = "https://datacenter-web.eastmoney.com/api/data/v1/get"
FILINGS = "https://data.eastmoney.com/bbsj/"
FILE_RE = re.compile(r"https://www\.stats\.gov\.cn/sj/zxfb/(\d{6})/t(\d{8})_\d+\.html")
PBC_RE = re.compile(re.escape(PBC) + r"(?:125469|125475)/(\d{8})\d{7,16}/index\.html")
KNOWN = {
    "rates",
    "industry",
    "operations",
    "economy",
    "prices",
    "health",
    "closes",
    "preview",
    "cycle",
    "monthly_bonds",
}


def local(now: datetime) -> datetime:
    if now.utcoffset() is None:
        raise ValueError("采集时间缺少时区")
    return now.astimezone(SH)


def day(s: str) -> date:
    value = date.fromisoformat(s)
    if str(value) != s:
        raise ValueError("日期不完整")
    return value


def month_move(start: date, delta: int) -> date:
    y, m = divmod(start.year * 12 + start.month - 1 + delta, 12)
    return date(y, m + 1, 1)


def number(v, minimum=-100000000.0, maximum=100000000.0):
    if (
        isinstance(v, bool)
        or not isinstance(v, (float, int, str))
        or not minimum <= float(v) <= maximum
        or not math.isfinite(float(v))
    ):
        raise ValueError("缺少有效读数")
    return float(v)


def canonical(data):
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()


def digest(data):
    return hashlib.sha256(canonical(data)).hexdigest()


def _path(cache: Path, key: str):
    if key not in KNOWN:
        raise ValueError("来源待核")
    return cache / BASE / (key + ".json.gz")


def read(cache: Path, key: str, now: datetime):
    path = _path(cache, key)
    if path.is_symlink() or path.stat().st_size > 4_000_000:
        raise ValueError("来源文件异常")
    try:
        with gzip.open(path, "rb") as f:
            blob = f.read(12_000_001)
    except (EOFError, zlib.error) as exc:
        raise ValueError("采集资料不完整") from exc
    if len(blob) > 12_000_000:
        raise ValueError("资料长度异常")
    obj = json.loads(blob)
    data = obj["record"]
    if (
        data["key"] != key
        or data["v"] != 1
        or digest(data) != obj["sha256"]
        or local(datetime.fromisoformat(data["read_at"])) > local(now)
    ):
        raise ValueError("来源或日期不一致")
    return data


def save(cache, key, value, now):
    """Atomic, per-source cache replacement. A failed read never wipes a good release."""
    path = _path(cache, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = local(now).isoformat()
    if path.exists():
        old = read(cache, key, now)
        if str(old["value"].get("date", "")) > str(value.get("date", "")):
            raise ValueError("新表不应倒退")
    record = {"v": 1, "key": key, "value": value, "read_at": stamp}
    payload = canonical({"record": record, "sha256": digest(record)})
    if len(payload) > 12_000_000:
        raise ValueError("超出资料长度")
    compressed = gzip.compress(payload, compresslevel=3, mtime=0)
    if len(compressed) > 4_000_000:
        raise ValueError("资料过长")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".cn-", delete=False) as f:
        f.write(compressed)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    if read(cache, key, now) != record:
        raise ValueError("新资料落盘核对失败")


def lpr_due(now: datetime) -> date:
    """The 20th at 09:00 is a recheck, not a declaration that a release occurred."""
    t = local(now)

    def target(d):
        d = d.replace(day=20)
        while d.weekday() > 4:
            d += timedelta(days=1)
        return d

    today = t.date()
    current = target(today)
    return (
        current
        if t >= datetime.combine(current, time(9), tzinfo=SH)
        else target(month_move(today, -1))
    )


def quote_current(stamp, now):
    # An official business Sunday can be the 20th (e.g. 2026-09-20).
    # The usual weekend roll only determines when an old month must expire.
    due = lpr_due(now)
    return (
        stamp.day >= 20
        and stamp.replace(day=1) >= due.replace(day=1)
        and datetime.combine(stamp, time(9), tzinfo=SH) <= local(now)
    )


def quotes(raw: bytes, now: datetime):
    obj = json.loads(raw)
    if obj["data"]["baseCurveCfgList"] != ["1Y", "5Y"]:
        raise ValueError("贷款报价期限有变化")
    rows = []
    for r in obj["records"]:
        dt = day(r["showDateCN"])
        if dt.day < 20 or datetime.combine(dt, time(9), tzinfo=SH) > local(now):
            raise ValueError("贷款报价未到公布时间")
        rows.append(
            {"date": str(dt), "one": number(r["1Y"], 0, 30), "five": number(r["5Y"], 0, 30)}
        )
    rows.sort(key=lambda r: r["date"], reverse=True)
    if len(rows) < 2 or any(
        month_move(day(a["date"]), -1) != day(b["date"]).replace(day=1)
        for a, b in zip(rows, rows[1:], strict=False)
    ):
        raise ValueError("报价期间不连续")
    return dict(date=rows[0]["date"], rows=rows, url=LPR_PAGE, raw=hashlib.sha256(raw).hexdigest())


def _norm(text):
    return (
        re.sub(r"[\s\u200b\u3000]+", "", text)
        .replace("％", "%")
        .replace("－", "-")
        .replace("．", ".")
    )


def _single(items):
    values = set(items)
    if len(values) != 1:
        raise ValueError("同一项目缺少数据或有冲突")
    return next(iter(values))


def directory(raw: bytes, now: datetime):
    """Read dates from the NBS's own article filenames, never from the poll date."""
    doc = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    latest = {}
    for a in doc.select("a[href]"):
        url = urljoin(NBS, a["href"])
        m = FILE_RE.fullmatch(url)
        if not m or m[1] != m[2][:6]:
            continue
        t = _norm(a.get_text("", strip=True))
        if not t or "..." in t or "…" in t:
            continue
        stamp = datetime.strptime(m[2], "%Y%m%d").date()
        if stamp > local(now).date():
            continue
        for k, phrase in (
            ("growth", "规模以上工业增加值"),
            ("economy", "社会消费品零售总额"),
            ("capital", "全国固定资产投资"),
            ("cpi", "居民消费价格同比"),
            ("ppi", "工业生产者出厂价格同比"),
            ("orders", "中国采购经理指数运行情况"),
        ):
            if phrase not in t:
                continue
            item = (str(stamp), t, url)
            if k in latest and str(stamp) == latest[k][0] and item != latest[k]:
                raise ValueError("同一日多个公告标题")
            if k not in latest or str(stamp) > latest[k][0]:
                latest[k] = item
    if not latest:
        raise ValueError("缺少统计公告")
    return latest


def _basis(record, now):
    published, title, url = record
    dt = day(published)
    m = FILE_RE.fullmatch(url)
    head = re.match(r"(\d{4})年(?:1[—–至-])?(\d{1,2})月份?", title)
    annual = re.match(r"(\d{4})年(?:全年)?(?:全国固定资产投资|社会消费品零售总额)", title)
    if not (head or annual) or not m or m[2] != dt.strftime("%Y%m%d") or dt > local(now).date():
        raise ValueError("统计期与公告页不一致")
    period = date(int(head[1]), int(head[2]), 1) if head else date(int(annual[1]), 12, 1)
    if dt.replace(day=1) != month_move(period, 1):
        raise ValueError("公告与所属月不一致")
    return dict(date=published, period=str(period)[:7], url=url, title=title)


def _pct(text, pattern):
    matches = re.findall(
        pattern + r"(同比)?(增长|上涨|下降|降低|下跌|持平|与上年同期持平)(\d+(?:\.\d+)?%)?", text
    )
    if not matches:
        raise ValueError("数值或比较期间待核")

    def signed(method, num):
        if not num and "持平" in method:
            return 0.0
        if not num or "持平" in method:
            raise ValueError("基期不符")
        return (-1 if method in {"下降", "下跌", "降低"} else 1) * number(num[:-1], 0, 100)

    return _single(signed(b, c) for _, b, c in matches)


def prices(index, now):
    a, b = (_basis(index[k], now) for k in ("cpi", "ppi"))
    if (a["period"], a["date"]) != (b["period"], b["date"]):
        raise ValueError("物价口径不齐")
    return {
        **a,
        "cpi": _pct(a["title"], "居民消费价格同比"),
        "ppi": _pct(b["title"], "工业生产者出厂价格同比"),
        "factory_url": b["url"],
    }


def article(raw):
    doc = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    bodies = doc.select(
        ".TRS_Editor, .trs_editor, .TRS_UEDITOR, .content, #zoom, #content,"
        " .contentText, .article, .content_text"
    )
    return _norm(
        max(
            (v.get_text("", strip=True) for v in bodies),
            key=len,
            default=doc.get_text("", strip=True),
        )
    )


def activity(index, fetch, now):
    """Keep monthly output and retail separate from year-to-date capital spending."""
    items = [_basis(index[k], now) for k in ("growth", "economy", "capital")]
    first, retail, investment = items
    if len({(v["period"], v["date"]) for v in items}) != 1:
        raise ValueError("经济数据不在同一期间")
    m = int(first["period"][-2:])
    if m == 1:
        raise ValueError("一二月需合并检查")
    combined = m == 2 and bool(re.search("1[—–至-]2月", first["title"]))
    period = r"1[—–至-]2月份?" if combined else rf"(?<![\d—–至-]){m}月份?"
    if m == 2 and not combined:
        raise ValueError("缺少一二月合并数据")
    if m > 2 and re.search(r"年1[—–至-]", first["title"]):
        raise ValueError("不能用累计增速代替单月工业")
    industry = _pct(first["title"], "规模以上工业增加值")
    retail_raw = fetch(retail["url"])
    inv_raw = fetch(investment["url"])
    sale = _pct(
        article(retail_raw),
        period + r"[，,]?(?:全国)?社会消费品零售总额(?:为)?(?:[\d.]+亿元[，,])?同比",
    )
    stamp = rf"1[—–至-]{m}月份?"
    basis = "同比"
    if m == 12:
        stamp = rf"(?:{stamp}|{first['period'][:4]}年(?:全年)?)"
        basis = "(?:同比|比上年)"
    invest = _pct(
        article(inv_raw),
        stamp
        + r"[，,]?全国固定资产投资[（(]不含农户[）)](?:为)?(?:[\d.]+亿元[，,])?"
        + r"(?:按可比口径[，,]?)?"
        + basis,
    )
    return {
        **first,
        "industry": industry,
        "retail": sale,
        "investment": invest,
        "two_months": combined,
        "retail_url": retail["url"],
        "investment_url": investment["url"],
        "proof": [hashlib.sha256(v).hexdigest() for v in (retail_raw, inv_raw)],
    }


def operation_body(raw: bytes, url: str, now: datetime):
    """Only an explicit overnight reverse repo can set the operational rate."""
    match = PBC_RE.fullmatch(url)
    if not match:
        raise ValueError("央行公告出处待核")
    published = datetime.strptime(match[1], "%Y%m%d").date()
    text = article(raw)
    when = rf"{published.year}年0?{published.month}月0?{published.day}日"
    if (
        published > local(now).date()
        or (published == local(now).date() and local(now).hour < 8)
        or not re.search(when, text)
        or not re.search("公开市场业务交易公告|逆回购操作", text)
    ):
        raise ValueError("央行操作日期待核")
    # Volumes and market yields cannot identify a change in the policy framework.
    rates = re.findall(
        r"(?:隔夜|1天)(?:期)?(?:逆回购)?(?:操作)?(?:[，,:：、]?)(?:操作利率|中标利率|利率)(?:为)?(\d+(?:\.\d+)?)%",
        text,
    )
    amounts = re.findall(r"(\d+(?:\.\d+)?)亿元(?:的)?隔夜(?:期)?逆回购", text)
    doc = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    for table in doc.select("table"):
        rows = [
            [_norm(c.get_text()) for c in tr.find_all(["td", "th"])] for tr in table.select("tr")
        ]
        for j, header in enumerate(rows):
            idx = [
                i
                for i, h in enumerate(header)
                if h in {"操作利率", "中标利率", "操作利率（%）", "利率", "固定利率"}
            ]
            if len(idx) != 1:
                continue
            for row in rows[j + 1 :]:
                if len(row) == len(header) and any(
                    re.fullmatch("(隔夜|1天)(期)?(逆回购)?", v) for v in row
                ):
                    value = row[idx[0]]
                    if re.fullmatch(r"\d+(\.\d+)?%", value) or "（%）" in header[idx[0]]:
                        rates.append(value.rstrip("%"))
    rate = _single(number(v, 0, 30) for v in rates)
    return {
        "date": str(published),
        "rate": rate,
        "amount": number(amounts[0]) if len(set(amounts)) == 1 else None,
        "url": url,
        "raw": hashlib.sha256(raw).hexdigest(),
    }
