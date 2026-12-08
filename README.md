# Who Does Payment Relief Actually Help?

15.561 (Fall 2026) HW4: AI-assisted machine learning project.

Among mortgage borrowers who fall seriously behind, does payment relief (modification, deferral, forbearance) reduce later serious default, and does the benefit vary across borrowers? Does a learned "who gets relief" policy beat simple rules?

> **Status:** Phases 0-1 done (setup, feasibility: see `docs/feasibility.md`); Phase 2 (cohort build) in progress. No model results yet.

- Project brief: [`PROJECT_BRIEF.md`](PROJECT_BRIEF.md)
- Plan and phases: [`PROJECT_PLAN.md`](PROJECT_PLAN.md)
- Design decisions log: [`docs/decisions.md`](docs/decisions.md)

## Data

Core data is the **Freddie Mac Single-Family Loan-Level Dataset (SFLLD)**, sample files (`sample_YYYY.zip`, 50,000 loans per vintage).
Source: https://www.freddiemac.com/research/datasets/sf-loanlevel-dataset

Freddie Mac's terms restrict redistribution, so **this repo contains no loan-level data.** You need to download the files yourself:

1. Register (free) on Clarity Data Intelligence and accept the terms.
2. From the SFLLD Data Download page, download the `sample_YYYY.zip` files listed in `docs/decisions.md`.
3. Put the zips in one folder (anywhere; outside OneDrive is best because the files are large) and set:

   ```powershell
   $env:SFLLD_RAW_DIR = "C:\path\to\sfllld"
   ```

   If `SFLLD_RAW_DIR` is not set, the code looks in `data/raw/`.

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
python src/models_risk.py                         # risk models -> docs/risk_results.md, figures/risk_models.png
```

On Windows ARM64, use an x64 build of Python 3.12 (statsmodels and econml have no ARM64 wheels).

Economic context (state house prices, state unemployment, 30-year mortgage rate) comes from public FRED series, saved in `data/external/` so the analysis does not depend on FRED staying online.

## Repo layout

```
docs/        decisions log, feasibility notes, data dictionary, file layout
src/         pipeline code (loader, cohort build, features, models, evaluation)
tests/       unit tests on synthetic data
notebooks/   exploration and figures
figures/     exported figures for the webpage
site/        webpage source
data/        raw/ and processed/ (not in git)
```
