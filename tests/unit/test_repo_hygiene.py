from __future__ import annotations

import importlib.util
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
MODULE_PATH = REPO / "scripts" / "check_repo_hygiene.py"
SPEC = importlib.util.spec_from_file_location("check_repo_hygiene", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
HYGIENE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HYGIENE)


def test_project_level_codex_skills_are_allowed_at_repo_root(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    problems: list[str] = []

    HYGIENE.check_layer(
        tmp_path,
        HYGIENE.ROOT_KEEP_FILES,
        HYGIENE.ROOT_KEEP_DIRS,
        "仓库根层",
        problems,
    )

    assert problems == []


def test_unknown_repo_root_directory_is_still_rejected(tmp_path: Path) -> None:
    (tmp_path / ".unknown-tool").mkdir()
    problems: list[str] = []

    HYGIENE.check_layer(
        tmp_path,
        HYGIENE.ROOT_KEEP_FILES,
        HYGIENE.ROOT_KEEP_DIRS,
        "仓库根层",
        problems,
    )

    assert problems == [
        "[仓库根层] 多出目录: .unknown-tool/（白名单外，归档或删除）"
    ]


def test_workspace_governance_passes_for_clean_single_main_repo(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("/.codex/\n", encoding="utf-8")
    problems: list[str] = []

    HYGIENE.check_workspace_governance(
        tmp_path,
        problems,
        worktrees=[str(tmp_path)],
        local_branches=["main"],
    )

    assert problems == []


def test_workspace_governance_rejects_nested_codex_extra_worktrees_and_branch_sprawl(
    tmp_path: Path,
) -> None:
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".gitignore").write_text(".workbuddy/\n", encoding="utf-8")
    problems: list[str] = []

    HYGIENE.check_workspace_governance(
        tmp_path,
        problems,
        worktrees=[str(tmp_path), "/tmp/extra-worktree"],
        local_branches=["main", "b1", "b2", "b3", "b4", "b5"],
    )

    assert len(problems) == 4
    assert any(".codex/" in p for p in problems)
    assert any("忽略项 /.codex/" in p for p in problems)
    assert any("多余的分身工作区" in p for p in problems)
    assert any("本地分支过多" in p for p in problems)


def test_agent_rules_health_passes_for_slim_agents_md_and_rejects_bloat(tmp_path: Path) -> None:
    agents_file = tmp_path / "AGENTS.md"
    agents_file.write_text("清爽自然汇报\n零工程流水铁律\n防过拟合\n", encoding="utf-8")
    ok_problems: list[str] = []
    HYGIENE.check_agent_rules_health(tmp_path, ok_problems)
    assert ok_problems == []

    agents_file.write_text("a" * (HYGIENE.MAX_AGENTS_MD_BYTES + 100), encoding="utf-8")
    bad_problems: list[str] = []
    HYGIENE.check_agent_rules_health(tmp_path, bad_problems)
    assert any("超长会被工具静默截断" in p for p in bad_problems)
    assert any("零工程流水铁律" in p for p in bad_problems)
    assert any("防过拟合" in p for p in bad_problems)


def test_new_experiment_anti_overfit_gate_enforces_split_and_risk_after_cutoff(
    tmp_path: Path,
) -> None:
    exp_dir = tmp_path / "docs" / "experiments"
    exp_dir.mkdir(parents=True)

    # 生效日之前的历史封存报告不误伤
    (exp_dir / "legacy-demo-2026-11-20.md").write_text("# 历史报告\n收益很好。\n", encoding="utf-8")

    # 生效日及之后缺分集隔离与风险短板的新报告必须拦截
    (exp_dir / "bad-new-2026-11-27.md").write_text("# 新策略\n回测涨了很多。\n", encoding="utf-8")

    # 生效日及之后同时说明分集/闭卷隔离与风险短板的新报告应放行
    (exp_dir / "good-new-2026-11-27.md").write_text(
        "# 新策略\n严格区分开发集、验证集与闭卷集；主要风险是震荡市跑输且存在失效边界。\n",
        encoding="utf-8",
    )

    problems: list[str] = []
    HYGIENE.check_new_experiment_anti_overfit(tmp_path, problems, cutoff_date="2026-11-27")

    assert len(problems) == 2
    assert all("bad-new-2026-11-27.md" in p for p in problems)
    assert any("分集" in p for p in problems)
    assert any("风险边界" in p for p in problems)
