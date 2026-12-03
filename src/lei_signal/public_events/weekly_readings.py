"""Editorial rules and comparable readings for the existing weekly Dot."""
from __future__ import annotations


EDITOR = {
    "limit": 3,
    "selection": "挑本周改变基本面判断的原件。可以是需求、盈利、投资、融资、政策或其他重要变化，按影响取舍，不固定栏目。同一件事合为一条。",
    "format": "第一句说清谁的什么变强、变弱、分化或暂无明确方向。用同口径数字和日期解释，再说它怎样影响销量、成本、利润或政策判断，哪项下一次披露能印证或推翻它。附原件。",
    "trend_evidence": "区分本期变化和持续趋势。逐期变化要核相邻期；同比注明去年同期。单次正式政策变更可直接说明机制。指标互相矛盾就写清分歧。",
    "boundaries": "区分金额与数量、增速与水平、计划与实付、单家公司与全行业。旧资料标明发布日期，只作背景。候选不能当作新闻引用。缺事前报价时写市场计价未知。",
}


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
