"""Local append-only evidence of quotes received before a scheduled macro release.

The existing observation refresh can append a weekly receipt. Reading the history
is offline. No release outcomes, ranking, trading changes or alert dispatch.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from .forecast_sources import (
    BRIDGE,
    WEEKLY,
    bridge_receipt,
    download_week,
    instant,
    stamp,
    weekly_receipt,
)

SUCCESS_COOLDOWN = timedelta(hours=6)
ERROR_COOLDOWN = timedelta(minutes=90)
DB = "releases.sqlite3"


def archive_home() -> Path:
    return Path.home() / ".lei_signal_lab" / "forecast-history"


def _now() -> datetime:
    return datetime.now(UTC)


@contextmanager
def _database(root: Path, *, write: bool) -> Iterator[sqlite3.Connection]:
    file = root / DB
    if root.is_symlink() or file.is_symlink():
        raise ValueError("unexpected archive link")
    if write:
        root.mkdir(exist_ok=True, parents=True, mode=0o700)
    path = file.absolute().as_uri() + ("?mode=rwc" if write else "?mode=ro")
    with closing(sqlite3.connect(path, uri=True, timeout=4)) as conn:
        if write:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS receipts (
                    source TEXT NOT NULL, received TEXT NOT NULL,
                    stored TEXT NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
                    PRIMARY KEY(source,received)
                );
                CREATE TABLE IF NOT EXISTS originals (
                    checksum TEXT PRIMARY KEY, body BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checks (
                    checked TEXT PRIMARY KEY, outcome TEXT NOT NULL, reason TEXT NOT NULL
                );
            """)
        with conn:
            yield conn


def _hash(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _check_row(source: str, received: str, body: str, digest: str) -> dict:
    if _hash(body.encode()) != digest:
        raise ValueError("damaged receipt")
    record = json.loads(body)
    if (record["source"], record["received"]) != (source, received):
        raise ValueError("mismatched receipt")
    return record


def _write(root: Path, record: dict, raw: bytes) -> bool:
    """Replays of one receipt are harmless. Two versions at one instant fail closed."""
    body = json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False)
    digest = _hash(body.encode())
    source, received = record["source"], record["received"]
    stored = _now()
    if source not in (BRIDGE, WEEKLY) or instant(received) > stored:
        raise ValueError("unverified provider or receive time")
    if record["checksum"] != _hash(raw):
        raise ValueError("unverified evidence")
    if any(instant(item["scheduled"]) <= instant(received) for item in record["events"]):
        raise ValueError("elapsed event")
    if len(record["events"]) + sum(record["excluded"].values()) != record["total"]:
        raise ValueError("missing records")
    with _database(root, write=True) as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Preserve the raw export apart from the public forecast-only reader.
        conn.execute("INSERT OR IGNORE INTO originals VALUES (?,?)", (record["checksum"], raw))
        original = conn.execute(
            "SELECT body FROM originals WHERE checksum=?", (record["checksum"],)
        ).fetchone()
        if not original or original[0] != raw:
            raise ValueError("damaged original")
        result = conn.execute(
            "INSERT OR IGNORE INTO receipts VALUES (?,?,?,?,?)",
            (source, received, stamp(stored), body, digest),
        )
        existing = conn.execute(
            "SELECT body, digest FROM receipts WHERE source=? AND received=?",
            (source, received),
        ).fetchone()
        if existing != (body, digest):
            raise ValueError("different receipt already recorded at this instant")
        return result.rowcount == 1


def import_recorded(
    raw: bytes,
    *,
    source: str,
    received_at: datetime,
    checksum: str,
    root: Path | None = None,
    server_date: str = "",
    modified: str | None = None,
) -> dict:
    """Internal recovery path for dated receipts from the existing research archive.

    The caller must verify the original research manifest and its capture time.
    The daily downloader uses its own clock after reading the response instead.
    """
    if _hash(raw) != checksum:
        raise ValueError("unverified import")
    if source == BRIDGE:
        record = bridge_receipt(raw, received_at=received_at, recorded_hash=checksum)
    elif source == WEEKLY:
        record = weekly_receipt(
            raw, received_at=received_at, server_date=server_date, modified=modified
        )
    else:
        raise ValueError("unknown source")
    return dict(added=_write(root or archive_home(), record, raw), receipt=record)


def _last(conn: sqlite3.Connection) -> tuple[datetime | None, datetime | None]:
    row = conn.execute(
        "SELECT source, received, body, digest FROM receipts "
        "WHERE source=? ORDER BY received DESC LIMIT 1",
        (WEEKLY,),
    ).fetchone()
    last = instant(_check_row(*row)["received"]) if row else None
    failure = conn.execute("SELECT max(checked) FROM checks WHERE outcome='error'").fetchone()[0]
    return last, instant(failure) if failure else None


def _record_check(root: Path, checked: datetime, outcome: str, reason: str = "") -> dict:
    at = stamp(checked)
    with _database(root, write=True) as conn:
        conn.execute("INSERT OR IGNORE INTO checks VALUES (?,?,?)", (at, outcome, reason))
    return dict(checked=at, status=outcome, reason=reason)


def refresh_forecasts(
    root: Path | None = None,
    *,
    fetch: Callable | None = None,
    clock: Callable = _now,
) -> dict:
    """Optional component of a full refresh. Never fetch for a scoped price request."""
    base = root or archive_home()
    with _database(base, write=True):
        pass
    lock = base / "weekly.lock"
    if lock.is_symlink():
        raise ValueError("unexpected lock link")
    with lock.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy"}
        started = instant(clock())
        with _database(base, write=False) as conn:
            last, failure = _last(conn)
        if any(t and t > started for t in (last, failure)):
            return _record_check(base, started, "error", "ClockMismatch")
        if last and started - last < SUCCESS_COOLDOWN:
            return _record_check(base, started, "cached")
        if failure and started - failure < ERROR_COOLDOWN:
            return _record_check(base, started, "retry_later")
        try:
            raw, server, modified = (fetch or download_week)()
            received = instant(clock())
            if received < started:
                raise ValueError("clock moved backwards")
            record = weekly_receipt(
                raw, received_at=received, server_date=server, modified=modified
            )
            added = _write(base, record, raw)
        except Exception as exc:
            # Responses and third-party error messages never enter operational logs.
            return _record_check(base, instant(clock()), "error", type(exc).__name__)
        return {
            **_record_check(base, received, "received"),
            "added": added,
            "kept": len(record["events"]),
            "excluded": record["excluded"],
        }


def _read(conn: sqlite3.Connection, as_of: datetime, audit: bool) -> tuple[list, dict | None]:
    limit = stamp(as_of)
    rows = conn.execute(
        "SELECT source, received, body, digest, stored FROM receipts "
        "WHERE received<=? ORDER BY received, source",
        (limit,),
    )
    checked = set()
    records = []
    for source, received, body, digest, stored in rows:
        record = _check_row(source, received, body, digest)
        code = record["checksum"]
        if audit and code not in checked:
            data = conn.execute("SELECT body FROM originals WHERE checksum=?", (code,)).fetchone()
            if not data or _hash(data[0]) != code:
                raise ValueError("missing original")
            checked.add(code)
        records.append({**record, "stored": stored})
    status = conn.execute(
        "SELECT checked, outcome, reason FROM checks WHERE checked<=? "
        "ORDER BY checked DESC LIMIT 1",
        (limit,),
    ).fetchone()
    return records, dict(checked=status[0], status=status[1], reason=status[2]) if status else None


def _events(records: list, as_of: datetime, history: bool) -> tuple[list, dict]:
    groups: dict[tuple, dict] = {}
    dates: dict[tuple, set] = {}
    latest: dict[str, str] = {}
    for record in records:
        received = record["received"]
        source = record["source"]
        latest[source] = received
        for row in record["events"]:
            due = instant(row["scheduled"])
            if due <= instant(received) or stamp(row["original_time"]) != row["scheduled"]:
                raise ValueError("invalid pre-release clock")
            base = (source, row["currency"], row["title"], row["period"])
            dates.setdefault(base, set()).add(due)
            if due <= as_of and not history:
                continue
            key = (*base, due)
            item = groups.setdefault(
                key, dict(source=source, **row, first_seen=received, changes=[])
            )
            signature = (row["forecast"], row["previous"])
            if not item["changes"] or signature != (item["forecast"], item["previous"]):
                item["changes"].append(
                    dict(
                        received=received,
                        forecast=row["forecast"],
                        previous=row["previous"],
                        checksum=record["checksum"],
                        stored=record["stored"],
                    )
                )
            item.update(last_seen=received, forecast=row["forecast"], previous=row["previous"])
    result = []
    for key, item in groups.items():
        due = key[-1]
        item["check_schedule"] = any(
            t != due and (item["period"] or abs(due - t) < timedelta(days=6))
            for t in dates[key[:-1]]
        )
        item["elapsed"] = due <= as_of
        item["last_export_includes"] = (
            item["last_seen"] == latest[WEEKLY] if item["source"] == WEEKLY else None
        )
        item["source_mode"] = "weekly_export" if item["source"] == WEEKLY else "saved_receipt"
        result.append(item)
    return sorted(result, key=lambda x: (x["scheduled"], x["title"], x["source"])), latest


def forecasts_as_of(
    as_of: datetime | None = None,
    *,
    root: Path | None = None,
    history: bool = False,
    audit: bool = False,
) -> dict:
    """As known at acquisition, not later load time. Never show later revisions."""
    cutoff = instant(as_of if as_of is not None else _now())
    base = root or archive_home()
    records: list[dict] = []
    check: dict | None = None
    if (base / DB).exists():
        with _database(base, write=False) as conn:
            records, check = _read(conn, cutoff, audit)
    events, latest = _events(records, cutoff, history)
    last = latest.get(WEEKLY)
    return dict(
        as_of=stamp(cutoff),
        receipts=len(records),
        events=events,
        latest=latest,
        last_check=check,
        weekly_stale=not last or cutoff - instant(last) >= 2 * SUCCESS_COOLDOWN,
        caveat="记录的是各来源预告时间之前收到的预测。请另核实际发布时间、调查期和首次公布值。"
        "同名改期、旧版留存、来源分歧均不产生买卖建议。",
    )


_LABELS = {
    ("CNY", "Manufacturing PMI"): "中国制造业采购经理指数",
    ("USD", "ISM Manufacturing PMI"): "美国供应管理协会制造业采购经理指数",
    ("USD", "CB Consumer Confidence"): "美国消费者信心指数",
    ("USD", "Richmond Manufacturing Index"): "美国里士满联储制造业指数",
    ("USD", "Core Durable Goods Orders m/m"): "美国核心耐用品订单月变化",
    ("USD", "Core PCE Price Index m/m"): "美国核心个人消费支出价格月变化",
    ("USD", "Durable Goods Orders m/m"): "美国耐用品订单月变化",
    ("USD", "Final GDP Price Index q/q"): "美国国内生产总值价格指数季度变化终值",
    ("USD", "Final GDP q/q"): "美国国内生产总值季度变化终值",
    ("USD", "Personal Income m/m"): "美国个人收入月变化",
    ("USD", "Personal Spending m/m"): "美国个人支出月变化",
    ("USD", "New Home Sales"): "美国新屋销售",
    ("USD", "Unemployment Claims"): "美国首次申领失业救济人数",
}


def brief(data: dict) -> str:
    """Readable quotes and revision trail. Never merge surveys that only look similar."""

    def local(when: str) -> str:
        return instant(when).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")

    def display(x: str | None) -> str:
        if x is None:
            return "未知"
        if x[-1:] in ("K", "M", "B", "T"):
            exponent = {"K": 3, "M": 6, "B": 9, "T": 12}[x[-1]]
            return format(Decimal(x[:-1]).scaleb(exponent), ",f")
        return x

    parts = [
        f"截至北京时间 {local(data['as_of'])}，共保留{len(data['events'])}条符合查询条件的预期。"
    ]
    if WEEKLY not in data["latest"]:
        parts.append("此时尚无公开周历记录。")
    elif data["weekly_stale"]:
        parts.append("公开周历已有至少12小时未更新，请复核预告时间与预测。")
    if (data["last_check"] or {}).get("status") in ("error", "retry_later"):
        parts.append("最近一次未能取得新版本，以下只列已有记录。")
    for item in data["events"]:
        name = _LABELS.get((item["currency"], item["title"]), item["title"])
        source = "长桥留存" if item["source"] == BRIDGE else "公开周历"
        month = f"（调查月 {item['period']}）" if item["period"] else ""
        warnings = []
        if item["elapsed"]:
            warnings.append("预定时间已过")
        if item["check_schedule"]:
            warnings.append("同名项目日期有变化，逐条核对")
        if item["last_export_includes"] is False:
            warnings.append("最新周历未再列出这条预期")
        caution = "。" + "，".join(warnings) if warnings else ""
        parts.append(
            f"{local(item['scheduled'])} 预告，{name}{month}，{source}。"
            f"预期{display(item['forecast'])}，前值{display(item['previous'])}。"
            f"最近收到 {local(item['last_seen'])}{caution}。"
        )
        if len(item["changes"]) > 1:
            parts.append(
                "历次变化含前值修订。"
                + " → ".join(
                    f"{local(v['received'])} 预期{display(v['forecast'])}"
                    f"、前值{display(v['previous'])}"
                    for v in item["changes"]
                )
            )
    return "\n".join([*parts, data["caveat"]])


def main() -> None:
    parser = argparse.ArgumentParser(description="离线查看按收到时间保留的中美经济预期")
    parser.add_argument("--as-of", type=instant, help="带时区的查询截止时刻")
    parser.add_argument("--history", action="store_true", help="包括预定时间已过的旧预测")
    parser.add_argument("--audit", action="store_true", help="同时复核保存的原件")
    parser.add_argument("--brief", action="store_true", help="以北京时间列出预期和版本变化")
    args = parser.parse_args()
    data = forecasts_as_of(args.as_of, history=args.history, audit=args.audit)
    print(brief(data) if args.brief else json.dumps(data, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
