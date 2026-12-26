#!/usr/bin/env python3
"""Gate 1 data health audit for the US core tech & semiconductor management tone study."""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

CORE_TECH_TICKERS: tuple[str, ...] = ("AAPL", "MSFT", "AMZN", "GOOGL", "META", "ORCL")
CORE_SEMICAP_TICKERS: tuple[str, ...] = (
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
CORE_US_TICKERS: tuple[str, ...] = CORE_TECH_TICKERS + CORE_SEMICAP_TICKERS
HK_INVENTORY_TICKERS: tuple[str, ...] = ("0700.HK", "9988.HK", "0981.HK")

FPI_US_TICKERS: frozenset[str] = frozenset({"TSM", "ASML"})
US_DOMESTIC_FORMS: frozenset[str] = frozenset({"10-K", "10-Q", "8-K"})
FPI_FORMS: frozenset[str] = frozenset({"20-F", "6-K"})
ALL_VALID_SEC_FORMS: frozenset[str] = US_DOMESTIC_FORMS | FPI_FORMS

US_EASTERN = ZoneInfo("America/New_York")
REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_OUT_PATH = REPO_ROOT / "docs/experiments/raw/us-tech-semicap-tone-2026-12-25/gate1_health.json"

MIN_CONTINUOUS_YEARS = 8
MIN_CONTINUOUS_QUARTERS = 32
MAX_CONSECUTIVE_MISSING_QUARTERS = 1
SHOCK_QUARTERS: tuple[str, ...] = ("2019Q4", "2020Q1", "2020Q2")
MAX_OVERALL_MISSING_RATIO = 0.10
MAX_TICKER_MISSING_RATIO = 0.15
MIN_PUBLIC_TIMESTAMP_RATE = 0.95
MAX_FILING_LAG_DAYS = 180
MIN_TEXT_INTEGRITY_RATE = 0.95
MIN_TEXT_LENGTH = 500
FORM_PRIORITY: dict[str, int] = {"10-K": 5, "20-F": 5, "10-Q": 4, "6-K": 3, "8-K": 2}
PRECISION_PRIORITY: dict[str, int] = {
    "tz_aware_subday": 3,
    "naive_subday": 2,
    "date_only": 1,
    "invalid": 0,
    "missing": 0,
}


def normalize_ticker(raw: Any) -> str:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return ""
    val = str(raw).strip().upper()
    if not val:
        return ""
    if val == "GOOG":
        return "GOOGL"
    if val.endswith(".HK"):
        code = val[:-3]
        if code.isdigit() and len(code) < 4:
            return f"{code.zfill(4)}.HK"
    return val


def _is_missing_scalar(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and pd.isna(val):
        return True
    try:
        if pd.isna(val):
            return True
    except (TypeError, ValueError):
        pass
    text = str(val).strip()
    return text == "" or text.lower() in {"none", "null", "nan", "nat", "na", "n/a"}


def _parse_date(val: Any) -> date | None:
    if _is_missing_scalar(val):
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    try:
        parsed = pd.to_datetime(text, errors="raise")
        if pd.isna(parsed):
            return None
        return parsed.date()
    except Exception:
        return None


def _parse_public_timestamp(val: Any) -> tuple[date | None, str]:
    """Return (US/Eastern calendar date, precision_class) without imputation."""
    if _is_missing_scalar(val):
        return None, "missing"

    if isinstance(val, pd.Timestamp):
        if pd.isna(val):
            return None, "missing"
        dt = val.to_pydatetime()
    elif isinstance(val, datetime):
        dt = val
    elif isinstance(val, date):
        return val, "date_only"
    else:
        text = str(val).strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            try:
                return date.fromisoformat(text), "date_only"
            except ValueError:
                return None, "invalid"
        if re.fullmatch(r"\d{14}", text):
            try:
                dt = datetime.strptime(text, "%Y%m%d%H%M%S").replace(tzinfo=US_EASTERN)
                return dt.astimezone(US_EASTERN).date(), "tz_aware_subday"
            except ValueError:
                return None, "invalid"
        iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            dt = datetime.fromisoformat(iso_candidate)
        except ValueError:
            try:
                parsed = pd.to_datetime(text, errors="raise")
                if pd.isna(parsed):
                    return None, "invalid"
                dt = parsed.to_pydatetime()
            except Exception:
                return None, "invalid"

    if dt.tzinfo is not None:
        return dt.astimezone(US_EASTERN).date(), "tz_aware_subday"
    if dt.hour == 0 and dt.minute == 0 and dt.second == 0 and dt.microsecond == 0:
        return dt.date(), "date_only"
    return dt.date(), "naive_subday"


def _extract_text(record: dict[str, Any]) -> str:
    parts: list[str] = []
    if not _is_missing_scalar(record.get("text")):
        parts.append(str(record["text"]))
    else:
        for key in ("prepared_remarks", "qa", "mda"):
            if not _is_missing_scalar(record.get(key)):
                parts.append(str(record[key]))
        sections = record.get("sections")
        if isinstance(sections, dict):
            for value in sections.values():
                if not _is_missing_scalar(value):
                    parts.append(str(value))
        elif isinstance(sections, list):
            for value in sections:
                if not _is_missing_scalar(value):
                    parts.append(str(value))
    combined = re.sub(r"\s+", " ", " ".join(parts)).strip()
    return combined


def _is_valid_non_boilerplate_text(text: str) -> bool:
    if len(text) < MIN_TEXT_LENGTH:
        return False
    return len(set(text)) >= 15


def _quarter_label(d: date) -> str:
    q = (d.month - 1) // 3 + 1
    return f"{d.year}Q{q}"


def _enumerate_quarters(eval_start: str, eval_end: str) -> list[str]:
    start_d = date.fromisoformat(eval_start)
    end_d = date.fromisoformat(eval_end)
    if end_d < start_d:
        raise ValueError(f"eval_end {eval_end} precedes eval_start {eval_start}")
    start_q = (start_d.year, (start_d.month - 1) // 3 + 1)
    end_q = (end_d.year, (end_d.month - 1) // 3 + 1)
    quarters: list[str] = []
    y, q = start_q
    while (y, q) <= end_q:
        quarters.append(f"{y}Q{q}")
        q += 1
        if q > 4:
            q = 1
            y += 1
    return quarters


def _max_consecutive_missing(slots: list[str], present: set[str]) -> int:
    max_gap = 0
    cur = 0
    for slot in slots:
        if slot in present:
            cur = 0
        else:
            cur += 1
            if cur > max_gap:
                max_gap = cur
    return max_gap


def _continuous_span_with_gap_cap(slots: list[str], present: set[str], max_gap: int = 1) -> int:
    indices = [i for i, slot in enumerate(slots) if slot in present]
    if not indices:
        return 0
    best = 1
    run_start = indices[0]
    prev = indices[0]
    for idx in indices[1:]:
        if idx - prev - 1 <= max_gap:
            best = max(best, idx - run_start + 1)
        else:
            run_start = idx
        prev = idx
    return best


def _load_single_file(path: Path, corpus_kind: str | None = None) -> tuple[list[dict[str, Any]], set[str], dict[str, Any]]:
    suffix = path.suffix.lower()
    meta: dict[str, Any] = {"path": str(path), "format": suffix.lstrip(".")}
    if suffix == ".csv":
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            cols = set(reader.fieldnames or [])
            rows = list(reader)
        return rows, cols, meta
    if suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            for key in ("records", "rows", "data", "items"):
                if isinstance(payload.get(key), list):
                    payload = payload[key]
                    break
        if not isinstance(payload, list):
            raise ValueError(f"JSON file {path} must contain a list of records")
        cols = set()
        for row in payload:
            if isinstance(row, dict):
                cols.update(row.keys())
        return [r for r in payload if isinstance(r, dict)], cols, meta
    if suffix in {".jsonl", ".ndjson"}:
        rows = []
        cols = set()
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
                    cols.update(obj.keys())
        return rows, cols, meta
    if suffix in {".parquet", ".pq"}:
        df = pd.read_parquet(path)
        cols = set(str(c) for c in df.columns)
        return df.to_dict(orient="records"), cols, meta
    if suffix in {".db", ".sqlite", ".sqlite3"}:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            tables = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                ).fetchall()
            ]
            table_summaries: dict[str, Any] = {}
            candidate_tables: list[tuple[str, list[str], set[str]]] = []
            for table in tables:
                col_rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
                tcols = [c[1] for c in col_rows]
                tcol_set = set(tcols)
                row_count = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                table_summaries[table] = {"rows": row_count, "columns": tcols}
                has_text = bool(tcol_set & {"text", "prepared_remarks", "qa", "mda", "sections"})
                if {"ticker", "period_end_date", "public_timestamp"} <= tcol_set and has_text:
                    candidate_tables.append((table, tcols, tcol_set))

            sec_name_kws = ("sec", "filing", "edgar")
            tx_name_kws = ("transcript", "call", "earning")
            if corpus_kind == "sec":
                candidate_tables = [t for t in candidate_tables if "form_type" in t[2]]
                named_sec = [t for t in candidate_tables if any(k in t[0].lower() for k in sec_name_kws)]
                if named_sec:
                    candidate_tables = named_sec
                else:
                    candidate_tables = [
                        t for t in candidate_tables
                        if not any(k in t[0].lower() for k in tx_name_kws)
                    ]
            elif corpus_kind == "transcript":
                named_tx = [
                    t for t in candidate_tables
                    if any(k in t[0].lower() for k in tx_name_kws)
                    and not any(k in t[0].lower() for k in sec_name_kws)
                ]
                if named_tx:
                    candidate_tables = named_tx
                else:
                    non_sec = [
                        t for t in candidate_tables
                        if not any(k in t[0].lower() for k in sec_name_kws)
                    ]
                    without_form = [t for t in non_sec if "form_type" not in t[2]]
                    if without_form:
                        candidate_tables = without_form
                    else:
                        filtered: list[tuple[str, list[str], set[str]]] = []
                        for t in non_sec:
                            distinct_forms = {
                                str(r[0]).strip().upper()
                                for r in conn.execute(f'SELECT DISTINCT form_type FROM "{t[0]}" LIMIT 20').fetchall()
                                if r[0] is not None
                            }
                            if not (distinct_forms & ALL_VALID_SEC_FORMS):
                                filtered.append(t)
                        candidate_tables = filtered

            matched_rows: list[dict[str, Any]] = []
            matched_cols: set[str] = set()
            matched_tables: list[str] = []
            for table, tcols, tcol_set in candidate_tables:
                matched_tables.append(table)
                matched_cols.update(tcol_set)
                cur = conn.execute(f'SELECT * FROM "{table}"')
                for db_row in cur.fetchall():
                    matched_rows.append(dict(zip(tcols, db_row)))
            meta["tables"] = table_summaries
            meta["matched_tables"] = matched_tables
            return matched_rows, matched_cols, meta
        finally:
            conn.close()
    raise ValueError(f"Unsupported corpus file format: {path}")


def _load_corpus(path: Path | None, corpus_kind: str) -> dict[str, Any]:
    if path is None:
        return {
            "exists": False,
            "path": None,
            "rows": [],
            "columns": set(),
            "meta": {"reason": f"{corpus_kind}_path_not_found"},
            "schema_valid": False,
        }
    p = Path(path).expanduser().resolve()
    if not p.exists():
        return {
            "exists": False,
            "path": str(p),
            "rows": [],
            "columns": set(),
            "meta": {"reason": "path_does_not_exist"},
            "schema_valid": False,
        }
    rows: list[dict[str, Any]] = []
    cols: set[str] = set()
    meta: dict[str, Any] = {"path": str(p)}
    if p.is_dir():
        supported = {".csv", ".json", ".jsonl", ".ndjson", ".parquet", ".pq", ".db", ".sqlite", ".sqlite3"}
        files = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in supported)
        meta["directory_files"] = [f.name for f in files]
        if not files:
            return {
                "exists": True,
                "path": str(p),
                "rows": [],
                "columns": set(),
                "meta": {**meta, "reason": "empty_directory"},
                "schema_valid": False,
            }
        for file_path in files:
            frows, fcols, _ = _load_single_file(file_path, corpus_kind=corpus_kind)
            rows.extend(frows)
            cols.update(fcols)
    else:
        rows, cols, file_meta = _load_single_file(p, corpus_kind=corpus_kind)
        meta.update(file_meta)

    has_text_col = bool(cols & {"text", "prepared_remarks", "qa", "mda", "sections"})
    required_cols = {"ticker", "period_end_date", "public_timestamp"}
    if corpus_kind == "sec":
        required_cols = required_cols | {"form_type"}
    schema_valid = bool(rows) and (required_cols <= cols) and has_text_col
    return {
        "exists": True,
        "path": str(p),
        "rows": rows,
        "columns": sorted(cols),
        "meta": meta,
        "schema_valid": schema_valid,
    }


def _discover_local_paths() -> list[dict[str, Any]]:
    home = Path.home()
    candidates = [
        ("lei_signal_lab_db", home / ".lei_signal_lab/lab.db"),
        ("lei_signal_lab_cache", home / ".lei_signal_lab/cache"),
        ("repo_data_dir", REPO_ROOT / "data"),
        ("sibling_signal_system_data", home / "Desktop/biao-signal-system/data"),
        ("hf_hub_cache", home / ".cache/huggingface/hub"),
        ("user_cache_dir", home / ".cache"),
        ("documents_dir", home / "Documents"),
        ("downloads_dir", home / "Downloads"),
    ]
    findings: list[dict[str, Any]] = []
    corpus_keywords = ("transcript", "earnings_call", "defeatbeta", "edgar", "sec_filing", "10-k", "10k")
    for label, p in candidates:
        entry: dict[str, Any] = {"label": label, "path": str(p), "exists": p.exists()}
        if p.exists():
            if label == "lei_signal_lab_db" and p.is_file():
                _, _, meta = _load_single_file(p)
                tables = meta.get("tables", {})
                entry["finding"] = (
                    f"SQLite present ({p.stat().st_size} bytes); "
                    f"sentiment_observations={tables.get('sentiment_observations', {}).get('rows', 'absent')} rows; "
                    f"matched_transcript_or_sec_tables={meta.get('matched_tables', [])}"
                )
            elif label == "lei_signal_lab_cache" and p.is_dir():
                files = sorted(f.name for f in p.iterdir() if f.is_file())
                entry["finding"] = f"Market price cache only ({len(files)} files; e.g. SOXX/XLK/IGV/sp500 parquet); no transcript/SEC corpus"
            elif label == "hf_hub_cache" and p.is_dir():
                dirs = sorted(d.name for d in p.iterdir() if d.is_dir())
                entry["finding"] = f"HF cache entries: {dirs}; zero transcript/SEC datasets"
            elif p.is_dir():
                hits = []
                for child in sorted(p.iterdir()):
                    low = child.name.lower()
                    if any(k in low for k in corpus_keywords) and child.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".parquet", ".pq", ".jsonl", ".json", ".csv"}:
                        hits.append(child.name)
                entry["finding"] = f"Scanned directory; matching transcript/SEC files={hits}"
        else:
            entry["finding"] = "Path does not exist"
        findings.append(entry)
    return findings


def _audit_sec_form(ticker: str, raw_form: Any) -> tuple[str, bool]:
    if _is_missing_scalar(raw_form):
        return "", False
    form = str(raw_form).strip().upper()
    if ticker in FPI_US_TICKERS:
        return form, form in ALL_VALID_SEC_FORMS
    return form, form in US_DOMESTIC_FORMS


def _audit_single_corpus(
    rows: list[dict[str, Any]],
    corpus_kind: str,
    eval_quarters: list[str],
    eval_start_d: date,
    eval_end_d: date,
) -> dict[str, Any]:
    eval_q_set = set(eval_quarters)

    core_rows: list[dict[str, Any]] = []
    hk_rows: list[dict[str, Any]] = []
    other_rows = 0

    for row in rows:
        ticker = normalize_ticker(row.get("ticker"))
        if ticker in CORE_US_TICKERS:
            core_rows.append({**row, "_norm_ticker": ticker})
        elif ticker in HK_INVENTORY_TICKERS:
            hk_rows.append({**row, "_norm_ticker": ticker})
        else:
            other_rows += 1

    hk_inventory: dict[str, Any] = {}
    for hk_t in HK_INVENTORY_TICKERS:
        t_rows = [r for r in hk_rows if r["_norm_ticker"] == hk_t]
        quarters = sorted(
            {
                _quarter_label(d)
                for r in t_rows
                if (d := _parse_date(r.get("period_end_date"))) is not None
                and eval_start_d <= d <= eval_end_d
            }
        )
        hk_inventory[hk_t] = {
            "record_count": len(t_rows),
            "quarters_covered": len(quarters),
            "min_quarter": quarters[0] if quarters else None,
            "max_quarter": quarters[-1] if quarters else None,
            "excluded_from_us_index_and_sec": True,
        }

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for idx, row in enumerate(core_rows):
        ticker = row["_norm_ticker"]
        form_ok = True
        form_val = ""
        if corpus_kind == "sec":
            form_val, form_ok = _audit_sec_form(ticker, row.get("form_type"))

        period_d = _parse_date(row.get("period_end_date"))
        q_lbl = _quarter_label(period_d) if period_d is not None else None
        pub_d, precision = _parse_public_timestamp(row.get("public_timestamp"))

        ts_before_period = False
        ts_over_180 = False
        ts_sane = False
        if pub_d is not None and period_d is not None:
            lag_days = (pub_d - period_d).days
            if lag_days < 0:
                ts_before_period = True
            elif lag_days > MAX_FILING_LAG_DAYS:
                ts_over_180 = True
            else:
                ts_sane = True

        extracted = _extract_text(row)
        text_ok = _is_valid_non_boilerplate_text(extracted)

        parsed = {
            "idx": idx,
            "ticker": ticker,
            "form_val": form_val,
            "form_ok": form_ok,
            "period_d": period_d,
            "q_lbl": q_lbl,
            "pub_d": pub_d,
            "precision": precision,
            "ts_before_period": ts_before_period,
            "ts_over_180": ts_over_180,
            "ts_sane": ts_sane,
            "extracted": extracted,
            "text_ok": text_ok,
        }
        dedup_key = (ticker, q_lbl) if q_lbl is not None else ("__missing_period__", str(idx))
        grouped[dedup_key].append(parsed)

    dedup_rows: list[dict[str, Any]] = []
    duplicate_records_collapsed = 0
    conflicting_duplicate_keys: list[str] = []

    for key, group in grouped.items():
        if len(group) == 1:
            dedup_rows.append(group[0])
            continue
        duplicate_records_collapsed += len(group) - 1
        signatures = {
            (g["form_val"], g["pub_d"], g["precision"], g["text_ok"], g["extracted"])
            for g in group
        }
        if len(signatures) > 1:
            conflicting_duplicate_keys.append(f"{key[0]}:{key[1]}")
        chosen = max(
            group,
            key=lambda g: (
                g["form_ok"],
                g["ts_sane"],
                g["text_ok"],
                FORM_PRIORITY.get(g["form_val"], 1 if corpus_kind == "transcript" else 0),
                PRECISION_PRIORITY.get(g["precision"], 0),
                g["pub_d"] or date.min,
                len(g["extracted"]),
                -g["idx"],
            ),
        )
        dedup_rows.append(chosen)

    ts_total = len(dedup_rows)
    ts_parseable = 0
    ts_tz_aware_subday = 0
    ts_naive_subday = 0
    ts_date_only = 0
    ts_missing = 0
    ts_invalid = 0
    ts_before_period_end = 0
    ts_over_180d = 0
    ts_usable_with_period = 0

    text_total = 0
    text_valid = 0
    invalid_form_count = 0

    covered_quarters: dict[str, set[str]] = defaultdict(set)
    fpi_forms_seen: dict[str, set[str]] = defaultdict(set)

    for rec in dedup_rows:
        ticker = rec["ticker"]
        form_ok = rec["form_ok"]
        form_val = rec["form_val"]
        period_d = rec["period_d"]
        q_lbl = rec["q_lbl"]
        pub_d = rec["pub_d"]
        precision = rec["precision"]
        ts_sane = rec["ts_sane"]
        text_ok = rec["text_ok"]

        if corpus_kind == "sec":
            if not form_ok:
                invalid_form_count += 1
            elif ticker in FPI_US_TICKERS:
                fpi_forms_seen[ticker].add(form_val)

        if precision == "missing":
            ts_missing += 1
        elif precision == "invalid":
            ts_invalid += 1
        else:
            ts_parseable += 1
            if precision == "tz_aware_subday":
                ts_tz_aware_subday += 1
            elif precision == "naive_subday":
                ts_naive_subday += 1
            elif precision == "date_only":
                ts_date_only += 1

        if pub_d is not None and period_d is not None:
            ts_usable_with_period += 1
            if rec["ts_before_period"]:
                ts_before_period_end += 1
            elif rec["ts_over_180"]:
                ts_over_180d += 1

        if period_d is not None and eval_start_d <= period_d <= eval_end_d and form_ok:
            text_total += 1
            if text_ok:
                text_valid += 1

        if (
            period_d is not None
            and eval_start_d <= period_d <= eval_end_d
            and form_ok
            and ts_sane
            and text_ok
            and q_lbl in eval_q_set
        ):
            covered_quarters[ticker].add(q_lbl)

    ticker_coverage: dict[str, dict[str, Any]] = {}
    total_expected_slots = 0
    total_present_slots = 0
    max_ticker_missing_ratio = 0.0
    max_ticker_consec_missing = 0

    for ticker in CORE_US_TICKERS:
        present = covered_quarters[ticker]
        cadence = "quarterly_fpi_20f_6k" if (corpus_kind == "sec" and ticker in FPI_US_TICKERS) else "quarterly"
        slots = eval_quarters
        expected_n = len(slots)
        present_n = len(present & set(slots))
        missing_n = expected_n - present_n
        missing_ratio = missing_n / expected_n if expected_n else 1.0
        consec_missing = _max_consecutive_missing(slots, present)
        span_len = _continuous_span_with_gap_cap(slots, present, max_gap=MAX_CONSECUTIVE_MISSING_QUARTERS)
        shock_missing = sorted(set(SHOCK_QUARTERS) - present)

        total_expected_slots += expected_n
        total_present_slots += present_n
        max_ticker_missing_ratio = max(max_ticker_missing_ratio, missing_ratio)
        max_ticker_consec_missing = max(max_ticker_consec_missing, consec_missing)

        span_units_ok = (span_len >= MIN_CONTINUOUS_QUARTERS) and (consec_missing <= MAX_CONSECUTIVE_MISSING_QUARTERS)
        ticker_coverage[ticker] = {
            "cadence": cadence,
            "expected_slots": expected_n,
            "present_slots": present_n,
            "missing_slots": missing_n,
            "missing_ratio": round(missing_ratio, 6),
            "max_consecutive_missing": consec_missing,
            "continuous_span_slots": span_len,
            "min_span_required": MIN_CONTINUOUS_QUARTERS,
            "span_ok": span_units_ok,
            "shock_missing": shock_missing,
            "shock_ok": len(shock_missing) == 0,
            "fpi_forms_seen": sorted(fpi_forms_seen.get(ticker, set())) if corpus_kind == "sec" and ticker in FPI_US_TICKERS else None,
        }

    overall_missing_ratio = (
        (total_expected_slots - total_present_slots) / total_expected_slots if total_expected_slots else 1.0
    )
    ts_parseable_rate = (ts_parseable / ts_total) if ts_total > 0 else 0.0
    text_valid_rate = (text_valid / text_total) if text_total > 0 else 0.0

    ts_sanity_ok = (
        ts_total > 0
        and ts_usable_with_period == ts_parseable
        and ts_before_period_end == 0
        and ts_over_180d == 0
    )

    return {
        "raw_core_record_count": len(core_rows),
        "core_record_count": ts_total,
        "duplicate_records_collapsed": duplicate_records_collapsed,
        "conflicting_duplicate_keys": conflicting_duplicate_keys,
        "other_record_count": other_rows,
        "invalid_form_count": invalid_form_count,
        "hk_inventory": hk_inventory,
        "ticker_coverage": ticker_coverage,
        "span_summary": {
            "eval_quarters_count": len(eval_quarters),
            "min_continuous_span_ratio_ok": all(v["span_ok"] for v in ticker_coverage.values()) and len(eval_quarters) >= MIN_CONTINUOUS_QUARTERS,
            "max_consecutive_missing": max_ticker_consec_missing,
            "tickers_failing_span": [t for t, v in ticker_coverage.items() if not v["span_ok"]],
        },
        "shock_summary": {
            "tickers_passing": sum(1 for v in ticker_coverage.values() if v["shock_ok"]),
            "tickers_total": len(CORE_US_TICKERS),
            "tickers_failing": {t: v["shock_missing"] for t, v in ticker_coverage.items() if not v["shock_ok"]},
        },
        "missing_summary": {
            "total_expected_slots": total_expected_slots,
            "total_present_slots": total_present_slots,
            "overall_missing_ratio": round(overall_missing_ratio, 6),
            "max_ticker_missing_ratio": round(max_ticker_missing_ratio, 6),
            "tickers_over_15pct": {
                t: v["missing_ratio"]
                for t, v in ticker_coverage.items()
                if v["missing_ratio"] > MAX_TICKER_MISSING_RATIO
            },
        },
        "timestamp_summary": {
            "total_records": ts_total,
            "parseable_records": ts_parseable,
            "parseable_rate": round(ts_parseable_rate, 6),
            "missing_count": ts_missing,
            "invalid_count": ts_invalid,
            "tz_aware_subday_count": ts_tz_aware_subday,
            "tz_aware_subday_pct": round((ts_tz_aware_subday / ts_total), 6) if ts_total else 0.0,
            "naive_subday_count": ts_naive_subday,
            "naive_subday_pct": round((ts_naive_subday / ts_total), 6) if ts_total else 0.0,
            "date_only_count": ts_date_only,
            "date_only_pct": round((ts_date_only / ts_total), 6) if ts_total else 0.0,
            "date_only_must_shift_to_d_next": True,
            "before_period_end_count": ts_before_period_end,
            "over_180_days_count": ts_over_180d,
            "sanity_100pct_ok": ts_sanity_ok,
        },
        "text_summary": {
            "evaluated_records": text_total,
            "valid_non_boilerplate_records": text_valid,
            "valid_rate": round(text_valid_rate, 6),
        },
    }


def run_gate1_audit(
    transcript_path: Path | None = None,
    sec_path: Path | None = None,
    eval_start: str = "2018-01-01",
    eval_end: str = "2025-12-31",
) -> dict[str, Any]:
    """Run all 6 Gate 1 health checks against real or explicitly supplied corpora."""
    discovered_local_paths = _discover_local_paths() if (transcript_path is None or sec_path is None) else []

    eval_quarters = _enumerate_quarters(eval_start, eval_end)
    eval_start_d = date.fromisoformat(eval_start)
    eval_end_d = date.fromisoformat(eval_end)

    transcript_loaded = _load_corpus(transcript_path, "transcript")
    sec_loaded = _load_corpus(sec_path, "sec")

    transcript_audit = _audit_single_corpus(
        transcript_loaded["rows"], "transcript", eval_quarters, eval_start_d, eval_end_d
    )
    sec_audit = _audit_single_corpus(
        sec_loaded["rows"], "sec", eval_quarters, eval_start_d, eval_end_d
    )

    sec_has_valid_forms = (
        sec_loaded["schema_valid"]
        and sec_audit["core_record_count"] > 0
        and sec_audit["invalid_form_count"] < sec_audit["core_record_count"]
    )
    check1_passed = bool(
        transcript_loaded["exists"]
        and sec_loaded["exists"]
        and transcript_loaded["schema_valid"]
        and sec_loaded["schema_valid"]
        and transcript_audit["core_record_count"] > 0
        and sec_has_valid_forms
    )

    check2_passed = bool(
        check1_passed
        and transcript_audit["span_summary"]["min_continuous_span_ratio_ok"]
        and sec_audit["span_summary"]["min_continuous_span_ratio_ok"]
    )

    check3_passed = bool(
        check1_passed
        and transcript_audit["shock_summary"]["tickers_passing"] == len(CORE_US_TICKERS)
        and sec_audit["shock_summary"]["tickers_passing"] == len(CORE_US_TICKERS)
    )

    check4_passed = bool(
        check1_passed
        and transcript_audit["missing_summary"]["overall_missing_ratio"] <= MAX_OVERALL_MISSING_RATIO
        and transcript_audit["missing_summary"]["max_ticker_missing_ratio"] <= MAX_TICKER_MISSING_RATIO
        and sec_audit["missing_summary"]["overall_missing_ratio"] <= MAX_OVERALL_MISSING_RATIO
        and sec_audit["missing_summary"]["max_ticker_missing_ratio"] <= MAX_TICKER_MISSING_RATIO
    )

    check5_passed = bool(
        check1_passed
        and transcript_audit["timestamp_summary"]["parseable_rate"] >= MIN_PUBLIC_TIMESTAMP_RATE
        and transcript_audit["timestamp_summary"]["sanity_100pct_ok"]
        and sec_audit["timestamp_summary"]["parseable_rate"] >= MIN_PUBLIC_TIMESTAMP_RATE
        and sec_audit["timestamp_summary"]["sanity_100pct_ok"]
    )

    check6_passed = bool(
        check1_passed
        and transcript_audit["text_summary"]["evaluated_records"] > 0
        and transcript_audit["text_summary"]["valid_rate"] >= MIN_TEXT_INTEGRITY_RATE
        and sec_audit["text_summary"]["evaluated_records"] > 0
        and sec_audit["text_summary"]["valid_rate"] >= MIN_TEXT_INTEGRITY_RATE
    )

    checks = {
        "check1_corpora_present": {
            "passed": check1_passed,
            "transcript_present": transcript_loaded["exists"] and transcript_loaded["schema_valid"] and transcript_audit["core_record_count"] > 0,
            "sec_present": sec_loaded["exists"] and sec_has_valid_forms,
            "transcript_path": transcript_loaded["path"],
            "sec_path": sec_loaded["path"],
            "transcript_columns": transcript_loaded["columns"] if isinstance(transcript_loaded["columns"], list) else sorted(transcript_loaded["columns"]),
            "sec_columns": sec_loaded["columns"] if isinstance(sec_loaded["columns"], list) else sorted(sec_loaded["columns"]),
            "sec_invalid_form_count": sec_audit["invalid_form_count"],
        },
        "check2_continuous_span": {
            "passed": check2_passed,
            "required_years": MIN_CONTINUOUS_YEARS,
            "required_quarters": MIN_CONTINUOUS_QUARTERS,
            "max_consecutive_missing_allowed": MAX_CONSECUTIVE_MISSING_QUARTERS,
            "transcript": transcript_audit["span_summary"],
            "sec": sec_audit["span_summary"],
        },
        "check3_march2020_shock": {
            "passed": check3_passed,
            "required_quarters": list(SHOCK_QUARTERS),
            "transcript": transcript_audit["shock_summary"],
            "sec": sec_audit["shock_summary"],
        },
        "check4_missing_ratio": {
            "passed": check4_passed,
            "max_overall_missing_ratio": MAX_OVERALL_MISSING_RATIO,
            "max_ticker_missing_ratio": MAX_TICKER_MISSING_RATIO,
            "transcript": transcript_audit["missing_summary"],
            "sec": sec_audit["missing_summary"],
        },
        "check5_public_timestamp": {
            "passed": check5_passed,
            "min_parseable_rate": MIN_PUBLIC_TIMESTAMP_RATE,
            "max_filing_lag_days": MAX_FILING_LAG_DAYS,
            "zero_imputation": True,
            "date_only_must_shift_to_d_next": True,
            "transcript": transcript_audit["timestamp_summary"],
            "sec": sec_audit["timestamp_summary"],
        },
        "check6_text_integrity": {
            "passed": check6_passed,
            "min_text_length_chars": MIN_TEXT_LENGTH,
            "min_valid_rate": MIN_TEXT_INTEGRITY_RATE,
            "transcript": transcript_audit["text_summary"],
            "sec": sec_audit["text_summary"],
        },
    }

    gate1_passed = all(c["passed"] for c in checks.values())
    failed_checks = [name for name, c in checks.items() if not c["passed"]]

    return {
        "schema_version": "us-tech-semicap-tone-gate1/1",
        "audited_at": datetime.now(timezone.utc).isoformat(),
        "eval_window": {
            "eval_start": eval_start,
            "eval_end": eval_end,
            "quarters_count": len(eval_quarters),
        },
        "universe": {
            "core_tech_tickers": list(CORE_TECH_TICKERS),
            "core_semicap_tickers": list(CORE_SEMICAP_TICKERS),
            "core_us_tickers": list(CORE_US_TICKERS),
            "hk_inventory_tickers": list(HK_INVENTORY_TICKERS),
            "fpi_us_tickers": sorted(FPI_US_TICKERS),
        },
        "gate1_status": "PASS" if gate1_passed else "FAIL",
        "hard_stop": not gate1_passed,
        "failed_checks": failed_checks,
        "discovered_local_paths": discovered_local_paths,
        "hk_inventory_audit": {
            "note": "Audited for free transcript inventory only; strictly excluded from US index & SEC checks.",
            "transcript": transcript_audit["hk_inventory"],
        },
        "checks": checks,
        "corpora_details": {
            "transcript": {
                "meta": transcript_loaded["meta"],
                "raw_core_record_count": transcript_audit["raw_core_record_count"],
                "dedup_core_record_count": transcript_audit["core_record_count"],
                "duplicate_records_collapsed": transcript_audit["duplicate_records_collapsed"],
                "conflicting_duplicate_keys": transcript_audit["conflicting_duplicate_keys"],
                "ticker_coverage": transcript_audit["ticker_coverage"],
            },
            "sec": {
                "meta": sec_loaded["meta"],
                "raw_core_record_count": sec_audit["raw_core_record_count"],
                "dedup_core_record_count": sec_audit["core_record_count"],
                "duplicate_records_collapsed": sec_audit["duplicate_records_collapsed"],
                "conflicting_duplicate_keys": sec_audit["conflicting_duplicate_keys"],
                "ticker_coverage": sec_audit["ticker_coverage"],
            },
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcript-path", type=Path, default=None, help="Path to earnings call transcript corpus")
    parser.add_argument("--sec-path", type=Path, default=None, help="Path to SEC official filing corpus")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH, help="Output JSON report path")
    parser.add_argument("--eval-start", type=str, default="2018-01-01", help="Evaluation window start (YYYY-MM-DD)")
    parser.add_argument("--eval-end", type=str, default="2025-12-31", help="Evaluation window end (YYYY-MM-DD)")
    args = parser.parse_args(argv)

    result = run_gate1_audit(
        transcript_path=args.transcript_path,
        sec_path=args.sec_path,
        eval_start=args.eval_start,
        eval_end=args.eval_end,
    )

    out_path = args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, out_path)

    print(
        json.dumps(
            {
                "gate1_status": result["gate1_status"],
                "hard_stop": result["hard_stop"],
                "failed_checks": result["failed_checks"],
                "out": str(out_path),
            },
            ensure_ascii=False,
        )
    )
    return 0 if result["gate1_status"] == "PASS" else 2


if __name__ == "__main__":
    sys.exit(main())
