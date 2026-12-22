"""Guard pricing units, coverage and the separation of a dated study from fresh readings."""

from __future__ import annotations

import itertools
import json
from datetime import datetime, timedelta

import pandas as pd
import pytest

from lei_signal.research import earnings_drivers as calc
from lei_signal.research import earnings_reading as reader

AT = datetime.fromisoformat("2026-12-22T15:22:00+08:00")


def test_aggregate_base_and_forecast_levels():
    assert calc.contributions(10, 12) == {"other_than_electronics_pp": -2}
    assert "share_of_increase_pct" not in calc.contributions(-5, 4, -2)
    assert calc.contributions(10, 4, 5)["other_than_both_pp"] == 1
    x = calc.remainder([100, 110], [40, 55], [10, 12])
    assert x["other"] == [50, 43]
    assert x["changes"]["other"] == -7 and x["other_change_pct"] == -14
    assert calc.earnings_sensitivity(18, 20) == -10
    assert calc.earnings_sensitivity(22, 20) == 10
    with pytest.raises(ValueError):
        calc.remainder([30, 40], [25, 35], [10, 5])
    with pytest.raises(ValueError):
        calc.contributions(float("nan"), 3)
    with pytest.raises(ValueError):
        calc.earnings_sensitivity(0, 15)


def test_unknown_dispositions_and_removal_extrema():
    for missed in range(3):
        for cut in range(3):
            values = []
            for options in itertools.product([0, 1], repeat=missed):
                entries = [0, 1, 1, 0, *options]
                n = len(entries) - cut
                values.extend(100 * sum(item) / n for item in itertools.combinations(entries, n))
            assert calc.bounds(4 + missed, 4, 2, cut) == [
                round(min(values), 4),
                round(max(values), 4),
            ]
    for invalid in [(10, 11, 8, 1), (5, 4, 5, 0), (4, 4, 4, 4), (3, 0, -1, 0)]:
        with pytest.raises(ValueError):
            calc.bounds(*invalid)


def test_no_cash_vote_from_banks_losses_or_missing_rows():
    df = pd.DataFrame(
        [
            ("电子", "半导体", 1, 1, -2, 1, 0.3),
            ("电子", "半导体", 1, 1, 1, 1, None),
            ("电子", "元件", 1, 2, 1, -1, -0.2),
            ("银行", "银行", 1, 2, 1, 1, 0.1),
            ("公用事业", "电力", 1, 2, 1, 0, 0.2),
            ("公用事业", "电力", 1, 2, 1, None, 0.8),
            ("公用事业", "电力", 1, 0, 1, 1, 0),
        ],
        columns=["group", "activity", "sales", "profit", "net", "cash", "change20"],
    )
    with pytest.raises(ValueError):
        calc.filing_counts(df)
    result = calc.groups(df, None)
    all_ = result["非金融"]
    assert (all_["total"], all_["n"], all_["unknown"]) == (6, 5, 1)
    assert all_["both"] == 4 and all_["profitable"] == 3 and all_["cash_positive"] == 1
    assert all_["cash_zero"] == 1 and all_["cash_negative"] == 1
    assert all_["supported_with_prices"] == 0
    assert result["半导体"]["cash_positive"] == 1
    assert result["非金融中除电子外"]["n"] == 2
    with pytest.raises(ValueError):
        calc.groups(df, ["a"] * 300)


def test_no_prior_release_and_no_implicit_example(tmp_path):
    with pytest.raises(ValueError):
        calc.published(AT - timedelta(days=1))
    with pytest.raises(ValueError):
        reader.read_context(tmp_path, AT.replace(tzinfo=None))
    empty = reader.read_context(tmp_path, AT)
    assert not (tmp_path / "forecast-history").exists()
    assert empty["research_only"] and "dated" not in empty and "cn" in empty["missing"]
    assert "美光" not in reader.brief(empty)
    rendered = reader.brief(reader.read_context(tmp_path, AT, example=True))
    assert "固定案例" in rendered and "没有自动更新" in rendered and "美光" in rendered
    assert "未核实" not in reader.brief(empty)


def test_no_rollover_to_newer_list_or_late_quote(tmp_path):
    before = {str(i): "2026-10-11" for i in range(3600)}
    raw = json.dumps(dict(date="2026-12-18", listings=before))
    info = dict(
        roster_day="2026-12-18", roster_sha=reader.pub.digest(before), roster_n=len(before), rows={}
    )
    name = "cn_official_listings_daily.json"
    (tmp_path / name).write_text(raw.replace("2026-12-18", "2026-12-21"))
    with pytest.raises(ValueError):
        reader._same_roster(tmp_path, info)
    (tmp_path / (name + ".before-safe.bak")).write_text(raw)
    assert reader._same_roster(tmp_path, info) == before
    for bad_date in ["2026-12-18", "2026-12-23"]:
        (tmp_path / "a_share_ma_breadth_history.json").write_text(json.dumps([{"date": bad_date}]))
        with pytest.raises(ValueError):
            reader.participation(tmp_path, AT, "cn")


def test_late_or_omitted_forecast():
    rec = dict(
        title="Manufacturing PMI",
        source="Forex Factory",
        forecast="51.1",
        previous="51",
        check_schedule=False,
        elapsed=False,
        first_seen=AT.isoformat(),
        last_seen=AT.isoformat(),
        last_export_includes=False,
        scheduled=(AT + timedelta(days=1)).isoformat(),
    )
    book = dict(as_of=AT.isoformat(), events=[rec], weekly_stale=False)
    summary = reader.forecast_notes(book, AT)
    text = reader.brief(dict(at=AT.isoformat(), forecasts=summary, missing=[]))
    assert "51.1" not in text
    with pytest.raises(ValueError):
        reader.forecast_notes(book, AT + timedelta(days=2))
    with pytest.raises(ValueError):
        reader.forecast_notes(book, AT - timedelta(days=1))


def test_match_same_reports_missing_firm_and_new_listing(tmp_path):
    idx = ["sh600001", "sh600002", "sh600003", "sz000004", "sz000005", "bj920000", "sz300006"]
    df = pd.DataFrame(
        {
            "group": ["电子"] * 6 + ["银行"],
            "activity": "半导体",
            "sales": 2,
            "profit": 1,
            "eps": 1,
            "cash": [1, 0, 1, 1, 1, 1, 1],
        },
        index=idx,
    )
    old = df.drop(index="sh600003").copy()
    old.at["sh600001", "eps"] = -1
    old.at["sh600002", "cash"] = 1
    old.at["sz000004", "activity"] = "元件"
    names = dict.fromkeys(idx, "2020-01-01")
    names["sz000005"] = "2025-02-10"
    inputs = {"2025-09-30": old, "2026-09-30": df}
    a = calc._matched(inputs, names, None, stable=True)["半导体"]
    assert a["n"] == 2 and a["gained"] == 1 and a["lost"] == 1
    assert a["periods"]["2025-09-30"]["both"] == 2
    assert a["periods"]["2025-09-30"]["positive_eps"] == 1
    assert a["periods"]["2026-09-30"]["cash_positive"] == 1
    b = calc._matched(inputs, names, None, stable=False)["半导体"]
    assert b["n"] == 3 and b["gained"] == 1
    assert b["endpoints"] == dict(
        same=2,
        cash_first=2,
        cash_last=1,
        turned_positive=0,
        ceased_positive=1,
        entered=1,
        entered_positive=1,
        left=0,
        left_positive=0,
    )
    with pytest.raises(FileNotFoundError):
        calc.same_period(tmp_path, "2026-09-30", "2026-12-22", df, names, None)


def test_earlier_financials_require_valid_publication_date(tmp_path):
    path = tmp_path / "report.parquet"
    frame = pd.DataFrame(
        dict(
            SECURITY_CODE=["600002", "000001", "300001", "920002"],
            REPORTDATE="2025-09-30",
            NOTICE_DATE=["2025-10-14", "2027-01-01", None, "2025-10-18"],
            PUBLISHNAME="半导体",
            YSTZ=1.0,
            SJLTZ=2.0,
            BASIC_EPS=0.4,
            MGJYXJJE=0.5,
        )
    )
    frame.to_parquet(path)
    data = calc._prior_financials(path, "2025-09-30", "2026-12-22")
    assert list(data.index) == ["sh600002"] and data.cash.iloc[0] == 0.5
    with pytest.raises(ValueError):
        calc._prior_financials(path, "2024-09-30", "2026-12-22")
    dup = tmp_path / "repeated.parquet"
    pd.concat([frame, frame]).to_parquet(dup)
    with pytest.raises(ValueError):
        calc._prior_financials(dup, "2025-09-30", "2026-12-22")


def test_missing_optional_rate_reader_does_not_disable_filing_notes(tmp_path, monkeypatch):
    import importlib

    def missing(name):
        assert name == "lei_signal.market_context.treasury_real"
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(importlib, "import_module", missing)
    with pytest.raises(ValueError, match="财政部"):
        reader.real_yields(tmp_path, AT)
