"""Attach the production and new-order history from the original Chinese manufacturing survey."""
import re
import subprocess
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup


TITLE = re.compile(r"(\d{4})年(\d{1,2})月份?中国采购经理指数运行情况")
COMPONENTS = ["生产", "新订单", "原材料库存", "从业人员", "供应商配送时间"]


def _survey_direction(values):
    current = values[-1]
    if current == 50:
        return "处于扩张与收缩的分界"
    state = "扩张" if current > 50 else "收缩"
    streak = 0
    for value in reversed(values):
        if (current - 50) * (value - 50) <= 0:
            break
        streak += 1
    if streak > 1:
        return f"近{streak}个月均处于{state}区间"
    return f"转入{state}区间" if len(values) > 1 else f"处于{state}区间"


def survey_reading(raw, item, now):
    doc = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    title = doc.select_one('meta[name="ArticleTitle"]')
    release = doc.select_one('meta[name="PubDate"]')
    if not title or not release or title.get("content", "").strip() != item["title"]:
        raise ValueError("缺少官方标题或公布日期")
    stamp = datetime.strptime(release["content"].strip(), "%Y/%m/%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    if stamp > now or str(stamp.date()) != item["date"]:
        raise ValueError("月报发布时间未核实")
    year, month = TITLE.fullmatch(item["title"]).groups()
    current = date(int(year), int(month), 1)
    for table in doc.select("table"):
        rows = [[c.get_text("", strip=True) for c in tr.find_all(["th", "td"], recursive=False)]
                for tr in table.select("tr")]
        if ["", "PMI", ""] not in rows or COMPONENTS not in rows:
            continue
        by_month = {}
        for row in rows:
            if len(row) != 7 or not (period := re.fullmatch(r"(\d{4})年(\d{1,2})月", row[0])):
                continue
            if not all(re.fullmatch(r"\d+(?:\.\d+)?", value) for value in row[1:4]):
                continue
            overall, production, orders = map(float, row[1:4])
            if not all(0 <= x <= 100 for x in (overall, production, orders)):
                raise ValueError("指数不在公布口径内")
            day = date(int(period[1]), int(period[2]), 1)
            if day in by_month:
                raise ValueError("同一统计月份出现两行")
            by_month[day] = {"period": day.strftime("%Y-%m"), "manufacturing": overall,
                             "production": production, "new_orders": orders}
        history = []
        day = current
        while day in by_month and len(history) < 3:
            history.insert(0, by_month[day])
            day = (day - timedelta(days=1)).replace(day=1)
        if history:
            production = _survey_direction([r["production"] for r in history])
            orders = _survey_direction([r["new_orders"] for r in history])
            return {"status": "已核原表", "conclusion": f"制造业生产{production}，新订单{orders}。",
                    "history": history, "basis": "月度采购经理调查，指数高于50表示扩张，低于50表示收缩。",
                    "next_check": "下月看新订单是否改善，再与生产变化对照，判断扩产是否有需求支撑。"}
    raise ValueError("未核到制造业生产和新订单的同月原表")


def attach_survey(events, root, now, offline, fetcher, save):
    for index, event in enumerate(events):
        if event.get("source") != "nbs" or not TITLE.fullmatch(event.get("title", "")):
            continue
        address = urlsplit(event["url"])
        path = re.fullmatch(r"/sj/zxfb/\d{6}/(t\d{8}_\d+)\.html", address.path)
        if address.scheme != "https" or address.netloc != "www.stats.gov.cn" or not path or address.query or address.fragment:
            continue
        cached = root / "evidence" / str(now.date()) / f"nbs-manufacturing-{path[1]}.raw"
        try:
            retained = cached.is_file()
            raw = cached.read_bytes() if retained or offline else fetcher(event["url"])
            reading = survey_reading(raw, event, now)
            if not retained and not offline:
                save(cached, raw)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
            reading = {"status": "原表分项未核实", "note": "保留原公告，本次无法判断生产和订单的方向。"}
        events[index] = {**event, "fundamental_reading": reading}
