"""Only combine holdings disclosed on the same completed quarter end."""

from __future__ import annotations

import math
import re
import sqlite3
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo


def korean_listing(code: str, name: str) -> str | None:
    """Six digits alone do not distinguish the mainland and Korean exchanges."""
    symbols = {
        "005930": ("三星电子", ("三星电子", "三星電子", "SAMSUNGELECTRONICS")),
        "009150": ("三星电机", ("三星电机", "三星電機", "SAMSUNGELECTROMECHANICS")),
        "000660": ("SK海力士", ("海力士", "HYNIX")),
    }
    code = str(code or "").strip().upper().removesuffix(".KS")
    if code not in symbols:
        return None
    label, aliases = symbols[code]
    text = re.sub(r"[\s.\-_]", "", str(name or "").upper())
    return label if any(alias in text for alias in aliases) else None


def same_quarter_rows(conn: sqlite3.Connection, *, today: date | None = None) -> tuple[str, list]:
    """Accept legacy quarter-only tables, but never silently use a conflicting report date."""
    cutoff = today or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(portfolio_fund_top10)")}
    if not cols:
        return "", []
    rows = conn.execute("""
        SELECT t.* FROM portfolio_fund_top10 t
        JOIN portfolio_holdings h ON h.holding_id=t.holding_id
        WHERE h.market_value > 0
    """)
    current = ""
    fund_rows = defaultdict(list)
    for row in rows:
        q = str(row["report_quarter"] or "")
        if not re.fullmatch(r"[12][0-9]{3}Q[1-4]", q) or q < current:
            continue
        end = q[:4] + ("-03-31", "-06-30", "-09-30", "-12-31")[int(q[-1]) - 1]
        if end > cutoff.isoformat() or ("report_date" in cols and row["report_date"] != end):
            continue
        if q > current:
            current = q
            fund_rows.clear()
        fund_rows[row["holding_id"]].append(row)
    result = []
    for group in fund_rows.values():
        codes = {str(row["stock_code"] or "").upper().strip() for row in group}
        if len(codes) != len(group) or "" in codes or not all(row["stock_name"] for row in group):
            continue
        try:
            weights = [float(row["weight_pct"]) for row in group]
        except (ValueError, TypeError):
            continue
        if any(not math.isfinite(w) or w < 0 for w in weights) or sum(weights) > 100.000001:
            continue
        result.extend(row for row, w in zip(group, weights, strict=True) if w > 0)
    return current, result
