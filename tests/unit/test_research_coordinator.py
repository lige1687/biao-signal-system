"""Unit tests for the local multi-conversation research deduplication coordinator."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lei_signal.api.app import create_app
from lei_signal.api.routes.research_coord import MCP_TOOLS
from lei_signal.research import dr_lowcost
from lei_signal.research.coord_taxonomy import (
    COORD_SYNONYM_GROUPS,
    are_directions_opposite,
    normalize_direction,
    normalize_research_slots,
    normalize_universe,
)
from lei_signal.research.coordinator import ResearchCoordinator, ensure_local_token
from lei_signal.strategy_lab.knowledge_base import KnowledgeBase, run_research_preflight
from lei_signal.strategy_lab.validation import HoldoutVault
from tests.unit.test_preflight_source_coverage import write_preflight_sources

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_coord(tmp_path: Path) -> tuple[ResearchCoordinator, Path, Path]:
    repo = tmp_path / "repo"
    lab_home = tmp_path / "lab_home"
    queue_path = tmp_path / "dr-wait-queue.json"
    repo.mkdir()
    lab_home.mkdir()
    write_preflight_sources(repo)
    coord = ResearchCoordinator(
        db_path=lab_home / "research-coordinator.sqlite3",
        token_path=lab_home / "research-coordinator.token",
        repo_root=repo,
        lab_home=lab_home,
        queue_path=queue_path,
    )
    return coord, repo, queue_path


def _seed_anti_pattern(repo: Path, entry: dict[str, Any]) -> None:
    kb = KnowledgeBase(repo_root=repo)
    kb.record_entry("anti_patterns", entry)


def _seed_verified_edge(repo: Path, entry: dict[str, Any]) -> None:
    kb = KnowledgeBase(repo_root=repo)
    kb.record_entry("verified_edges", entry)


def test_taxonomy_normalization_synonyms_and_direction_separation() -> None:
    assert len(COORD_SYNONYM_GROUPS) >= 80

    assert normalize_universe("沪深300") == "CN_HS300"
    assert normalize_universe("510300") == "CN_HS300"
    assert normalize_universe("CSI300") == "CN_HS300"
    assert normalize_universe("000300") == "CN_HS300"

    assert normalize_universe("纳指") == "US_NDX"
    assert normalize_universe("NDX") == "US_NDX"
    assert normalize_universe("QQQ") == "US_NDX"
    assert normalize_universe("513100") == "US_NDX"
    assert normalize_universe("纳指100") == "US_NDX"

    assert normalize_universe("标普") == "US_SPX"
    assert normalize_universe("SPX") == "US_SPX"
    assert normalize_universe("SPY") == "US_SPX"
    assert normalize_universe("513500") == "US_SPX"

    assert normalize_universe("科创50") == "CN_STAR50"
    assert normalize_universe("588000") == "CN_STAR50"
    assert normalize_universe("创业板") == "CN_CHINEXT"
    assert normalize_universe("159915") == "CN_CHINEXT"
    assert normalize_universe("半导体") == "SEMI"
    assert normalize_universe("512480") == "SEMI"
    assert normalize_universe("SOX") == "SEMI"
    assert normalize_universe("红利低波") == "CN_DIVIDEND"
    assert normalize_universe("红利") == "CN_DIVIDEND"
    assert normalize_universe("512890") == "CN_DIVIDEND"
    assert normalize_universe("中证500") == "CN_CSI500"
    assert normalize_universe("中证1000") == "CN_CSI1000"
    assert normalize_universe("恒生科技") == "HK_HSTECH"

    s1 = normalize_research_slots("沪深300估值偏高暂停定投")
    s2 = normalize_research_slots("510300 PE太贵停止月投")
    assert s1.universe_norm == s2.universe_norm == "CN_HS300"
    assert s1.direction_norm == s2.direction_norm == "HIGH|PAUSE_REDUCE"
    assert s1.slot_key == s2.slot_key

    s_opp = normalize_research_slots("沪深300低估加仓定投")
    assert s_opp.direction_norm == "LOW|BUY_ADD"
    assert are_directions_opposite(s1.direction_norm, s_opp.direction_norm) is True
    assert s1.slot_key != s_opp.slot_key

    assert normalize_direction("美元兑人民币高位不减美股定投") == "HIGH|HOLD_REBAL"


def test_sqlite_wal_token_0600_and_never_touches_lab_db(tmp_path: Path) -> None:
    coord, _, _ = _make_coord(tmp_path)
    tok = coord.ensure_token()
    assert len(tok) >= 32
    assert (coord.token_path.stat().st_mode & 0o777) == 0o600
    assert coord.verify_token(tok) is True
    assert coord.verify_token("wrong-token") is False
    assert ensure_local_token(coord.token_path) == tok
    assert not (coord.lab_home / "lab.db").exists()

    conn = sqlite3.connect(str(coord.db_path))
    try:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"research_leases", "turn_injections", "coord_search_fts"} <= tables
    finally:
        conn.close()


def test_eight_source_claim_wait_queue_and_dr_lowcost_preflight_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord, repo, queue_path = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    dr_lowcost.register_pending_job(
        "breadth-20261224",
        topic="中美市场宽度极值，能否提供指数走势之外的信息",
        url="https://gemini.google.com/u/1/app/abc123",
        stage="pending_verification",
        queue_path=queue_path,
        now=t0,
    )
    dr_lowcost.register_pending_job(
        "done-job-1",
        topic="沪深300估值分位历史对比",
        url="https://gemini.google.com/u/1/app/done123",
        stage="received",
        queue_path=queue_path,
        now=t0,
    )

    # Fix verification: dr_lowcost.preflight_local_first must read dr-wait-queue.json
    monkeypatch.setattr(
        dr_lowcost.notebook_index, "search", lambda q: {"matches": [], "prior_work": [], "local_studies": []}
    )
    monkeypatch.setattr(dr_lowcost.gemini_receipt, "find", lambda q, folder=None: {"matches": [], "unreadable": 0})
    pre_hit = dr_lowcost.preflight_local_first("中美市场宽度极值增量验证", queue_path=queue_path)
    assert pre_hit["should_open_browser"] is False
    assert pre_hit["has_in_flight_job"] is True
    assert pre_hit["wait_queue_match_count"] == 1

    pre_done = dr_lowcost.preflight_local_first("沪深300估值分位历史对比", queue_path=queue_path)
    assert pre_done["should_open_browser"] is True
    assert pre_done["wait_queue_match_count"] == 0

    # Reserve placeholder before submit prevents duplicate concurrent queue reservation
    res_dup = dr_lowcost.reserve_pending_job("市场宽度极值测试", queue_path=queue_path, now=t0)
    assert res_dup["reserved"] is False
    assert res_dup["conflict"]["job_id"] == "breadth-20261224"

    brief_res = dr_lowcost.build_runner_brief(
        "submit",
        host="codex",
        topic="恒生科技季度再平衡测试",
        prompt="公开对比",
        queue_path=queue_path,
        reserve_slot=True,
    )
    assert brief_res["reservation"]["reserved"] is True
    assert brief_res["reservation"]["job"]["stage"] == "reserved"

    # Coordinator research_claim hits dr-wait-queue -> BLOCK_IN_FLIGHT
    blocked = coord.research_claim("中美市场宽度极值择时研究", conversation_id="conv-1", now=t0)
    assert blocked["decision"] == "BLOCK_IN_FLIGHT"
    assert blocked["allowed"] is False
    assert blocked["conflict"]["source"] == "dr_wait_queue"
    assert blocked["conflict"]["id"] == "breadth-20261224"

    # Verified edge -> WARN_SIMILAR + lease granted
    _seed_verified_edge(
        repo,
        {
            "id": "ve-semi-pb",
            "domain": "sector_rotation",
            "title": "半导体低估分批配置边界",
            "keywords": ["半导体", "512480", "低估", "分批"],
            "scope": "2018年至2023年",
            "evidence": "低估区间分批买入回撤更低",
            "boundary": "仅限低估区间",
        },
    )
    warn = coord.research_claim("512480芯片低估分批配置回测", conversation_id="conv-2", now=t0)
    assert warn["decision"] == "WARN_SIMILAR"
    assert warn["allowed"] is True
    assert warn["lease_id"] is not None
    assert len(warn["hint"]) <= 96


def test_atomic_concurrent_claim_no_duplicates_and_opposite_direction_allowed(tmp_path: Path) -> None:
    coord, _, _ = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    barrier = threading.Barrier(8)
    topics = [
        "沪深300高估暂停定投",
        "510300估值偏高停止月投",
        "CSI300 PE太贵暂停定投",
        "000300市盈率偏高停止定投",
        "沪深300高估停投",
        "510300高估暂停月投",
        "CSI300高估值暂停定投",
        "000300偏贵停止月投",
    ]

    def worker(idx: int) -> dict[str, Any]:
        barrier.wait(timeout=10)
        return coord.research_claim(
            topics[idx], conversation_id=f"conv-{idx}", client="codex", now=t0
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))

    allowed = [r for r in results if r["allowed"]]
    blocked = [r for r in results if r["decision"] == "BLOCK_IN_FLIGHT"]
    assert len(allowed) == 1
    assert len(blocked) == 7
    winner_id = allowed[0]["lease_id"]
    winner_conv = next(f"conv-{i}" for i, r in enumerate(results) if r["allowed"])

    # Opposite direction must NOT be blocked by the active lease
    opp = coord.research_claim("沪深300低估加仓定投", conversation_id="conv-opp", client="agy", now=t0)
    assert opp["allowed"] is True
    assert opp["lease_id"] != winner_id

    # Same conversation re-claiming renews idempotently
    renew = coord.research_claim("沪深300高估暂停定投", conversation_id=winner_conv, client="codex", now=t0 + timedelta(minutes=2))
    assert renew["allowed"] is True
    assert renew["renewed"] is True
    assert renew["lease_id"] == winner_id

    # dry_run does not create a lease
    dry = coord.research_claim("纳指低估加仓测试", conversation_id="conv-dry", dry_run=True, now=t0)
    assert dry["allowed"] is True
    assert dry["lease_id"] is None
    assert dry["dry_run"] is True

    # Takeover replaces conflicting lease
    taken = coord.research_claim(
        "510300高估暂停定投",
        conversation_id="conv-new",
        client="agy",
        override_reason="takeover",
        now=t0 + timedelta(minutes=3),
    )
    assert taken["allowed"] is True
    assert taken["lease_id"] != winner_id
    assert taken["override_applied"] is True

    # Expired lease auto-cleans
    after_exp = coord.research_claim(
        "510300高估暂停定投",
        conversation_id="conv-after",
        client="codex",
        now=t0 + timedelta(minutes=25),
    )
    assert after_exp["allowed"] is True
    assert after_exp["lease_id"] != taken["lease_id"]


def test_refuted_soft_block_override_and_close_writeback(tmp_path: Path) -> None:
    coord, repo, _ = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    _seed_anti_pattern(
        repo,
        {
            "id": "ap-hs300-high-pause",
            "domain": "dca_exec",
            "title": "沪深300估值偏高暂停定投",
            "keywords": ["沪深300", "510300", "暂停定投", "估值偏高"],
            "scope": "2010年至2023-12-29月投回测",
            "evidence": "高估暂停错失主升浪，跑输照常定投",
            "economic_reason": "高估可维持数年，停投导致长期踏空",
            "report": "docs/experiments/hs300-dca-pause-2026-12-20.md",
            "status": "permanently_eliminated",
        },
    )

    # Exact refuted hit -> BLOCK_REFUTED_EXACT with 3 lines
    ref_block = coord.research_claim("510300市盈率偏高停止月投", conversation_id="c1", now=t0)
    assert ref_block["decision"] == "BLOCK_REFUTED_EXACT"
    assert ref_block["allowed"] is False
    lines = ref_block["msg"].splitlines()
    assert len(lines) == 3
    assert "死因" in lines[0]
    assert "2023-12-29" in lines[1]
    assert "重测条件" in lines[2]

    # Opposite direction must NOT trigger BLOCK_REFUTED_EXACT
    opp = coord.research_claim("沪深300估值偏低加仓定投", conversation_id="c-opp", now=t0)
    assert opp["allowed"] is True
    assert opp["decision"] != "BLOCK_REFUTED_EXACT"

    # Non-empty override_reason unlocks
    unlocked = coord.research_claim(
        "510300市盈率偏高停止月投",
        conversation_id="c2",
        override_reason="改用股债利差加波动率双条件并扩展至1998年起样本",
        now=t0,
    )
    assert unlocked["allowed"] is True
    assert unlocked["override_applied"] is True
    assert unlocked["lease_id"] is not None

    # research_close with writeback persists atomically to KnowledgeBase
    closed = coord.research_close(
        unlocked["lease_id"],
        "refuted",
        "扩展至1998年后仍跑输照常定投4.2个百分点",
        retest_trigger="需引入跨市场估值切换机制",
        writeback="anti_pattern",
        now=t0 + timedelta(minutes=5),
    )
    assert closed["closed"] is True
    assert closed["writeback"]["written"] is True
    assert closed["writeback"]["bucket"] == "anti_patterns"

    kb_doc = KnowledgeBase(repo_root=repo).load()
    assert any(item["id"] == closed["writeback"]["entry_id"] for item in kb_doc["anti_patterns"])


def test_flock_atomic_writes_under_concurrency(tmp_path: Path) -> None:
    # 1) KnowledgeBase.record_entry concurrent writes -> zero lost entries
    kb = KnowledgeBase(path=tmp_path / "kb.json")
    b1 = threading.Barrier(8)

    def write_kb(i: int) -> None:
        b1.wait(timeout=10)
        kb.record_entry(
            "anti_patterns",
            {"id": f"ap-{i}", "title": f"反例{i}", "evidence": f"实证{i}", "keywords": [f"词{i}"]},
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write_kb, range(8)))
    saved_kb = kb.load()
    assert len(saved_kb["anti_patterns"]) == 8
    assert not list(tmp_path.glob("*.tmp"))

    # 2) HoldoutVault.check_or_consume concurrent first open -> exactly 1 virgin consume
    vault = HoldoutVault(tmp_path / "vault_home")
    b2 = threading.Barrier(8)

    def consume_vault(i: int) -> dict[str, object]:
        b2.wait(timeout=10)
        return vault.check_or_consume("macro_cycle", rule_fingerprint=f"fp-{i}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        vault_res = list(pool.map(consume_vault, range(8)))
    assert sum(1 for r in vault_res if r["status"] == "virgin_holdout_consumed") == 1
    assert sum(1 for r in vault_res if r["blocked"] is True) == 7

    # 3) dr_lowcost.register_pending_job concurrent writes -> zero lost jobs, 0600 perms
    qpath = tmp_path / "queue.json"
    b3 = threading.Barrier(8)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)

    def write_q(i: int) -> None:
        b3.wait(timeout=10)
        dr_lowcost.register_pending_job(
            f"job-{i}",
            topic=f"独立公开专题{i}",
            url=f"https://gemini.google.com/u/1/app/{i:08x}",
            queue_path=qpath,
            now=t0,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write_q, range(8)))
    qdata = json.loads(qpath.read_text(encoding="utf-8"))
    assert len(qdata["jobs"]) == 8
    assert (qpath.stat().st_mode & 0o777) == 0o600
    assert not list(tmp_path.glob("*.tmp"))


def test_turn_guard_silent_dedup_and_timestamp_free(tmp_path: Path) -> None:
    coord, repo, queue_path = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)

    # Non-research workspace -> silent
    r_ws = coord.evaluate_turn_guard(
        prompt="验证沪深300高估暂停定投策略",
        conversation_id="c1",
        workspace="/Users/yongbiaoli/other-project",
        now=t0,
    )
    assert r_ws == {"inject": "", "silent": True}

    # Ordinary price / UI / chitchat prompts -> silent
    for p in ("510300今天多少钱", "把按钮样式改淡一点", "继续", "git status 看看"):
        r_plain = coord.evaluate_turn_guard(prompt=p, conversation_id="c1", workspace=str(repo), now=t0)
        assert r_plain == {"inject": "", "silent": True}

    # Research prompt with no conflicts/anti-patterns -> silent
    r_clean = coord.evaluate_turn_guard(
        prompt="验证一个全新量子天气因子策略", conversation_id="c1", workspace=str(repo), now=t0
    )
    assert r_clean == {"inject": "", "silent": True}

    # Seed active lease + wait queue + anti-pattern -> inject once, timestamp-free, deduped on 2nd turn
    coord.research_claim("纳指100高估暂停定投", conversation_id="other-conv", client="codex", now=t0)
    dr_lowcost.register_pending_job(
        "dr-ndx-1",
        topic="纳指100估值偏高停投外部核查",
        url="https://gemini.google.com/u/1/app/ndx001",
        stage="started",
        queue_path=queue_path,
        now=t0,
    )
    _seed_anti_pattern(
        repo,
        {
            "id": "ap-ndx-pause",
            "domain": "dca_exec",
            "title": "纳指100高估暂停定投导致长期踏空",
            "keywords": ["纳指100", "QQQ", "暂停定投", "高估"],
            "evidence": "2010至2023跑输照常定投",
        },
    )

    first = coord.evaluate_turn_guard(
        prompt="我想验证纳指100高估暂停定投的效果",
        conversation_id="conv-agy",
        workspace=str(repo),
        client="agy",
        now=t0,
    )
    assert first["silent"] is False
    assert first["inject"].startswith("[投研防重提醒]")
    assert len(first["inject"]) <= 360
    assert first["hit_count"] <= 3
    # Strictly no volatile second/date timestamps
    assert "2026-" not in first["inject"]
    assert ":00" not in first["inject"]

    # Second identical turn for same conversation -> deduped to silent!
    second = coord.evaluate_turn_guard(
        prompt="我想验证纳指100高估暂停定投的效果",
        conversation_id="conv-agy",
        workspace=str(repo),
        client="agy",
        now=t0 + timedelta(minutes=3),
    )
    assert second["silent"] is True
    assert second["inject"] == ""
    assert second["deduped"] is True

    # Different conversation still receives it once
    third = coord.evaluate_turn_guard(
        prompt="我想验证纳指100高估暂停定投的效果",
        conversation_id="conv-codex-2",
        workspace=str(repo),
        client="codex",
        now=t0 + timedelta(minutes=3),
    )
    assert third["silent"] is False
    assert third["inject"] == first["inject"]


def test_tool_guard_four_categories_and_no_false_positives(tmp_path: Path) -> None:
    coord, _, _ = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)

    # Always allowed: read tools, pytest, check_repo_hygiene, UI edits, read-only DR preflight
    for kwargs in (
        {"tool_name": "read_file", "path": "docs/research/strategy-lab-knowledge.v1.json"},
        {"tool_name": "run_command", "command": "python3 -m pytest tests/unit/test_dr_lowcost.py"},
        {"tool_name": "run_command", "command": "python3 scripts/check_repo_hygiene.py"},
        {"tool_name": "run_command", "command": "python3 ~/.codex/skills/gemini-deep-research/scripts/lowcost_runner.py preflight 市场宽度"},
        {"tool_name": "run_command", "command": "cat docs/experiments/registry.json"},
        {"tool_name": "edit_file", "path": "web/src/pages/HomePage.tsx"},
        {"tool_name": "browser_subagent", "url": "http://127.0.0.1:5173/factors", "tool_input": {"task": "检查页面样式"}},
        {"tool_name": "browser_subagent", "url": "https://gemini.google.com/u/1/app/abc", "tool_input": {"task": "batch_status 只读核查状态"}},
    ):
        assert coord.evaluate_tool_guard(conversation_id="c-nolease", now=t0, **kwargs)["decision"] == "allow"

    # Without active lease: all 4 high-cost categories must be blocked
    c1 = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="c-nolease",
        command="python3 ~/.codex/skills/gemini-deep-research/scripts/lowcost_runner.py brief --task submit --topic 信用周期",
        now=t0,
    )
    assert c1["decision"] == "block" and c1["category"] == "deep_research_submit"

    c2_cmd = coord.evaluate_tool_guard(
        tool_name="exec_command",
        conversation_id="c-nolease",
        command="python3 scripts/run_bform_global.py",
        now=t0,
    )
    assert c2_cmd["decision"] == "block" and c2_cmd["category"] == "experiment_or_backtest"

    c2_doc = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="c-nolease",
        path="docs/experiments/new-test-2026-12-24.md",
        now=t0,
    )
    assert c2_doc["decision"] == "block" and c2_doc["category"] == "experiment_or_backtest"

    c4 = coord.evaluate_tool_guard(
        tool_name="browser_subagent",
        conversation_id="c-nolease",
        url="https://gemini.google.com/u/2/app",
        tool_input={"task": "新建 Deep Research 深度研究专题并点击开始研究"},
        now=t0,
    )
    assert c4["decision"] == "block" and c4["category"] == "browser_deep_research"

    # Claim active lease -> Categories 1, 2, 4 become ALLOWED!
    claim = coord.research_claim("标普500信用周期长周期研究", conversation_id="c-active", now=t0)
    assert claim["allowed"] is True
    assert coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="c-active",
        command="python3 ~/.codex/skills/gemini-deep-research/scripts/lowcost_runner.py brief --task submit --topic 信用周期",
        now=t0,
    )["decision"] == "allow"
    assert coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="c-active",
        path="docs/experiments/credit-cycle-2026-12-24.md",
        now=t0,
    )["decision"] == "allow"
    assert coord.evaluate_tool_guard(
        tool_name="browser_subagent",
        conversation_id="c-active",
        url="https://gemini.google.com/u/2/app",
        tool_input={"task": "新建 Deep Research 深度研究"},
        now=t0,
    )["decision"] == "allow"

    # Category 3: raw writes to the 4 core shared files are ALWAYS blocked even with an active lease!
    for core_path in (
        "docs/research/strategy-lab-knowledge.v1.json",
        "docs/experiments/registry.json",
        "/Users/yongbiaoli/.lei_signal_lab/strategy_lab_ledger/holdout_seals.json",
        "/Users/yongbiaoli/.local/state/lei-review/dr-wait-queue.json",
    ):
        blk = coord.evaluate_tool_guard(
            tool_name="edit_file", conversation_id="c-active", path=core_path, now=t0
        )
        assert blk["decision"] == "block" and blk["category"] == "shared_archive_raw_write"

    patch_blk = coord.evaluate_tool_guard(
        tool_name="apply_patch",
        conversation_id="c-active",
        tool_input={"patch": "*** Begin Patch\n*** Update File: docs/experiments/registry.json\n*** End Patch"},
        now=t0,
    )
    assert patch_blk["decision"] == "block" and patch_blk["category"] == "shared_archive_raw_write"

    shell_blk = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="c-active",
        command="echo '{}' > ~/.local/state/lei-review/dr-wait-queue.json",
        now=t0,
    )
    assert shell_blk["decision"] == "block" and shell_blk["category"] == "shared_archive_raw_write"


def test_heartbeat_and_session_events_decoupled_from_wait_queue(tmp_path: Path) -> None:
    coord, _, queue_path = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    dr_lowcost.register_pending_job(
        "ext-dr-keep",
        topic="外部深研单不可被会话结束释放",
        url="https://gemini.google.com/u/1/app/keep999",
        stage="started",
        queue_path=queue_path,
        now=t0,
    )

    assert coord.session_event("session_start", conversation_id="conv-s", client="codex", now=t0) == {}
    claim = coord.research_claim("红利低波估值研究", conversation_id="conv-s", client="codex", now=t0)
    assert claim["allowed"] is True

    # Heartbeat extends TTL +15 min from t0+10m -> t0+25m
    hb = coord.heartbeat("conv-s", now=t0 + timedelta(minutes=10))
    assert hb["renewed"] == 1
    active1 = coord.list_active(now=t0 + timedelta(minutes=10))
    assert active1["active_leases"][0]["expires_at"] == "2026-12-24T10:25:00+00:00"

    # stop caps remaining TTL to <= 5 min (t0+15m)
    stop_res = coord.session_event("stop", conversation_id="conv-s", client="codex", now=t0 + timedelta(minutes=10))
    assert stop_res["capped"] == 1
    assert stop_res["max_ttl_minutes"] == 5
    active2 = coord.list_active(now=t0 + timedelta(minutes=10))
    assert active2["active_leases"][0]["expires_at"] == "2026-12-24T10:15:00+00:00"

    # session_end caps remaining TTL to <= 2 min (t0+12m) and NEVER touches dr-wait-queue
    end_res = coord.session_event("session_end", conversation_id="conv-s", client="codex", now=t0 + timedelta(minutes=10))
    assert end_res["capped"] == 1
    assert end_res["max_ttl_minutes"] == 2
    active3 = coord.list_active(now=t0 + timedelta(minutes=10))
    assert active3["active_leases"][0]["expires_at"] == "2026-12-24T10:12:00+00:00"
    assert len(active3["wait_queue"]) == 1
    assert active3["wait_queue"][0]["job_id"] == "ext-dr-keep"

    # After 3 minutes (t0+13m), session lease expires, external wait queue stays intact!
    active4 = coord.list_active(now=t0 + timedelta(minutes=13))
    assert active4["counts"]["active_leases"] == 0
    assert active4["counts"]["wait_queue"] == 1


def _with_client_ip(asgi_app: Any, client_ip: str) -> Any:
    async def _wrapped(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            scope = {**scope, "client": (client_ip, 50000)}
        await asgi_app(scope, receive, send)

    return _wrapped


def test_fastapi_loopback_three_locks_rest_and_stateless_mcp(tmp_path: Path) -> None:
    coord, repo, _ = _make_coord(tmp_path)
    token = coord.ensure_token()
    app = create_app()
    app.state.research_coordinator = coord
    auth_hdr = {"Authorization": f"Bearer {token}"}

    # 1) Non-loopback client IP rejected (403)
    with TestClient(_with_client_ip(app, "192.168.1.42"), base_url="http://127.0.0.1:8000") as lan_cli:
        assert lan_cli.get("/api/research-coord/active", headers=auth_hdr).status_code == 403
        assert lan_cli.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=auth_hdr).status_code == 403

    # Default TestClient ("testclient") is also rejected because only 127.0.0.1 / ::1 are permitted
    with TestClient(app, base_url="http://127.0.0.1:8000") as default_cli:
        assert default_cli.get("/api/research-coord/active", headers=auth_hdr).status_code == 403

    # 2) Non-loopback Host header rejected (403) + 3) Bad/missing token rejected (401)
    with TestClient(_with_client_ip(app, "127.0.0.1"), base_url="http://127.0.0.1:8000") as cli:
        assert cli.get("/api/research-coord/active", headers={**auth_hdr, "Host": "evil.example:8000"}).status_code == 403
        assert cli.get("/api/research-coord/active", headers={**auth_hdr, "Host": "192.168.1.10:8000"}).status_code == 403
        # 3) Missing or bad Bearer token rejected (401)
        assert cli.get("/api/research-coord/active").status_code == 401
        assert cli.get("/api/research-coord/active", headers={"Authorization": "Bearer wrong"}).status_code == 401

        # Valid loopback + localhost Host + Bearer token passes
        ok = cli.get("/api/research-coord/active", headers={**auth_hdr, "Host": "localhost:8000"})
        assert ok.status_code == 200
        assert ok.json()["counts"] == {"active_leases": 0, "wait_queue": 0}

        # Stateless /mcp full handshake including resources/list & resources/templates/list
        init = cli.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            headers=auth_hdr,
        )
        assert init.status_code == 200
        assert init.json()["result"]["serverInfo"]["name"] == "lei-research-coord"

        notif = cli.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=auth_hdr)
        assert notif.status_code == 202
        assert notif.text == ""

        assert cli.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "ping"}, headers=auth_hdr).json()["result"] == {}
        assert cli.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "resources/list"}, headers=auth_hdr).json()["result"] == {"resources": []}
        assert cli.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "resources/templates/list"}, headers=auth_hdr).json()["result"] == {"resourceTemplates": []}

        tlist = cli.post("/mcp", json={"jsonrpc": "2.0", "id": 5, "method": "tools/list"}, headers=auth_hdr).json()
        tools = tlist["result"]["tools"]
        assert [t["name"] for t in tools] == ["research_claim", "research_close"]
        schema_compact = json.dumps(list(MCP_TOOLS), ensure_ascii=False, separators=(",", ":"))
        assert len(schema_compact) <= 1300

        call_claim = cli.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "research_claim",
                    "arguments": {"topic": "科创50均线趋势验证", "conversation_id": "mcp-conv-1", "client": "codex"},
                },
            },
            headers=auth_hdr,
        )
        assert call_claim.status_code == 200
        claim_body = call_claim.json()["result"]["structuredContent"]
        assert claim_body["decision"] == "ALLOW"
        lease_id = claim_body["lease_id"]
        assert lease_id

        assert cli.get("/mcp", headers=auth_hdr).status_code == 405
        assert cli.delete("/mcp", headers=auth_hdr).status_code == 204

    # Simulate backend restart (fresh app instance, zero in-memory session) -> tools/call still works directly!
    app2 = create_app()
    app2.state.research_coordinator = coord
    with TestClient(_with_client_ip(app2, "::1"), base_url="http://127.0.0.1:8000") as cli2:
        call_close = cli2.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "research_close",
                    "arguments": {
                        "lease_id": lease_id,
                        "outcome": "completed",
                        "summary": "验证完成，保留为观察指标",
                        "writeback": "none",
                    },
                },
            },
            headers=auth_hdr,
        )
        assert call_close.status_code == 200
        assert call_close.json()["result"]["structuredContent"]["closed"] is True

        # REST endpoints smoke
        assert cli2.post(
            "/api/research-coord/session-event",
            json={"event": "session_start", "conversation_id": "rest-1", "workspace": str(repo)},
            headers=auth_hdr,
        ).json() == {}
        assert cli2.post(
            "/api/research-coord/turn-guard",
            json={"conversation_id": "rest-1", "workspace": str(repo), "prompt": "510300今天多少钱"},
            headers=auth_hdr,
        ).json() == {"inject": "", "silent": True}
        assert cli2.post(
            "/api/research-coord/tool-guard",
            json={"conversation_id": "rest-1", "tool_name": "read_file", "path": "README.md"},
            headers=auth_hdr,
        ).json() == {"decision": "allow"}
        assert cli2.post(
            "/api/research-coord/heartbeat",
            json={"conversation_id": "rest-1"},
            headers=auth_hdr,
        ).json()["ok"] is True


def test_stdio_bridge_and_dual_client_hook_scripts_bypass_proxy_and_fail_open(tmp_path: Path) -> None:
    coord, repo, _ = _make_coord(tmp_path)
    token = coord.ensure_token()
    app = create_app()
    app.state.research_coordinator = coord
    client = TestClient(_with_client_ip(app, "127.0.0.1"), base_url="http://127.0.0.1:8000")

    class _ProxyToAppHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            hdrs = {
                "Host": "127.0.0.1:8000",
                "Content-Type": self.headers.get("Content-Type", "application/json"),
                "Authorization": self.headers.get("Authorization", ""),
                "Accept": self.headers.get("Accept", "application/json"),
            }
            resp = client.post(self.path, content=body, headers=hdrs)
            self.send_response(resp.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if resp.content:
                self.wfile.write(resp.content)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ProxyToAppHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    # Deliberately set a dead HTTP_PROXY without NO_PROXY to prove ProxyHandler({}) bypasses it!
    env = {
        **os.environ,
        "HTTP_PROXY": "http://127.0.0.1:1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "",
        "LEI_RESEARCH_COORD_URL": f"http://127.0.0.1:{port}/mcp",
        "LEI_RESEARCH_COORD_BASE": f"http://127.0.0.1:{port}",
        "LEI_RESEARCH_COORD_TOKEN": str(coord.token_path),
    }

    try:
        # 1) Test scripts/lei_coord_mcp_bridge.py full stdio session
        bridge_in = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "resources/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "resources/templates/list"}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {
                            "name": "research_claim",
                            "arguments": {"topic": "标普500波动预测研究", "conversation_id": "br-1", "client": "codex"},
                        },
                    }
                ),
            ]
        ) + "\n"
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts/lei_coord_mcp_bridge.py")],
            input=bridge_in,
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        out_lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        # notifications/initialized returns 202 -> zero stdout line, so exactly 5 JSON-RPC replies!
        assert [m["id"] for m in out_lines] == [1, 2, 3, 4, 5]
        assert [t["name"] for t in out_lines[1]["result"]["tools"]] == ["research_claim", "research_close"]
        assert out_lines[2]["result"] == {"resources": []}
        assert out_lines[3]["result"] == {"resourceTemplates": []}
        assert out_lines[4]["result"]["structuredContent"]["decision"] == "ALLOW"

        # 2) Test scripts/lei_coord_hook.py for Codex and Antigravity schemas
        hook_script = str(REPO_ROOT / "scripts/lei_coord_hook.py")

        # Codex UserPromptSubmit hits active lease from br-1
        codex_turn = subprocess.run(
            [sys.executable, hook_script, "--client", "codex", "--event", "UserPromptSubmit"],
            input=json.dumps({"session_id": "codex-s2", "cwd": str(repo), "prompt": "我想验证标普500波动预测策略"}),
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        ct_json = json.loads(codex_turn.stdout)
        assert ct_json["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
        assert "[投研防重提醒]" in ct_json["hookSpecificOutput"]["additionalContext"]

        # Antigravity PreInvocation invocationNum=1 -> short-circuit silent {}
        agy_inv1 = subprocess.run(
            [sys.executable, hook_script, "--client", "agy", "--event", "PreInvocation"],
            input=json.dumps(
                {
                    "conversationId": "agy-s2",
                    "workspacePaths": [str(repo)],
                    "invocationNum": 1,
                    "lastUserInput": "我想验证标普500波动预测策略",
                }
            ),
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        assert json.loads(agy_inv1.stdout) == {}

        # Antigravity PreInvocation invocationNum=0 -> exact double-layer injectSteps.systemMessage
        agy_inv0 = subprocess.run(
            [sys.executable, hook_script, "--client", "agy", "--event", "PreInvocation"],
            input=json.dumps(
                {
                    "conversationId": "agy-s2",
                    "workspacePaths": [str(repo)],
                    "invocationNum": 0,
                    "lastUserInput": "我想验证标普500波动预测策略",
                }
            ),
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        a0_json = json.loads(agy_inv0.stdout)
        assert "[投研防重提醒]" in a0_json["injectSteps"][0]["systemMessage"]["systemMessage"]

        # Codex PreToolUse deny schema
        codex_deny = subprocess.run(
            [sys.executable, hook_script, "--client", "codex", "--event", "PreToolUse"],
            input=json.dumps(
                {
                    "session_id": "codex-s2",
                    "cwd": str(repo),
                    "tool_name": "exec_command",
                    "tool_input": {"command": "python3 scripts/run_bform_global.py"},
                }
            ),
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        cd_json = json.loads(codex_deny.stdout)
        assert cd_json["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
        assert cd_json["hookSpecificOutput"]["permissionDecision"] == "deny"

        # Antigravity PreToolUse deny schema
        agy_deny = subprocess.run(
            [sys.executable, hook_script, "--client", "agy", "--event", "PreToolUse"],
            input=json.dumps(
                {
                    "conversationId": "agy-s2",
                    "cwd": str(repo),
                    "toolCall": {"name": "write_file", "args": {"Path": "docs/experiments/test-2026-12-24.md"}},
                }
            ),
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
            check=True,
        )
        ad_json = json.loads(agy_deny.stdout)
        assert ad_json["decision"] == "deny" and ad_json["reason"]

        # PostToolUse / Stop / SessionEnd return {}
        for cli_name, ev in (("codex", "PostToolUse"), ("codex", "Stop"), ("codex", "SessionEnd"), ("agy", "Stop")):
            res = subprocess.run(
                [sys.executable, hook_script, "--client", cli_name, "--event", ev],
                input=json.dumps({"session_id": "br-1", "conversationId": "br-1", "cwd": str(repo)}),
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=True,
            )
            assert json.loads(res.stdout) == {}

        # Fail-open when backend is unreachable
        dead_env = {**env, "LEI_RESEARCH_COORD_BASE": "http://127.0.0.1:1"}
        fail_open = subprocess.run(
            [sys.executable, hook_script, "--client", "codex", "--event", "PreToolUse"],
            input=json.dumps({"session_id": "x", "tool_name": "exec_command", "tool_input": {"command": "python3 scripts/run_bform_global.py"}}),
            text=True,
            capture_output=True,
            env=dead_env,
            timeout=10,
            check=True,
        )
        assert json.loads(fail_open.stdout) == {}
    finally:
        server.shutdown()
        server.server_close()
        client.close()
        _ = token


def test_audit_p0_same_universe_disjoint_signal_and_real_kb_no_false_blocks(tmp_path: Path) -> None:
    """Audit #17 P0-1 & P0-2: same-universe disjoint signals & real KB/wait-queue must not false-block."""
    coord, _, queue_path = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)

    # Same universe, disjoint signals must NOT block each other
    c1 = coord.research_claim("沪深300波动率预测", conversation_id="u1", now=t0)
    assert c1["allowed"] is True
    c2 = coord.research_claim("沪深300企业分红研究", conversation_id="u2", now=t0)
    assert c2["allowed"] is True

    c3 = coord.research_claim("纳指100跨境溢价研究", conversation_id="u3", now=t0)
    assert c3["allowed"] is True
    c4 = coord.research_claim("纳指100盈利修订研究", conversation_id="u4", now=t0)
    assert c4["allowed"] is True

    # Real dr-wait-queue generic VALUATION modifier must not block DCA topics
    dr_lowcost.register_pending_job(
        "earnings-revisions-20261223-revisions",
        topic="中美指数盈利预期修订，能否区分低估和盈利恶化",
        url="https://gemini.google.com/u/1/app/8394a0a36ec93dd4",
        stage="pending_verification",
        queue_path=queue_path,
        now=t0,
    )
    q_ok1 = coord.research_claim("中证1000低估定投加码新策略", conversation_id="u5", now=t0)
    assert q_ok1["allowed"] is True
    q_ok2 = coord.research_claim("纳指低估加倍定投回测", conversation_id="u6", now=t0)
    assert q_ok2["allowed"] is True
    # Genuine earnings-revision query MUST still be blocked by the wait-queue job (after closing c4)
    coord.research_close(c4["lease_id"], "completed", "done", now=t0)
    q_blk = coord.research_claim("中美指数盈利预期修订验证", conversation_id="u7", now=t0)
    assert q_blk["decision"] == "BLOCK_IN_FLIGHT"
    assert q_blk["conflict"]["source"] == "dr_wait_queue"

    # Against real repository 6-source KB (isolated /tmp SQLite & queue), disjoint-signal topics must NOT be refuted-blocked
    real_coord = ResearchCoordinator(
        db_path=tmp_path / "real_coord.sqlite3",
        token_path=tmp_path / "real_coord.token",
        repo_root=REPO_ROOT,
        lab_home=tmp_path / "real_lab_home",
        queue_path=queue_path,
    )
    for clean_topic in (
        "科创50均线策略验证",
        "创业板均线趋势新因子",
        "红利低波股息率长周期回测",
        "中证1000低估定投加码新策略",
        "纳指低估加倍定投回测",
        "美元兑人民币高位不减美股定投",
    ):
        res = real_coord.research_claim(clean_topic, dry_run=True, now=t0)
        assert res["allowed"] is True, f"False block on {clean_topic}: {res}"

    # Real anti-pattern still accurately triggers BLOCK_REFUTED_EXACT
    real_ap = real_coord.research_claim("美股恐慌后按企业分红与信用利差回落分批加买", dry_run=True, now=t0)
    assert real_ap["decision"] == "BLOCK_REFUTED_EXACT"


def test_audit_p0_everyday_lookup_ui_silent_and_cross_project_tool_guard(tmp_path: Path) -> None:
    """Audit #17 P0-3: price/premium/fee/UI prompts stay silent; non-LEI workspaces allowed."""
    coord, repo, queue_path = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    dr_lowcost.register_pending_job(
        "breadth-erp-dr-20261223-spread",
        topic="中美股债利差高位，哪些盈利数字在当时真正可见",
        url="https://gemini.google.com/u/1/app/9e2f640dd6065feb",
        stage="pending_verification",
        queue_path=queue_path,
        now=t0,
    )
    _seed_anti_pattern(
        repo,
        {
            "id": "ap-ndx-premium",
            "domain": "fund_selection",
            "title": "纳指100高溢价套利亏损",
            "keywords": ["纳指", "高溢价", "溢价"],
            "evidence": "高溢价回落亏损",
        },
    )

    for prompt in (
        "今天纳指溢价多少",
        "查一下 510300 费率",
        "把股债利差页面上的按钮样式改小一点",
        "什么是股债利差",
    ):
        res = coord.evaluate_turn_guard(prompt=prompt, conversation_id="day-1", workspace=str(repo), now=t0)
        assert res == {"inject": "", "silent": True}, f"Unexpected injection for {prompt!r}: {res}"

    # Cross-project tool-guard must NOT block unrelated repo scripts or docs
    other_ws = "/Users/yongbiaoli/other-project"
    assert coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="other-1",
        workspace=other_ws,
        command="python3 scripts/run_server.py",
        now=t0,
    )["decision"] == "allow"
    assert coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="other-1",
        workspace=other_ws,
        path="/Users/yongbiaoli/other-project/docs/experiments/benchmark.md",
        now=t0,
    )["decision"] == "allow"

    # Cross-project raw write explicitly targeting LEI core archive MUST still block
    assert coord.evaluate_tool_guard(
        tool_name="edit_file",
        conversation_id="other-1",
        workspace=other_ws,
        path="/Users/yongbiaoli/Desktop/lei-signal-lab/docs/experiments/registry.json",
        now=t0,
    )["decision"] == "block"
    assert coord.evaluate_tool_guard(
        tool_name="edit_file",
        conversation_id="other-1",
        workspace=other_ws,
        path="/Users/yongbiaoli/.local/state/lei-review/dr-wait-queue.json",
        now=t0,
    )["decision"] == "block"


def test_audit_p1_synonym_recall_and_hold_vs_pause_opposite(tmp_path: Path) -> None:
    """Audit #17 P1-4: synonym pairs collide cleanly; HOLD_REBAL vs PAUSE_REDUCE is opposite."""
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    synonym_pairs = [
        ("沪深300破半年线", "510300跌破120日均线"),
        ("纳指估值过高暂停定投", "QQQ PE 90%分位降仓回测"),
        ("红利低波+两融余额", "512890+融资盘去化"),
        ("半导体景气拐点", "512480周期底部"),
    ]
    for idx, (t_a, t_b) in enumerate(synonym_pairs):
        sub = tmp_path / f"pair_{idx}"
        sub.mkdir()
        coord, _, _ = _make_coord(sub)
        r1 = coord.research_claim(t_a, conversation_id="c-a", client="codex", now=t0)
        assert r1["allowed"] is True
        r2 = coord.research_claim(t_b, conversation_id="c-b", client="agy", now=t0)
        assert r2["decision"] == "BLOCK_IN_FLIGHT", f"Missed synonym pair {t_a!r} vs {t_b!r}: {r2}"

    # HOLD_REBAL vs PAUSE_REDUCE must be opposite and NOT block
    assert are_directions_opposite("HIGH|PAUSE_REDUCE", "HIGH|HOLD_REBAL") is True
    sub_dir = tmp_path / "pair_dir"
    sub_dir.mkdir()
    coord_dir, _, _ = _make_coord(sub_dir)
    r_red = coord_dir.research_claim("美元兑人民币高位减半美股定投", conversation_id="d1", now=t0)
    assert r_red["allowed"] is True
    r_hold = coord_dir.research_claim("美元兑人民币高位不减美股定投", conversation_id="d2", now=t0)
    assert r_hold["allowed"] is True


def test_audit_p1_tool_guard_three_bypass_fixes_and_p2_close_and_host(tmp_path: Path) -> None:
    """Audit #17 P1-5, P2-7, P2-9: apply_patch raw string, list command, chained shell, close validation, host."""
    coord, repo, _ = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)

    # 1) apply_patch raw string stored in tool_input (via hook or direct)
    raw_patch_reg = "*** Begin Patch\n*** Update File: docs/experiments/registry.json\n*** End Patch"
    assert coord.evaluate_tool_guard(
        tool_name="apply_patch",
        conversation_id="b1",
        workspace=str(repo),
        tool_input={"command": raw_patch_reg},
        now=t0,
    )["decision"] == "block"
    raw_patch_md = "*** Begin Patch\n*** Add File: docs/experiments/bypass-2026-12-24.md\n*** End Patch"
    assert coord.evaluate_tool_guard(
        tool_name="apply_patch",
        conversation_id="b1",
        workspace=str(repo),
        tool_input={"patch": raw_patch_md},
        now=t0,
    )["decision"] == "block"

    # 2) Shell command as list[str]
    assert coord.evaluate_tool_guard(
        tool_name="shell",
        conversation_id="b1",
        workspace=str(repo),
        tool_input={"command": ["python3", "scripts/run_bform_global.py"]},
        now=t0,
    )["decision"] == "block"

    # 3) Chained shell commands after safe prefix
    chained_reg = coord.evaluate_tool_guard(
        tool_name="exec_command",
        conversation_id="b1",
        workspace=str(repo),
        command="git status && echo '{}' > docs/experiments/registry.json",
        now=t0,
    )
    assert chained_reg["decision"] == "block" and chained_reg["category"] == "shared_archive_raw_write"

    chained_exp = coord.evaluate_tool_guard(
        tool_name="exec_command",
        conversation_id="b1",
        workspace=str(repo),
        command="ls; python3 scripts/run_bform_global.py",
        now=t0,
    )
    assert chained_exp["decision"] == "block" and chained_exp["category"] == "experiment_or_backtest"

    # Audit #20 residual: cat/head/curl redirection into core archives must block; read-only cat / 2>/dev/null stays allowed
    for redir_cmd in (
        "cat /tmp/fake.json > docs/experiments/registry.json",
        "cat <<EOF > docs/research/strategy-lab-knowledge.v1.json",
        "head -n 5 /tmp/x 1> holdout_seals.json",
        "curl -s http://127.0.0.1:8000/x > ~/.local/state/lei-review/dr-wait-queue.json",
    ):
        r_blk = coord.evaluate_tool_guard(
            tool_name="exec_command", conversation_id="b1", workspace=str(repo), command=redir_cmd, now=t0
        )
        assert r_blk["decision"] == "block" and r_blk["category"] == "shared_archive_raw_write", redir_cmd
    for ro_cmd in (
        "cat docs/experiments/registry.json",
        "cat docs/experiments/registry.json 2>/dev/null",
        "cat docs/research/strategy-lab-knowledge.v1.json >/dev/null",
    ):
        r_ok = coord.evaluate_tool_guard(
            tool_name="exec_command", conversation_id="b1", workspace=str(repo), command=ro_cmd, now=t0
        )
        assert r_ok["decision"] == "allow", ro_cmd

    # P2-7: research_close validates writeback BEFORE closing the lease
    claim = coord.research_claim("创业板估值分位策略", conversation_id="close-1", now=t0)
    assert claim["allowed"] is True
    with pytest.raises(ValueError, match="不支持的回写目标"):
        coord.research_close(claim["lease_id"], "refuted", "测试失败", writeback="invalid_bucket", now=t0)
    active = coord.list_active(now=t0)
    assert any(item["lease_id"] == claim["lease_id"] for item in active["active_leases"])

    # P2-9: trailing colon empty port rejected; valid IPv6 [::1]:8000 accepted
    token = coord.ensure_token()
    app = create_app()
    app.state.research_coordinator = coord
    auth_hdr = {"Authorization": f"Bearer {token}"}
    with TestClient(_with_client_ip(app, "::1"), base_url="http://127.0.0.1:8000") as cli:
        for bad_host in ("127.0.0.1:", "[::1]:", "localhost:"):
            assert cli.get("/api/research-coord/active", headers={**auth_hdr, "Host": bad_host}).status_code == 403
        assert cli.get("/api/research-coord/active", headers={**auth_hdr, "Host": "[::1]:8000"}).status_code == 200


def test_audit_p1_hook_econnrefused_retry_and_bridge_truncated_http(tmp_path: Path) -> None:
    """Audit #17 P1-6: Hook retries ECONNREFUSED once & AGY fail-open returns {}; Bridge survives truncated HTTP."""
    import socket
    import time

    coord, repo, _ = _make_coord(tmp_path)
    coord.ensure_token()
    hook_script = str(REPO_ROOT / "scripts/lei_coord_hook.py")
    bridge_script = str(REPO_ROOT / "scripts/lei_coord_mcp_bridge.py")

    # 1) Hook ECONNREFUSED retry succeeds when server comes up 100ms after hook starts
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    free_port = sock.getsockname()[1]
    sock.close()

    started_server: list[ThreadingHTTPServer] = []

    class _BlockHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps({"decision": "block", "reason": "重启后重试生效"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def _delayed_start() -> None:
        time.sleep(0.08)
        srv = ThreadingHTTPServer(("127.0.0.1", free_port), _BlockHandler)
        started_server.append(srv)
        srv.serve_forever()

    t_srv = threading.Thread(target=_delayed_start, daemon=True)
    t_srv.start()

    env_retry = {
        **os.environ,
        "HTTP_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "",
        "LEI_RESEARCH_COORD_BASE": f"http://127.0.0.1:{free_port}",
        "LEI_RESEARCH_COORD_TOKEN": str(coord.token_path),
    }
    try:
        raw_patch = "*** Begin Patch\n*** Update File: docs/experiments/registry.json\n*** End Patch"
        res_retry = subprocess.run(
            [sys.executable, hook_script, "--client", "codex", "--event", "PreToolUse"],
            input=json.dumps({"session_id": "r1", "cwd": str(repo), "tool_name": "apply_patch", "tool_input": raw_patch}),
            text=True,
            capture_output=True,
            env=env_retry,
            timeout=5,
            check=True,
        )
        out_retry = json.loads(res_retry.stdout)
        assert out_retry["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert "重启后重试生效" in out_retry["hookSpecificOutput"]["permissionDecisionReason"]
    finally:
        t_srv.join(timeout=1.0)
        for srv in started_server:
            srv.shutdown()
            srv.server_close()

    # 2) AGY PreToolUse on dead port fails open cleanly with {} in < 1.5s
    dead_env = {**env_retry, "LEI_RESEARCH_COORD_BASE": "http://127.0.0.1:1"}
    t_dead0 = time.perf_counter()
    agy_dead = subprocess.run(
        [sys.executable, hook_script, "--client", "agy", "--event", "PreToolUse"],
        input=json.dumps({"conversationId": "x", "cwd": str(repo), "toolCall": {"name": "write_file", "args": {"Path": "docs/experiments/a.md"}}}),
        text=True,
        capture_output=True,
        env=dead_env,
        timeout=5,
        check=True,
    )
    assert (time.perf_counter() - t_dead0) < 1.5
    assert json.loads(agy_dead.stdout) == {}

    # 3) Bridge survives truncated/malformed HTTP response without crashing and handles next request
    raw_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    raw_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    raw_srv.bind(("127.0.0.1", 0))
    raw_port = raw_srv.getsockname()[1]
    raw_srv.listen(4)

    def _flaky_tcp() -> None:
        try:
            # Connection 1: send truncated HTTP response & close
            c1, _ = raw_srv.accept()
            c1.recv(4096)
            c1.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{\"truncated\":")
            c1.close()
            # Connection 2: valid JSON-RPC reply
            c2, _ = raw_srv.accept()
            c2.recv(4096)
            payload = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {}}).encode("utf-8")
            c2.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
                + payload
            )
            c2.close()
        finally:
            raw_srv.close()

    t_tcp = threading.Thread(target=_flaky_tcp, daemon=True)
    t_tcp.start()
    bridge_env = {
        **os.environ,
        "HTTP_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "",
        "LEI_RESEARCH_COORD_URL": f"http://127.0.0.1:{raw_port}/mcp",
        "LEI_RESEARCH_COORD_TOKEN": str(coord.token_path),
    }
    bridge_in = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}) + "\n"
    )
    proc_b = subprocess.run(
        [sys.executable, bridge_script],
        input=bridge_in,
        text=True,
        capture_output=True,
        env=bridge_env,
        timeout=5,
        check=True,
    )
    t_tcp.join(timeout=2.0)
    replies = [json.loads(line) for line in proc_b.stdout.splitlines() if line.strip()]
    assert len(replies) == 2
    assert replies[0]["id"] == 1 and replies[0]["error"]["code"] == -32000
    assert replies[1]["id"] == 2 and replies[1]["result"] == {}


def test_cold_start_auto_creates_token_and_bridge_wraps_http_error(tmp_path: Path) -> None:
    """Fix #24: cold boot creates 0600 token immediately; bridge wraps non-JSONRPC HTTP errors cleanly."""
    from lei_signal.research.coordinator import verify_local_token

    # 1) ResearchCoordinator.__init__ immediately creates 0600 token without needing ensure_token()
    cold_dir = tmp_path / "cold"
    cold_dir.mkdir()
    coord, _, _ = _make_coord(cold_dir)
    assert coord.token_path.is_file()
    assert (coord.token_path.stat().st_mode & 0o777) == 0o600
    assert len(coord.token_path.read_text(encoding="utf-8").strip()) >= 32

    # 2) verify_local_token with empty candidate still creates missing 0600 token while returning False
    fresh_tok = tmp_path / "empty_probe" / "research-coordinator.token"
    assert verify_local_token("", token_path=fresh_tok) is False
    assert fresh_tok.is_file()
    assert (fresh_tok.stat().st_mode & 0o777) == 0o600

    # 3) Bridge wraps FastAPI HTTP 401 {"detail":...} into valid JSON-RPC 2.0 error
    app = create_app()
    app.state.research_coordinator = coord
    client = TestClient(_with_client_ip(app, "127.0.0.1"), base_url="http://127.0.0.1:8000")

    class _AppProxy(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            resp = client.post(
                self.path,
                content=body,
                headers={
                    "Host": "127.0.0.1:8000",
                    "Content-Type": "application/json",
                    "Authorization": self.headers.get("Authorization", ""),
                },
            )
            self.send_response(resp.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if resp.content:
                self.wfile.write(resp.content)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _AppProxy)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        bad_tok_path = tmp_path / "wrong.token"
        bad_tok_path.write_text("definitely-wrong-token\n", encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts/lei_coord_mcp_bridge.py")],
            input=json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}) + "\n",
            text=True,
            capture_output=True,
            env={
                **os.environ,
                "HTTP_PROXY": "http://127.0.0.1:1",
                "NO_PROXY": "",
                "LEI_RESEARCH_COORD_URL": f"http://127.0.0.1:{port}/mcp",
                "LEI_RESEARCH_COORD_TOKEN": str(bad_tok_path),
            },
            timeout=5,
            check=True,
        )
        reply = json.loads(proc.stdout.strip())
        assert reply["jsonrpc"] == "2.0"
        assert reply["id"] == 99
        assert reply["error"]["code"] == -32000
        assert "HTTP 401" in reply["error"]["message"]
    finally:
        srv.shutdown()
        srv.server_close()
        client.close()


def test_drift_guard_cross_window_wait_queue_refuted_and_multi_lease(tmp_path: Path) -> None:
    """Drift Guard: holding lease A must still block conflicts with other windows/wait-queue/refuted & topic drift; multi-lease works."""
    coord, repo, queue_path = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 11, 0, 0, tzinfo=timezone.utc)

    # Seed: conv-a holds CN_DIVIDEND, conv-b holds US_NDX, wait-queue holds breadth, KB holds HS300 pause anti-pattern
    claim_a = coord.research_claim("红利低波股息率长周期回测", conversation_id="conv-a", client="agy", now=t0)
    assert claim_a["allowed"] is True
    claim_b = coord.research_claim("纳指100高估暂停定投研究", conversation_id="conv-b", client="codex", now=t0)
    assert claim_b["allowed"] is True
    dr_lowcost.register_pending_job(
        "breadth-dr-20261224",
        topic="中美市场宽度极值择时外部核查",
        url="https://gemini.google.com/u/1/app/breadth01",
        stage="started",
        queue_path=queue_path,
        now=t0,
    )
    _seed_anti_pattern(
        repo,
        {
            "id": "ap-hs300-high-pause-drift",
            "domain": "dca_exec",
            "title": "沪深300估值偏高暂停定投",
            "keywords": ["沪深300", "510300", "估值偏高", "暂停定投"],
            "scope": "2010年至2023-12-29",
            "evidence": "高估暂停错失主升浪",
            "economic_reason": "高估可维持数年导致踏空",
            "status": "permanently_eliminated",
        },
    )

    # 1) Holding A (CN_DIVIDEND) -> write generic-named experiment doc whose Content drifts into conv-b's in-flight US_NDX -> BLOCK!
    blk_inflight_doc = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-a",
        workspace=str(repo),
        path="docs/experiments/notes-2026-12-24.md",
        tool_input={"Content": "# 纳指100高估暂停定投回测\n\n验证 QQQ 高估值暂停月投是否降回撤。"},
        now=t0,
    )
    assert blk_inflight_doc["decision"] == "block"
    assert blk_inflight_doc["category"] == "drift_conflict_in_flight"
    assert "纳指100高估暂停定投研究" in blk_inflight_doc["reason"]

    # 2) Holding A -> DR submit colliding with conv-b's active lease -> BLOCK!
    blk_inflight_dr = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-a",
        workspace=str(repo),
        command="python3 ~/.codex/skills/gemini-deep-research/scripts/lowcost_runner.py brief --task submit --topic 纳指100高估暂停定投",
        now=t0,
    )
    assert blk_inflight_dr["decision"] == "block"
    assert blk_inflight_dr["category"] == "drift_conflict_in_flight"

    # 3) Holding A -> drifting into pending dr-wait-queue topic via DR submit & doc -> BLOCK!
    blk_wq_dr = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-a",
        workspace=str(repo),
        command="python3 ~/.codex/skills/gemini-deep-research/scripts/lowcost_runner.py brief --task submit --topic 中美市场宽度极值择时",
        now=t0,
    )
    assert blk_wq_dr["decision"] == "block"
    assert blk_wq_dr["category"] == "drift_conflict_wait_queue"
    assert "中美市场宽度极值" in blk_wq_dr["reason"]

    blk_wq_browser = coord.evaluate_tool_guard(
        tool_name="browser_subagent",
        conversation_id="conv-a",
        workspace=str(repo),
        url="https://gemini.google.com/u/1/app",
        tool_input={"Task": "新建 Deep Research 深度研究：中美市场宽度极值择时"},
        now=t0,
    )
    assert blk_wq_browser["decision"] == "block"
    assert blk_wq_browser["category"] == "drift_conflict_wait_queue"

    # 4) Holding A -> drifting into exact refuted anti-pattern (510300高估暂停定投) -> BLOCK!
    blk_ref = coord.evaluate_tool_guard(
        tool_name="edit_file",
        conversation_id="conv-a",
        workspace=str(repo),
        path="docs/experiments/hs300-check-2026-12-24.md",
        tool_input={"Edits": [{"Target": "旧", "Replacement": "# 510300估值偏高暂停定投验证\n对比照常月投收益"}]},
        now=t0,
    )
    assert blk_ref["decision"] == "block"
    assert blk_ref["category"] == "drift_conflict_refuted"
    assert "沪深300估值偏高暂停定投" in blk_ref["reason"]

    # Unlocking the refuted topic via research_claim(override_reason=...) allows execution for that conv!
    claim_ov = coord.research_claim(
        "510300估值偏高暂停定投",
        conversation_id="conv-override",
        override_reason="加入股债利差双条件并扩展至1998年起样本",
        now=t0,
    )
    assert claim_ov["allowed"] is True
    ok_ov = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-override",
        workspace=str(repo),
        path="docs/experiments/hs300-override-2026-12-24.md",
        tool_input={"Content": "# 510300估值偏高暂停定投新机制验证\n股债利差双条件回测"},
        now=t0,
    )
    assert ok_ov["decision"] == "allow"
    assert ok_ov["lease_id"] == claim_ov["lease_id"]

    # 5) Holding A (CN_DIVIDEND) -> drifting to clean unclaimed universe C (CN_STAR50 / SEMI) -> Check B topic_drift!
    blk_drift_c = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-a",
        workspace=str(repo),
        path="docs/experiments/star50-ma-2026-12-24.md",
        tool_input={"Content": "# 科创50均线趋势回测\n验证 588000 半年线择时表现"},
        now=t0,
    )
    assert blk_drift_c["decision"] == "block"
    assert blk_drift_c["category"] == "topic_drift"
    assert "检测到研究方向已从「红利低波股息率长周期回测」发散到「科创50" in blk_drift_c["reason"]
    assert "research_claim" in blk_drift_c["reason"]

    # Directional universe check: holding CN_DIVIDEND drifting to "A股半导体" (CN_ALL+SEMI) must STILL be caught!
    blk_drift_semi = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-a",
        workspace=str(repo),
        command="python3 ~/.codex/skills/gemini-deep-research/scripts/lowcost_runner.py brief --task submit --topic A股半导体景气周期拐点",
        now=t0,
    )
    assert blk_drift_semi["decision"] == "block"
    assert blk_drift_semi["category"] == "topic_drift"

    # 6) Legally claim C (CN_STAR50) in the SAME conversation conv-a -> BOTH A and C are allowed, D (SEMI) still blocked!
    claim_c = coord.research_claim("科创50均线趋势回测", conversation_id="conv-a", client="agy", now=t0)
    assert claim_c["allowed"] is True
    assert claim_c["lease_id"] != claim_a["lease_id"]

    ok_c = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-a",
        workspace=str(repo),
        path="docs/experiments/star50-ma-2026-12-24.md",
        tool_input={"Content": "# 科创50均线趋势回测\n验证 588000 半年线择时表现"},
        now=t0,
    )
    assert ok_c["decision"] == "allow"
    assert ok_c["lease_id"] == claim_c["lease_id"]

    ok_a = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-a",
        workspace=str(repo),
        path="docs/experiments/dividend-2026-12-24.md",
        tool_input={"Content": "# 红利低波股息率长周期回测\n验证 512890 分红防御边界"},
        now=t0,
    )
    assert ok_a["decision"] == "allow"
    assert ok_a["lease_id"] == claim_a["lease_id"]

    # Unclaimed D (SEMI) still blocked by Check B
    blk_d = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-a",
        workspace=str(repo),
        path="docs/experiments/semi-cycle-2026-12-24.md",
        tool_input={"Content": "# 半导体景气周期拐点研究\n观察 512480 周期底部"},
        now=t0,
    )
    assert blk_d["decision"] == "block"
    assert blk_d["category"] == "topic_drift"

    # Heartbeat renews BOTH leases for conv-a, and closing A leaves C active
    hb = coord.heartbeat("conv-a", now=t0 + timedelta(minutes=5))
    assert hb["renewed"] == 2
    coord.research_close(claim_a["lease_id"], "completed", "红利回测完成", now=t0 + timedelta(minutes=6))
    still_ok_c = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-a",
        workspace=str(repo),
        path="docs/experiments/star50-ma-2026-12-24.md",
        tool_input={"Content": "# 科创50均线趋势回测\n补充滚动结果"},
        now=t0 + timedelta(minutes=6),
    )
    assert still_ok_c["decision"] == "allow"
    assert still_ok_c["lease_id"] == claim_c["lease_id"]

    # Own reserved DR job (stage=reserved) does NOT falsely block owner's browser launch
    claim_own_dr = coord.research_claim("恒生科技季度再平衡外部验证", conversation_id="conv-dr-own", now=t0)
    assert claim_own_dr["allowed"] is True
    dr_lowcost.reserve_pending_job("恒生科技季度再平衡外部验证", queue_path=queue_path, now=t0)
    ok_own_browser = coord.evaluate_tool_guard(
        tool_name="browser_subagent",
        conversation_id="conv-dr-own",
        workspace=str(repo),
        url="https://gemini.google.com/u/1/app",
        tool_input={"Task": "新建 Deep Research 深度研究：恒生科技季度再平衡外部验证"},
        now=t0,
    )
    assert ok_own_browser["decision"] == "allow"
    assert ok_own_browser["lease_id"] == claim_own_dr["lease_id"]


def test_drift_guard_inline_python_heredoc_temp_script_and_zero_false_positives(tmp_path: Path) -> None:
    """Drift Guard: block inline `python3 -c` / heredoc / temp `.py` backtests; 0 false positives on read-only & dev scripts."""
    coord, repo, _ = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 11, 0, 0, tzinfo=timezone.utc)
    claim_div = coord.research_claim("红利低波股息率长周期回测", conversation_id="conv-div", now=t0)
    assert claim_div["allowed"] is True

    # === POSITIVE BLOCKS (must be caught) ===
    # 1) Inline `python3 -c` backtest without lease
    inline_bt_cmd = (
        "python3 -c \"import sqlite3, pandas as pd; "
        "conn=sqlite3.connect('/Users/yongbiaoli/.lei_signal_lab/lab.db'); "
        "df=pd.read_sql(\\\"SELECT date, close FROM daily_bars WHERE symbol='513100'\\\", conn); "
        "ret=df['close'].pct_change(); sharpe=ret.mean()/ret.std()*15.8; "
        "dd=(df['close']/df['close'].cummax()-1).min(); print('纳指回测', sharpe, dd)\""
    )
    r_inline_nolease = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-nolease",
        workspace=str(repo),
        command=inline_bt_cmd,
        now=t0,
    )
    assert r_inline_nolease["decision"] == "block"
    assert r_inline_nolease["category"] == "experiment_or_backtest"

    # 2) Inline `python3 -c` drifting from CN_DIVIDEND lease to US_NDX (513100) -> topic_drift!
    r_inline_drift = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-div",
        workspace=str(repo),
        command=inline_bt_cmd,
        now=t0,
    )
    assert r_inline_drift["decision"] == "block"
    assert r_inline_drift["category"] == "topic_drift"
    assert "纳指100" in r_inline_drift["reason"]

    # 3) Inline `python3 -c` strategy simulation via cumprod without naming "sharpe"
    inline_sim_cmd = (
        "python3 -c \"import sqlite3, pandas as pd; conn=sqlite3.connect('lab.db'); "
        "df=pd.read_sql('SELECT date, close FROM daily_bars WHERE symbol=\\\"588000\\\"', conn); "
        "ma120=df['close'].rolling(120).mean(); sig=(df['close']>ma120).shift(1); "
        "nav=(1+df['close'].pct_change()*sig).cumprod(); print(nav.iloc[-1])\""
    )
    r_inline_sim = coord.evaluate_tool_guard(
        tool_name="exec_command",
        conversation_id="conv-div",
        workspace=str(repo),
        command=inline_sim_cmd,
        now=t0,
    )
    assert r_inline_sim["decision"] == "block"
    assert r_inline_sim["category"] == "topic_drift"

    # 4) Python heredoc backtest
    heredoc_cmd = (
        "python3 - <<'EOF'\n"
        "import sqlite3\n"
        "conn = sqlite3.connect('lab.db')\n"
        "# 科创50均线策略回测，计算最大回撤和年化收益\n"
        "print('max_drawdown', -0.25)\n"
        "EOF"
    )
    r_heredoc = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-nolease",
        workspace=str(repo),
        command=heredoc_cmd,
        now=t0,
    )
    assert r_heredoc["decision"] == "block"
    assert r_heredoc["category"] == "experiment_or_backtest"

    # 5) Shell heredoc writing temp .py backtest script and executing it
    cat_tmp_cmd = (
        "cat <<'EOF' > /tmp/adhoc_semi.py\n"
        "import sqlite3\n"
        "# 半导体 512480 策略回测，输出 cagr 和 win_rate\n"
        "EOF\n"
        "python3 /tmp/adhoc_semi.py"
    )
    r_cat_tmp = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-div",
        workspace=str(repo),
        command=cat_tmp_cmd,
        now=t0,
    )
    assert r_cat_tmp["decision"] == "block"
    assert r_cat_tmp["category"] == "topic_drift"

    # 6) write_file creating a temp .py backtest script -> BLOCK!
    r_write_tmp_bt = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-nolease",
        workspace=str(repo),
        path="/tmp/x_check.py",
        tool_input={"Content": "import pandas as pd\n# 513100 backtest sharpe and drawdown\n"},
        now=t0,
    )
    assert r_write_tmp_bt["decision"] == "block"
    assert r_write_tmp_bt["category"] == "experiment_or_backtest"

    # 7) Executing an existing innocent-named temp .py backtest script on disk -> reads file head & BLOCKS!
    disk_bt = tmp_path / "scratch" / "innocent_helper.py"
    disk_bt.parent.mkdir(parents=True, exist_ok=True)
    disk_bt.write_text(
        "import sqlite3\n# 513100 纳指回测\nconn = sqlite3.connect('lab.db')\nmax_dd = -0.3\n",
        encoding="utf-8",
    )
    r_disk_bt = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-div",
        workspace=str(repo),
        command=f"python3 {disk_bt}",
        now=t0,
    )
    assert r_disk_bt["decision"] == "block"
    assert r_disk_bt["category"] == "topic_drift"

    # 8) Inline `python3 -c` matching conv-div's OWN lease (512890 红利低波) -> ALLOWED!
    inline_own_cmd = (
        "python3 -c \"import sqlite3; conn=sqlite3.connect('lab.db'); "
        "# 512890 红利低波股息率回测\nprint('sharpe', 1.1)\""
    )
    r_inline_own = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-div",
        workspace=str(repo),
        command=inline_own_cmd,
        now=t0,
    )
    assert r_inline_own["decision"] == "allow"
    assert r_inline_own["lease_id"] == claim_div["lease_id"]

    # === NEGATIVE ZERO-FALSE-POSITIVE CHECKS (must ALL be 100% ALLOWED even without lease!) ===
    disk_ro = tmp_path / "scratch" / "read_close.py"
    disk_ro.write_text(
        "import sqlite3\nconn = sqlite3.connect('lab.db')\n"
        "print(conn.execute('SELECT date, close FROM daily_bars WHERE symbol=\"513100\" ORDER BY date DESC LIMIT 5').fetchall())\n",
        encoding="utf-8",
    )
    safe_calls = (
        {"tool_name": "run_command", "command": 'python3 -c "print(1)"'},
        {
            "tool_name": "run_command",
            "command": (
                "python3 -c \"import sqlite3; conn=sqlite3.connect('/Users/yongbiaoli/.lei_signal_lab/lab.db'); "
                "print(conn.execute('SELECT date, close, nav, premium FROM daily_bars WHERE symbol=\\\"513100\\\" ORDER BY date DESC LIMIT 5').fetchall())\""
            ),
        },
        {
            "tool_name": "run_command",
            "command": (
                "python3 -c \"import sqlite3, pandas as pd; conn=sqlite3.connect('lab.db'); "
                "df=pd.read_sql('SELECT date, close FROM daily_bars WHERE symbol=\\\"510300\\\"', conn); "
                "ma120=df['close'].rolling(120).mean().iloc[-1]; print(df['close'].iloc[-1], ma120)\""
            ),
        },
        {
            "tool_name": "run_command",
            "command": "python3 -c \"from lei_signal.strategy_lab.knowledge_base import KnowledgeBase, run_research_preflight; print(len(KnowledgeBase().load()['anti_patterns']))\"",
        },
        {
            "tool_name": "run_command",
            "command": "python3 -c \"import json; print(len(json.load(open('docs/research/strategy-lab-knowledge.v1.json'))['anti_patterns']))\"",
        },
        {
            "tool_name": "run_command",
            "command": f"python3 {disk_ro}",
        },
        {
            "tool_name": "write_file",
            "path": "/tmp/format_json.py",
            "tool_input": {"Content": "import json\nprint(json.dumps({'ok': True}))\n"},
        },
        {
            "tool_name": "write_file",
            "path": "/tmp/check_513100_price.py",
            "tool_input": {"Content": "import sqlite3\nconn=sqlite3.connect('lab.db')\nprint(conn.execute('SELECT close FROM daily_bars WHERE symbol=\"513100\" LIMIT 1').fetchall())\n"},
        },
        {
            "tool_name": "write_file",
            "path": "src/lei_signal/strategy_lab/engine.py",
            "tool_input": {"Content": "def run_backtest():\n    # 513100 sharpe max_drawdown\n    return 0.0\n"},
        },
        {
            "tool_name": "write_file",
            "path": "tests/unit/test_custom_backtest.py",
            "tool_input": {"Content": "def test_bt():\n    # lab.db 513100 sharpe\n    assert True\n"},
        },
    )
    for kwargs in safe_calls:
        res = coord.evaluate_tool_guard(
            conversation_id="conv-nolease", workspace=str(repo), now=t0, **kwargs
        )
        assert res["decision"] == "allow", f"False block on safe call {kwargs}: {res}"

    # Cross-project inline backtest without LEI reference -> 100% ALLOWED
    r_other = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-nolease",
        workspace="/Users/yongbiaoli/other-project",
        command="python3 -c \"import pandas as pd; print('backtest sharpe', 1.5)\"",
        now=t0,
    )
    assert r_other["decision"] == "allow"


def test_drift_guard_research_subagent_and_real_kb_and_unmodified_hook(tmp_path: Path) -> None:
    """Drift Guard: research subagent interception, ordinary code/lookup subagent 0 false blocks, real KB & unmodified hook E2E."""
    coord, repo, _ = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 11, 0, 0, tzinfo=timezone.utc)

    claim_a = coord.research_claim("红利低波股息率长周期回测", conversation_id="conv-a", client="agy", now=t0)
    assert claim_a["allowed"] is True
    coord.research_claim("纳指100高估暂停定投研究", conversation_id="conv-b", client="codex", now=t0)

    # 1) Research subagent without lease -> BLOCK (research_subagent)
    sa_nolease = coord.evaluate_tool_guard(
        tool_name="invoke_subagent",
        conversation_id="conv-nolease",
        workspace=str(repo),
        tool_input={"Prompt": "帮我跑一个科创50跌破半年线止损策略的回测实验，对比年化收益和最大回撤"},
        now=t0,
    )
    assert sa_nolease["decision"] == "block"
    assert sa_nolease["category"] == "research_subagent"

    # 2) Research subagent while holding A, colliding with conv-b's in-flight B -> BLOCK (drift_conflict_in_flight)
    sa_conflict = coord.evaluate_tool_guard(
        tool_name="invoke_subagent",
        conversation_id="conv-a",
        workspace=str(repo),
        tool_input={"Prompt": "帮我独立做纳指100高估暂停定投回测研究，并验证历史胜率"},
        now=t0,
    )
    assert sa_conflict["decision"] == "block"
    assert sa_conflict["category"] == "drift_conflict_in_flight"

    # 3) Research subagent while holding A, drifting to unclaimed SEMI -> BLOCK (topic_drift)
    sa_drift = coord.evaluate_tool_guard(
        tool_name="invoke_subagent",
        conversation_id="conv-a",
        workspace=str(repo),
        tool_input={"Prompt": "帮我开展半导体景气周期拐点的深度研究发题并整理反例"},
        now=t0,
    )
    assert sa_drift["decision"] == "block"
    assert sa_drift["category"] == "topic_drift"

    # 4) Research subagent while holding A, working on A -> ALLOW!
    sa_own = coord.evaluate_tool_guard(
        tool_name="invoke_subagent",
        conversation_id="conv-a",
        workspace=str(repo),
        tool_input={"Prompt": "帮我跑红利低波512890股息率长周期回测实验并核对分红数据"},
        now=t0,
    )
    assert sa_own["decision"] == "allow"
    assert sa_own["lease_id"] == claim_a["lease_id"]

    # 5) Ordinary code / UI / debug / test / readonly-lookup subagents -> 100% ALLOW (0 false positives!)
    safe_subagent_prompts = (
        "帮我排查 web/src/pages/HomePage.tsx 里的样式报错并调小按钮间距",
        "检查 tests/unit/test_research_coordinator.py 里失败的单测并修复",
        "修改 scripts/retail_mania_backtest.py 的类型注解并跑 pytest 验证",
        "帮我只读查一下 513100 今天收盘价、溢价率和场外限购额度",
        "只读查阅 docs/experiments/ 下的旧报告整理成3条摘要，不跑新实验",
        "代码审计 coord_guards.py 的边界逻辑，核查有没有潜在漏洞",
        "写一个 React 组件在前端展示回测净值曲线图",
    )
    for prompt in safe_subagent_prompts:
        res = coord.evaluate_tool_guard(
            tool_name="invoke_subagent",
            conversation_id="conv-nolease",
            workspace=str(repo),
            tool_input={"Prompt": prompt},
            now=t0,
        )
        assert res["decision"] == "allow", f"False block on ordinary subagent prompt {prompt!r}: {res}"

    # 6) Real repository KB: leased clean topics ALLOW; real eliminated anti-pattern drift BLOCKED!
    real_coord = ResearchCoordinator(
        db_path=tmp_path / "real_drift.sqlite3",
        token_path=tmp_path / "real_drift.token",
        repo_root=REPO_ROOT,
        lab_home=tmp_path / "real_lh",
        queue_path=tmp_path / "real_q.json",
    )
    for idx, topic in enumerate(
        (
            "科创50均线策略验证",
            "创业板均线趋势新因子",
            "红利低波股息率长周期回测",
            "中证1000低估定投加码新策略",
            "纳指低估加倍定投回测",
            "美元兑人民币高位不减美股定投",
        )
    ):
        cid = f"real-clean-{idx}"
        cl = real_coord.research_claim(topic, conversation_id=cid, now=t0)
        assert cl["allowed"] is True
        ev = real_coord.evaluate_tool_guard(
            tool_name="write_file",
            conversation_id=cid,
            workspace=str(REPO_ROOT),
            path=f"docs/experiments/real-clean-{idx}.md",
            tool_input={"Content": f"# {topic}\n\n## 一句话结论\n验证 {topic}。"},
            now=t0,
        )
        assert ev["decision"] == "allow", f"Real KB false block on {topic}: {ev}"

    ev_real_ap = real_coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="real-clean-2",
        workspace=str(REPO_ROOT),
        path="docs/experiments/real-ap-drift.md",
        tool_input={"Content": "# 美股恐慌后按企业分红与信用利差回落分批加买\n回测检验"},
        now=t0,
    )
    assert ev_real_ap["decision"] == "block"
    assert ev_real_ap["category"] == "drift_conflict_refuted"

    # 7) End-to-end verification through UNMODIFIED scripts/lei_coord_hook.py (forwards Content/Prompt/CommandLine intact!)
    app = create_app()
    app.state.research_coordinator = coord
    api_cli = TestClient(_with_client_ip(app, "127.0.0.1"), base_url="http://127.0.0.1:8000")

    class _HookProxy(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            resp = api_cli.post(
                self.path,
                content=body,
                headers={
                    "Host": "127.0.0.1:8000",
                    "Content-Type": "application/json",
                    "Authorization": self.headers.get("Authorization", ""),
                },
            )
            self.send_response(resp.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if resp.content:
                self.wfile.write(resp.content)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _HookProxy)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    hook_env = {
        **os.environ,
        "HTTP_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "",
        "LEI_RESEARCH_COORD_BASE": f"http://127.0.0.1:{port}",
        "LEI_RESEARCH_COORD_TOKEN": str(coord.token_path),
    }
    hook_script = str(REPO_ROOT / "scripts/lei_coord_hook.py")
    try:
        # Note: live route uses real utc now, so seed a live lease via coord for conv-hook-a
        live_now = datetime.now(timezone.utc)
        coord.research_claim("红利低波股息率研究", conversation_id="conv-hook-a", client="agy", now=live_now)
        coord.research_claim("纳指100高估暂停定投研究", conversation_id="conv-hook-b", client="codex", now=live_now)

        # AGY PreToolUse write_file with Content drifting into conv-hook-b -> denied with exact conflict!
        p_agy = subprocess.run(
            [sys.executable, hook_script, "--client", "agy", "--event", "PreToolUse"],
            input=json.dumps(
                {
                    "conversationId": "conv-hook-a",
                    "cwd": str(repo),
                    "toolCall": {
                        "name": "write_file",
                        "args": {
                            "Path": "docs/experiments/generic-note.md",
                            "Content": "# 纳指100高估暂停定投回测\n测试收益",
                        },
                    },
                }
            ),
            text=True,
            capture_output=True,
            env=hook_env,
            timeout=5,
            check=True,
        )
        agy_out = json.loads(p_agy.stdout)
        assert agy_out["decision"] == "deny"
        assert "纳指100高估暂停定投研究" in agy_out["reason"]

        # Codex PreToolUse invoke_subagent with ordinary dev prompt -> allowed ({})!
        p_codex_ok = subprocess.run(
            [sys.executable, hook_script, "--client", "codex", "--event", "PreToolUse"],
            input=json.dumps(
                {
                    "session_id": "conv-hook-nolease",
                    "cwd": str(repo),
                    "tool_name": "invoke_subagent",
                    "tool_input": {"Prompt": "排查 web/src/pages/HomePage.tsx 报错并修样式"},
                }
            ),
            text=True,
            capture_output=True,
            env=hook_env,
            timeout=5,
            check=True,
        )
        assert json.loads(p_codex_ok.stdout) == {}
    finally:
        srv.shutdown()
        srv.server_close()
        api_cli.close()


def test_drift_guard_audit37_p0_p1_regressions(tmp_path: Path) -> None:
    """Audit #37 regressions: P0-1 dev/UI/audit subagent 0 false blocks, P0-2 same-universe setup metrics 0 false drift, P1-3 SEMI/cycle cross-window hard block, P1-4 research eval subagent catch."""
    coord, repo, _ = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 11, 30, 0, tzinfo=timezone.utc)

    # === P0-1: All 7 dev / UI / debug / test / audit subagent prompts from #37 must 100% ALLOW ===
    p0_1_prompts = (
        "修改前端页面里的指标卡片样式和图表配色，并截图验证显示效果",
        "修复前端图表组件折线断档问题并截图验证渲染效果",
        "帮我排查 /api/portfolio 接口为什么变慢，优化查询并验证加速效果",
        "帮我修复回测脚本里夏普比率计算的除零报错，并补充单元测试验证修复效果",
        "排查一下 strategy_lab 里跑实验脚本报错的原因，不要改动数据文件，只修代码和单测",
        "代码审计 coord_guards.py 的边界逻辑，并验证路由和单测效果",
        "修复 src/lei_signal/research/coord_guards.py 的边界问题并跑单测验证规则拦截",
        "给 src/lei_signal/api/routes/portfolio.py 补齐接口文档和单元测试",
    )
    for prompt in p0_1_prompts:
        res = coord.evaluate_tool_guard(
            tool_name="invoke_subagent",
            conversation_id="conv-nolease",
            workspace=str(repo),
            tool_input={"Prompt": prompt},
            now=t0,
        )
        assert res["decision"] == "allow", f"P0-1 false block on {prompt!r}: {res}"

    # === P0-2: Same-universe report with standard backtest setup/metrics (交易费率 / 年化波动率 / 夏普比率) must ALLOW ===
    c_div = coord.research_claim("红利低波结合股息率动量研究", conversation_id="conv-w1", client="agy", now=t0)
    assert c_div["allowed"] is True
    r_div_doc = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-w1",
        workspace=str(repo),
        path="docs/experiments/dividend-lowvol-20261224.md",
        tool_input={
            "Content": (
                "# 红利低波策略回测报告\n\n"
                "标的：512890 红利低波 ETF。\n"
                "回测设定：2015-2026 日线，考虑交易费率 0.1%，统计年化收益、最大回撤与年化波动率。"
            )
        },
        now=t0,
    )
    assert r_div_doc["decision"] == "allow", f"P0-2 false drift on dividend doc: {r_div_doc}"
    assert r_div_doc["lease_id"] == c_div["lease_id"]

    c_ndx = coord.research_claim("纳指100估值分位研究", conversation_id="conv-ndx", client="codex", now=t0)
    assert c_ndx["allowed"] is True
    r_ndx_doc = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-ndx",
        workspace=str(repo),
        path="docs/experiments/nasdaq-20261224.md",
        tool_input={
            "Content": (
                "# 纳指100回测报告\n\n"
                "标的：513100 纳指 ETF。\n"
                "回测设定：考虑交易费率 0.1% 与年化波动率，评估滚动夏普比率。"
            )
        },
        now=t0,
    )
    assert r_ndx_doc["decision"] == "allow", f"P0-2 false drift on nasdaq doc: {r_ndx_doc}"
    assert r_ndx_doc["lease_id"] == c_ndx["lease_id"]

    # === P1-3: English cycle/turning point + CN_ALL/US_ALL must NOT cover SEMI + universe-only Check A1 hard block ===
    c_semi = coord.research_claim("半导体景气拐点验证", conversation_id="conv-w2", client="codex", now=t0)
    assert c_semi["allowed"] is True
    c_broad = coord.research_claim("中美宽基估值比较", conversation_id="conv-wbroad", client="agy", now=t0)
    assert c_broad["allowed"] is True

    # Broad CN_ALL+US_ALL lease STILL covers genuine broad indices (HS300 / SPX) -> ALLOW!
    assert coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-wbroad",
        workspace=str(repo),
        path="docs/experiments/hs300-spx-val-20261224.md",
        tool_input={"Content": "# 沪深300与标普500估值对比\n统计历史市盈率分位与年化波动率。"},
        now=t0,
    )["decision"] == "allow"

    # WBROAD running inline SEMI backtest -> MUST hit drift_conflict_in_flight (NOT allow!)
    r_wbroad_py = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-wbroad",
        workspace=str(repo),
        command="python3 -c \"import sqlite3; conn=sqlite3.connect('lab.db'); # 512480 半导体回测\nprint('sharpe max_drawdown')\"",
        now=t0,
    )
    assert r_wbroad_py["decision"] == "block"
    assert r_wbroad_py["category"] == "drift_conflict_in_flight", r_wbroad_py

    # WBROAD writing English semiconductor-cycle doc -> MUST hit drift_conflict_in_flight (NOT allow!)
    r_wbroad_doc = coord.evaluate_tool_guard(
        tool_name="write_file",
        conversation_id="conv-wbroad",
        workspace=str(repo),
        path="docs/experiments/semiconductor-cycle-20261224.md",
        tool_input={"Content": "# Semiconductor Cycle Verification 2026\nCheck SOXX and 512480 cycle turning point."},
        now=t0,
    )
    assert r_wbroad_doc["decision"] == "block"
    assert r_wbroad_doc["category"] == "drift_conflict_in_flight", r_wbroad_doc

    # conv-w1 (CN_DIVIDEND) running inline SEMI backtest / English cycle doc / generic SEMI DR submit -> ALL drift_conflict_in_flight (NOT downgraded to topic_drift!)
    for label, kwargs in (
        (
            "inline_semi",
            {
                "tool_name": "run_command",
                "command": "python3 -c \"import sqlite3; conn=sqlite3.connect('lab.db'); # 512480 半导体回测\nprint('sharpe max_drawdown')\"",
            },
        ),
        (
            "en_semi_doc",
            {
                "tool_name": "write_file",
                "path": "docs/experiments/semiconductor-cycle-20261224.md",
                "tool_input": {"Content": "# Semiconductor Cycle Verification 2026\nCheck SOXX and 512480 cycle turning point."},
            },
        ),
        (
            "generic_semi_dr",
            {
                "tool_name": "run_command",
                "command": "python3 ~/.codex/skills/gemini-deep-research/scripts/lowcost_runner.py brief --task submit --topic 半导体行业深度研究",
            },
        ),
    ):
        res = coord.evaluate_tool_guard(
            conversation_id="conv-w1", workspace=str(repo), now=t0, **kwargs
        )
        assert res["decision"] == "block", f"{label}: {res}"
        assert res["category"] == "drift_conflict_in_flight", f"{label} downgraded: {res}"

    # Verify CN_ALL/US_ALL without another SEMI window STILL triggers topic_drift when drifting to SEMI (not covered by broad lease!)
    coord.research_close(c_semi["lease_id"], "abandoned", "release for drift check", now=t0)
    r_wbroad_drift = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-wbroad",
        workspace=str(repo),
        command="python3 -c \"import sqlite3; conn=sqlite3.connect('lab.db'); # 512480 半导体回测\nprint('sharpe max_drawdown')\"",
        now=t0,
    )
    assert r_wbroad_drift["decision"] == "block"
    assert r_wbroad_drift["category"] == "topic_drift", r_wbroad_drift

    # Re-open conv-w2 SEMI lease and verify same-universe disjoint-signal owner is NOT falsely blocked by univ_only_conflict
    c_semi2 = coord.research_claim("半导体景气拐点验证", conversation_id="conv-w2", client="codex", now=t0)
    assert c_semi2["allowed"] is True
    c_hs300_vol = coord.research_claim("沪深300波动率预测", conversation_id="conv-h1", now=t0)
    c_hs300_div = coord.research_claim("沪深300企业分红研究", conversation_id="conv-h2", now=t0)
    assert c_hs300_vol["allowed"] and c_hs300_div["allowed"]
    r_hs300_own = coord.evaluate_tool_guard(
        tool_name="run_command",
        conversation_id="conv-h1",
        workspace=str(repo),
        command="python3 -c \"import sqlite3; conn=sqlite3.connect('lab.db'); # 510300 回测\nprint('sharpe', 1.1)\"",
        now=t0,
    )
    assert r_hs300_own["decision"] == "allow"
    assert r_hs300_own["lease_id"] == c_hs300_vol["lease_id"]

    # === P1-4 + Round-2 (#40) regressions: research subagents with "回测测试"/"结论文档"/"优化...回撤问题"/"历史测试" MUST be blocked ===
    for p40_inflight in (
        "帮我独立调研半导体景气拐点，读取 lab.db 评估512480历史胜率和最大回撤，给出买点结论",
        "帮我跑一下半导体景气拐点的回测测试，看看512480历史胜率和最大回撤",
        "帮我跑半导体景气拐点回测实验并写一份结论文档",
    ):
        r_blk = coord.evaluate_tool_guard(
            tool_name="invoke_subagent",
            conversation_id="conv-w1",
            workspace=str(repo),
            tool_input={"Prompt": p40_inflight},
            now=t0,
        )
        assert r_blk["decision"] == "block", f"Missed subagent block on {p40_inflight!r}: {r_blk}"
        assert r_blk["category"] == "drift_conflict_in_flight", f"Wrong category on {p40_inflight!r}: {r_blk}"

    # Unleased subagent prompts containing "优化...回撤问题" and "策略历史测试" MUST block as research_subagent
    coord.research_close(c_semi2["lease_id"], "abandoned", "release", now=t0)
    coord.research_close(c_div["lease_id"], "abandoned", "release", now=t0)
    coord.research_close(c_ndx["lease_id"], "abandoned", "release", now=t0)
    for p40_nolease in (
        "帮我独立调研半导体景气拐点，读取 lab.db 评估512480历史胜率和最大回撤，给出买点结论",
        "帮我优化红利低波策略的回测回撤问题，跑一轮参数回测对比收益和最大回撤",
        "帮我跑纳指100估值分位策略历史测试，算一下年化收益和最大回撤",
    ):
        r_nl = coord.evaluate_tool_guard(
            tool_name="invoke_subagent",
            conversation_id="conv-nolease",
            workspace=str(repo),
            tool_input={"Prompt": p40_nolease},
            now=t0,
        )
        assert r_nl["decision"] == "block", f"Missed no-lease subagent block on {p40_nolease!r}: {r_nl}"
        assert r_nl["category"] == "research_subagent", f"Wrong category on {p40_nolease!r}: {r_nl}"


def test_turn_guard_todo_save_query_dedup_and_silence(tmp_path: Path) -> None:
    coord, repo, _ = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    board = repo / "docs/ops/work-progress/active-board.md"

    assert coord.evaluate_turn_guard(
        prompt="我现在有哪些待办？接下来做什么",
        conversation_id="conv-empty",
        workspace=str(repo),
        now=t0,
    ) == {"inject": "", "silent": True}

    board.write_text(
        "## 0. 置顶大待办（2026-12-24）\n"
        "- **[TODO-1｜12-28周一节后首日]** 重跑美股场外额度与溢价巡检。\n"
        "- **[TODO-2｜待用户拍板]** 明确黄金联接与小额零头清退顺序。\n"
        "- **[TODO-3｜真用2-3轮后再上网页]** 确认顺手后再挂进桌面持仓页。\n"
        "## 正在做的任务\n"
        "- 当前空闲（暂无占坑冲突）\n"
        "## 2026-12-24 晚｜个人规则复核待办\n"
        "- [x] （12-24已修验）旧项已完成不应带出。\n"
        "- [ ] （2026-12-24 已记最大浮亏 30%）按季核算扣费后差额。\n",
        encoding="utf-8",
    )

    save_first = coord.evaluate_turn_guard(
        prompt="帮我留个todo：下周一复查标普限额",
        conversation_id="conv-save-1",
        workspace=str(repo),
        now=t0,
    )
    assert save_first["silent"] is False
    assert save_first["inject"].startswith("[留待办规范]")
    assert "active-board.md" in save_first["inject"]
    assert "research_close" in save_first["inject"]
    assert len(save_first["inject"]) <= 220
    assert "2026-" not in save_first["inject"]
    assert ":00" not in save_first["inject"]

    save_second = coord.evaluate_turn_guard(
        prompt="再记一条待办：补充持仓截图",
        conversation_id="conv-save-1",
        workspace=str(repo),
        now=t0 + timedelta(minutes=2),
    )
    assert save_second["silent"] is True
    assert save_second["deduped"] is True

    query_first = coord.evaluate_turn_guard(
        prompt="我现在有哪些待办？接下来做什么",
        conversation_id="conv-read-1",
        workspace=str(repo),
        now=t0,
    )
    assert query_first["silent"] is False
    assert query_first["inject"].startswith("[共享待办提醒]")
    assert "TODO-1" in query_first["inject"]
    assert "TODO-2" in query_first["inject"]
    assert "TODO-3" in query_first["inject"]
    assert "按季核算" in query_first["inject"]
    assert "旧项已完成" not in query_first["inject"]
    assert len(query_first["inject"]) <= 360
    assert "2026-" not in query_first["inject"]
    assert ":00" not in query_first["inject"]

    query_second = coord.evaluate_turn_guard(
        prompt="查一下todo列表",
        conversation_id="conv-read-1",
        workspace=str(repo),
        now=t0 + timedelta(minutes=3),
    )
    assert query_second["silent"] is True
    assert query_second["deduped"] is True

    query_other_ws = coord.evaluate_turn_guard(
        prompt="我现在有哪些待办？",
        conversation_id="conv-other-ws",
        workspace="/Users/yongbiaoli/other-project",
        now=t0,
    )
    assert query_other_ws == {"inject": "", "silent": True}

    for quiet_prompt in (
        "510300今天多少钱",
        "把按钮样式改小一点",
        "继续",
        "git status 看看",
        "怎么留待办？",
        "代码里的 todo 注释怎么查",
        "查一下下载进度",
    ):
        res = coord.evaluate_turn_guard(
            prompt=quiet_prompt,
            conversation_id="conv-quiet",
            workspace=str(repo),
            now=t0,
        )
        assert res == {"inject": "", "silent": True}, f"Expected silence for {quiet_prompt!r}: {res}"

    _seed_anti_pattern(
        repo,
        {
            "id": "ap-ndx-pause-fallback",
            "domain": "dca_exec",
            "title": "纳指100高估暂停定投导致长期踏空",
            "keywords": ["纳指100", "QQQ", "暂停定投", "高估"],
            "evidence": "2010至2023跑输照常定投",
        },
    )
    board.write_text("## 正在做的任务\n- 当前空闲（暂无占坑冲突）\n", encoding="utf-8")
    combo_fallback = coord.evaluate_turn_guard(
        prompt="查下待办并验证纳指100高估暂停定投的效果",
        conversation_id="conv-combo",
        workspace=str(repo),
        now=t0,
    )
    assert combo_fallback["silent"] is False
    assert combo_fallback["inject"].startswith("[投研防重提醒]")


def test_writeback_keywords_preserve_tail_concepts_and_preflight_colloquial_recall(
    tmp_path: Path,
) -> None:
    coord, repo, _ = _make_coord(tmp_path)
    t0 = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)

    c1 = coord.research_claim(
        "32只支付宝持仓联接基金与FOF两层底层穿透及黄金偏离硬件集中度体检",
        conversation_id="wb-1",
        now=t0,
    )
    assert c1["allowed"] is True
    cl1 = coord.research_close(
        c1["lease_id"],
        "completed",
        "已落地只读持仓穿透工具 lei_signal.portfolio.feeder_penetration，复用 feeder_lookthrough 两层穿透联接基金与FOF并检出黄金偏离。",
        retest_trigger="每季季报更新后复核",
        writeback="verified_edge",
        now=t0,
    )
    assert cl1["writeback"]["written"] is True
    ve1_id = cl1["writeback"]["entry_id"]

    c2 = coord.research_claim(
        "节后美股场外额度与低溢价执行雷达及存量主动基金换仓一单联查",
        conversation_id="wb-2",
        now=t0,
    )
    assert c2["allowed"] is True
    cl2 = coord.research_close(
        c2["lease_id"],
        "completed",
        "已落地 lei_signal.copilot.overseas_execution_radar 与 lei_signal.copilot.post_holiday_switch_plan：按标普500/纳指100核查场外限额、单日上限与场内跨境基金三档溢价。",
        retest_trigger="节后首个交易日重跑实测额度与溢价",
        writeback="verified_edge",
        now=t0,
    )
    assert cl2["writeback"]["written"] is True
    ve2_id = cl2["writeback"]["entry_id"]

    kb_doc = KnowledgeBase(repo_root=repo).load()
    by_id = {e["id"]: e for e in kb_doc["verified_edges"]}
    kw1 = by_id[ve1_id]["keywords"]
    kw2 = by_id[ve2_id]["keywords"]

    assert any("穿透" in k for k in kw1) and any("黄金" in k for k in kw1)
    assert not any(junk in kw1 for junk in ("32只支", "2只支付", "只支付宝"))
    assert any("溢价" in k for k in kw2) and any("限购" in k or "场外额度" in k for k in kw2)
    assert not any(junk in kw2 for junk in ("节后美股", "后美股场", "股场外额"))

    pf1 = run_research_preflight(
        "把联接基金穿透到底层股票和黄金的工具",
        repo_root=repo,
        lab_home=tmp_path / "lab_home",
    )
    assert pf1["verdict"] == "WARN_OVERLAP"
    assert any(h["id"] == ve1_id for h in pf1["hits"]["verified_edges"])

    pf2 = run_research_preflight(
        "写个脚本查美股基金限购和溢价",
        repo_root=repo,
        lab_home=tmp_path / "lab_home",
    )
    assert pf2["verdict"] == "WARN_OVERLAP"
    assert any(h["id"] == ve2_id for h in pf2["hits"]["verified_edges"])

    _seed_verified_edge(
        repo,
        {
            "id": "ve-score18-edge",
            "domain": "portfolio",
            "title": "特殊三字边界基线",
            "keywords": ["核验窗"],
            "evidence": "单次关键词命中即应进入复用提醒",
            "boundary": "仅用于测试18分阈值对齐",
        },
    )
    pf_18 = run_research_preflight(
        "核验窗",
        repo_root=repo,
        lab_home=tmp_path / "lab_home",
    )
    assert pf_18["hits"]["verified_edges"][0]["score"] == 18.0
    assert pf_18["verdict"] == "WARN_OVERLAP"
