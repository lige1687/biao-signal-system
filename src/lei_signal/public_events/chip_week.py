"""Public semiconductor comparisons attached to the existing weekly brief."""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

from .capex import SOURCE_URL, parse_capex
from .semi_context import read_context


def _public_bytes(url, host, limit):
    if urlsplit(url).scheme != "https" or urlsplit(url).netloc != host:
        raise ValueError("unexpected original")
    request = Request(url, headers={"User-Agent": "LeiSignal public economic research"})
    with urlopen(request, timeout=8) as response:
        if urlsplit(response.geturl()).netloc != host:
            raise ValueError("unexpected source")
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("source exceeds size limit")
    return body


def marvell_figures(body):
    soup = BeautifulSoup(body, "html.parser")
    for table in soup.find_all("table"):
        rows = [[s for cell in row.find_all(["th", "td"], recursive=False)
                 if (s := cell.get_text(" ", strip=True))] for row in table.find_all("tr")]
        header = next((r for r in rows if r and re.fullmatch(
            r"Revenue by End Market\s*\(In millions\)", r[0], re.I)), None)
        if not header or len(header) != 6 or header[-2:] != ["YoY", "QoQ"]:
            continue
        periods = [datetime.strptime(v, "%B %d, %Y").date() for v in header[1:4]]
        if not (70 <= (periods[0] - periods[1]).days <= 105
                and 350 <= (periods[0] - periods[2]).days <= 380):
            continue
        row = next((r for r in rows if r and r[0].lower() == "data center"), [])
        cells = [v for v in row[1:] if v not in ("$", "%")]
        if len(cells) < 3 or not all(re.fullmatch(r"[\d,]+(?:\.\d+)?", v) for v in cells[:3]):
            continue
        amounts = [float(v.replace(",", "")) for v in cells[:3]]
        if min(amounts) <= 0:
            continue
        return dict(periods=[d.isoformat() for d in periods], value_usd_millions=amounts[0],
                    prior_quarter_usd_millions=amounts[1], year_ago_usd_millions=amounts[2],
                    yoy_pct=round(100 * (amounts[0] / amounts[2] - 1), 1),
                    scope="Marvell 数据中心部门收入，含通用服务器、网络和存储，涵盖范围大于纯 AI。")
    raise ValueError("财报未读到可比的三季数据中心收入")


def industry_details(root, now, events, offline, save, dump):
    directory = root / "evidence" / now.date().isoformat()
    snapshot = directory / "chip-week.json"
    if offline:
        if snapshot.exists():
            return json.loads(snapshot.read_text())
        return {"status": "截至本次回放，尚无当日留存的产业附表"}
    result = {"industry": read_context(now, root.parent), "supplier_results": []}
    cache = root / "history" / "last-msft-cash-capex.json"
    try:
        body = _public_bytes(SOURCE_URL, "data.sec.gov", 300000)
        facts = parse_capex(body, now)
        save(directory / ("msft-" + hashlib.sha256(body).hexdigest()[:16] + ".raw"), body)
        result["buyer_capex"] = dict(status="已核对申报", checked_at=now.isoformat(timespec="seconds"), **facts)
        dump(cache, result["buyer_capex"])
    except (OSError, URLError, ValueError, TypeError):
        prior = json.loads(cache.read_text()) if cache.exists() else {}
        result["buyer_capex"] = dict(prior, status="本次无法核实最新申报，已有数字仅供历史对照")
    for item in (e for e in events if e["source"] == "marvell"):
        detail = {"url": item["url"], "published_on": item["date"]}
        try:
            body = _public_bytes(item["url"], "investor.marvell.com", 2000000)
            save(directory / ("marvell-" + hashlib.sha256(body).hexdigest()[:16] + ".raw"), body)
            detail.update(marvell_figures(body))
            if detail["periods"][0] > item["date"]:
                raise ValueError("报告期应先于公告")
            result["supplier_results"].append(detail)
        except (OSError, URLError, ValueError, TypeError):
            result["supplier_results"].append(dict(url=item["url"], published_on=item["date"],
                                                   note="本次无法核实同口径部门收入，需回到财报原表。"))
    announcements = Path(__file__).with_name("chip-announcements.json")
    records = json.loads(announcements.read_text())
    result["prior_announcements"] = [e for e in records if e["verified_on"] <= now.date().isoformat()
                                     <= e["compare_through"]]
    dump(snapshot, result)
    return result
