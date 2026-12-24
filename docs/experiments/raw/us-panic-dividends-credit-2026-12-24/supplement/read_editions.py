"""Read only. Verify two matched archived editions, then look up existing results.

No price requests, experiments, policy optimization or new return calculations.
Run this file with Python 3.11 on the original mount. Output is JSON to stdout.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
SPECS = {
    "2020-03-12": [("2020-02-28", "2020-03-02"), ("2020-03-06", "2020-03-09")],
    "2022-06-13": [("2022-05-27", "2022-05-31"), ("2022-06-03", "2022-06-06")],
}


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse(path):
    return json.loads(path.read_text(encoding="utf-8"))


def archived_rows(root, ticker):
    origin = root / "primary" / ticker
    stamp = parse(origin.with_name(ticker + "-editions.json"))
    check(stamp["source"].endswith("?seid=" + ticker), ticker)
    with zipfile.ZipFile(origin.with_suffix(".zip")) as z:
        about = z.read("README.txt").decode("utf-8")
        raw = z.read("obs._by_real-time_period.csv")
    check(raw == origin.with_suffix(".csv").read_bytes(), "csv mismatch")
    for field in ("Series ID: " + ticker, "Percent", "Weekly, Ending Friday",
                  "Not Seasonally Adjusted", "maturities 20 years and"):
        check(field in about, field)
    versions = [pair[-1][1] for pair in SPECS.values()]
    check(stamp["selected_editions"] == versions, "wrong editions")
    check(about.split("Vintage Dates Specified:")[1].split()[1:-1] == versions,
          "not the specified historical editions")
    parser = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    check(parser.fieldnames == ["period_start_date", ticker, "realtime_start_date",
                                "realtime_end_date"], "unexpected archive layout")
    rows = [(i, r) for i, r in enumerate(parser, 2)]
    matched = {}
    for cutoff, wanted in SPECS.items():
        vintage = wanted[-1][-1]
        check(vintage < cutoff, "same-day data forbidden")
        eligible = [(i, r) for i, r in rows if r["period_start_date"] < cutoff
                    and r["realtime_start_date"] <= vintage <= (r["realtime_end_date"] or "9999-12-31")]
        eligible.sort(key=lambda p: p[1]["period_start_date"])
        check([(r["period_start_date"], r["realtime_start_date"]) for _, r in eligible[-2:]]
              == wanted, "mismatched weeks or edition starts")
        check([s for s in stamp["documented_editions"] if wanted[0][0] <= s < cutoff]
              == [date for _, date in wanted], "check for a newer release")
        matched[cutoff] = [(i, D(r[ticker])) for i, r in eligible[-2:]]
    return matched


def lookup(out, known):
    def rows(name):
        with (out / "results" / (name + ".csv")).open(encoding="utf8") as f:
            yield from csv.DictReader(f)

    events = list(rows("events"))
    check([r["event"] for r in events] == ["2001", "2008", "2020", "2022"], "event order")
    check([r["trigger"] for r in events] == ["2001-03-12", "2008-07-09", *SPECS],
          "decision cutoff")
    check(events[0]["recovery"] == "0.0" and all(r["proxy"] == "1" for r in events),
          "changed original conditions")
    # Original strings are ordered by episode. Preserve leading zeros.
    suffix = "".join("1" if known[key]["narrowed"] else "0" for key in SPECS)
    allowed = {"00" + suffix, "01" + suffix}  # 2008 undetermined
    joint = [(i, r) for i, r in enumerate(rows("joint"), 2)
             if r["signal"] == "true_dividend_unknown" and r["credit"] in allowed]
    bounds = list(rows("bounds"))
    summary = []
    for rate in ("0.0", "0.018"):
        for h in ("6", "12", "18"):
            keep = [(i, r) for i, r in joint if (r["rate"], r["h"]) == (rate, h)]
            check(len(keep) == len({(r["divs"], r["credit"]) for _, r in keep}) == 32,
                  "incomplete frozen grid")
            check(all(r["survives"] == "False" for _, r in keep), "unexpected pass")
            options = {}
            for i, r in keep:
                action = r["both"]
                value = {k: r[k] for k in ("avg", "vs_direct", "vs_monthly")}
                if action in options:
                    check(options[action]["values"] == value, "inconsistent duplicate")
                else:
                    options[action] = dict(first_csv_line=i, values=value)
            def score(action):
                return D(options[action]["values"]["avg"])
            old, = (r for r in bounds if (r["rate"], r["h"], r["scenario"], r["omit"])
                    == (rate, h, "paid_and_credit", "none"))
            summary.append(dict(rate=rate, months=h, prior_max=old["high"],
                                direct=old["direct"], monthly=old["monthly"],
                                least=min(options, key=score), most=max(options, key=score),
                                credit_only=sorted(allowed), options=options))
    return summary


def main():
    original = parse(BASE / "closure.json")
    out = Path(parse(BASE / "storage.json")["output"])
    supplement = out / "supplement"
    manifest = parse(HERE / "fingerprints.json")
    check(sha(BASE / "closure.json") == manifest["previous_closure"], "changed parent")
    for filename, expected in manifest["primary"].items():
        check(sha(supplement / "primary" / filename) == expected, filename)
    for filename, expected in original["files"].items():
        check(sha(out / "verified" / filename) == expected, filename)
    for filename, expected in original["code"].items():
        check(sha(BASE / filename) == expected, filename)
    check(sha(BASE.parents[1] / (BASE.name + ".md")) == original["report_sha256"], "report")
    hi, lo = [archived_rows(supplement, t) for t in ("WAAA", "WBAA")]
    known = {}
    for cutoff, pairs in SPECS.items():
        check([i for i, _ in hi[cutoff]] == [i for i, _ in lo[cutoff]], "row mismatch")
        gaps = [b - a for (_, a), (_, b) in zip(hi[cutoff], lo[cutoff])]
        known[cutoff] = dict(weeks_and_version_starts=pairs, lines=[i for i, _ in hi[cutoff]],
                             gaps_pp=list(map(str, gaps)), narrowed=gaps[1] < gaps[0])
    return dict(known=known, stored_results_only=lookup(out / "verified", known))


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
