"""Keep the first verified aggregate for a close, without retaining company names or quotes.

New notices, revised accounts and changes in the roster cannot overwrite what
an earlier review would have shown. There is no simulated trading here.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from . import china_industry as group
from . import china_macro as econ
from . import china_release as pub

DIRECTORY = "first_seen"
TITLES = {
    "operations": "央行隔夜操作",
    "rates": "贷款市场报价",
    "economy": "生产、消费与投资",
    "prices": "物价",
    "orders": "制造业调查",
    "credit": "社会融资与贷款",
    "budget": "财政收支",
}


def _name(cache, key, day):
    if key not in (*TITLES, "groups"):
        raise ValueError("记录种类不明")
    return Path(cache) / pub.BASE / DIRECTORY / f"{key}-{pub.day(day)}.json"


def _load(path, key, now):
    if path.is_symlink() or path.stat().st_size > 300000:
        raise ValueError("记录异常")
    x = json.loads(path.read_bytes())
    z = x["record"]
    if (
        pub.digest(z) != x["sha256"]
        or z["format"] != 1
        or z["key"] != key
        or path.name != f"{key}-{pub.day(z['date'])}.json"
        or pub.local(datetime.fromisoformat(z["at"])) > now
        or z["date"] > z["at"][:10]
    ):
        raise ValueError("记录校验失败")
    return z


def _keep(cache, key, stamp, build, now):
    path = _name(cache, key, stamp)
    if path.is_file():
        _load(path, key, now)
        return False
    contents = build()
    if not contents:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    z = dict(format=1, key=key, date=stamp, at=now.isoformat(), values=contents)
    data = pub.canonical(dict(record=z, sha256=pub.digest(z)))
    if len(data) > 300000 or stamp > str(now.date()):
        raise ValueError("记录无法核实")
    # A temporary file and a same-directory link give a first-writer guarantee.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".new-") as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            _load(path, key, now)
            return False
    if _load(path, key, now) != z:
        raise ValueError("首次接收记录落盘不符")
    return True


def _pack(x):
    if not x.get("dates"):
        return {}
    return {
        "report": x["report"],
        "last_report": x["last_report"],
        "roster": x["roster"],
        "source": x["price_source"],
    }


def _counts(frame):
    # Save the exact common company set as a digest, not as a public list.
    all_names = frame.index.to_series()
    common = frame.dropna(subset=["sales", "profit", "five"])
    parent = {label: g for label, g in common.groupby("group")}
    subsets = {label: g for label, g in common.groupby("activity")}
    rows = {"": common, **subsets, **parent}
    saved = {}
    for name, v in rows.items():
        if not len(v):
            continue
        saved[name] = {
            "cohort": hashlib.sha256(",".join(sorted(all_names.loc[v.index])).encode()).hexdigest(),
            "n": len(v),
            "up": int((v.five > 0).sum()),
            "sales": int((v.sales > 0).sum()),
            "profit": int((v.profit > 0).sum()),
            "same": int(((v.five > 0) & (v.sales > 0) & (v.profit > 0)).sum()),
        }
    return saved


def _industry(cache, now, stamp):
    frame, x = group.assemble(cache, now)
    meta = _pack(x)
    if not meta or stamp != x["dates"][-1] or x["issues"]:
        return {}
    return {**meta, "groups": _counts(frame)}


def _numeric(key, item):
    fields = {
        "operations": ["rate", "amount"],
        "economy": ["industry", "retail", "investment"],
        "prices": ["cpi", "ppi"],
        "orders": ["orders", "inventory"],
        "credit": ["loan", "total"],
        "budget": ["income", "outlay", "land"],
        "rates": ["one", "five"],
    }
    data = item["rows"][0] if key == "rates" else item
    return {name: data[name] for name in fields[key] if data.get(name) is not None}


def capture(cache, now):
    """Called after the established collection. Unchanged publications are no-ops."""
    now = pub.local(now)
    inputs = econ.read_inputs(cache, now)
    count = 0
    for key in TITLES:
        x = inputs["values"].get(key)
        if not x:
            continue
        stamp = x.get("date") or x.get("published")
        if key == "orders":
            # The monthly survey here has no intraday publication timestamp.
            from calendar import monthrange

            y, m = map(int, x["month"].split("-"))
            stamp = x["month"] + f"-{monthrange(y, m)[1]:02d}"
        if not stamp:
            continue

        def build(k=key, item=x):
            return {
                "numbers": _numeric(k, item),
                "period": item.get("period") or item.get("as_of") or item.get("month"),
                "url": item.get("url"),
            }

        count += _keep(cache, key, stamp, build, now)
    try:
        stamp = pub.read(cache, "industry", now)["value"]["roster_day"]
    except FileNotFoundError:
        return count
    count += _keep(cache, "groups", stamp, lambda: _industry(cache, now, stamp), now)
    return count


def _latest_before(cache, key, stamp, now):
    path = _name(cache, key, stamp)
    paths = sorted(p for p in path.parent.glob(f"{key}-????-??-??.json") if p.name < path.name)
    if paths:
        return _load(paths[-1], key, now)
    return None


def same_close(cache, now, info, name, frame):
    """Identify revised coverage without rewriting the first reading or implying a new day."""
    if not info.get("dates"):
        return ""
    stamp = info["dates"][-1]
    try:
        prior = _load(_name(cache, "groups", stamp), "groups", now)["values"]
    except FileNotFoundError:
        return ""
    if prior["report"] != info["report"]:
        return "收盘日相同，但经营资料已换期，不能把这次变化当作股价变化。"
    old = prior["groups"].get(name)
    current = _counts(group.scope(frame, name) if name else frame).get("")
    if not old or not current or old == current:
        return ""
    source = ""
    if prior["source"] != info["price_source"]:
        source = f"涨跌原用{prior['source']}，现用{info['price_source']}。"
    span = "可比公司有变化。" if old["cohort"] != current["cohort"] else ""
    return (
        f"同为{stamp}收盘。首次{old['n']}家中{old['up']}家上涨，"
        f"最新核对{current['n']}家中{current['up']}家上涨。"
        f"{source}{span}两次相差来自资料更新，不能当作新一天的涨跌。"
    )


def compare(cache, now, info, name, frame):
    """Only compare common closes when both windows have a recorded denominator."""
    if not info.get("dates"):
        return ""
    d = info["dates"][-1]
    p = _latest_before(cache, "groups", d, now)
    if not p:
        return "这是目前最早保留的同批收盘，暂无上一批可比记录。"
    if p["date"] not in info["dates"][:-1]:
        return "上一批收盘相隔超过20个交易日，不作短期比较。"
    if p["values"]["report"] != info["report"]:
        return "已换财报期，新的经营数据与上次分开列示。"
    a = p["values"]["groups"].get(name)
    f = group.scope(frame, name) if name else frame
    b = _counts(f).get("")
    if not a or not b or min(a["n"], b["n"]) < 10:
        return "缺少两次都可比的公司，未推断变化。"
    msg = (
        f"{p['date']}的五日窗口里，{a['n']}家有{a['up']}家上涨。"
        f"{d}的五日窗口里，{b['n']}家有{b['up']}家上涨。"
    )
    if p["values"].get("source") != info.get("price_source"):
        return msg + "两次股价的资料来源不同，先不把数量差当成市场变化。"
    if a["cohort"] != b["cohort"]:
        return msg + "两次公司的范围有变化，不能按家数差判断同一批公司。"
    if (a["sales"], a["profit"]) != (b["sales"], b["profit"]):
        return msg + "同批公司的报表读数有更新，先核对修订。"
    return (
        msg
        + f"同一批中同时上涨、增收、利润改善的由{a['same']}家变成{b['same']}家。两个窗口可能重叠。"
    )


def revisions(cache, now, inputs):
    out = {}
    for k in TITLES:
        x = inputs["values"].get(k)
        if not x:
            continue
        stamp = x.get("date") or x.get("published")
        if not stamp:
            continue
        prev = _latest_before(cache, k, stamp, now)
        if not prev or (pub.day(stamp) - pub.day(prev["date"])) > timedelta(days=55):
            continue
        old = prev["values"]["numbers"]
        new = _numeric(k, x)
        if k in {"rates", "operations"}:
            continue
        matches = {
            "economy": [("industry", "工业"), ("retail", "零售"), ("investment", "累计投资")],
            "prices": [("cpi", "消费价格"), ("ppi", "工业出厂价格")],
        }
        if k not in matches:
            continue
        old_period = prev["values"].get("period")
        if not old_period or pub.month_move(pub.day(old_period + "-01"), 1) != pub.day(
            x["period"] + "-01"
        ):
            continue
        if k == "economy" and x.get("two_months"):
            continue
        values = [f"{label}从{old[field]:+.1f}%到{new[field]:+.1f}%" for field, label in matches[k]]
        out[TITLES[k]] = (
            f"按当时收到的两份原表，从{old_period}至{x['period']}，同比增速"
            + "，".join(values)
            + "。"
        )
    return out
