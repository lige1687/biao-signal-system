#!/usr/bin/env python3
"""Thin dual-client hook forwarder for Codex and Antigravity (fail-open, proxy-bypass)."""
from __future__ import annotations

import argparse
import errno
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_TIMEOUT_SEC = 0.6
_RETRY_DELAY_SEC = 0.2
_RETRY_TIMEOUT_SEC = 0.5


def _base_url() -> str:
    return os.environ.get("LEI_RESEARCH_COORD_BASE", "http://127.0.0.1:8000").rstrip("/")


def _token() -> str:
    path = Path(
        os.environ.get("LEI_RESEARCH_COORD_TOKEN", str(Path.home() / ".lei_signal_lab/research-coordinator.token"))
    ).expanduser()
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _is_conn_refused(exc: BaseException) -> bool:
    if isinstance(exc, ConnectionRefusedError):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, ConnectionRefusedError):
            return True
        if isinstance(reason, OSError) and getattr(reason, "errno", None) == errno.ECONNREFUSED:
            return True
    return isinstance(exc, OSError) and getattr(exc, "errno", None) == errno.ECONNREFUSED


def _post_json(endpoint: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    tok = _token()
    if not tok:
        return None
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{_base_url()}{endpoint}",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {tok}",
        },
        method="POST",
    )
    for attempt, timeout in enumerate((_TIMEOUT_SEC, _RETRY_TIMEOUT_SEC)):
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8").strip()
                return json.loads(raw) if raw else {}
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            if attempt == 0 and _is_conn_refused(exc):
                time.sleep(_RETRY_DELAY_SEC)
                continue
            return None
    return None


def _parse_tool_input(raw: Any, tool_name: str = "") -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
        if tool_name.strip().lower() == "apply_patch" or raw.lstrip().startswith("*** Begin Patch"):
            return {"patch": raw}
        return {"command": raw}
    return {}


def _normalize_fields(data: dict[str, Any]) -> dict[str, Any]:
    ws_list = data.get("workspacePaths")
    first_ws = ws_list[0] if isinstance(ws_list, list) and ws_list and isinstance(ws_list[0], str) else ""
    tool_call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
    tool_name = str(data.get("tool_name") or tool_call.get("name") or "")
    tool_input = _parse_tool_input(
        data.get("tool_input") if "tool_input" in data else tool_call.get("args"),
        tool_name=tool_name,
    )
    return {
        "conversation_id": str(data.get("session_id") or data.get("conversationId") or ""),
        "cwd": str(data.get("cwd") or first_ws or ""),
        "prompt": str(data.get("prompt") or data.get("lastUserInput") or ""),
        "tool_name": tool_name,
        "tool_input": tool_input,
        "invocation_num": data.get("invocationNum"),
    }


def dispatch_hook(client: str, event: str, data: dict[str, Any]) -> dict[str, Any]:
    ev = event.strip().lower()
    fields = _normalize_fields(data)

    if ev in {"userpromptsubmit", "preinvocation", "turn-guard", "turn_guard"}:
        if client == "agy":
            inv = fields["invocation_num"]
            if inv is not None and inv != 0:
                return {}
        resp = _post_json(
            "/api/research-coord/turn-guard",
            {
                "conversation_id": fields["conversation_id"],
                "client": client,
                "workspace": fields["cwd"],
                "prompt": fields["prompt"],
            },
        )
        inject = str((resp or {}).get("inject") or "").strip()
        if not inject or (resp or {}).get("silent"):
            return {}
        if ("research_claim" in inject
                and any(word in fields["prompt"] for word in ("研究", "回测", "开题", "实验", "发散"))
                and (Path.home() / ".local/bin/lei-parallel").is_file()):
            inject += ("\n开题后用 lei-parallel read 报告名 --section 小标题 核更正。"
                       "并行用 start 分目录，find/source 查公开版本，save 独立交稿。"
                       "主窗 collect --wait 合收，勿反复查进度。核稿后 bundle，turn 获位才按原流程合入，"
                       "check 核归档，结束必 release。")
        if client == "codex":
            return {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": inject,
                }
            }
        return {"injectSteps": [{"systemMessage": {"systemMessage": inject}}]}

    if ev in {"pretooluse", "tool-guard", "tool_guard"}:
        resp = _post_json(
            "/api/research-coord/tool-guard",
            {
                "conversation_id": fields["conversation_id"],
                "client": client,
                "workspace": fields["cwd"],
                "tool_name": fields["tool_name"],
                "tool_input": fields["tool_input"],
                "review_only": bool(data.get("review_only", False)),
            },
        )
        if resp is None:
            return {}
        if resp.get("decision") != "block":
            return {"decision": "allow"} if client == "agy" else {}
        reason = str(resp.get("reason") or "请先调用 research_claim 领取防重占位。")
        if client == "codex":
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        return {"decision": "deny", "reason": reason}

    if ev in {"posttooluse", "heartbeat"}:
        _post_json("/api/research-coord/heartbeat", {"conversation_id": fields["conversation_id"]})
        return {}

    event_map = {
        "sessionstart": "session_start",
        "session_start": "session_start",
        "stop": "stop",
        "sessionend": "session_end",
        "session_end": "session_end",
    }
    mapped = event_map.get(ev)
    if mapped:
        _post_json(
            "/api/research-coord/session-event",
            {
                "event": mapped,
                "conversation_id": fields["conversation_id"],
                "client": client,
                "workspace": fields["cwd"],
            },
        )
    return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LEI research-coord dual-client thin hook")
    parser.add_argument("--client", required=True, choices=("codex", "agy"))
    parser.add_argument("--event", required=True)
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read().strip()
        data = json.loads(raw) if raw else {}
        if not isinstance(data, dict):
            data = {}
        out = dispatch_hook(args.client, args.event, data)
    except Exception:
        out = {}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
