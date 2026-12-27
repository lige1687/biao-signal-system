#!/usr/bin/env python3
"""Wave 3 Top 9: US Nasdaq Top-5 vs HK Tech Top-5 Primary-Source Net Shareholder Yield Audit.

Strict Methodology Boundary:
  This is strictly a 3-5Y primary-source valuation & expectation hygiene table
  comparing US Nasdaq-100 Top-5 (AAPL, MSFT, NVDA, GOOGL, META) vs Hang Seng Tech
  Top-5 (0700.HK, 9988.HK, 3690.HK, 1810.HK, 9618.HK).
  It makes ZERO return-prediction alpha claims and is NOT a short-term timing or buy/sell switch.

Primary Data Sources (100% cached locally under raw_cache/):
  1. US Top-5 + dual-listed BABA/JD annuals: SEC EDGAR official 10-K/10-Q/20-F XBRL
     companyfacts & submissions JSONs (pulled via lei-edgar / SEC data.sec.gov).
  2. HK Top-5 share counts & post-June-2024 treasury-share reform audit:
     136 official HKEX Monthly Returns (FF301 / Monthly Confirmation) PDFs (2020-12 to 2026-11)
     for 00700, 09988, 03690, 01810, plus SEC 20-F / HKEX Balance Sheet & Voluntary Share
     Repurchase/Cancellation announcements for secondary-listed 09618 (JD.com, Rule 19C exempt).
  3. HK Top-5 financial statements (FY2021-FY2025/FY2026 + 2026 Interim/Q3):
     Official HKEXnews Annual Reports, Interim Reports, and Q3 Results Announcements PDFs
     (cached via lei-filing hk and verified against extracted text).
  4. Official FX rates: Federal Reserve Board H.10 daily rates DEXCHUS (USD/CNY) & DEXHKUS (USD/HKD)
     via lei-alfred (ALFRED/FRED).
  5. Market prices: Split-consistent fiscal-period-end daily closes & 2026-12-24 closes
     (WeStock bfq unadjusted closes for HKEX + Yahoo exact daily closes for US & FY2021 non-Dec ends).

Outputs (written under this directory):
  - tech_payout_table.json
  - tech_payout.duckdb
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
import pathlib
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = pathlib.Path(__file__).resolve().parent
RAW_DIR = BASE_DIR / "raw_cache"
SEC_DIR = RAW_DIR / "sec"
FF301_DIR = RAW_DIR / "hkex_ff301"
HKREP_DIR = RAW_DIR / "hkex_reports"
FX_DIR = RAW_DIR / "fx"
PRICE_DIR = RAW_DIR / "prices"

AS_OF_DATE = "2026-12-25"
LATEST_PRICE_DATE = "2026-12-24"
DUCKDB_BIN = "/opt/homebrew/bin/duckdb"

# ---------------------------------------------------------------------------
# 1. FX & Price Loaders (Official FRED H.10 + Verified Closing Prices)
# ---------------------------------------------------------------------------


def load_fx_series() -> Dict[str, List[Tuple[str, float]]]:
    """Load Federal Reserve H.10 daily USD/CNY (DEXCHUS) and USD/HKD (DEXHKUS)."""
    fx: Dict[str, List[Tuple[str, float]]] = {}
    for series in ("DEXCHUS", "DEXHKUS"):
        raw = json.loads((FX_DIR / f"{series}.json").read_text())
        rows = []
        for r in raw.get("rows", []):
            val = r.get("value")
            if val is not None and val != ".":
                rows.append((r["date"], float(val)))
        rows.sort(key=lambda x: x[0])
        fx[series] = rows
    return fx


def lookup_fx(fx_series: Dict[str, List[Tuple[str, float]]], target_date: str) -> Dict[str, Any]:
    """Return latest H.10 FX observation on or prior to target_date."""
    res: Dict[str, Any] = {}
    for key, name in (("DEXCHUS", "usd_cny"), ("DEXHKUS", "usd_hkd")):
        rows = fx_series[key]
        chosen = None
        for d, v in rows:
            if d <= target_date:
                chosen = (d, v)
            else:
                break
        if chosen is None:
            chosen = rows[0]
        res[name] = chosen[1]
        res[f"{name}_date"] = chosen[0]
    res["hkd_cny"] = res["usd_cny"] / res["usd_hkd"]
    return res


def avg_fx(fx_series: Dict[str, List[Tuple[str, float]]], start_date: str, end_date: str) -> Dict[str, float]:
    """Compute average H.10 FX rate over [start_date, end_date]."""
    out = {}
    for key, name in (("DEXCHUS", "usd_cny"), ("DEXHKUS", "usd_hkd")):
        vals = [v for d, v in fx_series[key] if start_date <= d <= end_date]
        out[name] = sum(vals) / len(vals)
    out["hkd_cny"] = out["usd_cny"] / out["usd_hkd"]
    return out


def load_prices() -> Tuple[Dict[str, Dict[str, Dict[str, Any]]], Dict[str, Dict[str, float]]]:
    """Load exact daily FY-end closes (Yahoo) and WeStock unadjusted monthly closes (bfq)."""
    yahoo_fy = json.loads((PRICE_DIR / "resolved_fy_prices.json").read_text())
    westock_bfq: Dict[str, Dict[str, float]] = {}
    for line in (PRICE_DIR / "monthly_bfq_85.md").read_text().splitlines():
        if line.startswith("| us") or line.startswith("| hk"):
            parts = [p.strip() for p in line.strip("|").split("|")]
            sym, d, close = parts[0], parts[1], float(parts[3])
            westock_bfq.setdefault(sym, {})[d] = close
    return yahoo_fy, westock_bfq


def get_price(
    ticker: str,
    target_date: str,
    yahoo_fy: Dict[str, Dict[str, Dict[str, Any]]],
    westock_bfq: Dict[str, Dict[str, float]],
) -> Tuple[str, float, str]:
    """Return (actual_price_date, close_price, source_label) with strict split/spinoff hygiene.

    Rules:
      - For HK tickers on/after 2021-12-31, prefer WeStock unadjusted bfq close because Yahoo
        retroactively discounts 0700.HK pre-2023 closes for Tencent's in-kind JD/Meituan spin-offs.
      - For HK ticker 9988.HK on 2021-03-31 (prior to WeStock 5Y window), use Yahoo exact daily close.
      - For US tickers, use Yahoo split-adjusted exact daily trading close on/prior to fiscal period end
        (verified identical to WeStock on 2026-12-24 to the cent and free of pre-split/post-split mixups).
    """
    if ticker.endswith(".HK"):
        ws_sym = "hk" + ticker.split(".")[0].zfill(5)
        ws_map = westock_bfq.get(ws_sym, {})
        if target_date >= "2021-12-31" and ws_map:
            # Find latest date in the same YYYY-MM <= target_date
            ym = target_date[:7]
            cands = sorted(d for d in ws_map if d[:7] == ym and d <= target_date)
            if cands:
                d = cands[-1]
                return d, ws_map[d], "WeStock_bfq_unadjusted"
        y = yahoo_fy[ticker][target_date]
        return y["price_date"], float(y["close"]), "Yahoo_exact_daily"
    else:
        y = yahoo_fy[ticker][target_date]
        return y["price_date"], float(y["close"]), "Yahoo_split_adj_daily"


# ---------------------------------------------------------------------------
# 2. HKEX Monthly Return (FF301) Parser (136 Primary PDFs, 2020-12 to 2026-11)
# ---------------------------------------------------------------------------


def parse_all_hkex_ff301() -> List[Dict[str, Any]]:
    """Parse all 136 downloaded HKEX Monthly Return (FF301 / Confirmation) PDFs deterministically."""
    man = json.loads((FF301_DIR / "manifest.json").read_text())
    months = {
        "january": "01", "february": "02", "march": "03", "april": "04",
        "may": "05", "june": "06", "july": "07", "august": "08",
        "september": "09", "october": "10", "november": "11", "december": "12",
    }
    parsed: List[Dict[str, Any]] = []
    for item in sorted(man, key=lambda x: (x["code"], x["filing_date"])):
        txt = subprocess.check_output(["pdftotext", "-layout", item["path"], "-"]).decode("utf-8", "replace")
        lines = txt.splitlines()
        code = item["code"]
        m_title = re.search(r"(?:for the month ended|for)\s+(?:\d{1,2}\s+)?([A-Za-z]+\s+\d{4})", item["title"], re.I)
        period_label = m_title.group(1) if m_title else item["filing_date"][:7]
        period_ym = item["filing_date"][:7]
        m_ym = re.search(
            r"(january|february|march|april|may|june|july|august|september|october|november|december)\s+(20\d\d)",
            period_label,
            re.I,
        )
        if m_ym:
            period_ym = f"{m_ym.group(2)}-{months[m_ym.group(1).lower()]}"

        if "Monthly Confirmation on Movements in Securities" in txt:
            fmt = "F3_2026_CONFIRMATION"
        elif "II. Movements in Issued Shares and/or Treasury Shares" in txt or "Number of issued shares (excluding treasury shares)" in txt:
            fmt = "F2_POST_JUN2024"
        elif "II. Movements in Issued Share Capital" in txt:
            fmt = "F0_2019_FORM"
        else:
            fmt = "F1_PRE_JUN2024"

        classes: List[Dict[str, Any]] = []
        if fmt == "F3_2026_CONFIRMATION":
            in_sec_b = False
            cur_class = "Ordinary"
            for ln in lines:
                if "A. Authorised" in ln or re.match(r"\s*[CD]\.\s+", ln):
                    in_sec_b = False
                if re.search(r"^\s*(?:00700|09988|03690|01810|N/A)\s*\|", ln):
                    cur_class = ln.strip()
                if "B. Issued shares" in ln:
                    in_sec_b = True
                    continue
                if in_sec_b and "Closing balance" in ln:
                    nums = re.findall(r"\b\d{1,3}(?:,\d{3})+\b|\b0\b", ln)
                    vals = [int(n.replace(",", "")) for n in nums]
                    if len(vals) >= 3:
                        classes.append({"class": cur_class, "excl_treasury": vals[0], "treasury": vals[1], "total": vals[2]})
                    elif len(vals) == 2:
                        classes.append({"class": cur_class, "excl_treasury": vals[0], "treasury": 0, "total": vals[1]})
        elif fmt == "F2_POST_JUN2024":
            sec2 = re.split(r"III\.\s+Details of Movements", txt)[0]
            if "II. Movements in Issued Shares" in sec2:
                sec2 = sec2.split("II. Movements in Issued Shares", 1)[1]
            cur_class = "Ordinary"
            for ln in sec2.splitlines():
                m_cl = re.search(r"Type of shares\s+([A-Za-z0-9 ]+?)(?:\s{2,}|Listed|$)", ln)
                if m_cl:
                    cur_class = m_cl.group(1).strip()
                if "Balance at close of the month" in ln:
                    nums = re.findall(r"\b\d{1,3}(?:,\d{3})+\b|\b0\b", ln)
                    vals = [int(n.replace(",", "")) for n in nums]
                    if len(vals) >= 3:
                        classes.append({"class": cur_class, "excl_treasury": vals[0], "treasury": vals[1], "total": vals[2]})
                    elif len(vals) == 1:
                        classes.append({"class": cur_class, "excl_treasury": vals[0], "treasury": 0, "total": vals[0]})
        elif fmt == "F0_2019_FORM":
            sec2 = re.split(r"III\.\s+Details of Movements", txt)[0]
            sec2 = sec2.split("II. Movements in Issued Share Capital", 1)[1]
            sec2_flat = re.sub(r"Balance at close of\s*(?:the\s*)?\n\s*(?:the\s+)?month", "BALANCE_END_MONTH", sec2)
            for ln in sec2_flat.splitlines():
                if "BALANCE_END_MONTH" in ln:
                    nums = re.findall(r"\b\d{1,3}(?:,\d{3})+\b", ln)
                    for idx, n in enumerate(nums):
                        v = int(n.replace(",", ""))
                        classes.append({"class": f"Class_{idx + 1}", "excl_treasury": v, "treasury": 0, "total": v})
        else:
            sec2 = re.split(r"III\.\s+Details of Movements", txt)[0]
            if "II. Movements in Issued Shares" in sec2:
                sec2 = sec2.split("II. Movements in Issued Shares", 1)[1]
            for ln in sec2.splitlines():
                if "Balance at close of the month" in ln:
                    nums = re.findall(r"\b\d{1,3}(?:,\d{3})+\b", ln)
                    for idx, n in enumerate(nums):
                        v = int(n.replace(",", ""))
                        classes.append({"class": f"Class_{idx + 1}", "excl_treasury": v, "treasury": 0, "total": v})

        excl_tr = sum(c["excl_treasury"] for c in classes)
        tr = sum(c["treasury"] for c in classes)
        tot = sum(c["total"] for c in classes)
        assert excl_tr > 0 and excl_tr + tr == tot, f"FF301 parse failure for {code} {period_ym}: {classes}"

        # Detect pending cancellation shares in Section III(E) / remarks
        pending_cancel_shares = 0
        m_pend = re.search(
            r"Repurchases?\s+of\s+a\s+total\s+of\s+([\d,]+)\s+.*?not\s+yet\s+cancelled",
            txt,
            re.I | re.S,
        )
        if m_pend:
            pending_cancel_shares = int(m_pend.group(1).replace(",", ""))

        parsed.append({
            "hkex_code": code,
            "ticker": f"{code[1:]}.HK",
            "period_ym": period_ym,
            "filing_date": item["filing_date"],
            "form_format": fmt,
            "issued_excl_treasury": excl_tr,
            "treasury_shares": tr,
            "total_issued": tot,
            "pending_cancellation_shares": pending_cancel_shares,
            "n_classes": len(classes),
            "source_url": item["url"],
            "title": item["title"],
        })
    return parsed


# ---------------------------------------------------------------------------
# 3. SEC EDGAR Primary XBRL Extractor (US Top-5: AAPL, MSFT, NVDA, GOOGL, META)
# ---------------------------------------------------------------------------


def _sec_filing_meta(subs: Dict[str, Any], accn: str) -> Dict[str, str]:
    rec = subs["filings"]["recent"]
    cik_int = int(subs["cik"])
    for i, a in enumerate(rec["accessionNumber"]):
        if a == accn:
            doc = rec["primaryDocument"][i]
            return {
                "form": rec["form"][i],
                "filing_date": rec["filingDate"][i],
                "report_date": rec["reportDate"][i],
                "accession": accn,
                "url": f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{accn.replace('-', '')}/{doc}",
            }
    return {
        "form": "",
        "filing_date": "",
        "report_date": "",
        "accession": accn,
        "url": f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{accn.replace('-', '')}/",
    }


def _get_dur(
    gaap: Dict[str, Any],
    tags: List[str],
    unit: str,
    end_date: str,
    forms: Tuple[str, ...],
    min_days: int,
    max_days: int,
    start_prefix: Optional[str] = None,
) -> Optional[Tuple[float, str, str, str]]:
    """Return (value, filed_date, accn, tag) for exact SEC XBRL duration fact."""
    cands = []
    for prio, tag in enumerate(tags):
        if tag not in gaap or unit not in gaap[tag].get("units", {}):
            continue
        for r in gaap[tag]["units"][unit]:
            if r.get("form") not in forms:
                continue
            st, en = r.get("start"), r.get("end")
            if not st or en != end_date:
                continue
            if start_prefix and not st.startswith(start_prefix):
                continue
            days = (dt.date.fromisoformat(en) - dt.date.fromisoformat(st)).days
            if not (min_days <= days <= max_days):
                continue
            cands.append((r.get("filed", ""), -prio, float(r["val"]), r.get("accn", ""), tag))
    if not cands:
        return None
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best = cands[0]
    return best[2], best[0], best[3], best[4]


def _get_inst(
    facts_root: Dict[str, Any],
    ns_tags: List[Tuple[str, str]],
    unit: str,
    end_date: str,
    forms: Tuple[str, ...],
) -> Optional[Tuple[float, str, str, str]]:
    """Return (value, filed_date, accn, tag) for exact SEC XBRL instant fact."""
    cands = []
    for prio, (ns, tag) in enumerate(ns_tags):
        dct = facts_root.get(ns, {})
        if tag not in dct or unit not in dct[tag].get("units", {}):
            continue
        for r in dct[tag]["units"][unit]:
            if r.get("form") not in forms:
                continue
            if r.get("end") != end_date:
                continue
            cands.append((r.get("filed", ""), -prio, float(r["val"]), r.get("accn", ""), f"{ns}:{tag}"))
    if not cands:
        return None
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best = cands[0]
    return best[2], best[0], best[3], best[4]


# Exact verified SEC Balance Sheet / Cover-Page Multi-Class Shares (in millions, post-split consistent)
# Used ONLY where multi-class issuers (META Class A+B, GOOGL 2020 pre-20:1 split) or NVDA pre-10:1 split
# / Q3 FY27 cover page require class aggregation or split-consistent normalization.
# Every value was verified directly from SEC 10-K/10-Q Balance Sheets & Cover Pages.
US_ENDING_SHARES_M_VERIFIED: Dict[str, Dict[str, float]] = {
    # NVDA normalized to post-4:1 (Jul 2021) & post-10:1 (Jun 2024) basis (shares in millions)
    "NVDA": {
        "2020-01-26": 24480.0,  # 612M * 40
        "2021-01-31": 24790.0,  # 2,479M * 10 (FY22 10-K BS)
        "2022-01-30": 25060.0,  # 2,506M * 10 (FY23 10-K BS)
        "2023-01-29": 24660.0,  # 2,466M * 10 (FY24 10-K BS)
        "2024-01-28": 24643.0,  # FY25 10-K BS post-10:1
        "2025-01-26": 24477.0,  # FY26 10-K BS
        "2025-10-26": 24300.0,  # Q3 FY26 10-Q Cover Page (24.3B as of Nov 14, 2025)
        "2026-01-25": 24304.0,  # FY26 10-K BS
        "2026-10-25": 24000.0,  # Q3 FY27 10-Q Cover Page (24.0B as of Dec 7, 2026)
    },
    # GOOGL total Class A + Class B + Class C normalized to post-20:1 split (Jul 2022) basis (millions)
    "GOOGL": {
        "2020-12-31": 13504.44,  # 675,222K * 20 (FY21 10-K BS)
        "2021-12-31": 13242.0,   # FY22 10-K BS post-20:1
        "2022-12-31": 12849.0,   # FY23 10-K BS
        "2023-12-31": 12460.0,   # FY24 10-K BS
        "2024-12-31": 12211.0,   # FY25 10-K BS
        "2025-09-30": 12077.0,   # Q3 2025 10-Q BS (Class A 5,818 + B 842 + C 5,417)
        "2025-12-31": 12088.0,   # FY25 10-K BS
        "2026-09-30": 12294.0,   # Q3 2026 10-Q BS (Class A 5,888 + B 828 + C 5,578)
    },
    # META total Class A + Class B from 10-K Balance Sheets & Q3 10-Q Cover Pages (millions)
    "META": {
        "2020-12-31": 2849.0,    # 2,406M Class A + 443M Class B (FY21 10-K BS)
        "2021-12-31": 2741.0,    # 2,328M Class A + 413M Class B (FY22 10-K BS)
        "2022-12-31": 2614.0,    # 2,247M Class A + 367M Class B (FY23 10-K BS)
        "2023-12-31": 2561.0,    # 2,211M Class A + 350M Class B (FY24 10-K BS)
        "2024-12-31": 2534.0,    # 2,190M Class A + 344M Class B (FY25 10-K BS)
        "2025-09-30": 2520.53,   # 2,177.89M Class A + 342.64M Class B (Q3 2025 10-Q Cover Page)
        "2025-12-31": 2530.0,    # 2,187M Class A + 343M Class B (FY25 10-K BS)
        "2026-09-30": 2556.24,   # 2,214.47M Class A + 341.77M Class B (Q3 2026 10-Q Cover Page Oct 16, 2026)
    },
    # MSFT Q1 FY26 (2025-09-30) exact ending shares from Q1 FY26 10-Q BS
    "MSFT": {
        "2025-09-30": 7434.0,
    },
}

# Verified GOOGL 2020-2021 post-20:1 split diluted shares (Note 12 of 2022 10-K: Class A+B diluted + Class C diluted)
# Cross-check 2022: 6,881 + 6,278 = 13,159M (exact match to SEC XBRL WeightedAverageNumberOfDilutedSharesOutstanding!)
US_DILUTED_SHARES_M_FALLBACK: Dict[Tuple[str, str], float] = {
    ("GOOGL", "2020-12-31"): 13741.0,  # 6,922 + 6,819
    ("GOOGL", "2021-12-31"): 13553.0,  # 6,915 + 6,638
}

# Verified Balance-Sheet overrides ONLY where XBRL split a single line into new tags in 2026
# (e.g., NVDA Q3 FY27 split Marketable Securities into Marketable Debt $24,423M + Marketable Equity $44,219M,
# and GOOGL 9M 2026 issued $42,870M common + $19,063M mandatory convertible preferred stock = $61,933M).
US_BS_CF_SUPPLEMENT_M: Dict[Tuple[str, str], Dict[str, float]] = {
    # NVDA Q3 FY27 BS (filed 2026-12-09): Cash $29,089M + Mkt Debt $24,423M + Mkt Equity $44,219M = $97,731M
    ("NVDA", "2026-10-25"): {"cash_and_mkt_sec_m": 29089.0 + 24423.0 + 44219.0, "total_debt_m": 32371.0},
    ("NVDA", "2026-01-25"): {"cash_and_mkt_sec_m": 10605.0 + 39065.0 + 12886.0, "total_debt_m": 999.0 + 7469.0},
    # GOOGL 9M 2026 Cash Flow (filed 2026-10-29): $42,870M common + $19,063M mandatory convertible pref issuance
    # + $17,424M net RSU tax withholding (FY25=$14,167M, 9M25=$9,001M -> TTM=$22,590M)
    ("GOOGL", "2026-09-30"): {
        "external_equity_issuance_m": 42870.0 + 19063.0,
        "rsu_tax_withholding_m": 14167.0 - 9001.0 + 17424.0,
    },
    ("GOOGL", "2025-12-31"): {"rsu_tax_withholding_m": 14167.0},
    ("GOOGL", "2024-12-31"): {"rsu_tax_withholding_m": 12190.0},
    ("GOOGL", "2023-12-31"): {"rsu_tax_withholding_m": 9837.0},
    # META 2020-12-31 Total Debt = $0 (first debt issued Aug 2022)
    ("META", "2020-12-31"): {"total_debt_m": 0.0},
    ("META", "2021-12-31"): {"total_debt_m": 0.0},
    # Prior-year same-quarter exact BS cash & debt (strict 12M YoY comparison for 2026_TTM)
    ("MSFT", "2025-09-30"): {"cash_and_mkt_sec_m": 102012.0, "total_debt_m": 7832.0 + 35376.0},
    ("NVDA", "2025-10-26"): {"cash_and_mkt_sec_m": 11486.0 + 49122.0, "total_debt_m": 999.0 + 7468.0},
    ("GOOGL", "2025-09-30"): {"cash_and_mkt_sec_m": 98496.0, "total_debt_m": 21607.0},
    ("META", "2025-09-30"): {"cash_and_mkt_sec_m": 10187.0 + 34261.0, "total_debt_m": 28834.0},
    # META Q3 2026 BS: Current LTD $2,750M (XBRL LongTermDebtCurrent) + Non-current LTD $80,922M = $83,672M
    ("META", "2026-09-30"): {"total_debt_m": 2750.0 + 80922.0},
}


def build_us5_records(
    fx_series: Dict[str, List[Tuple[str, float]]],
    yahoo_fy: Dict[str, Dict[str, Dict[str, Any]]],
    westock_bfq: Dict[str, Dict[str, float]],
) -> List[Dict[str, Any]]:
    """Build all annual (FY2021-FY2025/26) + latest 2026 TTM records for US Top-5 directly from SEC XBRL."""
    specs = {
        "AAPL": {
            "name": "Apple Inc.",
            "annual_ends": [
                ("FY2021", "2021-09-25"), ("FY2022", "2022-09-24"), ("FY2023", "2023-09-30"),
                ("FY2024", "2024-09-28"), ("FY2025", "2025-09-27"), ("FY2026", "2026-09-26"),
            ],
            "prev_end_2020": "2020-09-26",
            "ttm_mode": "ANNUAL_IS_TTM",  # FY2026 ended 2026-09-26, filed 2026-11-03!
            "include_noncurrent_mkt_sec": True,  # Apple explicitly manages $80B+ non-current marketable bonds as Net Cash
        },
        "MSFT": {
            "name": "Microsoft Corporation",
            "annual_ends": [
                ("FY2021", "2021-06-30"), ("FY2022", "2022-06-30"), ("FY2023", "2023-06-30"),
                ("FY2024", "2024-06-30"), ("FY2025", "2025-06-30"), ("FY2026", "2026-06-30"),
            ],
            "prev_end_2020": "2020-06-30",
            "ttm_mode": "Q_ADD_SUB",
            "ttm_cfg": ("2026-06-30", "2026-07", "2026-09-30", "2025-07", "2025-09-30", 80, 100),
            "include_noncurrent_mkt_sec": False,
        },
        "NVDA": {
            "name": "NVIDIA Corporation",
            "annual_ends": [
                ("FY2021", "2021-01-31"), ("FY2022", "2022-01-30"), ("FY2023", "2023-01-29"),
                ("FY2024", "2024-01-28"), ("FY2025", "2025-01-26"), ("FY2026", "2026-01-25"),
            ],
            "prev_end_2020": "2020-01-26",
            "ttm_mode": "Q_ADD_SUB",
            "ttm_cfg": ("2026-01-25", "2026-01", "2026-10-25", "2025-01", "2025-10-26", 250, 290),
            "include_noncurrent_mkt_sec": False,
        },
        "GOOGL": {
            "name": "Alphabet Inc.",
            "annual_ends": [
                ("FY2021", "2021-12-31"), ("FY2022", "2022-12-31"), ("FY2023", "2023-12-31"),
                ("FY2024", "2024-12-31"), ("FY2025", "2025-12-31"),
            ],
            "prev_end_2020": "2020-12-31",
            "ttm_mode": "Q_ADD_SUB",
            "ttm_cfg": ("2025-12-31", "2026-01", "2026-09-30", "2025-01", "2025-09-30", 250, 290),
            "include_noncurrent_mkt_sec": False,
        },
        "META": {
            "name": "Meta Platforms, Inc.",
            "annual_ends": [
                ("FY2021", "2021-12-31"), ("FY2022", "2022-12-31"), ("FY2023", "2023-12-31"),
                ("FY2024", "2024-12-31"), ("FY2025", "2025-12-31"),
            ],
            "prev_end_2020": "2020-12-31",
            "ttm_mode": "Q_ADD_SUB",
            "ttm_cfg": ("2025-12-31", "2026-01", "2026-09-30", "2025-01", "2025-09-30", 250, 290),
            "include_noncurrent_mkt_sec": False,
        },
    }

    all_records: List[Dict[str, Any]] = []

    for sym, cfg in specs.items():
        facts = json.loads((SEC_DIR / f"{sym}_facts.json").read_text())["facts"]
        subs = json.loads((SEC_DIR / f"{sym}_subs.json").read_text())
        gaap = facts["us-gaap"]

        def get_bs_cash_debt_shares(end_date: str, forms: Tuple[str, ...]) -> Dict[str, Any]:
            supp = US_BS_CF_SUPPLEMENT_M.get((sym, end_date), {})
            # Cash + Marketable Securities (in USD millions)
            if "cash_and_mkt_sec_m" in supp:
                cash_m = supp["cash_and_mkt_sec_m"]
            else:
                # Prefer combined current tag when available, else Cash + Current Marketable / ST Inv
                comb = _get_inst(facts, [("us-gaap", "CashCashEquivalentsAndShortTermInvestments")], "USD", end_date, forms)
                if comb:
                    cash_m = comb[0] / 1e6
                else:
                    c1 = _get_inst(facts, [("us-gaap", "CashAndCashEquivalentsAtCarryingValue")], "USD", end_date, forms)
                    c2 = _get_inst(
                        facts,
                        [
                            ("us-gaap", "MarketableSecuritiesCurrent"),
                            ("us-gaap", "ShortTermInvestments"),
                            ("us-gaap", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"),
                        ],
                        "USD",
                        end_date,
                        forms,
                    )
                    cash_m = ((c1[0] if c1 else 0.0) + (c2[0] if c2 else 0.0)) / 1e6
                if cfg["include_noncurrent_mkt_sec"]:
                    nc = _get_inst(facts, [("us-gaap", "MarketableSecuritiesNoncurrent")], "USD", end_date, forms)
                    cash_m += (nc[0] / 1e6) if nc else 0.0

            # Total Financial Debt (in USD millions): CP + ST Borrowings + Current LTD + Non-current LTD
            if "total_debt_m" in supp:
                debt_m = supp["total_debt_m"]
            else:
                cp = _get_inst(facts, [("us-gaap", "CommercialPaper")], "USD", end_date, forms)
                st_b = _get_inst(facts, [("us-gaap", "ShortTermBorrowings")], "USD", end_date, forms)
                ltd_c = _get_inst(facts, [("us-gaap", "LongTermDebtCurrent"), ("us-gaap", "DebtCurrent")], "USD", end_date, forms)
                ltd_nc = _get_inst(facts, [("us-gaap", "LongTermDebtNoncurrent")], "USD", end_date, forms)
                ltd_tot = _get_inst(facts, [("us-gaap", "LongTermDebt")], "USD", end_date, forms)
                cp_v = (cp[0] / 1e6) if cp else 0.0
                if ltd_nc is not None:
                    debt_m = cp_v + ((ltd_c[0] / 1e6) if ltd_c else 0.0) + (ltd_nc[0] / 1e6)
                    # Add ShortTermBorrowings only if separate from CP/LongTermDebtCurrent
                    if st_b and not cp and not ltd_c:
                        debt_m += st_b[0] / 1e6
                elif ltd_tot is not None:
                    debt_m = cp_v + (ltd_tot[0] / 1e6)
                else:
                    debt_m = cp_v + ((st_b[0] / 1e6) if st_b else 0.0) + ((ltd_c[0] / 1e6) if ltd_c else 0.0)

            # Ending shares (millions, post-split consistent)
            if sym in US_ENDING_SHARES_M_VERIFIED and end_date in US_ENDING_SHARES_M_VERIFIED[sym]:
                end_sh_m = US_ENDING_SHARES_M_VERIFIED[sym][end_date]
            else:
                sh = _get_inst(facts, [("us-gaap", "CommonStockSharesOutstanding")], "shares", end_date, forms)
                assert sh is not None, f"Missing ending shares for {sym} {end_date}"
                end_sh_m = sh[0] / 1e6

            return {"cash_and_mkt_sec_m": cash_m, "total_debt_m": debt_m, "net_cash_m": cash_m - debt_m, "ending_shares_m": end_sh_m}

        # Baseline 2020 BS for FY2021 YoY changes
        prev_bs = get_bs_cash_debt_shares(cfg["prev_end_2020"], ("10-K",))
        prev_dil_sh_m = US_DILUTED_SHARES_M_FALLBACK.get((sym, cfg["prev_end_2020"]))
        dil_2020 = _get_dur(gaap, ["WeightedAverageNumberOfDilutedSharesOutstanding"], "shares", cfg["prev_end_2020"], ("10-K",), 330, 385)
        if dil_2020:
            v = dil_2020[0] / 1e6
            if sym == "NVDA" and v < 5000:
                v *= 10.0
            if sym == "GOOGL" and v < 2000:
                v *= 20.0
            prev_dil_sh_m = v

        annual_cache: Dict[str, Dict[str, Any]] = {}

        for plabel, end_date in cfg["annual_ends"]:
            div = _get_dur(gaap, ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "PaymentsOfOrdinaryDividends"], "USD", end_date, ("10-K",), 330, 385)
            rep = _get_dur(gaap, ["PaymentsForRepurchaseOfCommonStock"], "USD", end_date, ("10-K",), 330, 385)
            rsu = _get_dur(gaap, ["PaymentsRelatedToTaxWithholdingForShareBasedCompensation"], "USD", end_date, ("10-K",), 330, 385)
            sbc = _get_dur(gaap, ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"], "USD", end_date, ("10-K",), 330, 385)
            ni = _get_dur(gaap, ["NetIncomeLoss"], "USD", end_date, ("10-K",), 330, 385)
            dil = _get_dur(gaap, ["WeightedAverageNumberOfDilutedSharesOutstanding"], "shares", end_date, ("10-K",), 330, 385)
            assert sbc and ni, f"Missing core annual facts for {sym} {end_date}"
            if dil is None:
                assert (sym, end_date) in US_DILUTED_SHARES_M_FALLBACK, f"Missing diluted shares for {sym} {end_date}"
                dil_m = US_DILUTED_SHARES_M_FALLBACK[(sym, end_date)]
            else:
                dil_m = dil[0] / 1e6
                if sym == "NVDA" and dil_m < 5000:
                    dil_m *= 10.0
                if sym == "GOOGL" and dil_m < 2000:
                    dil_m *= 20.0

            # Match original 10-K whose reportDate == end_date (falling back to earliest 10-K fact in XBRL if older than recent-1000 window)
            meta = _sec_filing_meta(subs, ni[2])
            rec_subs = subs["filings"]["recent"]
            matched_sub = False
            for i in range(len(rec_subs["form"])):
                if rec_subs["form"][i] == "10-K" and rec_subs["reportDate"][i] == end_date:
                    meta = _sec_filing_meta(subs, rec_subs["accessionNumber"][i])
                    matched_sub = True
                    break
            if not matched_sub or not meta["filing_date"]:
                # Pull earliest 10-K fact matching end_date directly from XBRL facts (original annual 10-K filing)
                orig_10k = sorted(
                    (
                        (r["filed"], r["accn"])
                        for r in gaap["NetIncomeLoss"]["units"]["USD"]
                        if r.get("form") == "10-K" and r.get("end") == end_date and r.get("start")
                        and 330 <= (dt.date.fromisoformat(r["end"]) - dt.date.fromisoformat(r["start"])).days <= 385
                    )
                )
                if orig_10k:
                    orig_filed, orig_accn = orig_10k[0]
                    cik_int = int(subs["cik"])
                    meta = {
                        "form": "10-K",
                        "filing_date": orig_filed,
                        "report_date": end_date,
                        "accession": orig_accn,
                        "url": f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{orig_accn.replace('-', '')}/",
                    }

            bs = get_bs_cash_debt_shares(end_date, ("10-K",))
            supp = US_BS_CF_SUPPLEMENT_M.get((sym, end_date), {})
            div_m = (div[0] / 1e6) if div else 0.0
            rep_m = (rep[0] / 1e6) if rep else 0.0
            sbc_m = sbc[0] / 1e6
            ni_m = ni[0] / 1e6
            rsu_m = supp.get("rsu_tax_withholding_m", (rsu[0] / 1e6) if rsu else 0.0)
            ext_eq_m = supp.get("external_equity_issuance_m", 0.0)

            price_date, close_px, px_src = get_price(sym, end_date, yahoo_fy, westock_bfq)
            fx = lookup_fx(fx_series, price_date)

            rec = {
                "ticker": sym,
                "company_name": cfg["name"],
                "market": "US",
                "period_label": plabel,
                "period_type": "ANNUAL",
                "is_latest_ttm": False,
                "report_date": end_date,
                "filing_date": meta["filing_date"],
                "filing_form": meta["form"],
                "source_url": meta["url"],
                "reporting_ccy": "USD",
                "trading_ccy": "USD",
                "price_date": price_date,
                "close_price_trading_ccy": close_px,
                "price_source": px_src,
                "fx_usd_cny": fx["usd_cny"],
                "fx_usd_hkd": fx["usd_hkd"],
                "fx_date": fx["usd_cny_date"],
                "ending_shares_m": bs["ending_shares_m"],
                "prev_ending_shares_m": prev_bs["ending_shares_m"],
                "treasury_shares_hkex_m": 0.0,
                "treasury_shares_bs_gap_m": 0.0,
                "diluted_shares_m": dil_m,
                "prev_diluted_shares_m": prev_dil_sh_m,
                "net_income_native_m": ni_m,
                "dividends_native_m": div_m,
                "gross_buybacks_native_m": rep_m,
                "cancelled_buybacks_native_m": rep_m,  # US-5 retire repurchased shares directly (no HKEX treasury-share overhang)
                "sbc_native_m": sbc_m,
                "rsu_tax_withholding_native_m": rsu_m,
                "external_equity_issuance_native_m": ext_eq_m,
                "cash_and_investments_native_m": bs["cash_and_mkt_sec_m"],
                "total_debt_native_m": bs["total_debt_m"],
                "net_cash_native_m": bs["net_cash_m"],
                "prev_net_cash_native_m": prev_bs["net_cash_m"],
                "notes": "US SEC 10-K XBRL primary filing.",
            }
            annual_cache[end_date] = rec
            all_records.append(rec)
            prev_bs = bs
            prev_dil_sh_m = dil_m

        # Latest 2026 TTM record priced as of 2026-12-24 (as-of 2026-12-25 snapshot)
        px_date_ttm, close_px_ttm, px_src_ttm = get_price(sym, LATEST_PRICE_DATE, yahoo_fy, westock_bfq)
        fx_ttm = lookup_fx(fx_series, px_date_ttm)

        if cfg["ttm_mode"] == "ANNUAL_IS_TTM":
            base_rec = dict(annual_cache[cfg["annual_ends"][-1][1]])
            base_rec.update({
                "period_label": "2026_TTM",
                "period_type": "TTM",
                "is_latest_ttm": True,
                "price_date": px_date_ttm,
                "close_price_trading_ccy": close_px_ttm,
                "price_source": px_src_ttm,
                "fx_usd_cny": fx_ttm["usd_cny"],
                "fx_usd_hkd": fx_ttm["usd_hkd"],
                "fx_date": fx_ttm["usd_cny_date"],
                "notes": "FY2026 10-K ended 2026-09-26 (filed 2026-11-03) IS latest 12M TTM; priced at 2026-12-24 close.",
            })
            all_records.append(base_rec)
        else:
            fy_end, s26, e26, s25, e25, dmin, dmax = cfg["ttm_cfg"]
            fy_rec = annual_cache[fy_end]

            def ttm_flow(tags: List[str], fy_val_m: float) -> Tuple[float, str]:
                r26 = _get_dur(gaap, tags, "USD", e26, ("10-Q",), dmin, dmax, start_prefix=s26)
                r25 = _get_dur(gaap, tags, "USD", e25, ("10-Q",), dmin, dmax, start_prefix=s25)
                v26 = (r26[0] / 1e6) if r26 else 0.0
                v25 = (r25[0] / 1e6) if r25 else 0.0
                accn = r26[2] if r26 else ""
                return fy_val_m - v25 + v26, accn

            div_ttm, _ = ttm_flow(["PaymentsOfOrdinaryDividends", "PaymentsOfDividendsCommonStock", "PaymentsOfDividends"], fy_rec["dividends_native_m"])
            rep_ttm, _ = ttm_flow(["PaymentsForRepurchaseOfCommonStock"], fy_rec["gross_buybacks_native_m"])
            sbc_ttm, _ = ttm_flow(["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"], fy_rec["sbc_native_m"])
            ni_ttm, accn_q = ttm_flow(["NetIncomeLoss"], fy_rec["net_income_native_m"])
            rsu_ttm, _ = ttm_flow(["PaymentsRelatedToTaxWithholdingForShareBasedCompensation"], fy_rec["rsu_tax_withholding_native_m"])
            supp_q = US_BS_CF_SUPPLEMENT_M.get((sym, e26), {})
            if "rsu_tax_withholding_m" in supp_q:
                rsu_ttm = supp_q["rsu_tax_withholding_m"]
            ext_eq_ttm = supp_q.get("external_equity_issuance_m", 0.0)

            meta_q = _sec_filing_meta(subs, accn_q)
            bs_q = get_bs_cash_debt_shares(e26, ("10-Q",))
            # Strict 12-month prior-year same-quarter comparison for YoY Net Cash & Ending Share Count!
            bs_prev_q = get_bs_cash_debt_shares(e25, ("10-Q",))
            prev_nc_ttm = bs_prev_q["net_cash_m"]
            prev_sh_ttm = bs_prev_q["ending_shares_m"]

            # Latest quarter & prior-year same-quarter diluted shares (strict 12M YoY)
            dil_q = _get_dur(gaap, ["WeightedAverageNumberOfDilutedSharesOutstanding"], "shares", e26, ("10-Q",), 75, 105)
            dil_q_prev = _get_dur(gaap, ["WeightedAverageNumberOfDilutedSharesOutstanding"], "shares", e25, ("10-Q",), 75, 105)
            dil_q_m = (dil_q[0] / 1e6) if dil_q else fy_rec["diluted_shares_m"]
            prev_dil_q_m = (dil_q_prev[0] / 1e6) if dil_q_prev else fy_rec["diluted_shares_m"]

            note_extra = ""
            if sym == "GOOGL":
                note_extra = " 9M 2026 buybacks=$0; issued $42.87B common + $19.06B mandatory conv. pref + $85.22B debt; Net Income includes $126.76B securities gain."
            elif sym == "META":
                note_extra = " 9M 2026 buybacks=$0 while SBC hit $21.05B (9M) and debt jumped to $83.67B (flipped to net debt)."
            elif sym == "NVDA":
                note_extra = " 9M FY27 buybacks surged to $61.17B + dividends $12.32B; issued $24.90B debt; Cash+Mkt includes $44.22B marketable equity securities."
            elif sym == "MSFT":
                note_extra = " Q1 FY27 AI CapEx hit $39.37B (FY26 $115.95B); Cash+ST Inv dropped from $94.57B (Jun-25) to $64.51B (Sep-26)."

            all_records.append({
                "ticker": sym,
                "company_name": cfg["name"],
                "market": "US",
                "period_label": "2026_TTM",
                "period_type": "TTM",
                "is_latest_ttm": True,
                "report_date": e26,
                "filing_date": meta_q["filing_date"],
                "filing_form": f"10-K+{meta_q['form']}",
                "source_url": meta_q["url"],
                "reporting_ccy": "USD",
                "trading_ccy": "USD",
                "price_date": px_date_ttm,
                "close_price_trading_ccy": close_px_ttm,
                "price_source": px_src_ttm,
                "fx_usd_cny": fx_ttm["usd_cny"],
                "fx_usd_hkd": fx_ttm["usd_hkd"],
                "fx_date": fx_ttm["usd_cny_date"],
                "ending_shares_m": bs_q["ending_shares_m"],
                "prev_ending_shares_m": prev_sh_ttm,
                "treasury_shares_hkex_m": 0.0,
                "treasury_shares_bs_gap_m": 0.0,
                "diluted_shares_m": dil_q_m,
                "prev_diluted_shares_m": prev_dil_q_m,
                "net_income_native_m": ni_ttm,
                "dividends_native_m": div_ttm,
                "gross_buybacks_native_m": rep_ttm,
                "cancelled_buybacks_native_m": rep_ttm,
                "sbc_native_m": sbc_ttm,
                "rsu_tax_withholding_native_m": rsu_ttm,
                "external_equity_issuance_native_m": ext_eq_ttm,
                "cash_and_investments_native_m": bs_q["cash_and_mkt_sec_m"],
                "total_debt_native_m": bs_q["total_debt_m"],
                "net_cash_native_m": bs_q["net_cash_m"],
                "prev_net_cash_native_m": prev_nc_ttm,
                "notes": f"TTM = {fy_rec['period_label']} + YTD({e26}) - YTD({e25}); priced at 2026-12-24 close.{note_extra}",
            })

    return all_records


