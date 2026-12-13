"""Comparisons for low-frequency review, independent of chat, accounts and execution.

Compare only within each named pair. A match describes direction, never the
number of independent votes. Keep source families and horizons in the result.
"""

from __future__ import annotations

from datetime import date

_LABELS = {
    "participation": "指数和多数股票",
    "horizons": "不同期限的均价",
    "margin": "沪深融资余额与股指共同日期",
    "survey": "生产和新订单",
    "inventory": "库存、在手订单和出厂价",
    "credit": "社会融资和其中的贷款",
    "risk": "股市和企业债共同日期",
    "labor": "失业救济的单周和四周平均",
    "consumption": "实际消费和物价",
}


def _sign(x):
    return (x > 0) - (x < 0)


def _pair(left, right, *, horizons=False):
    if not left or not right:
        return "inconclusive"
    if _sign(left) == _sign(right):
        return "aligned"
    return "different_horizons" if horizons else "opposed"


def _day(d):
    dt = date.fromisoformat(d)
    return f"{dt.month}月{dt.day}日"


def _month(d):
    return f"{int(d[5:7])}月"


def _move(value):
    if not value:
        return "持平"
    size = f"{abs(value):.2f}%" if abs(value) >= 0.01 else "不足0.01%"
    return ("涨" if value > 0 else "跌") + size


def _base(key, market, kind, families, evidence, state, text, revisit, source):
    return dict(
        key=key,
        market=market,
        label_cn=_LABELS[key],
        comparison=kind,
        families=families,
        state=state,
        evidence=evidence,
        text_cn=text,
        next_check_cn=revisit,
        source_cn=source,
    )


def _prices(week):
    market = week["market"]
    end = week["advancers"] or {}
    pool = end.get("held_list") or end
    if not week["index"] or not pool:
        return None
    change = week["index"]["current_pct"]
    up, down = pool["current"]["up"], pool["current"]["down"]
    # A missing constituent never contributes to either side of the majority.
    majority = 1 if 2 * up > pool["total"] else -1 if 2 * down > pool["total"] else 0
    state = _pair(change, majority)
    label = "周初名单" if pool is not end else "期末名单" if market == "cn" else "登记样本"
    direction = "同向" if state == "aligned" else "反向" if state == "opposed" else "方向未定"
    majority_text = f"{down}只跌" if majority < 0 else f"{up}只涨"
    text = (
        f"{week['index_cn']}{_move(change)}，{label}可比{pool['common']}只中{majority_text}，"
        f"指数与多数股票{direction}。"
    )
    if (week.get("prior_observation") or {}).get("review") == "revised":
        text += "前次资料有修订。"
    data = dict(
        period=week["dates"][-1],
        previous_period=week["dates"][-2],
        index_pct=change,
        up=up,
        down=down,
        total=pool["total"],
        eligible=pool["common"],
        scope=label,
    )
    return _base(
        "participation",
        market,
        "index_vs_count",
        ["prices"],
        data,
        state,
        text,
        "下次按原名单重算，未核逐股权重前不归因。",
        week["index"]["source_cn"],
    )


def _levels(week):
    levels = (week["breadth"] or {}).get("levels")
    if not levels:
        return None
    sides = [2 * levels[k]["above"] - levels[k]["eligible"] for k in ("20", "50", "200")]
    if 0 in sides:
        state, message = "inconclusive", "有一期刚好一半"
    elif min(sides) > 0:
        state, message = "aligned", "三个期限都过半"
    elif max(sides) < 0:
        state, message = "aligned", "三个期限都未过半"
    else:
        state = "different_horizons"
        message = (
            ("短期过半，长期未过半" if sides[0] > 0 else "短期未过半，长期过半")
            if sides[0] * sides[2] < 0
            else "中间期限方向不同"
        )
    proportions = "、".join(f"{levels[k]['pct']:.1f}%" for k in ("20", "50", "200"))
    text = f"{week['pool_cn']}高于20日、50日、200日均价的各占{proportions}，{message}。"
    return _base(
        "horizons",
        week["market"],
        "same_day_different_lengths",
        ["prices"],
        dict(period=week["dates"][-1], levels=levels, universe=week["pool_cn"]),
        state,
        text,
        "各期限只算价格记录够长的股票，先核样本变化。",
        week["pool_cn"] + "日线汇总",
    )


def _margin(data):
    change, delta = data["index_change_pct"], data["change_yi"]
    state = _pair(change, delta)
    amount = ("增加" if delta > 0 else "减少") + f"{abs(delta):.2f}亿元" if delta else "持平"
    verdict = {"aligned": "同向", "opposed": "反向", "inconclusive": "方向未定"}[state]
    text = (
        f"仅比{_day(data['previous_period'])}至{_day(data['period'])}，沪深300{_move(change)}，"
        f"两市借钱买股的未还余额{amount}，{verdict}。"
    )
    return _base(
        "margin",
        "cn",
        "matching_closes",
        ["prices", "exchange_margin"],
        data,
        state,
        text,
        "等两市都公布后再比，余额变化不能说明谁在买。",
        "上交所、深交所和沪深300收盘",
    )


def _survey(data):
    current = data["current"]
    production, demand = current["production"], current["new_orders"]
    state = _pair(production - 50, demand - 50)

    def direction(v):
        return "扩张" if v > 50 else "收缩" if v < 50 else "持平"

    text = (
        f"{_month(data['period'])}制造业生产{production:g}、新订单{demand:g}，以50为界，"
        f"生产{direction(production)}，订单{direction(demand)}。"
    )
    return _base(
        "survey",
        "cn",
        "same_month_survey",
        ["manufacturing_survey"],
        data,
        state,
        text,
        "下月看新订单和生产能否一起扩张。",
        "国家统计局",
    )


def _inventory(data):
    current = data["current"]
    if not {"finished_inventory", "output_price", "backlog"} <= current.keys():
        return None
    stock, backlog, price = (current[k] for k in ("finished_inventory", "backlog", "output_price"))
    orders = current["new_orders"]
    if orders < 50 < stock:
        caution = "订单收缩且库存增加，需查积压"
    elif orders > 50 > stock:
        caution = "订单扩张且库存减少，需查交货"
    elif orders < 50 and stock < 50:
        caution = "订单和库存都减少，不能据此说畅销"
    elif orders > 50 and stock > 50:
        caution = "订单和库存都增加，需查备货原因"
    else:
        caution = "订单或库存持平，需看下月"
    text = f"产成品库存{stock:g}、在手订单{backlog:g}、出厂价{price:g}。{caution}。"
    return _base(
        "inventory",
        "cn",
        "orders_vs_inventory",
        ["manufacturing_survey"],
        data,
        "context",
        text,
        "再看在手订单和出厂价，库存下降不等同于需求改善。",
        "国家统计局",
    )


def _credit(data):
    total, loans = data["financing"], data["loans"]
    state = _pair(total["current"] - total["previous"], loans["current"] - loans["previous"])
    conclusion = {"aligned": "方向相同", "opposed": "方向相反", "inconclusive": "有一项持平"}[state]
    text = (
        f"{_month(data['period'])}社会融资余额同比增速从{total['previous']:g}%到{total['current']:g}%，"
        f"其中实体人民币贷款增速从{loans['previous']:g}%到{loans['current']:g}%，{conclusion}。"
    )
    return _base(
        "credit",
        "cn",
        "total_vs_component",
        ["financing"],
        data,
        state,
        text,
        "下期看贷款增速是否跟上总量，不能用总量代表所有借款人。",
        "中国人民银行",
    )


def _risk(data):
    change = data["index_change_pct"]
    start, end = data["previous_period"], data["period"]
    spread = data["spread"] - data["prior_spread"]
    # Rising spreads and falling shares both suggest greater market stress.
    state = _pair(change, -spread)
    if state == "aligned":
        verdict = "两边压力都增加" if change < 0 else "两边压力都减轻"
    else:
        verdict = "股债方向有分歧" if state == "opposed" else "未能互相确认"
    text = (
        f"只比{_day(start)}至{_day(end)}，标普500{_move(change)}，高风险公司债比国债多出的收益"
        f"从{data['prior_spread']:g}到{data['spread']:g}个百分点，{verdict}。"
    )
    return _base(
        "risk",
        "us",
        "matching_closes",
        ["prices", "corporate_bonds"],
        data,
        state,
        text,
        "等下一次股债都有数据的收盘，再看两边压力是否同向。",
        "圣路易斯联储与股指收盘",
    )


def _labor(data):
    week = data["claims"] - data["prior_claims"]
    average = data["average"] - data["prior_average"]
    state = _pair(week, average, horizons=True)
    text = (
        f"截至{_day(data['period'])}，初次申请失业救济人数从{data['prior_claims']:,}到{data['claims']:,}，"
        f"四周平均从{data['prior_average']:,.0f}到{data['average']:,.0f}。"
    )
    if state == "different_horizons":
        text += "单周和四周方向相反。"
    return _base(
        "labor",
        "us",
        "single_week_vs_average",
        ["claims"],
        data,
        state,
        text,
        "四周均值受移出计算的旧周影响，再看本周变化能否延续。",
        "美国劳工部和圣路易斯联储",
    )


def _consumption(data):
    real, prices = data["real_spending"]["current"], data["prices"]["current"]
    text = f"{_month(data['period'])}扣除物价的消费比上月{_move(real)}，消费价格{_move(prices)}。"
    return _base(
        "consumption",
        "us",
        "real_spending_and_prices",
        ["household_spending"],
        data,
        "context",
        text,
        "下月再核扣除物价的消费，涨价不能算消费量增加。",
        "美国经济分析局",
    )


def comparisons(weeks, economy):
    """Missing is a separate outcome, never agreement or a neutral observation."""
    out = []
    for week in weeks:
        market = week["market"]
        pairs = [("participation", _prices, week), ("horizons", _levels, week)]
        pairs.extend(
            [
                ("margin", _margin, economy.get("margin")),
                ("survey", _survey, economy.get("survey")),
                ("inventory", _inventory, economy.get("survey")),
                ("credit", _credit, economy.get("credit")),
            ]
            if market == "cn"
            else [
                ("risk", _risk, economy.get("risk")),
                ("labor", _labor, economy.get("labor")),
                ("consumption", _consumption, economy.get("consumption")),
            ]
        )
        for key, fn, data in pairs:
            row = fn(data) if data else None
            out.append(
                row
                or dict(
                    market=market,
                    key=key,
                    label_cn=_LABELS[key],
                    state="unavailable",
                    evidence={},
                    families=[],
                )
            )
    return out
