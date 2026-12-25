import hashlib
import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from lei_signal.copilot import manager_sector_history as history
from lei_signal.copilot.manager_sector_import import build_quarter

_END = date(2026, 12, 31)
_AVAILABLE = date(2027, 2, 17)
_PUBLISHED = pd.Timestamp("2027-02-15T20:00:00Z")
_MANAGERS = (
    1009207,
    1029160,
    1037389,
    1040273,
    1061165,
    1061768,
    1067983,
    1103804,
    1135730,
    1167483,
    1179392,
    1273087,
    1345471,
    1350694,
    1418814,
    1423053,
    1489933,
    1536411,
    1541617,
    1603466,
    1647251,
    1656456,
    1697748,
    1709323,
    1791786,
    2026053,
)


def _row(cik, cusip, **updates):
    return {
        "period_of_report": _END,
        "knowledge_date": _PUBLISHED,
        "manager": f"manager-{cik}",
        "manager_cik": f"{cik:010d}",
        "cusip": f"{cusip:09d}",
        "ticker": "TECH",
        "ticker_at_filing": "TECH",
        "value_usd": 100.0,
        "weight": 1.0,
        "is_etf": False,
        "value_flagged": False,
        "status": "NEW",
        "n_positions": 1,
        **updates,
    }


@pytest.fixture
def inputs(tmp_path):
    cache = tmp_path / "cache"
    positions = cache / "13f_managers" / "2027.parquet"
    positions.parent.mkdir(parents=True)
    rows = [_row(cik, number) for number, cik in enumerate(_MANAGERS, 1)]
    rows[0].update(ticker="NO_SECTOR", ticker_at_filing="UTILITY", n_positions=3)
    rows[1].update(ticker="NO_SECTOR", ticker_at_filing=None, n_positions=2)
    rows.extend(
        [
            {**rows[0], "cusip": "000000027", "ticker_at_filing": None},
            {**rows[0], "cusip": "000000028", "ticker": "FUND"},
            {**rows[2], "ticker": "TECH.A", "value_usd": 9_900.0},
            {**rows[2], "knowledge_date": _PUBLISHED - timedelta(days=1), "value_usd": 9_900.0},
            {**rows[3], "knowledge_date": _PUBLISHED + timedelta(days=3), "value_usd": 9_900.0},
        ]
    )
    pd.DataFrame(rows).to_parquet(positions, index=False)
    pd.DataFrame(
        {
            "cik": ["0003000001"],
            "sector": ["Industrials"],
            "inserted_at": [_PUBLISHED],
            "first_seen": [_END],
            "stated_on": [_END],
        }
    ).to_parquet(cache / "ind_classification.parquet", index=False)
    pd.DataFrame(
        {
            "ticker": ["TECH", "UTILITY", "FIN", "FUND"],
            "sector": ["Technology", "Utilities", "Financials", "Funds & Trusts"],
            "inserted_at": [_PUBLISHED] * 4,
            "valid_from": [_END] * 4,
            "valid_to": [_END] * 4,
        }
    ).to_parquet(cache / "ind_by_ticker.parquet", index=False)
    pd.DataFrame(
        {
            "cusip": ["000000002", "000000007"],
            "cik": [None, "0003000001"],
            "ticker": ["FIN", "TECH"],
            "inserted_at": [_PUBLISHED] * 2,
            "first_seen": [_END] * 2,
            "last_seen": [_END] * 2,
        }
    ).to_parquet(cache / "cusip_map.parquet", index=False)
    return cache, positions, rows


def test_rebuilds_the_two_archived_baseline_quarters():
    baseline = json.loads(history._BASELINE.read_bytes())
    cache = (Path.home() / baseline["source"]["artifact"]).parent / "_cache"
    if not (cache / "13f_managers" / "2026.parquet").exists():
        pytest.skip("The untracked original ZipLime cache is unavailable")
    for expected, incomplete in zip(baseline["quarters"], (8, 9), strict=True):
        result = build_quarter(
            cache, date.fromisoformat(expected["period_end"]), date(2026, 12, 15)
        )
        assert result["method"] == baseline["method"]
        assert result["sample"] == baseline["sample"]
        assert result["quarters"] == [{**expected, "incomplete_manager_count": incomplete}]


def test_cross_year_import_matches_the_reader_and_keeps_the_source_manifest(inputs, tmp_path):
    cache, positions, _ = inputs
    result = build_quarter(cache, _END, _AVAILABLE)
    (row,) = result["quarters"]
    assert result["sample"] == history._SAMPLE
    assert row["coverage_pct"] == 96.30
    assert row["weights"] == {
        "Technology": 88.46,
        "Industrials": 3.85,
        "Financials": 3.85,
        "Other": 3.85,
        "Health Care": 0,
        "Consumer Cyclical": 0,
        "Consumer Defensive": 0,
        "Energy": 0,
        "Telecom & Media": 0,
    }
    assert row["weights_without_berkshire"] == {
        **row["weights"],
        "Technology": 92,
        "Industrials": 0,
        "Financials": 4,
        "Other": 4,
    }
    assert row["incomplete_manager_count"] == 1
    files = sorted([positions, *cache.glob("*.parquet")])
    manifest = "".join(
        f"{path.relative_to(cache)}\t{hashlib.sha256(path.read_bytes()).hexdigest()}\n"
        for path in files
    )
    assert result["source"]["sha256"] == hashlib.sha256(manifest.encode()).hexdigest()
    same_quarter = tmp_path / "quarter.json"
    same_quarter.write_text(json.dumps(result), encoding="utf-8")
    assert history._read(same_quarter, (_END,), today=_AVAILABLE) == result


@pytest.mark.parametrize("defect", ["missing", "replacement", "future", "fund_only", "ambiguous"])
def test_refuses_incomplete_or_ambiguous_rosters(inputs, defect):
    cache, positions, rows = inputs
    if defect == "missing":
        del rows[25]
    elif defect == "replacement":
        rows[25]["manager_cik"] = "0003000001"
    elif defect == "future":
        rows[25]["knowledge_date"] = _PUBLISHED + timedelta(days=10)
    elif defect == "fund_only":
        rows[25]["is_etf"] = True
    else:
        rows.append({**rows[25], "value_usd": 500.0})
    pd.DataFrame(rows).to_parquet(positions, index=False)
    with pytest.raises(ValueError):
        build_quarter(cache, _END, _AVAILABLE)


def test_refuses_unavailable_sources_and_invalid_dates(inputs):
    cache, _, _ = inputs
    with pytest.raises(ValueError, match="季度最后一天"):
        build_quarter(cache, date(2026, 12, 30), _AVAILABLE)
    with pytest.raises(ValueError, match="晚于报告季度末"):
        build_quarter(cache, _END, _END)
    with pytest.raises(ValueError, match="缺少该季度"):
        build_quarter(cache, _END, date(2027, 2, 13))
    lookup = cache / "ind_by_ticker.parquet"
    table = pd.read_parquet(lookup)
    table["inserted_at"] = _PUBLISHED + timedelta(days=3)
    table.to_parquet(lookup, index=False)
    with pytest.raises(ValueError, match="晚于资料日期"):
        build_quarter(cache, _END, _AVAILABLE)
    lookup.unlink()
    with pytest.raises(ValueError, match="无法读取原资料"):
        build_quarter(cache, _END, _AVAILABLE)


def test_missing_position_counts_are_unknown(inputs):
    cache, positions, rows = inputs
    pd.DataFrame(rows).drop(columns="n_positions").to_parquet(positions, index=False)
    assert build_quarter(cache, _END, _AVAILABLE)["quarters"][0]["incomplete_manager_count"] is None


def test_cli_writes_only_the_quarter_as_json(inputs):
    cache, _, _ = inputs
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "lei_signal.copilot.manager_sector_import",
            "--cache-dir",
            str(cache),
            "--period-end",
            _END.isoformat(),
            "--as-of",
            _AVAILABLE.isoformat(),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert not process.stderr
    assert json.loads(process.stdout) == build_quarter(cache, _END, _AVAILABLE)


def test_unaudited_inputs_do_not_replace_the_baseline(inputs, tmp_path, monkeypatch):
    cache, positions, _ = inputs
    baseline = tmp_path / history._BASELINE.name
    old = history._BASELINE.read_bytes()
    baseline.write_bytes(old)
    monkeypatch.setattr(history, "_BASELINE", baseline)
    early = history.manager_sector_context(today=_AVAILABLE - timedelta(days=1), cache_dir=cache)
    assert early["quarter"] == "2026Q3"
    assert early["incomplete_manager_count"] == 9
    assert "9家" in early["summary_cn"]
    # Unreceipted raw files cannot advance the daily review.
    pending = history.manager_sector_context(today=_AVAILABLE, cache_dir=cache)
    assert pending["quarter"] == "2026Q3" and pending["status"] == "pending"
    row = json.loads(old)["quarters"][-1]
    assert not history._comparable_sample(dict(row, incomplete_manager_count=26), json.loads(old))
    assert not history._comparable_sample(dict(row, minimum_recorded_pct=15), json.loads(old))
    assert baseline.read_bytes() == old


def test_scheduled_checked_download_and_corrupt_or_partial_input(inputs, tmp_path, monkeypatch):
    import shutil

    from lei_signal.copilot import manager_sector_refresh as scheduled

    example, positions, rows = inputs
    cache = tmp_path / "market"
    ref = cache / "reference"
    shutil.copytree(example, ref)
    for field in scheduled._MAPS:
        f = ref / field
        data = pd.read_parquet(f)
        for name in ("stated_on", "valid_from", "valid_to", "first_seen", "last_seen"):
            if name in data:
                data[name] = date(2026, 9, 30)
        data["inserted_at"] = pd.Timestamp("2026-12-10T00:00:00Z")
        data.to_parquet(f, index=False)
    base_rows = [_row(cik, number) for number, cik in enumerate(_MANAGERS, 1)]
    day = date(2026, 9, 30)
    original = pd.DataFrame(base_rows)
    original["period_of_report"] = day
    original["knowledge_date"] = pd.Timestamp("2026-11-15T14:00:00Z")
    original.to_parquet(ref / "13f_managers/2026.parquet", index=False)
    baseline = json.loads(history._BASELINE.read_bytes())
    baseline["position_count_source"]["manifest_sha256"] = build_quarter(
        ref, day, date(2026, 12, 15)
    )["source"]["sha256"]
    local = tmp_path / "baseline.json"
    local.write_text(json.dumps(baseline))
    monkeypatch.setattr(history, "_BASELINE", local)
    monkeypatch.setattr(scheduled, "_BASELINE", local)
    requests = []

    def fake(year):
        requests.append(year)
        return positions.read_bytes()

    monkeypatch.setattr(scheduled, "_download", fake)
    check = scheduled.refresh_manager_sector
    assert check(today=_AVAILABLE - timedelta(days=1), cache_dir=cache) == "ok"
    assert not requests
    assert check(today=_AVAILABLE, cache_dir=cache) == "pending"
    assert check(today=_AVAILABLE, cache_dir=cache) == "pending"
    assert requests == [2027]
    assert not (cache / "2026Q4").exists()
    pd.DataFrame(base_rows).to_parquet(positions, index=False)
    later = _AVAILABLE + timedelta(days=1)
    assert check(today=later, cache_dir=cache) == "updated"
    assert check(today=later, cache_dir=cache) == "ok"
    assert requests == [2027, 2027]
    assert history.manager_sector_context(today=later, cache_dir=cache)["quarter"] == "2026Q4"
    snapshot = cache / "2026Q4"
    assert (snapshot / "receipt.json").is_file()
    (snapshot / "13f_managers/2027.parquet").write_bytes(b"bad")
    assert check(today=later, cache_dir=cache) == "pending"
    assert history.manager_sector_context(today=later, cache_dir=cache)["quarter"] == "2026Q3"
    assert requests == [2027, 2027]
