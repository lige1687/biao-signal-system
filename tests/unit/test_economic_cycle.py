import pandas as pd
import pytest

from lei_signal.strategy_lab.economic_cycle import describe, financing, latest_per_edition


def vintages():
    return pd.DataFrame(
        [
            {
                "REF_AREA": "USA",
                "FREQ": "M",
                "MEASURE": "LI_AA",
                "UNIT_MEASURE": "IX",
                "ACTIVITY": "_T",
                "UNIT_MULT": 0,
                "OBS_STATUS": "A",
                "EDITION": edition,
                "TIME_PERIOD": str(t),
                "OBS_VALUE": v,
            }
            for edition, values in [(202204, [99, 98, 99, 101]), (202205, [102, 100, 101, 100, 98])]
            for t, v in zip(
                pd.period_range("2021-12", periods=len(values), freq="M"), values, strict=True
            )
        ]
    )


def test_within_edition_change_uses_the_vintage_not_updated_history():
    df = vintages()
    result = latest_per_edition(df.iloc[::-1])
    assert result.change.to_list() == [2, -2]
    assert latest_per_edition(df.iloc[:4]).iloc[0].equals(result.iloc[0])
    assert describe(100, 0) == "处在长期趋势，较三个月前持平"


def test_block_conflicting_units_and_missing_observations():
    df = vintages()
    for bad in [
        pd.concat([df, df.iloc[:1]]),
        df.drop(2),
        df.assign(MEASURE="LI"),
        df.assign(EDITION=202101),
    ]:
        with pytest.raises(ValueError):
            latest_per_edition(bad)


def test_borrowing_uses_same_dates_and_sign_and_never_fills_a_skipped_month():
    q = pd.DataFrame(
        {"gov": [2, 3, 1.5, 1.6], "corp": [3, 4, 3.1, 3.1]},
        index=pd.to_datetime(["2022-01-28", "2022-03-31", "2022-04-29", "2022-05-31"]),
    )
    x = financing(q)
    assert x.iloc[2].opposite == 1 and x.iloc[2].ds == 0.6
    assert pd.isna(x.iloc[-1].opposite)
    assert financing(q.iloc[:3], month_ends=False).iloc[0].dc == 0.1
    with pytest.raises(ValueError):
        financing(q, month_ends=False)
