"""Read verified outcomes for disagreements and funding attribution. Never vote on a live trade."""

from __future__ import annotations

PERIOD = (
    "2021年9月至2023年8月。月初判断，从下次收盘到下月第二个交易日收盘，"
    "只核对行业内公司等额持有的涨跌。同行业当月算一次，31个行业合计只有23个判断月。"
)
BASIS = (
    "大盘看沪深300趋势、景气和企业债与国债的利率差。"
    "行业看上涨、收入增长、利润改善的公司是否各过半。三项按多数判断。"
    "日常对照展示过去5天已发生的涨跌，历史检验核对之后一个月，二者分开看。"
)
TRADE_LIMIT = (
    "这组核对的是行业方向。没有模拟在大盘和行业之间切换的交易，不能宣称多赚。"
    "历史公司偏向至今仍有报价的沪深公司，报表可能被更正。"
)


def _opposite(case):
    x = case["opposite"]
    n = x["n"]
    a, b = x["industry"], x["market"]
    lo, hi = x["ci"]
    return (
        f"在{x['months']}个月中有{n}次分歧，听行业猜对{a}次（{a / n:.1%}），"
        f"听大盘猜对{b}次（{b / n:.1%}）。行业比大盘{(a - b) * 100 / n:+.1f}个百分点。"
        f"按连续3个月一起重抽，差异的95%范围为{lo * 100:+.1f}至{hi * 100:+.1f}个百分点。"
    )


def sectors(z, view=""):
    if not z or not z.get("cross"):
        return {"证据范围": "尚无足够证据认定固定听一方能多赚。历史资料待核。"}
    data = z["cross"]
    main = data["review-20"]
    a = main["same"]
    out = {
        "判断": "相反时，行业在较近一段更准，早一段大盘更准。"
        "先核对盈利和股价反映的时间，暂停推断下月涨跌。",
        "大盘与行业相反": _opposite(main),
        "两边一致": (
            f"有{a['n']}次方向相同，猜对{a['industry']}次（{a['industry'] / a['n']:.1%}）。"
            "两边一致也不能当作预测更可靠。"
            f"另有{main['unknown']['n']}次缺少共同判断，未计入。"
        ),
        "对照期与对象": PERIOD,
    }
    if view in {"简版", "摘要"}:
        return out
    x = main["opposite"]["example"][0]
    out.update(
        {
            "原来较早的11个月": "2020年5月至2021年4月。" + _opposite(data["dev-20"]),
            "上涨家数从二十日改看五日": _opposite(data["review-5"]),
            "听行业判断错的例子": (
                f"{x[1]}，{x[0]}行业与大盘相反，跟随行业判断会猜错。"
                f"随后约一个月，这组公司的等额涨跌为{x[2]:+.2%}。"
            ),
            "如何比较": BASIS,
            "交易限制": TRADE_LIMIT,
        }
    )
    return out


def context(z, orders, cycle):
    """Compare only contemporaneous observations for the same calendar month."""
    if not z or not z.get("orders"):
        return {}
    if not orders or not cycle or cycle.get("观察月") != orders.get("month"):
        return {"可比范围": "景气和订单没有核到相同月份，暂不对照这两项的历史。"}
    x, y = cycle["三个月变化（点）"], orders["orders"] - 50
    if not x or not y:
        return {"可比范围": "景气变化为零或新订单刚好为50，不把持平归入好转或转弱。"}
    key = ("+" if x > 0 else "-") + ("+" if y > 0 else "-")
    v = z["orders"].get(key)
    if not v:
        return {"可比范围": "相同方向的旧记录不足。"}
    first, last = v["example"]
    return {
        "当前两项": (
            f"{orders['month']}景气比三个月前{'上升' if x > 0 else '下降'}，"
            f"制造业新订单为{orders['orders']:.1f}，较上月{'扩张' if y > 0 else '收缩'}。"
            + (
                "两项指向相同，仍要看实际消费、投资和回款。"
                if x * y > 0
                else "方向相反。调查反映当月新接需求，景气衡量几个月的变化，等下月核实。"
            )
        ),
        "相同方向的旧月份": (
            f"{v['n']}次中沪深300有{v['up']}次收涨，涨跌中位数{v['median']:+.2%}，"
            f"途中最大跌幅{abs(v['worst']):.2%}。"
        ),
        "两个结果": (
            f"最低为{first['start']}到{first['end']}的{first['ret']:+.2%}，"
            f"最高为{last['start']}到{last['end']}的{last['ret']:+.2%}。"
        ),
        "为什么不能套到今天": (
            "旧记录只比方向，不要求幅度、政策或其他指标相同。"
            "历史在统计月结束后第二个月月初核对当时能看到的景气版本，"
            "从下次收盘到下月第二个交易日收盘，未扣费用。"
            "可用39个月，订单未逐期核对最初公布值。"
            "当前读数可能更早到达，不能照搬成今天起算的预测。"
        ),
    }


def attribution(z, detailed):
    if not z.get("contribution"):
        return {}
    first = z["contribution"]["510300"]
    interval = first["agree"]["parts"][0]
    out = {
        "一致才动为何显得好": (
            f"沪深300和中证500场内基金只在{interval['from']}至{interval['to']}离场一次。"
            f"这段沪深300基金涨跌{interval['fund']:+.2%}。"
            f"去掉这一次，沪深300基金年均回到{first['agree']['without_best_annual']:.2%}，与持有相同。"
            "两只基金避开同一段下跌，只算一次经历。"
        ),
        "多数意见为何没多赚": (
            "沪深300基金曾避开一段下跌，也错过两段上涨。"
            "最大跌幅缩小，但只看趋势也有相同改善。未证明合用更好。"
        ),
    }
    if detailed:
        out["多数意见转为现金的各段"] = [
            f"{v['from']}至{v['to']}，基金涨跌{v['fund']:+.2%}。"
            + ("没有持有，错过上涨。" if v["fund"] > 0 else "没有持有，避开下跌。")
            for v in first["majority"]["parts"]
        ]
        out["核对方法"] = (
            "各段列基金本身的走势，策略卖出、买回每边扣0.10%。去掉一段只用于解释历史贡献。"
            "模拟账目用基金份额和现金重新核对过，含跨境拆分。没有核实个人账户收益。"
        )
    return out
