from datetime import UTC, datetime
import importlib.util
import json
from pathlib import Path

import pytest

from lei_signal.copilot.active_review import (
    ReviewSessionStore,
    build_decision_brief,
    render_decision_brief_markdown,
    render_review_markdown,
    start_active_review,
)
from tests.unit.test_active_review import _sample_sources


NOW = datetime(2026, 12, 1, tzinfo=UTC)
LEGACY = "旧版研究要求立即加码测试标的"


def test_unapproved_research_cannot_enter_decision_or_handoff(tmp_path: Path) -> None:
    store = ReviewSessionStore(tmp_path / "sessions")
    overrides = _sample_sources(cn_lit=6)
    overrides["research_knowledge"]["verified_edges"] = [{"title": LEGACY}]
    previous = start_active_review(store_dir=store.store_dir, now=NOW, source_overrides=overrides)
    store.record_feedback(previous["session_id"], stance="confirmed", item_cn="用户先比价", reason_cn="个人决定", now=NOW)
    prior_path = store.store_dir / f"{previous['session_id']}.json"
    prior = json.loads(prior_path.read_text())
    prior["confirmed_decisions"].append({"status": "active", "decision_cn": LEGACY, "reason_cn": "旧摘要"})
    prior_path.write_text(json.dumps(prior, ensure_ascii=False))
    store.record_research_resolution(
        question_cn="测试报告", verdict="PASSED_STAGE", verdict_cn="研究通过",
        summary_cn=LEGACY, info_state_change_cn=LEGACY, impact_on_review_cn=LEGACY,
        opposing_and_limits_cn=[LEGACY], evidence_refs=[], now=NOW,
    )
    exported = store.export_shared_handoff(tmp_path / "readonly", persist=False)
    assert not (tmp_path / "readonly").exists()
    assert "用户先比价" in exported["markdown"]
    assert LEGACY not in json.dumps(exported, ensure_ascii=False)

    brief = build_decision_brief(store_dir=store.store_dir, now=NOW, source_overrides=overrides)
    assert brief["research_authorization"]["approved_for_agent"] == []
    assert brief["infrastructure_snapshot"]["high_premium_cross_border"][0]["premium_pct"] == 11.6
    assert "用户先比价" in json.dumps(brief, ensure_ascii=False)
    assert LEGACY not in json.dumps(brief, ensure_ascii=False)
    markdown = render_decision_brief_markdown(brief)
    assert "历史实证不支持此时逆向加仓" not in markdown
    assert "新资金切勿" not in markdown

    review = start_active_review(store_dir=store.store_dir, now=NOW, source_overrides=overrides)
    assert LEGACY not in json.dumps(review, ensure_ascii=False)
    assert "闭卷期均战胜" not in render_review_markdown(review)
    assert store.list_resolutions()[0]["summary_cn"] == LEGACY


def test_release_surface_requires_agent_approval_with_an_exact_version(monkeypatch) -> None:
    from lei_signal.copilot import research_release_boundary as boundary

    rows = [
        {"id": "verified", "version": "2", "title": "审批通过的研究", "permissions": {"agent": True}},
        {"id": "raw", "version": "1", "title": LEGACY, "permissions": {"daily": True}},
        {"id": "no-version", "title": LEGACY, "permissions": {"agent": True}},
    ]
    monkeypatch.setattr(boundary, "_read_agent_releases", lambda **_: {"items": rows})
    release = boundary.load_research_authorization()
    assert [(r["id"], r["version"]) for r in release["approved_for_agent"]] == [("verified", "2")]
    assert LEGACY not in json.dumps(release, ensure_ascii=False)

    def unavailable(**_):
        raise OSError("failed reading the authoritative release store")

    monkeypatch.setattr(boundary, "_read_agent_releases", unavailable)
    assert boundary.load_research_authorization()["approved_for_agent"] == []


def test_approved_version_is_live_in_all_review_entries(tmp_path: Path, monkeypatch) -> None:
    from lei_signal.copilot import research_release_boundary as boundary

    record = {"id": "allowed", "version": "v2", "title": "批准研究", "permissions": {"agent": True}}
    rows = [record]
    monkeypatch.setattr(boundary, "_read_agent_releases", lambda **_: {"items": rows})
    store = ReviewSessionStore(tmp_path / "sessions")
    args = {"store_dir": store.store_dir, "now": NOW, "source_overrides": _sample_sources()}
    exports = (build_decision_brief(**args), start_active_review(**args),
               store.export_shared_handoff(persist=False)["state"])
    for payload in exports:
        assert payload["research_authorization"]["approved_for_agent"][0]["version"] == "v2"
    rows.clear()
    assert not build_decision_brief(**args)["research_authorization"]["approved_for_agent"]
    assert not store.export_shared_handoff(persist=False)["state"]["research_authorization"]["approved_for_agent"]


def test_client_refuses_legacy_decision_responses() -> None:
    query_path = Path(__file__).resolve().parents[2] / ".agents/skills/lei-system-chat/scripts/query.py"
    spec = importlib.util.spec_from_file_location("test_lei_query", query_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(ValueError, match="旧裁决未载入"):
        module.authorized_view({"markdown": LEGACY})
    with pytest.raises(ValueError, match="旧裁决未载入"):
        module.authorized_view({"state": {"markdown": LEGACY}}, handoff=True)
    current = {"research_authorization": {"approved_for_agent": []}}
    assert module.authorized_view(current) is current
