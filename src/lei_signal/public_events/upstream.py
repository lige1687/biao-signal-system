"""Refresh public macro and semiconductor sources for the weekly digest."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def refresh_public_sources(data_root: str | Path, now: datetime) -> dict:
    """Return only refresh and coverage facts, including failed checks in cooldown."""
    day = (now.astimezone(_SHANGHAI) if now.tzinfo else now).date()
    summary = {
        "as_of": day.isoformat(),
        "status": "unavailable",
        "refresh_status": "unavailable",
        "coverage_status": "unknown",
        "checked_at": None,
        "expected_sources": None,
        "checked_sources": None,
        "failed_sources": None,
        "attempted_sources": None,
        "verified_new": None,
        "expired": None,
        "missing_original": None,
        "missing_date": None,
        "failures": [],
    }
    try:
        from lei_signal.api.opportunity_news import refresh_news

        # The upstream API uses this path only to derive its independent news DB.
        db_path = Path(data_root).parent / "lab.db"
        profiles = [{"market": market, "topics": ["半导体", "半导体设备"]} for market in ("cn", "us")]
        result = refresh_news(db_path, as_of=day, profiles=profiles, force=False)
        coverage = result["coverage"]
        refresh = result["refresh"]
        for field in (
            "expected_sources", "checked_sources", "failed_sources",
            "expired", "missing_original", "missing_date",
        ):
            summary[field] = coverage[field]
        for field in ("attempted_sources", "verified_new"):
            summary[field] = refresh[field]
        status = refresh["status"]
        summary.update(
            refresh_status=status,
            status=status,
            coverage_status=coverage["status"],
            checked_at=coverage["last_checked_at"],
            failures=[
                {"source_id": item["source_id"], "reason_code": item["reason_code"]}
                for item in coverage["failures"]
            ],
        )
        if not coverage["expected_sources"]:
            summary.update(status="unavailable", coverage_status="unknown")
        elif status == "fresh" and coverage["status"] == "partial":
            summary["status"] = "partial"
    except Exception as exc:
        # A damaged cache or missing dependency cannot prevent a weekly publication.
        error_code = getattr(exc, "sqlite_errorcode", None)
        if (
            isinstance(exc, sqlite3.OperationalError)
            and isinstance(error_code, int)
            and (error_code & 255) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
        ):
            summary.update(status="busy", refresh_status="busy")
    return summary
