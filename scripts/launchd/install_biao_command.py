"""Install the user command without starting or stopping any service."""

import hashlib
import os
import shutil
import tempfile
from pathlib import Path


def install_command() -> None:
    target = Path(__file__).resolve().parents[1] / "biao-ctl.sh"
    if not os.access(target, os.X_OK):
        raise SystemExit("看板管理入口缺失或不可执行。")
    entry = Path.home() / ".local/bin/biao"
    entry.parent.mkdir(parents=True, exist_ok=True)
    if entry.is_symlink():
        if entry.resolve() == target:
            return
        raise SystemExit(f"现有 biao 链接指向另一个位置，保留原链接：{entry.readlink()}")

    before = None
    if entry.exists():
        if not entry.is_file():
            raise SystemExit("现有 biao 不是普通文件，已保留。")
        before = entry.read_bytes()
        digest = hashlib.sha256(before).hexdigest()
        directory = Path.home() / ".local/state/biao"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        backup = directory / f"biao-{digest}.backup"
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            copy = Path(tmp) / "previous"
            shutil.copy2(entry, copy)
            if copy.read_bytes() != before:
                raise SystemExit("原入口在备份时发生变化，已停止切换。")
            try:
                os.link(copy, backup)
            except FileExistsError:
                pass
        if backup.read_bytes() != before:
            raise SystemExit("原入口的备份校验失败，已停止切换。")
        print(f"原入口备份在 {backup}")

    with tempfile.TemporaryDirectory(dir=entry.parent) as tmp:
        link = Path(tmp) / "biao"
        link.symlink_to(target)
        if entry.is_symlink() and entry.resolve() == target:
            return
        if entry.is_symlink() or (entry.read_bytes() if entry.exists() else None) != before:
            raise SystemExit("现有入口已变化，请重新核对。")
        os.replace(link, entry)
    if not entry.samefile(target):
        raise SystemExit("命令入口校验失败。")
    print("终端和后台已共用看板入口。")


if __name__ == "__main__":
    install_command()
