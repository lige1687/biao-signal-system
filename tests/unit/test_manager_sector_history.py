import json
from datetime import date

import pytest

from lei_signal.copilot import manager_sector_history as history


@pytest.fixture
def local_sources(tmp_path, monkeypatch):
    baseline = tmp_path / history._BASELINE.name
    baseline.write_bytes(history._BASELINE.read_bytes())
    monkeypatch.setattr(history, "_BASELINE", baseline)
    return baseline


def _thaw_successor(baseline, *, end="2026-12-31", available="2027-02-16"):
    source = json.loads(baseline.read_text(encoding="utf-8"))
    source["source"] = {
        "artifact": "quarterly-holdings-aggregation.json",
        "section": "sectors.us_13f",
        "sha256": "a" * 64,
        "as_of": available,
    }
    row = source["quarters"][-1]
    row["period_end"] = end
    row["weights"]["Technology"] += 1
    row["weights"]["Industrials"] -= 1
    source["quarters"] = [row]
    return source


def _write_successor(baseline, source, *, quarter="2026Q4"):
    target = baseline.with_name(f"manager-sector-history.{quarter}.v1.json")
    target.write_text(json.dumps(source), encoding="utf-8")


def test_baseline_reports_two_comparable_quarters_and_checks_scope():
    context = history.manager_sector_context(today=date(2026, 12, 25))

    assert context["status"] == "ok"
    assert context["quarter"] == "2026Q3"
    assert context["comparison_quarter"] == "2026Q2"
    assert context["sample_size"] == 26
    assert context["as_of"] == "2026-09-30"
    assert context["source_as_of"] == "2026-12-15"
    assert len(context["sectors"]) == 9
    assert context["sectors"][0]["change_pp"] == 0.64
    assert context["sectors"][0]["without_berkshire_change_pp"] == 0.05
    assert "已归类个股市值的34.25%" in context["summary_cn"]
    assert "半导体" in "".join(context["limitations_cn"])
    assert context["source"]["section"] == "sectors.us_13f"


def test_late_snapshot_cannot_answer_an_earlier_day():
    context = history.manager_sector_context(today=date(2026, 12, 14))

    assert context["status"] == "unavailable"
    assert context["as_of"] is None
    assert context["sectors"] == []


def test_disclosure_window_is_separate_from_last_verified_quarter(local_sources):
    before = history.manager_sector_context(today=date(2027, 2, 16))
    after = history.manager_sector_context(today=date(2027, 2, 17))

    assert before["status"] == "ok"
    assert after["status"] == "pending"
    assert after["pending_quarter"] == "2026Q4"
    assert before["as_of"] == after["as_of"] == "2026-09-30"
    assert "2026年第四季度的本机同口径资料待核。" in after["summary_cn"]


def test_reads_new_quarter_when_snapshot_is_available(local_sources):
    _write_successor(local_sources, _thaw_successor(local_sources))

    future = history.manager_sector_context(today=date(2027, 2, 15))
    available = history.manager_sector_context(today=date(2027, 2, 16))

    assert future["as_of"] == "2026-09-30"
    assert available["status"] == "ok"
    assert available["comparison_quarter"] == "2026Q3"
    assert available["as_of"] == "2026-12-31"
    assert available["comparison_source"]["as_of"] == "2026-12-15"
    assert available["sectors"][0]["change_pp"] == 1


@pytest.mark.parametrize("defect", ["roster", "method", "quarter", "weights", "coverage", "source"])
def test_rejects_incompatible_or_malformed_quarters(local_sources, defect):
    source = _thaw_successor(local_sources)
    row = source["quarters"][0]
    if defect == "roster":
        source["sample"]["roster_sha256"] = "1" * 64  # Headcount is still 26.
    elif defect == "method":
        source["method"] = "all_securities"
    elif defect == "quarter":
        row["period_end"] = "2026-09-30"
    elif defect == "weights":
        row["weights"]["Technology"] = float("nan")
    elif defect == "coverage":
        row["coverage_pct"] = True
    else:
        source["source"]["sha256"] = "缺少原件指纹"
    _write_successor(local_sources, source)

    context = history.manager_sector_context(today=date(2027, 2, 20))

    assert context["quarter"] == "2026Q3"
    assert context["status"] == "pending"
    assert context["pending_quarter"] == "2026Q4"


def test_does_not_mix_quarters_across_a_gap(local_sources):
    end = "2027-03-31"
    earlier = _thaw_successor(local_sources)
    later = _thaw_successor(local_sources, end=end, available="2027-05-17")
    _write_successor(local_sources, later, quarter="2027Q1")

    missing = history.manager_sector_context(today=date(2027, 5, 18))
    _write_successor(local_sources, earlier)
    filled = history.manager_sector_context(today=date(2027, 5, 18))

    assert missing["quarter"] == "2026Q3"
    assert missing["pending_quarter"] == "2026Q4"
    assert filled["quarter"] == "2027Q1"
    assert filled["comparison_quarter"] == "2026Q4"
    assert filled["as_of"] == end
