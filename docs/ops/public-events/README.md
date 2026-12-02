# 雷系统资料怎样送到 Dots 周报

用户在 ChatGPT → Dots → SS 收「中美市场与产业大事」。每天的采集只落在自己电脑上，每周日北京时间 20:00 由原任务往同一个私聊发一次。首次预定运行是 2026 年 12 月 6 日。

## 交接位置

- 当前用户登录 Mac 后以及每天本地 18:30，已有的 `local.lei.weekly-events.collect` 直接运行主项目的 `python -m lei_signal.public_events`。这台 Mac 的时区是上海。关机或退出登录会影响采集，Dots 读本地文件也需要电脑可连接。
- 生产器调用雷系统已有的公开新闻更新入口，沿用来源清单、并发锁和失败重试间隔。它从独立公开库读取最近七个自然日中可核原文，再合并央行、统计部门、企业披露和系统里已有的行业对照数据。会议前的市场报价只在带时间的已存资料可用时提供。
- Dots 只读 MacBook Air 的 `~/.lei_signal_lab/weekly-public-events/public/weekly.json`；不需要账户、持仓、看盘网页、个人工作台或历史私聊。以后为现有主题补源或修采集，改雷系统即可。如发布格式发生不兼容变化，先升级版本，再同步调整这一个周报任务。
- 每次发布先留能逐字核对的完整快照，再一次替换固定文件。写入中断时，固定入口保留上次完整资料。原始页面和快照只留在本机。

## 周报怎么判断资料可用

`handoff` 中的 `schema_version` 为 1，`snapshot_id` 标识本次完整内容，`generated_at` 是本机实际生成时间。正文中的原件发布日期、数据所属月份独立保留。`coverage.status` 为 `complete`、`partial` 或 `unavailable`，`coverage.gaps` 给出未能核实的来源和原因。资料库本周没有收录符合条件的原件时，另看本周是否实际查过相关来源。

周日任务先核版本、文件日期和来源缺口。当天资料可用时才称本周已核；文件过期、电脑离线或来源失败时标明范围，直接从官网补充的事实另标来源。同一份结果最多三件，末尾给系统资料截至时间。正文章节和收件时间永久保存在原 Dots 任务。实际到点投递以 Dots 任务运行历史和私聊正文为准。

## 最近一次实读

2026 年 12 月 2 日，通过同一个 macOS 后台任务先后生成两个不同的周包。Dots 私聊独立读回第二份的编号前十二位、北京时间 20:07:25、部分来源未核实和原件最新日期 12 月 1 日，四项与该份存档一致。原任务已确认启用，周日 20:00；首次到点送达仍需以 12 月 6 日的任务记录为准。

## 安装和验收

在项目根目录用装有项目依赖的稳定 Python 3.11 或更高版本运行：

```sh
python3 scripts/launchd/install_weekly_public_events.py
```

安装器复用原任务名和时段，更换已有配置前保存在本地资料目录的 `schedule-backups/`。再次执行相同配置无需重新登记。采集代码直接取自本项目，原工作台脚本仅供历史查阅。

```sh
launchctl print gui/$(id -u)/local.lei.weekly-events.collect
launchctl kickstart gui/$(id -u)/local.lei.weekly-events.collect
PYTHONPATH=src python3 -B -m lei_signal.public_events --offline
```

第一条查实际登记，第二条可即时走同一后台入口，第三条只读当日已发布资料或回看保存的来源。检查固定文件与 `history/snapshots/<snapshot_id>.json` 是否逐字相同，再让 Dots 在同一私聊仅读固定文件回报生成时间、批次和缺口，无需重发整期。暂时停止通知可在 Dots 的既有任务点「暂停」。恢复旧采集方式可以卸载这个具体的后台任务，从上述备份恢复启动配置，再登记同一任务；所有公开资料和以往周包保留。
