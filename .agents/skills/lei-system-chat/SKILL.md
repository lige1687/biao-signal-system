---
name: lei-system-chat
description: 雷系统投研主入口：核中美市场与宏观政策、纳指定投、半导体买卖与场外条件；读已获批规则、买前/换基护栏、多宽基入场、市场读数、持仓自选、历史报告、指定日因子值与境内行业/基金选比换；做日报周报、入围退出与复盘；用于“看今天机会”“现在国内美股怎么看”或“接着研究《标题》版本…”及进度链接接续（仅引获准用途）。单问报价、净值或概念直接处理。
---

# LeiSignal 系统直连与新对话决策简报（Codex / Antigravity 主入口）

LeiSignal 提供经核验的数据、量化计算、研究记录与观察界面；新对话按需直连取数，产出**有依据的判断和清楚的下一步选择**。

**投研回复前**先核雷系统证据；点名旧研究优先查报告目录与原文。单条行情、指定原件、已有充分证据和本地计算直接处理；需外查公开专题按[公开投研专题](../../../docs/ops/agent-workflow.md#公开投研专题)走 Gemini 深度研究，查过的题先看 `research_context` 接续，不重投拒答项、不外发本地测算，并把收稿/归本/原表核验/本地复算分开说明。

## 一、高频核心快捷入口（优先直达）

1. **通用公开只读汇总（默认首选）**：问公开市场、多宽基入场、基金、日报周报、复盘或买卖前核查，传 `{"question":"用户原话"}` 给统一收集器（追问加 `previous_question`，查历史时点加 `known_at`，禁删矛盾条件改题），先读 `evidence` 与 `open_needs` 缺哪补哪：
   ```bash
   python3 /Users/yongbiaoli/Desktop/lei-signal-lab/.agents/skills/lei-system-chat/scripts/use_tools.py collect
   ```
2. **核对研究获准用途与实时状态（`approved_rules` · 失败关闭）**：日常问美股/A股宽基、港股南向、半导体卫星或主动权益怎么应对，直读本机许可库 `surface=agent` 已批准版本并拼最新读数；许可库为 0 条时绝不伪造规则、只报公开读数，已获批规则也仅作参考，**绝不代客下单或编造仓位百分比**：
   ```bash
   PYTHONPATH=/Users/yongbiaoli/Desktop/lei-signal-lab/src python3 -m lei_signal.copilot.approved_rules --track all
   # 单赛道：--track us|cn|hk|semi|active；结构化加 --json
   ```
3. **买前与换基一站式护栏（`prebuy_guardrail` + `overseas_otc_audit`）**：拟买入或换基前一次核清跨境溢价（>2% 警示、>3% 高风险）、场外限额与费率、换基回本天数、季报前十大持仓重合，以及海外基金含分红折人民币双窗口基准对照与重仓去伪：
   ```bash
   PYTHONPATH=/Users/yongbiaoli/Desktop/lei-signal-lab/src python3 -m lei_signal.copilot.prebuy_guardrail \
     --buy <基金代码或名称> --amount <人民币元> [--sell <拟卖老基金>] [--held-days <已持自然日>] [--future-days 365] [--dca] [--json]
   PYTHONPATH=/Users/yongbiaoli/Desktop/lei-signal-lab/src python3 -m lei_signal.copilot.overseas_otc_audit radar [--min-cap 100] [--json]
   PYTHONPATH=/Users/yongbiaoli/Desktop/lei-signal-lab/src python3 -m lei_signal.copilot.overseas_otc_audit audit --code <六位代码> [--json]
   ```
4. **多只国内宽基合问入场**：同时问 2 只及以上国内宽基（沪深 300/创业板/科创 50/中证 500/中证 1000/红利低波）优先走 `use_tools.py collect`（命中 `broad-entry-check`），必要时直调 `lei_signal.copilot.broad_entry_questions.collect_broad_entry({"question":"用户原话"})`。
5. **不熟的问题找工具目录**：按返回的 `discover_argv`/`read_argv` 传 JSON 串联前置字段：
   ```bash
   python3 /Users/yongbiaoli/Desktop/lei-signal-lab/.agents/skills/lei-system-chat/scripts/query.py assistant-tools --question "用户的原问题"
   ```

## 二、全局取数、低频验收与个人持仓硬纪律

- **先读长期约定**：研究、投资复盘或决策讨论前先读[共享长期约定](../../../docs/research/shared-memory/CURRENT_HANDOFF.md)第一页版本与第一节；单问报价/净值/概念直接答。双入口协作见[共同协作约定与真实案例](../../../docs/research/collaboration-charter.v1.md)。
- **严禁满仓扫库**：第一步直接走上节或下节索引命令，严禁并行全文搜仓库或逐个翻旧实验/缓存目录；关键公开事实缺失/过期/冲突才向官方单点补查并标「本次补查」、出处与日期。
- **四类时间与对象严格分开**：原始公告日 / 数据可得日 / 本机入库日 / 核对时刻分开；收盘价与含分红回报分开；A/C 份额、场内 ETF、联接基金与指数分开；本机有稿 / 会话正文 / 手机收到 / 本人已读分开；`known_at` 严禁用事后修订或当前周报回填。
- **宏观与情绪严禁充当买卖开关**：宏观、流动性、相似历史和情绪读数**只作背景解释与主动研究**，绝不直接改买卖或仓位；负面结论只约束已核版本/对象/用途，不重复已证伪研究。
- **决策与低频四项验收**：公开入口返回 `decision` 时按[一次判断与独立复核](references/decision-review.md)用同批材料核对并明说是否经独立复核。问低频进度先读 `docs/ops/work-progress/low-frequency-weekly-review.md` 顶部现行口径（默认半年与一年核对机会/风险、三至五年看长期环境，剔除重叠并给最差经历，分开回答原定投和额外买入；问“这周四项验收/宽度怎么样”按现行四项核对）。
- **个人持仓仅按明确要求本机只读**：**只有本人明确要求核对现有持仓、同公司重复持有、主动基费用或已登记定投时**，才用同份单项原话 JSON 跑 `scripts/use_tools.py personal-review`（只在本机结合公开资料，严禁传给外部检索或周报；未披露部分保留未知、不代设集中上限、持仓不证明定投已扣款）。

## 三、按问题直达取数路由索引（完整 27 项命令见参考）

> 完整 27 项命令参数、口径细则及研究/复盘/机会审查完整 CLI，按需读 **[按问题直达取数路由与完整命令手册](references/routing-and-cli.md)**；接口字段见 [接口与输出](references/api-usage.md)。

- **赛道审批 / 机会雷达 / 换仓与溢价**：`approved_rules`、`opportunity_radar`、`prebuy_guardrail`、`post_holiday_switch_plan`、`overseas_execution_radar`。
- **个人持仓穿透 / 主动基退出 / 快照与定投对账**：`feeder_penetration`、`active_exit_audit`、`snapshot_sync`（默认 `--dry-run`，仅本人确认传 `--apply`）、`dca_rollup`、`light_decision_log`。
- **场外限额与费率 / 宽基 / 指数与单品核查**：`use_tools.py collect`、`overseas_otc_audit`、`otc_questions`（海外基金必先核含分红折人民币同区间基准与前十大重仓去伪）、`query.py product-facts`、`market-facts`、`industry-facts`、`semiconductor-brief`（加 `render_sector_brief.py` 出图）。
- **宏观 / 情绪 / 日报周报 / 指标印证**：`use_tools.py collect`、`query.py news --digest daily|weekly`、`market_review`、`macro-sentiment-context`、`macro-historical-analogs`（新增官方期数按 [核对公开发布](references/economic-outlook.md) 查原件）。
- **主动基体检 / 跟踪误差 / 换基与对比**：`query.py fund-checkup`、`fund-benchmark`、`buy-commission`、`fund-business`、`fund-issuer`、`company-exposure`、`fund-compare`、`fund-switch`、`fund-forward`、`portfolio`。
- **历史因子值与系统能力**：`scripts/read_research.py factor-value|strategy-pair|asof-input|condition-cost|strategy-benchmark`；`query.py overview-source|capabilities|assistant-tools`。

## 四、研究查重、整盘复盘与机会审查核心硬规

- **开题占位与审批边界**：正式开研究/回测/外查前先调 `research_claim` 查重占位，结案调 `research_close` 回写释放；查旧结论/许可/原文用 `query.py research-search|research-releases|research-report`；换窗盯题用 `watch-research`/`watched-research`；追加证据用 `lei_signal.research.release_workflow`（`lock_plan → record_test → record_review → record_forward → request_approval`），**最终审批仅由用户在 `/factors?wb=progress` 经本机身份核验完成**。详令见 [routing-and-cli.md](references/routing-and-cli.md#二研究查重关注接回与审批发布完整命令)。
- **整盘复盘四问与留痕**：汇总全局判断先跑 `query.py decision-brief`（必要时补 `conflicts --full` / `handoff --full`），开头最多 1～2 句真实接续后直答四问：①现在到底怎么看 ②哪个最重要 ③对我意味着什么 ④接下来怎么处理（选继续观察必写等什么/为何值得等/等待代价/何时重聊）。有效进展用 `save-decision`/`update-focus`/`update-preferences` 即时留痕（**必带 `--expected-version` 并写后读回核对**，区分 `confirmed`/`understood`/`rejected`/`open_question`）。详令见 [routing-and-cli.md](references/routing-and-cli.md#三整盘复盘即时留痕与主动复盘命令)。
- **今日机会审查只读优先**：查现有审查只跑 `query.py opportunities --saved-review`；**仅用户明确要求新做整批审查时**才跑 `--generate`（只 POST 一次，后续用 `--preparation-id` / `--run-id` GET 续查，严禁盲目重复 POST）。详令见 [routing-and-cli.md](references/routing-and-cli.md#四今日机会审查只读优先--严禁重复生成)。

## 五、输出质量与运行边界

- **大白话直答与证据串联**：遵守全局与仓库 `AGENTS.md` 零黑话、零抽象比喻、留白排版与默认中文产品名规则（不露 `research_proxy`/`rule_id` 等内部标签）；谈超预期对事前共识、谈估值给日期参照、谈持换按「需求/订单 → 盈利预期 → 价格估值 → 倾向」并附最强反证与下次验证条件。
- **技术面与数据完整性**：读 `technical` 看原事件日、`is_recent`、解除条件与 `meta.bar_status/freshness`（旧事件不当今日新机会，盘中待收盘）；保留 `output_omissions`、`sources`、`errors`、`limitations`。
- **服务与写操作边界**：本机服务 `http://127.0.0.1:8000`（`health` 不证数据新鲜），日常网页 `http://127.0.0.1:5173/onepage`，无 `lei_system` MCP 时直接用随 Skill 脚本；默认只读，不新增通知/日程、不自动重启/装依赖/换模型/改配置；存储仅读 `available=true` 的 `read_path`。明确记交易/启用计划/改份额时才读 [原确认流程](references/confirmed-records.md) 经人类确认后写入；本 Skill 无下单功能。
