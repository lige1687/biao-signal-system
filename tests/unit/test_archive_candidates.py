from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

CHECKER = Path(__file__).resolve().parents[2] / "scripts" / "check_archive_candidates.py"
POLICY = "configs/archive-guard.v1.json"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "config", "user.name", "Archive Guard Test")
    git(tmp_path, "config", "user.email", "archive-guard@example.test")
    git(tmp_path, "config", "core.hooksPath", str(tmp_path / "disabled-hooks"))
    return tmp_path


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def write(repo: Path, path: str, content: str = "fixture\n") -> None:
    destination = repo / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")


def policy(repo: Path, *paths: str) -> None:
    write(repo, POLICY, json.dumps({"version": 1, "protected_paths": paths}))


def commit(repo: Path) -> None:
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "-m", "baseline")


def check(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--repo", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_manual_finds_surviving_tracked_references_without_printing_contents(repo: Path) -> None:
    candidate = "data with spaces/-研究[1].json"
    write(repo, candidate, f"self-reference {candidate}")
    for source in ("README.md", "scripts/load.py", "tests/load_test.py", "configs/list.json"):
        write(repo, source, f"'{candidate}' private-marker")
    git(repo, "add", ".")
    result = check(repo, "--", candidate)
    assert result.returncode == 1
    for source in ("README.md", "scripts/load.py", "tests/load_test.py", "configs/list.json"):
        assert source in result.stdout
    assert "private-marker" not in result.stdout + result.stderr


def test_manual_directory_finds_nested_paths_and_ignores_own_files(repo: Path) -> None:
    write(repo, "inputs/model/raw.csv", "inputs/model/raw.csv")
    write(repo, "inputs/model/README.md", "inputs/model/raw.csv")
    write(repo, "README.md", "Read [raw](./inputs/model/raw.csv#read).")
    git(repo, "add", ".")
    result = check(repo, "--", "inputs/model")
    assert result.returncode == 1
    assert '"README.md"' in result.stdout
    assert '"inputs/model/README.md"' not in result.stdout

    write(repo, "README.md", "inputs/model-old/raw.csv and other/inputs/model/raw.csv")
    result = check(repo, "--", "inputs/model")
    assert result.returncode == 0
    assert "人工复核" in result.stdout


def test_manual_ignores_other_candidates_untracked_and_binary_files(repo: Path) -> None:
    write(repo, "-plan.md", "Reference docs/old.md")
    write(repo, "docs/old.md", "Reference -plan.md")
    write(repo, "README.md", "See ./-plan.md.bak and docs/old.md-new")
    (repo / "blob").write_bytes(b"\x00 docs/old.md")
    git(repo, "add", ".")
    write(repo, "untracked.sh", "docs/old.md")
    result = check(repo, "--", "-plan.md", "docs/old.md")
    assert result.returncode == 0
    assert "人工复核" in result.stdout


@pytest.mark.parametrize("candidate", ["inputs", "inputs/required", "inputs/required/file.csv"])
def test_policy_protects_exact_ancestors_and_descendants(repo: Path, candidate: str) -> None:
    write(repo, "inputs/required/file.csv")
    policy(repo, "inputs/required")
    result = check(repo, "--", candidate)
    assert result.returncode == 1
    assert "保护清单" in result.stdout


def test_protection_stops_before_reference_search_and_displays_chinese_path(repo: Path) -> None:
    candidate = "资料/保护文件.md"
    write(repo, candidate)
    write(repo, "README.md", f"See {candidate}")
    policy(repo, candidate)
    git(repo, "add", ".")
    result = check(repo, "--", candidate)
    assert result.returncode == 1
    assert candidate in result.stdout
    assert '"README.md"' not in result.stdout


@pytest.mark.parametrize(
    "candidate",
    [
        "",
        "/etc/passwd",
        "./file",
        "dir/../file",
        "dir//file",
        "dir/",
        ".git/config",
        "dir\nfile",
        "C:\\file",
    ],
)
def test_unsafe_candidate_reports_input_failure(repo: Path, candidate: str) -> None:
    result = check(repo, "--", candidate)
    assert result.returncode == 2


@pytest.mark.parametrize(
    "definition",
    [
        "not JSON private-policy-marker",
        '{"version":true,"protected_paths":[]}',
        '{"version":1,"protected_paths":["../private-policy-marker"]}',
        '{"version":1,"protected_paths":[null]}',
    ],
)
def test_malformed_policy_fails_closed_without_echoing_content(repo: Path, definition: str) -> None:
    write(repo, POLICY, definition)
    result = check(repo, "--", "docs/old.md")
    assert result.returncode == 2
    assert "private-policy-marker" not in result.stdout + result.stderr


def test_staged_removal_reads_staged_reference_updates_only(repo: Path) -> None:
    write(repo, "docs/old.md")
    write(repo, "README.md", "Keep docs/old.md available")
    commit(repo)
    git(repo, "rm", "--", "docs/old.md")

    write(repo, "README.md", "Unstaged removal of link")
    result = check(repo, "--staged")
    assert result.returncode == 1
    assert "README.md" in result.stdout

    git(repo, "add", "README.md")
    write(repo, "README.md", "Unstaged addition of docs/old.md")
    assert check(repo, "--staged").returncode == 0


def test_staged_checks_all_removals_and_rename_sources(repo: Path) -> None:
    write(repo, "docs/old.md")
    write(repo, "docs/retired.md")
    commit(repo)
    git(repo, "mv", "--", "docs/old.md", "docs/new.md")
    git(repo, "rm", "--", "docs/retired.md")
    write(repo, "docs/new.md", "Legacy link to docs/old.md")
    write(repo, "manifest.json", '{"reference":"docs/retired.md"}')
    git(repo, "add", ".")
    result = check(repo, "--staged")
    assert result.returncode == 1
    assert "docs/new.md" in result.stdout
    assert "manifest.json" in result.stdout


def test_staged_checks_a_directory_only_if_all_its_children_disappear(repo: Path) -> None:
    write(repo, "inputs/model/raw.csv")
    write(repo, "inputs/model/summary.csv")
    write(repo, "README.md", "See inputs/model.")
    commit(repo)
    git(repo, "rm", "--", "inputs/model/raw.csv")
    assert check(repo, "--staged").returncode == 0
    git(repo, "rm", "--", "inputs/model/summary.csv")
    assert check(repo, "--staged").returncode == 1


def test_manual_recognizes_json_unicode_and_shell_space_escapes(repo: Path) -> None:
    candidate = "inputs/研究 report.txt"
    write(repo, candidate)
    write(repo, "manifest.json", json.dumps({"input": candidate}))
    write(repo, "run.sh", "cat inputs/研究\\ report.txt")
    git(repo, "add", ".")
    result = check(repo, "--", candidate)
    assert result.returncode == 1
    assert "manifest.json" in result.stdout
    assert "run.sh" in result.stdout


def test_manual_checks_references_to_members_of_untracked_directories(repo: Path) -> None:
    write(repo, "runtime-only/inputs/local.csv")
    write(repo, ".gitignore", "runtime-only/\n")
    write(repo, "manifest.json", '{"input":"runtime-only/inputs/local.csv"}')
    git(repo, "add", ".")
    result = check(repo, "--", "runtime-only")
    assert result.returncode == 1
    assert "manifest.json" in result.stdout


def test_manual_rejects_missing_paths_and_does_not_follow_symlink_ancestors(repo: Path) -> None:
    outside = repo / "source"
    write(repo, "source/file.md")
    (repo / "alias").symlink_to(outside, target_is_directory=True)
    assert check(repo, "--", "absent").returncode == 2
    assert check(repo, "--", "alias/file.md").returncode == 2
    assert check(repo, "--", "alias").returncode == 0


def test_relative_reference_is_resolved_from_the_referring_files_directory(repo: Path) -> None:
    write(repo, "docs/old.md")
    write(repo, "src/project/tests/deep/test_report.py", "'../../../../docs/old.md'")
    write(repo, "tests/test_report.py", "'../../../../docs/old.md'")
    commit(repo)
    result = check(repo, "--", "docs/old.md")
    assert result.returncode == 1
    assert '"src/project/tests/deep/test_report.py"' in result.stdout
    assert '"tests/test_report.py"' not in result.stdout
    git(repo, "rm", "--", "docs/old.md")
    result = check(repo, "--staged")
    assert result.returncode == 1
    assert '"src/project/tests/deep/test_report.py"' in result.stdout
    assert '"tests/test_report.py"' not in result.stdout


def test_staged_working_tree_and_index_attributes_cannot_hide_text_references(repo: Path) -> None:
    write(repo, "inputs/model.csv")
    write(repo, "README.md", "Use inputs/model.csv")
    commit(repo)
    git(repo, "rm", "--", "inputs/model.csv")
    write(repo, ".gitattributes", "README.md -diff")
    assert check(repo, "--staged").returncode == 1
    git(repo, "add", ".gitattributes")
    assert check(repo, "--staged").returncode == 1


def test_manual_retains_committed_protection_after_worktree_policy_disappears(repo: Path) -> None:
    write(repo, "inputs/model.csv")
    policy(repo, "inputs/model.csv")
    commit(repo)
    git(repo, "rm", "--", POLICY)
    result = check(repo, "--", "inputs/model.csv")
    assert result.returncode == 1
    assert "保护清单" in result.stdout


def test_manual_checks_case_aliases_when_repository_ignores_case(repo: Path) -> None:
    git(repo, "config", "core.ignorecase", "true")
    write(repo, "INPUTS/model.csv")
    policy(repo, "inputs/model.csv")
    result = check(repo, "--", "INPUTS")
    assert result.returncode == 1
    assert "保护清单" in result.stdout


@pytest.mark.parametrize("policy_action", ["delete", "weaken", "introduce", "dirty-weaken"])
def test_staged_uses_both_committed_and_index_policy(repo: Path, policy_action: str) -> None:
    write(repo, "inputs/model.csv")
    if policy_action != "introduce":
        policy(repo, "inputs/model.csv")
    commit(repo)
    git(repo, "rm", "--", "inputs/model.csv")
    if policy_action == "delete":
        git(repo, "rm", "--", POLICY)
    elif policy_action == "weaken":
        policy(repo)
        git(repo, "add", POLICY)
    elif policy_action == "introduce":
        policy(repo, "inputs/model.csv")
        git(repo, "add", POLICY)
    else:
        policy(repo)
    result = check(repo, "--staged")
    assert result.returncode == 1
    assert "保护清单" in result.stdout


def test_staged_rejects_malformed_index_policy_even_when_worktree_is_valid(repo: Path) -> None:
    write(repo, "inputs/model.csv")
    policy(repo)
    commit(repo)
    git(repo, "rm", "--", "inputs/model.csv")
    write(repo, POLICY, '{"version":1,"protected_paths":["../outside"]}')
    git(repo, "add", POLICY)
    policy(repo)
    assert check(repo, "--staged").returncode == 2


def test_staged_no_deletion_and_unborn_repository_pass(repo: Path) -> None:
    assert check(repo, "--staged").returncode == 0
    write(repo, "new.md")
    git(repo, "add", "new.md")
    assert check(repo, "--staged").returncode == 0
    commit(repo)
    write(repo, "new.md", "Updated in place")
    git(repo, "add", "new.md")
    assert check(repo, "--staged").returncode == 0


def test_non_repository_is_a_tool_error(tmp_path: Path) -> None:
    result = check(tmp_path, "--staged")
    assert result.returncode == 2
    assert "git" in result.stderr.lower()
