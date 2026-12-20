"""Keep investigation leads and missing coverage distinct from publishable events."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import re

_COLUMNS = {
    "publisher/utility-dive-grid-news": "美国电网行业新闻",
    "publisher/isabelnet-wallst-charts": "美股图表汇编",
    "publisher/x-mike-zaccardi": "美股市场评论",
    "publisher/aws-ai-infrastructure": "亚马逊云计算公告",
}
_EXTRA = {
    # Editorial names, never interpolate a web-supplied name or failure message.
    "publisher/cn-csrc-market-policy": "证监会政策公告",
    "publisher/cn-sse-market-rules": "上交所规则",
    "publisher/cn-mofcom-export-controls": "商务部出口管制公告",
    "publisher/cn-state-council-policy": "国务院政策文件",
    "publisher/us-whitehouse-signed-laws": "美国新签署法律",
    "publisher/adp-payroll-news": "美国私营部门就业样本",
    "publisher/bea-personal-outlays": "美国消费和物价月报",
    "publisher/trendforce-chip-news": "集邦芯片行业调查",
    "publisher/blog-factset-transcript": "标普500盈利统计",
    "publisher/lseg-sp500-earnings-dashboard": "标普500每周盈利预期",
    "publisher/blog-semianalysis-fab": "芯片工厂实访",
    "publisher/culpium-tim-culpan": "亚洲供应链采访",
    "publisher/x-nick-timiraos": "美联储政策记者报道",
    "publisher/blog-tker-sam-ro": "美股利润率评论",
    "publisher/broadcom-ai-earnings": "博通芯片收入",
    "publisher/ti-fab-production": "德州仪器投产公告",
    "publisher/smic-foundry-operations": "中芯国际生产季报",
    "publisher/epoch-ai-data-center-updates": "数据中心投产进展",
    "publisher/citrini-industry-field-trips": "产业实访记录",
    "publisher/tsmc-sec-monthly-revenue": "台积电月营收",
    "publisher/doug-lewin-texas-power": "得州供电动态",
    "publisher/employ-america-policy-research": "美国就业政策研究",
    "publisher/clouded-judgement-jamin-ball": "云软件行业评论",
    "publisher/chipstrat-austin-lyons": "芯片设计与封装评论",
    "publisher/chinatalk-tech-policy": "中美科技管制评论",
    "publisher/the-overshoot-matt-klein": "美国经济数据修订评论",
    "publisher/us-hyperscaler-capex": "四家云厂商投资季报",
    "publisher/us-census-btos-ai": "美国企业人工智能使用调查",
    "publisher/ramp-ai-paid-adoption": "美国企业人工智能付费样本",
    "publisher/google-ai-infrastructure": "谷歌算力公告",
    "publisher/openai-commercial-demand": "OpenAI 需求公告",
    "publisher/anthropic-ai-infrastructure": "Anthropic 算力公告",
    "publisher/asml-sec-quarterly-results": "阿斯麦季报",
    "publisher/bis-research-bulletins": "国际清算银行研究",
    "publisher/nyfed-liberty-street": "纽约联储研究",
    "publisher/pekingnology-china-policy": "中国经济政策评论",
    "previous_issue_warning": "上次公开文件与留存版本的一致性",
    "index_warning": "历史消息清单",
    "industry": "芯片行业月报",
    "buyer_capex": "云服务商投资披露",
    "marvell_results": "迈威尔业绩原文",
    "fed_pricing": "议息前的市场报价",
    "nv": "英伟达新闻",
    "nv_sec": "英伟达监管披露",
    "fed": "美联储公告",
    "bls_jobs": "美国就业报告",
    "bls_cpi": "美国物价报告",
    "nbs": "国家统计局公告",
    "system_public_archive": "已核原件的公开资料",
    "system/us-fed-g17": "美国工业产出公告",
    "system/cn-nbs": "国内经济数据原文",
    "system/nvidia-ai-hardware": "英伟达官方博客",
    "system/tsmc-business": "台积电月报",
}
_CHIP = {
    "publisher/trendforce-chip-news",
    "publisher/blog-semianalysis-fab",
    "publisher/broadcom-ai-earnings",
    "publisher/ti-fab-production",
    "publisher/smic-foundry-operations",
    "publisher/tsmc-sec-monthly-revenue",
    "publisher/chipstrat-austin-lyons",
    "publisher/asml-sec-quarterly-results",
    "nv",
    "nv_sec",
    "industry",
    "buyer_capex",
    "marvell_results",
    "marvell",
    "system/us-fed-g17",
    "system/cn-nbs",
    "system/nvidia-ai-hardware",
    "system/tsmc-business",
}


def policy_context(event):
    """A consultation, a narrow exception or a procedure cannot establish a sector change."""
    if event.get("evidence_type") not in {"官方政策与立法", "交易所新闻发布"}:
        return ""
    title = str(event.get("title") or "")
    if re.search(
        r"征求意见|咨询文件|提请审议|拟修订|\b(?:proposed rule|request for comments)\b", title, re.I
    ):
        return "意见征集或草案，先查正式文件及生效时间"
    if re.search(r"将.{1,100}?(?:公司|企业|实体).{0,8}(?:移出|列入|纳入).{0,20}(?:名单|清单)", title):
        return "先核名单列出的主体，不能据此推断全行业限制改变"
    if re.search(r"\bzero.based regulatory budgeting\b", title, re.I):
        return "监管程序变动，尚需核实具体项目和执行日期"
    return ""


def _day(x):
    try:
        parsed = date.fromisoformat(x)
        return parsed if parsed.isoformat() == x else None
    except (ValueError, TypeError):
        return None


def _retained(bundle, key, row, start, oldest):
    """Dated links in an already checked issue do not prove continuous coverage."""
    links = {}
    try:
        checked = datetime.fromisoformat(row["checked_at"])
        if checked.utcoffset() is None:
            return ""
    except (TypeError, KeyError, ValueError):
        return ""
    for item in (bundle.get("publisher_news") or {}).get("items") or ():
        if not isinstance(item, dict) or item.get("source_id") != key.partition("/")[2]:
            continue
        day = _day(item.get("date"))
        url = item.get("url")
        if not (
            day and start <= day < oldest and row.get("feed_url")
            and row["feed_url"] == item.get("feed_url") and isinstance(url, str)
            and url.startswith("https://") and item.get("rule_id")
        ):
            continue
        try:
            seen = datetime.fromisoformat(item["first_seen_at"])
            issued = datetime.fromisoformat(item["published_at"])
            if (
                seen.utcoffset() is None or issued.utcoffset() is None
                or not issued <= seen <= checked
            ):
                continue
        except (KeyError, ValueError, TypeError):
            continue
        links[url] = day
    if links:
        return f"。另存有从{min(links.values()):%m-%d}起的{len(links)}条较早线索，仍可能漏项"
    return ""


def source_gaps(bundle, coverage, day, known, *, sector=False):
    """No feed text, URL, paths or arbitrary status strings reach the short reader."""
    labels, details, rolling = [], [], []
    checks = coverage.get("gaps") or {}
    publishers = (bundle.get("publisher_news") or {}).get("sources") or {}
    start = day - timedelta(days=6)
    for key in checks:
        if key in known or sector and key not in _CHIP:
            continue
        if key in {"marvell", "nv"}:
            subject = "迈威尔公告" if key == "marvell" else "英伟达新闻"
            row = (bundle.get("source_health") or {}).get(key) or {}
            end = _day(row.get("newest_listed"))
            if end and end < start and row.get("checked_at"):
                from .press_index import matched_listing
                if matched_listing(key, row):
                    label = f"{subject}官网与订阅均到{end:%m-%d}"
                else:
                    label = f"{subject}只到{end:%m-%d}，近七天待核"
            else:
                label = subject + "待核"
        elif key in _COLUMNS:
            row = publishers.get(key.partition("/")[2]) or {}
            oldest, newest = _day(row.get("oldest_listed")), _day(row.get("latest_listed"))
            if (
                row.get("status") == "partial"
                and row.get("invalid") == 0
                and oldest
                and newest
                and start < oldest <= newest <= day
            ):
                rolling.append(_COLUMNS[key])
                note = _retained(bundle, key, row, start, oldest)
                details.append(f"{_COLUMNS[key]}当前列表最早只到{oldest:%m-%d}" + (note or "，较早内容待核"))
                continue
            label = _COLUMNS[key] + "本周资料待核"
        elif key in _EXTRA:
            label = _EXTRA[key] + "待核"
        elif key.startswith(("http://", "https://")):
            label = "部分公告的原文数字待核"
        else:
            label = "另有公开来源未核齐"
        if label not in labels:
            labels.append(label)
            details.append(label)
    if rolling:
        labels.append("、".join(rolling) + "未覆盖整周")
    return labels, details
