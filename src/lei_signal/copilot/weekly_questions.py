"""A narrow, public, current-week question shared by discovery and the review brief."""

from __future__ import annotations

import re
import unicodedata

_WEEK = re.compile(
    r"本周|这(?:一)?周|周度|周复盘|周末复盘|这一星期|这星期|本星期|[跟和]上周比|比上周|较上周"
)
_STOCKS = re.compile(
    r"跟涨|普涨|普跌|齐涨|齐跌|上涨家数|涨跌家数|上涨的股票|上涨股票|涨的股票|"
    r"多少(?:只|家|股票|成分股)|几只(?:股票)?[在上]?[涨跌]|少数(?:大|公司|股票)|多少(?:个)?成分|"
    r"大公司.*(?:带|拉|撑|涨)|权重股|涨势.*(?:扩散|集中)|涨跌.*集中"
)
_CHIP = re.compile("半导体|芯片")
_MARKET = re.compile(
    r"全市场|全美股市|沪深北|中美(?:两地)?(?:市场|股市|大盘|两市)|国内市场|中国市场|美国市场|股市|大盘|沪深两市|"
    r"(?:^|本周|这周|这一周|整体|股票)市场|a股|美股|沪深300|标普500|s&p500"
)
_BOTH = ("cn", "us")
# Don't swallow a second task. Only a small set of public weekly questions is covered.
_EXCLUDE = re.compile(
    r"\d+月\d+|前天|今天|昨日|昨天|当天|上周[一二三四五]|上个?月|今年|去年|明年|"
    r"过去|盘中|实时|单日|每日|每天|周[一二三四五]到|截至|未来|预测|明天|下个月|下周[涨跌]|"
    r"持仓|持有|账户|买入|卖出|下单|换基|赎回|申购|仓位|本金|费用|佣金|基金|加仓|减仓|调仓|操作记录|"
    r"买点|卖点|入手|值不值|该买|该卖|可以买|可以卖|止损|建仓|换入|换出|减持|加仓|卖吗|买么|买不买|买哪|买啥|推荐|"
    r"决定|上次|未决|待办|我的|个人|记录|历史|研究|验证|许可|报告|回测|策略|关注列表|还没|没核完|"
    r"不要|不看|不用|不查|排除|忽略|只看|除去|除了|为什么|归因|新闻|政策|宏观|汇率|"
    r"提醒|信号|防线|亮灯|评成绩|资料|来源|复查|比价|代码|订单|财报|盈利|利润|营收|"
    r"融资|信用|情绪|估值|市盈|股债|分红|换手|成交|涨停|跌停|加息|降息|期权|资金流|"
    r"港股|日本|欧洲|法国|德国|英国|韩国|台湾|印度|香港|恒生|创业板|科创|纳指|纳斯达克|"
    r"上证|深证|中证|道琼斯|罗素|人民币|黄金|国债|美债|原油|债券|期货|比特币|"
    r"互联网|银行|白酒|医药|新能源|光伏|汽车|电力|地产|消费|红利|人工智能|机器人|"
    r"个股|特斯拉|英伟达|苹果|台积电|英特尔|科技股|大型科技|选股|涨幅榜|股票池"
)


# Only comparisons of a market as a whole. Keep dated series, purchases,
# personal reviews, individual releases and unrelated extra requests separate.
_LINK = re.compile(
    r"冲不冲突|一不一致|不一致|打架|冲突|协调|同向|相反|反向|分歧|矛盾|印证|反证|一致|"
    r"支持|背离|同步|互证|相互验证|互相验证|相互配合|互相配合|相互确认|反着走"
)
_OVERLAP = re.compile("同源|重复|同一件事|算了两次|同一份数据")
_INVENTORY = re.compile(
    r"(?:看|跟踪|监控|观察|关注|补充|补齐|盯|接入|用|参考|查|有)(?:的|了)?(?:哪些|什么|哪几[个项种类])"
    r"(?:宏观|市场|大盘|择时|经济|相关|关键|重要|的|和|及|与)*(?:指标|模型|信号|数据)|"
    r"(?:指标|模型|信号|数据)(?:清单|有哪些|还有哪些|看哪些|看什么|还缺什么)"
)
_LINK_VOCABULARY = re.compile(
    r"沪深300|标普500|s&p500|a股|美股|中美|中国|国内|美国|两地|股市|大盘|市场|指数|股价|行情|股票市场|"
    r"宏观|经济|基本面|低频|量化|择时|复盘|监控|观察|关注|指标|数据|信号|模型|关系|相关|关键|情况|"
    r"比较|结合|一起|对照|相互|互相|彼此|之间|分别|不同|方向|哪些方面|哪些|什么|怎么样|"
    r"怎么看|怎么|机会|风险|值得|注意|改变|变化|改善|转弱|最新|最近|目前|现在|近期|"
    r"有没有|是否|还是|是不是|能不能|可以|需要|到底|讲讲|告诉我|帮我|分析|说说|看看|具体|"
    r"还要|另外|还有|这些|一个|一下|能|会|再|做|要|也|互|看|和|都|又|及|与|在|"
    r"有|没|吗|吧|啊|呢|了|是|的|那|里|并|还|如何|[?,!。、“”‘’：:;；/]+"
)
# Explicit indicator pairs are deliberately narrower than the aggregate review.
_PAIR_WORDS = {
    "margin": ("cn", re.compile("融资余额|融资和指数|融资与指数|借钱买股")),
    "credit": ("cn", re.compile("社会融资|社融|总融资|实体人民币贷款|实体贷款")),
    "survey": ("cn", re.compile("制造业|生产|新订单|在手订单|产成品库存|库存|出厂价格|出厂价")),
    "risk": ("us", re.compile("高风险公司债|高收益企业债|企业债|公司债|股债压力")),
    "labor": ("us", re.compile("初请失业金|初次申请失业救济|失业救济|单周|四周平均|四周均值")),
    "horizons": (
        None,
        re.compile("短期均价|长期均价|短期和长期|短期与长期|短期和长线|均价线|均线"),
    ),
}


def _focus(text):
    return [k for k, (_, pattern) in _PAIR_WORDS.items() if pattern.search(text)]


def _comparison_scope(text, previous_markets=None):
    if (
        "上周" in text
        or "不要" in text
        or re.search(r"不看|忽略|排除|别看|不用|只看|只查|别查", text)
    ):
        return None
    watch = _INVENTORY.search(text)
    overlap = _OVERLAP.search(text)
    pair = _focus(text)
    if len(pair) > 1:
        return None
    anchor = re.search(
        r"沪深300|标普500|s&p500|a股|美股|国内|中国|美国|中美|大盘|股市|市场|宏观|择时", text
    )
    if not (anchor or previous_markets or _WEEK.search(text) or pair or "现在" in text):
        return None
    if not (
        watch
        or overlap
        or _LINK.search(text)
        or ("宏观" in text and (_MARKET.search(text) or _WEEK.search(text)))
        or (pair and previous_markets and text.endswith("呢"))
    ):
        return None
    if not (
        watch
        or pair
        or overlap
        or previous_markets
        or "宏观" in text
        or re.search("指标|信号|模型", text)
    ):
        return None
    stripped = _WEEK.sub("", _INVENTORY.sub("", _OVERLAP.sub("", _LINK.sub("", text))))
    for k in pair:
        stripped = _PAIR_WORDS[k][1].sub("", stripped)
    if _LINK_VOCABULARY.sub("", stripped):
        return None
    cn = bool(re.search("a股|国内|沪深|中国|中美", text))
    us = bool(re.search("美国|美股|标普|s&p500|中美", text))
    required = {region for k in pair if (region := _PAIR_WORDS[k][0])}
    if len(required) > 1 or (
        required and (cn or us) and required != {m for m, v in (("cn", cn), ("us", us)) if v}
    ):
        return None
    markets = (
        ("cn",)
        if cn and not us
        else ("us",)
        if us and not cn
        else _BOTH
        if cn
        else tuple(required)
        if required
        else previous_markets or _BOTH
    )
    topic = (
        "overlap"
        if overlap and not _LINK.search(text)
        else "monitoring"
        if watch and not _LINK.search(text)
        else "connections"
    )
    return topic, markets


def weekly_scope(question):
    if not isinstance(question, str) or not 1 <= len(question) <= 240:
        return None
    text = "".join(unicodedata.normalize("NFKC", question).lower().split())
    width = re.fullmatch(
        r"(?:这周|本周|周末)(?:的)?(中美|国内|中国|a股|美股|美国)?(?:市场|股市|大盘)?"
        r"(?:的)?宽度(?:如何|怎么样|怎么看|有变化吗|说明什么|能看出什么)?[?。!]*",
        text,
    )
    if width:
        area = width[1]
        markets = _BOTH if not area or area == "中美" else (
            ("us",) if area in {"美股", "美国"} else ("cn",)
        )
        return "participation", markets
    if re.fullmatch(
        r"(?:这周|本周|周末)(?:的)?(?:四项验收|四项验证)(?:结果|进展)?"
        r"(?:怎么样|如何|到哪了|有变化吗)?[?。!]*",
        text,
    ):
        return "alert_evidence", _BOTH
    if re.fullmatch(r"(?:这周|本周|周末)(?:的)?(?:风险和机会|机会和风险)提醒(?:怎么样|如何|准不准|有用吗|有变化吗)[?。!]*", text):
        return "alert_evidence", _BOTH
    if "上周" in text and not re.search(r"本周|这一?周|上周比|[比较]上周", text):
        return None
    if scope := _comparison_scope(text):
        return scope
    if (
        _EXCLUDE.search(text)
        or not _WEEK.search(text)
        or re.search("打架|模型|宏观|指标|同源", text)
        or (_focus(text) and _LINK.search(text))
    ):
        return None
    chip = bool(_CHIP.search(text))
    stocks = bool(_STOCKS.search(text))
    named_market = bool(_MARKET.search(text))
    if not (
        chip
        or stocks
        or named_market
        or re.fullmatch(r"(?:开始|来|做|做个|帮我)?(?:这周|本周|周度|周末)复盘[吧。?!]*", text)
    ):
        return None
    if re.search(r"\d{2,}|[a-z]{2,}", re.sub(r"沪深300|标普500|s&p500|50[日天]", "", text)):
        return None
    if stocks and not (
        named_market or re.search("股票|指数|成分|普涨|普跌|权重股|跟涨|上涨家数|涨跌家数", text)
    ):
        return None
    if not chip and re.search(r"行业|板块|上市公司", text):
        return None
    cn = bool(re.search(r"a股|国内|沪深|中国|中美", text))
    us = bool(re.search(r"美国|美股|标普|s&p500|中美", text))
    markets = _BOTH if cn and us else ("us",) if us else ("cn",) if cn or chip else _BOTH
    if chip and stocks:
        return None
    if chip:
        joint = bool(
            re.search(
                r"(?:市场|股市|大盘|a股|美股|沪深300|标普500)(?:和|及|与|、|还有|以及)|"
                r"(?:半导体|芯片)(?:和|及|与|、)(?:中美|股市|市场|大盘|a股|美股)",
                text,
            )
        )
        if joint and not cn and not us:
            markets = _BOTH
        return ("market_and_sector" if joint else "semiconductor", markets)
    return ("participation" if stocks else "market", markets)


def weekly_intent(question, previous=None):
    """Carry only the public topic of one explicit week, never an account or an inferred date."""
    if direct := weekly_scope(question):
        return direct
    base = weekly_scope(previous)
    if not base or not isinstance(question, str) or not 1 <= len(question) <= 48:
        return None
    topic, markets = base
    text = "".join(unicodedata.normalize("NFKC", question).lower().split()).strip("。,?!")
    if topic != "semiconductor":
        if text == "那宏观呢":
            return "connections", markets
        if related := _comparison_scope(text, markets):
            return related
    if m := re.fullmatch(
        r"(?:那|再看|看看|换成|那么)?(a股|国内|中国|美股|美国)(?:这边)?(?:呢|怎么样|如何)?", text
    ):
        return (topic, ("us",) if m[1] in {"美股", "美国"} else ("cn",))
    if re.fullmatch(
        r"(?:那|再看|看看|换成|那么)?(?:芯片|半导体)(?:行业|板块)?(?:呢|怎么样|如何)?", text
    ):
        return "semiconductor", markets
    if topic != "semiconductor" and re.fullmatch(
        r"(?:那|那有|有)?(?:多少只?(?:股票|成分股)?(?:在)?(?:上涨|跟涨)|上涨家数|是不是普涨|是少数大公司在撑)(?:呢|吗)?",
        text,
    ):
        return "participation", markets
    return None


def build_weekly(question, *, now, cache_dir=None, previous_question=None):
    scope = weekly_intent(question, previous_question)
    if scope is None:
        return None
    from pathlib import Path

    from lei_signal.api.config import cache_root

    topic, markets = scope
    cache = Path(cache_dir if cache_dir is not None else cache_root())
    if topic == "alert_evidence":
        from .weekly_alert_review import weekly_alert_report

        report = weekly_alert_report(cache, now, markets)
        if "四项" in question:
            from .weekly_alert_review import four_checks

            four_checks(report)
        elif report["status"] != "missing":
            from .weekly_breadth import add_breadth
            from .weekly_market import read_market_week

            add_breadth(report, [read_market_week(m, cache, now) for m in markets])
        return report
    from .weekly_market import read_market_week
    from .weekly_summary import summarize

    weeks = [] if topic == "semiconductor" else [read_market_week(m, cache, now) for m in markets]
    industry = None
    if topic in {"semiconductor", "market_and_sector"}:
        from .weekly_industry import read_sector_week

        industry = read_sector_week(markets, cache, now, live=cache_dir is None)
    followup = weekly_scope(question) is None
    subject = (previous_question if followup else "") + question
    explicit_universe = re.search(
        "全市场|全美股市|沪深北|全部股票|所有股票|全体股票|全部a股|全a股", subject.lower()
    )
    proxy = topic == "participation" and not re.search(
        "沪深300|标普500|s&p500|指数", subject.lower()
    )
    result = summarize(
        topic,
        weeks,
        industry,
        now,
        attribution=topic == "participation"
        and bool(re.search(r"带动|拉动|撑|贡献|少数|大公司|权重", subject)),
        unnamed=topic == "participation" and markets == _BOTH and "中美" not in subject,
        sample_only=proxy or bool(explicit_universe and topic != "semiconductor"),
    )
    if topic in {"connections", "monitoring", "overlap", "market", "market_and_sector"}:
        from .weekly_comparison import attach_comparisons

        normalized = "".join(unicodedata.normalize("NFKC", question).lower().split())
        focus = _focus(normalized) if topic == "connections" else []
        attach_comparisons(result, cache, now, live=cache_dir is None, focus=focus)
    if topic in {"market", "market_and_sector"} and "机会" in question and "风险" in question:
        from .weekly_alert_review import weekly_alert_report

        check = weekly_alert_report(cache, now, markets)
        result["alert_evidence"] = check["alert_evidence"]
        result["limitations"] = list(dict.fromkeys(result["limitations"] + check["limitations"]))
        result["sources"] = list(dict.fromkeys(result["sources"] + check["sources"]))
        result["gaps"] = list(dict.fromkeys(result["gaps"] + check["gaps"]))
        if check["gaps"] and result["status"] == "complete":
            result["status"] = "partial"
        from .weekly_alert_review import combine_weekly

        combine_weekly(result, check)
    if topic == "participation" and "宽度" in question:
        from .weekly_breadth import add_breadth

        add_breadth(result, weeks)
    if followup:
        result["continued_from"] = "previous_public_weekly_question"
    return result
