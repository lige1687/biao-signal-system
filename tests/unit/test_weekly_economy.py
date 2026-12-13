"""Replays use generated public observations, never user files or an external service."""

from datetime import UTC, datetime
from hashlib import sha256

import pytest

from lei_signal.copilot import weekly_economy as e
from lei_signal.copilot.weekly_market import week_window
from lei_signal.copilot.weekly_survey import _latest, _rows

NOW = datetime(2026, 12, 13, 14, tzinfo=UTC)
CHECKED = "2026-12-13T10:30:00+00:00"
WHEN = datetime.fromisoformat(CHECKED)


def _inputs(key, feed, release, **extras):
    enabled = {key: dict(feed_url=feed)}
    row = dict(
        status="complete",
        invalid=0,
        last_success_at=CHECKED,
        checked_at=CHECKED,
        feed_url=feed,
        feed_sha256="b" * 64,
        latest_release=release,
    )
    row.update(extras)
    return {key: row}, enabled


def _week(market):
    return dict(
        market=market,
        index=dict(closes=[95, 100, 98], source_cn="指数收盘"),
        **week_window(market, NOW),
    )


def _fake_closes(cache, market, dates, now):
    assert dates == ["2026-12-04", "2026-12-10", "2026-12-11"]
    return [100, 101, 98], "公开股指"


def _spread_input():
    release = dict(
        date="2026-12-10",
        url=e._FRED + "BAMLH0A0HYM2",
        facts=dict(
            period="2026-12-10",
            previous_period="2026-12-03",
            measures=[dict(name="美国高收益企业债信用利差", unit="%", value=4.7, previous=4.9)],
        ),
    )
    return _inputs(e._SPREAD, e.US_HY_SPREAD_INDEX, release)


def test_shared_days_use_neither_yesterday_nor_5th_prior_and_no_friday_hindsight(monkeypatch):
    sources, enabled = _spread_input()
    series = {"2026-12-03": 4.8, "2026-12-04": 4.5, "2026-12-09": 4.9, "2026-12-10": 4.7}
    monkeypatch.setattr(e, "_series", lambda *args: (series, CHECKED))
    monkeypatch.setattr(e, "_cache_index", _fake_closes)

    def check():
        return e._risk(sources, enabled, NOW, None, NOW, _week("us"))

    out = check()
    assert out["stock_last"] == "2026-12-11" and out["period"] == "2026-12-10"
    assert out["index_change_pct"] == 1 and out["prior_spread"] == 4.5
    series["2026-12-10"] = 4.8
    with pytest.raises(ValueError):
        check()
    series["2026-12-10"] = 4.7
    series.pop("2026-12-04")
    with pytest.raises(KeyError):
        check()


def test_no_equity_pair_on_unmatched_old_or_future_close(monkeypatch):
    sources, enabled = _spread_input()
    monkeypatch.setattr(e, "_cache_index", _fake_closes)
    for end in ["2026-12-04", "2026-12-09", "2026-12-14"]:
        sources[e._SPREAD]["latest_release"]["facts"]["period"] = end
        sources[e._SPREAD]["latest_release"]["date"] = end
        monkeypatch.setattr(
            e, "_series", lambda *args, dt=end: ({"2026-12-04": 4.8, dt: 4.7}, CHECKED)
        )
        with pytest.raises(ValueError):
            e._risk(sources, enabled, NOW, None, NOW, _week("us"))


def _exchange_input():
    totals = [100, 101, 102, 103, 104]
    days = ["2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"]
    history = [
        dict(date=day, sse_rzye_yi=60, szse_rzye_yi=v - 60, total_rzye_yi=v)
        for day, v in zip(days, totals, strict=True)
    ]
    release = dict(
        date=days[-1],
        url=e.CN_MARGIN_PUBLIC_URL,
        facts=dict(
            history=history,
            period=days[-1],
            previous_period=days[-2],
            szse_url=e.SZSE_MARGIN_PUBLIC_URL,
            calendar_checked=True,
            missing_trade_dates=["2026-12-11"],
            measures=[dict(name="沪深两市融资余额", unit="亿元", value=104, previous=103)],
        ),
    )
    return _inputs(
        e._MARGIN,
        e.CN_MARGIN_INDEX,
        release,
        listed=5,
        status="partial",
        invalid=1,
        latest_listed=days[-1],
    )


def test_partial_end_can_only_describe_the_interval_actually_paired(monkeypatch):
    sources, enabled = _exchange_input()
    monkeypatch.setattr(e, "_cache_index", _fake_closes)

    def check():
        return e._margin(sources, enabled, NOW, None, NOW, _week("cn"))

    out = check()
    assert out["index_change_pct"] == 1 and out["change_yi"] == 4
    assert out["period"] == "2026-12-10" and out["source_status"] == "partial"
    row = sources[e._MARGIN]
    row["latest_release"]["facts"].pop("missing_trade_dates")
    assert check() == out
    row["latest_release"]["facts"]["history"][1]["total_rzye_yi"] = 102
    with pytest.raises(ValueError):
        check()


@pytest.mark.parametrize(
    "key",
    [
        "date",
        "unit",
        "not_checked",
        "gap",
        "closed",
        "duplicate",
        "other_missing",
        "no_start",
        "other_market",
    ],
)
def test_bad_history_does_not_mean_alignment(monkeypatch, key):
    sources, enabled = _exchange_input()
    monkeypatch.setattr(e, "_cache_index", _fake_closes)
    base = sources[e._MARGIN]
    f = base["latest_release"]["facts"]
    if key == "date":
        f["period"] = "2026-12-11"
    if key == "unit":
        f["measures"][0]["unit"] = "元"
    if key == "not_checked":
        f["calendar_checked"] = False
    if key == "gap":
        f["history"].pop(2)
    if key == "duplicate":
        f["history"][2] = f["history"][1]
    if key == "closed":
        f["history"][1]["date"] = "2026-12-06"
    if key == "other_missing":
        f["missing_trade_dates"] = ["2026-12-08"]
    if key == "no_start":
        f["history"].pop(0)
    if key == "other_market":
        f["szse_url"] = e.CN_MARGIN_PUBLIC_URL
    base["listed"] = len(f["history"])
    with pytest.raises((ValueError, KeyError)):
        e._margin(sources, enabled, NOW, None, NOW, _week("cn"))


def test_complete_friday_uses_actual_week_and_can_reverse_yesterday(monkeypatch):
    sources, enabled = _exchange_input()
    row = sources[e._MARGIN]
    row.update(listed=6, status="complete", invalid=0, latest_listed="2026-12-11")
    f = row["latest_release"]["facts"]
    f.update(period="2026-12-11", previous_period="2026-12-10", missing_trade_dates=[])
    row["latest_release"]["date"] = f["period"]
    f["history"].append(dict(date=f["period"], sse_rzye_yi=52, szse_rzye_yi=56, total_rzye_yi=108))
    f["measures"][0].update(previous=104, value=108)
    out = e._margin(sources, enabled, NOW, None, NOW, _week("cn"))
    assert (
        out["period"] == out["stock_last"]
        and out["index_change_pct"] == -2
        and out["change_yi"] == 8
    )


def test_labor_week_and_rolling_mean_require_the_same_report(monkeypatch):
    release = dict(
        date="2026-12-10",
        url=e.DOL_CLAIMS_INDEX,
        facts=dict(
            period="2026-12-05",
            measures=[
                dict(name="美国初请失业金人数", unit="万人", value=19.3, previous=18.1),
                dict(name="四周移动平均", unit="万人", value=19.18),
            ],
        ),
    )
    sources, enabled = _inputs(e._CLAIMS, e.DOL_CLAIMS_INDEX, release)
    series = {"2026-11-28": 194000, "2026-12-05": 191750}
    monkeypatch.setattr(e, "_series", lambda *a: (series, CHECKED))

    def check():
        return e._labor(sources, enabled, NOW, None, NOW)

    assert check()["average"] == 191750
    series["2026-12-05"] = 180000
    with pytest.raises(ValueError):
        check()
    series["2026-12-05"] = 191750
    release["facts"]["period"] = "2026-12-04"
    with pytest.raises(ValueError):
        check()


def test_missing_or_changed_source_blocks_only_itself(monkeypatch, tmp_path):
    sources, enabled = _spread_input()

    def check():
        return e._source(e._SPREAD, e.US_HY_SPREAD_INDEX, sources, enabled, NOW)

    assert check()[1] == WHEN
    row = sources[e._SPREAD]
    for k, v in [
        ("last_success_at", "2026-12-10T10:30:00+00:00"),
        ("invalid", 1),
        ("status", "unavailable"),
        ("checked_at", "2026-12-15T01:00:00+00:00"),
        ("feed_url", "https://example.com"),
        ("feed_sha256", "x"),
    ]:
        prior = row[k]
        row[k] = v
        with pytest.raises(ValueError):
            check()
        row[k] = prior
    enabled.clear()
    with pytest.raises(KeyError):
        check()
    monkeypatch.setattr(e, "data_root", lambda: pytest.fail("should not consult live cache"))
    assert e.read_context([_week("cn")], tmp_path, NOW, live=False) == {}


def test_financing_yoy_and_adjacent_month_cannot_be_confused(monkeypatch, tmp_path):
    values = [
        dict(name=k, unit="%", basis="月末余额比上年同月", value=7.2, previous=7.1)
        for k in ["社会融资规模存量", "对实体经济发放的人民币贷款余额"]
    ]
    prefix = "https://www.pbc.gov.cn/diaochatongjisi/116219/116225/"
    facts = dict(
        measures=values,
        period="2026-10",
        previous_period="2026-09",
        comparison_url=prefix + "2026101400001/index.html",
        original_sha256="a" * 64,
    )
    release = dict(url=prefix + "2026111300001/index.html", date="2026-11-13", facts=facts)
    sources, enabled = _inputs(e._CREDIT, e.INDEX["cn_credit"], release)
    enabled[e._CREDIT]["economic_series"] = "cn_credit"

    def check():
        return e._monthly(e._CREDIT, "cn_credit", sources, enabled, tmp_path, NOW, NOW)

    assert check()["loans"]["current"] == 7.2
    facts["previous_period"] = "2026-08"
    with pytest.raises(ValueError):
        check()
    facts["previous_period"] = "2026-09"
    values[0]["basis"] = "环比"
    with pytest.raises(ValueError):
        check()


def test_survey_mobile_copy_is_one_table_conflict_or_wrong_header_never_guessed():
    from lei_signal.copilot.weekly_survey import _HEADER

    def row(vals):
        return "<tr>" + "".join(f"<td>{v}</td>" for v in vals) + "</tr>"

    records = [
        row(_HEADER),
        row(["2026年10月", 46, 48, 46, 55, 51, 47, 44, 53]),
        row(["2026年11月", 48, 47, 45, 49, 46, 48, 45, 52]),
    ]
    table = "<table>" + "".join(records) + "</table>"
    periods = ["2026-10", "2026-11"]
    assert _rows((table * 2).encode(), periods)["2026-11"]["backlog"] == 45
    assert not _rows((table + table.replace(">45<", ">49<")).encode(), periods)
    assert not _rows(table.replace("产成品库存", "原材料库存").encode(), periods)
    assert not _rows(table.replace("11月", "10月").encode(), periods)


def test_current_announcement_always_outranks_prior_number(tmp_path):
    folder = tmp_path / "evidence" / "2026-12-13"
    folder.mkdir(parents=True)
    path = folder / "nbs-abcdef0123456789.raw"
    path.write_bytes(
        (
            """<a href="./202610/t20261031_123.html">2026年10月中国采购经理指数运行情况</a>"""
            """<a href="./202611/t20261130_234.html">2026年11月中国采购经理指数运行情况</a>"""
        ).encode()
    )
    health = dict(
        status="匹配到当周披露",
        source_url="https://www.stats.gov.cn/sj/zxfb/",
        checked_at=CHECKED,
        evidence={"snapshot": path.name, "sha256": sha256(path.read_bytes()).hexdigest()},
    )
    bundle = dict(as_of="2026-12-13", source_health={"nbs": health})
    assert _latest(tmp_path, bundle, NOW)[0] == "t20261130_234"
    with pytest.raises(ValueError):
        e.survey(tmp_path, bundle, NOW)
    path.write_bytes(b"<html></html>")
    with pytest.raises(ValueError):
        _latest(tmp_path, bundle, NOW)
