"""Read and hand-in must not touch the production exchange or original reports."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from lei_signal.research import parallel_reports as reports
from lei_signal.research.parallel import Desk, sha

FIRST = "ls-0123456789ab"
SECOND = "ls-0123456789ac"
SOURCE = ("issuer filing", "FY 2000 USD gross", "v1", "2000-12-31", "2001-02-03")


@pytest.fixture
def roles(tmp_path):
    home = tmp_path / "home"
    root = tmp_path / "repo"
    home.mkdir()
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    coord = home / "coord.db"
    with sqlite3.connect(coord) as c:
        c.execute("create table research_leases(lease_id,conversation_id,status,expires_at)")
        for lease in (FIRST, SECOND):
            c.execute(
                "insert into research_leases values(?,?,'active',?)",
                (lease, "host", (datetime.now(UTC) + timedelta(minutes=5)).isoformat()),
            )
    d = Desk(root, home, coord)
    return (
        d,
        d.start(FIRST, "host")["job"],
        d.start(FIRST, "other", True)["job"],
        d.start(SECOND, "host")["job"],
    )


def put(d, job, name="report.md", body="Report"):
    (d.base / job / name).write_text(body)
    return d.save(job, name)["receipt"]


def test_no_clobber_or_reviewer_access(roles):
    d, a, b, c = roles
    with pytest.raises(ValueError):
        d.start(FIRST, "other")
    with pytest.raises(ValueError):
        d.start(FIRST, "host", True)
    receipt = put(d, a)
    assert d.save(a, "report.md")["result"] == "本机已有同版"
    with pytest.raises(ValueError):
        put(d, a, body="new edition")
    assert d.delivery(a, "report.md") == b"Report"
    with pytest.raises(ValueError):
        d.collect(b, [receipt], show=True)
    with pytest.raises(ValueError):
        d.collect(c, [receipt])
    with pytest.raises(ValueError):
        d.save(b, "../x.md")
    (d.base / b / "linked.md").symlink_to(d.base / a / "report.md")
    with pytest.raises(ValueError):
        d.save(b, "linked.md")
    refs = [receipt, b + "/report.md"]
    missing = d.collect(a, refs, 0.01, True)
    assert missing["pending"] == [refs[1]] and "text" not in missing
    with pytest.raises(ValueError):
        d.bundle(a, "final", refs)
    put(d, b, body="Counter")
    assert d.collect(a, refs, show=True)["text"][refs[1]] == "Counter"
    original = d.bundle(a, "final", refs)
    assert d.bundle(a, "final", refs[::-1]) == original
    with pytest.raises(ValueError):
        d.bundle(a, "final", [receipt])
    assert d.read_bundle(a, "final") == original
    with d.connect() as db:
        db.execute("UPDATE deliveries SET body=? WHERE job=?", (b"changed", b))
    with pytest.raises(ValueError):
        d.read_bundle(a, "final")


def test_single_writer_turn_resume_and_external_staging(roles):
    d, a, b, c = roles
    for job in (a, c):
        d.bundle(job, "v1", [put(d, job)])
    with ThreadPoolExecutor(2) as pool:
        won = list(pool.map(lambda j: d.turn(j, "v1")["acquired"], [a, c]))
    assert sum(won) == 1
    owner, other = (a, c) if won[0] else (c, a)
    assert not d.turn(owner, "v1")["acquired"]
    assert d.resume(d.job(owner)["lease"], "host")["work"][0]["version"] == "v1"
    with pytest.raises(ValueError):
        d.turn(other, "v1", release=True)
    d.turn(owner, "v1", release=True)
    (d.root / "unrelated").write_text("unchanged")
    subprocess.run(["git", "add", "unrelated"], cwd=d.root, check=True)
    with pytest.raises(ValueError):
        d.turn(other, "v1")
    assert subprocess.check_output(["git", "show", ":unrelated"], cwd=d.root) == b"unchanged"
    with d.connect() as db:
        assert db.execute("select count(*) from writer").fetchone()[0] == 0


def test_source_identity_expiry_and_version_checks(roles):
    d, a, b, c = roles
    assert d.source(b, *SOURCE)["state"] == "未找到可用原件"
    assert d.source(a, *SOURCE)["state"] == "已领取"
    assert d.find("issuer")["matches"][0]["ready"] is False
    assert "他人" in d.source(c, *SOURCE)["state"]
    with d.connect() as db:
        db.execute("UPDATE sources SET until=0")
    assert d.source(c, *SOURCE)["state"] == "已领取"
    f = "public.csv"
    (d.base / c / f).write_bytes(b"x\n2")
    (d.base / a / f).write_bytes(b"x\n3")
    with pytest.raises(ValueError):
        d.source(a, *SOURCE, file=f)
    d.source(c, *SOURCE, file=f)
    with pytest.raises(ValueError):
        d.source(a, *SOURCE, file=f)
    data = Path(d.source(b, *SOURCE, use=True)["input"])
    assert data.read_bytes() == b"x\n2" and data.stat().st_mode & 0o222 == 0
    assert d.source(a, "other", *SOURCE[1:], use=True)["state"] == "未找到可用原件"
    with pytest.raises(ValueError):
        d.source(a, "http://example.invalid?key=abc", *SOURCE[1:])
    with sqlite3.connect(d.coord) as db:
        db.execute("UPDATE research_leases SET status='expired'")
    with pytest.raises(ValueError):
        d.source(a, "new", *SOURCE[1:])
    with d.connect() as db:
        db.execute("UPDATE sources SET body=?", (b"x\n3",))
    with pytest.raises(ValueError):
        d.source(b, *SOURCE, use=True)


def test_targeted_read_refuses_changed_or_incomplete_versions(tmp_path, monkeypatch):
    from lei_signal.research import claim_reviews

    root = tmp_path.resolve()
    rel = reports.report_name("a-2001-01-01")
    for name in (reports.REGISTRY, reports.EXPERIENCE, reports.CATALOG, reports.KNOWLEDGE):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
    body = b"# Topic\n## A\nfoo\n## B\nbar"
    (root / rel).write_bytes(body)
    entry = dict(
        report_sha256=sha(body), category="test", execution_status="completed", oneLiner="old"
    )
    (root / reports.REGISTRY).write_text(json.dumps(dict(entries={rel: entry})))
    (root / reports.EXPERIENCE).write_text('{"entries":[]}')
    (root / reports.KNOWLEDGE).write_text('{"anti_patterns":[], "verified_edges":[]}')
    (root / reports.CATALOG).write_text("")
    assert reports.read(root, [rel], ["A"])["reports"][0]["original"] == ["## A\nfoo\n"]
    with pytest.raises(ValueError):
        reports.read(root, [rel], check=True)
    with pytest.raises(ValueError):
        reports.read(root, ["../" + rel])
    monkeypatch.setattr(claim_reviews, "lookup", lambda *args: [{"kind": "withdrawn"}])
    assert "historical_only" not in reports.read(root, [rel])["reports"][0]
    (root / rel).write_bytes(body + b"mismatch")
    with pytest.raises(ValueError):
        reports.read(root, [rel])
