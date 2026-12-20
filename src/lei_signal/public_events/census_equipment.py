"""Read the dated US Census full M3 report, not industry-wide orders or a series observation date."""

from __future__ import annotations

from datetime import date, timedelta
from io import BytesIO
from math import isfinite
from zoneinfo import ZoneInfo
import calendar
import hashlib
import re
import zipfile

from .weekly_readings import direction

TABLE = "https://www.census.gov/manufacturing/m3/prel/table5p.xlsx"
PUBLIC = "https://www.census.gov/manufacturing/m3/prel/pdf/table5p.pdf"
BASIS = "美国人口普查局制造业完整月报表5原件所列发布日期"
_NY = ZoneInfo("America/New_York")
_MONTHS = {k.lower(): i for i in range(1, 13) for k in (calendar.month_abbr[i], calendar.month_name[i])}
_MONTHS["sept"] = 9


def _require(valid):
    if not valid:
        raise ValueError("美国设备月报的来源、期间、单位或金额未核实。")


def _sheet(raw):
    from openpyxl import load_workbook

    _require(isinstance(raw, bytes) and 0 < len(raw) <= 2_000_000)
    try:
        with zipfile.ZipFile(BytesIO(raw)) as z:
            _require(len(z.infolist()) <= 160 and sum(i.file_size for i in z.infolist()) < 10_000_000)
        book = load_workbook(BytesIO(raw), read_only=True, data_only=True, keep_links=False)
        try:
            _require("Table 5" in book.sheetnames)
            tab = book["Table 5"]
            _require(60 <= tab.max_row <= 160 and 9 <= tab.max_column <= 60)
            return list(tab.iter_rows(values_only=True, max_row=tab.max_row, max_col=10))
        finally:
            book.close()
    except (
        OSError,
        zipfile.BadZipFile,
        KeyError,
        RuntimeError,
        ValueError,
        TypeError,
        AttributeError,
        IndexError,
        SyntaxError,
        OverflowError,
    ) as exc:
        raise ValueError("美国设备月报原表待核。") from exc


def _clean(text):
    return " ".join(str(text or "").split()).strip(".… ")


def _months(tab, now):
    _require(
        now.tzinfo
        and _clean(tab[1][0]).startswith("Table 5. Value of Manufacturers' Shipments, New Orders")
        and _clean(tab[2][0]).startswith("Topical Series")
        and "millions of dollars" in _clean(tab[4][0])
        and _clean(tab[5][2]) == "Seasonally Adjusted"
        and _clean(tab[5][8]) == "Not Seasonally Adjusted"
        and _clean(tab[6][2]) == "Monthly"
        and _clean(tab[6][5]) == "Percent Change"
    )
    periods = []
    for col in (2, 3, 4):
        m = _MONTHS.get(_clean(tab[8][col]).lower())
        year = re.fullmatch(r"(20\d\d)[pr]?", _clean(tab[9][col]))
        _require(m and year)
        periods.append(date(int(year[1]), m, 1))
    for current, prior in zip(periods[:-1], periods[1:], strict=True):
        _require((current - timedelta(days=1)).replace(day=1) == prior)
    disclosures = [
        re.findall(
            r"Source: U\.S\. Census Bureau, Manufacturers[’'] Shipments, Inventories, "
            r"and Orders \(M3\) Survey, ([A-Za-z]+) Full Report, ([A-Za-z]+) (\d{1,2}), (20\d\d)\.",
            str(row[0]),
        )
        for row in tab
    ]
    _require(sum(map(len, disclosures)) == 1)
    title, month, day, year = next(d for matches in disclosures for d in matches)
    _require(_MONTHS.get(title.lower()) == periods[0].month and month.lower() in _MONTHS)
    release = date(int(year), _MONTHS[month.lower()], int(day))
    age = (now.astimezone(_NY).date() - release).days
    _require(0 <= age <= 45 and 28 <= (release - periods[0]).days <= 85 and release.month != periods[0].month)
    return [str(x)[:7] for x in periods], release


def _amounts(tab, section, end):
    labels = [_clean(row[0]) for row in tab]
    _require(labels.count(section) == labels.count(end) == 1)
    lo, hi = labels.index(section), labels.index(end)
    hits = [
        i
        for i in range(lo + 1, hi)
        if labels[i] == "Excluding aircraft" and re.fullmatch(r"Nondefense capital goods\d*", labels[i - 1])
    ]
    _require(len(hits) == 1)
    i = hits[0]
    figures = tab[i][2:5]
    for col, amount in enumerate(figures, 2):
        total = tab[i - 1][col]
        _require(
            all(type(v) in (int, float) and isfinite(v) for v in (amount, total)) and 0 < amount <= total
        )
    for current, prior, shown in zip(figures[:-1], figures[1:], tab[i][5:7], strict=True):
        _require(type(shown) in (float, int) and abs(100 * (current / prior - 1) - shown) <= 0.055)
    return figures


def read_full_report(now, fetcher):
    raw = fetcher(TABLE)
    table = _sheet(raw)
    periods, issue = _months(table, now)
    orders = _amounts(table, "NEW ORDERS", "UNFILLED ORDERS")
    shipments = _amounts(table, "SHIPMENTS", "NEW ORDERS")
    measures = []
    for label, series in (("美国核心资本品新订单", orders), ("美国核心资本品出货", shipments)):
        measures.append(
            dict(
                name=label,
                unit="百万美元",
                value=series[0],
                previous=series[1],
                basis="非国防资本品，不含飞机，剔除季节性，未扣价格变化",
                direction=direction(list(reversed(series)), "月"),
            )
        )
    relative = [100 * (row["value"] / row["previous"] - 1) for row in measures]
    summary = (
        f"{periods[0]}美国非国防设备（不含飞机），新订单较上月{relative[0]:+.1f}%，"
        f"出货额{relative[1]:+.1f}%。"
    )
    facts = dict(
        period=periods[0],
        previous_period=periods[1],
        date_basis=BASIS,
        measures=measures,
        scope="美国制造业完整月报，按金额比较。没有扣除价格变化，也不代表芯片订单。仅作背景，不追溯到先行估计。",
        next_check="下期对照修订值，分开看下单和实际出货。",
        table_url=TABLE,
        original_sha256=hashlib.sha256(raw).hexdigest(),
    )
    record = dict(title=summary, date=issue.isoformat(), url=PUBLIC, facts=facts)
    return (
        {},
        {PUBLIC},
        dict(
            listed=1,
            matched=0,
            invalid=0,
            oldest_listed=record["date"],
            latest_listed=record["date"],
            latest_release=record,
            feed_sha256=facts["original_sha256"],
        ),
    )


def dated(release):
    facts = release.get("facts") or {}
    return (
        release.get("url") == PUBLIC
        and facts.get("table_url") == TABLE
        and facts.get("date_basis") == BASIS
        and bool(re.fullmatch(r"[a-f0-9]{64}", str(facts.get("original_sha256"))))
    )
