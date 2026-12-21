"""Only apply reviewed announcement terms when that exact filing is still current.

The automatic channel feeds do not depend on this small set of cross-checks.
A later or missing restriction announcement revokes the interpretation, including
if a third-party comparison table still carries the old number.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Terms:
    filing: str
    effective: str
    direct: int | None
    agency: int | None
    scope: str


# Zero here means a verified suspension in the announcement, never a missing feed value.
_SHARED = "各渠道按同一账户同一份额每日合计，含定投和转换转入。"
_SEPARATE = "同一账户同一份额按日累计，含定投。代销机构之间不加总额度。"
_JPM = "同一账户同一份额每日合计，含定投和转换转入。是否开通定投另查。"


def _reviewed():
    rules = {}
    for codes, term in (
        ("021000", Terms("AN202607201827139668", "2026-07-21", 200, None, _SHARED)),
        ("021778", Terms("AN202612041832362004", "2026-12-04", 200, None, _SHARED)),
        ("270042 006479", Terms("AN202612041832362004", "2026-12-04", 5, 5, _SHARED)),
        ("000834 008971", Terms("AN202611271832088827", "2026-11-30", 50, 5, _SEPARATE)),
        ("539001 012752", Terms("AN202608191828132673", "2026-08-20", 50, 10, _SEPARATE)),
        ("017641 019172", Terms("AN202612171832825313", "2026-12-18", 0, 1, _JPM)),
        ("019305 019173", Terms("AN202612171832825313", "2026-12-18", 0, 0, _JPM)),
        ("007280 006282", Terms("AN202612171832825313", "2026-12-18", 1, 1, _JPM)),
        (
            "000001",
            Terms(
                "AN202612181832850836",
                "2026-12-21",
                1_000_000,
                1_000_000,
                "仅限前端收费，单个投资人每日合计，含定投和转换转入。后端收费已暂停。",
            ),
        ),
    ):
        for code in codes.split():
            rules[code] = term
    return rules


REVIEWED = _reviewed()
_CHANGE = re.compile(
    r"申购|限购|假期|休市|节假日|定期定额|定投|暂停交易|暂停办理|暂停.*业务|业务限制|暂不开放|业务调整|终止基金合同|清算"
)
_FEE_ONLY = re.compile(r"费率优惠|优惠活动|费率折扣|快速赎回")
_ALERT = re.compile(r"暂停申购|暂停办理|暂停.*投资|终止基金合同|清算")


def check_filing(code: str, rows: list | None, day: str) -> dict:
    """Bind locally read terms to a live, ordered and code-bound first page."""
    rule = REVIEWED.get(code)
    if not rows:
        return {"gap": "最新公告未核到，只能列销售页读数。", "hold": True}
    events = [i for i in rows if _CHANGE.search(i["title"]) and not _FEE_ONLY.search(i["title"])]
    out = {"latest": events[0]} if events else {}
    if rule:
        url = f"https://pdf.dfcfw.com/pdf/H2_{rule.filing}_1.pdf"
        current = next((r for r in events if r["url"] == url), None)
        if (
            not current
            or day < rule.effective
            or any(r["date"] >= current["date"] and r["url"] != url for r in events)
        ):
            return {
                **out,
                "gap": "限额公告有变化、未到生效日或缺页，原额度已停用，须核对原文。",
                "hold": True,
            }
        return {
            **out,
            "effective": rule.effective,
            "scope": rule.scope,
            "direct": rule.direct,
            "agency": rule.agency,
        }
    if events:
        latest = events[0]
        age = (date.fromisoformat(day) - date.fromisoformat(latest["date"])).days
        if age <= 7 or _ALERT.search(latest["title"]):
            return {
                **out,
                "gap": "有待核对的交易公告，需确认适用份额、生效日和渠道。",
                "hold": True,
            }
    return out


def company_quote(code: str, report: dict, product: dict | None):
    """Reconcile a manager page with a checked filing, without inferring actual discounts."""
    direct = report.get("direct")
    if not product and direct is None:
        return None
    quote = dict(
        product
        or {
            "code": code,
            "channel": "基金公司直销",
            "cap_yuan": None,
            "unlimited": False,
            "state": "unknown",
            "minimum_yuan": None,
            "dca": None,
            "dca_minimum_yuan": None,
            "fees": {},
        }
    )
    quote["warnings"] = list(quote.get("warnings", ()))
    if direct is None:
        return quote
    if (
        (quote["cap_yuan"] is not None and quote["cap_yuan"] != direct)
        or (quote["state"] == "suspended" and direct > 0)
        or (quote["state"] in ("open", "limited") and direct == 0)
    ):
        quote.update(state="unknown", cap_yuan=None, conflict=True)
        quote["warnings"].append("官网与公告不一致，暂不判定可申购金额。")
        return quote
    quote.update(state="limited" if direct else "suspended", cap_yuan=direct or None)
    if direct == 0:
        quote["dca"] = False
    elif code in {"021778", "270042", "006479"}:
        quote["dca"] = True  # GF's notice explicitly restores recurring purchases.
    return quote
