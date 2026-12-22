import json
from datetime import datetime, timedelta

import pytest

from lei_signal.research import weekly_decision_record as r

SAT = datetime(2026, 12, 26, 10, tzinfo=r.SH)
SUN = SAT + timedelta(days=1)


def payload(arm, topic="broad", model="test"):
    x = dict(model=model, cutoff=SAT.isoformat(), sources="模拟资料", text="模拟首答")
    if arm in ("price", "full"):
        x["judgments"] = {m: dict(product=m, risk="未判", gain="未判") for m in r.TOPICS[topic]}
    return x


def test_no_backfill_and_no_cherry_picking(tmp_path):
    for arm in ("price", "counter", "full"):
        r._append(tmp_path, "broad", arm, payload(arm), SAT)
    with pytest.raises(ValueError):
        r._append(tmp_path, "broad", "full", payload("full"), SUN)
    r._append(tmp_path, "broad", "first", payload("first"), SUN)
    rows = r.status(tmp_path, SUN + timedelta(days=1))
    assert len(rows) == 12 and rows[0]["missing"] == [] and rows[0]["same_model_cutoff_product"]
    assert rows[0]["next_close"] == {"CN": "2026-12-28", "US": "2026-12-28"}
    assert rows[1]["status"] == "缺首答" and rows[3]["status"] == "待记录"
    f = tmp_path / r.WEEKS[0] / "broad/price.json"
    doc = json.loads(f.read_bytes())
    doc["payload"]["text"] = "改写"
    f.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        r.status(tmp_path, SUN)


def test_incomplete_first_is_preserved(tmp_path):
    for arm in ("price", "full", "first"):
        r._append(tmp_path, "nasdaq", arm, payload(arm, "nasdaq", model=arm), SUN)
    with pytest.raises(ValueError):
        r._append(tmp_path, "nasdaq", "counter", payload("counter"), SUN)
    row = r.status(tmp_path, SUN)[1]
    assert not row["same_model_cutoff_product"] and row["missing"] == ["counter"]
    assert row["status"] == "首答已存，资料不全"


def test_unverified_next_session_and_invalid_records(tmp_path):
    for when in [SAT - timedelta(days=1), SUN + timedelta(days=1), SUN + timedelta(days=28)]:
        with pytest.raises(ValueError):
            r._append(tmp_path, "broad", "first", payload("first"), when)
    invalid = payload("price")
    invalid["judgments"].pop("US")
    with pytest.raises(ValueError):
        r._append(tmp_path, "broad", "price", invalid, SUN)
    with pytest.raises(ValueError):
        r._append(tmp_path, "broad", "price", dict(payload("price"), cutoff=SUN.isoformat()), SAT)
    jan = SUN + timedelta(days=7)
    r._append(tmp_path, "broad", "first", payload("first"), jan)
    row = r.status(tmp_path, jan)[3]
    assert row["next_close"]["US"] == "2027-01-04"
    assert not row["same_model_cutoff_product"]
    assert row["missing"] == ["price", "full", "counter"]
