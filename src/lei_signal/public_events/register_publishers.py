"""Add vetted subscriptions to the existing trusted-source directory without replacing other work."""

import argparse
from copy import deepcopy
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from . import data_root
from .publisher_news import DIRECTORY

DEFAULTS = DIRECTORY.parents[2] / "configs/weekly-news-enrollment.v1.json"


def identity(url):
    parts = urlsplit(url or "")
    return (parts.hostname or "").removeprefix("www.").lower(), parts.path.rstrip("/")


def enroll(catalog, proposal):
    category = proposal["category"]
    shared_category = next((row for row in catalog["categories"] if row["id"] == category["id"]), None)
    if shared_category is None:
        catalog["categories"].append(deepcopy(category))
    elif proposal.get("replaces_category_description") and shared_category.get("description") == proposal["replaces_category_description"]:
        shared_category["description"] = category["description"]
    # The page already displays live counts; older catalogs embedded counts in the introduction.
    if "intro" in catalog:
        catalog["intro"] = re.sub(
            r"按我们研究与日常讨论最关心的 \d+ 大能力方向（[^）]*）整理 \d+ 个已核高信噪比来源",
            "按研究与日常讨论的用途整理来源", catalog["intro"], count=1,
        )
    for new in proposal["sources"]:
        site = identity(new.get("reuse_url") or new["url"])
        matches = [
            row for row in catalog["sources"]
            if row["id"] == new["id"] or any(identity(row.get(k)) == site for k in ("url", "secondary_url"))
            or row.get("weekly_news", {}).get("feed_url") == new["weekly_news"]["feed_url"]
        ]
        if len(matches) > 1:
            raise ValueError(f"同一发布者已匹配多条目录记录：{new['id']}")
        if not matches:
            if new.get("reuse_url"):
                raise ValueError(f"需要复用的目录记录尚未就绪：{new['id']}")
            catalog["sources"].append(deepcopy(new))
            continue
        existing = matches[0]
        if site not in {identity(existing.get(k)) for k in ("url", "secondary_url")}:
            raise ValueError(f"同名记录的原站不同：{new['id']}")
        caps = existing.setdefault("capabilities", [existing["category"]])
        if category["id"] not in caps:
            caps.append(category["id"])
        existing.setdefault("weekly_news", deepcopy(new["weekly_news"]))
        if new.get("secondary_url") and not existing.get("secondary_url"):
            existing["secondary_url"] = new["secondary_url"]
            if new.get("secondary_label"):
                existing["secondary_label"] = new["secondary_label"]
        for field in ("tier", "cost_tier", "horizons"):
            if field in new:
                existing.setdefault(field, deepcopy(new[field]))
        topics = {trace.get("topic") for trace in existing.get("traces", [])}
        existing.setdefault("traces", []).extend(t for t in new["traces"] if t["topic"] not in topics)
    return catalog


def register(directory, spec, apply):
    original = directory.read_bytes()
    base = json.loads(original)
    merged = deepcopy(base)
    for proposal in (spec if isinstance(spec, (tuple, list)) else [spec]):
        enroll(merged, json.loads(proposal.read_bytes()))
    if merged == base:
        return "已登记"
    if not apply:
        return "可增量登记"
    backups = data_root() / "catalog-backups"
    backups.mkdir(parents=True, exist_ok=True)
    backup = backups / (hashlib.sha256(original).hexdigest() + ".json")
    if not backup.exists():
        with backup.open("xb") as f:
            f.write(original)
    if backup.read_bytes() != original:
        raise OSError("来源目录备份未核对")
    payload = (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=directory.parent, delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            os.chmod(staged, directory.stat().st_mode & 0o777)
            if directory.read_bytes() != original:
                raise RuntimeError("另一个窗口刚更新了来源目录，请基于新版重试")
            os.replace(staged, directory)
        finally:
            staged.unlink(missing_ok=True)
    if directory.read_bytes() != payload:
        raise OSError("来源目录写入后内容不一致")
    return "已将订阅登记到优秀信息来源"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--spec", type=Path, action="append")
    args = parser.parse_args()
    specs = args.spec or [DEFAULTS, DEFAULTS.with_name("weekly-economic-releases.v1.json")]
    print(register(DIRECTORY, specs, args.apply))
