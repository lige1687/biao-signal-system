"""Only consume complete, public questions that this interpretation can actually answer."""

from __future__ import annotations

import re

US = "美国宏观综合解读"
FED = "美联储政策解读"
ECON = "美国经济解读"
MARKET = "美股机会和风险"
CN = "中国经济解读"
ASHARES = "A股机会和风险"
BOTH = "中美宏观综合解读"
TOPICS = (US, FED, ECON, MARKET, CN, ASHARES, BOTH)
VIEWS = ("简版", "历史", "逐段", "反例", "这次不同", "下一步", "来源", "详细", "依据", "机会与风险")
_WORDS = re.compile(
    r"美联储|美国联邦储备委员会|联储|央行|货币政策|政策|利率|议息|加息|降息|决定|会议|预测|"
    r"美国|美股|标普500|中国|国内|A股|沪深300|中美|两地|大盘|股市|市场|宏观|经济|金融|"
    r"货币|就业|通胀|物价|增长|消费|景气|周期|情绪|指标|风险|机会|危险|方向|拐点|环境|反转|"
    r"紧还是松|松还是紧|景气度|研判|看待|打算|怎么做|做什么|好转|刚刚|刚|强不强|怎么样了|会不会|"
    r"变好|转好|变差|转弱|走弱|强弱|强劲|偏强|偏弱|扩张|收缩|衰退|宽松|收紧|偏紧|偏松|"
    r"近来|放缓|加快|降温|下行|下滑|复苏|反弹|转强|继续|可能性|还算|算|强还是弱|衰退了|局面|"
    r"软着陆|硬着陆|疲软|紧缩|放松|有没有|偏鹰|偏鸽|继续|更像|是否|还在|最近一次|还是|阶段|处于|处在|怎样走|怎么走|相比|Fed|"
    r"影响|意味着|理解|判断|认识|怎么看|看起来|看法|讲讲|解读|讲解|分析|评估|综合|整体|总体|"
    r"现在|目前|当前|最近|这个月|当下|现状|今天|最新|情况|状态|趋势|走势|表现|"
    r"历史上|历史|过去|通常|一般|以往|相同|类似|相似|随后|之后|接下来|未来|后续|后来|接着|反例|"
    r"的时候|这种|时候|上次|这一次|这次|这轮|以前|过去|不同|不同点|一样|差别|差异|区别|地方|"
    r"观察|关注|留意|跟踪|下次|下一步|重点|变化|反过来|出现|应该|可能|值得|更|比较|通过|这些|分别|各|较|"
    r"为何|为什么|哪些|哪里|如何|怎么样|怎么|怎样|什么|好不好|好坏|多少|有没有|是不是|哪些|"
    r"直接|得出|结论|明确|原来|系统|雷系统|资料|数据|模型|结合|以及|相关|依据|来源|原因|"
    r"举例|说明|展开|逐段|明细|完整|详细|简版|简要|简单|简短|要点|对比|对照|看看|一下|"
    r"你看|请问|帮我|给我|想要|想知道|想看|效果|比方说|比如说|比如|然后|对不对|意思|"
    r"这样|这样子|这个|那个|一个|一些|所有|我们|可以|能否|能不能|能给|一点|大概|看下|还会|"
    r"[这那看我请你说说在就都要有能还有也讲好差强弱哪样种是的吗呢吧嘛啊了下呃哎和与及或跟对者把来去做懂面时后先最再从比不更会很吗得给呀之多大里的]|"
    r"[，、。；？！,.!?：:;、“”‘’（）()]+",
    re.I,
)
_PREF = re.compile(
    r"(?:请|再|帮我|那|就|能否|有没有|有|想|给我|看看|看|只看|讲讲|展开|说说|详细|具体)*(.*)"
)
_FOLLOW = {
    "历史": (
        r"(?:历史(?:上)?|过去|以前|以往)(?:出现|有过)?(?:这种|类似|相似|同样)?"
        r"(?:的)?(?:情况)?(?:的)?(?:时候|时)?(?:后来|之后)?"
        r"(?:一般|通常)?(?:是)?(?:怎么[样走]|如何|怎样|什么表现|有哪些|有几次|呢)?"
    ),
    "逐段": r"逐段看?|哪几次|都有哪些时期|每次呢|明细",
    "反例": (r"反例呢?|最差那次|最差的那次|最坏的时候|最差那次呢|亏损反例|失败的例子"),
    "这次不同": (
        r"这(?:一)?(?:次|轮|种情况)(?:[与跟和](?:历史|以前|过去|之前))?(?:相?比)?"
        r"(?:可能)?(?:有)?(?:哪些|什么|哪里|哪些地方|哪儿|有什么地方)?"
        r"(?:不一样|不同|区别|差别|差异|特殊)(?:的地方)?"
    ),
    "下一步": (
        r"(?:这次|下次|接下来|下一步|那现在|后面|以后)?(?:最)?"
        r"(?:应该|要|该|更)?(?:重点|主要|先)?(?:看|关注|盯|观察|跟踪|留意)"
        r"(?:什么|哪些|哪些指标)|(?:什么|哪些)(?:情况|变化|条件|数据)会改变(?:这个|你的|目前的)?判断"
        r"|(?:这个|这些|当前的)?判断(?:什么情况|什么时候|何时)(?:下)?会?失效"
    ),
    "机会与风险": (
        r"(?:那|现在|最近)?(?:市场|大盘|股市)?(?:的)?(?:机会和风险|风险"
        r"和机会|主要风险|风险|机会)(?:在哪(?:里)?|呢|怎么样|是什么|有哪些)?"
    ),
    "详细": (r"详细|详细点|说详细点|为什么|为什么这么判断|展开|展开说说|具体说说"),
    "来源": r"来源|资料来源|原始资料|原文|依据|看来源|数据来源",
    "简版": r"简版|简单点|说重点|重点|简短点|简单说|简要说说",
}


def split(key: str) -> tuple[str, str] | None:
    return next(
        ((t, key[len(t) :]) for t in TOPICS if key.startswith(t) and key[len(t) :] in ("", *VIEWS)),
        None,
    )


def _view(s: str) -> str:
    if re.search("来源|依据", s):
        return "来源"
    if "反例" in s and not re.search("不同|区别|不一样", s):
        return "反例"
    if re.search("逐段|明细", s):
        return "逐段"
    if re.search("详细|展开|完整", s):
        return "详细"
    if re.search("简版|简要|简单|简短|要点", s):
        return "简版"
    if re.search(
        r"(?:经济|政策|市场|股市|美股|A股)(?:怎么样|如何|强不强|怎么看).*(?:历史|过去|以前)", s
    ):
        return ""
    if re.search("历史|过去|以往|加息(?:之)?后", s) and not re.search(
        "这次|这轮|目前|现在|当前|当下|最近|综合|不同|机会", s
    ):
        return "历史"
    if (
        re.search("这次|这轮", s)
        and re.search("不一样|不同|区别|差异", s)
        and not re.search("历史|过去|一般|综合|现在|目前", s)
    ):
        return "这次不同"
    if re.search("下次|下一步|重点[观关看]", s) and "历史" not in s:
        return "下一步"
    return ""


def direct(s: str) -> str | None:
    if not s or len(s) > 400:
        return None
    if split(s):
        return s
    if re.fullmatch(
        r"(?:请|帮我|讲讲|看看)?(?:目前|最近|现在|当前|当下)?(?:的)?"
        r"(?:宏观(?:经济)?(?:情况|环境)?(?:怎么样|如何|怎么看|综合解读|综合分析)|"
        r"(?:大盘|市场)(?:现在|目前|最近)?(?:的|有什么|有哪些)?(?:机会和风险|风险和机会)(?:是什么|有哪些|在哪(?:里)?)?)"
        r"[？?。]?",
        s,
    ):
        return BOTH
    s = re.sub(r"GDP", "经济增长", s, flags=re.I)
    s = re.sub(r"CPI|PCE", "消费物价", s, flags=re.I)
    if _WORDS.sub("", s):
        return None
    fed = bool(
        re.search(
            "美联储|联储|美国联邦储备委员会|美国(?:[当现目最]?[在前近]|最近一次)?(?:的)?(?:货币政策|央行|加息|降息)|Fed",
            s,
            re.I,
        )
    )
    market = bool(re.search("机会|风险|危险|反弹还是反转|反转还是反弹", s))
    macro = bool(re.search("宏观|经济|增长|消费|就业|通胀|物价", s))
    us = bool(re.search("美国|美股|标普500|中美", s) or fed)
    cn = bool(re.search("中国|国内|中美|A股|沪深300", s, re.I))
    # A general macro and risk review has the same two-market scope as 宏观复盘.
    # A bare market quote or an unspecified monetary authority stays with the planner.
    if not (us or cn) and "宏观" in s and market and not re.search("政策|央行|利率|加息|降息", s):
        us = cn = True
    if (
        not (us or cn)
        or not (macro or fed or market)
        or re.search(
            "上次|未来|预测.*多少|是多少|有多少|多少次|多少天|多少年|一个月|这(个)?月|具体利率|政策利率多少",
            s,
        )
        or (cn and re.search("政策|央行|利率|加息|议息|会议|联储", s))
        or (("加息" in s or "降息" in s) and not fed)
        or (
            re.search("历史|过去|以往", s)
            and re.search("衰退|紧缩|软着陆|硬着陆|加息周期|上一次|二次|第一次|最后一次", s)
        )
        or ("降息" in s and re.search("历史|过去|之后|降息后|以往|哪几次", s))
        or re.search(
            "要不要|能不能做|具体预测|肯定|必然|不想|不需要|先不|不能|不用|不谈|不讲|不分析|只要|只讲",
            s,
        )
        or not re.search(
            r"怎么样|如何|怎样|怎么看|现状|目前|现在|最新|讲讲|情况|分析|解读|意味着|风险|机会|"
            r"不同|这次|反例|依据|来源|评估|重点|历史|哪些|下次|下一步|最近|综合|强弱|收紧|"
            r"宽松|为什么|好不好|好[吗了]|强吗|弱吗|加息后|加息之|[吗呢]$|货币政策$|经济$|政策$|"
            r"做什么|衰退|是不是|还是|偏鹰|偏鸽|研判|强不强|会不会|阶段|如何看待|讲解|什么影响|怎么走",
            s.rstrip("？?。"),
        )
    ):
        return None
    if cn and us:
        topic = BOTH
    elif cn:
        topic = ASHARES if market else CN
    elif fed:
        topic = US if macro else FED
    elif re.search("宏观|模型|综合", s) or (macro and re.search("股市|美股|标普500", s)):
        topic = US
    elif market:
        topic = US if macro else MARKET
    else:
        topic = ECON
    view = _view(s)
    if not view and re.search("消费物价|经济增长", s):
        view = "详细"
    return topic + view


def follow(s: str, previous: str) -> str | None:
    original = direct(previous)
    if not original:
        return None
    tag = split(original)
    if not tag:
        return None
    question = s.strip("？?。！!，,")
    if len(question) > 100:
        return None
    if question in {"那中国呢", "那国内呢", "中国呢", "国内呢", "那A股呢", "A股呢"}:
        return ASHARES if "A股" in question else CN
    if question in {"那美国呢", "那美股呢", "美国呢", "美股呢"}:
        return MARKET if "美股" in question else US
    if question in {
        "还有哪些风险",
        "最大的风险是什么",
        "哪些机会",
        "机会有哪些",
        "那机会呢",
        "机会在哪里",
        "风险在哪里",
    }:
        return tag[0] + "机会与风险"
    if question in {
        "为啥",
        "为什么会这样",
        "为什么这么说",
        "说说原因",
        "解释一下",
        "具体讲讲",
        "再说详细一点",
    }:
        return tag[0] + "详细"
    if question in {
        "这次跟过去有什么不一样",
        "这次有什么不一样",
        "这次区别在哪",
        "与过去相比这次有什么不同",
        "和以前比呢",
    }:
        return tag[0] + "这次不同"
    if question in {"那美联储呢", "美联储呢", "那政策呢", "货币政策呢", "为什么加息"} and tag[
        0
    ] not in {ASHARES, CN}:
        return FED
    if question in {"那股市呢", "对股市呢", "对股市有什么影响", "那股市有什么机会和风险"}:
        return tag[0] + "机会与风险"
    if question in {
        "接下来要关注什么",
        "那接下来重点看啥",
        "看什么会改判",
        "什么时候改变判断",
        "什么会改变这个判断",
        "哪些数据会改变你的判断",
    }:
        return tag[0] + "下一步"
    variants = [question]
    if m := _PREF.fullmatch(question):
        variants.append(m[1])
    for view, pattern in _FOLLOW.items():
        if any(
            re.fullmatch("(?:“|「)?(?:" + pattern + ")(?:呢|吗)?(?:”|」)?", x) for x in variants
        ):
            return tag[0] + view
    return None
