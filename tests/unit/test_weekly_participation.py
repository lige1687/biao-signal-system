"""Examples use public prices only. Never write the real observation directory."""

import json
from datetime import UTC, datetime

import pandas as pd
import pytest

from lei_signal.market_context import weekly_participation as weekly

NOW = datetime(2026, 12, 13, 1, tzinfo=UTC)
DATES = ["2026-11-27", "2026-12-04", "2026-12-11"]


def test_calendars_use_previous_trading_week_instead_of_five_records_or_future_friday():
    assert weekly.anchors("us", DATES[-1]) == (DATES, True)
    assert weekly.anchors("us", "2026-12-24") == (["2026-12-11", "2026-12-18", "2026-12-24"], True)
    assert weekly.anchors("cn", "2026-12-09") == ([*DATES[:2], "2026-12-09"], False)
    with pytest.raises(ValueError):
        weekly.anchors("cn", "2026-12-13")
    with pytest.raises(ValueError):
        weekly.anchors("cn", "2027-01-05")


def test_counts_are_on_the_same_securities_with_real_closes_at_all_three_dates():
    result = weekly.changes({"a": [1, 2, 1], "b": [1, 1, 2], "c": [2, 1, 1], "d": [None, 8, 10]})
    assert result == dict(
        total=4,
        common=3,
        missing=1,
        previous=dict(up=1, flat=1, down=1, middle_pct=0),
        current=dict(up=1, flat=1, down=1, middle_pct=0),
    )
    for invalid in (0, float("nan"), True, "1.2", float("inf"), -1):
        with pytest.raises(ValueError):
            weekly.changes({"a": [1, 2, invalid]})
    with pytest.raises(ValueError):
        weekly.changes({"a": [None, 1, 1]})


def test_verify_cn_composition_with_both_date_and_index_and_exchange(monkeypatch):
    rows = pd.DataFrame(
        [["20261211", "000300", "", "", f"{i:06}", "", "", "深圳证券交易所"] for i in range(1, 301)]
    )
    monkeypatch.setattr(pd, "read_excel", lambda *a, **k: rows)
    assert "sz000001" in weekly.cn_members(b"x", DATES[2])
    for column, bad in ((0, "20261214"), (1, "000905"), (4, "000002"), (7, "上海证券交易所")):
        value = rows.iloc[0, column]
        rows.iloc[0, column] = bad
        with pytest.raises(ValueError):
            weekly.cn_members(b"x", DATES[2])
        rows.iloc[0, column] = value


def test_published_rows_bound_to_accepted_history_day_and_bytes(tmp_path):
    data = {"A": [10, 9, 8], "B": [8, 10, 12], "C": [None, 2, 3]}
    observation = dict(date=DATES[2], breadth_50=60, sample_counts=dict(universe_count=3))
    proof = weekly.save_sample(tmp_path, "us", observation, data, source="yahoo", now=NOW)
    raw = proof.read_bytes()
    read = weekly.read_sample(tmp_path, "us", observation, NOW)
    assert read["common"] == 2 and read["missing"] == 1
    assert read["current"]["up"] == 1 and read["dates"] == DATES
    assert weekly.save_sample(tmp_path, "us", observation, data, source="yahoo", now=NOW) == proof
    with pytest.raises((ValueError, FileExistsError)):
        weekly.save_sample(
            tmp_path, "us", observation, {**data, "B": [2, 9, 1]}, source="yahoo", now=NOW
        )
    assert proof.read_bytes() == raw
    assert weekly.read_sample(tmp_path, "us", dict(observation, breadth_50=40), NOW) is None
    assert weekly.read_sample(tmp_path, "us", observation, NOW.replace(day=11)) is None
    other = json.loads(raw)
    other["data"]["prices"]["A"] = [1, 2, 3]
    proof.write_text(json.dumps(other))
    assert weekly.read_sample(tmp_path, "us", observation, NOW) is None


def test_untrusted_or_wrong_universe_and_no_stale_read(tmp_path):
    with pytest.raises(ValueError):
        weekly.save_sample(
            tmp_path, "cn", dict(date=DATES[-1]), {"A": [1, 1, 1]}, source="yahoo", now=NOW
        )
    with pytest.raises(ValueError):
        weekly.save_sample(
            tmp_path,
            "us",
            dict(date=DATES[-1], sample_counts={"universe_count": 30}),
            {"A": [1, 2, 3]},
            source="yahoo",
            now=NOW,
        )
    assert weekly.read_sample(tmp_path, "us", {"date": DATES[-1]}, NOW) is None
    assert not list(tmp_path.iterdir())


def test_changed_list_preserves_outgoing_names_and_never_counts_missing_as_flat(
    tmp_path, monkeypatch
):
    from lei_signal.market_context import weekly_capture as capture

    day0, day1 = DATES[-2:]
    prior = {"date": day0, "ma50_pct": 10}
    final = {"date": day1, "ma50_pct": 12}
    first = [f"sz{i:06d}" for i in range(1, 301)]
    last = [*first[1:], "sz000301"]
    monkeypatch.setattr(weekly, "cn_members", lambda raw, day: first if day == day0 else last)
    monkeypatch.setattr(capture, "cn_members", lambda raw, day: last)
    monkeypatch.setattr(capture, "_roster", lambda: b"second list")
    weekly.save_sample(
        tmp_path,
        "cn",
        prior,
        {k: [12, 10, 8] for k in first},
        source="westock",
        now=NOW.replace(day=5),
        roster=b"first list",
    )
    prices = {k: list(zip(DATES, [10, 8, 9], strict=True)) for k in first}
    prices["sz000301"] = list(zip(DATES, [10, 8, 7], strict=True))
    monkeypatch.setattr(capture, "datetime", type("Clock", (), {"now": lambda tz: NOW}))
    for with_missing in (False, True):
        dest = tmp_path / str(with_missing)
        dest.mkdir()
        if with_missing:
            prices.pop(first[0])
        capture.stage_cn(dest, final, prices, cache=tmp_path, previous=[prior])
        result = weekly.read_sample(dest, "cn", final, NOW, fixed_list=first)
        assert result["current"]["up"] == 299 and result["swaps"] == 1
        held = result["held_list"]
        assert held["current"]["up"] == held["common"] == (299 if with_missing else 300)
        assert held["missing"] == int(with_missing)
        assert held["current"]["flat"] == 0


def test_one_failed_weekly_capture_cannot_publish_over_daily_history(tmp_path):
    from hashlib import sha256

    from lei_signal.market_context import weekly_capture as capture

    out = tmp_path / "collected"
    out.mkdir()
    target = tmp_path / "sp500_ma_breadth_history.json"
    row = {"date": DATES[-1], "sample_counts": {"universe_count": 2}}
    frame = pd.DataFrame({"A": [9, 9, 10], "B": [2, 3, 2]}, index=pd.to_datetime(DATES))
    ledger = json.dumps([row]).encode()
    target.write_bytes(ledger)
    summary = {"as_of": row["date"], "sha256": sha256(ledger).hexdigest()}
    with pytest.raises(ValueError):
        capture.publish(tmp_path, out, "us", summary, NOW)
    weekly.save_sample(
        out, "us", row, capture.us_prices(frame, ["A", "B"], DATES), source="yahoo", now=NOW
    )
    with pytest.raises(ValueError):
        capture.publish(tmp_path, out, "us", dict(summary, sha256="x"), NOW)
    assert capture.publish(tmp_path, out, "us", summary, NOW) == DATES[-1]
    assert weekly.read_sample(tmp_path, "us", row, NOW)["current"]["up"] == 1
    assert target.read_bytes() == ledger
    with pytest.raises(ValueError):
        capture.us_prices(pd.concat([frame, frame]), ["A", "B"], DATES)


def test_index_contribution_not_implied_by_count_or_magnitude():
    observed = weekly.changes(
        {"a": [2, 4, 3], "b": [1, 1, 1.01], "c": [100, 100, 104], "d": [1, None, 2]}
    )
    assert observed["current"]["up"] == 2
    assert observed["current"]["middle_pct"] == 1
    assert observed["previous"]["middle_pct"] == 0


@pytest.mark.parametrize("absent_roster", [False, True])
def test_close_update_carries_optional_evidence_without_blocking_daily_refresh(
    tmp_path, monkeypatch, absent_roster
):
    from decimal import Decimal
    from types import SimpleNamespace

    from lei_signal.market_context import cn_breadth_refresh as domestic
    from lei_signal.market_context import observation_cycle, observation_refresh, us_breadth_refresh
    from lei_signal.market_context import weekly_capture as capture
    from lei_signal.market_context.observation_sessions import MarketClock

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    for module in (capture, domestic, observation_refresh, us_breadth_refresh):
        monkeypatch.setattr(module, "datetime", Clock)
    for module in (observation_refresh, us_breadth_refresh):
        monkeypatch.setattr(module, "cache_root", lambda: tmp_path)
    out = tmp_path / "result"
    plan = dict(
        output=str(out), external_mount=str(tmp_path), external_device=tmp_path.stat().st_dev
    )
    monkeypatch.setattr("lei_signal.research.output_storage.plan_output", lambda *a, **k: plan)
    monkeypatch.setattr(observation_cycle, "finish_cycle", lambda cache, file, state, **kw: state)
    monkeypatch.setattr(
        "lei_signal.api.freshness_hub.get_freshness_hub",
        lambda: SimpleNamespace(notify_domains_updated=lambda *a, **kw: None),
    )
    monkeypatch.setattr(domestic, "_guard", lambda output: None)
    monkeypatch.delenv("LEI_CN_BREADTH_USE_WESLOCK", raising=False)
    symbols = [f"sz{i:06d}" for i in range(1, 301)]
    cn_days = MarketClock("CN", NOW).complete
    quotes = [(day, Decimal(10 + i)) for i, day in enumerate(cn_days)]
    monkeypatch.setattr(
        domestic, "_official_listings", lambda **kw: ({k: cn_days[0] for k in symbols}, {})
    )
    monkeypatch.setattr(domestic, "_direct_session", lambda **kw: None)
    monkeypatch.setattr(
        domestic, "_fetch_http_symbol", lambda *a, **kw: (quotes, DATES[-1], "sina_qfq")
    )

    def roster():
        if absent_roster:
            raise OSError("late composition file")
        return b"fixture"

    monkeypatch.setattr(capture, "_roster", roster)
    for mod in (capture, weekly):
        monkeypatch.setattr(mod, "cn_members", lambda raw, day: symbols)
    us_days = MarketClock("US", NOW).complete
    quote = pd.Series([100 + i for i in range(len(us_days))], index=pd.to_datetime(us_days))
    monkeypatch.setattr(us_breadth_refresh, "fetch_chart", lambda *a: quote)
    pd.DataFrame(columns=[f"U{i}" for i in range(110)]).to_parquet(
        tmp_path / "sp500_klines.parquet"
    )
    for market in ["cn", "us"]:
        target = tmp_path / capture.SCOPES[market][0]
        target.write_text(json.dumps([{"date": "2026-12-10"}]))
    state = observation_refresh.run(scopes=("breadth-cn", "breadth-us"), now=NOW, force=True)
    for market in ["cn", "us"]:
        record = state["breadth-" + market]
        assert record["status"] == "updated" and record["as_of"] == DATES[-1]
        target = tmp_path / capture.SCOPES[market][0]
        prior, latest = json.loads(target.read_bytes())
        assert prior == {"date": "2026-12-10"}
        checked = weekly.read_sample(tmp_path, market, latest, NOW)
        if absent_roster and market == "cn":
            assert checked is None and not record["weekly_sample"]["as_of"]
        else:
            assert checked["current"]["up"] == (300 if market == "cn" else 110)
            assert record["weekly_sample"]["as_of"] == DATES[-1]
