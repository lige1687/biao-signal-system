"""Offline review fixtures. A date is a dependency, never evidence of an observation."""

import hashlib
import json
from copy import deepcopy
from datetime import datetime

import pytest

from lei_signal.copilot.research_followup import normalize_followup, read_followup
from lei_signal.copilot.research_topics import CONFIG, resolve_topic, topics

NOW = datetime.fromisoformat("2026-12-13T00:03:00+08:00")
SIX = "国内六项防线全亮"
CLOCK = "20项提醒"
STAR = "科创50换股"


@pytest.fixture
def repo(tmp_path):
    rows = deepcopy(list(topics().values()))
    (tmp_path / CONFIG).parent.mkdir(parents=True)
    d = tmp_path / "docs/experiments"
    d.mkdir(parents=True)
    entries = {}
    for row in rows:
        # A fictitious parent cannot inherit today's genuine follow-up.
        row.get("event", {}).pop("followup_report", None)
        path = tmp_path / row["report"]
        path.write_text(
            "# 验收用材料\n\n## "
            + row["heading"]
            + "\n\n同价对照只能说明名单差异。\n\n## 不读取\n\n无关材料"
        )
        row["report_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        entries[row["report"]] = {
            "sha256": row["report_sha256"],
            "execution_status": "completed",
            "updated_at": NOW.isoformat(),
            "oneLiner": "这一行没有经过原文核对，不得当作依据",
        }
    (tmp_path / CONFIG).write_text(json.dumps({"schema": 1, "topics": rows}))
    (d / "registry.json").write_text(json.dumps(dict(entries=entries)))
    return tmp_path


def release(ident, version):
    return dict(
        id=ident,
        version=version,
        stage_label="只供复核",
        evidence_state="current",
        next_step="本版本已停止",
        online_permissions_verified=True,
        permission_states={"agent": "unapproved", "daily": "revoked"},
        case_followup=dict(
            status="read",
            signal_date="2026-09-30",
            as_of="2026-12-11",
            elapsed_sessions=46,
            windows=[
                dict(sessions=20, status="settled"),
                dict(sessions=60, end_date="2026-12-31", status="pending"),
            ],
        ),
    )


def observation(_now):
    stats = dict(
        as_of="2026-12-11",
        common_close="2026-12-11",
        flagged_days={},
        flags={},
        both_states_checked=[],
        checked={
            n: dict(
                first_due=None,
                unknown_due=1,
                starts=1,
                complete_starts=0,
                separate_states=[],
                complete_separate_states=[],
            )
            for n in ("20", "60")
        },
    )
    result = {
        "summary": {"CN": dict(stats, signals=11), "US": dict(stats, signals=9)},
        "coverage": {},
        "last_collection": dict(
            state="checked", checked_at=_now.isoformat(), pending_cn=[], recording_updated=False
        ),
    }
    for i in range(20):
        name = "cn" if i < 11 else "us"
        result["coverage"][f"{name}-{i}"] = dict(
            benchmark="sh000300" if i < 11 else "spy", no_record=[], no_price=[]
        )
    result["coverage"]["resonance-us-2"] = dict(benchmark="spy", no_record=[], no_price=[])
    return result


def read(repo, label, **kwargs):
    return read_followup(label, root=repo, now=kwargs.pop("now", NOW), **kwargs)


def norm(root, raw, label):
    return normalize_followup(raw, {"query": label, "research_scope": "followup"}, root=root)


def test_title_list_requires_no_quotes_permissions_or_preferences(repo):
    result = read(repo, "")
    assert set(result["data"]["topics"]) == {SIX, CLOCK, STAR, "纳斯达克100换股"}
    assert result["research_use_only"]
    assert "facts" not in result["data"]


def test_wrong_registered_digest_does_not_open_other_sources_or_fall_back_to_one_liner(repo):
    def must_not_read(*args):
        pytest.fail("called dynamic reader for an unverified report")

    for row in topics(repo).values():
        (repo / row["report"]).write_text("后改原文")
        raw = read(repo, row["label"], read_observations=must_not_read, read_release=must_not_read)
        assert not raw["available"] and not norm(repo, raw, row["label"])["facts"]
        assert "这一行" not in str(raw)


def test_time_crossing_requires_new_documentation_not_an_inferred_observation(repo):
    prior = norm(repo, read(repo, STAR), STAR)
    assert prior["facts"]["observation_state"] == "waiting"
    assert prior["facts"]["permission_states"] == {"agent": "not_bound", "daily": "not_bound"}
    assert "只能说明" in prior["facts"]["report"]["excerpt"] and "无关材料" not in str(prior)
    assert "这一行" not in str(prior)
    new = norm(repo, read(repo, STAR, now=datetime.fromisoformat("2026-12-14T07:00:00Z")), STAR)
    assert new["facts"]["observation_state"] == "evidence_required"
    assert new["status"] == "partial"
    assert new["as_of"]["report_through"] == "2026-12-11"
    assert "observation_through" not in new["as_of"]


def test_stopped_release_and_date_followup_are_independent(repo):
    out = norm(repo, read(repo, SIX, read_release=release), SIX)
    assert out["facts"]["next"]["sessions"] == 60
    assert out["facts"]["next"]["earliest_date"] == "2026-12-31"
    assert out["facts"]["release"]["next_step"] == "本版本已停止"
    assert out["as_of"]["observation_through"] == "2026-12-11"
    assert out["as_of"]["report_through"] == "2026-11-26"
    assert out["facts"]["permission_states"] == {"agent": "unapproved", "daily": "revoked"}


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "other"},
        {"version": "v2"},
        {"evidence_state": "needs_review"},
        {"case_followup": {"status": "read", "signal_date": "2026-08-01"}},
        {"case_followup": {"status": "quotes_incomplete"}},
    ],
)
def test_wrong_release_date_or_blocked_case_never_leaks_results(repo, changes):
    out = norm(repo, read(repo, SIX, read_release=lambda *args: {**release(*args), **changes}), SIX)
    assert out["status"] == "partial"
    assert "release" not in out["facts"] and "observation_through" not in out["as_of"]
    assert out["facts"]["permission_states"] == {"agent": "unknown", "daily": "unknown"}
    assert "excerpt" not in out["facts"]["report"]


def test_no_verified_online_grant_is_not_refusal_or_approval(repo):
    out = norm(
        repo,
        read(
            repo,
            SIX,
            read_release=lambda *args: dict(
                release(*args),
                online_permissions_verified=False,
                permission_states={"agent": "approved", "daily": "approved"},
            ),
        ),
        SIX,
    )
    assert out["status"] == "partial" and out["facts"]["permission_states"] == {
        "agent": "unknown",
        "daily": "unknown",
    }


def test_untrusted_approval_tampering_cannot_enter_answers(repo):
    out = read(repo, STAR)
    out["data"]["facts"]["permission_states"]["agent"] = "approved"
    with pytest.raises(ValueError):
        norm(repo, out, STAR)
    out = read(repo, SIX, read_release=release)
    out["data"]["facts"]["release"]["version"] = "v2"
    with pytest.raises(ValueError):
        norm(repo, out, SIX)
    out = read(repo, SIX, read_release=release)
    out["data"]["facts"]["report"]["excerpt"] = "篡改摘要"
    with pytest.raises(ValueError):
        norm(repo, out, SIX)
    out = read(repo, SIX, read_release=release)
    out["data"]["facts"]["permission_states"]["daily"] = "approved"
    with pytest.raises(ValueError):
        norm(repo, out, SIX)


def test_only_single_signals_count_for_missing_collection_dates(repo):
    sample = observation(NOW)
    for k, row in sample["coverage"].items():
        if k.startswith("us-"):
            row["no_record"] = ["2026-12-09", "2026-12-10"]
    result = norm(repo, read(repo, CLOCK, read_observations=lambda now: sample), CLOCK)
    assert result["facts"]["markets"]["US"]["missing_record_dates"] == ["2026-12-09", "2026-12-10"]
    assert result["facts"]["observation_state"] == "waiting"
    sample["coverage"]["us-11"]["no_record"].append("2026-12-11")
    result = norm(repo, read(repo, CLOCK, read_observations=lambda now: sample), CLOCK)
    assert result["status"] == "partial"
    assert result["facts"]["markets"]["US"]["missing_latest_signals"] == 1


def test_changed_scope_or_empty_prices_cannot_look_current(repo):
    sample = observation(NOW)
    sample["summary"]["US"]["common_close"] = "2026-12-10"
    result = norm(repo, read(repo, CLOCK, read_observations=lambda now: sample), CLOCK)
    assert result["status"] == "partial"
    assert result["facts"]["markets"]["US"]["state"] == "incomplete_quotes"
    sample["summary"]["US"]["signals"] = 10
    result = norm(repo, read(repo, CLOCK, read_observations=lambda now: sample), CLOCK)
    assert result["facts"]["observation_state"] == "needs_review"
    assert "markets" not in result["facts"]


def test_duplicate_config_keys_and_out_of_scope_reports_refuse_read(repo):
    p = repo / CONFIG
    obj = json.loads(p.read_text())
    obj["topics"][0]["report"] = "../example.md"
    p.write_text(json.dumps(obj))
    assert resolve_topic(SIX, SIX, root=repo) is None
    with pytest.raises(ValueError):
        read(repo, SIX)
    p.write_text('{"schema":1,"schema":1,"topics":[]}')
    with pytest.raises(ValueError):
        read(repo, SIX)


def test_new_label_can_be_attached_without_another_code_branch(repo):
    p = repo / CONFIG
    obj = json.loads(p.read_text())
    row = deepcopy(next(entry for entry in obj["topics"] if entry["label"] == STAR))
    row.update(label="样本篮子调整", subjects=[["样本篮子"], ["调整", "换样"]])
    obj["topics"].append(row)
    p.write_text(json.dumps(obj))
    assert resolve_topic("样本篮子要换样了", "样本篮子要换样了", root=repo) == row["label"]
    assert read(repo, row["label"])["data"]["facts"]["observation_state"] == "waiting"


def add_event_report(repo, stamp="2026-12-14T15:40:00+08:00"):
    path = repo / CONFIG
    c = json.loads(path.read_text())
    event_row = next(row for row in c["topics"] if row["label"] == STAR)
    next_doc = repo / "docs/experiments/fixture-only-event-result.md"
    next_doc.write_text("# 仅供演练\n\n## 同题收盘核对\n\n这是独立的新材料。")
    h = hashlib.sha256(next_doc.read_bytes()).hexdigest()
    rel = str(next_doc.relative_to(repo))
    event_row["event"]["followup_report"] = dict(
        report=rel,
        heading="同题收盘核对",
        report_sha256=h,
        prior_sha256=event_row["report_sha256"],
        observed_through="2026-12-14",
    )
    path.write_text(json.dumps(c))
    index = repo / "docs/experiments/registry.json"
    r = json.loads(index.read_text())
    r["entries"][rel] = dict(sha256=h, execution_status="completed", updated_at=stamp)
    index.write_text(json.dumps(r))
    return next_doc


def test_arriving_report_is_dated_chained_and_distinct_from_calendar_and_previous_proof(repo):
    successor = add_event_report(repo)
    too_soon = read(repo, STAR)
    assert "这是独立的新材料" not in str(too_soon)
    assert "fixture-only-event-result" not in str(too_soon)
    after = datetime.fromisoformat("2026-12-14T16:20:00+08:00")
    actual = norm(repo, read(repo, STAR, now=after), STAR)
    assert actual["facts"]["observation_state"] == "report_received"
    assert actual["facts"]["event_report"]["excerpt"] == "这是独立的新材料。"
    assert actual["facts"]["report"]["observed_through"] == "2026-12-11"
    assert actual["as_of"]["observation_through"] == "2026-12-14"
    assert actual["facts"]["permission_states"] == {"agent": "not_bound", "daily": "not_bound"}
    successor.write_text("原件发生改变")
    blocked = norm(repo, read(repo, STAR, now=after), STAR)
    assert blocked["status"] == "partial"
    assert "event_report" not in blocked["facts"]


@pytest.mark.parametrize("when", ["2026-12-14T14:58:00+08:00", "2026-12-14T17:58:00+08:00"])
def test_preclose_or_publication_after_check_time_never_counts_as_an_event_result(repo, when):
    add_event_report(repo, when)
    current = datetime.fromisoformat("2026-12-14T16:20:00+08:00")
    actual = norm(repo, read(repo, STAR, now=current), STAR)
    assert actual["status"] == "partial"
    assert "event_report" not in actual["facts"] and "observation_through" not in actual["as_of"]


def test_dynamic_values_cannot_be_moved_into_the_future_or_substituted_between_subjects(repo):
    row = release("cn6-full-lit", "v1")
    row["case_followup"]["as_of"] = "2027-01-04"
    future = norm(repo, read(repo, SIX, read_release=lambda *_: row), SIX)
    assert future["status"] == "partial" and "release" not in future["facts"]
    row = release("cn6-full-lit", "v1")
    row["case_followup"]["windows"][1].update(status="settled")
    premature = norm(repo, read(repo, SIX, read_release=lambda *_: row), SIX)
    assert premature["status"] == "partial" and "release" not in premature["facts"]
    out = read(repo, STAR)
    out["data"]["facts"]["observation_state"] = "recorded"
    with pytest.raises(ValueError):
        norm(repo, out, STAR)
    out = read(repo, CLOCK, read_observations=observation)
    out["data"]["as_of"]["observation_through"]["US"] = "2026-12-14"
    with pytest.raises(ValueError):
        norm(repo, out, CLOCK)


def test_quote_date_is_not_the_same_as_record_or_verified_day(repo):
    sample = observation(NOW)
    session_days = ["2026-12-09", "2026-12-10", "2026-12-11"]
    for m in sample["summary"].values():
        m["sessions"] = session_days
    sample["coverage"]["us-11"]["no_record"].append("2026-12-11")
    sample["rows"] = [
        {
            "signal": signal,
            "day": d,
            "flags": ["signal_later"] if (signal, d) == ("cn-1", "2026-12-11") else [],
        }
        for signal, c in sample["coverage"].items()
        for d in session_days
        if d not in c["no_record"]
    ]
    result = norm(repo, read(repo, CLOCK, read_observations=lambda now: sample), CLOCK)
    cn, us = (result["facts"]["markets"][m] for m in ("CN", "US"))
    assert result["as_of"]["observation_through"] == {"US": "2026-12-10", "CN": "2026-12-11"}
    assert us["quote_through"] == us["latest_session"] == "2026-12-11"
    assert us["last_verified_date"] == cn["last_verified_date"] == "2026-12-10"
    assert us["missing_latest_signals"] == cn["unverified_latest_signals"] == 1
    assert cn["state"] == "unverified_records" and cn["latest_flags"] == {"signal_later": 1}
    assert result["status"] == "partial"
    assert any("日期" in s for s in result["limitations"])
    assert "核对" in result["facts"]["next"]["action_cn"]
    sample["summary"]["US"]["common_close"] = None
    result = norm(repo, read(repo, CLOCK, read_observations=lambda now: sample), CLOCK)
    assert result["as_of"]["observation_through"]["US"] is None
    assert result["facts"]["markets"]["US"]["last_verified_date"] is None


def test_unregistered_parent_or_wrong_day_does_not_reach_the_caller(repo):
    for stamp in (None, "2026-12-21T08:30:00+08:00", "2026-12-11T12:00:00"):
        registry = repo / "docs/experiments/registry.json"
        obj = json.loads(registry.read_bytes())
        obj["entries"][topics(repo)[STAR]["report"]]["updated_at"] = stamp
        registry.write_text(json.dumps(obj))
        assert read(repo, STAR)["available"] is False


@pytest.mark.parametrize("field", ["next", "sources", "limitations"])
def test_tampering_with_an_event_while_docs_are_blocked_is_rejected(repo, field):
    add_event_report(repo, "2026-12-14T13:40:00+08:00")
    actual = read(repo, STAR, now=datetime.fromisoformat("2026-12-15T08:00:00+08:00"))
    assert norm(repo, actual, STAR)["facts"]["observation_state"] == "needs_review"
    if field == "next":
        actual["data"]["facts"]["next"]["action_cn"] = "已核实"
    elif field == "limitations":
        actual["limitations"] = []
    else:
        actual["data"]["sources"].append("unknown")
    with pytest.raises(ValueError):
        norm(repo, actual, STAR)
