"""Same-close, independent review and display safeguards for the Nasdaq still."""

from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from lei_signal.api.close_sessions import last_possible_session
from lei_signal.copilot import decision_environment as env
from lei_signal.copilot import decision_figure, decision_questions, decision_review

NOW = datetime(2026, 12, 21, 17, tzinfo=UTC)
DAYS = [f"2026-12-{d}" for d in [11, 14, 15, 16, 17, 18]]


@pytest.mark.parametrize(
    "text,prior,expected",
    [
        ("纳指100现在危不危险？风险和机会区间合起来怎么看，给张图", None, "context"),
        ("风险有多大？图里解释一下。", "纳斯达克最近能定投吗", "plan"),
        ("只解释风险程度，图里讲清楚", "纳指100可以定投吗", "context"),
        ("纳指100的宏观指标组合怎么看？给张图", None, "context"),
        ("纳指100，加仓风险高吗，给个单图", None, "add"),
        ("纳指组合基金怎么看", None, None),
        ("纳指和标普风险程度怎么看", None, None),
        ("我的纳指账户风险高吗", None, None),
        ("纳指100的布林线离上下轨多远", None, None),
        ("纳斯达克综合风险高吗", None, None),
    ],
)
def test_single_subject_and_explain_only_requests(text, prior, expected):
    result = decision_questions.identify(text, prior)
    if expected is None:
        assert result is None
    else:
        assert result["key"] == "ndx" and result["action"] == expected and result["chart"]


@pytest.mark.parametrize("key", ["real_rate", "credit", "fear", "breadth"])
def test_display_bins_have_explicit_boundaries_no_trade_or_score(key):
    lo, hi = env.CUTS[key]
    values = [lo - 0.01, lo, (hi + lo) / 2, hi, hi + 0.01]
    expected = [0, 1, 1, 1, 2] if key == "breadth" else [0, 0, 1, 2, 2]
    for x, i in zip(values, expected, strict=True):
        assert env.band(key, x) == dict(low=lo, high=hi, index=i, labels=list(env.LABELS[key]))
    for invalid in (True, "0", None, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            env.band(key, invalid)


def test_match_existing_macro_groups_when_installed():
    # This observation library is optional. Do not import the research runner in the user path.
    lib = pytest.importorskip("lei_signal.market_context.macro_historical_analogs")
    for key, col in (("credit", "hy_oas"), ("real_rate", "dfii10"), ("fear", "vix")):
        low, high = env.CUTS[key]
        values = [low - 0.01, low, low + 0.01, high - 0.01, high, high + 0.01]
        levels = [env.band(key, v)["index"] for v in values]
        for v in values:
            label = env.band(key, v)["index"]
            traits = lib._us_regime_traits(pd.DataFrame({col: [*values, v]}))
            assert len(traits) == 1
            assert traits[0][1].tolist() == [i == label for i in levels] + [True]


def _rows():
    counts = [[day, 40.0, 20, 50] for day in DAYS]
    vol = [[day, 17.5] for day in DAYS]
    return (
        {
            "breadth": dict(
                unit="%",
                window=counts,
                as_of=DAYS[-1],
                first=counts[0][:2],
                value=40.0,
                above=20,
                eligible=50,
            ),
            "fear": dict(unit="点", window=vol, as_of=DAYS[-1], first=vol[0][:], value=17.5),
        },
        [[d, 101.0] for d in DAYS],
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda f, p: f["breadth"].update(eligible=51),
        lambda f, p: f["breadth"]["window"][2].__setitem__(1, 39.5),
        lambda f, p: f["breadth"]["window"][3].__setitem__(3, 0),
        lambda f, p: f["fear"].update(as_of=DAYS[-2]),
        lambda f, p: f["fear"].update(unit="%"),
        lambda f, p: f["fear"]["window"][2].__setitem__(1, True),
        lambda f, p: f["fear"]["window"][2].__setitem__(1, float("nan")),
        lambda f, p: f["fear"]["window"].pop(3),
        lambda f, p: p[2].__setitem__(0, DAYS[1]),
    ],
)
def test_no_mixed_week_or_invented_counts(change):
    facts, prices = _rows()
    env.validate_window(facts, prices)
    change(facts, prices)
    with pytest.raises(ValueError):
        env.validate_window(facts, prices)


def test_a_common_gap_in_all_three_series_is_still_a_gap():
    facts, prices = _rows()
    prices[0][0] = "2026-12-10"
    for f in facts.values():
        f["first"][0] = f["window"][0][0] = prices[0][0]
    with pytest.raises(ValueError):
        env.validate_window(facts, prices)


def test_incomplete_sources_degrade_separately(tmp_path, monkeypatch):
    facts, prices = _rows()
    sample = dict(curves={"price": prices}, facts={}, expected_close=DAYS[-1], gaps=[])
    monkeypatch.setattr(env, "_fear", lambda *_: facts["fear"])
    env.add_context(sample, tmp_path, NOW)
    assert sample["facts"] == {"fear": facts["fear"]} and len(sample["gaps"]) == 1
    assert "未核齐" in sample["gaps"][0]


def test_same_completed_close_required_for_local_feeds():
    env._timestamp("2026-12-19T11:00:00+08:00", NOW, DAYS[-1])
    for bad in ("2026-12-17T23:00:00+00:00", "2026-12-21T18:00:00+00:00", "2026-12-19T11:00:00"):
        with pytest.raises(ValueError):
            env._timestamp(bad, NOW, DAYS[-1])


def _case():
    obj = {
        "scope": dict(key="ndx", counter_only=False, action="plan"),
        "digest": "case",
        "expected_close": DAYS[-1],
        "facts": {
            k: {"use": "price" if k == "price" else "context", "as_of": DAYS[-1]} for k in env.JOINT
        },
        "curves": {k: [] for k in ("price", "erp", "credit", "real_rate")},
        "valuation": {"examples": []},
    }
    obj["facts"]["release"] = {"use": "original", "published": DAYS[0]}
    assessment = dict(
        case="case",
        risk="额外加买风险偏高",
        stress="暂未见普遍紧张",
        together="企业借钱压力减轻，但实际利率还很高。",
        watch="波动再升时要重看。",
        checked_refs=list(obj["facts"]),
    )
    return obj, assessment


def test_plan_requires_controller_signoff_never_fills_automatic_verdict():
    packet, draft = _case()
    view = {"evidence": ["credit"]}
    plan = decision_figure.figure_plan(packet, view)
    assert plan["review_assessment"]["case"] == packet["digest"]
    assert not any(v for k, v in plan["review_assessment"].items() if k != "case")
    assert set(plan["assessment_to_check"]) == env.JOINT
    assert not plan["illustration"]["checked_refs"]
    assert decision_review._assessment(packet, None, True) is None
    approved = decision_review._assessment(packet, draft, True)
    assert approved["risk"] == draft["risk"]
    assert "review_assessment" not in decision_figure.figure_plan(
        packet, dict(view, assessment=approved)
    )
    del packet["facts"]["fear"]
    assert "review_assessment" not in decision_figure.figure_plan(packet, view)


@pytest.mark.parametrize(
    "change",
    [
        lambda p, a: p["facts"]["breadth"].update(as_of=DAYS[0]),
        lambda p, a: p["facts"].pop("fear"),
        lambda p, a: p["facts"]["release"].update(use="lead"),
        lambda p, a: p["scope"].update(key="spx"),
        lambda p, a: p["scope"].update(action="context"),
        lambda p, a: p["scope"].update(counter_only=True),
        lambda p, a: a.update(case="unrelated"),
        lambda p, a: a["checked_refs"].remove("credit"),
        lambda p, a: a["checked_refs"].append("fear"),
        lambda p, a: a.update(stress="保证不会有危机"),
        lambda p, a: a.update(watch="风险评分七分"),
        lambda p, a: a.update(together="实际利率8%，必定要跌。"),
        lambda p, a: a.update(risk="估值已经便宜"),
    ],
)
def test_no_unsupported_aggregate(change):
    packet, draft = _case()
    with pytest.raises(ValueError):
        decision_review._assessment(packet, draft, None)
    change(packet, draft)
    with pytest.raises(ValueError):
        decision_review._assessment(packet, draft, True)


def test_history_needs_the_actual_intermediate_path_and_dates():
    current = date(2025, 5, 7)
    rows = []
    for i in range(64):
        rows.append([str(current), 90.0 if i == 30 else (110.0 if i == 63 else 100.0)])
        current += timedelta(days=1)
        while last_possible_session(current, env.NY.key) != current:
            current += timedelta(days=1)
    summary = dict(
        day=rows[0][0],
        through=rows[-1][0],
        start_close=100,
        end_close=110,
        change=10,
        max_drawdown=-10,
    )
    env.verify_path(rows, summary)
    for bad in (
        rows[:-1],
        [*rows[:30], rows[29], *rows[31:]],
        [*rows[:30], [rows[30][0], 80.0], *rows[31:]],
    ):
        with pytest.raises(ValueError):
            env.verify_path(bad, summary)
