"""The only file needed for an anonymous question is the corresponding initial record."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from lei_signal.research import horizon_practice as practice


def fixture(root, monkeypatch, key, **parts):
    def put(path, obj):
        path.parent.mkdir(exist_ok=True)
        b = json.dumps(obj).encode()
        path.write_bytes(b)
        return hashlib.sha256(b).hexdigest()

    manifest = {}
    for kind, value in parts.items():
        manifest[kind] = put(root / kind / (key + ".json"), dict(stage=kind, key=key, body=value))
    index = dict(study=practice.STUDY, cases={key: manifest})
    monkeypatch.setattr(practice, "INDEX", put(root / "index.json", index))


def facts():
    return dict(
        monthly=dict(
            as_of="2020-04-01",
            gap=-0.11,
            change20=0.12,
            downside_percentile=0.85,
            bulletin=None,
            economy=None,
            quotes=[0, 1, 1],
        )
    )


def meeting():
    return dict(release="2022-11-02", MP1=-0.005, MP2=-0.04, SP500=0.72)


def test_undated_month_has_no_answers_or_date(tmp_path, monkeypatch):
    fixture(tmp_path, monkeypatch, "CN-2020-04", facts=facts())
    text = practice.practice(tmp_path, "CN", "2020-04", horizons=(1, 6, 12))
    assert "半年" in text and "一年" in text and "缺少" in text
    assert not any(x in text for x in ("沪深", "2020", "11.00%", "揭晓", "模型估计"))
    known = practice.practice(tmp_path, "CN", "2020-04", "facts", horizons=(1, 6))
    assert "2020-04-01" in known and "-11.00%" in known


def test_no_reading_return_or_press_conference_at_statement_time(tmp_path, monkeypatch):
    key = "CN-fed-2022-11-02"
    facts = meeting()
    before = dict(
        reaction="2022-11-03",
        previous="2022-11-02",
        initial=0.01,
        up=True,
        later=dict(conference=1, combinedMP2=0.03, overall=-1.78),
    )
    actual = dict(start="2022-11-04", end="2022-12-05", low=-0.01, net=0.053, profit=True)
    fixture(tmp_path, monkeypatch, key, facts=facts, forecast=before, outcome=actual)
    received = []
    original = Path.read_bytes

    def watch(path):
        received.append(path.relative_to(tmp_path).parts[0])
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", watch)

    def run(stage):
        return practice.practice(tmp_path, "CN", "2022-11-02", stage, topic="fed")

    assert "2022" not in run("blind") and received == ["index.json", "facts"]
    received.clear()
    start = run("facts")
    assert "0.72%" in start and "1.78%" not in start and "2022-11-03" not in start
    assert received == ["index.json", "facts"]
    received.clear()
    response = run("forecast")
    assert received == ["index.json", "facts", "forecast"]
    assert "整段股价方向与最初相反" in response and "5.30%" not in response
    assert "2022-11-04" not in response and "2022-11-03" in response
    assert "5.30%" in run("outcome")
    (tmp_path / "outcome" / (key + ".json")).write_text("{}")
    assert run("forecast") == response
    with pytest.raises(ValueError, match="内容已有变化"):
        run("outcome")


def test_direction_flip_and_invariant_claim_are_visible():
    def examples(earn):
        return [
            dict(asof=f"201{i}-01-01", start=f"201{i}-01-02", end=f"201{i}-07-02", net=x, low=-0.02)
            for i, x in enumerate(earn)
        ]

    prior = dict(
        n=4,
        events=2,
        median=0,
        q1=-0.03,
        q3=0.03,
        worst_start="2012-01-02",
        worst_end="2012-07-02",
        worst_low=-0.02,
        worst_net=-0.01,
        last_end="2016-07-02",
        cohorts=dict(early=examples([0.1, -0.01, 0.02]), recent=examples([-0.02, -0.01, 0.01])),
    )
    rows = dict(all=prior, trend=prior, both=prior)
    result = practice._historical(6, rows, "2020-01-01", True)
    assert "方向不可靠" in "".join(result)
    with pytest.raises(ValueError):
        practice._historical(6, rows, "2016-07-02", True)
    model = dict(
        gain6=dict(
            answers=[0.7, 0.6, 0.61],
            separates=False,
            consistent=True,
            rate=0.6,
            market=0.58,
            news=0.62,
            retained=None,
        )
    )
    notes = "".join(practice._review_model(6, model))
    assert "不能区分" in notes and "预计盈利" not in notes


def test_unstable_call_never_removes_a_risk(tmp_path, monkeypatch):
    model = dict(
        loss3=dict(
            answers=[0.24, 0.15, 0.14],
            separates=True,
            consistent=False,
            rate=0.18,
            market=0.12,
            news=0.2,
            retained=None,
        )
    )
    result = "".join(practice._review_model(3, model))
    assert "两者意见相反" in result and "不能把分歧当安全" in result
    assert "三次方向相同" not in result


@pytest.mark.parametrize(
    "period,horizons,topic",
    [
        ("2020-04", (5,), "month"),
        ("2020-04", (True,), "month"),
        ("2020-04/..", (1,), "month"),
        ("2022-11-02", (6,), "fed"),
        ("2022-11-31", (), "survey"),
        ("2022-11-02", (), "other"),
    ],
)
def test_bad_range_or_archive_name(tmp_path, period, horizons, topic):
    with pytest.raises(ValueError):
        practice.practice(tmp_path, "US", period, topic=topic, horizons=horizons)
