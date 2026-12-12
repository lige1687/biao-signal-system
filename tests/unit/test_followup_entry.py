"""The three public examples are fixtures for a routing problem, not forecasting trials."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

from lei_signal.copilot import research_questions
from lei_signal.copilot.public_question_read import collect

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".agents/skills/lei-system-chat/scripts/query.py"
SPEC = spec_from_file_location("flow_entry", SCRIPT)
query = module_from_spec(SPEC)
SPEC.loader.exec_module(query)
SIX = "9月30日国内六项防线全亮，后来怎么样，能用到日常吗？"
CLOCK = "20项提醒什么时候能评成绩？原来记下的收盘价对吗？"
LIST = "科创50换了五只股票，换名单本身有多少影响？首日核过了吗？"


@pytest.mark.parametrize(
    "first,second,topic",
    [
        (SIX, "那60天的结果出来了吗？", "国内六项防线全亮"),
        (CLOCK, "这些提醒能拿来判断买卖吗？", "20项提醒"),
        (LIST, "那明天收盘后还要核什么？", "科创50换股"),
    ],
)
def test_existing_entry_and_followup_have_one_bound_read(first, second, topic):
    from lei_signal.copilot.capability_reads import discover

    for request in [{"question": first}, {"question": second, "previous_question": first}]:
        guide = discover(request)
        assert guide["needs"]
        for step in guide["needs"]:
            assert step["candidate_ids"] == ["research-search"]
            assert step["status"] == "candidates"
            assert step["read_scenarios"] == [dict(query=topic, research_scope="followup")]


def test_explicit_scope_only_and_no_implicit_private_or_current_beliefs():
    for other, prev in [
        ("今天科创50收盘是多少？", CLOCK),
        ("科创50换手率多高？", None),
        ("120项提醒成绩怎么样？", None),
        ("上次那项怎样了？", SIX + CLOCK),
        ("那60日到了吗？", None),
        ("能帮我下单吗？", SIX),
        ("我账户里多少钱？", LIST),
        ("用上周已知的资料能判断吗？", SIX),
        ("2024年9月30日国内六项防线全亮后来怎样？", None),
        ("科创50换股这条第二版验过了吗？", None),
        ("查20项提醒当时已经能看到什么？", None),
        ("510300收盘价对吗？", CLOCK),
    ]:
        assert not any(
            r.get("research_scope") == "followup"
            for r in research_questions.scenarios(other, other, prev)
        ), other
    assert (
        research_questions.scenarios("科创50换名单影响如何", "科创50换名单影响如何", CLOCK)[0][
            "query"
        ]
        == "科创50换股"
    )


def test_mixed_auto_read_keeps_public_and_research_separate_and_does_not_expand_permissions():
    def discover(req, repo):
        def step(query, kind, scope):
            opt = {"query": query, "research_scope": scope} if scope else {}
            return dict(
                text=query,
                candidate_ids=[kind],
                other_candidates=0,
                status="candidates",
                read_scenarios=[opt],
            )

        return dict(
            routes=[
                dict(
                    id="research-search",
                    result_kind="historical_research",
                    execution_mode="structured_read",
                ),
                dict(
                    id="research-releases-agent",
                    result_kind="owner_permission_record",
                    execution_mode="structured_read",
                ),
                dict(
                    id="market-facts", result_kind="public_fact", execution_mode="structured_read"
                ),
            ],
            needs=[
                step("甲", "research-search", "followup"),
                step("乙", "research-search", "effective"),
                step("丙", "research-releases-agent", None),
                step("丁", "market-facts", None),
            ],
        )

    def read(req, repo):
        assert [n["text"] for n in req["needs"]] == ["甲", "丁"]
        return dict(
            distinct_calls=2,
            open_needs=[],
            unsubmitted_needs=[],
            needs=[
                dict(
                    n,
                    status="available",
                    facts={"research_use_only": True} if n["text"] == "甲" else {"label": "market"},
                )
                for n in req["needs"]
            ],
        )

    out = collect({"question": "混合提问"}, discover_fn=discover, read_fn=read)
    assert [r["tool"] for r in out["evidence"]] == ["market-facts"]
    assert out["research_evidence"][0]["facts"]["research_use_only"]
    assert [r["text"] for r in out["open_needs"]] == ["乙", "丙"]


class Focus:
    """Local memory double, never reads or writes the installed service."""

    def __init__(self):
        self.rows = []
        self.topics = []
        self.calls = []

    def add(self, ident, version, title, *, old_title=None, head=False):
        row = dict(
            id=ident,
            version=version,
            title=title,
            is_research_head=head,
            stage="tested",
            permission_states={"agent": "unapproved", "daily": "unapproved"},
            permissions={"agent": False, "daily": False},
            evidence_status={"state": "current", "result_status": "current"},
        )
        self.rows.append(row)
        url = query._research_page(ident, version)
        self.topics.append(
            f"关注研究：《{old_title or title}》（{version}） · 想继续核对：{ident}原问题 · {url}"
        )
        return url

    def call(self, path, method="GET", payload=None):
        assert method == "GET" and payload is None
        self.calls.append(path)
        if path == query._FOCUS_HANDOFF:
            return {
                "current_focus": {"topics_cn": self.topics, "scope_note_cn": "暂时"},
                "version": 15,
                "memory_version": 15,
            }
        assert path == query._WATCH_CATALOG
        return dict(surface="research", items=self.rows, permissions_verified=True)


def read_focus(monkeypatch, service, *params):
    monkeypatch.setattr(query, "_online_focus", lambda c: (service.topics, "", 15))
    args = query.parser().parse_args(["watched-research", *params])
    query.validate(args)
    return query._watched_research(service, ROOT, args)


def test_title_change_and_head_do_not_rebind_a_saved_question(monkeypatch):
    stand = Focus()
    url = stand.add("first", "v1", "复核后名称", old_title="同名观察")
    stand.add("second", "v1", "其他观察")
    stand.rows.append(dict(stand.rows[0], title="同名观察", version="v2", is_research_head=True))
    for param, value in [("--link", url), ("--query", "同名观察"), ("--query", "复核后名称")]:
        result = read_focus(monkeypatch, stand, param, value)
        assert result["matching_count"] == 1
        (item,) = result["items"]
        assert (item["id"], item["version"]) == ("first", "v1")
        assert item["watch_questions_cn"] == ["first原问题"]
        assert item["saved_title_cn"] == "同名观察"
        assert item["title"] == "复核后名称"
        assert item["next_step"]
    assert stand.calls.count(query._WATCH_CATALOG) == 3
    assert not read_focus(monkeypatch, stand, "--link", query._research_page("first", "v2"))[
        "items"
    ]


def test_ambiguous_and_missing_watches_never_guess_or_read_other_questions(monkeypatch):
    stand = Focus()
    stand.add("a", "v1", "同名材料")
    stand.add("b", "v1", "同名材料")
    a = read_focus(monkeypatch, stand, "--query", "同名材料")
    assert a["selection_status"] == "ambiguous" and a["matching_count"] == 2
    assert all("case_followup" not in r for r in a["items"])
    assert all(not r.get("watch_questions_cn") for r in a["items"])
    stand.rows.pop()
    b = read_focus(monkeypatch, stand, "--query", "同名材料")
    assert b["selection_status"] != "matched"
    assert b["unmatched"][0]["id"] == "b"
    assert not read_focus(monkeypatch, stand, "--query", "其他题目")["items"]


def test_watch_refuses_invalid_local_links_and_exclusive_filters(monkeypatch):
    stand = Focus()
    for opts in [
        ("--link", "https://example.org/"),
        ("--link", query._research_page("first", "v1"), "--query", "研究"),
        ("--query", "研究", "--id", "first"),
    ]:
        with pytest.raises(ValueError):
            read_focus(monkeypatch, stand, *opts)
    assert not stand.calls


@pytest.mark.parametrize(
    "question,previous,expected",
    [
        ("还差多少天？", SIX, "国内六项防线全亮"),
        ("现在到哪了？", SIX, "国内六项防线全亮"),
        ("9月30号国内6项防线都亮了，后来呢？", None, "国内六项防线全亮"),
        ("国内6项防线同时亮灯后怎样了？", None, "国内六项防线全亮"),
        ("六项全亮后20/60日有结果了吗？", None, "国内六项防线全亮"),
        ("进展呢？", CLOCK, "20项提醒"),
        ("那20天和60天都出来了吗？", CLOCK, "20项提醒"),
        ("还剩多少天能算？", CLOCK, "20项提醒"),
        ("现在什么情况？", LIST, "科创50换股"),
        ("还差什么材料？", LIST, "科创50换股"),
        ("什么时候才知道？", LIST, "科创50换股"),
        ("那明天收盘以后要核对什么？", LIST, "科创50换股"),
    ],
)
def test_short_clarifications_keep_only_one_explicit_reference(question, previous, expected):
    assert research_questions.scenarios(question, question, previous) == [
        dict(query=expected, research_scope="followup")
    ]


@pytest.mark.parametrize(
    "question,previous",
    [
        ("那60天的结果？", LIST),
        ("还有哪个行业可以加仓？", CLOCK),
        ("美股六项全亮后来怎么样", None),
        ("20项提醒今天哪个亮灯？", None),
        ("20项提醒的第三版？", None),
        ("科创50换股可以买了吗？", None),
        ("科创50换股我该不该加仓？", None),
        ("截至2026年9月30日，20项提醒当时成绩如何？", None),
        ("三个月前的20项提醒成绩怎样？", None),
        ("六项全亮的新版呢？", None),
        ("60天有结果吗？", SIX + CLOCK),
        ("接着说，美元汇率多少？", SIX),
        ("科创50换名单在2025年做的结果呢？", None),
        ("20项提醒和六项全亮哪个好？", None),
    ],
)
def test_implicit_action_wrong_market_wrong_horizon_or_named_historical_cutoff_is_not_progress(
    question, previous
):
    assert not any(
        row["research_scope"] == "followup"
        for row in research_questions.scenarios(question, question, previous)
    )


@pytest.mark.parametrize(
    "question",
    [
        "国内六项全亮、20项提醒和科创50换股分别到哪了？",
        "国内六项防线全亮、20项提醒和科创50换股分别到哪了？",
    ],
)
def test_multiple_topics_need_distinct_names_and_a_separate_read_for_each(question):
    options = research_questions.scenarios(question, question)
    assert [o["query"] for o in options] == ["国内六项防线全亮", "20项提醒", "科创50换股"]
    assert all(o["research_scope"] == "followup" for o in options)
    assert not research_questions.scenarios("那60天呢？", "那60天呢？", question)


def test_reader_blocks_backdating_even_when_the_caller_supplies_a_valid_current_selector():
    from lei_signal.copilot.capability_reads import read_plan

    def never(*args):
        pytest.fail("a today-only tool was executed for a historical cutoff")

    out = read_plan(
        dict(
            question=CLOCK,
            known_at="2026-12-01",
            needs=[
                dict(
                    key="r1",
                    text=CLOCK.split("？")[0],
                    tool="research-search",
                    args={"query": "20项提醒", "research_scope": "followup"},
                )
            ],
        ),
        invoke=never,
    )
    assert out["distinct_calls"] == 0 and "r1" in out["open_needs"]


def test_change_of_title_does_not_invalidate_saved_question_for_the_same_version():
    service = Focus()
    service.add("first", "v1", "改名的结果", old_title="先前的标题")
    assert query._watch_questions(service.topics, service.rows[0]) == ["first原问题"]


def test_named_review_queue_is_read_only_and_does_not_impersonate_private_watches():
    from lei_signal.copilot.capability_reads import discover
    from lei_signal.copilot.research_topics import topics

    for text in [
        "这轮复盘还有什么没核完？",
        "这轮研究进度怎么样了？",
        "周复盘的核对进度",
        "这轮复盘的三项核对，哪些还在等资料？",
    ]:
        guide = discover({"question": text})
        options = [
            a["query"]
            for item in guide["needs"]
            for a in item.get("read_scenarios", [])
            if a.get("research_scope") == "followup"
        ]
        assert options == list(topics()), text
        assert all(
            n["status"] == "candidates" and n["candidate_ids"] == ["research-search"]
            for n in guide["needs"]
        )
    for text in [
        "我关注的研究有什么进展？",
        "开始这周复盘",
        "本人上次做了哪些决定？",
        "研究目录全读一遍",
        "这轮复盘有没有买点？",
        "上次那件事怎么样了？",
    ]:
        assert not any(
            o.get("research_scope") == "followup" for o in research_questions.scenarios(text, text)
        )


def test_aggregate_question_does_not_contaminate_the_next_unrelated_topic():
    from lei_signal.copilot.research_topics import resolve_topic

    question = "这轮复盘还有什么没核完？"
    assert resolve_topic("那还有几天？", "那还有几天？", question) is None
    assert resolve_topic("20项提醒呢？", "20项提醒呢？", question) == "20项提醒"
