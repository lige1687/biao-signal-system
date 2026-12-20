from scripts import fetch_sentiment_weekly as weekly


def test_naaim_numeric_widget_without_date_is_never_written(monkeypatch):
    monkeypatch.setattr(weekly, "http_get", lambda _: '<div class="h1 text-center">-15.25</div>')
    assert weekly.fetch_naaim() is None


def test_naaim_out_of_range_is_rejected(monkeypatch):
    monkeypatch.setattr(weekly, "http_get", lambda _: '<div class="h1 text-center">250.0</div>')
    assert weekly.fetch_naaim() is None

def test_aaii_labels_dates_and_rounding_are_checked(monkeypatch):
    from datetime import datetime, timezone
    now = datetime(2026, 12, 17, 11, tzinfo=timezone.utc)
    html = "Week ending December 16, 2026" + "".join(
        f'<div class="ssv2-slabel {k}">{label}</div><div class="ssv2-snum {k}">{v}%</div>'
        for k, label, v in [("bull", "Bullish", 39.2), ("neut", "Neutral", 20.6), ("bear", "Bearish", 40.2)]
    )
    monkeypatch.setattr(weekly, "http_get", lambda _: html)
    assert weekly.fetch_aaii(now)[1:] == (39.2, 20.6, 40.2)
    for stamp in [now.replace(hour=3), now.replace(day=24), now.replace(tzinfo=None)]:
        assert weekly.fetch_aaii(stamp) is None
    for invalid in [html.replace("Bullish", "Bearish"), html + html, html.replace("20.6", "19.1"),
                    html.replace("16,", "15,"), html.replace("16,", "23,")]:
        monkeypatch.setattr(weekly, "http_get", lambda _, s=invalid: s)
        assert weekly.fetch_aaii(now) is None


def test_never_replace_another_reading_for_same_week(tmp_path):
    path = tmp_path / "aaii.csv"
    row = dict(survey_week="2026-12-14", bullish=39.2, neutral=20.6, bearish=40.2, source="auto:aaii.com")
    assert weekly._week_state(path, row) == "new"
    body = "survey_week,bullish,neutral,bearish,source\n2026-12-14,39.2,20.6,40.2,auto:aaii.com\n"
    path.write_text(body)
    assert weekly._week_state(path, row) == "unchanged"
    assert weekly._week_state(path, dict(row, bullish=40.2)) == "conflict"
    assert weekly._week_state(path, dict(row, source="manual")) == "conflict"
    assert path.read_text() == body


def test_diagnostic_failure_does_not_skip_personal_survey(monkeypatch):
    observed = []
    def fail():
        raise OSError("unavailable")
    monkeypatch.setattr(weekly, "fetch_naaim", fail)
    monkeypatch.setattr(weekly, "fetch_aaii", lambda: observed.append(1))
    monkeypatch.setattr("sys.argv", ["sample", "--dry-run"])
    assert weekly.main() == 1 and observed == [1]
