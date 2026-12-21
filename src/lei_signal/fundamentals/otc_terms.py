from __future__ import annotations

import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from bs4 import BeautifulSoup, Tag

_CODE_RE = re.compile(r"^\d{6}$")
_TITLE_RE = re.compile(r"^(.+)[(（](\d{6})[)）]\s*基金费率.*天天基金")
_NON_RMB_RE = re.compile(r"美元|港元|港币|欧元|现钞|现汇|USD|HKD|\$", re.IGNORECASE)
_NUM_UNIT = r"([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(万|亿)?\s*(?:元|人民币)?"
_RMB_RE = re.compile(rf"^{_NUM_UNIT}$")
_PCT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*%(?:\s*[（(]每年[）)])?$")
_DATE_RE = re.compile(
    r"(?<!\d)(\d{4})(?:年(\d{1,2})月(\d{1,2})日|[-/](\d{1,2})[-/](\d{1,2}))(?!\d)"
)
_BLANK_TOKENS = {"", "-", "--", "---", "—", "——", "暂无", "无", "暂无数据"}
_UNITS = {None: Decimal("1"), "万": Decimal("10000"), "亿": Decimal("100000000")}
_CLAUSE_PATTERNS = (
    (re.compile(rf"^大于等于{_NUM_UNIT}$"), "low", True),
    (re.compile(rf"^小于等于{_NUM_UNIT}$"), "high", True),
    (re.compile(rf"^大于{_NUM_UNIT}$"), "low", False),
    (re.compile(rf"^小于{_NUM_UNIT}$"), "high", False),
    (re.compile(rf"^{_NUM_UNIT}以上$"), "low", True),
    (re.compile(rf"^{_NUM_UNIT}以下$"), "high", False),
    (re.compile(rf"^M\s*(?:>=|≥)\s*{_NUM_UNIT}$", re.IGNORECASE), "low", True),
    (re.compile(rf"^M\s*(?:<=|≤)\s*{_NUM_UNIT}$", re.IGNORECASE), "high", True),
    (re.compile(rf"^M\s*>\s*{_NUM_UNIT}$", re.IGNORECASE), "low", False),
    (re.compile(rf"^M\s*<\s*{_NUM_UNIT}$", re.IGNORECASE), "high", False),
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def _is_blank(text: str) -> bool:
    return text in _BLANK_TOKENS or bool(re.fullmatch(r"[-—]+(?:元|人民币)?", text))


def _reject_non_rmb(text: str) -> None:
    if _NON_RMB_RE.search(text):
        raise ValueError("USD quote is not supported; RMB only")


def _validate_amount(amount: float | None) -> Decimal | None:
    if amount is None:
        return None
    if (
        isinstance(amount, bool)
        or not isinstance(amount, (int, float))
        or not math.isfinite(amount)
        or amount <= 0
    ):
        raise ValueError("amount must be a positive finite number")
    return Decimal(str(amount))


def _to_decimal(num_str: str, unit: str | None) -> Decimal:
    return Decimal(num_str.replace(",", "")) * _UNITS[unit]


def _parse_rmb(text: str) -> tuple[float | None, str | None]:
    _reject_non_rmb(text)
    s = _clean(text)
    if _is_blank(s):
        return None, "blank"
    m = _RMB_RE.match(s)
    if not m:
        return None, "unparseable"
    try:
        val = _to_decimal(m.group(1), m.group(2))
    except InvalidOperation:
        return None, "unparseable"
    if val <= 0 or val > Decimal("1e15"):
        return None, "non_positive"
    return float(val), None


def _parse_pct(text: str) -> float | None:
    s = _clean(text)
    if _is_blank(s) or "每月" in s or "每日" in s:
        return None
    m = _PCT_RE.match(s)
    return float(m.group(1)) if m and Decimal(m.group(1)) <= 100 else None


def _parse_kv_box(box: Tag) -> dict[str, str]:
    kv: dict[str, str] = {}
    for table in box.find_all("table"):
        for tr in table.find_all("tr"):
            cells = tr.find_all(["td", "th"], recursive=False)
            for i in range(0, len(cells) - 1, 2):
                k = _clean(cells[i].get_text(" ", strip=True))
                if k:
                    value = _clean(cells[i + 1].get_text(" ", strip=True))
                    if k in kv and kv[k] != value:
                        raise ValueError("conflicting channel fields")
                    kv[k] = value
    return kv


def _parse_band(band: str) -> tuple[Decimal | None, bool, Decimal | None, bool] | None:
    _reject_non_rmb(band)
    s = _clean(band)
    if _is_blank(s) or s in {"全部", "不限"}:
        return (None, True, None, True)
    low: Decimal | None = None
    high: Decimal | None = None
    low_inc, high_inc = True, True
    s = re.sub(r"(?<=\d),(?=\d{3}(?:,|\.|万|亿|元))", "", s)
    for clause in (c.strip() for c in re.split(r"[，,；;、且]+", s) if c.strip()):
        matched = False
        for pat, side, inc in _CLAUSE_PATTERNS:
            m = pat.match(clause)
            if m:
                val = _to_decimal(m.group(1), m.group(2))
                if val < 0:
                    return None
                if side == "low":
                    low, low_inc = val, inc
                else:
                    high, high_inc = val, inc
                matched = True
                break
        if not matched:
            return None
    return (low, low_inc, high, high_inc) if (low is not None or high is not None) else None


def _band_matches(bounds: tuple[Decimal | None, bool, Decimal | None, bool], amt: Decimal) -> bool:
    low, low_inc, high, high_inc = bounds
    if low is not None and (amt < low if low_inc else amt <= low):
        return False
    return high is None or (amt <= high if high_inc else amt < high)


def _parse_purchase_fees(
    box: Tag | None, amt_d: Decimal | None, warnings: list[str]
) -> tuple[str | None, str | None, str | None]:
    if box is None:
        warnings.append("缺少申购费率表")
        return None, None, None
    table = box.find("table")
    if table is None:
        warnings.append("申购费率表为空")
        return None, None, None
    tbody = table.find("tbody")
    trs = tbody.find_all("tr") if tbody else table.find_all("tr")[1:]
    rows: list[
        tuple[
            str | None,
            str | None,
            str | None,
            tuple[Decimal | None, bool, Decimal | None, bool] | None,
        ]
    ] = []
    for tr in trs:
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 2:
            continue
        raw_band = _clean(tds[0].get_text(" ", strip=True))
        _reject_non_rmb(raw_band)
        band_out = None if _is_blank(raw_band) else raw_band
        if len(tds) >= 3:
            left = _clean(tds[1].get_text(" ", strip=True))
            right = _clean(tds[2].get_text(" ", strip=True))
            _reject_non_rmb(left)
            _reject_non_rmb(right)
            std = None if _is_blank(left) else left
            disc = None if _is_blank(right) else right
        else:
            fee_txt = _clean(tds[1].get_text(" ", strip=True))
            _reject_non_rmb(fee_txt)
            if "|" in fee_txt:
                left, right = (p.strip() for p in fee_txt.split("|", 1))
                std = None if _is_blank(left) else left
                disc = None if _is_blank(right) else right
            else:
                std = None if _is_blank(fee_txt) else fee_txt
                disc = None
        if any(
            v and not re.fullmatch(r"(?:\d+(?:\.\d+)?%|每笔[\d,.]+元|[\d,.]+元/笔|免费)", v)
            for v in (std, disc)
        ):
            warnings.append("申购费格式有变化，暂不引用。")
            return None, None, None
        rows.append((band_out, std, disc, _parse_band(raw_band)))
    if not rows:
        warnings.append("申购费率表为空")
        return None, None, None
    if amt_d is None:
        amt_d = Decimal("0.01")
    matched = [
        (std, disc, band)
        for band, std, disc, bounds in rows
        if bounds is not None and _band_matches(bounds, amt_d)
    ]
    if len(matched) == 1:
        return matched[0]
    warnings.append("未匹配到唯一的申购费率档位")
    return None, None, None


def _parse_redemption(box: Tag | None) -> list[str]:
    if box is None or box.find("table") is None:
        return []
    table = box.find("table")
    tbody = table.find("tbody")
    trs = tbody.find_all("tr") if tbody else table.find_all("tr")[1:]
    out: list[str] = []
    for tr in trs:
        tds = tr.find_all("td", recursive=False)
        if len(tds) >= 2:
            term = _clean(tds[0].get_text(" ", strip=True))
            rate = _clean(tds[1].get_text(" ", strip=True))
            if not _is_blank(rate):
                out.append(rate if _is_blank(term) else f"{term}: {rate}")
    return out


def parse_tiantian(code: str, html: str, amount: float | None = None) -> dict[str, Any]:
    if not isinstance(code, str) or not _CODE_RE.match(code.strip()):
        raise ValueError("Invalid 6-digit fund code")
    if not isinstance(html, str) or not html.strip():
        raise ValueError("Empty or invalid HTML response")
    norm_code = code.strip()
    amt_d = _validate_amount(amount)

    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.find("title")
    if title_tag is None:
        raise ValueError("Missing HTML title")
    m_title = _TITLE_RE.match(_clean(title_tag.get_text(" ", strip=True)))
    if not m_title:
        raise ValueError("Unexpected title format for 天天基金 fee page")
    name, title_code = m_title.group(1).strip(), m_title.group(2)
    if title_code != norm_code:
        raise ValueError(f"Product code mismatch: expected {norm_code}, got {title_code}")
    _reject_non_rmb(name)

    sections: dict[str, Tag] = {}
    for box in soup.find_all("div", class_="boxitem"):
        h4 = box.find("h4")
        if h4:
            lbl = h4.find("label", class_="left")
            sec_name = _clean((lbl or h4).get_text(" ", strip=True))
            if sec_name in ("申购费率（前端）", "申购费率(前端)"):
                sec_name = "申购费率"
            if sec_name in sections and sec_name in {"申购费率", "申购与赎回金额", "交易状态"}:
                raise ValueError("duplicate purchase section")
            if sec_name and sec_name not in sections:
                sections[sec_name] = box

    if "交易状态" not in sections or "申购与赎回金额" not in sections:
        raise ValueError("Unexpected 天天基金 layout: missing required sections")

    status_kv = _parse_kv_box(sections["交易状态"])
    if "申购状态" not in status_kv:
        raise ValueError("Unexpected 交易状态 layout: missing 申购状态")

    warnings: list[str] = []
    buy_status = status_kv["申购状态"]
    dca_raw = status_kv.get("定投状态", "")
    dca: bool | None = (
        True
        if dca_raw in {"支持", "开放定投"}
        else False
        if dca_raw in {"不支持", "暂停定投"}
        else None
    )

    amt_box = sections["申购与赎回金额"]
    amt_text = _clean(amt_box.get_text(" ", strip=True))
    not_sold = "未开通天天基金代销" in amt_text or "未开通天天基金代销" in _clean(
        sections["交易状态"].get_text(" ", strip=True)
    )

    cap_yuan: float | None = None
    unlimited = False
    minimum_yuan: float | None = None
    dca_minimum_yuan: float | None = None

    if not_sold:
        state = "not_sold"
        if buy_status and buy_status not in {"---", "暂停申购"}:
            warnings.append(f"未开通天天基金代销，页面申购状态为{buy_status}")
        if dca is True:
            warnings.append("未开通天天基金代销，定投按不支持处理")
            dca = False
    else:
        if buy_status == "开放申购":
            state = "open"
        elif "限大额" in buy_status or "限制大额" in buy_status:
            state = "limited"
        elif "暂停" in buy_status or "封闭" in buy_status:
            state = "suspended"
        else:
            state = "unknown"
            warnings.append(f"未知申购状态：{buy_status or '空'}")

        amt_kv = _parse_kv_box(amt_box)
        if not amt_kv or ("日累计申购限额" not in amt_kv and "申购起点" not in amt_kv):
            raise ValueError("Unexpected 申购与赎回金额 layout")

        if "申购起点" in amt_kv:
            minimum_yuan, min_issue = _parse_rmb(amt_kv["申购起点"])
            if min_issue in {"non_positive", "unparseable"}:
                warnings.append(f"申购起点异常：{amt_kv['申购起点']}")
        if "定投起点" in amt_kv:
            dca_minimum_yuan, dca_issue = _parse_rmb(amt_kv["定投起点"])
            if dca_issue in {"non_positive", "unparseable"}:
                warnings.append(f"定投起点异常：{amt_kv['定投起点']}")

        cap_raw = amt_kv.get("日累计申购限额", "")
        _reject_non_rmb(cap_raw)
        if cap_raw == "无限额":
            if state == "open":
                unlimited = True
            else:
                warnings.append(f"申购状态为{buy_status}，日累计申购限额标注无限额但按未知处理")
        else:
            cap_yuan, cap_issue = _parse_rmb(cap_raw)
            if cap_issue in {"non_positive", "unparseable"}:
                warnings.append(f"日累计申购限额异常（{cap_raw}），按未知处理")
            elif cap_issue == "blank" and state in {"open", "limited"}:
                warnings.append("日累计申购限额为空，按未知处理")
            elif cap_yuan is not None and cap_yuan >= 10_000_000_000:
                warnings.append("页面上限数值异常大，未据此判断不限额。")
                cap_yuan = None
            elif cap_yuan is not None and state == "open":
                state = "limited"

    ops_kv = _parse_kv_box(sections["运作费用"]) if "运作费用" in sections else {}
    standard, discount, band = _parse_purchase_fees(sections.get("申购费率"), amt_d, warnings)

    return {
        "code": norm_code,
        "name": name,
        "channel": "天天基金",
        "state": state,
        "cap_yuan": cap_yuan,
        "unlimited": unlimited,
        "dca": dca,
        "minimum_yuan": minimum_yuan,
        "dca_minimum_yuan": dca_minimum_yuan,
        "fees": {
            "standard": standard,
            "discount": discount,
            "band": band,
            "management_pct": _parse_pct(ops_kv.get("管理费率", "")),
            "custody_pct": _parse_pct(ops_kv.get("托管费率", "")),
            "service_pct": _parse_pct(ops_kv.get("销售服务费率", "")),
            "redemption": _parse_redemption(sections.get("赎回费率")),
        },
        "warnings": warnings,
    }


def _extract_iso_dates(text: str) -> set[str]:
    found: set[str] = set()
    for m in _DATE_RE.finditer(text):
        y = int(m.group(1))
        mo = int(m.group(2) or m.group(4))
        d = int(m.group(3) or m.group(5))
        found.add(date(y, mo, d).isoformat())
    return found


def _extract_page_date(soup: BeautifulSoup) -> str:
    title = soup.find("title")
    if title:
        dates = _extract_iso_dates(_clean(title.get_text(" ", strip=True)))
        if len(dates) == 1:
            return next(iter(dates))
        if len(dates) > 1:
            raise ValueError("Ambiguous page date in title")
    outside = [
        _clean(str(s))
        for s in soup.find_all(string=True)
        if s.parent
        and s.parent.name not in {"script", "style", "title"}
        and s.find_parent("table") is None
    ]
    dates = _extract_iso_dates(" ".join(outside))
    if len(dates) != 1:
        raise ValueError("Missing or ambiguous page date")
    return next(iter(dates))


def parse_limits(html: str) -> tuple[str, dict[str, dict[str, str]]]:
    if not isinstance(html, str) or not html.strip():
        raise ValueError("Empty or invalid HTML response")
    soup = BeautifulSoup(html, "html.parser")
    page_date = _extract_page_date(soup)

    records: dict[str, dict[str, str]] = {}
    matched_tables = 0
    for table in soup.find_all("table"):
        thead = table.find("thead")
        h_tr = thead.find("tr") if thead else table.find("tr")
        if h_tr is None:
            continue
        ths = h_tr.find_all("th", recursive=False)
        if not ths:
            continue
        headers = [_clean(th.get_text(" ", strip=True)) for th in ths]
        has_agency = any("代销限额" in h for h in headers)
        has_direct = any("直销限额" in h for h in headers)
        if not has_agency and not has_direct:
            continue
        if has_agency != has_direct or any("溢价" in h or "成交额" in h for h in headers):
            raise ValueError("Invalid off-exchange limit table headers")

        def _col(keyword: str, required: bool = True, columns=headers) -> int | None:
            idxs = [i for i, h in enumerate(columns) if keyword in h]
            if len(idxs) > 1 or (required and not idxs):
                raise ValueError(f"Invalid header column for {keyword}")
            return idxs[0] if idxs else None

        code_i, name_i = _col("基金代码"), _col("基金名称")
        agency_i, direct_i = _col("代销限额"), _col("直销限额")
        note_i = _col("备注", required=False)
        matched_tables += 1

        tbody = table.find("tbody")
        trs = tbody.find_all("tr", recursive=False) if tbody else table.find_all("tr")[1:]
        for tr in trs:
            tds = tr.find_all("td", recursive=False)
            if len(tds) != len(headers) or any(int(td.get("colspan", 1)) != 1 for td in tds):
                raise ValueError("Off-exchange table row shape mismatch")
            code = _clean(tds[code_i].get_text(" ", strip=True))
            name = _clean(tds[name_i].get_text(" ", strip=True))
            direct = _clean(tds[direct_i].get_text(" ", strip=True))
            agency = _clean(tds[agency_i].get_text(" ", strip=True))
            note = _clean(tds[note_i].get_text(" ", strip=True)) if note_i is not None else ""
            if not _CODE_RE.match(code) or not name or not direct or not agency:
                raise ValueError(f"Invalid off-exchange row data for code={code!r}")
            entry = {"code": code, "name": name, "direct": direct, "agency": agency, "note": note}
            if code in records:
                msg = "Conflicting duplicate code" if records[code] != entry else "Duplicate code"
                raise ValueError(f"{msg}: {code}")
            records[code] = entry

    if matched_tables == 0 or not records:
        raise ValueError("No valid off-exchange limit tables found")
    return page_date, records


def check_order(quote: dict[str, Any], amount: float | None, dca: bool) -> str:
    """A single proposed debit, before other applications on the same day."""
    if not isinstance(dca, bool):
        raise ValueError("dca must be a bool")
    _validate_amount(amount)
    state = quote.get("state")
    if state == "not_sold":
        return "未开通代销。"
    if state == "suspended":
        return "暂停申购。"
    if dca and quote.get("dca") is False:
        return "不支持定投。"
    if state not in {"open", "limited"}:
        return "申购状态未知。"
    if amount is None:
        return "未提供金额，只列公开条件。"
    minimum = quote.get("dca_minimum_yuan" if dca else "minimum_yuan")
    label = "定投起点" if dca else "申购起点"
    cap = quote.get("cap_yuan")
    unlimited = state == "open" and quote.get("unlimited") is True and cap is None
    debit = f"{'单笔扣款' if dca else '单笔申购'}{amount:g}元"
    if minimum and amount < minimum:
        return f"不适用，{debit}低于{label}{minimum:g}元。"
    if cap and amount > cap:
        return f"不适用，{debit}超过单日上限{cap:g}元。"
    missing = []
    if dca and quote.get("dca") is not True:
        missing.append("定投状态未知")
    if not minimum:
        missing.append(f"{label}未知")
    if not cap and not unlimited:
        missing.append("日累计申购限额未知")
    if missing:
        known = f"{debit}未超上限，" if cap else ""
        return known + "、".join(missing) + "。"
    if unlimited:
        return f"{debit}适用，达到起点且页面明确日累计申购无限额。"
    return f"{debit}适用，不含同日累计的其他申请。"
