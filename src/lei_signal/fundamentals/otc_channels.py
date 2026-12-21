"""Conservative retail-channel parsers. No account or application state."""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

_CODE_RE = re.compile(r"^\d{6}$")
_HOWBUY_PREFIX = "success_jsonpCallback("
_HOWBUY_SENTINEL = Decimal("10000000000")  # several different high values made up of nines
_RATE_LABELS = {"5": "银行卡申购", "6": "活期申购", "1": "银行卡定投", "2": "活期定投"}
_UNITS = {
    "": Decimal(1),
    "元": Decimal(1),
    "万": Decimal(10_000),
    "万元": Decimal(10_000),
    "亿": Decimal(100_000_000),
    "亿元": Decimal(100_000_000),
}
_BAND_RANGE_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*(亿元|万元|亿|万|元)?\s*[~\-－至]\s*(\d+(?:\.\d+)?)\s*(亿元|万元|亿|万|元)$"
)
_BAND_GE_RE = re.compile(
    r"^(?:(?:>=|≥)\s*(\d+(?:\.\d+)?)\s*(亿元|万元|亿|万|元)|(\d+(?:\.\d+)?)\s*(亿元|万元|亿|万|元)以上)$"
)
_BAND_LT_RE = re.compile(
    r"^(?:<\s*(\d+(?:\.\d+)?)\s*(亿元|万元|亿|万|元)|(\d+(?:\.\d+)?)\s*(亿元|万元|亿|万|元)以下)$"
)
_PCT_RE = re.compile(r"^(\d+(?:\.\d+)?)%$")
_CN_DATE_RE = re.compile(r"^\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s*$")
_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SKIP_T_RE = re.compile(
    r"(?:(?<![A-Za-z])T(?:类(?:份额)?)?\s*$|[（(]\s*T类?\s*[)）]|(?<![A-Za-z])T类)"
)
_FOREIGN_RE = re.compile(
    r"现汇|现钞|外币|港币|港元|欧元|英镑|日元|(?<![A-Za-z])(?:USD|HKD|EUR|GBP|JPY)(?![A-Za-z])"
    r"|美元(?:份额|类|[A-Z](?:类)?$)|[（(][^）)]*美元[^）)]*[)）]|美元\s*$",
    re.I,
)
_DATE_RE = re.compile(
    r"(?<!\d)(\d{4})(?:年(\d{1,2})月(\d{1,2})日|[-/.](\d{1,2})[-/.](\d{1,2}))(?!\d)"
)
_CAP_RE = re.compile(
    r"(?:限额|上限)(?:调整为|设为|为|至|不超过)?\s*(\d+(?:\.\d+)?)\s*(亿元|万元|元)"
)
_RMB_AMT_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:亿元|万元|元)")
_FOREIGN_AMT_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:万美元|美元|万港元|港元|万港币|港币|欧元|英镑|日元|USD|HKD|EUR|GBP|JPY)",
    re.I,
)
_CANCEL_RE = re.compile(r"(?:取消|解除|停止).*限额|恢复大额申购|不再限制")
_COMPETING_RE = re.compile(
    r"代销|直销|柜台|网上交易|网银|渠道|场内|场外|机构|非个人|个人|特定客户|养老金|年金|社保|专业投资者|合格投资者|仅面向|仅向|APP|官网|微信",
    re.I,
)
_OWN_CLASS_RE = re.compile(
    r"(?:(?<![A-Za-z])([A-Z])(?:类(?:份额)?)?|[（(]\s*([A-Z])类?\s*[)）])\s*$"
)


def _valid_code(code: str) -> str:
    if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
        raise ValueError(f"invalid 6-digit fund code: {code!r}")
    return code


def _parse_json_obj(text: str, label: str) -> dict[str, Any]:
    if not isinstance(text, str):
        raise ValueError(f"{label}: expected text")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label}: malformed JSON") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{label}: expected JSON object")
    return data


def _to_decimal(val: Any, *, allow_none: bool = True) -> Decimal | None:
    if val is None or (isinstance(val, str) and not val.strip()):
        if allow_none:
            return None
        raise ValueError("missing numeric value")
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        raise ValueError(f"invalid numeric value: {val!r}")
    try:
        dec = Decimal(str(val).strip())
    except InvalidOperation as exc:
        raise ValueError(f"invalid numeric value: {val!r}") from exc
    if not dec.is_finite() or (not dec.is_zero() and abs(dec.adjusted()) > 24):
        raise ValueError(f"non-finite numeric value: {val!r}")
    return dec


def _tri_flag(val: Any) -> str | None:
    if isinstance(val, bool):
        return None
    return "1" if val in ("1", 1) else "0" if val in ("0", 0) else None


def _parse_band(section: str) -> tuple[Decimal, Decimal | None] | None:
    s = section.strip()
    if m := _BAND_RANGE_RE.fullmatch(s):
        low_num, low_u, high_num, high_u = m.groups()
        if low_u is None and Decimal(low_num) != 0:
            return None
        low, high = Decimal(low_num) * _UNITS[low_u or ""], Decimal(high_num) * _UNITS[high_u]
        return (low, high) if low < high else None
    if m := _BAND_GE_RE.fullmatch(s):
        n, u = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        return (Decimal(n) * _UNITS[u], None)
    if m := _BAND_LT_RE.fullmatch(s):
        n, u = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        high = Decimal(n) * _UNITS[u]
        return (Decimal(0), high) if high > 0 else None
    return None


def _format_ratio_pct(raw: Any) -> str:
    val = _to_decimal(raw, allow_none=False)
    assert val is not None
    if val < 0 or val > 1:
        raise ValueError(f"rate out of range: {raw!r}")
    if val == 0:
        return "0.00%"
    s = format((val * Decimal(100)).normalize(), "f")
    if "." not in s:
        s += ".00"
    elif len(s.split(".")[1]) < 2:
        s += "0"
    return f"{s}%"


def _parse_howbuy_fees(
    body: dict[str, Any], amount: float | None, warnings: list[str]
) -> dict[str, Any]:
    amt = None
    if amount is not None:
        amt = _to_decimal(amount, allow_none=False)
        assert amt is not None
        if amt < 0:
            raise ValueError("amount must be non-negative")
    section = (
        body.get("rateSection").strip()
        if isinstance(body.get("rateSection"), str) and body.get("rateSection").strip()
        else None
    )
    raw_std = body.get("feeRate")
    standard: str | None = None
    if raw_std is not None and str(raw_std).strip():
        m = _PCT_RE.fullmatch(str(raw_std).strip())
        if not m or Decimal(m.group(1)) > 100:
            raise ValueError(f"invalid feeRate: {raw_std!r}")
        standard = m.group(0)
    rates: dict[str, str] = {}
    rate_list = body.get("rateList")
    if isinstance(rate_list, list):
        for item in rate_list:
            if not isinstance(item, dict):
                continue
            label = _RATE_LABELS.get(str(item.get("rateType")))
            if not label or item.get("rate") in (None, ""):
                continue
            pct = _format_ratio_pct(item["rate"])
            if label in rates and rates[label] != pct:
                raise ValueError(f"conflicting rate for {label}")
            rates[label] = pct
    if body.get("constantFee") not in (None, "", "0", "0.0", "0.00", 0):
        warnings.append("存在固定费用，未折算为百分比费率")
        return {"standard": None, "band": section, "payment_rates": {}}
    if amt is not None:
        bounds = _parse_band(section) if section else None
        if bounds is None:
            warnings.append("费率区间无法解析，未应用费率")
            return {"standard": None, "band": section, "payment_rates": {}}
        low, high = bounds
        if not (amt >= low and (high is None or amt < high)):
            warnings.append("金额不在返回费率区间内，未外推费率")
            return {"standard": None, "band": section, "payment_rates": {}}
    elif not section:
        warnings.append("缺少费率区间说明")
    return {"standard": standard, "band": section, "payment_rates": rates}


def parse_howbuy(code: str, text: str, amount: float | None = None) -> dict[str, Any]:
    _valid_code(code)
    if not isinstance(text, str):
        raise ValueError("howbuy: expected text")
    stripped = text.strip()
    if not (stripped.startswith(_HOWBUY_PREFIX) and stripped.endswith(")")):
        raise ValueError("howbuy: invalid JSONP wrapper")
    payload = _parse_json_obj(stripped[len(_HOWBUY_PREFIX) : -1], "howbuy")
    if payload.get("code") != "0000" or not isinstance(payload.get("body"), dict):
        raise ValueError(f"howbuy error: {payload.get('code')!r} {payload.get('desc')!r}")
    body = payload["body"]
    for obj in (payload, body):
        for key in ("fundCode", "fundCodes"):
            echoed = obj.get(key)
            if echoed is not None and str(echoed).strip() and str(echoed).strip() != code:
                raise ValueError(f"howbuy fund code mismatch: {echoed!r}")
    if _tri_flag(body.get("isHowbuySign")) != "1":
        raise ValueError("howbuy: isHowbuySign is not 1")
    warnings: list[str] = []
    cap_dec = _to_decimal(body.get("maxSumAmt"))
    cap_yuan: float | None = None
    if cap_dec is not None:
        if 0 < cap_dec < _HOWBUY_SENTINEL:
            cap_yuan = float(cap_dec)
            warnings.append("限额统计周期和是否合并计算未核实")
        elif cap_dec <= 0:
            warnings.append("最大申购额非正数，未作为有效限额")
        else:
            warnings.append("未明确标注不限额，未把极大数值当作实际额度。")
    min_dec = _to_decimal(body.get("minAppAmt"))
    minimum_yuan = float(min_dec) if min_dec is not None and min_dec > 0 else None
    sg, dt = _tri_flag(body.get("allowSg")), _tri_flag(body.get("allowDt"))
    if sg == "0":
        state = "suspended"
    elif sg == "1":
        state = "limited" if cap_yuan is not None else "open"
    else:
        state = "unknown"
        warnings.append("申购状态未知")
    return {
        "code": code,
        "channel": "好买基金",
        "state": state,
        "cap_yuan": cap_yuan,
        "unlimited": False,
        "minimum_yuan": minimum_yuan,
        "dca": True if dt == "1" else False if dt == "0" else None,
        "dca_minimum_yuan": None,
        "fees": _parse_howbuy_fees(body, amount, warnings),
        "warnings": warnings,
    }


def _extract_southern_cap(remark: str, name: str, day: date, warnings: list[str]) -> float | None:
    if not remark:
        return None
    has_limit = any(k in remark for k in ("限额", "上限", "大额", "限制"))
    if _CANCEL_RE.search(remark):
        warnings.append("备注提及取消或恢复限额，不假定无限额")
        return None
    for dm in _DATE_RE.finditer(remark):
        y, m, d = (
            (dm.group(1), dm.group(2), dm.group(3))
            if dm.group(2)
            else (dm.group(1), dm.group(4), dm.group(5))
        )
        try:
            dt = date(int(y), int(m), int(d))
        except ValueError:
            if has_limit:
                warnings.append("备注含无效日期，未提取限额")
            return None
        if dt > day:
            if has_limit:
                warnings.append("备注含未来日期，未提取限额")
            return None
    caps = list(_CAP_RE.finditer(remark))
    if len(caps) != 1:
        if has_limit:
            warnings.append("备注限额表述不明确，未提取")
        return None
    cm = caps[0]
    start = max(remark.rfind(ch, 0, cm.start()) for ch in "。；;\n") + 1
    ends = [p for ch in "。；;\n" if (p := remark.find(ch, cm.end())) != -1]
    sent = remark[start : min(ends) if ends else len(remark)]
    if "申购" not in sent:
        warnings.append("备注限额未明确对应申购，未提取")
        return None
    if _FOREIGN_AMT_RE.search(remark) or len(_RMB_AMT_RE.findall(remark)) != 1:
        warnings.append("备注含其他或外币金额，未提取限额")
        return None
    classes = set(re.findall(r"(?<![A-Za-z])([A-Z])类", remark))
    own_m = _OWN_CLASS_RE.search(name)
    own_cls = (own_m.group(1) or own_m.group(2)) if own_m else None
    if (
        re.search(r"[A-Z][、/和及][A-Z]类", remark)
        or len(classes) > 1
        or (classes and next(iter(classes)) != own_cls)
    ):
        warnings.append("备注含其他份额类别限制，未提取限额")
        return None
    if _COMPETING_RE.search(remark):
        warnings.append("备注含渠道或客户限制，未提取限额")
        return None
    val = Decimal(cm.group(1)) * _UNITS[cm.group(2)]
    return float(val) if val > 0 else None


def parse_southern(text: str, day: str) -> dict[str, dict[str, Any]]:
    if not isinstance(day, str) or not _ISO_DAY_RE.fullmatch(day):
        raise ValueError(f"invalid ISO day: {day!r}")
    expected_day = date.fromisoformat(day)
    payload = _parse_json_obj(text, "southern")
    if payload.get("code") != "ETS-5BP00000" or not isinstance(payload.get("data"), dict):
        raise ValueError("southern: invalid status or data")
    data = payload["data"]
    dm = (
        _CN_DATE_RE.fullmatch(data.get("currentDate", ""))
        if isinstance(data.get("currentDate"), str)
        else None
    )
    if not dm or date(int(dm.group(1)), int(dm.group(2)), int(dm.group(3))) != expected_day:
        raise ValueError("southern: currentDate does not match day")
    fundlist = data.get("fundlist")
    if not isinstance(fundlist, list):
        raise ValueError("southern: fundlist must be a list")
    out: dict[str, dict[str, Any]] = {}
    skipped: set[str] = set()
    for row in fundlist:
        if not isinstance(row, dict):
            continue
        code = row.get("fundCode").strip() if isinstance(row.get("fundCode"), str) else ""
        name = row.get("fundName").strip() if isinstance(row.get("fundName"), str) else ""
        if not _CODE_RE.fullmatch(code) or not name or set(name) <= {"-", "—", "_", "="}:
            continue
        if _SKIP_T_RE.search(name) or _FOREIGN_RE.search(name):
            if code in out:
                raise ValueError(f"southern: conflicting duplicate code {code}")
            skipped.add(code)
            continue
        if code in skipped:
            raise ValueError(f"southern: conflicting duplicate code {code}")
        raw_remark = re.sub(
            r"\s+", " ", re.sub(r"<[^>]+>", "", str(row.get("remark") or ""))
        ).strip()
        note = raw_remark if len(raw_remark) <= 240 else raw_remark[:239] + "…"
        warnings: list[str] = []
        tx = row.get("transactionState")
        is_ipo = not isinstance(tx, bool) and tx in (10, "10")
        sg, dt = _tri_flag(row.get("sgStatus")), _tri_flag(row.get("dtStatus"))
        cap_yuan: float | None = None
        if is_ipo:
            state = "unknown"
            warnings.append("处于认购期，非正常申购")
        elif sg == "0":
            state = "suspended"
        elif sg == "1":
            cap_yuan = _extract_southern_cap(raw_remark, name, expected_day, warnings)
            state = "limited" if cap_yuan is not None else "open"
        else:
            state = "unknown"
            warnings.append("申购状态未知")
        entry = {
            "code": code,
            "channel": "南方基金官网",
            "name": name,
            "state": state,
            "cap_yuan": cap_yuan,
            "unlimited": False,
            "minimum_yuan": None,
            "dca": True if dt == "1" else False if dt == "0" else None,
            "dca_minimum_yuan": None,
            "fees": {},
            "note": note,
            "warnings": warnings,
        }
        if code in out and out[code] != entry:
            raise ValueError(f"southern: conflicting duplicate code {code}")
        out[code] = entry
    return out


def parse_guangfa(code: str, text: str) -> dict[str, Any]:
    _valid_code(code)
    data = _parse_json_obj(text, "guangfa")
    if data.get("FUNDCODE") != code:
        raise ValueError(f"guangfa FUNDCODE mismatch: {data.get('FUNDCODE')!r}")
    if data.get("CUSTTYPE") != "1":
        raise ValueError(f"guangfa CUSTTYPE must be '1', got {data.get('CUSTTYPE')!r}")
    warnings = ["该页面不确认申购开放状态与定投状态"]
    max_dec = _to_decimal(data.get("MAX_ALLOT_BALA"))
    cap_yuan: float | None = None
    if max_dec is None:
        warnings.append("最大申购额为空，不代表无限额")
    elif max_dec > 0:
        cap_yuan = float(max_dec)
        warnings.append("限额统计周期未确认")
    elif max_dec == 0:
        warnings.append("最大申购额为0，未作为有效限额")
    else:
        raise ValueError("guangfa: negative MAX_ALLOT_BALA")
    min_dec = _to_decimal(data.get("MIN_ALLOT_BALA"))
    if min_dec is not None and min_dec < 0:
        raise ValueError("guangfa: negative MIN_ALLOT_BALA")
    return {
        "code": code,
        "channel": "广发基金直销",
        "state": "unknown",
        "cap_yuan": cap_yuan,
        "unlimited": False,
        "minimum_yuan": float(min_dec) if min_dec and min_dec > 0 else None,
        "dca": None,
        "dca_minimum_yuan": None,
        "fees": {},
        "warnings": warnings,
    }
