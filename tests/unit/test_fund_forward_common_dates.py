import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest
from fastapi import HTTPException

from lei_signal.api.routes.toolbox_plus import freeze_forward_ledger
from lei_signal.fundamentals import fund_forward_ledger as ledger


@pytest.fixture
def sealed_ledger(tmp_path, monkeypatch):
    db = tmp_path / "fund.db"
    cache = tmp_path / "cache"
    study = cache / "fund_selection_study_v1"
    study.mkdir(parents=True)
    cohort = {
        "as_of_date": "2026-11-24",
        "bucket_key": "funds",
        "bucket_label": "测试组合",
        "rule_cn": "同时比较",
        "benchmark_code": "510300",
        "benchmark_name": "沪深300对照基金",
        "benchmark_entry_nav": 20.0,
        "picks": [
            {"code": "004881", "name": "基金一", "entry_nav": 8.0, "reason_cn": "理由一"},
            {"code": "000311", "name": "基金二", "entry_nav": 6.0, "reason_cn": "理由二"},
        ],
    }
    monkeypatch.setattr(
        ledger, "_now", lambda: datetime.fromisoformat("2026-11-26T11:08:18+00:00"), raising=False
    )
    monkeypatch.setattr(ledger, "default_db_path", lambda: db)
    monkeypatch.setattr(ledger, "_build_current_verified_cohorts", lambda cache=None: [cohort])
    monkeypatch.setattr(
        ledger,
        "_fetch_latest_ac_series",
        lambda code: pytest.fail(f"unexpected network fetch {code}"),
    )
    assert ledger.freeze_verified_snapshots(db_file=db, cache=cache)["frozen_count"] == 1
    return db, cache, study, cohort


def _panel(study: Path, dates: list[str], **values: list[float | None]) -> None:
    pd.DataFrame(values, index=pd.to_datetime(dates)).to_parquet(
        study / "fullmarket_enh_reinvested_nav.parquet"
    )


def _clock(monkeypatch, iso: str) -> None:
    monkeypatch.setattr(ledger, "_now", lambda: datetime.fromisoformat(iso), raising=False)


def test_legacy_cache_preserved_and_common_dates_required(sealed_ledger, monkeypatch):
    db, cache, study, _ = sealed_ledger
    old_eval = json.dumps(
        {"latest_nav_date": "2026-11-24", "portfolio_return_pct": 0.0, "picks": []}
    )
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE fund_forward_snapshots SET last_eval_json = ?, last_eval_at = 'old'",
            (old_eval,),
        )
        original = conn.execute("SELECT * FROM fund_forward_snapshots").fetchone()
    _clock(monkeypatch, "2026-12-03T19:00:00+08:00")
    dates = ["2026-11-24", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"]
    _panel(
        study,
        dates,
        **{
            "510300": [20, 18, 10, 9, 11, 15],
            "004881": [8, 9, 10, 8, 12, 50],
            "000311": [6, 8, 10, 10, 11, None],
        },
    )
    sn = ledger.evaluate_forward_ledger(db_file=db, cache=cache)["snapshots"][0]
    assert sn["as_of_date"] == "2026-11-24"
    assert sn["locked_at"] == "2026-11-26T19:08:18+08:00"
    assert sn["entry_nav_date"] == "2026-11-27"
    assert sn["latest_nav_date"] == "2026-12-01"
    assert sn["days_elapsed"] == 4
    assert sn["portfolio_return_pct"] == 15.0
    assert sn["benchmark_return_pct"] == 10.0
    assert sn["excess_return_pct"] == 5.0
    assert sn["portfolio_mdd_pct"] == -10.0
    assert sn["benchmark_mdd_pct"] == -10.0
    assert [p["entry_nav"] for p in sn["picks"]] == [10, 10]
    assert [p["latest_nav"] for p in sn["picks"]] == [12, 11]
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT * FROM fund_forward_snapshots").fetchone() == original


@pytest.mark.parametrize(
    ("locked_at", "expected"),
    [
        ("2026-11-26T06:59:59+00:00", "2026-11-26"),
        ("2026-11-26T07:00:00+00:00", "2026-11-27"),
        ("2026-11-27T23:00:00+08:00", "2026-11-30"),
    ],
)
def test_local_cutoff_and_next_shared_valuation_day(
    sealed_ledger, monkeypatch, locked_at, expected
):
    db, cache, study, _ = sealed_ledger
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE fund_forward_snapshots SET created_at = ?", (locked_at,))
    _clock(monkeypatch, "2026-12-01T15:00:00+08:00")
    dates = ["2026-11-26", "2026-11-27", "2026-11-30"]
    _panel(study, dates, **{code: [1, 2, 3] for code in ("510300", "004881", "000311")})
    sn = ledger.evaluate_forward_ledger(db_file=db, cache=cache)["snapshots"][0]
    assert sn["entry_nav_date"] == expected
    assert sn["latest_nav_date"] == "2026-11-30"


def test_missing_member_and_single_common_day_show_no_return(sealed_ledger, monkeypatch):
    db, cache, study, _ = sealed_ledger
    dates = ["2026-11-26", "2026-11-27", "2026-11-30"]
    _clock(monkeypatch, "2026-11-30T14:59:59+08:00")
    _panel(study, dates, **{"510300": [1, 2, 3], "004881": [1, 2, 3], "000311": [1, 0, 3]})
    sn = ledger.evaluate_forward_ledger(db_file=db, cache=cache)["snapshots"][0]
    assert sn["entry_nav_date"] is None
    assert sn["latest_nav_date"] is None
    assert sn["portfolio_return_pct"] is None
    assert sn["benchmark_return_pct"] is None
    assert "000311" in sn["data_note_cn"]
    _clock(monkeypatch, "2026-11-30T21:00:00+08:00")
    sn = ledger.evaluate_forward_ledger(db_file=db, cache=cache)["snapshots"][0]
    assert sn["entry_nav_date"] == sn["latest_nav_date"] == "2026-11-30"
    assert sn["excess_return_pct"] is None
    assert all(p["return_pct"] is None for p in sn["picks"])


def test_default_read_updates_from_local_panel(sealed_ledger, monkeypatch):
    db, cache, study, _ = sealed_ledger
    _clock(monkeypatch, "2026-12-01T21:00:00+08:00")
    dates = ["2026-11-27"]
    codes = ("510300", "004881", "000311")
    _panel(study, dates, **{code: [1.0] for code in codes})
    first = ledger.evaluate_forward_ledger(db_file=db, cache=cache)["snapshots"][0]
    assert first["portfolio_return_pct"] is None
    _panel(study, [*dates, "2026-11-30"], **{code: [1.0, 1.25] for code in codes})
    second = ledger.evaluate_forward_ledger(db_file=db, cache=cache)["snapshots"][0]
    assert second["latest_nav_date"] == "2026-11-30"
    assert second["portfolio_return_pct"] == 25


def test_concurrent_freeze_and_overwrite_do_not_change_original(sealed_ledger):
    db, cache, _, cohort = sealed_ledger
    with sqlite3.connect(db) as conn:
        original = conn.execute("SELECT * FROM fund_forward_snapshots").fetchone()
    cohort["picks"] = list(reversed(cohort["picks"]))
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(ledger.freeze_verified_snapshots, db_file=db, cache=cache) for _ in range(8)
        ]
    assert all(job.result()["skipped_count"] == 1 for job in futures)
    with pytest.raises(HTTPException) as err:
        freeze_forward_ledger(overwrite=True)
    assert err.value.status_code == 409
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT * FROM fund_forward_snapshots").fetchall() == [original]

    unopened = db.with_name("unopened.db")
    with ThreadPoolExecutor(max_workers=4) as pool:
        first_attempts = list(
            pool.map(
                lambda _: ledger.freeze_verified_snapshots(db_file=unopened, cache=cache),
                range(8),
            )
        )
    assert sum(result["frozen_count"] for result in first_attempts) == 1
    assert sum(result["skipped_count"] for result in first_attempts) == 7


def test_manual_supplement_survives_default_read_and_failed_retry(sealed_ledger, monkeypatch):
    db, cache, study, _ = sealed_ledger
    _clock(monkeypatch, "2026-12-01T22:00:00+08:00")
    codes = ("510300", "004881", "000311")
    _panel(study, ["2026-11-27", "2026-11-30"], **{code: [100, 110] for code in codes})
    with sqlite3.connect(db) as conn:
        original = conn.execute("SELECT * FROM fund_forward_snapshots").fetchall()

    remote_dates = pd.to_datetime(["2026-11-27", "2026-11-30", "2026-12-01"])
    monkeypatch.setattr(
        ledger, "_fetch_latest_ac_series", lambda _: pd.Series([1, 1.1, 1.21], index=remote_dates)
    )
    result = ledger.evaluate_forward_ledger(db_file=db, cache=cache, refresh_nav=True)["snapshots"][
        0
    ]
    assert result["latest_nav_date"] == "2026-12-01"
    assert result["portfolio_return_pct"] == 21
    assert result["picks"][0]["entry_nav"] == 100
    assert result["picks"][0]["latest_nav"] == pytest.approx(121)

    monkeypatch.setattr(ledger, "_fetch_latest_ac_series", lambda _: pd.Series(dtype=float))
    assert (
        ledger.evaluate_forward_ledger(db_file=db, cache=cache, refresh_nav=True)["snapshots"][0]
        == result
    )
    assert ledger.evaluate_forward_ledger(db_file=db, cache=cache)["snapshots"][0] == result
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT * FROM fund_forward_snapshots").fetchall() == original
