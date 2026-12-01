"""Freeze official ALFRED real-time periods for the semiconductor monthly inputs."""
import argparse
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import requests
from bs4 import BeautifulSoup

SERIES = ("CAPUTLG3344S", "CAPG3344S", "A34SNO", "A34SVS", "A34SUO", "A34SIS", "A34STI")


def collect(series, cutoff, dest):
    url = "https://alfred.stlouisfed.org/series/downloaddata"
    with requests.Session() as session:
        r = session.get(url, params={"seid": series}, timeout=25)
        r.raise_for_status()
        form = BeautifulSoup(r.content, "html.parser")
        dates = [t["value"] for t in form.select("#form_selected_vintage_dates option") if t["value"] <= cutoff]
        if not dates:
            raise ValueError(f"No documented editions for {series}")
        start = max("1990-01-01", form.select_one("#form_obs_start_date")["value"])
        end = min(cutoff, form.select_one("#form_obs_end_date")["value"])
        payload = {"form[units]": "lin", "form[obs_start_date]": start, "form[obs_end_date]": end,
                   "form[selected_vintage_dates][]": dates, "form[entered_vintage_dates]": "",
                   "form[file_type]": "1", "form[file_format]": "csv", "form[download_data]": ""}
        r = session.post(url, params={"seid": series}, data=payload, timeout=50)
        r.raise_for_status()
    with ZipFile(io.BytesIO(r.content)) as z:
        data = z.read("obs._by_real-time_period.csv")
    if data.splitlines()[0].decode().split(",") != ["period_start_date", series, "realtime_start_date", "realtime_end_date"]:
        raise ValueError(f"Unexpected columns for {series}")
    (dest / f"{series}.csv").write_bytes(data)
    return {"url": url + "?seid=" + series, "first_edition": min(dates), "last_edition": max(dates),
            "editions": len(dates), "sha256": hashlib.sha256(data).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--through", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if any(args.output.glob("*.csv")) or (args.output / "manifest.json").exists():
        raise SystemExit("Choose a new empty directory for a new edition.")
    manifest = {sid: collect(sid, args.through, args.output) for sid in SERIES}
    (args.output / "manifest.json").write_text(json.dumps({"through": args.through, "series": manifest}, indent=2) + "\n")
