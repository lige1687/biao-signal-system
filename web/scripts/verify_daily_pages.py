"""从本机日常入口查看总览与持仓公告，核对页面有没有显示本次返回的内容。"""

from __future__ import annotations

import re
import sys
import time
from collections import Counter
from collections.abc import Collection
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from playwright.sync_api import Page, Response, expect, sync_playwright


def wait_for_service(origin: str) -> None:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{origin}/api/health", timeout=2) as response:
                if response.headers.get_content_type() == "application/json":
                    return
        except (URLError, OSError):
            pass
        time.sleep(1)
    raise RuntimeError(f"{origin} 尚未就绪")


def page_data(response: Response) -> dict:
    if not response.ok:
        raise ValueError(f"页面未取到资料（{response.status}）")
    data = response.json()
    if not isinstance(data, dict) or not data.get("generated_at"):
        raise ValueError("没有收到本次页面所需的资料")
    return data


def check_daily_pages(page: Page, origin: str) -> None:
    page.set_default_timeout(120_000)
    wait_for_service(origin)
    with page.expect_response(f"{origin}/api/smart-prompts/one-page?*") as result:
        page.goto(f"{origin}/onepage", wait_until="domcontentloaded")
    overview = page_data(result.value)
    holdings = overview["left_portfolio"]["portfolio_diagnosis"]["items"]
    holding_panel = page.get_by_role("region", name="手头持仓健康灯")
    expect(holding_panel).to_be_visible()
    expect(holding_panel.locator("article")).to_have_count(len(holdings))
    # The closing list is recalculated in the background when the backend starts.
    deadline = time.monotonic() + 600
    waiting_notice = False
    while True:
        closing = page_data(page.request.get(f"{origin}/api/smart-prompts/candidates?top=8"))
        if closing["status"] in ("ready", "partial"):
            break
        if closing["status"] != "pending":
            raise ValueError("最近收盘的候选名单暂时不可用")
        if time.monotonic() >= deadline:
            raise TimeoutError("看板服务已响应，最近收盘的候选名单仍在准备。稍后可用 biao verify 继续核实。")
        if not waiting_notice:
            print("看板服务已响应，正在等待最近收盘的候选名单。", flush=True)
            waiting_notice = True
        page.wait_for_timeout(8000)
    groups = (
        "right_side_sector_funds",
        "left_side_turnaround_funds",
        "industry_leaders",
        "small_giants",
    )
    symbols = {
        row["symbol"]
        for group in groups
        for row in closing["right_picks"][group]
        if row.get("symbol") and row.get("as_of") == closing["as_of"]
    }
    added = set(closing["new_symbols"])
    shortlist = (closing.get("followups") or {}).get("shortlist") or {}
    focus_rows = [row["symbol"] for row in shortlist.get("triggered", [])]
    focus_rows.extend(
        row["symbol"]
        for row in shortlist.get("tracking", [])
        if row.get("last_verdict") in {"waiting", "blocked"}
    )
    focused = set(focus_rows)
    candidates = page.get_by_role("region", name="今日尖子生候选")
    expect(candidates.get_by_text(f"{closing['as_of']} 收盘", exact=True)).to_be_visible(
        timeout=30_000
    )
    expect(candidates.get_by_text(f"共 {len(symbols)} 只入围", exact=True)).to_be_visible(
        timeout=30_000
    )

    def check_group(pattern: str, expected: Collection[str]) -> None:
        headings = page.get_by_role("heading", name=re.compile(pattern))
        links = (
            candidates.locator(".op-section-block").filter(has=headings).locator("a.op-pick-link")
        )
        expect(links).to_have_count(len(expected))
        hrefs = links.evaluate_all("(items) => items.map(item => item.href)")
        if Counter(parse_qs(urlsplit(href).query)["symbol"][0] for href in hrefs) != Counter(
            expected
        ):
            raise ValueError("页面分组中的标的与当次收盘名单不符")

    check_group("^重点盯盘", focus_rows)
    check_group("^本次新入围", (symbols & added) - focused)
    check_group(
        "^(刚走强的行业基金|深跌后重新站稳的基金|行业龙头|细分行业成长股)$",
        symbols - added - focused,
    )

    page.locator('nav a[href="/portfolio"]').click()
    with page.expect_response(
        lambda r: r.url.split("?")[0] == f"{origin}/api/toolbox/catalysts"
    ) as result:
        page.get_by_role("tab", name="重仓穿透与财报提醒").click()
    board = page_data(result.value)
    expect(page.get_by_text(board["lookthrough"]["headline_cn"], exact=True)).to_be_visible()
    expect(
        page.get_by_role("button", name=f"全部 ({len(board['cards'])})", exact=True)
    ).to_be_visible()
    if board["cards"]:
        quote = board["cards"][0]["quote_verbatim"]
        if not quote.strip():
            raise ValueError("公告缺少原文")
        expect(page.get_by_text(quote, exact=True).first).to_be_visible()
    elif board.get("errors"):
        raise ValueError("公告来源读取失败")
    else:
        expect(page.get_by_text("该分类下近期没有触发硬公告", exact=False)).to_be_visible()


def main() -> int:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        try:
            for origin in ("http://127.0.0.1:5173", "http://127.0.0.1:8000"):
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                try:
                    check_daily_pages(page, origin)
                except TimeoutError as exc:
                    print(str(exc), file=sys.stderr)
                    return 1
                except Exception as exc:
                    # 页面可能带有持仓，日志只写入口和故障类型。
                    area = (
                        "持仓公告" if page.url.split("?")[0].endswith("/portfolio") else "一页看全"
                    )
                    print(f"{origin} 的{area}尚未核实（{type(exc).__name__}）。", file=sys.stderr)
                    return 1
                finally:
                    page.close()
            print("两个日常入口都已显示持仓总览、候选清单和公告结果。")
            return 0
        finally:
            browser.close()


if __name__ == "__main__":
    raise SystemExit(main())
