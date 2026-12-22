"""Build the SQLite analysis database from a source export.

Three tables, and the split matters:

  ``raw``         every source column, verbatim, nothing touched. This is what the
                  reconciliation report ties back to, and what the rollback file is built
                  from. If it were "cleaned on the way in" there would be nothing to
                  reconcile against.
  ``normalized``  one row per source record, canonical roles only, ready for matching.
  ``flags``       long-format (source_id, column, role, flag). Every normalization outcome,
                  which is what the audit aggregates into "format violations".

SQLite is used because it needs no server, ships with Python, and supports CTEs and window
functions -- so the analysis queries in ``sql/`` are real SQL that ports to Postgres or
BigQuery with almost no change.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
from pathlib import Path

from .normalize import name_key, normalize_field
from .schema import Profile, output_dir

# Roles that count toward a record's completeness score. Passthrough and structural columns
# are excluded: a record is not "more complete" for having a license status.
SCORED_ROLES = (
    "org_name", "dba", "person_name", "address", "city", "state", "postcode", "phone",
    "email", "date",
)

NORMALIZED_DDL = """
CREATE TABLE normalized (
    source_id     TEXT PRIMARY KEY,
    name_primary  TEXT NOT NULL DEFAULT '',
    name_alt      TEXT NOT NULL DEFAULT '',
    name_key      TEXT NOT NULL DEFAULT '',
    name_key_alt  TEXT NOT NULL DEFAULT '',
    address       TEXT NOT NULL DEFAULT '',
    city          TEXT NOT NULL DEFAULT '',
    state         TEXT NOT NULL DEFAULT '',
    postcode      TEXT NOT NULL DEFAULT '',
    phone         TEXT NOT NULL DEFAULT '',
    email         TEXT NOT NULL DEFAULT '',
    email_flag    TEXT NOT NULL DEFAULT '',
    date_value    TEXT NOT NULL DEFAULT '',
    parent_id     TEXT NOT NULL DEFAULT '',
    completeness  REAL NOT NULL DEFAULT 0
)
"""

FLAGS_DDL = """
CREATE TABLE flags (
    source_id   TEXT NOT NULL,
    column_name TEXT NOT NULL,
    role        TEXT NOT NULL,
    flag        TEXT NOT NULL
)
"""

INDEXES = (
    "CREATE INDEX idx_norm_namekey ON normalized(name_key)",
    "CREATE INDEX idx_norm_postcode ON normalized(postcode)",
    "CREATE INDEX idx_norm_phone ON normalized(phone)",
    "CREATE INDEX idx_norm_email ON normalized(email)",
    "CREATE INDEX idx_flags_role_flag ON flags(role, flag)",
    "CREATE INDEX idx_flags_source ON flags(source_id)",
    "CREATE UNIQUE INDEX idx_raw_source_id ON raw(_source_id)",
)

_SAFE_COL_RE = re.compile(r"[^0-9a-zA-Z_]")


def safe_column(name: str) -> str:
    """Make an arbitrary client header safe as a SQL identifier, reversibly enough.

    Real exports contain headers like 'Amount ($)', 'Contact E-mail', and ''. Quoting alone
    is not enough because duplicates and empties still collide.
    """
    cleaned = _SAFE_COL_RE.sub("_", name.strip()) or "unnamed"
    if cleaned[0].isdigit():
        cleaned = "c_" + cleaned
    return cleaned


def _dedupe_columns(headers: list[str]) -> tuple[list[str], dict[str, str]]:
    """Return (safe_headers, safe->original). Collisions get a numeric suffix."""
    used: dict[str, int] = {}
    safe_headers: list[str] = []
    mapping: dict[str, str] = {}
    for header in headers:
        base = safe_column(header)
        if base in used:
            used[base] += 1
            base = f"{base}_{used[base]}"
        else:
            used[base] = 0
        safe_headers.append(base)
        mapping[base] = header
    return safe_headers, mapping


def db_path(profile: Profile) -> Path:
    return output_dir(profile) / "analysis.db"


def build(profile: Profile, source_csv: Path, log=print) -> Path:
    path = db_path(profile)
    if path.exists():
        path.unlink()

    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = OFF")
    conn.execute("PRAGMA synchronous = OFF")

    # Client exports routinely contain fields larger than the csv default limit (notes,
    # pasted HTML). Raise it rather than losing rows to a parse error mid-migration.
    csv.field_size_limit(min(sys.maxsize, 2_147_483_647))

    with source_csv.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle)
        try:
            headers = next(reader)
        except StopIteration:
            raise ValueError(f"{source_csv} is empty")

        safe_headers, safe_to_original = _dedupe_columns(headers)
        original_to_safe = {v: k for k, v in safe_to_original.items()}

        missing = [c for c in profile.all_columns if c not in original_to_safe]
        if missing:
            raise ValueError(
                f"profile maps column(s) not present in the export: {missing}. "
                f"Available: {sorted(headers)}"
            )

        columns_sql = ", ".join(f'"{h}" TEXT' for h in safe_headers)
        # _source_id is the *resolved* key -- suffixed where the source repeated a primary
        # key. Storing it here rather than re-deriving it downstream is what keeps the
        # rollback file complete: keying raw rows by the source's own id silently collapses
        # duplicated keys and loses those rows, which the reconciliation check catches.
        # _overflow holds, as a JSON list, any cells a row had beyond the header -- usually an
        # unquoted comma in a free-text field. Kept rather than cut off, so raw and the
        # rollback file still hold every value the export contained.
        conn.execute(
            f"CREATE TABLE raw (_row INTEGER PRIMARY KEY, _source_id TEXT NOT NULL, {columns_sql}, "
            "_overflow TEXT NOT NULL DEFAULT '')"
        )
        conn.execute(NORMALIZED_DDL)
        conn.execute(FLAGS_DDL)

        placeholders = ", ".join("?" * (len(safe_headers) + 3))
        insert_raw = (
            f'INSERT INTO raw (_row, _source_id, '
            f'{", ".join(chr(34) + h + chr(34) for h in safe_headers)}, _overflow) '
            f"VALUES ({placeholders})"
        )
        insert_norm = (
            "INSERT OR REPLACE INTO normalized (source_id, name_primary, name_alt, name_key, "
            "name_key_alt, address, city, state, postcode, phone, email, email_flag, "
            "date_value, parent_id, completeness) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        )
        insert_flag = "INSERT INTO flags (source_id, column_name, role, flag) VALUES (?,?,?,?)"

        id_col = profile.id_column
        options = profile.options()
        # role -> [source columns], in profile order, so precedence is explicit
        role_columns: dict[str, list[str]] = {}
        for col, role in profile.columns.items():
            role_columns.setdefault(role, []).append(col)

        raw_batch: list[tuple] = []
        norm_batch: list[tuple] = []
        flag_batch: list[tuple] = []
        row_count = 0
        skipped_no_id = 0
        duplicate_ids = 0
        overflow_rows = 0
        seen_ids: set[str] = set()

        for row_number, row in enumerate(reader, start=1):
            # Ragged rows are normal in hand-edited exports; pad rather than fail, and keep
            # any surplus cells in _overflow rather than dropping them.
            overflow = ""
            if len(row) < len(safe_headers):
                row = row + [""] * (len(safe_headers) - len(row))
            elif len(row) > len(safe_headers):
                extra = row[len(safe_headers):]
                row = row[: len(safe_headers)]
                if any(cell.strip() for cell in extra):
                    overflow = json.dumps(extra)
                    overflow_rows += 1

            record = dict(zip(headers, row))
            source_id = (record.get(id_col) or "").strip()
            if not source_id:
                skipped_no_id += 1
                continue
            if source_id in seen_ids:
                # Not dropped: a genuinely duplicated primary key is a finding, and dropping
                # it would make the reconciliation counts lie. Suffixed and reported.
                duplicate_ids += 1
                source_id = f"{source_id}#dup{duplicate_ids}"
            seen_ids.add(source_id)

            row_count += 1
            raw_batch.append((row_count, source_id, *row, overflow))

            values: dict[str, str] = {}
            role_flags: dict[str, str] = {}
            for role, cols in role_columns.items():
                if role in ("id", "passthrough"):
                    continue
                for col in cols:
                    normalized, flag = normalize_field(role, record.get(col, ""), options)
                    flag_batch.append((source_id, col, role, flag))
                    # First non-empty wins; profile column order is the precedence rule.
                    if normalized and role not in values:
                        values[role] = normalized
                        role_flags[role] = flag

            name_primary = values.get("org_name") or values.get("person_name") or ""
            name_alt = values.get("dba", "")
            # Carried onto the normalized row because the match scorer needs it: 'info@'
            # addresses are legitimately shared across many contacts, so matching on one
            # manufactures false merges.
            email_flag = role_flags.get("email", "")

            present = sum(1 for role in SCORED_ROLES if role in role_columns and values.get(role))
            scored = sum(1 for role in SCORED_ROLES if role in role_columns)
            completeness = round(present / scored, 4) if scored else 0.0

            norm_batch.append(
                (
                    source_id,
                    name_primary,
                    name_alt,
                    name_key(name_primary),
                    name_key(name_alt),
                    values.get("address", ""),
                    values.get("city", ""),
                    values.get("state", ""),
                    values.get("postcode", ""),
                    values.get("phone", ""),
                    values.get("email", ""),
                    email_flag,
                    values.get("date", ""),
                    values.get("parent_id", ""),
                    completeness,
                )
            )

            if len(raw_batch) >= 5000:
                _flush(conn, insert_raw, raw_batch, insert_norm, norm_batch, insert_flag, flag_batch)
                log(f"  loaded {row_count:,} rows")

        _flush(conn, insert_raw, raw_batch, insert_norm, norm_batch, insert_flag, flag_batch)

    for statement in INDEXES:
        conn.execute(statement)

    conn.execute("CREATE TABLE build_meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.executemany(
        "INSERT INTO build_meta (key, value) VALUES (?, ?)",
        [
            ("profile", profile.name),
            ("source_csv", str(source_csv)),
            ("source_rows_loaded", str(row_count)),
            ("skipped_missing_id", str(skipped_no_id)),
            ("duplicate_source_ids", str(duplicate_ids)),
            ("rows_with_overflow_cells", str(overflow_rows)),
            ("column_map", repr(safe_to_original)),
        ],
    )
    conn.commit()
    conn.close()

    log(f"  built {path} -- {row_count:,} rows")
    if skipped_no_id:
        log(f"  WARNING: {skipped_no_id:,} rows had no value in the id column and were skipped")
    if duplicate_ids:
        log(f"  WARNING: {duplicate_ids:,} rows shared a source id; suffixed and reported")
    if overflow_rows:
        log(
            f"  WARNING: {overflow_rows:,} rows had more cells than the header; the surplus "
            "is kept in raw._overflow and the rollback file -- check the export's quoting"
        )
    return path


def _flush(conn, insert_raw, raw_batch, insert_norm, norm_batch, insert_flag, flag_batch) -> None:
    if raw_batch:
        conn.executemany(insert_raw, raw_batch)
        raw_batch.clear()
    if norm_batch:
        conn.executemany(insert_norm, norm_batch)
        norm_batch.clear()
    if flag_batch:
        conn.executemany(insert_flag, flag_batch)
        flag_batch.clear()
    conn.commit()


def connect(profile: Profile) -> sqlite3.Connection:
    path = db_path(profile)
    if not path.exists():
        raise FileNotFoundError(f"{path} not found -- run the 'build' step first")
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM build_meta")}
