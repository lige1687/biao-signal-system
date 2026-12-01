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
| 冷实验大包与运维媒体 | `docs/experiments/raw/`（历史冷包已外迁外盘）、`docs/ops/media/`、`docs/ops/recovery/` | 已封存原件见外盘 `/Volumes/win+mac通用/lei-signal-lab-cold-archive/`，不占本地检索 |

## 三、启动与日常验收唯一命令

- 启动/重启本机看板：`biao`（或 `bash scripts/biao-ctl.sh restart`）
- 仓库与规则健康自检：`python3 scripts/check_repo_hygiene.py`
- 开题防重查重：走 `strategy_lab preflight` 联查五大历史底账
