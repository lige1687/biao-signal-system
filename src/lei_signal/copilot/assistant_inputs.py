"""Reject conflicts before choosing an assistant action or looking up any data."""

from __future__ import annotations

import argparse
import json
import sys


class _Selected(argparse.Namespace):
    # Do not add parser metadata to vars(args). Existing readers compare command defaults.
    __slots__ = ("supplied",)


# Explicit scope matters even if the supplied option equals a different reader's
# default. In particular, an ignored symbol can turn a one-fund lookup into a portfolio read.
_SELECTORS = {
    "health": "",
    "market-facts": "market metric",
    "assistant-tools": "question query",
    "capabilities": "query",
    "industry-facts": "query",
    "semiconductor-brief": "market",
    "overview": "query",
    "storage": "",
    "portfolio": "code",
    "watchlist": "",
    "fundamentals": "section market",
    "news": "code digest",
    "plans": "code",
    "trades": "code",
    "factors": "",
    "research-search": "research-scope query",
    "research-report": "name outline heading heading-line",
    "investigate": "query",
    "research-releases": "query surface id version status-only",
    "watch-research": "link id version question query",
    "watched-research": "link id version query",
    "latest-brief": "slot",
    "daily-review": "slot",
    "opportunities": "saved-review generate preparation-id run-id intent symbol code wait-seconds",
    "brief": "run-id symbol holding-id",
    "decision-brief": "question compare-records",
    "start-review": "question include-holdings",
    "conflicts": "question",
    "handoff": "",
    "save-decision": "stance item reason revisit-trigger proposal-id expected-version",
    "update-focus": "focus-mode topics scope-note expected-version",
    "update-preferences": "action item reason expected-version",
    "technical": "symbol",
    "product-facts": "symbol period",
    "fund-compare": "track channel ordinary-only days amount",
    "fund-screen": "screen manager-cap dual",
    "fund-candidates": "compare-week previous-week industry-only",
    "trade-check": "code side channel",
    "fund-checkup": "code compare-code section",
    "fund-benchmark": "code years calendar-year period-end daily-tracking",
    "buy-commission": "amount rate-bps minimum-yuan",
    "fund-switch": "from-code to-code amount held-days future-days new-amount",
    "fund-business": "code",
    "fund-issuer": "code issuer positions",
    "company-exposure": "query",
    "overview-source": "name query",
    "fund-forward": "",
    "holding-market": "holding-id",
    "macro-sentiment-context": "query surface",
    "macro-historical-analogs": "",
}


def validate_selected_options(args):
    """Run before a data read, model call or write. Never echo user-provided values."""
    options = getattr(args, "supplied", frozenset())
    allowed = _SELECTORS.get(args.view)
    if allowed is None:
        raise ValueError("未登记此项查询可用的条件，请先核对入口。")
    if options.difference(allowed.split(), ("base-url", "repo", "limit", "full")):
        raise ValueError("指定的条件不属于这项查询。请按所问标的和用途分开查，不能忽略筛选条件。")
    for field in ("code", "symbol", "holding-id", "run-id", "preparation-id", "name", "query", "question"):
        if field in options and not (getattr(args, field.replace("-", "_"), "") or "").strip():
            raise ValueError("指定对象或问题为空，不能改查全部资料。")
    if args.view == "opportunities":
        sources = (args.generate, args.saved_review, args.run_id, args.preparation_id)
        if sum(map(bool, sources)) > 1:
            raise ValueError("请只选择一次已有审查、准备记录或明确要求的新审查。")
        if args.symbol and args.code:
            raise ValueError("请给一个明确标的，不要混用两种代码。")
        if not any(sources) and options.intersection({"code", "symbol", "intent", "wait-seconds"}):
            raise ValueError("只读上次扫描不能按此条件筛选，请明确要查看的已有审查。")
    if args.view == "fund-checkup" and "section" in options and args.section != "holdings":
        raise ValueError("公开基金的分区只支持查已披露的重仓。")
    if args.view == "macro-sentiment-context" and "surface" in options and not args.query:
        raise ValueError("核研究使用范围时需要明确要看的复盘问题。")


class SingleValueParser(argparse.ArgumentParser):
    """All options of the two assistant scripts are single-valued, including subcommands."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **{**kwargs, "allow_abbrev": False})

    def parse_args(self, args=None, namespace=None):
        values = list(sys.argv[1:] if args is None else args)
        flags = [arg.partition("=")[0] for arg in values if arg.startswith("--")]
        if len(flags) != len(set(flags)):
            self.error("同一项填了多次，无法确定采用哪一项。请拆成两次查询。")
        parsed = super().parse_args(values, namespace if namespace is not None else _Selected())
        if isinstance(parsed, _Selected):
            parsed.supplied = frozenset(flag[2:] for flag in flags)
        return parsed


def read_question_object(data: bytes):
    def unique(pairs):
        fields = {}
        for key, value in pairs:
            if key in fields:
                raise ValueError("同一个字段出现多次，请分别说明查询对象和条件。")
            fields[key] = value
        return fields

    def reject(_):
        raise ValueError("查询中有无效数字。")

    result = json.loads(data, object_pairs_hook=unique, parse_constant=reject)
    if not isinstance(result, dict):
        raise ValueError("请按一次问题提交查询。")
    return result
