# Migration reconciliation — chicago-business-licenses

**Prepared 2026-12-22**  ·  Destination: `hubspot:company`

> This analysis was produced from a public dataset as a demonstration of method. It contains no client data.

## Verdict: **ALL CHECKS PASSED**

## The arithmetic

```
  rows in source file                    40,000
- rows with no primary key                    0
= rows loaded                            40,000
- records merged as duplicates            9,231
= rows in import file                    30,769
```

Every merged record is named in `clusters.csv` alongside the record it merged into, and every source row — including the merged ones — is preserved verbatim in `rollback.csv`. Nothing in this migration is irreversible.

## Checks

| Result | Check | Assertion | Compared |
|---|---|---|---|
| PASS | row_arithmetic | rows loaded - rows merged away = rows in import file | 30,769 vs 30,769 |
| PASS | no_record_lost | every loaded record is either in the import file or named as merged into a record that is | 40,000 vs 40,000 |
| PASS | rollback_completeness | the rollback file contains every loaded record | 40,000 vs 40,000 |
| PASS | survivors_unique | no record appears in the import file more than once | 30,769 vs 30,769 |

## Field coverage before and after

A merge must never reduce the number of populated values: the surviving record inherits any field its duplicates had and it did not. Coverage rising is the expected result, and 'values inherited' counts exactly how often that happened.

| Field | Populated before | Populated after | Coverage before | Coverage after | Values inherited | Conflicts |
|---|---|---|---|---|---|---|
| org_name | 40,000 | 30,769 | 100.0% | 100.0% | 0 | 9 |
| dba | 39,918 | 30,697 | 99.8% | 99.8% | 0 | 438 |
| address | 40,000 | 30,769 | 100.0% | 100.0% | 0 | 485 |
| city | 40,000 | 30,769 | 100.0% | 100.0% | 0 | 6 |
| state | 40,000 | 30,769 | 100.0% | 100.0% | 0 | 1 |
| postcode | 39,981 | 30,750 | 100.0% | 99.9% | 0 | 0 |
| date | 40,000 | 30,769 | 100.0% | 100.0% | 0 | 2,753 |

_'Conflicts' counts groups where a merged record held a different value from the survivor. The survivorship rule decided, and the losing value is still in `rollback.csv`. A high count here is worth a look before load._

## Destination caveats

- HubSpot deduplicates companies on domain and contacts on email. If those are empty the importer creates a new record every time, so a re-run after a partial failure duplicates everything it already loaded. Import once, verify, then reconcile.
- 'createdate' is settable on import but HubSpot ignores it on some plans and stamps the import time instead. Confirm on a 10-row test import before loading in full.
- The DBA/trading name and a company's email address have no native company property. They are mapped here to 'dba_name' and 'company_email', which must exist as custom properties, or they will be dropped silently on import.
- Country is not mapped: the source has no country column, and defaulting it to 'US' would be inventing data. Set it in HubSpot after load if every record is domestic.
- Import in batches of no more than 100,000 rows; larger files time out.

## Artifacts

- `hubspot_import.csv` — the file to load
- `field_mapping.csv` — every source column, its destination, and its transformation
- `clusters.csv` — every merge: what merged into what
- `merged_pairs.csv` — every merged pair with its score and per-feature breakdown
- `match_review.csv` — borderline pairs, not merged, awaiting a human decision
- `rejected_unions.csv` — merges refused because the resulting group was not cohesive, with the reason
- `field_provenance.csv` — for each destination value, which source record it came from
- `rollback.csv` — every source row verbatim, with its disposition
- `reconciliation.json` — these checks in machine-readable form
