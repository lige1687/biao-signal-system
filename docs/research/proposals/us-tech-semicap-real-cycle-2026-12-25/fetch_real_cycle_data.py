#!/usr/bin/env python3
"""Fetch and audit real free data for the 4-Pillar Path-A US Tech & Semiconductor Real Cycle Study.

Sources (100% official, free, zero-API-key):
1. FRED official CSVs: BAA10Y (daily 1986+), DFII10 (daily 2003+), NFCI & NFCICREDIT (weekly 1971+),
   STLFSI4 (weekly 1993+), IPG3344S (monthly 1972+), A34SIS & A34SNO (monthly 1992+).
2. SEC EDGAR XBRL companyfacts for 16 US Semiconductor leaders + 6 Cloud Hyperscalers (reusing existing 18 cached JSONs + fetching ADI/MCHP/ON/MRVL).
3. Adjusted daily OHLCV (2001-2026) via yfinance for SOXX, SMH, XLK, QQQ, SPY.
"""
from __future__ import annotations

import gzip
import json
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

import pandas as pd
import yfinance as yf

CACHE_DIR = Path.home() / ".lei_signal_lab/cache/us_tech_semicap_real_cycle"
TONE_XBRL_DIR = Path.home() / ".lei_signal_lab/cache/us_tech_semicap_tone/sec_xbrl"
XBRL_DIR = CACHE_DIR / "sec_xbrl"
FRED_DIR = CACHE_DIR / "fred"
REPO_ROOT = Path(__file__).resolve().parents[4]
RAW_OUT_DIR = REPO_ROOT / "docs/experiments/raw/us-tech-semicap-real-cycle-2026-12-25"

SEC_USER_AGENT = "LeiSignalQuantResearch research-audit@leisignal.local"

FRED_SERIES: tuple[str, ...] = (
    "BAA10Y",      # Moody's Baa Corporate Bond Spread over 10Y Treasury (daily, 1986+)
    "DFII10",      # 10Y TIPS Real Yield (daily, 2003+)
    "NFCI",        # Chicago Fed National Financial Conditions Index (weekly, 1971+)
    "NFCICREDIT",  # Chicago Fed NFCI Credit Subindex (weekly, 1971+)
    "STLFSI4",     # St. Louis Fed Financial Stress Index (weekly, 1993+)
    "IPG3344S",    # Fed Industrial Production: Semiconductors & Electronic Components (monthly, 1972+)
    "A34SIS",      # Census M3: Computers & Electronic Products Inventories-to-Shipments Ratio (monthly, 1992+)
    "A34SNO",      # Census M3: Computers & Electronic Products New Orders (monthly, 1992+)
)

EXTRA_SEMICAP_CIKS: dict[str, list[str]] = {
    "ADI": ["0000006281"],   # Analog Devices
    "MCHP": ["0000827054"],  # Microchip Technology
    "ON": ["0001097864"],    # ON Semiconductor
    "MRVL": ["0001835632", "0001058057"],  # Marvell Technology Inc + predecessor Marvell Tech Group Ltd
}

ETF_TICKERS: tuple[str, ...] = ("SOXX", "SMH", "XLK", "QQQ", "SPY")


def fetch_fred() -> dict[str, Any]:
    FRED_DIR.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {}
    for sid in FRED_SERIES:
        out = FRED_DIR / f"{sid}.csv"
        if not out.exists() or out.stat().st_size < 1000:
            url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
            for attempt in range(4):
                try:
                    subprocess.run(
                        ["curl", "--http1.1", "-fsSL", "--max-time", "30", url, "-o", str(out)],
                        check=True,
                    )
                    if out.exists() and out.stat().st_size >= 500:
                        break
                except Exception:
                    if attempt == 3:
                        raise
                    time.sleep(2.0 * (attempt + 1))
            time.sleep(0.3)
        df = pd.read_csv(out)
        date_col, val_col = df.columns[0], df.columns[1]
        df[val_col] = pd.to_numeric(df[val_col], errors="coerce")
        valid = df.dropna(subset=[val_col])
        meta[sid] = {
            "total_rows": int(len(df)),
            "valid_rows": int(len(valid)),
            "missing_rows": int(len(df) - len(valid)),
            "first_valid": str(valid[date_col].iloc[0]),
            "last_valid": str(valid[date_col].iloc[-1]),
        }
        print(f"[FRED] {sid:11s}: {meta[sid]['valid_rows']:5d} valid rows ({meta[sid]['first_valid']} .. {meta[sid]['last_valid']})")
    return meta


def fetch_extra_xbrl() -> dict[str, Any]:
    XBRL_DIR.mkdir(parents=True, exist_ok=True)
    # Symlink or copy existing 18-firm XBRL files from tone cache (zero duplicate disk bloat via symlink!)
    for src in sorted(TONE_XBRL_DIR.glob("*_facts.json")):
        dst = XBRL_DIR / src.name
        if not dst.exists():
            dst.symlink_to(src)

    for ticker, ciks in EXTRA_SEMICAP_CIKS.items():
        for cik in ciks:
            dst = XBRL_DIR / f"{ticker}_{cik}_facts.json"
            if dst.exists() and dst.stat().st_size > 1000:
                continue
            url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
            print(f"[SEC XBRL] Downloading {ticker} CIK{cik}...")
            req = urllib.request.Request(
                url,
                headers={"User-Agent": SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                dst.write_bytes(raw)
            time.sleep(0.2)

    all_files = sorted(XBRL_DIR.glob("*_facts.json"))
    tickers = sorted({p.name.split("_")[0] for p in all_files})
    print(f"[SEC XBRL] Ready: {len(all_files)} files across {len(tickers)} issuers: {tickers}")
    return {"xbrl_file_count": len(all_files), "xbrl_tickers": tickers}


def fetch_long_etf_prices() -> dict[str, Any]:
    out = CACHE_DIR / "etf_prices_2001_2026.parquet"
    frames: list[pd.DataFrame] = []
    meta: dict[str, Any] = {}
    if out.exists() and out.stat().st_size > 200_000:
        all_df = pd.read_parquet(out)
        for sym, grp in all_df.groupby("symbol"):
            meta[str(sym)] = {
                "rows": int(len(grp)),
                "first": str(pd.to_datetime(grp["date"]).min().date()),
                "last": str(pd.to_datetime(grp["date"]).max().date()),
            }
        print(f"[Prices] Using cached {out}: {meta}")
        return meta

    for sym in ETF_TICKERS:
        df = yf.download(sym, start="2001-01-01", end="2026-12-26", auto_adjust=True, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [c[0].lower() for c in df.columns]
        else:
            df.columns = [str(c).lower() for c in df.columns]
        df = df[["open", "high", "low", "close", "volume"]].dropna().copy()
        df["symbol"] = sym
        df["date"] = pd.to_datetime(df.index).tz_localize(None)
        frames.append(df.reset_index(drop=True))
        meta[sym] = {
            "rows": int(len(df)),
            "first": str(df["date"].min().date()),
            "last": str(df["date"].max().date()),
        }
        print(f"[Prices] {sym:5s}: {meta[sym]['rows']:4d} days ({meta[sym]['first']} .. {meta[sym]['last']})")
    all_df = pd.concat(frames, ignore_index=True)
    all_df.to_parquet(out, index=False)
    return meta


def main() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    RAW_OUT_DIR.mkdir(parents=True, exist_ok=True)
    health = {
        "schema_version": "us-tech-semicap-real-cycle-gate1/1",
        "fred": fetch_fred(),
        "sec_xbrl": fetch_extra_xbrl(),
        "prices": fetch_long_etf_prices(),
    }
    out = RAW_OUT_DIR / "gate1_real_cycle_health.json"
    out.write_text(json.dumps(health, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] Saved Gate 1 health summary to {out}")


if __name__ == "__main__":
    main()
