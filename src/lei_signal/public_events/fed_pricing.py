"""Archive CME FedWatch public table text and read meeting-specific observations."""

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from . import data_root
SOURCE = "https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool"
API = "https://www.cmegroup.com/market-data/market-data-api/fedwatch-api.html"
CHICAGO = ZoneInfo("America/Chicago")
NEW_YORK = ZoneInfo("America/New_York")
SHANGHAI = ZoneInfo("Asia/Shanghai")
D = r"\d{1,2}\s+\d{1,2}\s*月\s+\d{4}"
P = r"(\d+(?:\.\d+)?)\s*%"
ROW = re.compile(r"(\d+)\s*[-–]\s*(\d+)\s*(\(Current\))?\s+" + r"\s+".join([P] * 4), re.I)
MONTH_CODES = "FGHJKMNQUVXZ"


def local_date(value):
    day, month, year = map(int, re.findall(r"\d+", value))
    return date(year, month, day)


def match(pattern, raw):
    found = re.search(pattern, raw, flags=re.I)
    if not found:
        raise ValueError("未能识别官网表格字段，请保留完整中文日期、英文表头及全部四列概率")
    return found


def parse(raw, saved_at):
    flat = " ".join(raw.replace("|", " ").split())
    meeting_text, contract = match(rf"({D})\s+(ZQ[A-Z]\d{{1,2}})\b", flat).groups()
    meeting = local_date(meeting_text)
    if contract[2] != MONTH_CODES[meeting.month - 1] or not str(meeting.year).endswith(contract[3:]):
        raise ValueError("会议日期与合约交割月份或年份不一致")
    quote_date, clock = match(rf"Data as of\s+({D})\s+(\d{{2}}:\d{{2}}:\d{{2}})\s+CT\b", flat).groups()
    quote = datetime.combine(local_date(quote_date), datetime.strptime(clock, "%H:%M:%S").time(), CHICAGO)
    # Use calendar dates conservatively when the official release time is absent.
    if quote > saved_at or max(quote.astimezone(NEW_YORK).date(), saved_at.astimezone(NEW_YORK).date()) >= meeting:
        raise ValueError("报价在未来、会议当日或会议之后，无法确认为事前存档")
    target = match(r"Current target rate is\s+(\d+)\s*[-–]\s*(\d+)", flat).groups()
    match(r"Now\s*\*.*?1 Day.*?1 Week.*?1 Month", flat)
    rows = []
    marked = []
    for low, high, current, *values in ROW.findall(flat):
        limits = [int(low), int(high)]
        if limits[1] <= limits[0] or (rows and limits[0] != rows[-1]["range_bps"][1]):
            raise ValueError("利率档位重复或不连续")
        if any(not 0 <= Decimal(v) <= 100 for v in values):
            raise ValueError("概率超出范围")
        if current:
            marked.append(limits)
        rows.append({"range_bps": limits, "probability_pct": float(values[0])})
    if len(rows) * 4 != flat.count("%") - flat.count("(%)"):
        raise ValueError("存在未识别的概率列或行")
    if marked != [list(map(int, target))] or abs(sum(Decimal(str(r["probability_pct"])) for r in rows) - 100) > Decimal("0.05") * len(rows):
        raise ValueError("当前利率标志或概率总和不符")
    return {"meeting_date": meeting.isoformat(), "contract": contract, "quoted_at_ct": quote.isoformat(),
            "quoted_at_shanghai": quote.astimezone(SHANGHAI).isoformat(), "archived_at": saved_at.isoformat(),
            "current_target_bps_at_quote": marked[0], "distribution": rows,
            "days_from_quote_to_meeting": (meeting - quote.astimezone(NEW_YORK).date()).days,
            "source_url": SOURCE, "collection_method": "从官网内嵌表格可见文字导入，只取 Now 列；天数按美国东部日历日期计算。", "raw_text": raw}


def archive(raw):
    saved_at = datetime.now(SHANGHAI).replace(microsecond=0)
    record = parse(raw, saved_at)
    folder = (data_root() / "pricing") / record["meeting_date"]
    folder.mkdir(parents=True, exist_ok=True)
    quote = datetime.fromisoformat(record["quoted_at_ct"])
    dest = folder / (quote.strftime("%Y%m%dT%H%M%S%z") + ".json")
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, encoding="utf-8", delete=False) as tmp:
        try:
            json.dump(record, tmp, ensure_ascii=False, indent=2)
            tmp.flush()
            os.link(tmp.name, dest)
        except FileExistsError:
            old = json.loads(dest.read_text())
            if any(old[k] != record[k] for k in ("distribution", "current_target_bps_at_quote", "contract")):
                raise ValueError("相同报价时刻的档案内容冲突，保留原件")
        finally:
            os.unlink(tmp.name)
    return dest


def observe(now: datetime, offline: bool = False, meeting_date=None) -> dict:
    """Use locally archived quotes available as of now, grouped by meeting."""
    if now.tzinfo is None:
        raise ValueError("需要带时区的查询时间")
    summary = {"status": "无报价", "source_url": SOURCE, "api_url": API,
               "reason": "仅读取已保存的公开页面报价，未接入自动行情。", "past_meetings": []}
    us_day = now.astimezone(NEW_YORK).date()
    upcoming = []
    for folder in sorted((data_root() / "pricing").glob("????-??-??")):
        meeting = date.fromisoformat(folder.name)
        if meeting_date is not None and str(meeting_date) != folder.name:
            continue
        if meeting_date is None and meeting < us_day - timedelta(days=7):
            continue
        for fn in sorted(folder.glob("*.json"), reverse=True):
            item = json.loads(fn.read_text())
            if datetime.fromisoformat(item["archived_at"]) > now or datetime.fromisoformat(item["quoted_at_ct"]) > now:
                continue
            item.pop("raw_text", None)
            item["days_until_meeting_as_of_read"] = (meeting - us_day).days
            if meeting <= us_day:
                item["status"] = "会议当日，仅回看会前报价" if meeting == us_day else "已结束会议的会前报价"
                summary["past_meetings"].append(item)
            else:
                same_day = datetime.fromisoformat(item["quoted_at_shanghai"]).date() == now.astimezone(SHANGHAI).date()
                item["status"] = "今日已存报价，以标注时刻为准" if same_day else "历史会前报价，当前概率未知"
                upcoming.append(item)
            break
    if upcoming:
        summary.update(upcoming[0])
    elif summary["past_meetings"]:
        summary["status"] = "仅有历史会前报价"
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="以当前真实归档时间导入 CME 中文日期版单次会议公开表；无参数查看已存报价。")
    parser.add_argument("--import-stdin", action="store_true", help="从标准输入读取完整单次会议表格")
    args = parser.parse_args()
    if args.import_stdin:
        print(archive(sys.stdin.read()))
    else:
        print(json.dumps(observe(datetime.now(SHANGHAI)), ensure_ascii=False, indent=2))
