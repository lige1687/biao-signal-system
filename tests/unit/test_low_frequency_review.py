from datetime import UTC, datetime

import pandas as pd
import pytest

from lei_signal.copilot import low_frequency_review as review
from lei_signal.market_context.macro_historical_analogs import _completed_cn_panel
from lei_signal.portfolio import private_review_evidence as private


@pytest.mark.parametrize(
    "question",
    [
        "纳指现在值不值得在原定投之外额外投入？",
        "不要读我的持仓，半导体有机会吗",
        "去年我的半导体持仓是多少",
        "如果我买了半导体基金，是否重复",
        "分析朋友的账户持有半导体基金",
        "只查我持有的主动基金 123456",
        "他说“我手里的主动基金还有机会吗”",
        "公开分析我手里的主动基金",
    ],
)
def test_private_requires_explicit_current_scope(question, monkeypatch):
    monkeypatch.setattr(
        private, "private_review_evidence", lambda **kw: pytest.fail("private read")
    )
    with pytest.raises(ValueError):
        review.personal_review({"question": question})


def test_public_excludes_account_and_respects_known_at(monkeypatch):
    calls = []
    monkeypatch.setattr(
        private, "private_review_evidence", lambda **kw: pytest.fail("private read")
    )
    monkeypatch.setattr(review, "_public", lambda q, t: calls.append(t) or {"gaps_cn": []})
    q = "半导体出现机会时，我是不是已经重复持有太多？"
    result = review.public_supplement({"question": q}, {"status": "complete", "evidence": []})
    assert result["personal_read"] == "personal-review" and result["status"] == "partial"
    assert result["open_needs"][0]["status"] == "private_only"
    assert "account" not in result
    assert review.public_supplement({"question": q, "known_at": "2025-01-01"}, {}) == {}
    assert review.public_supplement({"question": "只查纳指半年的涨幅"}, {}) == {}
    assert calls == ["semi"]


@pytest.mark.parametrize(
    ("q", "topic"),
    [
        ("半导体出现机会时，我是不是已经重复持有太多？", "semi"),
        ("手里的主动基金，扣除费用后是否值得继续持有？", "active"),
        ("帮我核对我目前持有的纳指基金和原定投，需不需要额外投入？", "nasdaq"),
    ],
)
def test_explicit_private_scope(q, topic, monkeypatch):
    monkeypatch.setattr(private, "private_review_evidence", lambda *, topic: {"topic": topic})
    monkeypatch.setattr(review, "_public", lambda q, t: {"topic": t})
    data = review.personal_review({"question": q})
    assert data["account"] == {"topic": topic}
    assert ("low_frequency" in data) == (topic != "active")
    assert data["status"] == "partial"
    with pytest.raises(ValueError):
        review.personal_review({"question": q, "previous_question": "公开资料"})


def test_analog_only_mature_nonoverlap():
    def episode(day, dd):
        return {
            "date": day,
            "forward_outcomes": {
                "F": {
                    "120d": {
                        "anchor_date": day,
                        "end_date": "2025-07-01",
                        "max_drawdown_pct": dd,
                        "status": "mature",
                    }
                }
            },
        }

    data = {
        "episodes": [episode("2025-01-01", -7), episode("2025-02-03", -88)],
        "summary": {
            "F": {
                "120d": {
                    "nonoverlap_dates": ["2025-01-01"],
                    "nonoverlapping_count": 1,
                    "nonoverlap_positive_count": 1,
                    "nonoverlap_median_pct": 7,
                    "nonoverlap_worst_return_pct": 7,
                    "overlap_exclusions": 1,
                    "unconditional_base_rate": {
                        "base_count": 9,
                        "positive_count": 6,
                        "median_return_pct": 5,
                    },
                }
            }
        },
    }
    out = review._windows(data, "F")
    assert list(out) == ["半年"]
    assert out["半年"]["worst_drawdown_pct"] == -7
    assert out["半年"]["ordinary_n"] == 9


def test_incomplete_cn_session_only():
    frame = pd.DataFrame({"cn": [1, 2]}, index=pd.to_datetime(["2026-12-24", "2026-12-25"]))
    now = datetime(2026, 12, 25, 2, 30, tzinfo=UTC)
    assert _completed_cn_panel(frame, now).index[-1].day == 24
    assert len(frame) == 2
    assert _completed_cn_panel(frame, now.replace(hour=10)) is frame
    future = frame.rename(index={pd.Timestamp("2026-12-25"): pd.Timestamp("2026-12-28")})
    assert _completed_cn_panel(future, now) is future


def test_institution_only_does_not_swallow_unrelated_needs(monkeypatch):
    from lei_signal.copilot import manager_sector_history

    monkeypatch.setattr(
        manager_sector_history,
        "manager_sector_context",
        lambda: {"status": "ok", "as_of": "2025-03-31", "source": {"artifact": "private"}},
    )
    result = {"open_needs": [{"status": "unmatched"}], "evidence": []}
    out = review.public_supplement({"question": "美国机构科技行业持仓比例怎么变了？"}, result)
    assert out["open_needs"] == [] and "source" not in out["evidence"][0]["facts"]
    other = {"open_needs": [{"status": "unmatched"}], "evidence": []}
    assert review.public_supplement({"question": "美国机构行业持仓和欧洲汇率"}, other)["open_needs"]
    assert review.public_supplement({"question": "中国机构行业持仓"}, {}) == {}
