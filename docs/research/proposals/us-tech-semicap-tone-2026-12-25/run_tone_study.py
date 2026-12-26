#!/usr/bin/env python3
"""Pre-registered empirical study: US Core Tech & Semiconductor Management Tone Overheating.

Implements:
1. Official Loughran-McDonald Master Dictionary (86,486 words) with 3-word negation handling
   + Jiang, Lee, Martin, Zhou (2019, JFE, DOI 10.1016/j.jfineco.2018.10.001) Net Tone formula
   + Domain CapEx Expansion vs Inventory Digestion dictionary.
2. Strict zero-lookahead point-in-time alignment:
   - Earnings Call transcripts (date-only): effective_close_date = next US trading day (> report_date).
   - SEC filings (acceptance_date_time UTC -> US/Eastern): <16:00 ET -> same trading day, else next trading day.
   - SEC XBRL financials (filed date): effective_close_date = next US trading day (> filed).
3. Same-firm strictly expanding historical standardization (min 8 prior quarters; zero full-sample stats).
4. Layer 1/2 predictive evaluation (forward 1Q/2Q/4Q returns & max drawdowns, Newey-West HAC t-stats,
   Campbell-Thompson OOS R^2, expanding regime monotonicity, chronological split 2008-2016 vs 2017-2025).
5. Long-only, zero-interest cash, 1bp fee portfolio backtest (using repo `timing_backtest.engine.simulate`)
   against 3 pre-registered hard simple competitors:
   - Baseline 1: Point-in-time SEC XBRL Semiconductor Capital Cycle rule (CapEx/Rev + Inv/Rev overheating)
   - Baseline 2: US Month-End MA200 (Close >= SMA200 at month-end -> 100%, else 0% cash)
   - Baseline 3: Buy & Hold (100% invested)
6. Mandatory diagnostic audits:
   - Executive chronic optimism baseline bias (raw vs de-biased, Prepared Remarks vs Q&A, secular drift)
   - Exogenous shock counterexamples (March 2020 COVID, 2018Q4 Fed/trade, 2022 inventory/rate bust, 2025Q1/Q2).
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT / "src"))
from lei_signal.timing_backtest.engine import simulate  # noqa: E402

CACHE_DIR = Path.home() / ".lei_signal_lab/cache/us_tech_semicap_tone"
SEC_XBRL_DIR = CACHE_DIR / "sec_xbrl"
RAW_OUT_DIR = REPO_ROOT / "docs/experiments/raw/us-tech-semicap-tone-2026-12-25"

US_EASTERN = ZoneInfo("America/New_York")
CORE_TECH_TICKERS: tuple[str, ...] = ("AAPL", "MSFT", "AMZN", "GOOGL", "META", "ORCL")
CORE_SEMICAP_TICKERS: tuple[str, ...] = (
    "NVDA", "AVGO", "TSM", "ASML", "AMD", "QCOM",
    "TXN", "INTC", "MU", "AMAT", "LRCX", "KLAC",
)
CORE_US_TICKERS: tuple[str, ...] = CORE_TECH_TICKERS + CORE_SEMICAP_TICKERS

NEGATION_WORDS: frozenset[str] = frozenset({
    "no", "not", "none", "neither", "never", "nobody", "nothing", "nowhere",
    "hardly", "scarcely", "barely", "dont", "doesnt", "didnt", "wont", "wouldnt",
    "cant", "cannot", "couldnt", "isnt", "arent", "wasnt", "werent", "havent",
    "hasnt", "hadnt", "without", "nor",
})

# Pre-registered semiconductor & cloud CapEx expansion vs digestion phrases (locked before return tests)
CAPEX_EXPANSION_PATTERNS: tuple[str, ...] = (
    r"\bcapital expenditures?\b",
    r"\bcapex\b",
    r"\bcapacity expansions?\b",
    r"\bexpand(?:ing|ed)? capacity\b",
    r"\bwafer starts?\b",
    r"\bnew fabs?\b",
    r"\bfab build[- ]?outs?\b",
    r"\bfab expansions?\b",
    r"\bfoundry expansions?\b",
    r"\bdata center build[- ]?outs?\b",
    r"\bdata center expansions?\b",
    r"\bai infrastructure\b",
    r"\bhyperscalers?\b",
    r"\binfrastructure investments?\b",
    r"\bramping production\b",
    r"\bproduction ramp\b",
    r"\bcapacity ramp\b",
    r"\bsupply constraints?\b",
    r"\bsupply constrained\b",
    r"\bsupply shortages?\b",
    r"\bcomponent shortages?\b",
    r"\bchip shortages?\b",
    r"\bwafer shortages?\b",
    r"\bextended lead times?\b",
    r"\blong lead times?\b",
    r"\blead times\b",
    r"\brecord backlog\b",
    r"\bstrong backlog\b",
    r"\bfull utilization\b",
    r"\bhigh utilization\b",
    r"\btight supply\b",
    r"\bsold out\b",
    r"\bon allocation\b",
    r"\baccelerating demand\b",
    r"\bunprecedented demand\b",
    r"\brecord demand\b",
    r"\braising capex\b",
    r"\bincreasing capex\b",
    r"\bhigher capex\b",
    r"\bstep up investment\b",
    r"\baccelerate investment\b",
    r"\bmulti[- ]year build[- ]?out\b",
)

CAPEX_DIGESTION_PATTERNS: tuple[str, ...] = (
    r"\binventory corrections?\b",
    r"\binventory digestion\b",
    r"\bexcess inventory\b",
    r"\belevated inventory\b",
    r"\bhigh inventory\b",
    r"\binventory builds?\b",
    r"\binventory overhang\b",
    r"\binventory burn\b",
    r"\bdestocking\b",
    r"\bchannel inventory\b",
    r"\bcustomer digestion\b",
    r"\bcloud digestion\b",
    r"\bdigestion periods?\b",
    r"\bdigestion phases?\b",
    r"\border push[- ]?outs?\b",
    r"\bpush[- ]?outs?\b",
    r"\border cancellations?\b",
    r"\bcancellations?\b",
    r"\bunder[- ]?utilization\b",
    r"\bidle capacity\b",
    r"\bovercapacity\b",
    r"\boversupply\b",
    r"\boverbuild(?:ing)?\b",
    r"\bsoftening demand\b",
    r"\bweakening demand\b",
    r"\bdemand softness\b",
    r"\bmoderating demand\b",
    r"\bcapex reductions?\b",
    r"\blower capex\b",
    r"\bcutting capex\b",
    r"\breducing capex\b",
    r"\bcapex cuts?\b",
    r"\bpause in spending\b",
    r"\bspending pause\b",
    r"\bmacro headwinds?\b",
    r"\bmacroeconomic uncertainty\b",
    r"\bcyclical downturn\b",
    r"\bdownturn\b",
    r"\bslowdown\b",
)

CAPEX_EXP_RE = re.compile("|".join(CAPEX_EXPANSION_PATTERNS), re.I)
CAPEX_DIG_RE = re.compile("|".join(CAPEX_DIGESTION_PATTERNS), re.I)
WORD_TOKEN_RE = re.compile(r"[A-Za-z']+")
SENT_SPLIT_RE = re.compile(r"[.!?;:\n]+")


def load_lm_lexicons() -> dict[str, frozenset[str]]:
    path = CACHE_DIR / "lm_master_dictionary.csv"
    df = pd.read_csv(path, usecols=["Word", "Negative", "Positive", "Uncertainty", "Litigious", "Constraining"])
    df["w"] = df["Word"].astype(str).str.lower().str.strip()
    return {
        "pos": frozenset(df.loc[df["Positive"] > 0, "w"]),
        "neg": frozenset(df.loc[df["Negative"] > 0, "w"]),
        "unc": frozenset(df.loc[df["Uncertainty"] > 0, "w"]),
        "lit": frozenset(df.loc[df["Litigious"] > 0, "w"]),
        "con": frozenset(df.loc[df["Constraining"] > 0, "w"]),
    }


def score_text(text: str, lex: dict[str, frozenset[str]]) -> dict[str, float]:
    """Compute Jiang et al. (2019) LM tone (with 3-word negation handling) + CapEx expansion/digestion."""
    if not text or not isinstance(text, str) or len(text) < 50:
        return {
            "total_words": 0.0, "pos_cnt": 0.0, "neg_cnt": 0.0, "unc_cnt": 0.0,
            "lit_cnt": 0.0, "con_cnt": 0.0, "negated_pos_cnt": 0.0,
            "pos_rate": np.nan, "neg_rate": np.nan, "unc_rate": np.nan,
            "caution_rate": np.nan, "net_tone_jiang": np.nan, "net_tone_ratio": np.nan,
            "capex_exp_cnt": 0.0, "capex_dig_cnt": 0.0,
            "capex_exp_rate": np.nan, "capex_dig_rate": np.nan, "capex_overheat_net": np.nan,
        }
    pos_set, neg_set, unc_set, lit_set, con_set = lex["pos"], lex["neg"], lex["unc"], lex["lit"], lex["con"]

    total_words = 0
    pos_cnt = 0
    neg_cnt = 0
    unc_cnt = 0
    lit_cnt = 0
    con_cnt = 0
    negated_pos_cnt = 0

    for sent in SENT_SPLIT_RE.split(text):
        raw_toks = WORD_TOKEN_RE.findall(sent)
        if not raw_toks:
            continue
        toks = [t.lower().replace("'", "") for t in raw_toks]
        n = len(toks)
        total_words += n
        for i, w in enumerate(toks):
            if w in pos_set:
                lookback = toks[max(0, i - 3) : i]
                if any(lb in NEGATION_WORDS for lb in lookback):
                    neg_cnt += 1
                    negated_pos_cnt += 1
                else:
                    pos_cnt += 1
            elif w in neg_set:
                neg_cnt += 1
            if w in unc_set:
                unc_cnt += 1
            if w in lit_set:
                lit_cnt += 1
            if w in con_set:
                con_cnt += 1

    if total_words < 50:
        return {
            "total_words": float(total_words), "pos_cnt": 0.0, "neg_cnt": 0.0, "unc_cnt": 0.0,
            "lit_cnt": 0.0, "con_cnt": 0.0, "negated_pos_cnt": 0.0,
            "pos_rate": np.nan, "neg_rate": np.nan, "unc_rate": np.nan,
            "caution_rate": np.nan, "net_tone_jiang": np.nan, "net_tone_ratio": np.nan,
            "capex_exp_cnt": 0.0, "capex_dig_cnt": 0.0,
            "capex_exp_rate": np.nan, "capex_dig_rate": np.nan, "capex_overheat_net": np.nan,
        }

    exp_cnt = len(CAPEX_EXP_RE.findall(text))
    dig_cnt = len(CAPEX_DIG_RE.findall(text))
    scale_10k = 10_000.0 / total_words

    return {
        "total_words": float(total_words),
        "pos_cnt": float(pos_cnt),
        "neg_cnt": float(neg_cnt),
        "unc_cnt": float(unc_cnt),
        "lit_cnt": float(lit_cnt),
        "con_cnt": float(con_cnt),
        "negated_pos_cnt": float(negated_pos_cnt),
        "pos_rate": pos_cnt / total_words,
        "neg_rate": neg_cnt / total_words,
        "unc_rate": unc_cnt / total_words,
        "caution_rate": (neg_cnt + unc_cnt) / total_words,
        "net_tone_jiang": (pos_cnt - neg_cnt) / total_words,
        "net_tone_ratio": (pos_cnt - neg_cnt) / (pos_cnt + neg_cnt) if (pos_cnt + neg_cnt) > 0 else 0.0,
        "capex_exp_cnt": float(exp_cnt),
        "capex_dig_cnt": float(dig_cnt),
        "capex_exp_rate": exp_cnt * scale_10k,
        "capex_dig_rate": dig_cnt * scale_10k,
        "capex_overheat_net": (exp_cnt - dig_cnt) * scale_10k,
    }


def build_trading_calendar(prices_df: pd.DataFrame) -> pd.DatetimeIndex:
    spy = prices_df[prices_df["symbol"] == "SPY"].sort_values("date")
    return pd.DatetimeIndex(pd.to_datetime(spy["date"]).unique()).sort_values()


def map_effective_close_date(pub_ts: str, trading_days: pd.DatetimeIndex, force_next_day: bool) -> pd.Timestamp:
    """Zero-lookahead mapping from public timestamp to earliest usable market close date."""
    s = str(pub_ts).strip()
    if force_next_day or re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        d = pd.Timestamp(s[:10])
        pos = trading_days.searchsorted(d, side="right")  # strictly AFTER date d
        return trading_days[min(pos, len(trading_days) - 1)]

    # ISO timestamp with timezone (SEC acceptance_date_time in UTC)
    iso = s[:-1] + "+00:00" if s.endswith("Z") else s
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        # Naive timestamp treated conservatively as after-close
        d = pd.Timestamp(dt.date())
        pos = trading_days.searchsorted(d, side="right")
        return trading_days[min(pos, len(trading_days) - 1)]

    et = dt.astimezone(US_EASTERN)
    d = pd.Timestamp(et.date())
    if (et.hour, et.minute) < (16, 0) and d in trading_days:
        return d
    pos = trading_days.searchsorted(d, side="right")
    return trading_days[min(pos, len(trading_days) - 1)]


def add_within_firm_expanding_z(
    df: pd.DataFrame,
    cols: list[str],
    date_col: str = "effective_close_date",
    min_prior: int = 8,
) -> pd.DataFrame:
    """Strictly expanding within-firm z-score, YoY delta, and expanding percentile (ZERO future leakage)."""
    df = df.sort_values(["ticker", date_col]).copy()
    for c in cols:
        df[f"{c}_z"] = np.nan
        df[f"{c}_yoy"] = np.nan
        df[f"{c}_pct"] = np.nan

    for _, grp in df.groupby("ticker", sort=False):
        idxs = grp.index.to_list()
        for c in cols:
            vals = grp[c].to_numpy(dtype=float)
            z_out = np.full(len(vals), np.nan)
            yoy_out = np.full(len(vals), np.nan)
            pct_out = np.full(len(vals), np.nan)
            hist: list[float] = []
            for k, v in enumerate(vals):
                if np.isnan(v):
                    continue
                if len(hist) >= min_prior:
                    arr = np.asarray(hist, dtype=float)
                    mu = float(arr.mean())
                    sd = float(arr.std(ddof=1))
                    if sd > 1e-12:
                        z_out[k] = float(np.clip((v - mu) / sd, -4.0, 4.0))
                    pct_out[k] = float(np.mean(arr <= v))
                if len(hist) >= 4:
                    yoy_out[k] = float(v - hist[-4])
                hist.append(v)
            df.loc[idxs, f"{c}_z"] = z_out
            df.loc[idxs, f"{c}_yoy"] = yoy_out
            df.loc[idxs, f"{c}_pct"] = pct_out
    return df


def aggregate_pit_index(
    event_df: pd.DataFrame,
    obs_dates: pd.DatetimeIndex,
    value_cols: list[str],
    tickers: tuple[str, ...],
    max_stale_days: int = 160,
    min_active_ratio: float = 0.65,
) -> pd.DataFrame:
    """Build strictly point-in-time equal-weighted cohort index at each observation date."""
    sub = event_df[event_df["ticker"].isin(tickers)].sort_values("effective_close_date")
    by_ticker = {t: g for t, g in sub.groupby("ticker")}

    rows: list[dict[str, Any]] = []
    for od in obs_dates:
        row: dict[str, Any] = {"date": od}
        for col in value_cols:
            vals: list[float] = []
            for t in tickers:
                g = by_ticker.get(t)
                if g is None:
                    continue
                avail = g[(g["effective_close_date"] <= od) & g[col].notna()]
                if avail.empty:
                    continue
                last = avail.iloc[-1]
                if (od - last["effective_close_date"]).days <= max_stale_days:
                    vals.append(float(last[col]))
            row[f"{col}_n"] = len(vals)
            # Active cohort requirement: at least ceil(min_active_ratio * cohort) active, or >= 11 for pre-META 17-firm window
            min_req = max(4, int(math.ceil(min_active_ratio * len(tickers))))
            if len(vals) >= min_req:
                row[col] = float(np.mean(vals))
                row[f"{col}_median"] = float(np.median(vals))
                row[f"{col}_pct_pos_z"] = float(np.mean([v > 0 for v in vals]))
                row[f"{col}_pct_hot"] = float(np.mean([v > 1.0 for v in vals]))
            else:
                row[col] = np.nan
                row[f"{col}_median"] = np.nan
                row[f"{col}_pct_pos_z"] = np.nan
                row[f"{col}_pct_hot"] = np.nan
        rows.append(row)
    return pd.DataFrame(rows).set_index("date")


def build_semicap_xbrl_cycle(trading_days: pd.DatetimeIndex) -> pd.DataFrame:
    """Build strict point-in-time SEC XBRL Semiconductor Capital Cycle (Baseline 1).

    Extracts CapEx / Revenue (TTM) and Inventory / Revenue (TTM) strictly on official SEC `filed` dates
    (effective_close_date = next trading day after `filed`), then applies within-firm expanding z-score.
    """
    capex_tags = (
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
        "PurchaseOfPropertyPlantAndEquipment",
        "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
    )
    rev_tags = (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "Revenue",
    )
    inv_tags = ("InventoryNet", "Inventories")

    def _extract_facts(facts_root: dict[str, Any], tags: tuple[str, ...], is_instant: bool) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for ns in ("us-gaap", "ifrs-full"):
            ns_dict = facts_root.get(ns, {})
            for tag in tags:
                if tag not in ns_dict:
                    continue
                units = ns_dict[tag].get("units", {})
                # Prefer USD, then EUR/TWD (ratio CapEx/Rev and Inv/Rev are currency-invariant!)
                chosen_unit = "USD" if "USD" in units else (next(iter(units.keys())) if units else None)
                if not chosen_unit:
                    continue
                for rec in units[chosen_unit]:
                    form = str(rec.get("form") or "")
                    if form not in ("10-K", "10-Q", "20-F", "6-K"):
                        continue
                    filed = str(rec.get("filed") or "")
                    end = str(rec.get("end") or "")
                    val = rec.get("val")
                    if not filed or not end or val is None:
                        continue
                    if is_instant:
                        out.append({"filed": filed, "end": end, "days": 0, "val": float(val), "unit": chosen_unit, "form": form})
                    else:
                        start = str(rec.get("start") or "")
                        if not start:
                            continue
                        dur = (date.fromisoformat(end) - date.fromisoformat(start)).days
                        out.append({"filed": filed, "start": start, "end": end, "days": dur, "val": float(val), "unit": chosen_unit, "form": form})
        return out

    def _ttm_flow_series(facts: list[dict[str, Any]]) -> dict[tuple[str, str], float]:
        """Compute point-in-time TTM flow keyed by (filed, end) using only discrete <=370d periods known on `filed`."""
        # Group by (end, days_bucket) keeping earliest filed value for each (end, days_bucket) -> no restatement lookahead!
        if not facts:
            return {}
        df = pd.DataFrame(facts)
        # Keep annual (330..380d) and quarterly (75..105d) and YTD (165..200d, 255..290d)
        df = df.sort_values("filed")
        # For each filing date, compute quarterly flow for the period ending `end`
        by_end_filed: list[dict[str, Any]] = []
        # Build discrete quarterly values strictly as first reported
        q_flows: dict[str, tuple[str, float]] = {}  # end -> (filed, q_val)
        ytd_map: dict[tuple[str, str], tuple[str, float, int]] = {}  # (start, end) -> (filed, val, days)
        for row in df.to_dict("records"):
            d = row["days"]
            end = row["end"]
            start = row["start"]
            filed = row["filed"]
            val = abs(row["val"]) if row["val"] < 0 else row["val"]  # CapEx sometimes signed negative in IFRS
            if 75 <= d <= 105:
                if end not in q_flows or filed < q_flows[end][0]:
                    q_flows[end] = (filed, val)
            if 165 <= d <= 385:
                key = (start, end)
                if key not in ytd_map or filed < ytd_map[key][0]:
                    ytd_map[key] = (filed, val, d)

        # Derive missing quarters from YTD differences strictly when both YTDs share start date and prior end < end
        for (start, end), (filed, val, d) in sorted(ytd_map.items(), key=lambda x: x[1][0]):
            if end in q_flows:
                continue
            # Look for previous YTD with same start and days roughly d - 90
            prev_cands = [
                (p_end, p_filed, p_val, p_d)
                for (p_s, p_end), (p_filed, p_val, p_d) in ytd_map.items()
                if p_s == start and p_end < end and p_filed <= filed and 70 <= (d - p_d) <= 115
            ]
            if prev_cands:
                prev_cands.sort(key=lambda x: x[0], reverse=True)
                _, _, p_val, _ = prev_cands[0]
                q_flows[end] = (filed, max(0.0, val - p_val))
            elif 330 <= d <= 385:
                # Annual 10-K/20-F fallback: check if 3 quarters sum exists, else record annual directly
                pass

        # Assemble TTM by summing last 4 quarters strictly known on `filed`, OR using annual 330..385d value
        q_list = sorted([(end, f, v) for end, (f, v) in q_flows.items()], key=lambda x: x[0])
        ttm_out: dict[tuple[str, str], float] = {}
        for i in range(3, len(q_list)):
            window = q_list[i - 3 : i + 1]
            # Check dates span ~250..390 days
            span = (date.fromisoformat(window[-1][0]) - date.fromisoformat(window[0][0])).days
            if 240 <= span <= 395:
                end_dt = window[-1][0]
                filed_dt = max(w[1] for w in window)
                ttm_out[(filed_dt, end_dt)] = sum(w[2] for w in window)
        # Also include direct annual filings (e.g. 20-F for FPIs)
        for (_, end), (filed, val, d) in ytd_map.items():
            if 330 <= d <= 385 and (filed, end) not in ttm_out:
                ttm_out[(filed, end)] = val
        return ttm_out

    rows: list[dict[str, Any]] = []
    for ticker in CORE_SEMICAP_TICKERS:
        # Merge primary + predecessor XBRL files
        capex_all: list[dict[str, Any]] = []
        rev_all: list[dict[str, Any]] = []
        inv_all: list[dict[str, Any]] = []
        for fp in sorted(SEC_XBRL_DIR.glob(f"{ticker}_*_facts.json")):
            data = json.loads(fp.read_text(encoding="utf-8"))
            facts = data.get("facts", {})
            capex_all.extend(_extract_facts(facts, capex_tags, is_instant=False))
            rev_all.extend(_extract_facts(facts, rev_tags, is_instant=False))
            inv_all.extend(_extract_facts(facts, inv_tags, is_instant=True))

        capex_ttm = _ttm_flow_series(capex_all)
        rev_ttm = _ttm_flow_series(rev_all)

        # Latest inventory strictly first-reported per end date
        inv_by_end: dict[str, tuple[str, float]] = {}
        for r in sorted(inv_all, key=lambda x: x["filed"]):
            end = r["end"]
            if end not in inv_by_end:
                inv_by_end[end] = (r["filed"], r["val"])

        # Align on common end dates
        capex_by_end: dict[str, tuple[str, float]] = {}
        for (f, e), v in sorted(capex_ttm.items()):
            if e not in capex_by_end or f < capex_by_end[e][0]:
                capex_by_end[e] = (f, v)
        rev_by_end: dict[str, tuple[str, float]] = {}
        for (f, e), v in sorted(rev_ttm.items()):
            if e not in rev_by_end or f < rev_by_end[e][0]:
                rev_by_end[e] = (f, v)

        for end_dt in sorted(set(capex_by_end.keys()) & set(rev_by_end.keys())):
            f_c, c_val = capex_by_end[end_dt]
            f_r, r_val = rev_by_end[end_dt]
            if r_val <= 0:
                continue
            filed_dt = max(f_c, f_r)
            inv_ratio = np.nan
            if end_dt in inv_by_end:
                f_i, i_val = inv_by_end[end_dt]
                filed_dt = max(filed_dt, f_i)
                inv_ratio = i_val / r_val
            eff = map_effective_close_date(filed_dt, trading_days, force_next_day=True)
            rows.append({
                "ticker": ticker,
                "period_end_date": end_dt,
                "filed_date": filed_dt,
                "effective_close_date": eff,
                "capex_ttm": c_val,
                "rev_ttm": r_val,
                "capex_to_rev": c_val / r_val,
                "inv_to_rev": inv_ratio,
            })

    xbrl_df = pd.DataFrame(rows).sort_values(["ticker", "effective_close_date"]).reset_index(drop=True)
    if xbrl_df.empty:
        return xbrl_df
    xbrl_df = add_within_firm_expanding_z(xbrl_df, ["capex_to_rev", "inv_to_rev"], min_prior=8)
    # Composite capital cycle overheating = average of CapEx/Rev z and Inv/Rev z (when both available, else CapEx/Rev z)
    xbrl_df["semicap_cycle_z"] = np.where(
        xbrl_df["inv_to_rev_z"].notna(),
        0.5 * xbrl_df["capex_to_rev_z"] + 0.5 * xbrl_df["inv_to_rev_z"],
        xbrl_df["capex_to_rev_z"],
    )
    return xbrl_df


def newey_west_ols(x: np.ndarray, y: np.ndarray, max_lag: int) -> dict[str, float]:
    """Simple OLS y = a + b*x with Newey-West HAC standard error and two-sided normal p-value."""
    mask = np.isfinite(x) & np.isfinite(y)
    xv, yv = x[mask], y[mask]
    n = len(xv)
    if n < 10 or np.std(xv) < 1e-12:
        return {"n": n, "beta": np.nan, "t_nw": np.nan, "p_nw": np.nan, "r2": np.nan, "spearman": np.nan}

    X = np.column_stack([np.ones(n), xv])
    XtX_inv = np.linalg.inv(X.T @ X)
    coef = XtX_inv @ (X.T @ yv)
    resid = yv - X @ coef
    ss_tot = float(np.sum((yv - yv.mean()) ** 2))
    r2 = 1.0 - float(np.sum(resid ** 2)) / ss_tot if ss_tot > 0 else np.nan

    # Newey-West Bartlett kernel
    S = np.zeros((2, 2))
    for i in range(n):
        u_i = X[i : i + 1].T * resid[i]
        S += u_i @ u_i.T
    for lag in range(1, min(max_lag, n - 1) + 1):
        w = 1.0 - lag / (max_lag + 1.0)
        gamma = np.zeros((2, 2))
        for i in range(lag, n):
            u_i = X[i : i + 1].T * resid[i]
            u_j = X[i - lag : i - lag + 1].T * resid[i - lag]
            gamma += u_i @ u_j.T
        S += w * (gamma + gamma.T)
    cov = XtX_inv @ S @ XtX_inv
    se_b = math.sqrt(max(float(cov[1, 1]), 1e-24))
    t_stat = float(coef[1]) / se_b
    p_val = float(math.erfc(abs(t_stat) / math.sqrt(2.0)))

    # Spearman rank correlation
    rx = pd.Series(xv).rank().to_numpy()
    ry = pd.Series(yv).rank().to_numpy()
    sp = float(np.corrcoef(rx, ry)[0, 1]) if np.std(rx) > 0 and np.std(ry) > 0 else np.nan
    return {"n": int(n), "beta": float(coef[1]), "t_nw": t_stat, "p_nw": p_val, "r2": float(r2), "spearman": sp}


def campbell_thompson_oos_r2(x: np.ndarray, y: np.ndarray, min_train: int = 16, gap: int = 1) -> float:
    """Strictly expanding out-of-sample R^2_OOS (with overlap gap so training never uses overlapping future targets)."""
    mask = np.isfinite(x) & np.isfinite(y)
    xv, yv = x[mask], y[mask]
    n = len(xv)
    if n < min_train + gap + 6:
        return np.nan
    se_model = 0.0
    se_bench = 0.0
    for t in range(min_train + gap, n):
        tr_end = t - gap
        xt, yt = xv[:tr_end], yv[:tr_end]
        if np.std(xt) < 1e-12:
            continue
        X = np.column_stack([np.ones(len(xt)), xt])
        coef = np.linalg.lstsq(X, yt, rcond=None)[0]
        pred = float(coef[0] + coef[1] * xv[t])
        bench = float(yt.mean())
        se_model += (yv[t] - pred) ** 2
        se_bench += (yv[t] - bench) ** 2
    return float(1.0 - se_model / se_bench) if se_bench > 0 else np.nan


def compute_forward_etf_metrics(etf_df: pd.DataFrame, obs_dates: pd.DatetimeIndex) -> pd.DataFrame:
    """Compute forward 1Q (63d), 2Q (126d), 4Q (252d) return & max drawdown from T+1 open (executable!)."""
    df = etf_df.sort_index()
    opens = df["open"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    dates = df.index
    rows: list[dict[str, Any]] = []
    for od in obs_dates:
        pos = dates.searchsorted(od, side="right")  # T+1 executable open!
        rec: dict[str, Any] = {"date": od}
        for label, h in (("1q", 63), ("2q", 126), ("4q", 252)):
            if pos < len(dates) and pos + h < len(dates):
                entry = opens[pos]
                path = closes[pos : pos + h + 1]
                fwd_ret = float(path[-1] / entry - 1.0)
                running_max = np.maximum.accumulate(np.concatenate([[entry], path]))
                dd = np.concatenate([[entry], path]) / running_max - 1.0
                rec[f"fwd_ret_{label}"] = fwd_ret
                rec[f"fwd_mdd_{label}"] = float(dd.min())
            else:
                rec[f"fwd_ret_{label}"] = np.nan
                rec[f"fwd_mdd_{label}"] = np.nan
        rows.append(rec)
    return pd.DataFrame(rows).set_index("date")


def portfolio_stats(daily: pd.DataFrame, trades: list[dict[str, Any]], col: str = "equity") -> dict[str, Any]:
    eq = daily[col].dropna()
    if len(eq) < 20:
        return {}
    ret = eq.pct_change().dropna()
    years = (eq.index[-1] - eq.index[0]).days / 365.25
    total_ret = float(eq.iloc[-1] / eq.iloc[0] - 1.0)
    cagr = float((eq.iloc[-1] / eq.iloc[0]) ** (1.0 / years) - 1.0) if years > 0 else np.nan
    ann_vol = float(ret.std(ddof=1) * math.sqrt(252.0))
    sharpe = float((ret.mean() * 252.0) / ann_vol) if ann_vol > 1e-12 else np.nan
    downside = ret[ret < 0]
    down_vol = float(downside.std(ddof=1) * math.sqrt(252.0)) if len(downside) > 2 else np.nan
    sortino = float((ret.mean() * 252.0) / down_vol) if down_vol and down_vol > 1e-12 else np.nan
    dd = eq / eq.cummax() - 1.0
    max_dd = float(dd.min())
    calmar = float(cagr / abs(max_dd)) if max_dd < -1e-9 else np.nan
    avg_weight = float(daily["weight"].mean()) if col == "equity" else 1.0
    total_turnover = float(sum(t["turnover"] for t in trades)) if col == "equity" else 1.0
    total_fee = float(sum(t["fee"] for t in trades)) if col == "equity" else 0.0001
    return {
        "start": str(eq.index[0].date()),
        "end": str(eq.index[-1].date()),
        "years": round(years, 2),
        "total_ret": round(total_ret, 4),
        "cagr": round(cagr, 4),
        "ann_vol": round(ann_vol, 4),
        "sharpe": round(sharpe, 4),
        "sortino": round(sortino, 4),
        "max_dd": round(max_dd, 4),
        "calmar": round(calmar, 4),
        "avg_weight": round(avg_weight, 4),
        "n_trades": len(trades) if col == "equity" else 1,
        "ann_turnover": round(total_turnover / years, 4) if years > 0 else 0.0,
        "total_fee": round(total_fee, 6),
    }


def make_month_end_ma200_target(etf_df: pd.DataFrame) -> pd.Series:
    """Baseline 2: US Month-End MA200 (evaluate Close >= SMA200 only on last trading day of each month)."""
    close = etf_df["close"]
    ma200 = close.rolling(200, min_periods=200).mean()
    # Identify last trading day of each calendar month
    ym = pd.Series(etf_df.index.to_period("M"), index=etf_df.index)
    is_me = ym != ym.shift(-1)
    target = pd.Series(np.nan, index=etf_df.index, dtype=float)
    me_sig = np.where(close[is_me] >= ma200[is_me], 1.0, 0.0)
    # Only set after MA200 is formed
    me_valid = ma200[is_me].notna()
    target.loc[is_me[is_me].index[me_valid]] = me_sig[me_valid]
    return target.ffill()


def make_quarterly_threshold_target(
    etf_index: pd.DatetimeIndex,
    q_signal: pd.Series,
    threshold: float,
    overheat_weight: float,
) -> pd.Series:
    """Quarterly overheating rule: on each quarter-end date with signal > threshold -> overheat_weight else 1.0."""
    target = pd.Series(np.nan, index=etf_index, dtype=float)
    for dt, val in q_signal.dropna().items():
        if dt in target.index:
            target.loc[dt] = overheat_weight if val > threshold else 1.0
    return target.ffill()


def run_backtest_suite(
    etf_df: pd.DataFrame,
    q_signals: dict[str, pd.Series],
    start_date: str,
    end_date: str,
    fee_bps: float = 1.0,
) -> dict[str, Any]:
    """Run identical-window, identical-engine backtest for all strategies + 3 hard competitors."""
    # Ensure SMA200 is computed on full history BEFORE slicing start_date (zero warmup bias)
    me_ma200_full = make_month_end_ma200_target(etf_df)
    sliced = etf_df.loc[start_date:end_date].copy()

    results: dict[str, Any] = {}
    # Baseline 3: Buy & Hold (100% invested from first executable open)
    bh_target = pd.Series(1.0, index=sliced.index)
    bh_res = simulate(sliced, bh_target, fee_bps=fee_bps, cash_rate=0.0)
    results["baseline3_buy_and_hold"] = portfolio_stats(bh_res.daily, bh_res.trades, col="benchmark")

    # Baseline 2: Month-End MA200
    ma200_t = me_ma200_full.reindex(sliced.index).ffill().fillna(1.0)
    ma200_res = simulate(sliced, ma200_t, fee_bps=fee_bps, cash_rate=0.0)
    results["baseline2_month_end_ma200"] = portfolio_stats(ma200_res.daily, ma200_res.trades)

    # All quarterly threshold strategies (Baseline 1 SemiCap Cycle + Tone signals)
    for name, q_ser in q_signals.items():
        # Step-down to 50% cash on overheating (Z > +1.0)
        t50 = make_quarterly_threshold_target(etf_df.index, q_ser, threshold=1.0, overheat_weight=0.50).reindex(sliced.index).ffill().fillna(1.0)
        r50 = simulate(sliced, t50, fee_bps=fee_bps, cash_rate=0.0)
        results[f"{name}_gt1.0_w50"] = portfolio_stats(r50.daily, r50.trades)

        # Full risk-off to 0% cash on overheating (Z > +1.0)
        t0 = make_quarterly_threshold_target(etf_df.index, q_ser, threshold=1.0, overheat_weight=0.0).reindex(sliced.index).ffill().fillna(1.0)
        r0 = simulate(sliced, t0, fee_bps=fee_bps, cash_rate=0.0)
        results[f"{name}_gt1.0_w0"] = portfolio_stats(r0.daily, r0.trades)

        # Moderate threshold Z > +0.75 -> 50% cash (sensitivity check, pre-registered)
        t75 = make_quarterly_threshold_target(etf_df.index, q_ser, threshold=0.75, overheat_weight=0.50).reindex(sliced.index).ffill().fillna(1.0)
        r75 = simulate(sliced, t75, fee_bps=fee_bps, cash_rate=0.0)
        results[f"{name}_gt0.75_w50"] = portfolio_stats(r75.daily, r75.trades)

        # Incremental overlay on Month-End MA200 (min of MA200 and Tone w50)
        overlay_t = np.minimum(ma200_t.to_numpy(), t50.to_numpy())
        ov_res = simulate(sliced, pd.Series(overlay_t, index=sliced.index), fee_bps=fee_bps, cash_rate=0.0)
        results[f"overlay_ma200_plus_{name}_w50"] = portfolio_stats(ov_res.daily, ov_res.trades)

    return results


def audit_optimism_bias(call_scored: pd.DataFrame, sec_scored: pd.DataFrame) -> dict[str, Any]:
    """Audit R5 Requirement 1: Chronic Executive Optimism Bias & Secular Drift."""
    def _stats(df: pd.DataFrame, tone_col: str, pos_col: str, neg_col: str, date_col: str) -> dict[str, Any]:
        sub = df[[tone_col, pos_col, neg_col, date_col]].dropna().copy()
        years = (pd.to_datetime(sub[date_col]) - pd.Timestamp("2006-01-01")).dt.days / 365.25
        slope = float(np.polyfit(years, sub[tone_col], 1)[0]) if len(sub) > 10 else np.nan
        return {
            "n_docs": int(len(sub)),
            "pct_raw_tone_positive": round(float((sub[tone_col] > 0).mean()), 4),
            "mean_raw_tone": round(float(sub[tone_col].mean()), 6),
            "median_raw_tone": round(float(sub[tone_col].median()), 6),
            "std_raw_tone": round(float(sub[tone_col].std(ddof=1)), 6),
            "mean_pos_rate": round(float(sub[pos_col].mean()), 6),
            "mean_neg_rate": round(float(sub[neg_col].mean()), 6),
            "pos_to_neg_ratio": round(float(sub[pos_col].mean() / max(sub[neg_col].mean(), 1e-9)), 3),
            "secular_trend_per_year": round(slope, 6),
        }

    # Check post-debiasing (expanding z-score)
    z_call = call_scored["net_tone_jiang_z"].dropna()
    z_sec = sec_scored["net_tone_jiang_z"].dropna()
    return {
        "calls_full_raw": _stats(call_scored, "net_tone_jiang", "pos_rate", "neg_rate", "effective_close_date"),
        "calls_prepared_remarks_raw": _stats(call_scored, "prep_net_tone_jiang", "prep_pos_rate", "prep_neg_rate", "effective_close_date"),
        "calls_qa_raw": _stats(call_scored, "qa_net_tone_jiang", "qa_pos_rate", "qa_neg_rate", "effective_close_date"),
        "sec_full_raw": _stats(sec_scored, "net_tone_jiang", "pos_rate", "neg_rate", "effective_close_date"),
        "sec_mda_raw": _stats(sec_scored, "mda_net_tone_jiang", "mda_pos_rate", "mda_neg_rate", "effective_close_date"),
        "calls_debiased_z": {
            "n": int(len(z_call)),
            "mean": round(float(z_call.mean()), 4),
            "median": round(float(z_call.median()), 4),
            "pct_gt_0": round(float((z_call > 0).mean()), 4),
            "pct_gt_1": round(float((z_call > 1.0).mean()), 4),
        },
        "sec_debiased_z": {
            "n": int(len(z_sec)),
            "mean": round(float(z_sec.mean()), 4),
            "median": round(float(z_sec.median()), 4),
            "pct_gt_0": round(float((z_sec > 0).mean()), 4),
            "pct_gt_1": round(float((z_sec > 1.0).mean()), 4),
        },
    }


def audit_exogenous_shocks(
    q_panel: pd.DataFrame,
    call_scored: pd.DataFrame,
    soxx_df: pd.DataFrame,
    xlk_df: pd.DataFrame,
) -> dict[str, Any]:
    """Audit R5 Requirement 2: Forensic trace of exogenous shocks (March 2020 COVID, 2018Q4, 2022, 2025Q1/Q2)."""
    shock_windows = {
        "march_2020_covid": ("2019-06-30", "2020-12-31"),
        "q4_2018_fed_trade": ("2018-03-31", "2019-06-30"),
        "2022_rate_semi_bust": ("2021-06-30", "2023-03-31"),
        "2025_tariff_ai_capex": ("2024-06-30", "2025-12-31"),
    }
    out: dict[str, Any] = {}
    cols_keep = [
        c for c in [
            "call_net_tone_z", "call_capex_z", "call_composite_z",
            "call_prep_z", "call_qa_z", "sec_composite_z", "dual_composite_z",
            "semicap_cycle_z", "soxx_fwd_ret_1q", "soxx_fwd_mdd_1q",
            "soxx_fwd_ret_2q", "xlk_fwd_ret_1q", "xlk_fwd_mdd_1q",
        ]
        if c in q_panel.columns
    ]
    for name, (s, e) in shock_windows.items():
        sub = q_panel.loc[s:e, cols_keep].copy()
        recs = []
        for dt, row in sub.iterrows():
            d = {"quarter_end": str(dt.date())}
            for k, v in row.items():
                d[k] = None if pd.isna(v) else round(float(v), 4)
            recs.append(d)
        out[name] = recs

    # Special granular forensic trace of Jan-May 2020 earnings calls (BEFORE vs AFTER March 2020 crash)
    jan_feb_2020 = call_scored[
        (call_scored["public_timestamp"] >= "2020-01-01") & (call_scored["public_timestamp"] <= "2020-02-21")
    ].sort_values("public_timestamp")
    apr_may_2020 = call_scored[
        (call_scored["public_timestamp"] >= "2020-04-01") & (call_scored["public_timestamp"] <= "2020-05-31")
    ].sort_values("public_timestamp")

    # Actual SOXX/XLK peak-to-trough in Feb-Mar 2020
    covid_soxx = soxx_df.loc["2020-02-01":"2020-04-30"]["close"]
    covid_xlk = xlk_df.loc["2020-02-01":"2020-04-30"]["close"]
    out["march_2020_forensic_detail"] = {
        "soxx_peak_date": str(covid_soxx.idxmax().date()),
        "soxx_trough_date": str(covid_soxx.idxmin().date()),
        "soxx_peak_to_trough_dd": round(float(covid_soxx.min() / covid_soxx.max() - 1.0), 4),
        "xlk_peak_date": str(covid_xlk.idxmax().date()),
        "xlk_trough_date": str(covid_xlk.idxmin().date()),
        "xlk_peak_to_trough_dd": round(float(covid_xlk.min() / covid_xlk.max() - 1.0), 4),
        "pre_crash_calls_jan_feb21_2020": {
            "n_calls": int(len(jan_feb_2020)),
            "mean_net_tone_z": round(float(jan_feb_2020["net_tone_jiang_z"].mean()), 4),
            "mean_capex_z": round(float(jan_feb_2020["capex_overheat_net_z"].mean()), 4),
            "pct_raw_tone_positive": round(float((jan_feb_2020["net_tone_jiang"] > 0).mean()), 4),
            "pct_overheat_z_gt_1": round(float((jan_feb_2020["net_tone_jiang_z"] > 1.0).mean()), 4),
            "sample_calls": [
                {
                    "ticker": r["ticker"],
                    "call_date": str(r["public_timestamp"])[:10],
                    "raw_tone": round(float(r["net_tone_jiang"]), 5),
                    "tone_z": None if pd.isna(r["net_tone_jiang_z"]) else round(float(r["net_tone_jiang_z"]), 3),
                    "capex_z": None if pd.isna(r["capex_overheat_net_z"]) else round(float(r["capex_overheat_net_z"]), 3),
                }
                for r in jan_feb_2020.to_dict("records")
            ],
        },
        "post_bottom_calls_apr_may_2020": {
            "n_calls": int(len(apr_may_2020)),
            "mean_net_tone_z": round(float(apr_may_2020["net_tone_jiang_z"].mean()), 4),
            "mean_capex_z": round(float(apr_may_2020["capex_overheat_net_z"].mean()), 4),
            "pct_raw_tone_positive": round(float((apr_may_2020["net_tone_jiang"] > 0).mean()), 4),
            "pct_tone_z_lt_neg1": round(float((apr_may_2020["net_tone_jiang_z"] < -1.0).mean()), 4),
        },
    }
    return out


def regime_monotonicity_table(q_panel: pd.DataFrame, signal_col: str, ret_col: str, mdd_col: str) -> dict[str, Any]:
    """Expanding regime buckets (Cool <= -0.5, Normal (-0.5, +0.75], Overheated > +0.75) & > +1.0."""
    sub = q_panel[[signal_col, ret_col, mdd_col]].dropna()
    if sub.empty:
        return {}
    buckets = {
        "cool_le_-0.5": sub[sub[signal_col] <= -0.5],
        "normal_-0.5_to_0.75": sub[(sub[signal_col] > -0.5) & (sub[signal_col] <= 0.75)],
        "warm_gt_0.75": sub[sub[signal_col] > 0.75],
        "hot_gt_1.0": sub[sub[signal_col] > 1.0],
    }
    out: dict[str, Any] = {}
    for k, b in buckets.items():
        if len(b) == 0:
            out[k] = {"n": 0}
        else:
            out[k] = {
                "n": int(len(b)),
                "mean_ret": round(float(b[ret_col].mean()), 4),
                "median_ret": round(float(b[ret_col].median()), 4),
                "p10_ret": round(float(b[ret_col].quantile(0.10)), 4),
                "win_rate": round(float((b[ret_col] > 0).mean()), 4),
                "mean_mdd": round(float(b[mdd_col].mean()), 4),
                "worst_mdd": round(float(b[mdd_col].min()), 4),
            }
    return out


def main() -> None:
    RAW_OUT_DIR.mkdir(parents=True, exist_ok=True)
    lex = load_lm_lexicons()
    prices_df = pd.read_parquet(CACHE_DIR / "etf_prices_2005_2026.parquet")
    prices_df["date"] = pd.to_datetime(prices_df["date"])
    trading_days = build_trading_calendar(prices_df)

    # 1. Score US Earnings Call Transcripts (2005-2026)
    print("[1/6] Scoring US Earnings Call Transcripts (Full / Prepared Remarks / Q&A)...")
    calls_df = pd.read_parquet(CACHE_DIR / "us_transcripts_corpus.parquet")
    calls_df = calls_df[calls_df["ticker"].isin(CORE_US_TICKERS)].copy()
    call_records: list[dict[str, Any]] = []
    for row in calls_df.to_dict("records"):
        eff = map_effective_close_date(row["public_timestamp"], trading_days, force_next_day=True)
        # Anti-lookahead assertion: date-only calls MUST be strictly after public_timestamp
        assert eff > pd.Timestamp(str(row["public_timestamp"])[:10]), f"Lookahead violation on call {row['ticker']} {row['public_timestamp']}"
        s_full = score_text(row.get("text", ""), lex)
        s_prep = score_text(row.get("prepared_remarks", ""), lex)
        s_qa = score_text(row.get("qa", ""), lex)
        s_qae = score_text(row.get("qa_exec", ""), lex)
        call_records.append({
            "ticker": row["ticker"],
            "fiscal_year": row["fiscal_year"],
            "fiscal_quarter": row["fiscal_quarter"],
            "period_end_date": row["period_end_date"],
            "public_timestamp": row["public_timestamp"],
            "effective_close_date": eff,
            **s_full,
            "prep_net_tone_jiang": s_prep["net_tone_jiang"],
            "prep_pos_rate": s_prep["pos_rate"],
            "prep_neg_rate": s_prep["neg_rate"],
            "prep_capex_overheat_net": s_prep["capex_overheat_net"],
            "qa_net_tone_jiang": s_qa["net_tone_jiang"],
            "qa_pos_rate": s_qa["pos_rate"],
            "qa_neg_rate": s_qa["neg_rate"],
            "qa_capex_overheat_net": s_qa["capex_overheat_net"],
            "qae_net_tone_jiang": s_qae["net_tone_jiang"],
        })
    call_scored = pd.DataFrame(call_records)
    call_scored = add_within_firm_expanding_z(
        call_scored,
        [
            "net_tone_jiang", "net_tone_ratio", "pos_rate", "caution_rate",
            "capex_exp_rate", "capex_dig_rate", "capex_overheat_net",
            "prep_net_tone_jiang", "qa_net_tone_jiang", "qae_net_tone_jiang",
        ],
        min_prior=8,
    )
    call_scored["composite_z"] = 0.5 * call_scored["net_tone_jiang_z"] + 0.5 * call_scored["capex_overheat_net_z"]
    call_scored.to_parquet(CACHE_DIR / "scored_calls.parquet", index=False)
    print(f"  Scored {len(call_scored):,} calls ({call_scored['public_timestamp'].min()} .. {call_scored['public_timestamp'].max()})")

    # 2. Score Official SEC EDGAR Filings (2016-2025)
    print("[2/6] Scoring Official SEC EDGAR Filings (Full / MD&A)...")
    sec_df = pd.read_parquet(CACHE_DIR / "sec_filings_corpus.parquet")
    sec_df = sec_df[sec_df["ticker"].isin(CORE_US_TICKERS) & (sec_df["text_len"] >= 500)].copy()
    sec_records: list[dict[str, Any]] = []
    for row in sec_df.to_dict("records"):
        eff = map_effective_close_date(row["public_timestamp"], trading_days, force_next_day=False)
        pub_d = pd.Timestamp(str(row["public_timestamp"])[:10])
        assert eff >= pub_d - pd.Timedelta(days=1), f"Lookahead violation on SEC {row['ticker']} {row['public_timestamp']}"
        s_full = score_text(row.get("text", ""), lex)
        mda_txt = row.get("mda", "")
        s_mda = score_text(mda_txt if isinstance(mda_txt, str) and len(mda_txt) >= 500 else row.get("text", ""), lex)
        sec_records.append({
            "ticker": row["ticker"],
            "form_type": row["form_type"],
            "filing_date": row["filing_date"],
            "period_end_date": row["period_end_date"],
            "public_timestamp": row["public_timestamp"],
            "effective_close_date": eff,
            **s_full,
            "mda_used_native": bool(isinstance(mda_txt, str) and len(mda_txt) >= 500),
            "mda_net_tone_jiang": s_mda["net_tone_jiang"],
            "mda_pos_rate": s_mda["pos_rate"],
            "mda_neg_rate": s_mda["neg_rate"],
            "mda_capex_overheat_net": s_mda["capex_overheat_net"],
        })
    sec_scored = pd.DataFrame(sec_records)
    sec_scored = add_within_firm_expanding_z(
        sec_scored,
        [
            "net_tone_jiang", "net_tone_ratio", "pos_rate", "caution_rate",
            "capex_exp_rate", "capex_dig_rate", "capex_overheat_net",
            "mda_net_tone_jiang", "mda_capex_overheat_net",
        ],
        min_prior=6,  # 2016-2017 warmup (6-8 filings) so 2018Q1 starts cleanly with expanding stats
    )
    sec_scored["composite_z"] = 0.5 * sec_scored["mda_net_tone_jiang_z"] + 0.5 * sec_scored["mda_capex_overheat_net_z"]
    sec_scored.to_parquet(CACHE_DIR / "scored_sec.parquet", index=False)
    print(f"  Scored {len(sec_scored):,} SEC filings ({sec_scored['filing_date'].min()} .. {sec_scored['filing_date'].max()})")

    # 3. Build Baseline 1: Point-in-Time SEC XBRL Semiconductor Capital Cycle
    print("[3/6] Building Point-in-Time SEC XBRL Semiconductor Capital Cycle (Baseline 1)...")
    xbrl_df = build_semicap_xbrl_cycle(trading_days)
    xbrl_df.to_parquet(CACHE_DIR / "scored_semicap_xbrl.parquet", index=False)
    print(f"  Built {len(xbrl_df):,} point-in-time XBRL observations across {xbrl_df['ticker'].nunique()} semicap issuers")

    # 4. Assemble Quarterly Observation Panel (Last Trading Day of Each Calendar Quarter, 2008Q1..2025Q4)
    print("[4/6] Assembling Point-in-Time Quarterly Observation Panel...")
    yq = pd.Series(trading_days.to_period("Q"), index=trading_days)
    q_ends = trading_days[yq != yq.shift(-1)]
    q_ends = q_ends[(q_ends >= pd.Timestamp("2008-01-01")) & (q_ends <= pd.Timestamp("2025-12-31"))]

    call_agg = aggregate_pit_index(
        call_scored, q_ends,
        ["net_tone_jiang_z", "capex_overheat_net_z", "composite_z", "prep_net_tone_jiang_z", "qa_net_tone_jiang_z",
         "pos_rate_z", "caution_rate_z", "net_tone_jiang_yoy", "capex_overheat_net_yoy"],
        CORE_US_TICKERS, max_stale_days=150, min_active_ratio=0.65,
    )
    call_tech = aggregate_pit_index(
        call_scored, q_ends, ["net_tone_jiang_z", "capex_overheat_net_z", "composite_z"],
        CORE_TECH_TICKERS, max_stale_days=150, min_active_ratio=0.65,
    )
    call_semi = aggregate_pit_index(
        call_scored, q_ends, ["net_tone_jiang_z", "capex_overheat_net_z", "composite_z"],
        CORE_SEMICAP_TICKERS, max_stale_days=150, min_active_ratio=0.65,
    )
    sec_agg = aggregate_pit_index(
        sec_scored, q_ends,
        ["net_tone_jiang_z", "mda_net_tone_jiang_z", "capex_overheat_net_z", "mda_capex_overheat_net_z", "composite_z"],
        CORE_US_TICKERS, max_stale_days=180, min_active_ratio=0.65,
    )
    xbrl_agg = aggregate_pit_index(
        xbrl_df, q_ends, ["capex_to_rev_z", "inv_to_rev_z", "semicap_cycle_z"],
        CORE_SEMICAP_TICKERS, max_stale_days=220, min_active_ratio=0.50,
    )

    q_panel = pd.DataFrame(index=q_ends)
    q_panel["call_net_tone_z"] = call_agg["net_tone_jiang_z"]
    q_panel["call_capex_z"] = call_agg["capex_overheat_net_z"]
    q_panel["call_composite_z"] = call_agg["composite_z"]
    q_panel["call_prep_z"] = call_agg["prep_net_tone_jiang_z"]
    q_panel["call_qa_z"] = call_agg["qa_net_tone_jiang_z"]
    q_panel["call_caution_z"] = call_agg["caution_rate_z"]
    q_panel["call_yoy_tone"] = call_agg["net_tone_jiang_yoy"]
    q_panel["call_yoy_capex"] = call_agg["capex_overheat_net_yoy"]
    q_panel["call_active_n"] = call_agg["composite_z_n"]
    q_panel["call_tech6_z"] = call_tech["composite_z"]
    q_panel["call_semi12_z"] = call_semi["composite_z"]
    q_panel["sec_net_tone_z"] = sec_agg["mda_net_tone_jiang_z"]
    q_panel["sec_capex_z"] = sec_agg["mda_capex_overheat_net_z"]
    q_panel["sec_composite_z"] = sec_agg["composite_z"]
    q_panel["sec_active_n"] = sec_agg["composite_z_n"]
    q_panel["dual_composite_z"] = 0.5 * q_panel["call_composite_z"] + 0.5 * q_panel["sec_composite_z"]
    q_panel["dual_net_tone_z"] = 0.5 * q_panel["call_net_tone_z"] + 0.5 * q_panel["sec_net_tone_z"]
    q_panel["semicap_cycle_z"] = xbrl_agg["semicap_cycle_z"]
    q_panel["semicap_capex_rev_z"] = xbrl_agg["capex_to_rev_z"]
    q_panel["semicap_inv_rev_z"] = xbrl_agg["inv_to_rev_z"]
    q_panel["semicap_active_n"] = xbrl_agg["semicap_cycle_z_n"]

    # Prepare ETF DataFrames
    etf_dfs: dict[str, pd.DataFrame] = {}
    for sym in ("SOXX", "SMH", "XLK", "QQQ", "SPY"):
        e = prices_df[prices_df["symbol"] == sym].set_index("date").sort_index()
        etf_dfs[sym] = e
        fwd = compute_forward_etf_metrics(e, q_ends)
        for col in fwd.columns:
            q_panel[f"{sym.lower()}_{col}"] = fwd[col]

    # Build synthetic 50% SOXX + 50% XLK daily-rebalanced chain index (pure benchmark basket)
    common_idx = etf_dfs["SOXX"].index.intersection(etf_dfs["XLK"].index)
    soxx_c = etf_dfs["SOXX"].loc[common_idx]
    xlk_c = etf_dfs["XLK"].loc[common_idx]
    basket_ret = 0.5 * soxx_c["close"].pct_change().fillna(0.0) + 0.5 * xlk_c["close"].pct_change().fillna(0.0)
    basket_close = 100.0 * (1.0 + basket_ret).cumprod()
    # Open approximated consistently from overnight gap average
    soxx_oc = (soxx_c["open"] / soxx_c["close"].shift(1) - 1.0).fillna(0.0)
    xlk_oc = (xlk_c["open"] / xlk_c["close"].shift(1) - 1.0).fillna(0.0)
    basket_open = basket_close.shift(1).fillna(100.0) * (1.0 + 0.5 * soxx_oc + 0.5 * xlk_oc)
    etf_dfs["CHAIN_50_50"] = pd.DataFrame({"open": basket_open, "close": basket_close}, index=common_idx)
    fwd_b = compute_forward_etf_metrics(etf_dfs["CHAIN_50_50"], q_ends)
    for col in fwd_b.columns:
        q_panel[f"chain_{col}"] = fwd_b[col]

    q_panel.to_csv(RAW_OUT_DIR / "quarterly_panel_2008_2025.csv")
    q_panel.to_parquet(CACHE_DIR / "quarterly_panel_2008_2025.parquet")

    # 5. Layer 1/2 Predictive Regressions (Newey-West HAC + Campbell-Thompson OOS R^2 + Sub-periods)
    print("[5/6] Running Predictive Regressions & Backtest Suite vs 3 Competitors...")
    predictive_results: dict[str, Any] = {}
    windows_pred = {
        "long_2008_2025": ("2008-03-01", "2025-12-31"),
        "split1_2008_2016": ("2008-03-01", "2016-12-31"),
        "split2_2017_2025": ("2017-01-01", "2025-12-31"),
        "dual_2018_2025": ("2018-01-01", "2025-12-31"),
    }
    signals_to_test = [
        "call_net_tone_z", "call_capex_z", "call_composite_z",
        "call_prep_z", "call_qa_z", "call_tech6_z", "call_semi12_z",
        "sec_net_tone_z", "sec_capex_z", "sec_composite_z",
        "dual_net_tone_z", "dual_composite_z", "semicap_cycle_z",
    ]
    for wname, (ws, we) in windows_pred.items():
        sub = q_panel.loc[ws:we]
        predictive_results[wname] = {}
        for etf_pfx in ("soxx", "xlk", "chain", "smh", "qqq"):
            predictive_results[wname][etf_pfx] = {}
            for sig in signals_to_test:
                sig_res: dict[str, Any] = {}
                for h_lbl, nw_lag, gap in (("1q", 1, 1), ("2q", 3, 2), ("4q", 6, 4)):
                    ret_c = f"{etf_pfx}_fwd_ret_{h_lbl}"
                    mdd_c = f"{etf_pfx}_fwd_mdd_{h_lbl}"
                    ols_r = newey_west_ols(sub[sig].to_numpy(dtype=float), sub[ret_c].to_numpy(dtype=float), max_lag=nw_lag)
                    ols_m = newey_west_ols(sub[sig].to_numpy(dtype=float), sub[mdd_c].to_numpy(dtype=float), max_lag=nw_lag)
                    oos_r2 = campbell_thompson_oos_r2(sub[sig].to_numpy(dtype=float), sub[ret_c].to_numpy(dtype=float), min_train=12, gap=gap)
                    sig_res[h_lbl] = {
                        "ret_ols": {k: (None if (isinstance(v, float) and np.isnan(v)) else round(v, 4)) for k, v in ols_r.items()},
                        "mdd_ols": {k: (None if (isinstance(v, float) and np.isnan(v)) else round(v, 4)) for k, v in ols_m.items()},
                        "oos_r2": None if np.isnan(oos_r2) else round(oos_r2, 4),
                    }
                predictive_results[wname][etf_pfx][sig] = sig_res

    # Regime Monotonicity Tables (2008-2025 & 2018-2025)
    regimes = {
        "long_2008_2025_soxx_2q": {
            sig: regime_monotonicity_table(q_panel.loc["2008-03-01":"2025-12-31"], sig, "soxx_fwd_ret_2q", "soxx_fwd_mdd_2q")
            for sig in ("call_net_tone_z", "call_capex_z", "call_composite_z", "call_qa_z", "semicap_cycle_z")
        },
        "long_2008_2025_soxx_4q": {
            sig: regime_monotonicity_table(q_panel.loc["2008-03-01":"2025-12-31"], sig, "soxx_fwd_ret_4q", "soxx_fwd_mdd_4q")
            for sig in ("call_net_tone_z", "call_capex_z", "call_composite_z", "call_qa_z", "semicap_cycle_z")
        },
        "long_2008_2025_xlk_4q": {
            sig: regime_monotonicity_table(q_panel.loc["2008-03-01":"2025-12-31"], sig, "xlk_fwd_ret_4q", "xlk_fwd_mdd_4q")
            for sig in ("call_net_tone_z", "call_capex_z", "call_composite_z", "call_qa_z", "semicap_cycle_z")
        },
        "dual_2018_2025_soxx_2q": {
            sig: regime_monotonicity_table(q_panel.loc["2018-01-01":"2025-12-31"], sig, "soxx_fwd_ret_2q", "soxx_fwd_mdd_2q")
            for sig in ("call_composite_z", "sec_composite_z", "dual_composite_z", "semicap_cycle_z")
        },
    }

    # Backtest Suite (Exact engine.py: Long-only, 0% cash, 1bp fee, T-close -> T+1 open)
    backtests: dict[str, Any] = {}
    bt_windows = {
        "long_2008_2025": ("2008-03-31", "2025-12-31", ["call_net_tone_z", "call_capex_z", "call_composite_z", "call_qa_z", "call_semi12_z"]),
        "xbrl_common_2012_2025": ("2012-03-30", "2025-12-31", ["semicap_cycle_z", "call_net_tone_z", "call_capex_z", "call_composite_z", "call_qa_z"]),
        "dual_2018_2025": ("2018-03-29", "2025-12-31", ["semicap_cycle_z", "call_net_tone_z", "call_capex_z", "call_composite_z", "sec_composite_z", "dual_composite_z"]),
    }
    for wname, (bs, be, sig_list) in bt_windows.items():
        backtests[wname] = {}
        q_sigs = {s: q_panel[s] for s in sig_list}
        for sym in ("SOXX", "XLK", "CHAIN_50_50", "SMH", "QQQ"):
            backtests[wname][sym] = run_backtest_suite(etf_dfs[sym], q_sigs, bs, be, fee_bps=1.0)

    # 6. Mandatory R5 Audits (Optimism Bias & Exogenous Shock Counterexamples)
    print("[6/6] Running Optimism Bias & Exogenous Shock Audits...")
    optimism_audit = audit_optimism_bias(call_scored, sec_scored)
    shock_audit = audit_exogenous_shocks(q_panel, call_scored, etf_dfs["SOXX"], etf_dfs["XLK"])

    # Signal correlation matrix (check collinearity between Tone, CapEx Tone, SEC Tone, and SemiCap Capital Cycle)
    corr_cols = ["call_net_tone_z", "call_capex_z", "call_composite_z", "call_prep_z", "call_qa_z", "sec_composite_z", "dual_composite_z", "semicap_cycle_z"]
    corr_2018 = q_panel.loc["2018-01-01":"2025-12-31", corr_cols].corr().round(4).to_dict()
    corr_2008 = q_panel.loc["2008-03-01":"2025-12-31", ["call_net_tone_z", "call_capex_z", "call_composite_z", "call_prep_z", "call_qa_z", "semicap_cycle_z"]].corr().round(4).to_dict()

    summary = {
        "schema_version": "us-tech-semicap-tone-study/1",
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "data_summary": {
            "us_calls_total": int(len(call_scored)),
            "us_calls_span": [str(call_scored["public_timestamp"].min()), str(call_scored["public_timestamp"].max())],
            "sec_filings_total": int(len(sec_scored)),
            "sec_filings_span": [str(sec_scored["filing_date"].min()), str(sec_scored["filing_date"].max())],
            "sec_native_mda_rate": round(float(sec_scored["mda_used_native"].mean()), 4),
            "xbrl_semicap_obs": int(len(xbrl_df)),
            "xbrl_semicap_tickers": sorted(xbrl_df["ticker"].unique().tolist()),
            "xbrl_span": [str(xbrl_df["filed_date"].min()), str(xbrl_df["filed_date"].max())],
            "quarterly_panel_rows": int(len(q_panel)),
            "call_valid_quarters_2008_2025": int(q_panel["call_composite_z"].notna().sum()),
            "sec_valid_quarters_2018_2025": int(q_panel.loc["2018-01-01":"2025-12-31", "sec_composite_z"].notna().sum()),
            "xbrl_valid_quarters_2012_2025": int(q_panel.loc["2012-01-01":"2025-12-31", "semicap_cycle_z"].notna().sum()),
        },
        "signal_correlations": {"2008_2025": corr_2008, "2018_2025": corr_2018},
        "optimism_bias_audit": optimism_audit,
        "exogenous_shock_audit": shock_audit,
        "predictive_regressions": predictive_results,
        "regime_monotonicity": regimes,
        "backtests": backtests,
    }
    out_json = RAW_OUT_DIR / "study_results_2026_12_25.json"
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] Saved full empirical results to {out_json}")


if __name__ == "__main__":
    main()
