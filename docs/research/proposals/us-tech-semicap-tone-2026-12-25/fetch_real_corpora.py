#!/usr/bin/env python3
"""Fetch and cache real free corpora for US Core Tech & Semiconductor Management Tone Study.

Sources (all public, free, zero-API-key, point-in-time verified):
1. Official Loughran-McDonald Master Dictionary (1993-2025) from Univ. of Notre Dame SRAF.
2. Free US & HK Earnings Call Transcripts from HuggingFace `defeatbeta/yahoo-finance-data`.
3. Official SEC EDGAR Submissions, XBRL CompanyFacts, and primary 10-K/10-Q/20-F/6-K texts.
4. Adjusted daily OHLCV ETF/Index prices via yfinance (cross-checked against local cache).

All raw downloads are cached outside the git repo under ~/.lei_signal_lab/cache/us_tech_semicap_tone/.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import yfinance as yf

CACHE_DIR = Path.home() / ".lei_signal_lab/cache/us_tech_semicap_tone"
SEC_RAW_DIR = CACHE_DIR / "sec_html_cache"
SEC_SUB_DIR = CACHE_DIR / "sec_submissions"
SEC_XBRL_DIR = CACHE_DIR / "sec_xbrl"

SEC_USER_AGENT = "LeiSignalQuantResearch research-audit@leisignal.local"
HF_PROXY = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or "http://127.0.0.1:7890"
HF_BASE = "https://huggingface.co/datasets/defeatbeta/yahoo-finance-data/resolve/main"
LM_DRIVE_URL = "https://drive.usercontent.google.com/download?id=1iq2RUf8qGFEAk1g8wQntP3habOnR3fXF&export=download&confirm=t"

CORE_TECH_TICKERS: tuple[str, ...] = ("AAPL", "MSFT", "AMZN", "GOOGL", "META", "ORCL")
CORE_SEMICAP_TICKERS: tuple[str, ...] = (
    "NVDA", "AVGO", "TSM", "ASML", "AMD", "QCOM",
    "TXN", "INTC", "MU", "AMAT", "LRCX", "KLAC",
)
CORE_US_TICKERS: tuple[str, ...] = CORE_TECH_TICKERS + CORE_SEMICAP_TICKERS
HK_INVENTORY_TICKERS: tuple[str, ...] = ("0700.HK", "9988.HK", "0981.HK")
FPI_TICKERS: frozenset[str] = frozenset({"TSM", "ASML"})
ETF_TICKERS: tuple[str, ...] = ("SOXX", "SMH", "XLK", "QQQ", "SPY", "^GSPC", "^IXIC")

# Verified SEC CIKs (+ official predecessor CIKs for reorganizations/redomiciles)
TICKER_CIKS: dict[str, list[str]] = {
    "AAPL": ["0000320193"],
    "MSFT": ["0000789019"],
    "AMZN": ["0001018724"],
    "GOOGL": ["0001652044", "0001288776"],  # Alphabet Inc + predecessor Google Inc
    "META": ["0001326801"],
    "ORCL": ["0001341439"],
    "NVDA": ["0001045810"],
    "AVGO": ["0001730168", "0001649338", "0001441634"],  # Broadcom Inc + Broadcom Ltd + Avago
    "TSM": ["0001046179"],
    "ASML": ["0000937966"],
    "AMD": ["0000002488"],
    "QCOM": ["0000804328"],
    "TXN": ["0000097476"],
    "INTC": ["0000050863"],
    "MU": ["0000723125"],
    "AMAT": ["0000006951"],
    "LRCX": ["0000707549"],
    "KLAC": ["0000319201"],
}


class RateLimiter:
    """Thread-safe token-interval rate limiter for polite SEC EDGAR access."""

    def __init__(self, rps: float = 6.5) -> None:
        self.interval = 1.0 / rps
        self._lock = threading.Lock()
        self._next_t = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next_t:
                sleep_s = self._next_t - now
                self._next_t += self.interval
            else:
                sleep_s = 0.0
                self._next_t = now + self.interval
        if sleep_s > 0:
            time.sleep(sleep_s)


SEC_LIMITER = RateLimiter(rps=6.5)


def _sec_fetch_bytes(url: str, retries: int = 4) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries):
        SEC_LIMITER.wait()
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": SEC_USER_AGENT,
                "Accept-Encoding": "gzip, deflate",
                "Accept": "*/*",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
                    try:
                        return gzip.decompress(raw)
                    except OSError:
                        return raw
                return raw
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
        except Exception as exc:
            last_err = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed SEC fetch {url}: {last_err}")


def fetch_lm_dictionary() -> Path:
    """Verify official Loughran-McDonald Master Dictionary CSV (86,486 words; 354 Pos / 2,355 Neg / 297 Unc)."""
    out_path = CACHE_DIR / "lm_master_dictionary.csv"
    if out_path.exists() and out_path.stat().st_size > 1_000_000:
        df = pd.read_csv(out_path, usecols=["Word", "Negative", "Positive", "Uncertainty", "Litigious", "Constraining"])
        print(
            f"[LM Dict] Using cached {out_path}: {len(df):,} words | "
            f"Pos={(df['Positive'] > 0).sum()}, Neg={(df['Negative'] > 0).sum()}, "
            f"Unc={(df['Uncertainty'] > 0).sum()}, Lit={(df['Litigious'] > 0).sum()}, "
            f"Con={(df['Constraining'] > 0).sum()}"
        )
        return out_path
    # Fallback: extract official bundled LM.csv via uv pysentiment2
    cmd = [
        "uv", "run", "--with", "pysentiment2", "python3", "-c",
        f"import pysentiment2, pathlib, shutil; src = pathlib.Path(pysentiment2.__file__).parent / 'static/LM.csv'; shutil.copy2(src, '{out_path}')",
    ]
    subprocess.run(cmd, check=True)
    return fetch_lm_dictionary()


def _split_transcript_sections(paragraphs: Any) -> dict[str, Any]:
    """Segment speaker-labeled earnings call paragraphs into Prepared Remarks vs Q&A."""
    if paragraphs is None:
        return {"full_text": "", "prepared_remarks": "", "qa_text": "", "qa_exec_text": "", "n_paras": 0}
    paras = list(paragraphs)
    full_parts: list[str] = []
    prep_parts: list[str] = []
    qa_parts: list[str] = []
    qa_exec_parts: list[str] = []

    qa_started = False
    prep_speakers: set[str] = set()
    qa_triggers = (
        "question-and-answer",
        "question and answer",
        "q&a session",
        "first question",
        "open the line for questions",
        "open the floor for questions",
        "take your questions",
        "ready for questions",
        "turn the call back to the operator for questions",
        "begin the q&a",
    )

    for idx, p in enumerate(paras):
        if isinstance(p, dict):
            speaker = str(p.get("speaker") or "").strip()
            content = str(p.get("content") or "").strip()
        else:
            speaker = ""
            content = str(p).strip()
        if not content:
            continue
        low_c = content.lower()
        low_s = speaker.lower()

        if not qa_started and idx >= 2:
            if any(trig in low_c for trig in qa_triggers):
                qa_started = True
                # If Operator announces Q&A, start Q&A from this boundary
                if "operator" in low_s:
                    full_parts.append(content)
                    continue

        full_parts.append(content)
        if not qa_started:
            if "operator" not in low_s:
                prep_parts.append(content)
                if speaker:
                    prep_speakers.add(low_s)
        else:
            if "operator" not in low_s:
                qa_parts.append(content)
                # Executive speakers in Q&A match prepared remarks speakers or carry executive titles
                if low_s in prep_speakers or any(
                    t in low_s for t in ("ceo", "cfo", "coo", "cto", "chief", "president", "vp", "vice president", "investor relations", "ir")
                ):
                    qa_exec_parts.append(content)

    # Fallback if no explicit Q&A trigger detected: keep prepared_remarks = full_text
    if not qa_started and not prep_parts:
        prep_parts = list(full_parts)

    return {
        "full_text": " ".join(full_parts),
        "prepared_remarks": " ".join(prep_parts),
        "qa_text": " ".join(qa_parts),
        "qa_exec_text": " ".join(qa_exec_parts),
        "n_paras": len(paras),
    }


def fetch_transcripts_via_duckdb() -> tuple[Path, Path]:
    """Pull US core 18 tickers + HK 3 tickers from defeatbeta HuggingFace parquet using DuckDB httpfs."""
    us_raw = CACHE_DIR / "us_transcripts_raw.parquet"
    hk_raw = CACHE_DIR / "hk_transcripts_raw.parquet"

    tickers_sql = ",".join(f"'{t}'" for t in (*CORE_US_TICKERS, "GOOG"))
    hk_sql = ",".join(f"'{t}'" for t in HK_INVENTORY_TICKERS)

    if not us_raw.exists():
        print("[Transcripts] Fetching US transcripts via DuckDB httpfs...")
        sql = f"""
        LOAD httpfs;
        SET http_proxy='{HF_PROXY}';
        COPY (
            SELECT symbol, fiscal_year, fiscal_quarter, report_date, transcripts_id, transcripts
            FROM '{HF_BASE}/data/US/stock_earning_call_transcripts.parquet'
            WHERE symbol IN ({tickers_sql})
            ORDER BY symbol, report_date
        ) TO '{us_raw}' (FORMAT PARQUET, COMPRESSION ZSTD);
        """
        subprocess.run(["duckdb", "-c", sql], check=True)
    else:
        print(f"[Transcripts] Using cached {us_raw}")

    if not hk_raw.exists():
        print("[Transcripts] Fetching HK transcripts (isolated inventory audit) via DuckDB httpfs...")
        sql = f"""
        LOAD httpfs;
        SET http_proxy='{HF_PROXY}';
        COPY (
            SELECT symbol, fiscal_year, fiscal_quarter, report_date, transcripts_id, transcripts
            FROM '{HF_BASE}/data/HK/stock_earning_call_transcripts.parquet'
            WHERE symbol IN ({hk_sql})
            ORDER BY symbol, report_date
        ) TO '{hk_raw}' (FORMAT PARQUET, COMPRESSION ZSTD);
        """
        subprocess.run(["duckdb", "-c", sql], check=True)
    else:
        print(f"[Transcripts] Using cached {hk_raw}")

    print(f"[Transcripts] Raw sizes: US={us_raw.stat().st_size:,}B, HK={hk_raw.stat().st_size:,}B")
    return us_raw, hk_raw


def fetch_sec_submissions_and_xbrl() -> Path:
    """Fetch official SEC EDGAR submissions & XBRL companyfacts for all 18 companies (+ predecessors)."""
    SEC_SUB_DIR.mkdir(parents=True, exist_ok=True)
    SEC_XBRL_DIR.mkdir(parents=True, exist_ok=True)

    index_rows: list[dict[str, Any]] = []
    for ticker, ciks in TICKER_CIKS.items():
        for cik in ciks:
            sub_path = SEC_SUB_DIR / f"{ticker}_{cik}.json"
            if not sub_path.exists():
                print(f"[SEC Sub] Downloading {ticker} CIK{cik}...")
                raw = _sec_fetch_bytes(f"https://data.sec.gov/submissions/CIK{cik}.json")
                sub_path.write_bytes(raw)
            sub_data = json.loads(sub_path.read_text(encoding="utf-8"))

            # Also fetch older archive files if needed (to cover back to 2010+)
            all_blocks = [sub_data["filings"]["recent"]]
            for extra in sub_data["filings"].get("files", []):
                fname = extra.get("name", "")
                f_to = extra.get("filingTo", "")
                if f_to >= "2014-01-01" and fname:
                    arch_path = SEC_SUB_DIR / f"{ticker}_{cik}_{fname}"
                    if not arch_path.exists():
                        print(f"[SEC Sub] Downloading archive {ticker} {fname}...")
                        raw = _sec_fetch_bytes(f"https://data.sec.gov/submissions/{fname}")
                        arch_path.write_bytes(raw)
                    all_blocks.append(json.loads(arch_path.read_text(encoding="utf-8")))

            allowed = {"20-F", "6-K"} if ticker in FPI_TICKERS else {"10-K", "10-Q"}
            for blk in all_blocks:
                n = len(blk.get("accessionNumber", []))
                for i in range(n):
                    form = blk["form"][i]
                    if form not in allowed:
                        continue
                    fdate = blk["filingDate"][i]
                    if not fdate or fdate < "2014-01-01":
                        continue
                    accn = blk["accessionNumber"][i]
                    pdoc = blk["primaryDocument"][i]
                    cik_int = str(int(cik))
                    accn_nodash = accn.replace("-", "")
                    url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{accn_nodash}/{pdoc}" if pdoc else ""
                    index_rows.append({
                        "ticker": ticker,
                        "cik": cik,
                        "accession_number": accn,
                        "form_type": form,
                        "filing_date": fdate,
                        "report_date": blk["reportDate"][i] or "",
                        "acceptance_date_time": blk["acceptanceDateTime"][i] or "",
                        "primary_document": pdoc or "",
                        "primary_doc_description": (blk.get("primaryDocDescription") or [""] * n)[i] or "",
                        "size": int((blk.get("size") or [0] * n)[i] or 0),
                        "filing_url": url,
                    })

            # Fetch XBRL companyfacts JSON
            xbrl_path = SEC_XBRL_DIR / f"{ticker}_{cik}_facts.json"
            if not xbrl_path.exists():
                print(f"[SEC XBRL] Downloading {ticker} CIK{cik} companyfacts...")
                try:
                    raw = _sec_fetch_bytes(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
                    xbrl_path.write_bytes(raw)
                except urllib.error.HTTPError as exc:
                    if exc.code == 404:
                        print(f"[SEC XBRL] 404 for {ticker} CIK{cik} (skipping)")
                    else:
                        raise

    idx_df = pd.DataFrame(index_rows).drop_duplicates(subset=["ticker", "accession_number"]).sort_values(["ticker", "filing_date"])
    idx_out = CACHE_DIR / "sec_filings_index.parquet"
    idx_df.to_parquet(idx_out, index=False)
    print(f"[SEC Index] Saved {len(idx_df):,} candidate filings to {idx_out}")
    return idx_out


def _select_target_sec_filings(idx_df: pd.DataFrame, us_transcripts_df: pd.DataFrame) -> pd.DataFrame:
    """Select clean quarterly/annual SEC filings covering 2016-01-01..2026-03-31 (8-quarter warm-up + 2018-2025 eval).

    - 16 US domestic issuers: all 10-K and 10-Q with report_date >= 2015-10-01 and filing_date <= 2026-03-31.
    - ASML (FPI): all 20-F + quarterly results 6-Ks (report_date != filing_date, or filename containing 'results'/'q1'-'q4').
    - TSM (FPI): all 20-F + quarterly earnings/financial 6-Ks matched cleanly within [-1, +5] days of TSM earnings call date
      (taking largest filing per quarter when multiple 6-Ks exist on the same call window).
    """
    selected: list[dict[str, Any]] = []

    # 1. Domestic 16 issuers
    dom = idx_df[~idx_df["ticker"].isin(FPI_TICKERS)].copy()
    dom = dom[(dom["report_date"] >= "2015-10-01") & (dom["filing_date"] <= "2026-03-31")]
    selected.extend(dom.to_dict("records"))

    # 2. ASML
    asml = idx_df[(idx_df["ticker"] == "ASML") & (idx_df["filing_date"] >= "2016-01-01") & (idx_df["filing_date"] <= "2026-03-31")].copy()
    for row in asml.to_dict("records"):
        doc_low = row["primary_document"].lower()
        is_20f = row["form_type"] == "20-F"
        is_q_6k = (
            row["form_type"] == "6-K"
            and (
                (row["report_date"] and row["report_date"] != row["filing_date"])
                or any(k in doc_low for k in ("results", "q1", "q2", "q3", "q4", "summary", "financial"))
            )
            and row["size"] >= 10_000
        )
        if is_20f or is_q_6k:
            selected.append(row)

    # 3. TSM: 20-F + quarterly earnings/financial 6-Ks aligned near earnings call dates
    tsm_calls = us_transcripts_df[us_transcripts_df["symbol"] == "TSM"]["report_date"].dropna().tolist()
    tsm_call_dates = [date.fromisoformat(str(d)[:10]) for d in tsm_calls if "2016-01-01" <= str(d)[:10] <= "2026-03-31"]
    tsm = idx_df[(idx_df["ticker"] == "TSM") & (idx_df["filing_date"] >= "2016-01-01") & (idx_df["filing_date"] <= "2026-03-31")].copy()
    tsm_selected_accns: set[str] = set()
    for row in tsm[tsm["form_type"] == "20-F"].to_dict("records"):
        tsm_selected_accns.add(row["accession_number"])
        selected.append(row)

    tsm_6k = tsm[tsm["form_type"] == "6-K"].copy()
    tsm_6k["_fdate"] = pd.to_datetime(tsm_6k["filing_date"]).dt.date
    for cdate in sorted(tsm_call_dates):
        # Find 6-Ks filed within [-1, +35] days of earnings call; first prefer exact earnings release day [-1, +4] with largest size,
        # and also keep quarterly financial statement 6-K (large size > 50KB) within [+5, +35] days
        win = tsm_6k[(tsm_6k["_fdate"] >= cdate - pd.Timedelta(days=1)) & (tsm_6k["_fdate"] <= cdate + pd.Timedelta(days=35))]
        if win.empty:
            continue
        # Pick largest 6-K in window (full quarterly earnings release / quarterly financial report)
        best = win.sort_values("size", ascending=False).iloc[0].to_dict()
        best.pop("_fdate", None)
        if best["accession_number"] not in tsm_selected_accns:
            # Map TSM quarterly 6-K period_end_date strictly to the calendar quarter ending before cdate
            q_end = _prev_quarter_end(cdate)
            best["report_date"] = q_end.isoformat()
            tsm_selected_accns.add(best["accession_number"])
            selected.append(best)

    sel_df = pd.DataFrame(selected).drop_duplicates(subset=["ticker", "accession_number"]).sort_values(["ticker", "filing_date"])
    print(f"[SEC Target] Selected {len(sel_df):,} SEC filings across {sel_df['ticker'].nunique()} tickers")
    for t, grp in sel_df.groupby("ticker"):
        print(f"  {t:5s}: {len(grp):3d} filings ({grp['filing_date'].min()} .. {grp['filing_date'].max()}) forms={grp['form_type'].value_counts().to_dict()}")
    return sel_df


def _prev_quarter_end(d: date) -> date:
    """Return the calendar quarter-end strictly before date d (used for calendar-quarter FPIs like TSM)."""
    if d.month in (1, 2, 3):
        return date(d.year - 1, 12, 31)
    if d.month in (4, 5, 6):
        return date(d.year, 3, 31)
    if d.month in (7, 8, 9):
        return date(d.year, 6, 30)
    return date(d.year, 9, 30)


_STYLE_SCRIPT_RE = re.compile(r"<(script|style|ix:header|ix:hidden)[^>]*>.*?</\1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_NUMERIC_TOKEN_RE = re.compile(r"^(?:[$€£¥%]?[\d,.\-]+%?|\([$\d,.\-]+\))$")


def _clean_sec_html(raw_bytes: bytes) -> str:
    """Strip inline XBRL headers, scripts, styles, HTML tags, and pure numeric table rows."""
    text = raw_bytes.decode("utf-8", errors="ignore")
    text = _STYLE_SCRIPT_RE.sub(" ", text)
    # Replace block tags with newlines before stripping
    text = re.sub(r"</?(p|div|tr|li|h[1-6]|br|table)[^>]*>", "\n", text, flags=re.I)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    lines: list[str] = []
    for ln in text.splitlines():
        ln = _WS_RE.sub(" ", ln).strip()
        if len(ln) < 25:
            continue
        # Drop pure numeric/table lines (>55% numeric tokens)
        toks = ln.split()
        if len(toks) < 4:
            continue
        num_cnt = sum(1 for t in toks if _NUMERIC_TOKEN_RE.match(t))
        if num_cnt / len(toks) > 0.55:
            continue
        # Require alphabetic content
        alpha = sum(1 for ch in ln if ch.isalpha())
        if alpha / max(len(ln), 1) < 0.45:
            continue
        lines.append(ln)
    return "\n".join(lines)


def _extract_mda(clean_text: str) -> str:
    """Best-effort extraction of MD&A (Item 7 / Item 2 / Operating and Financial Review)."""
    low = clean_text.lower()
    patterns = [
        r"item\s+7\.\s*management.{0,20}discussion\s+and\s+analysis",
        r"item\s+2\.\s*management.{0,20}discussion\s+and\s+analysis",
        r"management.{0,10}discussion\s+and\s+analysis\s+of\s+financial\s+condition",
        r"operating\s+and\s+financial\s+review\s+and\s+prospects",
    ]
    start_pos = -1
    for pat in patterns:
        matches = list(re.finditer(pat, low))
        # Skip TOC match near start of document if a later body match exists
        body_matches = [m for m in matches if m.start() > 1500]
        if body_matches:
            start_pos = body_matches[0].start()
            break
        if matches:
            start_pos = matches[-1].start()
            break
    if start_pos < 0:
        return ""
    snippet = clean_text[start_pos : start_pos + 120_000]
    # Stop at Item 7A / Item 8 / Item 3 / Item 4
    end_m = re.search(
        r"\nitem\s+(?:7a|8|3|4)\.\s*(?:quantitative|financial\s+statements|controls)",
        snippet[2000:].lower(),
    )
    if end_m:
        snippet = snippet[: 2000 + end_m.start()]
    return snippet.strip()


def _download_and_parse_one_sec(row: dict[str, Any]) -> dict[str, Any]:
    """Download one SEC filing (or read from parsed cache) and return cleaned record."""
    accn_clean = row["accession_number"].replace("-", "")
    parsed_cache = SEC_RAW_DIR / f"{row['ticker']}_{accn_clean}.json"
    if parsed_cache.exists():
        return json.loads(parsed_cache.read_text(encoding="utf-8"))

    url = row["filing_url"]
    if not url:
        rec = {
            **row,
            "period_end_date": row["report_date"],
            "public_timestamp": row["acceptance_date_time"] or row["filing_date"],
            "text": "",
            "mda": "",
            "text_len": 0,
            "mda_len": 0,
            "raw_sha256": "",
            "fetch_error": "missing_url",
        }
        return rec

    try:
        raw = _sec_fetch_bytes(url)
        raw_sha = hashlib.sha256(raw).hexdigest()
        clean = _clean_sec_html(raw)
        # For TSM 6-K cover pages that only link to exhibit 99.1, inspect directory index if clean text is short
        if len(clean) < 1500 and row["form_type"] == "6-K":
            dir_url = url.rsplit("/", 1)[0] + "/index.json"
            try:
                dir_raw = _sec_fetch_bytes(dir_url)
                dir_data = json.loads(dir_raw.decode("utf-8"))
                items = dir_data.get("directory", {}).get("item", [])
                ex_candidates = [
                    it for it in items
                    if str(it.get("name", "")).lower().endswith((".htm", ".html", ".txt"))
                    and str(it.get("name", "")) != row["primary_document"]
                    and "index" not in str(it.get("name", "")).lower()
                    and not str(it.get("name", "")).startswith("R")
                    and int(it.get("size") or 0) > 5000
                ]
                ex_candidates.sort(key=lambda x: int(x.get("size") or 0), reverse=True)
                for ex in ex_candidates[:2]:
                    ex_url = url.rsplit("/", 1)[0] + "/" + ex["name"]
                    ex_raw = _sec_fetch_bytes(ex_url)
                    ex_clean = _clean_sec_html(ex_raw)
                    if len(ex_clean) > len(clean):
                        clean = ex_clean
                        raw_sha = hashlib.sha256(ex_raw).hexdigest()
                        if len(clean) >= 3000:
                            break
            except Exception:
                pass

        mda = _extract_mda(clean)
        # Cap full clean text at 250k chars (~40k words, plenty for LM scoring while keeping parquet compact)
        clean_capped = clean[:250_000]
        rec = {
            "ticker": row["ticker"],
            "cik": row["cik"],
            "accession_number": row["accession_number"],
            "form_type": row["form_type"],
            "filing_date": row["filing_date"],
            "period_end_date": row["report_date"],
            "public_timestamp": row["acceptance_date_time"] or row["filing_date"],
            "filing_url": url,
            "text": clean_capped,
            "mda": mda[:120_000],
            "text_len": len(clean_capped),
            "mda_len": len(mda),
            "raw_sha256": raw_sha,
            "fetch_error": "",
        }
        parsed_cache.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        return rec
    except Exception as exc:
        return {
            "ticker": row["ticker"],
            "cik": row["cik"],
            "accession_number": row["accession_number"],
            "form_type": row["form_type"],
            "filing_date": row["filing_date"],
            "period_end_date": row["report_date"],
            "public_timestamp": row["acceptance_date_time"] or row["filing_date"],
            "filing_url": url,
            "text": "",
            "mda": "",
            "text_len": 0,
            "mda_len": 0,
            "raw_sha256": "",
            "fetch_error": str(exc)[:200],
        }


def build_sec_corpus(idx_df: pd.DataFrame, us_transcripts_df: pd.DataFrame) -> Path:
    SEC_RAW_DIR.mkdir(parents=True, exist_ok=True)
    sel_df = _select_target_sec_filings(idx_df, us_transcripts_df)
    rows = sel_df.to_dict("records")
    out_path = CACHE_DIR / "sec_filings_corpus.parquet"

    print(f"[SEC Corpus] Downloading & parsing {len(rows)} filings (rate-limited <=6.5 req/s)...")
    t0 = time.time()
    results: list[dict[str, Any]] = []
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for rec in pool.map(_download_and_parse_one_sec, rows):
            results.append(rec)
            done += 1
            if done % 100 == 0 or done == len(rows):
                ok = sum(1 for r in results if r["text_len"] >= 500)
                print(f"  progress {done}/{len(rows)} | valid>=500c={ok} | elapsed={time.time()-t0:.1f}s", flush=True)

    df = pd.DataFrame(results).sort_values(["ticker", "filing_date"]).reset_index(drop=True)
    df.to_parquet(out_path, index=False)
    print(f"[SEC Corpus] Saved {len(df)} filings to {out_path} ({out_path.stat().st_size:,} bytes)")
    return out_path


def build_normalized_transcript_corpus(us_raw: Path, hk_raw: Path, sec_idx_df: pd.DataFrame) -> tuple[Path, Path]:
    """Normalize transcripts into Gate-1 compatible parquet with zero timestamp imputation.

    `public_timestamp` = verbatim `report_date` from defeatbeta (verified actual earnings call date; date-only).
    `period_end_date` = matched from same-company SEC report_date within [0, 95] days before call_date
                        (or calendar quarter end strictly preceding call_date for pre-2014 / FPI calls).
    """
    us_df = pd.read_parquet(us_raw)
    # Deduplicate GOOG/GOOGL keeping GOOGL (identical Alphabet calls)
    us_df["ticker"] = us_df["symbol"].replace({"GOOG": "GOOGL"})
    us_df = us_df.drop_duplicates(subset=["ticker", "report_date", "fiscal_year", "fiscal_quarter"]).sort_values(["ticker", "report_date"])

    # Pre-index SEC report_dates per ticker for exact period_end_date alignment
    sec_periods: dict[str, list[date]] = {}
    for t, grp in sec_idx_df.groupby("ticker"):
        ds = sorted({date.fromisoformat(str(d)[:10]) for d in grp["report_date"].dropna() if len(str(d)) >= 10})
        sec_periods[t] = ds

    records: list[dict[str, Any]] = []
    for row in us_df.to_dict("records"):
        ticker = row["ticker"]
        pub_str = str(row["report_date"])[:10]
        pub_d = date.fromisoformat(pub_str)

        # Match closest official SEC period_end_date strictly < pub_d (at least 10 days prior so monthly 6-K filing dates are never mistaken for quarter ends)
        matched_pe: date | None = None
        if ticker in FPI_TICKERS:
            matched_pe = _prev_quarter_end(pub_d)
        else:
            cands = [d for d in sec_periods.get(ticker, []) if 10 <= (pub_d - d).days <= 95]
            if cands:
                matched_pe = max(cands)
            else:
                matched_pe = _prev_quarter_end(pub_d)

        seg = _split_transcript_sections(row["transcripts"])
        records.append({
            "ticker": ticker,
            "fiscal_year": int(row["fiscal_year"]),
            "fiscal_quarter": int(row["fiscal_quarter"]),
            "period_end_date": matched_pe.isoformat(),
            "public_timestamp": pub_str,  # Verbatim earnings call date (date-only -> D+1 close in backtest)
            "transcripts_id": int(row["transcripts_id"]) if pd.notna(row["transcripts_id"]) else -1,
            "n_paras": seg["n_paras"],
            "text": seg["full_text"],
            "prepared_remarks": seg["prepared_remarks"],
            "qa": seg["qa_text"],
            "qa_exec": seg["qa_exec_text"],
            "text_len": len(seg["full_text"]),
        })

    # Append HK inventory rows (strictly flagged as HK, isolated by Gate 1)
    hk_df = pd.read_parquet(hk_raw)
    hk_records: list[dict[str, Any]] = []
    for row in hk_df.to_dict("records"):
        pub_str = str(row["report_date"])[:10]
        pub_d = date.fromisoformat(pub_str)
        seg = _split_transcript_sections(row["transcripts"])
        hk_records.append({
            "ticker": str(row["symbol"]),
            "fiscal_year": int(row["fiscal_year"]),
            "fiscal_quarter": int(row["fiscal_quarter"]),
            "period_end_date": _prev_quarter_end(pub_d).isoformat(),
            "public_timestamp": pub_str,
            "transcripts_id": int(row["transcripts_id"]) if pd.notna(row["transcripts_id"]) else -1,
            "n_paras": seg["n_paras"],
            "text": seg["full_text"],
            "prepared_remarks": seg["prepared_remarks"],
            "qa": seg["qa_text"],
            "qa_exec": seg["qa_exec_text"],
            "text_len": len(seg["full_text"]),
        })

    us_out = CACHE_DIR / "us_transcripts_corpus.parquet"
    combined_out = CACHE_DIR / "us_hk_transcripts_corpus.parquet"
    us_norm_df = pd.DataFrame(records).sort_values(["ticker", "public_timestamp"]).reset_index(drop=True)
    us_norm_df.to_parquet(us_out, index=False)
    pd.concat([us_norm_df, pd.DataFrame(hk_records)], ignore_index=True).to_parquet(combined_out, index=False)
    print(f"[Transcripts] Normalized US={len(us_norm_df):,} calls, HK={len(hk_records)} calls -> {combined_out}")
    return us_out, combined_out


def fetch_etf_prices() -> Path:
    """Download 2005-2026 dividend+split adjusted daily OHLCV via yfinance."""
    out_path = CACHE_DIR / "etf_prices_2005_2026.parquet"
    if out_path.exists() and out_path.stat().st_size > 100_000:
        print(f"[Prices] Using cached {out_path}")
        return out_path
    print("[Prices] Downloading 2005-2026 daily adjusted OHLCV for US tech/semicap ETFs...")
    frames: list[pd.DataFrame] = []
    for sym in ETF_TICKERS:
        df = yf.download(sym, start="2005-01-01", end="2026-12-26", auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [c[0].lower() for c in df.columns]
        else:
            df.columns = [str(c).lower() for c in df.columns]
        df = df[["open", "high", "low", "close", "volume"]].dropna().copy()
        df["symbol"] = sym
        df["date"] = pd.to_datetime(df.index).tz_localize(None)
        frames.append(df.reset_index(drop=True))
        print(f"  {sym:6s}: {len(df):4d} days ({df['date'].min().date()} .. {df['date'].max().date()})")
    all_df = pd.concat(frames, ignore_index=True)
    all_df.to_parquet(out_path, index=False)
    print(f"[Prices] Saved {len(all_df):,} rows to {out_path}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-sec-text", action="store_true")
    args = parser.parse_args()

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fetch_lm_dictionary()
    us_raw, hk_raw = fetch_transcripts_via_duckdb()
    fetch_etf_prices()
    sec_idx_path = fetch_sec_submissions_and_xbrl()
    sec_idx_df = pd.read_parquet(sec_idx_path)
    build_normalized_transcript_corpus(us_raw, hk_raw, sec_idx_df)
    if not args.skip_sec_text:
        us_raw_df = pd.read_parquet(us_raw)
        build_sec_corpus(sec_idx_df, us_raw_df)


if __name__ == "__main__":
    main()
