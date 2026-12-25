"""海外与全球场外基金同口径折人民币基准对照与真实额度盘点。"""
from __future__ import annotations

import argparse
import json
import re
import ssl
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from lei_signal.api.config import cache_root
from lei_signal.fundamentals.otc_terms import parse_tiantian

_CN = ZoneInfo("Asia/Shanghai")
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
    "Referer": "https://fundf10.eastmoney.com/",
}

SP500_OTC_UNIVERSE: tuple[tuple[str, str], ...] = (
    ("050025", "博时标普500联接A"),
    ("007721", "天弘标普500A"),
    ("018064", "华夏标普500联接A"),
    ("017641", "摩根标普500A"),
    ("017028", "国泰标普500联接A"),
    ("161125", "易方达标普500A"),
)

NASDAQ100_OTC_UNIVERSE: tuple[tuple[str, str], ...] = (
    ("015299", "华夏纳斯达克100联接A"),
    ("016055", "博时纳斯达克100联接A"),
    ("016532", "嘉实纳斯达克100联接A"),
    ("018043", "天弘纳斯达克100A"),
    ("161130", "易方达纳斯达克100联接A"),
    ("040046", "华安纳斯达克100联接A"),
    ("019172", "摩根纳斯达克100A"),
    ("019547", "招商纳斯达克100联接A"),
    ("539001", "建信纳斯达克100A"),
    ("016452", "南方纳斯达克100A"),
    ("160213", "国泰纳斯达克100"),
    ("270042", "广发纳指100联接A"),
    ("000834", "大成纳斯达克100联接A"),
    ("019524", "华泰柏瑞纳斯达克100联接A"),
)

OVERSEAS_ALTERNATIVE_UNIVERSE: tuple[tuple[str, str], ...] = (
    ("519981", "长信标普100等权重增强"),
    ("096001", "大成标普500等权重A"),
    ("016701", "银华海外数字经济量化A"),
    ("017436", "华宝纳斯达克精选A"),
    ("270023", "广发全球精选人民币A"),
    ("012920", "易方达全球成长精选A"),
    ("012535", "万家全球成长一年持有A"),
    ("000043", "嘉实美国成长人民币"),
    ("486002", "工银全球精选股票"),
)

_KNOWN_OVERSEAS_CODES: frozenset[str] = frozenset(
    code
    for group in (SP500_OTC_UNIVERSE, NASDAQ100_OTC_UNIVERSE, OVERSEAS_ALTERNATIVE_UNIVERSE)
    for code, _ in group
) | frozenset({"008401", "006075", "019305", "006479", "008971", "012752", "019736", "019441", "019155", "018229", "013328", "000041"})

_OVERSEAS_NAME_RE = re.compile(r"标普|纳斯达克|纳指|道琼斯|美国|美股|全球|海外|QDII", re.IGNORECASE)
_US_BIG_TECH_KWS = ("苹果", "微软", "谷歌", "亚马逊", "META", "AAPL", "MSFT", "GOOG", "AMZN")
_CHIP_HARDWARE_KWS = (
    "英伟达", "超威半导体", "台积电", "阿斯麦", "英特尔", "美光", "拉姆研究", "应用材料",
    "博通", "中际旭创", "新易盛", "寒武纪", "中芯", "闪迪", "半导体", "芯片", "光通信",
    "NVDA", "AMD", "TSM", "ASML", "INTC", "MU", "LRCX", "AMAT", "AVGO", "TSEM", "LITE",
)
_CN_HK_PHARMA_KWS = (
    "深信服", "寒武纪", "金蝶", "腾讯", "阿里", "美团", "茅台", "宁德", "比亚迪",
    "药明", "百济", "信达", "医药", "制药", "THERAPEUTICS", "PHARMACEUTICALS", "南亚新材",
)
_STATE_CN = {
    "open": "开放申购",
    "limited": "限大额",
    "suspended": "暂停申购",
    "unknown": "开放情况未核实",
    "not_sold": "未代销",
}
_ALIPAY_BOUNDARY_NOTICE_CN = (
    "第三方销售页或基金公司直销限额不等同于支付宝实时可买额度，实盘下单前须以支付宝确认页为准。"
)
_DCA_CERTAINTY_CN = {
    "confirmed_dca": "可定投",
    "confirmed_restricted": "暂停或不可定投",
    "uncertain": "无法确认定投",
}
_OVERSEAS_QUESTION_TOPIC = re.compile(
    r"(?:美股|全球|海外|纳斯达克|纳指|标普|等权|519981|270023|016701|017436|096001|012920)"
)
_OVERSEAS_QUESTION_INTENT = re.compile(
    r"(?:限额|额度|没额度|买不到|停购|暂停|能不能买|可以入手|定投|替代|优质基金|主动基金|选一个|选谁|对比|对比一下)"
)
_OVERSEAS_QUESTION_EXCLUDE = re.compile(
    r"(?:我的持仓|我的仓位|我的账户|换基|换仓|卖出|佣金|历史回测|20[0-9]{2}年[0-9]|"
    r"沪深300|中证500|中证1000|创业板|科创50|红利低波)"
)


def _classify_dca_certainty(state: str | None, dca_supported: bool | None) -> tuple[str, str]:
    if state == "suspended" or dca_supported is False:
        key = "confirmed_restricted"
    elif dca_supported is True:
        key = "confirmed_dca"
    else:
        key = "uncertain"
    return key, _DCA_CERTAINTY_CN[key]


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))


def is_overseas_fund(code: str | None, name: str = "") -> bool:
    c = str(code or "").strip()
    if c in _KNOWN_OVERSEAS_CODES:
        return True
    return bool(_OVERSEAS_NAME_RE.search(str(name or "")))


def _http_get(url: str, *, timeout: float = 10.0) -> str:
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_free_redemption_hint(redemption_rows: list[str] | None) -> tuple[int | None, str]:
    rows = [str(r or "") for r in (redemption_rows or [])]
    for row in rows:
        if not re.search(r":\s*0(?:\.0+)?%\s*$", row):
            continue
        m_yr = re.search(r"大于等于\s*(\d+)\s*年", row)
        if m_yr:
            years = int(m_yr.group(1))
            return years * 365, f"满 {years} 年免赎回费"
        m_day = re.search(r"大于等于\s*(\d+)\s*天", row)
        if m_day:
            days = int(m_day.group(1))
            return days, f"满 {days} 天免赎回费"
        m_mon = re.search(r"大于等于\s*(\d+)\s*个?月", row)
        if m_mon:
            months = int(m_mon.group(1))
            return months * 30, f"满 {months} 个月免赎回费"
    return None, "免赎回费持有期未核实"


def _fetch_tiantian_snapshot(code: str) -> dict[str, Any] | None:
    url = f"https://fundf10.eastmoney.com/jjfl_{code}.html"
    for attempt in range(2):
        try:
            html = _http_get(url, timeout=10.0)
            parsed = parse_tiantian(code, html)
            fees = parsed.get("fees") or {}
            mgt = fees.get("management_pct")
            cus = fees.get("custody_pct")
            svc = fees.get("service_pct") or 0.0
            annual_run_pct = (
                round(float(mgt) + float(cus) + float(svc), 2)
                if mgt is not None and cus is not None
                else None
            )
            free_days, free_label = parse_free_redemption_hint(fees.get("redemption"))
            return {
                "code": code,
                "name": parsed.get("name") or code,
                "state": parsed.get("state") or "unknown",
                "status_cn": _STATE_CN.get(parsed.get("state") or "unknown", "开放情况未核实"),
                "daily_cap_yuan": parsed.get("cap_yuan"),
                "explicitly_unlimited": bool(parsed.get("unlimited")),
                "dca_supported": parsed.get("dca"),
                "minimum_yuan": parsed.get("minimum_yuan"),
                "purchase_fee_offer": fees.get("discount"),
                "standard_purchase_fee": fees.get("standard"),
                "annual_run_pct": annual_run_pct,
                "redemption_rows": list(fees.get("redemption") or []),
                "free_redemption_days": free_days,
                "free_redemption_cn": free_label,
                "source_url": url,
            }
        except Exception:
            if attempt == 1:
                return None
    return None


def _fetch_top10_holdings(code: str) -> dict[str, Any]:
    url = f"https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc&code={code}&topline=10"
    try:
        html = _http_get(url, timeout=10.0)
    except Exception:
        return {"report_date": None, "top_ten_weight_pct": None, "items": []}
    report_m = re.search(r"截止至：\s*(\d{4}-\d{2}-\d{2})", html)
    report_date = report_m.group(1) if report_m else None
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)
    items: list[dict[str, Any]] = []
    for row in rows[1:11]:
        tds = [re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", x)) for x in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(tds) < 5:
            continue
        stock_code = tds[1]
        stock_name = tds[2]
        weight_text = tds[6] if len(tds) >= 7 and "%" in tds[6] else next((x for x in tds[3:] if "%" in x), "")
        wm = re.search(r"([\d.]+)%", weight_text)
        weight_pct = float(wm.group(1)) if wm else None
        if stock_name:
            items.append({"code": stock_code, "name": stock_name, "weight_pct": weight_pct})
    valid_weights = [x["weight_pct"] for x in items if x["weight_pct"] is not None]
    top_ten_pct = round(sum(valid_weights), 2) if valid_weights else None
    return {"report_date": report_date, "top_ten_weight_pct": top_ten_pct, "items": items}


def classify_overseas_holdings_profile(
    holdings: list[dict[str, Any]],
    *,
    top_ten_weight_pct: float | None = None,
) -> dict[str, Any]:
    if not holdings:
        return {
            "profile_key": "unknown",
            "label_cn": "重仓明细未核实",
            "top_ten_weight_pct": top_ten_weight_pct,
            "chip_stock_count": 0,
            "us_big_tech_count": 0,
            "cn_hk_or_pharma_count": 0,
            "top_names": [],
            "drift_warning_cn": None,
        }
    total_w = top_ten_weight_pct
    if total_w is None:
        ws = [float(h["weight_pct"]) for h in holdings if h.get("weight_pct") is not None]
        total_w = round(sum(ws), 2) if ws else None

    chip_count = 0
    big_tech_count = 0
    drift_count = 0
    top_names: list[str] = []
    for item in holdings[:10]:
        name = str(item.get("name") or "")
        code = str(item.get("code") or "")
        token = f"{name} {code}".upper()
        if len(top_names) < 5 and name:
            top_names.append(name)
        if any(kw in token for kw in _CHIP_HARDWARE_KWS):
            chip_count += 1
        if any(kw in token for kw in _US_BIG_TECH_KWS):
            big_tech_count += 1
        if any(kw in token for kw in _CN_HK_PHARMA_KWS) or re.fullmatch(r"(?:00|30|60|68)\d{4}", code):
            drift_count += 1

    if total_w is not None and total_w <= 25.0 and drift_count <= 1:
        profile_key = "broad_dispersed"
        label_cn = "大盘分散（前十大占比低）"
        drift_warning = None
    elif drift_count >= 3:
        profile_key = "cn_hk_or_pharma_drift"
        label_cn = "名义全球但重仓偏国内股或医药"
        drift_warning = "前十大重仓包含多只国内科技或医药股，并非纯正美股宽基替代。"
    elif chip_count >= 5 and chip_count >= big_tech_count:
        profile_key = "chip_hardware_heavy"
        label_cn = "偏重半导体与芯片设备进攻盘"
        drift_warning = f"前十大重仓中半导体与算力硬件占 {chip_count} 只，波动明显大于宽基，且容易与现有芯片仓位高度重叠。"
    elif big_tech_count >= 4:
        profile_key = "us_big_tech"
        label_cn = "集中美股大型科技巨头"
        drift_warning = "前十大高度集中美股大型科技股，波动接近或大于纳指 100，会与科技仓位叠加。"
    else:
        profile_key = "mixed_overseas"
        label_cn = "全球混合选股"
        drift_warning = None

    return {
        "profile_key": profile_key,
        "label_cn": label_cn,
        "top_ten_weight_pct": total_w,
        "chip_stock_count": chip_count,
        "us_big_tech_count": big_tech_count,
        "cn_hk_or_pharma_count": drift_count,
        "top_names": top_names,
        "drift_warning_cn": drift_warning,
    }


def _fetch_fund_total_return_series(code: str) -> dict[str, float]:
    url = f"https://fund.eastmoney.com/pingzhongdata/{code}.js"
    js = _http_get(url, timeout=12.0)
    m = re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", js)
    if not m:
        return {}
    arr = json.loads(m.group(1))
    idx = 1.0
    out: dict[str, float] = {}
    for pt in arr:
        dt = datetime.fromtimestamp(pt["x"] / 1000.0, tz=_CN).strftime("%Y-%m-%d")
        er = pt.get("equityReturn")
        if er is not None:
            idx *= 1.0 + float(er) / 100.0
        out[dt] = idx
    return out


def _fetch_yahoo_adj_series(symbol: str, *, range_str: str = "6y") -> dict[str, float]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(symbol)}?range={range_str}&interval=1d"
    raw = json.loads(_http_get(url, timeout=12.0))["chart"]["result"][0]
    ts = raw.get("timestamp") or []
    adj = (raw.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose")
    closes = adj or (raw.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    out: dict[str, float] = {}
    for t, v in zip(ts, closes, strict=False):
        if v is not None and float(v) > 0:
            dt = datetime.fromtimestamp(t, tz=UTC).strftime("%Y-%m-%d")
            out[dt] = float(v)
    return out


def _convert_usd_to_rmb(usd_series: dict[str, float], fx_series: dict[str, float]) -> dict[str, float]:
    if not usd_series or not fx_series:
        return {}
    fx_dates = sorted(fx_series.keys())
    out: dict[str, float] = {}
    j = 0
    last_fx: float | None = None
    for dt in sorted(usd_series.keys()):
        while j < len(fx_dates) and fx_dates[j] <= dt:
            last_fx = fx_series[fx_dates[j]]
            j += 1
        if last_fx is not None:
            out[dt] = usd_series[dt] * last_fx
    return out


def _fetch_live_rmb_benchmarks() -> dict[str, Any]:
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_spy = pool.submit(_fetch_yahoo_adj_series, "SPY")
        f_qqq = pool.submit(_fetch_yahoo_adj_series, "QQQ")
        f_fx = pool.submit(_fetch_yahoo_adj_series, "CNY=X")
        spy = f_spy.result()
        qqq = f_qqq.result()
        fx = f_fx.result()
    return {
        "basis_cn": "含分红折人民币（按美国宽基含分红复权回报乘以同日美元兑人民币汇率，未扣国内基金运作费）",
        "includes_dividends": True,
        "sp500_rmb": _convert_usd_to_rmb(spy, fx),
        "ndx100_rmb": _convert_usd_to_rmb(qqq, fx),
    }


def _load_offline_rmb_benchmarks(cache_dir: Path | None) -> dict[str, Any]:
    try:
        from lei_signal.copilot.joint_drawdown_risk import _load_local_panels

        cdir = Path(cache_dir) if cache_dir is not None else Path(cache_root())
        repo_root = Path(__file__).resolve().parents[3]
        df_cny, _, _ = _load_local_panels(str(cdir), str(repo_root))
        if df_cny.empty or "SP500" not in df_cny.columns or "NDX100" not in df_cny.columns:
            return {"basis_cn": "本机离线基准暂缺", "includes_dividends": False, "sp500_rmb": {}, "ndx100_rmb": {}}
        sp = {dt.strftime("%Y-%m-%d"): float(v) for dt, v in df_cny["SP500"].dropna().items()}
        nd = {dt.strftime("%Y-%m-%d"): float(v) for dt, v in df_cny["NDX100"].dropna().items()}
        return {
            "basis_cn": "离线本机折人民币价格口径（标普 500 未含分红，联网复核更准）",
            "includes_dividends": False,
            "sp500_rmb": sp,
            "ndx100_rmb": nd,
        }
    except Exception:
        return {"basis_cn": "本机离线基准暂缺", "includes_dividends": False, "sp500_rmb": {}, "ndx100_rmb": {}}


def _window_stats(series: list[tuple[str, float]]) -> dict[str, Any] | None:
    if len(series) < 20:
        return None
    start_dt, start_v = series[0]
    end_dt, end_v = series[-1]
    if start_v <= 0 or end_v <= 0:
        return None
    days = (date.fromisoformat(end_dt) - date.fromisoformat(start_dt)).days
    if days <= 0:
        return None
    years = days / 365.25
    total_ret = (end_v / start_v - 1.0) * 100.0
    ann_ret = ((end_v / start_v) ** (1.0 / years) - 1.0) * 100.0
    peak_v = start_v
    peak_dt = start_dt
    max_dd = 0.0
    mdd_start = start_dt
    mdd_end = start_dt
    for dt, v in series:
        if v > peak_v:
            peak_v = v
            peak_dt = dt
        dd = v / peak_v - 1.0
        if dd < max_dd:
            max_dd = dd
            mdd_start = peak_dt
            mdd_end = dt
    max_dd_pct = max_dd * 100.0
    ratio = round(ann_ret / abs(max_dd_pct), 2) if max_dd_pct < -0.1 else None
    return {
        "start_date": start_dt,
        "end_date": end_dt,
        "years": round(years, 2),
        "total_return_pct": round(total_ret, 2),
        "annualized_return_pct": round(ann_ret, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "mdd_start": mdd_start,
        "mdd_end": mdd_end,
        "return_to_drawdown": ratio,
    }


def _align_series(a: dict[str, float], b: dict[str, float], start_date: str, end_date: str) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    a_pts = [(dt, v) for dt, v in sorted(a.items()) if start_date <= dt <= end_date]
    b_dates = sorted(b.keys())
    if not a_pts or not b_dates:
        return [], []
    aligned_a: list[tuple[str, float]] = []
    aligned_b: list[tuple[str, float]] = []
    j = 0
    last_b: float | None = None
    for dt, va in a_pts:
        while j < len(b_dates) and b_dates[j] <= dt:
            last_b = b[b_dates[j]]
            j += 1
        if last_b is not None:
            aligned_a.append((dt, va))
            aligned_b.append((dt, last_b))
    return aligned_a, aligned_b


def compute_dual_window_benchmark_metrics(
    fund_series: dict[str, float],
    sp500_rmb: dict[str, float],
    ndx100_rmb: dict[str, float],
    *,
    today: date | None = None,
) -> dict[str, Any]:
    if not fund_series:
        return {"status": "unavailable", "windows": {}, "ytd_position": None, "verdict_cn": "缺少基金复权净值序列，暂无法做同口径基准对照。"}
    f_dates = sorted(fund_series.keys())
    latest_fund = f_dates[-1]
    bench_ends = [max(s.keys()) for s in (sp500_rmb, ndx100_rmb) if s]
    common_end = min([latest_fund, *bench_ends]) if bench_ends else latest_fund
    end_d = date.fromisoformat(common_end)
    first_fund = f_dates[0]

    def _build_window(lookback_years: int, label_cn: str) -> dict[str, Any] | None:
        target_start = date(end_d.year - lookback_years, end_d.month, min(end_d.day, 28)).isoformat()
        eff_start = max(first_fund, target_start)
        f_sp, sp_pts = _align_series(fund_series, sp500_rmb, eff_start, common_end)
        f_nd, nd_pts = _align_series(fund_series, ndx100_rmb, eff_start, common_end)
        base_f = f_sp if len(f_sp) >= len(f_nd) else f_nd
        if not base_f:
            base_f = [(dt, fund_series[dt]) for dt in f_dates if eff_start <= dt <= common_end]
        f_st = _window_stats(base_f)
        if not f_st:
            return None
        sp_st = _window_stats(sp_pts) if sp_pts else None
        nd_st = _window_stats(nd_pts) if nd_pts else None
        return {
            "label_cn": label_cn,
            "start_date": f_st["start_date"],
            "end_date": f_st["end_date"],
            "years": f_st["years"],
            "truncated_by_inception": eff_start > target_start,
            "includes_2022_bear": f_st["start_date"] <= "2022-01-15",
            "fund": f_st,
            "sp500_rmb": (
                {**sp_st, "excess_total_pp": round(f_st["total_return_pct"] - sp_st["total_return_pct"], 2)}
                if sp_st
                else None
            ),
            "ndx100_rmb": (
                {**nd_st, "excess_total_pp": round(f_st["total_return_pct"] - nd_st["total_return_pct"], 2)}
                if nd_st
                else None
            ),
        }

    w3 = _build_window(3, "近3年同区间")
    w5 = _build_window(5, "完整牛熊5年")
    windows: dict[str, Any] = {}
    if w3:
        windows["recent_3y"] = w3
    if w5 and (not w3 or w5["start_date"] < w3["start_date"]):
        windows["full_cycle_5y"] = w5

    cur_year = (today or date.fromisoformat(latest_fund)).year
    yr_prefix = f"{cur_year}-"
    yr_pts = [(dt, fund_series[dt]) for dt in f_dates if dt.startswith(yr_prefix)]
    prev_pts = [fund_series[dt] for dt in f_dates if dt < f"{cur_year}-01-01"]
    ytd_position = None
    if yr_pts:
        hi_dt, hi_v = max(yr_pts, key=lambda x: x[1])
        after_hi = [x for x in yr_pts if x[0] >= hi_dt]
        lo_dt, lo_v = min(after_hi, key=lambda x: x[1])
        cur_dt, cur_v = yr_pts[-1]
        ytd_ret = round((cur_v / prev_pts[-1] - 1.0) * 100.0, 2) if prev_pts else None
        ytd_mdd = _window_stats(yr_pts)
        ytd_position = {
            "year": cur_year,
            "latest_date": cur_dt,
            "ytd_return_pct": ytd_ret,
            "ytd_max_drawdown_pct": ytd_mdd["max_drawdown_pct"] if ytd_mdd else None,
            "ytd_high_date": hi_dt,
            "ytd_low_after_high_date": lo_dt,
            "drawdown_from_ytd_high_pct": round((cur_v / hi_v - 1.0) * 100.0, 2),
            "bounce_from_ytd_low_pct": round((cur_v / lo_v - 1.0) * 100.0, 2),
        }

    verdicts: list[str] = []
    if w3 and w3.get("sp500_rmb") and w3.get("ndx100_rmb"):
        f3, sp3, nd3 = w3["fund"], w3["sp500_rmb"], w3["ndx100_rmb"]
        if f3["total_return_pct"] < sp3["total_return_pct"] and f3["total_return_pct"] < nd3["total_return_pct"]:
            if f3["max_drawdown_pct"] < nd3["max_drawdown_pct"]:
                verdicts.append("近 3 年同区间收益同时落后标普 500 与纳指 100，且最大回撤更深，性价比偏弱。")
            else:
                verdicts.append("近 3 年同区间收益低于标普 500 与纳指 100，主要胜在回撤更克制。")
        elif f3["total_return_pct"] > nd3["total_return_pct"]:
            verdicts.append("近 3 年同区间跑赢纳指 100，但需同时看最大回撤是否翻倍放大。")
    if w5 and w5.get("sp500_rmb") and w5.get("includes_2022_bear"):
        f5, sp5 = w5["fund"], w5["sp500_rmb"]
        if f5["total_return_pct"] < sp5["total_return_pct"] and f5["max_drawdown_pct"] < sp5["max_drawdown_pct"] - 10.0:
            verdicts.append("拉满含 2022 熊市的近 5 年完整周期后，因深跌拖累，总收益反而落后标普 500 且回撤更深。")
    elif w3 and not (w5 and w5.get("includes_2022_bear")):
        verdicts.append("该基金未完整经历 2022 年美股熊市，回撤承压能力缺乏完整熊市实证。")

    return {
        "status": "checked" if windows else "partial",
        "fund_inception_in_series": first_fund,
        "common_end_date": common_end,
        "windows": windows,
        "ytd_position": ytd_position,
        "verdict_cn": " ".join(verdicts) if verdicts else "已完成同区间折人民币收益与回撤对照。",
    }


def evaluate_overseas_benchmark_audit(
    code: str,
    *,
    name: str = "",
    live_fetch: bool = True,
    cache_dir: Path | None = None,
    today: date | None = None,
    fund_series_loader=None,
    benchmark_loader=None,
    tiantian_loader=None,
    top10_loader=None,
) -> dict[str, Any]:
    checked_on = (today or datetime.now(_CN).date()).isoformat()
    if not live_fetch and all(x is None for x in (fund_series_loader, benchmark_loader, tiantian_loader, top10_loader)):
        return {
            "status": "skipped_offline",
            "code": code,
            "name": name or code,
            "checked_on": checked_on,
            "dca_certainty_state": "uncertain",
            "dca_certainty_cn": _DCA_CERTAINTY_CN["uncertain"],
            "summary_cn": "离线模式未联网拉取海外基金同口径含分红折人民币基准对照，实盘决策前请联网核查。",
        }

    t_loader = tiantian_loader or (_fetch_tiantian_snapshot if live_fetch else (lambda _c: None))
    h_loader = top10_loader or (_fetch_top10_holdings if live_fetch else (lambda _c: {"report_date": None, "top_ten_weight_pct": None, "items": []}))
    f_loader = fund_series_loader or (_fetch_fund_total_return_series if live_fetch else (lambda _c: {}))
    b_loader = benchmark_loader or (_fetch_live_rmb_benchmarks if live_fetch else (lambda: _load_offline_rmb_benchmarks(cache_dir)))

    with ThreadPoolExecutor(max_workers=4) as pool:
        fut_tt = pool.submit(t_loader, code)
        fut_h = pool.submit(h_loader, code)
        fut_f = pool.submit(f_loader, code)
        fut_b = pool.submit(b_loader)
        tt = fut_tt.result()
        top10 = fut_h.result() or {"report_date": None, "top_ten_weight_pct": None, "items": []}
        fund_series = fut_f.result() or {}
        bench = fut_b.result() or {"basis_cn": "基准暂缺", "includes_dividends": False, "sp500_rmb": {}, "ndx100_rmb": {}}

    resolved_name = (tt or {}).get("name") or name or code
    profile = classify_overseas_holdings_profile(top10.get("items") or [], top_ten_weight_pct=top10.get("top_ten_weight_pct"))
    metrics = compute_dual_window_benchmark_metrics(
        fund_series,
        bench.get("sp500_rmb") or {},
        bench.get("ndx100_rmb") or {},
        today=today,
    )

    parts: list[str] = []
    w3 = (metrics.get("windows") or {}).get("recent_3y")
    if w3:
        f3, sp3, nd3 = w3["fund"], w3.get("sp500_rmb"), w3.get("ndx100_rmb")
        bench_bits = []
        if sp3:
            bench_bits.append(f"标普500折人民币 {sp3['total_return_pct']:+.1f}%/回撤 {sp3['max_drawdown_pct']:.1f}%")
        if nd3:
            bench_bits.append(f"纳指100折人民币 {nd3['total_return_pct']:+.1f}%/回撤 {nd3['max_drawdown_pct']:.1f}%")
        b_txt = f"（同期{'，'.join(bench_bits)}）" if bench_bits else ""
        parts.append(
            f"近3年({w3['start_date']}至{w3['end_date']})含分红累计 {f3['total_return_pct']:+.1f}%、最大回撤 {f3['max_drawdown_pct']:.1f}%{b_txt}"
        )
    w5 = (metrics.get("windows") or {}).get("full_cycle_5y")
    if w5:
        f5, sp5, nd5 = w5["fund"], w5.get("sp500_rmb"), w5.get("ndx100_rmb")
        b5 = []
        if sp5:
            b5.append(f"标普500 {sp5['total_return_pct']:+.1f}%/回撤 {sp5['max_drawdown_pct']:.1f}%")
        if nd5:
            b5.append(f"纳指100 {nd5['total_return_pct']:+.1f}%/回撤 {nd5['max_drawdown_pct']:.1f}%")
        b5_txt = f"（同期{'，'.join(b5)}）" if b5 else ""
        w5_title = "近5年完整牛熊" if w5.get("includes_2022_bear") else "成立至今"
        parts.append(
            f"{w5_title}({w5['start_date']}至{w5['end_date']})累计 {f5['total_return_pct']:+.1f}%、最大回撤 {f5['max_drawdown_pct']:.1f}%{b5_txt}"
        )
    dca_certainty_state, dca_certainty_cn = _classify_dca_certainty(
        (tt or {}).get("state"),
        (tt or {}).get("dca_supported"),
    )
    if tt:
        fee_txt = f"年运作费 {tt['annual_run_pct']:.2f}%" if tt.get("annual_run_pct") is not None else "年费待核"
        parts.append(f"{fee_txt}，{tt['free_redemption_cn']}，定投状态：{dca_certainty_cn}")
    else:
        parts.append(f"定投状态：{dca_certainty_cn}")
    parts.append(f"持仓画像：{profile['label_cn']}")
    if profile.get("drift_warning_cn"):
        parts.append(profile["drift_warning_cn"].rstrip("。"))
    if metrics.get("verdict_cn"):
        parts.append(metrics["verdict_cn"].rstrip("。"))

    return {
        "status": metrics.get("status", "partial"),
        "code": code,
        "name": resolved_name,
        "checked_on": checked_on,
        "benchmark_basis_cn": bench.get("basis_cn"),
        "includes_dividends": bool(bench.get("includes_dividends")),
        "dca_certainty_state": dca_certainty_state,
        "dca_certainty_cn": dca_certainty_cn,
        "fees_and_redemption": {
            "annual_run_pct": (tt or {}).get("annual_run_pct"),
            "purchase_fee_offer": (tt or {}).get("purchase_fee_offer"),
            "free_redemption_days": (tt or {}).get("free_redemption_days"),
            "free_redemption_cn": (tt or {}).get("free_redemption_cn", "免赎回费持有期未核实"),
            "sales_page_status_cn": (tt or {}).get("status_cn"),
            "sales_page_daily_cap_yuan": (tt or {}).get("daily_cap_yuan"),
            "sales_page_explicitly_unlimited": bool((tt or {}).get("explicitly_unlimited")),
            "sales_page_dca_supported": (tt or {}).get("dca_supported"),
            "dca_certainty_state": dca_certainty_state,
            "dca_certainty_cn": dca_certainty_cn,
        },
        "holdings_profile": {
            "report_date": top10.get("report_date"),
            **profile,
        },
        "benchmark_comparison": metrics,
        "summary_cn": "；".join(parts) + "。",
    }


def match_overseas_otc_question(question: str) -> dict[str, Any] | None:
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 600:
        return None
    q = _norm(question)
    if _OVERSEAS_QUESTION_EXCLUDE.search(q):
        return None
    if not (_OVERSEAS_QUESTION_TOPIC.search(q) and _OVERSEAS_QUESTION_INTENT.search(q)):
        return None
    codes = re.findall(r"(?<!\d)(\d{6})(?!\d)", q)
    overseas_codes = [c for c in codes if is_overseas_fund(c, q)]
    amount_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:块|元)", q)
    amount = float(amount_m.group(1)) if amount_m else None
    return {
        "codes": overseas_codes,
        "amount_yuan": amount,
    }


def _default_exchange_premium_summary(cache_dir: Path | None) -> str:
    try:
        from lei_signal.copilot.approved_rules import build_approved_rules_snapshot

        snap = build_approved_rules_snapshot(track="us", cache_dir=cache_dir)
        tracks = snap.get("tracks") or []
        if tracks:
            return str((tracks[0].get("live_readout") or {}).get("summary_cn") or "")
    except Exception:
        pass
    return ""


def _cap_sort_value(row: dict[str, Any]) -> float:
    if row.get("state") == "open" and row.get("explicitly_unlimited"):
        return 1e9
    if row.get("state") in ("open", "limited") and row.get("daily_cap_yuan") is not None:
        return float(row["daily_cap_yuan"])
    return -1.0


def collect_overseas_otc_radar(
    request: dict[str, Any],
    *,
    min_usable_cap_yuan: float = 100.0,
    live_fetch: bool = True,
    cache_dir: Path | None = None,
    today: date | None = None,
    tiantian_loader=None,
    top10_loader=None,
    fund_series_loader=None,
    benchmark_loader=None,
    premium_summary_loader=None,
) -> dict[str, Any]:
    question = str(request.get("question") or "")
    checked_at = datetime.now(_CN).isoformat(timespec="seconds")
    checked_on = (today or datetime.now(_CN).date()).isoformat()
    matched = match_overseas_otc_question(question) or {"codes": [], "amount_yuan": None}
    explicit_codes = list(dict.fromkeys(matched["codes"]))
    target_amount = matched["amount_yuan"] or min_usable_cap_yuan

    t_loader = tiantian_loader or (_fetch_tiantian_snapshot if live_fetch else (lambda _c: None))
    h_loader = top10_loader or (_fetch_top10_holdings if live_fetch else (lambda _c: {"report_date": None, "top_ten_weight_pct": None, "items": []}))
    f_loader = fund_series_loader or (_fetch_fund_total_return_series if live_fetch else (lambda _c: {}))
    b_loader = benchmark_loader or (_fetch_live_rmb_benchmarks if live_fetch else (lambda: _load_offline_rmb_benchmarks(cache_dir)))
    p_loader = premium_summary_loader or (lambda: _default_exchange_premium_summary(cache_dir))

    all_items: dict[str, str] = {}
    for group in (SP500_OTC_UNIVERSE, NASDAQ100_OTC_UNIVERSE, OVERSEAS_ALTERNATIVE_UNIVERSE):
        for code, label in group:
            all_items[code] = label
    for code in explicit_codes:
        all_items.setdefault(code, code)

    snapshots: dict[str, dict[str, Any]] = {}
    gaps: list[str] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        fut_prem = pool.submit(p_loader)
        fut_bench = pool.submit(b_loader)
        fut_tt = {code: pool.submit(t_loader, code) for code in all_items}
        for code, fut in fut_tt.items():
            snap = fut.result()
            if snap:
                snapshots[code] = snap
            else:
                gaps.append(f"{all_items[code]}（{code}）销售页暂未取回。")
        exchange_premium_cn = fut_prem.result() or ""
        bench_data = fut_bench.result() or {"basis_cn": "基准暂缺", "includes_dividends": False, "sp500_rmb": {}, "ndx100_rmb": {}}

    def _group_summary(universe: tuple[tuple[str, str], ...]) -> dict[str, Any]:
        rows = [snapshots[c] for c, _ in universe if c in snapshots]
        suspended = [r for r in rows if r["state"] == "suspended"]
        open_rows = sorted([r for r in rows if r["state"] in ("open", "limited")], key=lambda r: -_cap_sort_value(r))
        max_cap = None
        if any(r.get("explicitly_unlimited") for r in open_rows):
            max_cap = float("inf")
        else:
            caps = [float(r["daily_cap_yuan"]) for r in open_rows if r.get("daily_cap_yuan") is not None]
            max_cap = max(caps) if caps else 0.0
        return {
            "checked_count": len(rows),
            "suspended_count": len(suspended),
            "open_count": len(open_rows),
            "max_daily_cap_yuan": None if max_cap == float("inf") else max_cap,
            "has_unlimited": max_cap == float("inf"),
            "open_items": [
                {
                    "code": r["code"],
                    "name": r["name"],
                    "status_cn": r["status_cn"],
                    "daily_cap_yuan": r["daily_cap_yuan"],
                    "explicitly_unlimited": r["explicitly_unlimited"],
                    "dca_supported": r["dca_supported"],
                    "dca_certainty_state": dca_state,
                    "dca_certainty_cn": dca_cn,
                    "annual_run_pct": r["annual_run_pct"],
                    "free_redemption_cn": r["free_redemption_cn"],
                }
                for r in open_rows
                for dca_state, dca_cn in [_classify_dca_certainty(r.get("state"), r.get("dca_supported"))]
            ],
            "suspended_codes": [r["code"] for r in suspended],
        }

    sp500_summary = _group_summary(SP500_OTC_UNIVERSE)
    ndx100_summary = _group_summary(NASDAQ100_OTC_UNIVERSE)

    audit_codes: list[str] = list(explicit_codes)
    for code, _ in OVERSEAS_ALTERNATIVE_UNIVERSE:
        snap = snapshots.get(code)
        if not snap:
            continue
        cap = _cap_sort_value(snap)
        if code not in audit_codes and cap >= min_usable_cap_yuan:
            audit_codes.append(code)

    audited_rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {
            code: pool.submit(
                evaluate_overseas_benchmark_audit,
                code,
                name=all_items.get(code, code),
                live_fetch=live_fetch,
                cache_dir=cache_dir,
                today=today,
                fund_series_loader=f_loader,
                benchmark_loader=lambda _b=bench_data: _b,
                tiantian_loader=lambda c, _s=snapshots: _s.get(c),
                top10_loader=h_loader,
            )
            for code in audit_codes
        }
        for fut in futs.values():
            audited_rows.append(fut.result())

    buyable_alternatives: list[dict[str, Any]] = []
    pseudo_global_alerts: list[dict[str, Any]] = []
    for row in audited_rows:
        prof = row.get("holdings_profile") or {}
        if prof.get("profile_key") == "cn_hk_or_pharma_drift":
            pseudo_global_alerts.append(row)
        else:
            buyable_alternatives.append(row)

    buyable_alternatives.sort(
        key=lambda r: (
            0 if r["code"] in explicit_codes else 1,
            0 if (r.get("holdings_profile") or {}).get("profile_key") == "broad_dispersed" else 1,
            -(((r.get("benchmark_comparison") or {}).get("windows") or {}).get("recent_3y", {}).get("fund", {}).get("total_return_pct") or -999.0),
        )
    )

    facts = {
        "scope": "public_overseas_otc_radar",
        "checked_on": checked_on,
        "target_amount_yuan": target_amount,
        "exchange_premium_summary_cn": exchange_premium_cn,
        "benchmark_basis_cn": bench_data.get("basis_cn"),
        "standard_sp500_otc": sp500_summary,
        "standard_nasdaq100_otc": ndx100_summary,
        "buyable_alternatives": buyable_alternatives,
        "pseudo_global_drift_alerts": pseudo_global_alerts,
        "announcement_boundary_cn": (
            "以上销售页申购状态、单日限额与赎回费阶梯用于统一初筛与对比；"
            f"{_ALIPAY_BOUNDARY_NOTICE_CN}"
            "基金公司可能随时调整境外额度或临时休市暂停，实际下单前仍须核对交易平台最新公告。"
        ),
    }

    evidence = [
        {
            "tool": "overseas-otc-radar",
            "args": {"codes": explicit_codes, "min_usable_cap_yuan": min_usable_cap_yuan},
            "status": "partial" if gaps else "complete",
            "as_of": {"checked_at": checked_at, "checked_on": checked_on},
            "facts": facts,
            "limitations": [facts["announcement_boundary_cn"], *gaps[:5]],
        }
    ]
    return {
        "question": question,
        "status": "partial" if gaps else "complete",
        "distinct_calls": 1,
        "evidence": evidence,
        "open_needs": [{"text": question, "status": "partial", "reason": g} for g in gaps[:5]],
        "next": (
            "先给能否入手与真实额度结论，再把可买替代基按含分红折人民币同区间（近3年+完整牛熊）收益、最大回撤、"
            "免赎回费持有期及重仓去伪排雷一次说清，并提示下单前核对平台当日公告。"
        ),
    }


def _open_items_dca_note(group: dict[str, Any]) -> str:
    items = group.get("open_items") or []
    if not items:
        return ""
    counts = {"confirmed_dca": 0, "confirmed_restricted": 0, "uncertain": 0}
    for item in items:
        st = item.get("dca_certainty_state")
        if st not in counts:
            st, _ = _classify_dca_certainty(
                "suspended" if item.get("status_cn") == "暂停申购" else None,
                item.get("dca_supported"),
            )
        counts[st] += 1
    bits: list[str] = []
    if counts["confirmed_dca"]:
        bits.append(f"可定投 {counts['confirmed_dca']} 只")
    if counts["confirmed_restricted"]:
        bits.append(f"暂停或不可定投 {counts['confirmed_restricted']} 只")
    if counts["uncertain"]:
        bits.append(f"无法确认定投 {counts['uncertain']} 只")
    return f"；其中{'、'.join(bits)}" if bits else ""


def render_radar_text(payload: dict[str, Any]) -> str:
    ev = (payload.get("evidence") or [{}])[0]
    facts = ev.get("facts") or {}
    sp = facts.get("standard_sp500_otc") or {}
    nd = facts.get("standard_nasdaq100_otc") or {}
    lines = [
        f"美股与全球场外额度及同口径基准盘点（核对日 {facts.get('checked_on', '未知')}）",
    ]
    if facts.get("exchange_premium_summary_cn"):
        lines.append(f"场内溢价现状：{facts['exchange_premium_summary_cn']}")
    sp_cap = "不限额" if sp.get("has_unlimited") else f"最高单日 {sp.get('max_daily_cap_yuan', 0):g} 元"
    nd_cap = "不限额" if nd.get("has_unlimited") else f"最高单日 {nd.get('max_daily_cap_yuan', 0):g} 元"
    lines.append(
        f"标准场外标普500：核查 {sp.get('checked_count', 0)} 只，暂停 {sp.get('suspended_count', 0)} 只，可买 {sp.get('open_count', 0)} 只（{sp_cap}{_open_items_dca_note(sp)}）。"
    )
    lines.append(
        f"标准场外纳指100：核查 {nd.get('checked_count', 0)} 只，暂停 {nd.get('suspended_count', 0)} 只，可买 {nd.get('open_count', 0)} 只（{nd_cap}{_open_items_dca_note(nd)}）。"
    )
    lines.append("可买替代与主动基金（已做同区间含分红折人民币基准对照与重仓去伪）：")
    for item in facts.get("buyable_alternatives") or []:
        fr = item.get("fees_and_redemption") or {}
        cap_txt = (
            "不限额"
            if fr.get("sales_page_explicitly_unlimited")
            else (f"单日限 {fr['sales_page_daily_cap_yuan']:g} 元" if fr.get("sales_page_daily_cap_yuan") is not None else "额度待核")
        )
        dca_state = item.get("dca_certainty_state") or fr.get("dca_certainty_state")
        dca_cn = item.get("dca_certainty_cn") or fr.get("dca_certainty_cn")
        if dca_state not in _DCA_CERTAINTY_CN or not dca_cn:
            _, dca_cn = _classify_dca_certainty(
                "suspended" if fr.get("sales_page_status_cn") == "暂停申购" else None,
                fr.get("sales_page_dca_supported"),
            )
        lines.append(
            f"- {item['name']}（{item['code']}｜{fr.get('sales_page_status_cn') or '待核'}｜{cap_txt}｜{dca_cn}）：{item.get('summary_cn')}"
        )
    if facts.get("pseudo_global_drift_alerts"):
        lines.append("伪全球重仓排雷（勿当美股宽基替代）：")
        for item in facts["pseudo_global_drift_alerts"]:
            prof = item.get("holdings_profile") or {}
            lines.append(f"- {item['name']}（{item['code']}）：{prof.get('label_cn')}（前五大：{'、'.join(prof.get('top_names') or [])}）。")
    boundary = str(facts.get("announcement_boundary_cn") or "").strip()
    if _ALIPAY_BOUNDARY_NOTICE_CN.rstrip("。") not in boundary:
        boundary = f"{boundary} {_ALIPAY_BOUNDARY_NOTICE_CN}".strip() if boundary else _ALIPAY_BOUNDARY_NOTICE_CN
    lines.append(f"核对边界：{boundary}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="海外与全球场外基金同口径基准对照及真实额度盘点")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_audit = sub.add_parser("audit", help="单只海外基金含分红折人民币双窗口基准对照与重仓去伪")
    p_audit.add_argument("--code", required=True, help="六位基金代码")
    p_audit.add_argument("--offline", action="store_true", help="离线模式")
    p_audit.add_argument("--json", action="store_true", help="输出结构化数据")

    p_radar = sub.add_parser("radar", help="一键盘点美股标普/纳指场外额度与可买替代基")
    p_radar.add_argument("--question", default="美股宽基和替代基金场外还有哪些有额度", help="用户原问题")
    p_radar.add_argument("--min-cap", type=float, default=100.0, help="替代基纳入基准对照的最低单日限额")
    p_radar.add_argument("--offline", action="store_true", help="离线模式")
    p_radar.add_argument("--json", action="store_true", help="输出结构化数据")

    args = parser.parse_args(argv)
    if args.cmd == "audit":
        res = evaluate_overseas_benchmark_audit(args.code, live_fetch=not args.offline)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"{res['name']}（{res['code']}，核对日 {res['checked_on']}）：{res['summary_cn']}")
        return 0

    res = collect_overseas_otc_radar(
        {"question": args.question},
        min_usable_cap_yuan=args.min_cap,
        live_fetch=not args.offline,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render_radar_text(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
