# Data dictionary: analysis table (`cohort.parquet`)

Built by `src/build_cohort.py` from Freddie Mac SFLLD Release 48 sample files, 1999-2026.
**One row per loan**, at its **entry month** (m = 0): the first month it is 60+ days delinquent.
Loan-level data: stored outside the repo (`$SFLLD_CACHE_DIR` or `<raw>/cache/`), never committed.

`m` = months since entry. Features use **only m ≤ 0**; outcomes use **m ≥ 1** (tested in `tests/test_build_cohort.py::test_no_leakage_post_entry_changes_do_not_move_features`).

## Identifiers and design

| Column | Meaning |
|---|---|
| `loan_id` | Freddie Mac loan identifier |
| `vintage` | Origination year (sample file) |
| `sample_weight` | Real loans represented by each sampled loan = vintage loan count / sampled loans (`docs/vintage_loan_counts.csv`) |
| `entry_period`, `entry_year` | Month (year) the loan first became 60+ days late |
| `era` | Entry era: 1999-2007, 2008-2013, 2014-2019, 2020-2022, 2023+ |

## Features at entry (m = 0) and before

| Column | Source / definition |
|---|---|
| `entry_dq` | Delinquency status at entry (months behind; 2 = 60-89 days) |
| `loan_age` | Months since origination (reset by modification) |
| `current_upb`, `interest_bearing_upb`, `deferred_upb` | Balances at entry (deferred = non-interest-bearing) |
| `current_rate`, `rate_change` | Note rate at entry; minus original rate |
| `remaining_months` | Months to maturity |
| `estimated_ltv` | Freddie Mac AVM-based LTV at entry (only from April 2017; 999 → missing) |
| `upb_paid_share` | 1 − current UPB / original UPB |
| `disaster_flag` | Delinquency due to disaster reported at entry (only from 2014) |
| `months_dq30_prior12`, `max_dq_prior12`, `months_observed_prior12` | Delinquency history in the 12 months before entry |
| `ever_dq30_before` | Ever 30+ days late before entry |
| `modified_before`, `deferred_before`, `plan_at_m_minus1`, `relief_prior` | Relief received before entry (plan running at m = −1; prior modification / deferral) |
| Origination fields | `classic_fico`, `orig_dti`, `orig_ltv`, `orig_cltv`, `orig_upb`, `orig_interest_rate`, `orig_loan_term`, `mi_pct`, `num_units`, `num_borrowers`, `occupancy_status`, `channel`, `property_type`, `loan_purpose`, `first_time_homebuyer`, `property_state`, `msa`, `postal_code` (ZIP3), `seller_name`, `super_conforming`, `harp_indicator`, `first_payment_date`. Missing-value codes recoded to NaN (`src/load_sfl.py::SENTINELS`) |

## Outcomes (months 1-24)

| Column | Definition |
|---|---|
| `m_default` | First month with zero balance 02/03/09/15 **or** 180+ days late (status ≥ 6) in a month with no assistance plan (F/R/T) active |
| `m_dq180_any` | First month 180+ days late, plan or not (sensitivity check) |
| `m_default_strict` | First month with zero balance 02/03/09/15 |
| `m_prepaid` | First month with zero balance 01 |
| `m_recovered` | First month with zero balance 16 **or** 6 consecutive current months |
| `m_cure6` | First month completing 6 consecutive current months (no code 16) |
| `m_exit`, `last_m` | First zero-balance month; last observed month |
| `default_24` | **Primary label.** Default within 24 months, before any prepayment |
| `default_strict_24` | Strict default within 24 months |
| `recovered_24` | Recovered before default or prepayment |
| `prepaid_24` | Paid off before default |
| `followup_complete` | 24 months observed, or the loan ended inside the window. **Models use only rows where this is True** |

## Relief analysis (treatment and landmark outcomes)

| Column | Definition |
|---|---|
| `treated` | A relief episode **starts** in months 0-3: modification flag Y, payment deferral C, or an assistance plan (F/R/T) switching on |
| `treated_mod`, `treated_deferral`, `treated_plan`, `treated_forbearance` | By type |
| `treat_month` | First start month (0-3) |
| `treat_plan_type` | First assistance plan started in months 0-3: F forbearance, R repayment, T trial (blank if none) |
| `active_at_landmark` | Still active and not in default at month 3 |
| `default_4_24`, `default_strict_4_24`, `cure6_4_24` | Outcomes over months 4-24 for loans active at the landmark |

## Exclusions

- Loans never 60+ days late.
- Loans already terminated (zero balance or REO acquisition) in the entry month.
- Loans with code 96 (underwriting/servicing defect) in months 0-24.
