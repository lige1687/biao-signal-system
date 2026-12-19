"""Current sector membership, public filings, issuer disclosures and matched sample prices."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pandas as pd

from .weekly_participation import changes

_DIRECTORY = "research_industry"
_REQUIRED = ("YSTZ", "SJLTZ", "MGJYXJJE", "BASIC_EPS")


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _quote_rows(body: bytes, universe: set[str], session: str) -> dict:
    returns = {}
    for line in body.decode("gb18030").strip().splitlines():
        cols = line.split("~")
        key = line[2:10]
        if (
            len(cols) < 35
            or line[:2] != "v_"
            or key in returns
            or key not in universe
            or cols[2] != key[2:]
            or cols[30][:8] != session.replace("-", "")
            or not re.fullmatch(r"\d{14}", cols[30])
            or cols[30][8:12] < "1500"
        ):
            raise ValueError("国内行业报价名单或收盘日期不符")
        close, prior, pct = map(float, (cols[3], cols[4], cols[32]))
        if (
            min(close, prior) <= 0
            or not all(map(math.isfinite, (close, prior, pct)))
            or abs(((close / prior - 1) * 100) - pct) > 0.011
        ):
            raise ValueError("前收、现价和涨跌幅不一致")
        returns[key] = [close, pct]
    if set(returns) != universe:
        raise ValueError("行业当日行情未覆盖整份成分表")
    return returns


def _accounts(earnings: dict, names: dict[str, str], at: date) -> dict:
    report = earnings["result"]
    if not earnings["success"] or report["pages"] != 1 or report["count"] != len(names):
        raise ValueError("报告可能缺页")
    df = pd.DataFrame(report["data"]).set_index("SECURITY_CODE")
    if (
        df.index.has_duplicates
        or set(df.index) != set(names)
        or any(str(df.at[k, "SECURITY_NAME_ABBR"]).strip() != v.strip() for k, v in names.items())
    ):
        raise ValueError("财报名单与指数成分不一致")
    asof = pd.to_datetime(df.REPORTDATE)
    notice = pd.to_datetime(df.NOTICE_DATE)
    if (
        asof.nunique() != 1
        or asof.isna().any()
        or notice.isna().any()
        or not asof.dt.is_quarter_end.all()
        or not (asof < notice).all()
        or notice.max().date() > at
    ):
        raise ValueError("报告期与实际披露日待核对")
    for col in _REQUIRED:
        if not df[col].map(lambda n: type(n) in (float, int) and math.isfinite(n)).all():
            raise ValueError("财报数据不全")
    return {
        "period": str(asof.iloc[0].date()),
        "published": [str(notice.min().date()), str(notice.max().date())],
        "n": len(df),
        "sales_growth": int(df.YSTZ.gt(0).sum()),
        "profit_growth": int(df.SJLTZ.gt(0).sum()),
        "positive_eps": int(df.BASIC_EPS.gt(0).sum()),
        "cash_positive": int(df.MGJYXJJE.gt(0).sum()),
        "profit_growth_cash_negative": int((df.SJLTZ.gt(0) & df.MGJYXJJE.lt(0)).sum()),
        "both_growth": int((df.YSTZ.gt(0) & df.SJLTZ.gt(0)).sum()),
        "sales_growth_median": round(float(df.YSTZ.median()), 2),
    }


def import_industry(sources: Path, cache: Path, *, now: datetime | None = None) -> Path:
    """Import a verified, dated set of local public-source files with no network access."""
    primary = json.loads((sources / "primary.json").read_bytes())
    asof = date.fromisoformat(primary["captured"])
    zone = ZoneInfo("Asia/Shanghai")
    now = now or datetime.now(zone)
    if now.utcoffset() is None or asof > now.astimezone(zone).date():
        raise ValueError("行业采集时间待核对")
    origins = {
        "H30184cons.xls": ("download", "oss-ch.csindex.com.cn"),
        "cn-sector-earnings.json": ("collected", "datacenter-web.eastmoney.com"),
        "quotes.txt": ("fetched", "qt.gtimg.cn"),
    }
    hashes = {"primary": _hash((sources / "primary.json").read_bytes())}
    for raw, receipt in (
        ("H30184cons.xls", "H30184-source.json"),
        ("cn-sector-earnings.json", "cn-sector-earnings-source.json"),
        ("quotes.txt", "quotes-source.json"),
    ):
        digest = _hash((sources / raw).read_bytes())
        meta = json.loads((sources / receipt).read_bytes())
        field, host = origins[raw]
        address = urlsplit(meta["url"])
        moment = datetime.fromisoformat(meta[field])
        if (
            not moment.tzinfo
            or moment > now
            or moment.astimezone(zone).date() != asof
            or address.scheme != "https"
            or address.netloc != host
            or meta.get("code", meta.get("status", 200)) != 200
            or digest != meta["sha256"]
        ):
            raise ValueError("行业原件与采集记录不符")
        hashes[raw] = digest
    members = pd.read_excel(sources / "H30184cons.xls", dtype=str)
    if (
        members.shape[1] < 8
        or set(members.iloc[:, 1]) != {"H30184"}
        or members.iloc[:, 4].duplicated().any()
        or members.iloc[:, 0].nunique() != 1
        or not members.iloc[:, 4].str.fullmatch(r"[036]\d{5}").all()
    ):
        raise ValueError("中证半导体名单缺失或重复")
    session = datetime.strptime(members.iloc[0, 0], "%Y%m%d").date()
    if session > asof or not 0 <= (asof - session).days <= 7:
        raise ValueError("中证半导体名单日期未核实")
    names = dict(zip(members.iloc[:, 4], members.iloc[:, 5], strict=True))
    tickers = {("sh" if code.startswith("6") else "sz") + code for code in names}
    quotes = _quote_rows((sources / "quotes.txt").read_bytes(), tickers, str(session))
    summary = _accounts(json.loads((sources / "cn-sector-earnings.json").read_bytes()), names, asof)
    us_names = primary["smh"]["stocks"]
    if (
        len(set(us_names)) != len(us_names)
        or not us_names
        or not all(re.fullmatch(r"[A-Z]{1,6}", s) for s in us_names)
        or not 0 <= (asof - date.fromisoformat(primary["smh"]["date"])).days <= 7
    ):
        raise ValueError("美国持股日期或名单待核实")
    if (
        urlsplit(primary["smh"]["canonical"]).netloc != "www.vaneck.com"
        or urlsplit(primary["smh"]["canonical"]).scheme != "https"
        or urlsplit(primary["cn_members"]).netloc != "oss-ch.csindex.com.cn"
        or urlsplit(primary["cn_members"]).scheme != "https"
    ):
        raise ValueError("行业成分来源需要复核")
    for k, host in (
        ("tsmc", "pr.tsmc.com"),
        ("nbs", "www.stats.gov.cn"),
        ("sia", "www.semiconductors.org"),
    ):
        observation = primary[k]
        ts = date.fromisoformat(observation["published"])
        if not observation["period"] < ts.strftime("%Y-%m") and k != "nbs":
            raise ValueError("行业公告期次冲突")
        period = pd.Period(observation["period"], freq="M")
        address = urlsplit(observation["url"])
        if (
            str(period) != observation["period"]
            or period > pd.Period(ts, freq="M")
            or ts > asof
            or address.scheme != "https"
            or address.netloc != host
            or address.query
            or address.fragment
        ):
            raise ValueError("来源日期或网址不完整")
    for src, field in (
        ("nbs", "new_orders"),
        ("nbs", "manufacturing"),
        ("tsmc", "yoy"),
        ("sia", "yoy"),
    ):
        if not math.isfinite(primary[src][field]):
            raise ValueError("原件读数无效")
    snapshot = {
        "version": 1,
        "primary": primary,
        "digests": hashes,
        "quotes": quotes,
        "accounts": summary,
        "cn_date": str(session),
    }
    _check_snapshot(snapshot, asof)
    data = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    folder = cache / "macro_context" / _DIRECTORY
    folder.mkdir(exist_ok=True, parents=True)
    target = folder / f"evidence-{asof}-{_hash(data)}.json"
    if any(folder.glob("evidence-*.json")):
        previous = sector_sample(cache, now.astimezone(zone).date())
        if (
            asof < date.fromisoformat(previous["primary"]["captured"])
            or snapshot["cn_date"] < previous["cn_date"]
            or snapshot["accounts"]["period"] < previous["accounts"]["period"]
            or primary["smh"]["date"] < previous["primary"]["smh"]["date"]
            or any(
                primary[k]["period"] < previous["primary"][k]["period"]
                for k in ("tsmc", "sia", "nbs")
            )
        ):
            raise ValueError("行业发布日期、报告期或名单日期倒退，保留原件")
    if target.is_file() and target.read_bytes() == data:
        return target
    if any(folder.glob(f"evidence-{asof}-*.json")):
        raise ValueError("同日资料冲突，保留旧版本")
    with target.open("xb") as file:
        file.write(data)
    if sector_sample(cache, asof) != snapshot:
        raise ValueError("行业资料校验失败")
    return target


def _check_snapshot(d: dict, captured: date) -> None:
    """A truncated snapshot must not turn into a smaller but apparently complete sample."""
    a, p, hashes = d["accounts"], d["primary"], d["digests"]
    n = a["n"]
    first, last = map(date.fromisoformat, a["published"])
    if (
        d["version"] != 1
        or set(hashes) != {"primary", "H30184cons.xls", "cn-sector-earnings.json", "quotes.txt"}
        or not all(re.fullmatch("[0-9a-f]{64}", v) for v in hashes.values())
        or type(n) is not int
        or n != len(d["quotes"])
        or not n
        or not date.fromisoformat(a["period"]) < first <= last <= captured
        or not all(
            type(a[k]) is int and 0 <= a[k] <= n
            for k in (
                "sales_growth",
                "profit_growth",
                "cash_positive",
                "profit_growth_cash_negative",
                "both_growth",
                "positive_eps",
            )
        )
        or a["profit_growth_cash_negative"] > min(a["profit_growth"], n - a["cash_positive"])
        or a["both_growth"] > min(a["sales_growth"], a["profit_growth"])
        or not p["smh"]["stocks"]
        or len(p["smh"]["stocks"]) != len(set(p["smh"]["stocks"]))
        or any(
            not 0 <= (captured - date.fromisoformat(v)).days <= 7
            for v in (d["cn_date"], p["smh"]["date"])
        )
    ):
        raise ValueError("行业记录时间或覆盖冲突")


def sector_sample(cache: Path, day: date) -> dict:
    directory = cache / "macro_context" / _DIRECTORY
    rows = sorted(directory.glob("evidence-*.json"))
    if not rows:
        raise FileNotFoundError("未核对行业公开资料")
    path = rows[-1]
    body = path.read_bytes()
    d = json.loads(body)
    captured = date.fromisoformat(d["primary"]["captured"])
    if (
        captured > day
        or path.name != f"evidence-{captured}-{_hash(body)}.json"
        or (len(rows) > 1 and rows[-2].name.startswith(f"evidence-{captured}-"))
    ):
        raise ValueError("行业资料日期或内容冲突")
    _check_snapshot(d, captured)
    return d


def participation(sample: dict, market: str, weekly: dict) -> dict:
    """Use only actual common prices. Do not count missing stocks as unchanged."""
    if market not in {"cn", "us"}:
        raise ValueError("行业样本只支持已核对的市场")
    is_cn = market == "cn"
    names = set(sample["quotes"] if is_cn else sample["primary"]["smh"]["stocks"])
    as_of = sample["cn_date"] if is_cn else sample["primary"]["smh"]["date"]
    start, previous, end = weekly["dates"]
    if (
        not start < previous < end
        or as_of > end
        or (date.fromisoformat(end) - date.fromisoformat(as_of)).days > 31
    ):
        raise ValueError("行业名单与最近完整周距离超过一个月或尚未生效，暂不比较")
    prices = {key: val for key, val in weekly["prices"].items() if key in names}
    result = {
        "membership": as_of,
        "universe": len(names),
        "dates": [start, previous, end],
        "missing_names": sorted(names.difference(prices)),
        **changes(prices),
    }
    if is_cn and as_of == end:
        for key, series in prices.items():
            if series[2] is not None and abs(series[2] - sample["quotes"][key][0]) > 0.005:
                raise ValueError("国内行业行情与同批周度收盘价不同")
    return result
