"""Build a dated public edition and its exact copy in a temporary test location."""

from datetime import timedelta

from lei_signal.public_events import collect


def publish_example(root, stamp, news, events=(), **extras):
    stamp=stamp.astimezone(collect.TZ)
    day = stamp.date()
    packet = {
        "as_of": str(day),
        "window_start": str(day - timedelta(days=6)),
        "window_end": str(day),
        "source_health": {},
        "publisher_news": news,
        "events": list(events),
        "system_public_archive": {"status": "模拟"},
        "public_source_refresh": {"status": "offline"},
        "semiconductors": {},
        "fed_pricing": {"status": "测试"},
    }
    packet.update(extras)
    collect.attach_handoff(packet, stamp)
    raw = collect.encode(packet)
    version = packet["handoff"]["snapshot_id"]
    for file in (
        root / "public" / "weekly.json",
        root / "history" / str(day) / "weekly.json",
        root / "history" / "snapshots" / f"{version}.json",
    ):
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(raw)
    return packet


def sample_release(stamp,release,**overrides):
    row=dict(status="complete", invalid=0, note="模拟核对", checked_at=stamp.isoformat(),
             last_success_at=stamp.isoformat(),latest_release=release,
             latest_listed=release["date"])
    return {**row,**overrides}
