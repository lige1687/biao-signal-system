"""Optional weekly evidence in the existing close collection. No live quote on read."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import requests

from .observation_sessions import daily_rows
from .weekly_participation import CSI_LIST, _location, anchors, cn_members, read_sample, save_sample


try:
    from .breadth_sample import SCOPES
except ModuleNotFoundError as exc:
    # A research export can stage closes without the optional weekly publisher.
    if exc.name != f"{__package__}.breadth_sample":
        raise
    SCOPES = None


def _roster() -> bytes:
    with requests.get(CSI_LIST, stream=True, allow_redirects=False, timeout=(3, 6)) as response:
        if response.status_code != 200:
            raise ValueError("名单暂时未能取得")
        raw = response.raw.read(2_000_001, decode_content=True)
    if len(raw) > 2_000_000 or not raw.startswith(b"\xd0\xcf\x11\xe0"):
        raise ValueError("名单格式待核")
    return raw


def cn_prices(series: dict, names: list[str], dates: list[str]) -> dict:
    result = {}
    for name in names:
        items = series[name]
        dated = dict(items)
        if len(items) != len(dated):
            raise ValueError("同一股票的收盘日期重复")
        result[name] = [float(dated[d]) if d in dated else None for d in dates]
    return result


def us_prices(frame: pd.DataFrame, names: list[str], dates: list[str]) -> dict:
    frame = daily_rows(frame)
    if not set(frame.columns) <= set(names) or len(set(names)) != len(names):
        raise ValueError("登记样本与行情不一致")
    matrix = frame.reindex(index=pd.to_datetime(dates), columns=names)
    return {key: [None if pd.isna(p) else float(p) for p in col] for key, col in matrix.items()}


def stage_cn(output: Path, row: dict, series: dict, *, cache=None, previous=None) -> None:
    if cache is not None and previous:
        try:
            from .china_companies import retain_closes

            retain_closes(cache, row, series, previous, datetime.now(UTC))
        except Exception:
            # A missing close packet is visible in the industry review, never a weekly blocker.
            pass
    dates, _ = anchors("cn", row["date"])
    if len(series) < 300:
        raise ValueError("缺少沪深300股票的行情")
    raw = _roster()
    names = cn_members(raw, dates[-1])
    with (output / "csi300-members.xls").open("xb") as f:
        f.write(raw)
    # Preserve prices for outgoing names before the large incoming matrix disappears.
    # Never backfill a missing name or silently use next week's roster.
    departures = {}
    now = datetime.now(UTC)
    if cache is not None and previous:
        prior = next((r for r in previous[-22:] if r["date"] == dates[1]), None)
        if prior:
            saved = read_sample(cache, "cn", prior, now, names=True)
            if saved:
                removed = sorted((set(saved["members"]) - set(names)) & series.keys())
                departures = cn_prices(series, removed, dates)
    save_sample(
        output,
        "cn",
        row,
        cn_prices(series, names, dates),
        source="cn-batch",
        now=now,
        roster=raw,
        departures=departures,
    )


def stage_us(
    output: Path, row: dict, frame: pd.DataFrame, names: list[str], index: pd.Series
) -> None:
    dates, _ = anchors("us", row["date"])
    aligned = daily_rows(index.to_frame("index")).loc[pd.to_datetime(dates), "index"]
    save_sample(
        output,
        "us",
        row,
        us_prices(frame, names, dates),
        source="yahoo",
        now=datetime.now(UTC),
        index_closes=[float(px) for px in aligned],
    )


def publish(cache: Path, output: Path, market: str, installed: dict, now: datetime) -> str:
    """Only a matching, already installed public observation can own a supplement."""
    if SCOPES is None:
        raise ValueError("未核对市场收盘资料的位置，暂不发布每周记录。")
    target = cache / SCOPES[market][0]
    raw = target.read_bytes()
    if hashlib.sha256(raw).hexdigest() != installed["sha256"]:
        raise ValueError("收盘统计已变化")
    row = json.loads(raw)[-1]
    if row["date"] != installed["as_of"] or read_sample(output, market, row, now) is None:
        raise ValueError("本期未核到同一批次的股票涨跌")
    staged = _location(output, market, row)
    content = staged.read_bytes()
    packet = json.loads(content)
    receipt = packet["data"]
    roster = (output / "csi300-members.xls").read_bytes() if market == "cn" else None
    if market == "cn" and hashlib.sha256(roster).hexdigest() != receipt["list_sha256"]:
        raise ValueError("沪深300成分名单有变")
    published = save_sample(
        cache,
        market,
        row,
        receipt["prices"],
        source=receipt["source"],
        now=datetime.fromisoformat(receipt["collected_at"]),
        roster=roster,
        index_closes=receipt.get("index_closes"),
        departures=receipt.get("departures"),
    )
    if published.read_bytes() != content:
        raise ValueError("写入前后的股票记录不一致")
    return row["date"]
