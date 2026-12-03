from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from lei_signal.public_events import commissioning, publisher_news


NOW = datetime(2026, 12, 4, 12, tzinfo=ZoneInfo("Asia/Shanghai"))


def test_smic_checks_actual_quarter_and_units():
    front = ("SEMICONDUCTOR MANUFACTURING INTERNATIONAL CORPORATION. SMIC REPORTS UNAUDITED RESULTS FOR "
             "THE THREE MONTHS ENDED SEPTEMBER 30, 2026. Shanghai, China – November 12, 2026 – SMIC")
    table = """Monthly capacity increased to 1,116,750 standard logic 8-inch equivalent wafers in 3Q26 from
        1,096,500 standard logic 8-inch equivalent wafers in 2Q26.
        3Q26 2Q26 QoQ 3Q25 YoY
        Wafer shipments(1) 3,033,683 2,869,495 5.7% 2,499,465 21.4%
        Utilization rate(2) 97.3% 93.7% 95.8%
        (1) Based on standard logic 8-inch equivalent wafers."""
    released, measures = commissioning.smic_measures(front, table, (2026, 3), NOW)
    assert released == date(2026, 11, 12)
    assert [(m["value"], m["previous"]) for m in measures] == [(1116750, 1096500), (3033683, 2869495), (97.3, 93.7)]
    assert not commissioning.smic_measures(front, table.replace("3Q26 2Q26 QoQ", "3Q26 3Q25 QoQ"), (2026, 3), NOW)[1][1:]
    with pytest.raises(ValueError):
        commissioning.smic_measures(front, table, (2026, 2), NOW)
    with pytest.raises(ValueError):
        commissioning.smic_measures(front + " Comparative dates JUNE 30, 2026", table, (2026, 2), NOW)
    with pytest.raises(ValueError):
        commissioning.smic_measures(front, table, (2026, 3), NOW.replace(month=11, day=11))


def test_epoch_dates_are_publication_dates_and_progress_stays_a_lead():
    def group(label, slug, body):
        return (f'<div class="update-section"><span class="badge-text">{label}</span><ul>'
                f'<li><a href="/data/ai-data-centers/directory/{slug}">{slug}</a> {body}</li></ul></div>')
    def entry(day, groups):
        return f'<article class="update-entry"><div class="eyebrow">{day}</div>{groups}</article>'
    future = entry("Dec. 5, 2026", group("Buildout progress", "future", "became newly operational"))
    today = entry("Dec. 3, 2026", group("Revisions", "corrected", "Compute decreased from 10k to 5k H100e.")
                  + group("Newly added", "new", "listed") + group("Buildout progress", "plan", "Projected power increased from 10 to 20 MW."))
    past = entry("Dec. 2, 2026", group("Buildout progress", "active", "became newly operational with 40 MW.")
                 + group("Buildout progress", "corrected", "Compute increased from 1k to 10k H100e.")
                 + group("Buildout progress", "ramp", "<ul><li>Power increased from 12 to 20 MW.</li></ul>"))
    raw = f'<section id="updates-log">{future}{today}{past}</section>'.encode()
    arts, listed, health = commissioning.read_epoch(NOW, lambda _: raw)
    assert {a["facts"]["stage"] for a in arts.values()} == {"研究方判断开始运行", "研究方更新运行规模估计"}
    assert len(arts) == 2 and all(a["date"] == "2026-12-02" for a in arts.values())
    assert any(url.endswith("/corrected") for url in listed) and not any(url.endswith("/corrected") for url in arts)
    assert health["latest_listed"] == "2026-12-03"
    assert not publisher_news.include_publisher_reports([], {"items": [{**a, "evidence_type": "项目调查线索"} for a in arts.values()]})


def test_ti_fabs_only_admit_dated_actual_starts_and_preserve_a_partial_site():
    base = commissioning.TI_INDEX
    def card(title, path, day):
        return f'<ti-card><div class="text-label">{day}</div><h3><a href="/en-us/about-ti/newsroom/{path}">{title}</a></h3></ti-card>'
    pages = {base: (f'<a href="{base}/lehi">Lehi</a><a href="{base}/sherman">Sherman</a>').encode(),
             base + "/lehi": (card("LFAB1 begins production", "release-1", "06 DEC 2022")
                              +card("LFAB2 plans to start production", "plan", "01 DEC 2026")
                              +card("LFAB2 ready to begin production", "ready", "03 DEC 2026")
                              +card("LFAB2 starts pilot production", "pilot", "02 DEC 2026")).encode(),
             base + "/sherman": (card("TI begins production at its Sherman fab", "release-2", "17 DEC 2025")
                                 +card("Construction starts at second fab", "ground", "02 DEC 2026")).encode()}
    arts, listed, stats = commissioning.read_ti(NOW, pages.__getitem__)
    assert {row["date"] for row in arts.values()} == {"2022-12-06", "2025-12-17"}
    assert any(url.endswith("/ready") for url in listed - arts.keys())
    assert stats["invalid"] == 0 and stats["latest_release"]["date"] == "2025-12-17"
    pages[base + "/sherman"] = b'<html>no project cards</html>'
    arts, _, stats = commissioning.read_ti(NOW, pages.__getitem__)
    assert len(arts) == 1 and stats["invalid"] == 1
