"""Read facts for one named market. No strategy generation, portfolio access or model calls."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit

import pandas as pd

from lei_signal.api.close_sessions import last_completed
from lei_signal.market_context import picture_inputs as src

from . import public_market_picture as picture
from .decision_questions import ASSETS


def observation(ref, label, as_of, summary, source, urls, *, use="context", **details):
    return {
        "id": ref,
        "label": label,
        "as_of": as_of,
        "summary": summary,
        "source": source,
        "urls": urls,
        "use": use,
        **details,
    }


def _fund(cache, now, end, *, live):
    from lei_signal.market_context.review_inputs import current_sector
    from lei_signal.strategy_lab.candidate_close_data import read_candidate_bars
    from lei_signal.strategy_lab.data_portal import DataPortal

    portal = DataPortal(lab_home=cache.parent)
    try:
        bars = read_candidate_bars(portal, "512480.SS", as_of=end)
    except FileNotFoundError:
        if not live:
            raise
        from lei_signal.market_context.decision_fund_close import exchange_window

        return exchange_window(cache, now, end, portal), "上交所收盘与新浪份额折算原表"
    src.check(
        bars.attrs.get("fund_tick") == 0.001
        and bars.attrs.get("fund_basis") == 2
        and bars.attrs.get("adjusted") is True
        and datetime.fromisoformat(bars.attrs["requested_at"]) <= now
    )
    prices = src.close_window(bars.close, src.CN, end)
    # The sector reader also checks the exchange's unadjusted final close when available.
    check = current_sector(cache, "cn", prices)
    src.check(check.equals(prices.tail(len(check))))
    return prices, "雷系统行情"


def _market(cache, asset, now, end, *, live=False, ndx_bundle=None):
    previous_end = None
    if asset.fund:
        q, source = _fund(cache, now, end, live=live)
    elif asset.symbol == "^NDX" and live:
        from lei_signal.market_context import ndx_sources

        q, previous_end = ndx_sources.verified_window(cache, now, end, ndx_bundle)
        source = "纳斯达克，圣路易斯联储收录" if previous_end else "雷系统行情"
    else:
        q, source = src.closes(cache, now, symbol=asset.symbol), "雷系统行情"
    unit, precision = ("元", 3) if asset.fund else ("点", 2)
    # Split-adjusted history can contain half-ticks. Round only the displayed price.
    points = [
        [str(at.date()), round(float(v), 8 if asset.fund else precision)] for at, v in q.items()
    ]
    day, last = points[-1]
    src.check(day == str(end) and all(v > 0 for _, v in points))
    high = max(points, key=lambda x: x[1])
    low = min(points, key=lambda x: x[1])
    change = round((last / points[-6][1] - 1) * 100, 2)
    from_high = round((last / high[1] - 1) * 100, 2)
    urls = [asset.url]
    if asset.symbol == "^NDX":
        urls.append("https://fred.stlouisfed.org/series/NASDAQ100")
    if asset.fund:
        urls.append("https://finance.sina.com.cn/realstock/company/sh512480/qfq.js")
    row = observation(
        "price",
        "复权收盘价" if asset.fund else "指数收盘",
        day,
        f"收于{last:,.{precision}f}{unit}，近五个交易日{change:+.2f}%，距半年最高收盘{from_high:+.2f}%。",
        source,
        urls,
        use="price",
        unit=unit,
        precision=precision,
        value=last,
        start=points[0][0],
        observations=len(points),
        high=high,
        low=low,
        five_sessions_ago=points[-6],
        change_five_sessions_pct=change,
        from_high_pct=from_high,
        cross_check=asset.source,
        limit=(
            "基金按份额折算还原，不能代表整个行业。"
            if asset.fund
            else "指数点位不能代替基金净值。历史涨跌不能证明见底或便宜。"
        ),
    )
    if previous_end:
        row["urls"].append(ndx_sources.PRICES)
        row["limit"] = (
            f"本机只到{previous_end}。半年行情整体采用联储收录的纳指100收盘。" + row["limit"]
        )
    return row, points


def _rate(cache, now, credit):
    rate = picture._rate(src, cache, now, True, credit=credit)
    unit = rate["unit"]
    title = "低评级企业债额外利息" if credit else "美国十年期实际利率"
    key = "credit" if credit else "real_rate"
    prior = rate["prior20"]
    recent = rate["windows"]["3"]
    return observation(
        key,
        title,
        rate["date"],
        f"{title}为{rate['value']:.2f}{unit}，{prior['date']}为{prior['value']:.2f}{unit}。"
        f"近三年有{recent['at_or_below_pct']:.2f}%的日读数不高于本次。",
        "圣路易斯联储" if credit else "美国财政部",
        rate["sources"],
        unit=unit,
        precision=2,
        value=rate["value"],
        prior20=prior,
        windows=rate["windows"],
        limit=rate["note"] + "历史位置不代表未来涨跌概率。",
    ), rate["daily"]


def _money(cache, now):
    m = picture._liquidity(src, cache, now, False)
    v = m["four_week_change"]
    a, b = v["周三存款"], v["全周平均存款"]
    return observation(
        "balance",
        "美国资金变化估算",
        m["date"],
        f"近四周按周三存款算{a:+.2f}亿美元，按全周平均存款算{b:+.2f}亿美元。",
        "圣路易斯联储",
        m["sources"],
        use="conflict" if a * b < 0 else "context",
        limit=m["note"],
        unit=m["unit"],
        four_week_change=v,
    )


def _industry(cache, market, now):
    from lei_signal.market_context.review_inputs import fundamentals

    raw, _ = fundamentals(cache, market, now)
    local = now.astimezone(src.CN if market == "cn" else src.NY)
    age = pd.Period(local.date(), freq="M") - pd.Period(raw["month"], freq="M")
    src.check(1 <= age.n <= 2)
    if market == "cn":
        from lei_signal.fundamentals.semiconductor_valuation import url

        src.check(raw["pe"] > 0 and raw["pb"] > 0)
        return observation(
            "industry",
            "申万半导体行业估值",
            raw["date"],
            f"行业市盈率{raw['pe']:.2f}倍，市净率{raw['pb']:.2f}倍。",
            "申万宏源研究",
            [url(raw["date"], "MONTH")],
            scope=raw["scope"],
            values={"pe": raw["pe"], "pb": raw["pb"]},
            unit="倍",
            limit="申万行业样本与基金成分不同，月末数不能当作今天这只基金的估值。",
        )
    return observation(
        "industry",
        raw["scope"] + "产能利用率",
        raw["month"],
        f"产能利用率{raw['value']:.2f}%，上月{raw['previous']:.2f}%，上年同期{raw['year_back']:.2f}%。",
        "美联储工业月报",
        [raw["url"]],
        published=raw["published"],
        unit="%",
        limit="还包含其他电子元件，不能直接推算费城半导体指数公司的盈利。",
    )


def _research():
    from .research_release_boundary import load_research_authorization

    auth = load_research_authorization()
    if auth["status"] != "read":
        return {"status": "unknown", "items": [], "note": "未核实获准用于助手判断的研究版本。"}
    # This is an index for a separate read. A permission never establishes applicability.
    items = [
        {key: item[key] for key in ("id", "version", "title", "universe") if key in item}
        for item in auth["approved_for_agent"]
    ]
    return {
        "status": "read",
        "items": items,
        "note": (
            "仅供另查对应版本、对象和当日读数，本次未用它生成操作。"
            if items
            else "未查到获准用于助手判断的研究版本。"
        ),
    }


def valuation(data, cache, now, *, live, alternate=None, ndx_bundle=None):
    """One matched Nasdaq series. A missing vintage must never fall back to S&P earnings."""
    from datetime import date

    from lei_signal.market_context import ndx_context as ndx
    from lei_signal.market_context import ndx_sources as provider

    end = date.fromisoformat(data["expected_close"])
    try:
        raw = ndx.read(
            cache, now, end, data["curves"]["price"], live=live, payload=ndx_bundle or None
        )
    except provider.LaggingValuation as exc:
        data["gaps"].append(
            f"本次能核实的纳指100市盈率只到{exc.latest}。不能配{end}的利率算股债差，"
            "也不能据此说现在便宜。"
        )
        return
    except provider._FAILED + (ImportError,):
        data["gaps"].append(
            "纳斯达克100同日市盈率、国债或三年历史未核齐。缺股债差和上下轨，不借用标普数据。"
        )
        return
    p = raw["current"]
    urls = [
        f"https://github.com/{provider.REPO}/tree/{raw['proof']['revision']}/csv",
        provider.CMT,
        provider.NOMINAL + str(end.year),
    ]
    note = ndx.summary(p)
    other = {}
    if alternate is not None:
        src.check(
            isinstance(alternate, dict)
            and set(alternate) == {"day", "url", "pe", "checked_original"}
            and alternate["day"] == str(end)
            and alternate["checked_original"] is True
            and type(alternate["pe"]) in (int, float)
            and 0 < alternate["pe"] < 1000
            and alternate["url"]
            == "https://www.gurufocus.com/economic_indicators/6778/nasdaq-100-pe-ratio"
        )
        changed = 100 / alternate["pe"] - p["nominal"]
        other = {"alternate": {"pe": alternate["pe"], "source": "GuruFocus", "gap": changed}}
        urls.append(alternate["url"])
        note += (
            f"仅换用另一家当日市盈率{alternate['pe']:.2f}倍，"
            f"差为{changed:+.2f}个百分点，不共用轨道。"
        )
    data["facts"]["erp"] = observation(
        "erp",
        "纳指100盈利与十年期美债之差",
        str(end),
        note,
        "蛋卷估值公开存档、联储与美国财政部",
        urls,
        **{k: v for k, v in p.items() if k != "as_of"},
        **other,
        precision=2,
        unit="个百分点",
        limit="第三方滚动市盈率估算。按记录生成时最近美股收盘匹配名义利率。"
        "轨道用此前三年均值上下各两倍标准差。只能说明相对位置，不能推算未来收益或买点。",
    )
    data["curves"]["erp"] = raw.pop("curve")
    data["valuation"] = raw
    for key in ("real_rate", "credit"):
        if key in data["facts"]:
            macro = data["facts"][key]
            decade = macro["windows"]["10"]
            macro["summary"] += (
                f"拉长到十年，{decade['at_or_below_pct']:.2f}%不高于本次，"
                f"中位数{decade['median']:.2f}{macro['unit']}。"
            )
    if raw["examples"]:
        comp = raw["comparison"]
        count = "两例" if len(raw["examples"]) == 2 else "唯一完整的一例"
        data["facts"]["history"] = observation(
            "history",
            "仅股债差接近的往事",
            str(end),
            f"{comp['first']}至{comp['last']}有{comp['n']}个资料齐的可比日，"
            f"实际利率最高为{comp['high']:.2f}%。排除最近一年，只按股债差从近到远选两天，"
            f"彼此至少相隔一百八十三天。{count}仅作说明。",
            "纳斯达克、联储、雷系统与估值存档",
            [provider.PRICES, *urls[:3]],
            use="illustration",
            examples=raw["examples"],
            limit=f"{count}不能估计胜率或归因，均未计分红、汇率和费用。更早的信用资料来自本机旧存档。",
        )
    if len(raw["examples"]) != 2:
        data["gaps"].append("早期行情或同时期利率未核齐，缺少完整的历史对照。")


def read_public(scope, cache, now):
    """Independent failure boundaries. News headlines are leads, not corroboration."""
    from lei_signal.market_context.review_backdrop import read_backdrop

    asset = ASSETS[scope["key"]]
    zone = src.NY if asset.market == "us" else src.CN
    end = last_completed(now, zone.key)
    if end is None:
        raise ValueError("该市场最近一次应收盘日期未核清。")
    facts, curves, gaps = {}, {}, []

    def read(label, reader):
        try:
            record = reader()
            if isinstance(record, tuple):
                row, points = record
                curves[row["id"]] = points
            else:
                row = record
            facts[row["id"]] = row
        except picture._FAILURES:
            gaps.append(label + "的日期、原表或连续性未核齐。")

    read(
        asset.name + "截至" + str(end) + "的半年收盘",
        lambda: _market(
            cache,
            asset,
            now,
            end,
            live=scope.get("live", False),
            ndx_bundle=scope.get("ndx_bundle"),
        ),
    )
    if asset.market == "us":
        read("美国实际利率", lambda: _rate(cache, now, False))
        read("低评级企业债额外利息", lambda: _rate(cache, now, True))
        read("资金估算", lambda: _money(cache, now))
        for key in ("real_rate", "credit"):
            if key in facts and facts[key]["as_of"] < str(end):
                gaps.append(
                    f"{facts[key]['label']}只到{facts[key]['as_of']}，不可当作{end}的读数。"
                )
    if asset.industry:
        read("行业月报", lambda: _industry(cache, asset.market, now))
    try:
        rows, issues = read_backdrop(cache, now, asset.market, str(end))
        gaps.extend(issues)
        for obj in rows:
            key = {
                "首次申领失业金": "jobs",
                "十年期通胀补偿": "inflation",
                "央行社会融资与实体贷款": "financing",
                "银行间7天资金成本": "repo",
            }[obj["label"]]
            facts[key] = observation(
                key,
                obj["label"],
                obj["as_of"],
                obj["text"],
                urlsplit(obj["url"]).hostname,
                [obj["url"]],
                **({"published": obj["published"]} if obj.get("published") else {}),
            )
    except picture._FAILURES:
        gaps.append("本地宏观原表未核齐。")
    try:
        feed = src.dated_releases(cache, now, market=asset.market)
        for i, item in enumerate(feed["events"], 1):
            key = f"news_{i}"
            facts[key] = observation(
                key,
                item.get("scope_tag") or "公开报道线索",
                item["date"],
                item["title"],
                item.get("source") or urlsplit(item["url"]).hostname,
                [item["url"]],
                use="lead",
                window_end=feed["as_of"],
                limit="日期为事件记录日，入选理由前另核原文、统计期与生效日。",
            )
        cov = feed["coverage"]
        if (
            not feed["events"]
            or not cov["checked"]
            or cov["limited"]
            or len(feed["events"]) < feed["selected"]
        ):
            gaps.append("新闻来源或列表未查全，不能推断没有重要变化。")
    except picture._FAILURES:
        gaps.append("近期新闻原件未核齐，不能断言没有大事。")
    try:
        research = _research()
    except picture._FAILURES:
        research = {"status": "unknown", "items": [], "note": "研究使用许可未核实。"}
    if research["status"] != "read":
        gaps.append(research["note"])
    return {
        "expected_close": str(end),
        "facts": facts,
        "curves": curves,
        "gaps": gaps,
        "research": research,
    }
