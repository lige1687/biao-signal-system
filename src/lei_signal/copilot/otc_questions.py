"""Public channel terms on demand. Discovery does not make network calls."""

from __future__ import annotations

import re

from lei_signal.fundamentals.otc_search import question

GUIDE = (
    "用公开查询按原问题核对人民币场外份额的直销、代销限额和申购费。"
    "带上前一句可接续同一产品。金额按单次扣款，缺少报价的渠道单列。"
)


def local_only(request):
    """A short follow-up on the same question must not silently enable a public lookup."""
    return any(
        re.search(
            r"仅(?:限|用|查|看)?本[机地]|只(?:用|查|看|从)?本[机地]|离线|"
            r"(?:请勿|禁止|不要|别|不用|不许|不)(?:上网|联网|外查|查外网)",
            re.sub(r"\s+", "", request.get(key) or ""),
        )
        for key in ("question", "previous_question")
    )


def collect_terms(request, *, reader=None):
    if not isinstance(request, dict) or request.keys() - {
        "question",
        "previous_question",
        "known_at",
    }:
        raise ValueError("只接受原问题、上一句和可选的历史时点。")
    for key in ("question", "previous_question"):
        if key == "question" or key in request:
            value = request.get(key)
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 600:
                raise ValueError("问题应为不超过600字的原话。")
    text = request["question"]
    query = question(text, request.get("previous_question"))
    evidence = []
    if "known_at" in request:
        gaps = ["只查现时公开销售规则，无法用今天的报价还原指定历史时点。"]
    elif local_only(request):
        gaps = ["按仅用本机的要求未查询销售页，不能确认当前限额和费率。"]
    elif not query:
        gaps = ["请带上基金名称或代码，说明要核对的渠道、限额或费率。"]
    else:
        from lei_signal.fundamentals.otc_quotes import lookup

        facts = lookup(query, reader=reader)
        gaps = facts.pop("gaps")
        if facts["funds"]:
            evidence.append(
                {
                    "tool": "otc-terms",
                    "status": "partial" if gaps else "complete",
                    "as_of": {"checked_day": facts["query_date"]},
                    "facts": facts,
                }
            )
    return {
        "question": text,
        "status": "complete" if evidence and not gaps else "partial",
        "evidence": evidence,
        "distinct_calls": len(evidence),
        "open_needs": [{"text": text, "status": "unavailable", "reason": g} for g in gaps],
        "next": (
            "先报核对日期、份额代码和渠道，按用户金额说明能否满足公开起点和上限，再报适用的申购费。"
            "有公告冲突、起点高于额度或定投未开通时不要列为可用。未知值不算不限额。"
            "限额和实际账户剩余额度分开，不能拿产品标准费率当平台成交费率。"
        ),
    }


def main():
    """Read the same narrowly scoped JSON input when the composite tool is unavailable."""
    import json
    import sys

    from .assistant_inputs import read_question_object

    try:
        data = sys.stdin.buffer.read(32769)
        if len(data) > 32768:
            raise ValueError("问题过长。")
        result = collect_terms(read_question_object(data))
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, RecursionError):
        print(
            json.dumps(
                {"status": "invalid_request", "reason": "请核对原问题格式。"}, ensure_ascii=False
            )
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
