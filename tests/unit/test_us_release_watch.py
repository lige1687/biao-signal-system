"""Offline tests of the local bulletin archive. No request to a publisher."""

import hashlib
import json
from datetime import datetime, timedelta

import pytest

from lei_signal.market_context import us_release_watch as digest
from lei_signal.market_context.us_publications import publications

NOW = datetime.fromisoformat("2026-12-20T13:00:00+08:00")
JAN = datetime.fromisoformat("2027-01-09T10:00:00-05:00")


def _write(tmp_path, code, raw, now, *, seen=None):
    name = {"cpi": "bls_cpi", "empsit": "bls_jobs", "fed": "fed"}[code]
    finger = hashlib.sha256(raw).hexdigest()
    base = tmp_path / "weekly-public-events"
    seen = seen or now
    day = str(seen.date())
    path = base / "evidence" / day / (name + "-" + finger[:16] + ".raw")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    public = base / "public/weekly.json"
    public.parent.mkdir(exist_ok=True)
    item = dict(
        source_url=digest.FED if code == "fed" else f"https://www.bls.gov/feed/{code}.rss",
        checked_at=seen.isoformat(),
        evidence=dict(snapshot=path.name, sha256=finger),
    )
    public.write_text(json.dumps(dict(as_of=day, source_health={name: item})))
    return tmp_path / "cache", path


def _data(code, day, first):
    url = f"https://www.bls.gov/news.release/archives/{code}_{day[5:7]}{day[8:]}{day[:4]}.htm"
    return (
        f'<feed xmlns="http://www.w3.org/2005/Atom"><id>bls.gov:feed:{code}</id>'
        f'<entry><published>{day}T08:00:00-05:00</published><link href="{url}"/>'
        f"<content>{first}</content></entry></feed>"
    ).encode()


def test_same_edition_conflict_is_local_to_one_series(tmp_path):
    raw = _data(
        "cpi",
        "2026-12-10",
        "In November, the Consumer Price Index for All Urban "
        "Consumers rose 0.1 percent, seasonally adjusted (SA).",
    )
    cache, p = _write(tmp_path, "cpi", raw, NOW)
    r, gaps = publications(cache, NOW)
    assert "prices" not in r and "policy" in r and "jobs" in r and "不一致" in gaps[0]
    p.write_bytes(raw + b" ")
    assert "prices" in publications(cache, NOW)[0]
    _write(tmp_path, "cpi", raw, NOW, seen=NOW + timedelta(seconds=1))
    assert "prices" in publications(cache, NOW)[0]


@pytest.mark.parametrize(
    "code,day,body,want",
    [
        (
            "cpi",
            "2027-01-08",
            "In December, the Consumer Price Index for All "
            "Urban Consumers fell 0.3 percent, seasonally adjusted (SA).",
            "-0.3%",
        ),
        (
            "empsit",
            "2027-01-08",
            "Total nonfarm payroll employment rose by 111,000 in "
            "December, and the unemployment rate changed little at 4.1 percent.",
            "增加111,000人",
        ),
        (
            "empsit",
            "2027-01-08",
            "Both nonfarm payroll employment (-6,000) and the "
            "unemployment rate (4.0 percent) changed little in December.",
            "减少6,000人",
        ),
    ],
)
def test_only_a_later_day_and_a_matched_statistical_period(tmp_path, code, day, body, want):
    raw = _data(code, day, body)
    earlier = JAN - timedelta(days=1)
    cache, _ = _write(tmp_path, code, raw, earlier)
    additional = {}
    publications(cache, earlier, notices=additional)
    assert not additional
    a, gaps = publications(cache, JAN, notices=additional)
    assert "jobs" not in a and "prices" not in a and gaps
    assert want in str(additional) and "2026-12" in str(additional)
    for tampered in (
        raw.replace(b"December", b"January"),
        raw.replace(b".gov/", b".gov.evil.invalid/"),
        b"<!DOCTYPE x>" + raw,
        b"oops",
    ):
        new = {}
        _write(tmp_path, code, tampered, JAN)
        publications(cache, JAN, notices=new)
        assert not new


def test_later_policy_calendar_stops_assuming_the_old_rate(tmp_path):
    cache, _ = _write(
        tmp_path,
        "fed",
        b'<a href="/newsevents/pressreleases/monetary20261218a.htm">Statement</a>',
        NOW,
    )
    official, gaps = publications(cache, NOW)
    assert "policy" not in official and "outlook" not in official and "新决定" in gaps[0]
    assert "jobs" in official
