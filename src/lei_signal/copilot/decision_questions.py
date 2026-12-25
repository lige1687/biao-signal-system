"""Recognise a single public low-frequency decision. Never infer a portfolio or an order."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from .public_market_picture import _PICTURE, _clean, available

GUIDE = (
    "先回答所问选择，分清原定额、额外加买和已有持仓。按本人指定期限，默认分别看半年和一年的机会和风险，三至五年看长期环境。"
    "分开讲基本面、价格与是否值得现在动。判断可以粗，依据要具体。"
    "先核标的、收盘日和原件，挑一至三条能改变判断的事实，带日期和出处。"
    "放到历史或事前预期中解释意义，讲清几条证据怎样互相支持或冲突，不堆数字。"
    "用同批材料独立找反例，说明另一做法的代价、什么变化会改判。缺项要说影响哪句判断。"
    "只问环境不推断交易。纳指估值只用本指数，研报观点与业绩、实际投产分开。"
    "要图时优先一张静态图。未核齐不宣称已复核、可以买到或已出现买点。"
)


@dataclass(frozen=True)
class Asset:
    name: str
    market: str
    symbol: str
    source: str
    url: str
    industry: bool = False

    @property
    def fund(self):
        return self.symbol == "512480.SS"


ASSETS = {
    "ndx": Asset(
        "纳斯达克100", "us", "^NDX", "纳斯达克", "https://indexes.nasdaq.com/Index/Overview/NDX"
    ),
    "spx": Asset(
        "标普500",
        "us",
        "^GSPC",
        "标普道琼斯指数",
        "https://www.spglobal.com/spdji/en/indices/equity/sp-500/",
    ),
    "sox": Asset(
        "费城半导体指数",
        "us",
        "^SOX",
        "纳斯达克",
        "https://indexes.nasdaq.com/Index/Overview/SOX",
        True,
    ),
    "hs300": Asset(
        "沪深300",
        "cn",
        "000300.SS",
        "中证指数",
        "https://www.csindex.com.cn/#/indices/family/detail?indexCode=000300",
    ),
    "star50": Asset(
        "科创50",
        "cn",
        "000688.SS",
        "上交所",
        "https://www.sse.com.cn/market/sseindex/indexlist/s/i000688/",
    ),
    "cn_semi": Asset(
        "国联安半导体基金 512480",
        "cn",
        "512480.SS",
        "上交所与份额折算记录",
        "https://www.sse.com.cn/assortment/fund/list/etfinfo/basic/index.shtml?FUNDID=512480",
        True,
    ),
}
ACTIONS = {
    "reports": "核对近一周的行业研究和企业披露，只解释资料，不推断交易意图",
    "context": "解释纳斯达克100的估值和宏观环境，仅作观察，不推断买卖计划",
    "plan": "定投新钱，区分开始、继续和加大金额",
    "first": "新钱是否投第一笔",
    "add": "原计划之外是否加买",
    "pause": "下一笔定投是否暂停",
    "reduce": "已有份额是否减少，未读个人持仓",
    "hold": "现有份额是否继续持有，未读个人持仓",
}
_MATCH = {
    "ndx": r"(?:纳斯达克(?:指数)?|纳指|nasdaq)-?(?:100|一百)(?!\d)|(?<![a-z])ndx(?![a-z\d])",
    "spx": r"(?:标普|标准普尔|s&p|sp)-?(?:500|五百)(?!\d)|(?<![a-z])spx(?![a-z\d])",
    "hs300": r"(?:沪深|hs)(?:300|三百)(?!\d)",
    "star50": r"科创(?:50|五十)(?!\d)",
    "sox": r"费城半导体|(?<![a-z])sox(?![a-z\d])",
    "cn_semi": r"(?<!\d)512480(?!\d)|国联安半导体",
}
# Historical requests, private calculations and alternatives have their own readers.
_EXCLUDE = (
    r"个人|仓位|账户|账号|账本|持仓|持有天数|我的|我持有|我有|买了|本金|成本价|交易记录|收益率|回本|"
    r"帮我[买卖]|替我[买卖]|下单|操作记录|买多少|分几笔|几成仓|调仓比例|设置提醒|推送|"
    r"[买卖][入出]?(?:场内基金)?(?:512480)?之?前|准备[买卖]|核查|先核|交易费|佣金|印花税|"
    r"回测|择时指标|历史回报|模拟|胜率|复盘|截至|去年|当时|昨天|上个月|上周|预测|"
    r"20\d\d(?:年|[./-]\d)|\d+月\d+(?:号|日)|\d+年前|"
    r"谁更|哪个更|哪个基金|哪只基金|哪支基金|买哪|哪一个|选哪个|对比|比较一下|二选一|"
    r"换成|切换|换基|成分调整|换股|跟踪误差|溢价|个股|股票代码|台积电|英伟达|中芯国际|"
    r"纳斯达克综合|纳综|纳指综|纳指科技|生物科技|综合指数|杠杆|反向|等权|增强|"
    r"ixic|qqq|spy(?![a-z])|tqqq|soxx|smh|黄金|原油|比特币|港股|恒生|创业板|"
    r"中证(?:红利|a?\d)|上证(?:指|\d)|深证|道琼|北证|科创(?:板指|100)|"
    r"只(?:查|看|问|要)(?:新闻|宏观|报价|费率|限额|价格|数据|行情|走势|来源)|"
    r"(?:不要|别|不看|不查|不要查|跳过|排除|不带|无需|不用|不需要)(?:看|读|查|带|拉|用|任何)*(?:新闻|宏观|利率|消息|基金|场外|行情|历史|研究|数据|账户)|"
    r"(?<!\d)(?!512480)\d{6}(?!\d)|https?://|@|/users/|[\u0000-\u001f]"
)
_TERMS = (
    r"限额|额度|限购|费率|手续费|起购|起投|直销|代销|渠道|平台|天天基金|支付宝|好买|"
    r"怎么买|哪里买|能买多少"
)
_CHART = (
    _PICTURE + r"|一张图|合成.{0,4}图|一图|单图|静态图|一[个幅]图|图(?:讲清|说明|解释|里|的风格)"
)
_RISK_PREMIUM = r"(?:股权|股票|股市|权益)?风险溢价|(?<![a-z])erp(?![a-z])"
_GAP = r"股债(?:收益差|利差|差|性价比)|盈利收益率"
_REPORTS = (
    r"研报|投研报告|机构(?:观点|报告|调研|解读|预测)|投产|量产进度|财报|业绩报告|行业研究报告"
)
_SKIP_REPORTS = (
    r"(?:不要|不看|不查|别|无需|不用|不需要|排除|跳过)(?:看|带|查|参考|提|列|读|分析)?.{0,6}(?:"
    + _REPORTS
    + r")"
)


def wants_reports(text):
    return bool(re.search(_REPORTS, text)) and not excludes_reports(text)


def excludes_reports(text):
    return bool(re.search(_SKIP_REPORTS, text))


def include_disclosures(text, match):
    """Attach recent public releases to a relevant choice without another online request."""
    if excludes_reports(text):
        return False
    if wants_reports(text) or match["action"] == "reports":
        return True
    return (
        match["key"] in {"ndx", "sox"}
        and match["action"] != "context"
        and not re.search(
            r"(?:仅|只)(?:用|看|问|说|要|查)(?:股债|估值|价格|走势|利率|风险|反例|反方)", text
        )
    )


_CONTEXT = (
    _GAP + r"|(?:估值|市盈率).{0,8}(?:宏观|新闻|历史|位置|上下轨)"
    r"|危不危|危险吗|危机|风险.{0,6}(?:多大|高不高|高吗|程度|位置|区间|机会|严重|等级)"
    r"|机会.{0,4}区间|(?:指标|宏观|利率|宽度|风险).{0,6}(?:组合|合起来|放一起).{0,5}(?:解释|看|判断)"
)
_ONLY_CONTEXT = (
    r"(?:只看|只问|仅看|只想看|只查).{0,10}(?:股债|估值|市盈率|上下轨)|"
    r"(?:只|仅)(?:看|说|讲|解释|讨论|分析|问|想看).{0,8}(?:风险|危险|危机|机会区间)|"
    r"(?:不要|不用|别|不谈|不问|无需|不需要)(?:给我?|讨论|提|说)?(?:买卖|操作|定投|交易|建议)"
)
_SIMILAR = r"相似|类似|接近的(?:时候|时期|情况)|相近|可比时期"
_OPINION = r"判断|依据|反例|反方|反对|建议|怎么看|怎么做|改主意|改判|反驳|理由|正反|证据"
_CHOICE = (
    r"适合|值得|想|能否|能不|能[买投加开定抄继续]|可[以否]|可不可以|该|要不要|还要|要[加买投停卖]|"
    r"继续|需要|买[吗么]|投[吗么]|投不投|买不买|行不行|开始吗|考虑|建议|怎么办|合适|"
    r"怎么定投|加仓[吗么]?|减仓[吗么]?|入场[吗么]|持有[吗么]|暂停[吗么]|能卖"
)


def _subject(t):
    hits = {key for key, pattern in _MATCH.items() if re.search(pattern, t)}
    if re.search("纳指|纳斯达克|nasdaq", t) and (
        re.search("定投|月投|场外|" + _CONTEXT, t) or wants_reports(t)
    ):
        hits.add("ndx")
    if "半导体" in t or "芯片" in t:
        if re.search("美国|美股|美半导体|美市", t):
            hits.add("sox")
        if re.search("国内|中国|a股|境内|沪市|国产", t):
            hits.add("cn_semi")
        if not hits.intersection({"sox", "cn_semi"}):
            if not hits and not re.search(
                "大盘|股票|纳指|标普|场外|联接|中美|全球|海外|欧洲|日本|韩国|台湾|设备|材料|设计|制造",
                t,
            ):
                return "semi_unspecified"
            return None
    if len(hits) != 1:
        return None
    key = hits.pop()
    if (
        (key != "ndx" and re.search("纳指|纳斯达克|nasdaq", t))
        or (key != "spx" and re.search("标普|标准普尔", t))
        or (key != "star50" and "科创" in t)
        or (key != "hs300" and "沪深" in t)
        or (key == "cn_semi" and re.search("美股|美国|场外|联接", t))
        or (key == "sox" and re.search("国内|a股|场外|联接", t))
        or (key in ("ndx", "spx") and re.search("美股和a股|中美|a股和美股", t))
    ):
        return None
    return key


def _action(t):
    if re.search("减仓|卖出|卖不卖|止盈|清仓|该卖|要卖|减持", t):
        return "reduce"
    if re.search("暂停|停投|停一停|停止定投|要停|停扣|停掉", t):
        return "pause" if re.search("投|扣", t) else None
    if re.search("加仓|加码|加大|多投|加买|补仓|额外买|加倍|加一笔|追加|多买", t):
        return "add"
    if re.search("继续拿|持有|拿着|还拿|继续持", t):
        return "hold"
    if re.search("定投|月投|按月投", t):
        return "plan"
    if re.search(
        "买入|买点|抄底|入场|建仓|上车|入手|[买投]第?一笔|第一笔|想买|能买|可以买吗|买不买|值得买|适合买|该买|现在买",
        t,
    ):
        return "first"
    return None


def _normal(text):
    # Keep fund premiums excluded. Only remove the explicit name of the equity measure.
    t = re.sub(_RISK_PREMIUM, "股债利差", _clean(text)).replace("盈利收益率", "股债利差")
    t = re.sub(r"((?:美国国债|美债|国债)(?:的)?(?:实际|名义)?)收益率", r"\1利率", t)
    if wants_reports(t):
        t = re.sub(r"机构预测(?!股价|点位|涨跌|收益|行情|走势)", "机构观点", t)
        t = re.sub(
            r"(?:研究|资讯|专业|行业)?平台(?:公布|发布|发|出)的(?=投研报告|研报|投产报告|行业研究报告)",
            "",
            t,
        )
        t = re.sub(
            r"(?:不看|不要|不谈|不问|不需要|不涉及)(?:买卖|交易)(?:建议|操作)?", "仅核资料", t
        )
        # Only a named source embedded in a sector question. A stock question must not
        # silently become an index decision, even if it also mentions the index.
        t = re.sub(
            r"(?:参考|结合|对照|根据|用)(?:(?:美光|英伟达|台积电|中芯国际)(?:和|、|与)?)+(?:等龙头)?的?(?:最新)?财报",
            "参考龙头财报",
            t,
        )
    if re.search(_SIMILAR, t) and re.search(_GAP + "|现在|目前|最近|当前", t):
        t = re.sub(r"当时(?=有|发生|后来|是|的|怎么|为什|怎样|如何)", "那些日子", t)
    return t


def wants_valuation(question, match):
    # For an identified decision the same-asset comparison is useful even without the acronym.
    return (
        match["key"] == "ndx"
        and match.get("action") != "reports"
        and not re.search(
            r"(?:不要|不用|不需要|别|不|无需|跳过|排除)(?:看|带|列|查|参考|分析|估算|提)?"
            r"(?:任何|这个|相关|纳指的?)?(?:股债|估值|市盈率|风险溢价)",
            _normal(question),
        )
    )


def identify(question, previous=None):
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 600:
        return None
    clean = _normal(question)
    old = _normal(previous) if isinstance(previous, str) and len(previous) <= 600 else ""
    picture = re.sub(r"(?:不(?:需要|用|要)|别)(?:给我?|画|做)?交互(?:式)?图", "", clean)
    chart = bool(
        re.search(_CHART, picture)
        and not re.search(r"不.{0,2}(?:画|用|看|要|附).{0,3}图|纯文字|别画", picture)
    )
    # Price bands are a different question. Bare rails only inherit an explicit valuation.
    context = bool(
        re.search(_CONTEXT, clean)
        or (
            re.search("上轨|下轨", clean)
            and re.search(_CONTEXT, old)
            and not re.search("布林|价格|行情|均线|股价|boll", clean)
        )
    )
    if (
        re.search(_EXCLUDE, clean)
        or (wants_reports(clean) and re.search("美光|博通|阿斯麦|三星|英特尔|龙头股|买哪家", clean))
        or (
            re.search("场内|etf", clean)
            and re.search(_TERMS, clean)
            and not re.search("联接|场外", clean)
        )
    ):
        return None
    key = _subject(clean)
    action = _action(clean)
    reports = wants_reports(clean) and not re.search(
        _TERMS + "|基金(?:财报|研报|季报|年报|经理)|持仓报告|公司研究", clean
    )
    if reports and re.search("点位预测|择时效果", clean):
        return None
    if (
        reports
        and not action
        and (not context or key != "ndx")
        and not re.search("买卖|仓位|股票池|策略收益|定投", clean)
    ):
        action = "reports"
    follow = False
    if (
        old
        and not re.search(_EXCLUDE, old)
        and _subject(old) in {"cn_semi", "sox", "semi_unspecified"}
        and re.fullmatch(
            r"(?:那|就|只)?(?:看|说)?(?:美国|美股|国内|中国|a股|境内)(?:的|呢|那边|的呢|吧|[?。!])*",
            clean,
        )
    ):
        key = "sox" if re.search("美国|美股", clean) else "cn_semi"
        action, follow = _action(old) or ("reports" if wants_reports(old) else None), True
    if key is None:
        # A follow-up must have an unambiguous anchor and contain no new asset.
        if (
            not old
            or re.search(_EXCLUDE, old)
            or re.search(
                "指数|基金|半导体|芯片|美股|国内|a股|中美|行业|纳|标普|沪深|科创|股票|港股|银行|[a-z]{2,}|[0-9]",
                clean,
            )
            or not (context or action or re.search(_OPINION + "|" + _CHART, clean))
        ):
            return None
        key = _subject(old)
        follow = True
        action = action or _action(old)
    if key == "ndx" and context and re.search(_ONLY_CONTEXT, clean):
        action = "context"
    elif key == "ndx" and context and not action and not re.search(_TERMS, clean):
        carry = (
            old
            and not re.search(_EXCLUDE, old)
            and _subject(old) == key
            and chart
            and not re.search("只看|只问|仅看|只想|不谈|不问|不要建议", clean)
        )
        action = (_action(old) if carry else None) or "context"
    if not key or not action:
        return None
    if action == "reports" and key not in {
        "sox",
        "ndx",
        "spx",
        "cn_semi",
        "semi_unspecified",
        "star50",
    }:
        return None
    terms = bool(re.search(_TERMS, clean))
    # For “纳指定投，顺便看限额和费率” the quote is the second request.
    also_terms = terms and bool(
        re.search(
            r"(?:定投|月投|加仓)[,。?！!]*(?:顺便|顺带|再帮我|另外|同时)(?:看|查|核|问|说|给)",
            clean,
        )
    )
    if not (
        re.search(_OPINION + "|" + _CHOICE, clean)
        or "抄底" in clean
        or follow
        or also_terms
        or reports
        or (key == "ndx" and context)
    ):
        return None
    # A pure fund quote stays with the fund reader, even if it mentions monthly investing.
    if terms and (
        key in ("cn_semi", "sox", "semi_unspecified")
        or not (
            also_terms
            or re.search(_OPINION, clean)
            or re.search(
                r"(?:想|适合|值得|要不要|该不该|能否|能不能|可以|最近能|现在能|还能)(?:开始|继续|现在)?(?:定投|加仓|买|投)",
                clean,
            )
            or re.search(
                r"(?:定投|月投|加仓).{0,12}(?:可以吗|合适吗|行吗|值得吗|要继续吗|可行吗)", clean
            )
        )
    ):
        return None
    text = old if follow else clean
    return {
        "key": key,
        "action": action,
        "funds": terms,
        "chart": chart,
        "off_exchange": bool(terms or re.search("场外|联接", text)),
        "counter_only": bool(re.search("只(?:要|看|说|讲)(?:反例|反面|反方|反对)", clean)),
        "assumed": (key == "ndx" and not re.search(_MATCH["ndx"], text))
        or (key == "cn_semi" and not re.search(_MATCH["cn_semi"], text)),
    }


def authorised(question, previous, rows):
    match = identify(question, previous)
    if not match or not available(rows):
        return None
    if match["key"] == "cn_semi":
        # Direct buy/sell and pre-trade checks already have a scoped, no-account reader.
        from .daily_questions import plan

        if any(item["tool"] == "trade-check" for item in plan(question, previous)):
            return None
    required = {"research-releases-agent"}
    if match["key"] == "semi_unspecified" or ASSETS[match["key"]].industry:
        required.add("semiconductor-brief")
    if not required.issubset({r["id"] for r in rows if r.get("access") == "read"}):
        return None
    return match


def scope(match):
    asset = ASSETS[match["key"]]
    return {
        **match,
        **asdict(asset),
        "purpose": ACTIONS[match["action"]],
        "basis": "按份额折算还原的场内收盘价"
        if asset.fund
        else "价格指数，未计分红、汇率或基金费用",
        "assumption": (
            "只用这只基金观察国内行业，未指定要买它。"
            if asset.fund
            else "暂按纳斯达克100理解，具体基金待核。"
        )
        if match["assumed"]
        else "",
    }
