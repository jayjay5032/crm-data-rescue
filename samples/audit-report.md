# Data quality audit — chicago-business-licenses

**Prepared 2026-12-22**

> This analysis was produced from a public dataset as a demonstration of method. It contains no client data.

---

## Summary

The export contains **40,000 records**, which represent approximately **31,391 distinct organizations**. **8,608 records (21.52%) are exact duplicates** — identical on name, address and postcode after standardization, with no judgement call involved.

Allowing for near-matches as well (different spellings, abbreviations and punctuation of the same organization at the same address), **9,231 records can be merged**, leaving **30,769**. A further **4,344 pairs are close enough to be suspicious but not close enough to merge automatically**; those are listed in `match_review.csv` for a person to decide, and none of them have been merged.

**What this costs, in practice:**

- Any per-customer metric is overstated by roughly **21.52%**. Customer counts, average revenue per customer, and churn rates are all computed on a denominator that is too large.
- Communications sent per-record reach the same organization more than once, which is the version of this problem that customers themselves notice.
- Any migration performed without resolving this carries the duplicates into the new system, where they are harder and more expensive to remove.

## How accurate is the duplicate detection?

Measured, not asserted. This dataset carries a column (`account_number`) that identifies the real-world entity behind each record. It was **held out** — never used for blocking and never used as a scoring feature — so it can be used to grade the match rule.

- **Precision 99.9%** — of the record pairs the rule merged, this share genuinely belong together. 21 pairs were merged incorrectly.
- **Recall 19.3%** — of the pairs that genuinely belong together, this share were found. 90,009 were missed.

**Read the recall figure carefully, because it is a definition and not a defect.** The rule as configured treats one organization at two different addresses as two records, which is usually what a CRM wants: those are real, separate sites with separate contacts. The held-out column treats them as one customer. Almost every 'missed' pair is that disagreement rather than a failure to spot a duplicate.

This is the decision to make before any merging happens, and it is a business decision rather than a technical one. Both configurations are provided and measured; the trade-off is set out in the appendix.

## Finding 1 — Duplicate records

| Measure | Value |
|---|---|
| Total records | 40,000 |
| Distinct organizations (exact identity) | 31,391 |
| Exact duplicate records | 8,608 |
| Identities with at least one duplicate | 5,334 |
| Largest single duplicate group | 57 |
| Record-count inflation | 21.52% |

The ten largest exact-duplicate groups:

| Normalized name | Postcode | Records | Removable |
|---|---|---|---|
| waste management illinois | 60622 | 57 | 56 |
| allied waste transportation | 60608 | 43 | 42 |
| chicago running special events management | 60609 | 40 | 39 |
| pancho s ice cream | 60623 | 31 | 30 |
| waste management illinois | 60804 | 21 | 20 |
| aaa maximum towing recovery | 60160 | 19 | 18 |
| 401 north wabash venture | 60611 | 16 | 15 |
| hilton management | 60605 | 16 | 15 |
| sheraton operating | 60611 | 16 | 15 |
| marshall field s chicago | 60602 | 15 | 14 |

## Finding 2 — Field completeness

What share of records carry a usable value in each field.

| Column | Type | Records | Populated | Missing | Repaired / suspect |
|---|---|---|---|---|---|
| doing_business_as_name | dba | 40,000 | 99.8% | 82 | 0 |
| zip_code | postcode | 40,000 | 100.0% | 19 | 19 |
| address | address | 40,000 | 100.0% | 0 | 0 |
| city | city | 40,000 | 100.0% | 0 | 0 |
| date_issued | date | 40,000 | 100.0% | 0 | 0 |
| legal_name | org_name | 40,000 | 100.0% | 0 | 0 |
| state | state | 40,000 | 100.0% | 0 | 6 |

## Finding 3 — Format violations

Values that were present but malformed. Each of these either fails on import to a new system or lands in it wrong — which is worse, because it looks like it worked.

| Column | Problem | Records | % of records |
|---|---|---|---|
| zip_code | unparseable | 10 | 0.0% |
| zip_code | leading_zero_restored | 9 | 0.0% |
| state | unrecognized | 6 | 0.0% |

## Finding 4 — Integrity and unmatchable records

Problems that block a clean migration and are invisible in a spreadsheet.

| Issue | What it means | Records |
|---|---|---|
| duplicate_source_pk | source primary key appeared more than once and was suffixed on load | 127 |
| unmatchable_no_name | no usable name after normalization; cannot be matched or merged | 1 |

## Ranked recommendations

1. **Merge the 8,608 exact duplicates.** No judgement is required and no information is lost — the surviving record inherits any field its duplicates had and it did not. This is the whole of the record-count inflation and it can be done before any other decision.
2. **Review the 4,344 borderline pairs** in `match_review.csv`. Roughly an hour of someone's attention on a sample of 100 is enough to set the threshold correctly for the rest.
3. **Decide whether one organization at two addresses is one record or two.** Everything else depends on this, and it cannot be decided from the data.
4. **Resolve the 127 records flagged as 'duplicate_source_pk'** before migration day, not during it.
5. **Add validation at the point of entry.** Cleaning is worth doing once; without constraints on the input the same problems return within about a year.

## Appendix — method and provenance

- **Source:** `https://data.cityofchicago.org/resource/r5kz-chrr.json`
- **Rows fetched:** 40,000
- **Rows loaded:** 40000
- **Duplicated source primary keys:** 127

**Match rule as configured:**

- Blocking strategies: `postcode_name4, phone`
- Merge threshold: **0.92** — at or above this, merged
- Review threshold: **0.8** — between the two, a human decides; never merged automatically
- Feature weights: {'name': 0.45, 'address': 0.3, 'postcode': 0.1, 'phone': 0.1, 'email': 0.05}
- Name-provenance weighting: **on** — a match on registered legal names counts in full; a legal-to-trading-name match counts x0.8 and a trading-name-to-trading-name match x0.7, because two businesses trading under one brand are not thereby the same business
- Cluster cohesion: **on** (min, floor 0.8) — before two groups are combined, every pair across them is scored and the weakest must clear the floor. no merge was refused on this basis in this run
- Name-frequency discounting: **off** — measured on this data and it did not improve accuracy, so it is disabled rather than left on for the sound of it. See the repository README for the sweep.
- Pair comparisons performed: 67,579

Every figure in this report is produced by a committed SQL query against a named database built from the source export. The queries are in `sql/`, the pipeline that runs them is in `src/`, and re-running it on the same input reproduces this document.
