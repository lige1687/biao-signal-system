"""Resolve retail RMB fund questions locally. Only exact fund codes go to providers."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .otc_disclosures import REVIEWED


@dataclass(frozen=True)
class Query:
    codes: tuple[str, ...]
    subject: str
    channels: tuple[str, ...]
    amount: float | None
    dca: bool
    refresh: bool
    gap: str = ""
    share: str = ""


CHANNELS = {
    "天天基金": r"天天基金|天天网|天天(?=[、，和跟与呢?]|$)",
    "好买基金": r"好买(?:基金)?",
    "直销": r"直销|基金公司官网|官方商城|官方直[购销]|基金公司自己|基金公司APP|官网",
    "代销": r"代销",
    "支付宝": r"支付宝|蚂蚁(?:基金|财富)",
    "理财通": r"微信|理财通|腾讯",
    "招商银行": r"招行|招商银行",
    "京东金融": r"京东",
    "且慢": r"且慢",
    "蛋卷基金": r"蛋卷|雪球基金",
    "同花顺": r"同花顺|爱基金",
    "银行": (
        r"(?<!招商)银行(?:代销|渠道|APP)|工商银行|建设银行|中国银行|交通银行|"
        r"农业银行|工行|建行|农行|交行|中行"
    ),
    "券商": r"券商|证券公司",
}
_TOPIC = {
    "纳斯达克100": r"纳斯达克(?:100|一百)?|纳指(?:100|一百)?|NASDAQ(?:100)?|NDX",
    "标普500": r"标普(?:500|五百)?|S&P500|SP500",
    "沪深300": r"沪深300",
    "中证500": r"中证500",
    "中证1000": r"中证1000",
    "中证A500": r"中证A500",
    "上证50": r"上证50",
    "创业板": r"创业板指?",
    "恒生科技": r"恒生科技|恒科",
    "恒生指数": r"恒生指数|恒指",
    "科创50": r"科创50",
    "半导体": r"半导体",
    "中证红利": r"中证红利",
    "芯片": r"芯片",
}
_MANAGER = (
    "易方达",
    "南方",
    "华夏",
    "摩根",
    "广发",
    "大成",
    "建信",
    "天弘",
    "华安",
    "嘉实",
    "博时",
    "国泰",
    "富国",
    "汇添富",
    "华泰柏瑞",
    "招商",
    "国联安",
    "工银瑞信",
    "景顺长城",
)
_MONEY = re.compile(r"(?<![\d.])([0-9]+(?:\.[0-9]+)?)(万)?(?:元|块钱?)")
_SHARE = re.compile(r"(?<![A-Z])([ACDEFIYTR])(?=[^A-Z0-9]|$)")
_CODE = re.compile(r"(?<![0-9.])([0-9]{6})(?![0-9.]|万元|元|块)")
_ACTION = re.compile(
    r"限额|限购|不限量|能买多少|买得了多少|买多少|上限|额度|限多少|起购|起投|起点|哪里买|哪[个家]平台|哪[里儿]能买|哪里能定投|渠道|支持定投|暂停申购|开放申购|申购状态|申购费|购买费|手续费|费率|打几折|折扣|定投费|服务费|管理费|托管费|赎回费|能否申购|能申购|能不能买|买得了|能买到|能定投|能投多少"
)
_HISTORY = re.compile(
    r"历史|回测|当时|以前|上周|昨天|明天|下周|去年|上月|[0-9]{4}[-年/.]|[0-9]{1,2}月[0-9]{1,2}[日号]|截至|曾经|近[一二三\d]+[周月年天]"
)
_SKIP = re.compile(
    r"不(?:用|要|必|想)(?:再)?(?:查|看|问|联网|比较)|先别查|别查|仅本地|只看本地|我的持仓|我的账户|我的仓位|账户余额|调仓|换仓|换成|佣金|印花税|买卖点|持有多少天|回本"
)
_OFFER = re.compile(r"场外|基金|申购|代销|直销|定投|限额|限购|支付宝|理财通|好买")
_EXCLUDE = re.compile(
    r"美元|美钞|美汇|港元|港币|现汇|现钞|欧元|英镑|日元|澳元|加元|USD|后端|场内专用|封闭期|REIT|持有期.*养老|养老金"
)
_MAX = 6


def _norm(text):
    text = unicodedata.normalize("NFKC", text or "").upper()
    text = re.sub(r"(?<=\d),(?=\d{3}(?:,|元|块))", "", text)
    # Keep two neighbouring fund codes distinct when pasted from a list.
    text = re.sub(r"(?<=\d)\s+(?=\d)", "、", text)
    return re.sub(r"\s+", "", text)


def _channels(text):
    return tuple(k for k, pattern in CHANNELS.items() if re.search(pattern, text))


def _topics(text):
    return [k for k, pattern in _TOPIC.items() if re.search(pattern, text)]


def _amount(text):
    values = [float(m[1]) * (10000 if m[2] else 1) for m in _MONEY.finditer(text)]
    if not values:
        bare = re.findall(
            r"(?:每次|每笔|单笔|扣款|申购|定投|打算买|每月|每周|每天|买入)([0-9]{1,5}(?:\.[0-9]+)?)(万)?(?![0-9.])",
            text,
        )
        values = [float(v) * (10000 if mult else 1) for v, mult in bare]
    return list(dict.fromkeys(values))


def question(text: str, previous: str | None = None) -> Query | None:
    q, prev = _norm(text), _norm(previous)
    if not q or _SKIP.search(q) or _HISTORY.search(q):
        return None
    explicit = bool(
        _OFFER.search(q) or _CODE.search(q) or _topics(q) or any(m in q for m in _MANAGER)
    )
    prior = bool(
        prev
        and not _HISTORY.search(prev)
        and not _SKIP.search(prev)
        and (_CODE.search(prev) or _topics(prev) or "基金" in prev)
    )
    channels = _channels(q)
    followup = bool(
        prior
        and (
            channels
            or _ACTION.search(q)
            or _amount(q)
            or (re.search("重查|刷新|重新查", q) and _OFFER.search(prev))
        )
    )
    if not (
        _ACTION.search(q)
        or followup
        or (_CODE.search(q) and channels)
        or (("场外" in q or _CODE.search(q)) and re.search("定投|申购|在哪里买|能买", q))
    ):
        return None
    if not (explicit or followup):
        return None
    if ("场内" in q or "ETF" in q) and not re.search(r"联接|场外|天天基金|好买", q):
        return None
    if re.search(r"场外.*(?:比|对比).*场内|场内.*(?:比|对比).*场外", q):
        return None
    if not re.search(
        r"场外|申购|限购|限额|额度|渠道|上限|折扣|起投|日限|起购|支持定投", q
    ) and not (
        channels
        or _CODE.search(q)
        or "基金" in q
        or followup
        or ("费率" in q and any(m in q for m in _MANAGER))
    ):
        return None  # A market-timing question should remain a market question.
    if re.search(r"只(?:买|看|要|查)场内|不(?:看|买|要|查)场外", q):
        return None
    subject = q
    if (
        followup
        and not _CODE.search(q)
        and not _topics(q)
        and not re.search(r"[\u4e00-\u9fff]{2,}(?:混合|成长|债券|指数|联接|货币)", q)
        and not any(m in q.replace("招商银行", "") for m in _MANAGER)
    ):
        subject = prev
    same = subject == prev and followup
    codes = tuple(dict.fromkeys(_CODE.findall(subject)))
    values = _amount(q) or (_amount(prev) if same else [])
    bad = ""
    if (
        len(values) > 1
        or any(not 0 < a <= 1e12 for a in values)
        or re.search(r"[-负]\d+(?:\.\d+)?万?元", q)
        or re.search(r"每[月周年]\D{0,3}\d+.*(?:拆|分成|分[两三四五\d]次)", q)
    ):
        bad = "请明确需要核对的一次申购或单次扣款金额。"
    if re.search("美元|港元|港币|美金|外币|现钞|现汇|USD", q + (prev if same else "")):
        bad = "目前只核人民币场外份额，不能用人民币额度代替外币份额。"
    if re.search("不(?:要|看|查|买|用|走)(?:天天|好买|支付宝|直销|代销|官网)|除了|排除", q):
        bad = "有排除条件，需明确要核对的渠道和份额。"
    if len(_topics(subject)) > 1 and not codes:
        bad = "有多个方向，需按各自的基金代码分别核对。"
    shares = set(_SHARE.findall(q))
    if same and codes and shares and shares != set(_SHARE.findall(prev)):
        bad = "切换份额时需要新份额代码，不能沿用上一只代码。"
    if not shares and same:
        shares = set(_SHARE.findall(prev))
    if len(shares) > 1 and not codes:
        bad = "请给出要比较的各份额代码，避免混用额度。"
    if re.search("后端收费|后端申购", q):
        bad = "当前只核前端收费和免申购费份额，后端收费需另核。"
    if not values and re.search(r"[一二两三四五六七八九十百千万]+(?:元|块)", q):
        bad = "请用数字写明每笔金额，避免误读收费档位。"
    return Query(
        codes,
        subject,
        channels or (_channels(prev) if same else ()),
        values[0] if values else None,
        not re.search("不定投|不做定投|只看申购", q)
        and (
            "定投" in q
            or "扣款" in q
            or (same and "定投" in prev and not re.search(r"单笔申购|普通申购|不定投", q))
        ),
        bool(re.search(r"刷新|再查|重查|重新|实时|刚才|现在|最新", q)),
        bad,
        next(iter(shares)) if len(shares) == 1 else "",
    )


def _simple(name: str) -> str:
    return re.sub(r"\([^)]*\)|人民币|发起式?|ETF|基金|证券投资|型", "", _norm(name)).replace(
        "纳指", "纳斯达克"
    )


def matches_code(query: Query, name: str) -> bool:
    if not query.codes:
        return True
    subject = re.sub(r"(?:招商|广发|华夏)(?:证券|银行)", "", query.subject)
    managers = [m for m in _MANAGER if m in subject]
    topics = _topics(subject)
    return (not topics or any(topic in _simple(name) for topic in topics)) and (
        not managers or any(name.startswith(m) for m in managers)
    )


def eligible(name: str) -> bool:
    n = _norm(name)
    return not (_EXCLUDE.search(n) or ("ETF" in n and "联接" not in n))


def select(query: Query, names: dict[str, str], secondary: dict) -> tuple[list[str], int, str]:
    if query.codes:
        return list(query.codes[:_MAX]), len(query.codes), "按指定代码查人民币场外份额"
    text = query.subject.replace("招商银行", "")
    topics = _topics(text)
    normalized = _simple(text)
    manager = next((m for m in _MANAGER if m in text), "")
    matches = []
    for code, name in names.items():
        if not eligible(name) or ("(后端)" in name):
            continue
        simple = _simple(name)
        if query.share and not re.search(rf"{query.share}(?:类)?$", simple):
            continue
        if not query.share and re.search(r"(?:T|Y|R|H|Z)(?:类)?$", simple):
            continue
        if manager and not name.startswith(manager):
            continue
        if topics:
            topic = topics[0]
            if topic not in simple:
                continue
            if any(
                x in simple and x not in text
                for x in (
                    "增强",
                    "等权",
                    "低波",
                    "红利",
                    "价值",
                    "成长",
                    "杠杆",
                    "反向",
                    "策略",
                    "三年",
                    "两年",
                    "一年",
                    "备兑",
                )
            ):
                continue
            if any(x in text and x not in simple for x in ("增强", "等权", "联接", "低波", "红利")):
                continue
        else:
            base = re.sub(r"(?:混合|债券|股票|指数|货币|联接)?[A-Z]?$", "", simple)
            if not (len(base) >= 4 and base in normalized):
                continue
        # A third-party table can steer attention but can never authorize a quote.
        hints = secondary.get(code, {})
        level = max(
            [
                float(v)
                for v in (hints.get("direct"), hints.get("agency"))
                if v and re.fullmatch("[0-9]{1,9}", v)
            ]
            or [0]
        )
        matches.append((code, simple, level))

    def order(row):
        code, name, level = row
        return (
            code not in REVIEWED,
            -level,
            "联接" not in name,
            not name.endswith(("A", "C")),
            len(name),
            code,
        )

    ranked = sorted(matches, key=order)
    # Compare across managers before filling remaining rows with sister shares.
    first, rest, seen = [], [], set()
    for code, _, _ in ranked:
        brand = names[code][:2]
        (rest if brand in seen else first).append(code)
        seen.add(brand)
    scope = (
        topics[0] if topics else "名称匹配"
    ) + "，优先核对有原公告的份额及不同基金公司，不能据此断言全市场最优"
    return (first + rest)[:_MAX], len(matches), scope
