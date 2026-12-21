"""Public, amount-independent source snapshots for off-exchange fund queries."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

import requests

from lei_signal.api.config import cache_root

CN = ZoneInfo("Asia/Shanghai")
QUOTE_TTL_SECONDS = 15 * 60
PAGES = {
    "directory": "https://fund.eastmoney.com/js/fundcode_search.js",
    "summary": "https://qdiilimit.com/",
    "tt": "https://fundf10.eastmoney.com/jjfl_{code}.html",
    "hb": (
        "https://trade.ehowbuy.com/cgi/query/queryfundrateshow.htm?"
        "fundCodes={code}&productType=1&callback=success_jsonpCallback"
    ),
    "nf": "https://www.nffund.com/nfwebApi/customer/subscriptionAndRedemptionStatus",
    "gf": "https://www.gffunds.com.cn/api/v1/funds/fund-person-limit.shtml?fundcode={code}",
    "filings": (
        "https://api.fund.eastmoney.com/f10/JJGG?fundcode={code}&pageIndex=1&pageSize=100&type=0"
    ),
}
PUBLIC = {
    "filings": "https://fundf10.eastmoney.com/jjgg_{code}.html",
    "hb": "https://www.howbuy.com/fund/{code}/",
    "nf": "https://www.nffund.com/new/transaction-guide/product-status-and-limits.html",
    "gf": "https://www.gffunds.com.cn/funds/?fundcode={code}",
}
MAX_BYTES = 6_000_000


@dataclass(frozen=True)
class Snapshot:
    data: object
    at: str
    url: str
    problem: str = ""


def _filings(raw, code):
    """The same JJGG page as fund_disclosures, with a strict first-page requirement."""
    page = json.loads(raw)
    rows = page.get("Data")
    total = page.get("TotalCount")
    if (
        page.get("ErrCode") != 0
        or page.get("PageIndex", 1) not in (1, "1")
        or type(total) is not int
        or not isinstance(rows, list)
        or not rows
        or len(rows) != min(total, 100)
    ):
        raise ValueError("incomplete announcement page")
    items = []
    seen = set()
    for row in rows:
        aid = row["ID"]
        if (
            row["FUNDCODE"] != code
            or not re.fullmatch(r"AN[0-9]+", aid)
            or aid in seen
            or not row["TITLE"].strip()
        ):
            raise ValueError("misbound filing")
        seen.add(aid)
        items.append(
            {
                "date": date.fromisoformat(row["PUBLISHDATEDesc"][:10]).isoformat(),
                "title": row["TITLE"].strip(),
                "url": f"https://pdf.dfcfw.com/pdf/H2_{aid}_1.pdf",
            }
        )
    return json.dumps(items, ensure_ascii=False)


def _download(kind: str, code: str) -> str:
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update(
            {"User-Agent": "Mozilla/5.0", "Referer": "https://fund.eastmoney.com/"}
        )
        url = PAGES[kind].format(code=code)
        if kind in PUBLIC:
            session.headers["Referer"] = PUBLIC[kind].format(code=code)
        # Nanfang's public product table uses an empty POST, never an account query.
        with session.request(
            "POST" if kind == "nf" else "GET",
            url,
            stream=True,
            timeout=(3, 6),
            allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise ValueError("unexpected response")
            buf = bytearray()
            for chunk in response.iter_content(65536):
                if len(buf) + len(chunk) > MAX_BYTES:
                    raise ValueError("oversized response")
                buf.extend(chunk)
            text = buf.decode("utf-8-sig")
            return _filings(text, code) if kind == "filings" else text


def directory(text: str) -> dict[str, str]:
    match = re.fullmatch(r"\s*var\s+r\s*=\s*(\[.*\])\s*;?\s*", text, re.S)
    if not match:
        raise ValueError("invalid fund directory")
    rows = json.loads(match[1])
    result = {}
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) < 3
            or not isinstance(row[0], str)
            or not re.fullmatch(r"[0-9]{6}", row[0])
            or not isinstance(row[2], str)
            or not 1 <= len(row[2]) <= 120
            or row[0] in result
        ):
            raise ValueError("invalid fund identity")
        result[row[0]] = row[2]
    if not result:
        raise ValueError("empty directory")
    return result


def _save(path: Path, record: dict):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as f:
            json.dump(record, f, ensure_ascii=False)
        os.replace(f.name, path)
    except OSError:
        # Read-only runs can still return a freshly verified response.
        return


class PublicPages:
    """Cache only public pages, never user questions, balances or calculated tiers."""

    def __init__(self, *, now=None, root=None, refresh=False, download=None):
        self.now = (now or datetime.now(CN)).astimezone(CN)
        self.day = self.now.date().isoformat()
        self.root = Path(root or cache_root()) / "otc_public_v1"
        self.refresh = refresh
        self.download = download or _download

    def read(self, kind, code="", *, amount=None):
        if kind not in PAGES or not isinstance(code, str):
            raise ValueError("无效的基金代码或查询对象。")
        if not re.fullmatch("[0-9]{6}" if "{code}" in PAGES[kind] else "", code):
            raise ValueError("无效的基金代码或查询对象。")
        url = PUBLIC.get(kind, PAGES[kind]).format(code=code)
        path = self.root / f"{kind}{code}.json"
        ttl = 6 * 3600 if kind == "directory" else QUOTE_TTL_SECONDS
        if not self.refresh:
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
                then = datetime.fromisoformat(entry["at"])
                if (
                    entry["key"] == [kind, code]
                    and then.tzinfo
                    and then.astimezone(CN).date() == self.now.date()
                    and 0 <= (self.now - then).total_seconds() < ttl
                ):
                    return Snapshot(self.parse(kind, code, entry["body"], amount), entry["at"], url)
            except (
                KeyError,
                ValueError,
                OSError,
                TypeError,
                AttributeError,
                RecursionError,
                IndexError,
                ArithmeticError,
            ):
                pass
        try:
            raw = self.download(kind, code)
            data = self.parse(kind, code, raw, amount)
        except (
            requests.RequestException,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            IndexError,
            ImportError,
            ArithmeticError,
            RecursionError,
            OSError,
        ):
            return Snapshot(None, "", url, "本次未核到有效资料，未沿用旧值。")
        at = self.now.isoformat(timespec="seconds")
        _save(path, {"at": at, "key": [kind, code], "body": raw})
        return Snapshot(data, at, url)

    def parse(self, kind, code, raw, amount):
        from .otc_channels import parse_guangfa, parse_howbuy, parse_southern
        from .otc_terms import parse_limits, parse_tiantian

        if kind == "directory":
            return directory(raw)
        if kind == "tt":
            return parse_tiantian(code, raw, amount)
        if kind == "hb":
            # The public rate lookup echoes server time, not the code.
            quote = parse_howbuy(code, raw, amount)
            stamp = json.loads(raw.strip().rstrip(";").split("(", 1)[1][:-1])["timestampServer"]
            if (
                abs(
                    datetime.fromtimestamp(int(stamp) / 1000, CN).timestamp() - self.now.timestamp()
                )
                > 900
            ):
                raise ValueError("expired quote")
            return quote
        if kind == "nf":
            return parse_southern(raw, self.day)
        if kind == "gf":
            return parse_guangfa(code, raw)
        if kind == "summary":
            day, records = parse_limits(raw)
            if day != self.day:
                raise ValueError("summary is not from today")
            return records
        rows = json.loads(raw)
        if (
            not isinstance(rows, list)
            or not rows
            or any(
                not isinstance(i, dict)
                or not isinstance(i.get("title"), str)
                or not re.fullmatch(r"https://pdf\.dfcfw\.com/pdf/H2_AN[0-9]+_1\.pdf", i["url"])
                or date.fromisoformat(i["date"]).isoformat() > self.day
                for i in rows
            )
            or len({r["url"] for r in rows}) != len(rows)
            or any(a["date"] < b["date"] for a, b in zip(rows, rows[1:], strict=False))
        ):
            raise ValueError("invalid notices")
        return rows
