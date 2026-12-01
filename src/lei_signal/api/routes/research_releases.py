"""Research reads and an owner-only review action for the local dashboard."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from lei_signal.research.release_workflow import (
    OwnerAuthenticationUnavailable,
    ReleaseConflict,
    ResearchReleaseStore,
    Surface,
    Use,
    list_research_releases,
)

router = APIRouter(prefix="/api/research-releases", tags=["research-releases"])
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class OwnerDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    surface: Use
    decision: str = Field(pattern="^(approve|pause|revoke)$")
    expected_revision: int = Field(ge=0, strict=True)
    request_id: str = Field(min_length=4, max_length=96)
    reason: str = Field(min_length=2, max_length=300)


def _from_local_review_page(request: Request) -> bool:
    if request.client is None or request.client.host not in LOOPBACK:
        return False
    if request.headers.get("sec-fetch-site") != "same-origin":
        return False
    port_strings = {"8000", "5173", os.environ.get("LEI_WEB_PORT"), os.environ.get("LEI_API_PORT")}
    try:
        source = urlsplit(request.headers.get("origin", ""))
        review_page = urlsplit(request.headers.get("referer", ""))
        return (
            source.scheme in {"http", "https"}
            and source.hostname in LOOPBACK
            and str(source.port) in port_strings
            and not source.username
            and not source.password
            and not source.path
            and not source.query
            and not source.fragment
            and (review_page.scheme, review_page.netloc) == (source.scheme, source.netloc)
            and review_page.path.rstrip("/") == "/factors"
        )
    except ValueError:
        return False


@router.get("")
def get_research_releases(response: Response, surface: Surface = "research") -> dict:
    response.headers["Cache-Control"] = "no-store"
    return list_research_releases(surface=surface)


@router.post("/{ident}/{version}/decision", include_in_schema=False)
def post_owner_decision(
    ident: str, version: str, decision: OwnerDecision, request: Request
) -> dict:
    if not _from_local_review_page(request):
        raise HTTPException(status_code=403, detail="本人审批只能从本机看板的同源审阅页打开")
    try:
        return {"item": ResearchReleaseStore().decide(ident, version, **decision.model_dump())}
    except OwnerAuthenticationUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未找到该研究版本") from exc
    except ReleaseConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
