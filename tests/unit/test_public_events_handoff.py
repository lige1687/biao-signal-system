"""The Dot must see one complete, dated read even during an outage or a retry."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from lei_signal.public_events import chip_week, collect, fed_pricing, publisher_news, upstream


def test_published_handoff_survives_failed_replacement_and_offline_read(tmp_path, monkeypatch):
    root = tmp_path / "weekly"
    monkeypatch.setenv("LEI_PUBLIC_EVENTS_HOME", str(root))
    now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    refresh_result = {
        "status": "partial",
        "as_of": now[:10],
        "checked_at": now,
        "checked_sources": 1,
        "failed_sources": 1,
        "coverage_status": "partial",
        "failures": [{"source_id": "cn-nbs", "reason_code": "http"}],
    }

    def fail(*_args):
        raise OSError("source offline")

    monkeypatch.setattr(collect, "fetch", fail)
    monkeypatch.setattr(publisher_news, "collect_publisher_news", lambda *a, **k: {"sources": {}, "items": []})
    monkeypatch.setattr(upstream, "refresh_public_sources", lambda *args: refresh_result)
    monkeypatch.setattr(chip_week, "industry_details", lambda *args: {})
    monkeypatch.setattr(fed_pricing, "observe", lambda *args, **kwargs: {"status": "报价未知"})
    empty_archive = {"approved_count": 0, "status": "已读取公开库", "events": []}
    monkeypatch.setattr(collect, "public_store", lambda *args: empty_archive.copy())

    bundle = collect.main()
    handoff = bundle["handoff"]
    assert handoff["coverage"]["status"] == "unavailable"
    assert bundle["weekly_editor"]["selection"] in handoff["editorial_scope"]
    assert "system/cn-nbs" in handoff["coverage"]["gaps"]
    output = root / "public/weekly.json"
    original = output.read_bytes()
    snapshot = root / "history/snapshots" / (handoff["snapshot_id"] + ".json")
    assert original == snapshot.read_bytes()

    normal_save = collect.save

    def broken_save(path, data):
        if path == output:
            raise OSError("publication interrupted")
        normal_save(path, data)

    monkeypatch.setattr(collect, "save", broken_save)
    with pytest.raises(OSError, match="publication interrupted"):
        collect.main()
    assert output.read_bytes() == original
    assert snapshot.read_bytes() == original

    monkeypatch.setattr(upstream, "refresh_public_sources", lambda *args: pytest.fail("refresh"))
    assert collect.main(offline=True) == json.loads(original)


def test_no_publication_is_distinct_from_failed_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("LEI_PUBLIC_EVENTS_HOME", str(tmp_path / "absent"))
    replay = collect.main(offline=True)
    assert replay["handoff"]["coverage"]["status"] == "unavailable"
    assert not (tmp_path / "absent").exists()
    replay["public_source_refresh"].update(
        status="cached", coverage_status="complete", as_of=replay["as_of"],
        checked_at=replay["as_of"] + "T18:30:00+08:00", checked_sources=5, failed_sources=0,
    )
    replay["system_public_archive"].update(approved_count=0, status="已读取公开库")
    coverage = collect.coverage_report(replay)
    assert coverage["status"] == "partial"
    assert coverage["sources"]["public_source_refresh"]["status"] == "complete"
    assert coverage["sources"]["system_public_archive"]["status"] == "complete"
    assert "bls_cpi" in coverage["gaps"]
