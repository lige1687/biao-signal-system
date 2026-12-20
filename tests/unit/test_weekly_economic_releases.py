"""Release dates, previous-period definitions, and missing evidence stay intact through the weekly handoff."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess
from zoneinfo import ZoneInfo

import pytest

from lei_signal.public_events import economic_releases as releases, publisher_news, publisher_review


NOW = datetime(2026, 12, 3, 18, 30, tzinfo=ZoneInfo("Asia/Shanghai"))


def source(series):
    cards = json.loads((Path(__file__).resolve().parents[2] / "configs/weekly-economic-releases.v1.json").read_bytes())["sources"]
    return next(r for r in cards if r["weekly_news"]["economic_series"] == series)


def credit_fixture():
    links, docs = [], {}
    for i, (period, date, social, loans) in enumerate([("10月", "2026-11-13", 7.2, 4.6), ("前三季度", "2026-10-14", 7.1, 4.8)]):
        month = 10 - i
        title = f"2026年{period}金融统计数据报告"
        path = f"/diaochatongjisi/116219/116225/{month}/index.html"
        links.append(f'<a href="{path}">{title}</a>')
        docs["https://www.pbc.gov.cn" + path] = (f'<meta charset="utf-8"><meta name="ArticleTitle" content="{title}">'
            f'<meta name="PubDate" content="{date}"><p>2026年{month}月末社会融资规模存量为470万亿元，同比增长{social}%。'
            f'其中，对实体经济发放的人民币贷款余额280万亿元，同比增长{loans}%。</p>').encode()
    docs[releases.INDEX["cn_credit"]] = ('<meta charset="utf-8">' + ''.join(links)).encode()
    return docs


def test_weekly_facts_have_dated_carry_forward_without_repushing_old_releases(tmp_path):
    card = source("cn_credit")
    directory = tmp_path / "catalog"
    directory.write_text(json.dumps({"sources": [card]}))
    docs = credit_fixture()
    then = NOW - timedelta(days=17)
    bundle = publisher_news.collect_publisher_news(tmp_path, then, directory=directory, fetcher=docs.__getitem__)
    events = publisher_news.include_publisher_reports([], bundle)
    assert len(events) == 1
    facts = events[0]["facts"]
    assert facts["period"] == "2026-10" and facts["previous_period"] == "2026-09"
    assert [(m["value"], m["previous"]) for m in facts["measures"]] == [(7.2, 7.1), (4.6, 4.8)]
    prior_url = facts["comparison_url"]
    (tmp_path / "public").mkdir()
    from tests.unit.public_issue_example import publish_example
    publish_example(tmp_path, then, bundle)
    def missing(_):
        raise OSError("offline")
    unavailable = publisher_news.collect_publisher_news(tmp_path, then + timedelta(days=1), directory=directory, fetcher=missing)
    assert unavailable["sources"][card["id"]]["status"] == "unavailable" and unavailable["items"] == bundle["items"]
    today = publisher_news.collect_publisher_news(tmp_path, NOW, directory=directory, fetcher=docs.__getitem__)
    assert today["items"] == [] and today["sources"][card["id"]]["latest_release"]["date"] == "2026-11-13"
    del docs[prior_url]
    partial = publisher_news.collect_publisher_news(tmp_path, then, directory=directory, fetcher=docs.__getitem__)
    assert partial["sources"][card["id"]]["status"] == "partial"
    assert all("previous" not in m for m in partial["items"][0]["facts"]["measures"])


def test_us_table_uses_revised_predecessor_and_eastern_release_time():
    card = source("us_consumption")["weekly_news"]
    url = "https://www.bea.gov/news/2026/personal-income-and-outlays-october-2026"
    index = f'<a href="{url}">Current Release</a>'.encode()
    rows = [["[Percent change from preceding month]"], ["", "September", "October"], ["Real PCE", "0.1", "0.0"],
            ["PCE price index", "0.5", "0.3"], ["PCE price index excluding food and energy", "0.3", "0.3"]]
    cells = "".join("<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows)
    raw = ("<h1>Personal Income and Outlays, October 2026</h1><p>EMBARGOED UNTIL RELEASE AT 8:30 a.m. EST, "
           "Wednesday, November 25, 2026</p><table>" + cells + "</table>").encode()
    docs = {url: raw, card["feed_url"]: index}
    before = NOW.replace(day=25, month=11, hour=21, minute=29)
    with pytest.raises(ValueError, match="尚未公布"):
        releases.read_economic_release(card, before, docs.__getitem__)
    data = releases.read_economic_release(card, before + timedelta(minutes=1), docs.__getitem__)[2]["latest_release"]["facts"]
    assert data["comparison_url"] == url and data["measures"][0]["previous"] == 0.1
    docs[url] = raw.replace(b"September", b"August")
    with pytest.raises(ValueError, match="两个月"):
        releases.read_economic_release(card, NOW, docs.__getitem__)


def test_official_index_rejects_other_news_and_domains():
    title = "2026년 11월 수출입 동향"
    html = (f'<meta charset="utf-8"><a href="https://unrelated.org/kor/article/ATCL3f49a5a8c/150/view">{title}</a>'
            '<a href="/kor/article/ATCL3f49a5a8c/151/view">2026년 11월 정보통신산업(ICT) 수출입 동향</a>'
            f'<a href="/kor/article/ATCL3f49a5a8c/152/view?mno=&amp;pageIndex=1">{title}</a>').encode()
    assert releases.release_links("kr_chips", html) == [(releases.KOREA + "/152/view", title)]


def test_monthly_trend_keeps_a_rebound_separate_from_a_continuous_increase(monkeypatch):
    dates = ["2026-12-01", "2026-11-01", "2026-10-01"]
    periods = ["2026-11", "2026-10", "2026-09"]
    values = [630, 564, 603]
    links = [(f"https://www.motir.go.kr/{i}", str(i)) for i in range(3)]
    monkeypatch.setattr(releases, "release_links", lambda *_: links)
    def article(_, link, now, fetcher):
        i = int(link[1])
        return {"date": dates[i], "url": link[0], "facts": {"period": periods[i], "measures": [
            releases.metric("半导体出口额", values[i], "亿美元", "当月报关金额")]}}
    monkeypatch.setattr(releases, "read_release", article)
    def latest():
        return releases.read_economic_release(source("kr_chips")["weekly_news"], NOW, lambda _: b"test")[2]["latest_release"]["facts"]
    facts = latest()
    assert facts["earlier_period"] == "2026-09" and facts["measures"][0]["direction"] == "金额本期较上期上升"
    values[2] = 530
    assert latest()["measures"][0]["direction"] == "金额连续两个月上升"
    periods[2] = "2026-08"
    gapped = latest()
    assert "earlier_period" not in gapped and gapped["measures"][0]["previous"] == 564


def test_one_search_does_not_claim_full_monthly_review(tmp_path):
    catalog = tmp_path / "catalog"
    catalog.write_text(json.dumps({"sources": []}))
    publisher_review.review_if_due(tmp_path, NOW, directory=catalog, search=lambda *_: ([], 1))
    state = publisher_review.read_review(tmp_path, NOW.date())
    assert state["status"] == "partial" and state["searches"] == 1


def test_neon_reuses_only_existing_local_routes_in_its_child_environment(monkeypatch):
    for key in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(publisher_review, "getproxies", lambda: {
        "http": "http://127.0.0.1:8000", "https": "http://external.example.org:9000"})
    env = publisher_review.search_environment()
    assert env["http_proxy"] == env["HTTP_PROXY"] == "http://127.0.0.1:8000"
    assert "https_proxy" not in env and "HTTPS_PROXY" not in env
    assert "http_proxy" not in publisher_review.os.environ
    monkeypatch.setenv("HTTP_PROXY", "http://existing.example.org:9001")
    assert publisher_review.search_environment()["HTTP_PROXY"] == "http://existing.example.org:9001"


def test_first_broad_review_preserves_the_earlier_same_month_record(tmp_path):
    catalog = tmp_path / "catalog"
    catalog.write_text(json.dumps({"sources": []}))
    legacy = tmp_path / "publisher-reviews" / "2026-12.json"
    legacy.parent.mkdir()
    original = json.dumps({"status": "complete", "attempts": 2, "candidates": [{"homepage": "https://old.example.org"}]})
    legacy.write_text(original)
    def search(_, known):
        assert "old.example.org" in known
        return [], 3
    publisher_review.review_if_due(tmp_path, NOW, directory=catalog, search=search)
    assert publisher_review.read_review(tmp_path, NOW.date())["searches"] == 3
    assert legacy.read_text() == original


def test_timed_out_scout_recovers_only_its_verified_search_conversation(monkeypatch):
    session = "ba7e406f-1f46-471f-bec5-2a2c4b059894"
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        init = {"event": "init", "conversation_id": session, "init": {"model": publisher_review.MODEL}}
        if len(calls) == 1:
            searches = [{"event": "step_update", "step_update": {"state": "DONE", "tool_name": "search_web",
                         "tool_info": {"parameters": {"query": query}}}} for query in ("credit", "capex", "chips")]
            events, code = [init, *searches], 3
        else:
            assert argv[argv.index("--conversation") + 1] == session
            events, code = [init, {"event": "result", "result": {"conversation_id": session, "status": "SUCCESS",
                              "response": '{"candidates":[]}'}}], 0
        return CompletedProcess(argv, code, stdout=b"\n".join(json.dumps(e).encode() for e in events))
    monkeypatch.setattr(publisher_review.subprocess, "run", run)
    assert publisher_review.find_candidates(NOW.date(), set()) == ([], 3)
    assert len(calls) == 2
