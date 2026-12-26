# Wave 2 Top 4 — Pre-Approval Extreme Market Joint Stress Audit & Full-Ledger Multiple-Testing Certificate

**Audit Date**: `2026-12-25`  
**Compute Backend**: Google Colab Pro+ Ephemeral High-RAM CPU (`8c / 50.99 GB RAM`, Python `3.13.18`, NumPy `2.4.6`, float64, `N = 10,000` paths, seed `20261225`, total cloud compute `394.5s` across 2 clean ephemeral jobs, cost **`0.03` compute units**). **Colab Cleanup Verified**: `colab sessions` -> `No active sessions found on server`, `colab usage` -> `0.00/hr`, `0` active assignments (zero `[?]` orphans).  
**Isolation & Privacy**: `/Users/yongbiaoli/Desktop/lei-signal-lab` strictly read-only; zero personal holdings, account files, or credentials accessed; **zero `>= 2024-01-01` holdout rows uploaded to cloud** (`dev_2006_2023_payload.npz` hard-asserted `<= 2023-12-29`; Sealed OOS `2024-01-02..2026-11-26` evaluated strictly locally on Mac).  
**Self-Test Status**: `test_stress_suite.py` **`7/7 PASS`** (`0.005s`).

---

## Executive Pre-Approval Certificate & Pass/Kill Verdict

> **PRE-APPROVAL VERDICT: `FAIL` ON 30% / 35% BEAR DRAWDOWN CEILING & FULL-LEDGER RAW-EXCESS SPA — DO NOT APPROVE AS A "MAX -30% DRAWDOWN" SKELETON WITHOUT ARCHITECTURAL REVISION OR EXPLICIT CEILING RE-BASELINING.**

| Pre-Approval Gate | Pre-Set Bar | `Unified_Skeleton_SPX` Verified Result | `Unified_Skeleton_NDX` Verified Result | Gate Status |
|---|---|---|---|---|
| **Gate 1A: 2006–2023 Historical MDD (incl. 2008 GFC)** | `>= -30.0%` (Kill `< -35%`) | **`-37.73%`** (`-44.65%` if HK 100% pre-2016; `-47.75%` w/o US KRW/KS11) | **`-38.33%`** | **FAIL** (breaches both -30% & -35%) |
| **Gate 1B: 10k Stationary Block-Bootstrap P95 MDD (18y, 63d blk)** | `>= -30.0%` (Kill `< -35%`) | **`-42.73%`** (P50 `-27.03%`, P99 `-50.85%`; `P(<-30%)=35.6%`) | **`-42.61%`** (P50 `-27.26%`, P99 `-50.82%`; `P(<-30%)=35.9%`) | **FAIL** (`-50.30%` for HK100pre16) |
| **Gate 1C: Forced `rho=0.95` Crash-Corr P95 MDD (10k paths)** | `>= -30.0%` (Kill `< -35%`) | Daily tail P95 **`-43.18%`** (`-50.92%` w/ 21d lag); Monthly copula Hist **`-48.95%`** / P95 **`-61.63%`** | Daily tail P95 **`-42.72%`**; Monthly copula Hist **`-49.79%`** / P95 **`-59.48%`** | **FAIL** (still beats VE#36 `-82.7%` & Naive `-80.8%` by ~20pp) |
| **Gate 2A: Full-Ledger Hansen SPA (`K=107`, 10k boot, 20d blk)** | `p_consistent <= 0.10` | vs Same-Wt Static: Raw **`0.8054`** / Vol-Match **`0.2218`**; vs Naive BH: Raw `1.0000` / **Vol-Match `0.0328`**; vs VE#36: Raw/VM `1.0000` | vs Same-Wt Static: Raw **`0.1979`** / Vol-Match **`0.1483`**; vs Naive BH: **Vol-Match `0.0384`** | **SPLIT / FAIL** on raw excess & cash-matched; **PASS** ONLY on vol-matched utility vs Naive BH |
| **Gate 2B: Full-Ledger Deflated Sharpe Ratio (`K=107` / `N=195`)** | `DSR >= 0.90` | Abs SR over MMF: **`0.942`** (`0.930` @195); **Excess IR vs Same-Wt: `0.096` (`0.066` @195)** | Abs SR over MMF: **`0.976`**; **Excess IR vs Same-Wt: `0.409` (`0.332` @195)** | **PASS** absolute ERP / **FAIL** excess timing alpha |
| **Gate 3: 6-Month (126d) US QDII Lockout + 5d OTC Lag Drag** | Operational survivability | Periodic 6×126d + OTC 5d: **`-0.91pp/yr`** P50 (`-1.27pp` P95); **Adversarial rebound lockout: `-1.48pp/yr` P50 (`-1.92pp` P95)** | Periodic + OTC 5d: **`-0.86pp/yr`** P50; **Adversarial rebound: `-1.82pp/yr` P50 (`-2.27pp` P95)** | **FAIL FOR OTC CHANNEL** (wipes 80%–125% of dynamic alpha); **SURVIVABLE ON EXCHANGE ETF** (`-0.07..-0.16pp` lockout-only) |

### The Exact Honest Drawdown Gap (11-Year Backtest Illusion vs 2008-Class Reality)

- Prior 11-year (`2016–2026`) testing (VE #32 / `personal-unified-buy-rules-2026-12-22.md`) reported worst drawdown of **`-18.56%`** (SPX) and **`-15.98%`** (NDX) — comfortably below `-30%` **solely because `2016–2026` contained zero 2008-class synchronized global equity crashes**.
- **Exact Quantified Gap for `Unified_Skeleton_SPX`**:
  1. Adding 2008 GFC (`2006–2023` single historical path): **`-18.56%` -> `-37.73%`** (**`+19.17pp` wider**; **`+26.09pp`** wider to `-44.65%` once the pre-2016 HK 40%-cash artifact is removed; **`+29.19pp`** wider to `-47.75%` if US KRW/KS11 defense is removed per the `2026-12-24` audit).
  2. 10,000-path 63-day Stationary Block-Bootstrap P95 (18y horizon): **`-18.56%` -> `-42.73%`** (**`+24.17pp` wider**; 10y horizon P95 `-38.83%`; 5y horizon P95 `-34.31%`).
  3. Forced `rho = 0.95` Monthly Crash-Copula Stress (destroying cross-market decoupling in worst 10% US months): Historical path **`-48.95%`** (**`+30.39pp` wider**); 10,000-path P95 **`-61.63%`** (**`+43.07pp` wider**).
- **Structural Reason Why `-30%` Is Mathematically Unenforceable Under `RISK_CUT = 0.40`**: Even when every defense signal fires simultaneously, `RISK_CUT = 0.40` retains a **40% equity floor** (`20% US + 10% CN + 15% HK = 45%` if HK stays at 60% base). In a `-60%` synchronized crisis, a `40%–45%` residual equity floor loses ~`-25%` *after* signals trigger, on top of the `-12%` to `-18%` drop absorbed *before* monthly signals fire -> structural drawdown floor is **`-37%` to `-49%`**, never `-30%`.

![Wave 2 Pre-Approval Extreme Stress Audit Summary](data/stress_audit_summary_2026-12-25.png)

---

## 1. Long-History Data Reconstruction & Explicit Proxy Bridge Disclosure

All annualized CAGR, Volatility, and Sharpe ratios in `stress_results.json` use a uniform **252 trading-days/year** convention across Dev (`4,374` CN trading days = `17.36` trading-years; `17.98` calendar years, so calendar-year CAGR is ~`0.33pp` lower on identical `4.68×` wealth, e.g., `+8.95%` calendar vs `+9.28%` trading-year) and Sealed (`702` days = `2.79` trading-years / `2.90` calendar years) so fixed-length bootstrap paths compare strictly apples-to-apples. Cash accrues `1.8%/yr` MMF (365-day calendar accrual); trades incur `10 bps` one-way friction, `T -> T+1` close causal execution, and `2%` rebalance deadband (annual rebalance for static benchmarks).

### 1.1 Pre-ETF Synthetic Proxy Bridges (`2006-01-04 .. ETF Inception`) — NEVER Presented as Real Historical ETF Fills

| Sleeve | Real Live ETF Splice Date | Pre-Inception Synthetic Proxy (`2006 .. Inception`) | Ongoing Proxy Fee/Div Adj | Dev Overlap Daily Corr | Dev Overlap Live vs Raw Proxy CAGR Gap | Explicit Caveat |
|---|---|---|---|---:|---:|---|
| **US S&P 500** | `2014-01-16` (`513500` NAV TR) | `SPY` USD TR × `USD/CNY` (same-date QDII NAV convention) | `-0.85%/yr` TER + US div tax | `0.9453` | `-0.82pp/yr` | Pre-2014 ignores real QDII creation/redemption quotas & intraday ETF premia |
| **US Nasdaq 100** | `2013-05-15` (`513100` NAV TR) | `QQQ` USD TR × `USD/CNY` | `-0.85%/yr` TER + US div tax | `0.9645` | `-2.63pp/yr` | Live `513100` suffered extra cash/FX drag during 2013–2023 bull run (`-2.63pp/yr`), so pre-2013 `-0.85%` proxy is slightly optimistic |
| **CN CSI 300** | `2012-05-28` (`510300` NAV TR) | Official CSI `H00300` TR | `-0.20%/yr` ETF TER | `0.9999` | `-0.65pp/yr` | Clean official TR index |
| **CN CSI 500** | `2013-03-15` (`510500` NAV TR) | Official CSI `H00905` TR | `-0.20%/yr` ETF TER | `0.9999` | `+0.32pp/yr` | Clean official TR index |
| **CN Div Low-Vol (VE #36)** | `2026-10-23` (`512890` tail only) | Official CSI `H20269` (`2006–2012` backcast) + `H30269` (`2013–2026-10-23`) TR | `-0.60%/yr` ETF TER | `0.9705` (raw `512890`) | Avoided `+2.56pp` qfq distortion | Local `512890` bars use additive qfq (`0.502` on 2019-01-18), inflating 2019–2023 return by `+2.56pp/yr`; using official `H20269/H30269 TR - 0.60%/yr` eliminates this distortion. Note `H20269` pre-2013 is CSIndex backcast |
| **HK Hang Seng** | `2012-10-22` (`159920` NAV TR) | `^HSI` HKD Price × `HKD/CNY` (Primary: `0%` invented div; Sensitivity: `+1.63%/yr`) | `0.00%` (sens `+1.63%`) | `0.9709` | `+1.46pp/yr` | Pre-2012 price-only proxy is conservative on CAGR (`-0.08pp/yr` on portfolio: `+9.28%` vs `+9.36%`) and virtually identical on 2008 MDD (`-37.73%` vs `-37.38%`) |

### 1.2 Signal Availability Bridges (`2006–2017`, Zero Fake Backfill)

- **US 2-Leg Defense (`KRW 6m>=8%` weekly + `KS11 < MA120` monthly, `+1 bday` cross-TZ lag)**: **100% live raw inputs from `2006-01-04`** (`usdkrw` starts `2003-12-01`; `^KS11` starts `1999-01-04`).
- **CN 6-Defense**: Strictly averages *only* legs physically existing at date $t$ (zero synthetic backfill): **4/6 legs** from `2006-01-04` (`FXI`, `CN10Y-US10Y`, `HS300 DVol40`, `SSE Div/HS300`) → **5/6 legs** from `2008-04-29` (`EMB` launched `2007-12-19`, live before Lehman) → **6/6 legs** from `2017-04-17` (`SSE Broad ETF Shares`). Reconciled against frozen `cn6_frozen_signals.parquet`: **`max_abs_diff = 0.0000000000`** across all `2,626` trading days `2016-02-01..2026-11-25`!
- **HK Southbound (`OPP_BASE = 60%` + `40%` on 20d intensity >= 80th pct)**: Stock Connect launched `2014-11-17`; first 250d rank active `2016-01-19`. Primary runs literal rule (`60%` equity / `40%` MMF pre-2016); paired sensitivity **`Unified_Skeleton_SPX_HK100pre16`** holds `100%` HK equity pre-2016 to strip out any artificial pre-2016 cash cushion.
- **CN Rule 3 OTC Index-Enhanced**: Not extrapolated back to `2006–2015` (pre-2015 OTC enhanced pool was tiny and survivorship-biased); CN sleeve uses pure broad `50% HS300 + 50% CSI500` net of ETF TER.

---

## 2. Regime (a): 2006–2023 Stationary Block-Bootstrap (`10,000` Paths on Colab Pro+)

### 2.1 Historical `2006–2023` Dev & 10,000-Path 63-Day Stationary Block-Bootstrap (18-Year Full Horizon + 10Y / 5Y / Block-Length Sensitivities)

| Portfolio (`2006-01-04 .. 2023-12-29`, `T=4,374`, `1.8%` MMF) | Avg Eq Wt | Hist CAGR / SR / MDD / UW | 10k Boot CAGR P50 | 10k Boot SR P50 | **10k Boot MDD P50 / P95 / P99** | **10k UW Months P50 / P95 / P99** | `P(MDD<-30%)` / `P(<-35%)` | 10Y / 5Y P95 MDD | 21d / 126d Blk P95 MDD |
|---|---:|---|---:|---:|---|---|---:|---|---|
| **`Unified_Skeleton_SPX`** | `78.2%` | `+9.28%` / `0.833` / **`-37.73%`** / `26.1m` | `+9.31%` | `0.836` | **`-27.03%` / `-42.73%` / `-50.85%`** | `37.9` / `94.3` / `130.7m` | **`35.6%`** / `18.5%` | `-38.83%` / `-34.31%` | `-39.02%` / `-44.07%` |
| `Unified_Skeleton_SPX_HK100pre16` | `83.0%` | `+9.11%` / `0.755` / **`-44.65%`** / `35.4m` | `+9.14%` | `0.758` | **`-31.71%` / `-50.30%` / `-59.21%`** | `42.5` / `109.0` / `156.0m` | **`56.6%`** / `38.7%` | `-45.99%` / `-40.42%` | `-45.47%` / `-52.10%` |
| `Unified_Skeleton_SPX_NoUSDef` | `85.2%` | `+9.24%` / `0.720` / **`-47.75%`** / `68.6m` | `+9.34%` | `0.730` | **`-33.67%` / `-53.70%` / `-62.89%`** | `41.5` / `111.5` / `156.1m` | **`64.0%`** / `45.5%` | `-48.77%` / `-43.08%` | `-48.40%` / `-55.90%` |
| `Unified_Skeleton_SPX_HKDivAdj` | `78.1%` | `+9.36%` / `0.841` / **`-37.38%`** / `24.4m` | `+9.38%` | `0.844` | `-26.94%` / `-42.49%` / `-50.70%` | `37.4` / `93.5` / `130.3m` | `34.9%` / `17.9%` | `-38.62%` / `-34.18%` | `-38.87%` / `-43.75%` |
| **`Unified_Skeleton_NDX`** | `78.1%` | `+11.11%` / `0.919` / **`-38.33%`** / `29.5m` | `+11.09%` | `0.921` | **`-27.26%` / `-42.61%` / `-50.82%`** | `34.5` / `83.5` / `118.0m` | **`35.9%`** / `18.6%` | `-38.70%` / `-34.43%` | `-39.18%` / `-43.80%` |
| **`VE36_3Bucket_SPX`** (`50/30/20`) | `100.0%` | `+13.83%` / `0.807` / **`-56.55%`** / `71.0m` | `+13.78%` | `0.813` | **`-42.82%` / `-65.46%` / `-75.07%`** | `44.2` / `114.2` / `160.8m` | **`87.5%`** / `73.5%` | `-60.45%` / `-54.49%` | `-59.82%` / `-67.13%` |
| `VE36_3Bucket_Balanced` (`25/25/30/20`) | `100.0%` | `+14.85%` / `0.848` / **`-56.90%`** / `69.0m` | `+14.85%` | `0.855` | `-42.70%` / `-65.33%` / `-74.78%` | `42.3` / `109.1` / `152.7m` | `87.1%` / `72.9%` | `-60.48%` / `-54.76%` | `-59.61%` / `-66.88%` |
| **`Naive_50_25_25_BH`** | `100.0%` | `+8.76%` / `0.589` / **`-58.21%`** / `82.6m` | `+8.86%` | `0.599` | **`-44.00%` / `-67.91%` / `-77.44%`** | `54.2` / `143.7` / `190.9m` | **`85.9%`** / `73.9%` | `-62.39%` / `-55.12%` | `-62.14%` / `-69.56%` |
| **`SameAvgWt_Static_SPX`** (Cash-Matched) | `78.1%` | `+8.07%` / `0.685` / **`-45.77%`** / `75.1m` | `+8.11%` | `0.692` | **`-32.69%` / `-52.94%` / `-62.67%`** | `46.4` / `122.7` / `169.3m` | **`60.2%`** / `42.8%` | `-48.09%` / `-42.19%` | `-47.81%` / `-54.86%` |

### 2.2 Historical 5-Crisis Attribution (`2006–2023`, Window MDD / Window Return)

| Portfolio | **2008 GFC** (`07-10..09-03`) | **2015 CN Crash** (`15-06..16-02`) | **2018 Trade War** (`18-01..18-12`) | **2020 COVID** (`20-01..20-04`) | **2022 Rate Hike** (`21-12..22-12`) |
|---|---:|---:|---:|---:|---:|
| **`Unified_Skeleton_SPX`** | **`-37.73%`** (`-27.85%`) | **`-13.39%`** (`-10.61%`) | **`-10.48%`** (`-5.71%`) | **`-19.51%`** (`-5.08%`) | **`-10.30%`** (`-6.21%`) |
| `Unified_Skeleton_SPX_HK100pre16` | `-44.65%` (`-33.84%`) | `-16.13%` (`-13.43%`) | `-10.48%` (`-5.71%`) | `-19.51%` (`-5.08%`) | `-10.30%` (`-6.21%`) |
| `Unified_Skeleton_SPX_NoUSDef` | `-47.75%` (`-39.07%`) | `-13.91%` (`-10.94%`) | `-11.83%` (`-5.85%`) | `-22.84%` (`-5.16%`) | `-12.46%` (`-5.59%`) |
| **`Unified_Skeleton_NDX`** | **`-38.33%`** (`-25.84%`) | **`-13.36%`** (`-10.82%`) | `-11.00%` (`-4.11%`) | **`-16.83%`** (`-2.01%`) | `-15.32%` (`-13.08%`) |
| **`VE36_3Bucket_SPX`** | **`-56.55%`** (`-44.70%`) | **`-30.77%`** (`-23.98%`) | `-16.73%` (`-11.66%`) | `-22.61%` (`-7.35%`) | **`-10.66%`** (`-7.47%`) |
| **`Naive_50_25_25_BH`** | **`-58.21%`** (`-48.91%`) | `-23.74%` (`-19.97%`) | `-14.72%` (`-9.58%`) | `-24.98%` (`-7.93%`) | `-17.53%` (`-11.16%`) |
| **`SameAvgWt_Static_SPX`** | **`-45.77%`** (`-37.73%`) | `-18.27%` (`-14.94%`) | `-11.47%` (`-6.62%`) | `-19.95%` (`-5.80%`) | `-13.09%` (`-8.39%`) |

**Key Regime (a) Findings**:
1. The Unified Skeleton **does deliver genuine structural crisis compression**: vs `SameAvgWt_Static_SPX` (identical `78.1%` equity weight), it cuts 2008 MDD by **`8.04pp`** (`-45.77% -> -37.73%`), cuts 18y Bootstrap P95 MDD by **`10.21pp`** (`-52.94% -> -42.73%`), and slashes 2008 underwater recovery time from **`75.1` months to `26.1` months**.
2. Yet it **still fails `-30%` AND `-35%`**: `P(MDD < -30%) = 35.6%` (`56.6%` without the pre-2016 HK 40%-cash artifact; `64.0%` without US KRW/KS11 defense). Even over a 5-year window, P95 MDD is `-34.31%` (`-40.42%` for `HK100pre16`).
3. **Critical Audit Finding on US KRW/KS11 Defense**: Removing US KRW/KS11 widens 2008 MDD by **`+10.02pp`** (`-37.73% -> -47.75%`), 18y P95 MDD by **`+10.97pp`** (`-42.73% -> -53.70%`), and underwater recovery from `26.1m` to `68.6m`! The Unified Skeleton's 2008 survival depends heavily on that exact US KRW/KS11 leg.

---

## 3. Regime (b): Forced `rho = 0.95` Cross-Market Crash-Correlation Stress (`10,000` Paths)

- **Empirical Baseline (`2006–2023`, `216` months)**:
  - All 216 months monthly correlation: `US vs CN = 0.299`, `US vs HK = 0.518`, `US vs DivLV = 0.265`, `CN vs HK = 0.489`.
  - **Worst 10% US Equity Months (`n = 22`, threshold `<= -5.01%`, US tail mean `-8.23%/m`)**: empirical monthly correlation was still moderate (`US vs CN = 0.286`, `US vs HK = 0.379`, `US vs DivLV = 0.326`; tail means: CN `-5.22%`, HK `-7.01%`, DivLV `-4.22%`; daily tail corr `0.155 / 0.361 / 0.147`).
- **Two Stress Implementations**:
  - **(b1) Daily Left-Tail `rho = 0.95` Rotation** (exact realized daily tail corr = **`0.9500`** on all `445` trading days inside the 22 worst US months, preserving empirical tail means/vols; tested with intact dynamic weights AND a 21-trading-day blindside shock lag).
  - **(b2) Monthly Structural Crash-Copula `rho = 0.95` Stress** (forces CN, HK, DivLV, CSI500 monthly standardized shocks toward `0.95 * z_US` during worst 10% US months — destroying decoupling cushion so tail monthly means drop to CN `-14.77%`, DivLV `-13.70%`, HK `-11.37%`, realized monthly tail corr `0.9242` after `-60%` floor clip).

| Portfolio | **(b1) Daily `rho=0.95` Hist MDD** | **(b1) Daily `rho=0.95` 10k Boot P50 / P95 / P99** | **(b2) Monthly Copula `rho=0.95` Hist MDD** | **(b2) Monthly Copula 10k Boot P50 / P95 / P99** |
|---|---:|---|---:|---|
| **`Unified_Skeleton_SPX`** | `-35.42%` | `-27.78%` / **`-43.18%`** / `-51.24%` | **`-48.95%`** | `-36.85%` / **`-61.63%`** / `-72.27%` |
| `Unified_Skeleton_SPX` (+21d / +1m Blindside Lag) | `-40.27%` | `-32.06%` / **`-50.92%`** / `-59.80%` | `-48.37%` | `-37.58%` / **`-62.86%`** / `-73.20%` |
| `Unified_Skeleton_SPX_HK100pre16` | `-41.54%` | `-31.57%` / `-49.51%` / `-58.36%` | `-55.61%` | `-41.75%` / `-68.46%` / `-78.96%` |
| `Unified_Skeleton_SPX_NoUSDef` | `-48.42%` | `-35.98%` / `-55.84%` / `-65.19%` | `-57.84%` | `-42.08%` / `-68.85%` / `-79.32%` |
| **`Unified_Skeleton_NDX`** | `-36.07%` | `-27.78%` / **`-42.72%`** / `-50.55%` | **`-49.79%`** | `-36.02%` / **`-59.48%`** / `-70.40%` |
| **`VE36_3Bucket_SPX`** (`50/30/20`) | `-55.86%` | `-44.29%` / **`-66.19%`** / `-75.66%` | **`-70.10%`** | `-55.57%` / **`-82.74%`** / `-90.59%` |
| **`Naive_50_25_25_BH`** | `-56.67%` | `-45.40%` / **`-68.93%`** / `-78.29%` | **`-66.14%`** | `-52.69%` / **`-80.77%`** / `-88.91%` |
| **`SameAvgWt_Static_SPX`** | `-45.18%` | `-33.93%` / **`-53.83%`** / `-63.04%` | **`-52.83%`** | `-38.82%` / **`-64.86%`** / `-74.96%` |

**Key Regime (b) Finding**: When cross-market decoupling fails (`rho -> 0.95`), **VE #36 pure equity suffers the worst structural collapse** (historical stressed MDD **`-70.10%`**, P95 **`-82.74%`** — worse than Naive 50/25/25 `-66.14%` because CSI500 & DivLV carry higher domestic monthly vol once locked in step with US crashes). Dynamic cash defense in `Unified_Skeleton_SPX` preserves a massive **~21pp advantage** over pure equity (`-48.95%` vs `-70.10%` historical; `-61.63%` vs `-82.74%` P95), yet its own structural crash floor sits near **`-49%` (single path) to `-62%` (P95)** — far beyond `-30%`.

---

## 4. Regime (c): 6-Month (126-Trading-Day) US QDII Lockout + 4–7d OTC Settlement Lag Stress (`10,000` Paths)

### 4.1 Deterministic OTC Execution & Zero-Interest Cash Transit Lag Sweep (Zero Lockout, `2006–2023`)

| Execution Friction Regime | `Unified_Skeleton_SPX` CAGR (Drag) / MDD (Diff) / SR | `Unified_Skeleton_NDX` CAGR (Drag) / MDD (Diff) / SR |
|---|---|---|
| **Exchange ETF Instant (`1d` exec, `0d` transit)** | `+9.27%` (`+0.00pp`) / `-37.75%` (`+0.00pp`) / `0.831` | `+11.09%` (`+0.00pp`) / `-38.35%` (`+0.00pp`) / `0.918` |
| **OTC `4d` Lag (`3d` zero-int transit)** | `+8.72%` (**`-0.55pp`**) / `-38.62%` (`-0.87pp`) / `0.789` | `+10.67%` (**`-0.42pp`**) / `-39.67%` (`-1.32pp`) / `0.886` |
| **OTC `5d` Lag (`4d` zero-int transit — Base)** | `+8.40%` (**`-0.87pp`**) / `-39.05%` (`-1.30pp`) / `0.763` | `+10.39%` (**`-0.70pp`**) / `-39.74%` (`-1.39pp`) / `0.864` |
| **OTC `7d` Lag (`6d` zero-int transit)** | `+8.25%` (**`-1.02pp`**) / `-40.22%` (`-2.47pp`) / `0.747` | `+10.31%` (**`-0.78pp`**) / `-40.79%` (`-2.44pp`) / `0.856` |
| **OTC `7d` Lag + `2x` Fee (`20bps`)** | `+8.04%` (**`-1.23pp`**) / `-39.93%` (`-2.18pp`) / `0.732` | `+10.03%` (**`-1.06pp`**) / `-41.04%` (`-2.69pp`) / `0.835` |

### 4.2 10,000-Path 6-Month (126d) US QDII Quota/Premium Lockout + OTC Settlement Lag (Lump-Sum & Monthly DCA)

| Lockout & Execution Scenario (`10,000` Paths, `2006–2023`) | `Unified_Skeleton_SPX` CAGR Drag P50 / P95 / P99 | `Unified_Skeleton_SPX` Stressed MDD P50 (Diff) / P95 | `Unified_Skeleton_NDX` CAGR Drag P50 / P95 / P99 | `Unified_Skeleton_NDX` Stressed MDD P50 (Diff) / P95 |
|---|---|---|---|---|
| **`C1a`: Periodic 6×126d Lockout ONLY (Exchange ETF `1d`)** | **`-0.07pp`** / `-0.52pp` / `-0.66pp` | `-37.55%` (`+0.20pp`) / `-37.78%` | **`-0.16pp`** / `-0.62pp` / `-0.79pp` | `-38.43%` (`-0.08pp`) / `-38.60%` |
| **`C1a+OTC5d`: Periodic 6×126d Lockout + `5d` OTC Lag** | **`-0.91pp`** / **`-1.27pp`** / `-1.41pp` | `-38.80%` (`-1.05pp`) / `-39.08%` | **`-0.86pp`** / **`-1.25pp`** / `-1.41pp` | `-39.73%` (`-1.38pp`) / `-40.05%` |
| **`C1b`: Adversarial Post-Bear Rebound 126d Lockout + `5d` OTC Lag** | **`-1.48pp`** / **`-1.92pp`** / `-2.00pp` | `-38.75%` (`-1.00pp`) / `-39.00%` | **`-1.82pp`** / **`-2.27pp`** / `-2.40pp` | `-39.78%` (`-1.43pp`) / `-39.81%` |
| **`C1c`: Severe Periodic 6×126d + `7d` OTC Lag + `2x` Fee** | **`-1.28pp`** / **`-1.61pp`** / `-1.73pp` | `-39.90%` (`-2.15pp`) / `-40.15%` | **`-1.22pp`** / **`-1.60pp`** / `-1.74pp` | `-40.70%` (`-2.36pp`) / `-41.15%` |
| **`C2`: Monthly New-Cash DCA (`6×126d` Lockout, ETF `1d` / OTC `5d`)** | `-0.03pp` (`1d`) / **`-0.10pp`** (`5d`, P95 `-0.38pp`) | Base `-49.78%` -> `-50.39%` (`5d`) | `-0.07pp` (`1d`) / **`-0.17pp`** (`5d`, P95 `-0.47pp`) | Base `-50.38%` -> `-51.01%` (`5d`) |

**Key Regime (c) Operational Diagnosis**:
1. **Why OTC Execution Is Fatal**: Across `2006–2023`, `Unified_Skeleton_SPX` beat `SameAvgWt_Static_SPX` by `+1.21pp/yr` (`+9.28%` vs `+8.07%`). Simply switching from instant exchange ETF execution to `5d` OTC settlement (`4d` zero-interest transit) burns **`-0.87pp/yr`** (`72%` of excess return) and deepens MDD by **`1.30pp`**. Adding periodic 6-month QDII lockouts burns **`-0.91pp/yr` P50 (`-1.27pp/yr` P95)**; if lockouts coincide with post-bear re-entry rebounds (`C1b`, `32.6%` re-entry days blocked), CAGR drag hits **`-1.48pp/yr` P50 (`-1.92pp/yr` P95)** for SPX and **`-1.82pp/yr` P50 (`-2.27pp/yr` P95)** for NDX — **completely annihilating 100%+ of dynamic timing alpha**!
2. **Exchange ETF Lockout-Only (`-0.07pp` to `-0.16pp` P50)** is benign on lump-sum (because existing US shares stay invested unless sold!) and tiny on long-horizon monthly DCA (`-0.03pp` to `-0.17pp` P50 over 18 years), confirming that **dynamic cuts/re-entries MUST NEVER be executed via slow 4–7d OTC QDII channels**!

---

## 5. Regime (d): Full-Ledger Family-Wide Multiple-Testing Audit (`Hansen SPA`, `White RC`, `N_eff`, `DSR`)

### 5.1 Factual Census of `lei-signal-lab` Strategy Trials & Effective Independent Trials (`N_eff`)

- **Real Ledger Counts Audited (Read-Only)**:
  - `docs/experiments/raw/personal-unified-buy-rules-2026-12-22/clearance_table_78.json`: `78` research releases = **`66` active strategy/timing releases** (`14` proposed-active + `52` permanently eliminated; `12` observation-only excluded).
  - `docs/research/strategy-lab-knowledge.v1.json`: `154` Anti-Patterns (`151` strategy/signal) + `45` Verified Edges (`44` strategy/signal) = **`195` documented strategy hypotheses**.
  - `docs/experiments/registry.json`: `966` total entries = **`410` entries in strategy/signal/timing/portfolio categories** (`59` falsified, `270` mixed, `20` passed, `4` supported, `57` watch/other).
  - **Empirical Backtest Library Constructed Here**: **`K = 107` real causal daily strategies** on `2006–2023` spanning all tested VE/AP families (core unified skeletons, ablations, VE #36 2/3-bucket variants, 15 US timing APs/VEs, 13 CN single-leg & MA/vol/macro APs, 5 HK timing APs, 10M trend-to-MMF, inverse-vol risk parity, momentum rotation, AP #38 DivLV-as-cash-haven, deadband sweeps).
- **Eigenvalue / Correlation Effective Independent Trials (`N_eff` across `K = 107`)**:
  - Raw returns over MMF (`avg_corr = 0.9140`): Participation Ratio **`N_eff = 1.19`**, Shannon Entropy **`1.63`**, Bailey-LdP **`10.12`**.
  - **Excess returns vs `SameAvgWt_Static_SPX`** (`avg_corr = 0.2235`): Participation Ratio **`N_eff = 4.73`**, Shannon Entropy **`8.51`**, Bailey-LdP **`82.53`**.
  - Excess returns vs `Naive_50_25_25_BH` (`avg_corr = 0.4909`): Participation Ratio **`N_eff = 2.59`**, Shannon Entropy **`5.33`**, Bailey-LdP **`54.46`**.

### 5.2 Exact Hansen (2005) SPA & White (2000) Reality Check (`K = 107`, `10,000` Stationary Bootstrap Replications on Colab Pro+)

| Benchmark Tested Against (`K=106` rivals) | Metric & Block Length | Best Strategy in Full Library (`HAC t`) | Global Family SPA `p_l / p_c / p_u` | White RC Raw `p` | **`Unified_Skeleton_SPX` Rank / `t` / Family-Adj `p_c`** | **`Unified_Skeleton_NDX` Rank / `t` / Family-Adj `p_c`** |
|---|---|---|---:|---:|---|---|
| **vs `SameAvgWt_Static_SPX`** (Cash-Matched Fair Bar) | Raw Excess (`20d` blk) | `Static_NDX50_DivLV50` (`t=3.91`) | `0.0044 / 0.0046 / 0.0047` | `0.0360` | Rank `#31` / `t=+1.366` / **`p_c = 0.8054` (FAIL)** | Rank `#9` / `t=+2.468` / **`p_c = 0.1979` (FAIL)** |
| **vs `SameAvgWt_Static_SPX`** | Raw Excess (`63d` blk) | `Static_NDX50_DivLV50` (`t=3.69`) | `0.0135 / 0.0138 / 0.0139` | `0.0528` | Rank `#32` / `t=+1.369` / **`p_c = 0.7744` (FAIL)** | Rank `#7` / `t=+2.618` / **`p_c = 0.1477` (FAIL)** |
| **vs `SameAvgWt_Static_SPX`** | Vol-Matched Sharpe Util (`20d`) | **`VE36_With_US2_CN6`** (`t=3.54`) | `0.0097 / 0.0125 / 0.0134` | `0.0422` | Rank `#11` / `t=+2.373` / **`p_c = 0.2218` (FAIL)** | Rank `#6` / `t=+2.580` / **`p_c = 0.1483` (FAIL)** |
| **vs `SameAvgWt_Static_SPX`** | Vol-Matched Sharpe Util (`63d`) | **`VE36_With_US2_CN6`** (`t=3.35`) | `0.0256 / 0.0281 / 0.0289` | `0.0558` | Rank `#10` / `t=+2.426` / **`p_c = 0.1887` (FAIL)** | Rank `#4` / `t=+2.739` / **`p_c = 0.1041` (BORDERLINE)** |
| **vs `Naive_50_25_25_BH`** | Raw Excess (`20d` blk) | `Static_NDX50_DivLV50` (`t=3.62`) | `0.0090 / 0.0128 / 0.0128` | `0.0717` | Rank `#39` / `t=-0.161` / **`p_c = 1.0000` (FAIL)** | Rank `#13` / `t=+0.920` / `p_c = 0.9452` (FAIL) |
| **vs `Naive_50_25_25_BH`** | **Vol-Matched Sharpe Util (`20d`)** | `Tri_CN_FXI_Only_WithUSHK` (`t=3.92`) | `0.0044 / 0.0053 / 0.0053` | `0.0262` | **Rank `#6` / `t=+3.263` / `p_c = 0.0328` (PASS)** | **Rank `#9` / `t=+3.188` / `p_c = 0.0384` (PASS)** |
| **vs `VE36_3Bucket_SPX`** | Raw Excess (`20d` blk) | `Static_NDX50_DivLV50` (`t=2.07`) | `0.0638 / 0.1790 / 0.2170` | `0.6843` | Rank `#30` / `t=-2.057` / **`p_c = 1.0000` (FAIL)** | Rank `#10` / `t=-1.264` / `p_c = 1.0000` (FAIL) |
| **vs `VE36_3Bucket_SPX`** | Vol-Matched Sharpe Util (`20d`) | **`VE36_With_US2_CN6`** (`t=3.51`) | `0.0060 / 0.0074 / 0.0084` | `0.3365` | Rank `#26` / `t=-0.254` / **`p_c = 1.0000` (FAIL)** | Rank `#11` / `t=+0.454` / `p_c = 0.9454` (FAIL) |

### 5.3 Bailey & López de Prado (2014) Deflated Sharpe Ratio (`DSR`) Across Trial-Count Ladder

Empirical cross-sectional SR std across `K = 107`: `0.116` (abs SR over MMF), `0.243` (excess IR vs Same-Wt Static), `0.236` (excess IR vs Naive 50/25/25).

| Strategy & Metric (`2006–2023`, `T=4,374`) | Realized SR/IR | Hurdle `SR0` (`K=107`) | `N_eff(PR)` (`5`) | `N_eff(Ent)` (`9`) | `78-Clear` (`66`) | **`Emp Lib (K=107)`** | **`AP+VE (195)`** | **`Registry (410)`** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`Unified_Skeleton_SPX` · Abs SR (vs 1.8% MMF)** | `+0.677` | `0.296` | `0.988` | `0.981` | `0.951` | **`0.942`** | **`0.930`** | `0.913` |
| **`Unified_Skeleton_SPX` · Excess IR vs Same-Wt Static** | `+0.311` | `0.622` | `0.549` | `0.414` | `0.130` | **`0.096`** | **`0.066`** | `0.040` |
| `Unified_Skeleton_SPX` · Excess IR vs Naive 50/25/25 | `-0.037` | `0.603` | `0.098` | `0.052` | `0.006` | `0.004` | `0.002` | `0.001` |
| **`Unified_Skeleton_NDX` · Abs SR (vs 1.8% MMF)** | `+0.774` | `0.296` | `0.996` | `0.994` | `0.980` | **`0.976`** | **`0.970`** | `0.961` |
| **`Unified_Skeleton_NDX` · Excess IR vs Same-Wt Static** | `+0.567` | `0.622` | `0.882` | `0.802` | `0.479` | **`0.409`** | **`0.332`** | `0.251` |
| **`VE36_3Bucket_SPX` · Excess IR vs Same-Wt Static** | `+0.751` | `0.622` | `0.973` | `0.944` | `0.758` | **`0.701`** | **`0.628`** | `0.537` |

**Key Regime (d) Statistical Diagnosis**:
1. **What IS Statistically Real**: Across the entire `K = 107` strategy family, `Unified_Skeleton_SPX` (`p_c = 0.0328`) and `Unified_Skeleton_NDX` (`p_c = 0.0384`) **genuinely beat Naive 100% 50/25/25 Buy-and-Hold on volatility-matched risk-adjusted utility** even after family-wide multiple-testing adjustment (`p <= 0.05`), and hold high absolute risk-premium DSR (`0.942–0.976`).
2. **What FAILS Full-Ledger Multiple Testing**: Once you control for cash weight (`SameAvgWt_Static_SPX`) AND adjust for the 66–195–410 trials audited across `lei-signal-lab`, `Unified_Skeleton_SPX`'s **incremental timing alpha is NOT statistically significant** (`SPA p_c = 0.8054` raw / `0.2218` vol-matched; `DSR = 0.096` at `K=107`, `0.066` at `N=195`).
3. **Why — The Structural Hong Kong Drag**: The #1 volatility-matched strategy across ALL 107 candidates (beating `SameAvgWt` at `t=3.54`, `p_c=0.0125` AND beating `VE #36` at `t=3.51`, `p_c=0.0074`!) was **`VE36_With_US2_CN6`** (`50% US SPX × US Dual-Def + 30% CN Div Low-Vol × CN6 + 20% CSI500 × CN6`: Dev `+13.85%`, SR `1.071`, MDD `-35.23%`; Sealed `+13.18%`, SR `1.279`, MDD `-8.97%`) — simply replacing the 25% HK sleeve with A-share Dividend Low-Vol! *(Reported strictly as a diagnostic finding from the 107-strategy audit, NOT a pre-approved production swap — must undergo separate clean validation if pursued.)*

---

## 6. Local-Only Sealed OOS Sanity Check (`2024-01-02 .. 2026-11-26`, NEVER Uploaded to Colab)

Evaluated strictly locally on Mac (`702` CN trading days = `2.79` trading-years / `2.90` calendar years) with zero Dev parameter changes:

| Portfolio (Local Sealed OOS `2024-01-02 .. 2026-11-26`) | Realized Avg Eq Wt | Sealed CAGR (`252d/yr`) | Sealed Vol | Sealed Sharpe (`Raw` / `Ex-MMF`) | Sealed MDD | Sealed Longest UW |
|---|---:|---:|---:|---:|---:|---:|
| **`Unified_Skeleton_SPX`** | `82.1%` | **`+13.68%`** | `10.97%` | **`1.224`** / `1.062` | **`-10.12%`** | `6.4m` |
| `Unified_Skeleton_SPX_NoUSDef` | — | `+13.36%` | `11.89%` | `1.115` / `0.965` | `-12.56%` | `3.4m` |
| **`Unified_Skeleton_NDX`** | `82.1%` | **`+14.90%`** | `13.22%` | `1.117` / `0.982` | `-13.41%` | `5.7m` |
| **`VE36_3Bucket_SPX`** | `100.0%` | `+11.95%` | `11.69%` | `1.024` / `0.871` | `-12.11%` | `6.4m` |
| `VE36_3Bucket_Balanced` | `100.0%` | `+12.01%` | `12.87%` | `0.945` / `0.807` | `-12.92%` | `5.7m` |
| **`Naive_50_25_25_BH`** | `100.0%` | `+11.25%` | `13.81%` | `0.842` / `0.712` | `-14.98%` | `6.4m` |
| **`SameAvgWt_Static_SPX`** (Dev-frozen `78.1%`) | `78.6%` | `+9.46%` | `10.65%` | `0.903` / `0.735` | `-11.54%` | `6.4m` |

- **Empirical Sealed-Period Validation of Regime (c) QDII Lockout Assumption**: During `2024-01-02 .. 2026-11-26`, `513500` closed `>2%` premium on **`535 / 702` days (`76.21%`)** with a **`128`-trading-day consecutive wall** (max `+13.26%`), and `513100` closed `>2%` premium on **`480 / 702` days (`68.38%`)** with a **`144`-trading-day consecutive wall** (max `+25.13%`)! Our `126`-trading-day lockout stress was not hypothetical — it literally happened in `2026`.
- **Empirical Sealed-Period Correlations**: `US vs CN = 0.185`, `US vs HK = 0.190`, `US vs DivLV = -0.010`, `CN vs HK = 0.551` — benign dispersion (`2024–2026` experienced zero global systemic crash, confirming why a clean 3-year OOS result cannot overturn 2008-class tail risk).

---

## 7. Strongest Counterexamples, Boundaries & Pre-Approval Decision Options

1. **Counterexample 1 — Zero-Bond/Zero-Gold `RISK_CUT=0.40` Cannot Guarantee `-30%` in 2008**: No combination of zero-bond equity sleeves with a 40% residual equity floor survives a 2008-style global crash inside `-30%`. Approving the current skeleton requires **explicit user sign-off** raising the 2008-class crisis drawdown tolerance to **`-40%`–`-45%` (normal stress) / `-50%` (`rho=0.95` shock)** — OR adding a permanent `>=25%–30%` structural MMF buffer (with the explicit CAGR trade-off).
2. **Counterexample 2 — Heavy Single-Signal Reliance on US KRW/KS11**: Removing US KRW/KS11 defense degrades 2008 MDD from `-37.73%` to `-47.75%` (`+10.0pp`) and 18y P95 MDD to `-53.70%`. If the Korea-proxy defense is excluded on economic-mechanism grounds (per the `2026-12-24` audit), the skeleton loses over half its 2008 protection.
3. **Counterexample 3 — Slow OTC Execution Destroys Dynamic Defense**: Running dynamic defense cuts/re-entries via 4–7d OTC QDII channels loses `-0.87pp` to `-1.92pp/yr`, turning a positive-Sharpe overlay into net negative drag vs static holding. Dynamic defense is ONLY valid on **instant exchange ETFs (`T+0` MMF <-> ETF)**, never OTC QDII.
4. **Counterexample 4 — Proxy Limitations in `2006–2015`**: Pre-2013 `H20269` is a CSIndex backcast; pre-2014 `SPY/QQQ` proxies lack real China QDII quota premia; pre-2016 HK Southbound did not exist (`-37.73%` vs `-44.65%` sensitivity).

### Reproducible Artifacts (All Strictly Under `scratch/wave2_colab_stress/`)
- [prepare_data.py](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_colab_stress/prepare_data.py) — Strict read-only data loader, proxy splicer, CN6 exact reconciler (`0.000000` diff), and `K=107` causal strategy builder.
- [colab_stress_engine.py](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_colab_stress/colab_stress_engine.py) — Google Colab Pro+ 10,000-path compute script (Regimes a/b/c/d; strictly `<=2023-12-29` input only).
- [local_sealed_and_cert.py](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_colab_stress/local_sealed_and_cert.py) — Local-only `2024–2026` Sealed sanity check, master JSON merger, Pass/Kill Certificate evaluator, and chart builder.
- [stress_results.json](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_colab_stress/stress_results.json) — Complete structured JSON (`170 KB`) with Colab VM runtime proof, all 4 stress regimes, local Sealed OOS, and Pass/Kill certificate.
- [stress_audit_summary.png](file://data/stress_audit_summary_2026-12-25.png) — 4-panel institutional stress audit figure (5/5 visual QA passed).
- [test_stress_suite.py](file:///Users/yongbiaoli/.gemini/antigravity/brain/d47f1300-28b5-4ed5-8e98-2ccc73b5c39b/scratch/wave2_colab_stress/test_stress_suite.py) — Automated invariant & leakage verification suite (`7/7 PASS`).
