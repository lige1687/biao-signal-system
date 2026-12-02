"""Weekly snapshots of public economic releases."""
import os
from pathlib import Path


def data_root():
    configured = os.environ.get("LEI_PUBLIC_EVENTS_HOME")
    if configured:
        return Path(configured).expanduser().resolve()
    return Path.home() / ".lei_signal_lab" / "weekly-public-events"
