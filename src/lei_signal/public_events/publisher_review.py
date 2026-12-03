"""Find possible new public publishers once per month after the daily packet is safe."""

from __future__ import annotations

import fcntl
import json
import math
import os
import re
import subprocess
import tempfile
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import getproxies

from .collect import SITES, dump
from .publisher_news import DIRECTORY

MODEL = "gemini-4-neon-high"
MULTI_AUTHOR_HOSTS = {"medium.com", "x.com", "substack.com", "github.com"}
# Days allowed for two recent releases, followed by the spacing of comparable observations.
CADENCES = {"daily": (20, 1, 5), "weekly": (60, 4, 11), "monthly": (125, 24, 38),
            "quarterly": (245, 75, 105), "annual": (800, 330, 400), "event": (180, 0, 0)}


def public_url(value):
    if not isinstance(value, str) or len(value) > 500 or any(ch.isspace() for ch in value):
        raise ValueError("候选网址格式异常")
    p = urlsplit(value)
    host = p.hostname or ""
    if (p.scheme != "https" or p.netloc != host or "." not in host or p.fragment
            or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host) or host.endswith((".localhost", ".local", ".internal"))):
        raise ValueError("需公开发布者的网址")
    return value


def publisher_identity(url):
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").lower()
    if host in MULTI_AUTHOR_HOSTS:
        return host + "/" + parts.path.strip("/").split("/")[0].lower()
    return host


def index_identity(url):
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").lower()
    query = urlencode(sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                             if not key.lower().startswith("utm_") and key.lower() not in {"gclid", "fbclid"}))
    return "https://" + host + parts.path.rstrip("/") + ("?" + query if query else "")


def owns_url(home, url):
    key = publisher_identity(home)
    if key.split("/", 1)[0] in MULTI_AUTHOR_HOSTS:
        return publisher_identity(url) == key
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    return host == key or host.endswith("." + key)


def existing_publishers(directory):
    rows = json.loads(directory.read_bytes())["sources"]
    urls = {value for row in rows for value in (
        row.get("url"), row.get("secondary_url"), (row.get("weekly_news") or {}).get("feed_url")
    ) if isinstance(value, str) and value.startswith(("https://", "http://"))}
    urls.update(SITES.values())
    return {key for url in urls for key in (publisher_identity(url), index_identity(url))}


class ScoutUnavailable(Exception):
    """Only short, controlled reason strings are published."""


def search_environment():
    """The CLI child can reuse macOS's enabled local proxy, without changing any machine settings."""
    env = os.environ.copy()
    configured = getproxies()
    for scheme in ("http", "https"):
        key = scheme + "_proxy"
        if env.get(key) or env.get(key.upper()):
            continue
        address = configured.get(scheme, "")
        parts = urlsplit(address)
        if (parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
                and not parts.username and not parts.password):
            env[key] = env[key.upper()] = address
    return env


def search_turn(workspace, prompt, seconds, conversation=None):
    cli = Path.home() / ".local/bin/agy"
    argv = [str(cli), "--model", MODEL, "--mode", "plan", "--sandbox", "--disable-slash-commands",
            "--print-timeout", f"{seconds}s", "--output-format", "stream-json"]
    if conversation:
        argv.extend(["--conversation", conversation])
    try:
        run = subprocess.run([*argv, "--print", prompt], cwd=workspace, env=search_environment(),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=seconds + 20, check=False)
        output, code = run.stdout, run.returncode
    except subprocess.TimeoutExpired as error:
        output, code = error.stdout or b"", None
    events = []
    for line in output.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    init = next((e for e in events if e.get("event") == "init"), {})
    session = init.get("conversation_id")
    if (init.get("init", {}).get("model") != MODEL or not isinstance(session, str)
            or not re.fullmatch(r"[a-f0-9-]{36}", session) or (conversation and session != conversation)):
        raise ScoutUnavailable("指定搜索会话未启动或无法核对")
    queries = set()
    for event in events:
        step = event.get("step_update", {})
        if step.get("tool_name") == "search_web" and step.get("state") == "DONE":
            query = step.get("tool_info", {}).get("parameters", {}).get("query")
            if isinstance(query, str) and query.strip():
                queries.add(" ".join(query.casefold().split()))
    result = next((e["result"] for e in reversed(events) if e.get("event") == "result"), {})
    response = None
    if code == 0 and result.get("status") == "SUCCESS" and result.get("conversation_id") == session:
        response = result.get("response", "").strip()
    return session, queries, response


def candidate_rows(response):
    if not response:
        return None
    if response.startswith("```"):
        response = re.sub(r"^```(?:json)?\s*|\s*```$", "", response, flags=re.IGNORECASE)
    try:
        rows = json.loads(response)["candidates"]
    except (ValueError, TypeError, KeyError):
        return None
    return rows if isinstance(rows, list) else None


def find_candidates(today, known):
    prompt = (
        f"日期 {today}。仅用公开网页检索，不读本机资料、不用终端、不编辑、不登录、不联系他人。"
        "搜中美宏观与融资、标普500同一财季的盈利预期修订及覆盖面、AI客户付费与全行业供需价格。"
        "也查足以改变算力采购规模、竞争格局或全行业供给的单一关键买方或供应商行动。"
        "优先能解释机构共同关注问题的原始栏目。单厂进度和普通公司季报只作证据。现场作者可通过 X 账号发现，"
        "核对作者身份、两个不同的自采样本和能持续阅读的原刊。动工、送样和计划分开核实。"
        "每个方向做一次不同的网页搜索，有缺口再补查。"
        "按具体栏目而非机构知名度筛选。优先找收到订单或付款的公司、实际填报或调查的原机构，"
        "以及能指明亲自采访或现场观察对象的作者。先广搜，最多推荐两个有新增证据的栏目。"
        "写清谁直接记录什么，能检验哪个基本面变化，数据范围、滞后或修订有什么限制。"
        "正式决定和已经生效的政策可选原发布栏目。带时间的价格或一致预期修订也可选，标清预期性质。"
        "排除策略、因子、投资心得、引用他人数字的快讯和无原始依据的预测。以下发布者或账号已见过："
        + ", ".join(sorted(key for key in known if not key.startswith("https://")))
        + "。已有机构只有新数据栏目才推荐；记者账号不要重复。数据栏目须取同一指标相邻两期，"
          "填写一致的指标名和单位、各期原数、观察截止日和原文发布日期。历史同表可以共用地址，"
          "此时只填该版本实际更新日期，不猜各期最初公布日。记者自采或官方决议栏目可不填数字，"
          "改在两篇不同原稿的 firsthand 写清作者实际采访谁、现场看到了什么，或由谁正式作出何决定。"
          "首页、栏目入口、样本都用真实原站地址，缺证据可返回空列表。只输出 JSON，"
          '每个条目采用 {"name":"发布者","series":"具体栏目","kind":"data、reporting 或 official",'
          '"cadence":"daily、weekly、monthly、quarterly、annual 或 event","observable":"谁直接测到什么",'
          '"limitation":"主要局限","homepage":"https://...","index":"https://...",'
          '"examples":[{"date":"YYYY-MM-DD","url":"https://...","as_of":"YYYY-MM-DD",'
          '"metric":"指标名","value":123,"unit":"单位"},第二期同结构]}，外层为 {"candidates":[...]}。'
    )
    with tempfile.TemporaryDirectory(prefix="lei-public-publishers-") as workspace:
        session, searched, response = search_turn(workspace, prompt, 240)
        rows = candidate_rows(response)
        if rows is None and searched:
            # Resume only this search. A timeout after completed web queries need not discard their evidence.
            finish = ('停在已经完成的公开检索。不要使用工具。只整理本会话已查到的材料。'
                      '立即按原格式输出 JSON；缺任意两个有日期的原站样本就返回 {"candidates":[]}。')
            _, more, response = search_turn(workspace, finish, 100, conversation=session)
            searched.update(more)
            rows = candidate_rows(response)
    if not searched:
        raise ScoutUnavailable("未取得实际网页检索的记录")
    if rows is None:
        raise ScoutUnavailable("检索已有记录，未取得可核对的候选条目")
    return rows, len(searched)


def field(row, key, limit=240):
    value = row[key]
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("候选缺少有效的栏目或样本说明")
    return value.strip()


def check_candidate(row, seen, today):
    detail = {key: field(row, key) for key in ("name", "series", "observable", "limitation")}
    kind, cadence = row["kind"], row["cadence"]
    if kind not in ("data", "reporting", "official") or cadence not in CADENCES or (kind == "data" and cadence == "event"):
        return None
    home = public_url(row["homepage"])
    index = public_url(row["index"])
    key = publisher_identity(home)
    if (not owns_url(home, index) or index_identity(index) in seen
            or (key in seen and (kind == "reporting" or index_identity(index) == index_identity(home)))):
        return None
    lookback, minimum, maximum = CADENCES[cadence]
    examples = []
    for sample in row["examples"][:2]:
        article = public_url(sample["url"])
        day = date.fromisoformat(sample["date"])
        if (not owns_url(home, article) or not today - timedelta(days=lookback) <= day <= today
                or not urlsplit(article).path.strip("/")):
            return None
        proof = {"date": str(day), "url": article}
        if kind == "data":
            cutoff = date.fromisoformat(sample["as_of"])
            value = sample["value"]
            if (not today - timedelta(days=lookback + 60) <= cutoff <= day
                    or type(value) not in (float, int) or not math.isfinite(value)):
                return None
            proof.update(as_of=str(cutoff), metric=field(sample, "metric"), unit=field(sample, "unit"), value=value)
        else:
            if index_identity(article) in {index_identity(home), index_identity(index)}:
                return None
            proof["firsthand"] = field(sample, "firsthand")
        examples.append(proof)
    if len(examples) != 2:
        return None
    a, b = examples
    same_url = index_identity(a["url"]) == index_identity(b["url"])
    if kind == "data":
        gap = abs((date.fromisoformat(a["as_of"]) - date.fromisoformat(b["as_of"])).days)
        if (a["metric"], a["unit"]) != (b["metric"], b["unit"]) or not minimum <= gap <= maximum:
            return None
        if same_url:
            if a["date"] != b["date"]:
                return None  # A rolling table does not prove two independent release dates.
            detail["history_only"] = True
    elif same_url or a["date"] == b["date"] or a["firsthand"] == b["firsthand"]:
        return None
    return {**detail, "kind": kind, "cadence": cadence, "homepage": home, "index": index, "examples": examples}


def shortlist(suggestions, known, today):
    if not isinstance(suggestions, list):
        raise ValueError("候选名单格式异常")
    result, seen = [], set(known)
    for row in suggestions[:2]:
        try:
            checked = check_candidate(row, seen, today)
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
        if checked:
            result.append(checked)
            seen.add(publisher_identity(checked["homepage"]))
            seen.add(index_identity(checked["index"]))
    return result


def month_file(root, today):
    # Earlier reviews tracked publishers only; preserve them when starting the broader search.
    return root / "publisher-reviews" / (today.strftime("%Y-%m") + ".broad.json")


def read_review(root, today, *, for_weekly=False):
    try:
        state = json.loads(month_file(root, today).read_bytes())
        if state["status"] not in ("complete", "partial", "unavailable", "running"):
            raise ValueError("未知状态")
        if for_weekly and "candidates" in state:
            # The scout proposes links. Only enrolled publishers can supply citable articles.
            state["candidates"] = [{"name": row["name"], "status": "待核实来源"} for row in state["candidates"]]
        return state
    except (OSError, ValueError, TypeError, KeyError):
        return {"month": today.strftime("%Y-%m"), "status": "pending"}


def review_if_due(root, now, *, directory=DIRECTORY, search=find_candidates, retry_failed=False):
    """The regular collector publishes first. Failure here cannot suppress its weekly file."""
    today = now.date()
    path = month_file(root, today)
    path.parent.mkdir(parents=True, exist_ok=True)
    with (path.parent / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        old = read_review(root, today)
        if old["status"] == "running":
            # Acquiring the exclusive lock proves that the previous worker exited.
            old.update(status="unavailable", note="上次搜新中断，本月重试次数可用时会补查")
            dump(path, old)
        attempts = old.get("attempts", 0)
        retry_known_failure = retry_failed and old["status"] in {"unavailable", "partial"}
        if (old["status"] == "complete" or attempts >= 2 or
                (not retry_known_failure and old.get("checked_on")
                 and today < date.fromisoformat(old["checked_on"]) + timedelta(days=7))):
            return
        state = dict(month=today.strftime("%Y-%m"), checked_on=str(today), attempts=attempts + 1,
                     status="running", note="新来源仅供核对，不参与新闻筛选")
        dump(path, state)
        try:
            known = existing_publishers(directory)
            for previous in sorted(path.parent.glob("????-??*.json"))[-8:]:
                if previous == path:
                    continue
                for candidate in json.loads(previous.read_bytes()).get("candidates", []):
                    known.add(publisher_identity(candidate["homepage"]))
                    if candidate.get("index"):
                        known.add(index_identity(candidate["index"]))
            suggestions, search_count = search(today, known)
            candidates = shortlist(suggestions, known, today)
        except ScoutUnavailable as error:
            state.update(status="unavailable", note=str(error))
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, StopIteration, AttributeError) as error:
            state.update(status="unavailable", note="本次搜新未核实，不影响已订阅来源",
                         failure=type(error).__name__)
        else:
            state.update(status="complete" if search_count >= 3 else "partial",
                         candidates=candidates, proposed_count=len(suggestions), searches=search_count,
                         note="候选需核原站、近期原件和订阅后才可接入。" if search_count >= 3
                         else "本次只完成部分搜索方向，候选仍待核对。")
        dump(path, state)
