"""Read-only medium-term context from local public releases.

Use the cache at an actual observation time, not a retrospective as-of query
on today's cache. The dated publication review is separately opt-in. No
account, live approval, notification, external request or scheduler.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from lei_signal.market_context import china_industry as industry
from lei_signal.market_context import china_release as pub
from lei_signal.market_context import weekly_participation
from lei_signal.market_context.china_companies import periods, report_roster
from lei_signal.market_context.forecast_archive import forecasts_as_of
from lei_signal.market_context.observation_sessions import MarketClock

from .earnings_drivers import bounds, groups, published, same_period

FAILURES = (ValueError, OSError, LookupError, TypeError, ArithmeticError, AttributeError)
CN = ZoneInfo("Asia/Shanghai")


def _load(path: Path, max_size: int = 2_000_000):
    if path.is_symlink() or path.stat().st_size > max_size:
        raise ValueError("资料大小或位置待核")
    return json.loads(path.read_bytes())


def _same_roster(cache, book):
    """A newer roster must not replace the one hashed at the filing snapshot."""
    base = "cn_official_listings_daily.json"
    for path in [cache / base, *sorted(cache.glob(base + ".before-*.bak"), reverse=True)]:
        try:
            info = _load(path)
            names = report_roster(book, info["listings"], info["date"])
            if len(names) > 3500 and all(
                pub.day(v) <= pub.day(book["roster_day"]) for v in names.values()
            ):
                return names
        except FAILURES:
            continue
    raise ValueError("缺少与财报同批的上市公司名单")


def participation(cache: Path, now: datetime, market: str) -> tuple[dict, list[str] | None]:
    """Unknown moving averages and omitted symbols cannot be silently treated as flat."""
    if market not in {"cn", "us"}:
        raise ValueError("市场信息不全")
    c = market == "cn"
    path = "a_share_ma_breadth_history.json" if c else "sp500_ma_breadth_history.json"
    records = _load(cache / path, 12_000_000)
    clock = MarketClock(market.upper(), now)
    tail = records[-21:]
    dates = [r["date"] for r in tail]
    end = dates[-1]
    if end not in clock.complete[-2:] or dates != sorted(set(dates)):
        raise ValueError("等待可核对的正式收盘")
    row = tail[-1]
    sample = row["sample_counts"]
    n = sample["universe_count"]
    if (c and not 3500 < n < 15000) or (not c and not 400 < n < 600):
        raise ValueError("样本数量异常")
    levels = {}
    for k in ("20", "50", "200"):
        eligible = sample["eligible"][k]
        above = sample["above"][k]
        value = row["ma" + k + "_pct" if c else "breadth_" + k]
        if eligible <= 0 or not math.isclose(value, above / eligible * 100, abs_tol=0.0001):
            raise ValueError("上涨家数与百分比不符")
        levels[k] = {
            "n": eligible,
            "above": above,
            "pct": value,
            "all_possible_pct": bounds(n, eligible, above, 0),
        }
        if not c:
            levels[k]["without_any_two_pct"] = bounds(n, eligible, above, 2)
    observed = weekly_participation.read_sample(cache, market, row, now, names=True)
    result = dict(
        date=end,
        latest_completed=clock.latest,
        count=n,
        by_window=levels,
        close_bound=bool(observed),
        one_session_behind=end != clock.latest,
    )
    return result, observed["members"] if observed else None


def _change(cache, now, frame, names, when):
    """Descriptive, unadjusted endpoints only. Missing prices never count as non-risers."""
    rows = _load(cache / "a_share_ma_breadth_history.json", 12_000_000)
    dates = [r["date"] for r in rows[-21:]]
    days = MarketClock("CN", now).complete
    pos = days.index(when)
    if len(dates) != 21 or dates != days[pos - 20 : pos + 1]:
        raise ValueError("二十日正式收盘日期不齐")
    close = industry._closes(cache, rows[-1], dates, now).reindex(frame.index)
    start = frame.index.map(names)
    valid = (start <= dates[0]) & frame.announced.le(dates[-1]) & frame.updated.le(dates[-1])
    change = (close["last"] / close["prior20"] - 1).where(valid)
    return change, dates[0]


def filings(cache: Path, now: datetime, china: dict | None, members: list[str] | None) -> dict:
    """Use the most recent fully due quarter. A delayed refresh is always disclosed."""
    packet = pub.read(cache, "industry", now)
    checked = pub.local(datetime.fromisoformat(packet["read_at"]))
    book = packet["value"]
    if (
        book["date"] != periods(now.astimezone(CN).date())[0]
        or book["url"] != pub.FILINGS + book["date"].replace("-", "") + "/yjbb.html"
        or pub.day(book["roster_day"]) > checked.date()
    ):
        raise ValueError("财报所属期或来源待核")
    names = _same_roster(cache, book)
    frame = industry._rows(book, names, checked)
    frame["change20"] = float("nan")
    result = {
        "period": book["date"],
        "received": packet["read_at"],
        "roster": book["roster_day"],
        "filings": len(frame),
        "universe": len(names),
        "source": book["url"],
        "refresh_ok": None,
        "price_date": None,
        "members_date": None,
        "first_notice": frame.announced.min(),
        "last_updated": frame.updated.max(),
    }
    try:
        health = pub.read(cache, "health", now)["value"]["items"]["industry"]
        if datetime.fromisoformat(health["checked"]) >= checked:
            result["refresh_ok"] = health["ok"] is True
    except FAILURES:
        pass
    if china and china["close_bound"] and china["date"] >= book["roster_day"]:
        if members is not None:
            result["members_date"] = china["date"]
            result["members_with_filing"] = int(frame.index.isin(members).sum())
        try:
            change, start = _change(cache, now, frame, names, china["date"])
            frame["change20"] = change
            result.update(price_start=start, price_date=china["date"])
        except FAILURES:
            pass
    else:
        members = None
    result["groups"] = groups(frame, members)
    try:
        other = industry._previous(cache, book["date"], frame)
        if other:
            stable = frame.loc[~frame.index.isin(other.pop("unstable"))]
            result["crosscheck"] = {
                **other,
                "retained": len(stable),
                "groups": groups(stable, members),
            }
    except FAILURES:
        pass
    try:
        result["same_period"] = same_period(
            cache.parent / "strategy_lab_bars/hist_q_reports",
            book["date"],
            str(now.astimezone(CN).date()),
            frame,
            names,
            members,
        )
    except FAILURES:
        result["same_period"] = None
    return result


def valuation(cache: Path, now: datetime) -> dict:
    data = _load(cache / "erp_cn_reference_live.json")
    path = "https://baifenwei.com/indicator/equity-bond-spread/hs300/"
    rows = data["points"]
    end = data["asOf"]
    at = pub.local(datetime.fromisoformat(data["updatedAt"]))
    stamp = pub.day(end)
    if (
        data["id"] != "erp-cn-3y-reference"
        or data["sourceUrl"] != path
        or data["overlapAnchors"] < 12
        or data["historicalOnly"] is not False
        or rows[-1]["date"] != end
        or data["dailySuccessors"][-1] != rows[-1]
        or at > now
        or end not in MarketClock("CN", now).complete[-2:]
        or at.date() < stamp
        or (at.date() == stamp and at.hour < 15)
    ):
        raise ValueError("估值来源或日期待核对")
    try:
        start = stamp.replace(year=stamp.year - 10)
    except ValueError:  # Feb 29
        start = date(stamp.year - 10, 2, 28)
    sample = [r for r in rows if pub.day(r["date"]) > start]
    dates = [r["date"] for r in sample]
    if (
        len(sample) < 480
        or dates != sorted(set(dates))
        or dates[-1] != end
        or any(
            not math.isfinite(r["value"]) or not math.isfinite(r["close"]) or r["close"] <= 0
            for r in sample
        )
    ):
        raise ValueError("估值资料缺数")
    value = sample[-1]["value"]
    n = sum(r["value"] <= value for r in sample)
    return dict(
        date=end,
        start=dates[0],
        spread_pp=value,
        n=len(sample),
        less_or_equal=n,
        rank_pct=round(n * 100 / len(sample), 3),
        source=path,
    )


def real_yields(cache: Path, now: datetime) -> dict:
    # Some installations have no independently verified Treasury reader.
    # Its absence should suppress this series only, never the filing review.
    from importlib import import_module

    try:
        treasury_real = import_module("lei_signal.market_context.treasury_real")
    except ImportError as exc:
        raise ValueError("没有可核对的财政部利率原表") from exc
    data, span = treasury_real.background(cache / "macro_context", now)
    last, prev = span["latest"], span["previous20"]
    if (
        not 0
        <= (now.astimezone(ZoneInfo("America/New_York")).date() - date.fromisoformat(last)).days
        <= 6
    ):
        raise ValueError("美国实际利率待更新")
    return {
        **span,
        "value": data["values"][last],
        "prev": data["values"][prev],
        "source": data["url"],
        "compared_through": data["compared_through"],
    }


def forecast_notes(book, now: datetime) -> dict:
    if datetime.fromisoformat(book["as_of"]) > now:
        raise ValueError("预期记录晚于本次查看时间")
    rows = []
    for e in book["events"]:
        if (
            not (
                datetime.fromisoformat(e["first_seen"])
                <= datetime.fromisoformat(e["last_seen"])
                <= now
                < datetime.fromisoformat(e["scheduled"])
            )
            or e["elapsed"]
        ):
            raise ValueError("预期或预定时间待核对")
        if "制造业采购经理指数" in e["title"] or e["title"] in (
            "Manufacturing PMI",
            "ISM Manufacturing PMI",
        ):
            rows.append(
                {
                    k: e[k]
                    for k in (
                        "title",
                        "source",
                        "scheduled",
                        "first_seen",
                        "last_seen",
                        "forecast",
                        "previous",
                        "check_schedule",
                        "last_export_includes",
                    )
                }
            )
    return dict(n=len(book["events"]), rows=rows, stale=book["weekly_stale"], as_of=book["as_of"])


def read_context(cache: Path, now: datetime, *, book=None, example=False) -> dict:
    if now.utcoffset() is None:
        raise ValueError("需要注明时区")
    out: dict = {"at": now.isoformat(), "missing": [], "research_only": True}
    names = {}
    for region in ("cn", "us"):
        try:
            out[region], names[region] = participation(cache, now, region)
        except FAILURES:
            out["missing"].append(region)
    for key, get in [
        ("filings", lambda: filings(cache, now, out.get("cn"), names.get("cn"))),
        ("valuation", lambda: valuation(cache, now)),
        ("real", lambda: real_yields(cache, now)),
        (
            "forecasts",
            lambda: forecast_notes(
                book
                if book is not None
                else forecasts_as_of(now, root=cache.parent / "forecast-history", audit=True),
                now,
            ),
        ),
    ]:
        try:
            out[key] = get()
        except (*FAILURES, sqlite3.Error):
            out["missing"].append(key)
    if example:
        out["dated"] = published(now)
    return out


def _dated(edition: dict) -> list[str]:
    cn, us = edition["cn"], edition["us"]
    z = cn["industrial"][-1]
    annual, quarter = us["annual"], us["quarter"]
    residual = z["other_than_both_pp"]
    return [
        f"固定案例，核对日{edition['checked_at'][:10]}。下列原文没有自动更新。",
        f"国内2026年前十个月工业利润增长{z['total_growth_pct']}%。"
        f"电子、有色采矿和冶炼加工以外的行业，对整体贡献约{residual}个百分点。"
        "这是它们对整体的贡献，不能当成这些行业自身的增速。",
        f"美国{annual['year']}年标普500预计盈利增长{annual['total_growth_pct']}%，"
        f"去掉七大科技公司仍有{annual['ex_seven_growth_pct']}%，"
        f"单独改为去掉英伟达和美光，剩{annual['ex_nvda_mu_growth_pct']}%。",
        f"美国2026年第四季度盈利估算从9月底到12月18日这版合计增加"
        f"{quarter['changes']['total'] * 10:.0f}亿美元，"
        f"扣掉信息技术与能源后合计减少{-quarter['changes']['other'] * 10:.0f}亿美元。"
        "已公布的业绩也会影响这份估算。",
        f"美国按未来一年盈利预测计算的市盈率{quarter['forward_pe'][1]}倍，"
        f"低于十年均值{quarter['mean_pe_10y']}倍。若股价不动，"
        f"预测盈利下调{-us['fixed_price_eps_to_10y_pct']:.1f}%会抹去差距。这只是情景计算。",
        "先看国内其他行业对增长的贡献能否增加，再看美国两家公司以外的盈利预测能否保持。",
        z["analysis"],
        annual["release"],
        quarter["release"],
    ]


def _earnings_notes(x: dict) -> list[str]:
    rows = [f"截至{x['period']}的累计财报，{x['received'][:10]}收到。"]
    if x["refresh_ok"] is not True:
        rows.append("最近一次更新未核实，使用上次保留的财报。")
    if x["members_date"]:
        rows.append(f"沪深300按{x['members_date']}名单回看，每家公司只计一次。")
    if not x.get("same_period"):
        rows.append("缺同一批企业去年同期的数字，无法区分经营改善与季节影响。")
        return rows
    rows.append("同一批沪深公司逐年比较，增收增利且每股收益为正，再核对经营现金。")
    for label in ("沪深300非金融中除电子外", "半导体", "公用事业"):
        samples = x["same_period"]
        row = samples["matched"].get(label)
        if not row or not row["n"]:
            continue
        first, last = sorted(row["periods"])
        a, b = row["periods"][first], row["periods"][last]
        rows.append(
            f"{label}，可比{row['n']}家。从{first}到{last}，"
            f"前三项都符合的从{a['positive_eps']}家到{b['positive_eps']}家，"
            f"还要求经营现金为正则从{a['cash_positive']}家到{b['cash_positive']}家。"
        )
        detail = row["endpoints"]
        if detail["same"]:
            rows.append(
                f"两期前三项都符合的{detail['same']}家里，经营现金为正的从"
                f"{detail['cash_first']}家到{detail['cash_last']}家。"
            )
        other = samples["present_groups"][label]
        other_delta = other["gained"] - other["lost"]
        delta = row["gained"] - row["lost"]
        if delta * other_delta < 0 or (delta == 0) != (other_delta == 0):
            rows.append("计入行业分类有差异的公司，结果不同，趋势还不确定。")
        if a["positive_eps"] < b["positive_eps"] and delta <= 0:
            rows.append("盈利改善的公司增多，经营现金为正的那部分没有一起增加。")
        elif a["positive_eps"] > b["positive_eps"] and delta < 0:
            rows.append("盈利改善的公司减少，加上现金条件后仍减少。")
        if label in samples.get("three_dates", {}):
            older = samples["three_dates"][label]
            old_values = [p["cash_positive"] for p in older["periods"].values()]
            if delta * (old_values[-1] - old_values[-2]) < 0:
                rows.append("只留连续三年可比的公司，近两年家数变化反向，需看下期。")
    rows.append("经营现金为正也可能比去年少。若增收增利却没带来现金，下一期查备货和客户回款。")
    return rows


def brief(data: dict) -> str:
    lines = [f"{data['at'][:10]}查到的资料，按各自日期观察。没有仓位建议。"]
    for key, label in (("cn", "沪深北"), ("us", "标普500本机样本")):
        if key not in data:
            continue
        x = data[key]
        window = x["by_window"]
        values = "、".join(f"{window[k]['pct']:.1f}%" for k in ("20", "50", "200"))
        lines.append(f"{label}截至{x['date']}，高于20日、50日、200日均价的分别占{values}。")
        if x["one_session_behind"]:
            lines.append(f"还缺{x['latest_completed']}的完整收盘统计。")
        if not x["close_bound"]:
            lines.append("缺同批逐只股价核对，不推断哪些公司带动。")
            continue
        near = window["20"]["all_possible_pct"]
        medium = window["50"]["all_possible_pct"]
        long = window["200"]["all_possible_pct"]
        if near[0] > 50 > long[1]:
            lines.append("高于短期均价的过半，高于长期均价的仍不过半。")
        elif medium[1] < 50 < long[0]:
            lines.append("高于长期均价的过半，高于50日均价的不足一半。")
    if "filings" in data:
        lines.extend(_earnings_notes(data["filings"]))
    if "valuation" in data:
        x = data["valuation"]
        lines.append(
            f"{x['date']}沪深300按过去一年盈利算的收益率高出十年国债"
            f"{x['spread_pp']:.2f}个百分点。近十年约{x['rank_pct']:.0f}%的周度读数不高于它。"
        )
    if "real" in data:
        x = data["real"]
        lines.append(
            f"美国十年期扣除通胀后的国债收益率从{x['previous20']}的{x['prev']:.2f}%"
            f"到{x['latest']}的{x['value']:.2f}%。"
        )
    if "forecasts" in data:
        x = data["forecasts"]
        if x["stale"]:
            lines.append("公开周历待更新，只看已有记录。")
        if not x["rows"]:
            lines.append("没有收到仍在预告期内的制造业预期。")
        else:
            lines.append("下列是制造业总指数的事前预期，不能代替新订单。")
        for row in x["rows"]:
            when = datetime.fromisoformat(row["scheduled"]).astimezone(CN)
            seen = datetime.fromisoformat(row["last_seen"]).astimezone(CN)
            name = {
                "Manufacturing PMI": "中国制造业采购经理指数",
                "ISM Manufacturing PMI": "美国供应管理协会制造业采购经理指数",
            }.get(row["title"], row["title"])
            origin = "长桥" if row["source"] == "Longbridge" else "公开经济周历"
            if row["check_schedule"] or row["last_export_includes"] is False:
                lines.append(f"{origin}的{name}预告时间待核实。")
                continue
            lines.append(
                f"{origin}{seen:%Y-%m-%d}收到的{name}预期为{row['forecast']}，"
                f"前值{row['previous'] or '待核'}。预计北京时间{when:%Y-%m-%d %H:%M}公布。"
            )
    labels = {
        "cn": "国内市场",
        "us": "美国市场",
        "filings": "国内报表",
        "real": "美国实际利率",
        "valuation": "沪深300估值",
        "forecasts": "公布前预期",
    }
    for k in data["missing"]:
        lines.append(f"{labels[k]}缺少可核对的当期资料，暂不判断。")
    if data.get("dated"):
        lines.extend(_dated(data["dated"]))
    return "\n".join(lines)


def main() -> None:
    from lei_signal.api.config import cache_root

    parser = argparse.ArgumentParser(description="只读研究资料，按收到的各期数据解释")
    parser.add_argument("--example", action="store_true", help="另列已核对的固定历史案例")
    parser.add_argument("--json", action="store_true", help="查看分母和来源")
    args = parser.parse_args()
    result = read_context(Path(cache_root()), datetime.now(CN), example=args.example)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False) if args.json else brief(result))


if __name__ == "__main__":
    main()
