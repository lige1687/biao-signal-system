"""All data are disposable examples. No active jobs, web APIs, browser, or user state."""

from __future__ import annotations

import json

import pytest

from lei_signal.research import deep_research as inbox
from lei_signal.research import gemini_receipt as receive
from lei_signal.research import notebook_index as index

SLOT = "participation"
CID = "0a01a0a01a0a0001"
META = ("weekly-paper", SLOT, CID)
Q = "原来的市场宽度深度研究进度"
TITLE = "不同市场参与比例的原文比较"


def fake_report():
    return dict(
        format="雷系统谷歌成稿核对版1",
        title=TITLE,
        headings=[TITLE, "样本"],
        body=TITLE
        + "\n样本\n比较宽基指数与样本中各公司的参与情况。数据为示例。\n公司\t占比\n模拟一\t50%\n",
        tables=[[["公司", "占比"], ["模拟一", "50%"]]],
        used=[{"title": "公开论文", "href": "https://example.org/public.pdf"}],
    )


def store(data, base):
    wire = json.dumps(data, ensure_ascii=False)
    return receive.receive(wire, TITLE, *receive.units(wire), folder=base / "gemini-receipts")


@pytest.fixture()
def place(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    monkeypatch.setattr(index, "BASE", base)
    route = base / "macro-notebook-20261223"
    route.mkdir()
    entry = route / "entry.md"
    catalogue = route / "verified-sources.json"
    catalogue.write_text('{"book":"宏观模型","schema":1,"records":[]}')
    work = base / META[0] / "working.json"
    work.parent.mkdir()
    entry.write_text(str(work) + "\n")
    job = {
        SLOT: {"url": "https://gemini.google.com/u/2/app/" + CID, "unchanged": "没有发送给外部"},
        "receipt_book": "宏观模型",
        "topic_checkpoints": {
            SLOT: {
                "topic": "宽度证据复核",
                "stage": "pending",
                "checked": "2025-01-01T00:00:00+08:00",
                "terms": ["宽度", "市场参与比例"],
            }
        },
        "other": {"stage": "pending"},
    }
    work.write_text(json.dumps(job, ensure_ascii=False))
    work.chmod(0o600)
    monkeypatch.setattr(index, "INDEX", catalogue)
    return base, catalogue, work


def view(place):
    return index.prior_work(Q, index=place[1])[0]


def test_pending_received_and_book_are_distinct(place):
    base, _, file = place
    old = file.read_bytes()
    assert "未见成稿" in view(place)["stage"]
    saved = store(fake_report(), base)
    assert "saved" not in view(place)
    assert "已登记" in receive.bind_receipt(META, saved, base)
    first = file.read_bytes()
    assert first != old and json.loads(first)["other"] == json.loads(old)["other"]
    assert next(file.parent.glob("before-receipt-*.json")).read_bytes() == old
    row = view(place)
    assert "归本待核" in row["stage"] and row["saved"]["title"] == TITLE
    assert row["saved"]["references"] == 1 and row["saved"]["tables"] == 1
    assert "已有同版" in store(fake_report(), base)["state"]
    assert "已有同一版本" in receive.bind_receipt(META, saved, base)
    assert file.read_bytes() == first and len(list((base / "gemini-receipts").glob("*.json"))) == 1
    # A status string alone must never turn personal notes into a delivered report.
    modified = json.loads(first)
    modified["topic_checkpoints"][SLOT]["stage"] = "book_verified"
    file.write_text(json.dumps(modified))
    assert "待核" in view(place)["stage"]
    file.write_bytes(first)
    proof = example_review(saved)
    assert "登记原本" in receive.bind_receipt(META, saved, base, book=proof)
    assert "已入本" in view(place)["stage"]
    confirmed = file.read_bytes()
    assert "未修改" in receive.bind_receipt(META, saved, base, book=proof)
    assert file.read_bytes() == confirmed
    assert "已有同一版本" in receive.bind_receipt(META, saved, base)
    assert "已入本" in view(place)["stage"]
    # Later stale/corrupt data must never turn into verified content.
    payload = base / "gemini-receipts" / (saved["sha256"] + ".json")
    payload.write_bytes(payload.read_bytes() + b" ")
    assert "待核" in view(place)["stage"] and "saved" not in view(place)


def test_foreign_topic_revision_or_source_does_not_replace(place):
    root, _, file = place
    old = file.read_bytes()
    receipt = store(fake_report(), root)
    for other in ((META[0], SLOT, "f" * 16), ("../records", SLOT, CID), (META[0], "missing", CID)):
        with pytest.raises((KeyError, ValueError)):
            receive.bind_receipt(other, receipt, root)
        assert file.read_bytes() == old
    receive.bind_receipt(META, receipt, root)
    first = file.read_bytes()
    new = fake_report()
    new["body"] += " 更新时间已变化。"
    different = store(new, root)
    assert different["sha256"] != receipt["sha256"]
    with pytest.raises(ValueError):
        receive.bind_receipt(META, different, root)
    assert file.read_bytes() == first


@pytest.mark.parametrize(
    ("stage", "expected"),
    [
        ("declined", "没有启动"),
        ("busy", "服务器繁忙"),
        ("planning", "等待核对"),
        ("limited", "受限"),
        ("stopped", "中断"),
        ("unknown", "核原会话"),
    ],
)
def test_no_attachment_to_an_unstarted_task(place, stage, expected):
    base, _, file = place
    job = json.loads(file.read_text())
    job["topic_checkpoints"][SLOT]["stage"] = stage
    file.write_text(json.dumps(job))
    assert expected in view(place)["stage"]
    with pytest.raises(ValueError):
        receive.bind_receipt(META, store(fake_report(), base), base)


@pytest.mark.parametrize(
    "mutation",
    [
        dict(title="其他问题"),
        dict(body=""),
        dict(used=[]),
        dict(analysis="不要接收"),
        dict(used=[dict(title="私有材料", href="https://drive.google.com/item")]),
        dict(used=[dict(title="本机文件", href="http://localhost/file")]),
        dict(tables=[[["另一个没有的表头"]]]),
        dict(headings=["伪造标题"]),
    ],
)
def test_rejects_wrong_content(place, mutation):
    with pytest.raises(ValueError):
        store(dict(fake_report(), **mutation), place[0])
    assert not (place[0] / "gemini-receipts").exists()


def test_transfer_checks_exact_unicode_and_ts(place):
    assert receive.units("中🌍文")[0] == 4
    wire = json.dumps(fake_report(), ensure_ascii=False)
    with pytest.raises(ValueError):
        receive.validate(wire.replace("50%", "51%"), TITLE, *receive.units(wire))
    with pytest.raises(ValueError):
        receive.validate(wire[:-20], TITLE, *receive.units(wire))
    with pytest.raises(ValueError):
        receive.read_one("../file", place[0])


def test_no_private_context_or_automatic_answer(place, monkeypatch):
    def body(query, **kw):
        return dict(
            prior_work=index.prior_work(query, index=place[1], overview=kw.get("overview", False)),
            matches=[
                dict(source="含私人地址 secret", checked="2025-01-01", refs=["not for display"])
            ],
        )

    monkeypatch.setattr(index, "search", body)
    assert inbox.context({"question": Q, "known_at": "2024-09-30"}) is None
    for q in [
        "标普500现在多少",
        "每月定投还要不要继续",
        "我的持仓呢",
        "网页宽度的学术研究",
        "企业ERP软件论文",
        "DR股票怎么交易",
        "笔记本电脑今天价格",
    ]:
        assert inbox.context({"question": q}) is None
    for req in [
        {"question": Q},
        {"question": "那个结果呢？", "previous_question": Q},
        {"question": "自动拿回dr结果的链路还没打通？"},
    ]:
        original = {"verdict": "BLOCK_DUPLICATE", "evidence": [], "open_needs": ["一个待查数字"]}
        copy = inbox.enrich(dict(original), req)
        result = copy.pop("research_context")
        assert copy == original and len(result["tasks"]) == 1
        text = json.dumps(result, ensure_ascii=False)
        assert not any(
            s in text
            for s in [CID, "secret", "url", "working.json", "未发送给外部", "record", "slot"]
        )
        assert result["automatic_callback"] is False
    assert not inbox.context({"question": "黄金的研究论文呢", "previous_question": Q})["tasks"]


def test_explicit_receipt_request_has_metadata_only(place, monkeypatch):
    monkeypatch.setattr(index, "search", lambda *a, **kw: {})
    store(fake_report(), place[0])
    out = inbox.context({"question": "查深度研究《" + TITLE + "》"})
    assert out["saved_candidates"][0]["title"] == TITLE and out["tasks"] == []
    text = json.dumps(out, ensure_ascii=False)
    assert "example.org" not in text and "模拟一" not in text
    assert "saved_candidates" not in inbox.context({"question": "其他研究论文呢"})


@pytest.mark.parametrize(
    ("stage", "report", "action"),
    [
        ("planning", "等待核对", "未确认启动"),
        ("busy", "服务器繁忙", "不能归因为题目"),
        ("declined", "没有启动", "不重投"),
        ("limited", "额度或并发受限", "额外付费"),
        ("stopped", "研究中断", "不重发"),
        ("unknown", "需核原会话", "不重发"),
    ],
)
def test_outcomes_are_not_interchangeable(place, monkeypatch, stage, report, action):
    _, catalogue, work = place
    job = json.loads(work.read_text())
    job["topic_checkpoints"][SLOT]["stage"] = stage
    old = json.dumps(job)
    work.write_text(old)

    def current(query, **kw):
        return dict(
            prior_work=index.prior_work(query, index=catalogue, overview=kw.get("overview", False)),
        )

    monkeypatch.setattr(index, "search", current)
    c = inbox.context({"question": "看起来有一些问法会让dr 拒绝回答， 你着重去规避一下"})
    assert len(c["tasks"]) == 1 and report in c["tasks"][0]["stage"]
    assert action in c["next"]
    assert "saved" not in c["tasks"][0]
    assert work.read_text() == old


def test_local_questions_and_public_review_are_separate():
    evidence = index.question_review([{}, {}], [])
    assert "勿合并" in evidence
    assert "不能推断" in index.question_review([{}, {}], [dict(stage=inbox.REFUSAL)])
    assert "个人资料" in index.question_review([{}], [])


def example_review(saved):
    return dict(
        receipt_sha256=saved["sha256"],
        book="宏观模型",
        source="公开研究一",
        heading=TITLE,
        owner_only=True,
        unique_reopened=True,
        content_checked=True,
        matched_tables=1,
        matched_references=1,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"owner_only": False},
        {"unique_reopened": False},
        {"content_checked": False},
        {"matched_references": 0},
        {"matched_tables": False},
        {"book": "另一本"},
        {"source": "研究核对｜同题笔记"},
        {"receipt_sha256": "e" * 64},
        {"heading": "其他研究"},
        {"source": "https://example.org/"},
        {"unrequested_field": "多余字段"},
    ],
)
def test_rejected_book_evidence_preserves_original(place, change):
    root, _, file = place
    saved = store(fake_report(), root)
    review = example_review(saved)
    with pytest.raises(ValueError):
        receive.bind_receipt(META, saved, root, book=review)
    receive.bind_receipt(META, saved, root)
    initial = file.read_bytes()
    with pytest.raises(ValueError):
        receive.bind_receipt(META, saved, root, book={**review, **change})
    assert initial == file.read_bytes()
    assert "归本待核" in view(place)["stage"]


@pytest.mark.parametrize(
    ("question", "topics"),
    [
        ("验证风险预警的增量价值", ("市场宽度", "波动预测")),
        ("周末风险预警研究怎么了", ("市场宽度", "波动预测")),
        ("验证科技行业盈利修订机会", ("盈利修订", "科技盈利")),
        ("验证定投决策策略", ("定投",)),
        ("盈利修订的验证做完了吗", ("盈利修订",)),
    ],
)
def test_research_entrances_keep_existing_topics(monkeypatch, question, topics):
    queries = []

    def only_words(q, **kwargs):
        queries.append(index.topic_words(q))
        return {}

    monkeypatch.setattr(index, "search", only_words)
    out = inbox.context({"question": question})
    assert out and not out["automatic_callback"]
    assert len(queries) == 1 and all(term in queries[0] for term in topics)
    assert inbox.context({"question": question, "known_at": "2020-02-01"}) is None


def test_topic_expansion_does_not_turn_a_quote_into_a_study():
    assert inbox.context({"question": "今天有风险预警吗"}) is None
    assert inbox.context({"question": "科技盈利下调了，今天买入吗"}) is None
    for t in ("数据库的风险预警", "天气风险预警", "股票市场宽度风险预警的原论文", "昨日风险预警"):
        assert index.topic_words(t) == t
    assert "科技盈利" not in index.topic_words("验证银行业盈利修订机会")


def test_short_paper_name_is_not_substring(monkeypatch):
    record = dict(
        title="波动的比较",
        scope="指数",
        terms=["SHAR"],
        checked="2026-12-24",
        refs=[dict(url="https://example.org/paper", at="表一")],
    )
    data = dict(book="宏观模型", schema=1, records=[record])
    monkeypatch.setattr(index, "verified", lambda *args: True)
    assert not index.lookup(data, "Sharpe ratio 的论文")["matches"]
    assert not index.lookup(data, "research on shares")["matches"]
    assert index.lookup(data, "请核实 SHAR 模型")["matches"]
    monkeypatch.setattr(index, "search", lambda *args, **kwargs: {})
    assert inbox.context({"question": "查宽度和盈利修订的原件"})
    assert inbox.context({"question": "核股债利差原文"})
    assert inbox.context({"question": "企业ERP软件的原文"}) is None
