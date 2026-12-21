from __future__ import annotations

import json

import pytest

from lei_signal.fundamentals.otc_channels import (
    parse_guangfa,
    parse_howbuy,
    parse_southern,
)

HOWBUY_OPEN = (
    'success_jsonpCallback({"code": "0000", "body": {"fofLockMemo": null, "feeRateMethod": "1", '
    '"discount": "0.10000000", "rateSection": "0元~100万元", "feeRate": "1.20%", '
    '"allowSg": "1", "minFreeRate": "0.12%", "allowSh": "1", "allowDt": "1", "isFree": "0", '
    '"fundNewFlag": "0", "ipoStartDt": "20090728", "subFeeRate": "1.20%", '
    '"maxSumAmt": "99999999999999.00000", "canCreateSPPlan": "1", "redeemDiscount": "1.50%", '
    '"minAppAmt": "5", "isHowbuySign": "1", "allowRg": "0", "rateList": ['
    '{"rateType": "5", "discount": "0.10000000", "rate": "0.0012000000000000"}, '
    '{"rateType": "6", "discount": "0.10000000", "rate": "0.0012000000000000"}, '
    '{"rateType": "1", "discount": "0.10000000", "rate": "0.0012000000000000"}, '
    '{"rateType": "2", "discount": "0.10000000", "rate": "0.0012000000000000"}], '
    '"constantFee": null, "fundStat": "0", "ipoEndDt": "20090828", "originalRate": "0.01200000", '
    '"fundOpenflag": "0"}, "desc": "成功", "timestampServer": "1797825860214"})'
)

HOWBUY_LIMITED_ZERO_FEE = (
    'success_jsonpCallback({"code": "0000", "body": {"fofLockMemo": null, "feeRateMethod": "1", '
    '"discount": "1", "rateSection": "0元~999999999万元", "feeRate": "0.00%", '
    '"allowSg": "1", "minFreeRate": null, "allowSh": "1", "allowDt": "1", "isFree": "1", '
    '"fundNewFlag": "0", "ipoStartDt": "20141020", "subFeeRate": "0.00%", "maxSumAmt": "5.00000", '
    '"canCreateSPPlan": "0", "redeemDiscount": "1.50%", "minAppAmt": "5", "isHowbuySign": "1", '
    '"allowRg": "0", "rateList": ['
    '{"rateType": "5", "discount": "1", "rate": "0E-8"}, '
    '{"rateType": "6", "discount": "1", "rate": "0E-8"}, '
    '{"rateType": "1", "discount": "1", "rate": "0E-8"}, '
    '{"rateType": "2", "discount": "1", "rate": "0E-8"}], '
    '"constantFee": null, "fundStat": "0", "ipoEndDt": "20141107", "originalRate": "0E-8", '
    '"fundOpenflag": "0"}, "desc": "成功", "timestampServer": "1797825860207"})'
)

HOWBUY_T035 = (
    'success_jsonpCallback({"code": "T035", "body": null, "desc": "基金信息错误", '
    '"timestampServer": "1797825860168"})'
)

SOUTHERN_SAMPLE = json.dumps(
    {
        "code": "ETS-5BP00000",
        "message": "操作成功",
        "data": {
            "currentDate": "2026年12月21日",
            "fundlist": [
                {
                    "transactionState": 0,
                    "status": 1,
                    "id": 1,
                    "fundCode": "202001",
                    "fundName": "南方稳健成长混合",
                    "sgStatus": "1",
                    "shStatus": 1,
                    "dtStatus": 1,
                    "zhrStatus": 1,
                    "zhcStatus": 1,
                    "remark": "",
                },
                {
                    "transactionState": 0,
                    "status": 1,
                    "id": 18,
                    "fundCode": "202015",
                    "fundName": "南方沪深300ETF联接A",
                    "sgStatus": "1",
                    "shStatus": 1,
                    "dtStatus": 1,
                    "zhrStatus": 1,
                    "zhcStatus": 1,
                    "remark": "本基金后端份额不支持转换。",
                },
                {
                    "transactionState": 0,
                    "status": 1,
                    "id": 592,
                    "fundCode": "016452",
                    "fundName": "南方纳斯达克100指数发起（QDII）A",
                    "sgStatus": "1",
                    "shStatus": 1,
                    "dtStatus": 1,
                    "zhrStatus": 1,
                    "zhcStatus": 1,
                    "remark": "1、自2026年7月9日起，本基金A类份额的申购（含定投）限额调整为10元。"
                    "2、转换业务参考亚洲美元债基金、"
                    "南方天天利货币市场基金、南方收益宝货币市场基金。",
                },
                {
                    "transactionState": 0,
                    "status": 1,
                    "id": 721,
                    "fundCode": "021000",
                    "fundName": "南方纳斯达克100指数发起（QDII）I",
                    "sgStatus": "1",
                    "shStatus": 1,
                    "dtStatus": 1,
                    "zhrStatus": 1,
                    "zhcStatus": 1,
                    "remark": "1、自2026年7月21日起，本基金I类份额的申购（含定投）限额调整为200元。"
                    "2、转换业务参考亚洲美元债基金、"
                    "南方天天利货币市场基金、南方收益宝货币市场基金。",
                },
            ],
        },
    },
    ensure_ascii=False,
)

GF_CAPPED = (
    '{"CUSTTYPE":"1","FUNDCODE":"021778","MAX_ALLOT_BALA":"200","MIN_ALLOT_BALA":"10","SPEC":1}'
)
GF_NULL_MAX = (
    '{"CUSTTYPE":"1","FUNDCODE":"270001","MAX_ALLOT_BALA":null,"MIN_ALLOT_BALA":"1","SPEC":1}'
)


def _howbuy_wrap(payload: dict) -> str:
    return f"success_jsonpCallback({json.dumps(payload, ensure_ascii=False)})"


def _southern_wrap(
    rows: list[dict], current_date: str = "2026年12月21日", code: str = "ETS-5BP00000"
) -> str:
    return json.dumps(
        {"code": code, "message": "ok", "data": {"currentDate": current_date, "fundlist": rows}},
        ensure_ascii=False,
    )


def test_howbuy_open_sample_and_band_boundaries():
    res = parse_howbuy("110022", HOWBUY_OPEN)
    assert res == {
        "code": "110022",
        "channel": "好买基金",
        "state": "open",
        "cap_yuan": None,
        "unlimited": False,
        "minimum_yuan": 5.0,
        "dca": True,
        "dca_minimum_yuan": None,
        "fees": {
            "standard": "1.20%",
            "band": "0元~100万元",
            "payment_rates": {
                "银行卡申购": "0.12%",
                "活期申购": "0.12%",
                "银行卡定投": "0.12%",
                "活期定投": "0.12%",
            },
        },
        "warnings": ["未明确标注不限额，未把极大数值当作实际额度。"],
    }
    assert parse_howbuy("110022", HOWBUY_OPEN, amount=0)["fees"]["standard"] == "1.20%"
    assert parse_howbuy("110022", HOWBUY_OPEN, amount=999_999.99)["fees"]["standard"] == "1.20%"

    out_of_band = parse_howbuy("110022", HOWBUY_OPEN, amount=1_000_000)
    assert out_of_band["fees"] == {"standard": None, "band": "0元~100万元", "payment_rates": {}}
    assert any("区间" in w for w in out_of_band["warnings"])


def test_howbuy_limited_and_zero_fees():
    res = parse_howbuy("000834", HOWBUY_LIMITED_ZERO_FEE)
    assert res["state"] == "limited"
    assert res["cap_yuan"] == 5.0
    assert res["unlimited"] is False
    assert res["minimum_yuan"] == 5.0
    assert res["dca_minimum_yuan"] is None
    assert res["fees"]["standard"] == "0.00%"
    assert res["fees"]["payment_rates"] == {
        "银行卡申购": "0.00%",
        "活期申购": "0.00%",
        "银行卡定投": "0.00%",
        "活期定投": "0.00%",
    }
    assert any("周期" in w for w in res["warnings"])


def test_howbuy_errors_and_validation():
    with pytest.raises(ValueError):
        parse_howbuy("000001", HOWBUY_T035)
    with pytest.raises(ValueError):
        parse_howbuy("12345", HOWBUY_OPEN)
    with pytest.raises(ValueError):
        parse_howbuy("110022", "otherCallback({})")
    with pytest.raises(ValueError):
        parse_howbuy("110022", HOWBUY_OPEN + "; alert(1)")
    with pytest.raises(ValueError):
        parse_howbuy("110022", HOWBUY_OPEN, amount=-1)

    base = json.loads(HOWBUY_OPEN[len("success_jsonpCallback(") : -1])
    bad_sign = json.loads(json.dumps(base))
    bad_sign["body"]["isHowbuySign"] = "0"
    with pytest.raises(ValueError):
        parse_howbuy("110022", _howbuy_wrap(bad_sign))

    mismatch = json.loads(json.dumps(base))
    mismatch["body"]["fundCode"] = "999999"
    with pytest.raises(ValueError):
        parse_howbuy("110022", _howbuy_wrap(mismatch))

    matched = json.loads(json.dumps(base))
    matched["body"]["fundCode"] = "110022"
    matched["body"]["allowSg"] = "0"
    matched["body"]["allowDt"] = "0"
    suspended = parse_howbuy("110022", _howbuy_wrap(matched))
    assert suspended["state"] == "suspended"
    assert suspended["dca"] is False

    neg_rate = json.loads(json.dumps(base))
    neg_rate["body"]["rateList"][0]["rate"] = "-0.001"
    with pytest.raises(ValueError):
        parse_howbuy("110022", _howbuy_wrap(neg_rate))


def test_southern_public_sample():
    res = parse_southern(SOUTHERN_SAMPLE, "2026-12-21")
    assert set(res) == {"202001", "202015", "016452", "021000"}
    assert res["202001"]["channel"] == "南方基金官网"
    assert res["202001"]["state"] == "open"
    assert res["202001"]["cap_yuan"] is None
    assert res["202001"]["unlimited"] is False
    assert res["202001"]["dca"] is True
    assert res["202001"]["fees"] == {}
    assert res["202015"]["state"] == "open"
    assert res["202015"]["note"] == "本基金后端份额不支持转换。"
    assert res["016452"]["state"] == "limited"
    assert res["016452"]["cap_yuan"] == 10.0
    assert res["016452"]["unlimited"] is False
    assert res["021000"]["state"] == "limited"
    assert res["021000"]["cap_yuan"] == 200.0


def test_southern_date_status_skips_and_duplicates():
    with pytest.raises(ValueError):
        parse_southern(SOUTHERN_SAMPLE, "2026-12-20")
    with pytest.raises(ValueError):
        parse_southern(_southern_wrap([], code="ERR"), "2026-12-21")

    rows = [
        {
            "fundCode": "---",
            "fundName": "---",
            "sgStatus": "1",
            "dtStatus": 1,
            "transactionState": 0,
        },
        {
            "fundCode": "000001",
            "fundName": "南方稳健T",
            "sgStatus": "1",
            "dtStatus": 1,
            "transactionState": 0,
        },
        {
            "fundCode": "000002",
            "fundName": "南方稳健（T类）",
            "sgStatus": "1",
            "dtStatus": 1,
            "transactionState": 0,
        },
        {
            "fundCode": "000003",
            "fundName": "南方纳斯达克100（美元现汇）",
            "sgStatus": "1",
            "dtStatus": 1,
            "transactionState": 0,
        },
        {
            "fundCode": "000004",
            "fundName": "南方港股通（港币）",
            "sgStatus": "1",
            "dtStatus": 1,
            "transactionState": 0,
        },
        {
            "fundCode": "000005",
            "fundName": "南方新发混合",
            "sgStatus": "1",
            "dtStatus": 0,
            "transactionState": 10,
            "remark": "",
        },
        {
            "fundCode": "000006",
            "fundName": "南方暂停混合",
            "sgStatus": "0",
            "dtStatus": 0,
            "transactionState": 0,
            "remark": "",
        },
        {
            "fundCode": "000007",
            "fundName": "南方顺丰REIT",
            "sgStatus": "1",
            "dtStatus": 1,
            "transactionState": 0,
            "remark": "申购限额5000万元",
        },
        {
            "fundCode": "000007",
            "fundName": "南方顺丰REIT",
            "sgStatus": "1",
            "dtStatus": 1,
            "transactionState": 0,
            "remark": "申购限额5000万元",
        },
    ]
    parsed = parse_southern(_southern_wrap(rows), "2026-12-21")
    assert set(parsed) == {"000005", "000006", "000007"}
    assert parsed["000005"]["state"] == "unknown"
    assert any("认购期" in w for w in parsed["000005"]["warnings"])
    assert parsed["000006"]["state"] == "suspended"
    assert parsed["000006"]["dca"] is False
    assert parsed["000007"]["state"] == "limited"
    assert parsed["000007"]["cap_yuan"] == 50_000_000.0

    conflict = [
        {
            "fundCode": "202001",
            "fundName": "南方稳健",
            "sgStatus": "1",
            "dtStatus": 1,
            "transactionState": 0,
        },
        {
            "fundCode": "202001",
            "fundName": "南方稳健",
            "sgStatus": "0",
            "dtStatus": 1,
            "transactionState": 0,
        },
    ]
    with pytest.raises(ValueError):
        parse_southern(_southern_wrap(conflict), "2026-12-21")


@pytest.mark.parametrize(
    "name,remark",
    [
        ("南方测试A", "自2026年12月22日起，本基金大额申购限额调整为200元。"),
        ("南方测试A", "本基金申购限额由100元调整为200元。"),
        ("南方测试A", "本基金赎回限额调整为200元。"),
        ("南方测试A", "本基金A类、C类申购限额调整为200元。"),
        ("南方测试C", "本基金A类份额大额申购限额调整为200元。"),
        ("南方测试A", "本基金仅限直销渠道申购限额200元。"),
        ("南方测试A", "本基金机构投资者申购限额200元。"),
        ("南方测试A", "本基金大额申购限额100美元。"),
        ("南方测试A", "自2026年12月20日起取消大额申购限额。"),
    ],
)
def test_southern_rejects_ambiguous_caps(name: str, remark: str):
    rows = [
        {
            "fundCode": "202099",
            "fundName": name,
            "sgStatus": "1",
            "dtStatus": 1,
            "transactionState": 0,
            "remark": remark,
        }
    ]
    entry = parse_southern(_southern_wrap(rows), "2026-12-21")["202099"]
    assert entry["cap_yuan"] is None
    assert entry["state"] == "open"
    assert entry["unlimited"] is False
    assert entry["warnings"]


def test_guangfa_samples_and_validation():
    capped = parse_guangfa("021778", GF_CAPPED)
    assert capped["code"] == "021778"
    assert capped["channel"] == "广发基金直销"
    assert capped["state"] == "unknown"
    assert capped["cap_yuan"] == 200.0
    assert capped["unlimited"] is False
    assert capped["minimum_yuan"] == 10.0
    assert capped["dca"] is None
    assert capped["dca_minimum_yuan"] is None
    assert capped["fees"] == {}
    assert capped["warnings"]

    null_max = parse_guangfa("270001", GF_NULL_MAX)
    assert null_max["state"] == "unknown"
    assert null_max["cap_yuan"] is None
    assert null_max["unlimited"] is False
    assert null_max["minimum_yuan"] == 1.0
    assert any("无限额" in w for w in null_max["warnings"])

    with pytest.raises(ValueError):
        parse_guangfa("021779", GF_CAPPED)
    with pytest.raises(ValueError):
        parse_guangfa(
            "021778",
            '{"CUSTTYPE":"0","FUNDCODE":"021778","MAX_ALLOT_BALA":"200","MIN_ALLOT_BALA":"10"}',
        )
    with pytest.raises(ValueError):
        parse_guangfa(
            "021778",
            '{"CUSTTYPE":"1","FUNDCODE":"021778","MAX_ALLOT_BALA":"-1","MIN_ALLOT_BALA":"10"}',
        )
