"""Check the two published capacity thresholds on complete non-overlapping episodes."""
from pathlib import Path
import hashlib
import json

import pandas as pd
from lei_signal.strategy_lab.semi_release_history import read_release_history, align_releases

here = Path(__file__).resolve().parent
source = Path.home() / ".lei_signal_lab/cache/semi_audit_20261130/yf_IDX_SOX.parquet"
close = pd.read_parquet(source)["close"].dropna().sort_index()
editions, through = read_release_history()
known = align_releases(editions, close.index, through)["capu"]
events = {}
for label, level, horizon in [("at_or_below_72", 72, 250), ("at_or_above_84", 84, 120)]:
    active = (known <= level if label == "at_or_below_72" else known >= level) & known.notna()
    # First available snapshot may already be in an episode; don't invent its start.
    onsets = active & ~active.shift(1, fill_value=False) & known.shift(1).notna()
    accepted, pending, last_exit = [], 0, -1
    for i in range(len(close)):
        if not onsets.iat[i]:
            continue
        entry, end = i + 1, i + 1 + horizon
        if end >= len(close):
            pending += 1
            continue
        if entry <= last_exit:
            continue
        accepted.append({"signal": str(close.index[i].date()), "entry": str(close.index[entry].date()),
                         "exit": str(close.index[end].date()), "return_pct": round((close.iat[end] / close.iat[entry]-1)*100,3)})
        last_exit = end
    events[label] = {"active_sessions": int(active.sum()), "episodes": int(onsets.sum()), "pending": pending, "completed": accepted}
result = {"price_through": str(close.index[-1].date()), "price_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
          "first_usable": str(known.first_valid_index().date()), "events": events}
(here / "thresholds.json").write_text(json.dumps(result, indent=2) + "\n")
print(result)
