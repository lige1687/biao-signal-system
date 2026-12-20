"""Same-company comparisons and plain explanations of conflicting price and report signals."""

from __future__ import annotations

from . import china_cases as history
from .china_groups import GROUP, GROUPS
from .china_industry import FINANCIAL, ISSUES, describe
from .review_inputs import current_index

SCHEME = "https://wxweb.swsresearch.com/swsreport/2021_08/328340.pdf#page=1"
METHOD = (
    "公司按东方财富报表的主营行业归入31个大类。按公司家数看，含北交所，不代表官方行业指数。"
    "营收和归属母公司股东的利润均与上年同期相比，利润改善包含减亏。成交占比变化不能识别谁在买卖。"
)
NEXT = {
    "银行": "先看贷款利息收入能否覆盖付息成本，再看逾期贷款和为坏账预留的钱。"
    "贷款报价本身不能说明银行利润。",
    "证券": "先看客户交易带来的手续费，再分开核对证券投资损益。成交升温不保证利润持续。",
    "保险": "先核对新保单带来的利润和赔付成本，再区分投资收益与保险本身的经营。",
    "非银金融": "拆开证券与保险，看手续费、承保利润与投资损益分别贡献多少。",
    "半导体": "先看下季销售能否继续增长、经营现金是否跟上，再核订单与库存。"
    "芯片设计和代工企业要分开核对。",
    "电子": "拆看半导体、消费电子与元件。下一份报告核对库存与销售收回的现金。",
    "电力设备": "分开看电池、光伏设备和电网设备。再查订单交付与货款回收。",
    "光伏设备": "先分清少亏与真正赚钱。产品价格回升能否覆盖生产成本，再看经营现金是否转正。",
    "有色金属": "区分金属涨价和销量增长，留意原料成本、库存和销售回款。",
    "煤炭": "对照煤价、实际销量和开采成本。利润改善后再核实能否收到现金。",
    "石油石化": "原油价格对开采和炼化的影响不同，先分业务看销量和每吨利润。",
    "房地产": "先看销售回款、交付和到期债务。报表收入可能来自更早的销售。",
    "建筑材料": "核对水泥、玻璃的出货和售价，再查应收账款能否收回。",
    "建筑装饰": "新签合同和确认收入有时差，先看工程款实际收回多少。",
    "基础化工": "分清产品售价与原料成本的变化，再看库存和实际销售。",
    "机械设备": "对照新接订单、交付收入和回款，防止把提前发货当成需求持续改善。",
    "计算机": "区分一次性交付和持续付费收入，看应收账款是否比收入涨得更快。",
    "通信": "核对设备订单、客户支出和回款。设备制造和运营服务分开看。",
    "医药生物": "核对销量、药品降价和研发费用。授权付款和一次性收入单独看。",
    "食品饮料": "先看终端销量、经销商库存和预收款，区分渠道补货与真实消费。",
    "汽车": "对照销量、单车售价和单车成本，检查降价是否挤压利润。",
    "家用电器": "分开内销和出口，核对终端销量、原料成本和库存。",
    "商贸零售": "核对同一批门店销售、毛利和库存，分清开新店与原店增长。",
    "农林牧渔": "分开看养殖价格、饲料成本和出栏量。产品涨价会先于收入反映。",
    "钢铁": "看钢价和矿石、焦煤成本的差额，再看下游订单及库存。",
    "公用事业": "分开电价、燃料成本和发电量，关注应收款及现金回收。",
    "交通运输": "从运量、运价和燃料成本核对利润来源。客运与货运分开看。",
    "纺织服饰": "核对品牌库存、折扣和制造端订单，先看归类是否稳定。",
    "轻工制造": "看终端需求与原材料成本，核对库存是否跟着销售回落。",
    "国防军工": "比对预收款、交付进度和经营回款。单季集中交付不能直接外推。",
    "传媒": "内容上线与结算有时差。看付费用户、广告收入与一次性项目贡献。",
    "社会服务": "分开看客流、人均消费与开店成本，再核实经营现金。",
    "环保": "项目确认收入后还要核付款进度，优先核对账款回收。",
    "美容护理": "对照终端销量与促销支出，核实增长是否依赖更高的获客成本。",
    "综合": "公司业务差异较大，先拆分收入来源，再核对持续经营和一次性收益。",
}


def focus(name):
    return NEXT.get(name) or NEXT.get(GROUP.get(name), "看下期收入、利润和经营现金能否一起改善。")


def timeframe(info):
    end = info["report"]
    labels = {"03": "一季度", "06": "上半年", "09": "前三季度", "12": "全年"}
    report = end[:4] + "年" + labels[end[5:7]]
    if info.get("dates"):
        dates = info["dates"]
        return (
            f"比较{dates[-6]}与{dates[-1]}收盘，间隔5个交易日。"
            f"经营看{report}累计，已核到{info['last_report']}的公告。"
        )
    return f"经营看{report}累计，已核到{info['last_report']}的公告。近期涨跌暂缺。"


def updates(info):
    out = {
        "对照期": timeframe(info),
        "名单与财报": (
            f"交易所名单日期{info['roster']}，共{info['listed']}家。已归类{info['classified']}家，"
            f"其中{info['paired']}家两项经营数据齐备。资料核对到{info['read_at'][:10]}，"
            f"报表更新日期最晚为{info['revised']}。"
        ),
    }
    if v := info.get("preview"):
        out["下一期"] = (
            f"截至{v['date']}的新报表已有{v['paired']}家可核对。未到统一披露期末，暂不混入行业比较。"
        )
    if c := info.get("check"):
        out["分类变化"] = (
            f"本机另一份同季资料可对照{c['n']}家，经营增长数据不同{c['updated']}家，"
            f"细分行业变动{c['sub']}家，其中大类改变{c['broad']}家。剔除有变化的公司会改变结论时单独提示。"
        )
    if c := info.get("check5"):
        out["涨跌核对"] = f"另用逐只收盘价核对{c['total']}只股票，{c['matched']}只五日涨跌相符。"
    if info.get("dates"):
        out["价格来源"] = info["price_source"]
        if info.get("disputed"):
            out["不同报价"] = f"两个来源的5日涨跌差异较大，已排除{info['disputed']}只。"
    return out


def terse(b):
    prefix = f"{b['name']}，" if b["name"] else ""
    n = b["n"]
    if not n:
        return prefix + "暂无配齐的经营数据。"
    if b["median"] is None:
        return prefix + f"经营可比{n}家，{b['sales']}家增收，{b['profit']}家利润改善，未合并价格。"
    return (
        prefix + f"同一批{n}家中，{b['price']}家上涨、{b['sales']}家增收、{b['profit']}家利润改善，"
        f"三项同时满足的有{b['all_three']}家。"
    )


def tension(b):
    if not b["n"]:
        return "没有足够的共同记录。"
    if b["fragile"]:
        return "去掉分类或报表变动的公司，结论就会变，先不判断强弱。"
    if b["median"] is None:
        return "缺同一批可比收盘，保留经营资料，暂停情绪判断。"
    n = b["n"]
    if n < 10:
        return "共同样本不到10家，只看明细，不据此判断整个行业。"
    if b["tone"] == "上涨、增收、利润改善各过半":
        if b["all_three"] > n / 2:
            return "超过一半公司同时出现股价上涨、增收、利润改善，值得核实能否延续。"
        return (
            "分开看有过半公司各项表现好，但三项同时满足的未过半。"
            "不能推断多数公司的上涨都有业绩支撑。"
        )
    if b["tone"] == "增长较广，股价未跟上":
        return (
            "多数公司收入增长，多数公司利润改善，但上涨家数未过半。"
            "财报反映过去，近期市场尚未认同，不能据此认定低估。"
        )
    if b["tone"] == "股价先涨，经营未跟上":
        return "多数公司股价上涨，经营改善的公司仍少。要等下一份财报确认，不能把上涨当成业绩好转。"
    if b["tone"] == "收入增长较广，利润落后":
        return (
            "增收的公司过半，利润改善的没有过半。优先核实成本与费用，"
            "不能凭销售增长推断盈利已普遍改善。"
        )
    if b["tone"] == "利润改善，收入未跟上":
        return "利润改善的公司过半，收入增长的没有过半。要分清费用减少、扭亏与需求增长。"
    if b["tone"] == "股价与经营都偏弱":
        return "上涨、增收和利润改善的公司都未过半，缺少普遍好转的依据。"
    return "至少一项恰好一半，暂不判断是否普遍改善。"


def details(b):
    if not b["n"]:
        return {}
    f = b["sales_facts"]
    p = b["net_facts"]
    out = {}
    if b["median"] is not None:
        out["股价"] = (
            f"5日涨跌中位数{b['median']:+.2f}%，{b['price']}家上涨，"
            f"{b['n'] - b['price'] - b['flat']}家下跌，{b['flat']}家持平。"
        )
        if b["past_n"] >= 10 and b["past_n"] > b["total"] / 2:
            out["多看一段"] = (
                f"这批公司中，{b['past_n']}家有20个交易日的同批收盘，其中{b['past_up']}家上涨。"
            )
    out["盈利质量"] = (
        f"营收同比变化中位数{f['median']:+.1f}%。利润改善的{b['profit']}家中，{b['net_positive']}家当期赚钱。"
        f"有利润金额记录的{p['n']}家中，{p['positive']}家盈利。"
    )
    if b["nonfinancial"]:
        out["现金核对"] = (
            f"排除银行和非银金融后，{b['nonfinancial']}家能同时核对经营现金和利润金额，"
            f"其中{b['cash_supported']}家同时增收、利润改善、当期盈利且有正的经营现金净流入。"
        )
    elif b["name"] in FINANCIAL or GROUP.get(b["name"]) in FINANCIAL:
        out["现金核对"] = "金融机构吸收存款、发放贷款等都会影响现金流量，不能照搬工业企业收款标准。"
    if (s := b.get("share")) and b["name"]:
        out["成交关注度"] = (
            f"沪深两市有可比成交额的{b['amount_n']}家公司，行业成交金额占可比总额的比例，"
            f"前5个交易日为{s[0]:.2f}%，近5个交易日为{s[1]:.2f}%。仅反映交易集中程度。"
        )
    return out


def group_row(b):
    return terse(b) + b["tone"] + "。"


def highlights(rows):
    good = [b for b in rows if b["tone"] == "上涨、增收、利润改善各过半"]
    same = [b["name"] for b in good if b["all_three"] > b["n"] / 2]
    mixed = [b["name"] for b in good if b["name"] not in same]
    late = [b["name"] for b in rows if b["tone"] == "增长较广，股价未跟上"]
    fragile = [b["name"] for b in rows if b["fragile"]]

    def names(seq):
        return "、".join(seq) if seq else "暂未发现"

    out = {
        "同一家公司三项都好且家数过半": names(same),
        "分开各过半，三项重合未过半": names(mixed),
        "增收和利润改善各过半，上涨未过半": names(late),
    }
    if fragile:
        out["分类影响判断"] = names(fragile)
    return out


def same_dates(cache, info):
    """Give the price index its own basis. Never substitute the previous week."""
    days = info.get("dates")
    if not days:
        return ""
    try:
        p = current_index(cache, "cn", days[-1]).tail(6)
        if list(p.index.strftime("%Y-%m-%d")) != days[-6:]:
            return ""
        return f"同期沪深300指数涨跌{p.iloc[-1] / p.iloc[0] - 1:+.2%}，按指数权重计算。"
    except ISSUES:
        return ""


def relative(b, total):
    if (
        b["fragile"]
        or b["n"] < 10
        or b["median"] is None
        or total["median"] is None
        or total["n"] - b["n"] < 10
    ):
        return ""
    n = total["n"] - b["n"]
    a, c = b["price"] / b["n"], (total["price"] - b["price"]) / n
    description = (
        f"这5个交易日，{b['name']}有{a:.1%}的公司上涨，剔除该行业后其余{n}家有{c:.1%}上涨。"
    )
    if a > 0.5 > c:
        return description + "上涨主要见于部分行业，尚不能推断市场普遍好转。"
    if a < 0.5 < c:
        return description + "多数其他公司上涨，本行业多数公司没有跟上。"
    return description + "只比较上涨公司的比例，不说明行业指数涨了多少。"


def disagreement(frame, info, index, view=""):
    out = {
        "判断": "指数看大公司对指数的影响，行业看同批公司的涨跌，"
        "财报看经营。方向不同就分开解释，暂不推断下月涨跌。",
        "资料期": timeframe(info),
        "能否决定听谁": "行业和大盘相反时，尚无证据证明固定听一方能多赚。",
        "下一步": "看下一批收盘是否有更多行业和公司上涨，再等同批公司的收入、利润和回款确认。",
    }
    if view in {"收益", "准确率", "历史", "反例"}:
        return {
            "证据范围": out["能否决定听谁"],
            "可另查": "可另问行业组合判断准确率，结果只适用于行业内部。",
        }
    total = describe(frame, info)
    if total["median"] is None or total["n"] < 10:
        return {**out, "资料限制": "同批收盘不足，暂不比较方向。"}
    out["全市场"] = index + terse(total)
    rows = [describe(frame, info, k) for k in GROUPS]
    rows = [r for r in rows if r["median"] is not None and r["n"] >= 10 and not r["fragile"]]
    if not rows:
        return out
    up = [r for r in rows if 2 * r["price"] > r["n"]]
    out["多少行业跟上"] = f"能稳定比较的{len(rows)}个行业中，{len(up)}个行业有过半公司上涨。"
    opposite = [
        relative(r, total)
        for r in rows
        if (2 * r["price"] - r["n"]) * (2 * (total["price"] - r["price"]) - (total["n"] - r["n"]))
        < 0
    ]
    out["行业和其余市场方向相反"] = [v for v in opposite if v] or ["没有可确认的相反方向。"]
    out["口径"] = METHOD
    return out


def overview(frame, info, b, view=""):
    rows = [describe(frame, info, k) for k in GROUPS]
    settled = [a for a in rows if a["median"] is not None and a["n"] >= 10 and not a["fragile"]]
    out = {"判断": tension(b), "资料期": timeframe(info), "全市场": terse(b)}
    if settled:
        out["重点对照"] = highlights(settled + [a for a in rows if a["fragile"]])
        out["可判断范围"] = f"31类中{len(settled)}类能稳定比较涨跌与经营。其余只列资料。"
    if view == "简版":
        return out
    if view not in {"分歧", "下一步"}:
        out["逐行业"] = [group_row(a) for a in rows]
        out["补充核对"] = details(b)
    out["下一步"] = [
        "上涨与经营同时改善的行业，再核对盈利和经营现金是否同时为正。",
        "财报改善但股价未跟上时，先等下一次报告或上涨家数改变。不能直接当作补涨机会。",
    ]
    return out


def single(frame, info, b, view=""):
    s = b["name"]
    out = {"判断": tension(b), "资料期": timeframe(info), "同批比较": terse(b), "下一步": focus(s)}
    if view == "简版":
        return out
    if contrast := relative(b, describe(frame, info)):
        out["对照其他公司"] = contrast
    out.update(details(b))
    if b["total"] != b["matched"]:
        out["覆盖"] = f"归类{b['total']}家，价格和两项经营都能配对{b['matched']}家。"
    if b["fragile"]:
        out["分组变化"] = f"去掉有报表或行业变化的{b['changed']}家后，结论改变。"
    if s in GROUPS and view == "详细":
        out["细分核对"] = [
            group_row(row)
            for label in GROUPS[s].split()
            if (row := describe(frame, info, label))["total"]
        ]
    return out


def industry(frame, info, z, name, view):
    b = describe(frame, info, name)
    if view == "更新":
        return updates(info)
    if view == "收益":
        return history.trading(z, True, name, True) if z else {"说明": "扣费对照资料待核。"}
    if view == "下一步" and name:
        return {"下一步": focus(name), "为何关注": tension(b), "资料期": timeframe(info)}
    hist = history.sector_history(z, info, b, view)
    if view in {"历史", "反例", "准确率", "这次不同"}:
        return {
            "资料期": timeframe(info),
            "当前可比项": terse(b),
            "历史结果与限制": hist,
            "本次最该核对": focus(name) if name else tension(b),
        }
    out = single(frame, info, b, view) if name else overview(frame, info, b, view)
    if view == "分歧" and name:
        out["对应的历史记录"] = hist
        out["解释范围"] = "只验证本行业内部的判断，无法据此决定本行业与大盘分歧时该听谁。"
        if z:
            out["全部行业的历史，不代表本行业"] = history.conflict.sectors(z, "摘要")
    if view not in {"简版", "下一步", "分歧"}:
        out["历史比较"] = hist
        out["口径"] = METHOD
    if view == "详细":
        out["核对"] = updates(info)
    return out
