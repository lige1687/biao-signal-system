"""Verified public releases for active research only. No quote refresh or order handlers.

A small reviewed issue ships with the study. New material can be appended one release
at a time via the existing local review importer. A newer observation or a deadline
invalidates the old interpretation even if the reader cannot open the replacement.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from .review_backdrop import _publication
from .review_inputs import ERRORS

ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parents[3]
BASE = "2c4200805e942c7c70937a50c7db5371941c33d71fb7f527f8ef98499ffbea4f"
FED = "https://www.federalreserve.gov/"
SPECS = {
    "output": ("国内生产总值", "estimate real_growth prior private_sales income"),
    "spending": ("消费支出和物价", "real_mom real_prior price_yoy core_yoy price_mom core_mom"),
    "jobs": (
        "就业",
        "payroll_k prior_k two_ago_k revision_k last_year_average_k unemployment wages_yoy",
    ),
    "prices": ("居民消费价格", "price_mom price_yoy core_mom core_yoy gas_mom shelter_mom"),
    "policy": (
        "联储政策",
        "low high change_bp prior_low prior_high reserves target ample "
        "growth_strong inflation_elevated",
    ),
    "outlook": (
        "联储预测",
        "growth unemployment inflation core core_prior year_end_rate rate_prior minimum maximum",
    ),
}
COMMON = {"period", "url", "values", "released_at", "check_at", "scheduled"}


def _eastern(text: str) -> datetime:
    d = datetime.fromisoformat(text)
    if d.tzinfo is None or d.astimezone(ET).utcoffset() != d.utcoffset():
        raise ValueError("公告需按当地日历登记")
    return d


def _data_source(k: str, row: dict, day: date) -> bool:
    link, p = row["url"], row["period"]
    stamp = day.strftime("%Y%m%d")
    if k == "policy":
        target = FED + "newsevents/pressreleases/monetary" + stamp
        check = _eastern(row["check_at"]).date()
        return (
            link == target + "a.htm"
            and row["instructions"] == target + "a1.htm"
            and row["calendar"] == FED + "monetarypolicy/fomccalendars.htm"
            and day <= date.fromisoformat(p) <= day + timedelta(days=5)
            and check <= date.fromisoformat(row["next_end"]) <= check + timedelta(days=3)
            and row["scheduled"]
        )
    if k == "outlook":
        return link == FED + f"monetarypolicy/fomcprojtabl{stamp}.htm" and p == str(day.year + 1)
    if k == "output":
        if not re.fullmatch(r"\d{4}-Q[1-4]", p):
            return False
        gap = pd.Period(day, "Q") - pd.Period(p.replace("-", ""), "Q")
        return gap.n in {1, 2} and bool(
            re.fullmatch(
                r"https://www\.bea\.gov/(?:sites/default/files/|news/)[a-zA-Z0-9./_-]+", link
            )
        )
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[012])", p):
        return False
    if (pd.Period(day, "M") - pd.Period(p, "M")).n not in {1, 2}:
        return False
    if k == "spending":
        return bool(
            re.fullmatch(
                r"https://www\.bea\.gov/news/\d{4}/personal-income-and-outlays-[a-z0-9-]+", link
            )
        )
    agency = "https://www.bls.gov/news.release/"
    tag = "empsit" if k == "jobs" else "cpi"
    return link in (agency + tag + ".nr0.htm", agency + f"archives/{tag}_{day:%m%d%Y}.htm")


def validate(packet: dict, now: datetime) -> datetime:
    """Check units, release vs observation and source structure, not original authorship."""
    if set(packet) != {"schema", "reviewed_at", "entries"} or packet["schema"] != 1:
        raise ValueError("资料版本不明")
    checked = datetime.fromisoformat(packet["reviewed_at"])
    if not checked.tzinfo or checked > now or not packet["entries"]:
        raise ValueError("原表未核对或核对日晚于当前时间")
    for k, row in packet["entries"].items():
        keys = COMMON | ({"next_end", "calendar", "instructions"} if k == "policy" else set())
        if k not in SPECS or set(row) != keys or type(row["scheduled"]) is not bool:
            raise ValueError("公告项目不符")
        pub, check = _eastern(row["released_at"]), _eastern(row["check_at"])
        age = {"output": 110, "policy": 90, "outlook": 140}.get(k, 50)
        if not (pub <= checked < check <= pub + timedelta(days=age)):
            raise ValueError("采集前或已过时的公告")
        v = row["values"]
        if (
            set(v) != set(SPECS[k][1].split())
            or any(
                type(x) not in {float, int}
                or not math.isfinite(x)
                or abs(x) > (40000 if name.endswith("_k") else 500 if name == "change_bp" else 100)
                or ((name.endswith("_k") or name == "change_bp") and int(x) != x)
                for name, x in v.items()
            )
            or not 0 <= v.get("unemployment", 0) <= 100
            or ".." in row["url"]
            or not _data_source(k, row, pub.date())
        ):
            raise ValueError("公告来源、月份、字段或单位需要核对")
        if k == "policy" and (
            not 0 <= v["low"] <= v["reserves"] <= v["high"]
            or v["prior_low"] < 0
            or any(v[j] not in {0, 1} for j in ("ample", "growth_strong", "inflation_elevated"))
            or not 0 < v["target"] < 20
            or any(
                not math.isclose((v[a] - v["prior_" + a]) * 100, v["change_bp"], abs_tol=1e-6)
                for a in ("low", "high")
            )
        ):
            raise ValueError("政策利率与公告不一致")
        if k == "outlook" and not v["minimum"] <= v["year_end_rate"] <= v["maximum"]:
            raise ValueError("预测中位数不在范围内")
        if k == "output" and v["estimate"] not in {1, 2, 3}:
            raise ValueError("季度修订版次不明")
    return checked


def _unique(items: list) -> dict:
    if len(dict(items)) != len(items):
        raise ValueError("来源重复")
    return dict(items)


def _load(blob: bytes) -> dict:
    if len(blob) > 32768:
        raise ValueError("只读取精简的官方摘要")
    return json.loads(blob, object_pairs_hook=_unique)


def _issues(cache: Path, now: datetime, root: Path) -> list[tuple[datetime, dict]]:
    packets = []
    directory = cache / "macro_context/research_policy"
    for path in [
        root / "docs/research/us-publications.v1.json",
        *sorted(directory.glob("official-*.json")),
    ]:
        blob = path.read_bytes()
        digest = hashlib.sha256(blob).hexdigest()
        if not (
            digest == BASE
            if path.name == "us-publications.v1.json"
            else path.name == f"official-{digest}.json"
        ):
            raise ValueError("原表摘要有变化，须核新版本")
        item = _load(blob)
        when = datetime.fromisoformat(item["reviewed_at"])
        if when > now:
            continue
        packets.append((validate(item, now), item["entries"]))
    return sorted(packets, key=lambda pair: pair[0])


def _merge(issues: list[tuple[datetime, dict]]) -> dict:
    latest = {}
    for _stamp, rows in issues:
        for name, item in rows.items():
            if name in latest:
                prev = latest[name]
                if (
                    _eastern(prev["released_at"]) > _eastern(item["released_at"])
                    or item["period"] < prev["period"]
                    or (item["released_at"] == prev["released_at"] and item != prev)
                ):
                    raise ValueError("同一期公告内容矛盾或新版次倒退")
            latest[name] = item
    return latest


def import_releases(
    source: Path, cache: Path, now: datetime, record: bool = False, *, root: Path = ROOT
) -> dict:
    """Accept checked official facts only, never silently replace an older observation."""
    body = _load(source.read_bytes())
    at = validate(body, now)
    live = _issues(cache, now, root)
    if live and at < live[-1][0]:
        raise ValueError("请核对新增资料的时间")
    if any(_eastern(v["check_at"]) <= now for v in body["entries"].values()):
        raise ValueError("新增资料需先核下一期")
    _merge([*live, (at, body["entries"])])
    data = json.dumps(body, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(data).hexdigest()
    if record:
        directory = cache / "macro_context/research_policy"
        directory.mkdir(parents=True, exist_ok=True)
        p = directory / f"official-{digest}.json"
        if not p.exists():
            with p.open("xb") as f:
                f.write(data)
        if p.read_bytes() != data or _merge(_issues(cache, now, root)) != _merge(
            [*live, (at, body["entries"])]
        ):
            raise ValueError("未能回读同一份已核的公告")
    return {
        "用途": "只供主动研究",
        "核对日": str(at.date()),
        "保存已核对的资料": record,
        "公告": [SPECS[k][0] for k in body["entries"]],
        "摘要校验": digest,
    }


def publications(
    cache: Path, now: datetime, *, root: Path = ROOT, notices: dict | None = None
) -> tuple[dict, list[str]]:
    """A monthly release expires independently. Do not relabel an obsolete figure 'latest'."""
    try:
        present = _merge(_issues(cache, now, root))
    except ERRORS:
        return {}, ["美国公告摘要、日期或原表版本冲突，暂停采用。"]
    active = {}
    gaps = []
    for k, (title, _) in SPECS.items():
        row = present.get(k)
        if not row or _eastern(row["check_at"]) <= now:
            gaps.append(f"美国{title}需核对新公告。")
            continue
        active[k] = row
    if "spending" in active:
        try:
            pub, report, fields, _ = _publication(
                cache, "bea-personal-outlays", "www.bea.gov", now.date(), 50
            )
        except ERRORS:
            pass  # Primary survey is available on its own.
        else:
            s = active["spending"]
            if pub >= _eastern(s["released_at"]).date():
                try:
                    agrees = report["period"] == s["period"] and all(
                        fields[label]["unit"] == "%"
                        and fields[label]["value"] == s["values"][field]
                        for label, field in (
                            ("扣除物价后的个人消费", "real_mom"),
                            ("个人消费价格", "price_mom"),
                            ("扣除食品和能源的个人消费价格", "core_mom"),
                        )
                    )
                except ERRORS:
                    agrees = False
                if not agrees:
                    active.pop("spending")
                    gaps.append("美国消费公告已有更新或与本机同月数字不同，暂不沿用。")
    if (
        "outlook" in active
        and "policy" in active
        and _eastern(active["outlook"]["released_at"]) > _eastern(active["policy"]["released_at"])
    ):
        active.pop("policy")
        gaps.append("已有较新的联储预测，需要补同日利率决定。")
    from .us_release_watch import reconcile

    reconcile(cache, now, present, active, gaps, notices)
    return active, gaps


def latest_monthly_change(cache: Path, now: datetime, *, root: Path = ROOT) -> dict | None:
    """Allow newer, verified monthly changes without reconstructing missing annual rates.

    Some BEA captures have only a calendar date. Wait until the next US date,
    and never revive the same edition after expiry or a consistency failure.
    """
    try:
        last = _merge(_issues(cache, now, root)).get("spending")
        when, doc, items, link = _publication(
            cache, "bea-personal-outlays", "www.bea.gov", now.date(), 40
        )
        period = pd.Period(doc["period"], "M")
        if (
            not last
            or doc["period"] <= last["period"]
            or when <= _eastern(last["released_at"]).date()
            or when >= now.astimezone(ET).date()
            or (pd.Period(when, "M") - period).n not in {1, 2}
            or str(period - 1) != doc["previous_period"]
            or not _data_source("spending", dict(period=doc["period"], url=link), when)
        ):
            return None
        fields = [
            items[k]
            for k in ("扣除物价后的个人消费", "个人消费价格", "扣除食品和能源的个人消费价格")
        ]
        if not all(
            v["basis"] == "较上月，采用同一版表的一位小数"
            and v["unit"] == "%"
            and type(v["value"]) in {float, int}
            and -100 < v["value"] < 100
            for v in fields
        ):
            return None
        a, b, c = [v["value"] for v in fields]
        return dict(
            period=str(period),
            published=str(when),
            url=link,
            text=f"{when}的美国消费月报显示，{period}实际消费环比{a:+.1f}%，"
            f"个人消费价格环比{b:+.1f}%，扣除食品和能源后环比{c:+.1f}%。"
            "新报只有月度变化，年涨幅仍待核对，不能直接与联储的年度目标比较。",
        )
    except ERRORS:
        return None
