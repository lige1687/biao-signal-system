"""Offline checks of real-time availability, separated providers and optional ingestion."""

import fcntl
import hashlib
import json
import runpy
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from lei_signal.market_context import forecast_archive as archive
from lei_signal.market_context import forecast_sources as sources

START = datetime(2023, 6, 26, 12, 0, tzinfo=UTC)
DUE = START + timedelta(days=2)


def row(forecast="49.5", **fields):
    return {
        "title": "Manufacturing PMI",
        "country": "CNY",
        "date": DUE.isoformat(),
        "forecast": forecast,
        "previous": "49.3",
        **fields,
    }


def serial(record):
    return json.dumps(record, ensure_ascii=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def export(rows, t=START):
    return serial(rows), format_datetime(t), format_datetime(t - timedelta(minutes=10))


def save(root, rows, t=START):
    raw, server, modified = export(rows, t)
    return archive.import_recorded(
        raw,
        source=sources.WEEKLY,
        received_at=t,
        checksum=digest(raw),
        root=root,
        server_date=server,
        modified=modified,
    )


def read(root, t=START, history=False):
    return archive.forecasts_as_of(t, root=root, history=history, audit=True)


def collect(root, at, fetch):
    return archive.refresh_forecasts(root, fetch=fetch, clock=lambda: at)


def blocked():
    pytest.fail("network not expected")


def test_no_read_side_effect(tmp_path):
    path = tmp_path / "blank"
    assert read(path)["events"] == []
    assert not path.exists()
    with pytest.raises(ValueError):
        read(path, START.replace(tzinfo=None))


def test_cutoff_is_after_body_not_before_download(tmp_path):
    server = format_datetime(START)
    recv = START + timedelta(seconds=2)
    clock = iter((START, recv))
    rows = [
        row(date=(START + timedelta(seconds=1)).isoformat()),
        row("0", title="Zero", date=recv.isoformat()),
        row("-0.5%", country="USD", title="Core Orders"),
        row("0.0%", country="USD", title="Rate"),
        row("190K", country="USD", title="Claims"),
        row("0", title="Zero surprise"),
        row("0.2", title="Known", actual="0"),
        row("0.3", title="Known also", actual_value=0),
        row("", title="Missing"),
        row(title="Japan", country="JPY"),
        row("49.4", title="Bad clock", date="2023-06-28T01:00:00"),
        row("nan", title="Missing value"),
    ]
    result = archive.refresh_forecasts(
        tmp_path, fetch=lambda: (serial(rows), server, None), clock=lambda: next(clock)
    )
    assert result["status"] == "received"
    assert result["kept"] == 4
    assert result["excluded"] == dict(
        elapsed=2, unpriced=2, already_reported=2, other_currency=1, unknown_time=1
    )
    assert not read(tmp_path, START)["events"]
    assert {x["forecast"] for x in read(tmp_path, recv)["events"]} == {"-0.5%", "0.0%", "190K", "0"}
    assert not read(tmp_path, DUE)["events"]
    old = read(tmp_path, DUE, True)
    assert len(old["events"]) == 4 and all(x["elapsed"] for x in old["events"])
    assert old["weekly_stale"] is True


def test_quote_changes_revert_and_no_later_view(tmp_path):
    for i, text in enumerate(["50.1", "50.1", "49.8", "50.1"]):
        moment = START + timedelta(hours=i)
        assert save(tmp_path, [row(text)], moment)["added"]
        assert not save(tmp_path, [row(text)], moment)["added"]
    with pytest.raises(ValueError, match="different receipt"):
        save(tmp_path, [row("88.8")])
    assert not read(tmp_path, START - timedelta(microseconds=1))["events"]
    assert read(tmp_path)["receipts"] == 1
    later = read(tmp_path, START + timedelta(hours=2))
    assert later["receipts"] == 3 and later["events"][0]["forecast"] == "49.8"
    last = read(tmp_path, START + timedelta(hours=4))
    assert last["receipts"] == 4
    changes = last["events"][0]["changes"]
    assert [r["forecast"] for r in changes] == ["50.1", "49.8", "50.1"]
    assert all("actual" not in entry for entry in changes)


def test_rescheduled_same_title_never_relabels_previous(tmp_path):
    save(tmp_path, [row(), row(title="Other index")])
    save(
        tmp_path,
        [row("48", date=(DUE - timedelta(hours=2)).isoformat())],
        START + timedelta(hours=1),
    )
    assert not any(r["check_schedule"] for r in read(tmp_path)["events"])
    records = read(tmp_path, START + timedelta(hours=2))["events"]
    assert len(records) == 3 and sum(r["check_schedule"] for r in records) == 2
    assert [x["forecast"] for x in records if x["last_export_includes"]] == ["48"]
    assert all(x["period"] is None for x in records)


def test_dst_clock_and_schedule_cutoff(tmp_path):
    rows = [
        row(date="2023-06-26T08:00:00-04:00", country="USD"),
        row(date="2023-06-26T08:01:00-04:00", country="USD"),
        row(date="2023-06-26T08:03:00-04:00", country="USD"),
    ]
    check = START + timedelta(minutes=1)
    x = sources.weekly_receipt(serial(rows), received_at=START, server_date=format_datetime(check))
    assert x["excluded"]["elapsed"] == 2 and len(x["events"]) == 1
    assert x["events"][0]["scheduled"] == "2023-06-26T12:03:00.000000+00:00"


def test_throttle_and_recovery(tmp_path):
    def offline():
        raise ConnectionError("must never be copied to the journal")

    bad = collect(tmp_path, START, offline)
    assert bad["status"] == "error" and bad["reason"] == "ConnectionError"
    assert "copied" not in str(read(tmp_path))
    assert collect(tmp_path, START + timedelta(hours=1), blocked)["status"] == "retry_later"
    then = START + timedelta(minutes=90)
    assert collect(tmp_path, then, lambda: export([row()], then))["kept"] == 1
    assert collect(tmp_path, then + timedelta(hours=5), blocked)["status"] == "cached"
    assert collect(tmp_path, then + timedelta(hours=6), offline)["status"] == "error"
    last = read(tmp_path, then + timedelta(hours=7))
    assert last["receipts"] == 1 and last["events"][0]["forecast"] == "49.5"
    assert last["last_check"]["status"] == "error"
    assert collect(tmp_path, START, blocked)["reason"] == "ClockMismatch"


@pytest.mark.parametrize("when", [START - timedelta(days=1), START + timedelta(hours=2)])
def test_stale_or_future_server_time(tmp_path, when):
    result = collect(tmp_path, START, lambda: export([row()], when))
    assert result["status"] == "error" and read(tmp_path)["receipts"] == 0


@pytest.mark.parametrize(
    "rows",
    [
        [],
        {"error": "offline"},
        [{"unknown": 1}],
        [row(), row("48.1")],
        [row(date=(START - timedelta(days=10)).isoformat())],
        [row(date=(START + timedelta(days=10)).isoformat())],
        [row(date="unknown")],
    ],
)
def test_bad_batch_is_not_a_success(tmp_path, rows):
    bad = collect(tmp_path, START, lambda: export(rows))
    assert bad["status"] == "error" and read(tmp_path)["receipts"] == 0


def bridge(**extra):
    metadata = {"country": "CN", "indicator_code": "30771467", "periodicity": "month"}
    entry = {
        "period": "2023-06-01",
        "release_at": DUE.isoformat(),
        "actual_value": "",
        "forecast_value": "49.4",
        "previous_value": "49.0",
        **extra,
    }
    return serial({"ok": True, "payload": {"info": metadata, "data": [entry]}})


def test_bridge_is_distinct_and_excludes_released_or_changed_sources(tmp_path):
    raw = bridge()
    with pytest.raises(ValueError):
        archive.import_recorded(
            raw, source=sources.BRIDGE, received_at=START, checksum="wrong", root=tmp_path
        )
    save(tmp_path, [row()])
    archive.import_recorded(
        raw, source=sources.BRIDGE, received_at=START, checksum=digest(raw), root=tmp_path
    )
    results = read(tmp_path)["events"]
    assert len(results) == 2 and {x["period"] for x in results} == {None, "2023-06"}
    assert {x["forecast"] for x in results} == {"49.4", "49.5"}
    for data in (bridge(actual_value=0), bridge(release_at=START.isoformat())):
        assert not sources.bridge_receipt(data, received_at=START, recorded_hash=digest(data))[
            "events"
        ]
    data = bridge(forecast_value="49.5%")
    with pytest.raises(ValueError):
        sources.bridge_receipt(data, received_at=START, recorded_hash=digest(data))


def test_concurrent_replay_and_lock(tmp_path):
    save(tmp_path, [row()])
    with ThreadPoolExecutor(max_workers=4) as pool:
        copies = list(pool.map(lambda _: save(tmp_path, [row()]), range(8)))
    assert not any(q["added"] for q in copies) and read(tmp_path)["receipts"] == 1
    with (tmp_path / "weekly.lock").open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        assert collect(tmp_path, START, blocked)["status"] == "busy"


@pytest.mark.parametrize("table", ["originals", "receipts"])
def test_evidence_damage_is_loud(tmp_path, table):
    save(tmp_path, [row()])
    with sqlite3.connect(tmp_path / archive.DB) as conn:
        conn.execute(f"UPDATE {table} SET body=?", ("bad" if table == "receipts" else b"bad",))
    conn.close()
    with pytest.raises(ValueError):
        read(tmp_path)


def test_download_connects_only_to_public_export(monkeypatch):
    class Response:
        status_code = 200
        url = sources.WEEKLY_URL
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Date": format_datetime(START),
        }
        raw = SimpleNamespace(read=lambda size, decode_content: serial([row()]))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def get(url, **kwargs):
        assert url == sources.WEEKLY_URL and kwargs["allow_redirects"] is False
        assert kwargs["timeout"][1] <= 10
        return Response()

    monkeypatch.setattr(sources.requests, "get", get)
    data = sources.download_week()
    assert data[0] == serial([row()]) and data[2] is None
    Response.status_code = 302
    with pytest.raises(ValueError):
        sources.download_week()


@pytest.mark.parametrize("scope,expected", [([], 1), (["--scope", "erp-us"], 0)])
def test_hook_is_optional_and_scope_limited(tmp_path, monkeypatch, capsys, scope, expected):
    calls = []

    def fail():
        calls.append(True)
        raise ValueError("must remain local")

    package = "lei_signal.market_context"
    script = Path(__file__).resolve().parents[2] / "scripts/launchd/refresh_market_observations.py"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", [str(script), *scope])
    monkeypatch.setattr(sys, "path", list(sys.path))
    for mod, values in [
        ("observation_refresh", dict(SCOPES=("erp-us",), run=lambda **args: {"ok": True})),
        ("macro_context_refresh", dict(refresh_macro_context_cache=lambda **kwargs: {"ok": True})),
        ("china_collection", dict(refresh_china=lambda: None)),
    ]:
        monkeypatch.setitem(sys.modules, package + "." + mod, SimpleNamespace(**values))
    monkeypatch.setattr(archive, "refresh_forecasts", fail)
    runpy.run_path(str(script), run_name="__main__")
    stdout, stderr = capsys.readouterr()
    assert len(calls) == expected and json.loads(stdout)["ok"] is True
    assert "must remain local" not in stderr


def test_offline_brief_distinguishes_revisions_withdrawal_and_staleness(tmp_path):
    assert "尚无公开周历" in archive.brief(read(tmp_path))
    save(tmp_path, [row("185K", title="Unemployment Claims", country="USD"), row("49.9")])
    save(tmp_path, [row("50.0")], START + timedelta(hours=3))
    early = archive.brief(read(tmp_path))
    assert "185,000" in early and "50.0" not in early
    assert "最新周历未再列出" not in early
    txt = archive.brief(read(tmp_path, START + timedelta(hours=16)))
    for key in ("49.9", "50.0", "历次变化", "12小时", "最新周历未再列出", "美国首次申领"):
        assert key in txt
    assert "预定时间已过" in archive.brief(read(tmp_path, DUE, True))
