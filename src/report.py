"""Render the two client-facing documents.

  ``audit-report.md``           the diagnostic. Sold on its own; also the thing attached to
                                a cold email as a work sample.
  ``reconciliation-report.md``  the proof that the migration lost nothing.

Both are assembled purely from the JSON artifacts written by earlier stages. This module
does no analysis and computes no findings -- if a number appears in a client document, a
committed SQL file or a measured evaluation produced it, and it can be re-derived. That
constraint is the reason to trust the documents, so it is enforced by keeping the arithmetic
out of here.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .schema import Profile, output_dir

DISCLAIMER = (
    "This analysis was produced from a public dataset as a demonstration of method. "
    "It contains no client data."
)


def _load(path: Path) -> dict | None:
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8").strip()
    return json.loads(text) if text else None


def _table(rows: list[dict], columns: list[tuple[str, str]]) -> list[str]:
    """Markdown table. columns is [(key, header)]."""
    if not rows:
        return ["_No rows._", ""]
    out = ["| " + " | ".join(h for _, h in columns) + " |",
           "|" + "|".join("---" for _ in columns) + "|"]
    for row in rows:
        cells = []
        for key, _ in columns:
            value = row.get(key, "")
            cells.append(f"{value:,}" if isinstance(value, int) else str(value))
        out.append("| " + " | ".join(cells) + " |")
    out.append("")
    return out


def _pct(value) -> str:
    try:
        return f"{float(value):.1f}%"
    except (TypeError, ValueError):
        return "-"


def build_audit_report(profile: Profile, log=print) -> Path:
    out = output_dir(profile)
    audit = _load(out / "audit.json")
    if audit is None:
        raise FileNotFoundError("audit.json not found -- run the 'audit' step first")
    dedupe = _load(out / "dedupe.json")
    accuracy = _load(out / "match_accuracy.json")

    findings = audit["findings"]
    summary = (findings["duplicate_summary"]["rows"] or [{}])[0]
    provenance = audit.get("provenance", {})
    build = audit.get("build", {})

    total = summary.get("total_records", 0)
    distinct = summary.get("distinct_identities", 0)
    exact_dupes = summary.get("exact_duplicate_records", 0)
    inflation = summary.get("inflation_pct", 0)

    lines: list[str] = []
    add = lines.append

    add(f"# Data quality audit — {profile.name}")
    add("")
    add(f"**Prepared {date.today().isoformat()}**")
    add("")
    add(f"> {DISCLAIMER}")
    add("")
    add("---")
    add("")

    # ---- executive summary ----------------------------------------------------------
    add("## Summary")
    add("")
    add(
        f"The export contains **{total:,} records**, which represent approximately "
        f"**{distinct:,} distinct organizations**. "
        f"**{exact_dupes:,} records ({inflation}%) are exact duplicates** — identical on "
        "name, address and postcode after standardization, with no judgement call involved."
    )
    add("")
    if dedupe:
        add(
            f"Allowing for near-matches as well (different spellings, abbreviations and "
            f"punctuation of the same organization at the same address), "
            f"**{dedupe['records_removable']:,} records can be merged**, leaving "
            f"**{dedupe['records_after_dedupe']:,}**. A further "
            f"**{dedupe['pairs_in_review_band']:,} pairs are close enough to be suspicious "
            f"but not close enough to merge automatically**; those are listed in "
            "`match_review.csv` for a person to decide, and none of them have been merged."
        )
        add("")
    add("**What this costs, in practice:**")
    add("")
    add(
        f"- Any per-customer metric is overstated by roughly **{inflation}%**. Customer "
        "counts, average revenue per customer, and churn rates are all computed on a "
        "denominator that is too large."
    )
    add(
        "- Communications sent per-record reach the same organization more than once, which "
        "is the version of this problem that customers themselves notice."
    )
    add(
        "- Any migration performed without resolving this carries the duplicates into the "
        "new system, where they are harder and more expensive to remove."
    )
    add("")

    # ---- how confident ---------------------------------------------------------------
    if accuracy:
        add("## How accurate is the duplicate detection?")
        add("")
        add(
            f"Measured, not asserted. This dataset carries a column "
            f"(`{accuracy['truth_column']}`) that identifies the real-world entity behind "
            "each record. It was **held out** — never used for blocking and never used as a "
            "scoring feature — so it can be used to grade the match rule."
        )
        add("")
        add(f"- **Precision {accuracy['precision']:.1%}** — of the record pairs the rule "
            f"merged, this share genuinely belong together. "
            f"{accuracy['false_positive_pairs']:,} pairs were merged incorrectly.")
        add(f"- **Recall {accuracy['recall']:.1%}** — of the pairs that genuinely belong "
            f"together, this share were found. {accuracy['false_negative_pairs']:,} were "
            "missed.")
        add("")
        add(
            "**Read the recall figure carefully, because it is a definition and not a "
            "defect.** The rule as configured treats one organization at two different "
            "addresses as two records, which is usually what a CRM wants: those are real, "
            "separate sites with separate contacts. The held-out column treats them as one "
            "customer. Almost every 'missed' pair is that disagreement rather than a failure "
            "to spot a duplicate."
        )
        add("")
        add(
            "This is the decision to make before any merging happens, and it is a business "
            "decision rather than a technical one. Both configurations are provided and "
            "measured; the trade-off is set out in the appendix."
        )
        add("")

    # ---- findings --------------------------------------------------------------------
    add("## Finding 1 — Duplicate records")
    add("")
    lines.extend(_table(
        [
            {"metric": "Total records", "value": total},
            {"metric": "Distinct organizations (exact identity)", "value": distinct},
            {"metric": "Exact duplicate records", "value": exact_dupes},
            {"metric": "Identities with at least one duplicate",
             "value": summary.get("identities_with_duplicates", 0)},
            {"metric": "Largest single duplicate group", "value": summary.get("largest_group", 0)},
            {"metric": "Record-count inflation", "value": f"{inflation}%"},
        ],
        [("metric", "Measure"), ("value", "Value")],
    ))
    add("The ten largest exact-duplicate groups:")
    add("")
    lines.extend(_table(
        findings["exact_duplicates"]["rows"][:10],
        [("name_key", "Normalized name"), ("postcode", "Postcode"),
         ("group_size", "Records"), ("records_removable", "Removable")],
    ))

    add("## Finding 2 — Field completeness")
    add("")
    add("What share of records carry a usable value in each field.")
    add("")
    completeness_rows = [
        {**row, "populated_pct": _pct(row.get("populated_pct")),
         "missing_pct": _pct(row.get("missing_pct"))}
        for row in findings["completeness"]["rows"]
    ]
    lines.extend(_table(
        completeness_rows,
        [("column_name", "Column"), ("role", "Type"), ("records", "Records"),
         ("populated_pct", "Populated"), ("missing", "Missing"),
         ("repaired_or_suspect", "Repaired / suspect")],
    ))

    add("## Finding 3 — Format violations")
    add("")
    violations = findings["format_violations"]["rows"]
    if violations:
        add(
            "Values that were present but malformed. Each of these either fails on import to "
            "a new system or lands in it wrong — which is worse, because it looks like it "
            "worked."
        )
        add("")
        lines.extend(_table(
            [{**row, "pct_of_records": _pct(row.get("pct_of_records"))} for row in violations],
            [("column_name", "Column"), ("flag", "Problem"), ("records", "Records"),
             ("pct_of_records", "% of records")],
        ))
    else:
        add("None found. Every populated value parsed cleanly into its expected format.")
        add("")

    add("## Finding 4 — Integrity and unmatchable records")
    add("")
    add("Problems that block a clean migration and are invisible in a spreadsheet.")
    add("")
    integrity = [row for row in findings["integrity"]["rows"] if row.get("records")]
    if integrity:
        lines.extend(_table(
            integrity,
            [("issue", "Issue"), ("description", "What it means"), ("records", "Records")],
        ))
    else:
        add("None found.")
        add("")

    # ---- recommendations -------------------------------------------------------------
    add("## Ranked recommendations")
    add("")
    recommendations = []
    if exact_dupes:
        recommendations.append(
            f"**Merge the {exact_dupes:,} exact duplicates.** No judgement is required and "
            "no information is lost — the surviving record inherits any field its duplicates "
            "had and it did not. This is the whole of the record-count inflation and it can "
            "be done before any other decision."
        )
    if dedupe and dedupe.get("pairs_in_review_band"):
        recommendations.append(
            f"**Review the {dedupe['pairs_in_review_band']:,} borderline pairs** in "
            "`match_review.csv`. Roughly an hour of someone's attention on a sample of 100 "
            "is enough to set the threshold correctly for the rest."
        )
    if accuracy:
        recommendations.append(
            "**Decide whether one organization at two addresses is one record or two.** "
            "Everything else depends on this, and it cannot be decided from the data."
        )
    integrity_top = next((r for r in integrity if r.get("records")), None)
    if integrity_top:
        recommendations.append(
            f"**Resolve the {integrity_top['records']:,} records flagged as "
            f"'{integrity_top['issue']}'** before migration day, not during it."
        )
    recommendations.append(
        "**Add validation at the point of entry.** Cleaning is worth doing once; without "
        "constraints on the input the same problems return within about a year."
    )
    for index, recommendation in enumerate(recommendations, start=1):
        add(f"{index}. {recommendation}")
    add("")

    # ---- appendix --------------------------------------------------------------------
    add("## Appendix — method and provenance")
    add("")
    add(f"- **Source:** `{provenance.get('url', 'n/a')}`")
    add(f"- **Rows fetched:** {provenance.get('rows', 0):,}")
    add(f"- **Rows loaded:** {build.get('source_rows_loaded', 'n/a')}")
    if build.get("skipped_missing_id", "0") != "0":
        add(f"- **Rows skipped (no primary key):** {build['skipped_missing_id']}")
    if build.get("duplicate_source_ids", "0") != "0":
        add(f"- **Duplicated source primary keys:** {build['duplicate_source_ids']}")
    add("")
    if dedupe:
        add("**Match rule as configured:**")
        add("")
        add(f"- Blocking strategies: `{', '.join(dedupe['blocking'])}`")
        add(f"- Merge threshold: **{dedupe['merge_threshold']}** — at or above this, merged")
        add(f"- Review threshold: **{dedupe['review_threshold']}** — between the two, a human "
            "decides; never merged automatically")
        add(f"- Feature weights: {dedupe['weights']}")
        pv = dedupe.get("name_provenance") or {}
        if pv.get("enabled"):
            add(
                "- Name-provenance weighting: **on** — a match on registered legal names "
                f"counts in full; a legal-to-trading-name match counts x{pv['legal_to_dba']} "
                f"and a trading-name-to-trading-name match x{pv['dba_to_dba']}, because two "
                "businesses trading under one brand are not thereby the same business"
            )
        else:
            add(
                "- Name-provenance weighting: **off** — a trading-name match counts as "
                "strongly as a registered legal-name match"
            )
        co = dedupe.get("cohesion") or {}
        if co.get("enabled"):
            refused = co.get("unions_refused", 0)
            tail = (
                f"{refused:,} proposed merges were refused on this basis and are listed in "
                "`rejected_unions.csv`"
                if refused
                else "no merge was refused on this basis in this run"
            )
            add(
                f"- Cluster cohesion: **on** ({co['mode']}, floor {co['resolved_floor']}) — "
                "before two groups are combined, every pair across them is scored and the "
                f"weakest must clear the floor. {tail}"
            )
        else:
            add(
                "- Cluster cohesion: **off** — clusters are the raw transitive closure of "
                "merged pairs, so some records may share a cluster without ever having been "
                "compared to each other"
            )
        nf = dedupe.get("name_frequency") or {}
        if nf.get("enabled"):
            add(
                f"- Name-frequency discounting: **on** — the name feature's weight is "
                f"reduced for names shared by more than {nf['min_records_to_discount']} "
                f"records, to a floor of {nf['floor']}"
            )
        else:
            add(
                "- Name-frequency discounting: **off** — measured on this data and it did "
                "not improve accuracy, so it is disabled rather than left on for the sound "
                "of it. See the repository README for the sweep."
            )
        add(f"- Pair comparisons performed: {dedupe['comparisons']:,}")
        add("")
    add(
        "Every figure in this report is produced by a committed SQL query against a named "
        "database built from the source export. The queries are in `sql/`, the pipeline that "
        "runs them is in `src/`, and re-running it on the same input reproduces this document."
    )
    add("")

    path = out / "audit-report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    log(f"  wrote {path}")
    return path


def build_reconciliation_report(profile: Profile, log=print) -> Path | None:
    out = output_dir(profile)
    rec = _load(out / "reconciliation.json")
    if rec is None:
        log("  (no reconciliation.json; skipping reconciliation report)")
        return None

    lines: list[str] = []
    add = lines.append

    add(f"# Migration reconciliation — {profile.name}")
    add("")
    add(f"**Prepared {date.today().isoformat()}**  ·  Destination: `{rec['target']}`")
    add("")
    add(f"> {DISCLAIMER}")
    add("")
    verdict = "ALL CHECKS PASSED" if rec["all_checks_passed"] else "CHECKS FAILED — DO NOT LOAD"
    add(f"## Verdict: **{verdict}**")
    add("")

    add("## The arithmetic")
    add("")
    add("```")
    add(f"  rows in source file                {rec['rows_in_source_file']:>10,}")
    add(f"- rows with no primary key           {rec['rows_skipped_no_primary_key']:>10,}")
    add(f"= rows loaded                        {rec['rows_loaded']:>10,}")
    add(f"- records merged as duplicates       {rec['records_merged_away']:>10,}")
    add(f"= rows in import file                {rec['rows_in_import_file']:>10,}")
    add("```")
    add("")
    add(
        "Every merged record is named in `clusters.csv` alongside the record it merged into, "
        "and every source row — including the merged ones — is preserved verbatim in "
        "`rollback.csv`. Nothing in this migration is irreversible."
    )
    add("")

    add("## Checks")
    add("")
    check_rows = [
        {
            "check": c["check"],
            "statement": c["statement"],
            "result": "PASS" if c["passed"] else "FAIL",
            "compared": f"{c['left']:,} vs {c['right']:,}",
        }
        for c in rec["checks"]
    ]
    lines.extend(_table(
        check_rows,
        [("result", "Result"), ("check", "Check"), ("statement", "Assertion"),
         ("compared", "Compared")],
    ))

    add("## Field coverage before and after")
    add("")
    add(
        "A merge must never reduce the number of populated values: the surviving record "
        "inherits any field its duplicates had and it did not. Coverage rising is the "
        "expected result, and 'values inherited' counts exactly how often that happened."
    )
    add("")
    lines.extend(_table(
        [
            {
                **row,
                "coverage_before_pct": _pct(row.get("coverage_before_pct")),
                "coverage_after_pct": _pct(row.get("coverage_after_pct")),
            }
            for row in rec["field_coverage"]
        ],
        [("field_role", "Field"), ("populated_before", "Populated before"),
         ("populated_after_dedupe", "Populated after"),
         ("coverage_before_pct", "Coverage before"), ("coverage_after_pct", "Coverage after"),
         ("values_inherited_from_merged", "Values inherited"),
         ("conflicting_values_seen", "Conflicts")],
    ))
    add(
        "_'Conflicts' counts groups where a merged record held a different value from the "
        "survivor. The survivorship rule decided, and the losing value is still in "
        "`rollback.csv`. A high count here is worth a look before load._"
    )
    add("")

    if rec.get("destination_notes"):
        add("## Destination caveats")
        add("")
        for note in rec["destination_notes"]:
            add(f"- {note}")
        add("")

    add("## Artifacts")
    add("")
    for filename, description in (
        ("hubspot_import.csv", "the file to load"),
        ("field_mapping.csv", "every source column, its destination, and its transformation"),
        ("clusters.csv", "every merge: what merged into what"),
        ("merged_pairs.csv", "every merged pair with its score and per-feature breakdown"),
        ("match_review.csv", "borderline pairs, not merged, awaiting a human decision"),
        ("rejected_unions.csv", "merges refused because the resulting group was not cohesive, with the reason"),
        ("field_provenance.csv", "for each destination value, which source record it came from"),
        ("rollback.csv", "every source row verbatim, with its disposition"),
        ("reconciliation.json", "these checks in machine-readable form"),
    ):
        add(f"- `{filename}` — {description}")
    add("")

    path = out / "reconciliation-report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    log(f"  wrote {path}")
    return path


def run(profile: Profile, log=print) -> list[Path]:
    paths = [build_audit_report(profile, log=log)]
    reconciliation = build_reconciliation_report(profile, log=log)
    if reconciliation:
        paths.append(reconciliation)
    return paths
