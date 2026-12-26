# 跨机总控验收与入库交接单（美股核心科技与半导体两轮研究，2026-12-25）

> **目标**：把 MacBook Pro 上独立完成并经闭卷审计的两轮美股科技/半导体研究（① 管理层电话会与 SEC 财报语气情绪；② 四柱“真金白银与实体周期”发散研究 + ALFRED 实时发布快照审计）安全接入主力机 `main`，完成核验、总表登记与反例库回写。
> **当前唯一卡点**：两轮成果仅推送在独立分支 `research/us-tech-semicap-2026-12-25`（基于 `origin/main` `7dae1998`），**刻意未改**共享文件（`docs/experiments/registry.json`、`docs/experiments/INDEX.md`、`docs/research/strategy-lab-knowledge.v1.json`）以保证零合并冲突。
> **主力机总控下一步**：先核验 SHA256 指纹与 26 项离线单测，再决定将两份草稿归档入 `docs/experiments/`、登记 `registry.json`/`INDEX.md`、把两条核心反例回写 `strategy-lab-knowledge.v1.json`，并按需把唯一冻结观察项 `P4c_realrate_dfii10_weekly (w50)` 记入影子观察台账（**零生产接入**）。

## 关键名词对照表

| 名称 | 含义 | 本交接中地位 |
| :--- | :--- | :--- |
| Round 1（`us-tech-semicap-tone-2026-12-25`） | 美股 18 家科技/半导体龙头 1,457 场电话会 + 772 份 SEC 官方财报语气过热研究（借鉴 Jiang et al. 2019 JFE） | **ELIMINATE（淘汰）** |
| Round 2（`us-tech-semicap-real-cycle-2026-12-25`） | 四柱“真金白银与实体周期”发散研究（半导体 XBRL、云厂商 CapEx、美官方电子产出/订单、信用利差/金融条件/实际利率） | **0 ADOPT / 1 WATCH / 9+ REJECT** |
| `ALFRED` | 美联储官方实时历史发布库（记录某天当时真正公开的数值，非事后修订值） | 本轮核心闭卷审计武器，直接否决 `NFCI`/`STLFSI4` |
| `NFCI` / `STLFSI4` | 芝加哥联储金融条件指数（卡尔曼滤波）/ 圣路易斯联储压力指数（PCA） | **永久避坑反例**：存在长历史倒推回填与事后前视修订 |
| `P4c_realrate_dfii10_weekly (w50)` | 美国 10 年期 TIPS 实际利率（`DFII10`，ALFRED 零修订）周频 126 日变化 `>+0.75%` 次日半仓刹车 | 唯一冻结影子观察（`WATCH`），**禁止直接进生产或再调参** |

---

## 一、用户真实意图与不可突破红线

1. **系统定位**：仅限第一层/第二层季度或周度级美股核心科技与半导体中期过热/风险刹车观察（对应 Path A），**不做短线择时，不做 A 股选股买点**。
2. **账户硬红线**：只做多（`weight ∈ [0, 1]`）、零息现金为主口径（附 `1.5%` 现金与 `0/1/10/20bp` 费用敏感性），**不碰国债与黄金**。
3. **证据与诚实红线**：严格按公开日/实时发布版本零前视对齐；对比最硬简单基线（一直持有、美股月末年线、半导体资本周期，以及 Path A 等暴露静态降杠杆基准）；**无真实稳定增量必须诚实淘汰，绝不硬算假结论或放宽阈值补救**。
4. **并发隔离红线**：本分支只含这两轮研究的独立目录与单测，**未修改** `src/`、`configs/`、生产策略或任何共享总表，也不包含 Pro 上其他并发窗口未提交文件。

---

## 二、全部交付文件与原始证据清单（均相对仓库根）

全部 26 个核心文件及本交接单的精确 SHA256 已封存于 [`handoff-manifest.json`](handoff-manifest.json)。

### Round 1：管理层业绩电话会与 SEC 财报语气（`ELIMINATE`）
- 独立草稿：`docs/research/proposals/us-tech-semicap-tone-2026-12-25/RESEARCH-DRAFT.md`（SHA256 `6869160f27d2be1591c13364e01b99f2c7138c693b20df8edd76c5b4dbb627c2`，已含 v1.0/去重门禁全部要素，可直接升格至 `docs/experiments/us-tech-semicap-tone-2026-12-25.md`）
- 闭卷独立审计：`docs/experiments/raw/us-tech-semicap-tone-2026-12-25/independent_audit_2026_12_25.json`（零误差复算 57 组回测）
- 第一关体检与主实验原始数据：`docs/experiments/raw/us-tech-semicap-tone-2026-12-25/`（`gate1_health.json`、`quarterly_panel_2008_2025.csv`、`study_results_2026_12_25.json`、`robustness_diagnostics_2026_12_25.json`）
- 抓取/回测脚本：`docs/research/proposals/us-tech-semicap-tone-2026-12-25/`（`fetch_real_corpora.py`、`gate1_data_health_check.py`、`run_tone_study.py`、`run_robustness_diagnostics.py`、`task-state.json`、`claim.lock`）
- 离线单测：`tests/unit/test_us_tech_gate1_health.py`、`tests/unit/test_us_tech_tone_study.py`

### Round 2：四柱真金白银与实体周期 + ALFRED 审计（`0 ADOPT / 1 WATCH / 9+ REJECT`）
- 独立草稿：`docs/research/proposals/us-tech-semicap-real-cycle-2026-12-25/RESEARCH-DRAFT.md`（SHA256 `f8293f4c97efe142ff54ae7e90de3888ee7e97b29924e2b88f4e15acaa61c426`，可直接升格至 `docs/experiments/us-tech-semicap-real-cycle-2026-12-25.md`）
- 闭卷独立审计与 ALFRED 快照证据：`docs/experiments/raw/us-tech-semicap-real-cycle-2026-12-25/independent_audit_real_cycle_2026_12_25.json`（零误差复算 193/193 项指标）
- 体检、高原与主实证原始数据：`docs/experiments/raw/us-tech-semicap-real-cycle-2026-12-25/`（`gate1_real_cycle_health.json`、`xbrl_quarterly_pillars_2010_2025.csv`、`real_cycle_study_results_2026_12_25.json`、`plateau_and_combo22y_2026_12_25.json`）
- 抓取/回测脚本：`docs/research/proposals/us-tech-semicap-real-cycle-2026-12-25/`（`fetch_real_cycle_data.py`、`run_real_cycle_study.py`、`run_plateau_and_combo_22y.py`、`task-state.json`、`claim.lock`、`handoff-manifest.json`）
- 离线单测：`tests/unit/test_us_tech_real_cycle_study.py`

> **原始大体积语料说明（不入 Git）**：原始 HuggingFace 电话会、SEC HTML/XBRL、FRED CSV 缓存在 Pro 本机 `~/.lei_signal_lab/cache/`（约 346 MB，未入仓库）；全部 26 项单测与所有原始结果 JSON **无需缓存即可在主力机离线验证**。若主力机需从零重跑全套实证，直接运行两个 `fetch_*.py`（全部走公开免费官方源，零写死本机路径）再运行 `run_*.py` 即可复现。注：`gate1_health.json` 内记录的 4 处 `/Users/liyongbiao/...` 为当时运行机器的审计留痕路径，不修改原件。

---

## 三、已完成、已验证与未验证边界（含踩过的坑）

1. **已实测并经闭卷零误差复算**：
   - Round 1：1,457 场电话会 + 772 份 SEC 财报，管理层语气相对一直持有/月末年线/资本周期全无稳定增量；2020-03 暴跌前 15 场电话会 93.3% 偏乐观、完全预警失效；2023Q3–2025Q4 AI 牛市连续 9/10 季误报踏空。已记录并修复 29% 电话会 Q&A 误切分（修复后回测更差）及 `AMD` 20Q4–21Q2 3 季上游缺口（剔除后结论不变）。
   - Round 2：ALFRED 实证证明 `NFCI` 在 2011-05 前不存在（2008 年大胜全是事后双向卡尔曼滤波回填），且 2020-03 存在 `+0.467/+0.537` 事后前视修订（实时拖到 2020-03-23 最低点才触发）；修正 2020 实时点后，上线以来 14.5 年 5/5 ETF 相对等暴露基准全线为负（`SOXX ΔSharpe=-0.033 p=.952`, `SPY ΔSharpe=-0.035 p=.875`）。`STLFSI4` 同样 2022 年底才上线且 PCA 跨阈值修订，一并作废。
   - 唯一零修订（ALFRED `0.00%` 修订）且跨 5 只 ETF 均为正的 `P4c_realrate_dfii10_weekly (w50)`：22 年 `SOXX +1.3%/+0.045/p=.138`，剔 08 后 16 年 `SOXX +0.1%/+0.004/p=.475`；但 22 年仅 5 次事件（剔除 2022 后近 16 年 5/5 ETF 转负）、预注册月末版失败、两轮共试 `m=56` 变体未过 Holm-Bonferroni 校正，严格限制在冻结影子观察（`WATCH`）。
   - 其余三柱（半导体 XBRL CapEx/库存、云厂商 CapEx、美官方电子产出/订单）与信用利差 `BAA10Y` 均因滞后拐点、小样本悬崖、3 处 XBRL 标签缺陷（`NVDA`/`KLAC`/`ASML`）或 23 次来回打脸淘汰。
2. **未验证边界**：未做生产代码接入、未做真实资金模拟、未修改 `main` 共享登记表与知识库；`P4c_realrate_dfii10_weekly (w50)` 的未来前向样本外表现需靠冻结影子观察逐步积累，不得回溯调参。

---

## 四、主力机总控验收与入库指令

### 1. 一键离线核验（不需联网、不需外盘缓存）
```bash
git fetch origin research/us-tech-semicap-2026-12-25
git checkout research/us-tech-semicap-2026-12-25

# 校验 27 个移交文件 SHA256 与行数（应全部 OK）
python3 - <<'PY'
import hashlib, json
from pathlib import Path
m = json.loads(Path("docs/research/proposals/us-tech-semicap-real-cycle-2026-12-25/handoff-manifest.json").read_text())
bad = []
for item in m["files"]:
    p = Path(item["path"])
    if not p.is_file():
        bad.append((item["path"], "MISSING"))
    elif hashlib.sha256(p.read_bytes()).hexdigest() != item["sha256"]:
        bad.append((item["path"], "SHA256_MISMATCH"))
print(f"checked={len(m['files'])}, failures={len(bad)}", bad)
assert not bad
PY

# 跑通 26 项离线单元测试
python3 -m pytest tests/unit/test_us_tech_gate1_health.py tests/unit/test_us_tech_tone_study.py tests/unit/test_us_tech_real_cycle_study.py -q
```

### 2. 验收通过后的合入与归档清单（由主力机总控在 `main` 顺序执行）
1. 将两份独立草稿复制/升格到 `docs/experiments/`：
   - `docs/research/proposals/us-tech-semicap-tone-2026-12-25/RESEARCH-DRAFT.md` → `docs/experiments/us-tech-semicap-tone-2026-12-25.md`
   - `docs/research/proposals/us-tech-semicap-real-cycle-2026-12-25/RESEARCH-DRAFT.md` → `docs/experiments/us-tech-semicap-real-cycle-2026-12-25.md`
2. 在 `docs/experiments/registry.json` 追加以下两条（注意核对实际 `report_sha256`）：
```json
"docs/experiments/us-tech-semicap-tone-2026-12-25.md": {
  "category": "情绪与内部人语气",
  "verdict": "fail",
  "oneLiner": "18家美股科技/半导体1,457场电话会+772份SEC财报闭卷验证：管理层语气相对一直持有、月末年线与资本周期均无增量，2020-03完全失灵、2023-2025AI牛市连续误报，诚实判淘汰。",
  "report_sha256": "6869160f27d2be1591c13364e01b99f2c7138c693b20df8edd76c5b4dbb627c2",
  "raw_directory": "docs/experiments/raw/us-tech-semicap-tone-2026-12-25",
  "execution_status": "completed",
  "effect_status": "eliminated_no_increment_over_baselines",
  "output_manifest": "docs/research/proposals/us-tech-semicap-real-cycle-2026-12-25/handoff-manifest.json"
},
"docs/experiments/us-tech-semicap-real-cycle-2026-12-25.md": {
  "category": "宏观与实体周期",
  "verdict": "mixed",
  "oneLiner": "四柱实体周期与宏观刹车闭卷审计：0项入生产、1项冻结影子观察（DFII10实际利率周频半仓，无修订但22年仅5事件且未过56变体多重检验）、9+项淘汰；ALFRED揪出NFCI/STLFSI4致命回填与前视修订陷阱。",
  "report_sha256": "f8293f4c97efe142ff54ae7e90de3888ee7e97b29924e2b88f4e15acaa61c426",
  "raw_directory": "docs/experiments/raw/us-tech-semicap-real-cycle-2026-12-25",
  "execution_status": "completed",
  "effect_status": "0_adopt_1_watch_freeze_only_9_reject",
  "output_manifest": "docs/research/proposals/us-tech-semicap-real-cycle-2026-12-25/handoff-manifest.json"
}
```
3. 在 `docs/research/strategy-lab-knowledge.v1.json` 的 `anti_patterns` 追加两条永久避坑记录：
   - **`ap-us-tech-mgmt-tone-20261225`**（`domain: "sentiment"`）：美股科技与半导体管理层电话会/SEC 财报口头语气存在长期公关化乐观漂移，对 2020-03 突发外生冲击零预警，在 AI 算力牛市连续误报，叠加以月末年线/资本周期反降年化 1.5–6.5pp（`report: "docs/experiments/us-tech-semicap-tone-2026-12-25.md"`，`status: "permanently_eliminated"`）。
   - **`ap-fred-kalman-pca-fci-lookahead-20261225`**（`domain: "macro_timing"`）：严禁直接用 FRED 上带双向卡尔曼滤波或全样本 PCA 的合成金融条件指数（`NFCI`、`STLFSI4`）做长历史回测；ALFRED 实时发布快照证实 `NFCI` 2011-05 前不存在（2008 大胜全属事后倒推回填）且 2020-03 注入 `+0.47/+0.54` 前视修订，修正后上线以来 14.5 年 5/5 ETF 全线跑输等暴露基准；同时企业季报 CapEx/库存与官方电子产出滞后股价拐点 1–3 季（`report: "docs/experiments/us-tech-semicap-real-cycle-2026-12-25.md"`，`status: "permanently_eliminated"`）。
4. 在 `docs/experiments/INDEX.md` 追加两行索引，并运行 `python3 scripts/check_repo_hygiene.py` 确认全绿。
5. **影子观察台账（可选，不进生产）**：仅按冻结规则记录 `DFII10`（10Y TIPS 实际利率）周五收盘 `Δ126 交易日 > +0.75%` 次日半仓（`w50`）的前向触发日志，禁止再搜阈值或接入实盘交易。

> **动手前先用 5 行复述你理解的目标、约束和将依据的文件路径，无误再开工。**
