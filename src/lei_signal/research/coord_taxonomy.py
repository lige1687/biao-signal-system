"""Canonical slot normalization and ~80 financial research synonym clusters."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

CONFLICT_SCORE_THRESHOLD = 44.0

_SHORT_ASCII_RE = re.compile(r"^[a-z0-9._^&+-]+$")
_ALNUM_ASCII_RE = re.compile(r"^[a-z0-9]+$")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Concept/mechanism synonym clusters (74 groups; safe for knowledge_base substring matching, no pure single-index clusters).
CONCEPT_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    # Legacy 38 groups from knowledge_base.py
    ("百亿", "两百亿", "200亿", "100亿", "巨无霸", "船大", "总管规模", "经理规模", "规模衰减", "盘子过大"),
    ("追涨", "近1年涨幅", "近一年涨幅", "涨幅榜", "热手", "明星基", "过去两年业绩", "追高明星"),
    ("海外主动", "跨境主动", "qdii主动", "美股主动", "全球主动", "港股主动", "亚太主动"),
    ("持仓耐心", "死拿持股", "持股季数", "耐心资本", "低换股", "死拿不换"),
    ("线性混分", "加权打分", "权重打分", "精细权重", "综合打分", "总分"),
    ("高频换基", "每半年换", "半年硬换", "频繁换基", "频繁切"),
    ("破均线割肉", "半年线切国债", "跌破20日线", "半年线止损", "ma60止损", "机械止损", "日线止损"),
    ("创业板增强", "创业板指增"),
    ("偏债混基", "二级债基", "固收+", "固收加", "债券混合"),
    ("红利主动", "红利增强"),
    ("半导体主动", "科技主动", "芯片主动"),
    ("机构控盘", "委外", "75%", "定制壳", "壳基"),
    ("抱团", "拥挤度", "去拥挤", "同业扎堆", "关联股"),
    ("先手挖票", "反羊群", "不抄作业"),
    ("抄指数", "伪主动", "选股独立度", "贴着指数"),
    ("一拖多", "管理只数", "专注管1只"),
    ("多人共管", "团队共管", "单人独管"),
    ("刚换帅", "基金经理离任", "经理变更", "换经理"),
    ("散户流量", "蠢钱", "申赎流量", "资金净流入"),
    ("员工自购", "内部自购", "利益绑定"),
    ("指数增强", "指增", "超额回撤", "跟踪偏离", "沪深300增强", "中证500增强", "中证1000增强"),
    ("场内增强", "561300", "561550", "159680", "增强etf"),
    ("策略指数", "质量成长", "行业中性低波", "560500", "003318"),
    ("纯选股", "剥离风格", "五风格", "分风格五桶", "风格桶", "牛熊双商"),
    ("平台光环", "同门基金", "基金公司光环"),
    ("规模赚钱额", "毛超额赚钱额"),
    ("滞后季报", "高景气轮动", "景气加速", "业绩预告", "财报轮动", "roe加速"),
    ("行业龙头", "多因子选股", "技术买点", "硬卖点", "能力圈选股"),
    ("美债倒挂", "收益率曲线倒挂", "10y-2y", "10y-3m"),
    ("pmi", "ppi", "采购经理", "工业品出厂"),
    ("万圣节", "季节效应", "大小盘轮动"),
    ("散户热度", "散户情绪"),
    ("散户过热", "散户热警报", "强热警报", "散户狂热"),
    ("成交过热", "地量", "两融", "融资余额", "融资盘", "融资去化", "融资盘去化", "回购潮", "期货贴水"),
    ("换手抽血", "隐性交易成本", "交易佣金", "印花税占比"),
    ("清盘", "幸存者偏差", "退市基金"),
    ("事件触发换基", "踩雷换车", "止损换车", "回暖换车", "等回本再换"),
    ("工资定投", "零卖出再平衡", "逢跌加码", "持续投入"),
    # 34 expanded mechanism/signal/workflow concept groups
    ("市盈率", "市净率", "估值分位", "估值百分位", "shiller", "cape估值", "90%分位", "估值过高"),
    ("股债利差", "股债性价比", "风险溢价", "盈利收益率", "fed模型"),
    ("信用利差", "高收益债", "hy oas", "企业债利差", "企业融资压力", "融资成本回落", "两档企业债"),
    ("市场宽度", "宽度极值", "均线宽度", "50日均线宽度", "高位收窄", "大跌股票占比", "涨跌家数"),
    ("国内6防线", "6防线", "六防线", "牛熊极端提醒"),
    ("波动率预测", "波动预测", "har波动率", "多周期波动率", "vvix", "恐慌指数", "波动预警"),
    ("盈利预期修订", "盈利修订", "科技盈利修订", "eps修订", "一致预期下调", "盈利恶化"),
    ("景气拐点", "景气周期", "周期拐点", "周期底部", "行业周期", "景气度", "半导体周期"),
    ("企业分红", "派息增长", "分红支撑", "股息支撑"),
    ("月投新钱", "定投等一个月", "定投拆单", "每月定投", "分批买", "一次加买", "大跌加买"),
    ("跨境溢价", "高溢价", "折溢价", "溢价预警", "高溢价套利", "场外限购", "qdii限购", "场内溢价", "溢价巡检", "场外额度", "限购额度", "美股限购", "美股换仓", "执行雷达"),
    ("美元兑人民币", "人民币汇率", "usdcny", "usdcnh", "汇率缓冲", "股汇双杀"),
    ("中美宏观模型", "中美景气分化", "景气分化", "中美新钱", "宏观周期", "跨周期体制"),
    ("美股恐慌", "美股跌两成", "大跌洗透", "熊市抄底", "极端回撤"),
    ("高波动行业止盈", "卖一半", "双向再平衡", "年度再平衡", "止盈卖出"),
    ("三桶配置", "纯股配置", "零债零金", "股债配置", "资产配置"),
    ("半年线", "120日均线", "120日线", "破半年线", "跌破120日", "年线", "ma120", "ma200", "ma250", "双均线", "均线乖离"),
    ("筹码峰", "底峰", "浮筹", "主力成本", "获利盘"),
    ("macd背离", "顶背离", "底背离", "2b反转", "52周新高"),
    ("萨姆衰退", "初请失业金", "净流动性", "oecd cli", "nfci", "stlfsi4", "sloos"),
    ("日元套息", "铜金比", "波罗的海干散货", "ofr压力", "finra融资", "卖空存量"),
    ("泰勒规则", "普林格周期", "吴夏影子利率", "期限溢价", "央行流动性"),
    ("半导体订单出货比", "半导体库存", "半导体产能", "台积电营收", "订单积压"),
    ("闭卷锁箱", "防过拟合", "样本外穿透", "滚动盲考", "随机打乱", "试错折损"),
    ("存量主动基退出", "主动基诊断", "退出审计", "换基成本", "费率磨损"),
    ("焦点股动量", "横截面因子", "行业轮动因子", "大小盘风格"),
    ("大模型择时", "匿名回放择时", "ai择时"),
    ("谷歌深度研究", "deep research", "notebooklm", "谷歌笔记本", "三层拆分"),
    ("暂停定投", "停止定投", "高估停投", "停止月投", "暂停月投"),
    ("低估加仓", "低估加码", "加倍定投", "逢跌加仓", "大跌抄底", "低位加买"),
    ("高位减仓", "高估减仓", "高位止盈", "高估卖出", "过热减仓"),
    ("破位止损", "跌破止损", "趋势止损", "跌破半年线卖出"),
    ("美联储降息", "美联储加息", "利率周期", "联邦基金利率"),
    ("定投加倍", "双倍定投", "翻倍买", "低估加倍"),
    ("联接穿透", "底层穿透", "联接基金穿透", "穿透到底层", "两层穿透", "持仓穿透", "fof穿透", "穿透底层", "联接基金"),
    ("基金限购", "场外额度", "单日限额", "单日上限", "申购限额", "执行雷达", "限购和溢价", "溢价和限购"),
)

# Pure universe/index synonym clusters (12 groups; kept in COORD_SYNONYM_GROUPS for FTS5/recall but excluded from double-scoring).
UNIVERSE_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("沪深300", "csi300", "hs300", "000300", "510300", "159919", "510330", "300etf"),
    ("纳指100", "纳斯达克100", "纳指", "纳斯达克", "qqq", "qqqm", "513100", "159941", "513300", "161130"),
    ("标普500", "标普", "s&p500", "s&p 500", "gspc", "spy", "513500", "159655", "513650", "050025"),
    ("科创50", "star50", "000688", "588000", "588080", "科创板50"),
    ("创业板指", "创业板", "chinext", "399006", "159915", "159949"),
    ("半导体", "费城半导体", "费半", "sox", "soxx", "512480", "159995", "588200", "512760", "芯片etf"),
    ("中证500", "csi500", "000905", "510500", "512500"),
    ("中证1000", "csi1000", "000852", "512100", "159845"),
    ("上证50", "sse50", "000016", "510050", "510710"),
    ("恒生科技", "恒科", "hstech", "513180", "513130", "513330", "159740"),
    ("恒生指数", "恒指", "159920", "513600", "港股通"),
    ("红利低波", "中证红利", "上证红利", "高股息", "红利etf", "512890", "510880", "515080", "000922"),
)

# 86 total curated synonym groups.
COORD_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = CONCEPT_SYNONYM_GROUPS + UNIVERSE_SYNONYM_GROUPS
_PURE_UNIVERSE_SYNONYM_START = len(CONCEPT_SYNONYM_GROUPS)

_UNIVERSE_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("CN_HS300", ("沪深300增强", "沪深300", "csi300", "csi 300", "hs300", "000300.ss", "000300", "510300", "159919", "510330", "510310", "561300", "300etf")),
    ("US_NDX", ("纳斯达克100", "纳指100", "纳斯达克", "纳指etf", "纳指", "nasdaq100", "nasdaq", "^ndx", "ndx", "^ixic", "ixic", "qqqm", "qqq", "tqqq", "513100", "159941", "513300", "513110", "161130")),
    ("US_SPX", ("标普500", "标普etf", "标普", "s&p 500", "s&p500", "^gspc", "gspc", "spx", "spy", "voo", "ivv", "513500", "159655", "513650", "050025")),
    ("CN_STAR50", ("科创板50", "科创50", "star50", "000688.ss", "000688", "588000", "588080")),
    ("CN_STAR100", ("科创100", "star100", "000698.ss", "000698", "588190")),
    ("CN_CHINEXT", ("创业板增强", "创业板50", "创业板指", "创业板", "chinext", "399006.sz", "399006", "399005", "159915", "159949")),
    ("SEMI", ("费城半导体", "半导体etf", "半导体", "芯片etf", "芯片", "费半", "semiconductor", "^sox", "soxx", "sox", "smh", "512480", "159995", "588200", "512760")),
    ("CN_DIVIDEND", ("红利低波", "中证红利", "上证红利", "红利etf", "红利指数", "红利主动", "红利增强", "高股息", "红利", "512890", "510880", "515080", "515180", "000922", "000015", "930904", "003318")),
    ("CN_CSI500", ("中证500增强", "中证500", "csi500", "000905.ss", "000905", "510500", "512500", "561550", "560500")),
    ("CN_CSI1000", ("中证1000增强", "中证1000", "csi1000", "000852.ss", "000852", "512100", "159845", "159680")),
    ("CN_SSE50", ("上证50", "sse50", "000016.ss", "000016", "510050", "510710")),
    ("CN_SSE", ("上证指数", "上证综指", "000001.ss", "shcomp")),
    ("HK_HSTECH", ("恒生科技", "恒科", "^hstech", "hstech", "513180", "513130", "513330", "159740", "3033.hk")),
    ("HK_HSI", ("恒生指数", "恒指", "^hsi", "hsi", "159920", "513600", "2800.hk", "港股通", "港股")),
    ("US_TECH", ("美股科技", "科技行业", "科技股", "信息科技", "xlk", "vgt")),
    ("FX_USDCNY", ("美元兑人民币", "人民币汇率", "离岸人民币", "usdcny", "usdcnh", "汇率")),
    ("CN_ACTIVE_FUND", ("主动权益", "主动基金", "偏股混合", "主动基", "公募主动", "存量主动基")),
    ("CN_BOND_MIX", ("偏债混基", "二级债基", "固收+", "固收加", "债券混合")),
    ("COMMODITY", ("黄金", "金价", "518880", "gld", "原油", "铜金比")),
    ("CN_ALL", ("中证全指", "万得全a", "国证2000", "a股宽基", "全a", "000985", "399311", "a股", "国内大盘", "中美")),
    ("US_ALL", ("美股宽基", "美股大盘", "全美市场", "道琼斯", "罗素2000", "vti", "dia", "iwm", "^dji", "^rut", "美股", "中美")),
)

_SIGNAL_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ERP", ("股债利差", "股债性价比", "风险溢价", "盈利收益率", "fed模型", "erp")),
    ("CREDIT_SPREAD", ("信用利差", "信用周期", "高收益债", "企业债利差", "两档企业债", "企业融资", "融资压力", "融资成本", "credit spread", "credit cycle", "hy oas", "hyg", "lqd", "baa")),
    ("BREADTH", ("50日均线宽度", "200日宽度", "市场宽度", "宽度极值", "均线宽度", "高位收窄", "大跌股票占比", "涨跌家数", "新高新低", "国内6防线", "6防线", "六防线", "breadth")),
    ("VALUATION", ("估值分位", "估值百分位", "估值过高", "90%分位", "高估值", "低估值", "市盈率", "市净率", "估值", "高估", "低估", "偏贵", "太贵", "便宜", "overvalued", "undervalued", "shiller", "cape", "pe", "pb")),
    ("MA_TREND", ("120日均线", "120日线", "60日均线", "60日线", "200日均线", "200日线", "250日均线", "250日线", "50日均线", "50日线", "20日均线", "20日线", "破半年线", "跌破半年线", "跌破120日", "半年线", "年线", "双均线", "均线乖离", "乖离率", "均线", "ma20", "ma50", "ma60", "ma120", "ma200", "ma250", "破均线", "趋势")),
    ("VOLATILITY", ("多周期波动率", "har波动率", "波动率预测", "波动预测", "波动预警", "恐慌指数", "波动率", "vvix", "vix", "move", "volatility")),
    ("EARNINGS_REV", ("盈利预期修订", "盈利修订", "一致预期", "eps修订", "盈利恶化", "盈利增速", "业绩预告", "滞后季报", "财报轮动", "景气加速", "景气拐点", "景气周期", "周期拐点", "周期底部", "行业周期", "景气度", "earnings revision", "earnings revisions", "eps revision", "turning point", "inflection point", "cycle bottom", "industry cycle", "sector cycle", "semiconductor cycle", "semi cycle", "cycle", "roe")),
    ("DIVIDEND_YIELD", ("企业分红", "派息增长", "分红支撑", "股息率", "派息", "分红")),
    ("DCA_EXEC", ("工资定投", "定投等一个月", "定投拆单", "每月定投", "月投新钱", "分批买", "一次加买", "一次买", "加倍定投", "定投", "月投", "dca")),
    ("PREMIUM_LIMIT", ("高溢价套利", "跨境溢价", "溢价预警", "折溢价", "溢价率", "高溢价", "低溢价", "场内溢价", "溢价巡检", "场外额度", "限购额度", "美股限购", "执行雷达", "场外限购", "qdii限购", "基金限购", "限购")),
    ("SENTIMENT", ("散户过热", "散户热度", "散户情绪", "散户狂热", "融资余额", "融资盘去化", "融资去化", "融资盘", "两融", "成交过热", "地量", "卖空存量", "拥挤度", "抱团")),
    ("MACRO_CYCLE", ("中美景气分化", "景气分化", "宏观周期", "跨周期体制", "美债倒挂", "收益率曲线", "10y-2y", "10y-3m", "萨姆衰退", "初请", "净流动性", "oecd cli", "nfci", "stlfsi", "pmi", "ppi", "cpi", "社融", "美联储", "降息", "加息", "macro cycle", "business cycle", "economic cycle")),
    ("MOMENTUM", ("52周新高", "焦点股动量", "涨幅榜", "追涨", "相对强弱", "动量", "反转", "momentum")),
    ("FUND_QUALITY", ("百亿", "两百亿", "规模衰减", "换手抽血", "持仓耐心", "选股独立度", "伪主动", "一拖多", "员工自购", "刚换帅", "机构控盘", "清盘", "退出审计", "费率", "高频换基", "事件触发换基", "创业板增强", "创业板指增", "指数增强", "指增", "行业主动", "偏债混基")),
    ("CHIP_TECH", ("筹码峰", "底峰", "浮筹", "macd", "顶背离", "底背离", "2b反转")),
    ("FX_HEDGE", ("汇率缓冲", "汇率对冲", "股汇双杀", "折人民币")),
    ("REBALANCE", ("零卖出再平衡", "双向再平衡", "年度再平衡", "高波动行业止盈", "三桶配置", "纯股配置", "零债零金", "纯股对冲", "再平衡", "资产配置", "仓位管理")),
)

_HIGH_TOKENS: tuple[str, ...] = (
    "高位收窄", "高分位", "90%分位", "80%分位", "95%分位", "历史高位", "估值过高", "过高",
    "高估值", "高估", "高位", "偏贵", "偏高", "太贵", "过热", "狂热",
    "顶部", "超买", "极端高", "走高", "扩大", "涨多", "overvalued", "overheat", "high", "peak", "top",
)
_LOW_TOKENS: tuple[str, ...] = (
    "低分位", "低估值", "低估", "低位", "偏低", "便宜", "超跌", "大跌", "恐慌", "跌透",
    "跌两成", "腰斩", "冰点", "地量", "底部", "超卖", "回落", "缩小", "极端低", "破位", "跌破",
    "undervalued", "panic", "crash", "pullback", "bottom", "dip", "low",
)
_HOLD_NEG_TOKENS: tuple[str, ...] = (
    "不减仓", "不减美股定投", "不减定投", "不暂停", "不停投", "照常投", "继续投", "死拿", "零卖出",
    "双向再平衡", "年度再平衡", "再平衡", "rebalance", "keep", "hold",
)
_PAUSE_REDUCE_TOKENS: tuple[str, ...] = (
    "暂停定投", "停止定投", "停止月投", "暂停月投", "高估停投", "停投", "暂停", "停止",
    "卖一半", "减半", "减仓", "卖出", "止盈", "止损", "割肉", "清仓", "退出", "少买",
    "降仓", "切国债", "规避", "避开", "不买", "降配", "少投",
    "pause", "stop", "reduce", "sell", "trim", "exit", "cut", "avoid",
)
_BUY_ADD_TOKENS: tuple[str, ...] = (
    "买第一笔", "逢跌加码", "逢跌加仓", "逢跌买", "一次加买", "大跌加买", "分批买", "一次买",
    "定投加码", "低估多买", "加倍定投", "双倍定投", "翻倍买", "加倍", "加仓", "加买", "加码",
    "抄底", "买入", "增配", "重仓", "满仓", "开仓", "建仓", "多买", "多投",
    "accumulate", "bottom_fish", "dip_buy", "increase", "buy", "add",
)

_HORIZON_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("INTRADAY", ("盘中", "日内", "分钟", "intraday")),
    ("SHORT", ("短线", "短期", "周度", "5日", "10日", "20日", "月内", "1个月", "一个月", "单月", "short")),
    ("MEDIUM", ("中期", "季报", "季度", "60日", "半年", "120日", "6个月", "1年", "一年", "年度", "250日", "medium")),
    ("LONG", ("长周期", "长期", "跨牛熊", "大周期", "3年", "5年", "10年", "15年", "20年", "long")),
)

_SCOPE_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("deep_research", ("深度研究", "deep research", "notebooklm", "谷歌笔记本", "外部检索", "论文核对")),
    ("dca_exec", ("定投", "月投", "分批买", "一次买", "拆单", "dca")),
    ("fund_selection", ("选基", "主动基", "主动基金", "指增", "指数增强", "换基", "场外限购", "溢价", "退出审计", "fund_selection")),
    ("sector_rotation", ("行业轮动", "半导体", "芯片", "科技行业", "sector_rotation")),
    ("stock_selection", ("选股", "个股", "龙头", "好生意", "stock_selection")),
    ("portfolio", ("组合", "配置", "三桶", "再平衡", "止盈", "汇率", "portfolio")),
    ("macro_timing", ("宏观", "择时", "宽度", "利差", "估值", "波动", "恐慌", "周期", "大盘", "均线", "macro_timing")),
)

_STOPWORDS: frozenset[str] = frozenset({
    "基金", "选基", "选股", "策略", "研究", "实验", "验证", "测试", "探索", "方法", "办法",
    "规则", "效果", "操作", "实操", "系统", "市场", "数据", "历史", "收益", "风险", "对比",
    "模型", "指标", "因子", "我们", "如何", "怎么", "是否", "可以", "一个", "一下", "组合",
    "资产", "投资", "股票", "指数", "分析", "评估", "检查", "进行", "开展", "以及", "能否",
    "还有", "什么", "哪些", "提升", "优化", "改进", "能力", "回测", "过拟合", "防止", "重复",
    "国内", "全市场", "个人", "低频", "问题", "关于", "目前", "现在", "今天",
})


_SPECIAL_ASCII_CACHE: dict[str, re.Pattern[str]] = {}


def _ascii_tokens(text_lower: str) -> frozenset[str]:
    return frozenset(_ASCII_TOKEN_RE.findall(text_lower))


def _kw_in_text(kw: str, text_lower: str, ascii_toks: frozenset[str] | None = None) -> bool:
    if not kw or not text_lower:
        return False
    if _ALNUM_ASCII_RE.fullmatch(kw):
        toks = ascii_toks if ascii_toks is not None else _ascii_tokens(text_lower)
        return kw in toks
    if _SHORT_ASCII_RE.fullmatch(kw):
        pat = _SPECIAL_ASCII_CACHE.get(kw)
        if pat is None:
            pat = re.compile(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])")
            _SPECIAL_ASCII_CACHE[kw] = pat
        return bool(pat.search(text_lower))
    return kw in text_lower


def _split_aliases(aliases: tuple[str, ...]) -> tuple[frozenset[str], tuple[str, ...], tuple[str, ...]]:
    alnum: list[str] = []
    special_ascii: list[str] = []
    substr: list[str] = []
    for kw in aliases:
        if _ALNUM_ASCII_RE.fullmatch(kw):
            alnum.append(kw)
        elif _SHORT_ASCII_RE.fullmatch(kw):
            special_ascii.append(kw)
            _SPECIAL_ASCII_CACHE.setdefault(kw, re.compile(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])"))
        else:
            substr.append(kw)
    return frozenset(alnum), tuple(special_ascii), tuple(substr)


_COMPILED_UNIVERSE = tuple((code, *_split_aliases(aliases)) for code, aliases in _UNIVERSE_ALIASES)
_COMPILED_SIGNAL = tuple((code, *_split_aliases(aliases)) for code, aliases in _SIGNAL_ALIASES)
_COMPILED_SYNONYMS = tuple((gid, *_split_aliases(grp)) for gid, grp in enumerate(COORD_SYNONYM_GROUPS))
_COMPILED_HIGH = _split_aliases(_HIGH_TOKENS)
_COMPILED_LOW = _split_aliases(_LOW_TOKENS)
_COMPILED_PAUSE = _split_aliases(_PAUSE_REDUCE_TOKENS)
_COMPILED_BUY = _split_aliases(_BUY_ADD_TOKENS)
_COMPILED_HORIZON = tuple((code, *_split_aliases(aliases)) for code, aliases in _HORIZON_ALIASES)
_COMPILED_SCOPE = tuple((code, *_split_aliases(aliases)) for code, aliases in _SCOPE_ALIASES)


def _match_compiled(
    alnum: frozenset[str],
    special_ascii: tuple[str, ...],
    substr: tuple[str, ...],
    text_lower: str,
    ascii_toks: frozenset[str],
) -> bool:
    if alnum and (alnum & ascii_toks):
        return True
    if substr and any(kw in text_lower for kw in substr):
        return True
    if special_ascii and any(_SPECIAL_ASCII_CACHE[kw].search(text_lower) for kw in special_ascii):
        return True
    return False


def normalize_universe(text: str) -> str:
    low = str(text or "").strip().lower()
    if not low:
        return ""
    atoks = _ascii_tokens(low)
    hits: list[str] = [
        code
        for code, alnum, special, substr in _COMPILED_UNIVERSE
        if _match_compiled(alnum, special, substr, low, atoks)
    ]
    if not hits:
        return ""
    has_cn_specific = any(
        c.startswith("CN_") and c not in {"CN_ALL", "CN_ACTIVE_FUND", "CN_BOND_MIX"} for c in hits
    )
    has_us_specific = any(c.startswith("US_") and c != "US_ALL" for c in hits)
    has_hk_tech = "HK_HSTECH" in hits
    filtered: list[str] = []
    for code in hits:
        if code == "CN_ALL" and has_cn_specific:
            continue
        if code == "US_ALL" and has_us_specific:
            continue
        if code == "HK_HSI" and has_hk_tech and not any(_kw_in_text(k, low, atoks) for k in ("恒生指数", "恒指", "hsi", "159920")):
            continue
        filtered.append(code)
    return "+".join(sorted(set(filtered)))


def normalize_signal(text: str) -> str:
    low = str(text or "").strip().lower()
    if not low:
        return ""
    atoks = _ascii_tokens(low)
    hits = [
        code
        for code, alnum, special, substr in _COMPILED_SIGNAL
        if _match_compiled(alnum, special, substr, low, atoks)
    ]
    return "+".join(sorted(set(hits)))


def normalize_direction(text: str) -> str:
    low = str(text or "").strip().lower()
    if not low:
        return "NEUTRAL"
    atoks = _ascii_tokens(low)

    has_high = _match_compiled(*_COMPILED_HIGH, low, atoks)
    has_low = _match_compiled(*_COMPILED_LOW, low, atoks)

    # Mask explicit hold/negated-reduce phrases so "不减美股定投" does not trigger PAUSE_REDUCE.
    masked = low
    has_hold = False
    for tok in _HOLD_NEG_TOKENS:
        if _kw_in_text(tok, masked, atoks):
            has_hold = True
            masked = masked.replace(tok, " ")

    masked_atoks = _ascii_tokens(masked) if has_hold else atoks
    has_pause = _match_compiled(*_COMPILED_PAUSE, masked, masked_atoks)
    has_buy = _match_compiled(*_COMPILED_BUY, masked, masked_atoks)

    if has_high and has_low:
        regime = "MIXED_REGIME"
    elif has_high:
        regime = "HIGH"
    elif has_low:
        regime = "LOW"
    else:
        regime = ""

    if has_pause and has_buy:
        action = "MIXED_ACTION"
    elif has_pause:
        action = "PAUSE_REDUCE"
    elif has_buy:
        action = "BUY_ADD"
    elif has_hold:
        action = "HOLD_REBAL"
    else:
        action = ""

    if regime and action:
        return f"{regime}|{action}"
    if regime:
        return regime
    if action:
        return action
    return "NEUTRAL"


def parse_direction(direction_norm: str) -> tuple[str, str]:
    raw = str(direction_norm or "").strip().upper()
    if not raw or raw == "NEUTRAL":
        return "", ""
    if "|" in raw:
        left, right = raw.split("|", 1)
        return left, right
    if raw in {"HIGH", "LOW", "MIXED_REGIME"}:
        return raw, ""
    return "", raw


def are_directions_opposite(dir_a: str, dir_b: str) -> bool:
    r1, a1 = parse_direction(dir_a)
    r2, a2 = parse_direction(dir_b)
    if a1 != "MIXED_ACTION" and a2 != "MIXED_ACTION":
        if (a1 == "PAUSE_REDUCE" and a2 in {"BUY_ADD", "HOLD_REBAL"}) or (
            a2 == "PAUSE_REDUCE" and a1 in {"BUY_ADD", "HOLD_REBAL"}
        ):
            return True
    if r1 != "MIXED_REGIME" and r2 != "MIXED_REGIME":
        if (r1 == "HIGH" and r2 == "LOW") or (r1 == "LOW" and r2 == "HIGH"):
            return True
    return False


def normalize_horizon(text: str) -> str:
    low = str(text or "").strip().lower()
    if not low:
        return "ANY"
    atoks = _ascii_tokens(low)
    for code, alnum, special, substr in _COMPILED_HORIZON:
        if _match_compiled(alnum, special, substr, low, atoks):
            return code
    return "ANY"


def normalize_scope(scope: str, fallback_text: str = "") -> str:
    raw = str(scope or "").strip().lower()
    if raw:
        raw_toks = _ascii_tokens(raw)
        for code, alnum, special, substr in _COMPILED_SCOPE:
            if raw == code or _match_compiled(alnum, special, substr, raw, raw_toks):
                return code
        safe = re.sub(r"[^a-z0-9_]+", "_", raw).strip("_")
        if safe:
            return safe[:32]
    low = str(fallback_text or "").strip().lower()
    if low:
        atoks = _ascii_tokens(low)
        for code, alnum, special, substr in _COMPILED_SCOPE:
            if _match_compiled(alnum, special, substr, low, atoks):
                return code
    return "general"


def extract_domain_terms(text: str) -> list[str]:
    low = str(text or "").strip().lower()
    if not low:
        return []
    atoks = _ascii_tokens(low)
    found: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for _, aliases in (*_UNIVERSE_ALIASES, *_SIGNAL_ALIASES):
        for kw in sorted(aliases, key=len, reverse=True):
            if len(kw) < 2 or kw in _STOPWORDS or kw in seen:
                continue
            if _kw_in_text(kw, low, atoks):
                pos = low.find(kw)
                seen.add(kw)
                found.append((pos if pos >= 0 else len(low), -len(kw), kw))
                break
    found.sort()
    return [kw for _, _, kw in found]


def extract_synonym_groups_and_tokens(text: str) -> tuple[list[str], set[int]]:
    raw = str(text or "").strip().lower()
    if not raw:
        return [], set()
    atoks = _ascii_tokens(raw)
    hit_groups: set[int] = set()
    tokens: list[str] = []
    seen: set[str] = set()
    for gid, alnum, special, substr in _COMPILED_SYNONYMS:
        matched: list[str] = []
        if alnum:
            common = alnum & atoks
            if common:
                matched.extend(sorted(common))
        if substr:
            for kw in substr:
                if kw in raw:
                    matched.append(kw)
        if special:
            for kw in special:
                if _SPECIAL_ASCII_CACHE[kw].search(raw):
                    matched.append(kw)
        if matched:
            hit_groups.add(gid)
            for kw in matched:
                if kw not in seen:
                    seen.add(kw)
                    tokens.append(kw)
    pieces = re.split(r"[\s,，。、；;：:！？!?（）()\[\]【】/+\-—_|]+", raw)
    for piece in pieces:
        p = piece.strip()
        if len(p) < 2 or p in _STOPWORDS:
            continue
        if _SHORT_ASCII_RE.fullmatch(p):
            if p not in seen:
                seen.add(p)
                tokens.append(p)
            continue
        cleaned = re.sub(r"^(用|按|靠|以|对|在|从|把|将|看|做|给|测|查|选|买|卖|拿|的|和|与|或)+", "", p)
        cleaned = re.sub(r"(的|了|吗|呢|吧|哈|啊|与|和|或)+$", "", cleaned)
        if len(cleaned) >= 2 and cleaned not in _STOPWORDS and cleaned not in seen:
            seen.add(cleaned)
            tokens.append(cleaned)
        if len(cleaned) > 4:
            for n in (4, 3):
                for i in range(0, len(cleaned) - n + 1):
                    sub = cleaned[i : i + n]
                    if sub not in _STOPWORDS and sub not in seen:
                        seen.add(sub)
                        tokens.append(sub)
    return tokens[:40], hit_groups


def build_fts_tokens(text: str, slots: NormalizedSlots | None = None) -> str:
    """Build space-separated tokens (canonical slots + synonym IDs + words + CJK 2/3-grams) for FTS5."""
    parts: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        t = tok.strip().lower()
        if t and t not in seen:
            seen.add(t)
            parts.append(t)

    if slots is not None:
        for seg in slots.universe_norm.split("+"):
            if seg:
                _add(f"u_{seg}")
        for seg in slots.signal_norm.split("+"):
            if seg:
                _add(f"s_{seg}")
        if slots.direction_norm:
            _add(f"d_{slots.direction_norm.replace('|', '_')}")
        if slots.scope_norm:
            _add(f"sc_{slots.scope_norm}")

    tokens, gids = extract_synonym_groups_and_tokens(text)
    for gid in sorted(gids):
        _add(f"syn_{gid}")
    for tok in tokens:
        _add(tok)
    for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", str(text or "")):
        if len(chunk) <= 4 and chunk not in _STOPWORDS:
            _add(chunk)
        for i in range(0, len(chunk) - 1):
            bg = chunk[i : i + 2]
            if bg not in _STOPWORDS:
                _add(bg)
        for i in range(0, len(chunk) - 2):
            tg = chunk[i : i + 3]
            if tg not in _STOPWORDS:
                _add(tg)
    for word in re.findall(r"[a-z0-9]{2,}", str(text or "").lower()):
        _add(word)
    return " ".join(parts[:160])


@dataclass(frozen=True, slots=True)
class NormalizedSlots:
    universe_norm: str
    signal_norm: str
    direction_norm: str
    horizon_norm: str
    scope_norm: str
    slot_key: str


def normalize_research_slots(
    topic: str,
    *,
    universe: str = "",
    signal: str = "",
    horizon: str = "",
    scope: str = "",
) -> NormalizedSlots:
    combined = " ".join(x for x in (topic, universe, signal, horizon) if str(x or "").strip()).strip()
    u_norm = normalize_universe(f"{universe} {topic}")
    s_norm = normalize_signal(f"{signal} {topic}")
    d_norm = normalize_direction(f"{signal} {topic}")
    h_norm = normalize_horizon(f"{horizon} {topic}")
    sc_norm = normalize_scope(scope, combined)

    if s_norm:
        slot_key = f"{u_norm or 'GEN'}|{s_norm}|{d_norm}|{sc_norm}"
    else:
        tokens, gids = extract_synonym_groups_and_tokens(combined)
        sig_parts = [f"g{g}" for g in sorted(gids)] + sorted(tokens[:8])
        basis = "|".join(sig_parts) if sig_parts else combined.lower()
        digest = hashlib.sha1(basis.encode("utf-8")).hexdigest()[:10]
        slot_key = f"{u_norm or 'GEN'}|RAW:{digest}|{d_norm}|{sc_norm}"

    return NormalizedSlots(
        universe_norm=u_norm,
        signal_norm=s_norm,
        direction_norm=d_norm,
        horizon_norm=h_norm,
        scope_norm=sc_norm,
        slot_key=slot_key,
    )


_UNIVERSE_ALIAS_SET: frozenset[str] = frozenset(
    alias.lower() for _, aliases in _UNIVERSE_ALIASES for alias in aliases
)
_GENERIC_SIGNALS: frozenset[str] = frozenset({"VALUATION"})


_UNIVERSE_LABELS: dict[str, str] = {
    "CN_HS300": "沪深300",
    "US_NDX": "纳指100",
    "US_SPX": "标普500",
    "CN_STAR50": "科创50",
    "CN_STAR100": "科创100",
    "CN_CHINEXT": "创业板",
    "SEMI": "半导体",
    "CN_DIVIDEND": "红利低波",
    "CN_CSI500": "中证500",
    "CN_CSI1000": "中证1000",
    "CN_SSE50": "上证50",
    "CN_SSE": "上证指数",
    "HK_HSTECH": "恒生科技",
    "HK_HSI": "恒生指数",
    "US_TECH": "美股科技",
    "FX_USDCNY": "美元兑人民币汇率",
    "CN_ACTIVE_FUND": "国内主动权益基金",
    "CN_BOND_MIX": "偏债混合基金",
    "COMMODITY": "黄金/大宗商品",
    "CN_ALL": "A股宽基",
    "US_ALL": "美股宽基",
}

_SIGNAL_LABELS: dict[str, str] = {
    "ERP": "股债利差",
    "CREDIT_SPREAD": "信用利差",
    "BREADTH": "市场宽度",
    "VALUATION": "估值水平",
    "MA_TREND": "均线趋势",
    "VOLATILITY": "波动率",
    "EARNINGS_REV": "盈利/景气周期",
    "DIVIDEND_YIELD": "企业分红",
    "DCA_EXEC": "定投执行",
    "PREMIUM_LIMIT": "溢价/限购",
    "SENTIMENT": "情绪/两融",
    "MACRO_CYCLE": "宏观周期",
    "MOMENTUM": "动量/反转",
    "FUND_QUALITY": "基金筛选",
    "CHIP_TECH": "筹码/技术形态",
    "FX_HEDGE": "汇率缓冲",
    "REBALANCE": "组合再平衡",
}


def describe_universe(universe_norm: str) -> str:
    codes = [c for c in str(universe_norm or "").split("+") if c]
    if not codes:
        return ""
    return "/".join(_UNIVERSE_LABELS.get(c, c) for c in codes)


def describe_signal(signal_norm: str) -> str:
    codes = [c for c in str(signal_norm or "").split("+") if c]
    if not codes:
        return ""
    return "/".join(_SIGNAL_LABELS.get(c, c) for c in codes)


def slots_from_key(slot_key: str) -> NormalizedSlots:
    """Reconstruct canonical NormalizedSlots from a persisted slot_key."""
    raw = str(slot_key or "").strip()
    parts = raw.split("|")
    if len(parts) < 4:
        return NormalizedSlots(
            universe_norm="",
            signal_norm="",
            direction_norm="NEUTRAL",
            horizon_norm="ANY",
            scope_norm="general",
            slot_key=raw,
        )
    u_norm = "" if parts[0] == "GEN" else parts[0]
    s_norm = "" if parts[1].startswith("RAW:") else parts[1]
    sc_norm = parts[-1] or "general"
    d_norm = "|".join(parts[2:-1]) or "NEUTRAL"
    return NormalizedSlots(
        universe_norm=u_norm,
        signal_norm=s_norm,
        direction_norm=d_norm,
        horizon_norm="ANY",
        scope_norm=sc_norm,
        slot_key=raw,
    )


def _universes_disjoint(u1: set[str], u2: set[str]) -> bool:
    if not u1 or not u2 or (u1 & u2):
        return False
    if ("CN_ALL" in u1 and any(x.startswith("CN_") for x in u2)) or (
        "CN_ALL" in u2 and any(x.startswith("CN_") for x in u1)
    ):
        return False
    if ("US_ALL" in u1 and any(x.startswith("US_") for x in u2)) or (
        "US_ALL" in u2 and any(x.startswith("US_") for x in u1)
    ):
        return False
    return True


def are_universes_disjoint(u1: set[str], u2: set[str]) -> bool:
    return _universes_disjoint(u1, u2)


def _signals_disjoint(s1: set[str], s2: set[str]) -> bool:
    if not s1 or not s2:
        return False
    if s1.isdisjoint(s2):
        return True
    # Both sides carry distinct primary signals and only share a generic modifier (e.g. VALUATION).
    p1 = s1 - _GENERIC_SIGNALS
    p2 = s2 - _GENERIC_SIGNALS
    if p1 and p2 and p1.isdisjoint(p2):
        return True
    return False


def are_signals_disjoint(s1: set[str], s2: set[str]) -> bool:
    return _signals_disjoint(s1, s2)


def score_topic_overlap(
    query_text: str,
    candidate_text: str,
    *,
    query_slots: NormalizedSlots | None = None,
    candidate_slots: NormalizedSlots | None = None,
) -> tuple[float, bool]:
    """Return (overlap_score 0..100, is_opposite_direction)."""
    q_slots = query_slots or normalize_research_slots(query_text)
    c_slots = candidate_slots or normalize_research_slots(candidate_text)
    opposite = are_directions_opposite(q_slots.direction_norm, c_slots.direction_norm)

    q_low = str(query_text or "").strip().lower()
    c_low = str(candidate_text or "").strip().lower()
    if not q_low or not c_low:
        return 0.0, opposite

    q_univ = {x for x in q_slots.universe_norm.split("+") if x}
    c_univ = {x for x in c_slots.universe_norm.split("+") if x}
    q_sig = {x for x in q_slots.signal_norm.split("+") if x}
    c_sig = {x for x in c_slots.signal_norm.split("+") if x}
    disjoint_univ = _universes_disjoint(q_univ, c_univ)
    disjoint_sig = _signals_disjoint(q_sig, c_sig)

    score = 0.0
    if q_slots.slot_key == c_slots.slot_key and not opposite and not disjoint_univ and not disjoint_sig:
        score = max(score, 90.0)

    exact_univ_match = bool(q_univ and c_univ and (q_univ & c_univ))
    if exact_univ_match:
        univ_bonus = 20.0
        if len(c_univ) >= 4:
            univ_bonus = round(20.0 * (len(q_univ & c_univ) / len(c_univ)), 1)
        score += univ_bonus

    shared_sigs = q_sig & c_sig
    if shared_sigs and not disjoint_sig:
        shared_primary = shared_sigs - _GENERIC_SIGNALS
        if shared_primary:
            score += 34.0
        else:
            # Generic signal only (e.g. VALUATION): full credit only when candidate has no unmatched primary signal or shares exact universe + direction.
            c_unmatched_primary = c_sig - _GENERIC_SIGNALS
            same_dir = (
                q_slots.direction_norm != "NEUTRAL"
                and q_slots.direction_norm == c_slots.direction_norm
            )
            if not c_unmatched_primary:
                score += 30.0
            elif exact_univ_match and same_dir:
                score += 26.0
            else:
                score += 18.0

    q_toks, q_gids = extract_synonym_groups_and_tokens(query_text)
    _, c_gids = extract_synonym_groups_and_tokens(candidate_text)
    # Exclude pure universe synonym clusters to prevent triple-scoring the same index name.
    shared_concept_gids = {g for g in (q_gids & c_gids) if g < _PURE_UNIVERSE_SYNONYM_START}
    score += 24.0 * len(shared_concept_gids)

    q_atoks = _ascii_tokens(q_low)
    matched_univ_aliases = [
        alias for alias in _UNIVERSE_ALIAS_SET if _kw_in_text(alias, q_low, q_atoks)
    ]
    c_atoks = _ascii_tokens(c_low)
    matched_toks: list[str] = []
    for tok in sorted(q_toks, key=len, reverse=True):
        if tok in _STOPWORDS or tok in _UNIVERSE_ALIAS_SET or len(tok) < 2:
            continue
        if any(tok in alias or alias in tok for alias in matched_univ_aliases):
            continue
        if any(tok in m or m in tok for m in matched_toks):
            continue
        if _kw_in_text(tok, c_low, c_atoks):
            score += 14.0 if len(tok) >= 3 else 7.0
            matched_toks.append(tok)

    if len(q_low) >= 4 and (q_low in c_low or (len(c_low) >= 4 and c_low in q_low)):
        score = max(score, 60.0)

    if disjoint_univ or disjoint_sig:
        score = min(score * 0.35, 25.0)

    return round(min(score, 100.0), 1), opposite
