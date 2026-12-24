# Credit default — data provenance

## Archived frame (lebanese-blonde sample, `--frame standin`)

| Field | Value |
|---|---|
| File | `data/credit_default.csv` |
| Rows | 801 (incl. header) = 800 data rows |
| SHA-256 | `ef4c290e21f37c4bb6aacd9462c1f024aec61b6bcf752b9f76090a6cf355342a` |
| Origin | `~/workspace/lebanese-blonde/src/data/dataset.csv` (unverified copy) |
| Status | Untracked (`.gitignore:50` — bare `*.csv`); no git history |

Recorded 2026-08-18 before the UCI frame was added. This file has no git history
and `git revert` cannot restore it — this hash is its only identity.

## UCI frame (active)

| Field | Value |
|---|---|
| File | `data/uci_default_of_credit_card_clients.csv` |
| Source | UCI Machine Learning Repository |
| SHA-256 | `45bcf4df62ff2e237a74eb155cabfb4bbbc171219a0637daef44fdad07503dd0` |
| URL | `https://archive.ics.uci.edu/static/public/350/data.csv` |
| License | CC BY 4.0 |
| Citation | Yeh, I-C. (2009). Default of credit card clients. DOI: `10.24432/C55S3H` |
| Rows | 30,001 (incl. header) = 30,000 data rows |
| Prevalence | 22.12% (6,636 / 30,000) — download-verified, not source-stated |
| After dropping duplicates | 29,965 rows, 6,630 positives (22.13%) |
| Label horizon | **One month** — cited from the UCI variables table (`default payment next month`), not from the prose description block |
| Target column | `Y` (renamed to `default` by the loader) |

### Known quirks (counted on the file above, 2026-12-17)

- `PAY_*`: undocumented codes -2 and 0. In `PAY_0`: 2,759 and 14,737, 58% of rows. 86.5% of rows
  have one in at least one `PAY_*` column
- No `PAY_1` column — sequence is PAY_0, PAY_2..PAY_6 (off-by-one trap)
- EDUCATION: codes 0, 5, 6 (345 rows) not in the data dictionary
- MARRIAGE: code 0 (54 rows) not in the data dictionary
- 35 duplicate rows when excluding `ID`
- Header: `ID, X1..X23, Y` (cryptic; real column names in the variables table)
