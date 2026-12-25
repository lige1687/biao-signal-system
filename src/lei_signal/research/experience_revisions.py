"""Resolve explicit revisions of the historical research index."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import date
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

_HEADING = re.compile(r"(?m)^(#{1,6})[ \t]+([^\r\n]+)")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _entry_date(entry: dict) -> date:
    value = entry.get("date")
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"经验 {entry['id']} 缺少有效日期")
    return date.fromisoformat(value)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _report_sections(report: str) -> dict[str, list[str]]:
    headings = list(_HEADING.finditer(report))
    sections = defaultdict(list)
    for index, heading in enumerate(headings):
        end = next(
            (following.start() for following in headings[index + 1:]
             if len(following[1]) <= len(heading[1])),
            len(report),
        )
        sections[heading[2].strip()].append(report[heading.start():end].rstrip("\r\n"))
    return sections


def _registered_sections(report: Any, root: Path, registry_entries: dict, label: str) -> dict[str, list[str]]:
    if not _text(report):
        raise ValueError(f"{label} 缺少报告路径")
    relative = Path(report)
    if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != report:
        raise ValueError(f"{label} 的报告路径无效")
    registration = registry_entries.get(report)
    if not isinstance(registration, dict) or not _text(registration.get("category")):
        raise ValueError(f"{label} 的复核报告未登记")
    if "execution_status" in registration:
        status = registration["execution_status"]
        if not isinstance(status, str) or not (status == "completed" or status.startswith("completed_")):
            raise ValueError(f"{label} 的复核报告在登记簿中尚未完成")
    try:
        source = (root / relative).resolve(strict=True)
    except RuntimeError as exc:
        raise ValueError(f"{label} 的报告路径无法解析") from exc
    if not source.is_relative_to(root) or source.suffix != ".md" or not source.is_file():
        raise ValueError(f"{label} 的复核报告须是仓内原始 Markdown 文件")
    content = source.read_bytes()
    if "sha256" in registration and hashlib.sha256(content).hexdigest() != registration["sha256"]:
        raise ValueError(f"{label} 的复核报告与登记摘要不符")
    return _report_sections(content.decode("utf-8"))


def _verify_revision(entry: dict, root: Path, registry_entries: dict) -> None:
    label = f"经验 {entry['id']}"
    report = entry.get("report")
    reports = {report: _registered_sections(report, root, registry_entries, label)}
    evidence = entry.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        raise ValueError(f"{label} 缺少复核原文段落")
    found_date = False
    cited_sections = set()
    for citation in evidence:
        if not isinstance(citation, dict):
            raise ValueError(f"{label} 的原文引用无效")
        cited_report = citation.get("report", report)
        heading = citation.get("section")
        digest = citation.get("sha256")
        if not _text(cited_report) or not _text(heading) or not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ValueError(f"{label} 的原文报告、标题或摘要无效")
        reference = (cited_report, heading)
        if reference in cited_sections:
            raise ValueError(f"{label} 的原文段落重复")
        cited_sections.add(reference)
        if cited_report not in reports:
            reports[cited_report] = _registered_sections(cited_report, root, registry_entries, label)
        matches = reports[cited_report].get(heading, [])
        if len(matches) != 1:
            raise ValueError(f"{label} 的复核段落缺失或重名：{heading}")
        section = matches[0]
        if hashlib.sha256(section.encode("utf-8")).hexdigest() != digest:
            raise ValueError(f"{label} 的复核段落内容已变：{heading}")
        if cited_report == report and re.search(rf"(?<!\d){entry['date']}(?!\d)", section):
            found_date = True
    if not found_date:
        raise ValueError(f"{label} 的复核日期没有原文依据")

    findings = entry.get("findings")
    if not _text(entry.get("one_liner_cn")) or not isinstance(findings, list) or not findings:
        raise ValueError(f"{label} 缺少复核后的结论")
    for finding in findings:
        if not isinstance(finding, dict):
            raise ValueError(f"{label} 的复核结论无效")
        match = finding.get("match")
        if (
            not isinstance(match, dict)
            or not match
            or not all(_text(key) and _text(value) for key, value in match.items())
            or finding.get("direction") not in ("positive", "negative", "neutral", "conditional")
            or finding.get("confidence") not in ("defined", "observed")
            or not all(_text(finding.get(field)) for field in ("metrics_cn", "conclusion_cn"))
        ):
            raise ValueError(f"{label} 的复核结论缺少有效条件、方向或依据")


def resolve_experience_entries(
    entries: list[dict], *, repo_root: str | Path, registry_entries: dict,
) -> list[dict]:
    """Return effective entries in input order, with verifiable revision provenance.

    The index retains its original records. A valid successor replaces only the
    entry IDs it names. Invalid revisions fail closed so no caller can silently
    quote a predecessor after its evidence is challenged.
    """
    if not isinstance(entries, list):
        raise ValueError("经验索引条目须为列表")
    root = Path(repo_root).resolve()
    by_id: dict[str, dict] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not _text(entry.get("id")):
            raise ValueError("经验索引有条目缺少有效标识")
        entry_id = entry["id"]
        if entry_id in by_id:
            raise ValueError(f"经验索引标识重复：{entry_id}")
        by_id[entry_id] = entry

    predecessors: dict[str, list[str]] = {}
    successor: dict[str, str] = {}
    for entry_id, entry in by_id.items():
        if "supersedes" not in entry and "evidence" not in entry:
            continue
        parents = entry.get("supersedes")
        if isinstance(parents, str):
            parents = [parents]
        if not isinstance(parents, list) or not parents or not all(_text(parent) for parent in parents):
            raise ValueError(f"经验 {entry_id} 缺少明确的取代关系")
        if len(set(parents)) != len(parents):
            raise ValueError(f"经验 {entry_id} 重复引用旧版本")
        revision_date = _entry_date(entry)
        if revision_date > date.today():
            raise ValueError(f"经验 {entry_id} 的复核日期尚未来到")
        for parent in parents:
            if parent not in by_id:
                raise ValueError(f"经验 {entry_id} 取代的旧版本不存在：{parent}")
            if parent in successor:
                raise ValueError(f"经验 {parent} 有多个直接后续版本")
            if revision_date < _entry_date(by_id[parent]):
                raise ValueError(f"经验 {entry_id} 的复核日期早于旧版本")
            successor[parent] = entry_id
        if not isinstance(registry_entries, dict):
            raise ValueError("实验报告登记簿条目无效")
        _verify_revision(entry, root, registry_entries)
        predecessors[entry_id] = parents

    try:
        order = {entry_id: i for i, entry_id in enumerate(TopologicalSorter(predecessors).static_order())}
    except CycleError as exc:
        raise ValueError("研究版本之间不能互相取代") from exc

    effective = []
    for entry_id, entry in by_id.items():
        if entry_id in successor:
            continue
        pending = list(predecessors.get(entry_id, []))
        history = []
        while pending:
            parent = pending.pop()
            old = by_id[parent]
            history.append({key: old.get(key) for key in ("id", "date", "report")})
            pending.extend(predecessors.get(parent, []))
        history.sort(key=lambda old: (old["date"], order[old["id"]]))
        effective.append({
            **entry,
            "evidence_status": "verified" if entry_id in predecessors else "legacy",
            "revision_history": history,
        })
    return effective
