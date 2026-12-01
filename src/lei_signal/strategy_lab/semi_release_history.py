"""Reconstruct each monthly semiconductor indicator from editions public on that day."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd

ARCHIVE = Path(__file__).resolve().parents[3] / "docs/experiments/raw/factor-process-repair-2026-12-01/vintages/official"
FEATURES = ("capu", "capg_yoy", "btb_3m", "btb_chg6m", "suo_yoy", "sis_6m", "ord_inv_sp")


def _asof_series(frame, sid, day):
    visible = frame[(frame["realtime_start_date"] <= day)
                    & (frame["realtime_end_date"].isna() | (frame["realtime_end_date"] >= day))
                    & (frame["period_start_date"] <= day)]
    s = visible.set_index("period_start_date")[sid].sort_index()
    if s.index.has_duplicates:
        raise ValueError(f"Overlapping releases for {sid} at {day}")
    return s.asfreq("MS") if not s.empty else s


def _last(series):
    return series.iloc[-1] if len(series) else float("nan")


def read_release_history(root: Path = ARCHIVE) -> tuple[pd.DataFrame, pd.Timestamp]:
    manifest = json.loads((root / "manifest.json").read_text())
    cutoff = pd.Timestamp(manifest["through"])
    release_days = set()
    frames = {}
    for sid, source in manifest["series"].items():
        path = root / f"{sid}.csv"
        if hashlib.sha256(path.read_bytes()).hexdigest() != source["sha256"]:
            raise ValueError(f"Edition archive changed for {sid}")
        frame = pd.read_csv(path, parse_dates=["period_start_date", "realtime_start_date", "realtime_end_date"],
                            na_values=[".", "9999-12-31"])
        frame[sid] = pd.to_numeric(frame[sid], errors="raise")
        frames[sid] = frame
        release_days.update(frame["realtime_start_date"].dropna())
        release_days.update(frame["realtime_end_date"].dropna() + pd.Timedelta(days=1))
    rows = []
    for day in sorted(d for d in release_days if d <= cutoff):
        s = {sid: _asof_series(frame, sid, day) for sid, frame in frames.items()}
        # Ratios/spreads use identical observation months for both released inputs.
        joint = pd.concat([s["A34SNO"], s["A34SVS"]], axis=1, join="inner")
        ratio = (joint.iloc[:, 0] / joint.iloc[:, 1]).rolling(3).mean()
        delta = pd.concat([s["A34SNO"], s["A34STI"]], axis=1, join="inner").pct_change(12, fill_method=None)
        rows.append([day, _last(s["CAPUTLG3344S"]), _last(s["CAPG3344S"].pct_change(12, fill_method=None))*100,
                     _last(ratio), _last(ratio.diff(6)), _last(s["A34SUO"].pct_change(12, fill_method=None))*100,
                     _last(s["A34SIS"].diff(6)), _last(delta.iloc[:, 0] - delta.iloc[:, 1])*100])
    return pd.DataFrame(rows, columns=["release", *FEATURES]).set_index("release"), cutoff


def align_releases(history, sessions, cutoff):
    # No intraday release timestamp. Both US and China first use a release the next calendar day.
    visible = history.copy()
    visible.index = visible.index + pd.Timedelta(days=1)
    out = visible.reindex(sessions, method="ffill")
    out.loc[out.index > cutoff, :] = float("nan")
    return out
