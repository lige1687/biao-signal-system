"""Collect dated public quotes. Never combine amounts across apps or fund classes."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from .otc_disclosures import check_filing, company_quote
from .otc_search import Query, eligible, matches_code, select
from .otc_sources import PublicPages, Snapshot
from .otc_terms import check_order

_SUPPORTED = ("天天基金", "好买基金", "直销", "代销")
_STATE = {
    "open": "开放申购",
    "limited": "有限额",
    "suspended": "暂停申购",
    "unknown": "开放情况未核实",
    "not_sold": "未代销",
}


def _company(name):
    return "nf" if name.startswith("南方") else "gf" if name.startswith("广发") else ""


def _brief(quote, query, period_verified, hold):
    cap, state = quote.get("cap_yuan"), quote["state"]
    if state == "not_sold":
        return "未代销"
    if hold:
        return "新公告或资料缺口待核，不判断可买金额。"
    if state == "suspended":
        if query.dca and quote["dca"] is True:
            return "普通申购暂停，另列支持定投，须核对能否新开扣款。"
        return "暂停申购" if not query.dca else "普通申购暂停，未确认可定投。"
    if query.dca and quote["dca"] is False:
        return "不支持定投"
    if quote.get("conflict"):
        return "销售页与公告冲突，不能确认可买金额。"
    if cap and not period_verified:
        return f"页面列上限{cap:g}元，累计周期未核实。"
    minimum = quote["dca_minimum_yuan" if query.dca else "minimum_yuan"]
    if minimum and cap and minimum > cap:
        return "起点已高于上限，不能按这组条件申购。"
    if state == "unknown":
        return "开放情况待核"
    if not query.amount:
        return ""
    return check_order(quote, query.amount, query.dca)


def _channel(quote, snap, query, filing, *, direct=False):
    q = {**quote, "warnings": list(quote.get("warnings", []))}
    limit = filing.get("direct" if direct else "agency")
    hold = filing.get("hold", False)
    if (
        not direct
        and limit is not None
        and q["state"] in ("limited", "open")
        and (limit == 0 or q["unlimited"] or (q["cap_yuan"] is not None and q["cap_yuan"] > limit))
    ):
        q.update(conflict=True, state="unknown", unlimited=False, cap_yuan=None)
        q["warnings"].append("销售页与公司限额冲突，按公告限制，不认定可买。")
    verified = q["channel"] == "天天基金" or bool(limit and q["cap_yuan"] == limit)
    if verified and limit:
        q["warnings"] = [w for w in q["warnings"] if not w.startswith(("限额统计周期", "该页面"))]
    if q["state"] == "not_sold":
        return {
            "channel": q["channel"],
            "status": "未代销",
            "source": snap.url,
            "checked_at": snap.at,
        }
    if hold:
        q.update(cap_yuan=None, unlimited=False, state="unknown", dca=None)
    if q["state"] == "suspended":
        q.update(cap_yuan=None, unlimited=False)
    result = {
        "channel": q["channel"],
        "status": _STATE[q["state"]],
        "daily_cap_yuan": q["cap_yuan"] if verified else None,
        "explicitly_unlimited": q["unlimited"],
        "dca_supported": q["dca"],
        "minimum_yuan": q["minimum_yuan"],
        "dca_minimum_yuan": q["dca_minimum_yuan"],
        "check": _brief(q, query, verified, hold),
        "source": snap.url,
        "checked_at": snap.at,
    }
    if q["cap_yuan"] and not verified:
        result["cap_period_unknown_yuan"] = q["cap_yuan"]
    if q.get("conflict"):
        result["conflict"] = True
    if q["warnings"]:
        result["warnings"] = q["warnings"]
    f = q["fees"]
    if rates := f.get("payment_rates"):
        result["fees_by_payment"] = rates
    if f.get("discount"):
        result["purchase_fee_offer"] = f["discount"]
    if f.get("standard") is not None:
        result["standard_purchase_fee"] = f["standard"]
    if f.get("band"):
        result["fee_band"] = f["band"]
    if direct:
        result["fee_note"] = "直销优惠未核实，不能套用代销折扣。"
    return result


def _one(code, name, query, pages, secondary):
    tt, hb, notices, manager = (pages[k] for k in ("tt", "hb", "filings", "manager"))
    name = (tt.data or {}).get("name") or name
    if not name or not eligible(name):
        return None, [f"{code} 未核到对应的人民币场外份额。"]
    if not matches_code(query, name):
        return None, [f"{code} 对应{name}，与所说基金公司或方向不符。"]
    if query.share and not re.search(
        query.share + r"(类)?$", re.sub(r"[（(][^）)]*[）)]|人民币", "", name).upper()
    ):
        return None, [f"{code} 与指定份额不一致，未套用费用或额度。"]
    report = check_filing(code, notices.data, pages["day"])
    out = {"code": code, "name": name, "channels": []}
    if report:
        out["announcement"] = {**report, "checked_at": notices.at}
    gaps = []
    if report.get("gap"):
        gaps.append(f"{code} {report['gap']}")
    if re.search(r"(?:T|Y|R|H|Z)(?:类)?(?:[（(]人民币[）)])?$", name):
        gaps.append(f"{code} 需要核对投顾、养老或其他专属购买资格。")
        report = {**report, "hold": True}
    if tt.data:
        f = tt.data["fees"]
        out["fund_fees"] = {
            **{k: v for k, v in f.items() if k != "discount"},
            "source": tt.url,
            "checked_at": tt.at,
        }
    else:
        gaps.append(f"{code} 费率表未核到。")
    if not query.channels or "直销" in query.channels:
        product = (manager.data or {}).get(code) if _company(name) == "nf" else manager.data
        direct = company_quote(code, report, product)
        if direct:
            source = manager if product else Snapshot(None, notices.at, report["latest"]["url"])
            record = _channel(direct, source, query, report, direct=True)
            if product and product.get("note") and not report.get("hold"):
                record["issuer_note"] = product["note"]
            out["channels"].append(record)
        elif "直销" in query.channels:
            gaps.append(f"{code} 直销规则未核到。")
    for label, page in (("天天基金", tt), ("好买基金", hb)):
        if query.channels and label not in query.channels and "代销" not in query.channels:
            continue
        if page.data:
            out["channels"].append(_channel(page.data, page, query, report))
        else:
            gaps.append(f"{code} {label}未核到销售条件。")
    if any(r.get("conflict") for r in out["channels"]):
        gaps.append(f"{code} 销售页和原公告冲突，未判定可买。")
    if not report.get("hold"):
        unknown = []
        for item in out["channels"]:
            if item["status"] in ("未代销", "暂停申购"):
                continue
            if (
                not item["explicitly_unlimited"]
                and item["daily_cap_yuan"] is None
                or item["status"] == "开放情况未核实"
                or query.dca
                and item["dca_supported"] is None
            ):
                unknown.append(item["channel"])
        if unknown:
            gaps.append(f"{code} {'、'.join(unknown)}的开放状态或单日额度未全部核实。")
    if any("费率" in w for w in (tt.data or {}).get("warnings", [])):
        gaps.append(f"{code} 未查到唯一适用的前端申购费率。")
    # Never expose an unverified aggregator amount as a current limit.
    if row := secondary.get(code):
        for k in ("direct", "agency"):
            if report.get(k) is not None and str(report[k] or "暂停") != row[k]:
                out["secondary_conflict"] = "第三方汇总与公告不一致，已排除汇总数字。"
    return out, gaps


def lookup(query: Query, *, reader=None) -> dict:
    reader = reader or PublicPages(refresh=query.refresh)
    result = {
        "query_date": reader.day,
        "amount_yuan": query.amount,
        "mode": "定投" if query.dca else "申购",
        "requested_channels": list(query.channels),
        "funds": [],
        "gaps": [],
    }
    if query.gap:
        result["gaps"].append(query.gap)
        return result
    other = [c for c in query.channels if c not in _SUPPORTED]
    if other:
        result["gaps"].append(
            "、".join(other) + "未接入可核实的公开报价，不能代用其他平台的额度或折扣。"
        )
    missing = Snapshot(None, "", "")
    with ThreadPoolExecutor(max_workers=6) as pool:
        directory = pool.submit(reader.read, "directory") if not query.codes else None
        compare = (
            pool.submit(reader.read, "summary")
            if not query.codes
            and re.search("纳指|纳斯达克|标普|NASDAQ|NDX|SP500|S&P500", query.subject)
            else None
        )
        names = (directory.result().data or {}) if directory else {}
        secondary = (compare.result().data or {}) if compare else {}
        codes, count, scope = select(query, names, secondary)
        result.update(match_count=count, scope=scope)
        if directory:
            result["directory"] = {
                "source": directory.result().url,
                "checked_at": directory.result().at,
            }
        if secondary:
            result["screening_only"] = {
                "source": compare.result().url,
                "checked_at": compare.result().at,
                "use": "仅帮助选择待核对象，不据此报限额。",
            }
        if not codes:
            result["gaps"].append(
                "请提供场外基金的六位份额代码或明确名称。"
                if names
                else "基金名录暂不可用，给出六位代码可以直接核对。"
            )
            return result
        if count > len(codes):
            result["gaps"].append(f"匹配{count}个份额，本次仅逐只核对{len(codes)}个，未查遍全部。")
        jobs = {}
        for code in codes:
            jobs[code] = {
                "tt": pool.submit(reader.read, "tt", code, amount=query.amount),
                "filings": pool.submit(reader.read, "filings", code),
            }
            if not query.channels or set(query.channels) & {"代销", "好买基金"}:
                jobs[code]["hb"] = pool.submit(reader.read, "hb", code, amount=query.amount)
        nf = None
        for code in codes:
            product = jobs[code]["tt"].result().data or {}
            name = product.get("name") or names.get(code, "")
            if not query.channels or "直销" in query.channels:
                if _company(name) == "nf":
                    nf = nf or pool.submit(reader.read, "nf")
                    jobs[code]["manager"] = nf
                if _company(name) == "gf":
                    jobs[code]["manager"] = pool.submit(reader.read, "gf", code)
        for code, batch in jobs.items():
            pages = {
                "hb": missing,
                "manager": missing,
                "day": reader.day,
                **{k: job.result() for k, job in batch.items()},
            }
            row, gaps = _one(code, names.get(code), query, pages, secondary)
            result["gaps"].extend(gaps)
            if row:
                result["funds"].append(row)
    result["limits"] = [
        "仅查天天基金、好买及部分基金公司公开资料。只点名某一渠道时不套用其他渠道报价。",
        "按查询时公开销售条件核对人民币场外份额。申购起点和定投起点分开，同日申请可能共用额度，不能相加。",
        "只列已核渠道。未列不等于停售，空值不代表零或不限。限额不能证明账户可买或实际扣款成功。",
        "申购费按本次金额选档，未给金额只列首档。年费单位为百分比，赎回费另看持有期。下单前重查节假日和平台确认页。",
    ]
    return result
