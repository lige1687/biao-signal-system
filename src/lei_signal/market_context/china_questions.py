"""Bound public research questions with exact group names, never individual positions."""

from __future__ import annotations

import re
from functools import lru_cache

from .china_groups import ALIASES, GROUP, GROUPS

CN = "中国经济和央行政策"
POLICY = "人民银行政策解读"
OVERVIEW = "国内经济和行业总览"
SECTORS = "A股行业全景"
QUALITY = "中美大盘组合判断检验"
SECTOR_QUALITY = "A股行业组合判断检验"
CROSS = "A股大盘与行业分歧"
PATH = "中美大盘分歧与月内风险"
PREFIX = "A股行业观察·"
TOPICS = (CN, POLICY, OVERVIEW, SECTORS, QUALITY, SECTOR_QUALITY, CROSS, PATH)
VIEWS = (
    "历史",
    "反例",
    "这次不同",
    "下一步",
    "更新",
    "来源",
    "详细",
    "简版",
    "分歧",
    "准确率",
    "收益",
)
GROUP_NAMES = set(GROUPS) | set(GROUP)
_ALIASES = {**ALIASES, **{n: n for n in GROUP_NAMES}}
_NAME = "|".join(map(re.escape, sorted(_ALIASES, key=lambda x: (-len(x), x))))
_FIELDS = (
    r"公司盈利|情绪|基本面|经营|业绩|盈利|营收|收入|利润|"
    r"涨跌家数|行业全景|行业观察|行业复盘|行业总览|行业对比|行业分歧"
)
_EXTRA = (
    r"判断|观察|分析|复盘|评估|解读|相反|冲突|矛盾|打架|不一致|"
    r"分歧|全景|情况|结论|变化|机会|风险|状态"
)
_PROBE = (
    r"准确率|命中率|猜对|准不准|有多准|胜率|多赚|扣费|收益|"
    r"提高|验证|检验|看准|打架|冲突|矛盾|分歧|改错|改对|合起来|相反|单独"
)
_UPDATE = r"更新|过期|到哪天|截止日|何时公布|公布时间|到几号|自动刷新"
_HARM = re.compile(
    r"我的|我(?:们)?(?:的)?组合|本人|个人|持有|持仓|账户|仓位|买[入进卖点]|[卖抛]出|建议|申购|推送|定时|删除|不要|不看|不查|上周|上月|昨天|去年|前天|[\d]{4}|实时|盘中|下单|公布前|发送|提醒我|选股|个股|股票代码|理财|历史时点|回到"
)
_NOUN = (
    r"国内|中国|股市|A股|沪深300|人民银行|中国人民银行|央行|"
    r"宏观|货币政策|利率|贷款市场报价利率|贷款报价|降息|加息|"
    r"降准|隔夜逆回购|逆回购|政策利率|贷款利率|经济|政策|物价|"
    r"消费|工业|需求|订单|融资|制造业|增长|社融|信贷|银行间|资金面|LPR"
)
_COMMON = (
    r"今天|报价|有何|影响|后|未来|比较|目前|最近|现在|当下|当前|近来|最新|这次|此时|接下来|下一步|关注|重点|留意|持续|"
    r"怎么办|怎么样|怎么看|如何|出现|发生|历史上|历史|以后|类似|相似|当时|原来|哪几次|之后|哪些|怎样|为什么|"
    r"什么时候|哪里|哪个|什么|一直|每个|各个|有没有|多少|时候|还能|是不是|是否|一般|改变|详细|展开|"
    r"完整|查一下|研究|这块|各自|问题|看看|讲讲|告诉我|帮我|来源|依据|不同|区别|不一样|反例|简版|下一次|下次|要点|可否|"
    r"数据|资料|公布|自动|能不能|可以|怎么|证据|报告|简要|分析一下|趋势|对比|还有|怎么回事|好不好|"
    r"一起|分别|以及|包括|结合|同时|综合|大盘|市场|给我|这边|这种|这类|请|是不是|一下|表现|改善|这一点|"
    r"[我你们帮看下的有无没要了吧吗呢哦哈也还在给会那这于得吗能一分各和与及对呀啊是都就或些上先再从随新着去里做点几到比多比看]|"
    r"[，,。？！?!、：:（）()”“\-]+"
)


@lru_cache(maxsize=32)
def _terms(extra):
    return tuple(re.compile(p, re.I) for p in (extra + "|" + _COMMON).split("|"))


def _fits(s, extra):
    # Several valid words overlap. Bounded dynamic matching avoids exponential backtracking.
    indices = {0}
    terms = _terms(extra)
    for i in range(len(s)):
        if i in indices:
            indices.update(m.end() for term in terms if (m := term.match(s, i)))
    return bool(s) and len(s) in indices


def parts(key):
    head, _, view = key.partition("·追问")
    if ("·追问" in key and not view) or view and view not in VIEWS:
        return None
    if head in TOPICS:
        return head, "", view
    if head.startswith(PREFIX) and (name := head[len(PREFIX) :]) in GROUP_NAMES:
        return SECTORS, name, view
    return None


def _view(s):
    if re.search(_UPDATE, s):
        return "更新"
    if re.search("依据|来源", s):
        return "来源"
    if "反例" in s or "最差那次" in s:
        return "反例"
    if re.search("区别|不同|不一样", s):
        return "这次不同"
    if re.search("下次|下一次|接下来|下一步|关注什么|观察什么|改变判断", s):
        return "下一步"
    if re.search("准确率|胜率|命中率|有多准|猜对|准不准", s):
        return "准确率"
    if re.search("多赚|收益|扣费", s):
        return "收益"
    if re.search("冲突|矛盾|打架|分歧|相反|不一致", s):
        return "分歧"
    if re.search("历史|类似|相似", s):
        return "历史"
    if re.search("详细|展开|完整|明细", s):
        return "详细"
    if re.search("简版|要点|简短", s):
        return "简版"
    return ""


def _key(base, view=""):
    return base + ("·追问" + view if view else "")


_PATH_SUBJECT = (
    r"打架|分歧|不一致|意见相反|方向相反|相互矛盾|信号矛盾|冲突|"
    r"暂停判断|暂缓判断|暂不判断|不表态|分歧时不判断|不做判断|指标相反|信号相反"
)
_PATH_TOPIC = (
    r"大跌|急跌|下跌|会跌|月内风险|少错|少犯|漏掉|错过|反弹|"
    r"少说错|少说对|更危险|预警|途中风险"
)
_PATH_PHRASES = (
    _PATH_SUBJECT
    + "|"
    + _PATH_TOPIC
    + r"|中美|中国|美国|A股|美股|沪深300|标普500|三项|月初|宏观|信号|指标|价格|"
    r"经济|融资|趋势|景气|风险|时|先|实际|到底|更|需要|担心|警惕|大涨|可能|"
    r"变大|增加|加大|更容易|容易|意味着|会导致|上涨|正确|判断|错|犯错|次|多少次|期间|相互|都|"
    r"会不会|会|月内|暂时|不做|如果|会少|只看|5[%％]|有没有用|有没有帮助|反而|代价"
)


def _path_view(s):
    if re.search(r"错过|少错|少犯|漏掉|少说错|少说对|代价", s):
        return "准确率"
    if re.search("简版|要点|简短", s):
        return "简版"
    if re.search("详细|展开|完整|明细", s):
        return "详细"
    if re.search("历史|过去", s) and "反例" not in s:
        return "历史"
    v = _view(s)
    return "" if v == "分歧" else v


def _direct(s):
    if parts(s):
        return s
    if not 2 <= len(s) <= 260 or _HARM.search(s) or "降准" in s:
        return None
    if "半导体复盘" in s or "半导体基本面复盘" in s:
        return None
    if re.search(_PATH_SUBJECT, s) and re.search(_PATH_TOPIC, s) and _fits(s, _PATH_PHRASES):
        return _key(PATH, _path_view(s))
    view = _view(s)
    sector = r"行业|各行各业|板块|内部|细分|股|业|哪些强|哪些弱|全行业|开支"
    study = (
        r"中美|美股|美国|标普500|组合|指标|单项|合用|时|信谁|听谁|"
        r"到底|谁对|哪个准|应该|怎么处理|趋势|表决|正确|判断|各项|"
        r"多数|方向|交易收益|表现|核对|准确|提高|一起看|只看|带来|"
        r"提高了|单个|能否|涨跌|解决|走势|相冲|谁更准"
    )
    full = rf"{_NOUN}|{sector}|{_FIELDS}|{_EXTRA}|{_PROBE}|{_UPDATE}"
    if (
        "景气" in s
        and "订单" in s
        and view not in {"准确率", "收益"}
        and _fits(
            s,
            full
            + (
                r"|景气|新增|弱|强|都弱|转弱|回升|后来|时|扩张|收缩|下跌|"
                r"同时|如何看|过去|一起|变弱|有没有|跟|都在跌|互相"
            ),
        )
    ):
        return _key(CN, view or "分歧")
    if (
        re.search("三项|组合|一致才动|多数", s)
        and re.search("收益|多赚|少跌|避开|靠什么|贡献|躲过|哪一次|赚了|少亏", s)
        and _fits(
            s,
            study
            + (
                r"|沪深300|中证500|收益|三项|都|一致|才动|才|动|高|看起来|"
                r"来自|主要|靠|哪段|哪一次|贡献|多赚|少跌|避开|躲过|赚了|"
                r"少亏|好|次|风险|为什么|好看|能|真实|真的|情况|规则|只|"
                r"钱|赚|做到|吗|有效|更高|回报"
            ),
        )
    ):
        return _key(QUALITY, "收益")
    if (
        re.search("大盘|全市场|沪深300", s)
        and re.search("行业|板块", s)
        and re.search("分歧|相反|矛盾|打架|冲突|不一致|信谁|听谁|谁更准", s)
        and _fits(s, full + "|" + study + r"|全市场|谁|更准|相反时|跟|听哪个|谁更可靠")
    ):
        if re.search("准确率|谁更准|更可靠|过去|历史|谁对", s):
            return _key(CROSS, "准确率" if view not in {"反例", "收益"} else view)
        return _key(CROSS, view if view not in ("", "分歧") else "")
    # The entire public question has to fit, including every additional request.
    if (
        re.search("国内|中国", s)
        and re.search("央行|货币政策", s)
        and "行业" in s
        and _fits(
            s, full + r"|按照美国这套|审查|缺口|补齐|然后|照着美国|一套|那国内这块|照美国的方式"
        )
    ):
        return _key(OVERVIEW, view if len(s) < 45 else "")
    if (
        re.search(_PROBE, s)
        and re.search(r"判断|组合|指标|合用|趋势|信号|只看|交易收益|大盘|行业", s)
        and _fits(
            s,
            full
            + "|"
            + study
            + (
                r"|信号|谁|更准|可信|比以前|有没有用|验证|一个|当然|然后|"
                r"嗯|好吧|不让|不能让|不能|要|说|单独的|单独|哪些会|打架了|"
                r"各自|分别|组合起来|证明|能够|最好|提高多少|有用吗|用你觉得合适的方式|这个"
            ),
        )
    ):
        return _key(SECTOR_QUALITY if re.search("行业|板块", s) else QUALITY, view)
    if not re.search("美国|美联储|美股|中美|标普", s) and not re.search(r"人民银行|央行", s):
        match = re.fullmatch(
            rf"(?:想看|请|帮我|看看|最近|现在|A股|国内|中国|那|看|分析一下|的|这次|再看|目前|查一下|行业)*+({_NAME})(.*)",
            s,
            re.I,
        )
        if match:
            name, tail = match.groups()
            if name.upper() == "IT服务".upper():
                name = "IT服务"
            if (
                name in _ALIASES
                and re.search(_FIELDS + "|" + _PROBE + "|" + _UPDATE, tail)
                and _fits(
                    tail,
                    rf"{sector}|{_FIELDS}|{_EXTRA}|{_PROBE}|{_UPDATE}|价格|公司|组合|指标|只看|比较|最近的|大盘|全市场|走势|涨跌|时|信谁|听谁",
                )
            ):
                return _key(PREFIX + _ALIASES[name], view)
        if (
            re.search("行业|板块|各行各业", s)
            and re.search(_FIELDS + "|" + _UPDATE + r"|全景|分歧|总览", s)
            and _fits(s, full + r"|总览|各板块|信号|强弱|公布后")
        ):
            return _key(OVERVIEW if re.search("宏观|中国经济", s) else SECTORS, view)
    if (
        re.search("央行|人民银行|货币政策|贷款报价|逆回购|LPR|政策利率", s, re.I)
        or (re.search("中国|国内", s) and re.search("降息|加息", s))
    ) and _fits(
        s,
        full
        + (
            r"|宽松|收紧|松紧|偏松|偏紧|放松|紧缩|操作|确认|变了|动了|"
            r"通胀|好转|这轮|哪种|什么样|动向|环境|紧还是松|松还是紧"
        ),
    ):
        return _key(
            CN if re.search("经济|宏观|市场|行业|大盘|A股|股市|机会|风险", s) else POLICY, view
        )
    if "更新" in s and re.search("国内|中国|A股", s) and _fits(s, full):
        return _key(OVERVIEW, "更新")
    return None


def research(text, previous=None):
    s = "".join(text.split())
    if re.fullmatch(r"(?:我的)?(?:组合|行业)的?收益(?:率|怎么样)?[？?。]?", s):
        return None
    direct = _direct(s)
    if (
        direct
        and previous
        and len(s) <= 60
        and not re.search(r"中美|美国|大盘|行业|股指|美股|标普500|沪深300", s)
    ):
        # "组合准不准" after a sector is about that sector, not the whole market.
        if direct.startswith((QUALITY, PATH)) and _HARM.search(previous):
            return None
        ancestor = _direct("".join(previous.split()))
        if direct.startswith(QUALITY) and ancestor:
            old = ancestor.partition("·追问")[0]
            suffix = direct.partition("·追问")[2]
            if old == CROSS and not re.search("三项|一致才动|多数", s):
                return _key(CROSS, suffix or "准确率")
            if old in (SECTORS, SECTOR_QUALITY):
                return _key(SECTOR_QUALITY, suffix)
            if old.startswith(PREFIX):
                return _key(old, suffix or "准确率")
    if direct or not previous or len(s) > 60 or _HARM.search(s):
        return direct
    saved = "".join(previous.split())
    if re.fullmatch(r"(?:我的)?(?:组合|行业)的?收益(?:率|怎么样)?[？?。]?", saved):
        return None
    key = _direct(saved)
    if not key and not _HARM.search(saved):
        from .outlook_questions import ASHARES
        from .outlook_questions import CN as ECON
        from .outlook_questions import direct as prior

        if prior(saved) in {ASHARES, ECON} and re.search(_UPDATE + "|" + _PROBE, s):
            key = CN
    if not key:
        return None
    if s.strip("？?。") in ("那美国呢", "美国呢", "那美联储呢"):
        from .outlook_questions import FED, US

        return FED if "美联储" in s else US
    head = key.partition("·追问")[0]
    if (
        head in (PATH, QUALITY)
        and _fits(s, _PATH_PHRASES + "|准确率|说对|不判断|不猜")
        and (re.search(_PATH_TOPIC, s) or (head == PATH and re.search("代价|不判断|不猜", s)))
    ):
        return _key(PATH, _path_view(s))
    if s.strip("？?。") in ("那央行呢", "货币政策呢", "人民银行呢"):
        return POLICY
    m = re.fullmatch(rf"(?:那|再看|看看|看下)?({_NAME})(?:行业|板块)?呢[？?。]?", s)
    if m and (head in (SECTORS, OVERVIEW) or head.startswith(PREFIX)):
        return PREFIX + _ALIASES[m[1]]
    if s.strip("？?。") in {"那行业呢", "各个行业呢", "A股行业呢"}:
        return SECTORS
    if not _fits(
        s,
        _PROBE
        + "|"
        + _UPDATE
        + "|"
        + _EXTRA
        + (
            r"|判断|组合|信号|只看|明细|只|说重点|指标|交易收益|有何|"
            r"类似情况|公布后|一样|多大|先看什么|方向|明白|怎么处理|"
            r"听谁|信谁|差异|表现|最差那次"
        ),
    ):
        return None
    view = _view(s)
    if view:
        return _key(head, view)
    return None
