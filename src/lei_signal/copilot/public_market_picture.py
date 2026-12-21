"""Opt-in evidence for explaining a Nasdaq-100 chart. No portfolio, orders or file writes."""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

GUIDE = (
    "按纳斯达克100核对半年收盘、美国实际利率、企业债成本、两种资金估算及近期公开原件。"
    "先说原计划是否需要变动，点明相反证据、数据日期和失效条件。要看图时画真实曲线。"
    "发布时间与统计日分开，不把同时发生当成因果。历史占比不预测涨跌。"
)
_REQUIRED = {"product-facts", "macro-sentiment-context", "news-weekly"}
_PICTURE = (
    r"图文|图解|图表|看图|给.{0,4}图|截图|配图|附图|折线图|走势[图线]|趋势图|"
    r"画.{0,5}图|图来[看说]|图上|图示|用图|结合图|对照图"
)
_SUBJECT = r"(?:纳斯达克|纳斯达克指数|纳指|nasdaq)-?(?:100|一百)(?!\d)|(?<![a-z])ndx(?![a-z\d])"
_OTHER = (
    r"综合指数|纳综|纳斯达克综合|纳斯达克生物|纳指综|纳指科技|ixic|qqq|"
    r"黄金|原油|比特币|港股|a股|纳(?:斯达克|指)(?:100|一百)?(?:等权|杠杆|反向|增强)|"
    r"哪个更|二选一|两只|两边|各自|两个指数|谁更|换成|个人资产|买多少|"
    r"人民币汇率|标普|道琼斯|恒生|沪深|科创|中证|上证|深证|创业板|半导体|费城|"
    r"持仓|仓位|账户|账本|我的基金|我的收益|买了|我有|交易记录|成本价|"
    r"场内|溢价|下单|替我买|替我卖|限额|额度|限购|起购|申购|手续费|费率|收费|渠道|"
    r"直销|代销|支付宝|天天基金|好买|哪里买|哪个平台|买哪|每月\d+|[0-9]元|"
    r"基金净值|基金对比|跟踪误差|(?<!\d)\d{6}(?!\d)|"
    r"回测|胜率|收益|复权|截至|当时|去年|昨天|上个月|历史回报|定投回报|模拟|"
    r"20\d\d年|20\d\d[-/.]\d|[0-9]+月[0-9]+日|"
    r"(?:别|跳过|排除|不(?:要|必|用|想|看|需|需要)?)(?:给我|给|看|做|画|出|查|带)?"
    r"(?:任何)?(?:图|新闻|宏观|折线|截图|历史)|纯文字|只要报价"
)
_FAILURES = (
    OSError,
    ValueError,
    ArithmeticError,
    AttributeError,
    LookupError,
    TypeError,
    ImportError,
    RuntimeError,
)
_FRED = "https://fred.stlouisfed.org/series/"


def _clean(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).lower())


def _names_index(text):
    # Bare Nasdaq is ambiguous except in a fund-plan question. Always name the convention.
    return re.search(_SUBJECT, text) or (
        re.search("纳指|纳斯达克|nasdaq", text) and re.search("定投|月投|场外", text)
    )


def requested(question, previous=None):
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 600:
        return False
    q = _clean(question)
    if re.search(_OTHER, q):
        return False
    if not re.search(_PICTURE, q):
        return bool(
            _names_index(q)
            and "场外" not in q
            and re.search(
                r"(?:适合|能不能|可不可以|可以|能|要不要|继续|暂停|该不该|值得)(?:开始|继续|做)?定投"
                r"|定投(?:吗|如何|行吗|合适吗|可以吗)",
                q,
            )
        )
    if _names_index(q):
        return bool(re.search("新闻|实事|时事|宏观|利率|资金面|历史|消息|定投|月投|综合判断", q))
    if not isinstance(previous, str) or not 1 <= len(previous.strip()) <= 600:
        return False
    old = _clean(previous)
    return bool(
        re.match("那|再|也|这个|这只|就|它|结合|给我|配|用|加|画", q)
        and re.search("宏观|历史|新闻|利率|消息|定投|资金面", q)
        and not re.search(_OTHER, old)
        and _names_index(old)
        and not re.search("基金|指数|股票|美股|a股|港股|标的|黄金|银行|[a-z]{2,}", q)
    )


def available(rows):
    return _REQUIRED.issubset({row["id"] for row in rows if row.get("access") == "read"})


def _point(s):
    return {"date": str(s.index[-1].date()), "value": round(float(s.iloc[-1]), 4)}


def _points(series):
    return [[str(at.date()), round(float(v), 4)] for at, v in series.items()]


def _index(src, cache, now, detail):
    q = src.closes(cache, now)
    top = q.max()
    return dict(
        **_point(q),
        start=str(q.index[0].date()),
        observations=len(q),
        unit="美元价格指数点位",
        high=[str(q.idxmax().date()), round(float(top), 2)],
        low=[str(q.idxmin().date()), round(float(q.min()), 2)],
        from_high_pct=round(100 * float(q.iloc[-1] / top - 1), 2),
        five_closes_ago=[str(q.index[-6].date()), round(float(q.iloc[-6]), 2)],
        change_five_sessions_pct=round(100 * float(q.iloc[-1] / q.iloc[-6] - 1), 2),
        note="本机行情。需另核指数公司和联储收盘原表，不替代基金净值。",
        check_urls=["https://indexes.nasdaq.com/index/Overview/NDX", _FRED + "NASDAQ100"],
        **({"daily": _points(q)} if detail else {}),
    )


def _rate(src, cache, now, detail, *, credit):
    if credit:
        q, first = src.credit_cost(cache, now)
        refs = [_FRED + src.CREDIT]
        note = f"公开原表从{first.date()}核起，更早为本机存档。反映低评级企业，不能代指纳指公司。"
    else:
        q, report = src.real_rates(cache, now)
        refs = report["refs"]
        note = " ".join(report["limitations"])
    ranks = {}
    for y in (3, 10):
        z = src.distribution(q, y)
        ranks[str(y)] = {k: z[k] for k in ("start", "n", "le", "median")}
        ranks[str(y)]["at_or_below_pct"] = round(100 * z["le"] / z["n"], 2)
    series = {}
    if detail:
        from pandas import DateOffset

        series["daily"] = _points(q.loc[q.index[-1] - DateOffset(months=6) :])
        series["monthly_low_median_high"] = [
            [str(x.index[-1].date()), float(x.min()), round(float(x.median()), 3), float(x.max())]
            for _, x in q.groupby(q.index.to_period("M"))
        ]
    return dict(
        **_point(q),
        unit="个百分点" if credit else "%",
        prior20=_point(q.iloc[:-20]),
        windows=ranks,
        note=note,
        sources=refs,
        **series,
    )


def _liquidity(src, cache, now, detail):
    frame, info = src.money(cache, now)
    a, b = [round(info[k] * 10, 2) for k in ("change_4w_wdtgal_busd", "change_4w_busd")]
    extra = {}
    if detail:
        from pandas import Timedelta

        four = frame.loc[frame.index[-1] - Timedelta(weeks=4) :]
        extra["weekly_change_from_start"] = {
            title: _points((four[col] - four[col].iloc[0]) * 10)
            for title, col in (
                ("周三存款", "net_liq_wdtgal_busd"),
                ("全周平均存款", "net_liq_wtregen_busd"),
            )
        }
    return dict(
        date=info["latest_date"],
        unit="亿美元",
        four_week_change={"周三存款": a, "全周平均存款": b},
        note=("两种算法方向相反，不采信增减方向。" if a * b < 0 else "")
        + "美联储资产扣除财政部存款和隔夜逆回购，不代表股票买卖金额。",
        sources=[_FRED + k for k in ("WALCL", "WDTGAL", "WTREGEN", "RRPONTSYD")],
        **extra,
    )


def collect_picture(request, *, cache=None, now=None, detail=False):
    """Summarise independent public sources. A failed panel must not suppress or promote another."""
    if (
        not isinstance(request, dict)
        or "question" not in request
        or request.keys() - {"question", "previous_question", "known_at"}
    ):
        raise ValueError("只接受原话、上一句和可选的历史时刻。")
    q = request["question"]
    gaps = []
    facts = {}
    if "known_at" in request or not requested(q, request.get("previous_question")):
        gaps.append("这里仅能查当前纳斯达克100的公开背景，不能拿新版数据回填历史决定。")
    else:
        from lei_signal.market_context import picture_inputs as src

        now = now or datetime.now(UTC)
        cache = cache or Path.home() / ".lei_signal_lab/cache"
        facts = {
            "index": "纳斯达克100",
            "checked_at": now.astimezone(src.CN).isoformat(timespec="seconds"),
        }
        for name, load in [
            ("半年收盘", lambda: _index(src, cache, now, detail)),
            ("十年期实际利率", lambda: _rate(src, cache, now, detail, credit=False)),
            ("低评级企业债多付的利息", lambda: _rate(src, cache, now, detail, credit=True)),
            ("资金估算", lambda: _liquidity(src, cache, now, detail)),
            ("公开原件线索", lambda: src.dated_releases(cache, now)),
        ]:
            try:
                facts[name] = load()
            except _FAILURES:
                gaps.append(name + "的原件、日期或连续性未核齐。不要补值或沿用上次判断。")
        events = facts.get("公开原件线索")
        if events:
            cov = events["coverage"]
            if not cov["checked"] or cov["limited"] or len(events["events"]) < events["selected"]:
                gaps.append("部分新闻来源或列表未查全，不能断定没有其他重要变化。")
            if not events["events"]:
                gaps.append("本期未取到匹配的美国原件。")
        last = facts.get("半年收盘", {}).get("date", "")
        for name in ("十年期实际利率", "低评级企业债多付的利息"):
            if name in facts and facts[name]["date"] < last:
                gaps.append(f"{name}只到{facts[name]['date']}，不当作{last}的数。")
        gaps.append(
            "另核指数公司最新盈利、估值、成分调整与重要政策原文。当前材料不能证明便宜或见底。"
        )
    usable = len(facts) > 2
    if usable:
        facts["scope"] = "按纳斯达克100举例，未确认个人资金期限、定投金额和具体基金。"
    if usable and not detail and re.search(_PICTURE, _clean(q)):
        facts["chart_source"] = {
            "call": "lei_signal.copilot.public_market_picture.collect_picture",
            "detail": True,
            "how": "用同一请求单独读取完整日期和曲线。重读时一并重算摘要，只用同批数据，缺日不补。",
        }
    return {
        "question": q,
        "status": "partial",
        "distinct_calls": int(usable),
        "evidence": [
            {
                "tool": "public-market-picture",
                "status": "partial",
                "as_of": {"checked_at": facts["checked_at"]},
                "facts": facts,
            }
        ]
        if usable
        else [],
        "open_needs": [{"text": q, "status": "partial", "reason": why} for why in gaps],
        "next": GUIDE + " 画图读取原序列，不从摘要点补线。三年和十年均列不高于最新值的次数与总数。",
    }
