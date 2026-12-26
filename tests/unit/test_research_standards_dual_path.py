"""Acceptance and regression tests for dual-path research standards & contract sync."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from lei_signal.research import workflow

REPO_ROOT = Path(__file__).resolve().parents[2]
RESEARCH_DIR = REPO_ROOT / "docs" / "research"
CATALOG_PATH = RESEARCH_DIR / "current-standards.json"

PROTECTED_SHA256 = {
    "docs/research/proposals/squeeze-breakout-etf-2026-12-25/RESEARCH-DRAFT.md": (
        "a5785138e92e1b80c0fcd71c711f6f63aeaa3b3e3835e3260d93051a22d4a634"
    ),
    "docs/experiments/raw/squeeze-breakout-etf-2026-12-25/stage1_trigger_count.py": (
        "7b4dc98bef343fd7fb499fa9592246b84481c6766ede1c5f9f95949089699e10"
    ),
    "docs/experiments/raw/squeeze-breakout-etf-2026-12-25/stage1_results.json": (
        "f85592ea88d5088d2cf7df6142723d815cc935aa0417c4d2e2bb84cfe38d14bf"
    ),
    "docs/experiments/registry.json": (
        "e8f206042de84918ad3844c7308df752316503475b64587c9b87a0423875eb5d"
    ),
}


def _read(rel_path: str) -> str:
    return (REPO_ROOT / rel_path).read_text(encoding="utf-8")


def _sha256(rel_path: str) -> str:
    return hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest()


def test_current_standards_catalog_schema_and_version_bindings() -> None:
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))

    assert catalog["schema_version"] == "research-standards/1.0"
    assert catalog["new_entry"] == "scripts/run_factor_lab.py --workflow-contract"
    assert catalog["legacy_frozen_studies"] == "keep_original_bindings"
    assert catalog["new_contract_schema"] == "research-workflow/1.1"
    assert catalog["definition_registry"] == "docs/research/definitions.v1.json"
    assert catalog["report_registry"] == "docs/experiments/registry.json"
    assert catalog["strategy_sources"] == "configs/strategy-documents.v1.json"

    expected_versions = {
        "mission": "1.2.0",
        "question_method": "1.3.0",
        "increment": "1.2.0",
        "principles": "1.3",
        "execution": "1.1.0",
        "definition": "1.2.0",
        "template": "1.3.0",
    }
    standards = catalog["standards"]
    assert set(standards.keys()) == set(expected_versions.keys())

    # Exact replica of workflow.actual_bindings() standard-version check invariant.
    for key, expected_ver in expected_versions.items():
        item = standards[key]
        assert item["version"] == expected_ver
        doc_path = REPO_ROOT / item["path"]
        assert doc_path.is_file(), f"Missing standard document: {doc_path}"
        assert item["version"] in doc_path.read_text(encoding="utf-8"), (
            f"central standard version {item['version']} not present in {item['path']}"
        )


def test_workflow_contract_guard_and_catalog_binding_compatibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert workflow.CATALOG == "docs/research/current-standards.json"

    fake_card = {
        "id": "macro.test",
        "version": "1.0.0",
        "status": "OUT_OF_SCOPE",
        "research_owner": "sentiment_agent",
        "uses": ["research_signal"],
        "dependencies": [],
    }
    monkeypatch.setattr(workflow.definitions, "resolve", lambda _reg, _ref: fake_card)

    # Confirm technical-adapter OUT_OF_SCOPE / sentiment_agent guard remains intact.
    with pytest.raises(workflow.WorkflowBlocked, match="out_of_scope"):
        workflow._closure({}, ["macro.test@1.0.0"])


@pytest.mark.parametrize(
    "rel_path",
    [
        "docs/research/research-question-method-standard.md",
        "docs/research/factor-increment-evidence-standard.md",
        "docs/research/experiment-backtest-principles.md",
        "docs/research/experiment-report-template.md",
        "docs/research/lei-factor-research-mission.md",
        "docs/research/research-workflow-usage.md",
    ],
)
def test_legacy_frozen_studies_preserved_in_updated_docs(rel_path: str) -> None:
    text = _read(rel_path)
    assert "legacy_frozen_studies" in text
    assert "keep_original_bindings" in text or "维持原绑定" in text


@pytest.mark.parametrize(
    "rel_path",
    [
        "docs/research/research-question-method-standard.md",
        "docs/research/factor-increment-evidence-standard.md",
        "docs/research/experiment-backtest-principles.md",
        "docs/research/research-workflow-usage.md",
    ],
)
def test_independent_event_window_counting_codified(rel_path: str) -> None:
    text = _read(rel_path)
    assert "raw_triggers" in text
    assert "independent_event_windows" in text
    assert "ISO" in text
    assert "QDII" in text
    assert "5" in text and "7" in text
    assert ">= 15" in text or "< 15" in text


def test_dual_path_routing_rules_codified() -> None:
    method_doc = _read("docs/research/research-question-method-standard.md")
    inc_doc = _read("docs/research/factor-increment-evidence-standard.md")
    prin_doc = _read("docs/research/experiment-backtest-principles.md")

    for doc in (method_doc, inc_doc, prin_doc):
        # Path A: macro / economic-mechanism -> auxiliary positioning + exposure-matched control
        assert "Path A" in doc or "路径 A" in doc
        assert "风险刹车" in doc and "仓位上限" in doc
        assert "平均仓位" in doc or "暴露" in doc

        # Path B: technical pattern -> locked params zero tuning + cross-market conditional excess
        assert "Path B" in doc or "路径 B" in doc
        assert "SMA120" in doc and "SMA200" in doc
        assert "零" in doc and "调参" in doc
        assert "auxiliary_filter" in doc or "辅助" in doc

    assert "environment_score" in method_doc
    assert "position_cap" in method_doc
    assert "risk_brake" in method_doc
    assert "position_sizing_booster" in method_doc
    assert "ex-post exposure-matched de-leveraging diagnostic control" in inc_doc
    assert "0%" in prin_doc and "1.5%" in prin_doc
    assert "0bp/10bp/20bp" in prin_doc and "0bp/10bp/20bp" in inc_doc


def test_multi_indicator_incremental_evidence_rules_codified() -> None:
    inc_doc = _read("docs/research/factor-increment-evidence-standard.md")
    prin_doc = _read("docs/research/experiment-backtest-principles.md")

    for doc in (inc_doc, prin_doc):
        for verdict in ("ADOPT", "WATCH", "REJECT"):
            assert verdict in doc
        assert "共同有效样本" in doc
        assert "前向填充" in doc
        assert "共线" in doc
        assert "IS" in doc and "OOS" in doc
        assert "换手" in doc and ("费用" in doc or "成本" in doc)
        assert "适用边界" in doc

    assert "缺值" in inc_doc or "无效行" in inc_doc


def test_experiment_report_template_includes_dual_path_fields() -> None:
    tpl = _read("docs/research/experiment-report-template.md")
    for required_token in (
        "1.3.0",
        "v1.3",
        "signal_nature",
        "routing_path",
        "raw_triggers vs independent_event_windows",
        "incremental_combination_verdict",
        "ADOPT / WATCH / REJECT",
        "## 一句话结论（大白话）",
        "## 10. 最小决策卡",
    ):
        assert required_token in tpl


def test_scope_reconciliation_and_playbook_addendum() -> None:
    usage = _read("docs/research/research-workflow-usage.md")
    mission = _read("docs/research/lei-factor-research-mission.md")
    playbook = _read("docs/research-playbook.md")

    for doc in (usage, mission):
        assert "scripts/run_factor_lab.py --workflow-contract" in doc
        assert "src/lei_signal/research/workflow.py" in doc
        assert "OUT_OF_SCOPE" in doc
        assert "sentiment_agent" in doc
    assert "两类各自独立验证后，交互才可单独立项" in mission

    for n in range(1, 7):
        assert f"## 原则 {n}：" in playbook
    assert "2026-12-25" in playbook
    assert "双路径" in playbook


def test_protected_stage1_files_and_ledgers_untouched_and_valid() -> None:
    for rel_path, expected_hash in PROTECTED_SHA256.items():
        assert (REPO_ROOT / rel_path).is_file(), f"Protected file missing: {rel_path}"
        assert _sha256(rel_path) == expected_hash, f"Protected file modified: {rel_path}"

    task_state = json.loads(
        _read("docs/research/proposals/squeeze-breakout-etf-2026-12-25/task-state.json")
    )
    assert task_state["status"] == "halted_stage1_fail"
    assert (
        task_state["locked_params_sha256"]
        == "647caf3e8b89737ced721f72b40263373a8664576d4a1dc600e97492bf3813e1"
    )

    registry = json.loads(_read("docs/experiments/registry.json"))
    assert "entries" in registry or "reports" in registry or isinstance(registry, dict)

    # Confirm repo hygiene script runs cleanly when checked programmatically.
    spec = importlib.util.spec_from_file_location(
        "check_repo_hygiene", REPO_ROOT / "scripts" / "check_repo_hygiene.py"
    )
    assert spec is not None and spec.loader is not None
    hygiene = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hygiene)
    problems: list[str] = []
    hygiene.check_layer(
        REPO_ROOT, hygiene.ROOT_KEEP_FILES, hygiene.ROOT_KEEP_DIRS, "仓库根层", problems
    )
    assert problems == []
