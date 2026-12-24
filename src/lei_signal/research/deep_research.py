"""Local research continuation for the two AI command lines. Never sends a question.

No app session, credentials, socket, scheduled work, investment rule, or external lookup.
Only bind a web report to a particular job after a controller verified that exact version.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from . import notebook_index as catalog

BUSY = "谷歌提示服务器繁忙，尚未启动，保留原题"
REFUSAL = "谷歌未给计划，研究没有启动，勿重复提交"
BOUNDS = "本机上次核对的结果，实时进展须看原会话。报告和原件分开核。"
TOPIC = re.compile(
    r"深[度入]研究|深研|(?<![a-z])dr(?![a-z]|股票|股价|除权)|deep\s*research|谷歌研究|gemini|(?:研究|谷歌|宏观)笔记本|宏观模型|notebook(?:lm)?|论文|学术|文献|原表|研究(进度|报告|方法|问题)|复验|查重|原会话|旧题|收取报告|取回报告",
    re.I,
)
FOLLOW = re.compile(
    r"到哪|还有什么|结果呢|后来呢|进展|进度|完成|接着|接续|继续|同题|上次|之前|原题|那篇|那份|那题|原文呢|取回|拿回|出结果|收到了|收回来|什么情况|拿到了|拒答|重发|归本|存入|研究完|有没有新"
)
ALL = re.compile(
    r"(?:哪几|哪些|几个|几项|几题|全部|所有|全流程|总览|链路|几份|整体|打通|拒答|拒绝回答|拒绝作答|问法|服务器繁忙|负载上限)"
    r"|^(?:谷歌|gemini|google)?(?:dr|深度研究|深研)"
    r"[的研究报告取回件最近新目前现在情况怎么样进展度状态呢结果到哪如何了吗有没收来出拿呢]*$",
    re.I,
)
FOLLOW_WORDS = re.compile(
    r"(?:上次|之前|这个|同题|原题|原文|回复|研究|报告|怎么样|进度|进展|结果|继续|接着|接续|打通|"
    r"完成|如何|状态|帮我|dr|深度研究|[那这篇份项个呢题的有新出拿取到了回还没吗看再查 ?？，。])",
    re.I,
)
SENSITIVE = re.compile(
    r"[/\\@<>\x00-\x1F]|(?:https?|file):|secret|token|password|gmail|cookie|Bearer |[\d]{9,}", re.I
)
FAILURES = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    RuntimeError,
    AttributeError,
    OverflowError,
    RecursionError,
    IndexError,
)


def _version(folder: Path, digest: str, item=None):
    from .gemini_receipt import checked_book, read_one

    data = read_one(digest, folder)
    if (
        item is not None
        and item["stage"] == "book_verified"
        and not checked_book(item.get("book_readback"), digest, data)
    ):
        raise ValueError
    title = data["title"]
    if SENSITIVE.search(title):
        raise ValueError
    return dict(
        title=title,
        chars=len(data["body"]),
        tables=len(data["tables"]),
        references=len(data["used"]),
    )


def check_bound_receipt(item: dict, folder: Path):
    """The title and receipt hash are both pinned in the previously verified job record."""
    try:
        version = _version(folder, item["receipt_sha256"], item)
        if version["title"] == item["receipt_title"]:
            return version
    except FAILURES:
        pass
    return None


def _past_receipts(text, folder):
    # Only look up historical material by an explicit title or exact company/period.
    title = re.search(r"《([^《》]{4,160})》", text)
    name = title[1] if title else None
    if not name:
        # Never search using the user's entire input or expose unrelated titles.
        # Aliases help find already-reviewed papers under a different displayed title.
        if re.search(r"美光|(?<![a-z])micron(?![a-z])", text, re.I):
            name = "美光科技"
        elif re.search("市场宽度应用解析|股市预测与组合择时实证研究", text):
            name = "大盘择时与股权溢价预测"
    if not name or not folder.is_dir() or folder.resolve() != folder:
        return [], False
    years = set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", text))
    out = []
    unreadable = False
    for f in folder.glob("*.json"):
        try:
            saved = _version(folder, f.stem)
            if (name == saved["title"] if title else name in saved["title"]) and (
                not years or any(y in saved["title"] for y in years)
            ):
                out.append(saved)
        except FAILURES:
            unreadable = True
    return out[:3], unreadable or len(out) > 3


def _label(x):
    return isinstance(x, str) and 1 < len(x) <= 160 and not SENSITIVE.search(x)


def _next(jobs):
    if any("待核，勿重投" in r["stage"] or "不明" in r["stage"] for r in jobs):
        return "先核记录和原成稿版本。记录有问题时不要再发。"
    if len(jobs) == 1:
        stage = jobs[0]["stage"]
        if stage == BUSY:
            return "服务器繁忙。保留原会话，先做本地核查。不能归因为题目表述。"
        if stage == REFUSAL:
            return "未生成计划。先按公开原件核查缺口，不重投，不把拒答写成仍在等待。"
        if "额度或并发受限" in stage:
            return "保留原题，等可用额度恢复。不能换账号、降低档位或额外付费。"
        if "研究中断" in stage or "需核原会话" in stage:
            return "回原会话查是否有完整正文和采用来源。状态未明时不重发。"
        if "等待核对" in stage:
            return "先审原计划，核对题意和数据范围。未确认启动。"
        if "已入本" in stage:
            return "复用已核同版。核原表和反例后再评价是否有新增。"
        if "成稿已读" in stage:
            return "按已收版本核查原件和私密目标本，归本后重新打开核对。"
    if len(jobs) > 1 and any(r["stage"] == REFUSAL for r in jobs):
        return "未作答的题没有启动，不重发，不猜拒答原因。其余按各自的原会话核实，不合并重投。"
    if jobs:
        return "沿各自原会话核实。网页没有成稿时，先用已核原件和本机比较，不重发。"
    return "先查同题原记录和原件。若仍有缺口，只把一项具体公开问题交给深度研究。"


def context(request, *, preflight=False):
    """Return separate, dated *provenance*, never a trading fact or a new submission."""
    if not isinstance(request, dict) or "known_at" in request:
        return None
    raw = request.get("question")
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 8192:
        return None
    q = unicodedata.normalize("NFKC", raw.strip())
    previous = request.get("previous_question")
    previous = previous if isinstance(previous, str) and len(previous) <= 8192 else ""
    follow = bool(FOLLOW.search(q))
    if re.search(
        r"(?i)企业资源计划|企业软件|erp.{0,3}软件|进销存|软件开发|网页宽度|屏幕宽度|屏宽|(?:图片|照片|表格|列|页面)宽度",
        q,
    ):
        return None
    if not (
        preflight
        or TOPIC.search(q)
        or (
            re.search("研究|复核|验证|原件|原文|以往|案例|接续|旧报告|之前|上次", q)
            and re.search(
                "宽度|股债|ERP|盈利预期|盈利修订|科技盈利|定投|科创50|多周期波动|波动预测|风险预警",
                q,
                re.I,
            )
        )
        or (follow and TOPIC.search(previous))
    ):
        return None
    try:
        academic = bool(re.search("论文|学术|文献|原表|方法|复验|复现|原始资料", q))
        query = catalog.search(q, papers=academic)
        # Only inherit the previous object on a genuine follow-up. Do not merge a new topic.
        if (
            follow
            and not query.get("prior_work")
            and previous
            and len(q) <= 40
            and not re.search(r"美光|《|\d{4}|[股债]|(?:Corsi|纳指|标普|黄金|原油)", q, re.I)
            and not FOLLOW_WORDS.sub("", q)
        ):
            query = catalog.search(previous, papers=academic)
        general = ALL.search(re.sub(r"[\s，。、？?!！]+", "", q))
        if (
            not query.get("prior_work")
            and general
            and re.search(
                "深[度入]研究|深研|(?<![a-z])dr(?![a-z])|deep research|谷歌研究|gemini", q, re.I
            )
            and not preflight
            and not re.search("美光|《|\d{4}|公司", q)
        ):
            query = catalog.search(q, overview=True)
        jobs = [
            {k: r[k] for k in ("topic", "stage", "checked", "saved") if k in r}
            for r in query.get("prior_work", [])
        ]
        notes = [
            dict(title=it["source"], checked=it["checked"])
            for it in query.get("matches", [])
            if it.get("refs") and _label(it["source"])
        ]
        studies = query.get("local_studies", [])
        old, error = (
            _past_receipts(q, catalog.BASE / "gemini-receipts") if not preflight else ([], False)
        )
        old = [it for it in old if not any(it == r.get("saved") for r in jobs)]
        checks = query.get("paper_review", {}).get("checks", [])
        if preflight and not (jobs or notes or studies or checks):
            return None
        out = dict(
            scope=BOUNDS,
            tasks=jobs,
            local_studies=studies,
            verified_notes=notes,
            next=_next(jobs),
            automatic_callback=False,
        )
        if old:
            out["saved_candidates"] = old
            if not jobs:
                out["next"] = "本机旧稿只供核查。先核题名、时期和原文。新题完成和归本需另核。"
        if (
            error
            or query.get("library_warning")
            or query.get("unresolved")
            or "不可读" in query.get("state", "")
        ):
            out["warning"] = "有资料未核全，先查原记录。不能据此重投。"
        if checks or re.search("拒答|拒绝回答|拒绝作答|怎么问|提问|问法|发送前", q):
            out["question_review"] = catalog.question_review(checks, jobs)
        if checks:
            out["paper_checks"] = [
                {k: r[k] for k in ("label", "ask", "compare")} for r in checks[:4]
            ]
        return out
    except FAILURES:
        return dict(
            scope=BOUNDS,
            tasks=[],
            warning="本机记录暂时无法核对，勿重投。",
            automatic_callback=False,
        )


def enrich(result, request, *, preflight=False):
    """Only CLI output gains context. Never change original scope, evidence, approval or verdict."""
    if isinstance(result, dict):
        info = context(request, preflight=preflight)
        if info:
            result["research_context"] = info
    return result


def show(info):
    if not info:
        return
    print("  谷歌深度研究与笔记本。" + info["scope"])
    for row in info.get("tasks", []):
        print("    ", row.get("topic", ""), row.get("checked", ""), row["stage"])
    for r in info.get("local_studies", []):
        print("    已有研究", r["title"])
    for r in info.get("verified_notes", []):
        print("    笔记本已核出处", r["title"])
    if info.get("question_review"):
        print("   ", info["question_review"])
    if info.get("warning"):
        print("   ", info["warning"])
    if info.get("next"):
        print("   ", info["next"])
