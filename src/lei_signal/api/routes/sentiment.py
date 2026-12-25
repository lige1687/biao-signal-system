"""情绪仪表盘 API（/api/sentiment/*，research_proxy）。

一切输出为叙事标注：只标注环境与状态，不硬过滤、不出买卖点。
阈值来源两类并明确标注：本系统回测（rules.v2.yaml retail_heat）与
外部实证引用（us_survey_sentiment）。
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter

from lei_signal.copilot.experience import query_experience
from lei_signal.market_context import market_mood
from lei_signal.market_context.sentiment_signals import OBSERVATION_NOTE_CN, latest_completed_cn_day as _latest_completed_cn_day

router = APIRouter(prefix="/api/sentiment", tags=["sentiment"])


@router.get("/dashboard")
def dashboard() -> dict:
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout  # noqa: PLC0415

    pool = ThreadPoolExecutor(max_workers=3)
    f_breadth = pool.submit(market_mood.us_breadth)
    f_vix = pool.submit(market_mood.vix_level)
    f_appetite = pool.submit(market_mood.us_risk_appetite)
    cn = market_mood.cn_mood()

    def _safe(fut, timeout_s: float = 4.0) -> dict:
        try:
            return fut.result(timeout=timeout_s)
        except (FutureTimeout, Exception):  # noqa: BLE001
            return {"ok": False, "note_cn": "外部行情拉取超时，暂留空"}

    us_mood = {
        "breadth": _safe(f_breadth, 4.0),
        "vix": _safe(f_vix, 3.0),
        "risk_appetite": _safe(f_appetite, 3.0),
    }
    pool.shutdown(wait=False)
    return {
        "cn_mood": cn,
        "us_mood": us_mood,
        "us_survey": market_mood.us_survey_latest(),
        "sector_heat": market_mood.sector_heat_boards(),
        "sector_boards": market_mood.sector_boards_view(),
        "us_sector_boards": market_mood.us_sector_boards_view(),
        "market_structure": market_mood.market_structure(),
        "action": market_mood.build_action(),
        "disclaimer_cn": (
            "情绪面仅作环境与状态参考：只描述市场氛围，"
            "不参与技术判定、不构成买卖点。阈值来源在各项内标注"
            "（本系统回测 / 外部实证引用）。"
        ),
    }


@router.get("/board/{code}")
def board_profile(code: str) -> dict:
    """单板块情绪画像：自身热度/相对热度/趋势档位/信号 + 语义读法。"""
    return market_mood.board_profile(code)


@router.get("/board/{code}/chart")
def board_chart(code: str) -> dict:
    """单板块「价格 × 情绪」对照图序列（板块卡点开的抽屉）。"""
    return market_mood.board_chart_series(code)


@router.get("/us-board/{key}/chart")
def us_board_chart(key: str) -> dict:
    """美股行业「价格 × 宽度」对照图序列。"""
    return market_mood.us_sector_chart(key)


@router.get("/confidence")
def confidence() -> dict:
    """历史研究查阅。小单热度与冰点形态使用统一的有效历史结论。"""
    p = Path(__file__).resolve().parents[4] / "configs" / "sentiment_evidence.json"
    if not p.exists():
        return {"available": False}
    evidence = json.loads(p.read_text(encoding="utf-8"))
    names = {"heat_alarm": "强势板块小单流入观察", "icepoint_pick": "低参与形态观察"}
    for regime, name in names.items():
        match = {"signal": "sentiment_regime", "regime": regime}
        findings = query_experience(match).get("items") or []
        verified = next((
            item for item in findings if item.get("evidence_status") == "verified"
            and all((item.get("match") or {}).get(k) == v for k, v in match.items())
        ), None)
        evidence["signals"][regime] = {
            "name_cn": name,
            "available": bool(verified),
            "historical_only": True,
            "action_authorized": False,
            "validation_status": (
                "仅供历史查阅，未获准用于买卖。" if verified else "历史资料暂未核全。"
            ),
            "history": {k: verified[k] for k in ("date", "report", "metrics_cn", "conclusion_cn")}
            if verified is not None else None,
        }
    evidence["environment_layer"]["cn_mood"] = {
        "usage": "逐项查看融资余额和板块价格读数，当前无全A冰点判定。",
    }
    evidence["data_window"] = f"早期账本范围为{evidence['data_window']}。更新后的结论以各条研究原文为准。"
    evidence["for_ai_usage"] = "历史资料沿各研究的适用范围解释，用途以现行发布许可为准。"
    return evidence


@router.get("/light")
def light() -> dict:
    """状态灯（读冻结快照，无网络，供顶部导航轮询）。"""
    a = market_mood.build_action()
    return {"light": a.get("light", "gray"),
            "n_picks": len(a.get("opportunity_cards") or []),
            "n_alarms": len(a.get("alarm_cards") or []),
            "holding_danger": sum(1 for h in a.get("holding_risk") or [] if h["state"] == "danger"),
            "data_as_of": a.get("data_as_of"),
            "available": bool(a.get("available") and a.get("current")),
            "note_cn": a.get("date_note_cn", "")}


@router.get("/alerts")
def alerts() -> dict:
    """全局横幅只发最近已收盘交易日确有实测条件的普通观察。"""
    boards = market_mood.sector_boards_view()
    day = boards.get("data_as_of")
    out = []
    if boards.get("current") and day and day == _latest_completed_cn_day():
        for b in boards.get("boards", []):
            obs = b.get("sig_observation") or {}
            if obs.get("data_as_of") != day or not (obs.get("hot") or obs.get("cold")):
                continue
            kind = "heat" if obs["hot"] else "cold"
            title = "小单流入偏高" if obs["hot"] else "低参与形态观察"
            out.append({"level": "info", "key": f"{kind}-{b['code']}",
                        "title_cn": f"{b['name']} · {title}", "body_cn": obs["note_cn"],
                        "data_as_of": day})
    return {"alerts": out[:4], "data_as_of": day, "note_cn": OBSERVATION_NOTE_CN}
