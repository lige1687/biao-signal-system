from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lei_signal.api.routes import research_releases
from lei_signal.factor_workbench.progress import STAGE_IDS
from lei_signal.research.release_workflow import (
    ReleaseConflict,
    ResearchReleaseStore,
    list_research_releases,
)


@pytest.fixture
def release(tmp_path: Path) -> tuple[ResearchReleaseStore, dict]:
    source = tmp_path / "docs/research/evidence.md"
    source.parent.mkdir(parents=True)
    source.write_text("前向研究和独立复核的具名原始记录", encoding="utf-8")
    (source.parent / "release-pilots.v1.json").write_text(
        json.dumps({"schema_version": 1, "items": []}), encoding="utf-8"
    )
    ref = {
        "path": "docs/research/evidence.md",
        "locator": "逐日账户和独立复核签收",
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
    }
    store = ResearchReleaseStore(
        repo_root=tmp_path,
        store_path=tmp_path / "db.sqlite3",
        clock=lambda: datetime(2024, 2, 1, tzinfo=UTC),
    )
    return store, ref


def _plan(ref: dict) -> dict:
    return {
        "risk_bearer": "权益投资人承担突发下跌",
        "risk_compensation": "承担市场风险换取长期风险溢价",
        "alternative_explanation": "规则可能只是在大跌后跟随过去价格",
        "universe": "沪深300",
        "benchmark": "同等平均仓位不动",
        "costs": "单边万分之五",
        "expected": "减轻深跌时的亏损",
        "failure": "正常年度长期拖累超过预定门槛",
        "timing": "当日收盘见信号，次日收盘成交",
        "overfit": "按日期留出，每个版本完整保留失败试验",
        "minimum_forward_events": 2,
        "sources": [ref],
    }


def _locked(store: ResearchReleaseStore, ref: dict) -> None:
    store.create(
        "pilot",
        "v1",
        {"title": "国内大盘防守", "mechanism": "资金紧张时降低暴露"},
        actor="研究者甲",
        request_id="create-first-version",
    )
    store.record(
        "pilot",
        "v1",
        "lock_plan",
        _plan(ref),
        expected_revision=1,
        actor="研究者甲",
        request_id="lock-first-plan",
    )


def _ready(store: ResearchReleaseStore, ref: dict) -> None:
    _locked(store, ref)
    store.record(
        "pilot",
        "v1",
        "record_test",
        {
            "verdict": "PASSED_STAGE",
            "actual": "净收益提高且最惨回撤下降",
            "limits": ["观察只覆盖沪深300"],
            "observed_through": "2024-01-01",
            "steps": {
                step: {
                    "status": "done",
                    "summary": f"{step} 已在原始附件记账",
                    "source_indices": [0],
                }
                for step in STAGE_IDS
            },
            "coverage_and_cost": {"少亏百分比": 1.0},
            "actual_exposure": {"平均持仓百分比": 80.0},
            "sources": [ref],
        },
        expected_revision=2,
        actor="研究者甲",
        request_id="save-first-test",
    )
    store.record(
        "pilot",
        "v1",
        "record_review",
        {"outcome": "confirmed", "summary": "另一路复算逐日现金和费用", "sources": [ref]},
        expected_revision=3,
        actor="复核者乙",
        request_id="save-first-review",
    )
    store.clock = lambda: datetime(2026, 1, 1, tzinfo=UTC)
    store.record(
        "pilot",
        "v1",
        "record_forward",
        {
            "status": "passed",
            "start": "2024-10-01",
            "observed_through": "2025-12-01",
            "events": 2,
            "summary": "冻结后的两轮独立行情已按原规则看完",
            "sources": [ref],
        },
        expected_revision=4,
        actor="研究者甲",
        request_id="save-first-forward",
    )
    store.record(
        "pilot",
        "v1",
        "request_approval",
        {"reason": "够两轮且在原范围内有效"},
        expected_revision=5,
        actor="研究者甲",
        request_id="submit-for-owner-review",
    )


def test_missing_steps_and_wrong_revision_cannot_advance(release) -> None:
    store, ref = release
    _locked(store, ref)
    with pytest.raises(ReleaseConflict):
        store.record(
            "pilot",
            "v1",
            "request_approval",
            {"reason": "未查证"},
            expected_revision=2,
            actor="研究者甲",
            request_id="try-skipping-ahead",
        )
    assert store.list("research")[0]["stage"] == "plan_locked"
    assert store.list("daily") == store.list("agent") == []


def test_independent_permissions_idempotently_follow_owner_and_new_version(
    release, monkeypatch
) -> None:
    store, ref = release
    _ready(store, ref)
    calls = []

    def verified(prompt: str) -> None:
        calls.append(prompt)

    monkeypatch.setattr("lei_signal.research.release_workflow.authenticate_owner", verified)
    args = dict(
        surface="daily",
        decision="approve",
        expected_revision=6,
        request_id="owner-approval-daily",
        reason="核对过并同意展示",
    )
    first = store.decide("pilot", "v1", **args)
    again = store.decide("pilot", "v1", **args)
    assert first["revision"] == again["revision"] == 7
    assert len(calls) == 1 and "国内大盘防守" in calls[0] and "v1" in calls[0]
    assert store.list("daily")[0]["permissions"] == {"daily": True, "agent": False}
    assert store.list("agent") == []
    store.create(
        "pilot",
        "v2",
        {"title": "国内大盘防守新版本", "mechanism": "新规则待核"},
        actor="研究者甲",
        request_id="create-unapproved-next-version",
        replaces="v1",
    )
    assert store.list("daily") == store.list("agent") == []
    assert len(store.list("research")) == 2


def test_changed_evidence_stops_approved_readers(release, monkeypatch) -> None:
    store, ref = release
    _ready(store, ref)
    monkeypatch.setattr("lei_signal.research.release_workflow.authenticate_owner", lambda _: None)
    store.decide(
        "pilot",
        "v1",
        surface="agent",
        decision="approve",
        expected_revision=6,
        request_id="approve-agent-after-touch-id",
        reason="本人同意供人工智能判断",
    )
    assert store.list("agent")
    (store.repo_root / ref["path"]).write_text("归档改动后必须重新验证", encoding="utf-8")
    assert store.list("agent") == []
    assert store.list("research")[0]["permissions"] == {"daily": False, "agent": False}


def test_existing_preflight_appears_once_and_keeps_its_history_when_evidence_is_recorded(
    release,
) -> None:
    store, ref = release
    row = {
        "ts": "2024-01-10T09:00:00+00:00",
        "action": "research_preflight",
        "topic": "开题实例",
        "spec_fingerprint": "fedcba9876543210",
        "verdict": "CLEAR_TO_RUN",
        "universe": "中证500",
        "signal_or_rule": "先测同一原规则",
    }
    store.ledger_path.parent.mkdir()
    store.ledger_path.write_text("\n".join(map(json.dumps, [row, row])) + "\n{", encoding="utf-8")
    [idea] = store.list("research")
    assert idea["id"] == "preflight-fedcba9876543210"
    assert idea["universe"] == "中证500" and idea["mechanism"] == "待说明"
    assert idea["revision"] == 0 and not store.store_path.exists()
    assert store.list("agent") == store.list("daily") == []
    store.record(
        idea["id"],
        idea["version"],
        "lock_plan",
        _plan(ref),
        expected_revision=0,
        actor="研究者甲",
        request_id="lock-registered-study",
    )
    store.ledger_path.rename(store.ledger_path.with_suffix(".archive"))
    [saved] = store.list("research")
    assert saved["id"] == idea["id"] and saved["revision"] == 1
    assert saved["stage"] == "plan_locked"
    assert [entry["action"] for entry in saved["history"]] == ["imported", "lock_plan"]


def test_nothing_is_written_if_owner_rejects_or_new_version_arrives_during_prompt(
    release, monkeypatch
) -> None:
    store, ref = release
    _ready(store, ref)
    args = {
        "surface": "agent",
        "decision": "approve",
        "expected_revision": 6,
        "request_id": "approve-in-racy-window",
        "reason": "请求本人批准",
    }

    def cancelled(_: str) -> None:
        raise PermissionError("本机本人取消")

    monkeypatch.setattr("lei_signal.research.release_workflow.authenticate_owner", cancelled)
    with pytest.raises(PermissionError):
        store.decide("pilot", "v1", **args)
    assert store.list("research")[0]["revision"] == 6

    def concurrent_new_version(_: str) -> None:
        store.create(
            "pilot",
            "v2",
            {"title": "研究规则已变", "mechanism": "补做更严格的对照"},
            actor="研究者甲",
            request_id="create-concurrent-version",
            replaces="v1",
        )

    monkeypatch.setattr(
        "lei_signal.research.release_workflow.authenticate_owner", concurrent_new_version
    )
    with pytest.raises(ReleaseConflict):
        store.decide("pilot", "v1", **args)
    assert store.list("agent") == []


def test_owner_http_path_is_local_to_the_review_page_and_permissions_are_not_inherited(
    release, monkeypatch
) -> None:
    store, ref = release
    _ready(store, ref)
    monkeypatch.setattr(research_releases, "ResearchReleaseStore", lambda: store)
    monkeypatch.setattr(
        research_releases,
        "list_research_releases",
        lambda surface: list_research_releases(
            surface=surface,
            repo_root=store.repo_root,
            store_path=store.store_path,
        ),
    )
    prompts = []
    monkeypatch.setattr("lei_signal.research.release_workflow.authenticate_owner", prompts.append)
    app = FastAPI()
    app.include_router(research_releases.router)

    async def loopback_app(scope, receive, send):
        await app({**scope, "client": ("127.0.0.1", 33000)}, receive, send)

    client = TestClient(loopback_app, base_url="http://127.0.0.1:8000")
    url = "/api/research-releases"
    decision_url = f"{url}/pilot/v1/decision"
    request = {
        "surface": "agent",
        "decision": "approve",
        "expected_revision": 6,
        "request_id": "approve-via-local-page",
        "reason": "批准人工智能日常判断",
    }
    headers = {
        "origin": "http://127.0.0.1:8000",
        "sec-fetch-site": "same-origin",
        "referer": "http://127.0.0.1:8000/factors?view=research",
    }

    research = client.get(url).json()
    assert research["pending_approval"][0]["pending_uses"] == ["daily", "agent"]
    assert client.post(decision_url, json=request).status_code == 403
    assert (
        client.post(
            decision_url, json=request, headers={**headers, "referer": "http://127.0.0.1:8000/"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            decision_url, json={**request, "authenticated": True}, headers=headers
        ).status_code
        == 422
    )
    assert not prompts and not client.get(f"{url}?surface=agent").json()["items"]
    assert client.post(decision_url, json=request, headers=headers).status_code == 200
    assert len(prompts) == 1 and "供人工智能日常判断" in prompts[0]
    assert not client.get(f"{url}?surface=daily").json()["items"]
    assert client.get(f"{url}?surface=agent").json()["items"][0]["id"] == "pilot"

    for revision, action in enumerate(["pause", "approve", "revoke"], start=7):
        after = client.post(
            decision_url,
            json={
                **request,
                "decision": action,
                "expected_revision": revision,
                "request_id": f"local-approval-{action}",
            },
            headers=headers,
        )
        assert after.status_code == 200
    assert not client.get(f"{url}?surface=agent").json()["items"]
    denied = client.post(
        decision_url,
        json={**request, "expected_revision": 10, "request_id": "cannot-approve-revoked"},
        headers=headers,
    )
    assert denied.status_code == 409
