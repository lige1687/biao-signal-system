"""Local evidence for explicitly requested reviews of a person's registered funds."""

from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path

from lei_signal.api.config import cache_root, sqlite_path
from lei_signal.fundamentals.fund_switch_breakeven import (
    _check_titles,
    _parse_pct,
    _snapshot_hash,
    _strip,
)
from lei_signal.portfolio.active_exit_audit import base_fund_family, detect_share_class
from lei_signal.portfolio.dca_rollup import validate_frequency
from lei_signal.portfolio.disclosed_chip import ISSUER_CODES, is_disclosed_chip
from lei_signal.portfolio.feeder_penetration import (
    _today_cn,
    canonical_issuer_name,
)

_REVIEW = "20261224-checkup"
_QUARTER_ENDS = {"03-31": 1, "06-30": 2, "09-30": 3, "12-31": 4}
_FUND_CODE = re.compile(r"[0-9]{6}")
_FOREIGN = re.compile(r"美元|港[元币幣]|欧元|日[元圆]|英镑|外币|USD|HKD|EUR|JPY|GBP", re.I)
_NASDAQ = re.compile(r"(?:纳斯达克|纳指)\s*100(?![0-9])")
_ACTIVE_TYPES = {"股票型", "普通股票型", "混合型-偏股", "QDII-普通股票", "QDII-混合偏股"}
_BENCHMARK_CN = {
    "QQQ": "纳斯达克100基金",
    "SPY": "标普500基金",
    "ACWI": "全球股票基金",
    "EEM": "新兴市场股票基金",
    "512480": "半导体指数基金",
    "515880": "通信指数基金",
}
# The dated review selected these direction-matched references for these specific shares.
_PRIMARY_REFERENCE = {
    "100055": "QQQ",
    "022184": "QQQ",
    "006373": "QQQ",
    "021842": "QQQ",
    "016664": "QQQ",
    "000043": "QQQ",
    "017730": "QQQ",
    "270023": "ACWI",
    "539002": "EEM",
    "018147": "EEM",
    "457001": "EEM",
    "012920": "ACWI",
    "001513": "515880",
    "006503": "512480",
    "006502": "512480",
    "017811": "512480",
    "005844": "512480",
}
_FEE_FIELDS = ("mgmt_pct", "cust_pct", "serv_pct")
_PLAIN_CHIP_NAMES = {"NVDA": "英伟达", "00981": "中芯国际", "AMD": "超威半导体", "MU": "美光科技"}


def _json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _day(value):
    try:
        day = date.fromisoformat(value)
        return day if day.isoformat() == value else None
    except (ValueError, TypeError):
        return None


def _amount(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _valid_profile(row, code, today):
    if not isinstance(row, dict) or row.get("code") != code:
        return False
    checked = _day(row.get("checked_on"))
    return bool(
        checked
        and checked <= today
        and all(
            isinstance(row.get(field), str) and row[field].strip()
            for field in ("full_name", "short_name", "fund_type", "manager")
        )
    )


def _archived_profile(archive, code, today):
    # The fee parser requires complete redemption/entry terms. These copies can
    # still establish identity even when those tiers or service fees are absent.
    try:
        copied_on = (_json(archive / "closure.json") or {}).get("date", "")[:10]
        overview = (archive / f"info{code}").read_text(encoding="utf-8")
        fees = (archive / f"fee{code}").read_text(encoding="utf-8")
        _check_titles(code, overview, fees)
    except (OSError, ValueError, TypeError, AttributeError):
        return {}

    row = {"code": code, "checked_on": copied_on}
    for key, label in {
        "full_name": "基金全称",
        "short_name": "基金简称",
        "fund_type": "基金类型",
        "manager": "基金管理人",
        "mgmt_pct": "管理费率",
        "cust_pct": "托管费率",
        "serv_pct": "销售服务费率",
    }.items():
        match = re.search(rf"<th[^>]*>{label}</th><td[^>]*>(.*?)</td>", overview, re.S)
        if match:
            value = _strip(match[1])
            row[key] = _parse_pct(value) if key in _FEE_FIELDS else value
    return row if _valid_profile(row, code, today) else {}


def _profiles(codes, archive, cache, today):
    saved = _json(archive / "profiles.json") or {}
    saved = saved if isinstance(saved, dict) else {}
    profiles = {
        code: row
        for code, row in saved.items()
        if _FUND_CODE.fullmatch(code) and _valid_profile(row, code, today)
    }
    # Read only held or locally registered plan codes from the routine cache.
    # The small archived comparison set also includes unheld A/C classes.
    for code in sorted(codes):
        if not _FUND_CODE.fullmatch(code):
            continue
        fresh = _json(cache / f"{code}.json")
        if _valid_profile(fresh, code, today) and fresh.get("format") == 2:
            stamp = fresh.pop("snapshot_digest", None)
            try:
                verified = stamp == _snapshot_hash(fresh)
            except ValueError:
                verified = False
            if verified and fresh["checked_on"] >= profiles.get(code, {}).get("checked_on", ""):
                profiles[code] = fresh
        if code not in profiles and (archived := _archived_profile(archive, code, today)):
            profiles[code] = archived
    return profiles


def _read_portfolio(path, include_disclosures):
    with closing(
        sqlite3.connect(path.expanduser().resolve().as_uri() + "?mode=ro", uri=True)
    ) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        nav_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(portfolio_holdings_nav)")
        }
        required = {
            "holding_id",
            "code",
            "implied_shares",
            "snapshot_nav_date",
            "latest_nav",
            "latest_nav_date",
        }
        has_nav = required <= nav_cols
        nav_projection = (
            "n.code AS nav_code, n.implied_shares, n.latest_nav, "
            "n.snapshot_nav_date, n.latest_nav_date"
            if has_nav
            else "NULL AS nav_code, NULL AS implied_shares, NULL AS latest_nav, "
            "NULL AS snapshot_nav_date, NULL AS latest_nav_date"
        )
        nav_join = "LEFT JOIN portfolio_holdings_nav n USING (holding_id)" if has_nav else ""
        holdings = conn.execute(
            f"SELECT h.holding_id, h.code, h.name, h.market_value, h.as_of, {nav_projection} "
            f"FROM portfolio_holdings h {nav_join}"
        ).fetchall()
        reports = defaultdict(lambda: defaultdict(list))
        if (
            include_disclosures
            and conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'portfolio_fund_top10'"
            ).fetchone()
        ):
            for row in conn.execute(
                "SELECT t.holding_id, t.report_date, t.report_quarter, "
                "t.stock_code, t.stock_name, t.weight_pct "
                "FROM portfolio_fund_top10 t JOIN portfolio_holdings h USING (holding_id)"
            ):
                reports[row["holding_id"]][row["report_date"]].append(row)
    return holdings, reports


def _family(holding, profile):
    # A trustable shared full name and manager identify a portfolio. Similar
    # names or a shared index alone do not establish identical portfolios.
    if profile:
        return profile["manager"], profile["full_name"]
    return "", holding["code"] or holding["holding_id"]


def _valued_holdings(rows, profiles, today):
    holdings, seen_codes = [], set()
    for row in rows:
        if not _amount(row["market_value"]) or not (anchor := _day(row["as_of"])) or anchor > today:
            raise ValueError("登记持仓中有金额或日期无法核实，暂不能估算总额和比例。")
        code = (row["code"] or "").strip()
        if code in seen_codes:
            raise ValueError("同一份额重复登记，暂不能核实总额和比例。")
        if code:
            seen_codes.add(code)
        profile = profiles.get(code, {})
        ambiguous_currency = bool(_FOREIGN.search(f"{row['name']} {profile.get('short_name', '')}"))
        start, latest = _day(row["snapshot_nav_date"]), _day(row["latest_nav_date"])
        units, nav = row["implied_shares"], row["latest_nav"]
        use_nav = (
            not ambiguous_currency
            and code
            and code == row["nav_code"]
            and start is not None
            and start <= anchor
            and latest is not None
            and start <= latest <= today
            and _amount(units)
            and units > 0
            and _amount(nav)
            and nav > 0
            and math.isfinite(units * nav)
        )
        value = units * nav if use_nav else row["market_value"]
        if value > 0:
            holding = {
                "holding_id": row["holding_id"],
                "code": code,
                "name": row["name"],
                "value": value,
                "as_of": (max(latest, anchor) if use_nav else anchor).isoformat(),
                "estimated_from_units": bool(use_nav),
                "currency_unconfirmed": ambiguous_currency,
            }
            holdings.append({**holding, "family": _family(holding, profile)})
    return sorted(holdings, key=lambda row: (-row["value"], row["code"]))


def _pct(value, total):
    return round(100 * value / total, 2)


def _family_rows(holdings, total):
    groups = defaultdict(list)
    for holding in holdings:
        groups[holding["family"]].append(holding)
    result = []
    for members in groups.values():
        value = sum(holding["value"] for holding in members)
        result.append(
            {
                "name": base_fund_family(members[0]["name"]),
                "codes": [row["code"] for row in members],
                "value_cny": round(value, 2),
                "portfolio_pct": _pct(value, total),
            }
        )
    return sorted(result, key=lambda row: (-row["value_cny"], row["name"]))


def _quarter(raw, today):
    day = _day(raw)
    number = _QUARTER_ENDS.get(raw[5:]) if day and day <= today else None
    return f"{day.year}Q{number}" if number else None


def _accepted_weights(rows, quarter):
    seen, accepted = set(), []
    for item in rows:
        code, name, weight = (
            str(item["stock_code"] or "").strip().upper(),
            str(item["stock_name"] or "").strip(),
            item["weight_pct"],
        )
        if (
            item["report_quarter"] != quarter
            or not code
            or not name
            or code in seen
            or not _amount(weight)
            or weight > 100
        ):
            return None
        seen.add(code)
        accepted.append((code, name, weight))
    return accepted if accepted and 0 < sum(item[2] for item in accepted) <= 100.000001 else None


def _semiconductor(holdings, reports, total, today):
    dates = {
        raw
        for holding in holdings
        for raw in reports.get(holding["holding_id"], {})
        if _quarter(raw, today)
    }
    report_date = max(dates) if dates else None
    period = _quarter(report_date, today)
    value_visible = chip_value = 0.0
    same_quarter = covered = 0
    gaps, old, missing = [], [], []
    companies = defaultdict(lambda: {"value": 0.0, "families": set(), "codes": set()})
    for holding in holdings:
        saved = reports.get(holding["holding_id"], {})
        if not saved:
            missing.append(holding["code"])
            continue
        if report_date not in saved:
            old.append(
                {"code": holding["code"], "report_date": max(day or "" for day in saved) or None}
            )
            continue
        same_quarter += 1
        weights = _accepted_weights(saved[report_date], period)
        if not weights:
            gaps.append(holding["code"])
            continue
        covered += 1
        for code, name, weight in weights:
            amount = holding["value"] * weight / 100
            value_visible += amount
            if not is_disclosed_chip(code, name) or not amount:
                continue
            # Reconcile the known multiple listings, including A and H shares of SMIC.
            identity = ISSUER_CODES.get(code, code)
            company = companies[identity]
            company["name"] = _PLAIN_CHIP_NAMES.get(identity) or canonical_issuer_name(code, name)
            company["value"] += amount
            if holding["family"][0]:
                company["families"].add(holding["family"])
            company["codes"].add(holding["code"])
            chip_value += amount
    repeated = sorted(
        (
            {
                "name": row["name"],
                "fund_portfolio_count": len(row["families"]),
                "share_count": len(row["codes"]),
                "portfolio_pct": _pct(row["value"], total),
            }
            for row in companies.values()
            if len(row["families"]) > 1
        ),
        key=lambda row: (-row["portfolio_pct"], row["name"]),
    )
    return {
        "report_date": report_date,
        "report_quarter": period,
        "same_quarter_share_count": same_quarter,
        "covered_share_count": covered,
        "direct_stock_disclosure_pct": _pct(value_visible, total) if covered else None,
        "semiconductor_disclosure_pct": _pct(chip_value, total) if chip_value else None,
        "overlapping_companies": repeated[:8],
        "overlapping_company_count": len(repeated),
        "older_disclosures": old,
        "missing_report_codes": missing,
        "invalid_report_codes": gaps,
    }


def _active(profile):
    if not profile:
        return None
    category = profile["fund_type"]
    if (
        profile.get("tracking_index")
        or category.startswith("指数型")
        or re.search(r"指数|ETF联接|基金中基金|FOF", profile["full_name"], re.I)
    ):
        return False
    return True if category in _ACTIVE_TYPES else None


def _fee(profile):
    fields = {key: profile.get(key) for key in _FEE_FIELDS}
    return {
        **fields,
        "checked_on": profile.get("checked_on"),
        "annual_pct": round(sum(fields.values()), 4)
        if all(_amount(v) for v in fields.values())
        else None,
    }


def _performances(archive, codes, today):
    rows = defaultdict(list)
    try:
        with (archive / "perf.csv").open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream):
                code = row.get("c")
                if (
                    code not in codes
                    or row.get("bench") != _PRIMARY_REFERENCE.get(code)
                    or row.get("window") not in {"trailing", "cycle", "all"}
                ):
                    continue
                start, end = _day(row.get("start")), _day(row.get("end"))
                if not start or not end or not start < end <= today:
                    continue
                stats = {}
                for src, key in (
                    ("ret", "fund_return_pct"),
                    ("ref", "reference_return_pct"),
                    ("delta", "return_gap_pp"),
                    ("dd", "fund_drawdown_pct"),
                    ("b_dd", "reference_drawdown_pct"),
                    ("vol", "fund_volatility_pct"),
                    ("b_vol", "reference_volatility_pct"),
                    ("exbest", "gap_without_best_year_pp"),
                ):
                    try:
                        value = float(row.get(src, ""))
                    except (ValueError, TypeError):
                        break
                    if not math.isfinite(value):
                        break
                    stats[key] = round(value, 2)
                else:
                    rows[code].append(
                        {
                            "reference": _BENCHMARK_CN[row["bench"]],
                            "window": row["window"],
                            "start": start.isoformat(),
                            "end": end.isoformat(),
                            "full_window": row["full"] == "True",
                            **stats,
                        }
                    )
    except (OSError, ValueError, csv.Error):
        return {}
    return rows


def _active_funds(holdings, profiles, total, archive, today):
    active, unknown = [], []
    for holding in holdings:
        kind = _active(profiles.get(holding["code"]))
        if kind is True:
            active.append(holding)
        elif kind is None:
            unknown.append(holding["code"])
    comparables = _performances(
        archive,
        {h["code"] for h in active if not h["currency_unconfirmed"]},
        today,
    )
    families = defaultdict(list)
    for code, profile in profiles.items():
        families[_family({"code": code}, profile)].append((code, profile))
    funds, fee_pairs = [], []
    for holding in active:
        code = holding["code"]
        profile = profiles[code]
        fee = _fee({} if holding["currency_unconfirmed"] else profile)
        funds.append(
            {
                "code": code,
                "name": holding["name"],
                "fund_type": profile["fund_type"],
                "portfolio_pct": _pct(holding["value"], total),
                "fee": fee,
                "performance": comparables.get(code, []),
                "currency_unconfirmed": holding["currency_unconfirmed"],
            }
        )
        if holding["currency_unconfirmed"] or fee["annual_pct"] is None:
            continue
        for other_code, other in families[holding["family"]]:
            other_fee = _fee(other)
            if (
                other_code == code
                or _FOREIGN.search(other["short_name"])
                or other_fee["annual_pct"] is None
            ):
                continue
            gap = round(fee["annual_pct"] - other_fee["annual_pct"], 4)
            if gap > 0:
                fee_pairs.append(
                    {
                        "held_code": code,
                        "other_code": other_code,
                        "name": base_fund_family(holding["name"]),
                        "held_annual_pct": fee["annual_pct"],
                        "other_annual_pct": other_fee["annual_pct"],
                        "difference_pp": gap,
                        "held_checked_on": fee["checked_on"],
                        "other_checked_on": other_fee["checked_on"],
                        "annual_difference_cny_at_current_value": round(
                            holding["value"] * gap / 100, 2
                        ),
                    }
                )
    return {
        "active_share_count": len(active),
        "active_portfolio_pct": _pct(sum(h["value"] for h in active), total) if active else None,
        "unknown_classification_codes": unknown,
        "families": _family_rows(active, total),
        "shares": funds,
        "same_portfolio_fee_differences": fee_pairs,
        "funds_with_reference_count": len(comparables),
        "active_peer_ranking_status": "unavailable",
    }


def _tracks_nasdaq(profile, name=""):
    label = profile.get("tracking_index") or name
    return bool(
        _NASDAQ.search(label) and (profile.get("tracking_index") or re.search("指数|联接", label))
    )


def _last_registered_buy(path, codes, today):
    """The trade journal has no reliable field for actual recurring debits."""
    if not codes:
        return None
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            for (stamp,) in conn.execute(
                "SELECT trade_date FROM fund_trades WHERE side='buy' AND amount > 0 "
                f"AND fund_code IN ({','.join('?' for _ in codes)}) AND trade_date<=? "
                "ORDER BY trade_date DESC",
                (*sorted(codes), today.isoformat()),
            ):
                if _day(stamp):
                    return stamp
    except sqlite3.Error:
        return None
    return None


def _nasdaq(holdings, profiles, plans, total, today, path, manual):
    tracked = [
        holding
        for holding in holdings
        if _tracks_nasdaq(
            profiles.get(holding["code"], {}),
            holding["name"],
        )
    ]
    plan_ids = set()
    tracked_codes = {row["code"] for row in tracked}
    pauses = set()
    manual_buys = []
    for item in manual:
        if not isinstance(item, dict):
            continue
        stamp = _day(item.get("date"))
        code = item.get("code")
        if not isinstance(code, str) or not stamp or stamp > today:
            continue
        if item.get("action") == "pause_dca":
            pauses.add(code)
        elif (
            item.get("action") == "buy"
            and code in tracked_codes
            and any(
                _amount(value) and value > 0
                for value in (item.get("amount_rmb"), item.get("shares"))
            )
        ):
            manual_buys.append(stamp.isoformat())
    for plan in plans:
        if not isinstance(plan, dict) or plan.get("status") not in ("active", "paused"):
            continue
        code, plan_id = plan.get("code"), plan.get("plan_id")
        if (
            not isinstance(code, str)
            or not isinstance(plan_id, str)
            or not plan_id
            or not (code in tracked_codes or _tracks_nasdaq(profiles.get(code, {})))
        ):
            continue
        start = _day(plan.get("start_date"))
        pause = _day(plan.get("paused_from"))
        amount = plan.get("amount_rmb")
        try:
            validate_frequency(plan.get("frequency"))
        except ValueError:
            continue
        if (
            start
            and start <= today
            and code not in pauses
            and (plan["status"] == "active" or pause and pause > today)
            and (not plan.get("paused_from") or pause and pause > today)
            and _amount(amount)
            and amount > 0
        ):
            plan_ids.add(plan_id)
    return {
        "share_count": len(tracked),
        "portfolio_pct": _pct(sum(h["value"] for h in tracked), total) if tracked else None,
        "families": _family_rows(tracked, total),
        "original_plan_status": "locally_registered" if plan_ids else "unverified",
        "registered_active_plan_count": len(plan_ids) if plan_ids else None,
        "last_registered_buy": _last_registered_buy(path, tracked_codes, today),
        "last_manual_buy": max(manual_buys, default=None),
        "payment_status": "unverified",
    }


def _summary(valuation_date, evidence, topic):
    parts = []
    if semi := evidence.get("semiconductor"):
        identified = semi["semiconductor_disclosure_pct"]
        if semi["covered_share_count"]:
            coverage = f"可解释登记市值的 {semi['direct_stock_disclosure_pct']:.2f}%"
            overlap = "、".join(
                f"{row['name']}（{row['fund_portfolio_count']} 个组合，"
                f"合计 {row['portfolio_pct']:.2f}%）"
                for row in semi["overlapping_companies"][:3]
            )
            report = (
                f"按 {valuation_date} 估值，{semi['report_date']} 有 "
                f"{semi['same_quarter_share_count']} 个份额的股票明细，"
                f"{semi['covered_share_count']} 个有可计权重，合计{coverage}"
            )
            if identified is not None:
                report += f"。已识别的半导体公司与设备占登记总额 {identified:.2f}%"
            if overlap:
                report += f"。重复持有包括{overlap}"
            parts.append(report + "。")
        else:
            parts.append("当前未核到同一季度可用于估算的股票权重。")
    if active := evidence.get("active_funds"):
        if active["active_share_count"]:
            largest = active["families"][0]
            parts.append(
                f"按 {valuation_date} 估值，已确认主动类占登记市值 "
                f"{active['active_portfolio_pct']:.2f}%，"
                f"最大的同一组合是{largest['name']}，占 {largest['portfolio_pct']:.2f}%。"
            )
        else:
            parts.append("当前未核到可归为主动股票或偏股混合的登记份额。")
        if active["same_portfolio_fee_differences"]:
            pair = active["same_portfolio_fee_differences"][0]
            fee_dates = " 与 ".join(sorted({pair["held_checked_on"], pair["other_checked_on"]}))
            parts.append(
                f"{fee_dates} 的费率资料显示，{pair['name']}两种份额年费分别为 "
                f"{pair['held_annual_pct']:.2f}% 和 {pair['other_annual_pct']:.2f}%。"
            )
        if topic == "active":
            sample = next(
                (
                    (share, comparison)
                    for share in active["shares"]
                    for comparison in share["performance"]
                    if comparison["window"] == "trailing"
                ),
                None,
            )
            if sample:
                share, row = sample
                name = base_fund_family(share["name"])
                share_class = detect_share_class(share["name"])
                if share_class in {"A", "C"}:
                    name += f" {share_class} 类"
                parts.append(
                    f"{name}从 {row['start']} 至 {row['end']} 累计 "
                    f"{row['fund_return_pct']:+.1f}%，同期{row['reference']}"
                    f"{row['reference_return_pct']:+.1f}%，"
                    f"从高点到低点最大分别跌 {abs(row['fund_drawdown_pct']):.1f}% 和 "
                    f"{abs(row['reference_drawdown_pct']):.1f}%。"
                )
                gap = row["gap_without_best_year_pp"]
                direction = "领先" if gap > 0 else "落后" if gap < 0 else "相差"
                parts.append(
                    f"去掉相对表现最好的一年，累计涨幅{direction}参照基金 {abs(gap):.2f} 个百分点。"
                )
                if not row["full_window"]:
                    parts.append("该份额未覆盖完整比较期。")
        if active["funds_with_reference_count"]:
            parts.append(
                f"其中 {active['funds_with_reference_count']} 个份额有同期指数基金对照，"
                "同类主动基金的完整比较仍缺。"
            )
    if nasdaq := evidence.get("nasdaq"):
        if nasdaq["share_count"]:
            parts.append(
                f"按 {valuation_date} 估值，登记的 {nasdaq['share_count']} 个纳斯达克100份额"
                f"合计占 {nasdaq['portfolio_pct']:.2f}%。"
            )
        if nasdaq["original_plan_status"] == "locally_registered":
            parts.append(
                "本机有登记中的纳斯达克100定投，是否实际扣款仍需对账。额外加买需要单独复核。"
            )
        else:
            parts.append("现有记录无法核实原纳斯达克100定投，额外加买需要单独复核。")
        dates = [day for day in (nasdaq["last_registered_buy"], nasdaq["last_manual_buy"]) if day]
        if dates:
            parts.append(f"这些在持份额最近一次买入登记为 {max(dates)}，无法区分原定投和加买。")
        elif nasdaq["share_count"]:
            parts.append("本机未查到这些在持份额的有效买入登记，不能据此判断是否扣款。")
    return "".join(parts)


def private_review_evidence(*, topic: str, db_path: Path | None = None) -> dict:
    """Read this device only. Call only from a confirmed personal review."""
    if topic not in {"semi", "active", "nasdaq", "overview"}:
        raise ValueError("未知的个人持仓复核主题。")
    path = Path(db_path if db_path is not None else sqlite_path()).expanduser().resolve()
    archive = path.parent / "private-reviews" / _REVIEW
    cache = (
        path.parent / "cache" if db_path is not None else Path(cache_root())
    ) / "public_fund_fee_profiles"
    today = _today_cn()
    plan_doc = _json(path.parent / "dca_plans.json") if topic in {"nasdaq", "overview"} else None
    plans = plan_doc.get("plans") if isinstance(plan_doc, dict) else None
    plans = plans if isinstance(plans, list) else []
    manual = plan_doc.get("manual_trades") if isinstance(plan_doc, dict) else None
    manual = manual if isinstance(manual, list) else []
    try:
        raw, reports = _read_portfolio(path, topic in {"semi", "overview"})
        codes = {row["code"] or "" for row in raw}
        codes.update(
            row["code"]
            for row in plans
            if isinstance(row, dict) and isinstance(row.get("code"), str)
        )
        profiles = _profiles(codes, archive, cache, today)
        holdings = _valued_holdings(raw, profiles, today)
    except (OSError, sqlite3.Error):
        return {
            "status": "unavailable",
            "summary_cn": "本机登记持仓暂时无法读全。",
            "limitations_cn": [],
            "evidence": {},
        }
    except ValueError as exc:
        return {
            "status": "unavailable",
            "summary_cn": str(exc),
            "limitations_cn": [],
            "evidence": {},
        }
    if not holdings:
        return {
            "status": "unavailable",
            "summary_cn": "本机没有读到可估算的正值登记持仓。",
            "limitations_cn": [],
            "evidence": {},
        }

    total = sum(row["value"] for row in holdings)
    dates = sorted({row["as_of"] for row in holdings})
    valuation_date = dates[0] if len(dates) == 1 else f"{dates[0]} 至 {dates[-1]}"
    evidence = {
        "portfolio": {
            "valuation_dates": dates,
            "share_count": len(holdings),
            "total_cny": round(total, 2),
            "estimated_share_count": sum(row["estimated_from_units"] for row in holdings),
        }
    }
    limits = ["范围限于本机登记，账户完整性与逐笔买卖流水仍待核对。"]
    if any(row["currency_unconfirmed"] for row in holdings):
        limits.append("有一笔或多笔份额币种待核，市值沿用登记人民币金额，业绩不借用其他份额。")
    if topic in {"semi", "overview"}:
        semi = evidence["semiconductor"] = _semiconductor(holdings, reports, total, today)
        old = [row["report_date"] for row in semi["older_disclosures"] if row["report_date"]]
        if old:
            limits.append(
                f"另外 {len(old)} 个份额只有非同季记录，最近一份为 {max(old)}，单列且不计入。"
            )
        limits.append(
            "同季直接披露以外的股票及联接基金的下层持仓仍有缺口。光模块、电路板、硬盘与三星电子这类多业务公司的整笔权重未并入半导体估算。"
        )
    if topic in {"active", "overview"}:
        evidence["active_funds"] = _active_funds(holdings, profiles, total, archive, today)
        limits.append(
            "年费是档案中的管理、托管与销售服务费，不含申购赎回和持有期优惠。指数基金对照包含涨跌和波动，仍缺同类主动基金排名及持续跑赢的证据。"
        )
    if topic in {"nasdaq", "overview"}:
        evidence["nasdaq"] = _nasdaq(holdings, profiles, plans, total, today, path, manual)
        limits.append(
            "登记的纳斯达克100基金只能说明已有持仓，实际扣款、额外买入金额和成交仍待核对。"
        )
    return {
        "status": "partial",
        "summary_cn": _summary(valuation_date, evidence, topic),
        "limitations_cn": limits,
        "evidence": evidence,
    }
