"""Read Microsoft's reported single-quarter cash payments for property and equipment."""
import calendar
import json
import re
from datetime import date
from zoneinfo import ZoneInfo


TAG = "PaymentsToAcquirePropertyPlantAndEquipment"
SOURCE_URL = f"https://data.sec.gov/api/xbrl/companyconcept/CIK0000789019/us-gaap/{TAG}.json"


def _filing_url(accession):
    if not isinstance(accession, str) or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession):
        raise ValueError("微软报表编号无效")
    return f"https://www.sec.gov/Archives/edgar/data/789019/{accession.replace('-', '')}/{accession}-index.htm"


def _one_value(rows):
    values = [row["val"] for row in rows]
    if not values or any(type(v) is not int or v < 0 for v in values) or len(set(values)) != 1:
        raise ValueError("微软单季现金开支缺失或数值冲突")
    return values[0]


def parse_capex(data, now):
    """Return source dates and reported quarter cash amounts, or raise ValueError."""
    if now.utcoffset() is None:
        raise ValueError("核验申报日需要含时区的时间")
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    facts = json.loads(data)
    if (not isinstance(facts, dict) or str(facts.get("cik", "")).lstrip("0") != "789019"
            or facts.get("taxonomy") != "us-gaap" or facts.get("tag") != TAG):
        raise ValueError("公司或财务科目不匹配")
    try:
        eligible = []
        for row in facts["units"]["USD"]:
            if row["form"] not in ("10-Q", "10-K"):
                continue
            filed = date.fromisoformat(row["filed"])
            if filed >= today:  # SEC supplies no acceptance time for these facts.
                continue
            end = date.fromisoformat(row["end"])
            if end > filed:
                raise ValueError("微软数据期晚于申报日")
            eligible.append((end, row))
        if not eligible:
            raise ValueError("截至核验时点没有微软报表")
        end = max(day for day, _ in eligible)
        if end.month not in (3, 6, 9, 12) or end.day != calendar.monthrange(end.year, end.month)[1]:
            raise ValueError("微软季末日期异常")
        start = date(end.year, end.month - 2, 1)
        rows = [row for day, row in eligible if day == end and row["start"] == start.isoformat()]
        # Microsoft closes its fiscal year in June. Exclude comparative rows
        # repeated in a later report if the endpoint has lost its current facts.
        fiscal_period = {9: "Q1", 12: "Q2", 3: "Q3", 6: "FY"}[end.month]
        fiscal_year = end.year + (end.month > 6)
        form = "10-K" if end.month == 6 else "10-Q"
        rows = [row for row in rows if row["fy"] == fiscal_year
                and row["fp"] == fiscal_period and row["form"] == form]
        value = _one_value(rows)
        report = max(rows, key=lambda r: r["filed"])
        last_end = end.replace(year=end.year - 1)
        last_start = start.replace(year=start.year - 1)
        prior = [row for day, row in eligible if day == last_end and row["start"] == last_start.isoformat()]
        comparable = [row for row in prior if row["accn"] == report["accn"]]
        previous = _one_value(comparable)
        if previous == 0:
            raise ValueError("上年同期为零，无法计算同比")
        originals = [row for row in prior if row["filed"] < report["filed"]
                     and row["fy"] == fiscal_year - 1 and row["fp"] == fiscal_period
                     and row["form"] == form]
        if not originals:
            raise ValueError("缺少上年同期原申报")
        original = min(originals, key=lambda r: r["filed"])
        return dict(period_end=end.isoformat(), filed=report["filed"], value_usd=value,
                    prior_period_end=last_end.isoformat(), prior_value_usd=previous,
                    prior_filed=original["filed"], prior_original_value_usd=_one_value(originals),
                    yoy_pct=round(100 * (value - previous) / previous, 2), unit="USD",
                    url=_filing_url(report["accn"]), prior_url=_filing_url(original["accn"]),
                    source_url=SOURCE_URL,
                    scope="微软全公司购置固定资产的现金支出，未计以融资租赁取得的资产，未单列人工智能投入。")
    except (TypeError, KeyError) as exc:
        raise ValueError("微软报表字段缺失或格式异常") from exc
