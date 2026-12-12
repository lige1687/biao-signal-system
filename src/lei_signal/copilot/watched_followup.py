"""Read-only resolution of a user's saved research links. Do not parse arbitrary prose."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WatchText:
    title: str
    question: str


def saved_text(topic, identity, identity_from_link, prefix, separator):
    """A title may change. The saved link and version must still agree, including after rename."""
    raw, sep, url = topic.rpartition(" · ")
    if not sep or identity_from_link(url) != identity or not raw.startswith(prefix + "《"):
        return None
    end = "》（" + identity[1] + "）"
    caption, at, question = raw.partition(separator)
    if not caption.endswith(end) or at and not question.strip():
        return None
    title = caption[len(prefix) + 1 : -len(end)].strip()
    if not title:
        return None
    return WatchText(title, question.strip())


def attach_case(item, catalog, *, expected=False):
    """The case and stage must refer to the exact same row of the same single response."""
    from lei_signal.research.release_case import read_registered_case

    pair = item["id"], item["version"]
    rows = [r for r in catalog["items"] if (r.get("id"), r.get("version")) == pair]
    if len(rows) != 1:
        raise ValueError("原版本不唯一，无法核对。")
    row = rows[0]
    if expected and row.get("evidence_status", {}).get("result_status") != "current":
        raise ValueError("登记结果待核。")
    case = read_registered_case(row)
    if case is not None:
        item["case_followup"] = case
    return item


def bound_release(payload, ident, version, select, *, online=True):
    picked = select(payload, ident, version, online=online)
    if picked.get("selection_status") != "matched" or len(picked["items"]) != 1:
        raise ValueError("没有唯一对应的原版本。")
    item = dict(
        picked["items"][0],
        online_permissions_verified=picked.get("online_permissions_verified") is True,
    )
    return attach_case(item, payload, expected=True)


def match_watches(watched, catalog, *, online, select, query, annotations, view_by_id):
    """No title search over the head catalog. Always resolve saved (ID, version) first."""
    needle = "".join(query.casefold().split())
    items, missing = [], []
    checked = True
    for ident, version in watched:
        saved = annotations[(ident, version)]
        selection = select(catalog, ident, version, online=online)
        match = selection.get("selection_status") == "matched"
        item = selection["items"][0] if match else None
        titles = [r.title for r in saved] + [ident]
        if item:
            titles.append(item["title"])
        if needle and not any(needle in "".join(label.casefold().split()) for label in titles):
            continue
        if not match:
            missing.append(dict(id=ident, version=version, note_cn="未找到保存的确切版本。"))
            checked = False
            continue
        checked = checked and selection.get("online_permissions_verified") is True
        if item.get("evidence_state") == "needs_review":
            item["watch_note_cn"] = "保留原关注问题，其依赖的资料须复核。"
        old = next((r.title for r in saved if r.title != item["title"]), None)
        if old:
            item["saved_title_cn"] = old
        item["watch_questions_cn"] = list(dict.fromkeys(r.question for r in saved if r.question))
        items.append(item)
    count = len(items) + len(missing)
    selected = bool(needle or view_by_id)
    ambiguous = selected and count > 1
    if ambiguous:
        # Only candidates, never another version's question, numbers or approvals.
        items = [
            {k: r[k] for k in ("id", "version", "title", "saved_title_cn", "web_url") if k in r}
            for r in items
        ]
        checked = False
    elif count == 1 and items:
        attach_case(items[0], catalog)
    status = (
        "ambiguous"
        if ambiguous
        else "not_found"
        if not items
        else "matched"
        if count == 1
        else "catalog"
    )
    result = dict(
        items=items,
        unmatched=missing,
        watched_count=count,
        matching_count=len(items),
        selection_status=status,
        online_permissions_verified=bool(checked and items),
    )
    if ambiguous:
        result["selection_note_cn"] = "同名研究或版本不止一个，请按保存的原链接选择。"
    return result


def focus_snapshot(payload):
    focus = payload.get("current_focus") if isinstance(payload, dict) else None
    version = payload.get("memory_version") if isinstance(payload, dict) else None
    topics = focus.get("topics_cn") if isinstance(focus, dict) else None
    note = focus.get("scope_note_cn") if isinstance(focus, dict) else None
    if (
        type(version) is not int
        or version < 1
        or not isinstance(topics, list)
        or not all(isinstance(topic, str) and topic.strip() for topic in topics)
        or not isinstance(note, str)
    ):
        raise ValueError("共享关注未返回可核对的内容和版本。")
    return topics, note, version


def watched_result(
    topics,
    links,
    watched,
    catalog,
    online,
    memory_version,
    query,
    selected,
    identity_from_link,
    prefix,
    separator,
    select,
    unverified,
):
    annotations = {
        identity: [
            note
            for topic in topics
            if (note := saved_text(topic, identity, identity_from_link, prefix, separator))
        ]
        for identity in watched
    }
    result = match_watches(
        watched,
        catalog,
        online=online,
        select=select,
        query=query,
        annotations=annotations,
        view_by_id=selected,
    )
    if not online:
        note = "已读本机资料，许可须在线核验。"
    elif not watched:
        note = "没有匹配的关注版本，无法核实许可，未查目录。"
    elif not result["matching_count"]:
        note = "没有匹配的已关注版本，无法核实许可。"
    elif not result["online_permissions_verified"]:
        note = result.get("selection_note_cn", unverified)
    else:
        note = "已按保存的版本从本机服务核对。"
    return {
        **result,
        "memory_version": memory_version,
        "read_source_cn": note,
        "read_source": "local_service" if online else "local_research_archive",
        "ambiguous_topics_count": sum(len(matches) > 1 for matches in links),
        "unlinked_topics_count": sum(not matches for matches in links),
    }
