"""Show the already observed part of this month. Never estimate a probability from it."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pandas as pd

from . import china_release as pub
from . import cycle_archive
from .combined_evidence import decide, prior_change, sign
from .observation_sessions import MarketClock
from .review_inputs import ERRORS, current_index

LABELS = {"CN": "沪深300", "US": "标普500"}
COUNTRY = {"CN": "CHN", "US": "USA"}
EXPLANATION = (
    "按各自市场当月第一个交易日收盘回看三项。只用上月已发布的景气版本，"
    "债券至少退后七个自然日。从第二个收盘起看实际涨跌，不代表当时做过预报。"
)


def _clean(frame):
    if (
        list(frame.columns) != ["gov", "corp"]
        or not isinstance(frame.index, pd.DatetimeIndex)
        or frame.index.tz is not None
        or not frame.index.equals(frame.index.normalize())
        or not frame.index.is_monotonic_increasing
        or not frame.index.is_unique
        or len(frame) < 2
        or frame.isna().any().any()
        or not frame.gov.between(-5, 30).all()
        or not frame.corp.between(-5, 40).all()
    ):
        raise ValueError("共同债券报价有误")
    return frame


def _unpack(value):
    rows = value["pairs"]
    f = pd.DataFrame(rows, columns=["day", "gov", "corp"]).set_index("day")
    f.index = pd.to_datetime(f.index, format="%Y-%m-%d", errors="raise")
    if (
        not 2 <= len(f) <= 160
        or value["date"] != str(f.index[-1].date())
        or value["source"] != "DBAA/DGS10"
        or pub.digest(rows) != value["digest"]
    ):
        raise ValueError("债券日期或来源不符")
    return _clean(f)


def retain_pairs(cache, now, record, frame):
    """Reuse the verified monthly credit response; never fetch or edit daily rate files."""
    if len(frame) <= 2:
        # Old two-row fallback cannot reproduce the month-start comparison.
        return False
    f = _clean(frame.tail(150))
    rates = cycle_archive._rates(f, now.date())
    if (
        record["sources"]["USA"] != pub.digest(rates)
        or record["markets"]["USA"]["rates"] != rates
        or record["date"] != str(now.date())
    ):
        raise ValueError("美国债券共同报价与留存记录不符")
    rows = [[str(d.date()), float(g), float(c)] for d, g, c in f.itertuples(name=None)]
    data = dict(
        date=rows[-1][0],
        source="DBAA/DGS10",
        pairs=rows,
        digest=pub.digest(rows),
        edition=record["date"],
        anchor=pub.digest(rates),
    )
    _unpack(data)
    try:
        old = pub.read(cache, "monthly_bonds", now)["value"]
    except FileNotFoundError:
        old = None
    if old:
        before = _unpack(old)
        overlap = f.index.intersection(before.index)
        if not len(overlap) or (f.loc[overlap] - before.loc[overlap]).abs().max().max() > 1e-7:
            raise ValueError("已留存的美国债券报价发生变动")
        if data == old:
            return False
    pub.save(cache, "monthly_bonds", data, now)
    return True


def _us(cache, book, now):
    try:
        value = pub.read(cache, "monthly_bonds", now)["value"]
    except FileNotFoundError:
        # Initial public archive. Match corporate source by digest, and require two
        # independently retained Treasury tables to agree on every date used.
        root = cache.parent / "research_ext_data_r5"
        file = root / "fred_dbaa.parquet"
        if file.is_symlink() or file.stat().st_size > 4_000_000:
            raise ValueError("企业债来源需要核对") from None
        raw = file.read_bytes()
        if hashlib.sha256(raw).hexdigest() != book["sources"]["USA"]:
            raise ValueError("企业债资料与首次来源不一致") from None
        corp = pd.read_parquet(io.BytesIO(raw), columns=["baa"]).baa.tail(155)
        gov = pd.read_parquet(
            cache / "macro_context/us_yield_curve.parquet", columns=["dgs10"]
        ).dgs10
        alt = pd.read_parquet(root / "fred_dgs10.parquet", columns=["dgs10"]).dgs10
        f = _clean(pd.concat([gov.rename("gov"), corp.rename("corp")], axis=1).dropna())
        compare = alt.reindex(f.index)
        if compare.isna().any() or (f.gov - compare).abs().max() > 1e-7:
            raise ValueError("十年期国债报价不一致") from None
        return f
    rows = _unpack(value)
    if (
        value["edition"] != book["date"]
        or value["anchor"] != book["sources"]["USA"]
        or value["anchor"] != pub.digest(book["markets"]["USA"]["rates"])
        or cycle_archive._rates(rows, pub.day(value["edition"])) != book["markets"]["USA"]["rates"]
    ):
        raise ValueError("本期债券日期无法与景气资料核对")
    return rows


def _quotes(cache, market, first, book, now):
    if market == "US":
        f = _us(cache, book, now)
    else:
        p = cache / "cn_macro_credit_liquidity/cn_bond_credit_spread.parquet"
        f = pd.read_parquet(p, columns=["gov_3y", "mtn_aaa_3y"]).dropna()
        f.columns = ["gov", "corp"]
        f = _clean(f.tail(180))
    rates = prior_change(f.corp - f.gov, first)
    if not rates:
        raise ValueError("月初两期同日债券报价缺失")
    a = f.loc[rates["previous"]]
    b = f.loc[rates["quote"]]
    dc = round(b.corp - a.corp, 8)
    note = (
        "企业债本身的利率提高，即使差额缩小，企业借钱也未必便宜。"
        if dc > 0 and rates["extra"] < 0
        else ""
    )
    if rates["extra"] > 0 and dc <= 0:
        note = "差额扩大，但企业债本身的利率没有上升。"
    digits = 2 if market == "US" else 4
    return sign(-rates["extra"]), (
        f"{rates['previous']}至{rates['quote']}，企业债{a.corp:.{digits}f}%变为{b.corp:.{digits}f}%，"
        f"国债{a.gov:.{digits}f}%变为{b.gov:.{digits}f}%。两者差额变化{rates['extra']:+.{digits}f}个百分点。"
        + note
    )


def _prices(cache, market, now):
    clock = MarketClock(market, now)
    end = clock.latest
    if not end or end[:7] != now.astimezone(clock.zone).strftime("%Y-%m"):
        raise ValueError("当地本月还没有收盘")
    px = current_index(cache, market.lower(), end)
    dates = [day for day in clock.complete if day[:7] == end[:7]]
    first = pd.Timestamp(dates[0])
    end_date = clock.positions[dates[0]]
    if end_date < 199:
        raise ValueError("此前交易日历不全")
    days = clock.complete[end_date - 199 :]
    if list(px.loc[days[0] :].index.strftime("%Y-%m-%d")) != days:
        raise ValueError("月初或之后的行情不全")
    diff = float(px.at[first] / px.loc[:first].tail(200).mean() - 1)
    out = {"月初价格": f"{dates[0]}收盘相对200日均价{diff:+.2%}。"}
    if len(dates) == 1:
        out["已走过的行情"] = "本月第二个交易日尚未收盘，还不能从这天起算涨跌。"
    else:
        observed = px.loc[dates[1] :]
        start = float(observed.iloc[0])
        hi = observed.max() / start - 1
        lo = observed.min() / start - 1
        move = observed.iloc[-1] / start - 1
        hits = []
        if observed.min() * 100 <= start * 95:
            hits.append("曾跌到起点以下至少5%")
        if observed.max() * 100 >= start * 105:
            hits.append("曾涨到起点以上至少5%")
        result = "，".join(hits) or "收盘涨跌均未达到5%"
        out["已走过的行情"] = (
            f"{dates[1]}从{start:,.2f}点起算，到{end}收在{observed.iloc[-1]:,.2f}点，"
            f"累计{move:+.2%}。相对起点，{observed.idxmin().date()}最低{lo:+.2%}，"
            f"{observed.idxmax().date()}最高{hi:+.2%}。{result}。"
            "观察尚未结束，不计入历史准确率。"
        )
    return out, first, sign(diff), end


def _situation(x):
    if len(x) != 3 or not all(x):
        return "有一项持平或尚未核实，暂不判断三项是否同向。"
    z = decide(*x)
    if z["kind"] == "agree":
        if x[0] > 0:
            return "月初高于均价、景气回升、债券利率差缩小。三项同向也可能遇到下跌。"
        return "月初低于均价、景气转弱、债券利率差扩大。三项同向也可能出现反弹。"
    label = ("价格走势", "经济景气", "企业债和国债之间的利率差")[x.index(-z["majority"])]
    return label + "的方向和另两项相反，先分开看，不据此预报下跌。"


def current(cache: Path, now):
    """Keep verified price facts even if the latest survey or one bond table is absent."""
    issues = []
    result = {}
    closes = {}
    try:
        book = cycle_archive.read_archive(cache / "macro_context/research_cycles")
        if pub.day(book["date"]) > now.date():
            raise ValueError("资料核对日超前")
    except ERRORS:
        book = None
    for market, label in LABELS.items():
        try:
            row, first, direction, end = _prices(cache, market, now)
        except ERRORS:
            issues.append(f"{label}收盘、200日价格或休市日历未齐，暂不对照本月。")
            continue
        closes["中国" if market == "CN" else "美国"] = end
        votes = [direction]
        try:
            version = str(first.to_period("M") - 1)
            item = book["markets"][COUNTRY[market]]["history"][version]
            if item[0] >= version:
                raise ValueError("调查期与版本不一致")
            delta = round(item[1] - item[2], 8)
            votes.append(sign(delta))
            row["经济景气"] = (
                f"月初可用的是{version}发布版，统计到{item[0]}，较三个月前{delta:+.2f}点。"
            )
        except ERRORS:
            issues.append(f"{label}月初对应的景气版本暂缺，不能拿后来公布的资料代替。")
        try:
            vote, msg = _quotes(cache, market, first, book, now)
            row["融资价格"] = msg
            votes.append(vote)
        except ERRORS:
            issues.append(f"{label}缺少月初能核对的两期债券报价，暂不判断融资方向。")
        result[label] = {"三项关系": _situation(votes), **row}
    return {**result, "口径": EXPLANATION}, closes, issues
