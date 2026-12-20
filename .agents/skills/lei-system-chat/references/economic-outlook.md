# 核对新一期美国经济、物价和联储决议

用于已明确要求的公开信息复盘。先读现有问答；到期、出现不同版本或需要更新时再核原件。旧报告固定当时的口径，新的事实按期保留。一次通胀下降不推断降息，股市反弹也不代表经济加速。

## 先查什么

1. 问是否扩张，先核[美国经济分析局季度估算](https://www.bea.gov/data/gdp/gross-domestic-product)和[个人收入支出](https://www.bea.gov/data/income-saving/personal-income)。按季折成年率的增长、按月实际消费、未扣物价的设备订单各自注明期间。个人消费价格是联储长期物价目标的统计口径。不要用居民消费价格代替。
2. 查[就业](https://www.bls.gov/news.release/empsit.nr0.htm)及[居民消费价格](https://www.bls.gov/news.release/cpi.nr0.htm)。两页会随新一期更换，请读页面内日期、统计月与修订值。非农岗位按千人，失业率用百分数。居民物价看年度涨幅和扣过季节影响的月变化。把汽油和住房的月变化与本月总数、剔除食品和能源后的总数对照。
3. 从[美联储会议日历](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm)分别进入声明、执行说明和官员预测。用[历次利率变动](https://www.federalreserve.gov/monetarypolicy/openmarket.htm)核实上次区间和生效日。下一次会议的起止日期与下一次预测公布日可以不同。官员年底估计、有效隔夜利率全月均值、已经决定的目标区间要分开。
4. 只在可读官方原件且日期与口径一致时补录。保留核实资料的实际时间、真实发布时刻、适用期、官方链接。不要在一条输入里混入持仓、浏览器记录、用户问题或任何身份凭据。采集未成功时保留缺项，不能将空白填成零，也不能把旧发布日替换成抓取日。

## 如何更新

在工程根目录参考 `docs/research/us-publications.v1.json` 的字段。给新资料单独准备一份本地摘要。最外层保留 `schema`、`reviewed_at` 和 `entries`。可只包含待更新的一项。每一项的 `released_at` 是美国东部当地带时区的真实发布时间，`check_at` 设为应再次核对的时间。已确认下次发布时间才把 `scheduled` 设为真。没有公布准确时间就用更早的复核日并设为假，不能把复核日当作预测发布日。

- 季度估算 `output` 的增长、私人国内最终销售和国内收入均为按季折成年率的百分数。版次填1、2或3。没有国内收入估算就保留缺项，不能用国内生产总值代替。
- 月度消费 `spending` 保留真实消费本月及上月变化、总体与剔除食品和能源后的两套年度及月度价格变化。仅收到周报月度部分时，问答可独立显示新月变化，等待同比，不能套用上一月同比。
- 就业 `jobs` 将当月和前两个月的岗位变化按同一版填入。两个月合计修订额保留符号。居民价格 `prices` 使用美国全国城市消费者的总体指数。
- 联储 `policy` 的 `period` 用利率生效日，`change_bp` 的25表示提高0.25个百分点，其余利率用百分数。下一次会议第一天当地零时开始重新核对。只有原声明明确表示增长强劲、物价压力高或维持准备金充足时，才分别把 `growth_strong`、`inflation_elevated`、`ample` 记成1，否则记0。它们只转述原文。不能按市场涨跌推测。没有变动时也要记录新决议。
- 有预测表时才填 `outlook`。填写发布年下一年的增长、物价、失业、年底目标中点各自的中位数，全体利率预估范围和上版对同一年的估计。不能用中间一部分人的范围代替全体区间。

先把环境变量 `RELEASE_FILE` 设为刚核实的新摘要绝对路径。默认只做检查。人工读过原件并核对实际日期、数字、单位和版本，且任务范围包含保存资料时，再追加新一期。

```sh
PYTHONPATH=src python3 -m lei_signal.market_context.review_import policy --sources "$RELEASE_FILE"
PYTHONPATH=src python3 -m lei_signal.market_context.review_import policy --sources "$RELEASE_FILE" --record
PYTHONPATH=src python3 -m lei_signal.market_context.market_review "美国宏观综合解读详细"
```

检查只核结构、时间和相互关系，不能替人核实原文。读回验证资料先后、数据月份、上期修订、政策利率、预告时间、来源和缺项。收取晚于查询的摘要不参与回答。遇到同一次发布的矛盾数字应查原始修订文件，不覆盖旧记录。更换政策决定后不要沿用旧的严格同类结果。长期历史证据的更新另按研究登记与验证规则进行。
