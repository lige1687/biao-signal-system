"""Public documents for the existing refresh. No scheduler or account access."""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from . import china_cycle
from . import china_release as public
from .china_companies import collect_reports, periods, report_roster, roster

CACHE = Path.home() / ".lei_signal_lab" / "cache"


class Documents:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0"})
        self.deadline = time.monotonic() + 95

    def __call__(self, url, params=None):
        if url not in {
            *china_cycle.LINKS,
            public.LPR,
            public.FIN,
            public.NBS,
            public.PBC + "125469/index.html",
            public.PBC + "125475/index.html",
        } and not (public.FILE_RE.fullmatch(url) or public.PBC_RE.fullmatch(url)):
            raise ValueError("来源不在核实范围")
        left = self.deadline - time.monotonic()
        if left < 1:
            raise TimeoutError("更新等候下一批")
        headers = {}
        if url == public.FIN:
            headers["Referer"] = "https://data.eastmoney.com/"
        if url == public.LPR:
            headers["Referer"] = public.LPR_PAGE
        method = "POST" if url == public.LPR else "GET"
        with self.session.request(
            method,
            url,
            params=params,
            headers=headers,
            stream=True,
            timeout=(min(left, 4), min(left, 9)),
            allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise OSError("公开原表暂不可读")
            raw = bytearray()
            for part in response.iter_content(chunk_size=65536):
                raw.extend(part)
                limit = 8_000_000 if url in china_cycle.LINKS else 2_000_000
                if len(raw) > limit or time.monotonic() > self.deadline:
                    raise ValueError("本次未能完整收到原表")
            return bytes(raw)

    def close(self):
        self.session.close()


def _index(cache, now, get):
    # Reuse the signed public digest. On release days check the publisher if the
    # digest predates the current morning, rather than infer that nothing happened.
    root = cache.parent / "weekly-public-events"
    try:
        book = json.loads((root / "public/weekly.json").read_bytes())
        h = book["source_health"]["nbs"]
        dt = public.local(datetime.fromisoformat(h["checked_at"]))
        proof = h["evidence"]
        p = root / "evidence" / str(public.day(book["as_of"])) / proof["snapshot"]
        if (
            h["source_url"] != public.NBS
            or dt > now
            or dt.date() != now.date()
            or (dt.hour < 10 <= now.hour and now.weekday() < 5)
            or not re.fullmatch("nbs-[a-f0-9]{16}\\.raw", proof["snapshot"])
            or p.is_symlink()
            or p.stat().st_size > 2_000_000
        ):
            raise ValueError("统计目录需要复查")
        raw = p.read_bytes()
        if hashlib.sha256(raw).hexdigest() != proof["sha256"]:
            raise ValueError("目录与原件不符")
    except (KeyError, OSError, TypeError, ValueError):
        raw = get(public.NBS)
    return public.directory(raw, now)


def operations(get, now):
    for section in ("125475", "125469"):
        base = public.PBC + section + "/index.html"
        try:
            body = get(base)
        except (OSError, ValueError):
            continue
        doc = BeautifulSoup(body, "html.parser", from_encoding="utf8")
        links = set()
        for a in doc.select("a[href]"):
            text = (a.get("title") or "") + a.get_text("", strip=True)
            url = urljoin(base, a["href"])
            m = public.PBC_RE.fullmatch(url)
            if "公开市场业务交易公告" in text and m and m[1] <= now.strftime("%Y%m%d"):
                links.add((m[1], url))
        if links:
            last = max(d for d, _ in links)
            matching = [u for d, u in links if d == last]
            if len(matching) != 1:
                raise ValueError("当日有多份操作公告，需另核期限")
            return public.operation_body(get(matching[0]), matching[0], now)
    raise ValueError("缺少当日隔夜操作公告")


def _refresh(cache: Path, now: datetime, get):
    now = public.local(now)

    def last(key):
        try:
            return public.read(cache, key, now)
        except FileNotFoundError:
            return {}

    old = last("health").get("value", {}).get("items", {})
    items = dict(old)
    today = now.date()

    def collect(key, fn, delay, skip=None):
        prev = old.get(key, {})
        try:
            previous = last(key)
            # During live trading a fresh report download carries intraday quotes.
            # Keep the prior, verified close and preserve any failed refresh status.
            intraday = key == "industry" and today.weekday() < 5 and 9 <= now.hour < 15
            if previous and (prev.get("ok", True) or intraday) and skip and skip(previous["value"]):
                return
            if (
                prev
                and (now - datetime.fromisoformat(prev["checked"])).total_seconds() < delay * 60
            ):
                return
            value = fn()
            if (
                key == "operations"
                and today.weekday() < 5
                and now.hour >= 10
                and value["date"] < str(today)
            ):
                raise ValueError("当日隔夜操作尚未核到")
            if previous and key == "industry" and previous["value"]["date"] == value["date"]:
                old_date = previous["value"]["roster_day"]
                if value["roster_day"] < old_date:
                    raise ValueError("上市名单倒退")
                if (
                    sum(
                        r[11] == value["roster_day"] and r[13] is not None
                        for r in value["rows"].values()
                    )
                    < 0.8 * value["roster_n"]
                ):
                    raise ValueError("最新收盘尚未齐备")
            if previous and key in {"operations", "rates", "economy", "prices"}:
                prior = previous["value"]
                if key == "operations" and prior["date"] < value["date"]:
                    value["previous"] = {k: prior[k] for k in ("date", "rate", "url")}
                elif key == "operations" and prior.get("previous"):
                    value["previous"] = prior["previous"]
                if key == "rates" and value["date"] > prior["date"]:
                    first = prior["rows"][0]
                    if not any(r == first for r in value["rows"]):
                        raise ValueError("历史贷款报价变动，等待复核")
                fields = {
                    "operations": ("rate",),
                    "rates": ("rows",),
                    "economy": ("industry", "retail", "investment"),
                    "prices": ("cpi", "ppi"),
                }[key]
                if prior["date"] == value["date"] and any(prior[k] != value[k] for k in fields):
                    raise ValueError("同日原件被修正，需要复核")
            if key == "rates" and not public.quote_current(public.day(value["date"]), now):
                raise ValueError("等待新报价")
            public.save(cache, key, value, now)
            items[key] = {"checked": now.isoformat(), "ok": True, "date": value["date"]}
        except Exception as exc:
            items[key] = {
                "checked": now.isoformat(),
                "ok": False,
                "reason": type(exc).__name__,
                "last": prev.get("date", prev.get("last")),
            }

    due = public.lpr_due(now)
    collect(
        "rates",
        lambda: public.quotes(get(public.LPR, {"lang": "CN"}), now),
        25 if today >= due and today.replace(day=1) == due.replace(day=1) else 180,
        lambda x: (
            public.quote_current(public.day(x["date"]), now)
            and (today.day < 20 or now.hour < 9 or str(today)[:7] == x["date"][:7])
        ),
    )
    if today.weekday() < 5 and now.hour >= 9 or "operations" not in old:
        collect(
            "operations",
            lambda: operations(get, now),
            45 if 9 <= now.hour <= 11 else 240,
            lambda x: x["date"] == str(today),
        )
    directory = None

    def source():
        nonlocal directory
        if directory is None:
            directory = _index(cache, now, get)
        return directory

    def news(key, fn):
        def update():
            existing = last(key).get("value")
            if (
                existing
                and source().get({"prices": "cpi", "economy": "growth"}[key], ("",))[0]
                == existing["date"]
                and (today - public.day(existing["date"])).days > 3
            ):
                return existing
            return fn()

        hours = 1 if today.weekday() < 5 and 8 <= now.hour <= 12 and 7 <= today.day <= 21 else 10
        collect(
            key,
            update,
            hours * 60 - 5,
            lambda x: (
                x["period"] == str(public.month_move(today, -1))[:7]
                and (today - public.day(x["date"])).days > 3
            ),
        )

    news("prices", lambda: public.prices(source(), now))
    news("economy", lambda: public.activity(source(), get, now))
    active, preview = periods(today)

    def reports(end, partial=False):
        return collect_reports(
            lambda params: get(public.FIN, params), cache, end, now, partial=partial
        )

    def done(x):
        roster_day, names = roster(cache, now)
        if x["date"] != active or x["roster_day"] != roster_day:
            return False
        try:
            matched = report_roster(x, names, roster_day)
        except (TypeError, ValueError, KeyError, AttributeError):
            return False
        return (
            (len(matched) == len(names) or 9 <= now.hour < 15)
            and x["paired"] >= 0.8 * len(names)
            and sum(1 for r in x["rows"].values() if r[11] == roster_day and r[13] is not None)
            >= 0.80 * len(names)
            and (
                not old.get("industry")
                or today == datetime.fromisoformat(old["industry"]["checked"]).date()
                or today.weekday() >= 5
                or now.hour < 15
            )
        )

    collect("industry", lambda: reports(active), 30 if now.hour >= 15 else 120, done)
    # The first notices must never silently replace a complete comparison group.
    if preview and (now.hour >= 18 or now.hour < 10):
        collect("preview", lambda: reports(preview[-1], True), 10 * 60)
    if (cache / "macro_context/research_cycles").is_dir():
        collect(
            "cycle",
            lambda: china_cycle.fresh(cache, now, get),
            12 * 60,
            lambda x: x["period"] == str(today)[:7],
        )
    public.save(cache, "health", dict(date=str(today), items=items), now)
    from .china_history import capture

    try:
        added = capture(cache, now)
    except (
        ValueError,
        KeyError,
        OSError,
        TypeError,
        ImportError,
        AttributeError,
        IndexError,
        OverflowError,
    ):
        # Historical comparisons are optional. Preserve the source health report.
        return {"sources": items, "recording": "unavailable"}
    return {"sources": items, "first_seen": added}


def refresh_china(cache=CACHE, *, now=None, fetch=None):
    """Called only during the normal market collection. The research reader is offline."""
    now = now or datetime.now(public.SH)
    if fetch is not None:
        return _refresh(cache, now, fetch)
    docs = Documents()
    try:
        return _refresh(cache, now, docs)
    finally:
        docs.close()
