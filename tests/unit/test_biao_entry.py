import os
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
CTL = ROOT / "scripts/biao-ctl.sh"
INSTALL = ROOT / "scripts/install_app_autostart.sh"


def command(path, body):
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def host(tmp_path):
    commands = tmp_path / "commands"
    commands.mkdir()
    log = tmp_path / "calls"
    log.touch()
    command(
        commands / "launchctl",
        """
echo "$*" >> "$CALLS"
case "$1" in
    print) [[ "$2" == */com.lei.backend ]] && echo ' pid = 121' || echo ' pid = 122' ;;
    list) echo '121  0  com.lei.backend' ;;
esac""",
    )
    command(
        commands / "lsof",
        """
case "$*" in
    *:8000*) echo "${API_OWNER:-121}" ;;
    *:5173*) echo 122 ;;
    *) exit 1 ;;
esac""",
    )
    command(commands / "curl", "echo 200")
    command(
        commands / "python3",
        """
case "$1" in
    *verify_daily_pages.py) echo verified >> "$CALLS" ;;
    *) exec "$REAL_PYTHON" "$@" ;;
esac""",
    )
    import sys

    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "CALLS": str(log),
        "REAL_PYTHON": sys.executable,
        "PATH": f"{commands}:/usr/bin:/bin:/usr/sbin:/sbin",
    }
    for key in ("API_PORT", "WEB_PORT", "BIAO_ROOT"):
        env.pop(key, None)
    return env, log


def run(path, *args, env):
    return subprocess.run(["/bin/bash", str(path), *args], env=env, capture_output=True, text=True)


def test_install_shared_command_preserves_old_copy_and_works_from_link(host):
    env, _ = host
    home = Path(env["HOME"])
    entry = home / ".local/bin/biao"
    entry.parent.mkdir(parents=True)
    command(entry, "echo old-launcher")
    original = entry.read_bytes()
    for _ in range(2):
        assert run(CTL, "install-command", env=env).returncode == 0
        assert entry.is_symlink() and entry.resolve() == CTL
    backups = [p for p in (home / ".local/state/biao").rglob("*") if p.is_file()]
    assert [b.read_bytes() for b in backups] == [original]
    assert run(entry, "ps", env=env).stdout == run(CTL, "status", env=env).stdout
    assert run(entry, "verify", env=env).returncode == 0


@pytest.mark.parametrize("path,args", [(CTL, []), (CTL, ["start"]), (INSTALL, [])])
def test_foreign_listener_stops_before_any_mutation(host, path, args):
    env, log = host
    checked = run(path, *args, env={**env, "API_OWNER": "999"})
    assert checked.returncode != 0
    assert "8000" in checked.stderr
    assert all(line.startswith("print ") for line in log.read_text().splitlines())


def test_other_port_request_never_restarts_main_dashboard(host):
    env, log = host
    checked = run(CTL, "restart", env={**env, "API_PORT": "8019"})
    assert checked.returncode != 0 and not log.read_text()
    checked = run(CTL, "restart", "--port", "8019", env=env)
    assert checked.returncode != 0 and not log.read_text()


def test_default_only_restarts_two_dashboard_services(host):
    env, log = host
    assert run(CTL, env=env).returncode == 0
    calls = log.read_text().splitlines()
    restarts = [s.split("/")[-1] for s in calls if s.startswith("kickstart -k ")]
    assert restarts == ["com.lei.backend", "com.lei.frontend"]
    assert calls[-1] == "verified"


@pytest.mark.parametrize("action,verb", [("start", "kickstart "), ("stop", "bootout ")])
def test_daily_start_and_stop_leave_scheduled_research_alone(host, action, verb):
    env, log = host
    assert run(CTL, action, env=env).returncode == 0
    owned = [
        line.rsplit("/", 1)[-1] for line in log.read_text().splitlines() if line.startswith(verb)
    ]
    assert owned == ["com.lei.backend", "com.lei.frontend"]
    if action == "start":
        assert "kickstart -k" not in log.read_text()
