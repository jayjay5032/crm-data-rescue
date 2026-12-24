# crm-data-rescue

A reusable pipeline for auditing, de-duplicating, and migrating contact/company records
between systems — and for **proving** the migration was complete.

**This repository is a public-data demonstration. It contains no client data and no work
performed for any client.** The sample dataset is the City of Chicago's public Business Licenses
file, used because it is real, openly licensed, and genuinely messy in the same ways a neglected
CRM is.

## What it does

Given any CSV or JSON export of records-about-organizations-or-people, plus a small **source
profile** describing which columns mean what, it produces:

1. **A data quality audit** — field completeness, format violations, duplicate clusters, orphan
   and referential breaks, ranked by business consequence.
2. **A de-duplicated, normalized dataset** — with a documented, tunable match rule, a
   reviewable list of every pair it merged, and the unions it refused and why.
3. **A destination-ready import file** — HubSpot contact/company schema out of the box.
4. **A reconciliation report** — source counts and totals tied line-by-line to what was loaded,
   with every discrepancy explained rather than absorbed.
5. **A rollback file** — the pre-migration state, preserved.

Items 1 and 4 are delivered as Markdown, styled HTML, and print-ready PDF.

Items 1 and 4 are the point. Plenty of tools will clean a spreadsheet; the reconciliation report
is what lets someone tell their leadership that nothing went missing.

## Design constraints

- **Standard library only** in the core. No pandas, no install friction, runs on a locked-down
  laptop or a client's machine with a bare Python 3.10+. `openpyxl` is optional and only used for
  `.xlsx` output; CSV output needs nothing.
- **SQL does the analysis.** The audit findings are SQL files in `sql/`, run against a SQLite
  database built from the source data. They are readable, reviewable, and portable to Postgres or
  BigQuery with minimal change. Python does I/O, normalization, and orchestration.
- **No dataset-specific logic anywhere in `src/`.** Everything client-specific lives in a source
  profile in `config/`. Adding a client is writing one JSON file, not editing code. This is
  deliberate: the margin on the fifth engagement depends on it.
- **Every claim is reproducible.** Numbers in the report come from committed queries against a
  named input, not from a notebook someone ran once.

## Quick start

```bash
# 1. Fetch the public sample (~5 min, cached afterwards)
python -m src.pipeline fetch --profile config/chicago-business-licenses.json --limit 50000

# 2. Build the analysis database
python -m src.pipeline build --profile config/chicago-business-licenses.json

# 3. Audit it
python -m src.pipeline audit --profile config/chicago-business-licenses.json

# 4. De-duplicate (writes a reviewable pair list)
python -m src.pipeline dedupe --profile config/chicago-business-licenses.json

# 5. Produce the destination file, reconciliation report and rollback
python -m src.pipeline migrate --profile config/chicago-business-licenses.json --target hubspot

# Measure the match rule against a held-out ground-truth column
python -m src.pipeline score-truth --profile config/chicago-business-licenses.json --truth-column account_number

# Render the two client-facing documents
python -m src.pipeline report --profile config/chicago-business-licenses.json

# Export them as styled HTML and print-ready PDF
python -m src.pipeline pdf --profile config/chicago-business-licenses.json

# Or all of it
python -m src.pipeline all --profile config/chicago-business-licenses.json --limit 40000
```

Run the tests with `python -m unittest discover -s tests -t .` (139 tests, no dependencies).

Outputs land in `output/<profile-name>/`.

## Layout

| Path | Purpose |
|---|---|
| `src/fetch.py` | Cached download from a URL or Socrata endpoint; local files pass straight through |
| `src/schema.py` | Source profile loading and validation; maps client columns to canonical roles |
| `src/normalize.py` | Name, address, phone, email, state, postcode and date normalizers |
| `src/load_db.py` | Builds the SQLite analysis database: `raw`, `normalized`, `flags` |
| `src/dedupe.py` | Blocking, pair scoring, name-provenance and name-frequency weighting, cluster cohesion, survivorship |
| `src/audit.py` | Runs `sql/` findings, assembles structured results |
| `src/migrate.py` | Destination file, field mapping, rollback, and the reconciliation checks |
| `src/targets/hubspot.py` | HubSpot import schema mapping |
| `src/report.py` | Renders the audit and reconciliation reports to Markdown |
| `src/markdown.py` | Minimal Markdown-to-HTML converter for the subset the reports emit |
| `src/pdf.py` | Print stylesheet, standalone HTML, and headless-browser PDF export |
| `src/pipeline.py` | CLI |
| `sql/` | The audit and survivorship queries |
| `config/` | One source profile per client or dataset |
| `tests/` | Unit tests for the normalizers and the match rule |
| `bench/` | Synthetic test of the match rule on altered names |

## Results on the sample dataset

40,000 City of Chicago business licence records, fetched 2026-09-05. Full run: ~13 seconds
after download, on a laptop, single-threaded, no third-party packages.

**Every table below was re-measured against the current code on 2026-12-22** by re-running
each swept configuration end to end (`dedupe`, then `score-truth --truth-column
account_number`, one profile variant per row), rather than being carried forward from the run
that first produced it. That re-run followed a fix to `score-truth`, which had keyed the ground
truth on the source's own id column rather than on the resolved record id: each of the 127
repeated source keys counted as a missed pair that could never be found, and every real pair
involving a suffixed copy was left out. The fix moved precision and recall by at most 0.2
points and false merges by at most 187 on any swept row; no conclusion below changed.
An earlier revision (before 2026-09-08) had also quoted figures from the code state each feature
was developed in, which no longer reproduced from a clean checkout — for this repository the
defect that matters most.

| | |
|---|---|
| Records in | 40,000 |
| Distinct organizations (exact identity) | 31,391 |
| Exact duplicates | 8,608 (**21.5% record-count inflation**) |
| Largest duplicate group | 57 records |
| Duplicated source primary keys | 127 |
| Merged after fuzzy matching | 9,231 |
| Records out | 30,769 |
| Pairs held for human review, not merged | 4,344 |
| Unions refused by the cohesion check | 0 |
| Reconciliation checks | 4 / 4 passed |

31,391 + 8,608 = 39,999: 1 record has no usable name after normalization, so it is reported as
unmatchable and loaded unmerged.

### The match rule was measured, not asserted

The dataset carries `account_number`, the city's own key for the real business behind each
licence. It is mapped as `passthrough` — carried through the migration, never used for
blocking, never used as a scoring feature — so it is genuine held-out ground truth. The
pipeline refuses to score against a column mapped as anything else, because scoring against
a feature the matcher could use would be circular.

| Policy | Precision | Recall | F1 | False merges | Missed pairs |
|---|---|---|---|---|---|
| **Location-level** (`chicago-business-licenses.json`) | **99.9%** | 19.3% | 0.32 | 21 | 90,009 |
| **Company-level** (`chicago-business-licenses-company.json`) | 99.5% | **100.0%** | **0.997** | 563 | 0 |

_Both rows are with cluster cohesion and name-provenance weighting on; the before/after for
each is below._

**These scores do not measure fuzzy matching.** The city writes the same legal name, letter for
letter, on every licence of an account: 0 accounts here have two spellings. So one line of SQL,
`GROUP BY legal_name`, scores 99.7% precision and 100% recall with 335 false merges, which is
better than the company-level row above. What the table does show is what trading-name matches
cost, and how far the two definitions of "duplicate" are apart.

To see what the rule does when names differ, `python bench/name_variation.py` adds one altered
twin to each of 6,000 records and counts what happens to the pair:

| How the twin's name was altered | Location: merged | Location: sent to review | Location: missed | Company: merged | Company: missed |
|---|---|---|---|---|---|
| Case and punctuation | 99% | 0% | 1% | 100% | 0% |
| Legal suffix added or dropped | 99% | 0% | 1% | 100% | 0% |
| Two letters swapped | 4% | 38% | 58% | 3% | 97% |
| One letter missing | 10% | 51% | 39% | 9% | 91% |
| Words in another order | 11% | 0% | 89% | 12% | 88% |
| One word missing | 14% | 45% | 41% | 13% | 87% |

Formatting and suffix differences are handled. **Typos, reordered words and missing words mostly
are not**, because blocking needs the same name key (company) or the same postcode and first four
letters (location) before two records are compared at all. The alterations are synthetic, so this
shows which kinds of variation are caught, not how common each is in a real CRM. The company-level
profile sent none of these pairs to review.

**The gap between those two rows is the finding, not a defect.** They differ only in what
"duplicate" is taken to mean:

- 100% of true duplicate pairs share the same normalized name key, because their raw legal
  names are already identical.
- But **73% of them sit at different postcodes**, because they are one company operating at
  many sites (McDonald's site 1 and site 34; ABM Industry Groups sites 176 and 314).

The location-level rule treats those as separate records, which is usually what a CRM wants —
they are real sites with real separate contacts. The company-level rule treats them as one,
which is usually what finance or account management wants. Choosing between them is a
business decision that cannot be made from the data, and running a migration without making
it explicitly is how a client ends up with an outcome nobody chose.

Before name-provenance weighting, the company-level configuration's pair threshold did no
work — every pair surviving its `name_key` blocking scored above it, so blocking *was* the
rule. It now does: 188 pairs land in the review band, and 19,860 records form 6,030 clusters,
merging 13,830 records away.

### Known limitations

- **The sample has no phone or email columns**, so those normalizers and their contribution
  to scoring are exercised by unit tests rather than by this dataset.
- **Blocks over 400 records are skipped and reported**, not compared. On this data that
  affects no blocks under the default profile.
- **Address matching is string-based, not geocoded.** "100 N Main St" and "100 North Main
  Street, Floor 2" converge; "100 N Main St" and a PO box for the same site do not. Geocoding
  is a per-client add-on, not pretended at here.
- **Name-frequency weighting is implemented but off by default** — see below for why.
- **Cluster cohesion is on but currently refuses nothing** — see below. Once name-provenance
  weighting stopped the bad pairs from scoring highly in the first place, there was no
  chaining left for it to catch. Kept as a guardrail; it costs nothing when it is not firing.
- **The residual 563 false merges are pairs sharing a registered legal name across different
  accounts.** Distinguishing those needs a signal this data does not contain.

### Name-provenance weighting: a trading-name match is not a legal-name match

`best_name_match` compares both records' legal and trading names and takes the best pair.
Untuned, that treats *"their trading names are identical"* as exactly as strong as *"their
registered legal names are identical"*. Franchises are the obvious counter-example: two
unrelated companies both trading as one brand share a trading name and nothing else.

```json
"name_provenance": { "enabled": true, "legal_to_legal": 1.0,
                     "legal_to_dba": 0.80, "dba_to_dba": 0.70 }
```

Applied to the name **score**, not its weight — deliberately the opposite choice from
name-frequency discounting. A common name is *uninformative*, so there the right move is to
hand influence to the other fields. A trading-name match is *informative but weaker*, so here
the right move is to discount the evidence itself and let it fall short of the threshold.

The ordering matters and is easy to get wrong: the code takes the **best adjusted score, not
the adjusted best score**. Discounting after choosing the winner would let a perfect
trading-name match win and then be marked down; discounting first lets a merely good
legal-name match take it, which is correct. Both directions are pinned by tests.

Swept against held-out ground truth on the company-level policy:

| legal-legal | legal-dba | dba-dba | precision | recall | F1 | false merges |
|---|---|---|---|---|---|---|
| 1.0 | 1.0 | 1.0 (off) | 82.8% | 99.4% | 0.904 | 22,955 |
| 1.0 | 0.95 | 0.90 | 98.8% | 100.0% | 0.994 | 1,374 |
| 1.0 | 0.90 | 0.85 | 99.4% | 100.0% | 0.997 | 624 |
| 1.0 | **0.80** | **0.70** | **99.5%** | **100.0%** | **0.997** | **563** |
| 1.0 | 0.60 | 0.50 | 99.5% | 100.0% | 0.997 | 563 |

**This is the single largest accuracy change in the pipeline**: F1 0.904 → 0.997, false merges
22,955 → 563, and recall went *up* rather than trading off. On the location-level policy,
precision 99.2% → **99.9%** and false merges 175 → **21**, recall unchanged. Everything at or
below 0.80/0.70 measures identically, so the defaults sit at the start of a plateau.

The 563 residual is the floor identified earlier: pairs sharing a *registered legal name*
across different accounts. Separating those needs a signal this dataset does not contain.

#### It also made cluster cohesion redundant here

With the bad pairs no longer scoring above the merge threshold, no chaining forms, and the
cohesion check now refuses **0** unions on both policies — down from 1,929 and 17. Worth
stating plainly: fixing the root cause in scoring removed the need for the downstream guard.
Cohesion is kept on because it costs nothing when it is not firing and it is a real guardrail
on client data where provenance weighting is not enough. On this data it is now a safety net
rather than a working constraint.

### Name-frequency weighting: built, measured, and left off

A name shared by hundreds of records is weaker evidence of identity than one held by two.
`NameFrequencyIndex` implements inverse-frequency discounting: it scales down the *weight*
of the name feature as the name gets more common, so influence shifts onto address,
postcode, phone and email rather than every score simply sinking. Configured per profile:

```json
"name_frequency": { "enabled": false, "min_records_to_discount": 3, "floor": 0.25 }
```

**It does not help on this dataset, and the setting ships disabled.** Swept against the
held-out ground truth on the company-level policy, with cluster cohesion and name-provenance
weighting both off so the frequency discount is the only variable:

| enabled | min_records | floor | precision | recall | F1 | false merges |
|---|---|---|---|---|---|---|
| off | — | — | 75.9% | 100.0% | **0.863** | 35,310 |
| on | 3 | 0.25 | **78.3%** | 46.4% | 0.583 | 14,327 |
| on | 10 | 0.25 | 72.0% | 73.0% | 0.725 | 31,611 |
| on | 25 | 0.25 | 74.8% | 93.7% | 0.832 | 35,199 |
| on | 50 | 0.25 | 75.9% | 100.0% | 0.863 | 35,310 |
| on | 3 | 0.80 | 75.8% | 92.8% | 0.834 | 33,031 |

No setting improves F1; the best rows are the ones where the discount is effectively inert.
At the aggressive setting it removes 21,000 false merges and 60,000 true ones.

**Why**, from the diagnostic: precision of merging on a shared name, bucketed by how many
records share that name — 2–4 records **98.8%**, 5–9 **98.2%**, 10–24 **98.0%**, 25–99
**99.9%**, 100+ **100.0%**. Frequency does not predict error here; if anything it is
inversely related, because a common name in this data means a large legitimate operator
(Waste Management, 57 records at one postcode) rather than a generic name shared by
unrelated businesses.

The feature is still worth having, and worth having *off*: client CRMs full of "Express Inc"
and "ABC Cleaning" are the case it was built for. The rule is to enable it, measure with
`score-truth` or `score-review`, and keep it only if the numbers move. Shipping it on by
default would have made the demo worse while sounding more sophisticated.

### Cluster cohesion: constraining the cluster, not just the pair

Union-find takes the transitive closure of accepted pairs — merge A–B and B–C and you have
also merged A–C, which was never scored. A single record whose trading name matches one
group and whose legal name matches another will pull both into one cluster.

`CohesionGuard` scores **every cross-cluster pair** before allowing a union; the weakest
(`mode: "min"`) or the average (`mode: "mean"`) must clear `floor`, which defaults to the
profile's `review_threshold`. Refused unions are written to `rejected_unions.csv` with their
reason and measured cohesion — a useful artifact in its own right, being the list of merges
that would have been wrong.

```json
"cohesion": { "enabled": true, "mode": "min", "floor": null,
              "max_cluster_size": 0, "max_cross_pairs": 40000 }
```

Swept against held-out ground truth on the company-level policy **with name-provenance
weighting off**, as it was when this check was built — with provenance on, this check now
refuses nothing (see above):

| mode | floor | unions refused | precision | recall | F1 | false merges |
|---|---|---|---|---|---|---|
| off | — | 0 | 75.9% | 100.0% | 0.863 | 35,310 |
| min | 0.75 | 1,929 | 82.8% | 99.4% | **0.904** | 22,955 |
| min | 0.80 | 1,965 | **82.9%** | 99.4% | **0.904** | 22,904 |
| min | 0.90 | 1,965 | **82.9%** | 99.4% | **0.904** | 22,904 |
| min | 0.93 | 104,263 | 96.6% | 27.3% | 0.425 | 1,061 |
| mean | 0.85 | 1,646 | 82.8% | 99.6% | **0.904** | 23,066 |

Floors from 0.70 to 0.90 are a **plateau**, not a tuned knife-edge — the setting is robust.
0.93 collapses because of that profile's weights (name 0.90, address 0.05, postcode 0.05):
two records with the same name at a different postcode score 0.90 + 0.05 × address similarity,
which is at most 0.95. A minimum floor of 0.93 rejects every such pair whose addresses are
less than 60% similar, and different sites of one company are exactly those pairs. On the
location-level policy the effect is smaller but free: precision 99.0% → **99.2%**, false merges 217 → **175**, recall unchanged.

Cost: 8,208 extra pair comparisons on 40,000 records, because pairs already scored during
blocking are memoized and reused. Run time is unchanged at ~13 seconds.

#### A worked example from `rejected_unions.csv`

Three real records at 1106 W Lawrence Ave, Chicago:

| record | legal name | trading name |
|---|---|---|
| `3095568` | viva entertainment network | **viva jv** |
| `3100194` | viva jv | viva jv |
| `3090556` | viva entertainment network | viva entertainment network |

`3095568` scores **1.0** against each of the other two, because it carries both names. But
`3100194` vs `3090556` — the pair the merge would silently create — scores **0.61**. Without
the cohesion check all three collapse into one cluster on the strength of a pair nobody
scored. With it, the union is refused at cohesion 0.614 and written out with its reason.

Whether these are one business is genuinely arguable: same address, and the bridging record
does declare the trading name. That is the point. It is a judgement call, so it goes to a
person with a `decision` column rather than being decided silently in either direction.

**A correction to an earlier version of this file**, which claimed roughly 34,000 of the
35,123 false merges (35,310 as re-measured) came from chaining. That was wrong, and the error
is worth recording.
The 99.5%-precision baseline was computed over records sharing a **`name_key`**, but blocking
puts a record in a block for **each** of its name keys, primary *and* trading name. Measured
the way blocking actually works:

| grouping | pairs | true | false | precision |
|---|---|---|---|---|
| `name_key` only (the earlier, wrong baseline) | 112,062 | 111,499 | 563 | 99.5% |
| `name_key` **or** `name_key_alt` (what blocking does) | 135,730 | 111,499 | **24,231** | 82.1% |

So the accounting is: **~11,000** false merges came from chaining, not 34,000, and cohesion
(floor 0.75) removed **12,355** — essentially all of the chaining. The **~22,960 that remain
are directly scored pairs**, not closure artifacts: two records that genuinely share a trading
name but are different businesses.

(The table counts record pairs by grouping alone, with no scoring, so name-provenance weighting
does not enter it. The 563 false pairs in its first row are the shipped residual.)

That pointed at the next fix, which is a different one: `best_name_match` treated a trading-name
match as equal evidence to a legal-name match. Weighting it lower is the name-provenance setting
described above, and it is on in both shipped profiles.

## The match rule

De-duplication is the part that can silently destroy data, so the rule is explicit, configurable
per profile, and auditable:

1. **Blocking** — records are only compared within a block (default: normalized postcode + first
   four characters of the normalized primary name). This keeps the comparison count linear-ish
   instead of quadratic.
2. **Scoring** — a weighted blend of token-set similarity on the name, sequence similarity on the
   street address, and exact agreement on postcode, phone, and email. Weights live in the profile.
3. **Clustering** — pairs at or above the merge threshold are unioned into clusters. Pairs in the
   review band (between the review and merge thresholds) are **never merged automatically**; they
   are written to `match_review.csv` for a human.
4. **Survivorship** — the surviving record is chosen by field completeness, then by most recent
   date, then by lowest source id. The rule is recorded in the output, and every merged field
   value keeps its source record id.

`python -m src.pipeline score-review --profile ... --labels reviewed.csv` computes precision and
recall of the rule against a hand-labelled sample, so the report can state an error rate that was
measured rather than asserted.

## PDF export

`python -m src.pipeline pdf --profile <profile>` turns both Markdown reports into a styled
standalone HTML file and a print-ready PDF. The PDF is what gets attached to an email, so it
has to look like something worth paying for.

That ruled out the two obvious routes. A hand-rolled PDF writer produces typewriter output,
and `reportlab` or `weasyprint` would break the one hard constraint in this repository — the
core runs on a bare Python with nothing installed, because that is the machine a client's
data is allowed to sit on. So instead:

1. `src/markdown.py` converts the report to HTML. About 200 lines, standard library only,
   covering exactly the subset `report.py` emits. It is a closed set, because the same
   repository generates the input, so it is tested against the real documents rather than
   against a spec. Numeric table columns are detected and right-aligned, header included.
2. `src/pdf.py` wraps it in a print stylesheet — Letter, repeating table headers across page
   breaks, no orphaned headings, no rows split down the middle — and drives a headless
   Chrome, Chromium or Edge to print it.

The browser is auto-detected across Windows, macOS and Linux; `--browser` overrides the path
and `--html-only` skips printing. **If no browser is found the HTML is still written** and
the message says what to install. Printing runs in a throwaway profile directory, because
otherwise the command can silently attach to a browser the user already has open and produce
nothing.

Two escaping rules in the converter are worth knowing about, since both produced visible
defects before they were fixed: markup inside a code span is left literal, and underscore
emphasis requires word boundaries on both sides — without that, every `source_id` and
`name_key_alt` in these reports turns into mangled italics. Both directions are tested.

Outputs are written to `output/<profile>/` alongside the Markdown, and are gitignored: they
are generated artifacts, so regenerate rather than commit them.

`src/pdf.py` also runs standalone on any Markdown file, so collateral gets the same
typography as the deliverables instead of needing a second renderer:

```bash
python -m src.pdf some-page.md --compact --footer="" --stop-at "## INTERNAL"
```

`--compact` switches to a single-sheet layout, `--footer` overrides or drops the provenance
footer (which belongs on a deliverable, not on marketing collateral), and `--stop-at`
truncates at a marker so an internal section can live in the same file without reaching a
reader. It prints the page count, which is how "one-pager" gets verified rather than
assumed.

## Licence and data

Code: see `LICENSE`. The Chicago Business Licenses dataset is published by the City of Chicago
under its Open Data terms; it is downloaded at runtime and **not committed to this repository**.
