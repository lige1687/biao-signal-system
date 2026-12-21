"""A small local reading list for Codex. No saved recommendation, user question or model output.

The only writer is an explicit controller action after reading the public pages. A note is
a research lead on later reads, never automatic permission to reuse that day's verdict.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from .decision_packet import CN, NY, _supplements, digest, require, verify
from .decision_questions import ASSETS
from .decision_views import review_views
from .public_market_picture import _FAILURES

_FOLDER = "weekly-report-readings"
_FILE = re.compile(r"(ndx|sox|spx|cn_semi|star50)-(\d{8}T\d{6})-([a-f0-9]{64})\.json")
_FIELDS = {"subject", "checked_at", "view", "originals", "anchors"}


def _primary(fact):
    return digest([fact[name] for name in ("as_of", "published", "urls", "summary")])


def _project(packet, view):
    originals, anchors, refs = [], {}, []
    key = packet["scope"]["key"]
    for ref in view["check_refs"]:
        row = packet["facts"][ref]
        if row["use"] == "original":
            originals.append(
                {k: row[k] for k in ("label", "as_of", "published", "summary", "limit")}
                | {"subject": key, "url": row["urls"][0], "checked_original": True}
            )
            refs.append(f"original_{len(originals)}")
        else:
            require(
                ref in {"memory_mix", "chip_output"},
                "跨提问保留的观点要能重新核到本周公司或行业原件，不能沿用收盘和估值。",
            )
            anchors[ref] = _primary(row)
            refs.append(ref)
    article = {k: v for k, v in view.items() if k not in {"publisher", "use"}}
    return dict(
        subject=key,
        checked_at=packet["checked_at"],
        view=dict(article, check_refs=refs),
        originals=originals,
        anchors=anchors,
    )


def _check(note, facts, now):
    require(isinstance(note, dict) and set(note) == _FIELDS, "本地阅读记录不完整。")
    key = note["subject"]
    stamp = datetime.fromisoformat(note["checked_at"])
    require(
        key in ASSETS and stamp.utcoffset() is not None and stamp <= now, "资料对象或核对时间有误。"
    )
    scope = {"key": key, "market": ASSETS[key].market}
    zone = NY if scope["market"] == "us" else CN
    selected = {}
    for ref, value in note["anchors"].items():
        require(
            ref in {"memory_mix", "chip_output"} and _primary(facts[ref]) == value,
            "原有出货或产量资料已更正，需重新对照。",
        )
        selected[ref] = facts[ref]
    extra = _supplements(note["originals"], scope, stamp)
    selected.update(extra)
    require(
        set(selected) == set(note["view"]["check_refs"]) and len(selected) <= 3,
        "记录混有本次未核对的材料。",
    )
    for row in selected.values():
        published = date.fromisoformat(row["published"])
        # The article is always from the last seven days. A separately dated older
        # disclosure is useful for comparison only, as in the normal review protocol.
        require(
            0
            <= (now.astimezone(zone).date() - published).days
            <= (45 if row["use"] == "original" else 6)
            and published <= stamp.astimezone(zone).date(),
            "对照资料超过可用时间，重新核原件。",
        )
    review_views([note["view"]], scope, selected, stamp)
    view = review_views([note["view"]], scope, selected, now)[0]
    return dict(
        checked_at=stamp.isoformat(),
        article=view,
        originals=note["originals"],
        prior_only=[
            ref
            for ref, f in extra.items()
            if (now.astimezone(zone).date() - date.fromisoformat(f["published"])).days > 6
        ],
        scope="此前核过公开材料。本次需查有无更正，不能当成另一条独立消息。",
    )


def keep(packet, cache, now):
    """Store one small, content-addressed record per opinion. Never overwrite an earlier read."""
    verify(packet, now=now)
    articles = packet.get("reports")
    require(articles, "本题没有已读并注明范围的机构或作者观点。")
    directory = Path(cache) / _FOLDER
    require(not directory.is_symlink(), "本地阅读目录不是普通文件夹。")
    staged = []
    for view in articles:
        note = _project(packet, view)
        _check(note, packet["facts"], now)
        stamp = datetime.fromisoformat(note["checked_at"]).astimezone(UTC)
        path = directory / f"{note['subject']}-{stamp:%Y%m%dT%H%M%S}-{digest(note)}.json"
        raw = json.dumps(note, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
        require(len(raw) <= 16384 and not path.is_symlink(), "本条阅读记录过大或位置异常。")
        staged.append((path, raw))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path, raw in staged:
        if not path.exists():
            with path.open("xb") as f:
                f.write(raw)
        require(path.is_file() and path.read_bytes() == raw, "阅读记录未能核对，不能当作已保存。")
    return len(staged)


def recent(cache, key, now, week):
    """Read only the last seven publication dates. Revalidate the source anchors on every call."""
    from .decision_reports import attach_public_checks

    directory = Path(cache) / _FOLDER
    if directory.is_symlink() or not directory.is_dir():
        return []
    local = {"facts": {}}
    attach_public_checks(local, week, {}, now)

    def eligible():
        for asset in ("sox", "cn_semi") if key == "semi_unspecified" else (key,):
            for delta in range(9):  # allow differences between UTC and publication dates
                day = now.astimezone(UTC) - timedelta(days=delta)
                yield from directory.glob(f"{asset}-{day:%Y%m%d}T*.json")

    out, seen = [], set()
    for file in sorted(eligible(), key=lambda p: p.name.rsplit("-", 2)[-2], reverse=True)[:40]:
        try:
            match = _FILE.fullmatch(file.name)
            require(
                match
                and not file.is_symlink()
                and file.is_file()
                and 0 < file.stat().st_size <= 16384,
                "无法核对本地阅读记录。",
            )
            v = json.loads(file.read_bytes())
            stamp = datetime.fromisoformat(v["checked_at"]).astimezone(UTC)
            require(
                match.groups() == (v["subject"], stamp.strftime("%Y%m%dT%H%M%S"), digest(v)),
                "本地阅读记录已变动。",
            )
            row = _check(v, local["facts"], now)
            column = (v["subject"], row["article"]["column"])
            if column not in seen:
                out.append(row)
                seen.add(column)
            if len(out) >= 3:
                break
        except _FAILURES:
            continue
    return out


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description="只保存已核公开观点与直接对照材料，不保存问题和判断。"
    )
    parser.add_argument("--keep", action="store_true", required=True)
    parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(1_048_577)
        require(len(raw) <= 1_048_576, "输入过大，未保存。")
        count = keep(json.loads(raw), Path.home() / ".lei_signal_lab/cache", datetime.now(UTC))
        print(json.dumps({"saved": count}))
    except _FAILURES:
        sys.exit("公开观点与对照日期、原件或保存位置未核齐，请核对后再用。")
