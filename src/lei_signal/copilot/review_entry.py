"""Small, explicit boundaries for looking up a saved review and updating current interests."""

from __future__ import annotations

import re


def focus_after(current, topics, note, mode):
    if mode not in ("append", "replace"):
        raise ValueError("请选择补充或替换关注")
    terms = list(dict.fromkeys(t.strip() for t in topics if t.strip()))
    if not terms:
        raise ValueError("当前关注事项至少需保留 1 条")
    original = current["topics_cn"]
    if mode == "append":
        terms = [*original, *(t for t in terms if t not in original)]
    if len(terms) > 8:
        raise ValueError("近期关注超过 8 项，原清单保持不变。请先明确要保留的项目。")
    return terms, note.strip() or current["scope_note_cn"]


def update_focus(client, args, read):
    """Send all retained topics, including to an older service, and reread after a write."""
    topics, note, version = read(client)
    if version != args.expected_version:
        raise ValueError("其他窗口已更新近期关注，请重新读取后核对。")
    requested = re.split(r"[;；\n]+", args.topics)
    wanted, scope = focus_after(
        {"topics_cn": topics, "scope_note_cn": note},
        requested,
        args.scope_note,
        args.focus_mode or "append",
    )
    changed = (wanted, scope) != (topics, note)
    if changed:
        client.call(
            "/api/active-review/focus",
            "POST",
            payload={
                "topics_cn": wanted,
                "scope_note_cn": scope,
                "expected_version": version,
                "mode": args.focus_mode or "append",
            },
        )
        found, actual, current = read(client)
        if (found, actual, current) != (wanted, scope, version + 1):
            raise ValueError("写入后读到的关注或版本不一致，暂不能确认已保存。")
    return {
        "current_focus": {"topics_cn": wanted, "scope_note_cn": scope},
        "memory_version": version + int(changed),
        "changed": changed,
    }


def validate_saved_request(args, parser):
    # Reject unknown filters before a GET. An ignored selector would expose a broader board.
    allow = {"base_url", "saved_review", "symbol", "code", "intent", "limit", "full"}
    defaults = vars(parser.parse_args(["opportunities"]))
    if (
        args.symbol
        and args.code
        or args.code
        and not re.fullmatch("[0-9]{6}", args.code)
        or args.symbol
        and not re.fullmatch(r"[A-Za-z0-9^][A-Za-z0-9.\-]{0,19}", args.symbol)
        or args.code is not None
        and not args.code
        or args.symbol is not None
        and not args.symbol
        or any(value != defaults.get(key) for key, value in vars(args).items() if key not in allow)
    ):
        raise ValueError("已有审查只接受单个标的、买卖方向和显示条数，不能混用生成、写入或其他查询。")


def _saved_match(card, args):
    subject = card["subject"]
    name = subject.get("symbol") or (subject.get("id") if subject.get("kind") == "symbol" else "")
    if args.symbol and (not isinstance(name, str) or args.symbol.upper() != name.upper()):
        return False
    if args.code and subject.get("code") != args.code:
        return False
    return not args.intent or card.get("intent") == args.intent


def _saved_age(board, rows, now):
    from datetime import date, datetime
    from lei_signal.market_context.observation_sessions import MarketClock, ZONES

    try:
        stamp = datetime.fromisoformat(board["checked_at"])
        as_of = date.fromisoformat(board["as_of"])
        if (
            not stamp.tzinfo
            or stamp > now
            or str(as_of) != board["as_of"]
            or as_of > stamp.astimezone(ZONES["CN"]).date()
        ):
            return "unknown"
        checks = set()
        for item in rows:
            card = item["card"]
            subject = card["subject"]
            symbol = str(
                subject.get("symbol")
                or subject.get("code")
                or (subject.get("id") if subject.get("kind") == "symbol" else "")
                or ""
            ).upper()
            if re.fullmatch(r"[0-9]{6}(?:\.(?:SS|SZ|BJ))?", symbol):
                market = "CN"
            elif re.fullmatch(r"(?:\^?[A-Z]{1,6}|[A-Z]{1,5}[.\-][A-Z])", symbol):
                market = "US"
            else:
                return "unknown"
            checks.add((market, card.get("data_as_of")))
        if not checks:
            return "unknown"
        clocks = {m: (MarketClock(m, stamp), MarketClock(m, now)) for m, _ in checks}
        if any(
            not day
            or not clocks[m][0].latest
            or day > clocks[m][0].latest
            or day not in clocks[m][0].positions
            or day > str(as_of)
            for m, day in checks
        ):
            return "unknown"
        return "latest_close" if all(day == clocks[m][1].latest for m, day in checks) else "older"
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return "unknown"


def _selected_rows(original, args):
    """Filter only after checking the whole batch for incomplete or duplicate records."""
    if not isinstance(original, list):
        return None
    seen, rows = set(), []
    for item in original:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("review_id"), str)
            or not item["review_id"]
            or item["review_id"] in seen
            or not isinstance(item.get("audit"), dict)
            or not isinstance(item["audit"].get("status"), str)
            or not isinstance(item.get("card"), dict)
            or not isinstance(item["card"].get("subject"), dict)
            or item["card"].get("intent") not in ("buy", "sell")
            or not isinstance(item["card"].get("evidence", []), list)
            or not all(
                isinstance(e, dict) and isinstance(e.get("role"), str)
                for e in item["card"].get("evidence", [])
            )
        ):
            return None
        seen.add(item["review_id"])
        if _saved_match(item["card"], args):
            rows.append(item)
    return rows


def _scoped_board(board, rows, args, compact):
    from copy import copy

    selected = {**board, "items": rows}
    if args.symbol or args.code or args.intent:
        selected.pop("coverage", None)
    if args.full:
        return selected
    display = copy(args)
    display.symbol = display.code = display.intent = None
    return compact(selected, display)


def saved_opportunity(client, args, compact):
    from datetime import UTC, datetime

    response = client.call("/api/opportunity-reviews/saved")
    board = response.get("board")

    def absent(reason):
        return {
            "available": False,
            "mode": "saved_review_only",
            "generation_complete": False,
            "data": None,
            "price_status": "unknown",
            "limitations": [reason + "本次只查看，没有发起生成。"],
        }

    if response.get("available") is not True or not isinstance(board, dict):
        return absent("未读到已保存的审查。")
    original = board.get("items")
    if not isinstance(original, list) or not original:
        return absent("已存审查没有可核实的条目，不能据此断定没有机会。")
    rows = _selected_rows(original, args)
    if rows is None:
        return absent("已存审查有缺失或重复的条目，完整性待核实。")
    if not rows:
        return absent("这份审查里没有与指定条件一致的条目。")
    complete = (
        board.get("status") == "complete"
        and not board.get("review_error")
        and all(item["audit"]["status"] in ("complete", "not_needed") for item in original)
    )
    priced = _saved_age(board, rows, datetime.now(UTC))
    note = ["只读已保存的审查，未生成新结果。整理完成不代表今天出现买卖机会。"]
    if not complete:
        note.append("这批审查没有完整结束，未核的项目不能视作没有风险。")
    if priced != "latest_close":
        note.append(
            "部分行情早于最近收盘，只能回看。"
            if priced == "older"
            else "部分行情日期或审查时间待核，只能回看。"
        )
    selected = _scoped_board(board, rows, args, compact)
    if not complete and selected.get("status") == "complete":
        selected["status"] = "partial"
    return {
        "available": True,
        "mode": "saved_review_only",
        "generation_complete": complete,
        "price_status": priced,
        "data": selected,
        "limitations": note,
    }


def _verify_feedback(receipt, state, args):
    version = args.expected_version + 1
    if not all(isinstance(doc, dict) and type(doc.get("memory_version")) is int
               and doc["memory_version"] == version for doc in (receipt, state)):
        return None
    item, reason = args.item.strip(), args.reason.strip()
    if args.view == "update-preferences":
        for doc in (receipt, state):
            values, log = doc.get("long_term_preferences"), doc.get("preference_change_log")
            if (not isinstance(values, list) or (item in values) != (args.action == "add")
                    or not isinstance(log, list) or not log or not isinstance(log[-1], dict)):
                return None
            expected = dict(item_cn=item, reason_cn=reason, new_version=version, action=args.action)
            if any(log[-1].get(k) != v for k, v in expected.items()):
                return None
        return "long_term_preferences"

    if args.revisit_trigger.strip():
        reason += "｜重评条件：" + args.revisit_trigger.strip()
    session = state.get("latest_session")
    if (receipt.get("saved") is not True or not isinstance(session, dict)
            or not receipt.get("session_id") or session.get("session_id") != receipt["session_id"]
            or (receipt.get("stance"), receipt.get("item_cn"), receipt.get("reason_cn"))
            != (args.stance, item, reason)):
        return None
    if args.stance in ("understood", "rejected"):
        # Handoff lists confirmed choices and open questions, not every feedback event.
        return "receipt_and_version"
    if args.stance == "confirmed":
        scope = "confirmed_decisions"
        expected = dict(decision_cn=item, reason_cn=reason, proposal_id=args.proposal_id.strip() or None)
    else:
        scope = "open_questions"
        expected = dict(question_cn=item, context_cn=reason)
    rows = state.get(scope)
    if (isinstance(rows, list) and rows and isinstance(rows[-1], dict)
            and all(rows[-1].get(k) == v for k, v in expected.items())):
        return scope
    return None


def save_feedback(client, args):
    payload = dict(item_cn=args.item.strip(), reason_cn=args.reason.strip(), expected_version=args.expected_version)
    if args.view == "save-decision":
        path = "/api/active-review/save-decision"
        payload.update(stance=args.stance, revisit_trigger_cn=args.revisit_trigger.strip() or None,
                       proposal_id=args.proposal_id.strip() or None)
    elif args.view == "update-preferences":
        path = "/api/active-review/preferences"
        payload.update(action=args.action)
    else:
        raise ValueError("未识别要保存的记录。")
    # POST exactly once. A missing readback can also mean a successful write
    # followed by another edit, so never invite an immediate resubmission.
    pending = "还不能确认保存结果，请先核对交接记录，不要重复提交。"
    receipt = client.call(path, "POST", payload=payload)
    try:
        handoff = client.call("/api/active-review/handoff")
        state = handoff.get("state") if isinstance(handoff, dict) else None
        verified = _verify_feedback(receipt, state, args)
    except (ValueError, OSError):
        raise ValueError(pending) from None
    if not verified:
        raise ValueError(pending)
    return {**receipt, "readback_scope": verified}


_VIEW_REQUEST = re.compile(
    r"(?:请|帮我|请帮我|麻烦)?(?:只看|只查|只读|看看|看下|看一下|查看|查询|查一下|查下|查|读一下)?"
    r"(?:(?:今天|今日|最近|上次|上回|现有|上一次|已保存|已有|这次|刚才|最新)(?:的)?)?"
    r"(?:有(?:没有|什么|哪些)?(?:买入和卖出|买卖)?机会|(?:买卖|买入和卖出)?机会(?:审查|审查结果|复核|审核|结果))"
    r"(?:有结果了吗|结果呢|出来了吗|怎么样|如何|了没|吗|么|呢|吧)?[。?？!！]*"
)


_NOTICE = re.compile(
    r"(?:(?:请|帮我|给我|来一份|查查|看看|查一下|看一下|读一下|雷系统|的|一份|最新|公开|市场|消息|新闻|中美|和|半导体|大盘|以及|、|跟|及|与|[，,]){0,15})"
    r"(?P<when>今天|今日|每日|这周|本周|一周|每周|周末|过去七天|最近七天|这个周末|周报|日报)"
    r"(?:(?:市场|大盘|中美|和|半导体|行业|、|跟|以及|及|与|的|请|帮我|给我|一份|查查|看看|来一份|公开|主要|重要|新|最新|[，,]){0,15})"
    r"(?:(?:有|有哪几件|有没有|有哪些|有什么|哪几件|哪些|什么|有没|有啥)?(?:值得关注的|值得看的|要看的|重要的|新|重要|值得看|值得关注){0,3}"
    r"(?P<what>要闻|新闻|消息|大事|简报|日报|周报|事件|啥事)(?:值得关注|值得看|有什么变化|讲了什么|有了)?"
    r"(?:了|吗|没|呢|么|吧|了吗|了没)?)?[。?？!！]*"
)


def notice_subject(question):
    text = "".join(question.split())
    return (
        "semiconductor"
        if ("半导体" in text or "芯片" in text)
        and not re.search(r"市场|大盘|宏观|中美(?:和|以及|与|及|[、,，])|(?:和|与|及|[、,，])中美", text)
        else None
    )


_GAP_CHECK = re.compile(
    r"(?:请|帮我|请帮我)?(?:看看|看下|查一下|查查|核对)?(?:最近的?|最新的?)?"
    r"(?:(?P<day>(?:(?:今天|今日)的?)?(?:公开)?日报)|(?:(?:本周|这周|周末)的?)?(?:公开)?周报)"
    r"(?:里|中|的)?[，,]?(?:还)?(?:有)?"
    r"(?:哪些(?:资料|来源|信息|部分|消息)?(?:仍|还)?(?:没有|没能|没|待|尚未|未)(?:查到|查全|查齐|核到|核对|核齐|核实|覆盖|补齐|更新)"
    r"|哪些(?:资料|来源|信息|部分)?(?:有)?缺(?:口|项)|缺(?:少)?(?:什么|哪些)(?:资料|来源|信息)?|漏了什么)"
    r"(?:了|吗|呢)?[。?？!！]*"
)


def coverage_mode(question):
    text = "".join(question.split())
    if len(text) <= 56 and (m := _GAP_CHECK.fullmatch(text)):
        return "daily" if m["day"] else "weekly"
    return None


def notice_mode(question):
    if focused := coverage_mode(question):
        return focused
    text = "".join(question.split()).replace("芯片", "半导体")
    if re.fullmatch(
        r"(?:请|查查|看看|看下)?(?:今天|今日|这周|本周|近期|最近)?半导体"
        r"(?:今天|今日|这周|本周|近期|最近)?(?:出|有|出了|有没有|有什么|有哪些|有啥|有什么新的)?"
        r"(?:利好|利空|消息|要闻|新闻|大事|利好和利空|利好消息|事)(?:了|吗|没|了吗|了没|呢)?[。?？!！]*",
        text,
    ):
        return "daily" if re.search("今日|今天", text) else "weekly"
    if re.fullmatch(
        r"(?:最近|近期|本周|这周)(?:有什么|有哪些|有啥)?半导体的?(?:新闻|消息|大事)(?:[？?。，,]?(?:有没有没核到的|有没漏的|还有哪些没核实|哪些还没核实))?[。?？!！]*",
        text,
    ):
        return "weekly"
    if m := re.fullmatch(
        r"(?:出份|给我|来一份|看下|看看)?(?P<day>周[一二三四五六日]|今天|今日)?(?:的)?日报[，,]?(?:看看|看|查|只看)?半导体(?:比昨天|与昨天相比|跟昨天比)(?:有何变化|有什么变化|有什么新增|有啥新消息)[。?？!！]*",
        text,
    ):
        if m["day"] and m["day"].startswith("周"):
            from datetime import datetime
            from zoneinfo import ZoneInfo

            if m["day"][1] != "一二三四五六日"[datetime.now(ZoneInfo("Asia/Shanghai")).weekday()]:
                return None
        return "daily"
    m = _NOTICE.fullmatch(text) if len(text) <= 72 else None
    if not m or (m["what"] is None and m["when"] not in ("日报", "周报")):
        return None
    daily = m["when"] in ("今天", "今日", "每日", "日报")
    if m["what"] == ("周报" if daily else "日报"):
        return None
    return "daily" if daily else "weekly"


def asks_about_contribution(question):
    return (
        re.fullmatch(
            r"(?:我们(?:的)?|目前|现在|这套|这个|一个|咱们的|雷|低频|量化){0,7}(?:系统|助手|雷系统|AI)"
            r"(?:本身|对|为|能|这周|上周|本周|本月|上月|这个月|上个月|今年|去年|一共|总共|到底|究竟|实际|可以|给|帮|帮助|我们|我|的|交易|投资|操作|带来|做出|有什么|什么样|什么|一个|了|多赚|少亏|少损失|和|、|或|多少|钱|贡献|有多大|有用|吗){1,25}"
            r"[?？。！!]*",
            "".join(question.split()),
            re.I,
        )
        is not None
        if len(question) < 72
        else False
    )


def personal_comparison(question):
    return (
        re.fullmatch(
            r"(?:请|帮我|给我)?(?:看一下|看看|看|查一下|核对|读|查)?(?:一下)?(?:我|本人|个人)(?:的)?"
            r"(?:实际|交易|决策|个人)?(?:对照记录|对账记录|操作对照|原打算和实际|原计划和实际)"
            r"(?:[，,]?(?:系统|到底|实际|这次|帮我|多赚|少亏|多拿|多少|了|钱|和|或|、|差|比|有没有|帮助|哪些|到期|了吗|呢)){0,16}[。?？!！]*",
            "".join(question.split()),
        )
        is not None
    )


def read_only_entry(question):
    """Only a whole, unqualified lookup. Never authorize a generated run from a phrase."""
    if _VIEW_REQUEST.fullmatch("".join(question.split())):
        return "opportunities-view"
    if mode := notice_mode(question):
        return "news-" + mode
    return None


def _failed_result(note):
    return {
        "available": False,
        "data": None,
        "review_terminal": False,
        "generation_complete": False,
        "errors": {"run": note},
        "limitations": ["本次无法核对原记录，不能据此判断没有机会。"],
    }


def _valid_key(prefix, value):
    return isinstance(value, str) and re.fullmatch(prefix + r"_[0-9a-f]{16,64}", value) is not None


def opportunity_query(client, args, compact_board, time):
    """One ensure, then GET-only polling. Failed preparation never becomes success."""
    board, prep = None, None
    if args.generate:
        health = client.call("/api/health")
        if health.get("status") != "ok":
            return {"available": False, "errors": {"health": health}}
        board = client.call("/api/opportunity-reviews/ensure", "POST")
        prep_id = board.get("preparation_id")
    else:
        prep_id = args.preparation_id
    run_id = args.run_id or (board or {}).get("run_id")
    if (
        (prep_id is not None and not _valid_key("opr", prep_id))
        or (run_id is not None and not _valid_key("orb", run_id))
        or not (run_id or prep_id)
    ):
        return _failed_result("没有可核实的原记录编号。")
    deadline = time.monotonic() + args.wait_seconds
    while True:
        if prep_id:
            prep = client.call("/api/opportunity-reviews/preparations/" + prep_id)
            if prep.get("id") != prep_id:
                return _failed_result("资料准备记录与所问编号不一致。")
            if prep.get("status") == "complete":
                run_id = prep.get("run_id")
                if not _valid_key("orb", run_id):
                    return _failed_result("资料准备完成，但未核到对应的审查编号。")
                prep_id = None
            elif prep.get("status") == "failed":
                break
        if not prep_id and run_id:
            board = client.call("/api/opportunity-reviews/runs/" + run_id)
            if board.get("run_id") != run_id:
                return _failed_result("所读审查与指定的编号不符。")
        if (prep or {}).get("review_error") or (board or {}).get("review_error"):
            break
        if not prep_id and (board or {}).get("status") in {"complete", "partial", "failed"}:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(3, remaining))
    # A running/failed preparation can still point to an older provisional board.
    # Wait for the final run id before returning any of its rows.
    if prep_id:
        board = None
    status = (board or {}).get("status")
    prep_failed = (prep or {}).get("status") == "failed"
    review_error = (prep or {}).get("review_error") or (board or {}).get("review_error")
    selected, priced, rows = None, "unknown", []
    notes = [
        "资料准备成功后还要看最终审查。等待中或部分完成的结果仍有缺项。",
        "同一份资料中的失败项不会自动重试。未写入计划或成交。",
    ]
    if board is not None:
        from datetime import UTC, datetime

        rows = _selected_rows(board.get("items"), args)
        if rows is None:
            return _failed_result("审查有缺失或重复的条目，不能确认完整。")
        if status == "complete" and (
            review_error
            or any(item["audit"]["status"] not in ("complete", "not_needed") for item in board["items"])
        ):
            status = "partial"
            board = {**board, "status": status}
        if rows:
            priced = _saved_age(board, rows, datetime.now(UTC))
            if priced != "latest_close":
                notes.append("部分行情早于最近收盘或日期待核，只能回看。")
        elif args.symbol or args.code or args.intent:
            notes.append("这批记录中没有与所问标的和方向相符的条目，未改查其他产品。")
        else:
            notes.append("没有可核实的条目。批次结束不表示没有风险或机会。")
        selected = _scoped_board(board, rows, args, compact_board)
    return {
        "available": selected is not None and bool(rows),
        "price_status": priced,
        "preparation": prep,
        "generation_complete": not prep_failed and not review_error and not prep_id and status == "complete",
        "review_terminal": not prep_failed and not prep_id and status in {"complete", "partial", "failed"},
        "data": selected,
        "errors": {"preparation": prep.get("error")}
        if prep_failed
        else {"review": review_error}
        if review_error
        else {},
        "resume": {"preparation_id": prep_id, "run_id": run_id},
        "limitations": notes,
    }
