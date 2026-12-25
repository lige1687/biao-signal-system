"""定投滚算、支付宝/基金E账户对账与现金流修复测算。"""
from __future__ import annotations

import argparse, calendar, csv, io, json, math, os, re, sqlite3, sys
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from lei_signal.api.config import cache_root, sqlite_path
from lei_signal.data.calendar import DEFAULT_TRADING_CALENDAR
from lei_signal.fundamentals import etf_premium, index_fund_selector
from lei_signal.portfolio import funddata
from lei_signal.portfolio.models import META_AS_OF, META_DATA_SOURCE, PortfolioHolding
from lei_signal.portfolio.store import holding_id_for, set_meta, upsert_holding

_REPO = Path(__file__).resolve().parents[3]
_C6 = re.compile(r"(?<![0-9])([0-9]{6})(?![0-9])")
_SNUM = re.compile(r"(?<![\u4e00-\u9fffA-Za-z0-9.])[-+]?[¥￥]?\d[\d,]*(?:\.\d+)?%?(?=[元份]?(?:$|[\s,:：|]))")
_FUZ = re.compile(r"\([^)]*\)|中证|细分|产业|主题|发起式?|指数|证券投资基金")
_WD = {"mon": 0, "1": 0, "周一": 0, "tue": 1, "2": 1, "周二": 1, "wed": 2, "3": 2, "周三": 2, "thu": 3, "4": 3, "周四": 3, "fri": 4, "5": 4, "周五": 4}
_BK = {"overseas": "海外", "cn_sector": "A股行业", "cn_broad": "A股宽基", "hk": "港股", "gold_other": "黄金及其他", "stable": "稳健"}
_GOLD_OTHER_CODES = frozenset({"004253", "000216", "000217", "518880", "518800", "159934", "159937"})
_LMV = re.compile(r"(?:金额|市值)\s*[:：]?\s*[¥￥]?\s*([-+]?\d[\d,]*(?:\.\d+)?)")
_LSH = re.compile(r"份额(?:余额)?\s*[:：]?\s*([-+]?\d[\d,]*(?:\.\d+)?)")
_LRT = re.compile(r"(?:收益率|涨跌幅)\s*[:：]?\s*([-+]?\d[\d,]*(?:\.\d+)?)%")
_CLN = re.compile(r"(?:持有|参考)?(?:金额|市值|份额|余额|收益率|净值)|" + _SNUM.pattern)


def default_plans_path() -> Path:
    return Path(sqlite_path()).parent / "dca_plans.json"


_s = lambda v: str(v or "").strip()
_r2 = lambda v: round(float(v or 0.0), 2)
_ro = lambda p: closing(sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True))
_norm = lambda s: funddata.normalize_fund_name(_s(s)).replace("（", "(").replace("）", ")").replace(" ", "").casefold()


def _d(v) -> date:
    if isinstance(v, date): return v
    s = _s(v)[:10]
    p = date.fromisoformat(s)
    if p.isoformat() != s: raise ValueError(f"日期无效：{v}")
    return p

def _f(v) -> float | None:
    if v is None: return None
    s = re.sub(r"[,¥￥元份\s]", "", _s(v)).rstrip("%")
    try:
        x = float(s) if s and s not in ("--", "-", "N/A") else math.nan
        return x if math.isfinite(x) else None
    except ValueError:
        return None

def _jload(p: Path):
    try: return json.loads(p.read_text("utf-8")) if p.is_file() else None
    except (OSError, ValueError): return None

_pp = lambda p: Path(p) if p else default_plans_path()


def load_dca_plans(plans_path: Path | None = None) -> dict:
    d = _jload(_pp(plans_path))
    return dict(schema_version=int(d.get("schema_version") or 1), plans=list(d.get("plans") or []), manual_trades=list(d.get("manual_trades") or [])) if isinstance(d, dict) else dict(schema_version=1, plans=[], manual_trades=[])


def _save(doc: dict, plans_path: Path | None = None) -> Path:
    p = _pp(plans_path); p.parent.mkdir(parents=True, exist_ok=True)
    t = p.with_suffix(".json.tmp"); t.write_text(json.dumps(doc, ensure_ascii=False, indent=2), "utf-8"); os.replace(t, p)
    return p

def validate_frequency(freq: str) -> str:
    fq = _s(freq).lower()
    if fq == "daily_trading": return fq
    if fq.startswith("weekly:") and (k := fq[7:].strip()) in _WD: return f"weekly:{('mon','tue','wed','thu','fri')[_WD[k]]}"
    if fq.startswith("monthly:") and (k := fq[8:].strip()).isdigit() and 1 <= int(k) <= 31: return f"monthly:{int(k)}"
    raise ValueError("频率须为 daily_trading、weekly:<mon..fri> 或 monthly:<1..31>。")

def register_dca_plan(*, code: str, frequency: str, amount_rmb: float, start_date: str, fee_rate: float = 0.0, name: str = "", paused_from: str | None = None, plans_path: Path | None = None) -> dict:
    c = _s(code)
    if not (re.fullmatch(r"[0-9]{6}", c) and math.isfinite(amount_rmb) and amount_rmb > 0 and 0 <= fee_rate < 0.2): raise ValueError("参数无效。")
    fq, si, pi = validate_frequency(frequency), _d(start_date).isoformat(), (_d(paused_from).isoformat() if paused_from else None)
    doc, pid = load_dca_plans(plans_path), f"{c}:{fq}:{si}"
    pl = dict(plan_id=pid, code=c, name=_s(name) or c, frequency=fq, amount_rmb=_r2(amount_rmb), fee_rate=round(float(fee_rate), 6), start_date=si, paused_from=pi, status="paused" if pi else "active")
    doc["plans"] = [x for x in doc["plans"] if x.get("plan_id") != pid] + [pl]
    _save(doc, plans_path)
    return pl

def parse_manual_trade_line(line: str) -> dict:
    t = _s(line).split()
    if len(t) < 3 or t[1].lower() not in ("buy", "sell", "pause_dca") or not re.fullmatch(r"[0-9]{6}", t[2]): raise ValueError("格式无效。")
    act, amt, fee = t[1].lower(), (_f(t[3]) if len(t) > 3 else None), (_f(t[4]) if len(t) > 4 else 0.0)
    if act != "pause_dca" and not (amt and amt > 0): raise ValueError("须填正金额。")
    return dict(date=_d(t[0]).isoformat(), action=act, code=t[2], amount_rmb=_r2(amt) if amt else None, shares=None, fee_rate=round(fee or 0.0, 6))

def record_manual_trade(*, trade_date: str, action: str, code: str, amount_rmb: float | None = None, shares: float | None = None, fee_rate: float = 0.0, note: str = "", plans_path: Path | None = None) -> dict:
    di, act, c = _d(trade_date).isoformat(), _s(action).lower(), _s(code)
    if act not in ("buy", "sell", "pause_dca") or not re.fullmatch(r"[0-9]{6}", c) or (act != "pause_dca" and not ((amount_rmb and amount_rmb > 0) or (shares and shares > 0))): raise ValueError("参数无效。")
    doc = load_dca_plans(plans_path)
    e = dict(date=di, action=act, code=c, amount_rmb=_r2(amount_rmb) if amount_rmb else None, shares=round(float(shares), 4) if shares else None, fee_rate=round(float(fee_rate), 6), note=_s(note))
    doc["manual_trades"].append(e)
    if act == "pause_dca":
        for p in doc["plans"]:
            if p.get("code") == c and (not p.get("paused_from") or str(p["paused_from"]) > di): p["paused_from"], p["status"] = di, "paused"
    _save(doc, plans_path)
    return e


def generate_schedule_dates(frequency: str, start_date: date, end_date: date, *, paused_from: date | None = None, trading_days: list[date] | None = None) -> list[date]:
    fq, eff = validate_frequency(frequency), (min(end_date, paused_from - timedelta(days=1)) if paused_from else end_date)
    if eff < start_date: return []
    tds = sorted(set(trading_days)) if trading_days is not None else None
    td = (lambda x: x in tds) if tds is not None else DEFAULT_TRADING_CALENDAR.is_trading_day
    span = lambda: (start_date + timedelta(days=i) for i in range((eff - start_date).days + 1))
    if fq == "daily_trading": return [d for d in (tds if tds is not None else span()) if start_date <= d <= eff and td(d)]
    if fq.startswith("weekly:"): cands = [d for d in span() if d.weekday() == _WD[fq[7:]]]
    else:
        dom, y, m, cands = int(fq[8:]), start_date.year, start_date.month, []
        while (y, m) <= (eff.year, eff.month):
            if start_date <= (s := date(y, m, min(dom, calendar.monthrange(y, m)[1]))) <= eff: cands.append(s)
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    out: list[date] = []
    for sc in cands:
        ex = next((x for x in tds if x >= sc), None) if tds is not None else next((c for i in range(15) if td(c := sc + timedelta(days=i))), None)
        if ex and ex <= eff and (not out or out[-1] != ex): out.append(ex)
    return out


def _nav(nm: dict[str, float], t: str, after: bool = False, end: str = ""):
    cs = [d for d, v in nm.items() if v > 0 and (t <= d <= end if after else d <= t)]
    return ((b := (min(cs) if after else max(cs))), float(nm[b])) if cs else (None, None)

def load_holdings_readonly(db_path: Path | None = None) -> dict:
    p = Path(db_path or sqlite_path())
    if not p.is_file(): return dict(holdings=[], as_of=None, total_mv=0.0, nav_meta={})
    with _ro(p) as cn:
        cn.row_factory = sqlite3.Row
        rows = [dict(r) for r in cn.execute("SELECT holding_id,group_key,name,code,market_value,return_pct,as_of FROM portfolio_holdings ORDER BY market_value DESC,name")]
        meta = dict(cn.execute("SELECT key,value FROM portfolio_meta").fetchall())
        try: nm = {str(r["holding_id"]): dict(r) for r in cn.execute("SELECT holding_id,code,implied_shares,latest_nav,latest_nav_date FROM portfolio_holdings_nav")}
        except sqlite3.OperationalError: nm = {}
    ao = meta.get("as_of") or min((str(h["as_of"]) for h in rows if h.get("as_of")), default=None)
    return dict(holdings=rows, as_of=ao, total_mv=_r2(sum(max(0.0, float(h.get("market_value") or 0)) for h in rows)), nav_meta=nm)

def _load_db_navs(db_path: Path | None = None) -> dict[str, dict[str, float]]:
    p, out = Path(db_path or sqlite_path()), {}
    if not p.is_file(): return out
    with _ro(p) as cn:
        for q in ("code,snapshot_nav_date,snapshot_nav FROM portfolio_holdings_nav", "code,latest_nav_date,latest_nav FROM portfolio_holdings_nav", "fund_code,nav_date,unit_nav FROM fund_forward_unit_navs", "fund_code,nav_date,nav FROM fund_forward_nav_cache"):
            try:
                for cd, dt, nv in cn.execute("SELECT " + q):
                    if cd and dt and nv and float(nv) > 0: out.setdefault(str(cd), {})[str(dt)[:10]] = float(nv)
            except sqlite3.OperationalError: pass
    return out


def rollup_portfolio(*, holdings: list[dict], nav_series_by_code: dict[str, dict[str, float]], plans: list[dict] | None = None, manual_trades: list[dict] | None = None, as_of: str | date, nav_meta: dict | None = None, trading_days: list[date] | None = None) -> dict:
    ed, pl, nm = _d(as_of), list(plans or []), (nav_meta or {})
    ei, trs = ed.isoformat(), sorted(list(manual_trades or []), key=lambda x: _s(x.get("date")))
    pauses = {_s(t.get("code")): _d(t["date"]) for t in reversed(trs) if t.get("action") == "pause_dca" and t.get("code") and t.get("date")}
    by_c, items = {}, []
    def mk(c, n, mv, dn=0, di=0.0, ds=0.0, mn=0.0, es=None, ln=None, ld=None, emv=None):
        return dict(code=c, name=n, base_mv=_r2(mv), dca_installments=dn, dca_invested_rmb=_r2(di), dca_added_shares=round(ds, 4), manual_net_rmb=_r2(mn), estimated_shares=es, latest_nav=round(ln, 4) if ln else None, latest_nav_date=ld, estimated_mv=_r2(mv if emv is None else emv))
    for h in holdings:
        c, mv, bi = _s(h.get("code")), float(h.get("market_value") or 0), _s(h.get("as_of") or ei)[:10]
        if not c: items.append(mk(None, _s(h.get("name")), mv)); continue
        r = by_c.setdefault(c, dict(n=_s(h.get("name")) or c, bi=bi, mv=0.0, imp=None, new=False))
        r["mv"] += mv
        if (m := nm.get(_s(h.get("holding_id")))) and m.get("implied_shares"): r["imp"] = (r["imp"] or 0.0) + float(m["implied_shares"])
    for x, dk in [(p, "start_date") for p in pl] + [(t, "date") for t in trs if t.get("action") == "buy"]:
        if (c := _s(x.get("code"))) and c not in by_c: by_c[c] = dict(n=_s(x.get("name")) or c, bi=_s(x.get(dk)) or ei, mv=0.0, imp=0.0, new=True)
    for c, r in by_c.items():
        nm_c, bi, bd, new = nav_series_by_code.get(c) or {}, r["bi"], _d(r["bi"]), r["new"]
        exn = lambda t: _nav(nm_c, t, True, ei)[1] or _nav(nm_c, t)[1]
        bn = _nav(nm_c, bi)[1]
        b_sh = float(r["imp"]) if r["imp"] is not None else (r["mv"] / bn if r["mv"] > 0 and bn else (0.0 if r["mv"] == 0 else None))
        ftd = trading_days if trading_days is not None else (sorted(_d(k) for k in nm_c) if nm_c else None)
        dn, di, ds, mn, ms = 0, 0.0, 0.0, 0.0, 0.0
        for p in pl:
            if _s(p.get("code")) != c: continue
            pp = _d(p["paused_from"]) if p.get("paused_from") else None
            pp = min(pp, pauses[c]) if pp and c in pauses else pauses.get(c, pp)
            amt = float(p["amount_rmb"]); net = amt / (1 + float(p.get("fee_rate") or 0))
            for sd in generate_schedule_dates(p["frequency"], _d(p["start_date"]) if new else max(_d(p["start_date"]), bd + timedelta(days=1)), ed, paused_from=pp, trading_days=ftd):
                if nv := exn(sd.isoformat()): dn += 1; di += amt; ds += net / nv
        cur = (b_sh or 0.0) + ds
        for tr in trs:
            if _s(tr.get("code")) != c or tr.get("action") not in ("buy", "sell"): continue
            ti = _d(tr["date"]).isoformat()
            if (not new and ti <= bi) or ti > ei: continue
            tn, sh, amt, fee = exn(ti), tr.get("shares"), tr.get("amount_rmb"), float(tr.get("fee_rate") or 0)
            if tr["action"] == "buy":
                dsh, da = (float(sh), float(amt or float(sh) * (tn or 0))) if sh else ((float(amt) / (1 + fee) / tn, float(amt)) if amt and tn else (0.0, 0.0))
            else:
                dsh = -min(cur, float(sh)) if sh else (-min(cur, float(amt) / tn) if amt and tn else 0.0)
                da = -float(amt or (-dsh) * (tn or 0)) if dsh else 0.0
            mn += da; ms += dsh; cur += dsh
        ld, ln = _nav(nm_c, ei)
        es = round(max(0.0, b_sh + ds + ms), 4) if b_sh is not None and ln else None
        items.append(mk(c, r["n"], r["mv"], dn, di, ds, mn, es, ln, ld, es * ln if es is not None and ln else r["mv"] + di + mn))
    items.sort(key=lambda x: (-x["estimated_mv"], x["name"]))
    tb, td, tm, te = (_r2(sum(x[k] for x in items)) for k in ("base_mv", "dca_invested_rmb", "manual_net_rmb", "estimated_mv"))
    return dict(as_of=ei, fund_count=len(items), total_base_mv=tb, total_dca_invested_rmb=td, total_manual_net_rmb=tm, total_estimated_mv=te, items=items, summary_cn=f"截至 {ei} 滚算 {te:,.2f} 元（基准 {tb:,.2f}，定投 {td:,.2f}，手动 {tm:+,.2f}）。")


def build_local_fund_catalog(*, db_path: Path | None = None, cache_dir: Path | None = None, include_em_snapshot: bool = True) -> dict[str, str]:
    cat, c_dir = {}, Path(cache_dir or cache_root())
    if include_em_snapshot and isinstance(em := _jload(c_dir / "fund_purchase_em_snapshot.json"), dict):
        cat.update({str(c): str(i["name"]) for c, i in (em.get("items") or {}).items() if re.fullmatch(r"[0-9]{6}", str(c)) and isinstance(i, dict) and i.get("name")})
    for r in (*etf_premium.CROSS_BORDER_WATCHLIST, *etf_premium.DOMESTIC_COMPARE_WATCHLIST, *(f for inf in index_fund_selector.TRACK_CATALOG.values() for f in inf.get("funds", [])), *load_holdings_readonly(db_path)["holdings"]):
        if r.get("code") and r.get("name"): cat[str(r["code"])] = str(r["name"])
    for rel in ("configs/feeder-etf-links.v1.json", "configs/fund-disclosures.v1.json"):
        if not isinstance(doc := _jload(_REPO / rel), dict): continue
        for fc, fd in (doc.get("feeders") or {}).items():
            if fd.get("feeder_name"): cat[str(fc)] = str(fd["feeder_name"])
            if fd.get("target_etf_code") and fd.get("target_etf_name"): cat[str(fd["target_etf_code"])] = str(fd["target_etf_name"])
        for it in doc.get("funds") or []:
            if isinstance(it, dict) and it.get("fund_code") and it.get("fund_name"): cat[str(it["fund_code"])] = str(it["fund_name"])
    return cat


def _resolve_code(name: str, cat: dict[str, str]):
    t = _norm(name)
    if not t: return None, "unresolved"
    sc = t[-1] if t[-1] in "acei" else ""
    ok = lambda n: not sc or n.endswith(sc)
    if len(m := [c for c, n in cat.items() if _norm(n) == t]) == 1: return m[0], "exact_name"
    if len(m := [c for c, n in cat.items() if (t in (nn := _norm(n)) or nn in t) and ok(nn)]) == 1: return m[0], "contained_name"
    if len(sh := _FUZ.sub("", t)) >= 4 and len(m := [c for c, n in cat.items() if sh in _FUZ.sub("", (nn := _norm(n))) and ok(nn)]) == 1: return m[0], "normalized_name"
    return None, "unresolved"


def parse_statement(raw_text: str, *, catalog: dict[str, str] | None = None, db_path: Path | None = None, cache_dir: Path | None = None) -> list[dict]:
    text = _s(raw_text).lstrip("\ufeff")
    if not text: return []
    cat = catalog if catalog is not None else build_local_fund_catalog(db_path=db_path, cache_dir=cache_dir)
    lines, rows = [ln.strip() for ln in text.splitlines() if ln.strip()], []
    lbl = lambda s: tuple(_f(m.group(1)) if (m := rx.search(s)) else None for rx in (_LMV, _LSH, _LRT))
    vals = lambda xs, pct=False: [v for x in xs if (x.endswith("%") is pct) and (v := _f(x)) is not None]
    if any(k in lines[0] for k in ("代码", "名称", "市值", "金额", "份额")) and any(d in lines[0] for d in ",\t|"):
        dl = "\t" if "\t" in lines[0] else ("|" if "|" in lines[0] else ",")
        for r in csv.DictReader(io.StringIO("\n".join(lines)), delimiter=dl):
            cl = {_s(k): _s(v) for k, v in r.items() if k}
            g = lambda ws, ex="": next((v for k, v in cl.items() if any(w in k for w in ws) and (not ex or ex not in k) and v), None)
            c, nm = (v if (v := g(("代码",))) and re.fullmatch(r"[0-9]{6}", v) else None), (g(("名称", "基金"), "代码") or "")
            mv, sh, nv, rt = _f(g(("市值", "金额", "资产"), "净值")), _f(g(("份额",))), _f(g(("净值",))), _f(g(("收益率",)))
            mv = _r2(sh * nv) if mv is None and sh and nv else mv
            if (c or nm) and (mv is not None or sh is not None): rows.append((c, nm, mv, sh, rt))
    else:
        i = 0
        while i < len(lines):
            ln = lines[i]; i += 1
            if any(k in ln for k in ("资产证明", "合计", "总资产", "明细", "基金代码 基金名称")): continue
            c = m.group(1) if (m := _C6.search(ln)) else None
            ns = [x for x in _SNUM.findall(ln) if x.lstrip("¥￥") != c]
            if not ns:
                while i < len(lines) and _SNUM.search(lines[i]) and not re.search(r"[\u4e00-\u9fff]{4,}(?:股票|混合|指数|联接|ETF|债券)", lines[i]):
                    ln = f"{ln} {lines[i]}"; i += 1
                ns = [x for x in _SNUM.findall(ln) if x.lstrip("¥￥") != c]
            if not ns: continue
            toks = [t for t in re.split(r"[\s,:：|]+", _CLN.sub(" ", _C6.sub(" ", ln))) if t and t not in "¥￥元份"]
            if len(toks) >= 2 and toks[0].endswith("基金") and len(toks[0]) <= 6: toks = toks[1:]
            mv, sh, rt = lbl(ln)
            if mv is None and sh is None:
                vs = vals(ns); sh, mv = (vs[-3], vs[-1]) if len(vs) >= 3 else ((vs[0], vs[1]) if len(vs) == 2 else (None, vs[0] if vs else None))
            rt = rt if rt is not None else (pc[-1] if (pc := vals(ns, True)) else None)
            if (c or toks) and (mv is not None or sh is not None): rows.append((c, "".join(toks), mv, sh, rt))
    out: dict[str, dict] = {}
    for c, nm, mv, sh, rt in rows:
        c, via = (c, "statement") if c else _resolve_code(nm, cat)
        nm, k = nm or cat.get(c or "", c or "未命名"), c or f"name:{_norm(nm)}"
        if k in out:
            cur = out[k]
            if mv is not None: cur["market_value"] = _r2((cur["market_value"] or 0.0) + mv)
            if sh is not None: cur["shares"] = round((cur["shares"] or 0.0) + sh, 4)
            cur["account_lines"] += 1
        else: out[k] = dict(code=c, name=nm, market_value=_r2(mv) if mv is not None else None, shares=round(sh, 4) if sh is not None else None, return_pct=rt, code_resolved_via=via, account_lines=1)
    return list(out.values())


def reconcile_statement(parsed_rows: list[dict], *, db_path: Path | None = None, rollup_result: dict | None = None) -> dict:
    sn = load_holdings_readonly(db_path)
    hs = sn["holdings"]
    by_c, by_n = {str(h["code"]): h for h in hs if h.get("code")}, {_norm(h.get("name")): h for h in hs}
    roll = {str(x["code"]): x for x in (rollup_result or {}).get("items", []) if x.get("code")}
    seen, add, chg, same, unres = set(), [], [], [], []
    for r in parsed_rows:
        c, rit = r.get("code"), roll.get(r.get("code") or "")
        smv = float(r["market_value"]) if r.get("market_value") is not None else (_r2(float(r["shares"]) * float(rit["latest_nav"])) if r.get("shares") is not None and rit and rit.get("latest_nav") else None)
        if not c: unres.append(r)
        dh, rmv = (by_c.get(c) if c else None) or by_n.get(_norm(r["name"])), (float(rit["estimated_mv"]) if rit else None)
        dr = _r2(smv - rmv) if smv is not None and rmv is not None else None
        dp = _r2(dr / rmv * 100) if dr is not None and rmv else None
        if dh is None: add.append({**r, "market_value": smv, "rollup_mv": rmv, "drift_vs_rollup_rmb": dr, "drift_vs_rollup_pct": dp}); continue
        hid, dmv = str(dh["holding_id"]), _r2(dh.get("market_value"))
        seen.add(hid); df = _r2(smv - dmv) if smv is not None else 0.0
        rec = dict(holding_id=hid, group_key=_s(dh.get("group_key")) or "cn_green_other", code=c or dh.get("code"), name=r["name"] or dh["name"], db_mv=dmv, statement_mv=smv, mv_diff_rmb=df, shares=r.get("shares"), return_pct=r.get("return_pct") if r.get("return_pct") is not None else dh.get("return_pct"), rollup_mv=rmv, drift_vs_rollup_rmb=dr, drift_vs_rollup_pct=dp)
        (chg if abs(df) >= 0.01 or (c and not dh.get("code")) else same).append(rec)
    rem = [dict(holding_id=str(h["holding_id"]), code=h.get("code"), name=_s(h.get("name")), db_mv=_r2(h.get("market_value"))) for h in hs if str(h["holding_id"]) not in seen]
    tot = _r2(sum(float(r["market_value"] or 0) for r in parsed_rows))
    return dict(dry_run=True, db_as_of=sn["as_of"], db_total_mv=sn["total_mv"], statement_count=len(parsed_rows), statement_total_mv=tot, added=add, changed=chg, removed=rem, unchanged=same, unresolved_code=unres, summary_cn=f"对账试算（未改库）：账单 {len(parsed_rows)} 只（{tot:,.2f} 元），对照 {sn['as_of'] or '未知'}（{sn['total_mv']:,.2f} 元）：增 {len(add)}、变 {len(chg)}、未见 {len(rem)}、不变 {len(same)}（未解析 {len(unres)}）。")


def apply_reconciliation(diff: dict, *, db_path: Path, as_of: str, apply: bool = False, source_label: str = "支付宝/基金E账户对账") -> dict:
    if not apply: return dict(applied=False, updated_count=0, added_count=0, reason_cn="未启用写入开关，仅作试算。")
    iso, cnt = _d(as_of).isoformat(), [0, 0]
    with closing(sqlite3.connect(db_path)) as cn:
        for i, (k, mk, nt) in enumerate((("changed", "statement_mv", "对账更新"), ("added", "market_value", "对账新增"))):
            for it in diff.get(k) or []:
                if it.get(mk) is None: continue
                upsert_holding(cn, PortfolioHolding(holding_id_for(str(it["name"])) if i else str(it["holding_id"]), "cn_green_other" if i else _s(it.get("group_key")) or "cn_green_other", str(it["name"]), it.get("code"), _r2(it[mk]), it.get("return_pct"), (), nt, iso))
                cnt[i] += 1
        set_meta(cn, META_AS_OF, iso); set_meta(cn, META_DATA_SOURCE, f"{source_label}（{iso}）"); cn.commit()
    return dict(applied=True, as_of=iso, updated_count=cnt[0], added_count=cnt[1], reason_cn=f"已写入：更新 {cnt[0]} 只、新增 {cnt[1]} 只（{iso}）。")


def _bucket(h: dict) -> str:
    gk, nm, cd = _s(h.get("group_key")), _s(h.get("name")), _s(h.get("code"))
    if gk in ("us_tech_active", "us_growth_em", "us_index"): return "overseas"
    if gk in ("hk_tech", "stable"): return "hk" if gk == "hk_tech" else "stable"
    if gk == "gold_other" or cd in _GOLD_OTHER_CODES or any(k in nm for k in ("黄金", "金ETF", "白银", "商品", "豆粕", "原油")):
        return "gold_other"
    return "cn_broad" if any(k in nm for k in ("沪深300", "中证500", "中证1000", "创业板", "科创50", "上证50")) else "cn_sector"


def compute_rebalance_feasibility(*, holdings: list[dict], as_of: str | None = None, reference_weights: dict[str, float] | None = None, monthly_cash_rates_pct: tuple[float, ...] = (0.5, 1.0, 2.0), monthly_cash_rmb: float | None = None, target_months: int = 12) -> dict:
    if target_months <= 0: raise ValueError("目标月数须为正整数。")
    bmv = {k: 0.0 for k in _BK}
    for h in holdings: bmv[_bucket(h)] += max(0.0, float(h.get("market_value") or 0))
    tot = _r2(sum(bmv.values()))
    if tot <= 0: return dict(status="empty", total_mv=0.0, summary_cn="无有效持仓市值。")
    if reference_weights is None:
        b = {
            k: dict(label_cn=lb, market_value=_r2(bmv[k]), current_weight_pct=_r2(bmv[k] / tot * 100), reference_weight_pct=None, zero_sell_inflow_min_rmb=None)
            for k, lb in _BK.items()
        }
        w_s = "、".join(f"{lb} {b[k]['current_weight_pct']:.2f}%" for k, lb in _BK.items() if b[k]["market_value"] > 0)
        lines = [
            f"当前持仓（{len(holdings)} 只，{tot:,.2f} 元，{as_of or '未知'}）：{w_s}。",
            "未传入本人确认的目标配置比例，当前仅展示真实持仓分布，不预设默认目标比例，也不生成减持金额测算。",
            "边界：如需按个人目标测算纯新钱或分批调整，请显式传入本人确认的目标比例。",
        ]
        return dict(
            status="no_reference_weights", as_of=as_of, fund_count=len(holdings), total_mv=tot,
            reference_note_cn="未传入本人确认的目标配置比例，仅展示真实持仓分布，不生成减持金额测算。",
            buckets=b, overseas_zero_sell_inflow_min_rmb=None, global_zero_sell_inflow_min_rmb=None,
            binding_bucket=None, scenarios=[], rendered_text_cn="\n".join(lines),
        )
    ref = dict(reference_weights)
    b, br, bk = {}, 1.0, None
    for k, lb in _BK.items():
        mv, w, ws = _r2(bmv[k]), bmv[k] / tot, ref.get(k)
        fm = _r2(tot * (w / ws - 1)) if ws and w > ws else None
        if ws and w / ws > br: br, bk = w / ws, k
        b[k] = dict(label_cn=lb, market_value=mv, current_weight_pct=_r2(w * 100), reference_weight_pct=_r2(ws * 100) if ws is not None else None, zero_sell_inflow_min_rmb=fm)
    ow = float(ref.get("overseas", 0.50))
    f_ov, f_all = (_r2(max(0.0, tot * (bmv["overseas"] / tot / ow - 1))) if ow > 0 else 0.0), _r2(max(0.0, tot * (br - 1)))
    opts = [(f"月投 {r:g}%", r, _r2(tot * r / 100)) for r in monthly_cash_rates_pct if r > 0]
    if monthly_cash_rmb and monthly_cash_rmb > 0: opts.append((f"自定义 {monthly_cash_rmb:g} 元/月（{monthly_cash_rmb/tot*100:.2f}%）", _r2(monthly_cash_rmb / tot * 100), _r2(monthly_cash_rmb)))
    scens = []
    for lb, rp, cm in opts:
        vt = _r2(tot + cm * target_months); t_ov = _r2(max(0.0, bmv["overseas"] - ow * vt))
        tm = {k: _r2(t) for k, ws in ref.items() if ws > 0 and (t := bmv.get(k, 0.0) - ws * vt) > 0}
        ta = _r2(sum(tm.values()))
        scens.append(dict(label_cn=lb, monthly_rate_pct=rp, monthly_cash_rmb=cm, overseas_zero_sell_months=round(f_ov / cm, 1), global_zero_sell_months=round(f_all / cm, 1), target_months=target_months, projected_total_after_t_rmb=vt, overseas_staged_trim_rmb=t_ov, overseas_monthly_trim_rmb=_r2(t_ov / target_months), total_staged_trim_rmb=ta, total_monthly_trim_rmb=_r2(ta / target_months), trim_by_bucket_rmb=tm))
    w_s = "、".join(f"{lb} {b[k]['current_weight_pct']:.2f}%" for k, lb in _BK.items())
    r_s = "/".join(f"{_BK[k]} {v*100:.0f}%" for k, v in ref.items() if k in _BK)
    lines = [
        f"当前持仓（{len(holdings)} 只，{tot:,.2f} 元，{as_of or '未知'}）：{w_s}。",
        f"参考均衡（仅供数学参考，非强制配置）：{r_s}。",
        f"纯新钱门槛：海外降至 {ow*100:.0f}% 至少投 {f_ov:,.2f} 元；全项至少 {f_all:,.2f} 元（瓶颈：{_BK.get(bk or 'overseas')}）。",
    ] + [
        f"· {s['label_cn']}（{s['monthly_cash_rmb']:,.2f} 元/月）：纯新钱海外 {s['overseas_zero_sell_months']} 月（全项 {s['global_zero_sell_months']} 月）；"
        + (f"{target_months} 月达标需海外减 {s['overseas_staged_trim_rmb']:,.2f}（月均 {s['overseas_monthly_trim_rmb']:,.2f}），总减超配 {s['total_staged_trim_rmb']:,.2f} 元。" if s["total_staged_trim_rmb"] > 0 else f"纯新钱可在 {target_months} 月内达标。")
        for s in scens
    ] + ["边界：静态市值数学参考，不构成强制买卖指令。"]
    return dict(status="ok", as_of=as_of, fund_count=len(holdings), total_mv=tot, reference_note_cn="仅供数学参考，非强制配置。", buckets=b, overseas_zero_sell_inflow_min_rmb=f_ov, global_zero_sell_inflow_min_rmb=f_all, binding_bucket=bk, scenarios=scens, rendered_text_cn="\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="定投滚算与对账")
    sub, td = ap.add_subparsers(dest="cmd", required=True), date.today().isoformat()
    def sp(n, *fs):
        p = sub.add_parser(n)
        for f, kw in fs: p.add_argument(f, **kw)
    J, AO, RQ = ("--json", dict(action="store_true")), ("--as-of", dict(default=td)), dict(required=True)
    sp(
        "rebalance-math",
        ("--monthly-rmb", dict(type=float)),
        ("--target-overseas-pct", dict(type=float, default=None)),
        ("--target-cn-broad-pct", dict(type=float, default=None)),
        ("--target-cn-sector-pct", dict(type=float, default=None)),
        ("--target-hk-pct", dict(type=float, default=None)),
        ("--target-months", dict(type=int, default=12)),
        J,
    )
    sp("rollup", AO, J)
    sp("plan-add", ("--code", RQ), ("--frequency", RQ), ("--amount", dict(type=float, **RQ)), ("--start-date", RQ), ("--fee-rate", dict(type=float, default=0.0)), ("--name", dict(default="")))
    sp("trade", ("line", {}))
    sp("reconcile", ("--file", {}), AO, ("--apply", dict(action="store_true")), J)
    a = ap.parse_args(argv)
    roll = lambda ao: (lambda sn, doc: rollup_portfolio(holdings=sn["holdings"], nav_series_by_code=_load_db_navs(), plans=doc["plans"], manual_trades=doc["manual_trades"], as_of=ao, nav_meta=sn["nav_meta"]))(load_holdings_readonly(), load_dca_plans())
    out = lambda d, k: print(json.dumps(d, ensure_ascii=False, indent=2) if a.json else d[k])
    try:
        if a.cmd == "rebalance-math":
            target_pcts = (a.target_overseas_pct, a.target_cn_broad_pct, a.target_cn_sector_pct, a.target_hk_pct)
            if all(v is None for v in target_pcts):
                ref_weights = None
            elif any(v is None for v in target_pcts):
                raise ValueError("目标配置比例须同时传入海外、A股宽基、A股行业、港股四项（或全部留空）。")
            else:
                if any((not math.isfinite(v)) or v < 0.0 for v in target_pcts):
                    raise ValueError("目标配置比例须为非负有限数值。")
                pct_sum = sum(target_pcts)
                if abs(pct_sum - 100.0) > 0.5:
                    raise ValueError(f"四项参考比例之和须为 100%（±0.5%），当前为 {pct_sum:.2f}%。")
                ref_weights = dict(
                    overseas=round(a.target_overseas_pct / 100.0, 6),
                    cn_broad=round(a.target_cn_broad_pct / 100.0, 6),
                    cn_sector=round(a.target_cn_sector_pct / 100.0, 6),
                    hk=round(a.target_hk_pct / 100.0, 6),
                )
            sn = load_holdings_readonly()
            out(compute_rebalance_feasibility(holdings=sn["holdings"], as_of=sn["as_of"], reference_weights=ref_weights, monthly_cash_rmb=a.monthly_rmb, target_months=a.target_months), "rendered_text_cn")
        elif a.cmd == "rollup": out(roll(a.as_of), "summary_cn")
        elif a.cmd == "plan-add": print("已登记：", register_dca_plan(code=a.code, frequency=a.frequency, amount_rmb=a.amount, start_date=a.start_date, fee_rate=a.fee_rate, name=a.name)["plan_id"])
        elif a.cmd == "trade":
            t = parse_manual_trade_line(a.line); s = record_manual_trade(trade_date=t["date"], action=t["action"], code=t["code"], amount_rmb=t["amount_rmb"], fee_rate=t["fee_rate"])
            print(f"已记录：{s['date']} {s['action']} {s['code']}")
        elif a.cmd == "reconcile":
            d = reconcile_statement(parse_statement(Path(a.file).read_text("utf-8") if a.file else sys.stdin.read()), rollup_result=roll(a.as_of))
            if a.apply: d["apply_result"] = apply_reconciliation(d, db_path=Path(sqlite_path()), as_of=a.as_of, apply=True)
            out(d, "summary_cn")
    except ValueError as exc: print(f"参数错误：{exc}", file=sys.stderr); return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
