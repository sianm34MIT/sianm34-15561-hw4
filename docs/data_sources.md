# External data sources: research notes (2026-12-07)

**Update 2026-12-07 (used):** state-level series were downloaded from FRED by `src/econ_data.py` into `data/external/`: FHFA all-transactions house price index by state (`{ST}STHPI`, quarterly; none for Puerto Rico), BLS LAUS unemployment rate by state (`{ST}UR`, monthly SA), and the Freddie Mac PMMS 30-year rate (`MORTGAGE30US`). Features and publication lags are in `src/econ_features.py`. Metro-level LAUS was not used (state level only).

Original desk research below. "UNVERIFIED" = not confirmed from the source.
SFLLD join keys available: MSA/Metropolitan Division code (5-digit), ZIP3, state, month. No county.

## BLS LAUS (local unemployment): recommended, with state fallback

- Bulk files: https://download.bls.gov/pub/time.series/la/
  - `la.data.60.Metro` (metro areas), `la.data.61.Division` (metropolitan divisions), `la.data.1.CurrentS` / `la.data.2.AllStatesU` (states SA / NSA); lookups `la.area`, `la.series`.
- Series ID (`la.txt`): `LA` + S/U + 15-char area code + 2-digit measure; measure `03` = unemployment rate.
- Area code: type prefix + state FIPS + 5-digit CBSA/division code + zeros, e.g. `MT0631080000000` (LA metro 31080), `DV0631084000000` (LA division 31084). Extract with `area_code[4:9]`.
- Freddie's "MSA or Metropolitan Division" code should match LAUS if we try metro (`MT`) then division (`DV`).
- **Vintage risk:** LAUS moved to 2020-based OMB delineations (Bulletin 23-01) in March 2025 and rebuilt history to 1990. Freddie codes may be older vintages (UNVERIFIED). Report the match rate; unmatched loans fall back to state unemployment.
- bls.gov may return 403 to scripts without a User-Agent (UNVERIFIED; reported by third-party packages). Use a generic project User-Agent.

## FEMA disaster declarations: optional / likely skip

- https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries (CSV: append `.csv`). Fields include state, county FIPS, incident begin/end, declaration date, incident type.
- Only a coarse state-month join is easy (no county in SFLLD). SFLLD already has a monthly "Delinquency Due to Disaster" flag from Jan 2014, covering the 2020+ era. Adds little for the effort.

## ACS median household income (fairness slices)

- `https://api.census.gov/data/{year}/acs/acs5?get=B19013_001E,B11001_001E&for=zip code tabulation area:*`
- A free Census API key appears to be required (keyless test returned "Missing Key").
- ZCTA to ZIP3: `zcta[:3]`, household-weighted mean of ZCTA medians (approximation; drop suppressed values like -666666666).
- Simpler fallback: state-level median income (ACS 1-year, `for=state:*`; UNVERIFIED).

## Recommendation (3-day deadline)

| Source | Effort | Join reliability | Do it? | Fallback |
|---|---|---|---|---|
| BLS LAUS metro | 2-3 h | Good, some vintage mismatches | Yes, if time after core models | State monthly unemployment (~1 h) |
| FEMA | 2-4 h | Coarse | Skip | SFLLD disaster flag (2014+) |
| ACS ZIP3 income | 2-3 h + key | Medium | Only if fairness slices kept | State median income, or FICO bands only |
