"""Date and completeness checks at the two existing daily observation sources.

One FX tick cannot stand for a US close, and one updated index cannot stand for
the whole domestic panel. These checks do not select investments or send alerts.
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd

from .observation_sessions import daily_rows

CN_REQUIRED = ("sh000015", "sh000300", "sh000905")
US_REQUIRED = ("spy", "qqq", "fxi")
_US_SYMBOLS = {
    "FXI": "fxi",
    "XLY": "xly",
    "XLP": "xlp",
    "DX-Y.NYB": "dxy",
    "^SOX": "sox",
    "^VIX": "vix",
    "KRW=X": "usdkrw",
    "EMB": "emb",
    "^KS11": "ks11",
    "SPY": "spy",
    "QQQ": "qqq",
}


def collection_ready(updated, cutoffs, crash, sources):
    """A retry interval or a previously failed feed is not a fresh confirmation."""
    return (
        updated.get("ext_global_signals") == cutoffs["us"]
        and updated.get("cn_style_indices") == cutoffs["cn"]
        and isinstance(crash, dict)
        and crash.get("status") in {"updated", "up_to_date"}
        and crash.get("last_date") == cutoffs["cn"]
        and not any(crash.get(k) for k in ("unresolved", "backfill_error", "error"))
        and all(isinstance(item, dict) and not item.get("error") for item in sources.values())
    )


def _read(path: Path) -> pd.DataFrame:
    if path.is_symlink():
        raise ValueError("行情文件路径需要核实")
    if not path.exists():
        return pd.DataFrame(index=pd.DatetimeIndex([], name="date"))
    return daily_rows(pd.read_parquet(path)).sort_index()


def _joint(frame, columns, cutoff):
    if not all(name in frame.columns for name in columns):
        return None
    values = frame.loc[frame.index <= pd.Timestamp(cutoff), list(columns)].apply(
        pd.to_numeric, errors="coerce"
    )
    valid = values.gt(0) & np.isfinite(values)
    dates = valid.index[valid.fillna(False).all(axis=1)]
    return dates.max().date().isoformat() if len(dates) else None


def joint_as_of(path, columns, cutoff):
    """Unreadable or ambiguous data never certify completion or allow replacement."""
    try:
        return _joint(_read(path), columns, cutoff)
    except (ValueError, TypeError, OSError, KeyError):
        return None


def _fingerprint(path):
    if path.is_symlink():
        raise ValueError("行情文件路径需要核实")
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def _publish(path, original, frame, columns, cutoff):
    frame = frame.sort_index()
    frame.index.name = "date"
    if _joint(frame, columns, cutoff) != cutoff:
        raise ValueError("最近应有收盘的相关行情还没到齐")
    # Write and check a private sibling before exchanging the public cache. No
    # truncate-on-read-failure, stale competing writer, or silent column loss.
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=path.name + ".", suffix=".pending", delete=False
    ) as f:
        staged = Path(f.name)
    try:
        frame.to_parquet(staged)
        if not frame.equals(_read(staged)) or _fingerprint(path) != original:
            raise ValueError("写入核对失败或原资料已更新，下次重新核对")
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
    return cutoff


def refresh_style(path, fetch, cutoff):
    stamp = _fingerprint(path)
    old = _read(path)
    fresh = {}
    for name in CN_REQUIRED:
        raw = fetch(symbol=name)
        if raw is None or raw.empty:
            raise ValueError("国内指数资料未齐")
        series = daily_rows(raw[["date", "close"]])["close"].sort_index()
        s = pd.to_numeric(series.loc[:cutoff], errors="coerce").dropna()
        if (
            len(s) <= 200
            or pd.Timestamp(cutoff) not in s.index
            or not (np.isfinite(s) & s.gt(0)).all()
        ):
            raise ValueError("国内指数缺收盘或有效记录不足")
        if name in old:
            prior = pd.to_numeric(old[name], errors="raise").dropna()
            overlap = prior.index.intersection(s.index).sort_values()[-60:]
            if not prior.empty and (
                not len(overlap)
                or not np.allclose(prior.loc[overlap], s.loc[overlap], rtol=1e-8, atol=1e-6)
            ):
                raise ValueError("近期同日指数读数不一致，保留原记录")
        fresh[name] = s
    # Supplement missing cells only. Keep the original history, metadata columns and order.
    incoming = pd.DataFrame(fresh)
    merged = old.combine_first(incoming).reindex(
        columns=old.columns.union(incoming.columns, sort=False)
    )
    return _publish(path, stamp, merged, CN_REQUIRED, cutoff)


def refresh_global(path, fetch, cutoff):
    """Keep the existing provider and price basis, filter US rows before merging.

    FX and Korea trade at different times. Keep their original data, but never use
    those columns to determine the dates of US benchmark closes.
    """
    stamp = _fingerprint(path)
    old = _read(path)
    long = len(old) <= 250 or any(
        k not in old or old[k].count() < 250 for k in _US_SYMBOLS.values()
    )
    extra = {}
    for symbol, column in _US_SYMBOLS.items():
        try:
            rows = fetch(symbol, period="max" if long else "3mo")
            if rows:
                frame = daily_rows(pd.DataFrame(rows, columns=["date", "close"])).sort_index()
                s = pd.to_numeric(frame["close"], errors="coerce")
                if column not in ("usdkrw", "ks11"):
                    s = s.loc[:cutoff]
                s = s[np.isfinite(s) & s.gt(0)]
                if not s.empty:
                    extra[column] = s
        except Exception:  # Each remote provider can be late independently.
            continue
        time.sleep(0.15)
    if not extra:
        raise ValueError("没有收到可核实的收盘数据")
    incoming = pd.DataFrame(extra)
    # Unlike the domestic indices these are adjusted series. Keep the existing
    # provider's refresh semantics for overlapping rows. Frozen entries are never repriced.
    merged = incoming.combine_first(old)
    return _publish(path, stamp, merged, US_REQUIRED, cutoff)


def reference_files(cache):
    root = Path(cache) / "cn_macro_credit_liquidity"
    return {
        root / "cn_style_indices.parquet": ("sh000300", "sh000905"),
        root / "ext_global_signals.parquet": ("spy", "qqq"),
    }


def references(cache):
    """One series per original benchmark. Reject an ambiguous panel in isolation.

    Substituting a fund for an index or picking a later line from duplicate dates
    would prevent the subsequent audit from reproducing the book.
    """
    out = {}
    for path, columns in reference_files(cache).items():
        try:
            frame = _read(path)
        except (ValueError, TypeError, OSError, KeyError):
            continue
        for name in columns:
            if name in frame:
                out[name] = frame[name]
    return out
