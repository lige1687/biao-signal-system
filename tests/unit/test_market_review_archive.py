"""Proof of vintages, calendar, scoped access and forward-compatible import."""

import json
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from lei_signal.market_context.cycle_archive import prepare, preserve, read_archive
from lei_signal.market_context.cycle_observation import read_cycle
from lei_signal.market_context.review_import import _published_bond, process

TODAY = date(2026, 12, 20)
NOW = datetime.fromisoformat("2026-12-20T09:00:00+08:00")


def inputs():
    vintage = []
    current = []
    quotes = {}
    for region in ["CHN", "USA"]:
        releases = [(202611, [99, 100, 101, 102]), (202612, [101, 102, 102, 100, 99])]
        for edition, seq in releases:
            for t, y in zip(
                pd.period_range("2026-07", periods=len(seq), freq="M"), seq, strict=True
            ):
                vintage.append(
                    dict(
                        REF_AREA=region,
                        FREQ="M",
                        MEASURE="LI_AA",
                        UNIT_MEASURE="IX",
                        OBS_STATUS="A",
                        UNIT_MULT=0,
                        ACTIVITY="_T",
                        EDITION=edition,
                        TIME_PERIOD=str(t),
                        OBS_VALUE=y,
                    )
                )
        for name in ["LI", "BCICP", "CCICP"]:
            for t, y in zip(
                pd.period_range("2026-07", "2026-11", freq="M"),
                [101, 102, 102, 100, 99],
                strict=True,
            ):
                current.append(
                    dict(
                        REF_AREA=region,
                        FREQ="M",
                        MEASURE=name,
                        UNIT_MEASURE="IX",
                        ADJUSTMENT="AA",
                        UNIT_MULT=0,
                        TIME_HORIZ="_Z",
                        METHODOLOGY="H",
                        TRANSFORMATION="IX",
                        OBS_STATUS="A",
                        ACTIVITY="_Z",
                        TIME_PERIOD=str(t),
                        OBS_VALUE=y,
                    )
                )
        quotes[region] = pd.DataFrame(
            {"gov": [3.0, 2.5], "corp": [4.0, 4.1]},
            index=pd.to_datetime(["2026-09-18", "2026-12-18"]),
        )
    return {
        "vintages": pd.DataFrame(vintage),
        "current": pd.DataFrame(current),
        "yields": quotes,
        "observed": TODAY,
        "fingerprints": {k: "a" * 64 for k in ("vintage", "reference", "CHN", "USA")},
    }


def test_archived_editions_stay_separate_and_a_missed_month_stays_unknown(tmp_path):
    snapshot = prepare(**inputs())
    file = preserve(snapshot, tmp_path)
    assert file == preserve(snapshot, tmp_path)
    assert read_archive(tmp_path) == snapshot

    def ask(q):
        return read_cycle(q, directory=tmp_path, today=TODAY)

    apparent = ask("经济周期修订 2026年11月")
    assert apparent["中国"]["三个月变化（点）"] == 3
    assert apparent["中国"]["事后核对"]["三个月变化（点）"] == -1
    assert apparent["中国"]["事后核对"]["方向相反"]
    assert "事后核对" not in ask("经济周期 2026-11")["中国"]
    assert ask("经济周期 2026-10")["status"] == "unavailable"
    assert ask("经济周期 2027-01")["status"] == "unavailable"
    latest = ask("中美经济周期")
    assert latest["美国"]["区分新数据和旧数修订"]["上月修订约（点）"] == -2
    assert latest["美国"]["三个月变化（点）"] == -3
    assert (
        read_cycle("中美经济周期", directory=tmp_path, today=date(2026, 12, 19))["status"]
        == "unavailable"
    )
    assert (
        "早于本月"
        in read_cycle("中美经济周期", directory=tmp_path, today=date(2027, 1, 20))["时效"]
    )
    old = read_cycle("中美经济周期", directory=tmp_path, today=date(2027, 1, 20))
    assert old["status"] == "partial" and len(old["暂缺或过期"]) == 3
    old_quote = read_cycle("中美经济周期", directory=tmp_path, today=date(2026, 12, 30))
    assert old_quote["status"] == "partial" and len(old_quote["暂缺或过期"]) == 2
    assert (
        read_cycle("经济周期 2026-11", directory=tmp_path, today=date(2027, 3, 1))["status"]
        == "available"
    )
    with pytest.raises(ValueError):
        read_cycle("中美经济周期", directory=tmp_path, surface="agent")
    file.write_bytes(file.read_bytes() + b" ")
    assert ask("中美经济周期")["status"] == "unavailable"


def test_refuse_same_day_conflict_old_rewrite_or_lost_source(tmp_path):
    a = prepare(**inputs())
    preserve(a, tmp_path)
    b = deepcopy(a)
    b["markets"]["USA"]["history"]["2026-11"][1] += 1
    with pytest.raises(ValueError):
        preserve(b, tmp_path)
    b["date"] = "2026-12-21"
    with pytest.raises(ValueError):
        preserve(b, tmp_path)
    b["markets"]["USA"]["history"].pop("2026-11")
    with pytest.raises(ValueError):
        preserve(b, tmp_path)
    assert read_archive(tmp_path) == a
    assert len(list(tmp_path.glob("cycle-*"))) == 1


@pytest.mark.parametrize("case", ["quote", "history", "latest", "rates", "missing"])
def test_missing_or_inconsistent_first_import_cannot_poison_the_archive(tmp_path, case):
    record = prepare(**inputs())
    area = record["markets"]["CHN"]
    if case == "quote":
        area["rates"]["quote"] = "2026-12-29"
    if case == "history":
        area["history"]["2026-11"][0] = "2026-12"
    if case == "latest":
        area["latest"] = "2026-11"
    if case == "rates":
        area["rates"]["dc"] += 1
    if case == "missing":
        area.pop("current")
    with pytest.raises(ValueError):
        preserve(record, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "fault", ["area", "misaligned", "units", "wrong_bond", "hash", "future", "repeat"]
)
def test_refuse_cross_country_future_and_noncomparable_releases(fault):
    args = inputs()
    if fault == "area":
        args["vintages"]["REF_AREA"] = "USA"
    if fault == "misaligned":
        args["current"].loc[4, "OBS_VALUE"] = 101.0
    if fault == "units":
        args["current"].loc[0, "UNIT_MEASURE"] = "USD"
    if fault == "wrong_bond":
        args["yields"]["USA"].index = pd.to_datetime(["2026-09-18", "2026-12-28"])
    if fault == "hash":
        args["fingerprints"]["vintage"] = "wrong"
    if fault == "future":
        args["observed"] = date(2026, 11, 30)
    if fault == "repeat":
        args["current"] = pd.concat([args["current"], args["current"].iloc[:1]])
    with pytest.raises(ValueError):
        prepare(**args)


def test_fed_bulletin_checks_clock_and_same_day_government_rate(tmp_path):
    data = {
        k: dict(
            url="https://fred.stlouisfed.org/series/" + k,
            day="2026-12-17",
            updated="2026-12-18T10:40:00-06:00",
            value=v,
            unit=u,
        )
        for k, v, u in [("DBAA", 6.58, "percent"), ("BAA10Y", 1.59, "percentage points")]
    }
    path = tmp_path / "bulletin.json"
    path.write_text(json.dumps(data))
    t = pd.Series([4.98, 4.99], index=pd.to_datetime(["2026-12-16", "2026-12-17"]))
    joined = pd.DataFrame({"gov": [4.98], "corp": [6.57]}, index=t.index[:1])
    assert _published_bond(path, t, joined.copy(), NOW).iloc[-1].to_list() == [4.99, 6.58]
    with pytest.raises(ValueError):
        _published_bond(path, t, joined, NOW.replace(day=17))
    with pytest.raises(ValueError):
        _published_bond(path, t + 0.5, joined, NOW)
    with pytest.raises(ValueError):
        process("cycle", tmp_path, tmp_path)
    assert not (tmp_path / "macro_context").exists()


def test_import_defaults_to_preview_and_keeps_old_files(tmp_path, monkeypatch):
    from lei_signal.market_context import review_import

    a = prepare(**inputs())
    monkeypatch.setattr(review_import, "economic_package", lambda *args: a)

    def load(**kwargs):
        return process("cycle", tmp_path, tmp_path, receipts=Path("."), bonds=Path("."), **kwargs)

    assert not load()["保存已核对的资料"]
    assert not (tmp_path / "macro_context").exists()
    assert load(record=True)["保存已核对的资料"]
    assert load(record=True)["发布月"] == "2026-12"
    assert len(list(tmp_path.rglob("cycle-*.json"))) == 1
