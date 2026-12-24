"""One interactive, local-only receipt for a reviewed report from the visible Gemini page."""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import html
import json
import os
import re
import secrets
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path.home() / ".local/state/lei-review/gemini-receipts"
LIMIT = 6_000_000
BLOCKED = re.compile(
    r"(?i)(?:/Users/|/Volumes/|\x00|[?&#](?:access_token|key|code|auth|token|signature|password|secret)=|"
    r"https?://(?:accounts|gemini|notebook|notebooklm|drive|docs)\.google\.com/|"
    r"Bearer [\w.-]{10,}|-----BEGIN [^\n]{0,30}PRIVATE KEY|[\w.-]+@(?:gmail|googlemail)\.com\b)"
)


def units(s):
    raw = s.encode("utf-16le")
    value = 1
    for i in range(0, len(raw), 2):
        value = (31 * value + raw[i] + (raw[i + 1] << 8)) & 0xFFFFFFFF
    return len(raw) // 2, value  # Transfer check only. Use SHA-256 for stored bytes.


def unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError
    return out


def validate(text, expected, size, checksum):
    if not text or len(text) > LIMIT or units(text) != (size, checksum):
        raise ValueError
    data = json.loads(text, object_pairs_hook=unique)
    return check_document(data, expected)


def check_document(data, expected):
    if (
        not isinstance(data, dict)
        or set(data) != {"format", "title", "headings", "body", "tables", "used"}
        or data["format"] != "雷系统谷歌成稿核对版1"
    ):
        raise ValueError
    body_text = json.dumps(data, ensure_ascii=False)
    if BLOCKED.search(body_text) or "\\u0000" in body_text:
        raise ValueError
    ttl = data["title"]
    body = data["body"]
    sec = data["headings"]
    tables = data["tables"]
    used = data["used"]
    if not (
        isinstance(ttl, str)
        and ttl == expected
        and not re.search(r"[\x00-\x1f<>]", ttl)
        and 1 < len(ttl) <= 300
        and isinstance(body, str)
        and body.strip().startswith(ttl)
        and len(body) > len(ttl) + 30
        and isinstance(sec, list)
        and sec
        and sec[0] == ttl
        and isinstance(tables, list)
        and isinstance(used, list)
        and used
    ):
        raise ValueError
    if any(not isinstance(s, str) or not s.strip() or s not in body for s in sec):
        raise ValueError

    def squash(s):
        return "".join(s.split())

    content = squash(body)
    for table in tables:
        if not isinstance(table, list) or not table:
            raise ValueError
        for row in table:
            if (
                not isinstance(row, list)
                or not row
                or any(not isinstance(c, str) or squash(c) not in content for c in row)
            ):
                raise ValueError
    for item in used:
        if (
            not isinstance(item, dict)
            or set(item) != {"title", "href"}
            or not all(isinstance(v, str) for v in item.values())
        ):
            raise ValueError
        u = urlsplit(item["href"])
        if (
            u.scheme not in ("http", "https")
            or not u.hostname
            or u.username
            or u.password
            or u.port
            or u.hostname.endswith((".local", ".internal", ".localhost"))
            or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", u.hostname)
        ):
            raise ValueError
    return data


def receive(text, expected, size, checksum, folder=ROOT):
    doc = validate(text, expected, size, checksum)
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if folder.resolve() != folder or folder.stat().st_mode & 0o077:
        raise ValueError
    path = folder / (digest + ".json")
    # No overwrites, including a race between two local research sessions.
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        try:
            os.link(tmp.name, path)
            state = "已在本机保存并读回"
        except FileExistsError:
            state = "已有同版，未重复保存"
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_mode & 0o077
            or path.read_bytes() != raw
        ):
            raise ValueError
        if json.loads(path.read_text()) != doc:
            raise ValueError
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return summary(doc, digest, state)


def summary(doc, digest, state="本机已收成稿，证据须独立复核"):
    return dict(
        state=state,
        title=doc["title"],
        chars=len(doc["body"]),
        headings=len(doc["headings"]),
        tables=[len(t) for t in doc["tables"]],
        used=len(doc["used"]),
        links=len({u["href"] for u in doc["used"]}),
        sha256=digest,
    )


def read_one(digest, folder=ROOT):
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError
    f = folder / (digest + ".json")
    if f.resolve() != f or not f.is_file() or f.stat().st_size > LIMIT * 5:
        raise ValueError
    raw = f.read_bytes()
    if (
        hashlib.sha256(raw).hexdigest() != digest
        or folder.stat().st_mode & 0o077
        or f.stat().st_mode & 0o077
    ):
        raise ValueError
    doc = json.loads(raw, object_pairs_hook=unique)
    return check_document(doc, doc["title"])


def find(keyword, folder=ROOT):
    # Search only the designated folder, return titles and counts, never raw text.
    q = keyword.casefold().strip()
    if not q or len(q) > 300 or folder.resolve() != folder:
        raise ValueError
    reports = []
    bad = 0
    for f in folder.glob("*.json"):
        try:
            doc = read_one(f.stem, folder)
            if q in doc["title"].casefold():
                reports.append(summary(doc, f.stem))
        except (
            TypeError,
            OSError,
            KeyError,
            ValueError,
            RuntimeError,
            RecursionError,
            AttributeError,
        ):
            bad += 1
    return dict(matches=reports, unreadable=bad)


def bind_target(record, slot, conversation, base=ROOT.parent):
    """Restrict pinning to a live, previously recorded, local job."""
    if (
        not re.fullmatch("[a-z0-9][a-z0-9-]{1,72}", record)
        or not re.fullmatch("[a-z][a-z0-9_]{0,31}", slot)
        or not re.fullmatch("[0-9a-f]{12,32}", conversation)
    ):
        raise ValueError
    target = base / record / "working.json"
    entries = base / "macro-notebook-20261223/entry.md"
    if (
        target.resolve() != target
        or not target.is_file()
        or target.stat().st_size > 250000
        or target.stat().st_mode & 0o077
        or entries.resolve() != entries
        or not entries.is_file()
        or entries.stat().st_size > 1000000
        or entries.read_text().splitlines().count(str(target)) != 1
    ):
        raise ValueError
    raw = target.read_bytes()
    job = json.loads(raw, object_pairs_hook=unique)
    item = job["topic_checkpoints"][slot]
    if (
        not re.fullmatch(
            r"https://gemini[.]google[.]com/(?:u/[0-9]+/)?app/" + conversation, job[slot]["url"]
        )
        or item["stage"] not in ("pending", "received", "book_verified")
        or job.get("receipt_book") != "宏观模型"
    ):
        raise ValueError
    return target, raw, job, item


def checked_book(proof, digest, doc):
    """A controller records what was actually re-opened. The CLI cannot see a remote book."""
    if not isinstance(proof, dict) or set(proof) != {
        "receipt_sha256",
        "book",
        "source",
        "heading",
        "owner_only",
        "unique_reopened",
        "content_checked",
        "matched_tables",
        "matched_references",
    }:
        return False
    source = proof["source"]
    return (
        proof["receipt_sha256"] == digest
        and proof["book"] == "宏观模型"
        and proof["heading"] == doc["title"]
        and isinstance(source, str)
        and 1 < len(source.strip()) <= 180
        and not source.startswith("研究核对｜")
        and not re.search(r"[/@<>\\\x00-\x1f]|https?:|\d{9,}", source, re.I)
        and not BLOCKED.search(source)
        and proof["owner_only"] is True
        and proof["unique_reopened"] is True
        and proof["content_checked"] is True
        and type(proof["matched_tables"]) is int
        and proof["matched_tables"] == len(doc["tables"])
        and type(proof["matched_references"]) is int
        and proof["matched_references"] == len({r["href"] for r in doc["used"]})
    )


def bind_receipt(spec, receipt, base=ROOT.parent, *, book=None):
    """Record a receipt first. Book review is always a separate, explicitly requested action."""
    rec, key, cid = spec
    doc = read_one(receipt["sha256"], base / "gemini-receipts")
    if doc["title"] != receipt["title"]:
        raise ValueError
    target, _, _, _ = bind_target(rec, key, cid, base)
    with target.open("rb") as active:
        fcntl.flock(active, fcntl.LOCK_EX)
        path, raw, job, item = bind_target(rec, key, cid, base)
        if path.stat().st_ino != os.fstat(active.fileno()).st_ino:
            raise ValueError
        same = (
            item.get("receipt_sha256") == receipt["sha256"]
            and item.get("receipt_title") == doc["title"]
            and item["stage"] in ("received", "book_verified")
        )
        now = dt.datetime.now().astimezone()
        if dt.datetime.fromisoformat(item["checked"]) > now:
            raise ValueError
        stamp = now.isoformat(timespec="seconds")
        if book is not None:
            if not same or not checked_book(book, receipt["sha256"], doc):
                raise ValueError
            if item["stage"] == "book_verified" and item.get("book_readback") == book:
                return "已核对同一份笔记本来源，未修改"
            if item["stage"] != "received" or item.get("book_readback"):
                raise ValueError
            item.update(stage="book_verified", checked=stamp, book_readback=book)
            job[key].update(state="已入本并读回", last="已核对原成稿与笔记本来源，论文证据另核。")
            message = "已登记原本读回结果，保留本机原成稿。原件和判断另核。"
        else:
            if same:
                return "同一原题已有同一版本，保留原记录"
            if item.get("receipt_sha256") or item["stage"] != "pending":
                raise ValueError
            item.update(
                stage="received",
                checked=stamp,
                receipt_sha256=receipt["sha256"],
                receipt_title=doc["title"],
                received_at=stamp,
            )
            job[key].update(state="已收成稿，原件和归本另核", last="已读回本机正文与采用来源。")
            message = "原题已登记本机收件，原件与笔记本须分别复核"
        job["asof"] = stamp
        backup = target.parent / ("before-receipt-" + hashlib.sha256(raw).hexdigest() + ".json")
        if not backup.exists():
            with backup.open("xb") as bkp:
                os.fchmod(bkp.fileno(), 0o600)
                bkp.write(raw)
        if backup.resolve() != backup or backup.read_bytes() != raw:
            raise ValueError
        data = json.dumps(job, ensure_ascii=False, indent=2).encode()
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            if path.read_bytes() != raw:
                raise ValueError
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        if path.read_bytes() != data:
            raise ValueError
        return message


def run(expected, size, checksum, bind=None):
    if bind:
        bind_target(*bind)
    if (
        not 1 < len(expected) <= 300
        or not 1 <= size <= LIMIT
        or not 0 <= checksum <= 0xFFFFFFFF
        or BLOCKED.search(expected)
        or "\n" in expected
    ):
        raise ValueError("题名或长度有误")
    os.umask(0o077)
    nonce = secrets.token_urlsafe(32)
    result = []

    class SingleReportHTTP(HTTPServer):
        def handle_error(self, request, client_address):
            # Never log the request body, page address, or form fields.
            pass

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(8)

        def send_page(self, code, content):
            page = (
                '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                "<title>雷系统 · 收取公开报告</title>"
                "<style>body{font:17px/1.7 system-ui;color:#1c2b3a;"
                "margin:8vh auto;padding:0 26px;max-width:700px}"
                "h1{font-size:27px}small{color:#516575}"
                "textarea{box-sizing:border-box;display:block;margin:8px 0 16px;"
                "padding:12px;width:100%;height:180px;border:1px solid #91a4b4;border-radius:8px}"
                "button{background:#155652;color:white;"
                "border:0;padding:9px 20px;border-radius:8px;font:inherit}"
                "</style><main><small>雷系统　仅限本机</small>" + content + "</main></html>"
            ).encode()
            self.send_response(code)
            for name, value in [
                ("Content-Type", "text/html;charset=utf-8"),
                ("Content-Length", str(len(page))),
                ("Cache-Control", "no-store"),
                ("Referrer-Policy", "same-origin"),
                ("X-Content-Type-Options", "nosniff"),
                (
                    "Content-Security-Policy",
                    "default-src 'none'"
                    + chr(59)
                    + " style-src 'unsafe-inline'"
                    + chr(59)
                    + " form-action 'self'"
                    + chr(59)
                    + " frame-ancestors 'none'"
                    + chr(59)
                    + " base-uri 'none'",
                ),
            ]:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(page)

        def valid(self):
            return (
                self.headers.get("Host") == host
                and self.path == "/"
                and self.client_address[0] == "127.0.0.1"
            )

        def do_GET(self):
            if not self.valid():
                return self.send_page(404, "未找到")
            self.send_page(
                200,
                "<h1>收取已完成的公开报告</h1><p>" + html.escape(expected) + "</p>"
                '<form method="post" autocomplete="off"><input type="hidden" name="check" value="'
                + nonce
                + '">'
                "<label>已核对的正文、表格和实际引用"
                '<textarea name="report" required spellcheck="false"></textarea></label>'
                "<button>核对并保存到本机</button></form><p><small>"
                "只收本篇，重复内容不再写入。不会发起研究、上传资料或改变笔记本权限。</small></p>",
            )

        def do_POST(self):
            if (
                not self.valid()
                or self.headers.get("Origin") != "http://" + host
                or self.headers.get("Transfer-Encoding")
                or self.headers.get_content_type() != "application/x-www-form-urlencoded"
            ):
                return self.send_page(403, "仅接收本机页面提交")
            try:
                length = int(self.headers["Content-Length"])
                if not 1 <= length <= min(9 * size + 512, 9 * LIMIT):
                    raise ValueError
                data = parse_qs(
                    self.rfile.read(length).decode("ascii"),
                    strict_parsing=True,
                    max_num_fields=2,
                    errors="strict",
                )
                if (
                    set(data) != {"check", "report"}
                    or data["check"] != [nonce]
                    or len(data["report"]) != 1
                ):
                    raise ValueError
                receipt = receive(data["report"][0], expected, size, checksum)
                if bind:
                    try:
                        receipt["record"] = bind_receipt(bind, receipt)
                    except (
                        ValueError,
                        TypeError,
                        OSError,
                        KeyError,
                        AttributeError,
                        RuntimeError,
                        RecursionError,
                    ):
                        receipt["record"] = "已存本机，原题登记待核，勿重复提交"
            except (ValueError, TypeError, OSError, KeyError, AttributeError, RecursionError):
                return self.send_page(
                    422, "<h1>未通过核对</h1>请检查标题、正文、出处和传送内容。已存版本保持不变。"
                )
            result.append(receipt)
            self.send_page(
                200,
                "<h1>"
                + receipt["state"]
                + "</h1><p>"
                + html.escape(expected)
                + "</p>"
                + html.escape(receipt.get("record", ""))
                + f"<p>已核对正文和 {len(receipt['tables'])} 张表格，"
                f"采用来源 {receipt['used']} 条。</p>"
                "<small>仍需逐项打开原件核实。未向云端发送内容。</small>",
            )

    with SingleReportHTTP(("127.0.0.1", 0), Handler) as server:
        host = "127.0.0.1:" + str(server.server_port)
        print("http://" + host + "/", flush=True)
        deadline = time.monotonic() + 300
        while not result and time.monotonic() < deadline:
            server.timeout = max(0.01, deadline - time.monotonic())
            server.handle_request()
    if not result:
        print("此次接收已到期，先核实原件和已收记录。")
        return 2
    print(json.dumps(result[0], ensure_ascii=False), flush=True)
    return 0


def main():
    ap = argparse.ArgumentParser(
        description="仅收取已核过的公开网页成稿，或只读核收记录。不会连接谷歌。"
    )
    subs = ap.add_subparsers(dest="op", required=True)
    rc = subs.add_parser("receive", help="打开一次本机接收入口，收到即关，最长五分钟")
    rc.add_argument("title")
    rc.add_argument("units", type=int)
    rc.add_argument("check", type=int)
    rc.add_argument(
        "--bind",
        nargs=3,
        metavar=("RECORD", "SLOT", "ORIGINAL_ID"),
        help="已核原会话、身份、标题与实际正文后，将收到的版本对应到这一项已启动的原题",
    )
    bc = subs.add_parser("record-book", help="只登记已重新打开并核实的归本结果，不向谷歌写入")
    bc.add_argument("--bind", required=True, nargs=3, metavar=("RECORD", "SLOT", "ORIGINAL_ID"))
    fd = subs.add_parser("find", help="按公开报告题名关键词只读查询")
    fd.add_argument("keyword")
    rd = subs.add_parser("read", help="按完整核收标识校验并读取")
    rd.add_argument("digest")
    rd.add_argument(
        "--part", default="summary", choices=["summary", "body", "tables", "headings", "used"]
    )
    args = ap.parse_args()
    try:
        if args.op == "receive":
            return run(args.title, args.units, args.check, args.bind)
        if args.op == "record-book":
            proof = json.loads(sys.stdin.read(5000), object_pairs_hook=unique)
            pin = dict(sha256=proof["receipt_sha256"], title=proof["heading"])
            print(bind_receipt(args.bind, pin, book=proof))
            return 0
        if args.op == "find":
            out = find(args.keyword)
        else:
            doc = read_one(args.digest)
            out = summary(doc, args.digest) if args.part == "summary" else doc[args.part]
        print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False))
        return 0
    except (ValueError, OSError, TypeError, KeyError, RuntimeError, AttributeError, RecursionError):
        print("未能核收。检查原题、已有版本和本机存储，勿重投或覆盖原件。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
