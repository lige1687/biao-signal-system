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


def test_weekly_is_public_with_only_an_explicit_private_followup(monkeypatch):
    monkeypatch.setattr(private, "private_review_evidence", lambda **kw: pytest.fail("private"))
    facts = {"conditions": [{"as_of": "2026-12-24"}], "gaps_cn": []}
    monkeypatch.setattr(review, "_public", lambda q, t: facts)
    clause = "这周有什么值得关注的机会和风险"
    account = "结合我的持仓看看"
    request = {"question": clause + "，" + account}
    result = {"open_needs": [{"text": part, "status": "unmatched"} for part in (clause, account)]}
    out = review.public_supplement(request, result)
    assert out["low_frequency"] == facts
    assert out["status"] == "partial" and out["personal_read"] == "personal-review"
    assert [i["status"] for i in out["open_needs"]] == ["private_only"]
    assert len(out["evidence"]) == 1 and out["distinct_calls"] == 1
    other = {"text": "以及欧洲汇率", "status": "unmatched"}
    result = review.public_supplement(
        {"question": clause + "，以及欧洲汇率"}, {"open_needs": [other]}
    )
    assert result["open_needs"] == [other] and "personal_read" not in result
    assert review.public_supplement({"question": clause}, {})["status"] == "complete"
    facts["gaps_cn"].append("美国资料过期。")
    gap = review.public_supplement({"question": clause}, {})
    assert gap["status"] == "partial" and len(gap["open_needs"]) == 1
    assert review.public_supplement({"question": "上周有哪些机会和风险"}, {}) == {}
    assert review.public_supplement({"question": "这周工作的机会和风险"}, {}) == {}


@pytest.mark.parametrize(
    "question",
    [
        "请勿读取我的持仓，评估这周市场机会和风险。",
        "别再查看我的账户，纳指半年有机会吗？",
        "不要调取我的持仓，请分析半导体。",
        "请不使用我的持仓，纳指怎么看",
        "这是我的持仓说明。",
        "我想定投纳指，要注意什么机会和风险？",
        "帮我看看纳指基金适合定投吗",
        "我应该定投还是一次买纳指基金",
        '他说"我的持仓中有几只半导体基金"',
        "我想知道半导体基金持仓比例",
        "我能否加买纳指，定投还要继续吗",
    ],
)
def test_plan_questions_do_not_imply_existing_holdings(question, monkeypatch):
    monkeypatch.setattr(private, "private_review_evidence", lambda **kw: pytest.fail("private"))
    with pytest.raises(ValueError):
        review.personal_review({"question": question})


def test_weekly_keeps_research_limits_and_the_survey_gap(monkeypatch):
    from lei_signal.copilot import manager_sector_history as managers
    from lei_signal.market_context import macro_sentiment_context as sentiment

    monkeypatch.setattr(sentiment, "build_macro_sentiment_context", lambda **kw: {"lenses": {}})
    monkeypatch.setattr(review, "_valuation", lambda *args: [])
    monkeypatch.setattr(review, "_history", lambda *args: [])
    monkeypatch.setattr(managers, "manager_sector_context", lambda: {"status": "ok"})
    pack = review._public("这周有什么值得关注的机会和风险", "overview")
    assert any("个人投资者调查" in item for item in pack["gaps_cn"])
    assert any("波动大小" in item for item in pack["research_limits_cn"])
    assert any("新钱" in item for item in pack["research_limits_cn"])
    assert not any("公告前" in item for item in pack["research_limits_cn"])
    chip = review._public("半导体有哪些机会", "semi")
    assert any("公告前" in item for item in chip["research_limits_cn"])
