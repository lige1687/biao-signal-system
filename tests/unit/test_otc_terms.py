import math

import pytest

from lei_signal.fundamentals.otc_terms import check_order, parse_limits, parse_tiantian


def _make_tiantian_html(
    *,
    code: str = "110020",
    name: str = "测试沪深300ETF联接A",
    buy_status: str = "开放申购",
    dca_status: str = "支持",
    min_yuan: str = "10.00元",
    dca_min: str = "10.00元",
    cap: str = "无限额",
    hold_cap: str = "无限额",
    not_sold: bool = False,
    include_sub_fee: bool = True,
    include_buy_fee: bool = True,
    buy_fee_rows: str | None = None,
    ops_fees: tuple[str, str, str] = ("0.15%（每年）", "0.05%（每年）", "0.00%（每年）"),
) -> str:
    amt_body = (
        '<div><label class="tbnull">该基金尚未开通天天基金代销，暂无相关数据。</label></div>'
        if not_sold
        else f"""
        <table class="w770 comm jjfl"><tbody>
          <tr><td class="th">申购起点</td><td>{min_yuan}</td>
            <td class="th">定投起点</td><td>{dca_min}</td>
            <td class="th">日累计申购限额</td><td>{cap}</td></tr>
          <tr><td class="th">首次购买</td><td>{min_yuan}</td>
            <td class="th">追加购买</td><td>{min_yuan}</td>
            <td class="th">持仓上限</td><td>{hold_cap}</td></tr>
        </tbody></table>"""
    )
    sub_box = (
        """<div class="boxitem"><h4 class="t"><label class="left">认购费率</label></h4>
        <table><tbody><tr><td>小于100万元</td><td>1.00%</td></tr></tbody></table></div>"""
        if include_sub_fee
        else ""
    )
    default_buy_rows = """
        <tr><td>小于100万元</td>
        <td><strike class="gray">1.20%</strike>&nbsp;&nbsp;|&nbsp;&nbsp;0.12%</td></tr>
        <tr><td>大于等于100万元，小于500万元</td>
        <td><strike class="gray">0.80%</strike>&nbsp;&nbsp;|&nbsp;&nbsp;0.08%</td></tr>
        <tr><td>大于等于500万元，小于1000万元</td>
        <td><strike class="gray">0.20%</strike>&nbsp;&nbsp;|&nbsp;&nbsp;0.02%</td></tr>
        <tr><td>大于等于1000万元</td><td>每笔1000元</td></tr>
    """
    buy_box = (
        f"""<div class="boxitem"><h4 class="t"><label class="left">申购费率</label></h4>
        <table><thead><tr><th>适用金额</th><th>原费率|天天基金优惠费率</th></tr></thead>
        <tbody>{buy_fee_rows if buy_fee_rows is not None else default_buy_rows}
        </tbody></table></div>"""
        if include_buy_fee
        else ""
    )
    return f"""
    <title>{name}({code})基金费率 _ 基金档案 _ 天天基金网</title>
    <div class="boxitem"><h4 class="t"><label class="left">交易状态</label></h4>
      <table><tbody><tr><td class="th">申购状态</td><td>{buy_status}</td>
            <td class="th">赎回状态</td><td>开放赎回</td>
            <td class="th">定投状态</td><td>{dca_status}</td></tr></tbody></table>
    </div>
    <div class="boxitem"><h4 class="t"><label class="left">申购与赎回金额</label></h4>
        {amt_body}</div>
    <div class="boxitem"><h4 class="t"><label class="left">运作费用</label></h4>
      <table><tbody><tr><td class="th">管理费率</td><td>{ops_fees[0]}</td>
            <td class="th">托管费率</td><td>{ops_fees[1]}</td>
            <td class="th">销售服务费率</td><td>{ops_fees[2]}</td></tr></tbody></table>
    </div>
    {sub_box}
    {buy_box}
    <div class="boxitem"><h4 class="t"><label class="left">赎回费率</label></h4>
      <table><tbody><tr><td>小于7天</td><td>1.50%</td></tr><tr><td>大于等于7天</td><td>0.00%</td></tr></tbody></table>
    </div>
    """


def test_tiantian_open_unlimited_and_fee_boundaries():
    html = _make_tiantian_html()
    q = parse_tiantian("110020", html)
    assert q["state"] == "open"
    assert q["unlimited"] is True
    assert q["cap_yuan"] is None
    assert q["dca"] is True
    assert q["minimum_yuan"] == 10.0
    assert q["dca_minimum_yuan"] == 10.0
    assert q["fees"] == {
        "standard": "1.20%",
        "discount": "0.12%",
        "band": "小于100万元",
        "management_pct": 0.15,
        "custody_pct": 0.05,
        "service_pct": 0.0,
        "redemption": ["小于7天: 1.50%", "大于等于7天: 0.00%"],
    }
    assert q["warnings"] == []

    q_below = parse_tiantian("110020", html, amount=999_999.99)
    assert q_below["fees"]["standard"] == "1.20%"
    assert q_below["fees"]["discount"] == "0.12%"

    q_edge = parse_tiantian("110020", html, amount=1_000_000)
    assert q_edge["fees"]["standard"] == "0.80%"
    assert q_edge["fees"]["discount"] == "0.08%"
    assert q_edge["fees"]["band"] == "大于等于100万元，小于500万元"

    q_fixed = parse_tiantian("110020", html, amount=10_000_000)
    assert q_fixed["fees"]["standard"] == "每笔1000元"
    assert q_fixed["fees"]["discount"] is None
    assert q_fixed["fees"]["band"] == "大于等于1000万元"


def test_tiantian_never_uses_subscription_fee_or_holding_cap():
    html = _make_tiantian_html(
        include_sub_fee=True, include_buy_fee=False, cap="---", hold_cap="50万元"
    )
    q = parse_tiantian("110020", html)
    assert q["fees"]["standard"] is None
    assert q["fees"]["discount"] is None
    assert q["cap_yuan"] is None
    assert q["unlimited"] is False
    assert any("申购费率" in w for w in q["warnings"])


def test_tiantian_not_sold_overrides_status_and_preserves_fees():
    html = _make_tiantian_html(
        code="021000",
        name="南方纳斯达克100指数发起(QDII)I",
        buy_status="开放申购",
        dca_status="支持",
        not_sold=True,
        include_sub_fee=False,
        buy_fee_rows="<tr><td>---</td><td>0.00%</td></tr>",
        ops_fees=("0.50%（每年）", "0.15%（每年）", "0.01%（每年）"),
    )
    q = parse_tiantian("021000", html, amount=500)
    assert q["state"] == "not_sold"
    assert q["unlimited"] is False
    assert q["cap_yuan"] is None
    assert q["dca"] is False
    assert q["minimum_yuan"] is None
    assert q["fees"]["standard"] == "0.00%"
    assert q["fees"]["discount"] is None
    assert q["fees"]["band"] is None
    assert q["fees"]["management_pct"] == 0.5
    assert q["fees"]["service_pct"] == 0.01


def test_tiantian_limited_cap_units_zero_and_unlimited_guard():
    q_wan = parse_tiantian(
        "000834",
        _make_tiantian_html(
            code="000834", buy_status="限大额", cap="1,250.5万元", hold_cap="无限额"
        ),
    )
    assert q_wan["state"] == "limited"
    assert q_wan["cap_yuan"] == 12_505_000.0
    assert q_wan["unlimited"] is False

    q_yi = parse_tiantian(
        "000834", _make_tiantian_html(code="000834", buy_status="限大额", cap="1.5亿元")
    )
    assert q_yi["cap_yuan"] == 150_000_000.0

    q_zero = parse_tiantian(
        "000834", _make_tiantian_html(code="000834", buy_status="限大额", cap="0.00元")
    )
    assert q_zero["cap_yuan"] is None
    assert q_zero["unlimited"] is False
    assert q_zero["warnings"]

    q_bad_unlim = parse_tiantian(
        "000834", _make_tiantian_html(code="000834", buy_status="限大额", cap="无限额")
    )
    assert q_bad_unlim["unlimited"] is False
    assert q_bad_unlim["cap_yuan"] is None
    assert q_bad_unlim["warnings"]

    q_susp = parse_tiantian(
        "000834", _make_tiantian_html(code="000834", buy_status="暂停申购", cap="无限额")
    )
    assert q_susp["state"] == "suspended"
    assert q_susp["unlimited"] is False


@pytest.mark.parametrize(
    "code,html,amount",
    [
        ("110021", _make_tiantian_html(code="110020"), None),
        ("110020", "<html><body>not a fund page</body></html>", None),
        (
            "110020",
            "<title>测试(110020)基金费率 _ 天天基金网</title><div>missing boxes</div>",
            None,
        ),
        ("000835", _make_tiantian_html(code="000835", name="测试纳指(QDII)美元现汇"), None),
        ("000835", _make_tiantian_html(code="000835", cap="100美元"), None),
        ("110020", _make_tiantian_html(code="110020"), -10.0),
        ("110020", _make_tiantian_html(code="110020"), 0.0),
        ("110020", _make_tiantian_html(code="110020"), math.nan),
    ],
)
def test_tiantian_validation_errors(code, html, amount):
    with pytest.raises(ValueError):
        parse_tiantian(code, html, amount=amount)


def test_parse_limits_filters_etf_preserves_raw_and_validates():
    html = """
    <title>2026年12月21日纳指100/标普500场内溢价、场外申购限额表</title>
    <table>
      <thead><tr><th>跟踪指数</th><th>基金公司</th><th>基金代码</th><th>基金名称</th><th>T-1日溢价率</th><th>费率</th></tr></thead>
      <tbody><tr><td>纳斯达克100</td><td>国泰基金</td><td>513100</td><td>纳指ETF国泰</td><td>+17.17%</td><td>0.80%</td></tr></tbody>
    </table>
    <table>
      <thead><tr><th>跟踪指数</th><th>基金公司</th><th>基金代码</th><th>基金名称</th><th>直销限额(元/日)</th><th>代销限额(元/日)</th><th>费率</th><th>备注(公告日期)</th></tr></thead>
      <tbody>
        <tr><td>纳斯达克100</td>
        <td>南方基金</td>
        <td>021000</td>
        <td>南方纳指I</td>
        <td>200</td>
        <td>无代销</td>
        <td>0.66%</td>
        <td>仅直销 2026-07-20</td></tr>
        <tr><td>标普500</td>
        <td>摩根基金</td>
        <td>017641</td>
        <td>摩根标普A</td>
        <td>10</td>
        <td>1</td>
        <td>0.65%</td>
        <td>代销 2026-12-18</td></tr>
      </tbody>
    </table>
    """
    page_date, data = parse_limits(html)
    assert page_date == "2026-12-21"
    assert set(data.keys()) == {"021000", "017641"}
    assert "513100" not in data
    assert data["021000"] == {
        "code": "021000",
        "name": "南方纳指I",
        "direct": "200",
        "agency": "无代销",
        "note": "仅直销 2026-07-20",
    }
    assert set(data["017641"].keys()) == {"code", "name", "direct", "agency", "note"}


@pytest.mark.parametrize(
    "bad_html",
    [
        "<title>场外申购限额表</title><table><thead><tr><th>基金代码</th><th>基金名称</th><th>代销限额</th><th>直销限额</th><th>备注</th></tr></thead><tbody><tr><td>021000</td><td>A</td><td>100</td><td>200</td><td>2026-07-20</td></tr></tbody></table>",
        "<title>2026年02月30日场外申购限额表</title><table><thead><tr><th>基金代码</th><th>基金名称</th><th>代销限额</th><th>直销限额</th></tr></thead><tbody><tr><td>021000</td><td>A</td><td>100</td><td>200</td></tr></tbody></table>",
        "<title>2026-12-21 ETF表</title><table><thead><tr><th>基金代码</th>"
        "<th>基金名称</th><th>T-1日溢价率</th></tr></thead>"
        "<tbody><tr><td>513100</td><td>ETF</td><td>+5%</td></tr>"
        "</tbody></table>",
        "<title>2026-12-21 限额表</title><table><thead><tr><th>基金代码</th><th>基金名称</th>"
        "<th>代销限额</th><th>直销限额</th></tr></thead>"
        "<tbody><tr><td>021000</td><td>A</td><td>100</td></tr>"
        "</tbody></table>",
        "<title>2026-12-21 限额表</title><table><thead><tr><th>基金代码</th><th>基金名称</th>"
        "<th>代销限额</th><th>直销限额</th></tr></thead>"
        "<tbody><tr><td>021000</td><td>A</td><td>100</td><td>200</td></tr>"
        "<tr><td>021000</td><td>A</td><td>100</td><td>200</td></tr>"
        "</tbody></table>",
        "<title>2026-12-21 限额表</title><table><thead><tr><th>基金代码</th><th>基金名称</th>"
        "<th>代销限额</th><th>直销限额</th></tr></thead>"
        "<tbody><tr><td>021000</td><td>A</td><td>100</td><td>200</td></tr>"
        "<tr><td>021000</td><td>A</td><td>50</td><td>200</td></tr>"
        "</tbody></table>",
    ],
)
def test_parse_limits_errors(bad_html):
    with pytest.raises(ValueError):
        parse_limits(bad_html)


def test_check_order_boundaries_states_dca_and_unknowns():
    limited = {
        "channel": "天天基金",
        "state": "limited",
        "cap_yuan": 5.0,
        "unlimited": False,
        "dca": True,
        "minimum_yuan": 5.0,
        "dca_minimum_yuan": 5.0,
    }
    assert "不适用" in check_order(limited, 4.99, False)
    ok_msg = check_order(limited, 5.0, True)
    assert "适用" in ok_msg and "单笔扣款" in ok_msg and "不含同日累计" in ok_msg
    assert "不适用" in check_order(limited, 5.01, True)

    split_min = {
        "channel": "天天基金",
        "state": "open",
        "cap_yuan": None,
        "unlimited": True,
        "dca": True,
        "minimum_yuan": 10.0,
        "dca_minimum_yuan": 100.0,
    }
    assert "适用" in check_order(split_min, 50.0, False)
    assert "不适用" in check_order(split_min, 50.0, True)
    assert "无限额" in check_order(split_min, 100.0, True)

    no_dca = {**split_min, "dca": False}
    assert "不支持定投" in check_order(no_dca, 100.0, True)

    unk_dca_min = {**split_min, "dca_minimum_yuan": None}
    assert "定投起点未知" in check_order(unk_dca_min, 100.0, True)

    unk_cap = {**limited, "cap_yuan": None}
    assert "日累计申购限额未知" in check_order(unk_cap, 10.0, False)

    assert "未开通" in check_order({**limited, "state": "not_sold"}, 5.0, False)
    assert "暂停申购" in check_order({**limited, "state": "suspended"}, 5.0, True)
    assert "状态未知" in check_order({**limited, "state": "unknown"}, 5.0, False)
    assert "未提供金额" in check_order(limited, None, True)

    for bad in (-1.0, 0.0, math.inf, math.nan, True):
        with pytest.raises(ValueError):
            check_order(limited, bad, False)
