"""Shared research release events and version-specific permissions for LeiSignal."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Any, Literal

from lei_signal.factor_workbench.progress import ALLOWED_PREFIXES, STAGE_IDS, STAGE_STATES

Surface = Literal["research", "daily", "agent"]
Use = Literal["daily", "agent"]
USES = {"daily": "在日常看板展示", "agent": "供人工智能日常判断"}
PILOT_FILE = Path("docs/research/release-pilots.v1.json")
VERDICTS = {
    "INVALID_BACKTEST": "回测无效",
    "FAILED_TARGET": "未达到目标",
    "INCONCLUSIVE": "证据不足",
    "PASSED_STAGE": "达到当前验证要求",
}
PLAN_FIELDS = (
    "risk_bearer",
    "risk_compensation",
    "alternative_explanation",
    "universe",
    "benchmark",
    "costs",
    "expected",
    "failure",
    "timing",
    "overfit",
)
LABELS = {
    "idea": ("待锁定研究方案", "写清风险来源、目标和失败条件，锁定方案。"),
    "plan_locked": ("方案已锁定", "按锁定方案完成检验和两张组合对照表。"),
    "tested": ("历史检验已记账", "请独立复核者核验数据、成交和效果。"),
    "reviewed": ("独立复核已完成", "追踪冻结规则后的新数据，达到方案约定的观察量。"),
    "forward": ("前向观察已达要求", "核对全部来源后提交本人审批。"),
    "awaiting_approval": ("待本人审批", "由本人逐项批准页面展示或人工智能日常判断。"),
    "released": ("已有本人批准的用途", "按已批准的范围使用，变动时按新版本重审。"),
    "paused": ("已暂停使用", "继续停用，核对原因后由本人决定是否恢复。"),
    "revoked": ("已撤回使用", "该用途若需恢复，请提交新版本。"),
    "superseded": ("已由新版本接续", "查看新版本的研究进度与审批。"),
}
NEXT_ACTION = {
    "lock_plan": "idea",
    "record_test": "plan_locked",
    "record_review": "tested",
    "record_forward": "reviewed",
    "request_approval": "forward",
}
KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
CATALOG_SCOPE = (
    "这里显示开题登记和待发布版本。旧研究目录仍可查阅，未登记或未单独批准的用途默认无权限。"
)
_OWNER_PROMPT_LOCK = Lock()
_CLANG = Path("/usr/bin/clang")
_OWNER_PROMPT = """
#import <Foundation/Foundation.h>
#import <LocalAuthentication/LocalAuthentication.h>
#import <dispatch/dispatch.h>

int main(void) {
    @autoreleasepool {
        LAContext *context = [[LAContext alloc] init];
        context.touchIDAuthenticationAllowableReuseDuration = 0;
        context.localizedCancelTitle = @"取消";
        NSError *error = nil;
        if (![context canEvaluatePolicy:LAPolicyDeviceOwnerAuthentication error:&error]) return 3;
        NSDictionary *env = NSProcessInfo.processInfo.environment;
        if ([env[@"LEI_RELEASE_OWNER_PROBE"] isEqualToString:@"1"]) return 0;
        NSString *reason = env[@"LEI_RELEASE_OWNER_REASON"];
        if (reason.length == 0) return 3;
        dispatch_semaphore_t complete = dispatch_semaphore_create(0);
        __block int status = 2;
        [context evaluatePolicy:LAPolicyDeviceOwnerAuthentication localizedReason:reason
                          reply:^(BOOL accepted, NSError *replyError) {
            status = accepted ? 0 : 2;
            dispatch_semaphore_signal(complete);
        }];
        dispatch_time_t deadline = dispatch_time(DISPATCH_TIME_NOW, 50 * NSEC_PER_SEC);
        if (dispatch_semaphore_wait(complete, deadline)) {
            [context invalidate];
            return 2;
        }
        return status;
    }
}
"""


class ReleaseConflict(ValueError):
    """An existing version, permission or evidence no longer matches the requested transition."""


class OwnerAuthenticationUnavailable(RuntimeError):
    """The local system could not handle a user-presence check."""


def owner_approval_ready() -> bool:
    return sys.platform == "darwin" and _CLANG.is_file()


def _run_owner_prompt(prompt: str, *, probe: bool = False) -> int:
    with tempfile.TemporaryDirectory(prefix="lei-owner-review-") as directory:
        executable = Path(directory) / "owner-review"
        subprocess.run(
            [
                _CLANG,
                "-x",
                "objective-c",
                "-",
                "-fobjc-arc",
                "-framework",
                "Foundation",
                "-framework",
                "LocalAuthentication",
                "-o",
                executable,
            ],
            input=_OWNER_PROMPT,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15.0,
            check=True,
        )
        completed = subprocess.run(
            [executable],
            env={
                **os.environ,
                "LEI_RELEASE_OWNER_REASON": prompt,
                "LEI_RELEASE_OWNER_PROBE": "1" if probe else "0",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=55.0,
            check=False,
        )
        return completed.returncode


def authenticate_owner(prompt: str) -> None:
    """Verify user presence natively without accepting credentials from the client."""
    if not owner_approval_ready():
        raise OwnerAuthenticationUnavailable("当前环境无法打开系统本人认证")
    if not _OWNER_PROMPT_LOCK.acquire(blocking=False):
        raise ReleaseConflict("已有一次本人认证正在进行，请等待该窗口结束")
    try:
        result = _run_owner_prompt(prompt)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OwnerAuthenticationUnavailable("系统本人认证未能完成") from exc
    finally:
        _OWNER_PROMPT_LOCK.release()
    if result == 2:
        raise PermissionError("本人认证已取消或未通过，共用记录没有变更")
    if result != 0:
        raise OwnerAuthenticationUnavailable("系统本人认证当前不可用")


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"缺少{name}")
    return value.strip()


def _date(value: object) -> date:
    return date.fromisoformat(_text(value, "日期"))


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _initial(item: dict[str, Any], created_by: str | None = None) -> dict[str, Any]:
    return {
        "id": item["id"],
        "version": item["version"],
        "title": item["title"],
        "mechanism": item.get("mechanism", "待说明"),
        "universe": item.get("universe", "待锁定"),
        "benchmark": item.get("benchmark", "待锁定"),
        "expected": item.get("expected", "待锁定"),
        "actual": item.get("actual", "待检验"),
        "limits": item.get("limits", []),
        "historical_sources": item.get("historical_sources", []),
        "next_step_hint": item.get("next_step"),
        "preflight_fingerprint": item.get("preflight_fingerprint"),
        "revision": 0,
        "created_by": created_by,
        "evidence": {},
        "decisions": {},
        "history": list(item.get("history", [])),
    }


class ResearchReleaseStore:
    """One per-workstation event log. Research writes and owner decisions follow separate paths."""

    def __init__(
        self,
        *,
        repo_root: Path | None = None,
        store_path: Path | None = None,
        ledger_path: Path | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repo_root = (repo_root or Path(__file__).resolve().parents[3]).resolve()
        home = Path(
            os.environ.get("LEI_LAB_HOME") or (Path.home() / ".lei_signal_lab")
        ).expanduser()
        self.store_path = store_path or home / "research-releases.sqlite3"
        self.ledger_path = (
            ledger_path or self.store_path.parent / "strategy_lab_ledger/attempts.jsonl"
        )
        self.clock = clock or (lambda: datetime.now(UTC))

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        self.store_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(self.store_path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        with closing(sqlite3.connect(self.store_path, timeout=10.0)) as conn, conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS release_events (
                    idx INTEGER PRIMARY KEY, id TEXT NOT NULL, version TEXT NOT NULL,
                    action TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL,
                    request_id TEXT NOT NULL UNIQUE, data TEXT NOT NULL
                )
            """)
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def _preflight_ideas(self, items: dict) -> None:
        by_fingerprint = {
            item["preflight_fingerprint"]: key
            for key, item in items.items()
            if item["preflight_fingerprint"]
        }
        try:
            ledger = self.ledger_path.open(encoding="utf-8")
        except FileNotFoundError:
            return
        seen = set()
        with ledger:
            for line in ledger:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue  # an incomplete line may be visible while another process appends
                if not isinstance(record, dict) or record.get("action") != "research_preflight":
                    continue
                verdict = record.get("verdict")
                if verdict not in {"CLEAR_TO_RUN", "WARN_OVERLAP"} and not (
                    verdict == "BLOCK_DUPLICATE"
                    and str(record.get("override_reason") or "").strip()
                ):
                    continue
                fingerprint, title, at = (
                    record.get(k) for k in ("spec_fingerprint", "topic", "ts")
                )
                if not isinstance(fingerprint, str) or not re.fullmatch(
                    r"[0-9a-f]{16}", fingerprint
                ):
                    continue
                if fingerprint in seen or not isinstance(title, str) or not title.strip():
                    continue
                try:
                    if datetime.fromisoformat(at).tzinfo is None:
                        continue
                except (TypeError, ValueError):
                    continue
                seen.add(fingerprint)
                rule = record.get("signal_or_rule")
                event = {
                    "action": "imported",
                    "at": at,
                    "actor": "开题登记",
                    "reason": rule if isinstance(rule, str) else None,
                }
                if fingerprint in by_fingerprint:
                    items[by_fingerprint[fingerprint]]["history"].append(event)
                    continue
                ident, version = f"preflight-{fingerprint}", "v1"
                universe = record.get("universe")
                items[(ident, version)] = _initial(
                    {
                        "id": ident,
                        "version": version,
                        "title": title.strip(),
                        "universe": universe
                        if isinstance(universe, str) and universe.strip()
                        else "待锁定",
                        "preflight_fingerprint": fingerprint,
                        "limits": ["开题登记尚未锁定方案，验收结果待完成。"],
                        "history": [event],
                    }
                )

    def _load(self, conn: sqlite3.Connection | None) -> tuple[dict, dict]:
        manifest = self.repo_root / PILOT_FILE
        doc = json.loads(manifest.read_text(encoding="utf-8"))
        if doc.get("schema_version") != 1:
            raise ValueError("研究发布登记版本无法识别")
        items = {(item["id"], item["version"]): _initial(item) for item in doc["items"]}
        self._preflight_ideas(items)
        requests = {}
        if conn is None:
            return items, requests
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='release_events'"
        ).fetchone()
        if not has_table:
            return items, requests
        for ident, version, action, actor, at, request_id, raw in conn.execute(
            "SELECT id, version, action, actor, at, request_id, data "
            "FROM release_events ORDER BY idx"
        ):
            key, data = (ident, version), json.loads(raw)
            if action == "snapshot_registration":
                items[key] = _initial(data)
                continue
            requests[request_id] = (key, action, actor, raw)
            if action == "create":
                items[key] = _initial({**data, "id": ident, "version": version}, actor)
            item = items[key]
            item["revision"] += 1
            entry = {"action": action, "actor": actor, "at": at}
            if action == "decision":
                use, chosen = data["surface"], data["decision"]
                entry.update(action=chosen, surface=use, reason=data["reason"])
                item["decisions"][use] = {"decision": chosen, "fingerprint": data["fingerprint"]}
            elif action != "create":
                item["evidence"][action] = {"at": at, "actor": actor, "data": data}
                entry["reason"] = data.get("reason") or data.get("summary") or data.get("actual")
            item["history"].append(entry)
        return items, requests

    def _read(self) -> tuple[dict, dict]:
        if not self.store_path.exists():
            return self._load(None)
        with closing(
            sqlite3.connect(f"{self.store_path.resolve().as_uri()}?mode=ro", uri=True)
        ) as conn:
            return self._load(conn)

    def _source_verified(self, ref: object) -> bool:
        if not isinstance(ref, dict):
            return False
        raw = ref.get("path", "")
        digest = ref.get("sha256", "")
        locator = ref.get("locator", "")
        if not all(isinstance(value, str) for value in (raw, digest, locator)):
            return False
        candidate = PurePosixPath(raw)
        if (
            candidate.is_absolute()
            or ".." in candidate.parts
            or "\\" in raw
            or not locator.strip()
            or not SHA256.fullmatch(digest)
            or not raw.startswith(ALLOWED_PREFIXES)
        ):
            return False
        target = (self.repo_root / raw).resolve()
        if not any(target.is_relative_to(self.repo_root / prefix) for prefix in ALLOWED_PREFIXES):
            return False
        try:
            with target.open("rb") as handle:
                return hashlib.file_digest(handle, "sha256").hexdigest() == digest
        except OSError:
            return False

    def _evidence_current(self, item: dict) -> bool:
        return all(
            self._source_verified(source)
            for action, record in item["evidence"].items()
            if action != "request_approval"
            for source in record["data"]["sources"]
        )

    @staticmethod
    def _latest(items: dict, ident: str) -> str | None:
        return next((version for kind, version in reversed(items) if kind == ident), None)

    @staticmethod
    def _fingerprint(item: dict) -> str:
        data = {
            name: item[name]
            for name in (
                "id",
                "version",
                "title",
                "mechanism",
                "universe",
                "benchmark",
                "expected",
                "actual",
                "limits",
                "evidence",
            )
        }
        return hashlib.sha256(_json(data).encode()).hexdigest()

    @staticmethod
    def _stage(evidence: dict) -> tuple[str, str | None]:
        tests = evidence.get("record_test", {}).get("data")
        review = evidence.get("record_review", {}).get("data")
        forward = evidence.get("record_forward", {}).get("data")
        if "lock_plan" not in evidence:
            return "idea", None
        if not tests:
            return "plan_locked", None
        if tests["verdict"] != "PASSED_STAGE":
            return "tested", f"检验结论为{VERDICTS[tests['verdict']]}，当前版本停止推进。"
        if not review:
            return "tested", None
        if review["outcome"] != "confirmed":
            return "tested", "独立复核发现阻塞，修正后以新版本重新检验。"
        if not forward or forward["status"] != "passed":
            return "reviewed", "前向观察未成功，重新核对原定条件。" if forward and forward[
                "status"
            ] == "failed" else None
        if "request_approval" not in evidence:
            return "forward", None
        return "awaiting_approval", None

    def _view(self, item: dict, active: bool) -> dict:
        evidence = item["evidence"]
        stage, blocker = self._stage(evidence)
        sources_ok = self._evidence_current(item)
        fingerprint = self._fingerprint(item)
        states = {use: "unapproved" for use in USES}
        permissions = {use: False for use in USES}
        for use, item_decision in item["decisions"].items():
            decision = item_decision["decision"]
            states[use] = {"approve": "approved", "pause": "paused", "revoke": "revoked"}[decision]
            permissions[use] = (
                decision == "approve"
                and active
                and sources_ok
                and stage == "awaiting_approval"
                and item_decision["fingerprint"] == fingerprint
            )
            if decision == "approve" and not permissions[use]:
                states[use] = "paused"
        if not active:
            stage, blocker = "superseded", None
        elif not sources_ok:
            blocker = "原始证据有变动或缺失，核对后才能重新申请使用。"
        elif any(permissions.values()):
            stage = "released"
        elif "paused" in states.values():
            stage = "paused"
        elif "revoked" in states.values():
            stage = "revoked"
        label, next_step = LABELS[stage]
        plan = evidence.get("lock_plan", {}).get("data", {})
        test = evidence.get("record_test", {}).get("data", {})
        return {
            **{
                name: item[name]
                for name in (
                    "id",
                    "version",
                    "title",
                    "mechanism",
                    "revision",
                    "history",
                    "historical_sources",
                )
            },
            **{name: plan.get(name, item[name]) for name in ("universe", "benchmark", "expected")},
            "actual": test.get("actual", item["actual"]),
            "limits": test.get("limits", item["limits"]),
            "verdict": test.get("verdict"),
            "verdict_label": VERDICTS.get(test.get("verdict")),
            "stage": stage,
            "stage_label": label,
            "next_step": blocker
            or (item["next_step_hint"] if stage == "idea" else None)
            or next_step,
            "permissions": permissions,
            "permission_states": states,
            "approval_eligible": active
            and sources_ok
            and self._stage(evidence)[0] == "awaiting_approval",
        }

    def list(self, surface: Surface) -> list[dict]:
        if surface not in ("research", *USES):
            raise ValueError("未知的研究使用入口")
        items, _ = self._read()
        views = []
        for (ident, version), item in items.items():
            view = self._view(item, version == self._latest(items, ident))
            if surface == "research":
                view["evidence"] = item["evidence"]
                views.append(view)
            elif view["permissions"][surface]:
                views.append(view)
        return views

    @staticmethod
    def _check_duplicate(requests: dict, request_id: str, expected: tuple) -> bool:
        if not KEY.fullmatch(request_id):
            raise ValueError("操作编号不合法")
        existing = requests.get(request_id)
        if existing is not None and existing != expected:
            raise ReleaseConflict("该操作编号已用于其他操作")
        return existing is not None

    def _append(
        self,
        conn: sqlite3.Connection,
        key: tuple,
        action: str,
        actor: str,
        request_id: str,
        data: dict,
    ) -> None:
        conn.execute(
            "INSERT INTO release_events (id,version,action,actor,at,request_id,data) "
            "VALUES (?,?,?,?,?,?,?)",
            (*key, action, actor, self.clock().isoformat(), request_id, _json(data)),
        )

    @staticmethod
    def _current(items: dict, key: tuple, version: str, expected_revision: int) -> dict:
        item = items.get(key)
        if item is None:
            raise KeyError("未找到该研究版本")
        if (
            version != ResearchReleaseStore._latest(items, key[0])
            or item["revision"] != expected_revision
        ):
            raise ReleaseConflict("研究版本或状态已变动，请刷新后重试")
        return item

    def create(
        self,
        ident: str,
        version: str,
        idea: dict,
        *,
        actor: str,
        request_id: str,
        replaces: str | None = None,
    ) -> None:
        if not KEY.fullmatch(ident) or not KEY.fullmatch(version):
            raise ValueError("研究编号或版本不合法")
        key = (ident, version)
        data = {name: _text(idea.get(name), name) for name in ("title", "mechanism")}
        data["replaces"] = replaces
        with self._write() as conn:
            items, requests = self._load(conn)
            if self._check_duplicate(requests, request_id, (key, "create", actor, _json(data))):
                return
            if key in items or self._latest(items, ident) != replaces:
                raise ReleaseConflict("请基于当前版本新增记录，已有版本不可覆盖")
            self._append(conn, key, "create", _text(actor, "记录者"), request_id, data)

    def _validate_record(self, item: dict, action: str, data: dict, actor: str) -> None:
        evidence = item["evidence"]
        stage, blocker = self._stage(evidence)
        if stage != NEXT_ACTION[action] or blocker or not self._evidence_current(item):
            raise ReleaseConflict("前一步尚未完成，或原证据需要复核")
        if action == "request_approval":
            _text(data.get("reason"), "申请理由")
            return
        sources = data.get("sources")
        if (
            not isinstance(sources, list)
            or not sources
            or not all(self._source_verified(ref) for ref in sources)
        ):
            raise ValueError("需要能对应到仓库原始资料和具体位置的有效来源")
        if action == "lock_plan":
            for name in PLAN_FIELDS:
                _text(data.get(name), name)
            if (
                type(data.get("minimum_forward_events")) is not int
                or data["minimum_forward_events"] < 1
            ):
                raise ValueError("要预定至少一轮独立的前向观察")
        elif action == "record_test":
            _text(data.get("actual"), "实测结果")
            limits = data.get("limits")
            if not isinstance(limits, list) or not limits:
                raise ValueError("缺少实测边界")
            for limit in limits:
                _text(limit, "实测边界")
            if data.get("verdict") not in VERDICTS:
                raise ValueError("需要填写已有四档检验结论之一")
            if _date(data.get("observed_through")) > self.clock().date():
                raise ValueError("历史检验不能使用未来日期")
            steps = data.get("steps")
            if not isinstance(steps, dict) or set(steps) != set(STAGE_IDS):
                raise ValueError("缺少现有研究八步的逐项检验")
            for step in steps.values():
                if not isinstance(step, dict) or step.get("status") not in STAGE_STATES:
                    raise ValueError("研究步骤须记录已有状态及具体依据")
                _text(step.get("summary"), "研究步骤证据")
                if data["verdict"] == "PASSED_STAGE":
                    refs = step.get("source_indices")
                    if (
                        step["status"] != "done"
                        or not isinstance(refs, list)
                        or not refs
                        or not all(
                            type(index) is int and 0 <= index < len(sources) for index in refs
                        )
                    ):
                        raise ValueError("检验要进入下一阶段，研究八步都须核齐并能指出原始资料")
            for name in ("coverage_and_cost", "actual_exposure"):
                table = data.get(name)
                if not isinstance(table, dict) or not table:
                    raise ValueError("缺少补位与代价表或实际仓位表")
                if table.get("status") == "not_evaluated":
                    if data["verdict"] == "PASSED_STAGE":
                        raise ValueError("两张组合对照表齐备后才能进入下一阶段")
                    _text(table.get("reason"), "组合对照表未测原因")
        elif action == "record_review":
            if actor in (
                item["created_by"],
                evidence["lock_plan"]["actor"],
                evidence["record_test"]["actor"],
            ):
                raise ValueError("独立复核须由另一位具名复核者完成")
            if data.get("outcome") not in {"confirmed", "blocked"}:
                raise ValueError("缺少独立复核结论")
            _text(data.get("summary"), "独立复核过程与结果")
        else:
            self._validate_forward(evidence, data)

    def _validate_forward(self, evidence: dict, data: dict) -> None:
        plan = evidence["lock_plan"]
        frozen = datetime.fromisoformat(plan["at"]).date()
        reviewed = datetime.fromisoformat(evidence["record_review"]["at"]).date()
        historical_end = _date(evidence["record_test"]["data"]["observed_through"])
        start, end = _date(data.get("start")), _date(data.get("observed_through"))
        if not max(frozen, reviewed, historical_end) < start <= end <= self.clock().date():
            raise ValueError("前向观察必须在锁方案、历史检验区间、独立复核之后，且截至日不能在未来")
        _text(data.get("summary"), "前向观察结果")
        events, status = data.get("events"), data.get("status")
        if (
            type(events) is not int
            or events < 0
            or status not in {"incomplete", "passed", "failed"}
        ):
            raise ValueError("缺少有效的前向观察次数和结果")
        previous = evidence.get("record_forward", {}).get("data")
        if previous and (
            start != _date(previous["start"])
            or end <= _date(previous["observed_through"])
            or events < previous["events"]
        ):
            raise ValueError("续记前向观察须保留开始日，并推进截至日和有效轮数")
        if status == "passed" and events < plan["data"]["minimum_forward_events"]:
            raise ValueError("前向观察还未达到锁定方案约定的轮数")

    def record(
        self,
        ident: str,
        version: str,
        action: str,
        data: dict,
        *,
        actor: str,
        request_id: str,
        expected_revision: int,
    ) -> None:
        key = (ident, version)
        if action not in NEXT_ACTION:
            raise ValueError("未知研究步骤")
        actor = _text(actor, "记录者")
        with self._write() as conn:
            items, requests = self._load(conn)
            if self._check_duplicate(requests, request_id, (key, action, actor, _json(data))):
                return
            item = self._current(items, key, version, expected_revision)
            self._validate_record(item, action, data, actor)
            if action == "lock_plan" and item["revision"] == 0:
                self._append(
                    conn,
                    key,
                    "snapshot_registration",
                    "开题登记",
                    f"_snapshot:{ident}:{version}",
                    {
                        **item,
                        "next_step": item["next_step_hint"],
                    },
                )
            self._append(conn, key, action, actor, request_id, data)

    def decide(
        self,
        ident: str,
        version: str,
        *,
        surface: Use,
        decision: str,
        expected_revision: int,
        request_id: str,
        reason: str,
    ) -> dict:
        key = (ident, version)
        if surface not in USES or decision not in {"approve", "pause", "revoke"}:
            raise ValueError("未知使用用途或决定")
        reason = _text(reason, "本人决定理由")

        def precheck(items: dict, requests: dict) -> tuple[dict, dict, bool]:
            existing = requests.get(request_id)
            if existing is not None:
                stored = json.loads(existing[3])
                expected = (
                    key,
                    "decision",
                    "本人",
                    _json({**stored, "surface": surface, "decision": decision, "reason": reason}),
                )
                self._check_duplicate(requests, request_id, expected)
                return items[key], stored, True
            self._check_duplicate(requests, request_id, (key, "decision", "本人", ""))
            item = self._current(items, key, version, expected_revision)
            stage, _ = self._stage(item["evidence"])
            previous = item["decisions"].get(surface, {}).get("decision")
            allowed = {
                None: {"approve"},
                "approve": {"pause", "revoke"},
                "pause": {"approve", "revoke"},
                "revoke": set(),
            }
            if decision not in allowed[previous]:
                raise ReleaseConflict("当前用途状态不允许此决定。撤回后如需使用，请先建立新版本。")
            if decision == "approve" and (
                stage != "awaiting_approval" or not self._evidence_current(item)
            ):
                raise ReleaseConflict("研究证据未齐或已变动，当前不能批准使用")
            return (
                item,
                {
                    "surface": surface,
                    "decision": decision,
                    "reason": reason,
                    "fingerprint": self._fingerprint(item),
                },
                False,
            )

        items, requests = self._read()
        item, candidate, duplicate = precheck(items, requests)
        if duplicate:
            return self._view(item, version == self._latest(items, ident))
        verb = {"approve": "批准", "pause": "暂停", "revoke": "撤回"}[decision]
        authenticate_owner(f"{verb}「{item['title']}」（{version}）{USES[surface]}。{reason}")
        with self._write() as conn:
            items, requests = self._load(conn)
            item, rechecked, duplicate = precheck(items, requests)
            if not duplicate:
                if rechecked != candidate:
                    raise ReleaseConflict("认证过程中研究记录已变动，请刷新后重试")
                self._append(conn, key, "decision", "本人", request_id, candidate)
                items, _ = self._load(conn)
            return self._view(items[key], version == self._latest(items, ident))


def list_research_releases(
    surface: Surface = "research", *, repo_root: Path | None = None, store_path: Path | None = None
) -> dict:
    items = ResearchReleaseStore(repo_root=repo_root, store_path=store_path).list(surface)
    result = {
        "items": items,
        "approval_ready": owner_approval_ready(),
        "catalog_scope": CATALOG_SCOPE,
    }
    if surface == "research":
        pending = []
        for item in items:
            uses = [use for use in USES if item["permission_states"][use] == "unapproved"]
            if item["approval_eligible"] and uses:
                pending.append(
                    {**{key: item[key] for key in ("id", "version", "title")}, "pending_uses": uses}
                )
        result["pending_approval"] = pending
    return result


def main() -> None:
    """Append research-only events. Owner decisions are made on the local review page."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("action", choices=["list", "create", *NEXT_ACTION])
    parser.add_argument("--id")
    parser.add_argument("--version")
    parser.add_argument("--replaces")
    parser.add_argument("--actor")
    parser.add_argument("--request-id")
    parser.add_argument("--expected-revision", type=int)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--surface", choices=["research", *USES], default="research")
    args = parser.parse_args()
    if args.action == "list":
        print(_json(list_research_releases(args.surface)))
        return
    if not all((args.id, args.version, args.actor, args.request_id, args.data)):
        parser.error("写入研究需要研究编号、版本、记录者、操作编号和证据资料")
    store = ResearchReleaseStore()
    data = json.loads(args.data.read_text(encoding="utf-8"))
    if args.action == "create":
        store.create(
            args.id,
            args.version,
            data,
            actor=args.actor,
            request_id=args.request_id,
            replaces=args.replaces,
        )
    else:
        if args.expected_revision is None:
            parser.error("追加研究步骤需要当前记录序号")
        store.record(
            args.id,
            args.version,
            args.action,
            data,
            actor=args.actor,
            request_id=args.request_id,
            expected_revision=args.expected_revision,
        )
    print(
        _json(
            next(
                item
                for item in store.list("research")
                if (item["id"], item["version"]) == (args.id, args.version)
            )
        )
    )


if __name__ == "__main__":
    main()
