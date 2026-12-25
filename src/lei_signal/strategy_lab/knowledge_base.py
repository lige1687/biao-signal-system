"""全研究范围防重复研究与机构反例记忆引擎（knowledge_base）。

把仓库里既有的 5 套研究基建拧成一套统一开题安检与结案巡检流程（零新造重复台账）：
1. 结构化反例与已证实经验库：docs/research/strategy-lab-knowledge.v1.json
2. 实验报告总登记簿：docs/experiments/registry.json（800+ 份历史报告结论与定性）
3. 机器可读结论索引：docs/experiments/experience.json
4. 多窗口共享进度卡：docs/ops/work-progress/active-board.md（在制主线与已证伪清单）
5. 一次性闭卷锁箱与试错留痕：~/.lei_signal_lab/strategy_lab_ledger/{holdout_seals.json, attempts.jsonl}

功能：
- `run_research_preflight(...)`：开题前一键跨 5 大库查重、核对规则语义指纹与闭卷锁箱状态，标出覆盖缺口与查重结果；
- `register_preflight_decision(...)`：将已通过查重的开题记录（含规则唯一指纹与差异说明）写入本机试错台账，防多窗口撞车与换马甲重跑；
- `audit_experiment_kb_coverage(...)`：结案巡检，检查新建实验报告是否已同步登记总簿并回写反例/经验库。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import posixpath
import re
from contextlib import contextmanager
from collections.abc import Callable, Collection, Iterator
from datetime import UTC, datetime
from pathlib import Path
import tempfile
from typing import Any, TextIO

from lei_signal.copilot.research_lookup import lookup_review_history
from lei_signal.research.coord_taxonomy import CONCEPT_SYNONYM_GROUPS
from lei_signal.research.experience_revisions import resolve_experience_entries
from lei_signal.research.preflight_records import effective_attempts

DEFAULT_KB_RELATIVE = Path("docs/research/strategy-lab-knowledge.v1.json")
DEFAULT_REGISTRY_RELATIVE = Path("docs/experiments/registry.json")
DEFAULT_EXPERIENCE_RELATIVE = Path("docs/experiments/experience.json")
DEFAULT_ACTIVE_BOARD_RELATIVE = Path("docs/ops/work-progress/active-board.md")

_COVERAGE_LABELS_CN = {
    "knowledge_base": "历史反例与已验证经验",
    "registry": "实验总登记簿",
    "experience": "历史研究结论索引",
    "experience_revisions": "历史结论更正记录",
    "active_board": "并行研究进度",
    "holdout_seals": "闭卷样本使用记录",
    "attempts": "本机试错记录",
    "attempt_corrections": "本机开题更正记录",
    "prior_resolutions": "历次讨论已保存的研究结果",
}
_COVERAGE_PROBLEMS_CN = {"missing": "缺失", "unreadable": "无法读取", "invalid": "格式或内容有误"}


def _read_preflight_source(
    path: Path, coverage: dict[str, str], key: str, *, optional: bool = False,
    parse: Callable[[str], Any] | None = None,
) -> Any:
    try:
        content = path.read_text(encoding="utf-8")
        result = parse(content) if parse is not None else content
    except FileNotFoundError:
        coverage[key] = "not_created" if optional and not path.is_symlink() else "missing"
    except OSError:
        coverage[key] = "unreadable"
    except ValueError:
        coverage[key] = "invalid"
    else:
        coverage[key] = "checked"
        return result
    return None


def _read_object_source(path: Path, coverage: dict[str, str], key: str, *, optional: bool = False) -> dict:
    def parse(text: str) -> dict:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object")
        return data

    return _read_preflight_source(path, coverage, key, optional=optional, parse=parse) or {}


def _checked_rows(
    rows: Any, coverage: dict[str, str], key: str, valid: Callable[[dict], bool],
) -> list[dict]:
    if coverage[key] in {"missing", "unreadable", "not_created"}:
        return []
    if not isinstance(rows, list):
        coverage[key] = "invalid"
        return []
    result = [row for row in rows if isinstance(row, dict) and valid(row)]
    if len(result) != len(rows):
        coverage[key] = "invalid"
    return result


def _read_preflight_attempts(
    path: Path, coverage: dict[str, str], *, locked_file: TextIO | None = None,
) -> list[dict]:
    try:
        if locked_file is not None:
            locked_file.seek(0)
            lines = locked_file.readlines()
        else:
            with path.open(encoding="utf-8") as handle:
                fcntl.flock(handle, fcntl.LOCK_SH)
                lines = handle.readlines()
    except FileNotFoundError:
        coverage["attempts"] = "missing" if path.is_symlink() else "not_created"
        lines = []
    except OSError:
        coverage["attempts"] = "unreadable"
        lines = []
    except ValueError:
        coverage["attempts"] = "invalid"
        lines = []
    else:
        coverage["attempts"] = "checked"
    return list(effective_attempts(lines, path, report_source=coverage.__setitem__))


def _has_text(row: dict, *fields: str) -> bool:
    return all(isinstance(row.get(field), str) and row[field].strip() for field in fields)


def _valid_knowledge_row(row: dict) -> bool:
    keywords = row.get("keywords", [])
    return (_has_text(row, "id", "title", "evidence")
            and isinstance(keywords, list) and all(isinstance(word, str) for word in keywords))


def _valid_experience_row(row: dict) -> bool:
    findings = row.get("findings")
    return (_has_text(row, "id", "report", "one_liner_cn") and isinstance(findings, list)
            and all(isinstance(finding, dict) for finding in findings))


def _effective_experience_for_preflight(
    entries: list[dict], root: Path, registry: dict, coverage: dict[str, str],
) -> list[dict]:
    if coverage["experience"] == "checked":
        try:
            effective = resolve_experience_entries(entries, repo_root=root, registry_entries=registry)
        except OSError:
            coverage["experience_revisions"] = "unreadable"
        except ValueError:
            coverage["experience_revisions"] = "invalid"
        else:
            coverage["experience_revisions"] = "checked"
            return effective
    else:
        coverage["experience_revisions"] = "not_checked"

    # A damaged row may itself be a successor. Preserve findability without quoting superseded conclusions.
    return [
        {
            **entry, "one_liner_cn": "这条历史结论的更正记录待核对。", "verdict": None,
            "findings": [], "evidence_status": "revision_unverified", "revision_history": [],
        }
        for entry in entries
    ]


def _experience_search_text(row: dict) -> str:
    return " ".join([
        row.get("one_liner_cn") or "",
        *(f"{finding.get('conclusion_cn', '')} {finding.get('metrics_cn', '')}"
          for finding in row.get("findings", [])),
    ])


def _valid_seal(row: Any) -> bool:
    if not isinstance(row, dict):
        return False
    count = row.get("open_count")
    return (count is None or
            (type(count) is int and count >= 0) or
            (isinstance(count, str) and len(count) <= 20 and count.isascii() and count.isdecimal()))



# 泛化高频停用词：不单独触发查重命中，避免含“基金/策略/研究”就把无关条目误判为重复
_GENERIC_STOPWORDS: frozenset[str] = frozenset({
    "基金", "选基", "选股", "策略", "研究", "实验", "验证", "测试", "探索", "方法", "办法",
    "规则", "效果", "操作", "实操", "系统", "市场", "数据", "历史", "收益", "风险", "对比",
    "模型", "指标", "因子", "我们", "如何", "怎么", "是否", "可以", "一个", "一下", "组合",
    "资产", "投资", "股票", "指数", "分析", "评估", "检查", "一下", "进行", "开展", "以及",
    "还有", "什么", "哪些", "提升", "优化", "改进", "能力", "回测", "过拟合", "防止", "重复",
    "a股", "国内", "全市场", "长期", "个人", "低频",
})

# 金融研究概念同义词簇（仅概念/机制词簇，不含纯单标的词簇，避免单提指数名误判重复）
_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = CONCEPT_SYNONYM_GROUPS

_DOMAIN_LABELS_CN: dict[str, str] = {
    "all": "全研究范围",
    "fund_selection": "选基金与基金实操",
    "macro_timing": "宏观择时与大盘风向标",
    "sector_rotation": "行业轮动",
    "stock_selection": "个股研究",
    "portfolio": "组合配置与定投",
}


def _resolve_repo_root(repo_root: Path | None = None) -> Path:
    return Path(repo_root) if repo_root else Path(__file__).resolve().parents[3]


def _resolve_lab_home(lab_home: Path | None = None) -> Path:
    if lab_home is not None:
        return Path(lab_home)
    env_home = os.environ.get("LEI_LAB_HOME")
    if env_home:
        return Path(env_home).expanduser()
    return Path.home() / ".lei_signal_lab"


def _extract_meaningful_terms(text: str) -> tuple[list[str], set[int]]:
    """从中文/英文研究描述中提取有效去噪词项及命中的概念同义词簇索引。"""
    raw = str(text or "").strip().lower()
    if not raw:
        return [], set()

    # 1. 先匹配命中的概念同义词簇（长短语优先）
    hit_groups: set[int] = set()
    terms: list[str] = []
    seen: set[str] = set()
    for idx, grp in enumerate(_SYNONYM_GROUPS):
        matched_in_grp = [kw for kw in grp if kw in raw]
        if matched_in_grp:
            hit_groups.add(idx)
            for kw in matched_in_grp:
                if kw not in seen:
                    seen.add(kw)
                    terms.append(kw)

    # 2. 按标点/空白切词，补充未被同义词表覆盖的中文短语和英文代码
    pieces = re.split(r"[\s,，。、；;：:！？!?（）()\[\]【】/+\-—_|]+", raw)
    for p in pieces:
        p = p.strip()
        if len(p) < 2 or p in _GENERIC_STOPWORDS:
            continue
        if re.fullmatch(r"[a-z0-9_.%]+", p):
            if p not in seen:
                seen.add(p)
                terms.append(p)
            continue
        # 去掉开头/结尾常见虚词后再收核心片段
        cleaned = re.sub(r"^(用|按|靠|以|对|在|从|把|将|看|做|给|测|查|选|买|卖|拿|的|和|与|或)+", "", p)
        cleaned = re.sub(r"(的|了|吗|呢|吧|哈|啊|与|和|或)+$", "", cleaned)
        if len(cleaned) >= 2 and cleaned not in _GENERIC_STOPWORDS and cleaned not in seen:
            seen.add(cleaned)
            terms.append(cleaned)
        # 对较长中文连续片段抽出 2~3 字子词帮助召回，但跳过停用词
        if len(cleaned) > 4:
            for n in (4, 3, 2):
                for i in range(0, len(cleaned) - n + 1):
                    sub = cleaned[i : i + n]
                    if sub not in _GENERIC_STOPWORDS and sub not in seen:
                        # 仅收录长度>=3或明显非泛词的片段，防止过度膨胀
                        if n >= 3 or any(ch.isdigit() for ch in sub):
                            seen.add(sub)
                            terms.append(sub)

    return terms[:40], hit_groups


def _score_text_match(
    haystack: str,
    terms: list[str],
    hit_groups: set[int],
    *,
    keywords: list[str] | None = None,
) -> tuple[float, list[str]]:
    """计算候选研究与历史条目的语义重合得分（0~100）及命中的具体依据词。"""
    hay = str(haystack or "").lower()
    kw_hay = " ".join(str(k).lower() for k in (keywords or []))
    matched_evidence: list[str] = []
    score = 0.0

    # 概念簇命中权重最高（精准区分同义换说法）
    for gid in hit_groups:
        grp = _SYNONYM_GROUPS[gid]
        hit_kw = next((g for g in grp if g in kw_hay or g in hay), None)
        if hit_kw:
            in_kw = any(g in kw_hay for g in grp)
            score += 34.0 if in_kw else 24.0
            if hit_kw not in matched_evidence:
                matched_evidence.append(hit_kw)

    # 非概念簇的直接词项补充命中（长词优先，跳过已命中词的子串/重叠残片，避免界面出现碎词）
    for t in sorted(terms, key=len, reverse=True):
        if t in _GENERIC_STOPWORDS or len(t) < 2:
            continue
        if any(
            t in m
            or m in t
            or (
                len(t) >= 3
                and len(m) >= 3
                and (
                    t[:3] in m
                    or t[-3:] in m
                    or any(
                        (m[-k:] == t[:k] and ((m + t[k:]) in hay or (m + t[k:]) in kw_hay))
                        or (t[-k:] == m[:k] and ((t + m[k:]) in hay or (t + m[k:]) in kw_hay))
                        for k in (1, 2)
                    )
                )
            )
            for m in matched_evidence
        ):
            continue
        if t in kw_hay:
            score += 18.0 if len(t) >= 3 else 10.0
            matched_evidence.append(t)
        elif t in hay:
            score += 11.0 if len(t) >= 3 else 6.0
            matched_evidence.append(t)

    return round(min(score, 100.0), 1), matched_evidence[:6]


def compute_research_spec_fingerprint(
    *,
    domain: str,
    universe: str,
    signal_or_rule: str,
    horizon: str = "",
    rebalance: str = "",
    benchmark: str = "",
) -> str:
    """为研究设定生成确定性 16 位规则语义指纹，防换标题/马甲重跑同一实验。"""
    def _norm(val: str) -> str:
        return re.sub(r"\s+", "", str(val or "").strip().lower())

    payload = {
        "benchmark": _norm(benchmark),
        "domain": _norm(domain),
        "horizon": _norm(horizon),
        "rebalance": _norm(rebalance),
        "signal_or_rule": _norm(signal_or_rule),
        "universe": _norm(universe),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@contextmanager
def _companion_file_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.parent / f".{path.name}.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _atomic_write_json(path: Path, data: Any, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


class KnowledgeBase:
    def __init__(self, repo_root: Path | None = None, path: Path | None = None) -> None:
        self.repo_root = _resolve_repo_root(repo_root)
        self.path = Path(path) if path else (self.repo_root / DEFAULT_KB_RELATIVE)

    def load(self) -> dict:
        if not self.path.exists():
            return {"schema": "strategy-lab-knowledge/1.0", "anti_patterns": [], "verified_edges": []}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save_unlocked(self, data: dict) -> None:
        data["updated_at"] = datetime.now(UTC).strftime("%Y-%m-%d")
        _atomic_write_json(self.path, data)

    def save(self, data: dict) -> None:
        with _companion_file_lock(self.path):
            self._save_unlocked(data)

    def query(self, terms: list[str] | str) -> dict[str, list[dict]]:
        """检索与当前假说相关的历史证伪雷区与已证实边界（大小写不敏感子串 + 同义词匹配）。"""
        if isinstance(terms, str):
            raw_str = terms
            tokens = [t.strip().lower() for t in terms.replace("，", " ").replace(",", " ").split() if t.strip()]
        else:
            raw_str = " ".join(str(t) for t in terms if str(t).strip())
            tokens = [str(t).strip().lower() for t in terms if str(t).strip()]
        data = self.load()
        if not tokens:
            return {
                "anti_patterns": list(data.get("anti_patterns", [])),
                "verified_edges": list(data.get("verified_edges", [])),
            }

        extracted, hit_groups = _extract_meaningful_terms(raw_str)
        all_tokens = list(dict.fromkeys(tokens + extracted))

        def _rank_bucket(entries: list[dict]) -> list[dict]:
            scored: list[tuple[float, dict]] = []
            for e in entries:
                hay = " ".join([
                    str(e.get("title", "")),
                    " ".join(str(k) for k in e.get("keywords", [])),
                    str(e.get("economic_reason", "")),
                    str(e.get("evidence", "")),
                    str(e.get("boundary", "")),
                    str(e.get("scope", "")),
                ])
                sc, _ = _score_text_match(hay, all_tokens, hit_groups, keywords=e.get("keywords") or [])
                if sc > 0:
                    scored.append((sc, e))
                elif any(tok in hay.lower() for tok in tokens if tok not in _GENERIC_STOPWORDS):
                    scored.append((5.0, e))
            scored.sort(key=lambda x: -x[0])
            return [e for _, e in scored]

        return {
            "anti_patterns": _rank_bucket(list(data.get("anti_patterns", []))),
            "verified_edges": _rank_bucket(list(data.get("verified_edges", []))),
        }

    def record_entry(self, bucket: str, entry: dict) -> dict:
        """向 anti_patterns 或 verified_edges 追加/更新结构化条目（禁止静默覆盖旧证据）。"""
        if bucket not in ("anti_patterns", "verified_edges"):
            raise ValueError("bucket 必须是 anti_patterns 或 verified_edges")
        if not entry.get("id") or not entry.get("title") or not entry.get("evidence"):
            raise ValueError("知识条目必须包含 id、title 与 evidence")
        with _companion_file_lock(self.path):
            data = self.load()
            items = list(data.get(bucket, []))
            existing_idx = next((i for i, x in enumerate(items) if x.get("id") == entry["id"]), None)
            if existing_idx is not None:
                items[existing_idx] = entry
            else:
                items.append(entry)
            data[bucket] = items
            self._save_unlocked(data)
        return entry


def _parse_active_board_items(board_text: str) -> tuple[list[str], list[str], bool]:
    """解析多窗口共享进度卡里的【当前并行主线】与【已证伪/暂不做清单】。"""
    has_active_section = False
    section = ""
    active_lines: list[str] = []
    falsified_lines: list[str] = []
    for ln in board_text.splitlines():
        s = ln.strip()
        if s.startswith("## "):
            if "正在做的任务" in s or "当前并行主线" in s:
                section = "active"
                has_active_section = True
            elif "已证伪" in s or "暂不做" in s:
                section = "falsified"
            else:
                section = ""
            continue
        if s.startswith("- "):
            clean = re.sub(r"\*\*", "", s[2:]).strip()
            # Some older clients append their explicitly labelled claim at the end of the board.
            fields = re.split(r"[｜|]", clean, maxsplit=2)
            live_claim = len(fields) == 3 and any(
                marker in fields[2] for marker in ("本轮独立范围", "本轮占用", "进行中", "正在做")
            ) and not any(done in fields[2] for done in ("已完成", "已结束", "已释放", "已取消"))
            if live_claim or clean.startswith(("本轮占用：", "当前占用：", "本轮占用:", "当前占用:")):
                has_active_section = True
                active_lines.append(clean)
            elif section == "active" and "当前空闲（暂无占坑冲突）" not in clean:
                active_lines.append(clean)
            elif section == "falsified":
                falsified_lines.append(clean)
    return active_lines, falsified_lines, has_active_section


def _normalize_report_ref(raw: Any) -> str:
    text = str(raw or "").strip().replace("\\", "/")
    if not text or text.startswith("/"):
        return ""
    norm = posixpath.normpath(text)
    if norm in ("", ".", "..") or norm.startswith("../"):
        return ""
    return norm


def run_research_preflight(
    topic: str,
    *,
    domain: str = "all",
    family: str = "",
    universe: str = "",
    signal_or_rule: str = "",
    horizon: str = "",
    rebalance: str = "",
    benchmark: str = "",
    repo_root: Path | None = None,
    lab_home: Path | None = None,
    review_store_dir: Path | None = None,
    include_chat_matches: bool = False,
    exclude_reports: Collection[str] = (),
) -> dict[str, Any]:
    """开题前统一五源联合查重安检（不写任何文件，纯只读研判）。

    同时检索：
    1. 结构化反例与已证实经验库（strategy-lab-knowledge.v1.json）
    2. 实验总登记簿（docs/experiments/registry.json）
    3. 机器可读结论索引（docs/experiments/experience.json）
    4. 多窗口共享进度卡（docs/ops/work-progress/active-board.md）
    5. 本机闭卷锁箱与试错留痕（holdout_seals.json + attempts.jsonl）
    """
    root = _resolve_repo_root(repo_root)
    home = _resolve_lab_home(lab_home)
    source_coverage: dict[str, str] = {}
    query_text = " ".join(x for x in (topic, universe, signal_or_rule, family) if str(x or "").strip()).strip()
    terms, hit_groups = _extract_meaningful_terms(query_text)
    literal_topic = str(topic or "").strip().casefold()
    excluded_reports = {
        norm
        for norm in (_normalize_report_ref(p) for p in exclude_reports)
        if norm
    }

    spec_fp = (
        compute_research_spec_fingerprint(
            domain=domain,
            universe=universe or topic,
            signal_or_rule=signal_or_rule or topic,
            horizon=horizon,
            rebalance=rebalance,
            benchmark=benchmark,
        )
        if query_text
        else ""
    )

    # 1. 反例与已证实经验库
    kb_data = _read_object_source(root / DEFAULT_KB_RELATIVE, source_coverage, "knowledge_base")
    kb_doc = {
        bucket: _checked_rows(kb_data.get(bucket), source_coverage, "knowledge_base", _valid_knowledge_row)
        for bucket in ("anti_patterns", "verified_edges")
    }
    ap_hits: list[dict[str, Any]] = []
    for e in kb_doc.get("anti_patterns", []):
        report_ref = _normalize_report_ref(e.get("report"))
        if report_ref and report_ref in excluded_reports:
            continue
        hay = " ".join([
            str(e.get("title", "")),
            str(e.get("scope", "")),
            str(e.get("evidence", "")),
            str(e.get("economic_reason", "")),
        ])
        sc, ev = _score_text_match(hay, terms, hit_groups, keywords=e.get("keywords") or [])
        if sc >= 18.0:
            ap_hits.append({
                "id": e.get("id"),
                "title": e.get("title"),
                "domain": e.get("domain", ""),
                "keywords": list(e.get("keywords") or []),
                "scope": e.get("scope", ""),
                "report": e.get("report", ""),
                "evidence": e.get("evidence", ""),
                "economic_reason": e.get("economic_reason", ""),
                "retest_trigger": e.get("retest_trigger", ""),
                "score": sc,
                "matched_terms": ev,
            })
    ap_hits.sort(key=lambda x: -float(x["score"]))

    ve_hits: list[dict[str, Any]] = []
    for e in kb_doc.get("verified_edges", []):
        report_ref = _normalize_report_ref(e.get("report"))
        if report_ref and report_ref in excluded_reports:
            continue
        hay = " ".join([
            str(e.get("title", "")),
            str(e.get("scope", "")),
            str(e.get("evidence", "")),
            str(e.get("boundary", "")),
        ])
        sc, ev = _score_text_match(hay, terms, hit_groups, keywords=e.get("keywords") or [])
        if sc >= 18.0:
            ve_hits.append({
                "id": e.get("id"),
                "title": e.get("title"),
                "domain": e.get("domain", ""),
                "report": e.get("report", ""),
                "evidence": e.get("evidence", ""),
                "boundary": e.get("boundary", ""),
                "score": sc,
                "matched_terms": ev,
            })
    ve_hits.sort(key=lambda x: -float(x["score"]))

    # 2. 实验报告总登记簿
    reg_data = _read_object_source(root / DEFAULT_REGISTRY_RELATIVE, source_coverage, "registry")
    reg_entries: dict[str, dict] = {}
    if source_coverage["registry"] == "checked":
        entries = reg_data.get("entries")
        if isinstance(entries, dict):
            reg_entries = {path: row for path, row in entries.items()
                           if path.strip() and isinstance(row, dict) and _has_text(row, "category")}
            if len(reg_entries) != len(entries):
                source_coverage["registry"] = "invalid"
        else:
            source_coverage["registry"] = "invalid"
    reg_hits: list[dict[str, Any]] = []
    for rel_path, meta in reg_entries.items():
        report_ref = _normalize_report_ref(rel_path)
        if report_ref and report_ref in excluded_reports:
            continue
        hay = f"{rel_path} {meta.get('category', '')} {meta.get('oneLiner', '')}"
        sc, ev = _score_text_match(hay, terms, hit_groups)
        if sc >= 20.0:
            report_name = rel_path.removeprefix("docs/experiments/")
            reg_hits.append({
                "path": rel_path,
                "report_name": report_name,
                "category": str(meta.get("category") or ""),
                "verdict": str(meta.get("verdict") or ""),
                "one_liner": str(meta.get("oneLiner") or ""),
                "score": sc,
                "matched_terms": ev,
            })
    reg_hits.sort(key=lambda x: (-float(x["score"]), x["path"]), reverse=False)
    # 按分数降序、日期新优先
    reg_hits.sort(key=lambda x: (float(x["score"]), x["path"]), reverse=True)

    # 3. 机器可读结论索引（experience.json）
    exp_data = _read_object_source(root / DEFAULT_EXPERIENCE_RELATIVE, source_coverage, "experience")
    exp_entries = _checked_rows(exp_data.get("entries"), source_coverage, "experience", _valid_experience_row)
    exp_originals = {entry["id"]: entry for entry in exp_entries}
    if len(exp_originals) != len(exp_entries):
        source_coverage["experience"] = "invalid"
    effective_entries = _effective_experience_for_preflight(exp_entries, root, reg_entries, source_coverage)

    exp_hits: list[dict[str, Any]] = []
    for entry in effective_entries:
        report_ref = _normalize_report_ref(entry.get("report"))
        if report_ref and report_ref in excluded_reports:
            continue
        history_ids = [old["id"] for old in entry.get("revision_history", [])]
        searchable_entries = [entry, *(exp_originals[entry_id] for entry_id in [entry["id"], *history_ids])]
        hay = " ".join(_experience_search_text(source) for source in searchable_entries)
        sc, ev = _score_text_match(hay, terms, hit_groups)
        if sc >= 22.0 or (terms and len(literal_topic) >= 4 and literal_topic in hay.casefold()):
            proof = (
                {"findings": entry.get("findings", []), "evidence": entry.get("evidence", [])}
                if entry.get("evidence_status") == "verified" else {}
            )
            exp_hits.append({
                "id": entry.get("id"),
                "report": entry.get("report"),
                "date": entry.get("date"),
                "verdict": entry.get("verdict"),
                "one_liner_cn": entry.get("one_liner_cn"),
                "score": sc,
                "matched_terms": ev,
                **{key: entry[key] for key in ("revision_history", "evidence_status") if key in entry},
                **proof,
            })
    exp_hits.sort(key=lambda x: -float(x["score"]))

    # 4. 多窗口共享进度卡（防撞车 + 已证伪清单）
    board_text = _read_preflight_source(root / DEFAULT_ACTIVE_BOARD_RELATIVE, source_coverage, "active_board")
    active_items, board_falsified, has_active_section = _parse_active_board_items(board_text or "")
    if source_coverage["active_board"] == "checked" and not has_active_section:
        source_coverage["active_board"] = "invalid"
    board_active_hits: list[dict[str, Any]] = []
    for txt in active_items:
        sc, ev = _score_text_match(txt, terms, hit_groups)
        if sc >= 22.0 or (terms and len(literal_topic) >= 4 and literal_topic in txt.casefold()):
            board_active_hits.append({"text": txt[:220], "score": sc, "matched_terms": ev})
    board_active_hits.sort(key=lambda x: -float(x["score"]))

    board_falsified_hits: list[dict[str, Any]] = []
    for txt in board_falsified:
        sc, ev = _score_text_match(txt, terms, hit_groups)
        if sc >= 22.0:
            board_falsified_hits.append({"text": txt[:220], "score": sc, "matched_terms": ev})
    board_falsified_hits.sort(key=lambda x: -float(x["score"]))

    # 5. 闭卷锁箱与试错留痕（防重复开箱 + 防换马甲重跑同规则指纹）
    ledger_dir = home / "strategy_lab_ledger"
    seals_path = ledger_dir / "holdout_seals.json"
    attempts_path = ledger_dir / "attempts.jsonl"
    seal_data = _read_object_source(seals_path, source_coverage, "holdout_seals", optional=True)
    seals_doc = {key: row for key, row in seal_data.items() if key.strip() and _valid_seal(row)}
    if len(seals_doc) != len(seal_data):
        source_coverage["holdout_seals"] = "invalid"

    matched_seals: list[dict[str, Any]] = []
    fam_low = family.strip().lower()
    for skey, srec in seals_doc.items():
        sfam = str(srec.get("family") or skey).lower()
        sc, ev = _score_text_match(f"{skey} {sfam}", terms, hit_groups)
        if (fam_low and (fam_low == sfam or fam_low in sfam)) or sc >= 24.0:
            matched_seals.append({
                "family": srec.get("family") or skey,
                "holdout_window": srec.get("holdout_window") or "2024-01-01~",
                "first_opened_at": srec.get("first_opened_at"),
                "open_count": int(srec.get("open_count") or 1),
                "status": srec.get("status") or "consumed",
            })

    exact_fp_hits: list[dict[str, Any]] = []
    related_preflights: list[dict[str, Any]] = []
    family_trials = 0
    for rec in _read_preflight_attempts(attempts_path, source_coverage):
        if fam_low and (str(rec.get("action") or "").lower() == fam_low or str(rec.get("family") or "").lower() == fam_low):
            family_trials += 1
        if rec.get("action") == "research_preflight":
            rec_fp = str(rec.get("spec_fingerprint") or "")
            if spec_fp and rec_fp == spec_fp:
                exact_fp_hits.append({
                    "ts": rec.get("ts"),
                    "topic": rec.get("topic"),
                    "domain": rec.get("domain"),
                    "family": rec.get("family"),
                    "spec_fingerprint": rec_fp,
                    "override_reason": rec.get("override_reason", ""),
                })
            else:
                sc, ev = _score_text_match(
                    f"{rec.get('topic', '')} {rec.get('universe', '')} {rec.get('signal_or_rule', '')}",
                    terms,
                    hit_groups,
                )
                if sc >= 28.0:
                    related_preflights.append({
                        "ts": rec.get("ts"),
                        "topic": rec.get("topic"),
                        "family": rec.get("family"),
                        "score": sc,
                        "matched_terms": ev,
                    })

    if review_store_dir is None:
        cache_root = os.environ.get("LEI_CACHE_ROOT")
        review_store_dir = (Path(cache_root).parent if cache_root else home) / "review_sessions"
    prior_doc = _read_object_source(
        review_store_dir / "research_resolutions.json", source_coverage, "prior_resolutions", optional=True,
    )
    prior_records = _checked_rows(
        prior_doc.get("resolutions"), source_coverage, "prior_resolutions",
        lambda row: _has_text(row, "question_cn"),
    )
    chat_matches = lookup_review_history(
        str(topic or "").strip(),
        kb_doc if include_chat_matches else {},
        reg_entries if include_chat_matches else {},
        [row for row in reversed(prior_records) if isinstance(row, dict)],
    )
    prior_resolutions = chat_matches["prior_resolution_hits"]
    # 综合三档裁决（严格大白话）
    top_ap_score = float(ap_hits[0]["score"]) if ap_hits else 0.0
    top_ve_score = float(ve_hits[0]["score"]) if ve_hits else 0.0
    top_reg_score = float(reg_hits[0]["score"]) if reg_hits else 0.0
    top_falsified_reg = next((r for r in reg_hits if r["verdict"] == "falsified" and float(r["score"]) >= 34.0), None)

    reasons_cn: list[str] = []
    if exact_fp_hits:
        verdict = "BLOCK_DUPLICATE"
        verdict_cn = "🔴 拦截：完全相同的实验设定此前已登记过，禁止换标题重跑"
        reasons_cn.append(
            f"此前于 {str(exact_fp_hits[0].get('ts') or '')[:10]} 已用完全相同的实验设定登记过「{exact_fp_hits[0].get('topic')}」，"
        )
    elif top_ap_score >= 34.0 or (top_ap_score >= 24.0 and bool(board_falsified_hits)) or top_falsified_reg is not None:
        verdict = "BLOCK_DUPLICATE"
        verdict_cn = "🔴 拦截：高度命中历史已证伪老坑，默认不重复投入"
        if ap_hits:
            reasons_cn.append(
                f"命中已淘汰雷区「{ap_hits[0]['title']}」（命中词：{'、'.join(ap_hits[0]['matched_terms'])}）。"
            )
        if top_falsified_reg:
            reasons_cn.append(f"命中已证伪历史报告「{top_falsified_reg['report_name']}」。")
    elif (
        ap_hits
        or top_ve_score >= 18.0
        or top_reg_score >= 28.0
        or exp_hits
        or prior_resolutions
        or matched_seals
        or board_active_hits
        or related_preflights
    ):
        verdict = "WARN_OVERLAP"
        verdict_cn = "已有相关记录，开题前先看哪些结论可以沿用"
        if ve_hits:
            reasons_cn.append(f"已有相近证实结论「{ve_hits[0]['title']}」，建议直接复用作对照基线、只验证真正新增的部分。")
        if ap_hits:
            reasons_cn.append(f"相近方向存在老坑「{ap_hits[0]['title']}」，设计规则时请直接绕开。")
        if matched_seals:
            reasons_cn.append(
                f"检测到 {len(matched_seals)} 份相关防偷看考卷曾拆封使用，同一样本池上的 2024–2026 历史成绩必须标为「已看历史探索」。"
            )
    else:
        verdict = "CLEAR_TO_RUN"
        verdict_cn = "🟢 已查记录中未找到明显相同的题目，登记前再核对共享研究进度中的版本。"
        reasons_cn.append("未命中既有证伪老坑、重复研究记录或并行撞车主线。")

    if exp_hits:
        prior = exp_hits[0]
        if prior.get("evidence_status") == "revision_unverified":
            reasons_cn.append("找到相近的历史研究，更正记录待核，暂不能引用其结论。")
        else:
            reasons_cn.append(f"相近研究留下的结论：{prior['one_liner_cn']} 先核对适用范围，只补本次新增的问题。")
    if prior_resolutions:
        prior_review = prior_resolutions[0]
        reasons_cn.append(f"先前的讨论已记下研究结果「{prior_review['question_cn']}」："
                          f"{prior_review['summary_cn']}。可按研究记录核对来源和限制。")
    if board_active_hits:
        reasons_cn.append(f"有窗口已登记相近任务：{board_active_hits[0]['text']}。先核对分工。")

    issues = [
        f"{_COVERAGE_LABELS_CN[key]}{_COVERAGE_PROBLEMS_CN[state]}"
        for key, state in source_coverage.items() if state in _COVERAGE_PROBLEMS_CN
    ]
    coverage = {"complete": not issues, "sources": source_coverage}
    if issues:
        if verdict == "CLEAR_TO_RUN":
            reasons_cn.clear()
        verdict = "BLOCK_INCOMPLETE"
        verdict_cn = "🔴 查重资料未核全，暂不能登记开题。"
        reasons_cn.insert(0, f"{'、'.join(issues)}。修复后重新查重。")
    elif verdict == "BLOCK_DUPLICATE":
        reasons_cn.append("如果确实换了全新数据源、全新标的池或实质不同机制，请补充差异说明后再登记开题。")

    # 选基领域诚实提醒（防止不知情把已看过的 2024–2026 选基池当成全新样本外）
    holdout_advisory_cn = ""
    if domain == "fund_selection" or any(k in query_text.lower() for k in ("选基", "主动基", "指增", "指数增强", "换基", "基金")):
        holdout_advisory_cn = (
            "防过拟合提示：国内既有选基池的 2024–2026 行情已被前 8 轮选基实验看过；"
            "新研究若复用同一基金池，这段成绩须如实标为「已看历史探索」，"
            "须叠加多起点错峰、随机打乱、清盘压力测试与未来真实净值考评账本共同验真。"
        )

    result = {
        "checked_at": datetime.now(UTC).isoformat(),
        "topic": topic,
        "domain": domain,
        "domain_label_cn": _DOMAIN_LABELS_CN.get(domain, domain),
        "family": family,
        "spec_fingerprint": spec_fp,
        "specification": {
            "universe": universe, "signal_or_rule": signal_or_rule, "horizon": horizon,
            "rebalance": rebalance, "benchmark": benchmark,
        },
        "coverage": coverage,
        "extracted_terms": terms[:12],
        "verdict": verdict,
        "verdict_cn": verdict_cn,
        "reasons_cn": reasons_cn,
        "holdout_advisory_cn": holdout_advisory_cn,
        "inventory": {
            "registry_reports_count": len(reg_entries),
            "anti_patterns_count": len(kb_doc.get("anti_patterns", [])),
            "verified_edges_count": len(kb_doc.get("verified_edges", [])),
            "experience_entries_count": len(exp_entries),
            "active_board_items_count": len(active_items) + len(board_falsified),
            "active_task_count": len(active_items),
            "holdout_seals_count": len(seals_doc),
            "family_trials_count": family_trials,
        },
        "hits": {
            "exact_fingerprints": exact_fp_hits[:5],
            "anti_patterns": ap_hits[:5],
            "verified_edges": ve_hits[:5],
            "registry_reports": reg_hits[:6],
            "experience_entries": exp_hits[:4],
            "prior_resolutions": prior_resolutions,
            "active_board_overlap": board_active_hits[:3],
            "active_board_falsified": board_falsified_hits[:3],
            "holdout_seals": matched_seals[:5],
            "related_preflights": related_preflights[:3],
        },
    }
    if include_chat_matches:
        evidence_found = bool(
            any(hit.get("evidence_status") != "revision_unverified" for hit in exp_hits)
            or prior_resolutions or chat_matches["already_falsified_hits"] or chat_matches["verified_edge_hits"]
        )
        chat_verdict = verdict
        chat_reasons = reasons_cn.copy()
        if verdict == "CLEAR_TO_RUN" and (evidence_found or chat_matches["registry_hits"]):
            chat_verdict = "WARN_OVERLAP"
            chat_reasons = ["讨论入口找到相近资料，先核对原题、研究范围和结论。"]
        result["chat_lookup"] = {
            **chat_matches, "experience_hits": exp_hits[:4], "active_task_hits": board_active_hits[:3],
            "preflight_verdict": chat_verdict, "preflight_reasons_cn": chat_reasons,
            "has_direct_prior_evidence": evidence_found, "coverage": coverage,
        }
    return result


def register_preflight_decision(
    preflight: dict[str, Any],
    *,
    universe: str = "",
    signal_or_rule: str = "",
    override_reason: str = "",
    repo_root: Path | None = None,
    lab_home: Path | None = None,
    review_store_dir: Path | None = None,
) -> dict[str, Any]:
    """登记前核对开题设定与现有底账，拒绝资料未核全或未经核对的结果。"""
    denied_coverage = {"registered": False, "error": "查重资料未核全或缺少有效的查重结果。请重新查重后再登记。"}
    coverage = preflight.get("coverage")
    specification = preflight.get("specification")
    verdict = preflight.get("verdict")
    spec_fields = ("universe", "signal_or_rule", "horizon", "rebalance", "benchmark")
    if (
        verdict not in ("CLEAR_TO_RUN", "WARN_OVERLAP", "BLOCK_DUPLICATE")
        or not isinstance(coverage, dict) or coverage.get("complete") is not True
        or not isinstance(specification, dict)
        or not all(isinstance(specification.get(key), str) for key in spec_fields)
        or not all(isinstance(preflight.get(key), str) for key in ("topic", "domain", "family"))
        or (universe and universe != specification["universe"])
        or (signal_or_rule and signal_or_rule != specification["signal_or_rule"])
    ):
        return denied_coverage

    home = _resolve_lab_home(lab_home)
    fresh = run_research_preflight(
        preflight["topic"], domain=preflight["domain"], family=preflight["family"],
        repo_root=repo_root, lab_home=home, review_store_dir=review_store_dir,
        **{key: specification[key] for key in spec_fields},
    )
    if not fresh["coverage"]["complete"]:
        return {**denied_coverage, "coverage": fresh["coverage"], "reasons_cn": fresh["reasons_cn"]}
    if not fresh["spec_fingerprint"] or fresh["spec_fingerprint"] != preflight.get("spec_fingerprint"):
        return denied_coverage

    override_reason = override_reason.strip()
    ledger_dir = home / "strategy_lab_ledger"
    attempts_path = ledger_dir / "attempts.jsonl"
    rec = {
        "ts": datetime.now(UTC).isoformat(),
        "action": "research_preflight",
        "split": "preflight",
        "domain": fresh["domain"],
        "family": fresh["family"],
        "topic": fresh["topic"],
        "universe": specification["universe"],
        "signal_or_rule": specification["signal_or_rule"],
        "spec_fingerprint": fresh["spec_fingerprint"],
        "verdict": fresh["verdict"],
        "override_reason": override_reason,
    }
    if fresh["verdict"] == "BLOCK_DUPLICATE" and not override_reason and not fresh["hits"]["exact_fingerprints"]:
        return {"registered": False, "error": "存在重复研究，登记前请填写与旧实验的实质区别。"}

    try:
        ledger_dir.mkdir(parents=True, exist_ok=True)
        with attempts_path.open("a+", encoding="utf-8") as handle:
            # A second window may append after the read. Use the ledger lock for the final check and write.
            fcntl.flock(handle, fcntl.LOCK_EX)
            ledger_coverage: dict[str, str] = {}
            attempts = _read_preflight_attempts(attempts_path, ledger_coverage, locked_file=handle)
            if any(state in _COVERAGE_PROBLEMS_CN for state in ledger_coverage.values()):
                return denied_coverage
            for existing in attempts:
                if (existing.get("action") == "research_preflight"
                        and existing.get("spec_fingerprint") == rec["spec_fingerprint"]
                        and (not override_reason or existing.get("override_reason") == override_reason)):
                    return {"registered": False, "already_registered": True, "record": existing}
            if fresh["verdict"] == "BLOCK_DUPLICATE" and not override_reason:
                return {"registered": False, "error": "存在重复研究，登记前请填写与旧实验的实质区别。"}
            handle.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        return {"registered": False, "error": "无法写入本机开题记录。"}
    return {"registered": True, "record": rec}


def audit_experiment_kb_coverage(
    repo_root: Path | None = None,
    *,
    cutoff_date: str = "2026-11-30",
) -> dict[str, Any]:
    """巡检生效日及之后新建的实验报告是否同步完成【总登记簿登记 + 反例/经验库回写】。"""
    root = _resolve_repo_root(repo_root)
    exp_dir = root / "docs" / "experiments"
    if not exp_dir.is_dir():
        return {"ok": True, "cutoff_date": cutoff_date, "checked": 0, "missing_registry": [], "missing_kb": []}

    reg_path = root / DEFAULT_REGISTRY_RELATIVE
    reg_entries: dict[str, Any] = {}
    if reg_path.is_file():
        try:
            reg_entries = json.loads(reg_path.read_text(encoding="utf-8")).get("entries") or {}
        except (OSError, ValueError):
            reg_entries = {}

    kb_doc = KnowledgeBase(root).load()
    kb_blob = json.dumps(kb_doc, ensure_ascii=False)
    kb_reports: set[str] = set()
    for bucket in ("anti_patterns", "verified_edges"):
        for item in kb_doc.get(bucket, []):
            rp = str(item.get("report") or "").strip()
            if rp:
                kb_reports.add(rp)

    date_re = re.compile(r"(\d{4}-\d{2}-\d{2})\.md$")
    checked = 0
    missing_registry: list[str] = []
    missing_kb: list[str] = []
    for md in sorted(exp_dir.glob("*.md")):
        m = date_re.search(md.name)
        if not m or m.group(1) < cutoff_date:
            continue
        checked += 1
        rel = f"docs/experiments/{md.name}"
        if rel not in reg_entries:
            missing_registry.append(rel)
        if rel not in kb_reports and md.name not in kb_blob:
            missing_kb.append(rel)

    return {
        "ok": (not missing_registry) and (not missing_kb),
        "cutoff_date": cutoff_date,
        "checked": checked,
        "missing_registry": missing_registry,
        "missing_kb": missing_kb,
    }
