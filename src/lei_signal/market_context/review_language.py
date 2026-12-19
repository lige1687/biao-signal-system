"""Turn dated facts into concise public observations without a composite score."""

from __future__ import annotations

from .review_inputs import BROAD, CHIPS

REGION = {"cn": "A股", "us": "美股"}
TYPES = {
    "emotion": "大盘走势与情绪",
    "cycle": "经济景气",
    "joint": "走势、情绪和景气都相近",
    "price": "半导体行情",
    "base": "行业基本面，按事后整理的资料回看",
}
ORDER = ("emotion", "cycle", "joint", "price", "base")


def _sign(value: float, up="高于", down="低于", even="等于") -> str:
    return up if value > 0 else down if value < 0 else even


def _pct(n: float) -> str:
    return f"{n:+.2f}%" if n else "持平"


def _move(z: float) -> str:
    return f"涨{z:.2f}%" if z > 0 else f"跌{-z:.2f}%" if z < 0 else "持平"


def _position(point: dict) -> str:
    dev = point["dev"] * 100
    return f"比{point['days']}日均价{_sign(dev, '高', '低', '相同')}" + (
        f"{abs(dev):.2f}%" if dev else ""
    )


def situation(key: str, data: dict) -> str:
    idx = data.get("index")
    if not idx:
        return "当日大盘收盘待核，不判断走势。"
    side = idx["dev"]
    recent = idx["return20"]
    if recent > 0 and side < 0:
        view = "短期反弹，仍低于200日均价"
    elif recent < 0 and side > 0:
        view = "短期回落，仍高于200日均价"
    elif recent > 0 and side > 0:
        view = "近月上涨，站在200日均价上方"
    elif recent < 0 and side < 0:
        view = "近月下跌，低于200日均价"
    else:
        view = "近期方向不清"
    result = f"{BROAD[key]}{view}。"
    week = data.get("breadth", {}).get("week")
    if week:
        scope = "沪深300中有" if key == "cn" else "本地标普样本中有"
        result += (
            f"截至{int(week['dates'][-1][5:7])}月{int(week['dates'][-1][-2:])}日，"
            f"{scope}{week['common']}只股票可比，"
            f"最近两个完整周的上涨家数从{week['previous']['up']}家变为{week['current']['up']}家。"
        )
    risk = data.get("pressure")
    if risk:
        name = "近20日大跌股票占比的平均值" if key == "cn" else "期权反映的预期波动"
        result += f"{name}{_sign(risk['stress'])}此前一年中位数。"
    return result


def quick_macro(key: str, data: dict) -> str:
    cycle = data.get("economy")
    if not cycle:
        return "当月景气资料未核实。"
    name = "中国" if key == "cn" else "美国"
    delta = cycle["三个月变化（点）"]
    level = cycle["综合领先指标"]
    change = f"{_sign(delta, '上升', '下降')}{abs(delta):.2f}点" if delta else "持平"
    return (
        f"{name}{cycle['观察月']}景气指数{level:.2f}，{_sign(level - 100)}长期趋势，"
        f"较三个月前{change}。"
    )


def market_facts(key: str, data: dict) -> list[str]:
    lines = []
    q = data.get("index")
    if q:
        lines.append(
            f"{q['day']} {BROAD[key]}收在{q['close']:.2f}点，"
            f"近20个交易日{_move(100 * q['return20'])}，"
            f"{_position(q)}。"
        )
    week = data.get("breadth", {}).get("week")
    if week:
        from_, last, end = week["dates"]
        scope = "沪深300的" if key == "cn" else "本地标普样本的"
        detail = f"{BROAD[key]}当周{_move(data['week_pct'])}。" if "week_pct" in data else ""
        lines.append(
            f"从{last}至{end}，{detail}在{scope}{week['total']}只股票里，{week['common']}只可比，"
            f"{week['current']['up']}只上涨，{week['current']['down']}只下跌。"
            f"上一个比较周从{from_}至{last}，同一批有{week['previous']['up']}只上涨。"
        )
    w = data.get("breadth")
    if w:
        points = "，".join(
            f"{k}日为{w[k]['above']}家，计入{w[k]['total']}家（{w[k]['value']:.1f}%）"
            for k in ("20", "50", "200")
        )
        lines.append(f"{w['day']} 在{w['group']}中，收在各自均价上方的股票按期限分开看。{points}。")
    r = data.get("pressure")
    if r and key == "cn":
        count = (
            f"当日纳入{r['eligible']}只，按原始比例折算有{r['fell']}只。"
            if "eligible" in r
            else "当日未记录可核实的股票家数。"
        )
        lines.append(
            f"沪深股票中单日跌至少5%的比例，最新为{r['current']:.2f}%。{count}"
            f"近20日平均{r['value']:.2f}%，此前一年同类均值的中位数{r['reference']:.2f}%。"
            "这项只算沪深，不含北交所，旧资料只留比例。"
        )
    if r and key == "us":
        s = data.get("term")
        lines.append(
            f"标普期权反映的未来30天预期波动指数为{r['value']:.2f}点，此前一年中位数{r['reference']:.3f}点，"
            f"{_sign(r['stress'], '高出', '低了', '相差')}{abs(r['stress']):.3f}点。"
            + (f"三个月期为{s['long']:.2f}点。" if s else "")
            + "期权价格也受避险需求影响，预期波动小不意味着股价一定上涨。"
        )
    survey = data.get("survey")
    if survey:
        lines.append(
            f"美国个人投资者协会{survey['date']}问卷中，{survey['bull']:.1f}%看涨，"
            f"{survey['bear']:.1f}%看跌。问卷只代表受访者。"
        )
    return lines


def macro_facts(key: str, data: dict) -> list[str]:
    cycle = data.get("economy")
    lines = []
    if cycle:
        lines.append(quick_macro(key, data) + "100代表长期趋势，低于100不等同于经济总量下降。")
        c = cycle["同月信心指数"]
        lines.append(
            f"{c['月份']}企业信心{c['企业']:.2f}，消费者信心{c['消费者']:.2f}，分别与自身常态100比。"
            "它们不表示有多少人看好。"
        )
        d = cycle.get("区分新数据和旧数修订")
        if d:
            lines.append(
                f"本版把{d['上月']}从上次公布的{d['上次读数（发布表保留两位小数）']:.2f}"
                f"修订为{d['本次重算上月']:.4f}。同版最新一个月变化{d['本版相邻两月变化（点）']:+.4f}点。"
            )
        bond = cycle["最近三个月企业融资"]
        a, b = bond["同期报价日"]
        lines.append(
            f"{a}至{b}，国债收益率变化{bond['国债变化（百分点）']:+.2f}个百分点，"
            f"企业债收益率变化{bond['企业债变化（百分点）']:+.2f}个百分点。"
            + bond.get("拆开看", "")
            + bond["口径"]
            + bond.get("时效", "")
        )
    order = data.get("orders")
    if order:
        side = _sign(order["orders"] - 50, "高于", "低于", "等于")
        lines.append(
            f"{order['month']}中国制造业调查中，新订单{order['orders']:.1f}，{side}扩张和收缩的分界50，"
            f"产成品库存{order['inventory']:.1f}。订单比库存高，单凭这一点也不能说需求旺。"
            if order["orders"] > order["inventory"] and order["orders"] < 50
            else f"{order['month']}中国制造业新订单{order['orders']:.1f}，{side}50，"
            f"产成品库存{order['inventory']:.1f}。"
        )
    rates = data.get("rates")
    if rates:
        lines.append(
            f"{rates['from']}至{rates['date']}，美国十年期扣除通胀影响的国债收益率"
            f"从{rates['real_before']:.2f}%变为{rates['real']:.2f}%。"
            f"投资者持有低评级企业债，相对国债多要求的补偿从{rates['extra_before']:.2f}变为{rates['extra']:.2f}个百分点。"
        )
    lines.extend(item["text"] for item in data.get("backdrop", ()))
    if key == "us" and cycle:
        lines.append("美国领先指标已含股价和利率差，不能把同一变化重复算作支持。")
    return lines


def sector_facts(key: str, data: dict, public: dict | None) -> list[str]:
    lines = []
    sec = data.get("sector")
    if sec:
        lines.append(
            f"{sec['day']} {CHIPS[key]}近20个交易日{_move(sec['return20'] * 100)}，"
            f"与{BROAD[key]}的涨跌幅相差{100 * sec['relative']:+.2f}个百分点，{_position(sec)}。"
        )
    m = data.get("members")
    if m:
        who = "中证半导体与沪深300" if key == "cn" else "范埃克半导体基金持股与本地标普样本"
        lines.append(
            f"按{m['membership']}的行业名单，{who}相交且三次收盘俱全的有{m['common']}只，"
            f"行业名单共{m['universe']}只。到{m['dates'][-1]}，可比股票中周上涨家数由"
            f"{m['previous']['up']}家变为{m['current']['up']}家，"
            f"当周涨跌中位数{_pct(m['current']['middle_pct'])}。其余股票没有一并计入。"
        )
    if key == "cn" and public:
        if public["cn_date"] == data.get("day"):
            pct = [x[1] for x in public["quotes"].values()]
            lines.append(
                f"{public['cn_date']}当天核对中证半导体全部{len(pct)}只，"
                f"{sum(z > 0 for z in pct)}只上涨、{sum(z < 0 for z in pct)}只下跌。"
                "这是一天，不能当作全行业的一周。"
            )
        a = public["accounts"]
        reminder = "上次记录，报告已超过100天。" if public.get("outdated") else ""
        lines.append(
            f"{reminder}按{public['cn_date']}的同一批{a['n']}家公司回看截至{a['period']}的年内累计报告，"
            f"{a['sales_growth']}家营收增长、{a['profit_growth']}家归属于母公司股东的利润同比增长，"
            f"其中{a['profit_growth_cash_negative']}家经营现金流仍为负。"
            f"全部{a['n']}家中有{a['cash_positive']}家经营现金流为正。资料所列披露日截至{a['published'][-1]}。"
            "利润增长可能包含亏损收窄。现金流为负也可能与备货有关。"
        )
    f = data.get("business")
    if f:
        note = "上次记录，已超过两个月。" if f.get("outdated") else ""
        lines.append(
            f"{note}{f['month']} {f['scope']}{f['name']}约{f['value']:.2f}%，"
            f"上月{f['previous']:.2f}%，上年同月{f['year_back']:.2f}%。"
            + (
                f"市盈率{f['pe']:.2f}倍，市净率{f['pb']:.2f}倍。与中证公司的统计口径不同。"
                if key == "cn"
                else f"产量同比{f['ip']:+.2f}%，产能同比{f['cap']:+.2f}%。{f['published']}发布。"
                "工厂开工不代表芯片设计公司利润。"
            )
        )
    return lines


def history_line(data: dict) -> str:
    m, b, r, v = (data[k] for k in ("match", "baseline", "reverse", "validation"))
    if not m["n"]:
        return f"{data['target']}缺少完整的同类区间。"
    if m["n"] < 5:
        worst = m["worst"]
        return (
            f"{data['target']}仅{m['n']}段，{m['up']}段收涨。"
            f"最深跌幅{abs(worst['drawdown']):.2f}%。样本太少，不能推算概率。"
        )
    note = ""
    if data["changes_sign"]:
        note = f"改从最近往前选，中位数变为{_pct(r['median'])}，方向改变。"
    elif data["fixed"]["sign_differs"]:
        note = "先确定对照日期再筛选，中位数就会变号。"
    elif v["n"] and v["up"] == 0 and m["up"] > m["n"] / 2:
        note = f"留到后面复核的{v['n']}段没有一次收涨。"
    # Avoid suggesting an uplift when the two sets have few dates in common.
    if not note and data["fixed"]["shared_count"] * 2 >= m["n"] and b["n"] >= 5:
        note = f"对照只要求{data['baseline_filter']}，{b['n']}段的中位数{_pct(b['median'])}。"
    return (
        f"{data['target']}有{m['n']}段，{m['up']}段收涨，中位数{_pct(m['median'])}，"
        f"最深跌幅{abs(m['worst']['drawdown']):.2f}%。" + note
    )


def observation(key: str, ctx: dict) -> str:
    if not ctx.get("index") or not ctx.get("breadth"):
        return "行情或股票家数未核实，先补齐同一收盘日的资料。"
    width = ctx["breadth"]
    w = width.get("week")
    if not w:
        return "缺最近完整周的同批样本，先等齐周收盘，不比较上涨家数。"
    if w["current"]["up"] < w["previous"]["up"]:
        plan = "下次先看同一批股票中上涨家数能否回升"
    elif width["50"]["above"] * 2 <= width["50"]["total"]:
        item = width["50"]
        plan = (
            f"{item['total']}只中仅{item['above']}只站上50日均价，下次看这个比例能否提高"
            if item["above"]
            else "下次看有没有股票站上50日均价"
        )
    else:
        plan = "下次先看站上50日均价的股票是否保持过半"
    if key == "cn":
        if ctx.get("orders") and ctx["orders"]["orders"] < 50:
            order = ctx["orders"]
            return (
                f"{plan}。{order['month']}制造业新订单为{order['orders']:.1f}，"
                "若仍低于50，需求回升的依据仍弱。"
            )
        return plan + "。若上涨家数收缩且大跌股票增加，市场转强的依据会减弱。"
    rates = ctx.get("rates")
    if rates and rates["extra"] > rates["extra_before"]:
        return (
            f"{plan}。截至{rates['date']}，投资者对低评级企业债要求的额外补偿"
            f"升至{rates['extra']:.2f}个百分点，留意能否回落。"
        )
    return plan + "。若投资者对企业债要求的补偿增加，需同时检查企业借钱的成本。"


def macro_watch(key: str, ctx: dict) -> str:
    if not ctx.get("economy"):
        return "景气资料需更新。先核同一版上月的修订。"
    if key == "cn":
        order = ctx.get("orders")
        if order:
            return f"制造业新订单为{order['orders']:.1f}，" + (
                "下次看能否回到50以上，并核对企业借款和销售是否一同改善。"
                if order["orders"] < 50
                else "下次核对订单是否持续超过50，贷款能否跟上。"
            )
        return "下一次先核对制造业新订单和实体贷款增速。"
    rates = ctx.get("rates")
    if rates:
        return (
            f"投资者持有低评级企业债，相对国债多要求的补偿从{rates['extra_before']:.2f}变为"
            f"{rates['extra']:.2f}个百分点。下次核对借钱成本与新增失业压力是否一起上升。"
        )
    return "利率资料未齐。下次先看低评级企业债额外收益和首次申领失业金人数。"
