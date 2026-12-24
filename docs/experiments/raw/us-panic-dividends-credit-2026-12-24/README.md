# 恐慌事件额外款研究 · 复算与复核
从仓库根目录运行。Python 3.11，沿用本机 pandas、numpy、pyarrow 与仓内策略验证代码。现有外盘位置见 storage.json，必须是原挂载设备。不要重用旧运行名。切勿覆盖已有材料。

```sh
export PYTHONPATH=src
R=docs/experiments/raw/us-panic-dividends-credit-2026-12-24
export RUN="audit-$(date +%Y%m%dT%H%M%S)"
O=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["output"])' "$R/storage.json")
mkdir "$O/$RUN" && cp "$O/verified/inputs.json" "$O/verified/distributions.csv" "$O/verified/prices.csv" "$O/$RUN/" &&
python3 "$R/study.py" && python3 "$R/check.py" &&
REPORT="$O/$RUN/report.md" python3 "$R/report.py"
```

要从行情来源重新截取，用另一全新 RUN 值，以 inputs.py 代替上面的 mkdir 和 cp，先比对截断后指纹，再做同一计算。对行情的过滤在读取时执行。历史变化不覆盖旧快照，发行人分配表支付日在2023年后者只保留应收资格。最新一次验证见 verified/results/review.json。按 inputs.json 查精确输入、版本以及核过的资料范围。公式、频率和范围见 protocol.md，失败留存与累计预算见 attempts.md，过程及证据分类见 closure.json。
- events 按触发年标识，2001属2000年开始的互联网泡沫破裂。ledger 含两种现金处理、各轮各买法每日资产；windows 中 paid_proxy 仅表示基金已付现金，不是当年正式企业分红。summary 中仅一轮的收益离散程度无定义。uncertainty 的整轮重抽只作诊断。
- bounds 对每个期限、每次剔除独立给出上限；maps 枚举所有决定，joint 维持一项条件在单项与组合中的取值一致。直接买为1，按月为0，按时间从早到晚排列。其它存量与月投保持不变。结果用小数，报表乘100；单笔资产单位人民币元，基金每份派息单位美元。上限不等于历史回报。
- 主控复核。2001年美联储表头及上下相邻列已读，周均与逐日数字相符。2008年只见部分行，未用。两篇论文只作问题辨析，第二篇文字提取缺位，不引用其精确数值为效果。正式原件或完整独立复验不足，不支持拿来执行。网页深度研究及谷歌笔记均未提交，不可当成成功收件；本地公开摘录与查重记录保留。修正范围仅限日期断言与排版，不换阈值。后续要检验其它买入时点须另行立题。
