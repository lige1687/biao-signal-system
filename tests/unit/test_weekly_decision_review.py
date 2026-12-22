"""Closed examples only. No writes into the actual four weekends."""

from datetime import datetime, timedelta

import pytest

from lei_signal.research import weekly_decision_record as r
from lei_signal.research import weekly_decision_review as review

WEEK = r.WEEKS[0]
SAT = datetime(2026, 12, 26, 9, tzinfo=r.SH)
MON = SAT + timedelta(days=2)
OK = {k: k != "major_error" for k in review.REVIEW}
GOOD = {k: not k.startswith("needed") for k in review.FEEDBACK}


def first(root, topic, *, counter=True):
    for arm in ("counter", "first") if counter else ("first",):
        payload = dict(
            model="模拟",
            cutoff=SAT.isoformat(),
            sources="模拟原件",
            text="仅供测试，不能当成已发给本人",
        )
        r._append(root, topic, arm, payload, SAT)


def test_do_not_infer_a_miss_or_an_outcome_from_absence(tmp_path):
    before = review.status(tmp_path, SAT - timedelta(days=1))
    assert before["planned"] == 12 and before["reviewed"] == before["known_weeks"] == 0
    assert before["weeks"][0]["answers"][0]["status"] == "未到周末"
    assert not list(tmp_path.iterdir())
    assert review.status(tmp_path, SAT)["weeks"][0]["answers"][0]["status"] == "本周待记录"
    with pytest.raises(ValueError):
        review.append(tmp_path, WEEK, "broad", "absence", {"asked": False}, SAT)
    with pytest.raises(ValueError):
        review.append(tmp_path, WEEK, "broad", "review", OK, MON)
    review.append(tmp_path, WEEK, "broad", "absence", {"asked": False}, MON)
    review.append(tmp_path, WEEK, "nasdaq", "absence", {"asked": True}, MON)
    row = review.status(tmp_path, MON)["weeks"][0]
    assert [a["status"] for a in row["answers"]] == ["未问", "缺答", "未留首答，原因待核"]
    assert row["smooth"] is None


def test_smooth_week_is_not_independent_evidence_or_accurate_data(tmp_path):
    first(tmp_path, "broad", counter=False)
    with pytest.raises(ValueError):
        review.append(tmp_path, WEEK, "broad", "review", OK, MON)
    with pytest.raises(ValueError):
        review.append(tmp_path, WEEK, None, "feedback", GOOD, MON)
    with pytest.raises(ValueError):
        review.append(tmp_path, WEEK, "broad", "absence", {"asked": True}, MON)
    review.append(tmp_path, WEEK, "broad", "review", {**OK, "independent": False}, MON)
    first(tmp_path, "nasdaq")
    first(tmp_path, "semiconductor")
    digest = r._read(tmp_path, WEEK, "nasdaq")["first"]["digest"]
    review.append(tmp_path, WEEK, "nasdaq", "review", OK, MON)
    review.append(tmp_path, WEEK, "semiconductor", "review", {**OK, "comparison": False}, MON)
    assert review.status(tmp_path, MON)["weeks"][0]["feedback_status"] == "待反馈"
    review.append(tmp_path, WEEK, None, "feedback", GOOD, MON)
    err = {**OK, "major_error": True, "facts_checked": False}
    review.append(tmp_path, WEEK, "nasdaq", "review", err, MON)
    verify = review.status(tmp_path, MON)
    assert verify["known_weeks"] == verify["smooth_weeks"] == 1
    assert verify["reviewed"] == 3 and verify["clear"] == 2
    assert verify["independent"] == verify["verified_sources"] == 2
    assert verify["material_errors"] == 1
    assert r._read(tmp_path, WEEK, "nasdaq")["first"]["digest"] == digest


def test_only_explicit_feedback_counts_and_disagreement_is_visible(tmp_path):
    for topic in r.TOPICS:
        first(tmp_path, topic)

    def feedback(values):
        review.append(tmp_path, WEEK, None, "feedback", values, MON)
        return review.status(tmp_path, MON)["weeks"][0]

    row = feedback({"needed_search": False})
    assert row["feedback_status"] == "部分反馈"
    assert row["smooth"] is None and row["feedback"]["within_ten"] is None
    row = feedback({**GOOD, "needed_explanation": True})
    assert row["smooth"] is False
    row = feedback({"needed_explanation": False})
    assert row["conflicts"] == ["needed_explanation"] and row["smooth"] is None
    assert review.status(tmp_path, MON)["known_weeks"] == 0
    for invalid in ({}, {"within_ten": 1}, {"notes": "不存聊天原文"}, {"clear_choice": None}):
        with pytest.raises(ValueError):
            feedback(invalid)


def test_no_cross_week_copy_or_backdating(tmp_path):
    for topic in r.TOPICS:
        first(tmp_path, topic)
    earlier = SAT - timedelta(seconds=1)
    with pytest.raises(ValueError):
        review.append(tmp_path, WEEK, "broad", "review", OK, earlier)
    with pytest.raises(ValueError):
        review.append(tmp_path, r.WEEKS[1], None, "feedback", GOOD, MON)
    with pytest.raises(ValueError):
        review.append(tmp_path, WEEK, "nasdaq", "feedback", GOOD, MON)
    with pytest.raises(ValueError):
        review.append(tmp_path, WEEK, "broad", "review", {"major_error": False}, MON)
    review.append(tmp_path, WEEK, None, "feedback", GOOD, MON)
    f = next((tmp_path / WEEK / "week" / "feedback").glob("*.json"))
    f.write_text(f.read_text().replace('"needed_search": false', '"needed_search": true'))
    with pytest.raises(ValueError):
        review.status(tmp_path, MON)
