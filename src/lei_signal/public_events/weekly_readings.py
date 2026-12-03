"""Editorial rules and comparable readings for the existing weekly Dot."""
from __future__ import annotations

import re


EDITOR = {
    "limit": 3,
    "selection": "只推本周足以改变对中美大盘或一个重要行业判断的变化。两组原件都要审，按实际影响选零至三件，同一变化合并。来源有缺口要说明，无合适新事可以空缺。",
    "format": "标题直接写行业或市场判断。正文交代此前预期、现在有什么不同、影响谁以及大致规模，附有日期的原件与下次验证点。查不到此前预期就写未知。",
    "interests": "优先看标普500同一财季的盈利预期上调还是下调、多少行业参与；AI投入是否换来客户实际付费或使用，订单、已确认收入、在手合同和支出计划分别说明。也看足以影响市场的供需、价格、融资或政策变化。",
    "company_impact": "单厂开工、单家财报和博主走访通常只是旁证。任一家公司都可能带来行业变化：大买家改变采购或技术路线、关键供给受限、定价变化时，核实具体决定、量级及受影响的其他买家或供应商。单份原件能直接证实时即可入选；公司名气、涨跌或自己的营收增速不能替代这些证据。",
    "institutional_focus": "优先追查机构共同关注且可能改变市场判断的事。核对共识盈利修订、带时间的市场报价、原始调查或直接决议，解释机构为什么在重新估计。转发同一稿只算一条线索。证据只到预期变化时就写预期。",
    "discovery": "market_releases 是按范围整理的核对起点，逐项判断是否重要；verify_industry_impact 里的重大动作有同等入选机会。两组均非成稿。另查当周有无遗漏的行业级变化，可从集中讨论的议题追回行业原表或关键买方公告（如谷歌的已落实采购），官网补查注明出处和日期。",
    "trend_evidence": "区分本期变化和持续趋势。逐期变化要核相邻期；同比注明去年同期。单次正式政策变更可直接说明机制。指标互相矛盾就写清分歧。",
    "boundaries": "区分金额与数量、增速与水平、计划与实付、单家公司与全行业。旧资料标明发布日期，只作背景。候选不能当作新闻引用。缺事前报价时写市场计价未知。",
}


def attach_editorial_review(bundle):
    """Label public copies so a client reading only events still sees the editorial scope."""
    market, verify = [], []
    public_events = []
    for row in bundle["events"]:
        kind = row.get("evidence_type")
        aggregate = (row["source"] in {"fed", "nbs", "bls_cpi", "bls_jobs", "美国工业产出"}
                     or kind in {"官方经济数据", "机构盈利统计", "企业薪资样本"})
        if kind == "机构原始调查":
            aggregate = bool(re.search(r"\bindustry (?:revenue|sales|shipments|output|utilization)\b"
                                       r"|\bsuppliers[’']?\s+combined (?:revenue|sales|shipments)\b",
                                       row["title"], re.I))
        if aggregate:
            market.append(row["url"])
            role = "市场或行业范围的原件。只有改变当周判断才选入。"
        else:
            verify.append(row["url"])
            role = "先作旁证。若本次动作的规模和对行业其他参与者的影响可核，可按行业变化报道。"
        public_events.append({**row, "weekly_use": role})
    bundle["events"] = public_events
    bundle["weekly_editor"] = {**EDITOR, "market_releases": market, "verify_industry_impact": verify}


def direction(values, interval):
    """Describe up to two changes between consecutive, comparable observations."""
    latest = values[-3:]
    if len(latest) < 2:
        return "缺少相邻期对照"
    if len(latest) == 3:
        first, second, current = latest
        if first < second < current:
            return f"连续两个{interval}上升"
        if first > second > current:
            return f"连续两个{interval}下降"
        if first == second == current:
            return f"近三个{interval}持平"
    prior, current = latest[-2:]
    if current == prior:
        return "本期与上期持平"
    return "本期较上期上升" if current > prior else "本期较上期下降"


def with_company_readings(events, details, start, end):
    by_url = {event["url"]: event for event in events}
    for supplier in details.get("supplier_results", []):
        event = by_url.get(supplier.get("url"))
        if (not event or event.get("source") != "marvell" or event["date"] != supplier.get("published_on")
                or "note" in supplier or "prior_quarter_usd_millions" not in supplier):
            continue
        move = direction([supplier["prior_quarter_usd_millions"], supplier["value_usd_millions"]], "季度")
        by_url[event["url"]] = {**event, "fundamental_reading": {
            "conclusion": "美满电子数据中心部门收入" + move + "。", "evidence": supplier,
            "next_check": "下季看该部门收入是否延续，再核云厂实际设备支出。"}}
    capex = details.get("buyer_capex", {})
    if (capex.get("status") == "已核对申报" and start <= capex.get("filed", "") <= end
            and capex.get("quarter_history") and capex.get("url")):
        url = capex["url"]
        event = by_url.get(url, {"source": "微软", "date": capex["filed"], "title": "微软季度现金资本支出披露", "url": url})
        by_url[url] = {**event, "fundamental_reading": {
            "conclusion": "微软购置固定资产的现金支出" + capex["direction"] + "。",
            "evidence": capex, "next_check": capex["next_check"]}}
    return sorted(by_url.values(), key=lambda item: (item["date"], item["url"]), reverse=True)
