"""Public references are read on demand, separately from reports and permissions."""

import json
from copy import deepcopy
from datetime import datetime

import pytest

from lei_signal.copilot.research_followup import normalize_followup, read_followup
from lei_signal.copilot.research_topics import CONFIG

NOW = datetime.fromisoformat("2026-12-13T00:30:00+08:00")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("这轮复盘有哪些资料来源？", "复盘资料来源"),
        ("研究和信息来源有哪些？", "复盘资料来源"),
        ("这轮复盘的一手来源", "复盘资料来源"),
        ("科创50换股公告原文在哪？", "换股公告来源"),
        ("基金季报原文去哪查？", "基金季报来源"),
        ("研究方法的来源有哪些？", "研究方法来源"),
        ("查来源 易方达基金定期报告原件", "查来源 易方达基金定期报告原件"),
    ],
)
def test_natural_source_route_is_a_public_read_only_on_request(text, expected):
    from lei_signal.copilot.capability_reads import discover

    rows = discover({"question": text})["needs"]
    assert len(rows) == 1
    assert rows[0]["candidate_ids"] == ["research-search"]
    assert rows[0]["status"] == "candidates" and not rows[0]["reference_check"]["missing"]
    assert rows[0]["read_scenarios"] == [dict(query=expected, research_scope="followup")]


@pytest.mark.parametrize(
    "text",
    [
        "基金季报能不能买？",
        "这轮复盘还有什么没核完？",
        "不要查来源 易方达",
        "今天有哪些新消息？",
        "我的持仓来源有哪些",
        "2025年的基金季报原文去哪查",
        "研究方法来源都已授权吗",
        "查来源并帮我订阅",
    ],
)
def test_no_origin_expansion_on_silent_or_unrelated_intent(text):
    from lei_signal.copilot.research_origins import origin_question

    assert origin_question(text) is None


def put(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(value, ensure_ascii=False))


@pytest.fixture
def repo(tmp_path):
    cfg = {
        "schema": 1,
        "topics": [],
        "origins": [
            dict(
                subject="基金季报来源",
                directory_id="example",
                host="example.org",
                section="secondary_url",
                use_cn="核对公布范围。",
            )
        ],
    }
    put(tmp_path / CONFIG, cfg)
    root = tmp_path / "docs/literature-learning"
    item = dict(
        id="example",
        name="示例基金定期报告",
        tier="A",
        category="raw_data_tools",
        cost_tier="free",
        outcome_tag="observe",
        url="https://example.org/summary",
        secondary_url="https://example.org/2026.pdf",
        traces=[
            dict(date="2026-12-13", url="https://example.org/2026.pdf", summary="第12页披露。")
        ],
    )
    put(root / "trusted-sources.v1.json", {"sources": []})
    put(
        root / "intake-pending-review.v1.json",
        {
            "pending_sources": [
                dict(item=item, id=item["id"], name=item["name"], status="pending_user_approval")
            ]
        },
    )
    return tmp_path, root, item


def read(root, subject="基金季报来源"):
    return read_followup(subject, root=root, now=NOW)


def norm(root, raw, subject="基金季报来源"):
    return normalize_followup(raw, {"query": subject, "research_scope": "followup"}, root=root)


def test_public_reference_rebinds_on_actual_promotion_and_never_uses_unregistered_source(repo):
    base, root, item = repo
    raw = read(base)
    out = norm(base, raw)
    assert (
        out["facts"]["research_use_only"]
        and out["facts"]["origins"][0]["status"] == "pending_review"
    )
    assert out["facts"]["origins"][0]["url"] == item["secondary_url"]
    assert out["status"] == "available"
    forged = deepcopy(raw)
    forged["data"]["facts"]["origins"][0]["status"] = "listed"
    with pytest.raises(ValueError):
        norm(base, forged)
    put(root / "trusted-sources.v1.json", {"sources": [item]})
    assert norm(base, read(base))["status"] == "unavailable"
    put(root / "intake-pending-review.v1.json", {"pending_sources": []})
    with pytest.raises(ValueError):
        norm(base, raw)
    assert norm(base, read(base))["facts"]["origins"][0]["status"] == "listed"
    put(root / "trusted-sources.v1.json", {"sources": []})
    assert norm(base, read(base))["status"] == "unavailable"


@pytest.mark.parametrize(
    "field,value",
    [
        ("secondary_url", "https://other.invalid/2026.pdf"),
        ("secondary_url", "https://example.org/next.pdf"),
        ("secondary_url", "https://example.org/a?key=value"),
        ("cost_tier", "paid_todo"),
        ("outcome_tag", "warning"),
        ("tier", "warning"),
        ("traces", []),
    ],
)
def test_unbound_or_disallowed_reference_cannot_be_listed(repo, field, value):
    base, root, item = repo
    file = root / "intake-pending-review.v1.json"
    data = json.loads(file.read_text())
    data["pending_sources"][0]["item"][field] = value
    put(file, data)
    out = norm(base, read(base))
    assert out["status"] == "unavailable" and not out["sources"] and not out["facts"]


def test_named_source_must_be_unique_and_directory_state_must_be_known(repo):
    base, root, item = repo
    q = "查来源 示例基金定期报告"
    assert norm(base, read(base, q), q)["facts"]["origins"][0]["status"] == "pending_review"
    put(root / "trusted-sources.v1.json", {"sources": [dict(item, id="other")]})
    assert norm(base, read(base, q), q)["status"] == "unavailable"
    (root / "intake-pending-review.v1.json").write_text("broken")
    assert norm(base, read(base))["status"] == "unavailable"


def test_catalog_and_announcement_have_independent_failures_and_versions(repo):
    import hashlib

    base, root, item = repo
    config = json.loads((base / CONFIG).read_text())
    cfg = config["origins"][0]
    cfg["url_sha256"] = hashlib.sha256(item["secondary_url"].encode()).hexdigest()
    config["origins"].append(
        dict(
            subject="换股公告来源",
            report_topic="指数样例",
            anchor="发布单位公告",
            host="example.org",
            published_on="2026-11-27",
            use_cn="核对公告日期。",
        )
    )
    report = "docs/experiments/test-notice-2026-12-11.md"
    body = "# 试用报告\n\n## 说明\n\n[发布单位公告](https://example.org/notice)\n"
    digest = hashlib.sha256(body.encode()).hexdigest()
    config["topics"] = [
        dict(
            label="指数样例",
            subjects=[["指数样例"]],
            report=report,
            report_sha256=digest,
            heading="说明",
            observed_through="2026-12-11",
            reader="event",
            event=dict(earliest_at="2026-12-14T15:00:00+08:00", next_cn="收盘核对。"),
        )
    ]
    put(base / CONFIG, config)
    put(
        base / "docs/experiments/registry.json",
        dict(
            entries={
                report: dict(sha256=digest, execution_status="completed", executed_at="2026-12-11")
            }
        ),
    )
    (base / report).write_text(body)
    q = "复盘资料来源"
    out = norm(base, read(base, q), q)
    assert out["status"] == "available"
    assert [i["status"] for i in out["facts"]["origins"]] == ["pending_review", "cited"]
    (base / report).write_text(body + "版本更改。")
    out = norm(base, read(base, q), q)
    assert out["status"] == "partial" and out["facts"]["unverified"] == ["换股公告来源"]
    assert out["sources"] == [item["secondary_url"]]
    file = root / "intake-pending-review.v1.json"
    j = json.loads(file.read_bytes())
    a = j["pending_sources"][0]["item"]
    a["secondary_url"] = a["traces"][0]["url"] = "https://example.org/new-fund.pdf"
    put(file, j)
    assert norm(base, read(base, q), q)["status"] == "unavailable"


def test_asking_for_a_specific_unidentified_fund_is_still_ambiguous():
    from lei_signal.copilot.capability_references import reference_check

    for ask in ["这只基金的季报是什么？", "这只基金的前十大持仓", "基金的净值呢？"]:
        assert "symbol" in reference_check(ask, ask)["missing"]
    phrase = "查来源 易方达基金定期报告原件"
    assert not reference_check(phrase, phrase, previous_question="查看510300的净值")[
        "resolved"
    ].get("symbol")
