"""Read original monthly release tables and attach comparisons at their actual publication date."""
from __future__ import annotations

import calendar
import hashlib
import re
import subprocess
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from .weekly_readings import direction

BEA_BASE = "https://www.bea.gov"
KOREA = "https://www.motir.go.kr/kor/article/ATCL3f49a5a8c"
INDEX = {
    "us_consumption": BEA_BASE + "/data/personal-consumption-expenditures-price-index",
    "cn_credit": "https://www.pbc.gov.cn/diaochatongjisi/116219/116225/index.html",
    "cn_budget": "https://www.mof.gov.cn/zhengwuxinxi/redianzhuanti/quanguocaizhengshouzhiqingkuang/",
    "kr_chips": KOREA + "?searchKeyword=%EC%88%98%EC%B6%9C%EC%9E%85+%EB%8F%99%ED%96%A5",
}
LINKS = {
    "us_consumption": (r"Current Release", "www.bea.gov", r"/news/\d{4}/personal-income-and-outlays-[a-z]+-\d{4}"),
    "cn_credit": (r"\d{4}年.{0,10}金融统计数据报告", "www.pbc.gov.cn", r"/diaochatongjisi/116219/116225/\d+/index\.html"),
    "cn_budget": (r"\d{4}年.{0,12}财政收支情况", "gks.mof.gov.cn", r"/tongjishuju/\d{6}/t\d{8}_\d+\.htm"),
    "kr_chips": (r"\d{4}년\s*\d{1,2}월\s*수출입\s*동향", "www.motir.go.kr", r"/kor/article/ATCL3f49a5a8c/\d+/view"),
}
NUMBER = r"\d+(?:\.\d+)?"
TITLES = {"cn_credit": "中国社融与实体人民币贷款", "cn_budget": "中国财政收支", "kr_chips": "韩国半导体出口",
          "us_consumption": "美国个人消费和物价"}
NEXT_CHECK = {
    "cn_credit": "下月比较总融资与实体人民币贷款的增速是否同向，并查看政府债券分项。",
    "cn_budget": "下月对照已执行的预算支出和土地出让收入，观察地方资金压力。",
    "kr_chips": "对照后续芯片出货数量和单价，分辨出口金额的变化来自哪里。",
    "us_consumption": "下月核实扣除涨价后的消费是否延续，同时核对前值修订。",
}


def release_links(series, raw):
    title_rule, host, path_rule = LINKS[series]
    found = {}
    for a in BeautifulSoup(raw, "html.parser").select("a[href]"):
        title = " ".join(a.stripped_strings)
        if not re.fullmatch(title_rule, title):
            continue
        p = urlsplit(urljoin(INDEX[series], a["href"]))
        if p.scheme != "https" or p.netloc != host or not re.fullmatch(path_rule, p.path):
            continue
        found.setdefault(p._replace(query="", fragment="").geturl(), title)
    if not found:
        raise ValueError("原始发布栏目缺少指定月报")
    return list(found.items())


def chinese_period(title):
    year = int(title[:4])
    month = re.search(r"(?:1[-—至])?(\d{1,2})月份?", title)
    if month:
        return date(year, int(month[1]), 1)
    for label, value in (("一季度", 3), ("上半年", 6), ("前三季度", 9), ("全年", 12), ("年度", 12)):
        if label in title:
            return date(year, value, 1)
    if re.fullmatch(r"\d{4}年(?:金融统计数据报告|财政收支情况)", title):
        return date(year, 12, 1)
    raise ValueError("原件未确认统计月份")


def metric(name, value, unit, basis):
    return {"name": name, "value": value, "unit": unit, "basis": basis}


def growth(body, label):
    match = re.search(label + r"[为]?\d[\d,.]*(?:万亿|亿)元[，,]同比(增长|下降|减少|增加)(" + NUMBER + r")%", body)
    if match:
        return float(match[2]) * (-1 if match[1] in ("下降", "减少") else 1)
    if re.search(label + r"[为]?\d[\d,.]*(?:万亿|亿)元[，,](?:与上年同期持平|同比持平)", body):
        return 0.0
    raise ValueError("原表缺少指定分项的同比变化")


def china_report(series, doc, title):
    if doc.select_one('meta[name="ArticleTitle"]')["content"].strip() != title:
        raise ValueError("栏目标题和原件不符")
    released = date.fromisoformat(doc.select_one('meta[name="PubDate"]')["content"][:10])
    period = chinese_period(title)
    body = "".join(doc.stripped_strings).replace("\xa0", "").replace(" ", "")
    if series == "cn_credit":
        if f"{period.year}年{period.month}月末社会融资规模存量" not in body:
            raise ValueError("社融存量统计期不符")
        measures = [metric(label, growth(body, label), "%", "月末余额比上年同月")
                    for label in ("社会融资规模存量", "对实体经济发放的人民币贷款余额")]
    else:
        measures = [metric(label, growth(body, label), "%", "年初至该月累计金额比上年同期")
                    for label in ("全国一般公共预算收入", "全国一般公共预算支出", "国有土地使用权出让收入")]
    return released, period, measures


def korea_report(doc, title):
    if not doc.title or doc.title.get_text(" ", strip=True).split("<")[0].strip() != title:
        raise ValueError("韩国月报标题和栏目不符")
    y, m = re.match(r"(\d{4})년\s*(\d{1,2})월", title).groups()
    period = date(int(y), int(m), 1)
    registered = doc.find("em", string=lambda t: t and t.strip() == "등록일")
    if registered is None:
        raise ValueError("缺原始发布日期")
    released = date.fromisoformat(registered.find_next_sibling("span").get_text(strip=True))
    for table in doc.select("table"):
        text = "".join(table.stripped_strings).replace(" ", "")
        if not all(x in text for x in ("품목별수출액", "억달러", "증감률(%)")):
            continue
        for header in table.select("tr"):
            cells = header.find_all(["th", "td"], recursive=False)
            names = [c.get_text(strip=True) for c in cells]
            if "반도체" not in names:
                continue
            pos = names.index("반도체")
            if cells[pos].get("colspan") != "2":
                raise ValueError("半导体金额及同比的列结构有变")
            offset = sum(int(c.get("colspan", 1)) for c in cells[:pos])
            next_row = header.find_next_sibling("tr")
            values = [c.get_text("", strip=True).replace(",", "") for c in next_row.find_all(["td", "th"], recursive=False)]
            amount, rate = values[offset:offset + 2]
            if not re.fullmatch(NUMBER, amount) or not re.fullmatch(r"\([+△▲−-]?" + NUMBER + r"\)", rate):
                raise ValueError("出口金额或同比缺失")
            yoy = float(rate.strip("()").replace("△", "-").replace("▲", "-").replace("−", "-"))
            return released, period, [metric("半导体出口额", float(amount), "亿美元", "当月报关金额，按发布表取整"),
                                      metric("半导体出口额同比", yoy, "%", "当月金额比上年同月，按发布表取整")]
    raise ValueError("官方原表缺少芯片出口实绩")


def us_report(doc, url, now):
    title = next((h.get_text(" ", strip=True) for h in doc.select("h1")
                  if h.get_text(strip=True).startswith("Personal Income and Outlays,")), "")
    period = datetime.strptime(title, "Personal Income and Outlays, %B %Y").date()
    if not url.endswith(period.strftime("-%B-%Y").lower()):
        raise ValueError("美国月报标题、日期和地址不符")
    stamp = next((str(s).strip() for s in doc.stripped_strings if "EMBARGOED UNTIL RELEASE AT" in s), "")
    when = re.search(r"(\d{1,2}:\d{2})\s*([ap])\.m\.\s+E[SD]T,\s*\w+,\s*(\w+ \d{1,2}, \d{4})", stamp, re.I)
    if not when:
        raise ValueError("缺少正式发布时间")
    released = datetime.strptime(f"{when[3]} {when[1]} {when[2].upper()}M", "%B %d, %Y %I:%M %p")
    released = released.replace(tzinfo=ZoneInfo("America/New_York"))
    if released > now:
        raise ValueError("尚未公布")
    previous = (period - timedelta(days=1)).replace(day=1)
    labels = {"Real PCE": "扣除物价后的个人消费", "PCE price index": "个人消费价格",
              "PCE price index excluding food and energy": "扣除食品和能源的个人消费价格"}
    months = [calendar.month_name[d.month] for d in (previous, period)]
    for table in doc.select("table"):
        if "Percent change from preceding month" not in table.get_text(" ", strip=True):
            continue
        rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"], recursive=False)] for tr in table.select("tr")]
        if not any(row[-2:] == months for row in rows):
            continue
        measures = []
        for row in rows:
            if row and row[0] in labels and all(re.fullmatch(r"[-−]?\d+(?:\.\d+)?", x) for x in row[-2:]):
                current, prior = (float(x.replace("−", "-")) for x in (row[-1], row[-2]))
                measures.append({**metric(labels[row[0]], current, "%", "较上月，采用同一版表的一位小数"),
                                 "previous": prior})
        if {x["name"] for x in measures} == set(labels.values()):
            return released.date(), period, measures
    raise ValueError("未取得本期发布中口径一致的两个月")


def read_release(series, link, now, fetcher):
    url, title = link
    raw = fetcher(url)
    doc = BeautifulSoup(raw, "html.parser")
    if series == "us_consumption":
        released, period, measures = us_report(doc, url, now)
    elif series == "kr_chips":
        released, period, measures = korea_report(doc, title)
    else:
        released, period, measures = china_report(series, doc, title)
    if released > now.date() or released <= period or period > now.date():
        raise ValueError("发布日期与统计期不符")
    return {"title": TITLES[series] + f"（{period.year}年{period.month}月）", "date": str(released), "url": url,
            "facts": {"period": period.strftime("%Y-%m"), "measures": measures,
                      "original_sha256": hashlib.sha256(raw).hexdigest()}}


def read_economic_release(rule, now, fetcher):
    series = rule["economic_series"]
    if rule["feed_url"] != INDEX[series]:
        raise ValueError("统计系列与原始发布栏目不符")
    raw = fetcher(rule["feed_url"])
    links = release_links(series, raw)
    article = read_release(series, links[0], now, fetcher)
    facts = article["facts"]
    previous_month = (date.fromisoformat(facts["period"] + "-01") - timedelta(days=1)).strftime("%Y-%m")
    facts["previous_period"] = previous_month
    comparison_ok = series == "us_consumption"
    if comparison_ok:
        facts["comparison_url"] = article["url"]
    else:
        expected, before = previous_month, article["date"]
        for key, link in zip(("previous", "earlier"), links[1:3]):
            try:
                try:
                    prior = read_release(series, link, now, fetcher)
                except (OSError, subprocess.SubprocessError):
                    # A past page may fail briefly even when the current issue is up.
                    # Retry the exact comparison once, never skip to a different month.
                    if key != "previous":
                        raise
                    prior = read_release(series, link, now, fetcher)
                old = {m["name"]: m for m in prior["facts"]["measures"]}
                if (prior["facts"]["period"] != expected or prior["date"] >= before
                        or not all(m["name"] in old and old[m["name"]]["basis"] == m["basis"]
                                   and old[m["name"]]["unit"] == m["unit"] for m in facts["measures"])):
                    break
                for m in facts["measures"]:
                    m[key] = old[m["name"]]["value"]
                if key == "previous":
                    facts["comparison_url"] = prior["url"]
                    facts["comparison_date"] = prior["date"]
                    if digest := prior["facts"].get("original_sha256"):
                        facts["comparison_sha256"] = digest
                    comparison_ok = True
                else:
                    facts.update(earlier_period=expected, earlier_url=prior["url"])
                before = prior["date"]
                expected = (date.fromisoformat(expected + "-01") - timedelta(days=1)).strftime("%Y-%m")
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError, AttributeError):
                break
    facts["comparison_status"] = "同口径前期已核实" if comparison_ok else "前期未核实"
    for m in facts["measures"]:
        values = [m[key] for key in ("earlier", "previous", "value") if key in m]
        subject = "增速" if m["unit"] == "%" else "金额"
        m["direction"] = subject + direction(values, "月") if len(values) >= 2 else "只有本期数值"
    facts["next_check"] = NEXT_CHECK[series]
    return {article["url"]: article}, {article["url"]}, {
        "listed": len(links), "matched": 1, "invalid": 0 if comparison_ok else 1,
        "oldest_listed": article["date"], "latest_listed": article["date"],
        "latest_release": article, "feed_sha256": hashlib.sha256(raw).hexdigest(),
    }
