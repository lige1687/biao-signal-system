"""Project current observations and explicitly approved research into agent-facing views."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any


RESEARCH_ONLY_CN = "历史研究可在研究入口查阅。日常判断只读用户已批准的具体版本。"


def _read_agent_releases(*, repo_root: Path | None) -> dict[str, Any]:
    from lei_signal.research.release_workflow import list_research_releases

    return list_research_releases(surface="agent", repo_root=repo_root)


def load_research_authorization(*, repo_root: Path | None = None) -> dict[str, Any]:
    try:
        result = _read_agent_releases(repo_root=repo_root)
        if not isinstance(result.get("items"), list):
            raise ValueError("invalid release list")
    except (AttributeError, ImportError, OSError, ValueError, sqlite3.Error):
        return {"status": "unavailable", "approved_for_agent": [], "note_cn": "授权记录暂不可读，日常判断没有可引用的研究。"}
    approved = []
    for row in result["items"]:
        if not isinstance(row, dict) or not isinstance(row.get("permissions"), dict):
            continue
        if row["permissions"].get("agent") is not True:
            continue
        ident, version = row.get("id"), row.get("version")
        if not isinstance(ident, str) or not ident.strip() or isinstance(version, bool):
            continue
        if not isinstance(version, (str, int)) or not str(version).strip():
            continue
        approved.append({key: row[key] for key in (
            "id", "version", "title", "stage", "stage_label", "mechanism", "universe", "benchmark", "actual", "limits", "revision",
        ) if key in row})
    return {"status": "read", "approved_for_agent": approved, "note_cn": RESEARCH_ONLY_CN}


def research_resolution_notice(row: dict[str, Any]) -> dict[str, Any]:
    """Keep traceable metadata in continuity without copying findings or actions."""
    return {
        **{key: row.get(key) for key in ("resolution_id", "completed_at", "linked_question_id")},
        "question_cn": "有一条历史研究归档",
        "verdict_cn": "供研究核查",
        "summary_cn": RESEARCH_ONLY_CN,
        "info_state_change_cn": "记录已保存，可按编号查看。",
        "impact_on_review_cn": "日常判断单独核对当前授权。",
        "adoption_status_cn": "历史记录，授权以发布台当前状态为准",
    }


def historical_review_view(session: dict[str, Any]) -> dict[str, Any]:
    """An archived review does not carry forward an approval from its capture date."""
    archive = {key: value for key, value in session.items() if key != "research_authorization"}
    conflict = archive.get("signal_conflict_audit")
    if isinstance(conflict, dict):
        archive["signal_conflict_audit"] = {key: value for key, value in conflict.items() if key != "research_authorization"}
    return {
        **archive,
        "research_use_only": True,
        "research_scope_cn": "这是历史复盘原始记录。当前研究权限须重读最新授权。",
    }


def observed_funds(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: row.get(key) for key in ("code", "name", "premium_pct", "nav_date")} for row in rows]


def observed_macro(snapshot: dict[str, Any]) -> str:
    if not snapshot:
        return "市场信号资料缺失，当前读数待更新。"
    readings = []
    for scope, key in (("国内", "cn_lit"), ("美国", "us_lit")):
        count = snapshot.get(key)
        readings.append(f"{scope}观察项亮起 {count} 项" if isinstance(count, int) else f"{scope}观察项读数待更新")
    return f"截至 {snapshot.get('as_of') or '日期待核'}，{'，'.join(readings)}。亮灯数仅记录当前读数。"


def observed_semiconductor(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if not snapshot:
        return None
    return {
        "as_of": snapshot.get("as_of"),
        "ruler_checklist": [{key: row.get(key) for key in ("name_cn", "value_cn", "as_of")}
                            for row in snapshot.get("ruler_checklist") or []],
    }


def review_observations(snapshot: dict[str, Any], read_at: str) -> list[dict[str, Any]]:
    readings = []
    resonance = snapshot.get("resonance") or {}
    for key, title in (("cn", "国内市场信号读数"), ("us", "美国市场信号读数")):
        if resonance.get(f"{key}_lit") is not None:
            measure = {"lit_count": resonance[f"{key}_lit"], "observed_count": resonance.get(f"{key}_total")}
            readings.append((f"{key}-signal-readings", title, f"当前有 {measure['lit_count']} 项亮灯。",
                             "macro_beacon_signals", resonance.get("as_of"), "当前观察项亮灯计数", measure))
    funds = observed_funds(snapshot.get("high_premium_etfs", []))
    if funds:
        text = "、".join(f"{row['name']}（{row['premium_pct']:+.2f}%）" for row in funds[:4])
        readings.append(("cross-border-high-premium", "跨境场内基金溢价读数", text, "cross_border_premium",
                         funds[0].get("nav_date"), "场内价相对净值的差额", funds))
    broad = snapshot.get("broad_core") or []
    if broad:
        prices = [{key: row.get(key) for key in ("name", "code", "as_of", "ret_20d_pct", "dd_1y_pct")} for row in broad]
        readings.append(("broad-price-readings", "宽基基金近期涨跌", f"共读到 {len(prices)} 只宽基基金的价格变化。",
                         "quant_fund_tracker", prices[0].get("as_of"), "基金近期价格变化", prices))
    return [
        {"topic_id": ident, "title_cn": title, "fact_observation_cn": text, "assets_cn": [],
         "research_evidence_cn": RESEARCH_ONLY_CN, "ai_inference_cn": "本条保留当前读数和日期。",
         "evidence_stage": "资料观察", "opposing_evidence": [], "unknowns_cn": [],
         "supporting_evidence": [], "philosophy_fit_cn": "",
         "evidence_refs": [{"source_id": source, "label_cn": title, "data_date": day, "read_at": read_at,
                            "formula_or_scope_cn": scope, "raw_value": raw}]}
        for ident, title, text, source, day, scope, raw in readings
    ]


def decision_questions(snapshot: dict[str, Any], release: dict[str, Any]) -> dict[str, Any]:
    approved = release["approved_for_agent"]
    option_id = "opt-keep-plan"
    reason = "延续你已经确认的计划。遇到新的交易问题，先核当日读数和可用证据。"
    return {
        "q1_current_view_cn": observed_macro(snapshot),
        "q2_what_matters_most": {
            "dominant_evidence_cn": ("可引用下列已批准版本，使用时核对对象、用途及边界。" if approved
                                     else "目前没有可用于日常判断的已批准研究版本。"),
            "strongest_counterevidence_cn": "历史方案的适用性和反例可在研究入口对照。",
            "temporarily_ignore_cn": ["尚无日常判断授权的研究结论"],
            "approved_research": approved,
        },
        "q3_meaning_for_you_cn": "可继续核对价格、溢价、资料日期，以及你已确认的安排。",
        "q4_options_and_lean": {
            "ai_preferred_option_id": option_id,
            "ai_lean_reason_cn": reason,
            "options": [{"option_id": option_id, "title_cn": "按你已确认的计划处理", "is_ai_preferred": True,
                         "fit_cn": "适合已有明确安排的事项", "cost_cn": "需要对变化了的事实重新核对"}],
            "continue_observing_spec": {
                "waiting_for_cn": "等缺失行情更新，或与你关心的用途相符的研究版本获准。",
                "why_worth_waiting_cn": "新读数和明确授权能让下一次判断有据可查。",
                "waiting_cost_cn": "等待期间市场价格和实际买入成本可能变化。",
                "revisit_triggers_cn": ["资料更新、原计划条件变化，或相关研究获得当前用途授权"],
            },
            "what_would_change_view_cn": "实时事实变化或新增可引用研究时重看。",
        },
    }


def decision_safe_conflict(audit: dict[str, Any], release: dict[str, Any] | None = None) -> dict[str, Any]:
    """Keep current measurements and data checks while withholding embedded historical judgments."""
    release = release if release is not None else load_research_authorization()
    state = audit.get("adjudication_state")
    blocked = state == "BLOCKED_BY_DATA_GAP"
    state_cn = "关键读数缺失，等待更新" if blocked else "已核对读数，研究判断单独核授权"
    completion = "BLOCKED_BY_DATA_GAP" if blocked else "COMPLETED_INSUFFICIENT_EVIDENCE"
    dissent = {
        "current_lean_cn": state_cn,
        "strongest_counterevidence_cn": RESEARCH_ONLY_CN,
        "what_would_change_view_cn": "缺失读数更新或相关用途新增已批准版本时复核。",
    }
    definitions = []
    for signal in audit.get("signal_definitions") or []:
        questions = signal.get("six_questions") or {}
        definitions.append({
            **{key: signal.get(key) for key in ("signal_key", "canonical_key", "title_cn", "market", "cluster_label_cn",
                                               "live_value_cn", "live_as_of", "data_credibility", "data_credibility_cn")},
            "weekly_workflow_role_cn": "当前读数",
            "six_questions": {
                "q1_target_object": questions.get("q1_target_object"),
                "q2_question_answered": "记录当前来源的数值或状态。",
                "q3_lookback_vs_horizon": "预测期限随获准研究版本查阅。",
                "q4_date_and_caliber": signal.get("live_as_of") or "日期缺失",
                "q5_evidence_and_data_credibility": signal.get("data_credibility_cn"),
                "q6_failure_modes": RESEARCH_ONLY_CN,
            },
        })
    relations = {}
    for key, relation in (audit.get("signal_relations") or {}).items():
        is_blocked = relation.get("completion_status") == "BLOCKED_BY_DATA_GAP"
        relations[key] = {
            "signal_key": key, "title_cn": relation.get("title_cn"),
            "completion_status": "BLOCKED_BY_DATA_GAP" if is_blocked else "COMPLETED_INSUFFICIENT_EVIDENCE",
            "completion_status_cn": "数据待更新" if is_blocked else "读数观察",
            "data_credibility_cn": relation.get("data_credibility_cn"),
            "opposing_signals_cn": [], "conflict_type_cn": "资料核对", "explanation_cn": "当前关系只显示读数和来源状态。",
            "supporting_cn": relation.get("data_credibility_cn") or "可核对已加载的来源和日期。", "opposing_cn": "",
            "change_condition_cn": dissent["what_would_change_view_cn"],
            "research_status_cn": "交易用途单独核授权", "research_summary_cn": RESEARCH_ONLY_CN, "last_review": None,
        }
    conflicts = [row for row in (audit.get("conflicts") or []) if row.get("conflict_type") == "data_or_caliber_issue"]
    dedup = {key: {"raw_lit_count": data.get("raw_lit_count"), "independent_cluster_count": data.get("independent_cluster_count"),
                   "dedup_summary_cn": "同类来源合并展示。"} for key, data in (audit.get("deduplication") or {}).items()}
    for market in ("all", "cn", "us"):
        dedup.setdefault(market, {"raw_lit_count": 0, "independent_cluster_count": 0, "dedup_summary_cn": "暂无读数。"})
    return {
        "schema_version": "signal-conflict-governance/2.3", "audited_at": audit.get("audited_at", ""),
        "case_title_cn": "信号读数和数据核对", "adjudication_state": "BLOCKED_BY_DATA_GAP" if blocked else "INSUFFICIENT_TO_ADJUDICATE",
        "adjudication_state_cn": state_cn, "completion_status": completion, "completion_status_cn": state_cn,
        "coverage_manifest": audit.get("coverage_manifest") or {}, "deduplication": dedup,
        "conflicts": conflicts, "conflict_count": len(conflicts), "signal_definitions": definitions,
        "signal_relations": relations, "last_review_continuity": None, "constructive_dissent": dissent,
        "five_point_synthesis": {
            "p1_headline_verdict_cn": state_cn, "p2_why_coexist_and_dedup_cn": "同类来源合并展示。",
            "p3_strongest_counterevidence_cn": dissent["strongest_counterevidence_cn"],
            "p4_worth_changing_plan_cn": "当前读数只作资料核对。",
            "p5_what_changes_view_cn": dissent["what_would_change_view_cn"],
        },
        "research_authorization": release,
    }
