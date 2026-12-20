# 纳斯达克100换股前，股价不动会带来多大变化

## 一句话结论（大白话）

**12月18日股价完全不动，只套用纳斯达克100公告的新名单，站上200日均线的比例就会从50.51%升到54.08%，增加约3.58个百分点。** 20日比例不变，50日增加约1.49个百分点。新名单首个收盘最早在北京时间12月22日早上5时，实际变化尚待核对。以上是计算名单影响，不能用来判断股价会怎么走。

## 先固定在美东12月18日

[纳斯达克名单与收盘报价](https://api.nasdaq.com/api/quote/list-type/nasdaq100)明确标注美东12月18日，101行、101个不同证券代码，与[指数总览](https://indexes.nasdaq.com/Index/Overview/NDX)一致。指数以100家公司命名，同一家公司可能有多类股票。不能把能计算的证券数固定成100。[12月11日公告](https://www.nasdaq.com/press-release/nasdaq-announces-annual-reconstitution-nasdaq-100-indexr-2026-12-12)写明五进五出，美东12月21日开盘前生效。替换后的名单只是假设，仍须核当日完整名册。

|期限|旧名单站上及有效数|同一批价格套新名单|只换名单造成的变化|
|---|---|---|---:|
|20个交易日|65只，共101只|65只，共101只|0个百分点|
|50个交易日|49只，共101只|50只，共100只|增加1.49个百分点|
|200个交易日|50只，共99只|53只，共98只|增加3.58个百分点|

差额按原分数计算，最后才四舍五入。价格严格高于最近相应交易日的平均收盘才算站上。只数家数会掩盖可比较的总数发生变化。调入、调出各五只。20日各3只站上，50日分别2只和1只，200日分别4只和1只。调入一只只够20日。

## 怎样核对资格和资料

- 旧名单及调入合计106只。全用美元，按交易所日历核对价格和成交量，在同一来源上按现金分红与拆股调整。逐只核实原名单报价与长桥所示12月18日收盘，另五只也核实。这是北京时间12月21日复查的资料，不能提前当作18日已知。未用其他指数名单或跟踪基金持仓替代正式成分。
- [Anthropic于11月19日开始交易](https://www.nasdaq.com/newsroom/anthropic-marks-ipo-at-nasdaq)，截至18日有21个收盘。纳入20日，50日、200日均不足。[太空探索技术公司6月12日开始交易](https://www.nasdaq.com/newsroom/spacex-ipo-rocket-company-launches-historic-ipo)，共有132个收盘。霍尼韦尔航空业务按[6月29日开始正常交易](https://www.honeywell.com/us/en/news/press-releases/2026/06/honeywell-aerospace-completes-spin-off-from-honeywell-technologies-and-begins-trading-on-nasdaq)计算，共122个。后两只均不够200日。上市前有报价不代表已经正常交易。
- 主要资料来自雅虎财经，调整记录共核203笔现金分派和6处拆股或分拆的比例变化。[通用汽车](https://investor.gm.com/news-releases/news-release-details/gm-announces-transfer-stock-exchange-listing-nasdaq)和[希尔顿](https://stories.hilton.com/releases/hilton-announces-planned-transfer-of-stock-listing-to-nasdaq)由纽交所转板，在原证券下连续计算。另一来源转板前成交量为零，未拿它证明有成交。原来源每天有交易，按两种调整价格计算的站上方向一致。
- **反例和风险**　腾讯给出的霍尼韦尔部分早期调整价有38天为负，已排除。按[分拆和并股规则](https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2026-399)和[5月](https://www.honeywell.com/us/en/news/press-releases/2026/04/honeywell-announces-quarterly-dividend)、[8月](https://www.honeywell.com/us/en/news/press-releases/2026/07/honeywell-technologies-announces-quarterly-dividend)、[11月](https://www.honeywell.com/us/en/news/press-releases/2026/09/honeywell-technologies-announces-quarterly-dividend)分红另算，200日仍站上。分拆部分使用分派前最后一个交易日的预交易价作敏感性核对，不能视作官方调整系数。即使剔除这只共同成分，200日只换名单也增加约3.61个百分点。
- 另一处明显不同是6月16日太空探索技术公司的收盘，两处相差9.59美元。该日不在任何有效窗口内，未拿两数平均或填补空白。另有少量半美分精度差。逐项按第二份行情与分拆复核后，三个期限的站上方向一致。上市不足、交易中断和缺报价须分开标注。

**验收结论**　12月18日旧名单和同价对照达到当前验证要求。新名单首日走势证据不足。对照基准是保留旧名单，增量仅为名单替换的统计影响，组合收益未测。

## 后续核对与边界 ARCHIVE

**开题查重和隔离**　接续[12月8日约定](../research/proposals/quant-direction-discovery-increment-2026-12-06/timing-model-evidence/supplement-breadth-rebalance-december-2026-12-08.md)。旧任务已核公告和交易时刻。这次补上生效前最后一个实际收盘及资料覆盖。查重命中的美国金融状况择时反例不在此处重跑。只做观察资料核对，没有收益回测、调参、样本外验证或新的闭卷成绩。没有改变买卖。

取到正式新名单与首日收盘后，先核调样是否有临时变化。再用两日相同且连续可比较的股票，逐只核对新站上和跌破。不能把前述3.58个百分点直接从另一日的结果中机械扣除。若资料异常仍不能解释，受影响的比较保持空白。[核对依据与复算方式](raw/weekly-breadth-rebalance-2026-12-21/README.md)与[原计划](../ops/work-progress/nasdaq-december-2026.md)均已保留。
