"""Resolve a bounded question to a registered public study. No records or quotes read here."""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[3]
CONFIG = "configs/research-followup.v1.json"
REVIEW = "旧研究查重"
_REVIEW = re.compile(
    r"(?:看看|查一下|帮我看下)?(?:这轮|这次|本轮)?(?:旧研究查重|(?:有)?哪些(?:旧题|研究|研究题目)"
    r"(?:已经有(?:结果|报告)了?|已经做过了?|不用重做|不必重做|不需要重做|先核对)|研究先核对哪些)[?。!]*"
)
# Only an unambiguous, named reference can carry across turns. Market and personal
# questions must still go to their own providers with their own symbol and date.
_RESUME = re.compile(
    r"^(?:换股公告|换股原文|换股来源|公告|原文|出处|来源|进展|进度|还[剩差缺要有]|缺口|到哪|结果|出来|什么时候|那|这|它|该|刚才|上次|之前|原来|接着|后[来面续]|再|目前|现在|还有|已经|"
    r"(?:第|满)?\d{1,3}(?:个交易日|个交易天|日|天)|首日|下一步|到期|有结果|"
    r"能否|能用|可不可以|能不能|可以用|获批|批准|助手|看板|有反例|够不够|怎么核|要等)"
)
_FOCUS = re.compile(
    r"进展|到哪|还[剩差缺]|缺口|材料|知道|出来|什么时候|到期|走满|几天|(?:日|天).{0,4}(?:结果|到|满|过)|检验|等待|多久|核|结论|反例|"
    r"来源|公告|出处|原文|证据|样本|结果|接着|哪步|进度|条件|改判|提醒|日常|准[不确]|批准|获批|许可|买卖|"
    r"能用|看板|继续|接下来|首日|后[来续]|多少|怎么样|情况|日期|收盘|记录|成绩|下[一回次]"
)
_FOREIGN = re.compile(
    r"买入|加仓|减仓|买不买|卖不卖|[能可以该要想]买|[能可以该要想]卖|操作建议|"
    r"哪[几一]?[个项].{0,4}亮|今天.{0,4}亮灯|(?:新|上[一个]?|旧|下[一个]?|最新)版|"
    r"(?:个?月|周|年)前的|截至.{0,10}[年月日./-]|当时.{0,8}(?:成绩|进展|结果)|"
    r"[0-9]{6}|持仓|我[的在].{0,3}基金|费率|基金|账户|下单|帮我买|帮我卖|调仓到|"
    r"上次关注|关注的|我盯|盯的|帮我盯|取消关注|发给|订阅|设置提醒|定时|"
    r"当时.{0,8}(?:知道|看|公开|获批|批准|许可|能用|可用)|已知的|截至.{0,12}(?:知道|当时|许可)|"
    r"过往许可|原文全文|所有报告|相关报告|查目录|更正记录|"
    r"(?:(?:今日|今天|昨天|最新).{0,4}(?:收盘价|净值|涨了|涨跌|报价))"
)
_REJECT = re.compile(r"别查|不查|不看|不要(?:再)?[看查]|不问|先不|不谈|排除|除了|不用查|换个问题")
_VERSION = re.compile(r"(?<![a-z0-9])v[0-9]+(?:\.[0-9]+)*|第[一二三四五六七八九十0-9]+版", re.I)
_DATE = re.compile(r"(?:(\d{4})[年./-])?(\d{1,2})(?:月|[./-])(\d{1,2})(?:日|号)?")
_NEW_SUBJECT = re.compile(
    r"美股|国内|上证|科创|纳指|纳斯达克|标普|沪深|中证|行业|港股|创业板|银行|美元|黄金|日经|[a-z]{2,}",
    re.I,
)
# The explicitly named project queue has no connection to a person's saved watches.
_QUEUE = re.compile(
    r"(?:看看|查下|看下|查一下|接着看)?(?:这轮|本轮|这次|这周|本周|周)(?:周?复盘|研究)"
    r"(?:的)?(?:三项|四项|几项|3项|4项)?(?:核对|研究|待办)?[,、]?"
    r"(?:还有(?:哪些|什么)(?:没有|没|未)核完|哪些(?:还在|还要|要)?等资料|"
    r"进[度展](?:怎么样了?|如何|到哪了|呢)?|到哪一步了|还缺什么)[?。.！!]*"
)
_LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}")


def _fold(text):
    return "".join(unicodedata.normalize("NFKC", text).lower().split())


def _uniq(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("接续资料有重复字段。")
    return row


@lru_cache(maxsize=4)
def _topics(path, version):
    config = json.loads(path.read_bytes(), object_pairs_hook=_uniq)
    if config["schema"] != 1 or not isinstance(config["topics"], list):
        raise ValueError("接续范围的格式待核。")
    found = {}
    for row in config["topics"]:
        label = row["label"]
        groups = row["subjects"]
        if (
            not isinstance(label, str)
            or not 2 <= len(label) <= 80
            or label != label.strip()
            or label in found
            or not isinstance(groups, list)
            or not groups
            or not all(
                isinstance(g, list)
                and g
                and all(isinstance(w, str) and 2 <= len(_fold(w)) <= 80 for w in g)
                for g in groups
            )
            or not re.fullmatch(r"docs/experiments/[a-zA-Z0-9_-]+\.md", row["report"])
            or not re.fullmatch(r"[0-9a-f]{64}", row["report_sha256"])
            or not row["heading"].strip()
            or row["reader"] not in ("release", "observations", "event")
            or not isinstance(row.get("horizons", []), list)
            or any(type(n) is not int or n <= 0 for n in row.get("horizons", []))
            or not isinstance(row.get("exclude_subjects", []), list)
            or not all(isinstance(t, str) and t.strip() for t in row.get("exclude_subjects", []))
            or date.fromisoformat(row["observed_through"]).isoformat() != row["observed_through"]
        ):
            raise ValueError("研究题目和对应的资料需复核。")
        if row["reader"] == "release":
            ref = row["release"]
            if not all(_LABEL.fullmatch(ref[k]) for k in ("id", "version")):
                raise ValueError("研究项目和版本不完整。")
            if ref.get("signal_date"):
                date.fromisoformat(ref["signal_date"])
        if row["reader"] == "observations" and (
            set(row["signals"]) != {"CN", "US"}
            or any(type(n) is not int or n < 1 for n in row["signals"].values())
        ):
            raise ValueError("接续记录缺少两地明确的指标数量。")
        if row["reader"] == "event":
            at = datetime.fromisoformat(row["event"]["earliest_at"])
            if at.utcoffset() is None or not row["event"]["next_cn"].strip():
                raise ValueError("资料最早可核时间需带时区。")
        found[label] = row
    return found


def topics(root=ROOT):
    p = Path(root) / CONFIG
    st = p.stat()
    if (
        st.st_size > 128_000
        or p.is_symlink()
        or not p.resolve().is_relative_to(Path(root).resolve())
    ):
        raise ValueError("接续范围需重新核对。")
    return _topics(p, (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size))


def _contains(term, words):
    for w in map(_fold, words):
        left = r"(?<![0-9])" if w[0].isdigit() else ""
        right = r"(?![0-9])" if w[-1].isdigit() else ""
        if w in {"纳斯达克100", "纳指100", "纳指一百", "纳斯达克一百", "科创50", "科创五十"}:
            right = r"(?![0-9a-z]|等权|科技|增强|生物|杠杆|医疗|金融|次世代|互联网|精选|成长|价值|半导体|创新)"
        if w.isascii() and w.isalpha():
            left, right = r"(?<![a-z0-9])", r"(?![a-z0-9])"
        if w == "纳指":
            # A qualified sub-index or a different number is not the shorthand.
            right = r"(?=换|年度|调|成分|新名单|的?名单|的?(?:换股|调样)|[、,和与跟]|$)"
        if re.search(left + re.escape(w) + right, term):
            return True
    return False


def _hits(text, table):
    term = _fold(text)
    return [row for row in table.values() if all(_contains(term, g) for g in row["subjects"])]


def _compatible(text, row):
    if any(_fold(s) in text for s in row.get("exclude_subjects", [])):
        return False
    ref = row.get("release", {})
    # Calendar dates and observation horizons are distinct. Slash-separated
    # lengths such as 20/60 days must not be parsed as a month/day.
    text = re.sub(
        r"(?<![0-9])(\d{1,3})/(\d{1,3})(?=(?:个交易)?[天日])",
        lambda m: f"{m[1]}天和{m[2]}" if int(m[1]) > 12 else m[0],
        text,
    )
    years = {row["observed_through"][:4]}
    if ref.get("signal_date"):
        years.add(ref["signal_date"][:4])
    if event := row.get("event"):
        years.add(event["earliest_at"][:4])
        close = datetime.fromisoformat(event["earliest_at"])
        allowed = {date.fromisoformat(row["observed_through"]), close.date(),
                   close.astimezone(ZoneInfo("Asia/Shanghai")).date()}
        if event.get("announced_on"):
            allowed.add(date.fromisoformat(event["announced_on"]))
        # Do not answer for one benchmark when the user named another
        # security, a personal allocation, or an unsupported averaging window.
        if re.search(
            r"沪深|中证[0-9一二三五]|上证(?:50|180|指数)|深证|标普|道指|恒生|创业板|北证|罗素|日经|富时|"
            r"科创(?:100|200|综)|半年线|年线|月线|季线|周线|万元|[0-9]元|盈亏|收益|赚|亏|账户|持有|"
            r"(?<!\d)\d{4}[./-]\d{1,2}[./-]\d{3,}|(?<!\d)\d{1,2}月\d{3,}[号日]",
            text,
        ) or any(word not in {"ndx", "ma"} for word in re.findall("[a-z]+", text)):
            return False
        if any(int(n) not in row.get("horizons", []) for n in re.findall(r"ma(\d+)", text)):
            return False
        # No relative reference to a previous rebalance or unrelated index.
        if re.search(r"去年|前年|明年|上(?:星期|周|个月|月|一季|季度|半年|回|一次)|前一次|下次|下一次|下一轮|[一二三四]季度|第[二三四五六七八九十2-9]天", text):
            return False
        for y, month, day in _DATE.findall(text):
            if not any((not y or int(y) == dt.year) and (int(month), int(day)) == (dt.month, dt.day)
                       for dt in allowed):
                return False
        months = {dt.month for dt in allowed if dt in (close.date(), date.fromisoformat(row["observed_through"]))}
        if any(int(m) not in months for m in re.findall(r"(?<![0-9])([0-9]{1,2})月", _DATE.sub("", text))):
            return False
    if set(re.findall(r"(?<![0-9])([12][0-9]{3})年", text)) - years:
        return False
    undated = _DATE.sub("", text)
    if any(
        int(n) not in row.get("horizons", [])
        for n in re.findall(r"(\d+)(?:个交易)?[天日]", undated)
    ):
        return False
    for version in _VERSION.findall(text):
        if version != ref.get("version") and not (
            version == "第一版" and ref.get("version") == "v1"
        ):
            return False
    if signal := ref.get("signal_date"):
        day = date.fromisoformat(signal)
        for y, m, d in _DATE.findall(text):
            if (y and int(y) != day.year) or (int(m), int(d)) != (day.month, day.day):
                return False
    return True


def resolve_topic(part, question, previous=None, *, root=ROOT):
    """No implicit 'latest version', no identity from text supplied only by the assistant."""
    term = _fold(part)
    if not term or len(term) > 600 or _REJECT.search(term) or _FOREIGN.search(term):
        return None
    try:
        table = topics(root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    direct = _hits(term, table)
    context = term
    if not direct:
        if not _RESUME.search(term) or not _FOCUS.search(term) or _NEW_SUBJECT.search(term):
            return None
        prefix = question.partition(part)[0] if part in question else question
        # A new title or explicit subject ALWAYS takes precedence over an earlier question.
        context = _fold(prefix)
        direct = _hits(context, table)
        if not direct and previous and not context.strip("，。！？,?!；;"):
            context = _fold(previous)
            direct = _hits(context, table)
        if _REJECT.search(context) or _FOREIGN.search(context):
            return None
    if len(direct) != 1 or not _compatible(context + "，" + term, direct[0]):
        return None
    return direct[0]["label"]


def scenarios(part, question, previous=None):
    from .research_origins import origin_question

    term = _fold(part)
    if name := origin_question(part):
        if name != "换股公告来源" or "科创" in term:
            return [dict(query=name, research_scope="followup")]
        # Once two different reconstitutions are tracked, a bare request for
        # the announcement must not default to the oldest report.
        if key := resolve_topic(part, question, previous):
            if topics()[key]["reader"] == "event":
                return [dict(query=key, research_scope="followup")]
        return []
    if _REVIEW.fullmatch(term):
        return [dict(query=REVIEW, research_scope="followup")]
    if _QUEUE.fullmatch(term):
        try:
            table = topics()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return []
        if re.search(r"(?:三|3)项", term):
            table = {key: row for key, row in table.items() if row.get("early_group") is True}
            if len(table) != 3:
                return []
        if re.search(r"(?:四|4)项", term) and len(table) != 4:
            return []
        # Respect the question gateway's read limit. A longer queue must be narrowed.
        return (
            [dict(query=name, research_scope="followup") for name in table]
            if len(table) <= 12
            else []
        )
    if key := resolve_topic(part, question, previous):
        return [dict(query=key, research_scope="followup")]
    # Never choose amongst ambiguous versions or carry multiple prior subjects.
    # A single clause may explicitly ask for independent progress on named topics.
    if (
        not re.search(r"分别|各自|逐一|逐个|对比|比较|对照", term)
        or len(term) > 600
        or _REJECT.search(term)
        or _FOREIGN.search(term)
    ):
        return []
    try:
        found = _hits(term, topics())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []
    if len(found) < 2 or not all(_compatible(term, row) for row in found):
        return []
    parts = re.split("、|,|和|以及|跟|与", term)
    if all(row["reader"] == "event" for row in found):
        # “科创50和纳指100换股分别怎样” supplies a single verb for both.
        named = [row["label"] for clause in parts for row in found
                 if _contains(clause, row["subjects"][0])]
        if len(named) == len(set(named)) == len(found):
            return [dict(query=name, research_scope="followup") for name in named]
    by_part = [_hits(clause, {row["label"]: row for row in found}) for clause in parts]
    if any(len(result) > 1 for result in by_part):
        return []
    names = dict.fromkeys(result[0]["label"] for result in by_part if result)
    if len(names) != len(found):
        return []
    return [dict(query=name, research_scope="followup") for name in names]
