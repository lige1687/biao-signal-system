"""后端输出与实验报告大白话自动安检门禁（plain_language_guard）。

把前端 `web/src/components/plainLanguageGuard.test.mjs` 的硬拦截机制扩展到：
1. `strategy_lab` 面向用户打印的文字、结论与表头；
2. `docs/experiments/` 新产出的实验报告正文与一句话结论。

原则：代码内部变量名可以留给程序用，但凡是展示给用户看的话，禁用金融黑话、英文缩写和自己编的字母数字代号。
"""
from __future__ import annotations

from pathlib import Path
import re


# 面向用户零出现的金融黑话、英文缩写与自造速记词 -> 建议大白话替代表
BANNED_JARGON_REWRITES: dict[str, str] = {
    # AGENTS.md 原有高频黑话
    "免疫": "没受影响",
    "走阔": "利差变大/借钱变贵",
    "传染": "一起跟着跌",
    "双低出清": "长短线都跌透",
    "存量出清": "融资盘降到位",
    "存量偏重": "融资盘偏重",
    "高赔率": "股票偏便宜",
    "无赔率垫": "股票不算便宜",
    "弱势底座": "大势偏弱",
    "多头底座": "大势向上",
    "牛市底座": "大势向上",
    "Contango": "恐慌回落恢复正常",
    "Vol Crush": "恐慌快速回落",
    "Washout": "大跌洗透",
    "W3范式": "按触发当天收盘价往后算",
    "W3 范式": "按触发当天收盘价往后算",
    "底峰锁仓": "底下便宜买的还没跑",
    "浮筹洗干": "想卖的差不多卖光了",
    "错配老仓": "买歪了的老持仓",
    # 近期新增的高发量化缩写与自造词
    "正交": "互相不重复/涨跌不同步",
    "闸门": "大盘弱时自动降仓开关",
    "进攻腿": "波段进攻那部分钱",
    "底仓腿": "稳健底仓那部分钱",
    "卫星腿": "波段进攻那部分钱",
    "多腿": "几块资金搭配",
    "各腿": "几块资金各自",
    "单腿": "单独一块资金",
    "三腿": "三块资金",
    "袖套": "独立模拟账户",
    "卡玛": "赚亏性价比",
    "Calmar": "赚亏性价比",
    "夏普": "每担一份波动多赚多少",
    "Sharpe": "每担一份波动多赚多少",
    "CAGR": "每年平均复利",
    "MDD": "历史最惨回撤",
    "Rank IC": "挑出来的品种后来涨得更靠前的把握度",
    "RankIC": "挑出来的品种后来涨得更靠前的把握度",
    "ICIR": "选品眼光稳不稳定",
    "HAC": "扣掉连续日期重复影响后的把握度",
    "DSR": "扣掉反复试错后的真实把握度",
    "Bootstrap": "打乱历史片段反复抽查",
    "Walk-Forward": "按时间一段段往后滚动检验",
    "走查": "按时间一段段往后滚动检验",
    "PIT": "严格按当年真实公告日",
    "ΔROE": "上季度盈利增速变快",
    "TopEx": "排最前面一组比平均多赚多少",
    "样本内": "2023年及以前用来想办法的历史数据",
    "样本外": "2024年以后封存用来考试的新数据",
    "分账制": "按各自账户分开算账",
    "等权篮子": "每只买一样多",
    "单因子": "只看这一项指标",
    "因果计算": "只用当时已经知道的数据来算",
    "钝化": "明显走弱或失灵",
    "期限倒挂": "短线极度恐慌",
    "赔率垫": "安全边际/偏便宜",
    "杠杆去化": "借钱买股盘子变轻",
    "右偏厚尾": "少数大牛股拉高整体收益",
    # 抽象比喻与面向用户不应外露的内部英文标签
    "尺子": "直接写指标、规则或检查的具体名称和用途",
    "神灯": "直接写指标或工具的具体名称和用途",
    "门闸": "直接写触发条件或拦截规则的具体名称",
    "底座": "直接写核心数据源或基础模块的具体名称",
    "抓手": "直接写具体操作步骤或核心方法",
    "温度计": "直接写市场情绪冷热指标或历史分位位置",
    "research_proxy": "仅作研究参考（面向用户正文不露内部英文标签）",
}

# 禁止在给用户看的话里出现自造字母+数字代号（如 L1/L2/L3, G0~G4, C1/C2_M1, S0~S4, A0~A5）和全大写英文状态名
BANNED_CODE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?<![A-Za-z0-9])L[123](?![A-Za-z0-9])"), "不要用 L1/L2/L3 这种分层代号，直接说选品准不准、真实账户赚不赚钱、改参数稳不稳"),
    (re.compile(r"(?<![A-Za-z0-9])[GCSA][0-9](?:_M[0-9]|_[A-Za-z0-9]+)?(?![A-Za-z0-9])"), "不要自己编 G4/C2/S3/A4 这类字母数字代号，直接用中文说清是什么办法"),
    (re.compile(r"(?<![A-Za-z0-9])(?:EXPLORE|CANDIDATE|SHADOW|DEGRADED|RETIRED)(?![A-Za-z0-9])"), "不要用英文状态名，改用中文状态（试探中/待跟盘检验/模拟跟盘中/效果变差已降级/已停用）"),
]

# 面向用户汇报中禁止泄露的工程流水、构建测试播报与代码文件名
BANNED_ENGINEERING_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"(?:npm\s+run\s+(?:build|test|lint|dev)|vite\s+build|tsc\s+--noEmit|pytest|node\s+--test)",
            re.IGNORECASE,
        ),
        "构建和测试只在后台默默跑完，不要把命令展示给用户",
    ),
    (
        re.compile(
            r"(?:单测(?:全部)?通过|测试(?:全部)?通过|构建(?:成功|通过)|编译(?:成功|通过)|类型检查通过|\d+\s*(?:项|条|个)?\s*(?:单测|测试)\s*(?:全部)?通过)"
        ),
        "不要向用户汇报测试条数、构建或编译结果，直接说清改了什么和用起来有什么变化",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9_.-]+\.(?:tsx?|jsx?|mjs|cjs|py|css|scss)(?![A-Za-z0-9_])"),
        "默认不要向用户罗列代码文件名，直接用大白话说清改了哪块功能",
    ),
    (
        re.compile(r"(?:修\s*bug|(?<![A-Za-z0-9_])bug(?![A-Za-z0-9_]))", re.IGNORECASE),
        "不要向用户暴露修 bug 等工程口癖，请改写为「数据纠偏修复」或「修正错漏数据」",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])jzzzl(?![A-Za-z0-9])", re.IGNORECASE),
        "不要向用户暴露内部拼音字段名（如 jzzzl），请改写为「净值增长率」",
    ),
]

_OPAQUE_PIPE_CODE_RE = re.compile(
    r"(?=[A-Za-z0-9_|]*[A-Za-z])[A-Za-z0-9_]+(?:\|[A-Za-z0-9_]+)+"
)
_CLEAN_POINTER_RE = re.compile(
    r"^[A-Za-z0-9_./\\\u4e00-\u9fff-]+(?:\.(?:json|md|csv|parquet)|/)$"
)
_CLEAN_LINK_URL_RE = re.compile(r"^https?://[^\s\"'<>]+$")
_MD_TABLE_SEP_RE = re.compile(r"^\s*[:|-]+(?:\|[:|-]+)+\s*$")
_URL_RE = re.compile(r"https?://[A-Za-z0-9_./?=&%#:+~@-]+")


def _clean_pointer_disallowed_hits(span_clean: str) -> list[tuple[str, str]]:
    stem = re.sub(r"\.(?:json|md|csv|parquet)$", "", span_clean.rstrip("/"))
    path_segments = [seg for seg in stem.replace("\\", "/").split("/") if seg]
    dot_segments = [p for seg in path_segments for p in seg.split(".") if p]
    slash_under_tokens = [
        tok
        for seg in path_segments
        for tok in seg.split("_")
        if tok
    ]
    split_tokens = [tok for tok in re.split(r"[/_\-.\\]+", stem) if tok]
    tokens: list[str] = []
    seen_toks: set[str] = set()
    for tok in slash_under_tokens + split_tokens:
        if tok not in seen_toks:
            seen_toks.add(tok)
            tokens.append(tok)

    # 供多词英文黑话（如 "Vol Crush"、"Rank IC"）在 `/` 或 `.` 分段与 `_` 相邻词对中比对，不误伤 `-` 连字符路径编号
    segment_norms: list[str] = []
    for seg in path_segments + dot_segments:
        seg_l = seg.lower()
        segment_norms.append(seg_l)
        under_parts = [p.lower() for p in seg.split("_") if p]
        for idx in range(len(under_parts) - 1):
            segment_norms.append(f"{under_parts[idx]} {under_parts[idx + 1]}")
            segment_norms.append(f"{under_parts[idx]}_{under_parts[idx + 1]}")
            segment_norms.append(f"{under_parts[idx]}{under_parts[idx + 1]}")

    hits: list[tuple[str, str]] = []
    seen_terms: set[str] = set()
    for tok in tokens:
        for term, hint in BANNED_JARGON_REWRITES.items():
            if all(ord(c) < 128 for c in term) and tok.lower() == term.lower():
                if term not in seen_terms:
                    seen_terms.add(term)
                    hits.append((term, hint))
        for pat, hint in BANNED_CODE_PATTERNS:
            m_code = pat.search(tok)
            if m_code is not None:
                code_term = m_code.group(0)
                if code_term not in seen_terms:
                    seen_terms.add(code_term)
                    hits.append((code_term, hint))
    for term, hint in BANNED_JARGON_REWRITES.items():
        if not all(ord(c) < 128 for c in term):
            if (
                any(
                    _matches_jargon_variant_in_prose(span_clean.lower(), term, v)
                    for v in _jargon_variants(term)
                )
                and term not in seen_terms
            ):
                seen_terms.add(term)
                hits.append((term, hint))
            continue
        if any(
            re.search(
                rf"(?<![A-Za-z0-9{'-' if '-' in v and v != term else ''}]){re.escape(v)}(?![A-Za-z0-9{'-' if '-' in v and v != term else ''}])",
                seg,
                re.IGNORECASE,
            )
            is not None
            for seg in path_segments + dot_segments
            for v in _jargon_variants(term)
        ):
            if term not in seen_terms:
                seen_terms.add(term)
                hits.append((term, hint))
        if " " not in term and "-" not in term:
            continue
        parts = [p for p in re.split(r"[ -]+", term.lower()) if p]
        if len(parts) < 2:
            continue
        forms = {
            term.lower(),
            " ".join(parts),
            "_".join(parts),
            "".join(parts),
        }
        if any(seg_norm in forms for seg_norm in segment_norms):
            if term not in seen_terms:
                seen_terms.add(term)
                hits.append((term, hint))
    return hits


STATE_LABEL_CN: dict[str, str] = {
    "EXPLORE": "试探打磨中",
    "CANDIDATE": "通过历史考验·待模拟跟盘",
    "SHADOW": "模拟跟盘观察中",
    "LIVE": "正式使用中",
    "DEGRADED": "效果变差已降级",
    "RETIRED": "已停用淘汰",
}


def plain_state_label(state: str) -> str:
    """把内部英文状态键翻译成普通人一眼能懂的中文状态。"""
    return STATE_LABEL_CN.get(str(state).upper(), str(state))


def _jargon_variants(term: str) -> tuple[str, ...]:
    if " " in term or "-" in term:
        parts = [p for p in re.split(r"[ -]+", term) if p]
        if len(parts) >= 2:
            variants: list[str] = [term]
            for sep in ("_", " ", "-"):
                cand = sep.join(parts)
                if cand not in variants:
                    variants.append(cand)
            return tuple(variants)
    return (term,)


def _matches_jargon_variant_in_prose(cleaned_lower: str, term: str, variant: str) -> bool:
    if variant != term and "-" in variant:
        return (
            re.search(
                rf"(?<![A-Za-z0-9-]){re.escape(variant.lower())}(?![A-Za-z0-9-])",
                cleaned_lower,
            )
            is not None
        )
    return variant.lower() in cleaned_lower


def check_plain_chinese(text: str) -> list[dict[str, str]]:
    """检查一段面向用户的中文文案是否混入了禁用黑话、英文缩写或自造代号。"""
    violations: list[dict[str, str]] = []
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        # 仅剥离非空链接文本下的纯正 URL 或纯净相对路径指针（对其同步安检）；禁止剥离空文本链接、带空格标题或任意正文
        link_pointer_targets: list[str] = []

        def _strip_clean_link_target(m: re.Match[str]) -> str:
            link_text = m.group(1)
            target_raw = m.group(2).strip()
            if not link_text.strip() or not target_raw:
                return m.group(0)

            dest = ""
            title = ""
            m_ang = re.fullmatch(r'<([^<>\r\n]+)>(?:\s+(?:"([^"]*)"|\'([^\']*)\'))?', target_raw)
            if m_ang is not None:
                dest = m_ang.group(1)
                title = m_ang.group(2) if m_ang.group(2) is not None else (m_ang.group(3) or "")
            else:
                m_bare = re.fullmatch(r'([^\s"\'<>]+)(?:\s+(?:"([^"]*)"|\'([^\']*)\'))?', target_raw)
                if m_bare is None:
                    return m.group(0)
                dest = m_bare.group(1)
                title = m_bare.group(2) if m_bare.group(2) is not None else (m_bare.group(3) or "")

            if _CLEAN_LINK_URL_RE.fullmatch(dest):
                return f"[{link_text}] {title}".strip() if title.strip() else f"[{link_text}]"

            base_dest = dest
            suffix = ""
            m_suf = re.fullmatch(r"([^?#]+)([?#].*)", dest)
            if m_suf is not None:
                base_dest = m_suf.group(1)
                suffix = m_suf.group(2)

            if base_dest.startswith("file://"):
                file_path = base_dest[len("file://") :]
                if (
                    file_path
                    and not any(ch.isspace() for ch in file_path)
                    and '"' not in file_path
                    and "'" not in file_path
                    and _CLEAN_POINTER_RE.fullmatch(file_path)
                ):
                    link_pointer_targets.append(file_path)
                    extra = " ".join(p for p in (suffix, title) if p and p.strip())
                    return f"[{link_text}] {extra}" if extra else f"[{link_text}]"
                return m.group(0)

            if (
                not any(ch.isspace() for ch in base_dest)
                and '"' not in base_dest
                and "'" not in base_dest
                and _CLEAN_POINTER_RE.fullmatch(base_dest)
            ):
                link_pointer_targets.append(base_dest)
                extra = " ".join(p for p in (suffix, title) if p and p.strip())
                return f"[{link_text}] {extra}" if extra else f"[{link_text}]"

            return m.group(0)

        no_links = re.sub(r"\[([^\]]*)\]\(([^)]+)\)", _strip_clean_link_target, line)
        for ptr_target in link_pointer_targets:
            for ptr_term, ptr_hint in _clean_pointer_disallowed_hits(ptr_target):
                violations.append({
                    "line": str(line_no),
                    "term": ptr_term,
                    "suggestion": ptr_hint,
                    "snippet": line[:90],
                })
            for pat, hint in BANNED_ENGINEERING_PATTERNS:
                m_eng = pat.search(ptr_target)
                if m_eng is not None:
                    violations.append({
                        "line": str(line_no),
                        "term": m_eng.group(0),
                        "suggestion": hint,
                        "snippet": line[:90],
                    })
        no_urls = _URL_RE.sub("", no_links)
        backtick_spans = re.findall(r"`([^`]+)`", no_urls)
        cleaned = re.sub(r"`[^`]+`", "", no_urls)
        cleaned_lower = cleaned.lower()
        for term, hint in BANNED_JARGON_REWRITES.items():
            if any(_matches_jargon_variant_in_prose(cleaned_lower, term, v) for v in _jargon_variants(term)):
                violations.append({
                    "line": str(line_no),
                    "term": term,
                    "suggestion": hint,
                    "snippet": line[:90],
                })
        for pat, hint in BANNED_CODE_PATTERNS:
            m = pat.search(cleaned)
            if m is not None:
                violations.append({
                    "line": str(line_no),
                    "term": m.group(0),
                    "suggestion": hint,
                    "snippet": line[:90],
                })
        if not _MD_TABLE_SEP_RE.fullmatch(cleaned):
            stripped = cleaned.strip()
            if stripped.startswith("|") and stripped.endswith("|"):
                inner = stripped[1:-1].strip()
                chunks = [c.strip() for c in re.split(r"\s+\|\s*|\s*\|\s+", inner) if c.strip()]
                has_ws = bool(re.search(r"\s", stripped))
                cells = [
                    chunk
                    for chunk in chunks
                    if "|" not in chunk
                    or has_ws
                    or re.search(r"[A-Za-z]+_[A-Za-z0-9]+", chunk)
                    or chunk.count("|") >= 2
                ]
            else:
                cells = [cleaned]
            for cell in cells:
                m_pipe = _OPAQUE_PIPE_CODE_RE.search(cell)
                if m_pipe is not None:
                    violations.append({
                        "line": str(line_no),
                        "term": m_pipe.group(0),
                        "suggestion": "不要使用带竖线的内部紧凑暗号，直接用大白话写清规则条件",
                        "snippet": line[:90],
                    })
                    break
        for span in backtick_spans:
            span_clean = _URL_RE.sub("", span).strip()
            if not span_clean:
                continue
            is_clean_pointer = bool(_CLEAN_POINTER_RE.fullmatch(span_clean))
            if is_clean_pointer:
                for ptr_term, ptr_hint in _clean_pointer_disallowed_hits(span_clean):
                    violations.append({
                        "line": str(line_no),
                        "term": ptr_term,
                        "suggestion": ptr_hint,
                        "snippet": line[:90],
                    })
            for term, hint in BANNED_JARGON_REWRITES.items():
                is_ascii = all(ord(c) < 128 for c in term)
                if is_ascii:
                    if is_clean_pointer:
                        continue
                    matched = any(
                        re.search(
                            rf"(?<![A-Za-z0-9{'-' if '-' in v and v != term else ''}]){re.escape(v)}(?![A-Za-z0-9{'-' if '-' in v and v != term else ''}])",
                            span_clean,
                            re.IGNORECASE,
                        )
                        is not None
                        for v in _jargon_variants(term)
                    )
                else:
                    matched = any(
                        _matches_jargon_variant_in_prose(span_clean.lower(), term, v)
                        for v in _jargon_variants(term)
                    )
                if matched:
                    violations.append({
                        "line": str(line_no),
                        "term": term,
                        "suggestion": hint,
                        "snippet": line[:90],
                    })
            if not is_clean_pointer:
                for pat, hint in BANNED_CODE_PATTERNS:
                    m = pat.search(span_clean)
                    if m is not None:
                        violations.append({
                            "line": str(line_no),
                            "term": m.group(0),
                            "suggestion": hint,
                            "snippet": line[:90],
                        })
            for pat, hint in BANNED_ENGINEERING_PATTERNS:
                m = pat.search(span_clean)
                if m is not None:
                    violations.append({
                        "line": str(line_no),
                        "term": m.group(0),
                        "suggestion": hint,
                        "snippet": line[:90],
                    })
            m_pipe = _OPAQUE_PIPE_CODE_RE.search(span_clean)
            if m_pipe is not None:
                violations.append({
                    "line": str(line_no),
                    "term": m_pipe.group(0),
                    "suggestion": "不要使用带竖线的内部紧凑暗号，直接用大白话写清规则条件",
                    "snippet": line[:90],
                })
    return violations


def check_no_engineering_chatter(text: str) -> list[dict[str, str]]:
    """检查面向用户的交付汇报是否泄露构建/测试播报或原始代码文件名。"""
    violations: list[dict[str, str]] = []
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        for pat, hint in BANNED_ENGINEERING_PATTERNS:
            m = pat.search(line)
            if m is not None:
                violations.append({
                    "line": str(line_no),
                    "term": m.group(0),
                    "suggestion": hint,
                    "snippet": line[:90],
                })
    return violations


def audit_markdown_report(path: Path) -> dict[str, object]:
    """核查新实验报告是否满足归档与说人话双重要求：必含一句话大白话结论 + 全文零黑话零自造代号。"""
    content = Path(path).read_text(encoding="utf-8")
    has_oneliner = any(
        heading in content
        for heading in ("## 一句话结论（大白话）", "## 0. 一句话结论", "## 大白话总结", "## 一句话大白话")
    )
    raw_violations = check_plain_chinese(content) + check_no_engineering_chatter(content)
    violations: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for v in raw_violations:
        key = (v.get("line", ""), v.get("term", ""))
        if key in seen:
            continue
        seen.add(key)
        violations.append(v)
    return {
        "path": str(path),
        "has_plain_oneliner_heading": has_oneliner,
        "violations_count": len(violations),
        "violations": violations,
        "passed": has_oneliner and len(violations) == 0,
    }
