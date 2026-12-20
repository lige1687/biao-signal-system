"""macOS best-effort 通知投递器。"""
from __future__ import annotations

import subprocess

from lei_signal.notify.base import NotificationPayload

_DISPLAY = """on run argv
    display notification (item 2 of argv) with title (item 1 of argv)
end run
"""


class MacNotifier:
    def __init__(self, *, dry_run: bool = False) -> None:
        self.dry_run = dry_run

    def send(self, payload: NotificationPayload) -> bool:
        if self.dry_run:
            print(f"[dry-run] 通知 | {payload.title}: {payload.body_md}")
            return True
        # A zero exit only confirms that the utility accepted the request.
        # Pass text as data. A quote or newline in a headline cannot change the command.
        if not payload.title or not payload.body_md:
            return False
        for cmd, script in (
            (["terminal-notifier", "-title", payload.title, "-message", payload.body_md], None),
            (["/usr/bin/osascript", "-", payload.title, payload.body_md], _DISPLAY),
        ):
            try:
                result = subprocess.run(
                    cmd, check=False, timeout=5, input=script, text=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except (OSError, ValueError):
                continue
            except subprocess.TimeoutExpired:
                # The first tool may still have delivered it before timing out.
                return False
            if result.returncode == 0:
                return True
        return False


__all__ = ["MacNotifier"]
