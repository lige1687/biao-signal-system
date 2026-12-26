# 跨机研究交接说明（MacBook Pro → 主力机 AI，2026-12-26）

- **目标**：将本轮在 MacBook Pro 上完成的 3 块独立研究成果（双路径低频/宏观研究流程规范升级、挤压突破 Stage 1+2 独立闭卷复核、低换手 200 日均线 + 高波动减半仓共享资金组合验证）无冲突同步回主力机仓库。
- **当前唯一卡点**：本分支 `research/hv-brake-dual-path-2026-12-25` 刻意**未修改**任何中央总表（`docs/experiments/registry.json`、`INDEX.md`、`experience.json`、`module_winrate.json`、`docs/research/definitions.v1.json`）及 `src/`、`configs/`，需由主力机统一核对差异并决定是否登记入总表或开启未来影子观察。
- **下一步**：主力机 AI 拉取本分支后，先用 `HANDOFF-MANIFEST.json` 校验文件指纹、跑通 30 项单测与 `check_repo_hygiene.py`，再按需将两套独立研究目录直接检出，并对 8 份研究规范改动做逐文件 diff 合并。

## 关键名词对照（与用户已对齐）
| 术语 | 本轮精确含义 |
|---|---|
| 双路径流程（Path A / Path B） | 取消“单市场硬卡 15 次直接否定”；Path A（宏观/风险状态）定位为环境打分/仓位上限/风险刹车，强制附精确事后等暴露对照；Path B（技术形态）锁定参数零调参、跨市场扩池并去同周/同指数重复后检验条件超额 |
| 高波动减半仓刹车（`hv_half`） | 前一日 20 日真实波幅占收盘价比例处于近一年前 20%（`ATR20_pct_pctl(t-1) > 0.80`）时，将对应均线活跃槽位目标仓位减半（空仓与减半现金严格留作现金，不挪仓） |
| `ADOPT / WATCH / REJECT` | 事前锁定三态裁决：`WATCH` = 通过跨周期回撤、精确等暴露对照与压力成本核验，但未同时满足预设全部严门槛（如主组合双边换手 `<=250%` 或美股留白期年化代价 `>=-0.50pp`） |

## 1. 本分支包含的 3 笔线性提交（已严格排除同级窗口 `us-tech-semicap-*`）

1. **Commit 1（双路径规范升级）**：
   - 修改 `docs/research/current-standards.json`、`research-question-method-standard.md` (1.3.0)、`factor-increment-evidence-standard.md` (1.2.0)、`experiment-backtest-principles.md` (v1.3)、`experiment-report-template.md` (1.3.0)、`lei-factor-research-mission.md` (1.2.0)、`research-workflow-usage.md`、`docs/research-playbook.md`
   - 新增 `tests/unit/test_research_standards_dual_path.py`
   - **合并注意**：若主力机近期也修改过上述规范文件，请先 `git diff` 对照后手工合入，勿盲目覆盖。
2. **Commit 2（挤压突破 Stage 1 + Stage 2 独立复核）**：
   - `docs/research/proposals/squeeze-breakout-etf-2026-12-25/`（`RESEARCH-DRAFT.md` 保持 Stage 1 停机原样 + 增补 `STAGE2-VERIFICATION-REPORT.md` + `task-state.json` + `claim.lock`）
   - `docs/experiments/raw/squeeze-breakout-etf-2026-12-25/`（`stage1_trigger_count.py`、`stage1_results.json`、`dataset_manifest.json`、`test_stage1_rules.py`、`stage2_verification.py`、`stage2_results.json`）
   - `tests/unit/test_squeeze_breakout_stage2.py`、`tests/unit/test_stage2_report_consistency.py`
   - **核心结论**：挤压突破（Path B）**淘汰 (`REJECT`)**；单标的日频高波刹车（Path A）**有条件采纳（限均线框架）**；8 项仓库配套指标增量 **0 采纳 / 2 观察 (`b200>70%`, `mom_12_1`) / 6 淘汰**。
3. **Commit 3（低换手 200 日线 + 高波动刹车共享资金组合研究 + 本交接清单）**：
   - `docs/research/proposals/low-turnover-hv-brake-portfolio-2026-12-25/`（`PROTOCOL.md`、`RESEARCH-REPORT.md`、`task-state.json`、`claim.lock`、`HANDOFF-README.md`、`HANDOFF-MANIFEST.json`）
   - `docs/experiments/raw/low-turnover-hv-brake-portfolio-2026-12-25/`（`run_portfolio_hv_brake.py`、`portfolio_results.json`）
   - `tests/unit/test_low_turnover_hv_brake_portfolio.py`
   - **核心结论**：6 项预登记低换手共享资金组合 **0 `ADOPT` / 6 `WATCH` / 0 `REJECT`**（全部通过三大跨周期、二分法精确等暴露对照及 20bp/1.5% 压力测试；`weekly_band2_sma200 + hv_half_weekly` 主组合双边换手 285.5%、回撤 -18.94%→-14.49%、12 年含 2015 股灾回撤 -40.70%→-26.39%；探索版周频滞回刹车双边换手 252.6%、回撤 -12.95%）。

## 2. 已验证与未验证边界

- **已验证（全相对路径，零写死本机目录）**：30 项新增单元/规范/回归测试全绿（`pytest` 1.58s）、`scripts/check_repo_hygiene.py` exit 0、所有组合账户日终资金守恒误差 `< 1e-6`、防前视截断扰动测试通过、二分法事后等暴露对照误差 `<= 0.05pp`、月度再平衡漂移拆解确认刹车本身贡献约 71%–85% 改善。
- **未验证 / 需主力机决定的项**：① `2022–2026` 属复用历史留白期，尚未经历未来新行情冻结观察；② 未在中央 `docs/experiments/registry.json` 与 `INDEX.md` 登记，也未接入 `src/` 生产代码或 UI 提示；③ 实盘高波日境内跨市场 ETF 溢折价与流动性滑点需在影子观察阶段核对。

## 3. 主力机 AI 接手命令

```bash
# 1. 拉取远端交接分支（不自动合并）
git fetch origin research/hv-brake-dual-path-2026-12-25

# 2. 直接检出两套独立研究报告、脚本、结果与单测（无冲突，不碰总表与规范）
git checkout origin/research/hv-brake-dual-path-2026-12-25 -- \
  docs/research/proposals/squeeze-breakout-etf-2026-12-25 \
  docs/experiments/raw/squeeze-breakout-etf-2026-12-25 \
  docs/research/proposals/low-turnover-hv-brake-portfolio-2026-12-25 \
  docs/experiments/raw/low-turnover-hv-brake-portfolio-2026-12-25 \
  tests/unit/test_squeeze_breakout_stage2.py \
  tests/unit/test_stage2_report_consistency.py \
  tests/unit/test_low_turnover_hv_brake_portfolio.py

# 3. 单独审查 8 份规范更新差异（确认无覆盖冲突后再合入）
git show origin/research/hv-brake-dual-path-2026-12-25~2 --stat
git diff HEAD origin/research/hv-brake-dual-path-2026-12-25~2 -- docs/research/ docs/research-playbook.md

# 4. 校验指纹、跑单测与目录归置自检
python3 scripts/check_repo_hygiene.py
pytest tests/unit/test_low_turnover_hv_brake_portfolio.py \
       tests/unit/test_squeeze_breakout_stage2.py \
       tests/unit/test_stage2_report_consistency.py -q
```

动手前请主力机 AI 先用 5 行复述你理解的目标、约束和将依据的文件路径，确认与主力机现有规范无冲突后再合入或登记总表。
