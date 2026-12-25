"""Check one due quarter in the existing market-observation job. No account access."""

from __future__ import annotations

import json
import shutil
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

from .manager_sector_history import (
    _BASELINE,
    _comparable_sample,
    _next_end,
    _quarter,
    manager_sector_context,
)

_MAPS = ("cusip_map.parquet", "ind_by_ticker.parquet", "ind_classification.parquet")
_SOURCE = (
    "https://huggingface.co/datasets/ZipLime/institutional-portfolio-13f/"
    "resolve/main/data/managers/knowledge_year={}/part-0000.parquet"
)


def _download(year: int) -> bytes:
    with requests.get(_SOURCE.format(year), timeout=(4, 15), stream=True) as response:
        response.raise_for_status()
        for hop in [*response.history, response]:
            url = urlparse(hop.url)
            if url.scheme != "https" or not (
                url.hostname == "huggingface.co"
                or (url.hostname or "").endswith((".huggingface.co", ".hf.co"))
            ):
                raise ValueError("机构季报来源待核")
        raw = bytearray()
        for part in response.iter_content(65536):
            raw.extend(part)
            if len(raw) > 16_000_000:
                raise ValueError("机构申报文件规模变化，需重新核对")
        if not raw.startswith(b"PAR1") or not raw.endswith(b"PAR1"):
            raise ValueError("机构季报格式已变化")
        return bytes(raw)


def refresh_manager_sector(*, today: date | None = None, cache_dir: Path | None = None) -> str:
    """Freeze each accepted quarter separately. Never edit the old raw inputs."""
    from lei_signal.api.config import cache_root

    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    cache = cache_dir if cache_dir is not None else Path(cache_root()) / "manager_sector"
    context = manager_sector_context(today=today, cache_dir=cache)
    if context["status"] != "pending" or today.isoformat() < context["next_review_on"]:
        return context["status"]
    end = _next_end(date.fromisoformat(context["as_of"]))
    name = _quarter(end)
    target = cache / name
    if (
        cache.is_symlink()
        or target.exists()
        or target.is_symlink()
        or _BASELINE.with_name(f"manager-sector-history.{name}.v1.json").exists()
    ):
        return "pending"

    from .manager_sector_import import build_quarter

    baseline = json.loads(_BASELINE.read_text())
    # Reuse only the same industry definitions that reproduce the audited sample.
    maps = cache / "reference"
    if maps.is_symlink() or not all((maps / field).is_file() for field in _MAPS):
        return "pending"
    proof = build_quarter(maps, date(2026, 9, 30), date(2026, 12, 15))
    if proof["source"]["sha256"] != baseline["position_count_source"]["manifest_sha256"]:
        return "pending"

    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The normal observer runs frequently. One public fetch per day suffices.
    checked = cache / f"{name}.checked"
    if checked.is_symlink() or checked.is_file() and checked.read_text() >= today.isoformat():
        return "pending"
    checked.write_text(today.isoformat())
    year = end.year + int(end.month == 12)
    with TemporaryDirectory(dir=cache) as staging:
        folder = Path(staging) / name
        (folder / "13f_managers").mkdir(parents=True)
        for field in _MAPS:
            shutil.copyfile(maps / field, folder / field)
        (folder / "13f_managers" / f"{year}.parquet").write_bytes(_download(year))
        update = build_quarter(folder, end, today)
        row = update["quarters"][0]
        if not _comparable_sample(row, baseline):
            return "pending"
        update["source"]["artifact"] = str(target.resolve())
        (folder / "receipt.json").write_text(json.dumps(update, ensure_ascii=False))
        folder.rename(target)
    return (
        "updated"
        if manager_sector_context(today=today, cache_dir=cache)["quarter"] == name
        else "pending"
    )
