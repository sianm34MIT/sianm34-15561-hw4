# HW4 Project Brief: Who Does Payment Relief Actually Help?

**Owner:** Sian | **Drafted:** 2026-12-06 | **Status:** Pre-feasibility (nothing downloaded yet)
**Companion file:** `PROJECT_PLAN.md` (phases, tasks, gates, repo layout)

---

## 1. One-line pitch

Use public mortgage loan-level data to estimate **which distressed borrowers are helped most by payment relief** (modification, payment deferral, forbearance), compare a learned "who gets relief" policy against simple rules, and use the results to stress-test the assumptions in the Adaptive Installment Credit CEO memo.

## 2. Why this problem

- The CEO memo proposes an ML policy that picks the relief most likely to prevent charge-off for each customer. Its key claims are that relief helps and that its effect differs by customer.
- There is **no public randomized data on card-installment relief.** The memo's own randomized pilot is meant to supply that.
- Public mortgage data does have relief events (modifications, deferrals, forbearance) and long monthly performance histories. It can show the *method*, give *directional* evidence, and size the pilot.
- HW4 requires finding our own data, justifying ML, choosing and defending models, and evaluating with appropriate metrics. All of that fits here.

## 3. Research question and sub-questions

**Main question:** Among borrowers who fall seriously behind, does receiving payment relief reduce later serious default, and does the benefit vary across borrowers?

1. **Average effect:** What is the difference in default outcomes between relieved and non-relieved distressed borrowers, after adjusting for observables?
2. **Heterogeneity:** Which borrower characteristics (credit score, DTI, LTV, vintage, local labor conditions, size of payment cut) predict a bigger or smaller benefit?
3. **Policy value:** Would a learned policy that targets relief beat "relief for everyone", "relief for no one", or a simple rule (e.g. relief if 60+ days late)?
4. **Dose (if feasible):** Does a larger payment reduction lower default more, and does the effect flatten? (The memo cites a 10% payment cut lowering default by 22% in Chase Institute research; test directionally.)
5. **Pilot sizing (extension):** How many accounts would a randomized pilot need to detect a 3%, 5% or 8% "save rate"?

## 4. Why ML is appropriate (and where it is not)

**Appropriate because:**
- Relief effects likely vary nonlinearly across many interacting features (credit score x LTV x vintage x local unemployment). Regression with hand-picked interactions would miss them.
- The goal is a targeting decision (who gets which relief), which is a prediction-for-policy problem, not just an average-effect estimate.
- Large loan-level panels let flexible models learn structure without overfitting, with proper out-of-sample evaluation.

**Not a substitute for:**
- **Causal identification.** The data are observational, so ML models will not remove selection bias. Servicers choose who gets relief. We present effects as suggestive, which is the argument for the memo's randomized pilot.
- **Domain transfer.** Mortgages are not card installment plans. Results inform method and plausible ranges, not the memo's exact numbers.

## 5. Data

| Dataset | Role | Access (verified Dec 2026) | Notes |
|---|---|---|---|
| **Freddie Mac Single-Family Loan-Level Dataset (SFLLD)** | **Core.** Origination and monthly performance for relief and outcomes | Free; register on Clarity Data Intelligence; zipped pipe-delimited files by quarter; no header row (layout on SFLLD page); **50,000-loan random sample per vintage** (`sample_YYYY.zip`) | Release 47 (July 2026). Standard dataset = fully amortizing, fixed-rate, fully documented, conventional only (no FHA/VA). |
| Fannie Mae Single-Family Loan Performance Data | Optional replication or robustness | Free; register; CSV; terms bar redistribution and external commercial use | Latest release July 31, 2026. **Field names not yet verified**; read the glossary and file layout first. |
| BLS LAUS (unemployment) by MSA/county | Local labor-shock feature | Public | **Not yet checked.** Join on MSA code and month. |
| FEMA disaster declarations (OpenFEMA) | Local shock feature | Public | **Not yet checked.** SFLLD also has a "Delinquency Due to Disaster" flag. |
| ACS 5-year (ZCTA to ZIP3 aggregation) | Area income proxy for fairness slices | Public | **Not yet checked.** SFLLD has only ZIP3, so aggregation is approximate. |
| LendingClub accepted loans (2007-2018Q4) | Optional installment-credit analog | Mirrors only (Kaggle, Zenodo, figshare); original site not confirmed live | Hardship columns exist (`hardship_flag`, `hardship_type`, `hardship_status`, `hardship_length`, `deferral_term`, etc.) but appear **very sparse (~0.2% of rows in one sample)**. Count non-null rows before using; drop if only a few thousand. |

### Freddie Mac fields we expect to use (from the July 2026 user guide)

**Performance file (monthly):** Modification Flag (Y current, P prior, null none); Payment Deferral Flag (C current, P prior); Borrower Assistance Plan (F forbearance, R repayment, T trial); Delinquency Due to Disaster; Current Loan Delinquency Status (00, 01, 02, 03, ... RA, XX); Current Interest Bearing UPB and Non-Interest Bearing UPB (deferred balance); Current Interest Rate; Interest Rate Step Indicator; Zero Balance Code (01 prepaid/matured, 02 third-party sale, 03 short sale/charge-off, 09 REO disposition, etc.) and effective date; Estimated LTV (999 = unavailable).

**Origination file:** Classic FICO and VantageScore 4.0 (9999 = unavailable); original DTI (999 = unavailable); original LTV and CLTV; MSA code; first three ZIP digits (000 = unknown); other origination attributes.

**Verify in code before relying on any of the above:** exact column positions, and whether the sample files include every field listed.

### Data handling

- Download is a **manual step** (registration and terms acceptance). Keep raw files out of git.
- Terms restrict redistribution. The final webpage should show **aggregates and charts only, never loan-level data.**
- Missing-value codes (999, 9999, null) must be recoded to NaN. Document every recode.

## 6. Study design (target-trial style)

Because relief usually follows delinquency, naive "relief vs none" comparisons suffer from **immortal-time and selection bias**. We emulate a trial using fixed entry points.

- **Unit:** one loan at its trial-entry month.
- **Entry rule (draft):** first month a loan reaches 60+ days delinquent (`Current Loan Delinquency Status` of 02 or worse). Sensitivity: entry at 30+ days.
- **Treatment (draft):** any relief starting within the next 3 months (Modification Flag = Y, Payment Deferral Flag = C, or Borrower Assistance Plan in F/R/T). Control: none in that window.
- **Outcome (draft, finalize in feasibility spike):** serious credit event within 24 months of entry (Zero Balance Code 03 or 09, or continued 180+ days delinquent). Secondary: 90+ days delinquent at 12 months after the window. Treat prepayment and cure as competing outcomes and report how handled.
- **Covariates (measured before entry only):** FICO, DTI, LTV and current ELTV, loan age, vintage, balance, interest rate, MSA, local unemployment level and change, disaster flag, delinquency history (months late in prior 12).
- **Dose proxy:** approximate payment reduction from change in rate, UPB, and remaining term around a modification. Flag as an approximation; check feasibility first.
- **Splits:** train/validate/test by **vintage or entry date** (not random) to avoid temporal leakage. Group by loan so no loan appears in two sets.

### Known threats (state them on the webpage)

1. **Selection:** servicers offer relief to borrowers they expect to benefit or be eligible, and borrowers choose to accept.
2. **Unobserved income shock** is the main driver of default and is not in the data. Local unemployment is only a weak proxy.
3. **Policy regime changes:** COVID-era forbearance and deferral (2020+) differ from post-2008 modifications. Analyze eras separately before pooling.
4. **Population:** prime, conventional, fixed-rate, fully documented loans only.
5. **Overlap:** if some borrower types almost never receive relief, effect estimates for them are extrapolation. Report propensity overlap.

## 7. Models and justification

| Stage | Model | Why this one | Alternatives considered |
|---|---|---|---|
| Baseline risk | Logistic regression | Transparent, strong baseline, easy to explain | Naive majority class; scorecard-style bins |
| Risk model | Gradient boosting (LightGBM or sklearn HistGB) | Handles nonlinearity, missing values, interactions in tabular data | Random forest; neural net (more tuning, less interpretable, no clear gain on tabular data) |
| Treatment effects | T-learner and X-learner with boosted trees; causal forest (EconML or grf) as the main method | Estimates individual-level effect differences; X-learner handles imbalanced treated/control groups | Single model with a treatment indicator (weak at effect heterogeneity); simple subgroup tables |
| Propensity | Logistic and boosted classifier | Overlap diagnostics, doubly robust estimates | Matching only |
| Policy | Treat-if-predicted-benefit-above-threshold | Directly answers the targeting question | Treat all, treat none, rule-based (60+ days late) |

Keep the **baseline comparison front and center.** If the fancy model does not beat the simple one, say so.

## 8. Evaluation

**Risk prediction**
- PR-AUC and ROC-AUC (events are rare), calibration plot, Brier score. Report on the held-out later vintages.

**Treatment effects and policy**
- Qini curve and AUUC (area under the uplift curve), uplift by decile of predicted effect.
- **Doubly robust policy value:** estimated outcome if we followed the learned policy vs treat-all, treat-none, and rule-based.
- Stability: effect estimates across vintages and eras; bootstrap confidence intervals.

**Credibility checks**
- Propensity overlap plots and covariate balance (standardized mean differences) before and after weighting.
- **Negative-control or placebo outcome** (an outcome relief should not plausibly change).
- Sensitivity to unmeasured confounding (e.g. E-value or simple bounds).
- Optional: validate the uplift method on a public randomized dataset so we know it recovers a known effect.

## 9. Fairness check (ties to the memo's fair-lending section)

SFLLD has no race or ethnicity. Use available proxies and report **how the learned policy allocates relief** across: FICO bands, first-time-buyer status (if available), ZIP3 median income quintile (via ACS aggregation), and vintage. State plainly that this is not a full disparate-impact analysis and why.

## 10. Optional extensions (only after the core works)

- **Pilot power calculation:** for assumed baseline charge-off rates among triggered accounts, compute sample sizes to detect absolute reductions of 3, 5 and 8 percentage points (the memo's low/base/high save rates). Report assumptions clearly.
- **Income-shock trigger model:** predict income drops from household surveys (SIPP, PSID, Fed SHED, NY Fed SCE). **None of these sources have been checked yet.**
- **Fannie Mae replication** of the main result.

## 11. How this maps to the HW4 brief

| Requirement | Where it is addressed |
|---|---|
| Find or create our own data | Sections 5 and 6 (Freddie Mac SFLLD plus public local-shock data) |
| Explain why AI/ML is appropriate | Section 4 |
| Choose and justify models vs alternatives | Section 7 |
| Evaluate with appropriate criteria | Section 8 (risk metrics, uplift metrics, credibility checks) |
| Communicate through a webpage | `PROJECT_PLAN.md`, Phase 6 (webpage outline) |

## 12. Open questions and decisions to log

- [ ] HW4 due date and any required page format or length. **Not known yet; fill in.**
- [ ] Final entry rule (60+ vs 30+ days) and outcome definition after the feasibility spike.
- [ ] Which eras to analyze (post-2008 modifications vs 2020+ deferrals) based on treated counts per vintage.
- [ ] Whether the dose proxy is computable from the sample files.
- [ ] Whether to include LendingClub (go/no-go after counting hardship rows).
- [ ] How much to link results to the CEO memo on the webpage (suggested: one short "implications and limits" section, not the headline).

## 13. Claims we should NOT make

- That relief **causes** the estimated reductions in default (observational data).
- That mortgage results apply to card installment plans.
- That the learned policy is fair or compliant (only that we checked specified slices).
- Any numbers from this brief as findings. Nothing has been run yet.
