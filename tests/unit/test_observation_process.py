"""Exercise the same collectors and ledger entry point with entirely local, disposable data."""

import json
import sys
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from lei_signal.market_context import observation_refresh as runner
from lei_signal.market_context import signal_forward_tracker as tracker
from lei_signal.market_context import verified_macro_signals as macro

CN = "cn-offshore-fxi-ma120"
US = "us-panic-bottom"
END = datetime.fromisoformat("2026-12-11T22:45:00Z")
LIVE = "cn_style_indices.parquet"
NAMES = ["sh000015", "sh000300", "sh000905"]


def sample_frame(cols=NAMES):
    return pd.DataFrame(
        {col: float(i + 10) for i, col in enumerate(cols)},
        index=pd.bdate_range(end="2026-12-11", periods=211, name="date"),
    )


def mock_sources(monkeypatch, tmp_path, *, us=False, age=4800):
    from lei_signal.fundamentals import sources
    from lei_signal.market_context import cn_crash_density

    mdir = macro._macro_dir(tmp_path)
    mdir.mkdir(exist_ok=True, parents=True)
    stamp = mdir / macro._REFRESH_STAMP
    rec = {
        "checked_at": (END - pd.Timedelta(seconds=age)).isoformat(),
        "cutoff": "2026-12-11",
        "as_of": "2026-12-11",
    }
    stamp.write_text(
        json.dumps(
            {
                "sources": {
                    k: rec for k in ["money_credit", "ext_global_signals", "cn_style_indices"]
                },
                "updated": {"cn_style_indices": "2026-12-11", "ext_global_signals": "2026-12-12"},
            }
        )
    )
    (mdir / macro._CREDIT_FILE).write_text("{}")
    if us:
        cached = json.loads(stamp.read_text())
        cached["sources"]["money_credit"]["checked_at"] = "2026-12-14T17:22:00+00:00"
        stamp.write_text(json.dumps(cached))
    monkeypatch.setattr(
        cn_crash_density,
        "refresh_cn_crash_density",
        lambda *a, **k: {"status": "up_to_date", "last_date": "2026-12-11"},
    )
    due = macro._source_due

    def single(key, **kwargs):
        return key == ("ext_global_signals" if us else "cn_style_indices") and due(key, **kwargs)

    monkeypatch.setattr(macro, "_source_due", single)
    calls = []

    def block(*a, **kw):
        pytest.fail("unexpected network access")

    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(stock_zh_index_daily=block))
    monkeypatch.setattr(sources, "fetch_yahoo_chart_closes", block)
    monkeypatch.setattr("time.sleep", lambda _: None)
    return mdir, stamp, calls, sys.modules["akshare"], sources


def setup_style(monkeypatch, tmp_path, *, age=4800):
    mdir, stamp, calls, ak, _ = mock_sources(monkeypatch, tmp_path, age=age)
    path = mdir / LIVE
    raw = sample_frame()
    raw.iloc[-1, 1:] = float("nan")
    raw["extra"] = 7.0
    raw.to_parquet(path)
    fresh = sample_frame().iloc[1:].copy()

    def quote(*, symbol):
        calls.append(symbol)
        return fresh[[symbol]].rename(columns={symbol: "close"}).reset_index()

    ak.stock_zh_index_daily = quote
    return path, stamp, calls, fresh


def test_incomplete_row_retries_same_source_and_preserves_older_history(tmp_path, monkeypatch):
    path, stamp, calls, fresh = setup_style(monkeypatch, tmp_path)
    before = pd.read_parquet(path)
    # A provider may include a pending next-day observation. It must not be published.
    fresh.loc[pd.Timestamp("2026-12-14")] = [999] * 3
    macro.refresh_verified_macro_cache(tmp_path, now=END)
    assert set(calls) == set(NAMES)
    expected = before.copy()
    expected.iloc[-1, 1:3] = [11.0, 12.0]
    pd.testing.assert_frame_equal(pd.read_parquet(path), expected)
    assert json.loads(stamp.read_text())["sources"]["cn_style_indices"]["as_of"] == "2026-12-11"
    calls.clear()
    macro.refresh_verified_macro_cache(tmp_path, now=END)
    assert not calls


def test_disagreement_or_missing_data_cannot_replace_a_good_file(tmp_path, monkeypatch):
    path, stamp, calls, fresh = setup_style(monkeypatch, tmp_path)
    fresh.iloc[-1, 2] = float("nan")
    before = path.read_bytes()
    out = macro.refresh_verified_macro_cache(tmp_path, now=END)
    assert path.read_bytes() == before and calls
    assert out["errors"]["cn_style_indices"]
    assert out["updated"].get("cn_style_indices") != "2026-12-11"
    assert json.loads(stamp.read_text())["sources"]["cn_style_indices"]["as_of"] == "2026-12-10"
    fresh.iloc[-1, 2] = 12.0
    fresh.iloc[-3, 1] = 2000.0
    calls.clear()
    assert macro.refresh_verified_macro_cache(tmp_path, now=END + pd.Timedelta(minutes=31))[
        "errors"
    ]["cn_style_indices"]
    assert calls
    assert path.read_bytes() == before


def test_retry_interval_is_not_confirmation(tmp_path, monkeypatch):
    path, stamp, calls, fresh = setup_style(monkeypatch, tmp_path, age=4)
    before = path.read_bytes()
    out = macro.refresh_verified_macro_cache(tmp_path, now=END)
    assert not calls and out["status"] != "up_to_date"
    assert out["updated"].get("cn_style_indices") == "2026-12-10"
    assert path.read_bytes() == before


def test_us_fx_row_cannot_mask_missing_qqq_or_install_an_intraday_price(tmp_path, monkeypatch):
    mdir, stamp, calls, _, sources = mock_sources(monkeypatch, tmp_path, us=True)
    path = mdir / macro._EXT_GLOBAL_SIGNALS_FILE
    df = sample_frame(["spy", "qqq", "fxi", "usdkrw"])
    df.at[pd.Timestamp("2026-12-11"), "qqq"] = None
    df.at[pd.Timestamp("2026-12-12"), "usdkrw"] = 1350.0
    df.to_parquet(path)

    def feed(sym, period):
        calls.append(sym)
        return [("2026-12-11", 11.0), ("2026-12-14", 998.0)] if sym == "QQQ" else []

    monkeypatch.setattr(sources, "fetch_yahoo_chart_closes", feed)
    at = datetime.fromisoformat("2026-12-14T17:23:00Z")
    macro.refresh_verified_macro_cache(tmp_path, now=at)
    got = pd.read_parquet(path)
    assert "QQQ" in calls
    assert got["qqq"].dropna().iloc[-1] == 11
    assert got.at[pd.Timestamp("2026-12-12"), "usdkrw"] == 1350.0
    assert got["qqq"].last_valid_index() == pd.Timestamp("2026-12-11")
    assert json.loads(stamp.read_text())["sources"]["ext_global_signals"]["as_of"] == "2026-12-11"


def card(key, as_of):
    return dict(
        key=key, market=key[:2], title_cn="fixture", tier="core", status_tone="risk", as_of=as_of
    )


def enter(tmp_path, monkeypatch, at, quotes, rows=None):
    monkeypatch.setattr(tracker, "_load_tracker_benchmarks", lambda *_: quotes)
    signals = rows if rows is not None else [card(US, "2026-11-30")]
    res = tracker.annotate_signals_and_resonance(signals)
    result = tracker.update_signal_forward_tracker(
        tmp_path, signals, res, now=datetime.fromisoformat(at)
    )
    f = tmp_path / tracker.LEDGER_FILENAME
    entries = json.loads(f.read_text())["entries"] if f.exists() else {}
    return result, entries


def test_one_side_can_close_without_receiving_the_other_markets_intraday_values(
    tmp_path, monkeypatch
):
    q = {
        "spy": pd.Series([100.0, 109.0], index=pd.to_datetime(["2026-11-27", "2026-11-30"])),
        "sh000300": pd.Series([200.0], index=pd.to_datetime(["2026-11-30"])),
    }
    cards = [card(US, "2026-11-30"), card(CN, "2026-11-30")]
    _, e = enter(tmp_path, monkeypatch, "2026-11-30T17:23:00Z", q, cards)
    assert not e.get(US)
    assert e[CN]["2026-11-30"]["entry_price"] == 200.0
    q["spy"].iloc[-1] = 105.0
    _, e = enter(tmp_path, monkeypatch, "2026-11-30T22:40:00Z", q, cards)
    assert e[US]["2026-11-30"]["entry_price"] == 105.0
    first = (tmp_path / tracker.LEDGER_FILENAME).read_bytes()
    q["spy"].iloc[-1] = 99.0
    enter(tmp_path, monkeypatch, "2026-11-30T23:15:00Z", q, cards)
    assert (tmp_path / tracker.LEDGER_FILENAME).read_bytes() == first


def test_a_stale_quote_must_not_create_a_fictitious_day(tmp_path, monkeypatch):
    _, entries = enter(
        tmp_path,
        monkeypatch,
        "2026-12-01T22:02:00Z",
        {"spy": pd.Series([101.0], index=pd.to_datetime(["2026-11-30"]))},
        [card(US, "2026-12-01")],
    )
    assert not entries.get(US)


def test_latest_us_source_date_does_not_migrate_to_chinese_combo(tmp_path, monkeypatch):
    cards = [card(key, "2026-11-30") for key in tracker.CN_DEFENSE_6_ORDER]
    cards.append(card("us-krw-stress", "2026-12-01"))
    _, entries = enter(
        tmp_path,
        monkeypatch,
        "2026-11-30T22:12:00Z",
        {"sh000300": pd.Series([100.0], index=pd.to_datetime(["2026-11-30"]))},
        cards,
    )
    assert entries["resonance-cn-6"]["2026-11-30"]["signal_as_of"] == "2026-11-30"


def test_cannot_turn_an_unreadable_ledger_into_an_empty_file(tmp_path, monkeypatch):
    f = tmp_path / tracker.LEDGER_FILENAME
    for data in [
        b'{"entries":',
        b'{"entries":[]}',
        b'{"version":2,"entries":{}}',
        b'{"version":1,"entries":{},"entries":{}}',
    ]:
        f.write_bytes(data)
        with pytest.raises(ValueError):
            enter(
                tmp_path,
                monkeypatch,
                "2026-11-30T22:00:00Z",
                {"spy": pd.Series([101.0], index=pd.to_datetime(["2026-11-30"]))},
            )
        assert f.read_bytes() == data


def test_old_intraday_record_or_missing_intermediate_closes_are_not_settled_late(
    tmp_path, monkeypatch
):
    idx = pd.bdate_range("2026-11-30", "2026-12-31").difference(pd.to_datetime(["2026-12-25"]))
    s = pd.Series(100.0, index=idx)
    s.at[pd.Timestamp("2026-12-29")] = 105.0
    s.at[pd.Timestamp("2026-12-30")] = 107.0
    enter(tmp_path, monkeypatch, "2026-11-30T22:15:00Z", {"spy": s.iloc[:1]})
    _, e = enter(tmp_path, monkeypatch, "2026-12-01T22:15:00Z", {"spy": s}, [])
    assert e[US]["2026-11-30"]["ret_20d"] is None
    _, e = enter(
        tmp_path,
        monkeypatch,
        "2026-12-31T22:05:00Z",
        {"spy": s.drop(pd.Timestamp("2026-12-07"))},
        [],
    )
    assert e[US]["2026-11-30"]["ret_20d"] is None
    f = tmp_path / tracker.LEDGER_FILENAME
    old = json.loads(f.read_text())
    early = deepcopy(old)
    early["entries"][US]["2026-11-30"]["recorded_at"] = "2026-11-30T17:23:00Z"
    f.write_text(json.dumps(early))
    _, e = enter(tmp_path, monkeypatch, "2026-12-31T22:05:00Z", {"spy": s}, [])
    assert e[US]["2026-11-30"]["ret_20d"] is None
    f.write_text(json.dumps(old))
    _, e = enter(tmp_path, monkeypatch, "2026-12-31T22:05:00Z", {"spy": s}, [])
    assert e[US]["2026-11-30"]["ret_20d"] == 5.0
    assert e[US]["2026-11-30"]["settled_20d_date"] == "2026-12-29"


def safe_runner(monkeypatch, tmp_path):
    """Go through the real clock and recorder. Suppress all external side effects."""
    from lei_signal.market_context import macro_beacon as beacon

    monkeypatch.setattr(runner, "cache_root", lambda: str(tmp_path))
    monkeypatch.setattr(beacon, "_maybe_send_desktop_alerts", lambda *a, **k: [])
    monkeypatch.setattr(beacon, "_update_forward_ledger", lambda *a, **k: None)
    monkeypatch.setattr(beacon, "evaluate_position_guide", lambda *a, **k: None)

    def dataset(*, cache_dir, now):
        assert cache_dir == tmp_path
        return [card(k, "2026-12-11") for k in tracker.SIGNAL_TAXONOMY], []

    monkeypatch.setattr(beacon, "evaluate_verified_macro_signals", dataset)
    return beacon


def test_scheduled_refresh_to_read_only_followup_is_one_compatible_path(monkeypatch, tmp_path):
    from lei_signal.copilot.research_followup import normalize_followup, read_followup
    from lei_signal.research.observation_timing import read_local

    path, stamp, calls, _ = setup_style(monkeypatch, tmp_path)
    sample_frame(["spy", "qqq", "fxi", "usdkrw"]).to_parquet(
        path.parent / macro._EXT_GLOBAL_SIGNALS_FILE
    )
    safe_runner(monkeypatch, tmp_path)
    out = runner.run(now=END, scopes=())
    assert out["observations"]["status"] == "checked"
    assert out["observations"]["missing_signals"] == 0
    assert out["observations"]["recording_updated"]
    assert set(calls) == set(NAMES)
    f = tmp_path / tracker.LEDGER_FILENAME
    raw = json.loads(f.read_text())
    assert len(raw["entries"]) == 22
    assert all(list(row) == ["2026-12-11"] for row in raw["entries"].values())
    saved = (f.read_bytes(), path.read_bytes(), stamp.read_bytes())
    topic = "20项提醒"
    report = read_followup(topic, now=END, read_observations=lambda now: read_local(tmp_path, now))
    result = normalize_followup(report, {"query": topic, "research_scope": "followup"})
    assert result["as_of"]["observation_through"] == {"US": "2026-12-11", "CN": "2026-12-11"}
    assert result["facts"]["observation_state"] == "waiting"
    assert result["facts"]["markets"]["US"]["signals"] == 9
    assert result["facts"]["markets"]["CN"]["signals"] == 11
    assert result["facts"]["markets"]["US"]["windows"]["20"]["complete_starts"] == 0
    calls.clear()
    repeat = runner.run(now=END, scopes=())
    assert not repeat["observations"]["recording_updated"] and not calls
    assert saved == (f.read_bytes(), path.read_bytes(), stamp.read_bytes())


def test_retry_and_broken_record_are_visible_without_rewriting_source_or_alerting(
    monkeypatch, tmp_path
):
    path, _, calls, _ = setup_style(monkeypatch, tmp_path, age=3)
    before = path.read_bytes()
    safe_runner(monkeypatch, tmp_path)
    out = runner.run(now=END, scopes=())
    assert out["status"] == "partial"
    assert out["observations"]["sources"]["cn_style_indices"] == "2026-12-10"
    assert out["observations"]["missing_signals"] == 20
    assert not calls and before == path.read_bytes()
    f = tmp_path / tracker.LEDGER_FILENAME
    f.write_bytes(b"not a ledger")
    out = runner.run(now=END, scopes=())
    assert out["status"] == "partial"
    assert out["observations"]["recording_error"] == "JSONDecodeError"
    assert f.read_bytes() == b"not a ledger"
    status = json.loads((tmp_path / "market_observation_refresh_status.json").read_text())
    assert status["signal-observations"] == out["observations"]
    assert "not a ledger" not in json.dumps(out)


def test_calendar_cannot_borrow_another_market_or_retroactively_add_a_missing_day(
    tmp_path, monkeypatch
):
    from lei_signal.market_context.observation_sessions import collection_cutoffs

    day = datetime.fromisoformat("2026-12-25T22:30:00Z")
    assert collection_cutoffs(day, runner.completed_cutoffs(day)) == {
        "cn": "2026-12-25",
        "us": "2026-12-24",
    }
    assert not enter(
        tmp_path,
        monkeypatch,
        "2026-12-01T18:00:00Z",
        {"spy": pd.Series([101.0], index=pd.to_datetime(["2026-11-30"]))},
    )[1]
    q = {
        "spy": pd.Series([101.0], index=pd.to_datetime(["2027-01-04"])),
        "sh000300": pd.Series([123.0], index=pd.to_datetime(["2027-01-04"])),
    }
    _, e = enter(
        tmp_path,
        monkeypatch,
        "2027-01-04T22:05:00Z",
        q,
        [card(US, "2027-01-04"), card(CN, "2027-01-04")],
    )
    assert not e.get(CN)
    assert "2027-01-04" in e[US]


def test_partial_combo_substitute_etf_and_duplicate_dates_never_count(tmp_path, monkeypatch):
    now = "2026-11-30T22:05:00Z"
    s = pd.Series([101.0], index=pd.to_datetime(["2026-11-30"]))
    assert not enter(tmp_path, monkeypatch, now, {"etf_510300": s}, [card(CN, "2026-11-30")])[1]
    assert not enter(tmp_path, monkeypatch, now, {"spy": pd.concat([s, s])})[1]
    _, e = enter(tmp_path, monkeypatch, now, {"sh000300": s}, [card(CN, "2026-11-30")])
    assert set(e) == {CN}


def test_conflicting_reference_or_preexisting_endpoint_is_not_overridden(tmp_path, monkeypatch):
    dates = pd.bdate_range("2026-11-30", "2026-12-31").difference(pd.to_datetime(["2026-12-25"]))
    s = pd.Series(100.0, index=dates)
    enter(tmp_path, monkeypatch, "2026-11-30T22:15:00Z", {"spy": s.iloc[:1]})
    f = tmp_path / tracker.LEDGER_FILENAME
    original = json.loads(f.read_bytes())
    for extra in (
        dict(entry_price=140.0),
        dict(benchmark_key="qqq"),
        dict(signal_as_of="2026-12-01"),
        dict(settled_20d_date="2026-12-30"),
        dict(ret_20d=4.0),
    ):
        saved = deepcopy(original)
        saved["untouched_metadata"] = {"unknown": "保留"}
        saved["entries"][US]["2026-11-30"].update(extra)
        f.write_text(json.dumps(saved))
        before = f.read_bytes()
        enter(tmp_path, monkeypatch, "2026-12-31T22:05:00Z", {"spy": s, "qqq": s}, [])
        assert f.read_bytes() == before


def test_actual_cn_release_and_scheduler_both_have_to_be_ready():
    from lei_signal.market_context import cn_breadth_refresh

    before = "2026-11-23"
    today = "2026-11-24"
    for stamp, provider, expected in [
        ("15:29", before, before),
        ("15:30", today, before),
        ("15:59", today, before),
        ("16:00", today, today),
        ("17:00", today, today),
    ]:
        now = datetime.fromisoformat(f"2026-11-24T{stamp}:00+08:00")
        assert cn_breadth_refresh.closed_cutoff(now) == provider
        assert runner._scope_cutoff("breadth-cn", runner.completed_cutoffs(now), now) == expected


def test_explicit_replay_cannot_touch_real_book_location(tmp_path, monkeypatch):
    from lei_signal.api import config

    monkeypatch.setattr(config, "cache_root", lambda: str(tmp_path))
    assert not (tmp_path / tracker.LEDGER_FILENAME).exists()
    with pytest.raises(ValueError, match="演练"):
        tracker.update_signal_forward_tracker(tmp_path, [], {}, now=END, benchmarks_override={})
    assert not (tmp_path / tracker.LEDGER_FILENAME).exists()


def test_source_failures_cannot_replace_a_corrupt_or_duplicate_file(tmp_path, monkeypatch):
    path, _, calls, _ = setup_style(monkeypatch, tmp_path)
    duplicate = sample_frame()
    pd.concat([duplicate, duplicate.tail(1)]).to_parquet(path)
    before = path.read_bytes()
    got = macro.refresh_verified_macro_cache(tmp_path, now=END)
    assert got["status"] == "partial" and got["errors"]["cn_style_indices"]
    assert not calls and path.read_bytes() == before
    path.write_bytes(b"bad parquet")
    later = macro.refresh_verified_macro_cache(tmp_path, now=END + pd.Timedelta(minutes=31))
    assert later["status"] == "partial" and later["errors"]["cn_style_indices"]
    assert path.read_bytes() == b"bad parquet" and not calls


def test_private_test_copies_share_exact_recorder_and_audit_sources(monkeypatch, tmp_path):
    from lei_signal.copilot.research_followup import read_followup
    from lei_signal.research.observation_timing import read_local

    path, _, _, _ = setup_style(monkeypatch, tmp_path)
    src = sample_frame(["spy", "qqq", "fxi", "usdkrw"])
    fp = path.parent / macro._EXT_GLOBAL_SIGNALS_FILE
    src.to_parquet(fp)
    safe_runner(monkeypatch, tmp_path)
    assert runner.run(now=END, scopes=())["observations"]["missing_signals"] == 0
    pd.concat([src, src.tail(1)]).to_parquet(fp)
    reread = read_followup(
        "20项提醒", now=END, read_observations=lambda now: read_local(tmp_path, now)
    )
    assert reread["data"]["status"] == "partial"
    markets = reread["data"]["facts"]["markets"]
    assert markets["CN"]["as_of"] == "2026-12-11"
    assert markets["US"]["state"] == "incomplete_quotes" and not markets["US"]["as_of"]
    assert "spy" not in tracker._load_tracker_benchmarks(tmp_path)


def test_opening_reading_does_not_change_snapshot_or_publication_time(tmp_path, monkeypatch):
    from lei_signal.market_context import macro_beacon as beacon

    path, _, calls, _ = setup_style(monkeypatch, tmp_path)
    sample_frame(["spy", "qqq", "fxi"]).to_parquet(path.parent / macro._EXT_GLOBAL_SIGNALS_FILE)
    safe_runner(monkeypatch, tmp_path)

    def forbidden(*a, **kw):
        pytest.fail("a default read must not append, notify, or change a position")

    monkeypatch.setattr(beacon, "_maybe_send_desktop_alerts", forbidden)
    monkeypatch.setattr(beacon, "_update_forward_ledger", forbidden)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    view = beacon.evaluate_macro_beacon(cache=tmp_path, now=END)
    assert view["ledger"] == []
    assert not view["forward_tracker"]["recording_updated"]
    assert view["forward_tracker"]["missing_signals"] == 20
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
    safe_runner(monkeypatch, tmp_path)
    report = runner.run(now=END, scopes=())
    assert report["observations"]["missing_signals"] == 0
    f = tmp_path / tracker.LEDGER_FILENAME
    saved = f.read_bytes()
    stored = json.loads(saved)
    later = beacon.evaluate_macro_beacon(cache=tmp_path, now=END + pd.Timedelta(minutes=5))
    assert later["forward_tracker"]["latest_tracked_date"] == "2026-12-11"
    assert later["forward_tracker"]["updated_at"] == stored["updated_at"]
    assert not later["forward_tracker"]["recording_updated"] and f.read_bytes() == saved


def test_registered_case_and_recorder_use_same_source_root(tmp_path, monkeypatch):
    from lei_signal.research.release_case import read_registered_case

    monkeypatch.setenv("LEI_CACHE_ROOT", str(tmp_path))
    monkeypatch.setenv("LEI_LAB_HOME", str(tmp_path / "unused"))
    path, _, _, _ = setup_style(monkeypatch, tmp_path)
    fresh = sample_frame()
    fresh.to_parquet(path)
    spec = dict(
        kind="cn_index_close_after_signal",
        signal_date="2026-09-30",
        entry_closes={"sh000300": 11.0, "sh000905": 12.0},
        horizons=[20, 60],
    )
    row = {
        "evidence_status": {"state": "current"},
        "evidence": {"lock_plan": {"data": {"case_followup": spec}}},
    }
    case = read_registered_case(row, now=END)
    assert case["status"] == "read" and case["as_of"] == "2026-12-11"
    assert case["elapsed_sessions"] == 46 and case["windows"][0]["return_pct"] == {
        "沪深300": 0.0,
        "中证500": 0.0,
    }


def test_full_daily_cycle_uses_same_observation_logic_as_idle_cycle(tmp_path, monkeypatch):
    from lei_signal.api import freshness_hub
    from lei_signal.research import output_storage

    path, _, _, _ = setup_style(monkeypatch, tmp_path)
    sample_frame(["spy", "qqq", "fxi"]).to_parquet(path.parent / macro._EXT_GLOBAL_SIGNALS_FILE)
    safe_runner(monkeypatch, tmp_path)
    proof = tmp_path / "isolated" / "result"
    monkeypatch.setattr(
        output_storage,
        "plan_output",
        lambda *a, **k: dict(
            output=str(proof), external_mount=str(tmp_path), external_device=tmp_path.stat().st_dev
        ),
    )
    monkeypatch.setattr(runner, "refresh_cn_erp", lambda sub, cutoff, cache: dict(as_of=cutoff))
    calls = []
    hub = SimpleNamespace(notify_domains_updated=lambda domains, **kwargs: calls.append(domains))
    monkeypatch.setattr(freshness_hub, "get_freshness_hub", lambda: hub)
    full = runner.run(now=END, scopes=("erp-cn",))
    assert full["scopes"]["erp-cn"]["status"] == "updated"
    assert full["observations"]["status"] == "checked" and full["status"] == "checked"
    assert full["observations"]["missing_signals"] == 0 and len(calls) == 2
    readback = runner.run(now=END, scopes=("erp-cn",))
    assert readback["status"] == "up_to_date"
    assert not readback["observations"]["recording_updated"] and len(calls) == 2


def test_empty_sources_install_only_after_all_required_symbols_are_present(tmp_path):
    from lei_signal.market_context import observation_sources as src

    frame = sample_frame()
    fp = tmp_path / LIVE

    def daily(*, symbol):
        return frame[[symbol]].rename(columns={symbol: "close"}).reset_index()

    assert src.refresh_style(fp, daily, "2026-12-11") == "2026-12-11"
    pd.testing.assert_frame_equal(pd.read_parquet(fp), frame, check_freq=False)
    us = tmp_path / macro._EXT_GLOBAL_SIGNALS_FILE
    with pytest.raises(ValueError):
        src.refresh_global(
            us, lambda k, period: [("2026-12-11", 100.0)] if k == "SPY" else [], "2026-12-11"
        )
    assert not us.exists()


def test_two_independent_writer_requests_cannot_discard_each_others_new_records(
    tmp_path, monkeypatch
):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    gate = Event()
    q = {
        "sh000300": pd.Series([190.0], index=pd.to_datetime(["2026-12-11"])),
        "spy": pd.Series([99.0], index=pd.to_datetime(["2026-12-11"])),
    }

    def source(*args):
        gate.set()
        time.sleep(0.08)
        return q

    monkeypatch.setattr(tracker, "_load_tracker_benchmarks", source)

    def save(key):
        cards = [card(key, "2026-12-11")]
        res = tracker.annotate_signals_and_resonance(cards)
        return tracker.update_signal_forward_tracker(tmp_path, cards, res, now=END)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(save, US)
        assert gate.wait(3)
        second = pool.submit(save, CN)
        assert first.result()["recording_updated"]
        assert second.result()["recording_updated"]
    assert set(json.loads((tmp_path / tracker.LEDGER_FILENAME).read_bytes())["entries"]) == {CN, US}


def test_partial_indicator_is_never_frozen_as_quiet_and_can_retry_same_day(tmp_path, monkeypatch):
    from lei_signal.market_context import cn_crash_density

    source = pd.DataFrame({"crash5_pct": 0.9}, index=pd.bdate_range(end="2026-12-11", periods=51))
    pending = source.drop(source.index[-10:-1])
    monkeypatch.setattr(cn_crash_density, "load_crash_density", lambda *_: pending)
    unfinished, _ = macro._eval_cn_crash_cascade(tmp_path)
    assert "补齐" in unfinished["status_badge_cn"]
    quotes = {"sh000300": pd.Series([134.0], index=pd.to_datetime(["2026-12-11"]))}
    at = "2026-12-11T08:30:00Z"
    result, entries = enter(tmp_path, monkeypatch, at, quotes, [unfinished])
    assert not entries and result["tracked_signal_count"] == 0
    assert unfinished["key"] in result["recording_issues"]
    # A single missing session can be hidden by the count of recent calendar days.
    pending = source.drop(source.index[-3])
    gap, _ = macro._eval_cn_crash_cascade(tmp_path)
    assert not enter(tmp_path, monkeypatch, at, quotes, [gap])[1]
    pending = source
    complete, _ = macro._eval_cn_crash_cascade(tmp_path)
    out, entries = enter(tmp_path, monkeypatch, at, quotes, [complete])
    assert out["tracked_signal_count"] == 1
    assert entries[complete["key"]]["2026-12-11"]["is_lit"] is False


def test_real_coverage_needs_prices_state_and_recorded_time(tmp_path, monkeypatch):
    path, _, _, _ = setup_style(monkeypatch, tmp_path)
    sample_frame(["spy", "qqq", "fxi"]).to_parquet(path.parent / macro._EXT_GLOBAL_SIGNALS_FILE)
    safe_runner(monkeypatch, tmp_path)
    assert runner.run(now=END, scopes=())["observations"]["missing_signals"] == 0
    f = tmp_path / tracker.LEDGER_FILENAME
    good = json.loads(f.read_text())
    for attr in ["recorded_at", "is_lit", "entry_price", "benchmark_key", "signal_as_of"]:
        changed = deepcopy(good)
        changed["entries"][US]["2026-12-11"].pop(attr)
        f.write_text(json.dumps(changed))
        before = f.read_bytes()
        receipt = runner.run(now=END, scopes=())
        assert receipt["status"] == "partial" and receipt["observations"]["status"] == "partial"
        assert f.read_bytes() == before
    for extra in [
        dict(recorded_at="2026-12-11T17:00:00Z"),
        dict(entry_price=123.0),
        dict(signal_as_of="2026-12-12"),
    ]:
        changed = deepcopy(good)
        changed["entries"][US]["2026-12-11"].update(extra)
        f.write_text(json.dumps(changed))
        before = f.read_bytes()
        receipt = runner.run(now=END, scopes=())["observations"]
        assert receipt["status"] == "partial" and receipt["unverified_signals"] == 1
        assert f.read_bytes() == before


def test_empty_book_is_not_a_twenty_item_success(tmp_path, monkeypatch):
    rows = [card(k, "2026-12-11") for k in tracker.SIGNAL_TAXONOMY]
    out, e = enter(tmp_path, monkeypatch, END.isoformat(), {}, rows)
    assert not e
    assert out["tracked_signal_count"] == 0 and out["tracked_resonance_count"] == 0
    assert "已封存 20" not in out["status_summary_cn"]
    assert out["missing_signals"] == 20 and not out["recording_updated"]


def test_uncertain_or_duplicate_source_does_not_create_a_combo(tmp_path, monkeypatch):
    cards = [card(key, "2026-11-30") for key in tracker.CN_DEFENSE_6_ORDER]
    quotes = {
        "sh000300": pd.Series([110.0], index=pd.to_datetime(["2026-11-30"])),
        "sh000905": pd.Series([112.0], index=pd.to_datetime(["2026-11-30"])),
    }
    for i, items in enumerate(
        [cards + [dict(cards[0])], [dict(cards[0], status_tone="unknown"), *cards[1:]]]
    ):
        out, e = enter(tmp_path / str(i), monkeypatch, "2026-11-30T22:30:00Z", quotes, items)
        assert "resonance-cn-6" not in e and cards[0]["key"] not in e
        assert out["recording_issues"]


def test_bad_observation_book_does_not_break_a_regular_page_read(monkeypatch, tmp_path):
    from lei_signal.market_context import macro_beacon as beacon

    safe_runner(monkeypatch, tmp_path)
    ledger = tmp_path / tracker.LEDGER_FILENAME
    ledger.write_bytes(b"corrupted")
    data = beacon.evaluate_macro_beacon(cache=tmp_path, now=END)
    assert data["forward_tracker"] is None
    assert data["recording_error"] == "JSONDecodeError"
    assert len(data["verified_signals"]) == 20
    assert ledger.read_bytes() == b"corrupted" and "corrupted" not in json.dumps(data)


def test_parent_retry_cannot_be_hidden_by_unchanged_complete_records(monkeypatch, tmp_path):
    path, _, _, _ = setup_style(monkeypatch, tmp_path)
    sample_frame(["spy", "qqq", "fxi"]).to_parquet(path.parent / macro._EXT_GLOBAL_SIGNALS_FILE)
    safe_runner(monkeypatch, tmp_path)
    state_path = tmp_path / "market_observation_refresh_status.json"
    state_path.write_text(
        json.dumps({"funding-cn": {"status": "retry_pending", "as_of": "2026-12-10"}})
    )
    data = runner.run(now=END, scopes=())
    assert not data["observations"]["missing_signals"]
    assert data["observations"]["pending_scopes"] == ["funding-cn"]
    assert data["status"] == data["observations"]["status"] == "partial"
    assert json.loads(state_path.read_text())["signal-observations"] == data["observations"]


@pytest.mark.parametrize("issue", ["crash", "incomplete", "old_error"])
def test_failed_or_cooling_secondary_source_keeps_observation_pending(issue, monkeypatch, tmp_path):
    from lei_signal.market_context import cn_crash_density

    path, stamp, _, _ = setup_style(monkeypatch, tmp_path)
    sample_frame(["spy", "qqq", "fxi"]).to_parquet(path.parent / macro._EXT_GLOBAL_SIGNALS_FILE)
    safe_runner(monkeypatch, tmp_path)
    assert runner.run(now=END, scopes=())["status"] == "up_to_date"
    if issue == "old_error":
        saved = json.loads(stamp.read_text())
        saved["sources"]["money_credit"]["error"] = "simulated pending data"
        stamp.write_text(json.dumps(saved))
    else:
        crash = (
            {"status": "failed"}
            if issue == "crash"
            else {"status": "throttled", "last_date": "2026-12-10"}
        )
        monkeypatch.setattr(cn_crash_density, "refresh_cn_crash_density", lambda *a, **kw: crash)
    summary = runner.run(now=END, scopes=())
    assert summary["status"] == summary["observations"]["collection"] == "partial"
    assert "simulated pending data" not in json.dumps(summary["observations"])


def test_active_receipt_is_visible_in_a_followup_and_cannot_certify_bad_dates(
    monkeypatch, tmp_path
):
    from lei_signal.copilot.research_followup import normalize_followup, read_followup
    from lei_signal.research.observation_timing import read_local

    path, _, _, _ = setup_style(monkeypatch, tmp_path)
    sample_frame(["spy", "qqq", "fxi"]).to_parquet(path.parent / macro._EXT_GLOBAL_SIGNALS_FILE)
    safe_runner(monkeypatch, tmp_path)
    state_path = tmp_path / "market_observation_refresh_status.json"
    runner.run(now=END, scopes=())
    saved = state_path.read_bytes()
    original = json.loads(saved)["signal-observations"]

    def collect():
        topic = "20项提醒"
        raw = read_followup(topic, now=END, read_observations=lambda t: read_local(tmp_path, t))
        return normalize_followup(raw, {"query": topic, "research_scope": "followup"})

    fresh = collect()
    assert fresh["facts"]["last_collection"]["state"] == "checked"
    assert fresh["facts"]["last_collection"]["recording_updated"]
    assert state_path.read_bytes() == saved
    for change, expected in [
        (
            {"status": "partial", "pending_scopes": ["funding-cn"], "source_error": "privateValue"},
            "partial",
        ),
        ({"status": "checked", "missing_signals": 1}, "unverified"),
        ({"checked_at": "2026-12-14T17:00:00Z"}, "unverified"),
        ({"checked_at": "2026-12-11T15:00:00Z"}, "stale"),
        ({"latest_sessions": {"CN": "2026-12-11", "US": "2026-12-10"}}, "stale"),
        ({"pending_scopes": ["privateValue"]}, "unverified"),
    ]:
        state_path.write_text(json.dumps({"signal-observations": {**original, **change}}))
        out = collect()
        assert out["status"] == "partial"
        assert out["facts"]["observation_state"] == "check_coverage"
        last = out["facts"]["last_collection"]
        assert last["state"] == expected
        if expected == "partial":
            assert last["pending_cn"] == ["国内融资交易"]
            assert "国内融资交易" in str(out["limitations"])
        assert "privateValue" not in str(out)
        assert out["facts"]["markets"]["US"]["last_verified_date"] == "2026-12-11"
    state_path.write_text("{")
    assert collect()["facts"]["last_collection"]["state"] == "unverified"
    state_path.write_text("{}")
    assert collect()["facts"]["last_collection"]["state"] == "not_recorded"
