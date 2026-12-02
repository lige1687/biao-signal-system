"""Read only the LeiSignal copy of two public monthly manufacturing series."""
import calendar
import json
import math
import os
import stat
from datetime import date, datetime, timezone
from pathlib import Path
from threading import Thread
from zoneinfo import ZoneInfo

CACHE = Path("cache/cn_macro_credit_liquidity/fred_semi_cycle.json")
SCOPE = "美国半导体及其他电子元件制造业。行业月报无法单独衡量云厂支出、台积电收入或人工智能芯片订单。"
SERIES = (
    ("capu_pct", "产能利用率", "CAPUTLG3344S", "实际产出占可持续产能的比例。"),
    ("capg_yoy_pct", "产能同比变化", "CAPG3344S", "由季节调整后的产能指数与去年同月相比算出。"),
)


def read_context(now, system_root):
    """Return JSON-safe background. Older snapshots remain identifiable offline."""
    outcome = []

    def load():
        outcome.append(_read_snapshot(now, system_root))

    worker = Thread(target=load, daemon=True)
    worker.start()
    worker.join(timeout=2)
    if outcome:
        return outcome[0]
    return dict(status="unavailable", as_of=None, facts=[], note=SCOPE,
                reason="雷系统本地行业月报未在两秒内返回可用读数。")


def _read_snapshot(now, system_root):
    if isinstance(now, date) and not isinstance(now, datetime):
        now = datetime.combine(now, datetime.max.time(), tzinfo=ZoneInfo("Asia/Shanghai"))
    if now.tzinfo is None:
        return dict(status="unavailable", as_of=None, facts=[], note=SCOPE, reason="周报截点缺少时区。")
    result = dict(status="unavailable", as_of=None, facts=[], note=SCOPE)
    try:
        # O_NONBLOCK avoids hanging if a failed writer leaves a pipe at this path.
        with os.fdopen(os.open(system_root / CACHE, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as src:
            if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                raise ValueError("invalid file")
            raw = src.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("invalid size")
        snapshot = json.loads(raw)
        fetched = datetime.fromtimestamp(snapshot["fetched_epoch"], tz=timezone.utc)
        if fetched > now:
            result["reason"] = "已有记录的读取时间晚于本次周报截点。"
            return result
        result["as_of"] = fetched.isoformat()
        observations = snapshot["points"]
        for key, title, series, note in SERIES:
            row = next(row for row in reversed(observations) if row.get(key) is not None)
            period = row["date"]
            month = date.fromisoformat(period + "-01")
            end = month.replace(day=calendar.monthrange(month.year, month.month)[1])
            value = float(row[key])
            if end > fetched.date() or not math.isfinite(value):
                raise ValueError("invalid observation")
            # Local age limits are hygiene checks, not official publication schedules.
            stale = (now - fetched).days >= 8 or (now.date() - end).days > 62
            text = f"{period} 美国半导体及其他电子元件制造业{title}为 {value:.2f}%"
            if previous := next((p for p in reversed(observations) if p["date"] < period and p.get(key) is not None), None):
                prior = float(previous[key])
                if not math.isfinite(prior):
                    raise ValueError("invalid comparison")
                text += f"（{previous['date']} 为 {prior:.2f}%）"
            result["facts"].append(dict(
                title=title, value=value, unit="%", period=period, stale=stale,
                source_url=f"https://fred.stlouisfed.org/series/{series}",
                source="美联储工业生产与产能利用率月报", note=note, text=text,
                kind="已公布的月度估计，可修订", published_date=None,
            ))
        result["status"] = "stale" if any(item["stale"] for item in result["facts"]) else "ok"
        if result["status"] == "stale":
            result["reason"] = "本地记录超过一周未核新，或数据月份结束已超过两个月。"
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, StopIteration):
        result.update(status="unavailable", facts=[], reason="雷系统本地行业月报无法读取或记录不完整。")
    return result
