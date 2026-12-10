# Who Does Payment Relief Actually Help?

15.561 (Fall 2026) HW4: AI-assisted machine learning project.

Prepared for JPMorgan Chase leadership as evidence for the Adaptive Installment Credit proposal, which would use machine learning to offer each card installment customer who falls behind the relief most likely to keep them repaying. There is no public data on card relief, so the proposal's two claims are tested on 28 years of public US mortgage data:

1. Among borrowers who fall seriously behind (60+ days late), does payment relief (forbearance, repayment plan, trial plan to modification) reduce later default, and does the benefit vary across borrowers?
2. Can a machine-learning model, using only what is known on the day a customer falls behind, rank who is most likely to default and so who relief will help most, better than a simple lender rule?

**Webpage:** https://sianm34mit.github.io/sianm34-15561-hw4/

Independent MIT student project; not produced by, endorsed by or affiliated with JPMorgan Chase.

> **Status:** risk models, relief effects, credibility checks (placebo, E-values, stability, fairness slices), implications and pilot sizing are done.

- Project brief: [`PROJECT_BRIEF.md`](PROJECT_BRIEF.md)
- Plan and phases: [`PROJECT_PLAN.md`](PROJECT_PLAN.md)
- Design decisions log: [`docs/decisions.md`](docs/decisions.md)
- AI dialogue transcript (Claude Code, 7-10 Dec 2026): [`docs/ai_transcript.md`](docs/ai_transcript.md)

## Data

Core data is the **Freddie Mac Single-Family Loan-Level Dataset (SFLLD)**, sample files (`sample_YYYY.zip`, 50,000 loans per vintage).
Source: https://www.freddiemac.com/research/datasets/sf-loanlevel-dataset

Freddie Mac's terms restrict redistribution, so **this repo contains no loan-level data.** You need to download the files yourself:

1. Register (free) on Clarity Data Intelligence and accept the terms.
2. From the SFLLD Data Download page, download the sample files `sample_1999.zip` to `sample_2026.zip` (Standard Dataset, Release 48).
3. Put the zips in one folder (anywhere; outside OneDrive is best because the files are large) and set:

   ```powershell
   $env:SFLLD_RAW_DIR = "C:\path\to\sfllld"
   ```

   If `SFLLD_RAW_DIR` is not set, the code looks in `data/raw/`. Parquet caches (including the analysis table `cohort.parquet`) go to `$env:SFLLD_CACHE_DIR`, or `<raw dir>\cache` if that is not set. Keep both outside the repo: loan-level data must never be committed (`.gitignore` blocks zips and Parquet files).

No download? See "Run without Freddie Mac data" below.

## Setup

Python 3.12.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Reproduce

```powershell
$env:PYTHONPATH = "src"
pytest                                            # unit tests (synthetic data; no download needed)
python src/cache_parquet.py (1999..2026)          # convert sample zips to Parquet (~8 min)
python src/feasibility.py (1999..2026)            # Phase 1 counts -> docs/feasibility_counts.csv
python src/timeseries.py (1999..2026)             # figures/timeseries_relief.png
python src/build_cohort.py (1999..2026)           # analysis table -> <cache>/cohort.parquet
python src/eda.py                                 # figures/eda_overview.png, docs/eda_summary.md
python src/econ_data.py                           # public FRED series -> data/external/ (already committed)
python src/models_risk.py                         # risk models -> docs/risk_results.md, risk_metrics.csv, figures/risk_models.png
python src/relief_summary.py                      # first relief comparison -> docs/relief_summary.md/.csv
python src/relief_effects.py                      # Phase 4 relief effects -> docs/relief_effects.md/.csv, figures/relief_effects.png (several minutes)
python src/relief_checks.py                       # placebo, E-values, stability, fairness slices -> docs/relief_checks.md/.csv
python src/pilot_power.py                         # pilot sizing -> docs/pilot_power.md/.csv (no data needed)
python src/site_facts.py                          # context figures quoted on the webpage -> docs/site_facts.md
python scripts/build_site.py --serve 8765         # build the webpage into _site/ and preview it at http://localhost:8765
```

Steps run in this order: each reads the outputs of the ones before it. Random seeds are fixed, so a rerun gives the same numbers. The webpage is deployed from `site/` and `figures/` by the GitHub Actions workflow in `.github/workflows/pages.yml` on every push to `main`.

### Where each result on the webpage comes from

| Webpage section | Figure or numbers | Produced by | Output file |
|---|---|---|---|
| Summary: riskiest fifth bars, relief findings | Defaults and back on track, with vs without relief | `src/relief_summary.py`, `src/relief_effects.py` | `docs/relief_summary.md`, `docs/relief_effects.md` |
| Summary: model accuracy bars | Share of defaults reached in the riskiest 20% (2017-2019) | `src/models_risk.py` | `docs/risk_results.md`, `docs/risk_metrics.csv` |
| 3 Data | Loan, loan-month and distressed-loan counts | `src/feasibility.py`, `src/build_cohort.py`, `src/eda.py` | `docs/feasibility_counts.csv`, `docs/eda_summary.md` |
| 4 What the data show | Distress, relief and serious credit events by month | `src/timeseries.py` | `figures/timeseries_relief.png`, `docs/timeseries_monthly.csv` |
| 4 Chart notes | 2017 hurricane share of new late loans | one-off check of `cohort.parquet` by state and month (described in `docs/decisions.md`) | n/a |
| 5 Results: risk models | ROC-AUC by era, defaults caught, calibration, importance | `src/models_risk.py` | `figures/risk_models.png`, `docs/risk_results.md` |
| 5 Results: relief | Overlap, effect estimates, who benefits, targeting | `src/relief_effects.py` | `figures/relief_effects.png`, `docs/relief_effects.md` |
| 5 Results: three checks; 8 Limits; 10 pilot fairness note | Placebo, E-values, stability by period and loan age, fairness slices | `src/relief_checks.py` | `docs/relief_checks.md`, `docs/relief_checks.csv` |
| 5 Results: underwater KPI, post-2020 foreclosure share | Default rate underwater vs not; strict vs broad default, 2017+ | `src/site_facts.py` | `docs/site_facts.md` |
| 10 Implications | Pilot sizing table; targeting and effect figures from Results | `src/pilot_power.py`, `src/relief_effects.py` | `docs/pilot_power.md`, `docs/relief_effects.md` |
| 6 Study design, 7 Models | Definitions and model choices | `src/build_cohort.py`, `src/models_risk.py`, `src/relief_effects.py` | `docs/data_dictionary.md`, `docs/decisions.md` |

### Code map

| File | What it does |
|---|---|
| `src/load_sfl.py` | Read the raw Freddie Mac files, apply the official layout, recode missing-value codes, validate |
| `src/cache_parquet.py` | Convert each `sample_YYYY.zip` to Parquet for fast reruns |
| `src/feasibility.py` | Count distressed loans and relief events by era (go / no-go check) |
| `src/timeseries.py` | Monthly distress, relief and credit-event chart |
| `src/build_cohort.py` | One row per loan at first 60+ days late: features (known at that date), relief in months 0-3, outcomes over months 1-24 |
| `src/econ_data.py`, `src/econ_features.py` | Download public FRED series; add house-price, unemployment and rate features with publication lags |
| `src/eda.py` | Cohort summary tables and overview chart |
| `src/models_risk.py` | Rule-based baselines, logistic regression and LightGBM risk models, out-of-time evaluation |
| `src/relief_summary.py` | First relief comparison within risk bands, with bootstrap ranges |
| `src/relief_effects.py` | Propensity, doubly robust effects, balance, T-/X-learner and causal forest, targeting curves |
| `src/relief_checks.py` | Credibility checks: placebo outcome, E-values, stability by period and vintage, fairness slices of a riskiest-first policy |
| `src/pilot_power.py` | Accounts per arm for a randomized relief pilot (two-proportion test) |
| `src/site_facts.py` | Context figures quoted on the webpage (underwater default rate, foreclosure share after 2017) |
| `scripts/make_synthetic.py` | Made-up data in the Freddie Mac layout with planted effects |
| `scripts/build_site.py` | Assemble and preview the webpage |
| `tests/` | Unit tests: loader, cohort rules, no look-ahead, features, models, estimators (checked against simulated data with a known effect), synthetic data |

Every function has a docstring giving its inputs and outputs.

### Run without Freddie Mac data (synthetic test data)

`scripts/make_synthetic.py` writes made-up `sample_YYYY.zip` files in the exact Freddie Mac layout, drawn from random distributions (no real loan data), with known relationships planted on purpose (higher LTV, lower FICO and falling state house prices raise default; relief, given more often to riskier borrowers, cuts default, more for high-risk loans; details in the script's docstring). Use a **separate clone** of the repo: the steps below overwrite `docs/` and `figures/` outputs in that clone, and the numbers will differ from the real results (they say nothing about real mortgages).

```powershell
$env:PYTHONPATH = "src"
$env:SFLLD_RAW_DIR = "C:\temp\synth_raw"       # any empty folder outside the repo
$env:SFLLD_CACHE_DIR = "C:\temp\synth_cache"
python scripts/make_synthetic.py --out $env:SFLLD_RAW_DIR   # 2003-2024, 2,000 loans/year (~1 min)
python src/cache_parquet.py (2003..2024)
python src/build_cohort.py (2003..2024)
python src/eda.py
python src/models_risk.py
python src/relief_summary.py
python src/relief_effects.py                  # Phase 4 effects (several minutes)
```

The whole run takes about 10 minutes. Options: `--years`, `--loans`, `--seed`. Keep the default 2,000 loans a year for the full pipeline: much smaller samples (e.g. `--loans 300`) are fine for quick checks but leave the risk-model test eras too small and `models_risk.py` stops.

On Windows ARM64, use an x64 build of Python 3.12 (statsmodels and econml have no ARM64 wheels).

Economic context (state house prices, state unemployment, 30-year mortgage rate) comes from public FRED series, saved in `data/external/` so the analysis does not depend on FRED staying online.

## Repo layout

```
docs/        decisions log, feasibility notes, data dictionary, file layout
src/         pipeline code (loader, cohort build, features, models, evaluation)
scripts/     synthetic data generator, site builder
tests/       unit tests on synthetic data
figures/     exported figures for the webpage
site/        webpage source
data/        external/ (public FRED series, committed); raw/ and processed/ (not in git)
```
