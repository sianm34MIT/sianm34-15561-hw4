# HW4 Project Plan: Who Does Payment Relief Actually Help?

**Owner:** Sian | **Drafted:** 2026-12-06
**Read first:** `PROJECT_BRIEF.md` (question, design, models, evaluation)
**Due date:** _not known yet. Fill in, then back-schedule using the phase sizes below._

---

## How to read this plan

- Work is in **phases with go/no-go gates.** Phase 1 decides whether the core idea is viable before real effort goes in.
- Sizes are rough effort (S = about 1-2 hours, M = half a day, L = a full day or more). Replace with dates once the due date is known.
- Each phase lists a **deliverable** so progress is easy to check.

## Phase overview

| # | Phase | Size | Gate / deliverable |
|---|---|---|---|
| 0 | Setup and data access | S | Environment runs; raw data downloaded |
| 1 | **Feasibility spike** | M | **GATE:** enough relief events and distressed loans to proceed |
| 2 | Cohort build and EDA | M-L | Clean analysis table + EDA notebook |
| 3 | Baseline and risk models | M | Baseline vs boosted risk model results |
| 4 | Treatment-effect models and policy evaluation | L | Uplift results, policy-value comparison |
| 5 | Credibility, fairness, pilot-power extension | M | Checks table; optional power calc |
| 6 | Webpage and write-up | L | Published page |
| 7 | Final QA | S | Numbers, claims, and links verified |

---

## Phase 0: Setup and data access

**Goal:** a working environment and the raw data on disk.

- [ ] Create repo with the layout below. Add `data/raw/` to `.gitignore`.
- [ ] Set up Python environment: pandas or polars, numpy, scikit-learn, lightgbm, matplotlib or plotly, **econml** (or use grf via R), statsmodels, pyarrow, jupyter.
- [ ] **Manual step (Sian):** register for free on Freddie Mac Clarity Data Intelligence and accept the terms.
- [ ] Download `sample_YYYY.zip` files (50,000 loans per vintage) for a spread of vintages. Start with a few years from each era you may analyze (post-2008 modification era and 2020+ deferral/forbearance era).
- [ ] Download the file layout (header and field positions) from the SFLLD page. Save to `docs/`.
- [ ] Write `src/load_sfl.py` to read the headerless, pipe-delimited origination and performance files using the layout. Recode sentinel values (999, 9999, null codes) to NaN.
- [ ] **Optional later:** register for Fannie Mae data; read its glossary and file layout to confirm field names.

## Phase 1: Feasibility spike (GATE)

**Goal:** find out quickly whether the sample data can support the design.

- [ ] Load 2-3 vintages. Confirm the field list in the brief exists as expected. **Record any differences.**
- [ ] Count, per vintage: loans, loans ever 60+ days delinquent, loans with each relief type (modification, payment deferral, borrower assistance plan F/R/T), and relief that begins within 3 months after first 60+ days delinquent.
- [ ] Count serious credit events (Zero Balance Code 03/09) among distressed loans, treated vs untreated.
- [ ] Check whether payment-reduction proxy (rate, UPB, remaining term around a modification) is computable.
- [ ] Write a one-page `docs/feasibility.md` with the counts and a recommendation.

**Go if:** at least a few thousand distressed loan entries with a reasonable share treated, and enough credit events in both groups for stable estimates.

**If treated or event counts are too small:**
1. Pull additional vintages from the sample files, or switch to full-volume files for selected quarters.
2. Focus on the 2020+ era (deferrals and forbearance are far more common).
3. Loosen entry to 30+ days delinquent.
4. Consider Fannie Mae data to add volume.
5. If still too thin, fall back to a prediction-only project (risk of serious default among distressed loans) and say so.

## Phase 2: Cohort build and EDA

- [ ] Build the monthly panel and compute trial-entry points per the brief (first 60+ days delinquent).
- [ ] Define treatment (relief within 3 months) and outcome (credit event within 24 months). Handle cure and prepayment explicitly and document it.
- [ ] Build features from **pre-entry information only.** Add a leakage check: no field dated after entry may enter the feature set.
- [ ] Join local unemployment (BLS LAUS by MSA and month) and disaster flags. **Verify these sources and their keys first.**
- [ ] Create train/validation/test splits by entry date or vintage, grouped by loan.
- [ ] EDA notebook: distribution of delinquency paths, relief rates by FICO and LTV bands, time trends, missingness, propensity-overlap preview.
- [ ] Save the analysis table to `data/processed/` (not in git) with a data dictionary in `docs/`.

**Deliverable:** reproducible script that regenerates the analysis table from raw files.

## Phase 3: Baseline and risk models

- [ ] Logistic regression baseline for credit-event risk.
- [ ] Boosted tree risk model (LightGBM) with simple hyperparameter search on the validation set.
- [ ] Report PR-AUC, ROC-AUC, calibration plot, Brier score on the held-out later period.
- [ ] Interpretability: feature importance or SHAP summary, and a short "what drives risk" note.

**Deliverable:** results table and 2-3 figures.

## Phase 4: Treatment-effect models and policy evaluation

- [ ] Propensity model (logistic and boosted). Plot overlap; trim or weight where needed.
- [ ] Naive difference in outcomes (treated vs not), then adjusted estimates (regression, inverse propensity, doubly robust).
- [ ] T-learner and X-learner; causal forest as the main heterogeneity method.
- [ ] Qini or uplift curves, AUUC, uplift by decile of predicted effect, with bootstrap intervals.
- [ ] **Doubly robust policy value:** compare learned policy vs treat-all, treat-none, rule-based (60+ days late), on held-out data.
- [ ] If the dose proxy is feasible: dose-response of payment reduction on the outcome.
- [ ] Optional: validate the uplift pipeline on a known-effect dataset (public RCT or synthetic data with a planted effect) to show it can recover heterogeneity.

**Deliverable:** effect-heterogeneity findings and a policy comparison table. Keep the simple baselines in every table.

## Phase 5: Credibility checks, fairness, extensions

- [ ] Covariate balance (standardized mean differences) before and after weighting.
- [ ] Negative-control or placebo outcome test.
- [ ] Sensitivity analysis for unmeasured confounding (E-value or bounds).
- [ ] Stability across eras and vintages.
- [ ] Fairness slices: policy allocation by FICO band, first-time-buyer status (if available), ZIP3 income quintile (via ACS aggregation; verify the crosswalk), vintage.
- [ ] **Optional - pilot power calculation:** sample size per arm to detect absolute reductions of 3, 5, 8 percentage points for a range of assumed baseline charge-off rates among triggered accounts. List assumptions explicitly.
- [ ] **Optional - income-shock module:** check SIPP, PSID, Fed SHED and NY Fed SCE access and fields first (not yet verified).

**Deliverable:** one "credibility and limits" table suitable for the webpage.

## Phase 6: Webpage and write-up

The brief asks for a webpage communicating approach, findings, and conclusions.

**Suggested structure**
1. **Problem and why it matters** (short; payment relief, who benefits).
2. **Why ML is appropriate** (and what it cannot do).
3. **Data** (source, size, what we used, access terms; no loan-level data shown).
4. **Method** (design diagram: entry, treatment window, outcome window).
5. **Models and why chosen over alternatives.**
6. **Results** (risk model; effect heterogeneity; policy comparison). Lead with the main figure.
7. **Credibility checks and fairness.**
8. **Limitations and what a randomized pilot would add.**
9. **Implications for adaptive installment credit** (brief; clearly labelled as an analogy, not a result).
10. **Reproducibility** (repo link or method summary).

- [ ] Draft text from the brief and results. Keep to the brief's required elements.
- [ ] Produce figures at web size; check readability and color accessibility.
- [ ] Publish and test on desktop and mobile.

## Phase 7: Final QA

- [ ] Every number on the page traces to a notebook output or script.
- [ ] No claim of causation, no claim that mortgage results transfer to cards, no fairness claim beyond the slices checked.
- [ ] Data terms respected: no loan-level data on the page or in the repo.
- [ ] Links and citations work; cite Freddie Mac SFLLD and any other source used.
- [ ] Re-run the pipeline from a clean checkout.

---

## Suggested repo layout

```
hw4-relief/
  README.md                  # short project summary + how to run
  PROJECT_BRIEF.md
  PROJECT_PLAN.md
  docs/
    feasibility.md           # Phase 1 output
    data_dictionary.md
    sfl_file_layout/         # downloaded layout files
  data/
    raw/                     # NOT in git (Freddie Mac files)
    processed/               # NOT in git
  src/
    load_sfl.py
    build_cohort.py
    features.py
    models_risk.py
    models_uplift.py
    evaluate.py
  notebooks/
    01_feasibility.ipynb
    02_eda.ipynb
    03_risk_models.ipynb
    04_uplift_policy.ipynb
  figures/
  site/                      # webpage source
```

## Risk register

| Risk | Likelihood | Impact | Response |
|---|---|---|---|
| Too few treated or event rows in samples | Medium | High | Phase 1 gate; add vintages, full-volume files, 2020+ era, or Fannie data; fall back to prediction-only |
| Field names or layout differ from the user guide | Medium | Medium | Verify in Phase 1; adapt loader |
| Selection bias dominates effect estimates | High | Medium | Report as suggestive; show balance, overlap, sensitivity; present as the case for a randomized pilot |
| Era differences (post-2008 vs 2020+) make pooling invalid | Medium | Medium | Analyze separately before pooling |
| Complex models do not beat baseline | Medium | Low | Report honestly; baseline results are still a valid finding |
| Time runs short | Medium | High | Core path = Phases 0-4 + 6; Phase 5 extensions are optional |
| Data terms violated on the webpage | Low | High | Aggregates and charts only |

## Core path vs extras

**Must have:** Phases 0-4, the credibility table (balance and overlap at minimum), and the webpage.
**Nice to have:** fairness slices, sensitivity analysis, pilot power calculation, Fannie replication, income-shock module, LendingClub.

## Handoff notes for the coding session

- Start with **Phase 0, then Phase 1.** Do not build models until the feasibility counts are in.
- The Freddie Mac download is a manual, logged-in step; the first coding task is to write the loader against the downloaded layout file.
- Treat all field names in the brief as **expected, not confirmed.** Confirm them against the layout.
- Log every design decision (entry rule, outcome definition, recodes) in `docs/` as you go; the webpage will need them.
- Nothing in these documents is a finding yet.
