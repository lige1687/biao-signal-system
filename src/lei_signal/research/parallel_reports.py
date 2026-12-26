"""Small targeted reports over the authoritative registry. Never cache a verdict."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

REGISTRY = Path("docs/experiments/registry.json")
EXPERIENCE = REGISTRY.with_name("experience.json")
CATALOG = REGISTRY.with_name("INDEX.md")
KNOWLEDGE = Path("docs/research/strategy-lab-knowledge.v1.json")


def report_name(value):
    if value.startswith("docs/experiments/"):
        value = value.removeprefix("docs/experiments/")
    if not re.fullmatch(r"[\w.-]+-\d{4}-\d{2}-\d{2}(?:\.md)?", value):
        raise ValueError("只接受带日期的报告名")
    return REGISTRY.with_name(value if value.endswith(".md") else value + ".md").as_posix()


def stamp(path):
    st = path.stat()
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def sections(text):
    starts = list(re.finditer(r"^##[ \t]+(.+)$", text, flags=re.M))
    return [
        (
            h[1].strip(),
            text[h.start() : starts[i + 1].start() if i + 1 < len(starts) else len(text)],
        )
        for i, h in enumerate(starts)
    ]


def read(root, names, select=(), full=False, check=False):
    try:
        from . import claim_reviews
    except ImportError as exc:
        raise ValueError("本机更正核对功能不可用，先核原件，不复用旧结论") from exc
    if (REGISTRY, EXPERIENCE) != (claim_reviews.REGISTRY, claim_reviews.INDEX):
        raise ValueError("更正索引位置发生变化，须重新核实")
    paths = list(dict.fromkeys(map(report_name, names)))
    root = root.resolve()
    targets = [REGISTRY, EXPERIENCE, KNOWLEDGE, CATALOG, *paths]
    before = {}
    for rel in targets:
        p = root / rel
        if p.resolve() != p or not p.is_file():
            raise ValueError(f"原件缺失或链接异常，须核对 {rel}")
        before[p] = stamp(p)
    # Use the same live correction resolver as both research entry points.
    kb = json.loads((root / KNOWLEDGE).read_bytes())
    raw = json.loads((root / REGISTRY).read_bytes())["entries"]
    effective, reg, current = claim_reviews.search_sources(root, kb)
    if not effective or not reg:
        raise ValueError("更正或登记未核全，不展示旧结论")
    revised = claim_reviews.revised_reports(current)
    catalog = (root / CATALOG).read_text(encoding="utf-8")
    rows = [r for bucket in ("anti_patterns", "verified_edges") for r in kb[bucket]]
    result = []
    for rel in paths:
        entry = raw.get(rel, {})
        if (
            not entry.get("category")
            or not re.fullmatch(r"completed(?:_\w+)?", entry.get("execution_status", ""))
            or not (entry.get("sha256") or entry.get("report_sha256"))
        ):
            raise ValueError(f"{rel} 缺完结记录或指纹，回原件手工核实")
        body = (root / rel).read_bytes()
        digest = hashlib.sha256(body).hexdigest()
        if any(entry[key] != digest for key in ("sha256", "report_sha256") if key in entry):
            raise ValueError(f"{rel} 与登记版本不符")
        info = claim_reviews.lookup(root, rel)
        if any(x.get("status") == "unverified" for x in info):
            raise ValueError("更正未核全")
        text = body.decode()
        parts = sections(text)
        ids = [r["id"] for r in rows if r.get("report") == rel]
        links = [
            x
            for x in catalog.splitlines()
            if "(" + Path(rel).name + ")" in x or "(" + rel + ")" in x
        ]
        record = dict(
            report=rel,
            sha256=digest,
            category=entry["category"],
            effect=entry.get("effect_status", "未标明"),
            status=entry["execution_status"],
            corrections=info,
            archive_links=len(links),
            knowledge_ids=ids,
            experience_ids=[row["id"] for row in current if row.get("report") == rel],
            outline=[t for t, _ in parts],
        )
        if rel in revised or info:
            record["warning"] = revised.get(rel) or "先核对更正原段，旧文只供追溯"
        else:
            record["historical_only"] = reg[rel].get("oneLiner")
        if full:
            record["original"] = text
        elif select:
            excerpts = []
            for q in select:
                hits = [v for t, v in parts if t == q] or [v for t, v in parts if q and q in t]
                if len(hits) != 1:
                    raise ValueError(f"{rel} 章节不唯一或不存在，按目录指定标题")
                excerpts.append(hits[0])
            record["original"] = excerpts
        if check:
            if len(links) != 1 or not ids:
                raise ValueError(f"{rel} 目录或经验登记不完整，不能确认保存完成")
            record["indexed"] = True
        result.append(record)
    if check:
        changes = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "-z"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        staged = set(changes.stdout.decode().strip("\0").split("\0")) - {""}
        git_info = dict(
            staged_count=len(staged),
            related_staged=sorted(staged & set(map(str, targets))),
            warning="只核当前内容和暂存范围，未提交，未代替全库校验和研究结案",
        )
    if any(stamp(p) != before[p] for p in before):
        raise ValueError("核对期间资料已变，重新读取")
    return dict(reports=result, **(dict(git=git_info) if check else {}))
