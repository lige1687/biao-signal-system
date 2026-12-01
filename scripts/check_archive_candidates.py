#!/usr/bin/env python3
"""Read-only Git preflight for moving or removing tracked paths.

Checks explicit candidates against tracked working files, or staged removals
against the index. Reports literal references in tracked text and optional
protected paths. Dynamic, untracked, binary, and external references require
separate review. A clear result never authorizes archival or deletion.

Exit codes: 0 no blocker found, 1 protected path or reference, 2 check error.
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

POLICY = "configs/archive-guard.v1.json"
REGULAR_GIT_MODES = {b"100644", b"100755"}
MAX_REPORTED_REFERENCES = 30


class CheckError(Exception):
    """A check that could not safely reach a result."""


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse may echo arguments that contain private values.
        self.exit(2, "归档检查未完成。参数无效，请查看 --help。\n")


def git(
    repo: Path, *args: str, patterns: bytes | None = None, allow_no_match: bool = False
) -> bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            input=patterns,
            capture_output=True,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            check=False,
        )
    except OSError:
        raise CheckError("无法启动 Git。") from None
    if result.returncode == 1 and allow_no_match:
        return b""
    if result.returncode:
        # Git diagnostics can contain file contents, credentials, or user input.
        raise CheckError(f"Git 检查失败，返回状态 {result.returncode}。")
    return result.stdout


def validated_path(path: str) -> str:
    parts = path.split("/")
    if (
        any(part.casefold() in {"", ".", "..", ".git"} for part in parts)
        or "\\" in path
        or (len(path) >= 2 and path[0].isascii() and path[0].isalpha() and path[1] == ":")
        or any(ord(char) < 32 or ord(char) == 127 for char in path)
    ):
        raise CheckError("请填写从项目根目录起算的路径，去掉开头的斜线、点号或多余的斜线。")
    try:
        os.fsencode(path)
    except UnicodeError:
        raise CheckError("有一个文件名无法读取。") from None
    return path


def parent_paths(path: str) -> Iterator[str]:
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


def git_paths(output: bytes) -> set[str]:
    return {os.fsdecode(path) for path in output.split(b"\0") if path}


def policy_paths(raw: bytes) -> set[str]:
    try:
        document = json.loads(raw)
        if (
            not isinstance(document, dict)
            or document.keys() != {"version", "protected_paths"}
            or type(document["version"]) is not int
            or document["version"] != 1
            or not isinstance(document["protected_paths"], list)
            or any(not isinstance(path, str) for path in document["protected_paths"])
        ):
            raise ValueError
        return {validated_path(path) for path in document["protected_paths"]}
    except (ValueError, RecursionError, CheckError):
        raise CheckError("归档保护清单的格式有误。") from None


def working_policy(repo: Path) -> set[str]:
    path = repo / POLICY
    try:
        if path.parent.is_symlink():
            raise CheckError("归档保护清单的目录指向另一处，无法安全检查。")
        if not stat.S_ISREG(path.lstat().st_mode):
            raise CheckError("归档保护清单必须是一个普通文件。")
    except FileNotFoundError:
        return set()
    return policy_paths(path.read_bytes())


def staged_policy(repo: Path) -> set[str]:
    protected = set()
    index = git(repo, "ls-files", "--stage", "-z", "--", POLICY)
    if index:
        try:
            metadata, path = index[:-1].split(b"\t", 1)
            mode, object_id, stage = metadata.split()
            if path != POLICY.encode() or mode not in REGULAR_GIT_MODES or stage != b"0":
                raise ValueError
        except ValueError:
            raise CheckError("待提交的归档保护清单必须是一个无冲突的普通文件。") from None
        protected.update(policy_paths(git(repo, "cat-file", "blob", object_id.decode("ascii"))))

    head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD", allow_no_match=True)
    if head:
        tree = git(repo, "ls-tree", "-z", "--full-tree", head.strip().decode("ascii"), "--", POLICY)
        if tree:
            metadata, _, _ = tree.partition(b"\t")
            mode, kind, object_id = metadata.split()
            if mode not in REGULAR_GIT_MODES or kind != b"blob":
                raise CheckError("上一次提交中的归档保护清单必须是一个普通文件。")
            protected.update(policy_paths(git(repo, "cat-file", "blob", object_id.decode("ascii"))))
    return protected


def display_path(path: str) -> str:
    quoted = json.dumps(path, ensure_ascii=False)
    return "".join(char if char.isprintable() else json.dumps(char)[1:-1] for char in quoted)


def working_mode(repo: Path, path: str) -> int:
    for parent in reversed(tuple(parent_paths(path))):
        if (repo / parent).is_symlink():
            raise CheckError(f"路径经过指向另一处的目录 {display_path(path)}。")
    try:
        return (repo / path).lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        raise CheckError(f"找不到候选路径 {display_path(path)}。") from None


def literal_variants(path: str) -> set[bytes]:
    shell_escaped = "".join(f"\\{char}" if char in " '[]\"()$`&;|*?<>" else char for char in path)
    return {
        os.fsencode(path),
        os.fsencode(shell_escaped),
        os.fsencode(json.dumps(path)[1:-1]),
        os.fsencode(json.dumps(path, ensure_ascii=False)[1:-1]),
    }


def reference_pattern(paths: dict[str, bool], *, from_root: bool) -> re.Pattern[bytes]:
    # Match complete paths. A final dot can end a sentence, while .backup
    # remains part of a different path. Slash can follow a directory.
    boundary = rb"(?<![a-zA-Z0-9_./-])"
    alternatives = []
    for path, directory in sorted(paths.items()):
        if from_root:
            prefix = rb"(?:/|\./)?"
        else:
            prefix = rb"(?:\./)?" if not path.startswith("../") else b""
        delimiter = rb"[^a-zA-Z0-9_.-]" if directory else rb"[^a-zA-Z0-9_./-]"
        suffix = rb"(?=$|" + delimiter + rb"|\.+(?:$|" + delimiter + rb"))"
        literal = b"|".join(re.escape(variant) for variant in sorted(literal_variants(path)))
        alternatives.append(prefix + b"(?:" + literal + b")" + suffix)
    return re.compile(boundary + b"(?:" + b"|".join(alternatives) + b")", re.MULTILINE)


def surviving_references(
    repo: Path, candidates: set[str], directories: set[str], staged: bool
) -> list[str]:
    needles = {
        variant for path in candidates for variant in literal_variants(posixpath.basename(path))
    }
    options = ["--cached"] if staged else []
    possible = git(
        repo,
        "grep",
        *options,
        "--no-recurse-submodules",
        "--no-textconv",
        "--full-name",
        "-F",
        "-a",
        "-l",
        "-z",
        "-f",
        "-",
        "--",
        patterns=b"\n".join(sorted(needles)),
        allow_no_match=True,
    )
    root_paths = {path: path in directories for path in candidates}
    root_pattern = reference_pattern(root_paths, from_root=True)
    references = []
    for source in sorted(git_paths(possible)):
        if source in candidates or not candidates.isdisjoint(parent_paths(source)):
            continue
        if staged:
            contents = git(repo, "cat-file", "blob", f":./{source}")
        elif stat.S_ISREG(working_mode(repo, source)):
            contents = (repo / source).read_bytes()
        else:
            continue
        # Inspect the blob itself. Git attributes can mark ordinary tracked
        # text as binary, even using an unstaged .gitattributes file.
        if b"\0" in contents[:8000]:
            continue
        source_folder = posixpath.dirname(source) or "."
        relative_paths = {
            posixpath.relpath(path, source_folder): directory
            for path, directory in root_paths.items()
        }
        if root_pattern.search(contents) or reference_pattern(
            relative_paths, from_root=False
        ).search(contents):
            references.append(source)
            if len(references) > MAX_REPORTED_REFERENCES:
                break
    return references


def check(repo: Path, paths: list[str], staged: bool) -> int:
    root = git(repo, "rev-parse", "--show-toplevel")
    repo = Path(os.fsdecode(root.removesuffix(b"\n")))
    protected = staged_policy(repo)
    if staged:
        # Without rename detection, each old rename path is a deletion.
        # Type changes also remove the object previously available at a path.
        diff = git(
            repo,
            "diff",
            "--cached",
            "--no-ext-diff",
            "--no-renames",
            "--diff-filter=DT",
            "--name-only",
            "-z",
            "--",
        )
        candidates = {validated_path(path) for path in git_paths(diff)}
    else:
        candidates = {validated_path(path) for path in paths}
        protected.update(working_policy(repo))
    if not candidates:
        return 0  # Ordinary staged commits do not scan tracked files.

    if staged:
        tracked = git_paths(git(repo, "ls-files", "-z", "--"))
        tracked_directories = {parent for path in tracked for parent in parent_paths(path)}
        # Git reports individual files. Check directory references if the entire
        # directory disappears, while leaving surviving directory references alone.
        empty_directories = {
            parent
            for path in candidates
            for parent in parent_paths(path)
            if parent not in tracked_directories and parent not in tracked
        }
        candidates.update(empty_directories)
        directories = empty_directories
    else:
        directories = {
            path for path in sorted(candidates) if stat.S_ISDIR(working_mode(repo, path))
        }

    ignore_case = git(
        repo, "config", "--type=bool", "--get", "core.ignorecase", allow_no_match=True
    )
    compare = str.casefold if ignore_case.strip() == b"true" else str
    protected_names = {compare(path) for path in protected}
    protected_ancestors = {parent for path in protected_names for parent in parent_paths(path)}
    blocked = sorted(
        path
        for path in candidates
        if compare(path) in protected_names
        or compare(path) in protected_ancestors
        or not protected_names.isdisjoint(parent_paths(compare(path)))
    )
    if blocked:
        print("以下路径命中保护清单，请保留原处：")
        for path in blocked[:MAX_REPORTED_REFERENCES]:
            print(f"  {display_path(path)}")
        if len(blocked) > MAX_REPORTED_REFERENCES:
            print(f"共有 {len(blocked)} 个路径命中保护清单。")
        return 1

    references = surviving_references(repo, candidates, directories, staged)
    if references:
        print("以下文件仍引用候选路径，请先核对引用并保留原处：")
        for path in references[:MAX_REPORTED_REFERENCES]:
            print(f"  {display_path(path)}")
        if len(references) > MAX_REPORTED_REFERENCES:
            print(f"仅列出前 {MAX_REPORTED_REFERENCES} 个引用文件。")
        return 1

    print("未发现保护路径或入库文件中的直接引用。移动或删除前仍需人工复核。")
    return 0


def main() -> int:
    parser = ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="Git working tree (default: current repository)",
    )
    parser.add_argument(
        "--staged", action="store_true", help="Check all removals in the next commit"
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="Repository-relative paths. Use -- before paths beginning with a dash.",
    )
    args = parser.parse_args()
    try:
        if args.staged == bool(args.paths):
            raise CheckError("请填写候选路径，或用 --staged 检查待提交的变动。")
        return check(args.repo, args.paths, args.staged)
    except (CheckError, OSError) as error:
        message = error if isinstance(error, CheckError) else "无法读取项目或归档保护清单。"
        print(f"归档检查未完成。{message} 请解决问题后再整理。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
