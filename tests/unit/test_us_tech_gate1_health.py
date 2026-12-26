"""Black-box acceptance tests for Milestone 0 Gate 1 data health audit."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GATE1_SCRIPT = (
    REPO_ROOT
    / "docs"
    / "research"
    / "proposals"
    / "us-tech-semicap-tone-2026-12-25"
    / "gate1_data_health_check.py"
)

EXPECTED_CORE_TECH = ("AAPL", "MSFT", "AMZN", "GOOGL", "META", "ORCL")
EXPECTED_CORE_SEMICAP = (
    "NVDA",
    "AVGO",
    "TSM",
    "ASML",
    "AMD",
    "QCOM",
    "TXN",
    "INTC",
    "MU",
    "AMAT",
    "LRCX",
    "KLAC",
)
EXPECTED_HK_TICKERS = ("0700.HK", "9988.HK", "0981.HK")
FPI_TICKERS = {"TSM", "ASML"}
DEFAULT_HEALTH_JSON = (
    REPO_ROOT
    / "docs"
    / "experiments"
    / "raw"
    / "us-tech-semicap-tone-2026-12-25"
    / "gate1_health.json"
)

QUARTER_ENDS: list[tuple[str, date]] = [
    (f"{year}Q{q}", date(year, month, day))
    for year in range(2018, 2026)
    for q, (month, day) in enumerate([(3, 31), (6, 30), (9, 30), (12, 31)], start=1)
]

VALID_TEXT_TEMPLATE = (
    "Management commentary on quarterly revenue growth, cloud infrastructure demand, "
    "semiconductor wafer capacity utilization, gross margin discipline, inventory digestion, "
    "and multi-year capital expenditure planning across hyperscale data centers and AI compute "
    "clusters. "
) * 3


def _load_gate1_module():
    if not GATE1_SCRIPT.exists():
        pytest.fail(f"Target module missing: {GATE1_SCRIPT}")
    spec = importlib.util.spec_from_file_location("gate1_data_health_check", GATE1_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_cli(
    transcript_path: Path, sec_path: Path, out_path: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(GATE1_SCRIPT),
            "--transcript-path",
            str(transcript_path),
            "--sec-path",
            str(sec_path),
            "--out",
            str(out_path),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def _quarter_sec_form(ticker: str, quarter_label: str) -> str:
    is_q4 = quarter_label.endswith("Q4")
    if ticker in FPI_TICKERS:
        return "20-F" if is_q4 else "6-K"
    return "10-K" if is_q4 else "10-Q"


def _build_valid_records(
    *,
    corpus_kind: str,
    tickers: tuple[str, ...] = EXPECTED_CORE_TECH + EXPECTED_CORE_SEMICAP,
    quarters: list[tuple[str, date]] = QUARTER_ENDS,
    include_hk: bool = False,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for ticker in tickers:
        for q_label, period_end in quarters:
            release_dt = period_end + timedelta(days=30 if corpus_kind == "transcript" else 35)
            form_type = (
                "earnings_call" if corpus_kind == "transcript" else _quarter_sec_form(ticker, q_label)
            )
            records.append(
                {
                    "ticker": ticker,
                    "form_type": form_type,
                    "period_end_date": period_end.isoformat(),
                    "public_timestamp": f"{release_dt.isoformat()}T16:30:00-04:00",
                    "text": f"{ticker} {q_label} {corpus_kind}: {VALID_TEXT_TEMPLATE}",
                }
            )
    if include_hk and corpus_kind == "transcript":
        for hk_ticker in EXPECTED_HK_TICKERS:
            for q_label, period_end in quarters[:4]:
                release_dt = period_end + timedelta(days=40)
                records.append(
                    {
                        "ticker": hk_ticker,
                        "form_type": "earnings_call",
                        "period_end_date": period_end.isoformat(),
                        "public_timestamp": f"{release_dt.isoformat()}T08:00:00+08:00",
                        "text": f"{hk_ticker} {q_label} hk call: {VALID_TEXT_TEMPLATE}",
                    }
                )
    return records


def _write_corpus_pair(
    base_dir: Path,
    transcript_records: list[dict[str, Any]],
    sec_records: list[dict[str, Any]],
) -> tuple[Path, Path]:
    columns = ["ticker", "form_type", "period_end_date", "public_timestamp", "text"]
    t_path = base_dir / "transcripts.parquet"
    s_path = base_dir / "sec_filings.parquet"
    pd.DataFrame(transcript_records, columns=columns).to_parquet(t_path, index=False)
    pd.DataFrame(sec_records, columns=columns).to_parquet(s_path, index=False)
    return t_path, s_path


def _extract_check_entry(result: dict[str, Any], check_number: int) -> dict[str, Any]:
    checks = result["checks"]
    if isinstance(checks, dict):
        for key, entry in checks.items():
            key_str = str(key).lower()
            if (
                key_str == str(check_number)
                or key_str.startswith(f"check_{check_number}")
                or key_str.startswith(f"check{check_number}")
            ):
                assert isinstance(entry, dict)
                return entry
    elif isinstance(checks, list):
        for entry in checks:
            if isinstance(entry, dict) and entry.get("check_id") in {
                check_number,
                str(check_number),
                f"check_{check_number}",
            }:
                return entry
    raise AssertionError(f"Could not locate Check {check_number} in result['checks']: {checks}")


def _is_check_passed(entry: dict[str, Any]) -> bool:
    if "passed" in entry:
        return bool(entry["passed"])
    if "status" in entry:
        return str(entry["status"]).upper() == "PASS"
    raise AssertionError(f"Check entry missing 'passed'/'status': {entry}")


def _collect_numeric_fields(obj: Any, prefix: str = "") -> dict[str, float]:
    found: dict[str, float] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            full_key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                found[full_key] = float(v)
            else:
                found.update(_collect_numeric_fields(v, full_key))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            found.update(_collect_numeric_fields(item, f"{prefix}[{idx}]"))
    return found


def test_module_ticker_universe_contracts() -> None:
    mod = _load_gate1_module()
    assert tuple(mod.CORE_TECH_TICKERS) == EXPECTED_CORE_TECH
    assert tuple(mod.CORE_SEMICAP_TICKERS) == EXPECTED_CORE_SEMICAP
    assert len(mod.CORE_US_TICKERS) == 18
    assert set(mod.CORE_US_TICKERS) == set(EXPECTED_CORE_TECH) | set(EXPECTED_CORE_SEMICAP)
    assert tuple(mod.HK_INVENTORY_TICKERS) == EXPECTED_HK_TICKERS


def test_missing_or_empty_corpora_fail_check1_and_cli_exits_2(tmp_path: Path) -> None:
    mod = _load_gate1_module()

    missing_t = tmp_path / "does_not_exist_transcripts.parquet"
    missing_s = tmp_path / "does_not_exist_sec.parquet"
    missing_res = mod.run_gate1_audit(transcript_path=missing_t, sec_path=missing_s)
    assert missing_res["gate1_status"] == "FAIL"
    assert not _is_check_passed(_extract_check_entry(missing_res, 1))

    before_default = DEFAULT_HEALTH_JSON.read_bytes() if DEFAULT_HEALTH_JSON.exists() else None
    cli_out = tmp_path / "cli_missing_gate1.json"
    proc = _run_cli(missing_t, missing_s, cli_out)
    assert proc.returncode == 2
    assert cli_out.exists()
    assert json.loads(cli_out.read_text(encoding="utf-8"))["gate1_status"] == "FAIL"
    after_default = DEFAULT_HEALTH_JSON.read_bytes() if DEFAULT_HEALTH_JSON.exists() else None
    assert after_default == before_default

    empty_t, empty_s = _write_corpus_pair(tmp_path, [], [])
    empty_res = mod.run_gate1_audit(transcript_path=empty_t, sec_path=empty_s)
    assert empty_res["gate1_status"] == "FAIL"
    assert not _is_check_passed(_extract_check_entry(empty_res, 1))


def test_valid_18_ticker_corpus_with_fpi_and_hk_inventory_passes(tmp_path: Path) -> None:
    mod = _load_gate1_module()
    t_records = _build_valid_records(corpus_kind="transcript", include_hk=True)
    s_records = _build_valid_records(corpus_kind="sec")
    t_path, s_path = _write_corpus_pair(tmp_path, t_records, s_records)

    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    assert res["gate1_status"] == "PASS"
    for check_num in range(1, 7):
        assert _is_check_passed(_extract_check_entry(res, check_num)), f"Check {check_num} failed"

    hk_audit = res.get("hk_inventory_audit")
    assert isinstance(hk_audit, dict)
    hk_serialized = json.dumps(hk_audit, ensure_ascii=False)
    for hk_ticker in EXPECTED_HK_TICKERS:
        assert hk_ticker in hk_serialized

    before_default = DEFAULT_HEALTH_JSON.read_bytes() if DEFAULT_HEALTH_JSON.exists() else None
    cli_out = tmp_path / "cli_valid_gate1.json"
    proc = _run_cli(t_path, s_path, cli_out)
    assert proc.returncode == 0
    assert cli_out.exists()
    assert json.loads(cli_out.read_text(encoding="utf-8"))["gate1_status"] == "PASS"
    after_default = DEFAULT_HEALTH_JSON.read_bytes() if DEFAULT_HEALTH_JSON.exists() else None
    assert after_default == before_default


def test_missing_march_2020_shock_window_fails_check3(tmp_path: Path) -> None:
    mod = _load_gate1_module()
    t_records = [
        r
        for r in _build_valid_records(corpus_kind="transcript")
        if not (r["ticker"] == "NVDA" and r["period_end_date"] == "2020-03-31")
    ]
    s_records = _build_valid_records(corpus_kind="sec")
    t_path, s_path = _write_corpus_pair(tmp_path, t_records, s_records)

    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    assert res["gate1_status"] == "FAIL"
    assert not _is_check_passed(_extract_check_entry(res, 3))


def test_consecutive_continuity_gap_fails_check2(tmp_path: Path) -> None:
    mod = _load_gate1_module()
    dropped = {"2022-06-30", "2022-09-30"}
    t_records = [
        r
        for r in _build_valid_records(corpus_kind="transcript")
        if not (r["ticker"] == "AMD" and r["period_end_date"] in dropped)
    ]
    s_records = _build_valid_records(corpus_kind="sec")
    t_path, s_path = _write_corpus_pair(tmp_path, t_records, s_records)

    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    assert res["gate1_status"] == "FAIL"
    assert not _is_check_passed(_extract_check_entry(res, 2))


@pytest.mark.parametrize(
    "case_name",
    ["missing_timestamp_over_5pct", "lookahead_before_period_end", "stale_over_180_days"],
)
def test_timestamp_lookahead_and_zero_imputation_fail_check5(
    tmp_path: Path, case_name: str
) -> None:
    mod = _load_gate1_module()
    t_records = _build_valid_records(corpus_kind="transcript")
    s_records = _build_valid_records(corpus_kind="sec")

    if case_name == "missing_timestamp_over_5pct":
        cutoff = len(t_records) // 10 + 1
        for rec in t_records[:cutoff]:
            rec["public_timestamp"] = None
    elif case_name == "lookahead_before_period_end":
        bad_end = date.fromisoformat(s_records[0]["period_end_date"])
        s_records[0]["public_timestamp"] = f"{(bad_end - timedelta(days=5)).isoformat()}T16:00:00-04:00"
    elif case_name == "stale_over_180_days":
        bad_end = date.fromisoformat(s_records[0]["period_end_date"])
        s_records[0]["public_timestamp"] = f"{(bad_end + timedelta(days=200)).isoformat()}T16:00:00-04:00"

    t_path, s_path = _write_corpus_pair(tmp_path, t_records, s_records)
    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    assert res["gate1_status"] == "FAIL"
    assert not _is_check_passed(_extract_check_entry(res, 5))


def test_subday_tz_aware_vs_date_only_percentages_audited_accurately(tmp_path: Path) -> None:
    mod = _load_gate1_module()
    t_records = _build_valid_records(corpus_kind="transcript")
    s_records = _build_valid_records(corpus_kind="sec")

    date_only_count = 18
    for rec in t_records[:date_only_count]:
        rec["public_timestamp"] = str(rec["public_timestamp"]).split("T")[0]

    expected_date_only_pct = round(100.0 * date_only_count / len(t_records), 4)
    expected_tz_aware_pct = round(100.0 * (len(t_records) - date_only_count) / len(t_records), 4)

    t_path, s_path = _write_corpus_pair(tmp_path, t_records, s_records)
    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    assert res["gate1_status"] == "PASS"

    check5 = _extract_check_entry(res, 5)
    numeric = _collect_numeric_fields(check5)
    values = list(numeric.values())
    assert any(abs(v - expected_date_only_pct) < 0.2 or abs(v - (date_only_count / len(t_records))) < 0.002 for v in values)
    assert any(abs(v - expected_tz_aware_pct) < 0.2 or abs(v - (1.0 - date_only_count / len(t_records))) < 0.002 for v in values)


def test_boilerplate_short_text_over_5pct_fails_check6(tmp_path: Path) -> None:
    mod = _load_gate1_module()
    t_records = _build_valid_records(corpus_kind="transcript")
    s_records = _build_valid_records(corpus_kind="sec")

    cutoff = len(s_records) // 10 + 1
    for rec in s_records[:cutoff]:
        rec["text"] = "Short boilerplate notice."

    t_path, s_path = _write_corpus_pair(tmp_path, t_records, s_records)
    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    assert res["gate1_status"] == "FAIL"
    assert not _is_check_passed(_extract_check_entry(res, 6))


def test_real_machine_default_discovery_reports_fail_cleanly() -> None:
    mod = _load_gate1_module()
    res = mod.run_gate1_audit()
    assert isinstance(res, dict)
    assert res["gate1_status"] == "FAIL"


def test_corrupted_short_text_in_2020q1_fails_check3_despite_overall_rate_ok(
    tmp_path: Path,
) -> None:
    mod = _load_gate1_module()
    t_records = _build_valid_records(corpus_kind="transcript")
    s_records = _build_valid_records(corpus_kind="sec")

    for rec in t_records:
        if rec["ticker"] == "NVDA" and rec["period_end_date"] == "2020-03-31":
            rec["text"] = "Short corrupted 2020Q1 text."

    t_path, s_path = _write_corpus_pair(tmp_path, t_records, s_records)
    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    assert res["gate1_status"] == "FAIL"
    assert _is_check_passed(_extract_check_entry(res, 6))
    assert not _is_check_passed(_extract_check_entry(res, 3))


def test_fpi_dropping_q1_and_q3_fails_gate1_not_masked_by_semiannual(tmp_path: Path) -> None:
    mod = _load_gate1_module()
    t_records = _build_valid_records(corpus_kind="transcript")
    s_records = [
        r
        for r in _build_valid_records(corpus_kind="sec")
        if not (
            r["ticker"] == "TSM"
            and r["period_end_date"].endswith(("-03-31", "-09-30"))
        )
    ]

    t_path, s_path = _write_corpus_pair(tmp_path, t_records, s_records)
    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    assert res["gate1_status"] == "FAIL"
    assert not _is_check_passed(_extract_check_entry(res, 2))
    assert not _is_check_passed(_extract_check_entry(res, 3))
    assert not _is_check_passed(_extract_check_entry(res, 4))


@pytest.mark.parametrize(
    ("corruption", "expected_failing_check"),
    [
        ("missing_timestamp", 5),
        ("short_text", 6),
    ],
)
def test_duplicate_goog_and_googl_rows_do_not_dilute_check5_or_check6(
    tmp_path: Path, corruption: str, expected_failing_check: int
) -> None:
    mod = _load_gate1_module()
    t_records = _build_valid_records(corpus_kind="transcript")
    s_records = _build_valid_records(corpus_kind="sec")

    corrupted = 0
    for rec in t_records:
        if rec["ticker"] in {"AAPL", "MSFT"} and corrupted < 35:
            if corruption == "missing_timestamp":
                rec["public_timestamp"] = None
            else:
                rec["text"] = "Short boilerplate notice."
            corrupted += 1
    assert corrupted == 35

    for idx in range(250):
        alias = "GOOG" if idx % 2 == 0 else "GOOGL"
        t_records.append(
            {
                "ticker": alias,
                "form_type": "earnings_call",
                "period_end_date": "2024-03-31",
                "public_timestamp": "2024-04-30T16:30:00-04:00",
                "text": f"{alias} 2024Q1 duplicate {idx}: {VALID_TEXT_TEMPLATE}",
            }
        )

    t_path, s_path = _write_corpus_pair(tmp_path, t_records, s_records)
    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    assert res["gate1_status"] == "FAIL"
    assert not _is_check_passed(_extract_check_entry(res, expected_failing_check))


def test_parquet_naive_midnight_datetime64_classifies_as_date_only(tmp_path: Path) -> None:
    mod = _load_gate1_module()
    t_records = _build_valid_records(corpus_kind="transcript")
    s_records = _build_valid_records(corpus_kind="sec")

    columns = ["ticker", "form_type", "period_end_date", "public_timestamp", "text"]
    t_df = pd.DataFrame(t_records, columns=columns)
    t_df["public_timestamp"] = pd.to_datetime(
        t_df["public_timestamp"].astype(str).str.split("T").str[0]
    ).astype("datetime64[ns]")
    assert pd.api.types.is_datetime64_ns_dtype(t_df["public_timestamp"])

    t_path = tmp_path / "transcripts_naive_midnight.parquet"
    s_path = tmp_path / "sec_filings.parquet"
    t_df.to_parquet(t_path, index=False)
    pd.DataFrame(s_records, columns=columns).to_parquet(s_path, index=False)

    res = mod.run_gate1_audit(transcript_path=t_path, sec_path=s_path)
    ts_summary = _extract_check_entry(res, 5)["transcript"]
    assert ts_summary["date_only_count"] == len(t_records)
    assert ts_summary["naive_subday_count"] == 0
    assert ts_summary["date_only_pct"] == pytest.approx(1.0)
    assert ts_summary["naive_subday_pct"] == pytest.approx(0.0)


def _write_sqlite_corpus(
    db_path: Path,
    transcript_records: list[dict[str, Any]],
    sec_records: list[dict[str, Any]],
) -> None:
    columns = ["ticker", "form_type", "period_end_date", "public_timestamp", "text"]
    conn = sqlite3.connect(db_path)
    try:
        pd.DataFrame(transcript_records, columns=columns).to_sql(
            "transcripts", conn, index=False, if_exists="replace"
        )
        pd.DataFrame(sec_records, columns=columns).to_sql(
            "sec_filings", conn, index=False, if_exists="replace"
        )
    finally:
        conn.close()


def test_multi_table_sqlite_keeps_transcripts_and_sec_filings_separated(
    tmp_path: Path,
) -> None:
    mod = _load_gate1_module()
    t_records = _build_valid_records(corpus_kind="transcript")
    s_records = _build_valid_records(corpus_kind="sec")

    clean_db = tmp_path / "shared_clean.sqlite"
    _write_sqlite_corpus(clean_db, t_records, s_records)

    clean_res = mod.run_gate1_audit(transcript_path=clean_db, sec_path=clean_db)
    assert clean_res["gate1_status"] == "PASS"
    check1 = _extract_check_entry(clean_res, 1)
    assert check1["sec_invalid_form_count"] == 0
    check5 = _extract_check_entry(clean_res, 5)
    assert check5["transcript"]["total_records"] == 576
    assert check5["sec"]["total_records"] == 576

    broken_t_records = [
        r
        for r in t_records
        if not (r["ticker"] == "NVDA" and r["period_end_date"] == "2020-03-31")
    ]
    broken_db = tmp_path / "shared_broken_transcript.sqlite"
    _write_sqlite_corpus(broken_db, broken_t_records, s_records)

    broken_res = mod.run_gate1_audit(transcript_path=broken_db, sec_path=broken_db)
    assert broken_res["gate1_status"] == "FAIL"
    check3 = _extract_check_entry(broken_res, 3)
    assert not _is_check_passed(check3)
    assert check3["transcript"]["tickers_passing"] == 17
    assert check3["sec"]["tickers_passing"] == 18
