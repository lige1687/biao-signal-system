"""Check the printed rule itself before using a generic Federal Register headline."""

from __future__ import annotations

import hashlib
import re
import subprocess
from datetime import date, datetime

from bs4 import BeautifulSoup


def confirm_rule(doc, fetcher) -> dict:
    """No free-form link, script, title or article text crosses into a prepared notice."""
    number = doc.get("document_number", "")
    day = date.fromisoformat(doc["publication_date"])
    title = " ".join(doc["title"].split())
    if not (
        re.fullmatch(r"[0-9]{4}-[0-9]{4,6}", number)
        and doc.get("html_url", "").startswith(
            f"https://www.federalregister.gov/documents/{day:%Y/%m/%d}/{number}/"
        )
        and len(title) > 18
        and doc.get("type", "").casefold() == "rule"
    ):
        return {}
    url = f"https://www.govinfo.gov/content/pkg/FR-{day}/html/{number}.htm"
    try:
        raw = fetcher(url)
        if len(raw) > 3_000_000:
            return {}
        soup = BeautifulSoup(raw, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header"]):
            tag.decompose()
        page = " ".join(soup.get_text(" ").split())[:10_000]
        if (
            f"[FR Doc No: {number}]" not in page[:1000]
            or f"{day:%B} {day.day}, {day.year}" not in page[:550]
            or title.casefold() not in page[:2100].casefold()
            or "Bureau of Industry and Security" not in page[:2100]
        ):
            return {}
        heading = re.search(
            r"SUMMARY:\s*(.+?)\s+DATES:\s*(.+?)\s+(?:ADDRESSES|FOR FURTHER INFORMATION CONTACT):", page, re.I
        )
        if not heading:
            return {}
        summary, dates = heading.groups()
        fields = {"rule_url": url, "rule_sha256": hashlib.sha256(raw).hexdigest()}
        stamp = re.fullmatch(
            r"This (?:interim final |final )?rule is effective ([a-z]+ [0-9]{1,2}, [0-9]{4})\."
            r"(?: Comments must be (?:received|submitted)[^.]{1,180}\.)?",
            dates,
            re.I,
        )
        if not stamp:
            return fields
        effective = datetime.strptime(stamp[1].title(), "%B %d, %Y").date().isoformat()
        if doc.get("effective_on") and doc["effective_on"] != effective:
            return {**fields, "effective_on": "原件与目录生效日期不同，待核对", "date_conflict": True}
        fields.update(effective_on=effective, effective_date_verified=True)
        if re.search(r"worldwide licensing requirement", summary, re.I) and re.search(
            r"backside power delivery \(BSPD\) software and technology", summary, re.I
        ):
            fields.update(subject="chip_backside_power", licensing_scope="部分芯片背面供电软件和技术")
        return fields
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, TypeError, KeyError):
        return {}
