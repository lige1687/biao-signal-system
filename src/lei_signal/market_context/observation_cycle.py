"""Finish both refresh paths with the same observation and a compact local receipt."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime


def finish_cycle(cache, state_path, state, *, now, force, scheduled, base_status):
    """Keep one owner of the refresh lock and preserve the pre-existing alert policy.

    Do not count an idle parent task, a source cooldown, or a successful process
    exit as proof that any record exists. Only calendar dates and counts are stored.
    """
    receipt = {"status": "partial", "checked_at": now.isoformat(), "recording_updated": False}
    from .observation_refresh import SCOPES

    receipt["pending_scopes"] = sorted(
        scope for scope in SCOPES if state.get(scope, {}).get("status") == "retry_pending"
    )
    try:
        from .verified_macro_signals import refresh_verified_macro_cache

        macro = refresh_verified_macro_cache(cache, force=force, now=now)
        receipt["collection"] = macro["status"]
        receipt["sources"] = {
            k: macro["updated"].get(k) for k in ("cn_style_indices", "ext_global_signals")
        }
        if base_status == "checked" and macro["updated"]:
            try:
                from lei_signal.api.freshness_hub import get_freshness_hub

                get_freshness_hub().notify_domains_updated(["macro_signals", "semiconductor"])
            except Exception as exc:
                receipt["refresh_error"] = type(exc).__name__
    except Exception as exc:
        receipt["source_error"] = type(exc).__name__
    try:
        from .macro_beacon import evaluate_macro_beacon

        # A long collection must not backdate the observation to the run's start.
        at = datetime.now(UTC) if scheduled else now
        report = evaluate_macro_beacon(cache=cache, now=at, notify=True, record_observations=True)
        receipt["checked_at"] = at.isoformat()
        if report.get("recording_error"):
            receipt["recording_error"] = report["recording_error"]
        else:
            recorded = report["forward_tracker"]
            receipt.update(
                recording_updated=recorded["recording_updated"],
                missing_signals=recorded["missing_signals"],
                unverified_signals=recorded["unverified_signals"],
                recording_issues=len(recorded["recording_issues"]),
                latest_sessions=recorded["latest_sessions"],
            )
            if (
                receipt.get("collection") in {"checked", "up_to_date"}
                and not receipt["pending_scopes"]
                and not receipt["missing_signals"]
                and not receipt["unverified_signals"]
                and not receipt["recording_issues"]
                and not any(k.endswith("_error") for k in receipt)
            ):
                receipt["status"] = "checked"
    except Exception as exc:
        receipt["recording_error"] = type(exc).__name__
    state["signal-observations"] = receipt
    tmp = state_path.with_suffix(".pending")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2))
    os.replace(tmp, state_path)
    return {
        "status": base_status if receipt["status"] == "checked" else "partial",
        "scopes": {k: v for k, v in state.items() if k != "signal-observations"},
        "observations": receipt,
    }
