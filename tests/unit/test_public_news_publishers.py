"""Regression checks at the trusted directory, daily reader and monthly discovery boundaries."""

import json
from copy import deepcopy
from datetime import date, datetime, timedelta
from email.utils import format_datetime
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import pytest

from lei_signal.public_events import publisher_news, publisher_review, register_publishers

NOW = datetime(2026, 12, 3, 18, 30, tzinfo=ZoneInfo("Asia/Shanghai"))


def put(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content))
    return path


def feed(rows):
    root = ElementTree.Element("rss")
    channel = ElementTree.SubElement(root, "channel")
    for title, age, link in rows:
        item = ElementTree.SubElement(channel, "item")
        for key, val in {"title": title, "link": link, "pubDate": format_datetime(NOW - timedelta(days=age))}.items():
            ElementTree.SubElement(item, key).text = val
    return ElementTree.tostring(root)


def seed():
    return json.loads(register_publishers.DEFAULTS.read_bytes())


def test_shared_card_is_reused_without_touching_other_editors_fields(tmp_path):
    proposal = seed()
    old = {"id": "blog-semianalysis-fab", "category": "business_fund", "url": "https://www.semianalysis.com/",
           "capabilities": ["business_fund", "macro_cycle"], "traces": [{"topic": "另一对话留下的原始记录"}]}
    untouched = {"id": "other", "category": "macro_cycle", "url": "https://example.org/research", "score": 12}
    earnings = {"id": "blog-factset-transcript", "category": "business_fund", "url": "https://insight.factset.com/",
                "secondary_url": "https://thetranscript.substack.com/", "tier": "A"}
    catalog = {"categories": [{"id": "business_fund"}], "sources": [deepcopy(old), deepcopy(untouched), deepcopy(earnings)]}
    register_publishers.enroll(catalog, proposal)
    assert catalog["sources"][1] == untouched
    assert catalog["sources"][0]["capabilities"] == ["business_fund", "macro_cycle", "news_primary"]
    assert old["traces"][0] in catalog["sources"][0]["traces"]
    before = deepcopy(catalog)
    register_publishers.enroll(catalog, proposal)
    assert before == catalog and len(catalog["sources"]) == len(proposal["sources"]) + 1
    assert catalog["sources"][2] == {**earnings, "capabilities": ["business_fund", "news_primary"],
                                     "weekly_news": catalog["sources"][2]["weekly_news"], "traces": catalog["sources"][2]["traces"]}
    assert len(publisher_news.subscriptions(put(tmp_path / "directory.json", catalog))[0]) == len(proposal["sources"])


def test_daily_feed_retains_dated_evidence_and_separates_survey_from_reporter(tmp_path):
    rows = seed()["sources"]
    cards = [next(i for i in rows if i["id"] == key) for key in ("trendforce-chip-news", "culpium-tim-culpan")]
    malformed = {"id": "draft-site", "weekly_news": {"enabled": True, "feed_url": "draft"}}
    directory = put(tmp_path / "directory.json", {"sources": [*cards, malformed]})
    chip = "https://www.trendforce.com/presscenter/news/20261202-002.html"
    author = "https://www.culpium.com/p/chip-fab"
    sources = {
        cards[0]["weekly_news"]["feed_url"]: feed([
            ("3Q26 DRAM revenue rose", 1, chip),
            ("3Q26 DRAM revenue could rise", 2, chip.replace("002", "003")),
            ("3Q26 DRAM revenue rose", 3, "https://example.org/foreign-report"),
            ("3Q26 DRAM revenue rose", 9, chip.replace("002", "004")),
        ]),
        cards[1]["weekly_news"]["feed_url"]: feed([
            ("[Exclusive] Supplier expands", 0, author),
            ("[Opinion] [Exclusive] New plans", 0, author + "-opinion"),
            ("[Exclusive] Executive First Look", 0, author + "-paid-first-look"),
        ]),
    }
    first = publisher_news.collect_publisher_news(tmp_path, NOW, directory=directory, fetcher=sources.__getitem__)
    assert {i["url"] for i in first["items"]} == {chip, author}
    assert first["sources"]["catalog/draft-site"]["status"] == "unavailable"
    assert first["sources"]["trendforce-chip-news"]["status"] == "partial"
    events = publisher_news.include_publisher_reports([], first)
    assert [i["url"] for i in events] == [chip] and events[0]["source"] == "集邦咨询"
    assert publisher_news.include_publisher_reports(events, first) == events
    put(tmp_path / "public/weekly.json", {"publisher_news": first})

    def unavailable(_):
        raise OSError("offline")

    failed = publisher_news.collect_publisher_news(tmp_path, NOW + timedelta(days=1), directory=directory, fetcher=unavailable)
    assert failed["items"] == first["items"]
    assert failed["sources"]["trendforce-chip-news"]["status"] == "unavailable"
    assert failed["sources"]["trendforce-chip-news"]["last_success_at"] == NOW.isoformat(timespec="seconds")
    missing_directory = publisher_news.collect_publisher_news(
        tmp_path, NOW + timedelta(days=1), directory=tmp_path / "absent.json", fetcher=unavailable
    )
    assert missing_directory["items"] == first["items"]
    assert publisher_news.include_publisher_reports([], missing_directory) == events
    assert missing_directory["sources"]["directory"]["status"] == "unavailable"
    disabled = put(tmp_path / "disabled.json", {"sources": []})
    assert publisher_news.collect_publisher_news(tmp_path, NOW, directory=disabled, offline=True)["items"] == []
    expired = publisher_news.collect_publisher_news(tmp_path, NOW + timedelta(days=8), directory=directory, offline=True)
    assert expired["items"] == []
    old_feed = feed([("3Q26 DRAM revenue rose", 80, chip)])
    stale = publisher_news.collect_publisher_news(tmp_path, NOW, directory=directory, fetcher=lambda _: old_feed)
    assert stale["sources"]["trendforce-chip-news"]["status"] == "partial"
    assert "45 天" in stale["sources"]["trendforce-chip-news"]["note"]

    cards[0]["weekly_news"]["include"] = "quarterly capital spending only"
    put(directory, {"sources": cards})
    restricted = publisher_news.collect_publisher_news(tmp_path, NOW, directory=directory, offline=True)
    assert [item["url"] for item in restricted["items"]] == [author]


def monthly_series():
    return {"name": "发布者", "series": "设备订单月报", "kind": "data", "cadence": "monthly",
            "observable": "企业每月填报设备新订单金额", "limitation": "覆盖填报企业，金额未扣价格变化",
            "homepage": "https://news.example.org/", "index": "https://news.example.org/orders",
            "examples": [{"date": "2026-12-02", "url": "https://news.example.org/reports/1",
                          "as_of": "2026-10-31", "metric": "设备订单额", "unit": "万元", "value": 3},
                         {"date": "2026-11-02", "url": "https://news.example.org/reports/2",
                          "as_of": "2026-09-30", "metric": "设备订单额", "unit": "万元", "value": 2}]}


def test_review_runs_once_per_month_and_does_not_subscribe_suggestions(tmp_path):
    directory = put(tmp_path / "directory.json", {"sources": [{"url": "https://www.existing.org/insights"}]})
    candidate = monthly_series()
    calls = []
    def search(today, known):
        calls.append(today)
        assert "existing.org" in known
        return [{**candidate, "homepage": "https://existing.org/"}, candidate], 3

    before = directory.read_bytes()
    for d in (NOW, NOW, NOW + timedelta(days=4), NOW + timedelta(days=32)):
        publisher_review.review_if_due(tmp_path, d, directory=directory, search=search)
    assert len(calls) == 2
    assert publisher_review.read_review(tmp_path, (NOW + timedelta(days=32)).date())["candidates"] == []
    assert publisher_review.read_review(tmp_path, NOW.date())["candidates"] == [candidate]
    assert publisher_review.read_review(tmp_path, NOW.date(), for_weekly=True)["candidates"] == [
        {"name": candidate["name"], "status": "待核实来源"}]
    assert directory.read_bytes() == before
    assert not (tmp_path / "public/weekly.json").exists()


def test_monthly_search_failure_is_visible_and_bounded(tmp_path):
    directory = put(tmp_path / "catalog", {"sources": []})
    def fail(*_):
        raise OSError("provider unavailable")
    def no_new(*_):
        return [], 3
    for days in (0, 1):
        publisher_review.review_if_due(tmp_path, NOW + timedelta(days=days), directory=directory, search=fail)
    state = publisher_review.read_review(tmp_path, NOW.date())
    assert state["attempts"] == 1 and state["status"] == "unavailable" and "candidates" not in state
    publisher_review.review_if_due(tmp_path, NOW + timedelta(days=7), directory=directory, search=no_new)
    state = publisher_review.read_review(tmp_path, NOW.date())
    assert state["status"] == "complete" and state["candidates"] == []
    assert state["attempts"] == 2
    interrupted = publisher_review.month_file(tmp_path, NOW.date())
    put(interrupted, {**state, "status": "running"})
    publisher_review.review_if_due(tmp_path, NOW, directory=directory, search=no_new)
    assert publisher_review.read_review(tmp_path, NOW.date())["status"] == "unavailable"
    with pytest.raises(ValueError):
        publisher_review.public_url("https://localhost/project")
    assert publisher_review.publisher_identity("https://medium.com/@other/x") == "medium.com/@other"


def test_monthly_rejects_old_or_other_publishers_articles():
    candidate = monthly_series()
    candidate["examples"][1]["url"] = "https://other.example.org/y"
    assert not publisher_review.shortlist([candidate], set(), date(2026, 12, 3))
    assert not publisher_review.shortlist([{"name": "缺链接"}, candidate], set(), date(2026, 12, 3))
    candidate["examples"][1].update(date="2025-12-12", url="https://news.example.org/y")
    assert not publisher_review.shortlist([candidate], set(), date(2026, 12, 3))


def test_existing_publisher_can_have_a_different_series_but_samples_must_match():
    candidate = monthly_series()
    known = {"news.example.org"}
    check = lambda item: publisher_review.shortlist([item], known, NOW.date())
    assert check(candidate) == [candidate]
    known.add(publisher_review.index_identity(candidate["index"]))
    assert not check(candidate)
    assert not check({**candidate, "index": candidate["index"] + "?utm_source=letter"})
    known.clear()
    for mismatch in ({"metric": "设备交付额"}, {"unit": "台"}, {"as_of": "2026-10-31"},
                     {"as_of": "2026-06-30"}, {"value": True}):
        changed = deepcopy(candidate)
        changed["examples"][1].update(mismatch)
        assert not check(changed)
    quarter = deepcopy(candidate)
    quarter["cadence"] = "quarterly"
    quarter["examples"][0].update(date="2026-09-02", as_of="2026-08-02")
    quarter["examples"][1].update(date="2026-06-03", as_of="2026-05-03")
    assert check(quarter) == [quarter]
    for point in candidate["examples"]:
        point.update(url=candidate["index"], date="2026-12-02")
    assert check(candidate) == [{**candidate, "history_only": True}]
    candidate["examples"][1]["date"] = "2026-11-02"
    assert not check(candidate)


def test_field_reporter_requires_two_original_observations_and_is_deduped_by_account():
    reporter = {**monthly_series(), "kind": "reporting", "cadence": "event",
                "examples": [{"date": "2026-11-18", "url": "https://news.example.org/a", "firsthand": "作者实访工厂"},
                             {"date": "2026-11-04", "url": "https://news.example.org/b", "firsthand": "作者采访客户采购主管"}]}
    assert publisher_review.shortlist([reporter], set(), NOW.date()) == [reporter]
    assert not publisher_review.shortlist([reporter], {"news.example.org"}, NOW.date())
    del reporter["examples"][1]["firsthand"]
    assert not publisher_review.shortlist([reporter], set(), NOW.date())


def test_factset_earnings_feed_only_passes_earnings_updates_and_revisions():
    entry = next(x for x in seed()["sources"] if x["id"] == "blog-factset-transcript")
    rule = entry["weekly_news"]
    base = "https://insight.factset.com"
    titles = ["S&P 500 Earnings Season Update: November 6, 2026",
              "Analysts Increasing Quarterly EPS Estimates for S&P 500 for 3rd Straight Quarter",
              "Larger Cuts Than Average to EPS Estimates for S&P 500 Companies for Q1",
              "Podcast: S&P 500 Q3 Earnings Update", "Total Nonfarm Payrolls Are Projected to Rise",
              "Will Analysts Lower EPS Estimates for S&P 500 Companies?", "S&P 500 Price/Earnings Ratio"]
    payload = feed([(title, 1, base + "/article-" + str(i)) for i, title in enumerate(titles)])
    articles, _, _ = publisher_news.read_feed(payload, rule, NOW)
    assert [x["title"] for x in articles.values()] == titles[:3]
    items = [{**row, "publisher": rule["publisher"], "source_id": entry["id"], "evidence_type": rule["evidence_type"]}
             for row in articles.values()]
    events = publisher_news.include_publisher_reports([], {"items": items, "sources": {entry["id"]: rule}})
    assert {x["url"] for x in events} == set(articles)


def test_broadcom_authored_results_keep_actuals_separate_from_guidance(tmp_path):
    row = next(x for x in seed()["sources"] if x["id"] == "broadcom-ai-earnings")
    index = row["weekly_news"]["feed_url"]
    pages = {}
    links = []
    for word, q, date_text, number in (("Third", 3, "2026-12-02", 16.7), ("Second", 2, "2026-09-02", 10.8)):
        title = f"Broadcom Inc. Announces {word} Quarter Fiscal Year 2026 Financial Results and Quarterly Dividend"
        path = f"/news-releases/broadcom-inc-announces-{word.lower()}-quarter-fiscal-year-2026-financial-results-and-quarterly-dividend-30200000{q}.html"
        url = "https://www.prnewswire.com" + path
        links.append(f'<a href="{path}">{title}</a>')
        pages[url] = (f'<meta name="author" content="Broadcom Inc."><meta name="date" content="{date_text}T16:15:00-05:00">'
                      f'<meta property="og:url" content="{url}"><h1>{title}</h1>'
                      f'<p>We expect Q{q} AI semiconductor revenue of $99 billion. Q{q} AI semiconductor revenue of ${number} billion grew 50%.</p>').encode()
    pages[index] = ("<a href='/news-releases/broadcom-inc-to-announce-fourth-quarter.html'>to announce</a>"
                    + "".join(reversed(links))).encode()
    directory = put(tmp_path / "directory.json", {"sources": [row]})
    def collect():
        return publisher_news.collect_publisher_news(tmp_path, NOW, directory=directory, fetcher=pages.__getitem__)
    result = collect()
    item, = publisher_news.include_publisher_reports([], result)
    measure, = item["facts"]["measures"]
    assert (measure["value"], measure["previous"]) == (16.7, 10.8)
    assert result["sources"][row["id"]]["latest_release"]["url"] == item["url"]
    pages[item["url"]] = pages[item["url"]].replace(b'author" content="Broadcom Inc.', b'author" content="Other')
    assert collect()["sources"][row["id"]]["status"] == "unavailable"


@pytest.mark.parametrize(
    ("statement", "actual"),
    [
        ("In Q4, AI semiconductor revenue of $16.2 billion increased 46% year-over-year.", 16.2),
        ("In Q4, AI semiconductor revenue of $16.2 billion decreased 17%.", 16.2),
        ("Q4 semiconductor revenue from AI reached $16.2 billion.", 16.2),
        ("Q4 AI semiconductor revenue of $16.2 billion grew 17%.", 16.2),
        ("We forecast Q4 AI semiconductor revenue of $18.9 billion.", None),
        ("Q4 AI semiconductor revenue of $18.9 billion is expected.", None),
        ("In Q4, AI semiconductor revenue of $18.9 billion was projected.", None),
        ("In Q4, AI semiconductor revenue was expected to reach $25 billion.", None),
        ("In Q4, AI semiconductor revenue of $18.9 billion could rise 3%.", None),
        ("In Q3, AI semiconductor revenue of $16.2 billion increased 46%.", None),
        ("In Q4, consolidated revenue of $35.1 billion increased 46%.", None),
        ("In Q4, AI semiconductor revenue of $16.2 million increased 46%.", None),
        ("In Q4, AI semiconductor revenue of $16.2 billion increased 46%. "
         "Q4 AI semiconductor revenue reached $15.8 billion.", None),
    ],
)
def test_broadcom_reported_amount_requires_the_quarter_and_actual_result(statement, actual):
    from lei_signal.public_events.broadcom import read_report

    url = "https://www.prnewswire.com/news-releases/fixture.html"
    raw = (
        '<meta name="author" content="Broadcom Inc.">'
        '<meta name="date" content="2026-12-09T16:15:00-05:00">'
        f'<meta property="og:url" content="{url}">'
        "<h1>Broadcom Inc. Announces Fourth Quarter and Fiscal Year 2026 Financial Results</h1>"
        f"<p>{statement} We expect Q1 AI semiconductor revenue of $19.3 billion.</p>"
    ).encode()
    now = datetime(2026, 12, 12, tzinfo=ZoneInfo("America/New_York"))
    report = read_report((2026, 4), url, now, lambda _: raw)
    assert [m["value"] for m in report["facts"]["measures"]] == ([] if actual is None else [actual])
    assert report["date"] == "2026-12-09" and report["facts"]["period"] == "FY2026 Q4"
