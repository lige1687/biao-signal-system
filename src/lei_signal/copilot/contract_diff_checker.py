#!/usr/bin/env python3
"""2027-01-01 公募费率新规（证监会公告〔2025〕22号）核心观察池合同修订核查与一键比对脚本。

零第三方依赖（仅 Python 3 标准库 + 可选调用本机 lei-filing）。
支持两种运行模式：
  1) 生成基准/当前快照：
     python3 contract_diff_checker.py --snapshot baseline_2026-12-25.json
  2) 2027-01-01～05 一键复核新公告与费率变动：
     python3 contract_diff_checker.py --diff baseline_2026-12-25.json --out diff_2027-01-02.json
     （也支持离线确定性回归测试：--diff baseline.json --current after.json）
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
import html as html_lib
import json
import math
from pathlib import Path
import re
import ssl
import subprocess
import sys
import time
from typing import Any
import urllib.request
from zoneinfo import ZoneInfo

_CN = ZoneInfo("Asia/Shanghai")
_SSL_CTX = ssl.create_default_context()
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Referer": "https://fundf10.eastmoney.com/",
}


@dataclass(frozen=True)
class WatchlistFund:
    code: str
    name: str
    track: str
    channel: str  # "etf" | "otc_a" | "otc_c" | "otc_enh_a"
    category: str  # "index" | "index_enhanced" | "qdii_index" | "qdii_fof"
    market: str | None = None  # "sh" | "sz" for exchange ETFs/LOFs
    pair_code: str | None = None  # paired A/C or target ETF code
    target_etf: str | None = None


# 36 只系统公开核心观察池（覆盖 A 股宽基、红利、半导体、沪深300指增、港股宽基/科技、美股标普500/纳指100）
CORE_WATCHLIST: tuple[WatchlistFund, ...] = (
    # --- 1. 场内核心 ETF（10 只）---
    WatchlistFund("510300", "华泰柏瑞沪深300ETF", "CN_HS300", "etf", "index", "sh"),
    WatchlistFund("510310", "易方达沪深300ETF", "CN_HS300", "etf", "index", "sh"),
    WatchlistFund("512890", "华泰柏瑞红利低波ETF", "CN_DIVIDEND", "etf", "index", "sh"),
    WatchlistFund("512480", "国联安半导体ETF", "CN_SEMI", "etf", "index", "sh"),
    WatchlistFund("159920", "华夏恒生ETF", "HK_HSI", "etf", "qdii_index", "sz"),
    WatchlistFund("513180", "华夏恒生科技ETF", "HK_TECH", "etf", "qdii_index", "sh"),
    WatchlistFund("513500", "博时标普500ETF", "US_SP500", "etf", "qdii_index", "sh"),
    WatchlistFund("513650", "南方标普500ETF", "US_SP500", "etf", "qdii_index", "sh"),
    WatchlistFund("513100", "国泰纳指100ETF", "US_NDX100", "etf", "qdii_index", "sh"),
    WatchlistFund("513110", "华泰柏瑞纳指100ETF", "US_NDX100", "etf", "qdii_index", "sh"),
    # --- 2. A 股宽基/红利/半导体场外联接 A/C（8 只）---
    WatchlistFund("110020", "易方达沪深300ETF联接A", "CN_HS300", "otc_a", "index", None, "007339", "510310"),
    WatchlistFund("007339", "易方达沪深300ETF联接C", "CN_HS300", "otc_c", "index", None, "110020", "510310"),
    WatchlistFund("007466", "华泰柏瑞红利低波ETF联接A", "CN_DIVIDEND", "otc_a", "index", None, "007467", "512890"),
    WatchlistFund("007467", "华泰柏瑞红利低波ETF联接C", "CN_DIVIDEND", "otc_c", "index", None, "007466", "512890"),
    WatchlistFund("007300", "国联安半导体ETF联接A", "CN_SEMI", "otc_a", "index", None, "007301", "512480"),
    WatchlistFund("007301", "国联安半导体ETF联接C", "CN_SEMI", "otc_c", "index", None, "007300", "512480"),
    WatchlistFund("160119", "南方中证500ETF联接(LOF)A", "CN_CSI500", "otc_a", "index", "sz", "004348", "510500"),
    WatchlistFund("004348", "南方中证500ETF联接C", "CN_CSI500", "otc_c", "index", None, "160119", "510500"),
    # --- 3. A 股沪深300指数增强 A（4 只，来自 enhanced_fund_fees.py）---
    WatchlistFund("000311", "景顺长城沪深300指数增强A", "CN_HS300_ENH", "otc_enh_a", "index_enhanced"),
    WatchlistFund("004881", "中银沪深300指数增强A", "CN_HS300_ENH", "otc_enh_a", "index_enhanced"),
    WatchlistFund("008238", "中泰沪深300指数增强A", "CN_HS300_ENH", "otc_enh_a", "index_enhanced"),
    WatchlistFund("007143", "国投瑞银沪深300指数量化增强A", "CN_HS300_ENH", "otc_enh_a", "index_enhanced"),
    # --- 4. 港股与美股 QDII 场外主力 A/C（14 只，7 对）---
    WatchlistFund("013402", "华夏恒生科技ETF联接(QDII)A", "HK_TECH", "otc_a", "qdii_index", None, "013403", "513180"),
    WatchlistFund("013403", "华夏恒生科技ETF联接(QDII)C", "HK_TECH", "otc_c", "qdii_index", None, "013402", "513180"),
    WatchlistFund("017641", "摩根标普500指数(QDII)人民币A", "US_SP500", "otc_a", "qdii_index", None, "019305", "513650"),
    WatchlistFund("019305", "摩根标普500指数(QDII)人民币C", "US_SP500", "otc_c", "qdii_index", None, "017641", "513650"),
    WatchlistFund("007721", "天弘标普500发起(QDII-FOF)A", "US_SP500", "otc_a", "qdii_fof", None, "007722", "513650"),
    WatchlistFund("007722", "天弘标普500发起(QDII-FOF)C", "US_SP500", "otc_c", "qdii_fof", None, "007721", "513650"),
    WatchlistFund("016452", "南方纳斯达克100指数(QDII)A", "US_NDX100", "otc_a", "qdii_index", None, "016453", "513110"),
    WatchlistFund("016453", "南方纳斯达克100指数(QDII)C", "US_NDX100", "otc_c", "qdii_index", None, "016452", "513110"),
    WatchlistFund("019172", "摩根纳斯达克100指数(QDII)人民币A", "US_NDX100", "otc_a", "qdii_index", None, "019173", "513110"),
    WatchlistFund("019173", "摩根纳斯达克100指数(QDII)人民币C", "US_NDX100", "otc_c", "qdii_index", None, "019172", "513110"),
    WatchlistFund("161125", "易方达标普500指数(QDII-LOF)A", "US_SP500", "otc_a", "qdii_index", "sz", "012860", "513500"),
    WatchlistFund("012860", "易方达标普500指数(QDII-LOF)C", "US_SP500", "otc_c", "qdii_index", None, "161125", "513500"),
    WatchlistFund("270042", "广发纳指100ETF联接(QDII)A", "US_NDX100", "otc_a", "qdii_index", None, "006479", "513100"),
    WatchlistFund("006479", "广发纳指100ETF联接(QDII)C", "US_NDX100", "otc_c", "qdii_index", None, "270042", "513100"),
)

# 分类正则：精准区分「全面费率新规合同修订」vs「仅直销0费率」vs「仅增设T类投顾份额」
_RE_FULL_FEE_REFORM = re.compile(
    r"销售费用管理规定|调整销售费用|调整.*(?:申购|赎回|销售服务)费率|"
    r"(?:修改|修订).*基金合同.*(?:销售费用|费率)|降低.*(?:申购|赎回|销售服务)费率"
)
_RE_DIRECT_SALES = re.compile(r"直销.*(?:销售费用|费率优惠|免收|不收取|零费率)")
_RE_T_SHARE = re.compile(r"(?:增设|新增|增加).*(?:T类|基金投资顾问份额)")


def _http_get(url: str, timeout: float = 12.0, encoding: str = "utf-8", retries: int = 3) -> str:
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
                return resp.read().decode(encoding, errors="replace")
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < retries:
                time.sleep(0.5 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def _strip(raw: str) -> str:
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s+", " ", text).strip()


def _parse_pct(raw: str) -> float | None:
    text = _strip(raw)
    if text in {"无", "不收取", "免收", "免费"}:
        return 0.0
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*%", text)
    return float(m.group(1)) if m else None


def _to_days(num: str, unit: str) -> int:
    n = float(num)
    if unit == "年":
        return int(round(n * 365))
    if unit == "月":
        return int(round(n * 30))
    return int(round(n))


def _extract_tables(html: str) -> dict[str, list[list[str]]]:
    out: dict[str, list[list[str]]] = {}
    cleaned = re.sub(r"<!--.*?-->|<script\b.*?</script>", "", html, flags=re.S | re.I)
    sections = list(re.finditer(r"<h4\b[^>]*>(.*?)</h4>", cleaned, re.S | re.I))
    for i, match in enumerate(sections):
        title = _strip(match.group(1))
        end = sections[i + 1].start() if i + 1 < len(sections) else len(cleaned)
        section = cleaned[match.end():end]
        tbl = re.search(r"<table\b[^>]*>(.*?)</table>", section, flags=re.S | re.I)
        if not tbl:
            continue
        rows = []
        for tr in re.findall(r"<tr\b[^>]*>(.*?)(?=</tr>|<tr\b|</t(?:body|head|foot)>|\Z)", tbl.group(1), flags=re.S | re.I):
            cols = [_strip(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.S | re.I)]
            if cols:
                rows.append(cols)
        if title and rows:
            out[title] = rows
    return out


def parse_jjfl_html(html: str) -> dict[str, Any]:
    tables = _extract_tables(html)
    mgmt = cust = serv = None
    op_rows = tables.get("运作费用") or []
    for row in op_rows:
        for i in range(0, len(row) - 1, 2):
            k, v = row[i], row[i + 1]
            if "管理费率" in k:
                mgmt = _parse_pct(v)
            elif "托管费率" in k:
                cust = _parse_pct(v)
            elif "销售服务费率" in k:
                serv = _parse_pct(v)

    # 交易状态（申购状态/赎回状态/单日累计购买上限）
    tx_status: dict[str, str] = {}
    for row in tables.get("交易状态") or []:
        for i in range(0, len(row) - 1, 2):
            tx_status[row[i]] = row[i + 1]

    # 申购费率（取首档个人小额申购费：标准与1折）
    sub_std = sub_disc = None
    sub_tiers: list[dict[str, Any]] = []
    for key in ("申购费率（前端）", "申购费率"):
        if key in tables:
            for row in tables[key]:
                if len(row) < 2 or "适用金额" in row[0]:
                    continue
                fee_cell = row[-1]
                fixed = re.search(r"每笔\s*([0-9]+(?:\.[0-9]+)?)\s*元", fee_cell)
                if fixed:
                    sub_tiers.append({"label": row[0], "fixed_yuan": float(fixed.group(1))})
                else:
                    pcts = [float(x) for x in re.findall(r"([0-9]+(?:\.[0-9]+)?)\s*%", fee_cell)]
                    if pcts:
                        std = pcts[0]
                        disc = pcts[1] if len(pcts) >= 2 else std
                        sub_tiers.append({"label": row[0], "std_pct": std, "disc_pct": disc})
                        if sub_std is None:
                            sub_std, sub_disc = std, disc
            break

    # 赎回费率阶梯
    redemption_tiers: list[dict[str, Any]] = []
    for key in ("赎回费率",):
        if key in tables:
            for row in tables[key]:
                if len(row) < 2 or "适用期限" in row[0]:
                    continue
                label = row[0]
                rate = _parse_pct(row[-1])
                if rate is None:
                    continue
                if label in {"---", "不限"}:
                    low = 0
                else:
                    m_ge = re.search(r"大于等于\s*([0-9]+(?:\.[0-9]+)?)\s*(?:个)?([天日年月])", label)
                    m_gt = re.search(r"大于(?!等于)\s*([0-9]+(?:\.[0-9]+)?)\s*(?:个)?([天日年月])", label)
                    if m_ge:
                        low = _to_days(m_ge.group(1), m_ge.group(2))
                    elif m_gt:
                        low = _to_days(m_gt.group(1), m_gt.group(2)) + 1
                    elif "小于" in label:
                        low = 0
                    else:
                        continue
                redemption_tiers.append({"min_days": low, "rate_pct": rate, "label": label})

    # 按 min_days 升序整理，提取免赎回费起点
    redemption_tiers.sort(key=lambda x: x["min_days"])
    free_days = next((t["min_days"] for t in redemption_tiers if t["rate_pct"] == 0.0), None)

    return {
        "mgmt_pct": mgmt,
        "cust_pct": cust,
        "serv_pct": serv if serv is not None else 0.0,
        "sub_std_pct": sub_std,
        "sub_disc_pct": sub_disc,
        "sub_tiers": sub_tiers,
        "redemption_tiers": redemption_tiers,
        "free_redemption_days": free_days,
        "purchase_status": tx_status.get("申购状态"),
        "redemption_status": tx_status.get("赎回状态"),
        "daily_cap_raw": tx_status.get("日累计申购限额"),
    }


def classify_amendments(
    fund: WatchlistFund,
    announcements: list[dict[str, str]],
    since_date: str = "2026-10-01",
) -> dict[str, Any]:
    full_hits: list[dict[str, str]] = []
    direct_hits: list[dict[str, str]] = []
    t_share_hits: list[dict[str, str]] = []

    for ann in announcements:
        dt = str(ann.get("date") or "")[:10]
        if dt < since_date:
            continue
        title = str(ann.get("title") or "")
        if _RE_FULL_FEE_REFORM.search(title):
            full_hits.append(ann)
        if _RE_DIRECT_SALES.search(title):
            direct_hits.append(ann)
        if _RE_T_SHARE.search(title):
            t_share_hits.append(ann)

    if fund.channel == "etf":
        status = "ETF_STATUTORY_EXEMPT"
        status_cn = "场内ETF（第10条法定豁免零售赎回/服务费）"
    elif full_hits:
        status = "FULL_FEE_REFORM_AMENDED"
        status_cn = "已发布销售费用新规合同修订公告"
    elif direct_hits and t_share_hits:
        status = "DIRECT_SALES_AND_T_SHARE_ONLY"
        status_cn = "已发直销0费率+T类公告，主份额A/C新规合同待发"
    elif direct_hits:
        status = "DIRECT_SALES_ONLY"
        status_cn = "已发直销0费率公告，主份额A/C新规合同待发"
    elif t_share_hits:
        status = "T_SHARE_ONLY_PENDING_MAIN"
        status_cn = "仅发11月T类份额合同修订，主份额A/C新规合同待发"
    else:
        status = "PENDING_AMENDMENT"
        status_cn = "尚未发布销售费用新规合同修订公告（待12月底/2027年1月波次）"

    return {
        "status": status,
        "status_cn": status_cn,
        "full_fee_reform_notices": full_hits,
        "direct_sales_notices": direct_hits,
        "t_share_notices": t_share_hits,
    }


def fetch_eastmoney_announcements(code: str, page_size: int = 40) -> list[dict[str, str]]:
    url = f"https://api.fund.eastmoney.com/f10/jjgg?fundcode={code}&pageIndex=1&pageSize={page_size}&type=0"
    raw = json.loads(_http_get(url))
    out: list[dict[str, str]] = []
    for row in raw.get("Data") or []:
        aid = str(row.get("ID") or "").strip()
        dt = str(row.get("PUBLISHDATEDesc") or row.get("PUBLISHDATE") or "")[:10]
        title = str(row.get("TITLE") or "").strip()
        if aid and title:
            out.append({
                "date": dt,
                "id": aid,
                "title": title,
                "pdf_url": f"https://pdf.dfcfw.com/pdf/H2_{aid}_1.pdf",
                "source": "eastmoney_jjgg",
            })
    return out


def fetch_lei_filing_notices(code: str, start: str = "2026-11-01") -> list[dict[str, str]]:
    cmd = ["lei-filing", "cn", code, "--type", "all", "--start", start, "--limit", "15", "--json"]
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=15).decode("utf-8", errors="replace")
        doc = json.loads(out)
        res: list[dict[str, str]] = []
        for it in doc.get("items") or []:
            res.append({
                "date": str(it.get("announcement_date") or "")[:10],
                "id": str(it.get("pdf_url") or "")[-20:],
                "title": str(it.get("title") or "").strip(),
                "pdf_url": str(it.get("pdf_url") or ""),
                "source": str(doc.get("source") or "lei-filing"),
            })
        return res
    except Exception:
        return []


def fetch_etf_quotes(funds: tuple[WatchlistFund, ...]) -> dict[str, dict[str, Any]]:
    etfs = [f for f in funds if f.channel == "etf" and f.market]
    syms_list = [f"{f.market}{f.code}" for f in etfs]
    if "sh510500" not in syms_list:
        syms_list.append("sh510500")
    if not syms_list:
        return {}
    syms = ",".join(syms_list)
    url = f"https://qt.gtimg.cn/q={syms}"
    try:
        text = _http_get(url, encoding="gbk")
    except Exception:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for line in text.strip().splitlines():
        m = re.search(r'v_([a-z]{2}\d{6})="(.*)";', line)
        if not m:
            continue
        parts = m.group(2).split("~")
        if len(parts) <= 35:
            continue
        code = parts[2]
        try:
            price = float(parts[3])
        except ValueError:
            continue
        if not math.isfinite(price) or price <= 0:
            continue
        tick_bps = round(0.001 / price * 10000.0, 2)
        out[code] = {
            "price": price,
            "bid1": parts[9],
            "ask1": parts[19],
            "quote_date": f"{parts[30][:4]}-{parts[30][4:6]}-{parts[30][6:8]}" if len(parts[30]) >= 8 else None,
            "one_tick_bps": tick_bps,
            "half_tick_bps": round(tick_bps / 2.0, 2),
        }
    return out


def fetch_one_fund(fund: WatchlistFund, *, check_exchange_filing: bool = True) -> dict[str, Any]:
    jjfl_url = f"https://fundf10.eastmoney.com/jjfl_{fund.code}.html"
    fees: dict[str, Any] = {}
    err: str | None = None
    try:
        fees = parse_jjfl_html(_http_get(jjfl_url))
    except Exception as exc:
        err = f"jjfl_error:{type(exc).__name__}"

    anns: list[dict[str, str]] = []
    try:
        anns = fetch_eastmoney_announcements(fund.code)
    except Exception as exc:
        err = (err + ";" if err else "") + f"jjgg_error:{type(exc).__name__}"

    exchange_anns: list[dict[str, str]] = []
    if check_exchange_filing and fund.market in ("sh", "sz"):
        exchange_anns = fetch_lei_filing_notices(fund.code)

    combined = list(anns)
    seen_titles = {(a["date"], a["title"]) for a in combined}
    for ea in exchange_anns:
        if (ea["date"], ea["title"]) not in seen_titles:
            combined.append(ea)
            seen_titles.add((ea["date"], ea["title"]))

    if fund.channel == "etf" and fees:
        # 场内 ETF 在二级市场买卖只收券商佣金，无场外申赎费；jjfl 里的申赎费率为一级市场实物申赎上限
        fees["primary_market_sub_std_pct"] = fees.get("sub_std_pct")
        fees["primary_market_redemption_tiers"] = fees.get("redemption_tiers")
        fees["sub_std_pct"] = None
        fees["sub_disc_pct"] = None
        fees["redemption_tiers"] = []
        fees["free_redemption_days"] = 0

    amend = classify_amendments(fund, combined)
    return {
        "code": fund.code,
        "name": fund.name,
        "track": fund.track,
        "channel": fund.channel,
        "category": fund.category,
        "market": fund.market,
        "pair_code": fund.pair_code,
        "target_etf": fund.target_etf,
        "jjfl_url": jjfl_url,
        "fees": fees,
        "amendment": amend,
        "exchange_filing_checked": bool(check_exchange_filing and fund.market in ("sh", "sz")),
        "exchange_filing_count": len(exchange_anns),
        "error": err,
    }


def build_snapshot(*, check_exchange_filing: bool = True, max_workers: int = 4) -> dict[str, Any]:
    now = datetime.now(_CN)
    quotes = fetch_etf_quotes(CORE_WATCHLIST)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        rows = list(pool.map(lambda f: fetch_one_fund(f, check_exchange_filing=check_exchange_filing), CORE_WATCHLIST))

    for r in rows:
        if r["code"] in quotes:
            r["market_quote"] = quotes[r["code"]]

    status_counts: dict[str, int] = {}
    for r in rows:
        st = r["amendment"]["status"]
        status_counts[st] = status_counts.get(st, 0) + 1

    return {
        "schema_version": 1,
        "as_of_date": now.date().isoformat(),
        "fetched_at": now.isoformat(timespec="seconds"),
        "regulation": "中国证监会公告〔2025〕22号《公开募集证券投资基金销售费用管理规定》（2026-01-01施行，存量整改截止2027-01-01）",
        "fund_count": len(rows),
        "status_counts": status_counts,
        "reference_etf_quotes": quotes,
        "funds": {r["code"]: r for r in rows},
    }


def _tier_signature(tiers: list[dict[str, Any]] | None) -> list[tuple[int, float]]:
    if not tiers:
        return []
    return [(int(t["min_days"]), float(t["rate_pct"])) for t in tiers]


def diff_snapshots(baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    base_funds = baseline.get("funds") or {}
    curr_funds = current.get("funds") or {}
    changes: list[dict[str, Any]] = []
    still_pending: list[str] = []
    newly_amended: list[str] = []

    for code, curr in curr_funds.items():
        base = base_funds.get(code) or {}
        bf = base.get("fees") or {}
        cf = curr.get("fees") or {}
        ba = base.get("amendment") or {}
        ca = curr.get("amendment") or {}

        fee_diffs: dict[str, dict[str, Any]] = {}
        for k in ("mgmt_pct", "cust_pct", "serv_pct", "sub_std_pct", "sub_disc_pct", "free_redemption_days"):
            if bf.get(k) != cf.get(k):
                fee_diffs[k] = {"before": bf.get(k), "after": cf.get(k)}

        if _tier_signature(bf.get("redemption_tiers")) != _tier_signature(cf.get("redemption_tiers")):
            fee_diffs["redemption_tiers"] = {
                "before": bf.get("redemption_tiers"),
                "after": cf.get("redemption_tiers"),
            }

        old_notice_ids = {
            n.get("id")
            for k in ("full_fee_reform_notices", "direct_sales_notices", "t_share_notices")
            for n in (ba.get(k) or [])
        }
        new_notices = [
            n
            for k in ("full_fee_reform_notices", "direct_sales_notices", "t_share_notices")
            for n in (ca.get(k) or [])
            if n.get("id") not in old_notice_ids
        ]

        status_changed = ba.get("status") != ca.get("status")
        if ca.get("status") == "FULL_FEE_REFORM_AMENDED" and ba.get("status") != "FULL_FEE_REFORM_AMENDED":
            newly_amended.append(code)
        if curr.get("channel") != "etf" and ca.get("status") != "FULL_FEE_REFORM_AMENDED":
            still_pending.append(code)

        if fee_diffs or new_notices or status_changed:
            changes.append({
                "code": code,
                "name": curr.get("name"),
                "channel": curr.get("channel"),
                "status_before": ba.get("status"),
                "status_after": ca.get("status"),
                "fee_diffs": fee_diffs,
                "new_notices": new_notices,
            })

    return {
        "baseline_date": baseline.get("as_of_date"),
        "current_date": current.get("as_of_date"),
        "checked_fund_count": len(curr_funds),
        "changed_count": len(changes),
        "newly_amended_codes": newly_amended,
        "still_pending_otc_codes": still_pending,
        "changes": changes,
    }


def _print_snapshot_summary(snap: dict[str, Any]) -> None:
    print(f"=== 2027 费率新规核心观察池核查快照 ({snap['as_of_date']}) ===")
    print(f"核查基金总数: {snap['fund_count']} | 状态分布: {json.dumps(snap['status_counts'], ensure_ascii=False)}")
    for code, r in snap["funds"].items():
        f = r["fees"]
        st = r["amendment"]["status"]
        tiers = "/".join(f"{t['min_days']}d:{t['rate_pct']}%" for t in (f.get("redemption_tiers") or []))
        print(
            f"  {code} {r['name']:<20} [{r['channel']:<9}] "
            f"run={f.get('mgmt_pct')}+{f.get('cust_pct')}+C{f.get('serv_pct')} "
            f"sub={f.get('sub_std_pct')}/{f.get('sub_disc_pct')} "
            f"red=[{tiers or '-'}] | {st}"
        )


def _print_diff_summary(diff: dict[str, Any]) -> None:
    print(f"=== 2027-01-01 费率新规合同修订 Diff ({diff['baseline_date']} -> {diff['current_date']}) ===")
    print(
        f"核查总数: {diff['checked_fund_count']} | 发生变动: {diff['changed_count']} | "
        f"新发全面合同修订: {len(diff['newly_amended_codes'])} | "
        f"仍待发布场外基金: {len(diff['still_pending_otc_codes'])}"
    )
    for ch in diff["changes"]:
        print(f"  * {ch['code']} {ch['name']}: {ch['status_before']} -> {ch['status_after']}")
        if ch["fee_diffs"]:
            print(f"      费率变动: {json.dumps(ch['fee_diffs'], ensure_ascii=False)}")
        for n in ch["new_notices"]:
            print(f"      新公告: [{n['date']}] {n['title']} ({n['pdf_url']})")
    if diff["still_pending_otc_codes"]:
        print(f"  仍未披露全面合同修订的场外代码({len(diff['still_pending_otc_codes'])}只): {', '.join(diff['still_pending_otc_codes'])}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="2027-01-01 公募费率新规合同修订核查与一键 Diff 工具")
    parser.add_argument("--snapshot", type=Path, help="拉取实时数据并写入快照 JSON 路径")
    parser.add_argument("--diff", type=Path, help="与历史基准快照 JSON 进行一键对比")
    parser.add_argument("--current", type=Path, help="可选：配合 --diff 使用本地 JSON 代替实时抓取（用于离线测试）")
    parser.add_argument("--out", type=Path, help="可选：将 Diff 结果写入 JSON 文件")
    parser.add_argument("--no-exchange-filing", action="store_true", help="跳过 lei-filing 交易所公告二次交叉核对")
    args = parser.parse_args(argv)

    if not args.snapshot and not args.diff:
        parser.error("请至少指定 --snapshot <path> 或 --diff <baseline.json>")

    if args.snapshot:
        snap = build_snapshot(check_exchange_filing=not args.no_exchange_filing)
        args.snapshot.parent.mkdir(parents=True, exist_ok=True)
        args.snapshot.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
        _print_snapshot_summary(snap)
        if not args.diff:
            return 0

    if args.diff:
        baseline = json.loads(args.diff.read_text(encoding="utf-8"))
        if args.current:
            current = json.loads(args.current.read_text(encoding="utf-8"))
        else:
            current = build_snapshot(check_exchange_filing=not args.no_exchange_filing)
        result = diff_snapshots(baseline, current)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        _print_diff_summary(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
