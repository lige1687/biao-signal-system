# Wave 2 Top 6 Audit Report — S&P 500 PIT Breadth, A-Share 31 Delisting Gaps & 50 Liquidated CN Funds, and `lei-alfred` Revision-Illusion Gate

- **Audit Date**: `2026-12-25`
- **Auditor**: `pit-alfred-auditor`
- **Workspace**: `/Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_pit_alfred/` (`lei-signal-lab` strictly read-only, zero private holdings/secrets read)

---

## Executive Summary & Decisions

| Workstream | Core Empirical Finding | Verdict / Gate Decision |
|---|---|---|
| **Part A — S&P 500 PIT Breadth (2015–2026)** | `804` unique PIT tickers (`2015–2026`); **`310`** missing from `backtest_pool_us`, **`301`** from SSGA `503`. Pure ex-post 503 survivorship bias on `breadth_50`: **`+2.00 pp`** mean (`MAE 2.40 pp`, max `+9.83 pp`); on `breadth_200`: **`+3.72 pp`** mean (`MAE 3.80 pp`, max `+10.05 pp`). Extreme trigger union flip rates: `b50 <= 15%` **`15.7%`** (misses 12 crisis days incl. 2018-02-08 Volmageddon), `b50 >= 85%` **`24.1%`** (+38 false-alarm days, 5 phantom 60d events), `b200 >= 80%` **`52.7%`**. Mar-2023 regional bank shock mean bias **`+2.88 pp`** (max `+4.00 pp` on 2023-03-16). | **NEED PIT BACKFILL for historical backtests & threshold calibration** (reuse existing verified external PIT archive through `2026-10-16`; do NOT calibrate thresholds on ex-post 503). **Live append-only SSGA 503 (`us_breadth_refresh.py`) is VALID going forward** if refreshed quarterly. |
| **Part B1 — A-Share 31 Delisting Exit Gaps** | All `31/31` missing dates in `v8` are post-trading `摘牌日` removal dates (`0/31` traded on `missing_date`; `31/31` flagged `delisted=true` on CNINFO incl. `13/13` prior unresolved; `28/31` have official CNINFO termination/delisting notices incl. `12/13` prior unresolved). Final trading-day close recovered: **BaoStock local `31/31`**, **Sina Finance `31/31`**, **`westock-data` (Tencent) `0/31`**, **Eastmoney `push2his` unreliable TLS resets**. Critical execution trap: **`17/31`** suspended prior day and **`5/31` (`16.1%`)** closed locked in one-word limit-down on final trading day. | **Do NOT treat missing `outDate` as zero-return or missing trade.** Sina + CNINFO can close final-day close & delisting status for free, but **`5/31` limit-down lock + voluntary cash-option (`601028`)** prove K-line close ≠ guaranteed tradable liquidation proceeds. |
| **Part B2 — 50 Liquidated CN Active Equity/Hybrid Funds (2020–2025)** | Unbiased seeded scan (`seed=20261225`) of `4,255` missing sequential OTC codes (`000001..020999` absent from `fundcode_search.js`) verified via statutory `JJGG` liquidation notices (`2020–2025`): **`46/50 (92.0%)` intact** (`48/50 = 96.0%` excluding two minor 27d initial-建仓/holiday gaps with `97.1%–99.4%` post-warmup daily density), `4/50` truncated, **`0/50` purged**; `50/50` retain both unit & cumulative NAV + AUM + manager history on `pingzhongdata`. Independent non-Eastmoney CNINFO cross-check: **`15/15 (100%)`** present on `jbgk`/`lsjz`/`pingzhongdata`. **Smoking gun**: **`0/50 (0%)`** appear in `fundcode_search.js` (100% directory survivorship purge). | **70% Kill Gate: `PASS (92.0% >= 70%)`.** Free dead-fund daily NAV backfill IS technically feasible via missing-code enumeration + `pingzhongdata`/`lsjz`. **Governance advice**: still keep **Rule 6's locked post-2026-11-24 forward ledger** as primary live verification (free historical NAV still lacks PIT daily 限购 limits, holder-disclosure lag, and merger conversion terms), and run dead-fund backfill only if re-auditing historical active-fund alpha claims. |
| **Part C — `lei-alfred` Revision-Illusion Gate (`alfred_revision_gate.py`)** | **`199` lines** (`<200`), wraps `~/.local/bin/lei-alfred`, emits `quant-research-standard.v1.md` v1.2 three-date ledger (`period_date`/`release_date`/`vintage_date`), `5/5` unit tests pass (`0.10s`). Live 5-series run (`2005–2023`, 100 real ALFRED requests) finished in **`43.734s`** (`<60s` target). Automatically flags **`CAPUTLG3344S`** (`BLOCK-REVISION-ILLUSION`: `89.5%` backfill, `17.5%` MoM flip, `4.179pp` YoY MAE) & **`INDPRO`** (`BLOCK-REVISION-ILLUSION`: `12.3%` MoM flip, `10.1%` YoY flip, `1.137pp` YoY MAE); `WARN` on `GDPC1` & `PCEPILFE` (base-year level rebase `21.4%`/`14.1%`); `PASS` on `PAYEMS`. | **READY TO ADOPT** as mandatory pre-backtest macro gate alongside `input_event_gates.evaluate_release_event_drift` (US FRED/ALFRED series only). |

---

## Part A — S&P 500 PIT Constituency Survivorship Bias Audit (`2015–2026`)

Script: [`sp500_pit_audit.py`](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_pit_alfred/sp500_pit_audit.py) | Output: [`sp500_pit_audit.json`](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_pit_alfred/sp500_pit_audit.json)

### A1. Current `lei-signal-lab` Breadth Architecture & Missing Constituents

Inspecting `src/lei_signal/market_context/us_breadth.py`, `us_breadth_refresh.py`, `~/.lei_signal_lab/cache/`, `~/.lei_signal_lab/backtest_pool_us/`, and `lab.db:market_breadth_snapshots` confirms a split ex-post setup:
- **Historical series (`1980-04-14 .. 2026-12-22`, `11,708` rows in `lab.db`)**: computed from the static **`494`-stock** ex-post `sp500_klines.parquet` snapshot (`backfill_v1`, Wikipedia/Sina) — missing `20` current SSGA members (including `BRK.B`, `BF.B`, `LNG`, `OKTA`, `RKT`, `ROIV`, `SN`) and retaining `11` removed/renamed tickers (`AES`, `ARE`, `BLDR`, `CTVA`, `KVUE`, `MOS`, `PSKY`, `TAP`, `TECH`, `TTD`, `WBD`).
- **Live append tail (`2026-12-23 .. 2026-12-24`, `2` rows in `lab.db`)**: upgraded to **`503`-stock** official SSGA SPY holdings snapshot (`sp500_official_constituents.json`, `as_of=2026-12-24`, `universe_version=372a3bf54ef602b5`) via `us_breadth_refresh.py` + Yahoo adjusted closes.
- **Research price pool (`backtest_pool_us`)**: `516` parquet files = `483` of today's `503` SSGA stocks + `33` ETFs/removed tickers; missing `20` current SSGA stocks and **all delisted/removed historical constituents**.

Cross-checking live GitHub **`fja05680/sp500`** (`SandP_500_Historical_Components.csv`, latest snapshot **`2026-12-21`**, **`503/503` exact match** to SSGA `2026-12-24`) against the verified CRSP/Tiingo/Yahoo/Kaggle PIT archive (`prices.parquet` + `membership_intervals.parquet` through `2026-10-16`, plus Yahoo adjusted closes fetched for the 5 Q4-2026 additions `LNG`, `OKTA`, `RKT`, `ROIV`, `SN`):
- **Unique 2015–2026 PIT tickers (`fja05680`)**: **`804`** (`752` unique renamed/entity-merged IDs in `membership_intervals.parquet`, `100.0%` price-covered in `prices.parquet`).
- **Missing from `backtest_pool_us`**: **`310 / 804` (`38.6%`)**.
- **Missing from SSGA `503` snapshot**: **`301 / 804` (`37.4%`)**.
- **Missing from `sp500_klines.parquet` (`494`)**: **`310 / 804` (`38.6%`)**.
- **Spot-Check Verification (`10/10` exact match in `fja05680`)**: `SIVB` (`2018-03-19..2023-03-15`, missing from `backtest_pool_us`), `SBNY` (`2021-12-20..2023-03-15`, missing), `FRC` (`2019-01-02..2023-05-04`, missing), `TWTR` (`2018-06-07..2022-11-01`, missing), `ATVI` (`2015-08-31..2023-10-18`, missing), `WBA` (`2014-12-31..2025-08-28`, missing), `TSLA` (`2020-12-21..`), `NVDA` (`2001-11-30..`), `SMCI` (`2024-03-18..`), `PLTR` (`2024-09-23..`).

### A2. Full-Period Survivorship Bias (`2015-01-02 .. 2026-10-16`, `2,965` Trading Days)

Comparing ex-post **503-stock** SSGA breadth against true **PIT** breadth on the **exact same price matrix** isolates pure constituency survivorship bias (zero price-vendor confounding); production `sp500_ma_breadth_history.json` (`PROD_LIVE`) shows virtually identical distortion:

| Comparison | Metric | Mean Bias (`Exp - PIT`) | MAE | RMSE | P95 Abs | Max Pos | Max Neg | Worst Date |
|---|---|---:|---:|---:|---:|---:|---:|---|
| **Ex-post 503 vs PIT (same prices)** | `breadth_20` | `+1.28 pp` | `2.00 pp` | `2.59 pp` | `5.22 pp` | `+8.43 pp` | `-7.40 pp` | `2016-09-26` |
| **Ex-post 503 vs PIT (same prices)** | **`breadth_50`** | **`+2.00 pp`** | **`2.40 pp`** | **`3.00 pp`** | **`5.75 pp`** | **`+9.83 pp`** | `-4.51 pp` | `2017-02-08` |
| **Ex-post 503 vs PIT (same prices)** | **`breadth_200`** | **`+3.72 pp`** | **`3.80 pp`** | **`4.50 pp`** | **`8.19 pp`** | **`+10.05 pp`** | `-2.43 pp` | `2019-03-21` |
| **`backtest_pool_us` 483 vs PIT** | `breadth_50` | `+2.06 pp` | `2.40 pp` | `3.00 pp` | `5.81 pp` | `+9.92 pp` | `-4.53 pp` | `2017-02-08` |
| **`PROD_LIVE` (`sp500_ma_breadth_history`) vs PIT** | `breadth_50` | `+1.94 pp` | `2.29 pp` | `2.88 pp` | `5.65 pp` | `+9.51 pp` | `-4.43 pp` | `2017-05-26` |
| **`PROD_LIVE` (`sp500_ma_breadth_history`) vs PIT** | `breadth_200` | `+3.59 pp` | `3.65 pp` | `4.32 pp` | `7.88 pp` | `+9.44 pp` | `-1.81 pp` | `2015-08-14` |

**Why the bias is systematically positive (`+2.0 to +3.7 pp`)**: (1) Removed/bankrupt stocks fall below MA50/MA200 before removal while future additions are rising mid-caps, mechanically pushing ex-post breadth upward; (2) Newer IPOs/spin-offs (`ABNB`, `PLTR`, `COIN`, `CRWD`, `GEV`, `SOLV`, etc.) did not exist in `2015–2019`, shrinking ex-post 503's effective denominator from `502` down to `453` in `2015` (causing `2015–2019` mean bias of `+2.13 to +4.59 pp` on MA50 and `+4.17 to +7.58 pp` on MA200, decaying to `+0.52 pp` MA50 / `+0.87 pp` MA200 in `2026`).

### A3. Crisis-Window Bias & Exact Extreme Trigger Flip Rates

| Crisis Window | `b50` Mean Bias (`503 - PIT`) | `b50` MAE | `b50` Max Abs (Date) | `b200` Mean Bias | Peak Stress Day (`PIT` vs `Ex-post 503`) |
|---|---:|---:|---:|---:|---|
| **2018 Q4 Selloff** (`10-01..12-31`) | `+0.16 pp` | `1.21 pp` | `+3.58 pp` (`2018-12-13`) | `+3.75 pp` | `2018-12-24`: `1.19%` vs `1.49%` (`+0.30 pp`) |
| **2020 COVID Crash** (`02-20..04-30`) | **`+2.21 pp`** | `2.22 pp` | **`+6.38 pp`** (`2020-02-21`) | `+3.00 pp` | `2020-03-23`: `1.19%` vs `1.46%` (`+0.28 pp`) |
| **2022 Bear Market** (`01-03..10-31`) | `+0.52 pp` | `1.65 pp` | `+4.61 pp` (`2022-08-02`) | `+0.84 pp` | `2022-06-16`: `1.98%` vs `2.04%` (`+0.05 pp`) |
| **2023-Mar Bank Shock** (`03-08..03-31`) | **`+2.88 pp`** | **`2.88 pp`** | **`+4.00 pp`** (`2023-03-16`) | **`+2.92 pp`** | `2023-03-13`: **`17.10%` vs `19.72%` (`+2.62 pp`)** |
| **2025–2026 Recent** (`2025-01..2026-10`) | `+0.97 pp` | `1.26 pp` | `+3.51 pp` (`2025-05-22`) | `+1.75 pp` | `2025-04-08`: `5.77%` vs `6.02%` (`+0.26 pp`) |

*Key crisis nuance*: On extreme total-capitulation bottoms (`2018-12-24`, `2020-03-23`, `2022-06-16` where breadth `< 2%`), almost every stock is below MA50 so survivor bias temporarily compresses (`+0.05 to +0.30 pp`). However, **on selloff onset (`2020-02-21`: `+6.38 pp`) and sector-localized shocks like the Mar-2023 SVB/SBNY/FRC collapse (`+2.88 pp` every single day, max `+4.00 pp` on `2023-03-16`), ex-post survivors erase the distressed losers right near the `15%` decision boundary.**

**Exact Extreme Trigger Flip Rates (`Ex-post 503 vs PIT`, `2015–2026`, `2,965` days)**:

| Threshold (Canonical `lei-signal-lab`) | PIT Days | Ex-Post 503 Days | TP | FP (False Alarm) | FN (Missed) | Union Day Flip Rate | 60d-Dedup Events (`PIT` vs `503`) | Key Flipped Events |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **`breadth_50 <= 15%`** (Low extreme) | `98` | `90` | `86` | `4` | **`12`** | **`15.7%`** | `9` vs `8` (`6` matched ±3d) | Completely missed **2018-02-08 Volmageddon**; shifted 2022-05-19 -> 2022-05-11 & 2023-09-26 -> 2023-10-03 |
| **`breadth_50 >= 85%`** (High extreme) | `132` | `167` | `129` | **`38`** | `3` | **`24.1%`** | **`11` vs `16`** (`+45%` inflated!) | Fabricated 5 phantom highs (`2017-01-05`, `2018-01-24`, `2020-01-17`, `2024-03-28`, `2024-09-30`) |
| `breadth_20 <= 15%` | `154` | `144` | `142` | `2` | `12` | `9.0%` | `20` vs `18` | Missed `2015-03-10`, `2016-01-07`, `2023-08-17` |
| `breadth_20 >= 85%` | `168` | `180` | `157` | `23` | `11` | `17.8%` | `18` vs `19` | Fabricated `2017-02-15`, `2024-11-29` |
| `breadth_200 <= 20%` | `64` | `53` | `53` | `0` | **`11`** | **`17.2%`** | `7` vs `5` | Completely missed `2015-08-25` & `2016-01-20` troughs |
| **`breadth_200 >= 80%`** | `294` | **`622`** | `294` | **`328`** | `0` | **`52.7%`** | **`12` vs `21`** (`+75%` inflated!) | Over-counted high-breadth days by `2.12x` |

**Part A Verdict**: **YES — PIT backfill is REQUIRED for any historical S&P 500 breadth backtest or threshold calibration (`2015–2025`)** because bias is material (`+2.00 pp` MA50 / `+3.72 pp` MA200 mean, `15.7%–52.7%` extreme flip rates). Fortunately, zero new giant database build is needed: `lei-signal-lab` already owns the verified external PIT archive through `2026-10-16`, and **live daily monitoring via `us_breadth_refresh.py` (append-only SSGA 503)** is valid going forward once refreshed quarterly (Q4-2026 had 4 changes: `+OKTA/-KVUE` on `11-04`, `+SN/-AES` on `12-02`, `+RKT/-TECH` on `12-04`, `+LNG,+ROIV/-ARE,-MOS` on `12-21`).

---

## Part B — A-Share 31 Delisting Exit Gaps + 50 Liquidated CN Active Funds

Script: [`cn_delist_deadfund_audit.py`](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_pit_alfred/cn_delist_deadfund_audit.py) | Output: [`cn_delist_deadfund_audit.json`](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_pit_alfred/cn_delist_deadfund_audit.json)

### B1. Forensic Audit of the Exact 31 A-Share Delisting Exit Gaps

The 31 missing target dates live in `price-missing-target-dates-v8.jsonl` (documented in `docs/experiments/data-readiness-and-quality-review-2026-10-31.md` and `cn-lifecycle-final-notices-followup-2026-10-27.md`, where `18` had official delisting-date PDFs and `13` remained unresolved). Auditing all `31` stocks live across 4 sources:

| Data Source / Check | Result (`n = 31`) | Prior Unresolved 13 | Forensic Finding |
|---|---:|---:|---|
| **CNINFO `topSearch` `delisted=true` flag** | **`31 / 31 (100.0%)`** | **`13 / 13 (100.0%)`** | Every single one of the 31 stocks is officially delisted |
| **CNINFO official `摘牌`/`终止上市` notice** | **`28 / 31 (90.3%)`** | **`12 / 13 (92.3%)`** | Resolves 12 of the 13 prior unresolved notices (only `sh.601028 玉龙股份` voluntary delisting uses different notice wording) |
| **Sina Finance: traded on `missing_date`?** | **`0 / 31 (0.0%)`** | `0 / 13` | Confirms **all 31 missing dates are post-trading `摘牌日` removal dates**, NOT missing exchange trading sessions |
| **Local BaoStock v8: final tradable close (`status=1`, vol>0)** | **`31 / 31 (100.0%)`** | `13 / 13` | Already saved on external drive (`29/31` exact match to Sina final close; `2/31` — `sh.601028` & `sz.300108` — had latest 2023–2025 bars in legacy union rather than `new_price_sources`) |
| **Sina Finance `CN_MarketData.getKLineData`** | **`31 / 31 (100.0%)`** | `13 / 13` | Free public endpoint recovers final trading close for all 31 delisted stocks (`29/31` match BaoStock `<=0.02` RMB; recovers `sh.601028` `2025-03-26 @ ¥12.83` and `sz.300108` `2025-04-23 @ ¥0.21`) |
| **`westock-data` (Tencent)** | **`0 / 31 (0.0%)`** | `0 / 13` | Returns empty (`数据为空`) for 100% of delisted A-shares |
| **Eastmoney `push2his.eastmoney.com`** | Unreliable (TLS reset) | Unreliable | Fails with `SSL record layer / BAD_DECRYPT` on most delisted queries |
| **Prior-day already suspended (`tradestatus=0`)** | **`17 / 31 (54.8%)`** | — | Trading had already halted days/weeks before `missing_date` |
| **Final trading day locked in one-word limit-down** | **`5 / 31 (16.1%)`** | — | `sh.600355 *ST精伦` (`¥0.58`), `sh.603388 *ST元成` (`¥0.58`), `sz.000638 *ST万方` (`¥0.89`), `sz.000851 *ST高鸿` (`¥0.38`), `sz.002231 *ST奥维` (`¥0.60`) — **untradable exit trap**! |

**B1 Takeaway**: The 31 missing dates are **not missing trading prices** — they are non-trading delisting removal dates (`摘牌日`), and Sina Finance + CNINFO can cross-verify final trading closes (`31/31`) and delisting status (`31/31`) for free (whereas `westock-data` returns `0/31`). However, **`5/31` one-word limit-downs**, **`sh.688287 退市观典`** (`sina_last_volume = 0` placeholder bar), and **`sh.601028 玉龙股份`** (voluntary cash-option delisting at `¥12.83`) confirm `lei-signal-lab`'s Oct-31 audit warning: **a final K-line close is NOT a guaranteed executable exit price** (backtests must apply conservative delisting haircuts or sensitivity bands, e.g., `-30%` to `-100%`, on forced delistings).

### B2. 50 Liquidated CN Active Equity / Hybrid Funds (`2020–2025`) & 70% Kill Gate

**Zero-Survivorship Sampling Design**:
- Eastmoney's surviving directory (`fundcode_search.js`, `31,047` active funds) **deletes 100% of liquidated funds**.
- Taking all missing sequential OTC fund codes in `000001..020999` (`4,255` codes absent from `fundcode_search.js`), shuffling deterministically (`seed=20261225`), and scanning `440` codes yielded **50 distinct active equity/hybrid funds** (`混合型-灵活`: `25`, `混合型-偏股`: `19`, `股票型`: `5`, `混合型-平衡`: `1`; `42` open-end + `8` closed-period `定开/持有期`, excluding all ETF/index/bond/MMF/FOF/QDII/failed-IPO funds) with **verified statutory `JJGG` liquidation/contract-termination notices dated `2020–2025`** — selected **strictly BEFORE querying any NAV endpoint**.
- **Independent Non-Eastmoney Selection-Bias Check**: We independently pulled `15` liquidated funds from CSRC-designated **CNINFO** (`基金合同终止及基金财产清算`, `2020–2025`) and queried Eastmoney: **`15/15 (100%)`** existed on `jbgk`, **`15/15 (100%)`** had `lsjz > 0`, and **`15/15 (100%)`** had `pingzhongdata > 0` — ruling out hidden `jbgk`-purge bias!

**Free Daily-NAV Recoverability Results (`n = 50`)**:

| Liquidation Year | Total | Intact | Truncated | Purged | Intact Rate |
|---|---:|---:|---:|---:|---:|
| `2020` | `4` | `3` | `1` (`001954`: 27d 建仓 gap, `99.4%` post-warmup) | `0` | `75.0%` |
| `2021` | `10` | `10` | `0` | `0` | `100.0%` |
| `2022` | `7` | `7` | `0` | `0` | `100.0%` |
| `2023` | `12` | `11` | `1` (`010001`: 27d 建仓 gap, `97.1%` post-warmup) | `0` | `91.7%` |
| `2024` | `12` | `11` | `1` (`005444`: `24.1%` weekly-style cadence) | `0` | `91.7%` |
| `2025` | `5` | `4` | `1` (`003435`: genuine `220d` interior gap) | `0` | `80.0%` |
| **Total (`2020–2025`)** | **`50`** | **`46`** | **`4`** | **`0`** | **`92.0%` (`46/50`)** |

- **Open-end non-closed-period intact**: **`38 / 42 (90.5%)`** (`40/42 = 95.2%` allowing 27d initial-建仓/Spring-Festival gaps on `001954` & `010001`).
- **Cumulative/reinvested NAV (`pingzhongdata` `Data_ACWorthTrend`), AUM (`Data_fluctuationScale`), and manager history**: **`50 / 50 (100.0%)`** present!
- **Active directory discovery (`fundcode_search.js`)**: **`0 / 50 (0.0%)`** — **this is the real root cause of CN fund survivorship bias**: Eastmoney hides liquidated funds from every directory/ranking API (`fundcode_search.js`, `ak.fund_name_em()`), even though the underlying per-code NAV archives remain `92%–96%` intact!

**Exact 70% Kill Gate Decision**:
- **Gate Result**: **`PASS` (`46 / 50 = 92.0% >= 70%` threshold)** — free historical daily-NAV backfill for liquidated CN active equity/hybrid funds is **technically feasible** (via missing sequential-code discovery `000001..020999` + `jbgk`/`JJGG`/`pingzhongdata`).
- **Practical Governance Recommendation**: Passing the NAV feasibility gate does **NOT** mean immediately building a giant historical dead-fund database. Historical `pingzhongdata` still omits **PIT daily purchase-limit (`限购`) flags**, **real-time institutional-holder disclosure lag**, and **merged-fund conversion cashflows**. Therefore: (1) **Keep Rule 6's locked post-2026-11-24 forward ledger (`lab.db:fund_forward_snapshots`) as the primary zero-leakage live truth**, and (2) only run a targeted dead-fund backfill if/when formally re-auditing historical 2015–2025 active-fund selection alpha.

---

## Part C — `lei-alfred` Macro Revision-Illusion Automatic Pre-Screen Gate

Code: [`alfred_revision_gate.py`](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_pit_alfred/alfred_revision_gate.py) (**`199` lines**, `<200` verified by test) | Tests: [`test_alfred_revision_gate.py`](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_pit_alfred/test_alfred_revision_gate.py) (**`5/5` passed in `0.10s`**) | Live JSON: [`alfred_gate_results.json`](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_pit_alfred/alfred_gate_results.json)

### C1. Design & `quant-research-standard.v1.md` v1.2 Integration

- Directly wraps `~/.local/bin/lei-alfred`'s native `fetch()` function (zero duplicate CSV/HTTP logic; supports offline mock `fetcher` injection for unit testing).
- Queries annual March-1 ALFRED vintage checkpoints (`(y+1)-03-01` for `y = 2005..2023`, plus `latest`) concurrently via `ThreadPoolExecutor(max_workers=25)`.
- Computes **scale-invariant within-vintage MoM/QoQ & YoY growth rates** (eliminating pure base-year rebasing artifacts when measuring directional sign flips) separately from **raw level MAE/RMSE & base-year benchmark-drift flags**, plus **retroactive archive backfill share** (fraction of historical checkpoints returning HTTP 404).
- Outputs a `quant-research-standard.v1.md` v1.2 **three-date ledger** (`period_date` / `release_date` / `vintage_date`) and structured `PASS` / `WARN` / `BLOCK-REVISION-ILLUSION` verdict matching `input_event_gates.py` conventions.

### C2. Live Benchmark on 5 Flagship US Series (`2005-01-01 .. 2023-12-31`)

- **Exact Wall-Clock Runtime**: **`43.734 seconds`** for `100` live ALFRED HTTP requests (`5` series × `20` vintages) — **passes `<60s` target with 16s margin**.

| Series | Freq | `n` (Contemp) | Missing Vintages (Backfill %) | Level MAE / RMSE (`Rel%`) | MoM/QoQ MAE (`Flip%`) | YoY MAE (`Flip%`) | Drift / Backfill Flag | Verdict |
|---|---|---:|---:|---:|---:|---:|:---:|---|
| **`CAPUTLG3344S`** | Monthly | `228` (`24`) | **`17/19` (`89.5%`)** | `2.806` / `3.969` (`3.53%`) | **`0.608 pp` (`17.5%`)** | **`4.179 pp` (`11.4%`)** | **Backfill + Drift** | **`BLOCK-REVISION-ILLUSION`** |
| **`INDPRO`** | Monthly | `228` (`228`) | `0/19` (`0.0%`) | `6.403` / `7.801` (`6.03%`) | **`0.222 pp` (`12.3%`)** | **`1.137 pp` (`10.1%`)** | **Benchmark Drift** | **`BLOCK-REVISION-ILLUSION`** |
| **`GDPC1`** | Quarterly | `76` (`76`) | `0/19` (`0.0%`) | `2949.6` / `3244.0` (`21.42%`) | `0.273 pp` (`5.3%`) | `0.430 pp` (`0.0%`) | Benchmark Rebase | **`WARN`** |
| **`PCEPILFE`** | Monthly | `228` (`228`) | `0/19` (`0.0%`) | `15.760` / `17.773` (`14.06%`) | `0.040 pp` (`2.6%`) | `0.165 pp` (`0.0%`) | Benchmark Rebase | **`WARN`** |
| **`PAYEMS`** | Monthly | `228` (`228`) | `0/19` (`0.0%`) | `241.3` / `318.2` (`0.18%`) | `0.039 pp` (`1.3%`) | `0.074 pp` (`0.0%`) | Clean | **`PASS`** |

**Automatic Flag Verification**: Both **`CAPUTLG3344S`** (no ALFRED archive prior to late 2022 -> `89.5%` retroactively backfilled, PLUS massive `4.179pp` YoY MAE and `17.5%` MoM sign flips even on 2023–2026 revisions alone!) and **`INDPRO`** (G.17 annual/benchmark revisions flipping `12.3%` of MoM and `10.1%` of YoY signs with `1.137pp` YoY MAE!) are automatically blocked as **`BLOCK-REVISION-ILLUSION`**. Meanwhile, **`PCEPILFE`** and **`GDPC1`** correctly trigger **`WARN`** (prohibiting naive raw-level rules due to base-year rebasing while showing low/moderate within-vintage growth-rate revisions), and **`PAYEMS`** passes.

---

## Key Counterexamples, Limits & Non-Claims

1. **China Macro Lacks Any ALFRED-Equivalent Public Vintage API**: Free NBS, PBOC, and BIS endpoints only serve latest-revised series (e.g., `lei-signal-lab`'s Oct-31 audit already observed a `28.2 pp` revision jump in BIS China Credit/GDP for `2023Q3` across two snapshots, and PBOC's 2025 M1 redefinition retroactively altered historical series). `alfred_revision_gate.py` only guards US FRED/ALFRED series; China macro research must record manual snapshot timestamps going forward and cannot claim point-in-time historical immunity.
2. **Zero Revision ≠ Predictive Edge**: Passing `alfred_revision_gate.py` (e.g., `PAYEMS` at `0.0%` YoY flip, or `DGS2`/`DFII10` at `0` revisions) proves **data hygiene only**, NOT alpha. Macro prints are routinely priced in before release; every `PASS`/`WARN` series must still pass `input_event_gates.evaluate_release_event_drift` (to reject `already_priced_in`) and `evaluate_investor_six_rulers` before entering any rule.
3. **Annual-Checkpoint Resolution Limit**: Using annual March-1 vintage checkpoints keeps 5-series wall-clock at `43.7s`, capturing annual benchmark & seasonal revisions (`2–14` months post-period), NOT intraday/1st-to-2nd-month payroll-day surprise revisions. Any high-frequency release-day strategy must still pull exact monthly release dates via `lei-alfred --as-of <YYYY-MM-DD>`.
4. **S&P 500 PIT Archive Boundary**: External `prices.parquet` ends `2026-10-16` (covering `2,965` trading days `2015–2026`); the remaining Q4-2026 tail (`2026-10-19..2026-12-24`) had 4 index changes (`+OKTA/-KVUE`, `+SN/-AES`, `+RKT/-TECH`, `+LNG,+ROIV/-ARE,-MOS`) tracked cleanly via `fja05680` and SSGA `503`.
5. **A-Share Delisting Close ≠ Executable Liquidity & Dead-Fund NAV ≠ Full PIT Fund Metadata**: `5/31` delisted A-shares closed in one-word limit-downs (`16.1%`), and free Eastmoney dead-fund `pingzhongdata` omits historical daily purchase-limit/限购 logs and exact institutional-holder filing dates.
