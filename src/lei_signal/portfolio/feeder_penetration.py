"""Read-only two-layer portfolio penetration for ETF feeders and FOF holdings."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
import io
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Callable
from zoneinfo import ZoneInfo

from lei_signal.api.config import sqlite_path
from lei_signal.fundamentals.active_fund_doctor import _direct_session
from lei_signal.fundamentals.feeder_lookthrough import (
    DEFAULT_FEEDER_CATALOG,
    feeder_link,
    multiply_two_layer_weight,
    parse_feeder_target_from_pdf,
)
from lei_signal.fundamentals.fund_disclosures import (
    fetch_quarter_holdings,
    fetch_recent_announcements,
)
from lei_signal.portfolio.disclosure_context import (
    DEFAULT_PATH as DEFAULT_DISCLOSURE_PATH,
    load_disclosures,
)
from lei_signal.portfolio.funddata import classify_market

_CN_TZ = ZoneInfo("Asia/Shanghai")
_CODE6_RE = re.compile(r"^[0-9]{6}$")
_GOLD_FEEDER_RE = re.compile(r"黄金")
_FEEDER_OR_FOF_RE = re.compile(r"联接|聯接|FOF|基金中基金|基金中的基金", re.I)

GOLD_DEVIATION_LABEL = "商品/黄金（偏离不碰黄金约定）"

MARKET_KEYS = ("us", "cn", "hk", "other", "gold", "undisclosed")
MARKET_LABELS = {
    "us": "美股",
    "cn": "A股",
    "hk": "港股",
    "other": "其他海外（韩/台/日）",
    "gold": "黄金",
    "undisclosed": "未披露仓位",
}

_KNOWN_KOREAN_STOCKS = {
    "000660": ("海力士半导体", ("海力士", "SK", "HYNIX")),
    "005930": ("三星电子", ("三星", "SAMSUNG")),
    "009150": ("三星电机", ("三星", "SAMSUNG")),
}

_KNOWN_GOLD_TARGETS: dict[str, tuple[str, str, str]] = {
    "004253": ("518800", "国泰黄金交易型开放式证券投资基金", "国泰黄金"),
    "000218": ("518800", "国泰黄金交易型开放式证券投资基金", "国泰黄金"),
    "000216": ("518880", "华安黄金易交易型开放式证券投资基金", "华安黄金"),
    "000217": ("518880", "华安黄金易交易型开放式证券投资基金", "华安黄金"),
    "002610": ("159937", "博时黄金交易型开放式证券投资基金", "博时黄金"),
    "002611": ("159937", "博时黄金交易型开放式证券投资基金", "博时黄金"),
    "000307": ("159934", "易方达黄金交易型开放式证券投资基金", "易方达黄金"),
    "002963": ("159934", "易方达黄金交易型开放式证券投资基金", "易方达黄金"),
}

_OVERSEAS_ETF_PLAIN_NAMES: dict[str, str] = {
    "SPDR S&P 500 ETF Trust (SPY)": "道富标普500指数基金（美股代码 SPY）",
    "iShares Core S&P 500 ETF (IVV)": "贝莱德安硕核心标普500指数基金（美股代码 IVV）",
    "Vanguard S&P 500 ETF (VOO)": "先锋领航标普500指数基金（美股代码 VOO）",
    "SPDR Portfolio S&P 500 ETF (SPLG)": "道富低费标普500指数基金（美股代码 SPLG）",
    "iShares Core S&P 500 UCITS ETF": "贝莱德安硕核心标普500欧洲版指数基金",
    "Invesco S&P 500 UCITS ETF": "景顺标普500欧洲版指数基金",
}

_CANONICAL_ISSUER_BY_CODE: dict[str, str] = {
    "TSM": "台积电", "2330": "台积电", "000660": "海力士半导体", "009150": "三星电机",
    "00522": "先进太平洋半导体设备", "GOOGL": "谷歌", "GOOG": "谷歌", "300308": "中际旭创",
    "03308": "中际旭创", "COHR": "相干光电", "LITE": "朗美通光电", "BE": "布鲁姆能源",
    "MKSI": "万机仪器", "META": "元宇宙平台", "JP3236330001": "铠侠控股", "285A": "铠侠控股",
    "TSEM": "高塔半导体", "ALAB": "阿斯特拉互联芯片", "CRWD": "群击网络安全",
    "3037": "欣兴电子", "MPWR": "芯源系统", "09988": "阿里巴巴", "BABA": "阿里巴巴",
}

_IND_CHIP = "芯片设计与晶圆制造"
_IND_MEM = "存储芯片与硬盘存储"
_IND_EQP = "半导体设备、封测与检测"
_IND_OPT = "光通信、电路板与算力硬件"
_IND_PWR = "数据中心供电与新能源"
_IND_NET = "互联网平台与云软件"
_IND_CON = "消费电子与智能终端"
_IND_RES = "资源有色、金融、医药与消费"
_IND_OTH = "其他未归类股票"
_IND_FOF = "海外宽基基金层（未拆至单股）"

HARDWARE_INDUSTRIES = frozenset({_IND_CHIP, _IND_MEM, _IND_EQP, _IND_OPT})

_INDUSTRY_BY_CODE: dict[str, str] = {
    code: grp
    for grp, codes in {
        _IND_CHIP: ("NVDA", "TSM", "2330", "INTC", "AMD", "688256", "AVGO", "00981", "TSEM", "MRVL", "ALAB", "2454", "MPWR", "QCOM", "09660", "688347"),
        _IND_MEM: ("603986", "005930", "000660", "688825", "WDC", "STX", "MU", "SNDK", "JP3236330001", "285A"),
        _IND_EQP: ("00522", "ASML", "LRCX", "MKSI", "688012", "002371", "688037", "688361", "688072", "688120", "688082", "300567", "ASX", "688409", "AMAT"),
        _IND_OPT: ("300308", "03308", "300502", "COHR", "LITE", "002463", "300408", "688498", "300548", "601138", "301377", "GLW", "601869", "688519", "688313", "301200", "300570", "301511", "02476", "002384", "009150", "2308", "3037", "920157", "920162", "600183"),
        _IND_PWR: ("BE", "300750", "01211", "TSLA", "301031", "600900"),
        _IND_NET: ("GOOGL", "GOOG", "MSFT", "AMZN", "META", "PANW", "CRWD", "00700", "09988", "BABA", "09999", "03690", "09618", "09888", "01024", "00020"),
        _IND_CON: ("AAPL", "01810", "00992", "000333"),
        _IND_RES: ("601899", "603993", "600111", "601600", "600988", "600489", "000408", "000807", "601168", "603799", "601318", "600036", "600519", "000858", "600887", "002714", "300498", "600809", "000568", "603288", "002311", "605499", "COST", "LLY", "603259"),
    }.items()
    for code in codes
}

_INDUSTRY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (_IND_MEM, ("存储", "闪存", "硬盘", "海力士", "三星电子", "美光", "西部数据", "希捷", "闪迪", "铠侠", "长鑫")),
    (_IND_EQP, ("半导体设备", "制造设备", "检测", "量测", "封装", "阿斯麦", "拉姆", "应用材料", "中微", "北方华创")),
    (_IND_CHIP, ("芯片", "半导体", "晶圆", "英伟达", "台积电", "英特尔", "超威", "寒武纪", "博通", "中芯", "高通", "联发科")),
    (_IND_OPT, ("光通信", "光模块", "光纤", "电路板", "线路板", "覆铜板", "电子材料", "中际旭创", "新易盛", "沪电", "工业富联")),
    (_IND_PWR, ("新能源", "电池", "电力", "光伏", "比亚迪", "特斯拉", "宁德")),
    (_IND_NET, ("互联网", "云服务", "软件", "腾讯", "阿里", "美团", "网易", "京东", "百度", "快手", "微软", "谷歌", "亚马逊")),
    (_IND_CON, ("消费电子", "苹果", "小米", "联想", "家电", "美的")),
    (_IND_RES, ("矿业", "有色", "稀土", "铝业", "黄金", "白酒", "茅台", "五粮液", "乳制品", "银行", "保险", "医药", "牧原", "零售")),
)


def _today_cn() -> date:
    return datetime.now(_CN_TZ).date()


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Open SQLite strictly in read-only URI mode so lab.db is never modified."""
    resolved = db_path.expanduser().resolve()
    conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _r2(v: float) -> float:
    return round(float(v), 2)


def _r4(v: float) -> float:
    return round(float(v), 4)


def is_gold_feeder(code: str, name: str) -> bool:
    """Return True when a holding is a gold ETF feeder or gold commodity fund."""
    if code in _KNOWN_GOLD_TARGETS:
        return True
    return bool(_GOLD_FEEDER_RE.search(name or "") and (_FEEDER_OR_FOF_RE.search(name or "") or "ETF" in (name or "").upper()))


def normalize_stock_market(stock_code: str, stock_name: str, raw_market: str | None) -> tuple[str, bool]:
    """Return normalized market code and whether a Korean 6-digit code was corrected from A-share."""
    code = str(stock_code or "").strip().upper()
    upper_name = str(stock_name or "").strip().upper()
    if code in _KNOWN_KOREAN_STOCKS and any(h.upper() in upper_name for h in _KNOWN_KOREAN_STOCKS[code][1]):
        return "other", (str(raw_market or "").strip().lower() == "cn")
    raw = str(raw_market or "").strip().lower()
    return (raw, False) if raw in {"us", "cn", "hk", "other"} else (classify_market(code), False)


def canonical_issuer_name(stock_code: str, stock_name: str) -> str:
    """Resolve a plain-Chinese canonical company name across dual listings and share classes."""
    code = str(stock_code or "").strip().upper()
    if code in _CANONICAL_ISSUER_BY_CODE:
        return _CANONICAL_ISSUER_BY_CODE[code]
    return re.sub(r"-(?:SW|W|A|C)\s*$", "", str(stock_name or "").strip(), flags=re.IGNORECASE) or code


def classify_industry(stock_code: str, stock_name: str, disclosure_label: str | None = None) -> tuple[str, bool]:
    """Classify a disclosed stock into a plain-Chinese industry group and hardware flag."""
    code = str(stock_code or "").strip().upper()
    if code in _INDUSTRY_BY_CODE:
        grp = _INDUSTRY_BY_CODE[code]
        return grp, grp in HARDWARE_INDUSTRIES
    combined = f"{stock_name or ''} {disclosure_label or ''}"
    for grp, keywords in _INDUSTRY_KEYWORDS:
        if any(kw in combined for kw in keywords):
            return grp, grp in HARDWARE_INDUSTRIES
    return _IND_OTH, False


def infer_overseas_etf_market(etf_name: str) -> str:
    """Infer regional market attribution for an overseas ETF inside an FOF holding."""
    text = (etf_name or "").upper()
    if any(tok in text for tok in ("S&P", "SPDR", "NASDAQ", "QQQ", "SPY", "IVV", "VOO", "SPLG", "RUSSELL", "标普", "纳斯达克", "美国")):
        return "us"
    if any(tok in text for tok in ("HANG SENG", "HSTECH", "恒生", "港股")):
        return "hk"
    if any(tok in text for tok in ("CSI 300", "沪深300", "中证", "A股")):
        return "cn"
    return "other"


def _quarter_end_from_title(title: str) -> str | None:
    m = re.search(r"(20[0-9]{2})\s*年\s*第\s*([1-4一二三四])\s*季度报告", title or "")
    if not m or "摘要" in (title or ""):
        return None
    q_num = "一二三四".index(m.group(2)) + 1 if m.group(2) in "一二三四" else int(m.group(2))
    return f"{m.group(1)}-{('03-31', '06-30', '09-30', '12-31')[q_num - 1]}"


def parse_gold_metal_from_pdf(pdf_bytes: bytes) -> dict[str, Any] | None:
    """Extract the top precious-metal spot holding row from a statutory China gold ETF Q-report PDF."""
    import pypdf

    text = "\n".join(page.extract_text() or "" for page in pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages)
    anchor = next((text[pos : pos + 1200] for kw in ("前五名贵金属投资明细", "贵金属投资明细", "贵金属投资") if (pos := text.find(kw)) != -1), None)
    if not anchor:
        return None
    flat = re.sub(r"\s+\.", ".", re.sub(r"\s+", " ", anchor))
    m = re.search(r"\b1\s+(Au\d+(?:\.\d+)?)\s+\S+\s+[0-9,]+\.[0-9]{2}\s+[0-9,]+\.[0-9]{2}\s+([0-9]{1,2}\.[0-9]{2}|100\.00)\b", flat, re.IGNORECASE)
    if m and 0 < float(m.group(2)) <= 100:
        return {"metal_code": m.group(1), "metal_name": "上海黄金交易所黄金现货合约", "weight_pct": float(m.group(2))}
    fb = re.search(r"贵金属投资\s+[0-9,]+\.[0-9]{2}\s+([0-9]{1,2}\.[0-9]{2}|100\.00)\b", flat)
    if fb and 0 < float(fb.group(1)) <= 100:
        return {"metal_code": "Au9999", "metal_name": "黄金现货合约", "weight_pct": float(fb.group(1))}
    return None


def _fetch_target_etf_top10_live(session: Any, target_code: str, expected_report_date: str | None = None) -> dict[str, Any] | None:
    """Fetch a target ETF's latest quarterly top-10 stocks in memory via public disclosures."""
    quarters: list[dict[str, Any]] = []
    for attempt in range(3):
        try:
            quarters = fetch_quarter_holdings(session, target_code, limit=2)
        except Exception:
            quarters = []
        if quarters:
            break
        if attempt < 2:
            time.sleep(0.45 * (attempt + 1))
    if not quarters:
        return None
    chosen = next((q for q in quarters if expected_report_date and q.get("report_date") == expected_report_date), quarters[0])
    stocks = []
    for row in chosen.get("stocks") or []:
        if not row.get("weight_disclosed", True) or row.get("weight_pct") is None:
            continue
        code, name, w = str(row.get("code") or "").strip(), str(row.get("name") or "").strip(), float(row["weight_pct"])
        if code and name and math.isfinite(w) and 0 <= w <= 100:
            mkt, _ = normalize_stock_market(code, name, None)
            stocks.append({"stock_code": code, "stock_name": name, "market": mkt, "weight_pct": w})
    return {"target_code": target_code, "report_date": chosen.get("report_date"), "report_quarter": chosen.get("quarter"), "source_url": f"https://fundf10.eastmoney.com/ccmx_{target_code}.html", "stocks": stocks}


def _latest_q_report_pdfs(session: Any, fund_code: str) -> list[dict[str, Any]]:
    try:
        notices = fetch_recent_announcements(session, fund_code)
    except Exception:
        return []
    return [r for r in (notices.get("reports") or []) if _quarter_end_from_title(str(r.get("title") or "")) and str(r.get("url") or "").lower().endswith(".pdf")]


def _fetch_gold_feeder_statutory_live(session: Any, feeder_code: str, feeder_name: str) -> dict[str, Any] | None:
    """Fetch two-layer statutory quarterly reports for a gold ETF feeder strictly in memory."""
    q_reports = _latest_q_report_pdfs(session, feeder_code)
    if not q_reports:
        return None
    latest = q_reports[0]
    layer1_date = _quarter_end_from_title(latest["title"])
    try:
        resp = session.get(latest["url"], timeout=15)
        resp.raise_for_status()
        parsed_l1 = parse_feeder_target_from_pdf(resp.content)
    except Exception:
        return None
    if not parsed_l1:
        return None
    target_info = _KNOWN_GOLD_TARGETS.get(feeder_code)
    target_code = target_info[0] if target_info and target_info[2] in str(parsed_l1.get("row_text") or "").replace(" ", "") else None
    result: dict[str, Any] = {
        "feeder_code": feeder_code, "feeder_name": feeder_name,
        "target_etf_code": target_code, "target_etf_name": target_info[1] if target_info else parsed_l1.get("row_text", ""),
        "layer1_report_date": layer1_date, "layer1_published_on": latest.get("date"),
        "layer1_source_url": latest["url"], "layer1_target_weight_pct": float(parsed_l1["target_weight_pct"]),
        "layer2_report_date": None, "layer2_published_on": None, "layer2_source_url": None,
        "layer2_gold_weight_pct": None, "underlying_asset_code": "Au9999", "underlying_asset_name": "上海黄金交易所黄金现货合约",
    }
    if target_code:
        t_reports = _latest_q_report_pdfs(session, target_code)
        chosen_t = next((r for r in t_reports if _quarter_end_from_title(r["title"]) == layer1_date), t_reports[0] if t_reports else None)
        if chosen_t:
            try:
                t_resp = session.get(chosen_t["url"], timeout=15)
                t_resp.raise_for_status()
                parsed_l2 = parse_gold_metal_from_pdf(t_resp.content)
            except Exception:
                parsed_l2 = None
            if parsed_l2:
                result.update({
                    "layer2_report_date": _quarter_end_from_title(chosen_t["title"]),
                    "layer2_published_on": chosen_t.get("date"), "layer2_source_url": chosen_t["url"],
                    "layer2_gold_weight_pct": float(parsed_l2["weight_pct"]),
                    "underlying_asset_code": parsed_l2["metal_code"], "underlying_asset_name": parsed_l2["metal_name"],
                })
    return result


def _load_portfolio_snapshot(db_path: Path) -> dict[str, Any]:
    """Load holdings, latest NAV valuation, groups, and direct top-10 rows in read-only mode."""
    with closing(_connect_readonly(db_path)) as conn:
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "portfolio_holdings" not in tables:
            raise ValueError("持仓数据库缺少持仓主表。")
        h_cols = {r["name"] for r in conn.execute("PRAGMA table_info(portfolio_holdings)")}
        nav_cols = {r["name"] for r in conn.execute("PRAGMA table_info(portfolio_holdings_nav)")} if "portfolio_holdings_nav" in tables else set()
        has_grp = "portfolio_groups" in tables
        grp_key_expr = "COALESCE(h.group_key, '')" if "group_key" in h_cols else "''"
        grp_name_expr = "COALESCE(g.name, '')" if has_grp else "''"
        as_of_expr = "COALESCE(h.as_of, '')" if "as_of" in h_cols else "''"
        shares_expr = "n.implied_shares" if "implied_shares" in nav_cols else "NULL"
        lnav_expr = "n.latest_nav" if "latest_nav" in nav_cols else "NULL"
        ldt_expr = "n.latest_nav_date" if "latest_nav_date" in nav_cols else "NULL"
        grp_join = "LEFT JOIN portfolio_groups g ON h.group_key = g.group_key" if has_grp else ""
        nav_join = "LEFT JOIN portfolio_holdings_nav n ON h.holding_id = n.holding_id" if nav_cols else ""
        h_rows = conn.execute(
            f"SELECT h.holding_id, {grp_key_expr} AS group_key, {grp_name_expr} AS group_name, "
            f"COALESCE(h.code, '') AS code, h.name, h.market_value, {as_of_expr} AS as_of, "
            f"{shares_expr} AS implied_shares, {lnav_expr} AS latest_nav, {ldt_expr} AS latest_nav_date "
            f"FROM portfolio_holdings h {grp_join} {nav_join} ORDER BY h.market_value DESC, h.name"
        ).fetchall()

        top10_by_hid: dict[str, list[dict[str, Any]]] = defaultdict(list)
        top10_by_code: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        if "portfolio_fund_top10" in tables:
            t_cols = {r["name"] for r in conn.execute("PRAGMA table_info(portfolio_fund_top10)")}
            q_col = "report_quarter" if "report_quarter" in t_cols else "''"
            m_col = "market" if "market" in t_cols else "''"
            grouped: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
            for r in conn.execute(f"SELECT holding_id, {q_col} AS report_quarter, report_date, stock_code, stock_name, {m_col} AS market, weight_pct FROM portfolio_fund_top10"):
                rdate = str(r["report_date"] or "")
                grouped[str(r["holding_id"])][rdate].append({
                    "report_quarter": str(r["report_quarter"] or ""), "report_date": rdate,
                    "stock_code": str(r["stock_code"] or "").strip(), "stock_name": str(r["stock_name"] or "").strip(),
                    "market": str(r["market"] or "").strip(), "weight_pct": float(r["weight_pct"] or 0.0),
                })
            for hid, by_date in grouped.items():
                top10_by_hid[hid] = by_date[max(by_date)]

        meta_as_of = ""
        if "portfolio_meta" in tables:
            row = conn.execute("SELECT value FROM portfolio_meta WHERE key = 'as_of'").fetchone()
            meta_as_of = str(row["value"] or "") if row else ""

    holdings, snap_dates, nav_dates = [], set(), set()
    for r in h_rows:
        mv, shares, lnav = float(r["market_value"] or 0.0), r["implied_shares"], r["latest_nav"]
        use_nav = shares is not None and lnav is not None and math.isfinite(float(shares)) and math.isfinite(float(lnav)) and float(shares) > 0 and float(lnav) > 0
        cur_val = float(shares) * float(lnav) if use_nav else mv
        if not math.isfinite(cur_val) or cur_val <= 0:
            continue
        hid, code = str(r["holding_id"]), str(r["code"] or "").strip()
        if r["as_of"]:
            snap_dates.add(str(r["as_of"]))
        if r["latest_nav_date"]:
            nav_dates.add(str(r["latest_nav_date"]))
        rows = top10_by_hid.get(hid, [])
        if code and rows:
            top10_by_code[code] = (rows[0]["report_date"], rows)
        holdings.append({
            "holding_id": hid, "group_key": str(r["group_key"] or ""), "group_name": str(r["group_name"] or ""),
            "code": code, "name": str(r["name"] or "").strip(), "market_value": cur_val,
            "as_of": str(r["as_of"] or ""), "latest_nav_date": str(r["latest_nav_date"] or ""), "direct_top10": rows,
        })
    return {"as_of": meta_as_of or (max(snap_dates) if snap_dates else ""), "snapshot_dates": sorted(snap_dates), "latest_nav_dates": sorted(nav_dates), "holdings": holdings, "top10_by_code": top10_by_code}


def _resolve_target_etf_holdings(target_code: str, expected_date: str | None, ctx: dict[str, Any]) -> dict[str, Any] | None:
    cache_key = f"{target_code}:{expected_date or ''}"
    if cache_key in ctx["target_cache"]:
        return ctx["target_cache"][cache_key]
    resolved = None
    if ctx["target_resolver"] is not None:
        try:
            resolved = ctx["target_resolver"](target_code)
        except Exception:
            resolved = None
    else:
        db_entry = ctx["db_top10_by_code"].get(target_code)
        if db_entry and (not expected_date or db_entry[0] == expected_date):
            resolved = {"target_code": target_code, "report_date": db_entry[0], "source_url": None, "stocks": db_entry[1]}
        if resolved is None:
            disc = ctx["disclosure_records"].get(target_code)
            if disc and disc.get("status") == "available" and (not expected_date or disc.get("report_date") == expected_date):
                resolved = {"target_code": target_code, "report_date": disc.get("report_date"), "source_url": disc.get("source_url"), "stocks": disc.get("holdings") or []}
        if resolved is None and ctx["allow_network"]:
            if not ctx["session_holder"]:
                ctx["session_holder"].append(_direct_session())
            resolved = _fetch_target_etf_top10_live(ctx["session_holder"][0], target_code, expected_report_date=expected_date)
    ctx["target_cache"][cache_key] = resolved
    return resolved


def _pen_rec(holding: dict[str, Any], kind: str, status: str, category: str, note: str, **extra: Any) -> dict[str, Any]:
    rows, mv = holding["direct_top10"], holding["market_value"]
    eff = float(extra.pop("effective_coverage_pct", 0.0))
    l1w, l2c = extra.pop("layer1_weight_pct", None), extra.pop("layer2_coverage_pct", None)
    base = {
        "code": holding["code"], "name": holding["name"], "market_value": _r2(mv),
        "had_direct_top10": bool(rows), "direct_top10_pct": _r4(sum(r["weight_pct"] for r in rows)),
        "direct_report_date": rows[0]["report_date"] if rows else None,
        "penetration_kind": kind, "status": status, "asset_category": category,
        "policy_alert": None, "target_code": None, "target_name": None,
        "layer1_report_date": None, "layer2_report_date": None, "dates_aligned": False,
        "layer1_weight_pct": _r2(l1w) if l1w is not None else None,
        "layer2_coverage_pct": _r2(l2c) if l2c is not None else None,
        "effective_coverage_pct": _r4(eff), "effective_stock_coverage_pct": _r4(extra.pop("effective_stock_coverage_pct", 0.0)),
        "effective_mv": _r2(mv * eff / 100.0), "regional_exposure_mv": {}, "penetrated_stocks": [],
        "overseas_etfs": [], "sources": [], "note": note,
    }
    base.update(extra)
    base["sources"] = [u for u in base["sources"] if u]
    return base


def _penetrate_gold(holding: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    code, name, mv = holding["code"], holding["name"], holding["market_value"]
    statutory = None
    if ctx["gold_resolver"] is not None:
        try:
            statutory = ctx["gold_resolver"](code, name)
        except Exception:
            statutory = None
    elif ctx["allow_network"]:
        if not ctx["session_holder"]:
            ctx["session_holder"].append(_direct_session())
        statutory = _fetch_gold_feeder_statutory_live(ctx["session_holder"][0], code, name)

    if statutory and statutory.get("layer1_target_weight_pct"):
        l1_pct, l1_date = float(statutory["layer1_target_weight_pct"]), statutory.get("layer1_report_date")
        l2_pct, l2_date = statutory.get("layer2_gold_weight_pct"), statutory.get("layer2_report_date")
        aligned = bool(l1_date and l2_date and l1_date == l2_date)
        if l2_pct is not None and aligned:
            eff_pct = multiply_two_layer_weight(l1_pct, float(l2_pct))
            status = "penetrated_gold_two_layer"
            note = f"已按两层同日季报（{l1_date}）穿透：持有目标黄金基金 {statutory.get('target_etf_code') or ''} {l1_pct:.2f}% × 目标基金持有黄金现货合约 {float(l2_pct):.2f}% = {eff_pct:.2f}%；其余 {100.0 - eff_pct:.2f}% 为国债、现金及结算备付金。该持仓属于「{GOLD_DEVIATION_LABEL}」。"
        else:
            eff_pct = l1_pct
            status = "gold_layer2_date_mismatch" if l2_pct is not None else "gold_layer1_only"
            note = f"已核第一层季报（{l1_date}）持有目标黄金基金 {l1_pct:.2f}%，按第一层占比计入黄金类；第二层现货明细未同日对齐。该持仓属于「{GOLD_DEVIATION_LABEL}」。"
        return _pen_rec(
            holding, "gold_commodity_feeder", status, GOLD_DEVIATION_LABEL, note,
            policy_alert="偏离不碰黄金约定", target_code=statutory.get("target_etf_code"),
            target_name=statutory.get("target_etf_name") or "目标黄金指数基金",
            layer1_report_date=l1_date, layer2_report_date=l2_date, dates_aligned=aligned,
            layer1_weight_pct=l1_pct, layer2_coverage_pct=float(l2_pct) if l2_pct is not None else None,
            effective_coverage_pct=eff_pct, regional_exposure_mv={"gold": mv * eff_pct / 100.0},
            sources=[statutory.get("layer1_source_url") or "", statutory.get("layer2_source_url") or ""],
        )
    known = _KNOWN_GOLD_TARGETS.get(code, (None, "目标黄金指数基金", None))
    return _pen_rec(
        holding, "gold_commodity_feeder", "gold_classified_without_live_weights", GOLD_DEVIATION_LABEL,
        f"当前未能读取该黄金联接基金两层季报原件，按基金契约独立归类为「{GOLD_DEVIATION_LABEL}」并计入黄金类，不混入股票或未披露；实际黄金现货占比与现金留存待联网补核。",
        policy_alert="偏离不碰黄金约定", target_code=known[0], target_name=known[1],
        effective_coverage_pct=100.0, regional_exposure_mv={"gold": mv},
    )


def _penetrate_holding(holding: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Penetrate a single feeder or FOF holding to its underlying ETF, stocks, or gold spot."""
    code, name, mv = holding["code"], holding["name"], holding["market_value"]
    if is_gold_feeder(code, name):
        return _penetrate_gold(holding, ctx)

    link, link_err = None, None
    if _CODE6_RE.match(code):
        try:
            link = feeder_link(code, today=ctx["today"], catalog_path=ctx["catalog_path"])
        except ValueError as exc:
            link_err = str(exc)
    if link is None:
        return _pen_rec(holding, "unregistered", "unavailable", "未披露", link_err or "未在已核联接目录中找到目标基金对应关系，保留未披露不凭空猜测。")

    if link["kind"] == "multi_overseas_etf_fof":
        items, reg_mv, etf_total = [], defaultdict(float), 0.0
        for it in link.get("disclosed_overseas_etfs") or []:
            ename, ew = str(it.get("name") or "").strip(), float(it.get("weight_pct") or 0.0)
            if not ename or not math.isfinite(ew) or not 0 < ew <= 100:
                continue
            mkt = infer_overseas_etf_market(ename)
            etf_total += ew
            reg_mv[mkt] += mv * ew / 100.0
            items.append({"etf_name": ename, "plain_name": _OVERSEAS_ETF_PLAIN_NAMES.get(ename, _plain_fund_name(ename)), "weight_pct": _r2(ew), "market": mkt, "exposure_mv": _r2(mv * ew / 100.0)})
        etf_total = min(round(etf_total, 4), 100.0)
        return _pen_rec(
            holding, "multi_overseas_etf_fof", "penetrated_overseas_etf_layer", "海外宽基股票基金组合（美股标普500）",
            f"第一层季报（{link['report_date']}）披露持有 {len(items)} 只海外标普500指数基金合计 {etf_total:.2f}%，已按基金层计入美股暴露；其余 {100.0 - etf_total:.2f}% 保留未披露。因季报未附同日单股明细，不凭猜测拆入个股。",
            target_name=f"多只海外标普500指数基金（共{len(items)}只已核明细）",
            layer1_report_date=link["report_date"], layer1_weight_pct=etf_total,
            effective_coverage_pct=etf_total, regional_exposure_mv=dict(reg_mv), overseas_etfs=items, sources=[link["source_url"]],
        )

    tcode = link["target_etf_code"]
    if tcode == code or feeder_link(tcode, today=ctx["today"], catalog_path=ctx["catalog_path"]) is not None:
        return _pen_rec(holding, "single_target_etf", "blocked_nested_or_cycle", "未披露", "目标基金存在循环或二次嵌套，超出两层安全穿透边界，保留未披露。", target_code=tcode, target_name=link["target_etf_name"], layer1_report_date=link["report_date"], layer1_weight_pct=link["target_weight_pct"], sources=[link["source_url"]])

    tdata = _resolve_target_etf_holdings(tcode, link["report_date"], ctx)
    if not tdata or not tdata.get("stocks"):
        return _pen_rec(holding, "single_target_etf", "layer2_unavailable", "股票联接（目标基金前十待补）", f"已核第一层季报（{link['report_date']}）持有目标基金 {tcode} 占 {link['target_weight_pct']:.2f}%，但目标基金前十大股票明细暂未取得，保留未披露。", target_code=tcode, target_name=link["target_etf_name"], layer1_report_date=link["report_date"], layer2_report_date=tdata.get("report_date") if tdata else None, layer1_weight_pct=link["target_weight_pct"], sources=[link["source_url"]])

    l2_date = tdata.get("report_date")
    if not l2_date or l2_date != link["report_date"]:
        return _pen_rec(holding, "single_target_etf", "layer2_date_mismatch", "股票联接（两层季报日期不一致）", f"第一层联接季报日（{link['report_date']}）与第二层目标基金 {tcode} 季报日（{l2_date}）不同，两层不跨期硬乘，保留未披露。", target_code=tcode, target_name=link["target_etf_name"], layer1_report_date=link["report_date"], layer2_report_date=l2_date, layer1_weight_pct=link["target_weight_pct"], sources=[link["source_url"], tdata.get("source_url") or ""])

    stocks_out, reg_mv, l2_sum, eff_sum = [], defaultdict(float), Decimal("0"), Decimal("0")
    for st in tdata["stocks"]:
        sc, sn, sw = str(st.get("stock_code") or st.get("code") or "").strip(), str(st.get("stock_name") or st.get("name") or "").strip(), float(st.get("weight_pct") or 0.0)
        if not sc or not sn or not math.isfinite(sw) or not 0 <= sw <= 100:
            continue
        eff_w = multiply_two_layer_weight(link["target_weight_pct"], sw)
        mkt, _ = normalize_stock_market(sc, sn, st.get("market"))
        l2_sum += Decimal(str(sw))
        eff_sum += Decimal(str(eff_w))
        amt = mv * eff_w / 100.0
        reg_mv[mkt] += amt
        stocks_out.append({"stock_code": sc, "stock_name": sn, "market": mkt, "target_weight_pct": _r2(sw), "effective_weight_pct": _r4(eff_w), "exposure_mv": _r2(amt)})

    l2_cov = float(l2_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    eff_cov = float(eff_sum.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
    dom_mkt = max(reg_mv.items(), key=lambda kv: kv[1])[0] if reg_mv else "other"
    extra = f" {link['futures_or_derivatives_note']}" if link.get("futures_or_derivatives_note") else ""
    return _pen_rec(
        holding, "single_target_etf", "penetrated_two_layer", f"股票联接（主要暴露：{MARKET_LABELS.get(dom_mkt, '其他')}）",
        f"按两层同日季报（{link['report_date']}）穿透：联接持有目标基金 {tcode} 占 {link['target_weight_pct']:.2f}% × 目标基金前十大合计 {l2_cov:.2f}% = 有效覆盖 {eff_cov:.2f}%；其余 {100.0 - eff_cov:.2f}% 保留未披露。{extra}".strip(),
        target_code=tcode, target_name=link["target_etf_name"], layer1_report_date=link["report_date"], layer2_report_date=l2_date,
        dates_aligned=True, layer1_weight_pct=link["target_weight_pct"], layer2_coverage_pct=l2_cov,
        effective_coverage_pct=eff_cov, effective_stock_coverage_pct=eff_cov,
        regional_exposure_mv=dict(reg_mv), penetrated_stocks=stocks_out, sources=[link["source_url"], tdata.get("source_url") or ""],
    )


def _aggregate_stage(holdings: list[dict[str, Any]], penetrations: dict[str, dict[str, Any]], disc_labels: dict[str, str], *, apply_missing: bool, apply_partial: bool) -> dict[str, Any]:
    """Aggregate coverage, regional split, industry/hardware mix, and core stock exposure."""
    total_mv = sum(h["market_value"] for h in holdings)
    cov_funds = pos_funds = 0
    cov_fund_mv = eff_mv = stock_mv = gold_mv = fof_mv = kr_mv = 0.0
    kr_names: set[str] = set()
    reg_mv: dict[str, float] = {k: 0.0 for k in MARKET_KEYS}
    ind_mv: dict[str, float] = defaultdict(float)
    issuers: dict[str, dict[str, Any]] = {}

    def _add_stock(fcode: str, fmv: float, sc: str, sn: str, rmkt: str | None, w: float, src: str) -> float:
        nonlocal kr_mv
        mkt, fixed = normalize_stock_market(sc, sn, rmkt)
        amt = fmv * w / 100.0
        issuer = canonical_issuer_name(sc, sn)
        if fixed and amt > 0:
            kr_mv += amt
            kr_names.add(issuer)
        reg_mv[mkt] += amt
        igrp, is_hw = classify_industry(sc, sn, disc_labels.get(sc.upper()))
        ind_mv[igrp] += amt
        rec = issuers.setdefault(issuer, {"issuer_name": issuer, "stock_codes": set(), "markets": set(), "industry_group": igrp, "is_semi_hardware": is_hw, "exposure_mv": 0.0, "direct_mv": 0.0, "feeder_penetrated_mv": 0.0, "fund_codes": set()})
        rec["stock_codes"].add(sc)
        rec["markets"].add(mkt)
        rec["exposure_mv"] += amt
        rec["feeder_penetrated_mv" if src == "feeder" else "direct_mv"] += amt
        if amt > 0:
            rec["fund_codes"].add(fcode)
        return amt

    failed = {"unavailable", "blocked_nested_or_cycle", "layer2_unavailable", "layer2_date_mismatch"}
    for h in holdings:
        hid, mv, direct = h["holding_id"], h["market_value"], h["direct_top10"]
        pen = penetrations.get(hid)
        if not direct:
            if apply_missing and pen and pen["status"] not in failed:
                cov_funds += 1
                cov_fund_mv += mv
                eff = 0.0
                if pen["penetration_kind"] == "single_target_etf":
                    eff = sum(_add_stock(h["code"], mv, s["stock_code"], s["stock_name"], s["market"], s["effective_weight_pct"], "feeder") for s in pen["penetrated_stocks"])
                    stock_mv += eff
                elif pen["penetration_kind"] == "gold_commodity_feeder":
                    eff = pen["regional_exposure_mv"].get("gold", 0.0)
                    reg_mv["gold"] += eff
                    ind_mv[GOLD_DEVIATION_LABEL] += eff
                    gold_mv += eff
                elif pen["penetration_kind"] == "multi_overseas_etf_fof":
                    for mkt, amt in pen["regional_exposure_mv"].items():
                        reg_mv[mkt] += amt
                        eff += amt
                    ind_mv[_IND_FOF] += eff
                    fof_mv += eff
                pos_funds += int(eff > 0)
                eff_mv += eff
                reg_mv["undisclosed"] += max(0.0, mv - eff)
            else:
                reg_mv["undisclosed"] += mv
            continue

        cov_funds += 1
        cov_fund_mv += mv
        upgrade = bool(apply_partial and pen and pen["penetration_kind"] == "single_target_etf" and pen["status"] == "penetrated_two_layer")
        eff = 0.0
        if upgrade:
            if direct[0]["report_date"] == pen["layer1_report_date"]:
                eff += sum(_add_stock(h["code"], mv, r["stock_code"], r["stock_name"], r["market"], r["weight_pct"], "direct") for r in direct)
            eff += sum(_add_stock(h["code"], mv, s["stock_code"], s["stock_name"], s["market"], s["effective_weight_pct"], "feeder") for s in pen["penetrated_stocks"])
        else:
            eff = sum(_add_stock(h["code"], mv, r["stock_code"], r["stock_name"], r["market"], r["weight_pct"], "direct") for r in direct)
        pos_funds += int(eff > 0)
        stock_mv += eff
        eff_mv += eff
        reg_mv["undisclosed"] += max(0.0, mv - eff)

    pct = lambda v: _r2(v / total_mv * 100.0) if total_mv > 0 else 0.0
    hw_mv = sum(v for k, v in ind_mv.items() if k in HARDWARE_INDUSTRIES)
    ind_rows = [
        {"industry_group": grp, "is_semi_hardware": grp in HARDWARE_INDUSTRIES, "amount_yuan": _r2(val), "portfolio_pct": pct(val), "share_of_penetrated_pct": _r2(val / eff_mv * 100.0) if eff_mv > 0 else 0.0}
        for grp, val in sorted(ind_mv.items(), key=lambda kv: kv[1], reverse=True) if val > 0.004
    ] + [{"industry_group": "未披露仓位（前十以外持仓/现金/债券/衍生品）", "is_semi_hardware": False, "amount_yuan": _r2(reg_mv["undisclosed"]), "portfolio_pct": pct(reg_mv["undisclosed"]), "share_of_penetrated_pct": None}]

    top_stocks = [
        {
            "issuer_name": it["issuer_name"], "stock_codes": sorted(it["stock_codes"]), "markets": sorted(it["markets"]),
            "industry_group": it["industry_group"], "is_semi_hardware": it["is_semi_hardware"],
            "exposure_mv": _r2(it["exposure_mv"]), "portfolio_pct": pct(it["exposure_mv"]),
            "share_of_disclosed_stocks_pct": _r2(it["exposure_mv"] / stock_mv * 100.0) if stock_mv > 0 else 0.0,
            "direct_mv": _r2(it["direct_mv"]), "feeder_penetrated_mv": _r2(it["feeder_penetrated_mv"]), "fund_count": len(it["fund_codes"]),
        }
        for it in sorted(issuers.values(), key=lambda x: x["exposure_mv"], reverse=True)[:15] if it["exposure_mv"] > 0.004
    ]
    return {
        "total_holdings_count": len(holdings), "total_mv_yuan": _r2(total_mv),
        "covered_fund_count": cov_funds, "positive_weight_fund_count": pos_funds,
        "covered_fund_pct": _r2(cov_funds / len(holdings) * 100.0) if holdings else 0.0,
        "covered_fund_mv_yuan": _r2(cov_fund_mv), "covered_fund_mv_pct": pct(cov_fund_mv),
        "effective_penetrated_mv_yuan": _r2(eff_mv), "effective_penetrated_pct": pct(eff_mv),
        "stock_top10_penetrated_mv_yuan": _r2(stock_mv), "stock_top10_penetrated_pct": pct(stock_mv),
        "gold_penetrated_mv_yuan": _r2(gold_mv), "gold_penetrated_pct": pct(gold_mv),
        "overseas_etf_layer_mv_yuan": _r2(fof_mv), "overseas_etf_layer_pct": pct(fof_mv),
        "undisclosed_mv_yuan": _r2(reg_mv["undisclosed"]), "undisclosed_pct": pct(reg_mv["undisclosed"]),
        "semi_hardware_mv_yuan": _r2(hw_mv), "semi_hardware_portfolio_pct": pct(hw_mv),
        "semi_hardware_share_of_disclosed_stocks_pct": _r2(hw_mv / stock_mv * 100.0) if stock_mv > 0 else 0.0,
        "korean_market_corrected_mv_yuan": _r2(kr_mv), "korean_market_corrected_issuers": sorted(kr_names),
        "regions": {k: {"label": MARKET_LABELS[k], "amount_yuan": _r2(reg_mv[k]), "portfolio_pct": pct(reg_mv[k])} for k in MARKET_KEYS},
        "industries": ind_rows, "top_core_stocks": top_stocks,
    }


def _compute_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    return {
        "covered_fund_count_delta": after["covered_fund_count"] - before["covered_fund_count"],
        "covered_fund_mv_delta_yuan": _r2(after["covered_fund_mv_yuan"] - before["covered_fund_mv_yuan"]),
        "covered_fund_mv_delta_pct_pts": _r2(after["covered_fund_mv_pct"] - before["covered_fund_mv_pct"]),
        "effective_penetrated_delta_yuan": _r2(after["effective_penetrated_mv_yuan"] - before["effective_penetrated_mv_yuan"]),
        "effective_penetrated_delta_pct_pts": _r2(after["effective_penetrated_pct"] - before["effective_penetrated_pct"]),
        "semi_hardware_delta_yuan": _r2(after["semi_hardware_mv_yuan"] - before["semi_hardware_mv_yuan"]),
        "semi_hardware_delta_pct_pts": _r2(after["semi_hardware_portfolio_pct"] - before["semi_hardware_portfolio_pct"]),
        "regions": {
            k: {
                "label": MARKET_LABELS[k],
                "before_yuan": before["regions"][k]["amount_yuan"], "after_yuan": after["regions"][k]["amount_yuan"],
                "delta_yuan": _r2(after["regions"][k]["amount_yuan"] - before["regions"][k]["amount_yuan"]),
                "before_pct": before["regions"][k]["portfolio_pct"], "after_pct": after["regions"][k]["portfolio_pct"],
                "delta_pct_pts": _r2(after["regions"][k]["portfolio_pct"] - before["regions"][k]["portfolio_pct"]),
            }
            for k in MARKET_KEYS
        },
    }


def analyze_portfolio_penetration(
    db_path: Path | None = None,
    *,
    today: date | None = None,
    catalog_path: Path = DEFAULT_FEEDER_CATALOG,
    disclosure_path: Path = DEFAULT_DISCLOSURE_PATH,
    allow_network: bool = True,
    include_partial_feeders: bool = False,
    target_resolver: Callable[[str], dict[str, Any] | None] | None = None,
    gold_resolver: Callable[[str, str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Run read-only full-portfolio penetration comparing direct-only vs feeder/FOF look-through."""
    path = Path(db_path) if db_path is not None else Path(sqlite_path())
    if not path.expanduser().is_file():
        return {"ok": False, "error": "未找到持仓数据库文件。"}

    current = today or _today_cn()
    try:
        snapshot = _load_portfolio_snapshot(path)
    except (sqlite3.Error, ValueError, OSError) as exc:
        return {"ok": False, "error": f"持仓数据库只读读取失败：{exc}"}

    holdings = snapshot["holdings"]
    if not holdings:
        return {"ok": False, "error": "持仓数据库中暂无持仓记录。"}

    disc_catalog = load_disclosures(disclosure_path, today=current)
    disc_labels = {
        str(item["stock_code"]).strip().upper(): str(item["industry_label"])
        for rec in disc_catalog.records.values() if rec.get("status") == "available"
        for item in (rec.get("holdings") or []) if item.get("stock_code") and item.get("industry_label")
    }
    ctx = {
        "today": current, "catalog_path": catalog_path, "db_top10_by_code": snapshot["top10_by_code"],
        "disclosure_records": disc_catalog.records, "target_resolver": target_resolver,
        "gold_resolver": gold_resolver, "allow_network": allow_network, "session_holder": [], "target_cache": {},
    }

    penetrations: dict[str, dict[str, Any]] = {}
    missing_items: list[dict[str, Any]] = []
    partial_items: list[dict[str, Any]] = []
    try:
        for h in holdings:
            if not h["direct_top10"]:
                item = _penetrate_holding(h, ctx)
                penetrations[h["holding_id"]] = item
                missing_items.append(item)
            elif _CODE6_RE.match(h["code"]):
                try:
                    reg_link = feeder_link(h["code"], today=current, catalog_path=catalog_path)
                except ValueError:
                    reg_link = None
                if reg_link and reg_link["kind"] == "single_target_etf":
                    item = _penetrate_holding(h, ctx)
                    penetrations[h["holding_id"]] = item
                    partial_items.append(item)
    finally:
        for sess in ctx["session_holder"]:
            try:
                sess.close()
            except Exception:
                pass

    before = _aggregate_stage(holdings, penetrations, disc_labels, apply_missing=False, apply_partial=False)
    after = _aggregate_stage(holdings, penetrations, disc_labels, apply_missing=True, apply_partial=include_partial_feeders)
    delta = _compute_delta(before, after)

    partial_audit = None
    if partial_items:
        full_p = _aggregate_stage(holdings, penetrations, disc_labels, apply_missing=True, apply_partial=True)
        partial_audit = {
            "count": len(partial_items), "applied_in_main_after": include_partial_feeders,
            "additional_effective_mv_yuan": _r2(full_p["effective_penetrated_mv_yuan"] - after["effective_penetrated_mv_yuan"]),
            "full_all_feeders_effective_mv_yuan": full_p["effective_penetrated_mv_yuan"],
            "full_all_feeders_effective_pct": full_p["effective_penetrated_pct"],
            "items": [
                {
                    "code": it["code"], "name": it["name"], "market_value": it["market_value"],
                    "direct_top10_pct": it["direct_top10_pct"], "direct_report_date": it["direct_report_date"],
                    "target_code": it["target_code"], "layer1_report_date": it["layer1_report_date"],
                    "layer2_report_date": it["layer2_report_date"], "target_effective_pct": it["effective_coverage_pct"],
                    "status": it["status"],
                }
                for it in partial_items
            ],
        }

    gold_alerts = [
        {
            "code": it["code"], "name": it["name"], "market_value": it["market_value"],
            "asset_category": it["asset_category"], "effective_gold_mv": it["effective_mv"],
            "effective_gold_pct": it["effective_coverage_pct"],
            "layer1_report_date": it["layer1_report_date"], "layer2_report_date": it["layer2_report_date"],
        }
        for it in missing_items if it["penetration_kind"] == "gold_commodity_feeder"
    ]

    gaps: list[str] = []
    if after["korean_market_corrected_mv_yuan"] > 0:
        names = "、".join(after["korean_market_corrected_issuers"])
        gaps.append(f"市场归属纠偏：已将 6 位韩国代码股票（{names}，合计 {after['korean_market_corrected_mv_yuan']:,.2f} 元）从 A 股纠偏归入其他海外市场（韩/台/日）。")
    for it in missing_items:
        if it["penetration_kind"] == "multi_overseas_etf_fof":
            gaps.append(f"{it['code']} {it['name']}：第一层已穿透至 {len(it['overseas_etfs'])} 只海外标普500指数基金（{it['layer1_weight_pct']:.2f}% 计入美股），因季报未附同日单股明细，未拆入个股与行业排行。")
        elif it["status"] not in {"penetrated_two_layer", "penetrated_gold_two_layer"}:
            gaps.append(f"{it['code']} {it['name']}：{it['note']}")
    if partial_audit and not include_partial_feeders and partial_audit["additional_effective_mv_yuan"] > 0:
        gaps.append(f"另核出 {partial_audit['count']} 只已在直持表留有零星或旧期记录的联接基金；若一并穿透其目标基金，全组合有效穿透金额可再增 {partial_audit['additional_effective_mv_yuan']:,.2f} 元（升至 {partial_audit['full_all_feeders_effective_pct']:.2f}%）。")
    gaps.append("季报时滞边界：底层持仓以法定季报截止日为准，组合市值为最新净值口径，季报后调仓与前十以外仓位均保留未披露。")

    return {
        "ok": True, "as_of": snapshot["as_of"],
        "snapshot_dates": snapshot["snapshot_dates"], "latest_nav_dates": snapshot["latest_nav_dates"],
        "mode": "all_registered_feeders" if include_partial_feeders else "missing_top10_feeders",
        "before": before, "after": after, "delta": delta,
        "missing_feeders": missing_items, "gold_deviation_alerts": gold_alerts,
        "partial_feeder_audit": partial_audit, "gaps_and_boundaries": gaps,
    }


def _plain_fund_name(name: str) -> str:
    """Replace technical fund suffixes with plain Chinese descriptions for user-facing output."""
    text = str(name or "")
    for src, dst in (("(QDII-FOF)", "（跨境基金中基金）"), ("(QDII-LOF)", "（跨境上市开放式基金）"), ("(QDII)", "（跨境投资）"), ("（QDII）", "（跨境投资）"), ("ETF联接", "场内指数联接"), ("ETF发起联接", "场内指数发起联接"), ("ETF", "场内指数基金")):
        text = text.replace(src, dst)
    return text


def format_penetration_report(result: dict[str, Any]) -> str:
    """Format a plain-Chinese human-readable summary with zero jargon or file chatter."""
    if not result.get("ok"):
        return f"持仓穿透失败：{result.get('error', '未知错误')}"
    b, a, d, missing = result["before"], result["after"], result["delta"], result["missing_feeders"]
    n_total = a["total_holdings_count"]
    lines = [
        f"全组合 {n_total} 只持仓穿透汇总（持仓快照 {result['as_of'] or '未标注'}，总市值 {a['total_mv_yuan']:,.2f} 元）",
        "",
        f"一、补全 {len(missing)} 只无直持记录联接/基金中基金前后对比",
        f"· 覆盖基金只数：{b['covered_fund_count']}/{n_total} 只（{b['covered_fund_pct']:.2f}%） -> {a['covered_fund_count']}/{n_total} 只（{a['covered_fund_pct']:.2f}%，变化 {d['covered_fund_count_delta']:+d} 只）",
        f"· 覆盖基金总市值：{b['covered_fund_mv_yuan']:,.2f} 元（{b['covered_fund_mv_pct']:.2f}%） -> {a['covered_fund_mv_yuan']:,.2f} 元（{a['covered_fund_mv_pct']:.2f}%，变化 {d['covered_fund_mv_delta_yuan']:+,.2f} 元 / {d['covered_fund_mv_delta_pct_pts']:+.2f} 个百分点）",
        f"· 真实有效穿透市值（按底层权重折算，不虚放大到百分百）：{b['effective_penetrated_mv_yuan']:,.2f} 元（{b['effective_penetrated_pct']:.2f}%） -> {a['effective_penetrated_mv_yuan']:,.2f} 元（{a['effective_penetrated_pct']:.2f}%，变化 {d['effective_penetrated_delta_yuan']:+,.2f} 元 / {d['effective_penetrated_delta_pct_pts']:+.2f} 个百分点）",
        f"  其中补全后拆解：前十大股票明细 {a['stock_top10_penetrated_mv_yuan']:,.2f} 元（{a['stock_top10_penetrated_pct']:.2f}%） + 黄金现货两层穿透 {a['gold_penetrated_mv_yuan']:,.2f} 元（{a['gold_penetrated_pct']:.2f}%） + 海外标普500基金层 {a['overseas_etf_layer_mv_yuan']:,.2f} 元（{a['overseas_etf_layer_pct']:.2f}%）；其余未披露仓位 {a['undisclosed_mv_yuan']:,.2f} 元（{a['undisclosed_pct']:.2f}%）。",
        "· 真实地域与资产类别变化（按全组合总市值占比）：",
    ]
    for k in MARKET_KEYS:
        rd = d["regions"][k]
        lines.append(f"  - {rd['label']}：{rd['before_yuan']:,.2f} 元（{rd['before_pct']:.2f}%） -> {rd['after_yuan']:,.2f} 元（{rd['after_pct']:.2f}%，{rd['delta_yuan']:+,.2f} 元 / {rd['delta_pct_pts']:+.2f} 个百分点）")

    lines.extend(["", f"二、{len(missing)} 只无直持记录联接/基金中基金逐只穿透明细"])
    for idx, it in enumerate(missing, 1):
        fname = _plain_fund_name(it["name"])
        target_desc = f"{it['target_code']} {_plain_fund_name(it['target_name'] or '')}".strip() if it.get("target_code") else _plain_fund_name(it.get("target_name") or "未核实目标基金")
        d1 = it["layer1_report_date"] or "未披露"
        d2 = it["layer2_report_date"] or ("无同日单股明细" if it["penetration_kind"] == "multi_overseas_etf_fof" else "未披露")
        w1 = f"{it['layer1_weight_pct']:.2f}%" if it["layer1_weight_pct"] is not None else "未知"
        w2 = f"{it['layer2_coverage_pct']:.2f}%" if it["layer2_coverage_pct"] is not None else ("未拆单股" if it["penetration_kind"] == "multi_overseas_etf_fof" else "待核")
        eff_desc = f"按契约整只归入黄金（{it['effective_mv']:,.2f} 元，两层季报比例待核）" if it["status"] == "gold_classified_without_live_weights" else f"{it['effective_coverage_pct']:.2f}%（{it['effective_mv']:,.2f} 元）"
        tag = f"｜提醒：{it['asset_category']}" if it.get("policy_alert") else f"｜归类：{it['asset_category']}"
        lines.append(f"{idx}. {it['code']} {fname}｜持有 {it['market_value']:,.2f} 元｜目标：{target_desc}{tag}")
        lines.append(f"   两层季报日：第一层 {d1} / 第二层 {d2}｜第一层占比 {w1}｜第二层覆盖 {w2}｜穿透后有效覆盖 {eff_desc}")
        if it["overseas_etfs"]:
            brief = "、".join(f"{e['plain_name']} {e['weight_pct']:.2f}%" for e in it["overseas_etfs"])
            lines.append(f"   底层海外标普500基金明细：{brief}（全部归属美股，未附同日单股表故不硬拆个股）")
        elif it["penetrated_stocks"]:
            top3 = "、".join(f"{canonical_issuer_name(s['stock_code'], s['stock_name'])} {s['effective_weight_pct']:.2f}%" for s in it["penetrated_stocks"][:3])
            lines.append(f"   穿透后前三大重仓（占该联接基金净值）：{top3}")
        elif it["penetration_kind"] == "gold_commodity_feeder":
            lines.append(f"   说明：{it['note']}")

    lines.extend([
        "",
        f"三、{n_total} 只全组合行业与半导体算力硬件穿透汇总（全组合占总资产口径）",
        f"· 半导体与算力硬件大类合计：{a['semi_hardware_mv_yuan']:,.2f} 元（占全组合总资产 {a['semi_hardware_portfolio_pct']:.2f}%，占已披露前十大股票仓位 {a['semi_hardware_share_of_disclosed_stocks_pct']:.2f}%）",
    ])
    for row in a["industries"]:
        hw_tag = "【半导体/算力硬件】" if row["is_semi_hardware"] else ""
        lines.append(f"  - {row['industry_group']}{hw_tag}：{row['amount_yuan']:,.2f} 元（占全组合 {row['portfolio_pct']:.2f}%）")

    lines.extend(["", "四、全组合前十大核心重仓股暴露（直接持仓与联接穿透合并，占全组合总资产口径）"])
    for rank, st in enumerate(a["top_core_stocks"][:10], 1):
        extra = f"，其中联接穿透贡献 {st['feeder_penetrated_mv']:,.2f} 元" if st["feeder_penetrated_mv"] > 0 else ""
        hw_tag = "｜半导体/硬件" if st["is_semi_hardware"] else ""
        lines.append(f"  {rank:2d}. {st['issuer_name']}：{st['exposure_mv']:,.2f} 元（占全组合 {st['portfolio_pct']:.2f}%，跨 {st['fund_count']} 只基金{extra}｜{st['industry_group']}{hw_tag}）")

    lines.extend(["", "五、边界与数据缺口说明"])
    for gap in result["gaps_and_boundaries"]:
        lines.append(f"· {_plain_fund_name(gap)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for read-only full-portfolio feeder/FOF penetration."""
    parser = argparse.ArgumentParser(description="全组合联接基金与基金中基金两层底层穿透核查（严格只读）")
    parser.add_argument("--db", default="", help="可选：指定持仓数据库路径（默认读取本机持仓库，严格只读）")
    parser.add_argument("--json", action="store_true", help="输出结构化数据")
    parser.add_argument("--offline", action="store_true", help="禁用联网拉取，仅使用本机只读配置与数据库")
    parser.add_argument("--include-partial-feeders", action="store_true", help="同步穿透已有零星或旧期直持记录的联接基金")
    args = parser.parse_args(argv)
    result = analyze_portfolio_penetration(
        db_path=Path(args.db) if args.db else None,
        allow_network=not args.offline,
        include_partial_feeders=args.include_partial_feeders,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1
    print(format_penetration_report(result))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
