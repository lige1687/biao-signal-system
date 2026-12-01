# 唯一活入口与冻区地图（3 秒定位 · 防改错入口、防搜到旧代码）

> 2026-12-01 固化｜Antigravity / Codex 接手本项目先瞄本页，直接去活入口干活，默认不碰冻区。

## 一、四个唯一现役活入口（只改这里）

| 模块 | 唯一现役路径 | 说明 |
| :--- | :--- | :--- |
| 桌面网页看板 | `web/src/` | 唯一现役前端（只做桌面端，顶栏 5 主页：今日总览 / 大盘指标 / 看盘 / 持仓 / 选品排雷 + 变化账本 `/changes`） |
| 后端主服务与研究引擎 | `src/lei_signal/`（不含 `ui/`） | `api/` 接口、`strategy_lab/` 防过拟合与防重引擎、`market_context/` 宏观风向标、`fundamentals/` 选基排雷、`copilot/` 复盘助手 |
| 现役运维与自检脚本 | `scripts/` 根层（非 `archive/`） | 日常启停 `biao-ctl.sh`、仓库门禁 `check_repo_hygiene.py`、定时预计算与校验脚本 |
| 现役规则与研究底账 | `AGENTS.md`、`docs/ops/work-progress/active-board.md`、`docs/experiments/registry.json`、`docs/research/strategy-lab-knowledge.v1.json` | 规矩单一真源、一屏热进度板、实验总登记簿与反例/经验库 |

## 二、四个已冻结 / 只读归档区（严禁修改，默认已从检索屏蔽）

| 区域 | 路径 | 规则 |
| :--- | :--- | :--- |
| 旧版 Streamlit 界面 | `src/lei_signal/ui/`、`.streamlit/` | **永久冻结禁碰**，所有界面改动只走 `web/src/` |
| 微信小程序目录 | `miniapp/` | **已冻结**，不做维护与适配 |
| 历史归档脚本与旧文档 | `scripts/archive/`、`scripts/legacy_recovery/`、`docs/archive/`、`docs/ops/work-progress/archive-*/` | 只读历史留档，不从里面抄旧口径 |
| 冷实验大包与运维媒体 | [外迁清单与研究进度原件恢复索引](archive-inventory/2026-12-01.json)、[本机媒体位置](media/README-MOVED-TO-EXTERNAL.md)、[本机恢复包位置](recovery/README-MOVED-TO-EXTERNAL.md) | 2026-12-01 批次登记在外盘 `lei-signal-lab-cold-archive-20261201/`。本机保留的实验和正在写入的研究仍沿用原路径。 |

旧实验在本机找不到时，先查实验登记和迁移清单。已登记为外迁的资料接盘核对后可复用；外盘未接时注明“原件待核”，保留原结论的出处，避免重复开题。判定杂项前要核对看板、测试、研究登记和当前任务实际读取的资料。移走被引用的原件会让已有研究失去依据。

研究进度依赖的 28 份原件另有本机校验副本，索引中记有包名、位置和逐文件指纹。恢复时解到空目录，核对内容后只补缺失项。每周巡检同时核对研究进度页使用的资料，月度盘点只列出需要复核的旧资料。

## 三、启动与日常验收唯一命令

- 启动/重启本机看板：`biao`（或 `bash scripts/biao-ctl.sh restart`）
- 仓库与规则健康自检：`python3 scripts/check_repo_hygiene.py`
- 开题防重查重：走 `strategy_lab preflight` 联查五大历史底账
