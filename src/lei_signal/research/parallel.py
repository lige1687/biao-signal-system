"""Local hand-in for parallel research. No network, delegation, trades or approval."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

from . import parallel_reports as reports

ROOT = Path(__file__).resolve().parents[3]
LIMIT = 2 * 1024**2


def sha(body):
    return hashlib.sha256(body).hexdigest()


def private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("工作目录必须由本人独占，不能使用链接")
    return path


def local_bytes(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not 0 < st.st_size <= LIMIT:
        raise ValueError("只接收非空、无链接、两兆以内的小文件，大结果按原存储规则留原处")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        body = stream.read(LIMIT + 1)

        def fingerprint(item):
            return (
                item.st_dev,
                item.st_ino,
                item.st_nlink,
                item.st_size,
                item.st_mtime_ns,
                item.st_ctime_ns,
            )

        if (
            len(body) != st.st_size
            or fingerprint(st) != fingerprint(os.fstat(stream.fileno()))
            or fingerprint(st) != fingerprint(path.lstat())
        ):
            raise ValueError("文件正在变动，稍后重读")
    if b"\x00" in body:
        raise ValueError("只接收文本")
    body.decode()
    return body


def verified(body, digest):
    if sha(body) != digest:
        raise ValueError("保存内容与原摘要不同，停止复用")
    return body


def checked_name(name):
    if not re.fullmatch(r"[a-zA-Z0-9\u4e00-\u9fff][\w.-]{0,100}\.(?:csv|md|txt|json)", name):
        raise ValueError("请传独立目录内的单个文件名，限 csv、md、txt、json")
    return name


def auth(db_path, lease, conversation, review):
    if not conversation or not re.fullmatch(r"ls-[0-9a-f]{12}", lease):
        raise ValueError("需要真实占位和会话")
    with contextlib.closing(
        sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        row = db.execute(
            "SELECT conversation_id,status,expires_at FROM research_leases WHERE lease_id=?",
            (lease,),
        ).fetchone()
    if (
        not row
        or row[1] != "active"
        or not row[0]
        or datetime.fromisoformat(row[2]) <= datetime.now(UTC)
        or (row[0] == conversation) == review
    ):
        raise ValueError("请核实开题会话、占位时效及复核身份。不得接管其他窗口")


class Desk:
    """Only compact local artifacts. The project coordinator still owns research decisions."""

    def __init__(self, root, home, coord):
        self.root = root.resolve()
        self.coord = coord
        self.base = private(home / "parallel-research" / sha(str(self.root).encode())[:16])
        self.dbpath = self.base / "work.sqlite3"
        if self.dbpath.is_symlink():
            raise ValueError("拒绝工作库链接")
        with self.connect() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                 id TEXT PRIMARY KEY, lease TEXT, actor TEXT, review INTEGER, created INTEGER);
                CREATE TABLE IF NOT EXISTS deliveries (
                 job TEXT, name TEXT, digest TEXT, body BLOB, created INTEGER,
                 PRIMARY KEY(job,name));
                CREATE TABLE IF NOT EXISTS bundles (
                 lease TEXT, version TEXT, manifest TEXT, digest TEXT, created INTEGER,
                 PRIMARY KEY(lease,version));
                CREATE TABLE IF NOT EXISTS writer (
                 slot INTEGER PRIMARY KEY CHECK(slot=1), job TEXT, digest TEXT, started INTEGER);
                CREATE TABLE IF NOT EXISTS sources (
                 spec TEXT PRIMARY KEY, owner TEXT, until INTEGER,
                 digest TEXT, body BLOB, name TEXT);
            """)

    @contextlib.contextmanager
    def connect(self):
        with contextlib.closing(sqlite3.connect(self.dbpath, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            yield c

    def start(self, lease, conversation, review=False):
        auth(self.coord, lease, conversation, review)
        job = secrets.token_hex(12)
        work = self.base / job
        work.mkdir(mode=0o700)
        with self.connect() as c:
            c.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?)",
                (job, lease, sha(conversation.encode()), int(review), int(time.time())),
            )
        return dict(
            job=job,
            directory=str(work),
            role="独立复核" if review else "主研究",
            scope="本机工作稿，不代替开题登记、试错、结案或审批",
        )

    def resume(self, lease, conversation):
        with self.connect() as c:
            rows = c.execute(
                """SELECT j.id,j.review,j.created,w.started,b.version
                            FROM jobs j LEFT JOIN writer w ON j.id=w.job
                            LEFT JOIN bundles b ON b.digest=w.digest AND j.lease=b.lease
                            WHERE j.lease=? AND j.actor=? ORDER BY j.created DESC""",
                (lease, sha(conversation.encode())),
            ).fetchall()
        return dict(
            work=[dict(row) for row in rows],
            scope="仅供找回本人的草稿与未释放位置，不续占位。中断先核对实际保存情况",
        )

    def job(self, job):
        if not re.fullmatch(r"[a-f0-9]{24}", job):
            raise ValueError("工作编号无效")
        with self.connect() as c:
            row = c.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if row is None:
            raise ValueError("找不到工作编号")
        private(self.base / job)
        return row

    def save(self, job, name):
        self.job(job)
        body = local_bytes(self.base / job / checked_name(name))
        digest = sha(body)
        with self.connect() as c:
            new = c.execute(
                "INSERT OR IGNORE INTO deliveries VALUES(?,?,?,?,?)",
                (job, name, digest, body, int(time.time())),
            ).rowcount
            prev = c.execute(
                "SELECT digest FROM deliveries WHERE job=? AND name=?", (job, name)
            ).fetchone()
            if prev[0] != digest:
                raise ValueError("已有同名不同内容，保留原稿，请给新版本另起文件名")
        self.delivery(job, name)
        return dict(
            receipt=job + "/" + name, sha256=digest, result="本机已保存" if new else "本机已有同版"
        )

    def delivery(self, job, name):
        with self.connect() as c:
            row = c.execute(
                "SELECT digest,body FROM deliveries WHERE job=? AND name=?", (job, name)
            ).fetchone()
        if not row:
            raise ValueError("未交稿")
        return verified(row[1], row[0])

    def collect(self, job, tickets, wait=0, show=False):
        owner = self.job(job)
        if owner["review"]:
            raise ValueError("复核人不能收取主稿或其他稿件")
        refs = {}
        for t in dict.fromkeys(tickets):
            other, name = t.split("/", 1)
            if self.job(other)["lease"] != owner["lease"]:
                raise ValueError("不能收取其他研究题的稿件")
            refs[t] = (other, checked_name(name))
        if not 0 <= wait <= 900:
            raise ValueError("单次等候限 0 到 900 秒")
        until = time.monotonic() + wait
        done = {}
        with self.connect() as c:
            while True:
                for t, (other, name) in refs.items():
                    if t not in done:
                        hit = c.execute(
                            "SELECT digest FROM deliveries WHERE job=? AND name=?", (other, name)
                        ).fetchone()
                        if hit:
                            done[t] = hit[0]
                remaining = until - time.monotonic()
                if len(done) == len(refs) or remaining <= 0:
                    break
                time.sleep(min(1.0, remaining))
        pending = sorted(set(refs) - set(done))
        result = dict(received=done, pending=pending)
        for t in done:
            body = verified(self.delivery(*refs[t]), done[t])
            if show and not pending:
                result.setdefault("text", {})[t] = body.decode()
        return result

    def bundle(self, job, version, tickets):
        """Seal only after review. SQLite commits all references or none, never edits originals."""
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", version):
            raise ValueError("请指定简短版本名")
        worker = self.job(job)
        received = self.collect(job, tickets)
        if received["pending"] or not any(t.startswith(job + "/") for t in tickets):
            raise ValueError("需要主稿和所有指定的交稿，缺稿不能汇总")
        manifest = json.dumps(
            dict(owner=job, version=version, files=received["received"]),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        digest = sha(manifest.encode())
        with self.connect() as c:
            c.execute(
                "INSERT OR IGNORE INTO bundles VALUES(?,?,?,?,?)",
                (worker["lease"], version, manifest, digest, int(time.time())),
            )
        return self.read_bundle(job, version, digest)

    def read_bundle(self, job, version, expected=None):
        owner = self.job(job)
        with self.connect() as c:
            row = c.execute(
                "SELECT manifest,digest FROM bundles WHERE lease=? AND version=?",
                (owner["lease"], version),
            ).fetchone()
        if owner["review"] or not row or (expected and expected != row["digest"]):
            raise ValueError("无权读取、未保存或版本冲突，原稿保持不变")
        m = json.loads(verified(row["manifest"].encode(), row["digest"]))
        if (
            m["owner"] != job
            or m["version"] != version
            or self.collect(job, list(m["files"]))["received"] != m["files"]
        ):
            raise ValueError("汇总与独立稿不符")
        return dict(
            version=version,
            sha256=row["digest"],
            files=m["files"],
            status="已在本机合收。须按原规程结案，未获准发布或交易",
        )

    def turn(self, job, version, wait=0, release=False):
        """Short cooperative turn for the existing save process, never stage or submit files."""
        if not 0 <= wait <= 900:
            raise ValueError("最长等候 900 秒")
        if release:
            worker = self.job(job)
            with self.connect() as c:
                saved = c.execute(
                    "SELECT digest FROM bundles WHERE lease=? AND version=?",
                    (worker["lease"], version),
                ).fetchone()
            if not saved or worker["review"]:
                raise ValueError("只有原主稿可以释放")
            digest = saved[0]
        else:
            digest = self.read_bundle(job, version)["sha256"]
        deadline = time.monotonic() + wait
        while True:
            with self.connect() as c:
                c.execute("BEGIN IMMEDIATE")
                current = c.execute("SELECT * FROM writer WHERE slot=1").fetchone()
                mine = bool(current and current["job"] == job and current["digest"] == digest)
                if release:
                    if not mine:
                        raise ValueError("不能释放他人的保存位置或其他版本")
                    c.execute("DELETE FROM writer WHERE slot=1")
                    return dict(released=True, closed=False)
                if mine:
                    return dict(
                        acquired=False,
                        reason="本稿已有保存位置，先核实际进展，不重放",
                        since=current["started"],
                    )
                if not current:
                    c.execute("INSERT INTO writer VALUES(1,?,?,?)", (job, digest, int(time.time())))
                    mine = True
            if mine:
                break
            if time.monotonic() >= deadline:
                return dict(
                    acquired=False,
                    reason="其他主窗在保存，稿件已留本机，不能接管",
                    since=current["started"],
                )
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        try:
            staged = subprocess.check_output(
                ["git", "diff", "--cached", "--name-only", "-z"], cwd=self.root
            )
            lock = subprocess.check_output(
                ["git", "rev-parse", "--git-path", "index.lock"], cwd=self.root, text=True
            ).strip()
            if staged or (self.root / lock).exists():
                raise ValueError("有未完成的暂存或提交，保留现场，暂缓合入")
        except (OSError, subprocess.CalledProcessError, ValueError):
            if not current:
                self.turn(job, version, release=True)
            raise
        return dict(
            acquired=True,
            sha256=digest,
            next="仅协调使用此入口的主窗。仍按原授权、登记与校验保存，结束后 release",
        )

    def _check_active(self, worker):
        with contextlib.closing(
            sqlite3.connect(self.coord.resolve().as_uri() + "?mode=ro", uri=True)
        ) as c:
            row = c.execute(
                "SELECT conversation_id FROM research_leases WHERE lease_id=?", (worker["lease"],)
            ).fetchone()
        if not row or sha(row[0].encode()) != worker["actor"]:
            raise ValueError("当前工作不属于此占位")
        auth(self.coord, worker["lease"], row[0], False)

    def find(self, query):
        if len(query.strip()) < 2:
            raise ValueError("请按出处或口径查找")
        with self.connect() as c:
            rows = c.execute(
                "SELECT spec,digest,until FROM sources WHERE instr(lower(spec),lower(?)) "
                "AND (digest IS NOT NULL OR until>?) ORDER BY until DESC LIMIT 11",
                (query.strip(), int(time.time())),
            ).fetchall()
        return dict(
            matches=[
                dict(version=json.loads(row[0]), ready=bool(row[1]), sha256=row[1])
                for row in rows[:10]
            ],
            more=len(rows) > 10,
        )

    def source(self, job, origin, definition, edition, cutoff, available, file=None, use=False):
        """Reserve first, run the approved fetch outside the lock, seal a public edition once."""
        worker = self.job(job)
        parts = [origin, definition, edition, cutoff, available]
        if (
            not all(x and x == x.strip() and len(x) <= 240 for x in parts)
            or re.search(r"[@?#\r\n]|(?i:token|cookie|password|bearer|secret)", "".join(parts))
            or edition.lower() in {"latest", "current", "today", "最新版", "最新", "实时"}
        ):
            raise ValueError("只用公开出处、口径和固定版本，不要凭据、动态版本或带参数的链接")
        if not date.fromisoformat(cutoff) <= date.fromisoformat(available) <= date.today():
            raise ValueError("请核实数据截止与可得日期")
        key = json.dumps(parts, ensure_ascii=False)
        if file and (worker["review"] or use):
            raise ValueError("只允许主研究登记公开原件，复核只读")
        payload = local_bytes(self.base / job / checked_name(file)) if file else None
        now = int(time.time())
        with self.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM sources WHERE spec=?", (key,)).fetchone()
            if row and row["digest"]:
                if payload is not None and sha(payload) != row["digest"]:
                    raise ValueError("同版内容冲突，先核原件，不覆盖")
            elif file:
                self._check_active(worker)
                if not row or row["owner"] != job or row["until"] <= now:
                    raise ValueError("先核对资料领取状态，过期重新查，不能替他人写入")
                c.execute(
                    "UPDATE sources SET digest=?,body=?,name=? WHERE spec=?",
                    (sha(payload), payload, file, key),
                )
            elif row and row["until"] > now:
                return dict(
                    state="已领取" if row["owner"] == job else "他人正在核对，先做其他工作",
                    until=row["until"],
                )
            elif worker["review"] or use:
                return dict(state="未找到可用原件")
            else:
                self._check_active(worker)
                c.execute(
                    "INSERT OR REPLACE INTO sources VALUES(?,?,?,NULL,NULL,NULL)",
                    (key, job, now + 900),
                )
                return dict(state="已领取", until=now + 900)
        with self.connect() as c:
            row = c.execute("SELECT * FROM sources WHERE spec=?", (key,)).fetchone()
        data = verified(row["body"], row["digest"])
        info = dict(
            state="本机已有指定版本，仍需核原件和适用性",
            sha256=row["digest"],
            bytes=len(data),
            source=parts,
        )
        if use:
            dest = (
                self.base
                / job
                / ("input-" + row["digest"] + Path(checked_name(row["name"])).suffix)
            )
            try:
                with dest.open("xb") as f:
                    f.write(data)
                    os.fchmod(f.fileno(), 0o400)
            except FileExistsError:
                pass
            verified(local_bytes(dest), row["digest"])
            info["input"] = str(dest)
        return info


def cli():
    p = argparse.ArgumentParser(
        description="并行研究交稿。只在本机保存，正式结案沿用 research_close。"
    )
    sub = p.add_subparsers(dest="action", required=True)
    q = sub.add_parser("read", help="按开题返回的报告名核对版本、纠错与归档，只展开指定段")
    q.add_argument("reports", nargs="+")
    q.add_argument("--section", action="append", default=[], help="二级小标题或唯一片段，可重复")
    q.add_argument("--full", action="store_true")
    q = sub.add_parser("start", help="先开题，再为每位参与者建立独立目录，复核须先取得 review_of")
    q.add_argument("lease")
    q.add_argument("conversation")
    q.add_argument("--review", action="store_true")
    q = sub.add_parser("resume", help="按占位和会话找回本人的工作编号与未释放的保存位置")
    q.add_argument("lease")
    q.add_argument("conversation")
    q = sub.add_parser("save", help="从本人工作目录交一份小稿，不覆盖，不代表结案")
    q.add_argument("job")
    q.add_argument("file")
    q = sub.add_parser("collect", help="一次等多稿，只返回已到、未到和摘要，可选读原稿")
    q.add_argument("job")
    q.add_argument("tickets", nargs="+", help="工作编号/文件名")
    q.add_argument("--wait", type=float, default=0)
    q.add_argument("--show", action="store_true")
    q = sub.add_parser("bundle", help="核稿后主窗一次性保存合集，已有同版不能改写")
    q.add_argument("job")
    q.add_argument("version")
    q.add_argument("tickets", nargs="*", help="含主稿在内的所有编号/文件名，不填则读回合集")
    for action, help_text in (
        ("turn", "合入前排队，使用原结案流程并核验，结束后 release"),
        ("release", "释放本稿的保存位置，不代替研究结案"),
    ):
        q = sub.add_parser(action, help=help_text)
        q.add_argument("job")
        q.add_argument("version")
        if action == "turn":
            q.add_argument("--wait", type=float, default=0)
    q = sub.add_parser("find", help="按出处或口径查本机已保存或在途的公开版本")
    q.add_argument("query")
    q = sub.add_parser(
        "source", help="限获准公开原件。先按出处、定义、版本、截止日、可得日查重领取"
    )
    q.add_argument("job")
    for k in ("origin", "definition", "edition", "cutoff", "available"):
        q.add_argument(k)
    q.add_argument("--public-file", help="核过公开原件后登记，禁止持仓、受限或封存数据")
    q.add_argument("--use", action="store_true", help="按版本校验后写入独立副本")
    q = sub.add_parser("check", help="一次读回正式归档并核对提交范围")
    q.add_argument("reports", nargs="+")
    q.add_argument("--section", action="append", default=[], help="二级小标题或唯一片段，可重复")
    args = p.parse_args()
    if args.action in ("read", "check"):
        return reports.read(
            ROOT,
            args.reports,
            getattr(args, "section", ()),
            getattr(args, "full", False),
            args.action == "check",
        )
    home = Path(os.environ.get("LEI_LAB_HOME", "~/.lei_signal_lab")).expanduser().resolve()
    desk = Desk(
        ROOT,
        home,
        Path(os.environ.get("LEI_RESEARCH_COORD_DB", home / "research-coordinator.sqlite3")),
    )
    if args.action == "bundle":
        if not args.tickets:
            return desk.read_bundle(args.job, args.version)
        return desk.bundle(args.job, args.version, args.tickets)
    if args.action in ("turn", "release"):
        return desk.turn(args.job, args.version, getattr(args, "wait", 0), args.action == "release")
    if args.action == "find":
        return desk.find(args.query)
    if args.action == "resume":
        return desk.resume(args.lease, args.conversation)
    if args.action == "start":
        return desk.start(args.lease, args.conversation, args.review)
    if args.action == "collect":
        return desk.collect(args.job, args.tickets, args.wait, args.show)
    if args.action == "source":
        return desk.source(
            args.job,
            args.origin,
            args.definition,
            args.edition,
            args.cutoff,
            args.available,
            args.public_file,
            args.use,
        )
    return desk.save(args.job, args.file)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(json.dumps(cli(), ensure_ascii=False, separators=(",", ":")))
    except (
        OSError,
        subprocess.CalledProcessError,
        sqlite3.Error,
        ValueError,
        TypeError,
        LookupError,
        RuntimeError,
    ) as err:
        print(json.dumps(dict(error=str(err)), ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
