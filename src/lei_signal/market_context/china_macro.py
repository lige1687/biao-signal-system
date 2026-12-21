"""Explain China activity, monetary decisions, actual funding and loan transmission separately."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

import pandas as pd

from . import china_release as pub
from .observation_sessions import MarketClock
from .review_backdrop import _credit, _publication
from .review_evidence import _orders
from .review_inputs import ERRORS

FRAMEWORK = pub.PBC + "125469/2026103016375865177/index.html"
REPORT = (
    "https://jrj.sh.gov.cn/cmsres/36/363c21a847494552bc89c94d6139f61a/"
    "6f5f6281676a2dba5f9addf96a8249f4.pdf#page=21"
)
REFERENCE = "https://www.chinamoney.com.cn/chinese/bklpr/"
BOND = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more"
REPO = "https://www.chinamoney.com.cn/chinese/bkfrr/"
OECD = "https://data-explorer.oecd.org/s/da"
TOPICS = {
    "operations": "央行隔夜逆回购操作",
    "rates": "贷款市场报价利率",
    "economy": "工业、消费和投资",
    "prices": "物价",
    "orders": "制造业新订单",
    "credit": "社会融资和实体贷款",
    "budget": "财政收支",
    "repo": "银行隔夜回购定盘利率",
    "bonds": "企业债和国债的同期报价",
}


def _operation_due(now):
    today = now.date()
    try:
        market = MarketClock("CN", now)
        days = [
            pub.day(t) for t in market.days if t < str(today) or t == str(today) and now.hour >= 10
        ]
        if days:
            return max(days)
    except ValueError:
        pass
    day = today if now.hour >= 10 else today - timedelta(days=1)
    while day.weekday() > 4:
        day -= timedelta(days=1)
    return day


def _check_release(key, row, now):
    today = now.date()
    stamp = pub.day(row["date"])
    if stamp > today:
        raise ValueError("尚未到公布日")
    if key == "rates":
        if row["url"] != pub.LPR_PAGE or len(row["rows"]) < 2:
            raise ValueError("贷款期限待核")
        a, b = row["rows"][:2]
        if (
            a["date"] != row["date"]
            or pub.month_move(stamp, -1) != pub.day(b["date"]).replace(day=1)
            or now < datetime.combine(stamp, time(9), tzinfo=pub.SH)
            or not pub.quote_current(stamp, now)
        ):
            raise ValueError("贷款报价待发布")
        for v in (a, b):
            for col in ("one", "five"):
                pub.number(v[col], 0, 30)
    elif key == "operations":
        match = pub.PBC_RE.fullmatch(row["url"])
        if (
            not match
            or match[1] != stamp.strftime("%Y%m%d")
            or stamp < date(2026, 11, 2)
            or stamp < _operation_due(now)
            or (stamp == today and now.hour < 8)
        ):
            raise ValueError("隔夜操作日期待核")
        pub.number(row["rate"], 0, 30)
        if row.get("previous"):
            previous = row["previous"]
            link = pub.PBC_RE.fullmatch(previous["url"])
            prior = pub.day(previous["date"])
            if prior >= stamp or not link or link[1] != prior.strftime("%Y%m%d"):
                raise ValueError("对照公告日期不符")
            pub.number(previous["rate"], 0, 30)
    else:
        for name in [
            "url",
            *(["factory_url"] if key == "prices" else ["retail_url", "investment_url"]),
        ]:
            article = pub.FILE_RE.fullmatch(row[name])
            if not article or article[2] != stamp.strftime("%Y%m%d"):
                raise ValueError("统计公告日期或来源错误")
        period = pub.day(row["period"] + "-01")
        if pub.month_move(period, 1) != stamp.replace(day=1):
            raise ValueError("统计月不符")
        next_month = pub.month_move(period, 2)
        due = next_month.replace(day=13 if key == "prices" else 22)
        if today >= due and not (
            key == "economy"
            and period.month == 12
            and today < pub.month_move(period, 3).replace(day=20)
        ):
            raise ValueError("上次经济资料过期")
        for name in ("cpi", "ppi") if key == "prices" else ("industry", "retail", "investment"):
            pub.number(row[name], -100, 100)
    return row


def _loans(cache, now):
    result = _credit(cache, now, "")
    if not re.fullmatch(
        r"https://www\.pbc\.gov\.cn/diaochatongjisi/\d+/\d+/\d+/index\.html", result["url"]
    ):
        raise ValueError("央行来源不符")
    _, facts, items, _ = _publication(cache, "s-pbc-nbs-official", "www.pbc.gov.cn", now.date(), 48)
    p = pd.Period(facts["period"], freq="M")
    if now.date() >= (p + 2).start_time.date().replace(day=20):
        raise ValueError("需核对新一期信贷")
    for name, k in (("社会融资规模存量", "total"), ("对实体经济发放的人民币贷款余额", "loan")):
        result[k] = items[name]["value"]
        result[k + "_prior"] = items[name]["previous"]
    return result


def _budget(cache, now):
    stamp, f, m, url = _publication(cache, "cn-budget-monthly", "gks.mof.gov.cn", now.date(), 50)
    if not re.fullmatch(r"https://gks\.mof\.gov\.cn/tongjishuju/\d+/t\d+_\d+\.htm", url):
        raise ValueError("财政部资料来源待核")
    p = pd.Period(f["period"], freq="M")
    if p + 1 != pd.Period(stamp, freq="M"):
        raise ValueError("财政统计月待核")
    v = dict(date=str(stamp), period=str(p), url=url)
    for k, title in (
        ("income", "全国一般公共预算收入"),
        ("outlay", "全国一般公共预算支出"),
        ("land", "国有土地使用权出让收入"),
    ):
        r = m[title]
        if r["unit"] != "%" or r["basis"] != "年初至该月累计金额比上年同期":
            raise ValueError("财政基期有变化")
        v[k] = pub.number(r["value"], -100, 500)
        v["prior_" + k] = pub.number(r["previous"], -100, 500)
    return v


def _repo(cache, now):
    p = cache / "macro_context"
    doc = pub.json.loads((p / "cn_repo.json").read_bytes())
    latest = pub.day(doc["latest_date"])
    stamp = pub.local(datetime.fromisoformat(doc["fetched_at"]))
    if (
        stamp > now
        or not latest <= stamp.date()
        or doc["status"] != "ok"
        or doc["unit"] != "percent"
        or doc["source_url"] != "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/FrrHis"
        or latest < _operation_due(now.replace(hour=8) if now.hour < 14 else now)
    ):
        raise ValueError("银行资金定盘资料待更新")
    s = pd.read_parquet(p / "cn_interbank_repo.parquet")
    if (
        not s.index.is_unique
        or not s.index.is_monotonic_increasing
        or s.index[-1].date() != latest
        or abs(s.iloc[-1].FDR007 - doc["metrics"]["fdr007_pct"]) > 1e-5
    ):
        raise ValueError("银行资金定盘日期待核")
    return {
        "date": str(latest),
        "overnight": pub.number(s.iloc[-1].FDR001, 0, 100),
        "weekly": pub.number(s.iloc[-1].FDR007, 0, 100),
        "url": REPO,
    }


def _bond(cache, now):
    from .cycle_archive import _rates

    p = cache / "cn_macro_credit_liquidity/cn_bond_credit_spread.parquet"
    frame = pd.read_parquet(p, columns=["gov_3y", "mtn_aaa_3y"]).dropna()
    frame.columns = ["gov", "corp"]
    z = _rates(frame, now.date())
    if (now.date() - pub.day(z["quote"])).days > 7:
        raise ValueError("债券报价已超过一周")
    return {**z, "url": BOND}


def read_inputs(cache, now, ctx=None, *, policy_only=False):
    now = pub.local(now)
    values = {}
    issues = []
    sources = {}
    dates = {}
    try:
        health = pub.read(cache, "health", now)["value"]["items"]
    except ERRORS:
        health = {}

    def load(name, fn):
        try:
            item = fn()
            if not item:
                raise ValueError("没有有效资料")
            if name in health and not health[name]["ok"]:
                raise ValueError("最近一轮未核实")
            when = (
                item.get("date") or item.get("month") or item.get("published") or item.get("quote")
            )
            if name in {"orders", "credit"}:
                ref = item["month"] if name == "orders" else item["as_of"]
                if pd.Period(now.date(), "M") - 2 > pd.Period(ref, "M"):
                    raise ValueError("统计月份过早")
                if (
                    name == "orders"
                    and pd.Period(ref, "M") < pd.Period(now.date(), "M") - 1
                    and now.day > 3
                ):
                    raise ValueError("制造业调查等待更新")
            dates[TOPICS[name]] = when
            values[name] = item
            if item.get("url"):
                sources[TOPICS[name]] = item["url"]
        except ERRORS:
            issues.append(f"{TOPICS[name]}未核到本期，暂不沿用旧判断。")

    def verified(k):
        record = pub.read(cache, k, now)
        if (
            pub.day(record["value"]["date"])
            > pub.local(datetime.fromisoformat(record["read_at"])).date()
        ):
            raise ValueError("公告日迟于接收日")
        stamp = pub.local(datetime.fromisoformat(record["read_at"]))
        if k == "rates" and stamp.date() == pub.day(record["value"]["date"]) and stamp.hour < 9:
            raise ValueError("采集时尚未发布")
        return _check_release(k, record["value"], now)

    for key in (
        ("operations", "rates") if policy_only else ("operations", "rates", "economy", "prices")
    ):
        load(key, lambda k=key: verified(k))
    load("credit", lambda: _loans(cache, now))
    load("repo", lambda: _repo(cache, now))
    load("bonds", lambda: _bond(cache, now))
    if not policy_only:
        load(
            "orders",
            lambda: (
                ctx.get("orders") if ctx is not None and "orders" in ctx else _orders(cache, now)
            ),
        )
        load("budget", lambda: _budget(cache, now))
    if "economy" in values:
        sources["社会消费品零售"] = values["economy"]["retail_url"]
        sources["固定资产投资"] = values["economy"]["investment_url"]
    if "prices" in values:
        sources["工业出厂价格"] = values["prices"]["factory_url"]
    if "orders" in values:
        sources["国家统计局制造业调查目录"] = pub.NBS
    if now.date() >= date(2026, 11, 2):
        sources.update(
            {
                "央行操作机制变化": FRAMEWORK,
                "央行第三季度报告": REPORT,
                "贷款报价发布时间": REFERENCE,
            }
        )
    return {
        "values": values,
        "sources": sources,
        "dates": dates,
        "issues": issues,
        "date": str(now.date()),
    }


def _delta(current, old):
    n = round(current - old, 5)
    return ("上调" if n > 0 else "下调") + f"{abs(n):.2f}个百分点" if n else "不变"


def policy(inputs):
    x = inputs["values"]
    op = x.get("operations")
    rate = x.get("rates")
    credit = x.get("credit")
    result = {}
    if op:
        prev = op.get("previous")
        prior = prev["rate"] if prev else 1.25
        reference = prev["date"] if prev else "2026年11月2日改用隔夜操作时"
        move = _delta(op["rate"], prior)
        result["央行实际操作"] = (
            f"{op['date']}隔夜逆回购利率{op['rate']:.2f}%，与{reference}相比{move}。"
            + (
                f"当日投放{op['amount']:g}亿元，未减去到期金额，不能据此认定净投放。"
                if op.get("amount")
                else ""
            )
        )
    if rate:
        a, b = rate["rows"][:2]
        result["银行贷款报价"] = (
            f"{a['date']}公布，1年期{a['one']:.2f}%，5年期以上{a['five']:.2f}%。"
            f"与{b['date']}相比，1年期{_delta(a['one'], b['one'])}，"
            f"5年期以上{_delta(a['five'], b['five'])}。"
            "这两项是贷款定价参考，不能直接代替实际放款利率。"
        )
    if credit:
        result["贷款有没有跟上"] = credit["text"]
    if repo := x.get("repo"):
        gap = ""
        if op and repo["date"] == op["date"]:
            v = round((repo["overnight"] - op["rate"]) * 100)
            gap = (
                f"同期限比央行操作利率{'高' if v > 0 else '低'}{abs(v) / 100:.2f}个百分点。"
                if v
                else "与央行操作利率相同。"
            )
        result["银行之间借钱"] = (
            f"{repo['date']}银行间隔夜回购定盘利率{repo['overnight']:.2f}%，{gap}"
            f"7天为{repo['weekly']:.2f}%。这是市场利率，两者变动都不能单独证明央行调息。"
        )
    if bonds := x.get("bonds"):
        v = bonds["ds"]
        result["企业融资"] = (
            f"{bonds['prev_quote']}至{bonds['quote']}，3年期高等级企业票据收益率从"
            f"{bonds['prev_corp']:.2f}%到{bonds['corp']:.2f}%，同期国债从{bonds['prev_gov']:.2f}%到"
            f"{bonds['gov']:.2f}%。两者差额"
            + (f"{'增加' if v > 0 else '减少'}{abs(v):.2f}个百分点。" if v else "不变。")
            + (
                "主要是国债利率变化，不能解读成企业借款普遍变贵。"
                if abs(bonds["dg"]) > abs(bonds["dc"])
                else "只反映债券融资。"
            )
        )
    compare = []
    if op:
        basis = op.get("previous", {}).get("rate", 1.25)
        scope = "较上份已核公告" if op.get("previous") else "较2026年11月2日"
        # The quotation can arrive while the latest operation still belongs to Friday.
        if op["date"] < inputs.get("date", op["date"]):
            compare.append(f"央行隔夜操作只核到{op['date']}，当日利率{op['rate']:.2f}%")
        else:
            compare.append(f"{op['date']}央行隔夜操作利率" + scope + _delta(op["rate"], basis))
    if rate:
        if a["one"] == b["one"] and a["five"] == b["five"]:
            compare.append(f"{a['date']}两档贷款报价较上次都不变")
        else:
            compare.append(
                f"{a['date']}贷款报价较上次，1年期{_delta(a['one'], b['one'])}，"
                f"5年期以上{_delta(a['five'], b['five'])}"
            )
    title = "。".join(compare) + "。" if compare else "本期政策操作与贷款报价未核实，不能判断调息。"
    if not rate and op:
        title += "本期贷款报价未核实，不判断银行是否调整。"
    if not op and rate:
        title += "央行最新操作未核实，不判断央行是否调息。"
    if credit:
        if credit["loan"] < credit["loan_prior"]:
            title += (
                "实体贷款余额仍在增长，但增速回落，融资需求普遍回暖还缺证据。"
                if credit["loan"] > 0
                else "实体贷款增速回落，融资仍弱。"
            )
        elif credit["loan"] > credit["loan_prior"]:
            title += "实体贷款增速回升，再看订单是否改善。"
        else:
            title += "实体贷款增速持平，暂未见加速。"
    if op:
        result["政策口径"] = (
            "央行2026年第三季度报告称政策适度宽松。2026年11月2日起以隔夜固定利率操作为主，7天操作改为利率招标。政策方向和本次是否调息分开看。"
        )
    return {"判断": title, **result}


def demand(inputs):
    x = inputs["values"]
    current = x.get("economy")
    orders = x.get("orders")
    results = {}
    if current:
        data = current
        period = data["period"]
        sales = data["retail"]
        when = period[:4] + "年1至2月" if current["two_months"] else period
        results["生产和消费"] = (
            f"{data['date']}公布。{when}规模以上工业增加值同比{data['industry']:+.1f}%，"
            f"社会消费品零售总额同比{sales:+.1f}%。零售是名义金额，工业按可比价格计算。"
            f"年初至{period}，固定资产投资同比{data['investment']:+.1f}%，不含农户。"
        )
    if orders:
        n = orders["orders"]
        state = "扩张" if n > 50 else "收缩" if n < 50 else "持平"
        results["新增订单"] = (
            f"{orders['month']}制造业新订单{n:.1f}，50为分界，较上月{state}。"
            f"产成品库存指数{orders['inventory']:.1f}。两者都是企业调查，不能当作实际订单金额。"
        )
    if current and orders and orders["month"] == period:
        if n < 50 and data["investment"] < 0 and data["industry"] > 0:
            title = "工业仍在增长，新增订单收缩，投资下降。需求尚未普遍回暖。"
        elif n > 50 and data["investment"] > 0 and sales > 0 and data["industry"] > 0:
            title = "订单、工业、消费和投资同步改善，再看实际放款和公司盈利。"
        elif n < 50 and sales < 0:
            title = "新增订单与零售同时偏弱，需求承压。"
        else:
            title = "生产、消费、投资和新订单未给出一致的复苏信号，先看新订单能否持续扩张。"
    elif orders:
        title = (
            "新订单先显示扩张，等同月消费和投资确认。"
            if n > 50
            else "订单尚未扩张，等同月消费和投资确认。"
        )
    elif current:
        title = "工业、消费和投资已有数据，新订单待核，暂不判断需求方向。"
    else:
        title = "经济资料待核，暂停需求判断。"
    if data_price := x.get("prices"):
        results["物价"] = (
            f"{data_price['date']}公布。{data_price['period']}居民消费价格同比{data_price['cpi']:+.1f}%，"
            f"工业生产者出厂价格同比{data_price['ppi']:+.1f}%。两者覆盖商品不同，不能相减当作利润变化。"
        )
    if budget := x.get("budget"):
        results["财政"] = (
            f"{budget['date']}公布，年初至{budget['period']}，全国一般公共预算收入同比"
            f"{budget['income']:+.1f}%，支出{budget['outlay']:+.1f}%，土地出让收入{budget['land']:+.1f}%。"
            "只反映已公布的财政收支，未覆盖全部政策支持。"
        )
    return {"判断": title, **results}


def watch(inputs):
    x = inputs["values"]
    items = []
    if o := x.get("orders"):
        items.append(
            "制造业新订单回到50以上，再看零售和投资能否一起改善。"
            if o["orders"] <= 50
            else "新订单再保持一个月扩张，并核对零售和投资是否跟上。"
        )
    else:
        items.append("先核实最新制造业新订单，再对照消费和投资。")
    if r := x.get("credit"):
        items.append(
            f"下一期实体贷款余额同比增速若高于{r['loan']:.1f}%，再核对企业与居民贷款结构。"
        )
    else:
        items.append("等央行公布社会融资和实体贷款，先分清贷款与债券。")
    if v := x.get("rates"):
        d = pub.month_move(pub.day(v["date"]), 1).replace(day=20)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        items.append(f"从{d}上午9点起核对新一期贷款报价，遇节假日顺延。另看央行隔夜利率。")
    else:
        items.append("等待已到期的贷款报价原表，不能把缺数看作利率不变。")
    return items
