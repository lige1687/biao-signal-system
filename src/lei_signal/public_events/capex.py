"""Read Microsoft's reported single-quarter cash payments for property and equipment."""
import calendar
import json
import re
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from .weekly_readings import direction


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


def _report(facts, end):
    fiscal_year = end.year + (end.month > 6)
    period = {9: "Q1", 12: "Q2", 3: "Q3", 6: "FY"}[end.month]
    form = "10-K" if end.month == 6 else "10-Q"
    rows = [row for row in facts if row["end"] == str(end) and row["fy"] == fiscal_year
            and row["fp"] == period and row["form"] == form]
    if not rows:
        raise ValueError("缺少该财季原始申报")
    return max(rows, key=lambda row: row["filed"])


def _quarter(facts, end, report):
    start = end.replace(month=end.month - 2, day=1)
    rows = [row for row in facts if row["end"] == str(end) and row["accn"] == report["accn"]]
    direct = [row for row in rows if row["start"] == str(start)]
    point = {"period_end": str(end), "filed": report["filed"], "url": _filing_url(report["accn"])}
    if direct or end.month != 6:
        point["value_usd"] = _one_value(direct)
        return point

    # The June 10-K often reports the fiscal year only. The corresponding March
    # filing supplies the nine months for both the current and the comparative year.
    fiscal_start = date(end.year - 1, 7, 1)
    annual = _one_value([row for row in rows if row["start"] == str(fiscal_start)])
    march = _report(facts, date(report["fy"], 3, 31))
    if march["filed"] >= report["filed"]:
        raise ValueError("前三季报表晚于年度申报")
    nine_month = _one_value([row for row in facts if row["accn"] == march["accn"]
                             and row["start"] == str(fiscal_start) and row["end"] == str(date(end.year, 3, 31))])
    if annual < nine_month:
        raise ValueError("全年支出与前三季金额无法对齐")
    return {**point, "value_usd": annual - nine_month, "nine_month_url": _filing_url(march["accn"]),
            "calculation": "同一财年全年现金支出减前三季度累计现金支出"}


def parse_capex(data, now):
    """Return like-for-like quarterly payments known by the observation date."""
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
            if filed >= today:  # This feed does not include an acceptance time.
                continue
            if date.fromisoformat(row["end"]) > filed:
                raise ValueError("微软数据期晚于申报日")
            eligible.append(row)
        if not eligible:
            raise ValueError("截至核验时点没有微软报表")
        end = date.fromisoformat(max(row["end"] for row in eligible))
        if end.month not in (3, 6, 9, 12) or end.day != calendar.monthrange(end.year, end.month)[1]:
            raise ValueError("微软季末日期异常")
        report = _report(eligible, end)
        current = _quarter(eligible, end, report)
        prior_end = end.replace(year=end.year - 1)
        comparable = _quarter(eligible, prior_end, report)
        original = _quarter(eligible, prior_end, _report(eligible, prior_end))
        previous, value = comparable["value_usd"], current["value_usd"]
        if previous == 0:
            raise ValueError("上年同期为零，无法计算同比")
        history = [current]
        last = end
        for _ in range(2):
            last = last.replace(month=last.month - 2, day=1) - timedelta(days=1)
            try:
                history.insert(0, _quarter(eligible, last, _report(eligible, last)))
            except ValueError:
                break  # Never skip over a missing quarter to claim a continuous trend.
        for prev, point in zip(history, history[1:]):
            if prev["value_usd"] > 0:
                point["qoq_pct"] = round(100 * (point["value_usd"] / prev["value_usd"] - 1), 2)
        result = dict(period_end=str(end), filed=current["filed"], value_usd=value,
                      prior_period_end=str(prior_end), prior_value_usd=previous,
                      prior_filed=original["filed"], prior_original_value_usd=original["value_usd"],
                      yoy_pct=round(100 * (value - previous) / previous, 2), unit="USD",
                      url=current["url"], prior_url=original["url"], source_url=SOURCE_URL,
                      quarter_history=history, direction=direction([p["value_usd"] for p in history], "季度"),
                      next_check="下一次申报看实际支出是否延续，再对照云业务收入能否跟上。",
                      scope="微软全公司购置固定资产的现金支出，未计以融资租赁取得的资产，未单列人工智能投入。")
        if "nine_month_url" in comparable:
            result["prior_comparison_nine_month_url"] = comparable["nine_month_url"]
        return result
    except (TypeError, KeyError) as exc:
        raise ValueError("微软报表字段缺失或格式异常") from exc
