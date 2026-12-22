"""Public Nasdaq-100 valuation observations, nominal yields and index closes.

Read only on a question. The optional explicit snapshot command retains a compact,
immutable copy for same-close reuse. No repository code from upstream is executed.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from lei_signal.api.close_sessions import last_completed

from . import fed_tables, treasury_real
from .picture_inputs import CN, NY, check

REPO = "caibingcheng/djeva"
REV = f"https://api.github.com/repos/{REPO}/commits/master"
ZIP = f"https://codeload.github.com/{REPO}/zip/"
PRICES = "https://fred.stlouisfed.org/data/NASDAQ100"
NOMINAL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value="
)
CMT = "https://fred.stlouisfed.org/series/DGS10"
_FAILED = (
    ValueError,
    OSError,
    LookupError,
    ArithmeticError,
    TypeError,
    AttributeError,
    BadZipFile,
    csv.Error,
    ElementTree.ParseError,
    RuntimeError,
    EOFError,
    zlib.error,
)


def _get(url, limit, timeout=10):
    # Fixed public endpoints only, with no credentials, query text, redirects or local details.
    started = time.monotonic()
    with requests.get(url, stream=True, timeout=(5, timeout), allow_redirects=False) as r:
        check(r.status_code == 200 and r.url == url)
        body = io.BytesIO()
        for chunk in r.iter_content(chunk_size=65536):
            check(body.tell() + len(chunk) <= limit and time.monotonic() - started < timeout * 5)
            body.write(chunk)
        check(body.tell() > 0)
        return body.getvalue()


def _row(raw, day):
    table = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    check(
        table.fieldnames
        and len(set(table.fieldnames)) == len(table.fieldnames)
        and {"index_code", "name", "pe", "created_at", "updated_at", "ts"} <= set(table.fieldnames)
    )
    found = [row for row in table if row["index_code"] == "NDX"]
    if not found:
        return None
    check(len(found) == 1 and found[0]["name"] == "纳指100")
    r = found[0]
    check(
        r["created_at"] == r["updated_at"]
        and all(re.fullmatch(r"\d{13}", r[key]) for key in ("created_at", "ts"))
    )
    return [day, int(r["ts"]), int(r["created_at"]), float(r["pe"]), r.get("source")]


def _rows(blob, revision):
    """Keep just the NDX observation in each dated file. Never extract or import the zip."""
    check(re.fullmatch(r"[0-9a-f]{40}", revision))
    rows = []
    with ZipFile(io.BytesIO(blob)) as z:
        files = z.infolist()
        check(len(files) < 15000)
        size = 0
        for item in files:
            m = re.fullmatch(r"djeva-" + revision + r"/csv/(\d{4}-\d\d-\d\d)\.csv", item.filename)
            if not m:
                continue
            size += item.file_size
            check(0 < item.file_size < 500_000 and size < 150_000_000)
            row = _row(z.read(item), m[1])
            if row:
                rows.append(row)
    check(len({x[0] for x in rows}) == len(rows) > 0)
    return sorted(rows)


def tree(revision):
    check(re.fullmatch(r"[0-9a-f]{40}", revision))
    url = f"https://api.github.com/repos/{REPO}/git/trees/{revision}?recursive=1"
    obj = json.loads(_get(url, 4_000_000))
    check(obj["sha"] == revision and obj["truncated"] is False)
    by_day = {}
    for entry in obj["tree"]:
        match = re.fullmatch(r"csv/(\d{4}-\d\d-\d\d)\.csv", entry["path"])
        if match:
            check(
                entry["type"] == "blob"
                and entry["mode"] == "100644"
                and re.fullmatch(r"[0-9a-f]{40}", entry["sha"])
                and match[1] not in by_day
            )
            by_day[match[1]] = entry["sha"]
    check(len(by_day) >= 500)
    return by_day


def _archive(seed=None):
    revision = json.loads(_get(REV, 2_000_000))["sha"]
    check(re.fullmatch(r"[0-9a-f]{40}", revision))
    if seed and revision == seed["revision"]:
        return {k: seed[k] for k in ("revision", "archive_sha256", "rows", "blobs")}
    blobs = tree(revision)
    if seed:
        old = seed["blobs"]
        diff = [d for d in blobs if old.get(d) != blobs[d]]
        if len(diff) <= 16 and old.keys() <= blobs.keys():
            # Compare all dated files, including the old ones. A revision cannot go unnoticed.
            kept = [r for r in seed["rows"] if r[0] in blobs and r[0] not in diff]

            def pull(day):
                url = f"https://raw.githubusercontent.com/{REPO}/{revision}/csv/{day}.csv"
                raw = _get(url, 499_999)
                check(hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == blobs[day])
                return _row(raw, day)

            with ThreadPoolExecutor(max_workers=3) as pool:
                kept.extend(r for r in pool.map(pull, diff) if r)
            return dict(revision=revision, blobs=blobs, archive_sha256=None, rows=sorted(kept))
    body = _get(ZIP + revision, 48_000_000, 28)
    return dict(
        revision=revision,
        blobs=blobs,
        archive_sha256=hashlib.sha256(body).hexdigest(),
        rows=_rows(body, revision),
    )


class LaggingValuation(ValueError):
    """A valid historical release did not yet cover the requested US close."""

    def __init__(self, latest):
        self.latest = latest
        super().__init__(f"本次能核实的纳指100市盈率只到{latest}。")


def align(rows, at, end):
    """Pair to the last closed US session at the vendor timestamp, never the CSV filename.

    Early vintages carry the Chinese day before the US open. Newer ones typically label the
    prior US session. Neither a future label nor a non-trading day can create an extra close.
    """
    result = {}
    counts = {"files": len(rows), "excluded": 0, "repeated": 0, "shifted": 0}
    prior = ""
    for file_day, millis, created, pe, source in rows:
        check(prior < file_day and date.fromisoformat(file_day) <= at.astimezone(CN).date())
        prior = file_day
        label = datetime.fromtimestamp(millis / 1000, CN)
        stamp = datetime.fromtimestamp(created / 1000, NY)
        check(
            stamp <= at
            and label <= stamp
            and not any((label.hour, label.minute, label.second))
            and math.isfinite(pe)
            and 0 < pe < 1000
        )
        session = last_completed(stamp, NY.key)
        check(session is not None and session <= end)
        # Ambiguous provider revisions and other upstream methods cannot fill a missing day.
        if (
            source not in (None, "5")
            or label.date() not in {session, stamp.date()}
            or (stamp.date() - session).days > 5
        ):
            counts["excluded"] += 1
            continue
        if session in result:
            first_at, first_pe = result[session]
            check(abs(first_pe / pe - 1) < 0.005)
            counts["repeated"] += 1
            if first_at <= stamp:
                continue
        result[session] = stamp, pe
    if result and end not in result:
        raise LaggingValuation(max(result))
    check(end in result)
    counts["shifted"] = sum(d != ts.date() for d, (ts, _) in result.items())
    return {d.isoformat(): v[1] for d, v in sorted(result.items())}, counts


def _treasury(blob, year, now):
    """Nominal par yield. Do not substitute the real-yield column used for the other plot."""
    check(0 < len(blob) < 1_000_000 and b"<!" not in blob and b"\0" not in blob)
    feed = ElementTree.fromstring(blob.decode("utf-8-sig"))
    check(
        feed.tag == "{http://www.w3.org/2005/Atom}feed"
        and feed.findtext("{*}title") == "DailyTreasuryYieldCurveRateData"
        and not any(n.get("rel") == "next" for n in feed.findall("{*}link"))
    )
    stamp = datetime.fromisoformat(feed.findtext("{*}updated"))
    check(stamp.utcoffset() is not None and stamp <= now)
    days = {}
    prior = ""
    for node in feed.findall("{*}entry"):
        (props,) = node.findall("{*}content/{*}properties")
        (key,), (value,) = props.findall("{*}NEW_DATE"), props.findall("{*}BC_10YEAR")
        check(
            re.fullmatch(r"\d{4}-\d\d-\d\dT00:00:00", key.text or "")
            and re.fullmatch(r"-?\d{1,2}(?:\.\d{1,4})?", value.text or "")
        )
        day = date.fromisoformat(key.text[:10])
        check(
            day.year == year
            and day.weekday() < 5
            and day <= stamp.astimezone(NY).date()
            and prior < day.isoformat()
            and -20 < float(value.text) < 50
        )
        prior = day.isoformat()
        days[prior] = float(value.text)
    check(0 < len(days) <= 265)
    return days


def nominal(cache, now, end, extra):
    root = cache / "macro_context"
    receipt = json.loads((root / "us_yield_curve.json").read_bytes())
    status = json.loads((root / "refresh_status.json").read_bytes())
    check(
        receipt["status"] == "ok"
        and receipt["unit"] == "percent"
        and not fed_tables.failed_latest(status, receipt, "us_yield_curve")
    )
    proof = receipt["proofs"]["DGS10"]
    values = fed_tables.verified(root, "DGS10", proof, now)
    check(str(values.index[-1].date()) == receipt["latest_date"])
    out = {str(day.date()): float(v) for day, v in values.items() if day.year >= end.year - 5}
    meta = dict(fred=proof["sha256"], through=max(out), overlap=0)
    if max(out) < str(end):
        annual = {}
        for yr in sorted({int(max(out)[:4]), end.year}):
            body = extra[str(yr)].encode()
            annual.update(_treasury(body, yr, now))
            meta[str(yr)] = hashlib.sha256(body).hexdigest()
        meta["overlap"] = treasury_real._match(annual, out, now)
        out.update(annual)
    check(max(out) == str(end))
    return out, meta


def price_table(text, now, end):
    """Require a daily Nasdaq-100 price index, both FRED table sections and their dated tail."""
    from bs4 import BeautifulSoup

    from lei_signal.fundamentals.us_macro_source import _pairs

    check(0 < len(text) <= 2_000_000)
    soup = BeautifulSoup(text, "html.parser")
    (meta,) = soup.select('table[aria-label^="metadata - "]')
    pairs = list(_pairs(meta))
    names = dict(pairs)
    check(
        len(pairs) == len(names)
        and names["Series ID"] == "NASDAQ100"
        and names["Frequency"] == "Daily, Close"
        and names["Units"] == "Index"
        and names["Seasonal Adjustment"] == "Not Seasonally Adjusted"
        and names["Source"] == "Nasdaq, Inc."
    )
    stamp = names["Last Updated"]
    release = datetime.strptime(stamp[:-4], "%Y-%m-%d %I:%M %p").replace(
        tzinfo=ZoneInfo("America/Chicago")
    )
    check(stamp[-3:] == release.tzname() and release <= now)
    (table,) = soup.select("table#data-table-observations")
    rows = list(_pairs(table))
    check(rows.pop(0) == ("DATE", "VALUE"))
    extra = soup.select("div#extra-rows")
    check(len(extra) <= 1)
    if extra:
        for line in extra[0].get_text().splitlines():
            if line.strip():
                m = re.fullmatch(r"#(\d{4}-\d\d-\d\d)\|\s*([^\s|]+)", line.strip())
                check(m)
                rows.append((m[1], m[2]))
    check(
        names["Date Range"] == f"{rows[0][0]} to {rows[-1][0]}"
        and rows[-1][0] <= str(min(release.date(), end))
    )
    data = {}
    prior = ""
    for day, raw in rows:
        check(prior < day and date.fromisoformat(day).isoformat() == day)
        prior = day
        if raw != "." and int(day[:4]) >= end.year - 5:
            value = float(raw)
            check(math.isfinite(value) and value > 0)
            data[pd.Timestamp(day)] = value
    check(len(data) >= 750 and 0 <= (end - max(data).date()).days <= 7)
    available = last_completed(release, NY.key)
    check(available is not None and max(data).date() <= available)
    return pd.Series(data, dtype=float)


def verified_window(cache, now, end, bundle=None):
    """Use one series. A local hole or a conflicting overlapping close is not a late update.

    Call only for an online current question. The optional per-question dictionary
    shares a single published snapshot with the valuation read, never the user packet.
    """
    from .picture_inputs import cached_closes, close_window

    check(end is not None and end == last_completed(now, NY.key))
    local, zone = cached_closes(cache, now, symbol="^NDX")
    check(zone == NY and local is not None and len(local))
    through = local.index[-1].date()
    check(through <= end)
    if through == end:
        return close_window(local, NY, end), None
    # Do not download if the prior series itself is incomplete or far out of date.
    previous = close_window(local, NY, through)
    start = pd.Timestamp(end) - pd.DateOffset(months=6)
    common = previous.loc[start:]
    check(len(common) >= 110)
    text = None
    if bundle is not None:
        check(not bundle)
        try:
            bundle.update(acquire(cache, now, end, live=True))
            text = bundle.get("prices")
        except _FAILED:
            # An unrelated earnings or bond feed must not prevent an index check.
            pass
    if not text:
        text = _get(PRICES, 2_000_000).decode("utf-8-sig")
    current = close_window(price_table(text, now, end), NY, end)
    overlap = current.loc[: pd.Timestamp(through)]
    check(overlap.index.equals(common.index))
    # Same tolerance as the existing Nasdaq-100 historical illustration.
    check(all(abs(q - r) <= max(0.25, 0.00001 * q) for q, r in zip(overlap, common, strict=True)))
    return current, through


def _optional(url, limit):
    try:
        return _get(url, limit).decode("utf-8-sig")
    except _FAILED:
        return ""


def download(end, seed=None):
    years = [end.year - 1, end.year] if end.month == 1 else [end.year]
    with ThreadPoolExecutor(max_workers=4) as pool:
        quotes = pool.submit(_archive, seed)
        price = pool.submit(_optional, PRICES, 2_000_000)
        annual = {str(y): pool.submit(_optional, NOMINAL + str(y), 999_999) for y in years}
    return {
        "at": datetime.now(UTC).isoformat(),
        "end": str(end),
        **quotes.result(),
        "prices": price.result(),
        "nominal": {y: obj.result() for y, obj in annual.items()},
    }


def _path(cache, end):
    return cache / "ndx-context" / f"ndx-{end}.json.gz"


def _encode(doc):
    return json.dumps(doc, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def _saved(dest, now):
    import gzip

    check(
        dest.is_file()
        and not dest.is_symlink()
        and not dest.parent.is_symlink()
        and dest.stat().st_size <= 2_000_000
    )
    with gzip.open(dest, "rb") as stream:
        body = stream.read(5_000_001)
        check(len(body) <= 5_000_000)
        item = json.loads(body)
    payload = item["payload"]
    check(item["sha256"] == hashlib.sha256(_encode(payload)).hexdigest())
    stamp = datetime.fromisoformat(payload["at"])
    check(
        stamp.utcoffset() is not None
        and stamp <= now
        and str(last_completed(stamp, NY.key)) == payload["end"]
        and dest.name == "ndx-" + payload["end"] + ".json.gz"
    )
    return payload


def acquire(cache, now, end, *, live):
    dest = _path(cache, end)
    check(not dest.parent.is_symlink() and not dest.is_symlink())
    if dest.exists():
        payload = _saved(dest, now)
        stamp = datetime.fromisoformat(payload["at"])
        if (now - stamp).total_seconds() <= 86400:
            return payload
    check(live)
    files = sorted(f for f in dest.parent.glob("ndx-????-??-??.json.gz") if f.name <= dest.name)
    payload = download(end, _saved(files[-1], now) if files else None)
    check(last_completed(datetime.fromisoformat(payload["at"]), NY.key) == end)
    return payload


def save_snapshot(cache: Path, payload):
    """Only called by a controller after verification. Never replace an existing observation."""
    import gzip

    day = date.fromisoformat(payload["end"])
    dest = _path(cache, day)
    check(not dest.parent.is_symlink() and not dest.is_symlink())
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    packed = gzip.compress(
        _encode({"payload": payload, "sha256": hashlib.sha256(_encode(payload)).hexdigest()}),
        mtime=0,
    )
    check(len(packed) <= 2_000_000)
    with dest.open("xb") as stream:
        stream.write(packed)
    return dest
