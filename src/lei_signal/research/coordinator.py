"""Local multi-conversation research deduplication coordinator (SQLite WAL + FTS5)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from lei_signal.research.coord_guards import (
    clip_text as _clip,
    evaluate_tool_guard as _evaluate_tool_guard,
    evaluate_turn_guard as _evaluate_turn_guard,
)
from lei_signal.research.coord_taxonomy import (
    CONFLICT_SCORE_THRESHOLD,
    COORD_SYNONYM_GROUPS,
    NormalizedSlots,
    are_directions_opposite,
    build_fts_tokens,
    extract_domain_terms,
    extract_synonym_groups_and_tokens,
    normalize_research_slots,
    score_topic_overlap,
)
from lei_signal.research.dr_lowcost import DEFAULT_QUEUE_PATH, DONE_QUEUE_STAGES, _load_queue
from lei_signal.strategy_lab.knowledge_base import (
    DEFAULT_ACTIVE_BOARD_RELATIVE,
    DEFAULT_EXPERIENCE_RELATIVE,
    DEFAULT_KB_RELATIVE,
    DEFAULT_REGISTRY_RELATIVE,
    KnowledgeBase,
    _parse_active_board_items,
    run_research_preflight,
)

_WB_SPLIT_RE = re.compile(r"[\s,，。、；;：:！？!?（）()\[\]【】/+\-—_|与及和或并]+")
_WB_PREFIX_STRIP_RE = re.compile(
    r"^(?:\d+(?:只|个|条|项|轮|年|月)|节后|关于|针对|对于|实现|落地|验证|研究|测试|评估|分析|把|将|用|按|靠)+"
)
_WB_SUFFIX_STRIP_RE = re.compile(r"(?:的|了|吗|呢|吧|等)+$")
_WB_ASCII_ENTITY_RE = re.compile(r"(?<![A-Za-z0-9_])(?:[a-z][a-z0-9_]{2,31}|[A-Z]{2,8})(?![A-Za-z0-9_])")
_WB_SKIP_ASCII = frozenset({
    "lei_signal", "copilot", "portfolio", "research", "strategy_lab", "sqlite",
    "mode", "query_only", "true", "false", "none", "todo", "docs", "scripts", "raw",
})
_WB_GENERIC_TERMS = frozenset({
    "基金", "选基", "选股", "策略", "研究", "实验", "验证", "测试", "工具", "脚本",
    "方案", "规则", "效果", "操作", "系统", "市场", "数据", "历史", "收益", "风险",
    "对比", "模型", "指标", "因子", "组合", "资产", "投资", "股票", "指数", "分析",
    "评估", "检查", "回测", "报告", "实盘", "只读", "纯只读", "落地", "已落地",
})


def _build_writeback_keywords(topic: str, summary: str = "") -> list[str]:
    clean_topic = str(topic or "").strip()
    clean_summary = str(summary or "").strip()
    summary_head = clean_summary[:260]
    topic_low = clean_topic.lower()

    keywords: list[str] = []
    seen: set[str] = set()

    def _add(raw_term: str, *, max_len: int = 18) -> None:
        term = str(raw_term or "").strip()
        low = term.lower()
        if (
            len(term) < 2
            or len(term) > max_len
            or term.isdigit()
            or low in _WB_GENERIC_TERMS
            or low in _WB_SKIP_ASCII
            or low in seen
        ):
            return
        seen.add(low)
        keywords.append(term)

    _, topic_gids = extract_synonym_groups_and_tokens(clean_topic)
    matched_anchors: list[str] = []
    for gid in sorted(topic_gids):
        grp = COORD_SYNONYM_GROUPS[gid]
        _add(grp[0])
        hits = [kw for kw in grp if kw in topic_low]
        for kw in sorted(hits, key=len, reverse=True)[:2]:
            _add(kw)
            matched_anchors.append(kw)

    for term in extract_domain_terms(clean_topic):
        _add(term)
        matched_anchors.append(term)

    sorted_anchors = sorted(set(matched_anchors), key=len, reverse=True)
    for piece in _WB_SPLIT_RE.split(clean_topic):
        seg = _WB_SUFFIX_STRIP_RE.sub("", _WB_PREFIX_STRIP_RE.sub("", piece.strip())).strip()
        if not seg:
            continue
        _add(seg, max_len=16)
        if len(seg) > 6:
            seg_low = seg.lower()
            for anchor in sorted_anchors:
                if len(anchor) < 2 or anchor not in seg_low:
                    continue
                idx = seg_low.find(anchor)
                end = idx + len(anchor)
                if anchor.endswith("基") and seg[end : end + 1] == "金":
                    end += 1
                for part in (seg[:idx], seg[end:]):
                    part_clean = _WB_SUFFIX_STRIP_RE.sub("", _WB_PREFIX_STRIP_RE.sub("", part.strip())).strip()
                    if 2 <= len(part_clean) <= 10:
                        _add(part_clean, max_len=10)

    ascii_added = 0
    for m in _WB_ASCII_ENTITY_RE.finditer(f"{clean_topic} {summary_head}"):
        token = m.group(0)
        if "." in token:
            token = token.rsplit(".", 1)[-1]
        low = token.lower()
        if low in _WB_SKIP_ASCII or low in seen:
            continue
        if token.isupper() or "_" in token:
            before = len(keywords)
            _add(token, max_len=28)
            if len(keywords) > before:
                ascii_added += 1
                if ascii_added >= 3:
                    break

    if summary_head and len(keywords) < 14:
        _, sum_gids = extract_synonym_groups_and_tokens(summary_head)
        for gid in sorted(sum_gids - topic_gids):
            _add(COORD_SYNONYM_GROUPS[gid][0])
            if len(keywords) >= 14:
                break
    if summary_head and len(keywords) < 16:
        for term in extract_domain_terms(summary_head):
            _add(term)
            if len(keywords) >= 16:
                break

    if not keywords and clean_topic:
        keywords.append(clean_topic[:24])
    return keywords[:16]


DEFAULT_LEASE_TTL_MINUTES = 15
STOP_CAP_MINUTES = 5
SESSION_END_CAP_MINUTES = 2

_VALID_OUTCOMES = frozenset({"completed", "refuted", "abandoned"})
_VALID_SESSION_EVENTS = frozenset({"session_start", "stop", "session_end"})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _default_repo_root() -> Path:
    env_root = os.environ.get("LEI_REPO_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    return Path(__file__).resolve().parents[3]


def _default_lab_home() -> Path:
    env_home = os.environ.get("LEI_LAB_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".lei_signal_lab").resolve()


def resolve_coord_db_path(
    db_path: Path | str | None = None,
    *,
    lab_home: Path | None = None,
) -> Path:
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    env_db = os.environ.get("LEI_RESEARCH_COORD_DB")
    if env_db:
        return Path(env_db).expanduser().resolve()
    home = Path(lab_home).expanduser().resolve() if lab_home is not None else _default_lab_home()
    return home / "research-coordinator.sqlite3"


def resolve_coord_token_path(
    token_path: Path | str | None = None,
    *,
    lab_home: Path | None = None,
) -> Path:
    if token_path is not None:
        return Path(token_path).expanduser().resolve()
    env_tok = os.environ.get("LEI_RESEARCH_COORD_TOKEN")
    if env_tok:
        return Path(env_tok).expanduser().resolve()
    home = Path(lab_home).expanduser().resolve() if lab_home is not None else _default_lab_home()
    return home / "research-coordinator.token"


def resolve_wait_queue_path(queue_path: Path | str | None = None) -> Path:
    if queue_path is not None:
        return Path(queue_path).expanduser().resolve()
    env_q = os.environ.get("LEI_DR_WAIT_QUEUE")
    if env_q:
        return Path(env_q).expanduser().resolve()
    return DEFAULT_QUEUE_PATH


def ensure_local_token(
    token_path: Path | str | None = None,
    *,
    lab_home: Path | None = None,
) -> str:
    """Load or atomically generate a 0600 local bearer token."""
    path = resolve_coord_token_path(token_path, lab_home=lab_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            if (path.stat().st_mode & 0o777) != 0o600:
                os.chmod(path, 0o600)
            return token
    generated = secrets.token_urlsafe(32)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            if (path.stat().st_mode & 0o777) != 0o600:
                os.chmod(path, 0o600)
            return existing
        fd, tmp_name = tempfile.mkstemp(prefix=".token.", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(generated + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        return generated
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(generated + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, 0o600)
        return generated


def verify_local_token(
    candidate: str | None,
    *,
    token_path: Path | str | None = None,
    lab_home: Path | None = None,
) -> bool:
    expected = ensure_local_token(token_path, lab_home=lab_home)
    if not candidate:
        return False
    return hmac.compare_digest(candidate.strip(), expected)


def _extract_data_cutoff(text: str, report: str = "") -> str:
    for chunk in (text, report):
        if not chunk:
            continue
        for pat in (
            r"(?:截至|止于|至)\s*(20\d{2}[-年]\d{1,2}(?:[-月]\d{1,2}日?)?)",
            r"((?:19|20)\d{2}年?(?:\d{1,2}月)?\s*[至\-–~—]\s*(?:19|20)\d{2}(?:-\d{1,2}-\d{1,2}|年?(?:末|\d{1,2}月(?:\d{1,2}日)?)?))",
            r"(20\d{2}-\d{2}-\d{2})",
        ):
            m = re.search(pat, chunk)
            if m:
                return m.group(1).strip()
    return "见原实验报告"


class ResearchCoordinator:
    """SQLite-backed multi-conversation research claim, guard, and close coordinator."""

    def __init__(
        self,
        *,
        db_path: Path | str | None = None,
        token_path: Path | str | None = None,
        repo_root: Path | str | None = None,
        lab_home: Path | str | None = None,
        queue_path: Path | str | None = None,
        review_store_dir: Path | str | None = None,
    ) -> None:
        self.repo_root = Path(repo_root).expanduser().resolve() if repo_root else _default_repo_root()
        self.lab_home = Path(lab_home).expanduser().resolve() if lab_home else _default_lab_home()
        self.db_path = resolve_coord_db_path(db_path, lab_home=self.lab_home)
        self.token_path = resolve_coord_token_path(token_path, lab_home=self.lab_home)
        self.queue_path = resolve_wait_queue_path(queue_path)
        self.review_store_dir = (
            Path(review_store_dir).expanduser().resolve()
            if review_store_dir is not None
            else (self.lab_home / "review_sessions")
        )
        self._last_synced_fp: str = ""
        self._init_db()
        self.ensure_token()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=5.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _begin_immediate(self, conn: sqlite3.Connection) -> None:
        for attempt in range(5):
            try:
                conn.execute("BEGIN IMMEDIATE;")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 4:
                    raise
                time.sleep(0.02 * (attempt + 1))

    def _init_db(self) -> None:
        ddl_statements = (
            """
            CREATE TABLE IF NOT EXISTS research_leases (
                lease_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                client TEXT NOT NULL DEFAULT 'unknown',
                topic TEXT NOT NULL,
                universe_norm TEXT NOT NULL DEFAULT '',
                signal_norm TEXT NOT NULL DEFAULT '',
                direction_norm TEXT NOT NULL DEFAULT 'NEUTRAL',
                horizon_norm TEXT NOT NULL DEFAULT 'ANY',
                scope_norm TEXT NOT NULL DEFAULT 'general',
                slot_key TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                retest_trigger TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                heartbeat_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                override_reason TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}'
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_leases_status_exp ON research_leases(status, expires_at)",
            "CREATE INDEX IF NOT EXISTS idx_leases_slot_status ON research_leases(slot_key, status)",
            "CREATE INDEX IF NOT EXISTS idx_leases_conv_status ON research_leases(conversation_id, status)",
            """
            CREATE TABLE IF NOT EXISTS turn_injections (
                conversation_id TEXT NOT NULL,
                digest_hash TEXT NOT NULL,
                injected_at TEXT NOT NULL,
                PRIMARY KEY (conversation_id, digest_hash)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS coord_sessions (
                conversation_id TEXT PRIMARY KEY,
                client TEXT NOT NULL DEFAULT 'unknown',
                workspace TEXT NOT NULL DEFAULT '',
                started_at TEXT NOT NULL,
                last_event TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS coord_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS coord_search_fts USING fts5(
                doc_id UNINDEXED,
                source_type UNINDEXED,
                slot_key UNINDEXED,
                title,
                body,
                tokens,
                tokenize='unicode61'
            )
            """,
        )
        conn = self._connect()
        try:
            self._begin_immediate(conn)
            for stmt in ddl_statements:
                conn.execute(stmt)
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def ensure_token(self) -> str:
        return ensure_local_token(self.token_path, lab_home=self.lab_home)

    def verify_token(self, candidate: str | None) -> bool:
        return verify_local_token(candidate, token_path=self.token_path, lab_home=self.lab_home)

    def _source_files_fingerprint(self) -> str:
        paths = (
            self.repo_root / DEFAULT_KB_RELATIVE,
            self.repo_root / DEFAULT_REGISTRY_RELATIVE,
            self.repo_root / DEFAULT_EXPERIENCE_RELATIVE,
            self.repo_root / DEFAULT_ACTIVE_BOARD_RELATIVE,
            self.lab_home / "strategy_lab_ledger" / "holdout_seals.json",
            self.review_store_dir / "research_resolutions.json",
            self.queue_path,
        )
        parts: list[str] = []
        for p in paths:
            try:
                st = p.stat()
                parts.append(f"{p.name}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                parts.append(f"{p.name}:missing")
        return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()

    def _load_active_wait_queue_jobs(self) -> list[dict[str, Any]]:
        data = _load_queue(self.queue_path)
        active: list[dict[str, Any]] = []
        for job in data.get("jobs", {}).values():
            if not isinstance(job, dict):
                continue
            stage = str(job.get("stage", "")).strip()
            if stage in DONE_QUEUE_STAGES:
                continue
            active.append(
                {
                    "job_id": str(job.get("job_id", "")),
                    "topic": str(job.get("topic", "")),
                    "stage": stage,
                    "url": str(job.get("url", "")),
                    "next_check_at": job.get("next_check_at"),
                }
            )
        active.sort(key=lambda item: item["job_id"])
        return active

    def sync_fts_index(self, *, force: bool = False) -> bool:
        """Incrementally sync the 6 external sources + wait queue into FTS5 when source files change."""
        fp = self._source_files_fingerprint()
        if not force and fp == self._last_synced_fp:
            return False
        conn = self._connect()
        try:
            row = conn.execute("SELECT value FROM coord_meta WHERE key = 'sources_fp'").fetchone()
            if not force and row is not None and row["value"] == fp:
                self._last_synced_fp = fp
                return False

            docs: list[tuple[str, str, str, str, str, str]] = []

            kb_path = self.repo_root / DEFAULT_KB_RELATIVE
            if kb_path.is_file():
                try:
                    kb = json.loads(kb_path.read_text(encoding="utf-8"))
                    for bucket, stype in (("anti_patterns", "anti_pattern"), ("verified_edges", "verified_edge")):
                        for item in kb.get(bucket, []):
                            if not isinstance(item, dict) or not item.get("title"):
                                continue
                            title = str(item.get("title", ""))
                            kw_str = " ".join(str(k) for k in (item.get("keywords") or []))
                            body = " ".join(
                                str(item.get(k, ""))
                                for k in ("scope", "evidence", "economic_reason", "boundary", "retest_trigger", "report")
                            )
                            slots = normalize_research_slots(f"{title} {kw_str}", scope=str(item.get("domain", "")))
                            docs.append((
                                f"{stype}:{item.get('id', title[:32])}",
                                stype,
                                slots.slot_key,
                                title,
                                _clip(body, 600),
                                build_fts_tokens(f"{title} {kw_str} {body[:260]}", slots),
                            ))
                except (OSError, ValueError):
                    pass

            reg_path = self.repo_root / DEFAULT_REGISTRY_RELATIVE
            if reg_path.is_file():
                try:
                    reg = json.loads(reg_path.read_text(encoding="utf-8")).get("entries") or {}
                    if isinstance(reg, dict):
                        for rel, meta in reg.items():
                            if not isinstance(meta, dict):
                                continue
                            title = f"{Path(rel).name} {meta.get('oneLiner', '')}".strip()
                            verdict = str(meta.get("verdict", ""))
                            stype = "registry_falsified" if verdict == "falsified" else "registry"
                            slots = normalize_research_slots(title, scope=str(meta.get("category", "")))
                            docs.append((
                                f"reg:{rel}",
                                stype,
                                slots.slot_key,
                                _clip(title, 200),
                                f"{verdict} {meta.get('category', '')}".strip(),
                                build_fts_tokens(title, slots),
                            ))
                except (OSError, ValueError):
                    pass

            exp_path = self.repo_root / DEFAULT_EXPERIENCE_RELATIVE
            if exp_path.is_file():
                try:
                    entries = json.loads(exp_path.read_text(encoding="utf-8")).get("entries") or []
                    for entry in entries:
                        if not isinstance(entry, dict) or not entry.get("one_liner_cn"):
                            continue
                        title = str(entry.get("one_liner_cn", ""))
                        slots = normalize_research_slots(title)
                        docs.append((
                            f"exp:{entry.get('id', '')}",
                            "experience",
                            slots.slot_key,
                            _clip(title, 220),
                            str(entry.get("report", "")),
                            build_fts_tokens(title, slots),
                        ))
                except (OSError, ValueError):
                    pass

            board_path = self.repo_root / DEFAULT_ACTIVE_BOARD_RELATIVE
            if board_path.is_file():
                try:
                    active_items, falsified_items, _ = _parse_active_board_items(
                        board_path.read_text(encoding="utf-8")
                    )
                    for idx, txt in enumerate(active_items):
                        slots = normalize_research_slots(txt)
                        docs.append((
                            f"board_active:{idx}",
                            "active_board",
                            slots.slot_key,
                            _clip(txt, 200),
                            "",
                            build_fts_tokens(txt, slots),
                        ))
                    for idx, txt in enumerate(falsified_items):
                        slots = normalize_research_slots(txt)
                        docs.append((
                            f"board_falsified:{idx}",
                            "board_falsified",
                            slots.slot_key,
                            _clip(txt, 200),
                            "",
                            build_fts_tokens(txt, slots),
                        ))
                except OSError:
                    pass

            seals_path = self.lab_home / "strategy_lab_ledger" / "holdout_seals.json"
            if seals_path.is_file():
                try:
                    seals = json.loads(seals_path.read_text(encoding="utf-8"))
                    if isinstance(seals, dict):
                        for skey, srec in seals.items():
                            if not isinstance(srec, dict):
                                continue
                            fam = str(srec.get("family") or skey)
                            slots = normalize_research_slots(fam)
                            docs.append((
                                f"seal:{skey}",
                                "holdout_seal",
                                slots.slot_key,
                                fam,
                                str(srec.get("status", "")),
                                build_fts_tokens(f"{skey} {fam}", slots),
                            ))
                except (OSError, ValueError):
                    pass

            res_path = self.review_store_dir / "research_resolutions.json"
            if res_path.is_file():
                try:
                    resolutions = json.loads(res_path.read_text(encoding="utf-8")).get("resolutions") or []
                    for idx, r in enumerate(resolutions):
                        if not isinstance(r, dict) or not r.get("question_cn"):
                            continue
                        title = str(r.get("question_cn", ""))
                        body = str(r.get("summary_cn", ""))
                        slots = normalize_research_slots(title)
                        docs.append((
                            f"res:{r.get('resolution_id', idx)}",
                            "prior_resolution",
                            slots.slot_key,
                            _clip(title, 200),
                            _clip(body, 260),
                            build_fts_tokens(f"{title} {body}", slots),
                        ))
                except (OSError, ValueError):
                    pass

            for job in self._load_active_wait_queue_jobs():
                topic = job["topic"]
                slots = normalize_research_slots(topic, scope="deep_research")
                docs.append((
                    f"drq:{job['job_id']}",
                    "dr_wait_queue",
                    slots.slot_key,
                    topic,
                    f"{job['stage']} {job['url']}".strip(),
                    build_fts_tokens(f"{topic} {job['job_id']}", slots),
                ))

            self._begin_immediate(conn)
            conn.execute(
                "DELETE FROM coord_search_fts WHERE source_type NOT IN ('active_lease', 'refuted_lease')"
            )
            conn.executemany(
                "INSERT INTO coord_search_fts(doc_id, source_type, slot_key, title, body, tokens) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                docs,
            )
            conn.execute(
                "INSERT INTO coord_meta(key, value) VALUES ('sources_fp', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (fp,),
            )
            conn.execute("COMMIT;")
            self._last_synced_fp = fp
            return True
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _upsert_lease_fts(
        self,
        conn: sqlite3.Connection,
        *,
        lease_id: str,
        source_type: str,
        slot_key: str,
        topic: str,
        body: str,
        slots: NormalizedSlots,
    ) -> None:
        conn.execute("DELETE FROM coord_search_fts WHERE doc_id = ?", (f"lease:{lease_id}",))
        conn.execute(
            "INSERT INTO coord_search_fts(doc_id, source_type, slot_key, title, body, tokens) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                f"lease:{lease_id}",
                source_type,
                slot_key,
                topic,
                _clip(body, 400),
                build_fts_tokens(f"{topic} {body}", slots),
            ),
        )

    def _expire_stale_leases(self, conn: sqlite3.Connection, now_iso: str) -> int:
        stale_ids = [
            row["lease_id"]
            for row in conn.execute(
                "SELECT lease_id FROM research_leases WHERE status = 'active' AND expires_at <= ?",
                (now_iso,),
            ).fetchall()
        ]
        if not stale_ids:
            return 0
        conn.execute(
            "UPDATE research_leases SET status = 'expired' WHERE status = 'active' AND expires_at <= ?",
            (now_iso,),
        )
        conn.executemany(
            "DELETE FROM coord_search_fts WHERE doc_id = ?",
            [(f"lease:{lid}",) for lid in stale_ids],
        )
        return len(stale_ids)

    def _query_fts(
        self,
        conn: sqlite3.Connection,
        text: str,
        slots: NormalizedSlots,
        *,
        source_types: tuple[str, ...] | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        tok_str = build_fts_tokens(text, slots)
        terms = [t for t in tok_str.split() if len(t) >= 2 and re.fullmatch(r"[\w\u4e00-\u9fff]+", t)]
        if not terms:
            return []
        fts_query = " OR ".join(terms[:24])
        try:
            if source_types:
                placeholders = ",".join("?" for _ in source_types)
                rows = conn.execute(
                    f"SELECT doc_id, source_type, slot_key, title, body "
                    f"FROM coord_search_fts WHERE coord_search_fts MATCH ? "
                    f"AND source_type IN ({placeholders}) ORDER BY bm25(coord_search_fts) LIMIT ?",
                    (fts_query, *source_types, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT doc_id, source_type, slot_key, title, body "
                    "FROM coord_search_fts WHERE coord_search_fts MATCH ? "
                    "ORDER BY bm25(coord_search_fts) LIMIT ?",
                    (fts_query, limit),
                ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [dict(r) for r in rows]

    def research_claim(
        self,
        topic: str,
        *,
        universe: str = "",
        signal: str = "",
        scope: str = "",
        horizon: str = "",
        conversation_id: str = "",
        client: str = "unknown",
        dry_run: bool = False,
        override_reason: str = "",
        ttl_minutes: int = DEFAULT_LEASE_TTL_MINUTES,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        clean_topic = str(topic or "").strip()
        if not clean_topic:
            raise ValueError("topic 不能为空")

        ts = now or _utc_now()
        now_iso = _iso_utc(ts)
        exp_iso = _iso_utc(ts + timedelta(minutes=max(1, min(int(ttl_minutes), 60))))
        conv_id = str(conversation_id or "").strip()
        cli = str(client or "unknown").strip() or "unknown"
        override = str(override_reason or "").strip()
        is_takeover = override.lower() == "takeover" or override.lower().startswith("takeover:")

        slots = normalize_research_slots(
            clean_topic, universe=universe, signal=signal, horizon=horizon, scope=scope
        )
        query_text = " ".join(x for x in (clean_topic, universe, signal) if str(x or "").strip())

        # Sources 1-6: existing knowledge_base 6-source preflight
        preflight = run_research_preflight(
            clean_topic,
            domain=slots.scope_norm if slots.scope_norm in {
                "fund_selection", "macro_timing", "sector_rotation", "stock_selection", "portfolio"
            } else "all",
            universe=universe,
            signal_or_rule=signal,
            horizon=horizon,
            repo_root=self.repo_root,
            lab_home=self.lab_home,
            review_store_dir=self.review_store_dir,
        )

        # Source 8: external Deep Research wait queue
        wait_queue_jobs = self._load_active_wait_queue_jobs()
        queue_conflicts: list[dict[str, Any]] = []
        for job in wait_queue_jobs:
            job_slots = normalize_research_slots(job["topic"], scope="deep_research")
            score, opposite = score_topic_overlap(
                query_text,
                f"{job['topic']} {job['job_id']}",
                query_slots=slots,
                candidate_slots=job_slots,
            )
            if not opposite and (job_slots.slot_key == slots.slot_key or score >= CONFLICT_SCORE_THRESHOLD):
                queue_conflicts.append({**job, "score": score})
        queue_conflicts.sort(key=lambda item: -float(item["score"]))

        # Inspect refuted candidates from sources 1-6 (filtering out opposite-direction / disjoint-signal false blocks)
        hits = preflight.get("hits") or {}
        refuted_hit: dict[str, Any] | None = None
        opposite_notes: list[str] = []

        exact_fps = hits.get("exact_fingerprints") or []
        if exact_fps:
            fp0 = exact_fps[0]
            refuted_hit = {
                "id": f"fp:{fp0.get('spec_fingerprint', '')}",
                "cause": f"完全相同的实验设定已登记过：{fp0.get('topic', '')}",
                "data_cutoff": str(fp0.get("ts") or "")[:10] or "见本机试错记录",
                "retest_trigger": "须更换机制、标的池或数据源，并传入 override_reason 说明差异。",
            }

        if refuted_hit is None:
            for ap in hits.get("anti_patterns") or []:
                kw_str = " ".join(str(k) for k in (ap.get("keywords") or []))
                ap_text = f"{ap.get('title', '')} {kw_str} {ap.get('economic_reason', '')}"
                ov_score, opposite = score_topic_overlap(query_text, ap_text, query_slots=slots)
                if opposite:
                    opposite_notes.append(f"反方向已有反例「{_clip(ap.get('title', ''), 48)}」")
                    continue
                kb_score = float(ap.get("score") or 0.0)
                if (ov_score >= CONFLICT_SCORE_THRESHOLD and kb_score >= 22.0) or (
                    kb_score >= 52.0 and ov_score >= 30.0
                ):
                    refuted_hit = {
                        "id": str(ap.get("id") or ""),
                        "cause": _clip(
                            f"{ap.get('title', '')}（{ap.get('economic_reason') or ap.get('evidence') or '已淘汰'}）",
                            130,
                        ),
                        "data_cutoff": _extract_data_cutoff(
                            f"{ap.get('scope', '')} {ap.get('evidence', '')}", str(ap.get("report", ""))
                        ),
                        "retest_trigger": _clip(
                            str(ap.get("retest_trigger") or "须更换新机制、新数据源或扩展跨周期样本，传 override_reason 放行。"),
                            90,
                        ),
                    }
                    break

        if refuted_hit is None:
            for reg in hits.get("registry_reports") or []:
                if reg.get("verdict") != "falsified":
                    continue
                reg_text = f"{reg.get('report_name', '')} {reg.get('one_liner', '')}"
                ov_score, opposite = score_topic_overlap(query_text, reg_text, query_slots=slots)
                if opposite:
                    opposite_notes.append(f"反方向旧报告「{_clip(reg.get('report_name', ''), 42)}」")
                    continue
                reg_score = float(reg.get("score") or 0.0)
                if ov_score >= CONFLICT_SCORE_THRESHOLD or (reg_score >= 52.0 and ov_score >= 30.0):
                    refuted_hit = {
                        "id": str(reg.get("path") or reg.get("report_name") or ""),
                        "cause": _clip(f"{reg.get('report_name', '')}：{reg.get('one_liner', '已证伪')}", 130),
                        "data_cutoff": _extract_data_cutoff(str(reg.get("one_liner", "")), str(reg.get("path", ""))),
                        "retest_trigger": "须有新数据或新机制变化，传 override_reason 说明后放行。",
                    }
                    break

        # Atomic Source 7 + lease grant inside BEGIN IMMEDIATE
        conn = self._connect()
        try:
            self._begin_immediate(conn)
            self._expire_stale_leases(conn, now_iso)

            active_rows = conn.execute(
                "SELECT * FROM research_leases WHERE status = 'active' ORDER BY created_at ASC"
            ).fetchall()

            same_conv_lease: sqlite3.Row | None = None
            conflicting_leases: list[dict[str, Any]] = []
            similar_leases: list[dict[str, Any]] = []

            for row in active_rows:
                row_slots = NormalizedSlots(
                    universe_norm=row["universe_norm"],
                    signal_norm=row["signal_norm"],
                    direction_norm=row["direction_norm"],
                    horizon_norm=row["horizon_norm"],
                    scope_norm=row["scope_norm"],
                    slot_key=row["slot_key"],
                )
                opposite = are_directions_opposite(slots.direction_norm, row_slots.direction_norm)
                exact_slot = row["slot_key"] == slots.slot_key and not opposite
                ov_score, _ = score_topic_overlap(
                    query_text, row["topic"], query_slots=slots, candidate_slots=row_slots
                )

                if conv_id and row["conversation_id"] == conv_id and not opposite and (exact_slot or ov_score >= CONFLICT_SCORE_THRESHOLD):
                    same_conv_lease = row
                    continue

                if not opposite and (exact_slot or ov_score >= CONFLICT_SCORE_THRESHOLD):
                    conflicting_leases.append(
                        {
                            "lease_id": row["lease_id"],
                            "conversation_id": row["conversation_id"],
                            "client": row["client"],
                            "topic": row["topic"],
                            "slot_key": row["slot_key"],
                            "expires_at": row["expires_at"],
                            "score": 100.0 if exact_slot else ov_score,
                        }
                    )
                elif ov_score >= 30.0:
                    similar_leases.append(
                        {"lease_id": row["lease_id"], "topic": row["topic"], "opposite": opposite}
                    )

            # Check recently closed refuted leases in SQLite (covers closed-but-not-yet-in-KB refutations)
            if refuted_hit is None:
                refuted_rows = conn.execute(
                    "SELECT * FROM research_leases WHERE status = 'refuted' ORDER BY heartbeat_at DESC LIMIT 50"
                ).fetchall()
                for rrow in refuted_rows:
                    r_slots = NormalizedSlots(
                        universe_norm=rrow["universe_norm"],
                        signal_norm=rrow["signal_norm"],
                        direction_norm=rrow["direction_norm"],
                        horizon_norm=rrow["horizon_norm"],
                        scope_norm=rrow["scope_norm"],
                        slot_key=rrow["slot_key"],
                    )
                    opposite = are_directions_opposite(slots.direction_norm, r_slots.direction_norm)
                    if opposite:
                        continue
                    exact_slot = rrow["slot_key"] == slots.slot_key
                    ov_score, _ = score_topic_overlap(
                        query_text, rrow["topic"], query_slots=slots, candidate_slots=r_slots
                    )
                    if exact_slot or ov_score >= CONFLICT_SCORE_THRESHOLD:
                        refuted_hit = {
                            "id": rrow["lease_id"],
                            "cause": _clip(f"{rrow['topic']}：{rrow['summary'] or '近期实验已证伪'}", 130),
                            "data_cutoff": str(rrow["heartbeat_at"])[:10],
                            "retest_trigger": _clip(
                                rrow["retest_trigger"] or "须提供新机制或新数据，传 override_reason 放行。",
                                90,
                            ),
                        }
                        break

            # 1) Same conversation renewing its own active lease
            if same_conv_lease is not None and not conflicting_leases:
                if not dry_run:
                    conn.execute(
                        "UPDATE research_leases SET heartbeat_at = ?, expires_at = ? WHERE lease_id = ?",
                        (now_iso, exp_iso, same_conv_lease["lease_id"]),
                    )
                conn.execute("COMMIT;")
                return {
                    "decision": "ALLOW",
                    "allowed": True,
                    "renewed": True,
                    "dry_run": bool(dry_run),
                    "lease_id": None if dry_run else same_conv_lease["lease_id"],
                    "slot_key": slots.slot_key,
                    "expires_at": exp_iso,
                    "msg": "已续期当前会话 15 分钟研究占位。",
                }

            # 2) In-flight conflict: other active lease or pending external DR wait-queue job
            if conflicting_leases and not is_takeover:
                top = sorted(conflicting_leases, key=lambda x: -float(x["score"]))[0]
                conn.execute("COMMIT;")
                return {
                    "decision": "BLOCK_IN_FLIGHT",
                    "allowed": False,
                    "dry_run": bool(dry_run),
                    "lease_id": None,
                    "slot_key": slots.slot_key,
                    "conflict": {
                        "source": "active_lease",
                        "id": top["lease_id"],
                        "owner": f"{top['client']}:{top['conversation_id'] or 'anon'}",
                        "topic": _clip(top["topic"], 80),
                        "expires_at": top["expires_at"],
                    },
                    "msg": f"硬拦：与在途占位「{_clip(top['topic'], 45)}」冲突（持有者 {top['client']}）；如确需接管请传 override_reason='takeover'。",
                }

            if queue_conflicts and not is_takeover:
                top_q = queue_conflicts[0]
                conn.execute("COMMIT;")
                return {
                    "decision": "BLOCK_IN_FLIGHT",
                    "allowed": False,
                    "dry_run": bool(dry_run),
                    "lease_id": None,
                    "slot_key": slots.slot_key,
                    "conflict": {
                        "source": "dr_wait_queue",
                        "id": top_q["job_id"],
                        "stage": top_q["stage"],
                        "topic": _clip(top_q["topic"], 80),
                        "url": top_q["url"],
                    },
                    "msg": f"硬拦：待收外部深度研究单「{_clip(top_q['topic'], 45)}」仍在队列（{top_q['stage']}），请先批查原单状态勿重发。",
                }

            # 3) Exact refuted hit (soft block unless non-empty override_reason explains new mechanism/data)
            if refuted_hit is not None and not override:
                conn.execute("COMMIT;")
                three_line = (
                    f"1. 死因：{refuted_hit['cause']}\n"
                    f"2. 数据截止：{refuted_hit['data_cutoff']}\n"
                    f"3. 重测条件：{refuted_hit['retest_trigger']}"
                )
                return {
                    "decision": "BLOCK_REFUTED_EXACT",
                    "allowed": False,
                    "dry_run": bool(dry_run),
                    "lease_id": None,
                    "slot_key": slots.slot_key,
                    "refuted": refuted_hit,
                    "msg": three_line,
                }

            # Takeover existing conflicting leases if requested
            if conflicting_leases and is_takeover and not dry_run:
                for item in conflicting_leases:
                    conn.execute(
                        "UPDATE research_leases SET status = 'taken_over', expires_at = ?, "
                        "summary = ? WHERE lease_id = ?",
                        (now_iso, f"taken_over by {cli}:{conv_id or 'anon'}", item["lease_id"]),
                    )
                    conn.execute(
                        "DELETE FROM coord_search_fts WHERE doc_id = ?",
                        (f"lease:{item['lease_id']}",),
                    )

            # Build concise similarity hint (<= 80 tokens)
            hint_parts: list[str] = []
            ve_hits = hits.get("verified_edges") or []
            exp_hits = hits.get("experience_entries") or []
            prior_res = hits.get("prior_resolutions") or []
            board_ov = hits.get("active_board_overlap") or []
            seals = hits.get("holdout_seals") or []
            reg_hits = hits.get("registry_reports") or []

            if ve_hits:
                hint_parts.append(f"相近经验「{_clip(ve_hits[0].get('title', ''), 36)}」")
            elif exp_hits:
                hint_parts.append(f"历史结论「{_clip(exp_hits[0].get('one_liner_cn', ''), 36)}」")
            elif prior_res:
                hint_parts.append(f"过往讨论「{_clip(prior_res[0].get('question_cn', ''), 36)}」")
            elif reg_hits:
                hint_parts.append(f"相近报告「{_clip(reg_hits[0].get('report_name', ''), 36)}」")
            elif board_ov:
                hint_parts.append(f"进度板相近项「{_clip(board_ov[0].get('text', ''), 36)}」")
            elif similar_leases:
                hint_parts.append(f"相近在途「{_clip(similar_leases[0]['topic'], 36)}」")
            elif opposite_notes:
                hint_parts.append(opposite_notes[0])
            if seals and len(hint_parts) < 2:
                hint_parts.append(f"相关闭卷已开封({len(seals)}份)")

            decision = "WARN_SIMILAR" if hint_parts else "ALLOW"
            hint_line = (
                _clip("提示：" + "；".join(hint_parts) + "，建议聚焦新增差异。", 96)
                if hint_parts
                else ""
            )

            lease_id: str | None = None
            if not dry_run:
                lease_id = f"ls-{uuid.uuid4().hex[:12]}"
                meta = {
                    "override_applied": bool(override and (refuted_hit is not None or is_takeover)),
                    "universe_raw": universe,
                    "signal_raw": signal,
                }
                conn.execute(
                    """
                    INSERT INTO research_leases (
                        lease_id, conversation_id, client, topic,
                        universe_norm, signal_norm, direction_norm, horizon_norm, scope_norm,
                        slot_key, status, summary, retest_trigger,
                        created_at, heartbeat_at, expires_at, override_reason, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', '', '', ?, ?, ?, ?, ?)
                    """,
                    (
                        lease_id,
                        conv_id or f"anon-{lease_id}",
                        cli,
                        clean_topic,
                        slots.universe_norm,
                        slots.signal_norm,
                        slots.direction_norm,
                        slots.horizon_norm,
                        slots.scope_norm,
                        slots.slot_key,
                        now_iso,
                        now_iso,
                        exp_iso,
                        override,
                        json.dumps(meta, ensure_ascii=False),
                    ),
                )
                self._upsert_lease_fts(
                    conn,
                    lease_id=lease_id,
                    source_type="active_lease",
                    slot_key=slots.slot_key,
                    topic=clean_topic,
                    body=f"{cli} {slots.scope_norm}",
                    slots=slots,
                )

            conn.execute("COMMIT;")
            out: dict[str, Any] = {
                "decision": decision,
                "allowed": True,
                "dry_run": bool(dry_run),
                "lease_id": lease_id,
                "slot_key": slots.slot_key,
                "expires_at": exp_iso,
                "msg": "仅演练未占坑。" if dry_run else "已领15分钟研究占位，结案调 research_close。",
            }
            if hint_line:
                out["hint"] = hint_line
            if override and (refuted_hit is not None or is_takeover):
                out["override_applied"] = True
            return out
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def research_close(
        self,
        lease_id: str,
        outcome: str,
        summary: str,
        *,
        retest_trigger: str = "",
        writeback: str | dict[str, Any] | bool | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        lid = str(lease_id or "").strip()
        out_val = str(outcome or "").strip().lower()
        clean_summary = str(summary or "").strip()
        clean_trigger = str(retest_trigger or "").strip()
        if not lid:
            raise ValueError("lease_id 不能为空")
        if out_val not in _VALID_OUTCOMES:
            raise ValueError(f"outcome 必须是 {sorted(_VALID_OUTCOMES)} 之一")
        if not clean_summary:
            raise ValueError("summary 不能为空")
        # Validate writeback target BEFORE closing/committing the lease.
        resolved_wb = self._resolve_writeback_target(out_val, writeback)

        ts = now or _utc_now()
        now_iso = _iso_utc(ts)

        conn = self._connect()
        try:
            self._begin_immediate(conn)
            row = conn.execute(
                "SELECT * FROM research_leases WHERE lease_id = ?", (lid,)
            ).fetchone()
            if row is None:
                conn.execute("COMMIT;")
                return {"closed": False, "error": f"未找到研究占位：{lid}"}

            conn.execute(
                """
                UPDATE research_leases
                SET status = ?, summary = ?, retest_trigger = ?, heartbeat_at = ?, expires_at = ?
                WHERE lease_id = ?
                """,
                (out_val, clean_summary, clean_trigger, now_iso, now_iso, lid),
            )
            conn.execute("DELETE FROM coord_search_fts WHERE doc_id = ?", (f"lease:{lid}",))
            if out_val == "refuted":
                r_slots = NormalizedSlots(
                    universe_norm=row["universe_norm"],
                    signal_norm=row["signal_norm"],
                    direction_norm=row["direction_norm"],
                    horizon_norm=row["horizon_norm"],
                    scope_norm=row["scope_norm"],
                    slot_key=row["slot_key"],
                )
                self._upsert_lease_fts(
                    conn,
                    lease_id=lid,
                    source_type="refuted_lease",
                    slot_key=row["slot_key"],
                    topic=row["topic"],
                    body=f"{clean_summary} {clean_trigger}".strip(),
                    slots=r_slots,
                )
            conn.execute("COMMIT;")
            lease_data = dict(row)
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

        wb_result = self._perform_writeback(
            lease_data=lease_data,
            summary=clean_summary,
            retest_trigger=clean_trigger,
            resolved_wb=resolved_wb,
            now=ts,
        )
        res: dict[str, Any] = {
            "closed": True,
            "lease_id": lid,
            "outcome": out_val,
            "slot_key": lease_data["slot_key"],
        }
        if wb_result is not None:
            res["writeback"] = wb_result
        return res

    def _resolve_writeback_target(
        self, outcome: str, writeback: str | dict[str, Any] | bool | None
    ) -> tuple[str, dict[str, Any]] | None:
        if writeback is None or writeback is False or outcome == "abandoned":
            return None
        wb_spec: dict[str, Any] = {}
        if isinstance(writeback, bool):
            target = "anti_pattern" if outcome == "refuted" else "verified_edge"
        elif isinstance(writeback, str):
            raw = writeback.strip().lower()
            if raw in {"", "none", "false"}:
                return None
            target = raw
        elif isinstance(writeback, dict):
            wb_spec = dict(writeback)
            target = str(wb_spec.get("target") or wb_spec.get("bucket") or "").strip().lower()
            if not target:
                target = "anti_pattern" if outcome == "refuted" else "verified_edge"
        else:
            raise ValueError(f"不支持的回写目标类型: {type(writeback).__name__}")

        if target in {"anti_pattern", "anti_patterns", "refuted"}:
            return "anti_patterns", wb_spec
        if target in {"verified_edge", "verified_edges", "experience", "completed"}:
            return "verified_edges", wb_spec
        raise ValueError(f"不支持的回写目标: {target}")

    def _perform_writeback(
        self,
        *,
        lease_data: dict[str, Any],
        summary: str,
        retest_trigger: str,
        resolved_wb: tuple[str, dict[str, Any]] | None,
        now: datetime,
    ) -> dict[str, Any] | None:
        if resolved_wb is None:
            return None
        bucket, wb_spec = resolved_wb

        topic = str(wb_spec.get("title") or lease_data["topic"])
        evidence_text = str(wb_spec.get("evidence") or summary)
        default_keywords = _build_writeback_keywords(topic, evidence_text)
        entry_id = str(
            wb_spec.get("id")
            or f"{'ap' if bucket == 'anti_patterns' else 've'}-coord-{lease_data['lease_id'].removeprefix('ls-')}-{now.strftime('%Y%m%d')}"
        )
        entry: dict[str, Any] = {
            "id": entry_id,
            "domain": str(wb_spec.get("domain") or lease_data["scope_norm"] or "general"),
            "title": topic,
            "keywords": list(wb_spec.get("keywords") or default_keywords),
            "scope": str(wb_spec.get("scope") or f"协调站结案回写（{now.strftime('%Y-%m-%d')}）"),
            "evidence": evidence_text,
            "report": str(wb_spec.get("report") or ""),
            "status": "permanently_eliminated" if bucket == "anti_patterns" else "verified_edge",
        }
        if bucket == "anti_patterns":
            entry["economic_reason"] = str(wb_spec.get("economic_reason") or summary)
            if retest_trigger:
                entry["retest_trigger"] = retest_trigger
        else:
            entry["boundary"] = str(wb_spec.get("boundary") or retest_trigger or summary)

        kb = KnowledgeBase(repo_root=self.repo_root)
        kb.record_entry(bucket, entry)
        return {"written": True, "bucket": bucket, "entry_id": entry_id}

    def heartbeat(
        self,
        conversation_id: str,
        *,
        extend_minutes: int = DEFAULT_LEASE_TTL_MINUTES,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        conv_id = str(conversation_id or "").strip()
        if not conv_id:
            return {"ok": True, "conversation_id": "", "renewed": 0}
        ts = now or _utc_now()
        now_iso = _iso_utc(ts)
        exp_iso = _iso_utc(ts + timedelta(minutes=max(1, min(int(extend_minutes), 60))))
        conn = self._connect()
        try:
            self._begin_immediate(conn)
            self._expire_stale_leases(conn, now_iso)
            cur = conn.execute(
                "UPDATE research_leases SET heartbeat_at = ?, expires_at = ? "
                "WHERE conversation_id = ? AND status = 'active'",
                (now_iso, exp_iso, conv_id),
            )
            renewed = cur.rowcount
            conn.execute("COMMIT;")
            return {
                "ok": True,
                "conversation_id": conv_id,
                "renewed": renewed,
                "expires_at": exp_iso if renewed else None,
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def session_event(
        self,
        event: str,
        *,
        conversation_id: str = "",
        client: str = "unknown",
        workspace: str = "",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        ev = str(event or "").strip().lower()
        if ev not in _VALID_SESSION_EVENTS:
            raise ValueError(f"event 必须是 {sorted(_VALID_SESSION_EVENTS)} 之一")
        conv_id = str(conversation_id or "").strip()
        cli = str(client or "unknown").strip() or "unknown"
        ws = str(workspace or "").strip()
        ts = now or _utc_now()
        now_iso = _iso_utc(ts)

        conn = self._connect()
        try:
            self._begin_immediate(conn)
            self._expire_stale_leases(conn, now_iso)
            if conv_id:
                conn.execute(
                    """
                    INSERT INTO coord_sessions(conversation_id, client, workspace, started_at, last_event, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(conversation_id) DO UPDATE SET
                        client = excluded.client,
                        workspace = CASE WHEN excluded.workspace != '' THEN excluded.workspace ELSE coord_sessions.workspace END,
                        last_event = excluded.last_event,
                        updated_at = excluded.updated_at
                    """,
                    (conv_id, cli, ws, now_iso, ev, now_iso),
                )

            if ev == "session_start":
                conn.execute("COMMIT;")
                return {}

            cap_minutes = STOP_CAP_MINUTES if ev == "stop" else SESSION_END_CAP_MINUTES
            cap_iso = _iso_utc(ts + timedelta(minutes=cap_minutes))
            capped = 0
            if conv_id:
                # Only shrink remaining lease expiration ceiling; NEVER extend and NEVER release external dr-wait-queue.
                cur = conn.execute(
                    """
                    UPDATE research_leases
                    SET expires_at = ?, heartbeat_at = ?
                    WHERE conversation_id = ? AND status = 'active' AND expires_at > ?
                    """,
                    (cap_iso, now_iso, conv_id, cap_iso),
                )
                capped = cur.rowcount
            conn.execute("COMMIT;")
            return {
                "ok": True,
                "event": ev,
                "conversation_id": conv_id,
                "capped": capped,
                "max_ttl_minutes": cap_minutes,
            }
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def list_active(self, *, now: datetime | None = None) -> dict[str, Any]:
        ts = now or _utc_now()
        now_iso = _iso_utc(ts)
        conn = self._connect()
        try:
            self._begin_immediate(conn)
            self._expire_stale_leases(conn, now_iso)
            rows = conn.execute(
                """
                SELECT lease_id, conversation_id, client, topic, slot_key,
                       universe_norm, signal_norm, direction_norm, scope_norm,
                       heartbeat_at, expires_at
                FROM research_leases
                WHERE status = 'active'
                ORDER BY created_at ASC
                """
            ).fetchall()
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

        leases = [dict(r) for r in rows]
        wait_queue = self._load_active_wait_queue_jobs()
        return {
            "active_leases": leases,
            "wait_queue": wait_queue,
            "counts": {"active_leases": len(leases), "wait_queue": len(wait_queue)},
        }

    def iso_now(self, now: datetime | None = None) -> str:
        return _iso_utc(now or _utc_now())

    def _active_leases_for_conversation(
        self, conversation_id: str, now_iso: str, *, read_only: bool = False
    ) -> list[dict[str, Any]]:
        conv_id = str(conversation_id or "").strip()
        if not conv_id:
            return []
        conn = self._connect()
        try:
            if read_only:
                rows = conn.execute(
                    "SELECT lease_id, conversation_id, client, topic, "
                    "universe_norm, signal_norm, direction_norm, horizon_norm, scope_norm, "
                    "slot_key, expires_at, override_reason "
                    "FROM research_leases "
                    "WHERE conversation_id = ? AND status = 'active' AND expires_at > ? "
                    "ORDER BY heartbeat_at DESC, created_at DESC",
                    (conv_id, now_iso),
                ).fetchall()
                return [dict(row) for row in rows]
            self._begin_immediate(conn)
            self._expire_stale_leases(conn, now_iso)
            rows = conn.execute(
                "SELECT lease_id, conversation_id, client, topic, "
                "universe_norm, signal_norm, direction_norm, horizon_norm, scope_norm, "
                "slot_key, expires_at, override_reason "
                "FROM research_leases "
                "WHERE conversation_id = ? AND status = 'active' "
                "ORDER BY heartbeat_at DESC, created_at DESC",
                (conv_id,),
            ).fetchall()
            conn.execute("COMMIT;")
            return [dict(row) for row in rows]
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _active_lease_for_conversation(
        self, conversation_id: str, now_iso: str, *, read_only: bool = False
    ) -> dict[str, Any] | None:
        leases = self._active_leases_for_conversation(conversation_id, now_iso, read_only=read_only)
        return leases[0] if leases else None

    def _active_other_leases(
        self, conversation_id: str, now_iso: str, *, read_only: bool = False
    ) -> list[dict[str, Any]]:
        conv_id = str(conversation_id or "").strip()
        conn = self._connect()
        try:
            if not read_only:
                self._begin_immediate(conn)
                self._expire_stale_leases(conn, now_iso)
            if conv_id:
                rows = conn.execute(
                    "SELECT lease_id, conversation_id, client, topic, "
                    "universe_norm, signal_norm, direction_norm, horizon_norm, scope_norm, "
                    "slot_key, expires_at "
                    "FROM research_leases "
                    "WHERE status = 'active' AND expires_at > ? AND conversation_id != ? "
                    "ORDER BY heartbeat_at DESC, created_at DESC",
                    (now_iso, conv_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT lease_id, conversation_id, client, topic, "
                    "universe_norm, signal_norm, direction_norm, horizon_norm, scope_norm, "
                    "slot_key, expires_at "
                    "FROM research_leases "
                    "WHERE status = 'active' AND expires_at > ? "
                    "ORDER BY heartbeat_at DESC, created_at DESC",
                    (now_iso,),
                ).fetchall()
            if not read_only:
                conn.execute("COMMIT;")
            return [dict(row) for row in rows]
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def evaluate_turn_guard(
        self,
        *,
        prompt: str,
        conversation_id: str = "",
        workspace: str = "",
        client: str = "unknown",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        return _evaluate_turn_guard(
            self,
            prompt=prompt,
            conversation_id=conversation_id,
            workspace=workspace,
            client=client,
            now=now,
        )

    def evaluate_tool_guard(
        self,
        *,
        tool_name: str = "",
        conversation_id: str = "",
        workspace: str = "",
        command: str = "",
        path: str = "",
        url: str = "",
        tool_input: dict[str, Any] | None = None,
        review_only: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        return _evaluate_tool_guard(
            self,
            tool_name=tool_name,
            conversation_id=conversation_id,
            workspace=workspace,
            command=command,
            path=path,
            url=url,
            tool_input=tool_input,
            review_only=review_only,
            now=now,
        )
