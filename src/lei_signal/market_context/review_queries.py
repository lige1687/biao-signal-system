"""Recognize explicit, public, research-only market review requests."""

from __future__ import annotations

import re

from . import china_questions as domestic
from . import outlook_questions as outlook

_QUERY = re.compile(
    r"(?:请|帮我)?(?:查(?:一下|看)?|看(?:看)?)?(?:最新)?(?:中美)?"
    r"(经济周期|经济景气|综合领先指标|企业融资成本|(?:宏观|大盘)研究(?:目标|进度|缺口))"
    r"(修订)?(?:(\d{4})(?:年|-)(0?[1-9]|1[0-2])月?)?[？?。]?"
)


def cycle_query(text: str) -> str | None:
    """Only select the explicit, bounded research question, never parse a trade request."""
    match = _QUERY.fullmatch("".join(text.split()))
    if not match:
        return None
    topic, comparison, year, month = match.groups()
    if topic.endswith(("目标", "进度", "缺口")):
        return None if year or comparison else "大盘研究目标"
    if topic == "企业融资成本" and (year or comparison):
        return None
    if comparison and not year:
        return None
    return "经济周期" + (comparison or "") + (f" {year}-{int(month):02d}" if year else "")


# Keep ordinary quotes, open-ended weekly questions and additional requests with
# the existing planner. The allow-list also prevents dropping a second, unrelated ask.
_TOPIC = re.compile(r"大盘|股市|市场情绪|市场复盘|A股|美股|沪深300|标普500|宏观|半导体", re.I)
_AVOID = re.compile(
    r"我的|账户|帐户|个人记录|持有|仓|成本|买|卖|下单|操作|组合|开户|理财|资金|风险承受|建议|调配|交易记录|"
    r"不要|别查|别看|不查|不看|不含|不用|无需|只查行情|查重|分红|申购|选股|基金|费用|费率|实时|(?<!复)盘中|"
    r"保存|写入|删|发送|定时|推送|改动|设置|提醒|前天|昨天|去年|上周|上月|截至|回到|当时能|当时可|"
    r"新闻|消息|日报|周报|一并查|再查|还要查|顺便|[0-9]{4}|[0-9]+[年月日]|过去[一二三四五六七八九十]|"
    r"银行|地产|光伏|机器人|消费股|医药|白酒|有色|新能源|券商|港股|日本股|沪深股通|科创|创业板|纳斯达克"
)
_WORDS = re.compile(
    r"沪深300|标普500|[Aa]股|美股|中美|美国|国内|中国|两地|两个市场|全球|大盘|股市|市场|行业|板块|"
    r"半导体|基本面|复盘|评估|走势|情绪|宏观|景气|经济|周期|环境|气氛|气候|择时|内部|行情|强弱|"
    r"类似|相似|相同|历史|每一次|哪几次|每段|具体时期|时期|阶段|日期|逐段|重合|同时|发生|时候|"
    r"出现|上|之后|以后|后续|后面|后来|之前|过去|接着|如何|怎么样|怎么走|怎样|什么|哪些|怎么|表现|情况|结果|好坏|好不好|关心|当下|"
    r"值得|接下来|最近|近期|最新|现在|当前|这周|这次|今天|本周|下次|下一步|重点|倾向于|"
    r"简版|简报|简短|简要|简洁|简明|精简|摘要|要点|后市|先后|以往|该|最|我想|需要|应该|"
    r"可能|我这个|对不对|哎|呃|目前|可不可以|"
    r"观察|跟踪|注意|关注|更|盯|反例|风险|对照|明细|详细|完整|展开|来源|依据|盘点|"
    r"请|帮我|想知道|我们|想看|看看|一下|雷系统|综合|做个|给我|分别|对比|一起|总体|分析|"
    r"还有|以及|然后|可以|有没有|到底|大概|[的看查讲说有无在这那样种也都跟和与或及了是吗呢啊时后再要把先各来会下呀得吧给应能]|"
    r"[，。,、？！!？?：:；;“”‘’（）()\-/]+",
    re.I,
)

# These are views of the already selected periods. Never broaden a case request to
# another group just to find an example with a loss.
_CASE_END = (
    r"(?:(?:只看|看看|看|有|有没有|有哪些|有什么|给我看|说说)?反例(?:呢|吗)?"
    r"|(?:看看|看|只看)?(?:最差|最坏|跌得最深)(?:的)?那次(?:呢|怎么样)?"
    r"|这次(?:跟|和)最差那次(?:差在哪|有什么不同|有什么区别|哪里不一样))"
)
_CASE = re.compile(
    r"(?:请|帮我)?(?:看看|看|只看)?(?P<region>中美|中国|国内|美国|A股|美股|沪深300|标普500)?"
    r"(?P<topic>大盘(?:复盘)?情绪|市场情绪|情绪|大盘|宏观|半导体(?:复盘)?基本面|半导体(?:行情)?)?"
    r"(?:复盘)?[，,、。]?(?:的|历史)?" + _CASE_END + r"[。!！?？]*",
    re.I,
)


def _case_query(s: str) -> str | None:
    m = _CASE.fullmatch(s)
    if not m or not (m["region"] or m["topic"]):
        return None
    topic, region = m["topic"] or "", (m["region"] or "").upper()
    if not topic and region not in {"A股", "美股", "沪深300", "标普500"}:
        return None
    if topic == "情绪" and not region:
        return None
    market = (
        "A股"
        if region in {"A股", "中国", "国内", "沪深300"}
        else ("美股" if region in {"美股", "美国", "标普500"} else "中美")
    )
    if "半导体" in topic:
        return market + "半导体复盘" + ("基本面反例" if "基本面" in topic else "反例")
    if "宏观" in topic:
        return market + "宏观复盘反例"
    return market + "大盘复盘" + ("情绪反例" if "情绪" in topic else "反例")


def review_query(text: str) -> str | None:
    """Restrict automatic routing to a single, explicitly requested public review."""
    s = "".join(text.split())
    if not s or len(s) > 140 or _AVOID.search(s):
        return None
    if cases := _case_query(s):
        return cases
    # A two-part question about today's economy and subsequent market behaviour
    # needs both the current assessment and the history, even if it contains 股市.
    if (
        "复盘" not in s
        and re.search(r"(?:美国|中国|中美|国内)(?:的)?经济", s)
        and outlook.direct(s)
    ):
        return None
    if (
        not _TOPIC.search(s)
        or _WORDS.sub("", s)
        or not re.search(
            r"复盘|评估|盘点|相似|历史|类似|重点观察|关注什么|内部.*基本面|(?:大盘|股市|宏观).*情绪|"
            r"(?:A股|美股|沪深300|标普500|半导体).*情绪|(?:宏观|大盘|半导体).*简报",
            s,
            re.I,
        )
    ):
        return None
    cn = bool(re.search("A股|沪深300|国内|中国", s, re.I))
    us = bool(re.search("美股|标普500|美国", s, re.I))
    market = "中美" if (cn == us or "中美" in s) else "A股" if cn else "美股"
    mode = "大盘复盘"
    if "半导体" in s and not re.search("大盘|宏观|股市", s):
        mode = "半导体复盘"
    elif "宏观" in s and not re.search("大盘|情绪|股市|半导体", s):
        mode = "宏观复盘"
    if "来源" in s or "依据" in s:
        extra = "来源"
    elif re.search("逐段|每一次|哪几次|历史日期|每段|具体时期", s):
        extra = "逐段"
    elif re.search("详细|明细|展开|完整", s):
        extra = "明细"
    elif re.search("简版|简报|简短|简要|简洁|简明|精简|摘要|要点", s):
        extra = "简版"
    elif re.search("历史|相似|类似|反例", s) and not re.search(
        "这次|关注什么|观察|怎么[样看]|最近|本周|今天", s
    ):
        extra = "历史"
    else:
        extra = ""
    return market + mode + extra


def research_key(text: str, previous: str | None = None) -> str | None:
    """No inherited private scope, as-of time, or unrestricted follow-up arguments."""
    s = "".join(text.split())
    if local := domestic.research(text, previous):
        return local
    safe = not _AVOID.search(s)
    key = cycle_query(text) or review_query(text) or (outlook.direct(s) if safe else None)
    if key or not previous:
        return key
    prev = review_query(previous)
    if safe and not prev and not _AVOID.search(previous):
        inherited = outlook.follow(s, "".join(previous.split()))
        if inherited:
            return inherited
    follow = "".join(text.split()).strip("？?。！!")
    if not prev:
        return None
    topic = prev[: prev.index("复盘") + 2]
    if re.fullmatch(_CASE_END, follow):
        if prev.endswith("反例"):
            return prev
        if "大盘" in topic and "情绪" in previous and not re.search("宏观|景气|半导体", previous):
            return topic + "情绪反例"
        if "半导体" in topic and "基本面" in previous and "行情" not in previous:
            return topic + "基本面反例"
        return topic + "反例"
    if follow in {"只看情绪反例", "情绪反例", "情绪反例呢"} and "大盘" in topic:
        return topic + "情绪反例"
    if follow in {"只看基本面反例", "基本面反例", "基本面反例呢"} and "半导体" in topic:
        return topic + "基本面反例"
    if follow in {
        "逐段",
        "逐段看",
        "展开",
        "看明细",
        "具体时期",
        "哪几次",
        "看历史",
        "来源",
        "依据",
        "看来源",
    }:
        return review_query(topic + follow.rstrip("呢"))
    if follow in {"那宏观呢", "宏观呢", "那经济呢", "宏观情况呢"}:
        return review_query(re.split("大盘|宏观|半导体", topic)[0] + "宏观复盘")
    if follow in {"这次看什么", "这次先观察什么", "重点看什么", "下一步看什么"}:
        return topic
    if follow in {"简版", "精简", "要点", "说重点", "只看重点", "简短点", "简要说说"}:
        return topic + "简版"
    if follow in {"还有哪些缺口", "有哪些缺口", "研究目标", "研究进度", "还要补什么"}:
        return "大盘研究目标"
    if follow in {"那半导体呢", "半导体呢", "那行业呢"}:
        return review_query(re.split("大盘|宏观|半导体", topic)[0] + "半导体复盘")
    if safe and "宏观复盘" in topic:
        expanded = (
            outlook.CN
            if topic.startswith("A股")
            else outlook.US
            if topic.startswith("美股")
            else outlook.BOTH
        )
        return outlook.follow(s, expanded)
    return None


def research_lookup(text: str, *, surface: str = "research") -> dict:
    key = research_key(text)
    if not key or surface != "research":
        raise ValueError("请单独查询中美大盘复盘、半导体复盘或经济周期。只提供主动研究。")
    if domestic.parts(key):
        from .china_review import review

        return review(key, surface=surface)
    if outlook.split(key):
        from .economic_outlook import outlook_review

        return outlook_review(key, surface=surface)
    if "复盘" in key:
        from .market_review import market_review

        return market_review(key, surface=surface)
    from .cycle_observation import read_cycle

    return read_cycle(key, surface=surface)


def collected_research(question: str, key: str) -> dict:
    """Match the read-only composition schema, keeping study material out of public facts."""
    facts = research_lookup(key)
    if not facts.get("research_use_only"):
        raise ValueError("复盘材料用途不明，暂不采用。")
    status = facts["status"]
    gaps = list(facts.get("暂缺或过期", []))
    if status != "available" and not gaps:
        gaps.append(facts.get("说明", "所问月份缺少一个或两个市场的原始记录。"))
    refs = [
        x
        for x in [facts.get("来源"), facts.get("方法和日历"), *facts.get("sources", [])]
        if isinstance(x, str) and x.startswith("https://")
    ]
    record = {
        "tool": "macro-sentiment-context",
        "args": {"query": key},
        "status": status,
        "facts": facts,
        "as_of": {
            k: facts[k] for k in ("核对日", "收盘日", "发布版本月", "本地核对日") if k in facts
        },
        "sources": refs,
        "limitations": [facts["用途"], *gaps],
    }
    return {
        "question": question,
        "status": "complete" if status == "available" else "partial",
        "evidence": [],
        "research_use_only": True,
        "distinct_calls": 1,
        "research_evidence": [record],
        "open_needs": [{"text": question, "status": "partial", "reason": g} for g in gaps],
        "next": (
            "先讲清结论、相反证据与下一次核实条件。组合准确率必须列同批分母和基准。"
            "各自过半和同一家同时满足分开说。股市与报表日期分开，不据此调整账户。"
            if domestic.parts(key)
            else "先用一两句讲明经济、政策对市场的含义，再讲机会、风险和改变判断的条件。"
            "标明日期，利率决定与预测分开。历史保留轮数、反例和回撤，不能当成下次概率。仅供主动研究。"
            if outlook.split(key)
            else "只供主动复盘。先说变化和反证，再列历史次数和跟踪条件。不能据此买卖。"
        ),
    }
