"""Check the issuer's weekly table separately from timing and membership data."""
from datetime import datetime, timezone

import pytest

from lei_signal.market_context.aaii_background import parse_recent, select_background

NOW = datetime(2026, 12, 19, 16, tzinfo=timezone.utc)
ROWS = [
    ("Dec 16", "39.2%", "20.6%", "40.2%"),
    ("Dec 9", "41.5%", "22.6%", "35.8%"),
    ("Dec 2", "42.7%", "22.6%", "34.7%"),
]
ANCHORS = {"2026-12-02": (42.7, 22.6, 34.7), "2026-12-16": (39.2, 20.6, 40.2)}


def table(rows):
    header = ("Reported Date", "Bullish", "Neutral", "Bearish")
    return "<table>" + "".join(
        "<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in [header, *rows]
    ) + "</table>"


def test_confirmed_survey_week_beats_stale_download_and_expires():
    old = {"latest_date": "2026-09-10", "metrics": {"bull_bear_spread_pp": -1.4, "spread_pct_3y": 38.5}}
    recent = parse_recent(table(ROWS), ANCHORS, NOW)
    assert recent["confirmed_weeks"] == 2
    doc, note = select_background(old, recent, NOW)
    assert doc["latest_date"] == "2026-12-16"
    assert doc["metrics"]["bull_bear_spread_pp"] == -1.0
    assert "spread_pct_3y" not in doc["metrics"]
    assert not note
    assert select_background(old, None, NOW)[0] == {}
    assert select_background(old, recent, NOW.replace(day=25))[0] == {}
    assert select_background(old, recent, NOW.replace(day=18))[0] == {}
    assert old["metrics"]["spread_pct_3y"] == 38.5


def test_official_sheet_priority_and_dates():
    primary = {"latest_date":"2026-12-17", "metrics":{"bull_bear_spread_pp":-0.97}}
    recent = parse_recent(table(ROWS), ANCHORS, NOW)
    assert select_background(primary, recent, NOW)[0] == primary
    assert select_background(dict(primary, latest_date="2026-12-24"), None, NOW)[0] == {}


@pytest.mark.parametrize("data", [ROWS[::2], ROWS[::-1], ROWS + [ROWS[-1]],
    [("Dec 16","40.2%","20.6%","39.2%"),*ROWS[1:]],
    [ROWS[0],("Dec 9","41.5%","15.0%","35.8%"),ROWS[-1]]])
def test_reject_wrong_header_gaps_conflicting_or_bad_rows(data):
    with pytest.raises(ValueError):
        parse_recent(table(data), ANCHORS, NOW)


def test_never_guess_year_from_fetch_time():
    for html in (table(ROWS),table(ROWS)*2, table(ROWS).replace("Neutral","Bearish")):
        with pytest.raises(ValueError):
            parse_recent(html, {"2026-12-16":ANCHORS["2026-12-16"]}, NOW)
    january = [("Jan 6",*ROWS[0][1:]),("Dec 30",*ROWS[1][1:]),("Dec 23",*ROWS[2][1:])]
    recent = parse_recent(table(january), {"2026-12-23":(42.7,22.6,34.7),"2026-12-30":(41.5,22.6,35.8)}, datetime(2027,1,8,tzinfo=timezone.utc))
    assert recent["latest_date"] == "2027-01-06"


def test_live_shape_is_read_only_and_cache_preserves_observation_clock(tmp_path):
    from lei_signal.market_context.aaii_background import URL, refresh_weekly
    from types import SimpleNamespace

    path = tmp_path / "survey.csv"
    path.write_text("survey_week,source,first_fetched_at,bullish,neutral,bearish\n"
                    "2026-11-30,auto:aaii.com,2026-12-03T09:05:00+00:00,42.7,22.6,34.7\n"
                    "2026-12-14,auto:aaii.com,2026-12-17T09:05:00+00:00,39.2,20.6,40.2\n"
                    "2026-12-07,auto:aaii.com,2026-12-20T09:05:00+00:00,30,30,40\n")
    reply = SimpleNamespace(text=table(ROWS), url=URL, raise_for_status=lambda: None)
    session = SimpleNamespace(get=lambda *args, **kwargs: reply)
    doc = refresh_weekly(tmp_path, NOW, 1, session, weekly_path=path)
    assert doc["confirmed_weeks"] == 2
    assert doc == refresh_weekly(tmp_path, NOW, 1, None, weekly_path=path)
    assert not (tmp_path / "aaii_sentiment.json").exists()
    assert not (tmp_path / "aaii_sentiment.parquet").exists()


def test_expired_sheet_not_in_market_summary(tmp_path):
    import json
    from lei_signal.market_context.macro_sentiment_context import build_macro_sentiment_context

    (tmp_path / "refresh_status.json").write_text(json.dumps({"updated_at": NOW.isoformat()}))
    (tmp_path / "aaii_sentiment.json").write_text(json.dumps({
        "latest_date": "2026-09-10", "fetched_at": NOW.isoformat(),
        "metrics": {"bull_bear_spread_pp": -1.4, "spread_pct_3y": 38.5},
    }))

    def read():
        result = build_macro_sentiment_context(cache_dir=tmp_path, base_cache_dir=tmp_path,
                                               weekly_json_path=tmp_path / "missing.json")
        survey = result["lenses"]["market_sentiment_structure"]["indicators"]["us_aaii_retail_sentiment"]
        return survey, result["qualitative_reading"]

    survey, summary = read()
    assert survey["value"] is None and survey["status"] == "unavailable"
    assert "美国个人投资者调查" in summary["conflicts_and_gaps"][0]
    assert "散户" not in summary["sentiment_read_note"]
    (tmp_path / "aaii_recent.json").write_text(json.dumps(parse_recent(table(ROWS), ANCHORS, NOW)))
    survey, summary = read()
    assert "percentile" not in survey and survey["value"] == -1
    assert "2026-12-16" in summary["sentiment_read_note"] and "-1.0" in summary["sentiment_read_note"]
