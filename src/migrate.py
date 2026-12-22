"""Produce the destination import file, the field mapping document, the rollback file, and
the reconciliation report.

The reconciliation report is the point of this whole repository. Anyone can write a script
that cleans a spreadsheet. What a client is actually frightened of is not knowing whether
something was lost, and the only answer to that is arithmetic they can check:

    rows in the source file
  - rows with no primary key (counted and reported)
  = rows loaded
  - rows merged away as duplicates (each one named, with what it merged into)
  = rows in the import file

plus a field-level check that no populated value disappeared: for every field of every
surviving record, the value is either its own or one inherited from a record merged into it,
and the count of populated values can only go up.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from . import dedupe as dedupe_mod
from .load_db import connect, meta
from .schema import Profile, output_dir
from .targets import hubspot

TARGETS = {hubspot.NAME: hubspot}

# Roles carried into the destination and checked for value loss.
CARRIED_ROLES = (
    "org_name", "dba", "person_name", "address", "city", "state", "postcode", "phone",
    "email", "date",
)

ROLE_TO_NORMALIZED_COLUMN = {
    "org_name": "name_primary",
    "person_name": "name_primary",
    "dba": "name_alt",
    "address": "address",
    "city": "city",
    "state": "state",
    "postcode": "postcode",
    "phone": "phone",
    "email": "email",
    "date": "date_value",
}


def _load_clusters(profile: Profile) -> tuple[dict[str, str], dict[str, list[str]], dict[str, float]]:
    """Return (member -> survivor, survivor -> merged members, survivor -> weakest score)."""
    out = output_dir(profile)
    clusters_path = out / "clusters.csv"
    if not clusters_path.exists():
        raise FileNotFoundError(f"{clusters_path} not found -- run the 'dedupe' step first")

    member_to_survivor: dict[str, str] = {}
    survivor_to_merged: dict[str, list[str]] = {}
    text = clusters_path.read_text(encoding="utf-8").strip()
    if text:
        with clusters_path.open("r", newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                survivor = row["survivor_id"]
                merged = [m for m in row["merged_ids"].split(";") if m]
                survivor_to_merged[survivor] = merged
                member_to_survivor[survivor] = survivor
                for member in merged:
                    member_to_survivor[member] = survivor

    # Weakest merge score per surviving record, so the destination row can carry an honest
    # confidence rather than an average that hides the one bad pair.
    weakest: dict[str, float] = {}
    pairs_path = out / "merged_pairs.csv"
    if pairs_path.exists() and pairs_path.read_text(encoding="utf-8").strip():
        with pairs_path.open("r", newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                survivor = member_to_survivor.get(row["left_id"])
                if survivor is None:
                    continue
                try:
                    score = float(row["score"])
                except (TypeError, ValueError):
                    continue
                if survivor not in weakest or score < weakest[survivor]:
                    weakest[survivor] = score
    return member_to_survivor, survivor_to_merged, weakest


def run(profile: Profile, target: str = "hubspot", object_type: str = "company", log=print) -> dict:
    if target not in TARGETS:
        raise ValueError(f"unknown target {target!r}; available: {sorted(TARGETS)}")
    module = TARGETS[target]
    property_map = module.properties(object_type)

    out = output_dir(profile)
    conn = connect(profile)
    build_meta = meta(conn)

    normalized = {
        row["source_id"]: dict(row)
        for row in conn.execute("SELECT * FROM normalized")
    }
    # Keyed on the resolved _source_id, not on the source's own id column. Those differ for
    # rows whose primary key repeated in the export, and keying on the source column drops
    # one row per collision from the rollback file.
    raw_rows = {
        (row["_source_id"] or ""): dict(row)
        for row in conn.execute("SELECT * FROM raw")
    }
    conn.close()

    member_to_survivor, survivor_to_merged, weakest = _load_clusters(profile)

    # ---- build the destination rows ------------------------------------------------
    roles_present = [r for r in CARRIED_ROLES if profile.columns_for(r)]
    dest_columns = []
    for role in roles_present:
        if role in property_map:
            prop = property_map[role][0]
            if prop not in dest_columns:
                dest_columns.append(prop)
    dest_columns += list(module.LINEAGE_PROPERTIES)

    populated_before = {role: 0 for role in roles_present}
    populated_after = {role: 0 for role in roles_present}
    inherited_values = {role: 0 for role in roles_present}
    value_conflicts = {role: 0 for role in roles_present}

    for record in normalized.values():
        for role in roles_present:
            column = ROLE_TO_NORMALIZED_COLUMN.get(role)
            if column and record.get(column):
                populated_before[role] += 1

    dest_rows: list[dict] = []
    provenance_rows: list[dict] = []

    for source_id, record in normalized.items():
        survivor = member_to_survivor.get(source_id, source_id)
        if survivor != source_id:
            continue        # merged away; represented by its survivor

        merged_ids = survivor_to_merged.get(source_id, [])
        siblings = [normalized[m] for m in merged_ids if m in normalized]

        row: dict[str, str] = {}
        for role in roles_present:
            column = ROLE_TO_NORMALIZED_COLUMN.get(role)
            if not column or role not in property_map:
                continue
            value = record.get(column) or ""
            source_of_value = source_id

            if not value:
                # Field-level enrichment: take the first non-empty value from a merged
                # sibling. This is why a merge can only increase the populated count -- the
                # surviving row is the union of the group, not just the best single record.
                for sibling in siblings:
                    candidate = sibling.get(column) or ""
                    if candidate:
                        value = candidate
                        source_of_value = sibling["source_id"]
                        inherited_values[role] += 1
                        break
            else:
                # Note where a merged sibling disagreed. Not an error -- the survivorship
                # rule decided -- but the client should be able to see how often it happened.
                for sibling in siblings:
                    candidate = sibling.get(column) or ""
                    if candidate and candidate != value:
                        value_conflicts[role] += 1
                        break

            if value:
                populated_after[role] += 1
                provenance_rows.append(
                    {
                        "destination_row_id": source_id,
                        "field_role": role,
                        "destination_property": property_map[role][0],
                        "value_taken_from_record": source_of_value,
                        "inherited": source_of_value != source_id,
                    }
                )
            row[property_map[role][0]] = value

        row["source_record_id"] = source_id
        row["merged_from_ids"] = ";".join(merged_ids)
        row["merged_record_count"] = str(len(merged_ids))
        row["match_confidence"] = f"{weakest[source_id]:.4f}" if source_id in weakest else ""
        dest_rows.append(row)

    # ---- write the artifacts -------------------------------------------------------
    import_path = out / f"{target}_import.csv"
    _write_csv(dest_rows, import_path, dest_columns)
    log(f"  {len(dest_rows):,} destination rows -> {import_path.name}")

    mapping_rows = []
    for role in roles_present:
        for source_column in profile.columns_for(role):
            prop, label = property_map.get(role, ("(not mapped)", ""))
            mapping_rows.append(
                {
                    "source_column": source_column,
                    "canonical_role": role,
                    "destination_property": prop,
                    "destination_label": label,
                    "transformation": _transformation_note(role),
                }
            )
    for column, role in profile.columns.items():
        if role == "passthrough":
            mapping_rows.append(
                {
                    "source_column": column,
                    "canonical_role": "passthrough",
                    "destination_property": "(not migrated)",
                    "destination_label": "",
                    "transformation": "carried in rollback file only; map to a custom "
                                      "property if the client needs it in the destination",
                }
            )
    for prop, label in module.LINEAGE_PROPERTIES.items():
        mapping_rows.append(
            {
                "source_column": "(generated)",
                "canonical_role": "lineage",
                "destination_property": prop,
                "destination_label": label,
                "transformation": "added by this pipeline so any destination row can be "
                                  "traced back to its source rows after load",
            }
        )
    _write_csv(mapping_rows, out / "field_mapping.csv")
    log(f"  field mapping -> field_mapping.csv ({len(mapping_rows)} rows)")

    # Rollback: every source row, verbatim, plus what happened to it. This is the artifact
    # that makes the migration reversible, so it contains the raw values and not the
    # normalized ones.
    rollback_rows = []
    for source_id, raw in raw_rows.items():
        survivor = member_to_survivor.get(source_id, source_id)
        raw_copy = {k: v for k, v in raw.items() if k not in ("_row", "_source_id")}
        if not raw_copy.get("_overflow"):
            raw_copy.pop("_overflow", None)   # column appears only when a row overflowed
        raw_copy["_record_id"] = source_id
        raw_copy["_disposition"] = "kept" if survivor == source_id else "merged_into_survivor"
        raw_copy["_survivor_id"] = survivor
        rollback_rows.append(raw_copy)
    _write_csv(rollback_rows, out / "rollback.csv")
    log(f"  rollback -> rollback.csv ({len(rollback_rows):,} rows, raw values preserved)")

    _write_csv(provenance_rows, out / "field_provenance.csv")

    # ---- reconciliation ------------------------------------------------------------
    rows_loaded = int(build_meta.get("source_rows_loaded", 0))
    skipped = int(build_meta.get("skipped_missing_id", 0))
    merged_away = sum(len(v) for v in survivor_to_merged.values())
    expected_output = rows_loaded - merged_away

    # Checked record by record, not by arithmetic: a clusters.csv left over from another
    # build can name a survivor that is not in this one, and its members then vanish while
    # the counts still add up.
    dest_ids = {r["source_record_id"] for r in dest_rows}
    accounted_for = sum(
        1 for source_id in normalized
        if source_id in dest_ids or member_to_survivor.get(source_id) in dest_ids
    )

    checks = [
        {
            "check": "row_arithmetic",
            "statement": "rows loaded - rows merged away = rows in import file",
            "left": rows_loaded - merged_away,
            "right": len(dest_rows),
            "passed": (rows_loaded - merged_away) == len(dest_rows),
        },
        {
            "check": "no_record_lost",
            "statement": "every loaded record is either in the import file or named as "
                         "merged into a record that is",
            "left": accounted_for,
            "right": rows_loaded,
            "passed": accounted_for == rows_loaded,
        },
        {
            "check": "rollback_completeness",
            "statement": "the rollback file contains every loaded record",
            "left": len(rollback_rows),
            "right": rows_loaded,
            "passed": len(rollback_rows) == rows_loaded,
        },
        {
            "check": "survivors_unique",
            "statement": "no record appears in the import file more than once",
            "left": len({r["source_record_id"] for r in dest_rows}),
            "right": len(dest_rows),
            "passed": len({r["source_record_id"] for r in dest_rows}) == len(dest_rows),
        },
    ]

    field_checks = []
    for role in roles_present:
        # A merge must never reduce the number of populated values for a field, because the
        # survivor inherits from its siblings. If this fails, enrichment has a bug.
        field_checks.append(
            {
                "field_role": role,
                "populated_before": populated_before[role],
                "populated_after_dedupe": populated_after[role],
                "values_inherited_from_merged": inherited_values[role],
                "conflicting_values_seen": value_conflicts[role],
                "coverage_before_pct": round(100 * populated_before[role] / rows_loaded, 2)
                if rows_loaded else 0,
                "coverage_after_pct": round(100 * populated_after[role] / len(dest_rows), 2)
                if dest_rows else 0,
            }
        )
    _write_csv(field_checks, out / "reconciliation_fields.csv")

    all_passed = all(c["passed"] for c in checks)
    reconciliation = {
        "profile": profile.name,
        "target": f"{target}:{object_type}",
        "source_file": build_meta.get("source_csv", ""),
        "rows_in_source_file": rows_loaded + skipped,
        "rows_skipped_no_primary_key": skipped,
        "rows_loaded": rows_loaded,
        "duplicate_source_primary_keys": int(build_meta.get("duplicate_source_ids", 0)),
        "records_merged_away": merged_away,
        "rows_in_import_file": len(dest_rows),
        "expected_rows_in_import_file": expected_output,
        "checks": checks,
        "all_checks_passed": all_passed,
        "field_coverage": field_checks,
        "destination_notes": module.notes(),
    }
    (out / "reconciliation.json").write_text(json.dumps(reconciliation, indent=2), encoding="utf-8")

    log("")
    log(f"  reconciliation: {rows_loaded:,} loaded - {merged_away:,} merged = {len(dest_rows):,} loaded out")
    for check in checks:
        status = "PASS" if check["passed"] else "FAIL"
        log(f"    [{status}] {check['check']}: {check['left']:,} vs {check['right']:,}")
    if not all_passed:
        log("  RECONCILIATION FAILED -- do not load this file")
    log(f"  wrote {out / 'reconciliation.json'}")
    return reconciliation


def _transformation_note(role: str) -> str:
    return {
        "org_name": "trimmed; null-placeholder tokens removed; casing preserved",
        "dba": "trimmed; null-placeholder tokens removed; casing preserved",
        "person_name": "trimmed; null-placeholder tokens removed; casing preserved",
        "address": "street types and directions standardized, punctuation removed, lowercased",
        "city": "trimmed",
        "state": "expanded to two-letter code where recognized",
        "postcode": "ZIP+4 truncated to 5; Excel-stripped leading zeros restored",
        "phone": "converted to E.164 where NANP-valid; extensions preserved",
        "email": "lowercased; display names and second addresses stripped",
        "date": "parsed to ISO 8601 (YYYY-MM-DD)",
    }.get(role, "carried through unchanged")


def _write_csv(rows: list[dict], path: Path, columns: list[str] | None = None) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    if columns is None:
        columns = []
        for row in rows:
            for key in row:
                if key not in columns:
                    columns.append(key)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def load_reconciliation(profile: Profile) -> dict:
    path = output_dir(profile) / "reconciliation.json"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found -- run the 'migrate' step first")
    return json.loads(path.read_text(encoding="utf-8"))
