# Decisions log

Dated record of design choices, changes of direction, and things checked. Newest at the bottom.
Used for the webpage's method section and as a source for the reflection report.

| Date | Decision / event | Why | Status |
|---|---|---|---|
| 2026-12-07 | Use Freddie Mac SFLLD **Release 48** (Oct 28, 2026; data through 2026-06-30), not Release 47 as the brief says | Release 48 is the current release on the SFLLD page | To confirm on download |
| 2026-12-07 | Loader reads column layout from `docs/sfl_file_layout/schema.csv` built from the official File Layout; no positions hard-coded | Release 47 renamed and moved fields (e.g. servicer name moved to performance file), so older layouts are wrong | Done |
| 2026-12-07 | Schema built from `file_layout_july_2026.xlsx` + `file_headers_july_2026.zip`: origination 31 fields, performance 35. Checked against first rows of sample_2007 and sample_2019: field counts match | Official layout | Verified |
| 2026-12-07 | Codes kept as strings, not numbers: MSA, ZIP3, zero balance code, delinquency status, property valuation method | They are categories; numeric parsing would drop leading zeros ("01" vs "1") | Done |
| 2026-12-07 | Missing-value codes recoded to NaN: FICO/VantageScore 9999; DTI/LTV/CLTV/MI%/ELTV 999; units, property type, borrowers 99; first-time buyer, occupancy, channel, loan purpose 9; ZIP3 000; delinquency status XX; MI cancellation 7. **MI% = 0 kept (means no MI)** | User Guide Oct 2026 glossary; listed in `src/load_sfl.py::SENTINELS`; a test checks each rule names a real column | Verified against guide |
| 2026-12-07 | Read zips directly, no unzipping | Saves ~1.4 GB; raw files stay untouched | Done |
| 2026-12-07 | Downloaded: sample_2007, 2008, 2009, 2018, 2019 (Release 48), file layout, file headers. A CRT disclosure file (`fre_crt_us_202611.zip`) was downloaded by mistake first; not used | CRT files are one-month snapshots of STACR/ACIS reference pools, not loan histories | Done |
| 2026-12-07 | Loader fails fast if a file's field count doesn't match the schema; unparseable numbers become NaN with a logged warning | HW4 asks how code handles unexpected inputs | Tested on synthetic data |
| 2026-12-07 | No loan-level data in the repo; raw zips live outside it (`SFLLD_RAW_DIR`) | Freddie Mac terms restrict redistribution | Done (`.gitignore`) |
| 2026-12-07 | Feasibility vintages to download first: 2007, 2008, 2009 (post-2008 modification era) and 2018, 2019 (COVID forbearance/deferral era) | Loans active in each relief era | Proposed |

| 2026-12-07 | HW4 due Thu 2026-12-10. Scope cut: no Fannie, LendingClub, income-shock module or FEMA; ACS only if time | 3 days available vs ~6-9 days planned | Decided (Sian) |
| 2026-12-07 | Verified flag values: modification Y/P, deferral C/P, assistance plan F/R/T, zero balance 01/02/03/09/15/16/96. Deferral start = `C` | Scan of 2009 and 2019 samples | Verified |
| 2026-12-07 | Feasibility gate, 5 vintages: causal design as drafted fails (2008-13: 1.6% treated in 3-month window; 2020-22: 84% already in forbearance at entry, 7 serious events) | Counts | Superseded by 28-vintage run |
| 2026-12-07 | Feasibility gate, 28 vintages: **GO.** Core = default-risk prediction, all eras (~78k distressed loans). Secondary = relief effect on 2014-2019 entries (~2k treated / ~9.6k control). 2008-13 and 2020-22 descriptive only. See `feasibility.md` | Counts by era | Decided (Sian) |
| 2026-12-07 | Cohort: one row per loan at first 60+ dpd month; features from m ≤ 0 only (unit-tested); outcomes months 1-24. Definitions in `data_dictionary.md` | Target-trial style entry; leakage control | Done |
| 2026-12-07 | Relief analysis uses a **landmark at month 3**: loans still active and not in default at m = 3, outcome over months 4-24 | Avoids counting loans that default before relief could start as "untreated" (immortal-time bias) | Done |
| 2026-12-07 | "Recovered" for the relief analysis = 6 consecutive current months (`cure6_4_24`), excluding code 16 | Code 16 is mostly post-modification | Done |
| 2026-12-07 | Cohort built: 82,149 distressed loans (28 vintages). Exclusions checked on 2007: 291 defect (96), 343 terminated in the entry month, of which 333 paid off (01) that same month, so they have no decision point | Diagnosed in data | Done |
| 2026-12-07 | Dose-response (size of payment cut) dropped | Only ~130 modifications in the 0-3 month window in early counts; too few | Decided |
| 2026-12-07 | Splits by entry date: train < 2013, validation 2013-2016, test 2017-2024H1 (reported by sub-era). One row per loan, so no loan crosses splits | Out-of-time evaluation; HW requires held-out data | Proposed |

| 2026-12-07 | Moved from 5 to all 28 sample vintages (1999-2026), not the full dataset | Full dataset ~5-6 h processing per pass on this laptop; 5 vintages gave a gappy, composition-distorted history | Decided (Sian) |
| 2026-12-07 | Time-series charts weight each vintage by its true loan count (`docs/vintage_loan_counts.csv`, Clarity Standard Dataset summary, non-HARP view) | Samples are 50k loans per vintage regardless of vintage size | Done |
| 2026-12-07 | **Default outcome = zero balance 02, 03, 09 or 15, or 180+ days delinquent.** Code 02 added (foreclosure sale to third party). Code 15 counted as default | Status before exit: 02 66% 360+ dpd; 15 96% 360+ dpd (non-performing loan sales) | Decided (Sian), verified in data |
| 2026-12-07 | **180+ days late counts as default only in months with no assistance plan (forbearance / repayment / trial) active.** Zero-balance defaults unchanged. `m_dq180_any` keeps the plan-blind 180+ flag for sensitivity checks | Missed payments during forbearance accrue as delinquency by design; counting them made 2020-22 look like 48% default vs 0.6% strict | Decided (Sian), unit-tested |
| 2026-12-07 | **Code 16 = recovered** in the risk model. Not used as a recovery signal in the relief-effect analysis (use "current 6 consecutive months" instead) | 16: 82% current before exit, but 88% were previously modified, so it is partly a consequence of relief | Decided (Sian, with caveat) |
| 2026-12-07 | Code 96 (defect) excluded; 01 (paid off) a separate competing outcome | Not credit outcomes | Proposed |
| 2026-12-07 | First risk-model results were weak on 2017+ (ROC-AUC: rule 0.47, logistic 0.56, LightGBM 0.53). Diagnosis: among loans already 60+ days late, origination credit score and LTV barely rank risk (2008-13: higher scores defaulted more), and patterns learned on 1999-2016 shift in later eras. Within-era cross-validated AUC is 0.67-0.71 before 2020 | `docs/risk_results.md` first run; diagnostic script | Found (Claude), reported to Sian |
| 2026-12-07 | **Add economic context features**: state house-price change since origination (FHFA via FRED), mark-to-market LTV, 12-month house-price change, state unemployment rate and change (BLS LAUS), loan rate minus market 30-year rate. Publication lags: house prices 5 months after quarter start, unemployment 2 months, mortgage rate 1 month | Negative equity and local job loss are the main drivers of default missing from loan data; public domain, safe to commit | Decided (Sian), unit-tested |
| 2026-12-07 | **Rolling-origin evaluation is the main result**: each test era (2017-19, 2020-22, 2023+) is scored by models refit on entries up to 3 years before it (so all training outcomes were known). Fixed 1999-2016 design kept for comparison. Hyperparameters still tuned once on 2013-2016 | Mirrors how a servicer would retrain | Decided (Sian) |
| 2026-12-07 | Original rule-based score kept unchanged (it was fixed before results). A second non-AI rule using today's LTV (house prices) is reported alongside, labelled as added after seeing results. LightGBM without economic features is also reported, to show what the economic data add | Avoids tuning the baseline on the test set | Done |
| 2026-12-07 | Economic-data caveats accepted as they are: state-level (not ZIP/metro) house prices, origination date = first payment - 2 months, assumed publication lags, latest revised series. Our current LTV matches Freddie's own estimate (2017+): correlation 0.93, underwater agreement 99% | Not material to conclusions; borrower-level data not available | Decided (Sian) |
| 2026-12-07 | Site framing: two-fold goal from the proposal - fewer defaults, missed payments and collection costs; more customers back on track and retained. Outcomes shown: default, back on track (6 on-time months), paid off early (rough sign of leaving) | Replaces a cost-focused framing | Decided (Sian) |
| 2026-12-07 | First relief comparison (`src/relief_summary.py`): 2014-19 landmark sample, relief vs no-relief customers in the same risk band (quintile of a logistic risk score trained on entries up to 2011). Bootstrap 95% ranges in the summary notes. Association, not causal | Simple, explainable adjustment ahead of the full Phase 4 | Done |

## Open questions

- Can the repo include a synthetic stand-in dataset so graders can run the pipeline without registering? (HW4 asks for "evaluation data or test cases"; Freddie terms bar redistribution.) Ask TA.
