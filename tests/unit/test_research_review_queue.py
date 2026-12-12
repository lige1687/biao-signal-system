"""A catalogue is a record of ideas, not a current to-do list."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from lei_signal.api import research_intake as intake
from lei_signal.api import trusted_sources as sources


@pytest.mark.parametrize("verdict", ["BLOCK_INCOMPLETE", "unverified", "", "CLEAR_TO_RUN"])
def test_incomplete_preflight_does_not_approve_or_record_a_rejection(
    tmp_path, monkeypatch, verdict
):
    root = Path(__file__).resolve().parents[2]
    for rel in (sources.CANDIDATES_REL_PATH, sources.SOURCES_REL_PATH):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, tmp_path / rel)
    path = tmp_path / sources.CANDIDATES_REL_PATH
    data = json.loads(path.read_bytes())
    candidate = data["candidates"].pop(0)
    candidate["preflight_override_reason"] = "换一份明细也不能绕过资料不齐。"
    path.write_text(json.dumps(data, ensure_ascii=False))
    before = path.read_bytes()
    monkeypatch.setattr(
        intake,
        "run_research_preflight",
        lambda *a, **k: {"verdict": verdict, "coverage": {"complete": False}},
    )
    result = intake.admit_research_candidate(
        candidate, base=tmp_path, record_rejection=True, approved_by_user=True
    )
    assert not result["admitted"]
    assert result["preflight"]["verdict"] == "BLOCK_INCOMPLETE"
    assert path.read_bytes() == before


def test_report_and_duplicate_do_not_return_as_new_work(tmp_path):
    from lei_signal.api.research_queue import review_pool

    path = tmp_path / "docs/experiments/sample-2026-12-12.md"
    path.parent.mkdir(parents=True)
    path.write_text("核对原文")
    name = str(path.relative_to(tmp_path))
    meta = dict(
        execution_status="completed", report_sha256=hashlib.sha256(path.read_bytes()).hexdigest()
    )
    (path.parent / "registry.json").write_text(json.dumps({"entries": {name: meta}}))

    def item(key, **overrides):
        return dict(
            dict(
                id=key,
                name=key,
                priority="P0",
                status="queued",
                data_readiness="免费现成可算",
                preflight_verdict="CLEAR_TO_RUN",
            ),
            **overrides,
        )

    rows = [
        item("ready"),
        item("done"),
        item("hold"),
        item("new-match"),
        item("unavailable"),
        item("old", status="completed"),
        item("later", priority="P1"),
        item("data", status="needs_data"),
        item("denied"),
        item("duplicate_run"),
        item("active_work"),
        item("copy", preflight_override_reason="重复，没核实", preflight_verdict="BLOCK_DUPLICATE"),
    ]
    snapshot = json.dumps(rows)

    def vet(row, **kwargs):
        key = row["id"]
        assert kwargs == dict(base=tmp_path, ignore_existing_id=key, _pool_audit=True)
        verdict = {
            "hold": "BLOCK_DUPLICATE",
            "new-match": "WARN_OVERLAP",
            "unavailable": "BLOCK_INCOMPLETE",
            "copy": "BLOCK_DUPLICATE",
        }.get(key, "CLEAR_TO_RUN")
        return dict(
            decision="REJECT" if key == "denied" else "ADMIT",
            preflight=dict(
                verdict=verdict,
                self_reports=[name] if key == "done" else [],
                duplicate_run=key == "duplicate_run",
                active_work=key == "active_work",
            ),
        )

    queue = review_pool(rows, tmp_path, vet)
    by_id = {x["id"]: x for x in queue}
    assert [r["id"] for r in queue if r["review_next"]] == ["ready", "new-match"]
    assert by_id["done"]["reports"] == [name]
    assert by_id["new-match"]["changed"] and "相近" in by_id["new-match"]["reason_cn"]
    assert by_id["hold"]["state"] == "blocked"
    assert by_id["duplicate_run"]["state"] == "blocked"
    assert by_id["active_work"]["state"] == "active"
    assert all(not row["launch_allowed"] for row in queue)
    path.write_text("原件有变化")
    changed = review_pool(rows, tmp_path, vet)
    assert changed[1]["reports"] == [] and not changed[1]["review_next"]
    assert changed[1]["state"] == "report_pending"
    assert json.dumps(rows) == snapshot


def test_brief_separates_live_queue_from_registered_candidates():
    root = Path(__file__).resolve().parents[2]
    locations = [
        root / rel
        for rel in (
            sources.CANDIDATES_REL_PATH,
            sources.SOURCES_REL_PATH,
            "docs/literature-learning/intake-pending-review.v1.json",
        )
    ]
    originals = [path.read_bytes() for path in locations]
    doc = intake.build_ai_knowledge_brief()
    report = doc["candidate_review"]
    queue = {item["id"]: item for item in doc["ready_priority_queue"]}
    assert len(report) == len(sources.load_research_candidates()["candidates"])
    assert queue.keys() == {r["id"] for r in report if r["review_next"]}
    assert all(not item["launch_allowed"] for item in queue.values())
    assert "可直接派给" not in doc["markdown"]
    for r in report:
        if r["reports"] or r["state"] in {"blocked", "incomplete", "report_pending"}:
            assert r["id"] not in queue
        if r["id"] in queue:
            assert queue[r["id"]]["preflight"] == r["reason_cn"]
    assert [path.read_bytes() for path in locations] == originals


def test_missing_signal_read_is_not_claimed_current(monkeypatch):
    monkeypatch.setattr(
        intake,
        "_live_macro_freshness_snapshot",
        lambda: {"latest_signal_date": None, "total_signals": 0, "stale_or_blocked": []},
    )
    doc = intake.build_ai_knowledge_brief()
    assert "均处于正常" not in doc["markdown"]
    assert "待核" in doc["markdown"]


@pytest.mark.parametrize(
    "question", ["哪些研究不用重做？", "有哪些旧题已经有结果了？", "这轮研究先核对哪些？"]
)
def test_question_only_routes_explicit_research_review(question):
    from lei_signal.copilot.capability_reads import discover

    needs = discover({"question": question})["needs"]
    assert len(needs) == 1
    assert needs[0]["candidate_ids"] == ["research-search"]
    assert needs[0]["read_scenarios"] == [dict(query="旧研究查重", research_scope="followup")]


def test_review_cannot_reuse_a_different_old_decision(tmp_path, monkeypatch):
    from lei_signal.copilot.research_followup import normalize_followup, read_followup
    from lei_signal.copilot.research_topics import scenarios

    for q in (
        "直接帮我开始研究",
        "别查哪些研究不用重做",
        "哪些研究不用重做可以买？",
        "我的基金哪个不用换",
    ):
        assert "旧研究查重" not in str(scenarios(q, q))
    args = dict(query="旧研究查重", research_scope="followup")
    checked = [
        dict(
            id="p",
            name="一个旧题",
            state="report_pending",
            hold=True,
            review_next=False,
            reason_cn="原文待核",
            launch_allowed=False,
            reports=[],
            changed=True,
        )
    ]
    monkeypatch.setattr(
        intake, "current_review", lambda root: ({"updated_at": "2026-12-06"}, checked)
    )
    response = read_followup(args["query"], root=tmp_path)
    result = normalize_followup(response, args, root=tmp_path)
    assert result["status"] == "partial"
    assert result["facts"]["research_use_only"] and not result["facts"]["launch_allowed"]
    assert not result["facts"]["review_first"]
    checked[0].update(state="check", hold=False, review_next=True, reason_cn="请先核资料")
    with pytest.raises(ValueError):
        normalize_followup(response, args, root=tmp_path)


def test_genuine_gap_blocks_new_candidate_and_preserves_pending(tmp_path):
    from lei_signal.api.intake_staging import stage_research_candidate
    from tests.unit.intake_sandbox import prepare_intake_sandbox

    root = Path(__file__).resolve().parents[2]
    folder = prepare_intake_sandbox(root, tmp_path)
    p = tmp_path / sources.CANDIDATES_REL_PATH
    data = json.loads(p.read_bytes())
    candidate = data["candidates"].pop(0)
    p.write_text(json.dumps(data, ensure_ascii=False))
    prior = (folder / "intake-pending-review.v1.json").read_bytes()
    # Deliberately corrupt only the synthetic scratch registry.
    (tmp_path / "docs/experiments/registry.json").write_text("invalid")
    result = stage_research_candidate(candidate, base=tmp_path)
    assert not result["staged"]
    assert result["preflight"]["verdict"] == "BLOCK_INCOMPLETE"
    assert (folder / "intake-pending-review.v1.json").read_bytes() == prior


def test_same_research_goes_to_review_only_once_and_is_not_a_new_task(tmp_path, monkeypatch):
    """The same submitted idea can be novel in one archive and already researched in another."""
    from lei_signal.api.intake_staging import load_pending_review, stage_research_candidate
    from tests.unit.intake_sandbox import prepare_intake_sandbox

    root = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("LEI_LAB_HOME", str(tmp_path / "lab"))
    prepare_intake_sandbox(root, tmp_path, pending=False)
    sample = dict(
        id="rc-check-flow-sample",
        name="中美港宽基自由现金流分红质量筛选策略",
        subtitle="按相同日期核对场内基金资料",
        kind="timing_model",
        kind_label="择时与防守模型",
        system_layer="第三层·买卖节奏与风控手艺",
        system_fit_reason="只比较中美港宽基与场内基金相同日期的公开资料。",
        horizon="中期辅助",
        markets=["美股", "A股", "港股"],
        priority="P1",
        core_formula="对中美港宽基与行业场内基金按自由现金流与分红连续性排序配置。",
        target_decision="验证高现金流宽基与龙头三年维度能否稳定跑赢等权基准。",
        benchmark_opponent="固定等权持有和同样投入的现金对照",
        data_readiness="免费现成可算",
        data_source_hint="只核对公开报告和费用记录。",
        pitfall_watch="先核对报告时间和实际交易费用，保留反例。",
        source_ids=["inst-man-institute"],
        source_names="英仕曼研究院",
    )
    saved = (tmp_path / sources.CANDIDATES_REL_PATH).read_bytes()
    ok = stage_research_candidate(sample, base=tmp_path)
    assert ok["staged"] and not ok["admitted"] and ok["preflight"]["verdict"] == "CLEAR_TO_RUN"
    second = stage_research_candidate(dict(sample, id="rc-check-flow-copy"), base=tmp_path)
    assert second["decision"] == "DUPLICATE_PENDING" and not second["staged"]
    pending = load_pending_review(tmp_path)
    assert len(pending["pending_candidates"]) == 1 and not pending["decision_log"]
    assert (tmp_path / sources.CANDIDATES_REL_PATH).read_bytes() == saved
    assert not any(r["id"] == sample["id"] for r in intake.current_review(tmp_path)[1])
    # The real catalogue has acquired an overlapping result. Read only the
    # verdict here. Never stage this synthetic control against the user's pool.
    against_archive = intake.vet_research_candidate(sample, base=root)
    assert against_archive["decision"] == "REJECT"
    assert against_archive["preflight"]["verdict"] == "BLOCK_DUPLICATE"
    assert against_archive["preflight"]["matched_anti_patterns"]
