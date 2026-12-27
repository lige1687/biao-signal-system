#!/usr/bin/env python3
"""极简本地「实盘反事实人民币归因 & 摩擦损漏」对账工具 (Pure Local CLI + DuckDB).

Design goals & hard safety rails:
1. 100% local execution, zero cloud upload, zero new UI, strictly read-only on public market bars.
2. NEVER reads private personal holdings/balances (explicit path guard blocks personal_actions/private-reviews).
3. Zero-friction ingestion (<15s gate; <1s batch CSV/JSON import, <5s 1-line CLI add) via stdlib-only fast path.
4. Exact Decimal (0.01 RMB) FIFO accounting reconciliation, Wave-1 causal 15:00 CST QDII Fair-Value iNAV,
   4-bucket RMB friction-leakage decomposition, Same-Cash Naive Baseline/DCA (CF #1), and Staged-Rule Shadow
   Portfolio reconciliation (CF #2, natively compatible with forward-observation/ledger.db &
   strategy-portfolios/ledger.sqlite schemas).
5. Mandatory non-suppressible Low-Sample Noise Guard whenever span < 180 calendar days OR trades < 12.
6. Local DuckDB analytical store (`trade_attrib.duckdb`) with SQL cross-check against Python Decimal totals.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as dt_time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Any

# ---------------------------------------------------------------------------
# Constants & Safety Guards
# ---------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_LEDGER_DIR = Path.home() / ".lei_signal_lab" / "trade_attrib_ledger"
DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_LEI_HOME = Path.home() / ".lei_signal_lab"
DEFAULT_WAVE1_INAV_DIR = SCRIPT_DIR.parent / "wave1_inav_mrf" / "data"
DEFAULT_WAVE1_MRF_DIR = SCRIPT_DIR.parent / "wave1_inav_mrf" / "mrf_data"
DEFAULT_FWD_OBS_DB = DEFAULT_REPO_ROOT / "data" / "forward-observation" / "ledger.db"
DEFAULT_STRAT_PORT_DB = DEFAULT_REPO_ROOT / "data" / "strategy-portfolios" / "ledger.sqlite"

LOW_SAMPLE_MIN_DAYS = 180
LOW_SAMPLE_MIN_TRADES = 12
LOW_SAMPLE_WARNING_BANNER = (
    "实盘样本不足 6 个月或 12 笔，归因差异受短期市场噪音主导，仅看摩擦损漏、暂不作规则调整依据"
)

CENT = Decimal("0.01")
SHARE_Q = Decimal("0.0001")
PRICE_Q = Decimal("0.0001")
ZERO = Decimal("0.00")

# Explicit privacy-denylist substrings so tool NEVER touches personal/private data files
_FORBIDDEN_PATH_TOKENS = (
    "personal_actions",
    "personal_preferences",
    "private-reviews",
    "private_reviews",
    "user_circle_of_competence",
    "portfolio_holdings",
    "fund_trades",
)

# Wave-1 US QDII ETF contractual specifications (aligned 100% with wave1_inav_mrf/qdii_inav.py)
US_QDII_SPECS: dict[str, dict[str, Any]] = {
    "513100": {"name": "纳指ETF国泰", "index_group": "NDX", "fx_convention": "pboc_midpoint", "ter_pct": 0.80},
    "513110": {"name": "纳指ETF华泰柏瑞", "index_group": "NDX", "fx_convention": "pboc_midpoint", "ter_pct": 1.00},
    "159941": {"name": "纳指ETF广发", "index_group": "NDX", "fx_convention": "pboc_midpoint", "ter_pct": 1.00},
    "513300": {"name": "纳斯达克ETF华夏", "index_group": "NDX", "fx_convention": "chinaamc_spot", "ter_pct": 0.80},
    "513500": {"name": "标普500ETF博时", "index_group": "SPX", "fx_convention": "pboc_midpoint", "ter_pct": 0.80},
    "513650": {"name": "标普500ETF南方", "index_group": "SPX", "fx_convention": "pboc_midpoint", "ter_pct": 0.75},
    "159655": {"name": "标普ETF华夏", "index_group": "SPX", "fx_convention": "chinaamc_spot", "ter_pct": 0.75},
}


def _assert_public_path(path: Path) -> None:
    low = str(path).lower()
    for tok in _FORBIDDEN_PATH_TOKENS:
        if tok in low:
            raise PermissionError(f"Blocked access to forbidden private path token '{tok}': {path}")


def _d(val: Any, default: str = "0") -> Decimal:
    if val is None:
        return Decimal(default)
    if isinstance(val, Decimal):
        return val
    s = str(val).strip()
    if not s or s in ("--", "-", "N/A", "nan", "None", "null"):
        return Decimal(default)
    s = s.replace(",", "").replace("¥", "").replace("￥", "").replace("元", "").replace("份", "").replace("股", "").strip()
    try:
        return Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric value: {val!r}") from exc


def _money(val: Decimal | float | int | str) -> Decimal:
    q = _d(val).quantize(CENT, rounding=ROUND_HALF_UP)
    return ZERO if q == ZERO else q


def _q_shares(val: Decimal | float | int | str) -> Decimal:
    return _d(val).quantize(SHARE_Q, rounding=ROUND_HALF_UP)


def _clean_float(val: float, digits: int = 2) -> float:
    r = round(float(val), digits)
    return 0.0 if abs(r) < 1e-12 else r


def _q_price(val: Decimal | float | int | str) -> Decimal:
    return _d(val).quantize(PRICE_Q, rounding=ROUND_HALF_UP)


def normalize_code(raw: Any) -> str:
    s = str(raw or "").strip().upper()
    s = re.sub(r"\.(SS|SZ|SH|OF|HK)$", "", s)
    s = re.sub(r"^(SH|SZ|OF)\.", "", s)
    s = re.sub(r"^(SH|SZ)", "", s)
    digits = re.sub(r"\D", "", s)
    if digits and len(digits) <= 6:
        return digits.zfill(6)
    return s


def parse_date_and_time(raw: Any) -> tuple[str, str, bool]:
    """Parse date/datetime string -> (YYYY-MM-DD, HH:MM:SS or '', after_cutoff_1500)."""
    s = str(raw or "").strip()
    if not s:
        raise ValueError("Empty trade date")
    # Compact YYYYMMDD
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}", "", False
    # Split date and optional time
    s_norm = s.replace("/", "-").replace("年", "-").replace("月", "-").replace("日", " ").strip()
    parts = re.split(r"[T\s]+", s_norm)
    d_part = parts[0]
    t_part = parts[1] if len(parts) > 1 else ""
    d_obj = date.fromisoformat(d_part)
    after_1500 = False
    t_clean = ""
    if t_part:
        m = re.match(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", t_part)
        if m:
            hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
            t_clean = f"{hh:02d}:{mm:02d}:{ss:02d}"
            after_1500 = dt_time(hh, mm, ss) >= dt_time(15, 0, 0)
    return d_obj.isoformat(), t_clean, after_1500


def normalize_side(raw: Any) -> str:
    s = str(raw or "").strip()
    low = s.lower()
    if any(k in low for k in ("红利再投", "div_reinvest", "reinvest")):
        return "dividend_reinvest"
    if any(k in low for k in ("分红", "红利", "股息", "派息", "dividend", "div_cash", "div")):
        return "dividend_cash"
    if any(k in low for k in ("买", "申购", "定投", "认购", "buy")) or low == "b":
        return "buy"
    if any(k in low for k in ("卖", "赎回", "sell")) or low == "s":
        return "sell"
    raise ValueError(f"Unrecognized trade side: {raw!r}")


# ---------------------------------------------------------------------------
# Canonical Trade Record
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TradeRecord:
    trade_id: str
    trade_date: str          # YYYY-MM-DD (decision / order date)
    trade_time: str          # HH:MM:SS or ""
    confirm_date: str        # YYYY-MM-DD (NAV confirmation / settlement date)
    after_cutoff_1500: bool
    code: str                # 6-digit fund/ETF code
    name: str
    side: str                # buy | sell | dividend_cash | dividend_reinvest
    channel: str             # alipay_otc | broker_etf
    account_id: str
    shares: Decimal          # positive quantity of shares/units (0 for cash dividend)
    fill_price: Decimal      # executed unit price/NAV (or dividend per share)
    trade_value_rmb: Decimal # exact principal value (ex-fee)
    explicit_fee_rmb: Decimal
    cash_flow_rmb: Decimal   # investor cash perspective: buy < 0, sell > 0, div_cash > 0, div_reinv == 0
    fee_detail_json: str = "{}"
    source_file: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "trade_date": self.trade_date,
            "trade_time": self.trade_time,
            "confirm_date": self.confirm_date,
            "after_cutoff_1500": self.after_cutoff_1500,
            "code": self.code,
            "name": self.name,
            "side": self.side,
            "channel": self.channel,
            "account_id": self.account_id,
            "shares": str(self.shares),
            "fill_price": str(self.fill_price),
            "trade_value_rmb": str(self.trade_value_rmb),
            "explicit_fee_rmb": str(self.explicit_fee_rmb),
            "cash_flow_rmb": str(self.cash_flow_rmb),
            "fee_detail_json": self.fee_detail_json,
            "source_file": self.source_file,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TradeRecord":
        return cls(
            trade_id=str(d["trade_id"]),
            trade_date=str(d["trade_date"]),
            trade_time=str(d.get("trade_time") or ""),
            confirm_date=str(d.get("confirm_date") or d["trade_date"]),
            after_cutoff_1500=bool(d.get("after_cutoff_1500", False)),
            code=normalize_code(d["code"]),
            name=str(d.get("name") or ""),
            side=str(d["side"]),
            channel=str(d["channel"]),
            account_id=str(d.get("account_id") or f"{d['channel']}_default"),
            shares=_q_shares(d["shares"]),
            fill_price=_q_price(d["fill_price"]),
            trade_value_rmb=_money(d["trade_value_rmb"]),
            explicit_fee_rmb=_money(d["explicit_fee_rmb"]),
            cash_flow_rmb=_money(d["cash_flow_rmb"]),
            fee_detail_json=str(d.get("fee_detail_json") or "{}"),
            source_file=str(d.get("source_file") or ""),
            note=str(d.get("note") or ""),
        )


def make_trade_id(
    *,
    channel: str,
    account_id: str,
    trade_date: str,
    confirm_date: str,
    code: str,
    side: str,
    shares: Decimal,
    fill_price: Decimal,
    trade_value_rmb: Decimal,
    explicit_fee_rmb: Decimal,
    cash_flow_rmb: Decimal,
    external_ref: str = "",
) -> str:
    payload = "|".join([
        channel,
        account_id,
        trade_date,
        confirm_date,
        code,
        side,
        str(shares),
        str(fill_price),
        str(trade_value_rmb),
        str(explicit_fee_rmb),
        str(cash_flow_rmb),
        external_ref,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def validate_trade_accounting(tr: TradeRecord) -> None:
    """Enforce exact 0.01 RMB cash-flow conservation per trade."""
    if tr.explicit_fee_rmb < ZERO:
        raise ValueError(f"Negative explicit fee in {tr.trade_id}: {tr.explicit_fee_rmb}")
    if tr.side == "buy":
        expected_cf = -(tr.trade_value_rmb + tr.explicit_fee_rmb)
        if abs(tr.cash_flow_rmb - expected_cf) > CENT:
            raise ValueError(
                f"Buy cash conservation failed ({tr.code} {tr.trade_date}): "
                f"cf={tr.cash_flow_rmb} != -({tr.trade_value_rmb} + {tr.explicit_fee_rmb})"
            )
    elif tr.side == "sell":
        expected_cf = tr.trade_value_rmb - tr.explicit_fee_rmb
        if abs(tr.cash_flow_rmb - expected_cf) > CENT:
            raise ValueError(
                f"Sell cash conservation failed ({tr.code} {tr.trade_date}): "
                f"cf={tr.cash_flow_rmb} != ({tr.trade_value_rmb} - {tr.explicit_fee_rmb})"
            )
    elif tr.side == "dividend_cash":
        expected_cf = tr.trade_value_rmb - tr.explicit_fee_rmb
        if abs(tr.cash_flow_rmb - expected_cf) > CENT:
            raise ValueError(f"Dividend cash conservation failed ({tr.code} {tr.trade_date})")
    elif tr.side == "dividend_reinvest":
        if tr.cash_flow_rmb != ZERO:
            raise ValueError(f"Dividend reinvest must have 0 cash flow ({tr.code} {tr.trade_date})")


# ---------------------------------------------------------------------------
# Local Ledger Store (SQLite + JSONL Mirror, Zero Heavy Imports)
# ---------------------------------------------------------------------------
class LedgerStore:
    def __init__(self, ledger_dir: Path = DEFAULT_LEDGER_DIR) -> None:
        self.ledger_dir = Path(ledger_dir)
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.sqlite_path = self.ledger_dir / "ledger.sqlite"
        self.jsonl_path = self.ledger_dir / "ledger.jsonl"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.sqlite_path)
        con.row_factory = sqlite3.Row
        return con

    def _init_db(self) -> None:
        with self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    trade_id TEXT PRIMARY KEY,
                    trade_date TEXT NOT NULL,
                    trade_time TEXT NOT NULL DEFAULT '',
                    confirm_date TEXT NOT NULL,
                    after_cutoff_1500 INTEGER NOT NULL DEFAULT 0,
                    code TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    side TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    shares TEXT NOT NULL,
                    fill_price TEXT NOT NULL,
                    trade_value_rmb TEXT NOT NULL,
                    explicit_fee_rmb TEXT NOT NULL,
                    cash_flow_rmb TEXT NOT NULL,
                    fee_detail_json TEXT NOT NULL DEFAULT '{}',
                    source_file TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    ingested_at TEXT NOT NULL
                )
                """
            )
            con.execute(
                "CREATE INDEX IF NOT EXISTS idx_trades_date_code ON trades(trade_date, confirm_date, code)"
            )

    def upsert_trades(self, records: list[TradeRecord]) -> dict[str, int]:
        inserted = 0
        skipped = 0
        now_iso = datetime.now().isoformat(timespec="seconds")
        new_records: list[TradeRecord] = []
        with self._connect() as con:
            for tr in records:
                validate_trade_accounting(tr)
                cur = con.execute(
                    """
                    INSERT OR IGNORE INTO trades (
                        trade_id, trade_date, trade_time, confirm_date, after_cutoff_1500,
                        code, name, side, channel, account_id, shares, fill_price,
                        trade_value_rmb, explicit_fee_rmb, cash_flow_rmb,
                        fee_detail_json, source_file, note, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tr.trade_id, tr.trade_date, tr.trade_time, tr.confirm_date,
                        1 if tr.after_cutoff_1500 else 0,
                        tr.code, tr.name, tr.side, tr.channel, tr.account_id,
                        str(tr.shares), str(tr.fill_price),
                        str(tr.trade_value_rmb), str(tr.explicit_fee_rmb), str(tr.cash_flow_rmb),
                        tr.fee_detail_json, tr.source_file, tr.note, now_iso,
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                    new_records.append(tr)
                else:
                    skipped += 1
        if new_records:
            with self.jsonl_path.open("a", encoding="utf-8") as fh:
                for tr in new_records:
                    fh.write(json.dumps(tr.to_dict(), ensure_ascii=False) + "\n")
        return {"inserted": inserted, "skipped_duplicates": skipped}

    def load_all(self) -> list[TradeRecord]:
        with self._connect() as con:
            rows = con.execute(
                """
                SELECT trade_id, trade_date, trade_time, confirm_date, after_cutoff_1500,
                       code, name, side, channel, account_id, shares, fill_price,
                       trade_value_rmb, explicit_fee_rmb, cash_flow_rmb,
                       fee_detail_json, source_file, note
                FROM trades
                ORDER BY trade_date ASC, confirm_date ASC,
                         CASE side WHEN 'buy' THEN 0 WHEN 'dividend_reinvest' THEN 1
                                   WHEN 'dividend_cash' THEN 2 WHEN 'sell' THEN 3 ELSE 4 END,
                         trade_id ASC
                """
            ).fetchall()
        return [TradeRecord.from_dict(dict(r)) for r in rows]


# ---------------------------------------------------------------------------
# Zero-Friction CSV / TSV / JSON Parser (Alipay OTC + Chinese Broker ETF)
# ---------------------------------------------------------------------------
_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "trade_date": ("交易时间", "下单日期", "下单时间", "申请日期", "成交日期", "发生日期", "交易日期", "date", "trade_date", "order_date"),
    "confirm_date": ("确认日期", "清算日期", "交收日期", "confirm_date", "settlement_date"),
    "code": ("基金代码", "证券代码", "标的代码", "代码", "code", "fund_code", "symbol", "ticker"),
    "name": ("基金名称", "证券名称", "标的名称", "名称", "name", "fund_name"),
    "side": ("交易类型", "业务类型", "业务名称", "买卖标志", "方向", "side", "action", "type"),
    "amount": ("申请金额(元)", "申请金额", "交易金额(元)", "交易金额", "成交金额", "确认金额", "amount", "rmb", "amount_rmb", "gross_rmb"),
    "shares": ("确认份额", "成交数量", "成交份额", "数量", "份额", "shares", "qty", "quantity"),
    "price": ("确认净值", "成交均价", "成交价格", "单位净值", "净值", "价格", "price", "fill_price", "nav"),
    "fee": ("手续费(元)", "手续费", "费用", "佣金", "fee", "explicit_fee", "fee_rmb", "commission"),
    "stamp_duty": ("印花税", "stamp_duty"),
    "transfer_fee": ("过户费", "transfer_fee"),
    "other_fee": ("其他杂费", "杂费", "规费", "other_fee"),
    "cash_flow": ("发生金额", "清算金额", "资金发生数", "实收付金额", "cash_flow", "cash_flow_rmb"),
    "channel": ("渠道", "交易渠道", "channel"),
    "account_id": ("渠道账户", "资金账号", "交易账户", "账户", "account", "account_id"),
    "note": ("备注", "说明", "note"),
}


def _read_text_auto_encoding(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _match_header_map(headers: list[str]) -> dict[str, str]:
    clean_headers = [h.strip().lstrip("\ufeff") for h in headers]
    mapping: dict[str, str] = {}
    for canonical, aliases in _HEADER_ALIASES.items():
        for h in clean_headers:
            h_low = h.lower()
            if h in aliases or h_low in aliases:
                mapping[canonical] = h
                break
    return mapping


def _detect_channel(headers: list[str], rows_sample: list[dict[str, Any]], forced: str) -> str:
    if forced in ("alipay_otc", "broker_etf"):
        return forced
    joined = " ".join(headers).lower()
    if any(k in joined for k in ("证券代码", "成交均价", "佣金", "印花税", "过户费", "资金账号", "发生金额")):
        return "broker_etf"
    if any(k in joined for k in ("基金代码", "确认日期", "确认份额", "确认净值", "申请金额", "蚂蚁", "支付宝")):
        return "alipay_otc"
    for r in rows_sample[:5]:
        ch = str(r.get("channel") or "").lower()
        if "broker" in ch or "etf" in ch:
            return "broker_etf"
        if "alipay" in ch or "otc" in ch:
            return "alipay_otc"
    return "broker_etf"


def _build_trade_from_row(
    row: dict[str, Any],
    hmap: dict[str, str],
    default_channel: str,
    source_file: str,
    row_idx: int,
) -> TradeRecord | None:
    def get(key: str, default: Any = "") -> Any:
        col = hmap.get(key)
        if col is not None and col in row:
            return row[col]
        if key in row:
            return row[key]
        return default

    raw_date = get("trade_date")
    raw_code = get("code")
    if not str(raw_date or "").strip() or not str(raw_code or "").strip():
        return None

    t_date, t_time, after_1500 = parse_date_and_time(raw_date)
    raw_confirm = str(get("confirm_date") or "").strip()
    if raw_confirm:
        c_date, _, _ = parse_date_and_time(raw_confirm)
    else:
        c_date = t_date

    code = normalize_code(raw_code)
    name = str(get("name") or "").strip()
    side = normalize_side(get("side"))

    raw_channel = str(get("channel") or "").strip().lower()
    if raw_channel in ("alipay_otc", "broker_etf"):
        channel = raw_channel
    elif "alipay" in raw_channel or "蚂蚁" in raw_channel or "支付宝" in raw_channel or "otc" in raw_channel:
        channel = "alipay_otc"
    elif "broker" in raw_channel or "券商" in raw_channel or "etf" in raw_channel:
        channel = "broker_etf"
    else:
        channel = default_channel

    account_id = str(get("account_id") or "").strip() or f"{channel}_default"
    note = str(get("note") or "").strip()

    shares = abs(_q_shares(get("shares", "0")))
    fill_price = abs(_q_price(get("price", "0")))
    amount_raw = _d(get("amount", "0"))
    fee_main = abs(_money(get("fee", "0")))
    stamp = abs(_money(get("stamp_duty", "0")))
    transfer = abs(_money(get("transfer_fee", "0")))
    other = abs(_money(get("other_fee", "0")))
    explicit_fee = _money(fee_main + stamp + transfer + other)

    fee_detail = {}
    if fee_main:
        fee_detail["commission_or_sub_redemp"] = str(fee_main)
    if stamp:
        fee_detail["stamp_duty"] = str(stamp)
    if transfer:
        fee_detail["transfer_fee"] = str(transfer)
    if other:
        fee_detail["other_fee"] = str(other)

    cf_raw_str = str(get("cash_flow", "")).strip()
    has_cf_raw = bool(cf_raw_str and cf_raw_str not in ("--", "-"))
    cf_raw = _money(cf_raw_str) if has_cf_raw else ZERO

    # Normalize trade_value_rmb & cash_flow_rmb according to channel convention
    if side == "buy":
        if channel == "alipay_otc":
            # In Alipay bills, 申请金额(元) is gross RMB paid from bank (inclusive of subscription fee)
            gross_paid = abs(_money(amount_raw)) if amount_raw != ZERO else (
                abs(cf_raw) if has_cf_raw else _money(shares * fill_price + explicit_fee)
            )
            trade_value = _money(gross_paid - explicit_fee)
            if shares == ZERO and fill_price > ZERO:
                shares = _q_shares(trade_value / fill_price)
            if fill_price == ZERO and shares > ZERO:
                fill_price = _q_price(trade_value / shares)
            cash_flow = -gross_paid
        else:
            # In Broker bills, 成交金额 is principal (ex-fee), 发生金额 is -(principal + fees)
            if amount_raw != ZERO:
                trade_value = abs(_money(amount_raw))
            elif shares > ZERO and fill_price > ZERO:
                trade_value = _money(shares * fill_price)
            elif has_cf_raw:
                trade_value = _money(abs(cf_raw) - explicit_fee)
            else:
                raise ValueError(f"Cannot infer buy principal on row {row_idx}")
            if shares == ZERO and fill_price > ZERO:
                shares = _q_shares(trade_value / fill_price)
            if fill_price == ZERO and shares > ZERO:
                fill_price = _q_price(trade_value / shares)
            cash_flow = -_money(trade_value + explicit_fee)
            if has_cf_raw and abs(cf_raw - cash_flow) > CENT:
                # Reconcile if broker cash_flow included un-itemized fee
                diff = _money(abs(cf_raw) - trade_value - explicit_fee)
                if diff > ZERO:
                    explicit_fee = _money(explicit_fee + diff)
                    fee_detail["unitemized_broker_fee"] = str(diff)
                    cash_flow = -_money(trade_value + explicit_fee)
    elif side == "sell":
        if amount_raw != ZERO:
            trade_value = abs(_money(amount_raw))
        elif shares > ZERO and fill_price > ZERO:
            trade_value = _money(shares * fill_price)
        elif has_cf_raw:
            trade_value = _money(abs(cf_raw) + explicit_fee)
        else:
            raise ValueError(f"Cannot infer sell gross amount on row {row_idx}")
        if shares == ZERO and fill_price > ZERO:
            shares = _q_shares(trade_value / fill_price)
        if fill_price == ZERO and shares > ZERO:
            fill_price = _q_price(trade_value / shares)
        cash_flow = _money(trade_value - explicit_fee)
    elif side == "dividend_cash":
        trade_value = abs(_money(amount_raw)) if amount_raw != ZERO else abs(cf_raw)
        cash_flow = _money(trade_value - explicit_fee)
    else:  # dividend_reinvest
        trade_value = abs(_money(amount_raw)) if amount_raw != ZERO else _money(shares * fill_price)
        cash_flow = ZERO

    tid = make_trade_id(
        channel=channel,
        account_id=account_id,
        trade_date=t_date,
        confirm_date=c_date,
        code=code,
        side=side,
        shares=shares,
        fill_price=fill_price,
        trade_value_rmb=trade_value,
        explicit_fee_rmb=explicit_fee,
        cash_flow_rmb=cash_flow,
    )
    return TradeRecord(
        trade_id=tid,
        trade_date=t_date,
        trade_time=t_time,
        confirm_date=c_date,
        after_cutoff_1500=after_1500,
        code=code,
        name=name,
        side=side,
        channel=channel,
        account_id=account_id,
        shares=shares,
        fill_price=fill_price,
        trade_value_rmb=trade_value,
        explicit_fee_rmb=explicit_fee,
        cash_flow_rmb=cash_flow,
        fee_detail_json=json.dumps(fee_detail, ensure_ascii=False),
        source_file=source_file,
        note=note,
    )


def parse_trade_file(path: Path, forced_channel: str = "auto") -> list[TradeRecord]:
    _assert_public_path(path)
    suffix = path.suffix.lower()
    if suffix == ".json":
        doc = json.loads(_read_text_auto_encoding(path))
        rows = doc["trades"] if isinstance(doc, dict) and "trades" in doc else doc
        if not isinstance(rows, list):
            raise ValueError(f"JSON file must be a list or {{'trades': [...]}}: {path}")
        headers = list(rows[0].keys()) if rows else []
        hmap = _match_header_map(headers)
        ch = _detect_channel(headers, rows, forced_channel)
        out: list[TradeRecord] = []
        for idx, r in enumerate(rows, 1):
            tr = _build_trade_from_row(r, hmap, ch, path.name, idx)
            if tr is not None:
                out.append(tr)
        return out

    text = _read_text_auto_encoding(path)
    lines = text.splitlines()
    # Skip preamble comment / blank / metadata lines until real header row
    header_idx = 0
    delimiter = ","
    for idx, line in enumerate(lines):
        stripped = line.strip().lstrip("\ufeff")
        if not stripped or stripped.startswith("#") or stripped.startswith("//"):
            continue
        sep = "\t" if stripped.count("\t") >= 3 else ","
        cols = [c.strip() for c in next(csv.reader([stripped], delimiter=sep))]
        hmap_try = _match_header_map(cols)
        if "trade_date" in hmap_try and "code" in hmap_try:
            header_idx = idx
            delimiter = sep
            break

    data_text = "\n".join(lines[header_idx:])
    reader = csv.DictReader(io.StringIO(data_text), delimiter=delimiter)
    if not reader.fieldnames:
        raise ValueError(f"No CSV header detected in {path}")
    clean_fields = [f.strip().lstrip("\ufeff") for f in reader.fieldnames]
    reader.fieldnames = clean_fields
    rows_raw = [r for r in reader if any(str(v or "").strip() for v in r.values())]
    hmap = _match_header_map(clean_fields)
    ch = _detect_channel(clean_fields, rows_raw, forced_channel)
    out = []
    for idx, r in enumerate(rows_raw, 1):
        tr = _build_trade_from_row(r, hmap, ch, path.name, idx)
        if tr is not None:
            out.append(tr)
    return out


# ---------------------------------------------------------------------------
# Fast Single-Code Price Lookup (for 1-line CLI `add` when --price omitted)
# ---------------------------------------------------------------------------
def _quick_lookup_price_via_duckdb(code: str, target_date: str) -> Decimal | None:
    """Fast read-only DuckDB single-file lookup (<100ms, zero pandas import)."""
    duck = shutil.which("duckdb")
    if not duck:
        return None
    candidates: list[tuple[Path, str]] = [
        (DEFAULT_WAVE1_INAV_DIR / f"px_{code}.parquet",
         "SELECT close FROM read_parquet(?) WHERE CAST(date AS VARCHAR) <= ? ORDER BY date DESC LIMIT 1"),
        (DEFAULT_LEI_HOME / "strategy_lab_bars" / f"{code}.SS.bars.parquet",
         "SELECT close FROM read_parquet(?) WHERE strftime(date, '%Y-%m-%d') <= ? ORDER BY date DESC LIMIT 1"),
        (DEFAULT_LEI_HOME / "strategy_lab_bars" / f"{code}.SZ.bars.parquet",
         "SELECT close FROM read_parquet(?) WHERE strftime(date, '%Y-%m-%d') <= ? ORDER BY date DESC LIMIT 1"),
        (DEFAULT_LEI_HOME / "cache" / f"{code}.SS.bars.parquet",
         "SELECT close FROM read_parquet(?) WHERE strftime(date, '%Y-%m-%d') <= ? ORDER BY date DESC LIMIT 1"),
        (DEFAULT_LEI_HOME / "cache" / f"{code}.SZ.bars.parquet",
         "SELECT close FROM read_parquet(?) WHERE strftime(date, '%Y-%m-%d') <= ? ORDER BY date DESC LIMIT 1"),
        (DEFAULT_WAVE1_MRF_DIR / f"nav_{code}.csv",
         "SELECT NAV AS close FROM read_csv_auto(?) WHERE CAST(PDATE AS VARCHAR) <= ? ORDER BY PDATE DESC LIMIT 1"),
    ]
    for path, sql_tpl in candidates:
        if not path.exists():
            continue
        _assert_public_path(path)
        sql = sql_tpl.replace("?", f"'{str(path)}'", 1).replace("?", f"'{target_date}'", 1)
        try:
            proc = subprocess.run(
                [duck, "-dark-mode", "-batch", "-json", "-c", sql],
                capture_output=True, text=True, check=True, timeout=5,
            )
            rows = json.loads(proc.stdout.strip() or "[]")
            if rows and rows[0].get("close") is not None:
                return _q_price(rows[0]["close"])
        except Exception:
            continue
    # Fallback: read-only public NAV cache in lab.db (ONLY fund_forward_nav_cache)
    lab_db = DEFAULT_LEI_HOME / "lab.db"
    if lab_db.exists():
        try:
            con = sqlite3.connect(f"file:{lab_db}?mode=ro", uri=True)
            row = con.execute(
                "SELECT nav FROM fund_forward_nav_cache WHERE fund_code = ? AND nav_date <= ? ORDER BY nav_date DESC LIMIT 1",
                (code, target_date),
            ).fetchone()
            con.close()
            if row and row[0] is not None:
                return _q_price(row[0])
        except Exception:
            pass
    return None


def build_cli_trade(
    *,
    trade_date: str,
    code: str,
    side: str,
    rmb: str,
    fee: str = "0",
    channel: str = "broker_etf",
    price: str | None = None,
    shares: str | None = None,
    confirm_date: str | None = None,
    account_id: str | None = None,
    name: str = "",
    note: str = "",
    amount_is_principal: bool = False,
) -> TradeRecord:
    t_date, t_time, after_1500 = parse_date_and_time(trade_date)
    c_date = parse_date_and_time(confirm_date)[0] if confirm_date else t_date
    norm_code = normalize_code(code)
    norm_side = normalize_side(side)
    explicit_fee = abs(_money(fee))
    rmb_dec = abs(_money(rmb))
    acct = account_id or f"{channel}_default"

    px = _q_price(price) if price is not None else None
    sh = _q_shares(shares) if shares is not None else None

    if norm_side == "buy":
        if amount_is_principal:
            trade_value = rmb_dec
            cash_flow = -_money(trade_value + explicit_fee)
        else:
            # Default: --rmb is total investor cash outlay (gross), exact conservation!
            cash_flow = -rmb_dec
            trade_value = _money(rmb_dec - explicit_fee)
            if trade_value <= ZERO:
                raise ValueError(f"Buy RMB ({rmb_dec}) must exceed explicit fee ({explicit_fee})")
        if px is None and sh is None:
            px = _quick_lookup_price_via_duckdb(norm_code, c_date) or Decimal("1.0000")
            sh = _q_shares(trade_value / px)
        elif px is not None and sh is None:
            sh = _q_shares(trade_value / px)
        elif sh is not None and px is None:
            px = _q_price(trade_value / sh)
    elif norm_side == "sell":
        trade_value = rmb_dec
        cash_flow = _money(trade_value - explicit_fee)
        if px is None and sh is None:
            px = _quick_lookup_price_via_duckdb(norm_code, c_date) or Decimal("1.0000")
            sh = _q_shares(trade_value / px)
        elif px is not None and sh is None:
            sh = _q_shares(trade_value / px)
        elif sh is not None and px is None:
            px = _q_price(trade_value / sh)
    elif norm_side == "dividend_cash":
        trade_value = rmb_dec
        cash_flow = _money(trade_value - explicit_fee)
        sh = sh or ZERO
        px = px or ZERO
    else:
        trade_value = rmb_dec
        cash_flow = ZERO
        if px is None and sh is None:
            px = _quick_lookup_price_via_duckdb(norm_code, c_date) or Decimal("1.0000")
            sh = _q_shares(trade_value / px)
        elif px is not None and sh is None:
            sh = _q_shares(trade_value / px)
        elif sh is not None and px is None:
            px = _q_price(trade_value / sh)

    assert px is not None and sh is not None
    tid = make_trade_id(
        channel=channel,
        account_id=acct,
        trade_date=t_date,
        confirm_date=c_date,
        code=norm_code,
        side=norm_side,
        shares=sh,
        fill_price=px,
        trade_value_rmb=trade_value,
        explicit_fee_rmb=explicit_fee,
        cash_flow_rmb=cash_flow,
    )
    return TradeRecord(
        trade_id=tid,
        trade_date=t_date,
        trade_time=t_time,
        confirm_date=c_date,
        after_cutoff_1500=after_1500,
        code=norm_code,
        name=name or US_QDII_SPECS.get(norm_code, {}).get("name", ""),
        side=norm_side,
        channel=channel,
        account_id=acct,
        shares=sh,
        fill_price=px,
        trade_value_rmb=trade_value,
        explicit_fee_rmb=explicit_fee,
        cash_flow_rmb=cash_flow,
        fee_detail_json=json.dumps({"cli_fee": str(explicit_fee)}),
        source_file="cli_add",
        note=note,
    )


# ---------------------------------------------------------------------------
# Public Market Data & Wave-1 Causal 15:00 CST QDII Fair-Value iNAV Resolver
# ---------------------------------------------------------------------------
def _us_holidays(year: int) -> set[date]:
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    easter = date(year, (h + el - 7 * m + 114) // 31, ((h + el - 7 * m + 114) % 31) + 1)

    def nth_wd(month: int, wd: int, n: int) -> date:
        first = date(year, month, 1)
        return first + timedelta(days=(wd - first.weekday()) % 7 + (n - 1) * 7)

    def last_wd(month: int, wd: int) -> date:
        nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        last = nxt - timedelta(days=1)
        return last - timedelta(days=(last.weekday() - wd) % 7)

    def obs(month: int, day: int, sat_obs: bool = True) -> date | None:
        raw = date(year, month, day)
        if raw.weekday() == 5:
            return raw - timedelta(days=1) if sat_obs else None
        if raw.weekday() == 6:
            return raw + timedelta(days=1)
        return raw

    hols: set[date] = set()
    for mo, dy, sat in [(1, 1, False), (6, 19, True), (7, 4, True), (12, 25, True)]:
        o = obs(mo, dy, sat)
        if o and o.year == year:
            hols.add(o)
    hols.update({
        nth_wd(1, 0, 3), nth_wd(2, 0, 3), easter - timedelta(days=2),
        last_wd(5, 0), nth_wd(9, 0, 1), nth_wd(11, 3, 4),
    })
    if year == 2025:
        hols.add(date(2025, 1, 9))
    return hols


def _is_us_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in _us_holidays(d.year)


class PublicMarketResolver:
    """Strictly read-only public market price, official NAV, and Wave-1 causal iNAV resolver."""

    def __init__(
        self,
        *,
        lei_home: Path = DEFAULT_LEI_HOME,
        wave1_inav_dir: Path = DEFAULT_WAVE1_INAV_DIR,
        wave1_mrf_dir: Path = DEFAULT_WAVE1_MRF_DIR,
        custom_prices: dict[str, dict[str, float]] | None = None,
        custom_fair_navs: dict[str, dict[str, float]] | None = None,
        custom_official_navs: dict[str, dict[str, float]] | None = None,
    ) -> None:
        self.lei_home = Path(lei_home)
        self.wave1_inav_dir = Path(wave1_inav_dir)
        self.wave1_mrf_dir = Path(wave1_mrf_dir)
        self._price_cache: dict[str, dict[str, float]] = {}
        self._official_nav_cache: dict[str, dict[str, float]] = {}
        self._causal_inav_cache: dict[str, dict[str, float]] = {}
        self._qdii_macro_loaded = False
        self._qdii_macro: dict[str, Any] = {}
        if custom_prices:
            for c, m in custom_prices.items():
                self._price_cache[normalize_code(c)] = dict(sorted(m.items()))
        if custom_fair_navs:
            for c, m in custom_fair_navs.items():
                self._causal_inav_cache[normalize_code(c)] = dict(sorted(m.items()))
        if custom_official_navs:
            for c, m in custom_official_navs.items():
                self._official_nav_cache[normalize_code(c)] = dict(sorted(m.items()))

    def _load_parquet_series(self, path: Path) -> dict[str, float]:
        import pandas as pd
        _assert_public_path(path)
        df = pd.read_parquet(path)
        if "date" in df.columns:
            dates = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
            vals = df["close"].astype(float)
            s = pd.Series(vals.values, index=dates.values)
        else:
            s = df["close"].astype(float).copy()
            s.index = pd.to_datetime(s.index).strftime("%Y-%m-%d")
        s = s.dropna()
        s = s[~s.index.duplicated(keep="last")].sort_index()
        return {str(k): float(v) for k, v in s.items()}

    def get_price_series(self, code: str) -> dict[str, float]:
        code = normalize_code(code)
        if code in self._price_cache:
            return self._price_cache[code]

        merged: dict[str, float] = {}
        # 1. Wave-1 QDII ETF secondary-market prices
        px_w1 = self.wave1_inav_dir / f"px_{code}.parquet"
        if px_w1.exists():
            merged.update(self._load_parquet_series(px_w1))

        # 2. Local strategy_lab_bars & cache ETF parquets (union for widest coverage)
        for sub in ("strategy_lab_bars", "cache"):
            for sfx in (".SS.bars.parquet", ".SZ.bars.parquet"):
                p = self.lei_home / sub / f"{code}{sfx}"
                if p.exists():
                    merged.update(self._load_parquet_series(p))

        # 3. Wave-1 MRF OTC daily NAV CSVs
        mrf_csv = self.wave1_mrf_dir / f"nav_{code}.csv"
        if mrf_csv.exists():
            _assert_public_path(mrf_csv)
            with mrf_csv.open("r", encoding="utf-8", newline="") as fh:
                for r in csv.DictReader(fh):
                    d_s = str(r.get("PDATE") or "").strip()
                    v_s = str(r.get("NAV") or "").strip()
                    if d_s and v_s:
                        merged[d_s] = float(v_s)

        # 4. Read-only public NAV tables in lab.db (ONLY fund_forward_nav_cache / fund_forward_unit_navs)
        lab_db = self.lei_home / "lab.db"
        if not merged and lab_db.exists():
            con = sqlite3.connect(f"file:{lab_db}?mode=ro", uri=True)
            try:
                for dt_s, nav in con.execute(
                    "SELECT nav_date, nav FROM fund_forward_nav_cache WHERE fund_code = ? ORDER BY nav_date",
                    (code,),
                ).fetchall():
                    merged[str(dt_s)] = float(nav)
                for dt_s, nav in con.execute(
                    "SELECT nav_date, unit_nav FROM fund_forward_unit_navs WHERE fund_code = ? ORDER BY nav_date",
                    (code,),
                ).fetchall():
                    merged.setdefault(str(dt_s), float(nav))
            finally:
                con.close()

        self._price_cache[code] = dict(sorted(merged.items()))
        return self._price_cache[code]

    def get_price_on_or_before(self, code: str, target_date: str) -> tuple[str | None, Decimal | None]:
        series = self.get_price_series(code)
        if not series:
            return None, None
        if target_date in series:
            return target_date, _q_price(series[target_date])
        prev_dates = [d for d in series.keys() if d <= target_date]
        if not prev_dates:
            return None, None
        dt = prev_dates[-1]
        return dt, _q_price(series[dt])

    def get_official_nav_series(self, code: str) -> dict[str, float]:
        code = normalize_code(code)
        if code in self._official_nav_cache:
            return self._official_nav_cache[code]
        nav_path = self.wave1_inav_dir / f"nav_{code}.parquet"
        if nav_path.exists():
            import pandas as pd
            _assert_public_path(nav_path)
            df = pd.read_parquet(nav_path)
            df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
            s = df.set_index("date")["nav_unit"].astype(float).dropna().sort_index()
            self._official_nav_cache[code] = {str(k): float(v) for k, v in s.items()}
        else:
            self._official_nav_cache[code] = {}
        return self._official_nav_cache[code]

    def _ensure_qdii_macro(self) -> bool:
        if self._qdii_macro_loaded:
            return bool(self._qdii_macro)
        self._qdii_macro_loaded = True
        req = ["pboc_usdcny.parquet", "spot_usdcny.parquet", "cny_1h.parquet", "ndx_1d.parquet", "gspc_1d.parquet", "es_1h.parquet", "nq_1h.parquet"]
        if not all((self.wave1_inav_dir / fn).exists() for fn in req):
            return False
        import pandas as pd
        from zoneinfo import ZoneInfo

        sh = ZoneInfo("Asia/Shanghai")
        ny = ZoneInfo("America/New_York")

        def load_daily(fn: str) -> pd.Series:
            df = pd.read_parquet(self.wave1_inav_dir / fn)
            df["date"] = df["dt_ny"].dt.tz_localize(None).dt.normalize()
            return df.groupby("date")["close"].last().dropna().sort_index()

        def load_hourly_fx(fn: str) -> pd.Series:
            df = pd.read_parquet(self.wave1_inav_dir / fn)
            df["dt_sh"] = df["dt_utc"].dt.tz_convert(sh)
            df["date"] = df["dt_sh"].dt.tz_localize(None).dt.normalize()
            df["hm"] = df["dt_sh"].dt.hour * 60 + df["dt_sh"].dt.minute
            return df[df["hm"] <= 15 * 60].groupby("date")["close"].last().dropna().sort_index()

        def load_hourly_fut(fn: str) -> tuple[pd.DataFrame, pd.DataFrame]:
            df = pd.read_parquet(self.wave1_inav_dir / fn).sort_values("dt_utc")
            df["dt_ny"] = df["dt_utc"].dt.tz_convert(ny)
            df["dt_sh"] = df["dt_utc"].dt.tz_convert(sh)
            df["ny_date"] = df["dt_ny"].dt.tz_localize(None).dt.normalize()
            df["ny_hm"] = df["dt_ny"].dt.hour * 60 + df["dt_ny"].dt.minute
            us_close = (
                df[(df["ny_hm"] >= 15 * 60) & (df["ny_hm"] <= 16 * 60 + 5)]
                .groupby("ny_date")
                .agg(fut_us_close=("close", "last"), us_close_utc=("dt_utc", "last"))
                .sort_index()
            )
            df["sh_date"] = df["dt_sh"].dt.tz_localize(None).dt.normalize()
            df["sh_hm"] = df["dt_sh"].dt.hour * 60 + df["dt_sh"].dt.minute
            sh_15 = (
                df[(df["sh_hm"] >= 9 * 60) & (df["sh_hm"] <= 14 * 60 + 59)]
                .groupby("sh_date")
                .agg(fut_1500=("close", "last"), bar_utc=("dt_utc", "last"))
                .sort_index()
            )
            return us_close, sh_15

        pboc = pd.read_parquet(self.wave1_inav_dir / "pboc_usdcny.parquet").set_index("date")["pboc_usdcny"].sort_index()
        spot = pd.read_parquet(self.wave1_inav_dir / "spot_usdcny.parquet").set_index("date")["usd_cny"].sort_index()
        cny_15 = load_hourly_fx("cny_1h.parquet")
        fx_chinaamc = cny_15.combine_first(spot).sort_index()
        self._qdii_macro = {
            "pboc": pboc,
            "chinaamc": fx_chinaamc,
            "NDX": load_daily("ndx_1d.parquet"),
            "SPX": load_daily("gspc_1d.parquet"),
            "NQ": load_hourly_fut("nq_1h.parquet"),
            "ES": load_hourly_fut("es_1h.parquet"),
        }
        return True

    def get_qdii_causal_inav_series(self, code: str) -> dict[str, float]:
        """Exact Wave-1 deterministic 15:00 CST strictly causal Fair-Value iNAV series."""
        code = normalize_code(code)
        if code in self._causal_inav_cache:
            return self._causal_inav_cache[code]
        spec = US_QDII_SPECS.get(code)
        if not spec:
            self._causal_inav_cache[code] = {}
            return {}
        off_nav = self.get_official_nav_series(code)
        if not off_nav or not self._ensure_qdii_macro():
            self._causal_inav_cache[code] = dict(off_nav)
            return self._causal_inav_cache[code]

        import pandas as pd
        nav_s = pd.Series(off_nav).sort_index()
        nav_s.index = pd.to_datetime(nav_s.index)
        idx_s = self._qdii_macro[spec["index_group"]]
        fx_s = self._qdii_macro["pboc"] if spec["fx_convention"] == "pboc_midpoint" else self._qdii_macro["chinaamc"]
        fut_us, fut_15 = self._qdii_macro["NQ"] if spec["index_group"] == "NDX" else self._qdii_macro["ES"]
        ter_pct = float(spec["ter_pct"])

        dates = nav_s.index
        out: dict[str, float] = {}
        for i in range(2, len(dates)):
            t = dates[i]
            tm2 = dates[i - 2]
            nav_tm2 = float(nav_s.iloc[i - 2])
            us_before_t = idx_s.loc[idx_s.index < t]
            idx_at_tm2 = idx_s.loc[:tm2]
            fx_at_t = fx_s.loc[:t]
            fx_at_tm2 = fx_s.loc[:tm2]
            if len(us_before_t) == 0 or len(idx_at_tm2) == 0 or len(fx_at_t) == 0 or len(fx_at_tm2) == 0:
                continue
            last_us_dt = us_before_t.index[-1]
            r_idx = float(us_before_t.iloc[-1] / idx_at_tm2.iloc[-1] - 1.0)
            fx_ratio = float(fx_at_t.iloc[-1] / fx_at_tm2.iloc[-1])

            r_fut = 0.0
            if t in fut_15.index and last_us_dt in fut_us.index:
                if fut_15.loc[t, "bar_utc"] > fut_us.loc[last_us_dt, "us_close_utc"] and _is_us_trading_day(t.date()):
                    r_fut = float(fut_15.loc[t, "fut_1500"] / fut_us.loc[last_us_dt, "fut_us_close"] - 1.0)

            fee_days = max(0, (t - tm2).days)
            fee_factor = 1.0 - (ter_pct / 100.0) * (fee_days / 365.0)
            total_eq_ret = (1.0 + r_idx) * (1.0 + r_fut) - 1.0
            inav = nav_tm2 * (1.0 + total_eq_ret) * fx_ratio * fee_factor
            out[t.strftime("%Y-%m-%d")] = round(inav, 6)

        self._causal_inav_cache[code] = out
        return out

    def get_qdii_fair_nav(self, code: str, target_date: str) -> tuple[Decimal | None, Decimal | None, str]:
        """Return (causal_1500_inav, official_t_nav, method_tag) for US QDII ETFs."""
        code = normalize_code(code)
        inav_s = self.get_qdii_causal_inav_series(code)
        off_s = self.get_official_nav_series(code)
        causal_v = _q_price(inav_s[target_date]) if target_date in inav_s else None
        off_v = _q_price(off_s[target_date]) if target_date in off_s else None
        if causal_v is not None:
            return causal_v, off_v, "wave1_causal_1500_inav"
        if off_v is not None:
            return off_v, off_v, "official_nav_fallback"
        return None, None, "none"


