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


def weekly_scope(question):
    if not isinstance(question, str) or not 1 <= len(question) <= 240:
        return None
    text = "".join(unicodedata.normalize("NFKC", question).lower().split())
    if "上周" in text and not re.search(r"本周|这一?周|上周比|[比较]上周", text):
        return None
    if _EXCLUDE.search(text) or not _WEEK.search(text):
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

    from .weekly_market import read_market_week
    from .weekly_summary import summarize

    topic, markets = scope
    cache = Path(cache_dir if cache_dir is not None else cache_root())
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
    if followup:
        result["continued_from"] = "previous_public_weekly_question"
    return result
