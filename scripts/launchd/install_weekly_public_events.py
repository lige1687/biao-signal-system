#!/usr/bin/env python3
"""Install or repair the one daily handoff to the user's weekly Dot."""

import os
import plistlib
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LABEL = "local.lei.weekly-events.collect"
DOMAIN = f"gui/{os.getuid()}"
SERVICE = f"{DOMAIN}/{LABEL}"


def launchctl(*args, check=True):
    return subprocess.run(["/bin/launchctl", *args], check=check, capture_output=True, text=True)


def replace_file(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def install():
    target = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    log_dir = Path.home() / "Library/Logs/LeiSignalWeeklyEvents"
    data_root = Path.home() / ".lei_signal_lab/weekly-public-events"
    python = sys.executable
    env = {
        "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
        "TZ": "Asia/Shanghai",
        "PYTHONPATH": str(REPO / "src"),
        "LEI_PUBLIC_EVENTS_HOME": str(data_root),
    }
    args = [python, "-B", "-m", "lei_signal.public_events"]
    job = {
        "Label": LABEL,
        "ProgramArguments": args,
        "EnvironmentVariables": env,
        "ProcessType": "Background",
        "RunAtLoad": True,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": str(log_dir / "collect.err.log"),
        "StartCalendarInterval": {"Hour": 18, "Minute": 30},
    }
    # Verify code and dependencies in the real interpreter before replacing the live job.
    subprocess.run(
        [*args, "--help"], cwd=Path.home(), env={**os.environ, **env},
        check=True, stdout=subprocess.DEVNULL,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    previous = target.read_bytes() if target.exists() else None
    service = launchctl("print", SERVICE, check=False)
    loaded = service.returncode == 0
    if previous and plistlib.loads(previous) == job and loaded:
        return
    if loaded and "state = running" in service.stdout:
        raise RuntimeError("现有采集正在运行，结束后可重新执行安装。")
    if previous and plistlib.loads(previous) != job:
        suffix = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = data_root / "schedule-backups" / f"{LABEL}.{suffix}.plist"
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(previous)
        if backup.read_bytes() != previous:
            raise OSError("原调度备份校验失败")
    if loaded:
        launchctl("bootout", SERVICE)
    try:
        replace_file(target, plistlib.dumps(job))
        launchctl("bootstrap", DOMAIN, str(target))
        launchctl("print", SERVICE)
    except (OSError, subprocess.CalledProcessError):
        if previous is not None:
            if launchctl("print", SERVICE, check=False).returncode == 0:
                launchctl("bootout", SERVICE)
            replace_file(target, previous)
            if loaded:
                launchctl("bootstrap", DOMAIN, str(target))
        raise


if __name__ == "__main__":
    install()
    print("雷系统公开周包已登记为每天 18:30 更新。")
