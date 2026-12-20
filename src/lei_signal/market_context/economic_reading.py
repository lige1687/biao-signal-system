"""Plain-language explanations of observed conditions. No weighted scores or target weights."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .review_language import _move, _sign, quick_macro


def _month(row: dict) -> str:
    return f"{row['period'][:4]}年{int(row['period'][5:7])}月"


def _date(row: dict) -> str:
    return row["released_at"][:10]


def _num(n: float) -> str:
    return f"{n:.2f}".rstrip("0").rstrip(".")


def _policy_name(change: float) -> str:
    if not change:
        return "维持政策利率不变"
    return ("加息" if change > 0 else "降息") + f"{abs(change) / 100:.2f}个百分点"


def _growth(r: dict) -> str:
    a = r["values"]
    return (
        f"{r['period'][:4]}年第{r['period'][-1]}季度实际国内生产总值"
        f"比上季增长折成年率为{a['real_growth']:.1f}%，前季为{a['prior']:.1f}%。"
        f"居民消费和私人固定投资合计增速为{a['private_sales']:.1f}%，"
        f"同期实际国内收入增速为{a['income']:.1f}%。这是第{a['estimate']}次估算，不能当全年增速。"
    )


def _jobs(r: dict) -> str:
    a = r["values"]
    avg = sum(a[k] for k in ["payroll_k", "prior_k", "two_ago_k"]) / 30
    now = a["payroll_k"]
    prior = a["prior_k"]
    return (
        f"{_month(r)}非农就业"
        + (f"{'增加' if now > 0 else '减少'}{abs(now) * 1000:,.0f}人" if now else "持平")
        + f"，上月{prior / 10:+.1f}万人。近三个月平均每月{avg:+.1f}万人，"
        f"本月之前一年平均每月{a['last_year_average_k'] / 10:+.1f}万人。"
        f"前两月合计修订{a['revision_k'] / 10:+.1f}万人。失业率{a['unemployment']:.1f}%，"
        f"平均时薪同比{a['wages_yoy']:+.1f}%。"
    )


def _consumer(r: dict) -> str:
    a = r["values"]
    real = "按一位小数接近持平" if not a["real_mom"] else f"{a['real_mom']:+.1f}%"
    return (
        f"{_month(r)}扣除物价后的消费比上月{real}，前一期为{a['real_prior']:+.1f}%。"
        f"个人消费价格同比{a['price_yoy']:+.1f}%，"
        f"扣除食品和能源后同比{a['core_yoy']:+.1f}%、比上月{a['core_mom']:+.1f}%。"
    )


def _prices(r: dict) -> str:
    a = r["values"]
    text = (
        f"{_month(r)}居民消费价格同比{a['price_yoy']:+.1f}%，"
        f"比上月{a['price_mom']:+.1f}%，汽油{a['gas_mom']:+.1f}%，住房{a['shelter_mom']:+.1f}%。"
        f"扣除食品和能源后环比{a['core_mom']:+.1f}%，同比{a['core_yoy']:+.1f}%。"
    )
    if a["price_mom"] < 0 < a["core_mom"] and a["gas_mom"] < 0:
        text += "汽油降价拉低总数，其他价格仍有上涨压力。"
    return text


def _decision(r: dict) -> str:
    a = r["values"]
    return (
        f"美国当地{_date(r)}宣布{_policy_name(a['change_bp'])}，"
        f"从{r['period']}起目标区间为{a['low']:.2f}%至{a['high']:.2f}%。"
        f"联储向银行支付的准备金利率为{a['reserves']:.2f}%。"
        + ("维持银行准备金充足是为了短期资金周转，不能据此推断会降息。" if a["ample"] else "")
    )


def _projection(r: dict) -> str:
    a = r["values"]
    return (
        f"按{_date(r)}官员预测的中位数，{r['period']}年底政策利率区间中点"
        f"由上次的{a['rate_prior']:.1f}%变为{a['year_end_rate']:.1f}%，"
        f"各人估计在{a['minimum']:.1f}%至{a['maximum']:.1f}%之间。"
        f"同年第四季度实际经济同比增长{a['growth']:.1f}%，个人消费价格同比涨{a['inflation']:.1f}%，"
        f"扣食品能源后的涨幅预测由{a['core_prior']:.1f}%变为{a['core']:.1f}%，"
        f"失业率季度均值{a['unemployment']:.1f}%。这些是各自的预估，不能推出下次会议怎么做。"
    )


def economy(official: dict, data: dict, ctx: dict) -> str:
    """No claim about ongoing expansion from a single reported quarter."""
    g = official.get("output", {}).get("values")
    c = official.get("spending", {}).get("values")
    j = official.get("jobs", {}).get("values")
    e = ctx.get("economy")
    weekly = data.get("weekly")
    if not g or not c or not j:
        return "增长、消费和就业资料未齐，暂停给美国经济下整体判断。"
    strong = g["real_growth"] > 0 and g["private_sales"] > 0 and g["income"] > 0
    current = [e["综合领先指标"] > 100 and e["三个月变化（点）"] > 0] if e else []
    if weekly:
        current.append(weekly["value"] > 0)
    if strong and current and all(current):
        text = "美国经济仍偏向扩张"
    elif strong:
        text = "上季美国经济增长，本季力度还需确认"
    elif g["real_growth"] < 0 and g["private_sales"] < 0:
        text = "上季经济和私人需求均收缩，需警惕持续走弱"
    else:
        text = "产出、需求或收入给出的方向不一致，暂缓判断增长趋势"
    orders = data.get("capital")
    if (
        orders
        and orders["month"] == official["spending"]["period"]
        and orders["a"] > orders["a0"]
        and orders["b"] > orders["b0"]
        and c["real_mom"] <= 0
    ):
        text += f"。{_month(official['spending'])}企业设备订单和出货金额增加，居民实际消费没跟上"
    elif c["real_mom"] > 0:
        text += "，近期居民实际消费增加"
    elif c["real_mom"] < 0:
        text += "，近期居民实际消费下降"
    soft = (
        j["payroll_k"] <= 0
        and (j["payroll_k"] + j["prior_k"] + j["two_ago_k"]) / 3 < j["last_year_average_k"]
    )
    if soft:
        text += (
            f"。{_month(official['jobs'])}非农岗位"
            + (f"减少{abs(j['payroll_k']) * 1000:,.0f}个" if j["payroll_k"] else "持平")
            + "，招聘放慢"
        )
    elif j["payroll_k"] > 0:
        text += "，非农岗位仍在增加"
    else:
        text += "，非农岗位没有增加"
    claims = next((r for r in ctx.get("backdrop", []) if "first_claims" in r), None)
    if soft and claims and claims["first_claims"] <= claims["avg_claims"]:
        text += "。近期首次申领失业金人数不高于四周平均，尚不能判断已出现大范围裁员"
    return text + "。"


def policy(official: dict) -> str:
    if not (f := official.get("policy")):
        return "美联储最近的政策决定待核。"
    a = f["values"]
    s = official.get("spending")
    p = official.get("outlook")
    text = (
        f"美联储{_date(f)}{_policy_name(a['change_bp'])}，"
        f"政策利率{a['low']:.2f}%至{a['high']:.2f}%。"
    )
    if a.get("growth_strong") and a.get("inflation_elevated") and a["change_bp"] > 0:
        text += f"联储认为增长强、通胀仍高，加息为推动物价涨幅回到{_num(a['target'])}%目标。"
    elif (
        s
        and datetime.fromisoformat(s["released_at"]) <= datetime.fromisoformat(f["released_at"])
        and a["change_bp"] > 0
        and s["values"]["price_yoy"] > a["target"]
    ):
        text += "会前个人消费价格涨幅仍超长期目标，政策方向偏紧。"
    if s and datetime.fromisoformat(s["released_at"]) > datetime.fromisoformat(f["released_at"]):
        text += (
            f"会后{_date(s)}公布的个人消费价格同比涨幅是"
            f"{s['values']['price_yoy']:.1f}%，只能用来更新判断。"
        )
    if p and _date(p) == _date(f) and p["values"]["year_end_rate"] > p["values"]["rate_prior"]:
        text += (
            f"官员把{p['period']}年底利率预测中位数上调到"
            f"{p['values']['year_end_rate']:.1f}%，不宜把近期降息当作前提。"
        )
    return text


def chronology(official: dict) -> dict:
    fed = official.get("policy")
    if not fed:
        return {}
    known, later = [], []
    for k, name in (
        ("output", "增长"),
        ("spending", "消费支出和物价"),
        ("jobs", "就业"),
        ("prices", "居民消费价格"),
    ):
        if k not in official:
            continue
        r = official[k]
        tag = f"{name}（{_date(r)}）"
        (
            known
            if datetime.fromisoformat(r["released_at"])
            <= datetime.fromisoformat(fed["released_at"])
            else later
        ).append(tag)
    answer = {"美国当地决议日": _date(fed), "公布决定前可见": known, "决定之后才公布": later}
    if later:
        answer["为什么要分开"] = "会后数据只能用来更新判断，不能拿来解释上一次决定。"
    return answer


def prices_explanation(official: dict) -> str:
    if "prices" not in official:
        return ""
    prices = official["prices"]
    a = prices["values"]
    decision = official.get("policy")
    timing = (
        "在决议后"
        if decision
        and datetime.fromisoformat(prices["released_at"])
        > datetime.fromisoformat(decision["released_at"])
        else ""
    )
    s = f"{_date(prices)}{timing}公布的居民消费价格，环比{a['price_mom']:+.1f}%。"
    if a["price_mom"] < 0 < a["core_mom"]:
        s += f"汽油{a['gas_mom']:+.1f}%，剔除食品和能源仍涨{a['core_mom']:.1f}%。"
    if decision:
        s += f"联储{_num(decision['values']['target'])}%长期目标看个人消费价格，两种统计口径不同。"
    return s


def facts(official: dict, data: dict, ctx: dict) -> dict:
    ans = {}
    for k, title, fn in (
        ("output", "增长", _growth),
        ("spending", "居民需求和个人消费价格", _consumer),
        ("jobs", "劳动力市场", _jobs),
        ("prices", "居民消费价格", _prices),
        ("policy", "已决定的政策", _decision),
        ("outlook", "官员的预测", _projection),
    ):
        if r := official.get(k):
            ans[title] = fn(r)
    if c := ctx.get("economy"):
        ans["经济景气"] = quick_macro("us", ctx) + "看经济活动相对长期趋势的位置，不等于经济增速。"
        conf = c.get("同月信心指数", {})
        if conf.get("企业") is not None and conf.get("消费者") is not None:
            ans["信心"] = (
                f"{c['观察月']}企业信心为{conf['企业']:.2f}，"
                f"消费者信心为{conf['消费者']:.2f}。两项都和各自长期水平100比较。"
            )
    if w := data.get("weekly"):
        ans["更近的变化"] = (
            f"截至{w['day']}，周度经济指数从{w['prior']:.2f}变为{w['value']:.2f}。"
            "主要看近期经济活动方向，不能用一周变化代替整个季度的增长。"
        )
    if cap := data.get("capital"):
        ans["企业设备需求"] = (
            f"{cap['month']}非国防设备等资本品剔除飞机后，"
            f"新订单环比{(cap['a'] / cap['a0'] - 1) * 100:+.2f}%，"
            f"出货环比{(cap['b'] / cap['b0'] - 1) * 100:+.2f}%。金额未扣物价，不能当实际产量。"
        )
    if chip := data.get("chip"):
        ans["半导体生产"] = (
            f"{chip['month']}美国半导体产出环比{(chip['a'] / chip['a0'] - 1) * 100:+.2f}%，"
            f"产能利用率从{chip['b0']:.2f}%变为{chip['b']:.2f}%。还要核对订单和利润。"
        )
    for item in ctx.get("backdrop", []):
        ans[item["label"]] = item["text"]
    return ans


def transmission(data: dict, ctx: dict) -> dict:
    ans = {}
    if p := data.get("overnight"):
        ans["银行短期资金"] = (
            f"{p['day']}以国债等作担保的隔夜融资利率{p['sofr']:.2f}%，"
            f"联储支付的准备金利率{p['iorb']:.2f}%，相差{p['spread_bp'] / 100:+.2f}个百分点。"
            "看短期周转成本，单日不能说明银行资金紧张。"
        )
    if p := data.get("futures"):
        ans["市场预期"] = (
            f"北京时间{p['day']}，利率期货对应{p['month']}全月隔夜利率平均约{p['value']:.2f}%。"
            "月末才开会时，大部分天数发生在会前。这个数字不能当作会后利率或加息概率。"
        )
    if p := data.get("curve"):
        ans["国债利率"] = (
            f"{p['day']}美国两年期国债{p['dgs2']:.2f}%，十年期{p['dgs10']:.2f}%，"
            f"相差{p['spread_10y_2y']:+.2f}个百分点。长债收益率还受持有风险影响。"
        )
    if p := data.get("premium"):
        ans["纽约联储模型"] = (
            f"{p['day']}估计十年期国债的{p['acmy10']:.2f}%收益率中，"
            f"{p['acmrny10']:.2f}%来自未来短期利率的平均预期，"
            f"另有{p['acmtp10']:+.2f}个百分点是持有长期债券的风险补偿。"
            "这与国债实际成交报价分开看。"
        )
    if p := data.get("reserves"):
        ans["资产规模与政策方向"] = (
            f"{p['day']}联储资产减去财政部存款和隔夜逆回购余额，"
            f"近四周变化{p['change'] * 10:+.1f}亿美元。财政收支也会改变这个数，"
            "不能据此判定政策转向或有等量资金买股。"
        )
    if p := ctx.get("rates"):
        ans["企业融资与估值"] = (
            f"{p['from']}至{p['date']}，美国十年期扣除通胀影响的国债收益率"
            f"从{p['real_before']:.2f}%变为{p['real']:.2f}%，"
            f"低评级债券相对国债的额外补偿从{p['extra_before']:.2f}变为{p['extra']:.2f}个百分点。"
            "这是投资者要求的风险补偿，不能单凭差额推断企业总利息。"
        )
    return ans


def market(ctx: dict, key: str) -> str:
    x = ctx.get("index")
    if not x:
        return "收盘资料待核，暂不判断市场方向。"
    breadth = (ctx.get("breadth") or {}).get("50")
    name = "标普500" if key == "us" else "沪深300"
    scope = "本地标普样本" if key == "us" else "沪深北股票"
    movement = ctx.get("week_pct")
    delta = (
        f"当周{_move(movement)}"
        if movement is not None
        else f"近20个交易日{_move(x['return20'] * 100)}"
    )
    text = (
        f"{x['day']}，{name}{delta}，{_sign(x['dev'])}200日均价"
        + (f"{abs(x['dev'] * 100):.2f}%" if x["dev"] else "")
        + "。"
    )
    if breadth:
        text += (
            f"{scope}中能计算50日均价的{breadth['total']}只股票里，"
            f"{breadth['above']}只收在各自均价上方。"
        )
        week = ctx["breadth"].get("week")
        if (
            movement is not None
            and movement > 0
            and week
            and 2 * week["current"]["down"] > week["common"]
        ):
            text += (
                f"截至{week['dates'][-1]}的一周，{name}同批可比的{week['common']}只股票中，"
                f"{week['current']['up']}只上涨，{week['current']['down']}只下跌。"
                "指数上涨，但多数股票下跌。"
            )
        elif x["dev"] < 0 and breadth["value"] < 50:
            text += (
                "偏向反弹，尚未普遍转强。"
                if (movement if movement is not None else x["return20"]) > 0
                else "多数股票仍弱，反转证据不足。"
            )
        elif x["dev"] > 0 and breadth["value"] > 50:
            text += "指数与多数股票方向一致，更多公司参与。"
        else:
            text += "指数和多数股票给出的方向不一致。"
    return text


def together(markets: dict) -> str:
    """Compare changes within each list, never compare raw counts across universes."""
    rows = []
    for key in ("cn", "us"):
        ctx = markets.get(key, {})
        week = (ctx.get("breadth") or {}).get("week")
        if not week or "week_pct" not in ctx or not ctx.get("index"):
            return ""
        rows.append(week)
    cn, us = rows
    if cn["dates"] != us["dates"]:
        return ""
    lines = []
    for label, row in zip(("沪深300", "标普500"), rows, strict=True):
        lines.append(
            f"{label}同批{row['common']}只股票中，周上涨家数从"
            f"{row['previous']['up']}家变为{row['current']['up']}家"
        )
    shift = [r["current"]["up"] - r["previous"]["up"] for r in rows]
    text = f"截至{cn['dates'][-1]}的两个完整周，" + "。".join(lines) + "。"
    if shift[0] < 0 < shift[1]:
        text += "美股上涨的公司变多，沪深300里上涨的公司反而减少。"
    elif shift[1] < 0 < shift[0]:
        text += "沪深300里上涨的公司变多，美股上涨的公司反而减少。"
    elif min(shift) > 0:
        text += "两地上涨的公司都在增多。"
    elif max(shift) < 0:
        text += "两地上涨的公司都在减少。"
    if all(
        m["index"]["day"] == cn["dates"][-1] and m["index"]["dev"] < 0
        for m in (markets["cn"], markets["us"])
    ):
        text += "两地指数仍低于各自200日均价，普遍转强还需确认。"
    return text


def opportunity(data: dict, ctx: dict) -> str:
    cap, chip = data.get("capital"), data.get("chip")
    if cap and cap["a"] > cap["a0"] and cap["b"] > cap["b0"]:
        text = (
            f"{_month({'period': cap['month']})}企业设备订单、出货金额分别比上月增加"
            f"{(cap['a'] / cap['a0'] - 1) * 100:.2f}%和{(cap['b'] / cap['b0'] - 1) * 100:.2f}%。"
            "金额未扣物价，优先核对设备商的订单能否变成收入和现金。"
        )
        if chip and chip["a"] > chip["a0"]:
            text += f"{_month({'period': chip['month']})}美国半导体产出增加" + (
                "，但产能利用率下降，需核实利润能否跟上。"
                if chip["b"] < chip["b0"]
                else "，需再核利润。"
            )
        return text
    if cap:
        return "设备订单和出货未同步改善，先查需求能否转成收入与现金。"
    return "缺少近期设备订单与出货的同月对照，暂不判断行业机会。"


def risk(ctx: dict, official: dict) -> str:
    p = ctx.get("rates")
    fed = official.get("policy")
    text = ""
    if p:
        text = (
            f"{p['date']}十年期扣除通胀影响的国债收益率{p['real']:.2f}%，"
            f"低评级债相对国债的额外补偿从{p['from']}的{p['extra_before']:.2f}"
            f"变为{p['extra']:.2f}个百分点。"
        )
    if p and p["extra"] > p["extra_before"] and p["real"] > 0:
        return text + "盈利要等很多年或近期要大量续借的企业，更怕利率长期偏高。"
    if fed and fed["values"]["change_bp"] > 0:
        return text + "如果借款成本跟随加息上升，负债高、短期要续借的企业更难留住利润。"
    return text + "若招聘和消费进一步走弱，需要下调对企业收入增长的期待。"


def watch(official: dict, ctx: dict) -> list[str]:
    result = []
    for name in ("spending", "jobs", "policy"):
        if name not in official or not official[name]["scheduled"]:
            continue
        row = official[name]
        due = datetime.fromisoformat(row["check_at"])
        when = f"北京时间{due.astimezone(ZoneInfo('Asia/Shanghai')):%Y-%m-%d %H:%M}"
        if name == "spending":
            s = row["values"]
            result.append(
                f"{when}看个人消费支出。如果扣除食品能源的月涨幅低于本期{_num(s['core_mom'])}%，"
                "实际消费同时增加，物价压力减轻还有需求支撑。若物价没缓解、实际消费又下降，风险上升。"
            )
        if name == "jobs":
            result.append(
                f"{when}看新增岗位及前两月修订。如果岗位继续减少、连续数周首次申领失业金人数也增加，"
                "需要下调增长判断。"
            )
        if name == "policy":
            result.append(
                f"美国当地{due.date()}至{row['next_end']}开会，核对实际决定与对通胀的判断。"
            )
    if (
        (spending := official.get("spending"))
        and (out := official.get("output"))
        and out["scheduled"]
        and spending["scheduled"]
        and out["check_at"] == spending["check_at"]
    ):
        result[0] += f"同日还有{out['period'][:4]}年第{out['period'][-1]}季度增长修订。"
    if (x := ctx.get("index")) and (b := (ctx.get("breadth") or {}).get("50")):
        result.insert(
            1,
            f"再看标普500能否{'回到' if x['dev'] <= 0 else '保持在'}200日均价上方"
            f"（{x['day']}为{x['mean']:.2f}点），"
            f"同时过半样本高于50日均价（当前{b['value']:.1f}%）。两者一起改善才更支持普遍转强。",
        )
    return result


def implication(official: dict, data: dict, ctx: dict) -> str:
    """Separate what supports earnings from what may suppress valuations."""
    if not all(k in official for k in ("output", "spending", "policy", "jobs")):
        return ""
    g, s, f, j = (official[k]["values"] for k in ("output", "spending", "policy", "jobs"))
    w = data.get("weekly")
    rate = ctx.get("rates")
    if (
        g["real_growth"] > 0
        and g["private_sales"] > 0
        and s["price_yoy"] > f["target"]
        and f["change_bp"] > 0
    ):
        warning = "利率上升使未来利润折算成今天的价值降低。"
        if rate and rate["extra"] > rate["extra_before"]:
            warning += "低评级企业融资时，投资者还要求更多风险补偿。"
        if w and w["value"] > 0 and s["real_mom"] <= 0 and j["payroll_k"] <= 0:
            return (
                "当前更值得防的是高利率碰上消费转弱。"
                "经济仍有增长支撑，股价要继续上涨，更依赖企业兑现利润。" + warning
            )
        return "需求能支撑部分企业的收入。" + warning
    if f["change_bp"] < 0 and (j["payroll_k"] < 0 or s["real_mom"] < 0):
        return "降息有利于减轻借款负担，但若就业或需求继续下降，企业收入也可能减少。"
    if g["real_growth"] < 0 and s["real_mom"] < 0:
        return "产出和消费同时下降，优先核对企业收入和回款能否维持。"
    return "企业收入看需求能否延续，资金成本看政策利率和企业借款条件是否同步变化。"
