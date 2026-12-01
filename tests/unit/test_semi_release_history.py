import pandas as pd
import pytest

from lei_signal.strategy_lab.semi_release_history import _asof_series, align_releases
from lei_signal.strategy_lab.semi_capital_cycle_audit import _simulate_timing


def test_later_revision_cannot_enter_an_earlier_decision():
    df = pd.DataFrame({"period_start_date": pd.to_datetime(["2018-05-01", "2018-05-01"]),
                       "realtime_start_date": pd.to_datetime(["2022-08-16", "2024-06-28"]),
                       "realtime_end_date": pd.to_datetime(["2024-06-27", None]), "capu": [86.8, 83.1]})
    assert _asof_series(df, "capu", pd.Timestamp("2018-07-01")).empty
    assert _asof_series(df, "capu", pd.Timestamp("2023-12-15")).iloc[-1] > 84
    assert _asof_series(df, "capu", pd.Timestamp("2024-07-01")).iloc[-1] < 84
    idx = pd.to_datetime(["2022-08-16", "2022-08-17", "2022-08-18"])
    dates = align_releases(pd.DataFrame({"capu": [86.8]}, index=idx[:1]), idx, idx[1])
    assert dates["capu"].isna().tolist() == [True, False, True]


def test_missing_editions_never_become_a_fully_invested_control():
    idx = pd.bdate_range("2000-01-01", periods=75)
    prices = pd.Series(100.0, index=idx)
    weights = pd.Series(float("nan"), index=idx)
    assert _simulate_timing(prices, weights)["coverage_start"] is None
    weights.iloc[10:] = 0.0
    prices.iloc[11:] = 90
    result = _simulate_timing(prices, weights, fee_one_way=0)
    assert result["coverage_start"] == str(idx[10].date())
    assert result["strat"]["mdd"] == -10
    weights.iloc[20] = float("nan")
    with pytest.raises(ValueError, match="缺口"):
        _simulate_timing(prices, weights)
