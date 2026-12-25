"""Loopback-locked REST and stateless Streamable HTTP /mcp routes for research coordination."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from lei_signal.research.coordinator import (
    DEFAULT_LEASE_TTL_MINUTES,
    ResearchCoordinator,
    resolve_coord_db_path,
    resolve_coord_token_path,
    resolve_wait_queue_path,
)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
SUPPORTED_MCP_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

MCP_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "research_claim",
        "description": "8源查重并原子领取15分钟投研占位；撞在途单硬拦，撞反例需理由放行。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "研究题目"},
                "universe": {"type": "string", "description": "标的/市场"},
                "signal": {"type": "string", "description": "指标/规则"},
                "scope": {"type": "string", "description": "研究域"},
                "conversation_id": {"type": "string", "description": "会话ID"},
                "client": {"type": "string", "description": "客户端"},
                "dry_run": {"type": "boolean", "description": "仅查重不占坑"},
                "override_reason": {"type": "string", "description": "放行理由或takeover"},
            },
            "required": ["topic"],
            "additionalProperties": False,
        },
    },
    {
        "name": "research_close",
        "description": "结案释放研究占位，并可选加锁原子回写反例/经验库。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lease_id": {"type": "string", "description": "占位ID"},
                "outcome": {
                    "type": "string",
                    "enum": ["completed", "refuted", "abandoned"],
                    "description": "结案状态",
                },
                "summary": {"type": "string", "description": "核心结论"},
                "retest_trigger": {"type": "string", "description": "重测条件"},
                "writeback": {
                    "type": "string",
                    "enum": ["none", "anti_pattern", "verified_edge"],
                    "description": "可选回写目标",
                },
            },
            "required": ["lease_id", "outcome", "summary"],
            "additionalProperties": False,
        },
    },
)

_COORDINATOR_CACHE: dict[tuple[str, str, str, str, str], ResearchCoordinator] = {}


def get_coordinator(request: Request) -> ResearchCoordinator:
    override = getattr(request.app.state, "research_coordinator", None)
    if isinstance(override, ResearchCoordinator):
        return override
    repo_root = os.environ.get("LEI_REPO_ROOT") or str(Path(__file__).resolve().parents[4])
    lab_home = os.environ.get("LEI_LAB_HOME") or str((Path.home() / ".lei_signal_lab").resolve())
    db_path = str(resolve_coord_db_path(lab_home=Path(lab_home)))
    tok_path = str(resolve_coord_token_path(lab_home=Path(lab_home)))
    queue_path = str(resolve_wait_queue_path())
    cache_key = (db_path, tok_path, repo_root, lab_home, queue_path)
    coord = _COORDINATOR_CACHE.get(cache_key)
    if coord is None:
        coord = ResearchCoordinator(
            db_path=db_path,
            token_path=tok_path,
            repo_root=repo_root,
            lab_home=lab_home,
            queue_path=queue_path,
        )
        _COORDINATOR_CACHE[cache_key] = coord
    return coord


def _valid_loopback_host_header(raw_host: str | None) -> bool:
    host = str(raw_host or "").strip().lower()
    if not host or host.endswith(":") or any(ch in host for ch in ("/", "@", " ", "\t", "\r", "\n", "?", "#")):
        return False
    try:
        parsed = urlsplit(f"http://{host}")
        if parsed.hostname not in LOOPBACK_HOSTNAMES:
            return False
        _ = parsed.port
    except ValueError:
        return False
    return parsed.path == "" and parsed.query == "" and parsed.fragment == ""


def require_loopback_bearer(
    request: Request,
    coord: ResearchCoordinator = Depends(get_coordinator),
) -> ResearchCoordinator:
    """Three-layer loopback lock: client IP + Host header + constant-time local Bearer token."""
    client_host = request.client.host if request.client else ""
    if client_host not in LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="协调接口仅允许本机回环访问")

    if not _valid_loopback_host_header(request.headers.get("host")):
        raise HTTPException(status_code=403, detail="非法 Host 头，仅允许本机回环地址")

    origin = request.headers.get("origin")
    if origin:
        try:
            if urlsplit(origin).hostname not in LOOPBACK_HOSTNAMES:
                raise HTTPException(status_code=403, detail="禁止跨源访问协调接口")
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="非法 Origin 头") from exc

    auth = request.headers.get("authorization", "")
    parts = auth.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not coord.verify_token(parts[1]):
        raise HTTPException(status_code=401, detail="缺少或无效的本机访问令牌")
    return coord


class TurnGuardRequest(BaseModel):
    conversation_id: str = ""
    client: str = "unknown"
    workspace: str = ""
    cwd: str = ""
    prompt: str = ""
    text: str = ""
    query: str = ""


class ToolGuardRequest(BaseModel):
    conversation_id: str = ""
    client: str = "unknown"
    workspace: str = ""
    cwd: str = ""
    tool_name: str = ""
    command: str = ""
    path: str = ""
    url: str = ""
    tool_input: dict[str, Any] = Field(default_factory=dict)
    review_only: bool = False


class HeartbeatRequest(BaseModel):
    conversation_id: str = ""
    extend_minutes: int = Field(default=DEFAULT_LEASE_TTL_MINUTES, ge=1, le=60)


class SessionEventRequest(BaseModel):
    event: str
    conversation_id: str = ""
    client: str = "unknown"
    workspace: str = ""
    cwd: str = ""


router = APIRouter(tags=["research-coord"])


@router.post("/api/research-coord/turn-guard", include_in_schema=False)
def post_turn_guard(
    body: TurnGuardRequest,
    coord: ResearchCoordinator = Depends(require_loopback_bearer),
) -> dict[str, Any]:
    return coord.evaluate_turn_guard(
        prompt=body.prompt or body.text or body.query,
        conversation_id=body.conversation_id,
        workspace=body.workspace or body.cwd,
        client=body.client,
    )


@router.post("/api/research-coord/tool-guard", include_in_schema=False)
def post_tool_guard(
    body: ToolGuardRequest,
    coord: ResearchCoordinator = Depends(require_loopback_bearer),
) -> dict[str, Any]:
    return coord.evaluate_tool_guard(
        tool_name=body.tool_name,
        conversation_id=body.conversation_id,
        workspace=body.workspace or body.cwd,
        command=body.command,
        path=body.path,
        url=body.url,
        tool_input=body.tool_input,
        review_only=body.review_only,
    )


@router.post("/api/research-coord/heartbeat", include_in_schema=False)
def post_heartbeat(
    body: HeartbeatRequest,
    coord: ResearchCoordinator = Depends(require_loopback_bearer),
) -> dict[str, Any]:
    return coord.heartbeat(body.conversation_id, extend_minutes=body.extend_minutes)


@router.post("/api/research-coord/session-event", include_in_schema=False)
def post_session_event(
    body: SessionEventRequest,
    coord: ResearchCoordinator = Depends(require_loopback_bearer),
) -> dict[str, Any]:
    try:
        return coord.session_event(
            body.event,
            conversation_id=body.conversation_id,
            client=body.client,
            workspace=body.workspace or body.cwd,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/research-coord/active", include_in_schema=False)
def get_active_coord(
    coord: ResearchCoordinator = Depends(require_loopback_bearer),
) -> dict[str, Any]:
    return coord.list_active()


def _rpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _handle_mcp_message(msg: dict[str, Any], coord: ResearchCoordinator) -> dict[str, Any] | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _rpc_err(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")

    method = msg.get("method")
    has_id = "id" in msg and msg.get("id") is not None
    req_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if not isinstance(method, str) or not method:
        return _rpc_err(req_id, -32600, "Missing method") if has_id else None

    if method == "notifications/initialized" or method.startswith("notifications/"):
        return _rpc_ok(req_id, {}) if has_id else None

    if not has_id:
        return None

    if method == "initialize":
        requested = str(params.get("protocolVersion") or "")
        negotiated = requested if requested in SUPPORTED_MCP_PROTOCOLS else "2025-03-26"
        return _rpc_ok(
            req_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "lei-research-coord", "version": "1.0.0"},
            },
        )

    if method == "ping":
        return _rpc_ok(req_id, {})

    if method == "tools/list":
        return _rpc_ok(req_id, {"tools": list(MCP_TOOLS)})

    if method == "resources/list":
        return _rpc_ok(req_id, {"resources": []})

    if method == "resources/templates/list":
        return _rpc_ok(req_id, {"resourceTemplates": []})

    if method == "prompts/list":
        return _rpc_ok(req_id, {"prompts": []})

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _rpc_err(req_id, -32602, "arguments must be an object")
        try:
            if tool_name == "research_claim":
                result = coord.research_claim(
                    topic=str(args.get("topic") or ""),
                    universe=str(args.get("universe") or ""),
                    signal=str(args.get("signal") or ""),
                    scope=str(args.get("scope") or ""),
                    conversation_id=str(args.get("conversation_id") or ""),
                    client=str(args.get("client") or "mcp"),
                    dry_run=bool(args.get("dry_run", False)),
                    override_reason=str(args.get("override_reason") or ""),
                )
            elif tool_name == "research_close":
                result = coord.research_close(
                    lease_id=str(args.get("lease_id") or ""),
                    outcome=str(args.get("outcome") or ""),
                    summary=str(args.get("summary") or ""),
                    retest_trigger=str(args.get("retest_trigger") or ""),
                    writeback=args.get("writeback"),
                )
            else:
                return _rpc_err(req_id, -32602, f"Unknown tool: {tool_name}")
        except ValueError as exc:
            err_payload = {"error": str(exc)}
            return _rpc_ok(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(err_payload, ensure_ascii=False)}],
                    "structuredContent": err_payload,
                    "isError": True,
                },
            )
        return _rpc_ok(
            req_id,
            {
                "content": [
                    {"type": "text", "text": json.dumps(result, ensure_ascii=False, separators=(",", ":"))}
                ],
                "structuredContent": result,
                "isError": False,
            },
        )

    return _rpc_err(req_id, -32601, f"Method not found: {method}")


@router.post("/mcp", include_in_schema=False)
async def post_mcp(
    request: Request,
    coord: ResearchCoordinator = Depends(require_loopback_bearer),
) -> Response:
    raw = await request.body()
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return JSONResponse(_rpc_err(None, -32700, "Parse error"), status_code=400)

    if isinstance(payload, list):
        if not payload:
            return JSONResponse(_rpc_err(None, -32600, "Invalid Request"), status_code=400)
        responses = [resp for item in payload if (resp := _handle_mcp_message(item, coord)) is not None]
        if not responses:
            return Response(status_code=202)
        return JSONResponse(responses)

    resp = _handle_mcp_message(payload, coord)
    if resp is None:
        return Response(status_code=202)
    return JSONResponse(resp)


@router.get("/mcp", include_in_schema=False)
def get_mcp(_coord: ResearchCoordinator = Depends(require_loopback_bearer)) -> Response:
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@router.delete("/mcp", include_in_schema=False)
def delete_mcp(_coord: ResearchCoordinator = Depends(require_loopback_bearer)) -> Response:
    return Response(status_code=204)
