# Phase 1 feasibility (2026-12-07)

Script: `src/feasibility.py 1999 ... 2026` → `docs/feasibility_counts.csv`, `docs/feasibility_flag_values.csv`.
Data: Freddie Mac SFLLD Release 48 sample files, all 28 vintages 1999-2026 (50,000 loans per full vintage; 1,375,000 loans, 76.0M loan-months). Visual: `figures/timeseries_relief.png` (`src/timeseries.py`).

A first pass on 5 vintages (2007-09, 2018-19) failed the gate: too few treated loans in 2008-13, no untreated comparison group in 2020-22 (summary in `decisions.md`). This page reports the 28-vintage run.

## Design tested

- **Entry:** first month 60+ days delinquent.
- **Treatment:** relief *starts* in months 0-3 after entry (modification Y, payment deferral C, or assistance plan F/R/T switching on).
- **Outcomes (months 1-24):** "serious" = zero balance 03/09; "broad" = 02/03/09 or 180+ days delinquent. (The agreed final default definition also counts code 15; see `decisions.md`. Code 15 is ~1,300 loans in total, so counts below change little.)
- Counts are unweighted sample loans with a complete 24-month window (or that ended inside it).

## Results by entry era

| Entry era | Distressed (full follow-up) | Treated (relief starts 0-3 mo) | Relief already active at entry | Broad default: treated / control | Serious: treated / control |
|---|---|---|---|---|---|
| 1999-2007 | 11,537 | 37 (0.3%) | 0 | 11 / 4,148 | 4 / 1,510 |
| 2008-2013 | 31,709 | 449 (1.4%) | 40 | 96 / 20,729 | 17 / 7,278 |
| **2014-2019** | **11,608** | **1,972 (17%)** | 1,383 | **794 / 3,992** | 47 / 809 |
| 2020-2022 | 18,999 | 4,810 (25%) | **15,358 (81%)** | 1,444 / 7,829 | 3 / 28 |
| 2023+ | 4,291 | 1,068 (25%) | 849 | 496 / 973 | 17 / 65 |
| **Total** | **78,144** | | | | |

## Gate decision

**GO, with the scope set by the data:**

1. **Core: risk prediction (all eras).** ~78,000 distressed loans with ~38,000 broad default events. A large, well-powered ML problem: which seriously delinquent borrowers will default within 24 months? Train on earlier entries, test on later ones; era and vintage as features.
2. **Secondary: relief effect, 2014-2019 entries only.** ~2,000 treated vs ~9,600 control (after dropping loans already in relief at entry), with hundreds of broad default events in each arm. Enough for an average effect and coarse heterogeneity, not fine-grained targeting. Assistance plans are reported (from 2014) and most distressed loans enter without relief, so a comparison group exists.
3. **Descriptive only:**
   - **2008-2013:** relief within 3 months is rare (1.4%); modifications came late.
   - **2020-2022:** 81% of distressed loans were already in forbearance at entry, so there is no untreated comparison group. Report the pattern (near-universal forbearance, near-zero foreclosures), not an effect.

## Caveats to carry forward

- In the relief analysis, "180+ days late" can be partly mechanical for borrowers in trial or forbearance plans (missed payments still count as delinquent while in the plan). Use the strict default (02/03/09/15) as a sensitivity check.
- Code 16 (reperforming securitization) is mostly post-modification, so it is not used as a recovery signal in the relief analysis.
- Pre-2014 assistance plans are invisible, so pre-2014 "untreated" loans may have had unreported forbearance or repayment plans.
