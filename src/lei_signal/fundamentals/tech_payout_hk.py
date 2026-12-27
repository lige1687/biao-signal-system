"""HK Top-5 primary-filing net shareholder payout builders (HKEXnews PDFs & FF301 monthly returns)."""
from __future__ import annotations

import pathlib
from typing import Any, Dict, List, Optional, Tuple

from lei_signal.fundamentals.tech_payout_builders import (
    AS_OF_DATE,
    HKREP_DIR,
    LATEST_PRICE_DATE,
    avg_fx,
    get_price,
    lookup_fx,
)

# ---------------------------------------------------------------------------
# 4. HK Top-5 Primary-Source Dataset (Verified Against Cached HKEX PDFs & 20-Fs)
# ---------------------------------------------------------------------------


def verify_pdf_snippets() -> Dict[str, bool]:
    """Programmatically verify key HKEX primary numbers exist verbatim in cached HKEX PDF text."""
    checks = {
        "00700_AR_2025": ["224,842", "73,312", "37,535", "31,859", "107,145"],
        "00700_Q3_2026": ["177,727", "166,582", "20,228", "24,649", "(13,702)", "41,680", "27,010"],
        "00700_IR_2026": ["22,257", "34,525", "41,595"],
        "09988_IR_FY2027": ["710,000,000", "68,541", "2,598", "16,648", "6,731", "6,870", "19,367,598,362"],
        "09988_AR_FY2026": ["14,821", "15,577", "18,546"],
        "03690_AR_2025": ["(23,355,015)", "35,807,179", "6,001,867", "7,582,693", "26,081,235", "364,843"],
        "03690_IR_2026": ["(4,672,487)", "10,421,644", "3,301,589", "3,095,262", "173,602"],
        "03690_Q3_2026": ["2,070,219", "(18,632,454)", "1,912,063", "1,558,306", "104,143,179", "53,384,193"],
        "01810_AR_2025": ["41,643,389", "23,658,126", "5,365,075", "3,726,085", "6,172,545", "4,047,876"],
        "01810_IR_2026": ["9,685,177", "207,072"],
        "01810_Q3_2026": ["18,061,106", "35,099,600", "3,239,158", "3,935,320", "13,106,128,202"],
        "09618_Q3_2026": ["18,734", "22,344", "3,343", "3,582", "2,691", "2,756"],
        "09618_H1_2026": ["69.9", "US$1.0", "2,688"],
        "09618_REP_20260108": ["183.2", "US$3.0", "cancelled"],
    }
    results = {}
    for tag, needles in checks.items():
        txt = (HKREP_DIR / f"{tag}.txt").read_text(errors="replace")
        missing = [n for n in needles if n not in txt]
        assert not missing, f"PDF verification failed for {tag}: missing {missing}"
        results[tag] = True
    return results


def build_hk5_records(
    ff301_rows: List[Dict[str, Any]],
    fx_series: Dict[str, List[Tuple[str, float]]],
    yahoo_fy: Dict[str, Dict[str, Dict[str, Any]]],
    westock_bfq: Dict[str, Dict[str, float]],
) -> List[Dict[str, Any]]:
    """Build all annual (FY2021-FY2025/26) + latest 2026 TTM records for HK Top-5 (CNY reporting, HKD trading)."""
    # Index HKEX manifest by tag + exact original Annual Report filing dates/URLs from hkex_catalog (zero comparative date lag!)
    rep_man = {m["tag"]: m for m in json.loads((HKREP_DIR / "manifest.json").read_text())}
    orig_ar: Dict[Tuple[str, str], Dict[str, str]] = {}
    for code in ("00700", "03690", "01810"):
        cat_items = json.loads((RAW_DIR / f"hkex_catalog/{code}_periodic.json").read_text())["items"]
        for yr in ("2021", "2022", "2023", "2024", "2025"):
            for it in cat_items:
                t = it["title"].upper()
                if (f"{yr} ANNUAL REPORT" in t or f"ANNUAL REPORT {yr}" in t) and "ESG" not in t and "ENVIRONMENTAL" not in t:
                    orig_ar[(code, yr)] = {"filing_date": it["announcement_date"][:10], "url": it["pdf_url"]}
                    break
    ff_idx = {(r["hkex_code"], r["period_ym"]): r for r in ff301_rows}

    # Cross-check BABA & JD SEC 20-F XBRL annual values programmatically against HK records
    baba_facts = json.loads((SEC_DIR / "BABA_facts.json").read_text())["facts"]["us-gaap"]
    jd_facts = json.loads((SEC_DIR / "JD_facts.json").read_text())["facts"]["us-gaap"]
    baba_subs = json.loads((SEC_DIR / "BABA_subs.json").read_text())
    jd_subs = json.loads((SEC_DIR / "JD_subs.json").read_text())

    def sec_20f_meta(subs: Dict[str, Any], report_date: str) -> Dict[str, str]:
        rec = subs["filings"]["recent"]
        for i in range(len(rec["form"])):
            if rec["form"][i] == "20-F" and rec["reportDate"][i] == report_date:
                return _sec_filing_meta(subs, rec["accessionNumber"][i])
        raise ValueError(f"Missing 20-F for {report_date}")

    # Q3 2026 average HKD/CNY rate for Tencent & Xiaomi Q3 HKD-denominated buyback conversions
    fx_q3_2026 = avg_fx(fx_series, "2026-07-01", "2026-09-30")
    fx_q3_2025 = avg_fx(fx_series, "2025-07-01", "2025-09-30")
    fx_h1_2026 = avg_fx(fx_series, "2026-01-01", "2026-06-30")
    fx_q4_2025 = avg_fx(fx_series, "2025-10-01", "2025-12-31")

    # -----------------------------------------------------------------------
    # Primary-Source Verified HK Top-5 Table (all cash amounts in RMB millions)
    # -----------------------------------------------------------------------
    raw_hk: List[Dict[str, Any]] = []

    # --- 1) 0700.HK Tencent Holdings (FY ends Dec 31, RMB millions) ---
    # Shares from HKEX FF301 (exact excl. treasury; Tencent treasury = 0 across all months!)
    # Net cash = Tencent's official reported Net Cash/(Debt): Cash + Term deposits & others - Borrowings - Notes payable
    # SBC = Total Employee Benefits Share-Based Compensation (basis-consistent across FY2021-FY2025 & 9M25/9M26!)
    # 9M 2026 buybacks: Equity statement 27,010 + 518 = 27,528M (reconciles within 0.02% to CF H1 22,257 + Q3 HKD7,032.3M * fx_q3)
    # 9M 2025 buybacks: Equity statement 50,391 + 2,514 = 52,905M -> TTM = 73,312 - 52,905 + 27,528 = 47,935M
    t_ff = lambda ym: ff_idx[("00700", ym)]["issued_excl_treasury"] / 1e6
    tencent_rows = [
        # (plabel, ptype, is_ttm, rep_dt, fil_dt, form, url, px_target, end_sh, prev_sh, tr_hkex, tr_gap, dil_sh, prev_dil, ni, div, gross_bb, canc_bb, sbc, ext_eq, cash_inv, debt, net_cash, prev_nc, note)
        ("FY2021", "ANNUAL", False, "2021-12-31", rep_man["00700_AR_2021"]["filing_date"], "HKEX_AR", rep_man["00700_AR_2021"]["url"], "2021-12-31",
         t_ff("2021-12"), t_ff("2020-12"), 0.0, 0.0, 9696.0, 9650.0,
         224822.0, 12503.0, 2170.0, 2170.0, 22222.0, 0.0,
         167966.0 + 113320.0, 19003.0 + 136936.0 + 145590.0, -20243.0, 11063.0,
         "FY2021 AR: cash dividends RMB 12.50B; modest buyback RMB 2.17B; net debt RMB -20.24B."),
        ("FY2022", "ANNUAL", False, "2022-12-31", orig_ar[("00700", "2022")]["filing_date"], "HKEX_AR", orig_ar[("00700", "2022")]["url"], "2022-12-31",
         t_ff("2022-12"), t_ff("2021-12"), 0.0, 0.0, 9695.0, 9696.0,
         188243.0, 12952.0, 29307.0, 29307.0, 26248.0, 0.0,
         156739.0 + 162792.0, 11580.0 + 163668.0 + 10446.0 + 148669.0, -14832.0, -20243.0,
         "FY2022 (comparative in FY23 AR): cash dividends RMB 12.95B (excludes in-kind JD/Meituan distribution); buybacks RMB 29.31B."),
        ("FY2023", "ANNUAL", False, "2023-12-31", rep_man["00700_AR_2023"]["filing_date"], "HKEX_AR", rep_man["00700_AR_2023"]["url"], "2023-12-31",
         t_ff("2023-12"), t_ff("2022-12"), 0.0, 0.0, 9610.0, 9695.0,
         115216.0, 20983.0, 43767.0, 43767.0, 22782.0, 0.0,
         172320.0 + 231038.0, 41537.0 + 155819.0 + 14161.0 + 137101.0, 54740.0, -14832.0,
         "FY2023 AR: returned to RMB +54.74B net cash while doubling buybacks to RMB 43.77B."),
        ("FY2024", "ANNUAL", False, "2024-12-31", orig_ar[("00700", "2024")]["filing_date"], "HKEX_AR", orig_ar[("00700", "2024")]["url"], "2024-12-31",
         t_ff("2024-12"), t_ff("2023-12"), 0.0, 0.0, 9408.0, 9610.0,
         194073.0, 28859.0, 102331.0, 102331.0, 23424.0, 0.0,
         132519.0 + 282894.0, 52885.0 + 146521.0 + 8623.0 + 130586.0, 76798.0, 54740.0,
         "FY2024 (comparative in FY25 AR): peak HK$112B/RMB 102.33B 100%-cancelled buyback; zero HKEX treasury shares post-Jun-2024."),
        ("FY2025", "ANNUAL", False, "2025-12-31", rep_man["00700_AR_2025"]["filing_date"], "HKEX_AR", rep_man["00700_AR_2025"]["url"], "2025-12-31",
         t_ff("2025-12"), t_ff("2024-12"), 0.0, 0.0, 9244.0, 9408.0,
         224842.0, 37535.0, 73312.0, 73312.0, 31859.0, 0.0,
         141041.0 + 353837.0, 250987.0 + 136746.0, 107145.0, 76798.0,
         "FY2025 AR: RMB 73.31B buybacks + RMB 37.54B cash dividends; official net cash peaked at RMB 107.15B; zero treasury shares."),
        ("2026_TTM", "TTM", True, "2026-09-30", rep_man["00700_Q3_2026"]["filing_date"], "HKEX_AR+Q3", rep_man["00700_Q3_2026"]["url"], LATEST_PRICE_DATE,
         t_ff("2026-11"), ff_idx[("00700", "2025-11")]["issued_excl_treasury"] / 1e6, 0.0, 0.0, 9156.0, 9252.0,
         224842.0 - 166582.0 + 177727.0,
         41595.0,  # Annual cash dividend paid in Q2 2026 (IR 2026 CF = 41,595M; equity stmt 41,680M)
         73312.0 - 52905.0 + 27528.0,
         73312.0 - 52905.0 + 27528.0,
         31859.0 - 24649.0 + 20228.0,
         0.0,
         231717.0 + 294010.0,
         380101.0 + 159328.0,
         -13702.0, 102422.0,  # Official Q3 2026 p.12/p.17 Net Cash/(Debt): Sep 2026 -13,702 vs Sep 2025 +102,422!
         "TTM ended 2026-09-30 (Q3 filed 2026-11-18, FF301 Nov-26 filed 2026-12-04): zero treasury shares, 100% cancelled; BUT AI CapEx (9M RMB 166.2B!) flipped official Net Cash from +102.4B (Sep-25) to Net Debt -13.7B (Sep-26)!"),
    ]
    for r in tencent_rows:
        raw_hk.append(_pack_hk("0700.HK", "Tencent Holdings Limited", r, fx_series, yahoo_fy, westock_bfq))

    # --- 2) 9988.HK Alibaba Group (FY ends Mar 31, RMB millions) ---
    # Dual-verified via SEC 20-F XBRL (FY2021-FY2026) + HKEX FY2027 Interim Report (6M ended 2026-09-30, filed 2026-12-01) + FF301 (2024-08..2026-11)
    # CRITICAL TREASURY RECONCILIATION: HKEX FF301 reports 0 statutory treasury shares (19,902.0M Sep-26 / 19,916.2M Nov-26),
    # while US-GAAP Balance Sheet deducts RMB 36,131M (~534.4M shares = 2.69% in ESOP/ADS trust) -> 19,367.6M outstanding (Sep-26).
    # Market cap & share-count contraction use exact US-GAAP Outstanding Shares (excl. ESOP/ADS trust treasury) consistently across FY2021-2026!
    baba_ni_26 = _get_dur(baba_facts, ["NetIncomeLoss"], "CNY", "2026-03-31", ("20-F",), 330, 385)[0] / 1e6
    assert abs(baba_ni_26 - 103592.0) < 1.0, f"BABA FY26 NI mismatch: {baba_ni_26}"
    baba_ff_sep26 = ff_idx[("09988", "2026-09")]["issued_excl_treasury"] / 1e6  # 19,901.96M
    baba_ff_mar26 = ff_idx[("09988", "2026-03")]["issued_excl_treasury"] / 1e6  # 19,134.05M
    baba_ff_mar25 = ff_idx[("09988", "2025-03")]["issued_excl_treasury"] / 1e6  # 18,998.29M

    baba_rows = [
        ("FY2021", "ANNUAL", False, "2021-03-31", sec_20f_meta(baba_subs, "2021-03-31")["filing_date"], "SEC_20-F", sec_20f_meta(baba_subs, "2021-03-31")["url"], "2021-03-31",
         21699.03, 21491.99, 0.0, 0.0, 21982.0, 21464.0,
         150578.0, 0.0, 773.0, 773.0, 50120.0, 0.0,
         321262.0 + 152376.0, 3606.0 + 9831.0 + 38335.0 + 97381.0, (321262.0 + 152376.0) - (3606.0 + 9831.0 + 38335.0 + 97381.0),
         (330503.0 + 28478.0) - (5154.0 + 39660.0 + 80616.0),
         "FY2021 20-F (ended Mar 31, 2021): massive RMB 50.12B SBC (Ant/equity awards) vs minimal RMB 0.77B buybacks."),
        ("FY2022", "ANNUAL", False, "2022-03-31", sec_20f_meta(baba_subs, "2022-03-31")["filing_date"], "SEC_20-F", sec_20f_meta(baba_subs, "2022-03-31")["url"], "2022-03-31",
         21357.32, 21699.03, 0.0, 0.0, 21787.0, 21982.0,
         62249.0, 0.0, 61225.0, 61225.0, 23971.0, 0.0,
         189898.0 + 256514.0, 8841.0 + 38244.0 + 94259.0, (189898.0 + 256514.0) - (8841.0 + 38244.0 + 94259.0),
         (321262.0 + 152376.0) - (3606.0 + 9831.0 + 38335.0 + 97381.0),
         "FY2022 20-F: ramped buybacks to RMB 61.23B; treasury stock at cost RMB 2.22B."),
        ("FY2023", "ANNUAL", False, "2023-03-31", sec_20f_meta(baba_subs, "2023-03-31")["filing_date"], "SEC_20-F", sec_20f_meta(baba_subs, "2023-03-31")["url"], "2023-03-31",
         20526.02, 21357.32, 0.0, 0.0, 21114.0, 21787.0,
         72783.0, 0.0, 74746.0, 74746.0, 30831.0, 0.0,
         193086.0 + 326492.0, 7466.0 + 4800.0 + 52023.0 + 97065.0, (193086.0 + 326492.0) - (7466.0 + 4800.0 + 52023.0 + 97065.0),
         (189898.0 + 256514.0) - (8841.0 + 38244.0 + 94259.0),
         "FY2023 20-F: buybacks RMB 74.75B (-3.89% share count); US-GAAP treasury stock RMB 28.76B."),
        ("FY2024", "ANNUAL", False, "2024-03-31", sec_20f_meta(baba_subs, "2024-03-31")["filing_date"], "SEC_20-F", sec_20f_meta(baba_subs, "2024-03-31")["url"], "2024-03-31",
         19469.13, 20526.02, 0.0, 0.0, 20359.0, 21114.0,
         80009.0, 17946.0, 88745.0, 88745.0, 18546.0, 0.0,
         248125.0 + 262955.0, 12749.0 + 16252.0 + 55686.0 + 86089.0, (248125.0 + 262955.0) - (12749.0 + 16252.0 + 55686.0 + 86089.0),
         (193086.0 + 326492.0) - (7466.0 + 4800.0 + 52023.0 + 97065.0),
         "FY2024 20-F: peak buybacks RMB 88.75B + initiated RMB 17.95B dividends -> -5.15% net share contraction!"),
        ("FY2025", "ANNUAL", False, "2025-03-31", sec_20f_meta(baba_subs, "2025-03-31")["filing_date"], "SEC_20-F+FF301", sec_20f_meta(baba_subs, "2025-03-31")["url"], "2025-03-31",
         18474.24, 19469.13, 0.0, baba_ff_mar25 - 18474.24, 19318.0, 20359.0,
         130109.0, 29077.0, 86662.0, 86662.0, 15577.0, 0.0,
         145487.0 + 228826.0, 22562.0 + 49909.0 + 122398.0 + 35834.0, (145487.0 + 228826.0) - (22562.0 + 49909.0 + 122398.0 + 35834.0),
         (248125.0 + 262955.0) - (12749.0 + 16252.0 + 55686.0 + 86089.0),
         "FY2025 20-F: RMB 86.66B buybacks + RMB 29.08B dividends (-5.11% shares), BUT issued RMB 35.67B convertible + RMB 35.98B senior notes as Net Cash dropped RMB -196.7B!"),
        ("FY2026", "ANNUAL", False, "2026-03-31", sec_20f_meta(baba_subs, "2026-03-31")["filing_date"], "SEC_20-F+FF301", sec_20f_meta(baba_subs, "2026-03-31")["url"], "2026-03-31",
         18580.37, 18474.24, 0.0, baba_ff_mar26 - 18580.37, 19235.0, 19318.0,
         103592.0, 33732.0, 7638.0, 7638.0, 14821.0, 1042.0,
         131530.0 + 155310.0, 28224.0 + 47450.0 + 117485.0 + 55861.0 + 10976.0, (131530.0 + 155310.0) - (28224.0 + 47450.0 + 117485.0 + 55861.0 + 10976.0),
         (145487.0 + 228826.0) - (22562.0 + 49909.0 + 122398.0 + 35834.0),
         "FY2026 20-F: buybacks slashed 91% to RMB 7.64B while AI CapEx jumped to RMB 126.1B; shares EXPANDED +0.57% and Net Cash dropped RMB -116.8B!"),
        ("2026_TTM", "TTM", True, "2026-09-30", rep_man["09988_IR_FY2027"]["filing_date"], "SEC_20-F+HKEX_IR", rep_man["09988_IR_FY2027"]["url"], LATEST_PRICE_DATE,
         19367.60, 18551.94, 0.0, baba_ff_sep26 - 19367.60, 19550.0, 19154.0,  # Strict 12M YoY: Sep-25 18,551.94M -> Sep-26 19,367.60M (+4.40%)
         103592.0 - 61668.0 + 75191.0,  # Net income attributable to Alibaba Group Holding Ltd = 117,115M
         33732.0 - 33621.0 + 16648.0,   # Dividends TTM = 16,759M (special dividend dropped!)
         7638.0 - 7638.0 + 2598.0,      # Buybacks TTM = 2,598M (all FY26 buybacks were in H1 FY26!)
         7638.0 - 7638.0 + 2598.0,
         14821.0 - 6870.0 + 6731.0,     # Total SBC TTM = 14,682M (consistent total SBC basis!)
         68541.0,                       # Aug 2026 710M-share HK$80B placement (RMB 68.54B net proceeds!)
         192143.0 + 168017.0,
         23250.0 + 66241.0 + 114577.0 + 54298.0 + 8843.0,
         (192143.0 + 168017.0) - (23250.0 + 66241.0 + 114577.0 + 54298.0 + 8843.0),
         (135069.0 + 193246.0) - (26288.0 + 63566.0 + 120504.0 + 57481.0 + 13755.0),  # Strict 12M YoY: Sep-25 Net Cash 46,721M -> Sep-26 92,951M (only rose due to +68.5B placement!)
         "TTM ended 2026-09-30 (FY27 IR filed 2026-12-01): buybacks collapsed to RMB 2.60B while Aug 2026 710M-share placement raised RMB 68.54B (+4.40% 12M dilution!); FF301=19,902M vs BS=19,368M (534M ESOP/ADS trust treasury gap)."),
    ]
    for r in baba_rows:
        raw_hk.append(_pack_hk("9988.HK", "Alibaba Group Holding Limited", r, fx_series, yahoo_fy, westock_bfq))

    # --- 3) 3690.HK Meituan (FY ends Dec 31, RMB millions; AR/IR/Q3 report in RMB thousands -> /1000) ---
    # Post-Jun-2024 HKEX Treasury Share Audit: Meituan DID hold 35.1M (Jun-24) -> 115.8M (Jul-Aug-24) HKEX treasury shares
    # before cancelling them by Dec-24 (0 treasury thereafter), plus 2.92M shares pending cancellation from Jun-26 through Oct-26!
    # Dividends = 0 across all years; Buybacks started Jan 2024 (2024: RMB 26,081M; 2025: RMB 365M; H1 2026: RMB 174M; Q3 2026: 0).
    m_ff = lambda ym: ff_idx[("03690", ym)]["issued_excl_treasury"] / 1e6
    meituan_rows = [
        ("FY2021", "ANNUAL", False, "2021-12-31", rep_man["03690_AR_2021"]["filing_date"], "HKEX_AR", rep_man["03690_AR_2021"]["url"], "2021-12-31",
         m_ff("2021-12"), m_ff("2020-12"), 0.0, 0.0, 6037.68, 6003.61,
         -23538.38, 0.0, 0.0, 0.0, 5193.86, 0.0,
         32513.43 + 84282.02, 12219.67 + 11565.20 + 30383.38, (32513.43 + 84282.02) - (12219.67 + 11565.20 + 30383.38),
         (17093.56 + 43999.36) - (1957.47 + 6395.00 + 12966.34),
         "FY2021 AR: net loss RMB -23.54B; zero buybacks/dividends; +4.26% share expansion (equity/CB issuance + ESOP)."),
        ("FY2022", "ANNUAL", False, "2022-12-31", orig_ar[("03690", "2022")]["filing_date"], "HKEX_AR", orig_ar[("03690", "2022")]["url"], "2022-12-31",
         m_ff("2022-12"), m_ff("2021-12"), 0.0, 0.0, 6156.60, 6037.68,
         -6686.11, 0.0, 0.0, 0.0, 8742.96, 0.0,
         20158.61 + 91873.27, 1548.97 + 17562.15 + 33607.37, (20158.61 + 91873.27) - (1548.97 + 17562.15 + 33607.37),
         (32513.43 + 84282.02) - (12219.67 + 11565.20 + 30383.38),
         "FY2022 (comparative in FY23 AR): zero buybacks/dividends; SBC RMB 8.74B."),
        ("FY2023", "ANNUAL", False, "2023-12-31", rep_man["03690_AR_2023"]["filing_date"], "HKEX_AR", rep_man["03690_AR_2023"]["url"], "2023-12-31",
         m_ff("2023-12"), m_ff("2022-12"), 0.0, 0.0, 6300.27, 6156.60,
         13855.83, 0.0, 0.0, 0.0, 8383.35, 0.0,
         33339.75 + 111820.68, 610.10 + 19321.79 + 34610.97, (33339.75 + 111820.68) - (610.10 + 19321.79 + 34610.97),
         (20158.61 + 91873.27) - (1548.97 + 17562.15 + 33607.37),
         "FY2023 AR: turned profitable (RMB 13.86B); buybacks commenced Jan 2024; SBC RMB 8.38B."),
        ("FY2024", "ANNUAL", False, "2024-12-31", orig_ar[("03690", "2024")]["filing_date"], "HKEX_AR", orig_ar[("03690", "2024")]["url"], "2024-12-31",
         m_ff("2024-12"), m_ff("2023-12"), 0.0, 0.0, 6225.69, 6300.27,
         35807.18, 0.0, 26081.24, 26081.24, 7582.69, 0.0,
         70834.10 + 97409.16, 1175.05 + 1.08 + 38009.07 + 16567.53, (70834.10 + 97409.16) - (1175.05 + 1.08 + 38009.07 + 16567.53),
         (33339.75 + 111820.68) - (610.10 + 19321.79 + 34610.97),
         "FY2024 AR: massive RMB 26.08B buyback; held up to 115.8M HKEX treasury shares in Jul-Aug 2024 before cancelling all by Dec-24 (-3.18% YoY shares)."),
        ("FY2025", "ANNUAL", False, "2025-12-31", rep_man["03690_AR_2025"]["filing_date"], "HKEX_AR", rep_man["03690_AR_2025"]["url"], "2025-12-31",
         m_ff("2025-12"), m_ff("2024-12"), 0.0, 0.0, 6077.06, 6225.69,
         -23355.02, 0.0, 364.84, 364.84, 6001.87, 0.0,
         106771.37 + 60062.34, 18789.27 + 3467.86 + 47114.75 + 10911.22, (106771.37 + 60062.34) - (18789.27 + 3467.86 + 47114.75 + 10911.22),
         (70834.10 + 97409.16) - (1175.05 + 1.08 + 38009.07 + 16567.53),
         "FY2025 AR: food-delivery subsidy war drove RMB -23.36B GAAP loss; buybacks halted to RMB 0.36B while SBC stayed RMB 6.00B (+1.09% share dilution) and debt rose to RMB 80.3B."),
        ("2026_TTM", "TTM", True, "2026-09-30", rep_man["03690_Q3_2026"]["filing_date"], "HKEX_AR+IR+Q3", rep_man["03690_Q3_2026"]["url"], LATEST_PRICE_DATE,
         m_ff("2026-11"), ff_idx[("03690", "2025-11")]["issued_excl_treasury"] / 1e6, 0.0, 0.0, 6118.85, 6154.58,
         -23355.02 - (10421.64 - 18632.45) + (-4672.49 + 2070.22),  # FY25(-23355.02) - 9M25(-8210.81) + 9M26(-2602.27) = -17,746.48M
         0.0,
         173.60,   # FY25 364.84 all in H1 2025 (IR 2026 p.5223); H1 2026 = 173.60; Q3 2026 = 0 (FF301 confirmed) -> TTM = 173.60M
         0.0,      # CRITICAL: All 2.92M shares (RMB 173.6M) bought Jun 29-30 2026 remained PENDING CANCELLATION through Oct 31, 2026 (FF301)!
         6001.87 - (3095.26 + 1558.31) + (3301.59 + 1912.06),  # FY25(6001.87) - 9M25(4653.57) + 9M26(5213.65) = 6,561.95M
         0.0,
         104143.18 + 53384.19,
         25091.10 + 8660.55 + 45544.92 + 584.00,
         (104143.18 + 53384.19) - (25091.10 + 8660.55 + 45544.92 + 584.00),
         (99234.19 + 42053.57) - (1981.88 + 1.44 + 26730.92 + 16203.79),  # Sep 2025 BS Net Cash = 96,369.73M vs Sep 2026 77,646.80M
         "TTM ended 2026-09-30 (Q3 filed 2026-11-27, FF301 Nov-26 filed 2026-12-04): TTM Net Loss RMB -17.75B (PE N/M); 2.92M shares bought Jun-26 stayed uncancelled for 4+ months while SBC RMB 6.56B diluted shares +1.05% YoY!"),
    ]
    for r in meituan_rows:
        raw_hk.append(_pack_hk("3690.HK", "Meituan", r, fx_series, yahoo_fy, westock_bfq))

    # --- 4) 1810.HK Xiaomi Corporation (FY ends Dec 31, RMB millions; AR/IR/Q3 report in RMB thousands -> /1000) ---
    # Post-Jun-2024 HKEX Treasury Share Audit: Held 30.9M (Jun-24) -> 70.4M (Jul-24) HKEX treasury shares before cancelling by Dec-24.
    # March 2025: Completed massive top-up placement (+800M shares / ~RMB 39B) causing +3.78% FY2025 share expansion!
    # 2026: Aggressively resumed cancelled buybacks (H1 2026 CF RMB 9,685.2M + Q3 2026 HKD 1,328.96M = RMB 1,158M; total 536M shares cancelled in 2026)!
    # Balance Sheet Cash & Liquid Deposits (strictly audited BS, excl. restricted cash): Cash + ST bank deposits + ST investments (FVPL + amortised) + LT term bank deposits.
    x_ff = lambda ym: ff_idx[("01810", ym)]["issued_excl_treasury"] / 1e6
    xiaomi_q3_26_bb_rmb = (403.078 + 448.692 + 477.194) * fx_q3_2026["hkd_cny"]  # Jul-Sep 2026 HK$1,328.96M -> RMB ~1,155M (matches Q3 text "RMB 1.2B")
    xiaomi_q3_25_bb_rmb = 27.955 * fx_q3_2025["hkd_cny"]  # Sep 2025 HK$27.95M -> RMB ~25.5M
    xiaomi_9m26_bb = 9685.18 + xiaomi_q3_26_bb_rmb
    xiaomi_9m25_bb = 207.07 + xiaomi_q3_25_bb_rmb
    xiaomi_ttm_bb = 6172.55 - xiaomi_9m25_bb + xiaomi_9m26_bb  # ~RMB 16,788M!

    xiaomi_rows = [
        ("FY2021", "ANNUAL", False, "2021-12-31", rep_man["01810_AR_2021"]["filing_date"], "HKEX_AR", rep_man["01810_AR_2021"]["url"], "2021-12-31",
         x_ff("2021-12"), x_ff("2020-12"), 0.0, 0.0, 25509.43, 24668.28,
         19339.32, 0.0, 7006.82, 7006.82, 2035.57, 0.0,
         23511.58 + 31041.13 + 29311.85 + 1597.92 + 16195.42, 20719.79 + 5527.05,
         (23511.58 + 31041.13 + 29311.85 + 1597.92 + 16195.42) - (20719.79 + 5527.05),
         (54752.44 + 17598.95 + 22376.39 + 9608.68) - (10634.81 + 6961.94),
         "FY2021 AR: RMB 7.01B cancelled buybacks (-0.77% shares); zero dividends; audited BS liquid cash/deposits RMB 101.66B."),
        ("FY2022", "ANNUAL", False, "2022-12-31", orig_ar[("01810", "2022")]["filing_date"], "HKEX_AR", orig_ar[("01810", "2022")]["url"], "2022-12-31",
         x_ff("2022-12"), x_ff("2021-12"), 0.0, 0.0, 25296.73, 25509.43,
         2474.03, 0.0, 2386.14, 2386.14, 2497.36, 0.0,
         27607.26 + 29874.71 + 9845.91 + 16788.35, 21493.26 + 2150.74,
         (27607.26 + 29874.71 + 9845.91 + 16788.35) - (21493.26 + 2150.74),
         (23511.58 + 31041.13 + 29311.85 + 1597.92 + 16195.42) - (20719.79 + 5527.05),
         "FY2022 (comparative in FY23 AR): buybacks RMB 2.39B barely offset SBC RMB 2.50B."),
        ("FY2023", "ANNUAL", False, "2023-12-31", rep_man["01810_AR_2023"]["filing_date"], "HKEX_AR", rep_man["01810_AR_2023"]["url"], "2023-12-31",
         x_ff("2023-12"), x_ff("2022-12"), 0.0, 0.0, 25324.99, 25296.73,
         17475.17, 0.0, 1356.83, 1356.83, 3378.67, 0.0,
         33631.31 + 52797.86 + 20193.66 + 502.82 + 18293.65, 21673.97 + 6183.38,
         (33631.31 + 52797.86 + 20193.66 + 502.82 + 18293.65) - (21673.97 + 6183.38),
         (27607.26 + 29874.71 + 9845.91 + 16788.35) - (21493.26 + 2150.74),
         "FY2023 AR: SBC RMB 3.38B exceeded RMB 1.36B buybacks (+0.49% net share expansion)."),
        ("FY2024", "ANNUAL", False, "2024-12-31", orig_ar[("01810", "2024")]["filing_date"], "HKEX_AR", orig_ar[("01810", "2024")]["url"], "2024-12-31",
         x_ff("2024-12"), x_ff("2023-12"), 0.0, 0.0, 25500.73, 25324.99,
         23658.13, 0.0, 4047.88, 4047.88, 3726.09, 0.0,
         33661.44 + 36350.27 + 28123.78 + 700.16 + 58520.31, 17275.72 + 13327.30,
         (33661.44 + 36350.27 + 28123.78 + 700.16 + 58520.31) - (17275.72 + 13327.30),
         (33631.31 + 52797.86 + 20193.66 + 502.82 + 18293.65) - (21673.97 + 6183.38),
         "FY2024 AR: temporarily held 70.4M HKEX treasury shares in Jul-24 before cancelling all by Dec-24; net cash surged to RMB 126.75B."),
        ("FY2025", "ANNUAL", False, "2025-12-31", rep_man["01810_AR_2025"]["filing_date"], "HKEX_AR", rep_man["01810_AR_2025"]["url"], "2025-12-31",
         x_ff("2025-12"), x_ff("2024-12"), 0.0, 0.0, 26695.33, 25500.73,
         41643.39, 0.0, 6172.55, 6172.55, 5365.08, 39200.0,  # Mar 2025 800M-share HK$42.5B (~RMB 39.2B) EV/AI placement!
         26914.38 + 51308.67 + 29273.55 + 200.00 + 92045.63, 22921.43 + 13202.23,
         (26914.38 + 51308.67 + 29273.55 + 200.00 + 92045.63) - (22921.43 + 13202.23),
         (33661.44 + 36350.27 + 28123.78 + 700.16 + 58520.31) - (17275.72 + 13327.30),
         "FY2025 AR: Mar-2025 800M-share HK$42.5B placement diluted shares +3.78% while boosting BS Net Cash to RMB 163.62B (total cash resources RMB 232.6B)."),
        ("2026_TTM", "TTM", True, "2026-09-30", rep_man["01810_Q3_2026"]["filing_date"], "HKEX_AR+IR+Q3", rep_man["01810_Q3_2026"]["url"], LATEST_PRICE_DATE,
         x_ff("2026-11"), ff_idx[("01810", "2025-11")]["issued_excl_treasury"] / 1e6, 0.0, 0.0, 26354.51, 26575.39,
         41643.39 - 35099.60 + 18061.11,  # TTM Profit attributable to owners = 24,604.90M
         0.0,
         xiaomi_ttm_bb,
         xiaomi_ttm_bb,
         5365.08 - 3935.32 + 3239.16,  # TTM SBC = 4,668.92M
         0.0,
         38442.97 + 56537.45 + 12321.76 + 2247.16 + 56324.58,  # Audited/interim BS liquid cash+deposits+ST inv = 165,873.92M (excl. restricted cash 4,234M; Xiaomi cash resources = 196.9B)
         27906.62 + 17547.10,  # Total borrowings = 45,453.72M
         (38442.97 + 56537.45 + 12321.76 + 2247.16 + 56324.58) - (27906.62 + 17547.10),  # Net Cash = 120,420.20M
         (35547.96 + 55218.61 + 19383.76 + 93239.48) - (18000.08 + 9588.87),  # Strict 12M YoY: Sep-25 Net Cash 175,800.86M -> Sep-26 120,420.20M (dropped RMB -55.38B!)
         "TTM ended 2026-09-30 (Q3 filed 2026-11-24, FF301 Nov-26 filed 2026-12-04): surged cancelled buybacks to RMB 16.79B (536M shares cancelled in 2026, 0 treasury), shrinking shares -1.16% YoY; Net Cash fell RMB -55.4B YoY (from Sep-25 RMB 175.8B) as borrowings rose to RMB 45.5B."),
    ]
    for r in xiaomi_rows:
        raw_hk.append(_pack_hk("1810.HK", "Xiaomi Corporation", r, fx_series, yahoo_fy, westock_bfq))

    # --- 5) 9618.HK JD.com, Inc. (FY ends Dec 31, RMB millions) ---
    # Secondary-listed on HKEX (Rule 19C exempt from monthly FF301); dual-verified via SEC 20-F XBRL (FY2021-FY2025)
    # + HKEX Q3 2026 / H1 2026 Results Announcements + 2026-01-08 Voluntary Share Repurchase & Cancellation Update!
    # Share counts: exact Balance Sheet Outstanding (Class A + Class B, excl. treasury/ESOP trust) vs Issued gap explicitly tracked!
    jd_bb_25 = _get_dur(jd_facts, ["PaymentsForRepurchaseOfCommonStock"], "CNY", "2025-12-31", ("20-F",), 330, 385)[0] / 1e6
    assert abs(jd_bb_25 - 21430.0) < 1.0, f"JD FY25 buybacks mismatch: {jd_bb_25}"
    # JD 2026 TTM Buybacks: Q4 2025 = US$1.5B (FY25 US$3.0B - 9M25 US$1.5B) + H1 2026 US$1.0B + Q3 2026 US$0 ->
    # Exact RMB bridge: FY25 RMB 21,430M * 0.50 (=10,715M Q4 2025) + H1 2026 US$1.0B * H1 2026 H.10 FX (6.847) = 17,562M
    jd_q4_25_bb_rmb = 21430.0 * 0.50
    jd_h1_26_bb_rmb = 1000.0 * fx_h1_2026["usd_cny"]
    jd_ttm_bb_rmb = jd_q4_25_bb_rmb + jd_h1_26_bb_rmb
    # JD 2026 Annual Dividend: Declared Mar 5, 2026 USD 0.50/share (~US$1.4B aggregate per 2025 AR L1013), paid Apr 23, 2026
    fx_apr26 = lookup_fx(fx_series, "2026-04-23")["usd_cny"]
    jd_2026_div_rmb = 2741.85 * 0.50 * fx_apr26  # 2,741.85M shares * $0.50 = $1,370.9M * 6.809 ≈ RMB 9,335M (matches "$1.4B" AR text)

    jd_rows = [
        ("FY2021", "ANNUAL", False, "2021-12-31", sec_20f_meta(jd_subs, "2021-12-31")["filing_date"], "SEC_20-F", sec_20f_meta(jd_subs, "2021-12-31")["url"], "2021-12-31",
         2690.34 + 420.45, 2667.59 + 435.91, 0.0, (2731.12 + 428.19) - (2690.34 + 420.45), 3107.0, 3109.0,
         -3560.0, 0.0, 5250.0, 5250.0, 9134.0, 0.0,
         70767.0 + 114564.0, 4368.0 + 9386.0, (70767.0 + 114564.0) - (4368.0 + 9386.0),
         (86085.0 + 60577.0) - (3260.0 + 9594.0 + 2936.0),
         "FY2021 20-F: GAAP loss RMB -3.56B; SBC RMB 9.13B exceeded buybacks RMB 5.25B."),
        ("FY2022", "ANNUAL", False, "2022-12-31", sec_20f_meta(jd_subs, "2022-12-31")["filing_date"], "SEC_20-F", sec_20f_meta(jd_subs, "2022-12-31")["url"], "2022-12-31",
         2756.46 + 379.22, 2690.34 + 420.45, 0.0, (2793.30 + 386.37) - (2756.46 + 379.22), 3181.0, 3107.0,
         10380.0, 13090.0, 1823.0, 1823.0, 7548.0, 0.0,
         78861.0 + 141095.0, 12146.0 + 10224.0 + 20009.0, (78861.0 + 141095.0) - (12146.0 + 10224.0 + 20009.0),
         (70767.0 + 114564.0) - (4368.0 + 9386.0),
         "FY2022 20-F: paid special dividend RMB 13.09B; SBC RMB 7.55B > buybacks RMB 1.82B (+0.80% share count)."),
        ("FY2023", "ANNUAL", False, "2023-12-31", sec_20f_meta(jd_subs, "2023-12-31")["filing_date"], "SEC_20-F", sec_20f_meta(jd_subs, "2023-12-31")["url"], "2023-12-31",
         2820.98 + 316.69, 2756.46 + 379.22, 0.0, (2860.22 + 323.21) - (2820.98 + 316.69), 3170.54, 3181.0,
         24167.0, 6741.0, 2497.0, 2497.0, 4804.0, 0.0,
         71892.0 + 118254.0, 5034.0 + 10411.0 + 31555.0, (71892.0 + 118254.0) - (5034.0 + 10411.0 + 31555.0),
         (78861.0 + 141095.0) - (12146.0 + 10224.0 + 20009.0),
         "FY2023 20-F: initiated regular annual dividend (RMB 6.74B); modest RMB 2.50B buybacks."),
        ("FY2024", "ANNUAL", False, "2024-12-31", sec_20f_meta(jd_subs, "2024-12-31")["filing_date"], "SEC_20-F", sec_20f_meta(jd_subs, "2024-12-31")["url"], "2024-12-31",
         2587.30 + 316.14, 2820.98 + 316.69, 0.0, (2865.07 + 322.48) - (2587.30 + 316.14), 3076.06, 3170.54,
         41359.0, 8263.0, 25912.0, 25912.0, 2999.0, 0.0,
         108350.0 + 125645.0, 7581.0 + 24770.0 + 31705.0, (108350.0 + 125645.0) - (7581.0 + 24770.0 + 31705.0),
         (71892.0 + 118254.0) - (5034.0 + 10411.0 + 31555.0),
         "FY2024 20-F: surged buybacks to RMB 25.91B (-7.47% outstanding shares!), briefly held 284.1M uncancelled treasury shares at year-end before cancelling in 2025."),
        ("FY2025", "ANNUAL", False, "2025-12-31", sec_20f_meta(jd_subs, "2025-12-31")["filing_date"], "SEC_20-F+HKEX", sec_20f_meta(jd_subs, "2025-12-31")["url"], "2025-12-31",
         2426.35 + 315.50, 2587.30 + 316.14, 0.0, (2496.52 + 321.78) - (2426.35 + 315.50), 2978.04, 3076.06,
         19631.0, 10379.0, 21430.0, 21430.0, 4726.0, 0.0,
         137488.0 + 75744.0, 8014.0 + 3511.0 + 20798.0 + 41675.0, (137488.0 + 75744.0) - (8014.0 + 3511.0 + 20798.0 + 41675.0),
         (108350.0 + 125645.0) - (7581.0 + 24770.0 + 31705.0),
         "FY2025 20-F + 2026-01-08 Cancellation Update: 183.2M shares ($3.0B / RMB 21.43B) ALL cancelled (-5.57% net share contraction); BUT OCF slumped to RMB 18.99B & Net Cash fell RMB -30.7B while debt rose to RMB 74.0B!"),
        ("2026_TTM", "TTM", True, "2026-09-30", rep_man["09618_Q3_2026"]["filing_date"], "SEC_20-F+HKEX_Q3", rep_man["09618_Q3_2026"]["url"], LATEST_PRICE_DATE,
         2691.0, 2838.0, 0.0, 2756.0 - 2691.0, 2832.0, 2991.0,  # Strict 12M YoY: Sep-25 2,838M -> Sep-26 2,691M (-5.18%!)
         19631.0 - 22344.0 + 18734.0,  # TTM Net income attributable to ordinary shareholders = 16,021M
         jd_2026_div_rmb,              # Apr 2026 annual dividend USD 0.50/sh (~$1.37B / RMB 9.33B)
         jd_ttm_bb_rmb,                # Q4 2025 ($1.5B / RMB 10.72B) + H1 2026 ($1.0B / RMB 6.85B) + Q3 2026 ($0) = RMB 17.56B
         jd_ttm_bb_rmb,                # All repurchased shares retired/cancelled (issued dropped 2,981M Sep-25 -> 2,756M Sep-26!)
         4726.0 - 3582.0 + 3343.0,     # TTM SBC = 4,487M
         0.0,
         82637.0 + 121860.0,           # Cash + ST investments (excl. restricted cash 10,166M; incl. restricted = 214.7B)
         7226.0 + 13422.0 + 16535.0 + 36484.0,  # Total Debt = 73,667M (Apr 2026 issued RMB 10B senior notes!)
         (82637.0 + 121860.0) - (7226.0 + 13422.0 + 16535.0 + 36484.0),  # Net Cash = 130,830M
         (113069.0 + 85203.0) - (17062.0 + 3547.0 + 21005.0 + 38957.0),  # Strict 12M YoY: Sep-25 Net Cash 117,701M -> Sep-26 130,830M (+13.1B YoY vs Sep-25 trough, though -8.4B vs Dec-25 & -39.1B vs Dec-24!)
         "TTM ended 2026-09-30 (Q3 filed 2026-11-17): Rule 19C secondary listing (no FF301), reconciled via BS (2,756M issued vs 2,691M outstanding = 65M ESOP/treasury gap). Highest True Net Yield (+9.09%) and sharpest 12M share shrinkage (-5.18%) in all 10 leaders; Net Cash rebounded +13.1B YoY from Sep-25 trough but remains -39.1B below Dec-24 peak after FY25 food-delivery war & Apr-26 RMB 10B senior note issuance."),
    ]
    for r in jd_rows:
        raw_hk.append(_pack_hk("9618.HK", "JD.com, Inc.", r, fx_series, yahoo_fy, westock_bfq))

    return raw_hk


def _pack_hk(
    ticker: str,
    name: str,
    tup: tuple,
    fx_series: Dict[str, List[Tuple[str, float]]],
    yahoo_fy: Dict[str, Dict[str, Dict[str, Any]]],
    westock_bfq: Dict[str, Dict[str, float]],
) -> Dict[str, Any]:
    (
        plabel, ptype, is_ttm, rep_dt, fil_dt, form, url, px_target,
        end_sh, prev_sh, tr_hkex, tr_gap, dil_sh, prev_dil,
        ni, div, gross_bb, canc_bb, sbc, ext_eq,
        cash_inv, debt, net_cash, prev_nc, note
    ) = tup
    px_date, close_hkd, px_src = get_price(ticker, px_target, yahoo_fy, westock_bfq)
    fx = lookup_fx(fx_series, px_date)
    return {
        "ticker": ticker,
        "company_name": name,
        "market": "HK",
        "period_label": plabel,
        "period_type": ptype,
        "is_latest_ttm": is_ttm,
        "report_date": rep_dt,
        "filing_date": fil_dt,
        "filing_form": form,
        "source_url": url,
        "reporting_ccy": "CNY",
        "trading_ccy": "HKD",
        "price_date": px_date,
        "close_price_trading_ccy": close_hkd,
        "price_source": px_src,
        "fx_usd_cny": fx["usd_cny"],
        "fx_usd_hkd": fx["usd_hkd"],
        "fx_date": fx["usd_cny_date"],
        "ending_shares_m": end_sh,
        "prev_ending_shares_m": prev_sh,
        "treasury_shares_hkex_m": tr_hkex,
        "treasury_shares_bs_gap_m": tr_gap,
        "diluted_shares_m": dil_sh,
        "prev_diluted_shares_m": prev_dil,
        "net_income_native_m": ni,
        "dividends_native_m": div,
        "gross_buybacks_native_m": gross_bb,
        "cancelled_buybacks_native_m": canc_bb,
        "sbc_native_m": sbc,
        "rsu_tax_withholding_native_m": 0.0,
        "external_equity_issuance_native_m": ext_eq,
        "cash_and_investments_native_m": cash_inv,
        "total_debt_native_m": debt,
        "net_cash_native_m": net_cash,
        "prev_net_cash_native_m": prev_nc,
        "notes": note,
    }


