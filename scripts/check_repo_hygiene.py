#!/usr/bin/env python3
"""仓库归置与工作区卫生自检：任务结案前跑一次，非零退出即有放错位置或违规堆积的内容。

对应 AGENTS.md「文件归置规约」与「工作区与分支卫生铁律（2026-11-24）」。检查项：

1. 仓库根层白名单（新文件不落根层，且禁止项目内创建 .codex/）；
2. scripts/ 根层白名单（一次性脚本进 archive/ 或实验 raw/）；
3. docs/ 根层白名单（过程文档进 archive/handoffs-plans/ 等）；
4. tests/ 根层只允许 __init__.py 与标准子目录（夹具进 fixtures/）；
5. configs/ 与 docs/experiments 关键数据文件必须被 git 跟踪；
6. 工作区与分支卫生硬防线：无多余分身工作区、本地分支不超过上限、`.gitignore` 保持忽略 `/.codex/`。

用法：python3 scripts/check_repo_hygiene.py [--quiet] [--workbench-evidence]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

#: 仓库根层白名单（文件）。工具配置目录（.streamlit 等）单独列。
ROOT_KEEP_FILES = {
    # ".git"（文件）= git worktree 指针（本工作区形态），与目录形态一并放行
    ".DS_Store", ".env", ".env.example", ".git", ".gitignore", ".ignore", ".rgignore", ".plan.md",
    "AGENTS.md", "CLAUDE.md", "README.md", "pyproject.toml",
    "project.config.json", "project.private.config.json",
}
ROOT_KEEP_DIRS = {
    # 本机研究依赖缓存：.gitignore 的 data_cache/；读取依据见
    # docs/experiments/raw/external-multiple-comparison-2026-10-02/independent_core_check.py
    "data_cache",
    ".git", ".agents", ".streamlit",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".biao",
    "configs", "data", "docs", "logs", "miniapp", "scripts", "src", "tests", "web",
}

#: scripts/ 根层白名单：生产脚本（launchd 引用）、研究工具链（契约/测试引用）、
#: backfill 运维工具、安装/控制脚本。2026-09-16 治理时按引用闭包核定。
SCRIPTS_KEEP = {
    "restore_strategy_history_display.py",
    "backfill_a_share_klines.py", "backfill_bars_history.py",
    "backfill_breadth_full.py", "backfill_csi300_breadth.py",
    "backfill_nonpositive_retry.py", "backfill_sp500_breadth.py",
    "backfill_tencent_paged.py", "backfill_tencent_windows.py",
    "backfill_timing_data.py", "biao-ctl.sh", "breadth_data.py",
    "build_module_winrate.py", "check_archive_candidates.py", "check_factor_unit_readiness.py",
    "check_module_e_signals.py", "check_research_input.py",
    "copilot_daily.py", "copilot_weekly.py", "daily_nag.py", "daily_scan.py",
    "export_flagship_data.py", "fetch_sentiment_weekly.py",
    "install_app_autostart.sh", "install_launchd.sh", "intraday_check.py",
    "lei_coord_hook.py", "lei_coord_mcp_bridge.py",
    "paper_account.py", "precompute_a_share_ma.py", "precompute_daily_brief.py",
    "precompute_factor_panel.py", "precompute_newsfeed.py",
    "precompute_sector_trend.py", "precompute_us_sector_breadth.py",
    "prepare_momentum_qualified_inputs.py", "refresh_fund_screener_cache.py",
    "refresh_market_observation_history.py",
    "refresh_timing_matrix.py",
    "retail_mania_backtest.py", "run_b1_dual_ma_description.py",
    "run_breadth_overlay.py", "run_factor_evidence_reliability.py",
    "run_factor_lab.py", "run_factor_library_v0.py", "run_final_form_v2.py",
    "run_full_stack_sim.py", "run_momentum_research_prototype.py",
    "run_portfolio_split.py", "run_research_data_snapshot.py",
    "run_siphon_detector.py", "run_symbol_tilt.py", "seed_portfolio.py",
    # 2026-09-01 事故后恢复的组合实验脚本（run_bform_mini/global 为
    # 字节码重建并经归档结果验证，其余三个恢复自悬空 blob；根层副本供
    # export_flagship_data 等依赖 import，legacy_recovery/ 留档）
    "run_ashare_axes.py", "run_bform_dynamic.py", "run_bform_mini.py",
    "run_bform_global.py", "run_m5_walkforward.py",
    "sentiment_journal.py", "signal_scan.py", "start_backend.sh",
    "start_feishu_tunnel.sh", "start_frontend.sh", "timing_daily.sh",
    "timing_scorecard.py", "update_portfolio_funds.py",
    "verify_research_definitions.py", "watch_check.py",
    # 本脚本自身
    "check_repo_hygiene.py",
    # 生产 plist 的活日志输出（gitignore 覆盖，仅本机存在）
    "precompute_a_share_ma.log", "precompute_a_share_ma.err",
}
SCRIPTS_KEEP_DIRS = {
    "__pycache__",  # 含源码遗失脚本的恢复线索，勿动（见 legacy_recovery/README.md）
    "archive", "git-hooks", "launchd", "legacy_recovery", "logs", "round5_repro", "sync",
    "agents",  # 子代理工作区（验收后删除）
}

#: docs/ 根层白名单：被 RESEARCH_GLOBS / registry.json / AGENTS.md 消费的权威文档。
DOCS_KEEP = {
    "README.md",
    "trading-spec-v1.md", "trading-spec-audit.md",
    "research-playbook.md", "research-overview.md",
    "research-round5-cross-market.md", "research-round6-semantics.md",
    "research-round7-integration.md", "research-sentiment-us.md",
    "research-ma-deviation-us.md", "research-momentum-and-system-integration.md",
    "research-factor-backtest.md",
    "system-architecture-and-decisions-2026-09-04.md",
    "next-steps-master-plan-2026-09-02.md",
    "plan-sector-trend-page.md",       # AGENTS.md 引用
    "plan-agent-superentry-v1.md",     # copilot/sentiment.py 注释锚定
}
DOCS_KEEP_DIRS = {
    "progress",  # 2026-10-03 用户明确要求的持续任务进展。
    "archive", "artifacts", "experiments", "literature-learning", "okr",
    "ops", "prompts", "reports", "research", "superpowers", "timing-sweep",
}

#: docs/ops/ 根层权威手册白名单（2026-12-01 启用：一次性交接/审计杂项一律进 archive-oneoff-* 或 docs/archive/handoffs-plans/）
DOCS_OPS_KEEP_FILES = {
    "LIVE-ENTRY-MAP.md",
    "acquired-data-catalog.json",
    "acquired-data-catalog.md",
    "agent-answer-style.md",
    "agent-workflow.md",
    "bar-completeness-contract.md",
    "codex-storage-management.md",
    "colab-compute-guide.md",
    "decision-ledger.v1.json",
    "gpt-system-integration.md",
    "job-ledger-diagnosis-2026-09-19.md",
    "macd-reading-rule.md",
    "portfolio-chat-briefing.md",
    "project-rules-reference.md",
    "repository-housekeeping-2026-10-03.md",
    "research-output-storage.md",
    "system-notifications.md",
    "运维手册.md",
}

TESTS_KEEP_FILES = {"__init__.py", "conftest.py"}
TESTS_KEEP_DIRS = {
    "__pycache__", "fixtures", "golden", "integration", "no_lookahead", "unit",
}

#: 被 src/ 代码按默认路径读取、必须入库的配置与数据文件。
MUST_TRACK = [
    "configs/rules.v2.yaml",
    "configs/newsfeed.json",
    "configs/dca_evidence.json",
    "configs/semantic_states.v1.json",
    "configs/sentiment_evidence.json",
    "docs/experiments/registry.json",
    "docs/experiments/experience.json",
    "docs/experiments/module_winrate.json",
    "docs/research/definitions.v1.json",
]


MAX_LOCAL_BRANCHES = 5
REQUIRED_GITIGNORE_ENTRIES = ("/.codex/",)
#: 规矩文件体积红线（2026-12-01 收紧至 10 KB，防注意力稀释与截断）
MAX_AGENTS_MD_BYTES = 10_240
#: 共享热进度板红线（10 KB 硬红线，目标 ≤6 KB 一屏看完，已完结条目按月归档）
MAX_ACTIVE_BOARD_BYTES = 10_240
MAX_WORK_PROGRESS_ROOT_MD = 12
MAX_PROJECT_SKILLS = 12
#: 现役源码单文件体积红线（2026-12-01 启用：新文件超过 75 KB 强制拆分，历史大文件按冻顶红线控制不再无序膨胀）
MAX_NEW_CODE_FILE_BYTES = 75_000
LEGACY_LARGE_CODE_CEILINGS: dict[str, int] = {
    "src/lei_signal/api/routes/agent.py": 215_000,
    "src/lei_signal/research/workflow.py": 150_000,
    "src/lei_signal/fundamentals/active_fund_doctor.py": 125_000,
    "src/lei_signal/api/routes/symbols.py": 120_000,
    "src/lei_signal/storage/sqlite_store.py": 120_000,
    "src/lei_signal/market_context/verified_macro_signals.py": 125_000,
    "web/src/pages/FundamentalsPage.tsx": 125_000,
    "src/lei_signal/copilot/active_review.py": 125_000,
    "web/src/components/market-style/breadthRegimeScreener.ts": 115_000,
    "src/lei_signal/copilot/signal_conflict_audit.py": 135_000,
    "src/lei_signal/copilot/opportunity_review.py": 115_000,
    "web/src/types.ts": 110_000,
    "src/lei_signal/fundamentals/sources.py": 110_000,
    "web/src/components/HomeEnvironmentStrip.tsx": 115_000,
    "web/src/components/KlineChart.tsx": 110_000,
    "web/src/data/flagshipCombos.ts": 105_000,
    "src/lei_signal/fundamentals/index_fund_selector.py": 100_000,
    "src/lei_signal/research/data_quality.py": 95_000,
    "src/lei_signal/research/question_contract.py": 95_000,
    "src/lei_signal/market_context/sector_trend.py": 95_000,
}
RETIRED_AI_DOTDIRS = (".codex", ".claude", ".superpowers", ".workbuddy", ".zcode")
REQUIRED_AGENTS_MD_MARKERS = ("零工程流水铁律", "清爽自然汇报", "防过拟合")
#: 新实验报告防过拟合硬门禁生效日（仅拦截此后新建的策略/择时/选品实验报告，不误伤历史封存归档）
ANTI_OVERFIT_REPORT_CUTOFF = "2026-11-27"
#: 新实验报告防重复研究闭环硬门禁生效日（要求同步登记总簿、回写反例/经验库并注明开题去重核对）
RESEARCH_DEDUP_REPORT_CUTOFF = "2026-11-30"
#: 量化策略研究与验收规范 v1.0 硬门禁生效日（要求写清四档结论、数据时点/执行口径及对照基准）
RESEARCH_STANDARD_V1_CUTOFF = "2026-12-01"
_SPLIT_MARKERS = ("开发集", "开发期", "验证集", "验证期", "闭卷", "样本外", "滚动盲考", "前瞻", "前向")
_RISK_MARKERS = ("风险", "短板", "局限", "反例", "失效", "跑输", "代价")
_DEDUP_MARKERS = ("查重", "去重", "未重复", "不重复", "反例库", "避坑", "差异说明", "preflight")
_VERDICT_V1_MARKERS = ("回测无效", "未达到目标", "未达标", "证据不足", "达到当前验证要求", "淘汰", "通过")
_TIME_EXEC_V1_MARKERS = ("可得时间", "公开日", "次日", "滞后", "成交", "费率", "成本", "四时间链")
_BENCH_INC_V1_MARKERS = ("对照", "基准", "增量", "未测")


def _git_tracked_files() -> set[str]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout
    return {line for line in out.splitlines() if line}


def _git_worktrees(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [
        line.split(" ", 1)[1].strip()
        for line in out.splitlines()
        if line.startswith("worktree ")
    ]


def _git_local_branches(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname:short)", "refs/heads"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def check_workspace_governance(
    repo: Path,
    problems: list[str],
    *,
    worktrees: list[str] | None = None,
    local_branches: list[str] | None = None,
    max_local_branches: int = MAX_LOCAL_BRANCHES,
) -> None:
    """检查工作区与分支卫生红线（2026-11-24 治理后启用）。"""
    nested_codex = repo / ".codex"
    if nested_codex.exists():
        problems.append(
            "[工作区治理] 禁止在项目目录内保留 .codex/（容易堆积旧代码副本误导 AI），请移到项目目录之外并清理"
        )

    gitignore_path = repo / ".gitignore"
    if gitignore_path.is_file():
        gitignore_lines = {
            line.strip() for line in gitignore_path.read_text(encoding="utf-8").splitlines()
        }
        for entry in REQUIRED_GITIGNORE_ENTRIES:
            if entry not in gitignore_lines:
                problems.append(
                    f"[工作区治理] .gitignore 缺少必需的忽略项 {entry}，请补回防止临时分身目录入库"
                )

    wt_list = _git_worktrees(repo) if worktrees is None else list(worktrees)
    if len(wt_list) > 1:
        extra = [p for p in wt_list if Path(p).resolve() != repo.resolve()]
        preview = "、".join(extra[:3]) + (f" 等共 {len(extra)} 个" if len(extra) > 3 else "")
        problems.append(
            f"[工作区治理] 发现多余的分身工作区（当前共 {len(wt_list)} 个，正常应只留主目录 1 个）：{preview}"
        )

    br_list = _git_local_branches(repo) if local_branches is None else list(local_branches)
    if len(br_list) > max_local_branches:
        problems.append(
            f"[工作区治理] 本地分支过多（当前 {len(br_list)} 个，上限 {max_local_branches} 个），请合并到 main 后清理过时临时分支"
        )


def check_agent_rules_health(
    repo: Path,
    problems: list[str],
    *,
    max_bytes: int = MAX_AGENTS_MD_BYTES,
) -> None:
    """检查项目顶层 AI 规矩是否超长截断或遗失核心沟通铁律。"""
    agents_path = repo / "AGENTS.md"
    if not agents_path.is_file():
        problems.append("[AI规矩健康] 缺少根层 AGENTS.md，请恢复项目级约束文件")
        return
    raw = agents_path.read_bytes()
    if len(raw) > max_bytes:
        problems.append(
            f"[AI规矩健康] AGENTS.md 体积达 {len(raw)} 字节（红线 {max_bytes} 字节），"
            "超长会被工具静默截断，请把低频细则迁入 docs/ops/project-rules-reference.md"
        )
    text = raw.decode("utf-8", errors="replace")
    for marker in REQUIRED_AGENTS_MD_MARKERS:
        if marker not in text:
            problems.append(
                f"[AI规矩健康] AGENTS.md 缺少核心约束标记「{marker}」，请补回顶部沟通铁律"
            )


def check_entropy_guardrails(
    repo: Path,
    problems: list[str],
    *,
    max_board_bytes: int = MAX_ACTIVE_BOARD_BYTES,
    max_wp_root_md: int = MAX_WORK_PROGRESS_ROOT_MD,
    max_project_skills: int = MAX_PROJECT_SKILLS,
) -> None:
    """长期防膨胀门禁（2026-12-01 启用）：防进度板膨胀、防废弃 AI 目录回流、防检索屏蔽缺失与技能失控。"""
    for dname in RETIRED_AI_DOTDIRS:
        if dname == ".codex":
            continue  # 已由 check_workspace_governance 单独报错，避免重复
        if (repo / dname).exists():
            problems.append(
                f"[防膨胀门禁] 项目根层出现已退出的 AI 目录 {dname}/，请移出项目避免干扰双主力"
            )

    if not (repo / ".rgignore").is_file() or not (repo / ".ignore").is_file():
        problems.append("[防膨胀门禁] 缺少根层 .ignore / .rgignore，AI 搜代码会重新扫进海量历史归档与测试样本")

    if not (repo / "docs" / "ops" / "LIVE-ENTRY-MAP.md").is_file():
        problems.append("[防膨胀门禁] 缺少 docs/ops/LIVE-ENTRY-MAP.md（唯一活入口与冻区地图）")

    ops_dir = repo / "docs" / "ops"
    if ops_dir.is_dir():
        for entry in sorted(ops_dir.iterdir()):
            if entry.is_file() and entry.name != ".DS_Store" and entry.name not in DOCS_OPS_KEEP_FILES:
                problems.append(
                    f"[防膨胀门禁] docs/ops/ 根层多出非白名单杂项文件: {entry.name}（一次性交接/审计请放 docs/archive/handoffs-plans/ 或 docs/ops/archive-oneoff-*/）"
                )

    board = repo / "docs" / "ops" / "work-progress" / "active-board.md"
    if board.is_file():
        bsz = board.stat().st_size
        if bsz > max_board_bytes:
            problems.append(
                f"[防膨胀门禁] active-board.md 已涨至 {bsz} 字节（红线 {max_board_bytes} 字节），请把已完结明细折进 archive-YYYY-MM/"
            )

    wp_dir = repo / "docs" / "ops" / "work-progress"
    if wp_dir.is_dir():
        root_mds = [p for p in wp_dir.iterdir() if p.is_file() and p.suffix == ".md"]
        if len(root_mds) > max_wp_root_md:
            problems.append(
                f"[防膨胀门禁] docs/ops/work-progress/ 根层堆积 {len(root_mds)} 份文档（上限 {max_wp_root_md}），请将历史进度按月归档"
            )

    skills_dir = repo / ".agents" / "skills"
    if skills_dir.is_dir():
        active_skills = [p for p in skills_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]
        if len(active_skills) > max_project_skills:
            problems.append(
                f"[防膨胀门禁] 项目现役技能达 {len(active_skills)} 个（上限 {max_project_skills}），请将停用技能移入 ~/.agents/skills-cold-archive/"
            )
        for sd in active_skills:
            sk = sd / "SKILL.md"
            if not sk.is_file() or sk.stat().st_size == 0:
                problems.append(f"[防膨胀门禁] 项目技能 {sd.name} 缺少有效 SKILL.md（空壳技能）")


def check_code_file_bloat(
    repo: Path,
    problems: list[str],
    *,
    max_new_bytes: int = MAX_NEW_CODE_FILE_BYTES,
    legacy_ceilings: dict[str, int] | None = None,
) -> None:
    """防源码单文件无序膨胀门禁：新文件严禁超过 75 KB，既有大文件按冻顶红线只拆不叠。"""
    ceilings = LEGACY_LARGE_CODE_CEILINGS if legacy_ceilings is None else legacy_ceilings
    for rel_base in ("src/lei_signal", "web/src"):
        base = repo / rel_base
        if not base.is_dir():
            continue
        for fp in base.rglob("*"):
            if not fp.is_file() or "__pycache__" in fp.parts:
                continue
            if fp.suffix not in {".py", ".ts", ".tsx"}:
                continue
            rel = fp.relative_to(repo).as_posix()
            if rel.startswith("src/lei_signal/ui/"):
                continue
            sz = fp.stat().st_size
            cap = ceilings.get(rel, max_new_bytes)
            if sz > cap:
                kind = "既有大文件突破冻顶" if rel in ceilings else "新源码文件超红线"
                problems.append(
                    f"[代码防膨胀] {kind}: {rel} ({sz // 1024} KB > 上限 {cap // 1024} KB)，请按职责拆分独立模块再挂载"
                )


def check_new_experiment_anti_overfit(
    repo: Path,
    problems: list[str],
    *,
    cutoff_date: str = ANTI_OVERFIT_REPORT_CUTOFF,
    dedup_cutoff_date: str = RESEARCH_DEDUP_REPORT_CUTOFF,
) -> None:
    """检查新建实验报告的防过拟合说明与防重复研究闭环（登记总簿 + 回写反例/经验库 + 去重核对）。"""
    import json
    import re

    exp_dir = repo / "docs" / "experiments"
    if not exp_dir.is_dir():
        return

    reg_entries: dict[str, object] = {}
    reg_path = exp_dir / "registry.json"
    if reg_path.is_file():
        try:
            reg_entries = json.loads(reg_path.read_text(encoding="utf-8")).get("entries") or {}
        except (OSError, ValueError):
            reg_entries = {}

    kb_blob = ""
    kb_reports: set[str] = set()
    kb_path = repo / "docs" / "research" / "strategy-lab-knowledge.v1.json"
    if kb_path.is_file():
        try:
            kb_blob = kb_path.read_text(encoding="utf-8")
            kb_doc = json.loads(kb_blob)
            for bucket in ("anti_patterns", "verified_edges"):
                for item in kb_doc.get(bucket, []):
                    rp = str(item.get("report") or "").strip()
                    if rp:
                        kb_reports.add(rp)
        except (OSError, ValueError):
            kb_blob = ""

    date_re = re.compile(r"(\d{4}-\d{2}-\d{2})\.md$")
    for md in sorted(exp_dir.glob("*.md")):
        m = date_re.search(md.name)
        if not m or m.group(1) < cutoff_date:
            continue
        r_date = m.group(1)
        rel_path = f"docs/experiments/{md.name}"
        text = md.read_text(encoding="utf-8", errors="replace")
        if not any(tok in text for tok in _SPLIT_MARKERS):
            problems.append(
                f"[防过拟合门禁] 新报告 {md.name} 缺少开发/验证/闭卷分集或样本外隔离说明"
            )
        if not any(tok in text for tok in _RISK_MARKERS):
            problems.append(
                f"[防过拟合门禁] 新报告 {md.name} 缺少风险边界、反例或跑输短板说明"
            )
        if r_date >= dedup_cutoff_date:
            if rel_path not in reg_entries:
                problems.append(
                    f"[防重复门禁] 新报告 {md.name} 尚未登记到 docs/experiments/registry.json，请同步登记防遗漏"
                )
            if rel_path not in kb_reports and md.name not in kb_blob:
                problems.append(
                    f"[防重复门禁] 新报告 {md.name} 尚未回写到 docs/research/strategy-lab-knowledge.v1.json（反例或已证实经验库），请结案同步回写防重复研究"
                )
            if not any(tok in text for tok in _DEDUP_MARKERS):
                problems.append(
                    f"[防重复门禁] 新报告 {md.name} 缺少开题查重/去重核对说明，请先跑开题防重安检并写明与旧研究的差异"
                )
        if r_date >= RESEARCH_STANDARD_V1_CUTOFF:
            if not any(tok in text for tok in _VERDICT_V1_MARKERS):
                problems.append(
                    f"[研究规范v1.0] 新报告 {md.name} 缺少四档验收结论（回测无效/未达到目标/证据不足/达到当前验证要求）"
                )
            if not any(tok in text for tok in _TIME_EXEC_V1_MARKERS):
                problems.append(
                    f"[研究规范v1.0] 新报告 {md.name} 缺少数据时点（四时间链/滞后）与交易成本执行口径说明"
                )
            if not any(tok in text for tok in _BENCH_INC_V1_MARKERS):
                problems.append(
                    f"[研究规范v1.0] 新报告 {md.name} 缺少公平对照基准与组合增量说明（未测须明写「未测」）"
                )


def check_layer(base: Path, keep_files: set[str], keep_dirs: set[str], label: str,
                problems: list[str]) -> None:
    if not base.is_dir():
        return
    for entry in sorted(base.iterdir()):
        name = entry.name
        # 系统垃圾与本机密钥备份（.DS_Store、.env.bak.* 等）不按白名单报
        if name == ".DS_Store" or (base == REPO and name.startswith(".env")):
            continue
        if entry.is_dir():
            if name not in keep_dirs:
                problems.append(f"[{label}] 多出目录: {name}/（白名单外，归档或删除）")
        elif name not in keep_files:
            hint = ""
            if base.name == "scripts":
                hint = "（一次性脚本放 scripts/archive/ 或实验 raw/，生产脚本先登记再留根层）"
            elif base.name == "docs":
                hint = "（过程文档放 docs/archive/handoffs-plans/，报告放 docs/experiments/）"
            elif base.name == "tests":
                hint = "（夹具放 tests/fixtures/<类别>/）"
            else:
                hint = "（新文件按目录地图进子目录，见 docs/README.md）"
            problems.append(f"[{label}] 多出文件: {name} {hint}")


def check_experience_revisions(repo: Path, problems: list[str]) -> None:
    """Verify the same explicit revision links and report passages used by both readers."""
    sys.path.insert(0, str(repo / "src"))
    try:
        from lei_signal.research.experience_revisions import resolve_experience_entries

        sources = repo / "docs/experiments"
        entries = json.loads((sources / "experience.json").read_text(encoding="utf-8"))["entries"]
        registry = json.loads((sources / "registry.json").read_text(encoding="utf-8"))["entries"]
        resolve_experience_entries(entries, repo_root=repo, registry_entries=registry)
    except (OSError, ImportError, ValueError, KeyError, TypeError) as exc:
        problems.append(f"[研究更正] 无法核对研究版本或复核原文：{exc}")
    finally:
        sys.path.pop(0)


def check_workbench_evidence(repo: Path, problems: list[str]) -> int:
    """Read the same saved research and source checks as the research progress page."""
    sys.path.insert(0, str(repo / "src"))
    try:
        from lei_signal.factor_workbench.catalog_progress import extend_progress
        from lei_signal.factor_workbench.progress import build_progress

        view = extend_progress(repo, build_progress(repo))
        for source in view["sources"]:
            if source["status"] != "verified":
                problems.append(f"[研究进度] 已有研究的依据缺失或变动：{source['path']}")
        historical_changes = 0
        for issue in view["catalog"]["issues"]:
            # Historical catalogs also compare continually updated registries with an old version.
            if issue.startswith("旧研究目录来源已变化："):
                historical_changes += 1
            else:
                problems.append(f"[研究进度] {issue}")
        return historical_changes
    except (OSError, ImportError, ValueError, KeyError, TypeError) as exc:
        problems.append(f"[研究进度] 无法核对已登记资料：{exc}")
        return 0
    finally:
        sys.path.pop(0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quiet", action="store_true", help="只输出违规项数")
    parser.add_argument("--workbench-evidence", action="store_true", help="同时核对研究进度页实际读取的资料")
    args = parser.parse_args()

    problems: list[str] = []

    check_layer(REPO, ROOT_KEEP_FILES, ROOT_KEEP_DIRS, "仓库根层", problems)
    check_layer(REPO / "scripts", SCRIPTS_KEEP, SCRIPTS_KEEP_DIRS, "scripts/ 根层", problems)
    check_layer(REPO / "docs", DOCS_KEEP, DOCS_KEEP_DIRS, "docs/ 根层", problems)
    check_layer(REPO / "tests", TESTS_KEEP_FILES, TESTS_KEEP_DIRS, "tests/ 根层", problems)

    tracked = _git_tracked_files()
    for rel in MUST_TRACK:
        if rel not in tracked:
            problems.append(f"[跟踪] {rel} 未被 git 跟踪但被代码按默认路径依赖")

    check_workspace_governance(REPO, problems)
    check_agent_rules_health(REPO, problems)
    check_entropy_guardrails(REPO, problems)
    check_code_file_bloat(REPO, problems)
    check_new_experiment_anti_overfit(REPO, problems)
    check_experience_revisions(REPO, problems)
    if args.workbench_evidence:
        historical_changes = check_workbench_evidence(REPO, problems)
        if historical_changes and not args.quiet:
            print(f"旧研究目录有 {historical_changes} 份来源与历史版本不同，详见看板的研究进度。")

    if problems:
        print(f"✗ 归置自检发现 {len(problems)} 处违规（规约见 AGENTS.md「工作区与分支卫生铁律」与「文件归置规约」）：")
        for p in problems:
            print(f"  - {p}")
        return 1
    if not args.quiet:
        print("✓ 归置自检通过：根层整洁、关键配置已入库、无多余分身工作区且分支数量达标。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
