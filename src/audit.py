"""Run the audit findings and write structured results.

The rule this module exists to enforce: **every number that reaches the client's report is
produced by a committed .sql file against a named database.** Python reads results and
formats them. It does not compute findings, because a finding computed in a notebook cannot
be re-derived by the client's own analyst six months later -- and being re-derivable is most
of what they are paying for.

Results are written as JSON (for the report renderer) and CSV (for the client's own poking).
"""

from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from .fetch import read_provenance
from .load_db import connect, meta
from .schema import Profile, output_dir

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"

# (filename, key, human title, single_row?)
FINDINGS = (
    ("04_duplicate_summary.sql", "duplicate_summary", "Duplicate headline", True),
    ("01_completeness.sql", "completeness", "Field completeness", False),
    ("02_format_violations.sql", "format_violations", "Format violations", False),
    ("03_exact_duplicates.sql", "exact_duplicates", "Exact duplicate groups", False),
    ("05_integrity.sql", "integrity", "Integrity and unmatchable records", False),
)


@dataclass
class Finding:
    key: str
    title: str
    sql_file: str
    rows: list[dict] = field(default_factory=list)
    single: bool = False

    @property
    def headline(self) -> dict:
        return self.rows[0] if (self.single and self.rows) else {}


def split_statements(sql: str) -> list[str]:
    """Strip comments and split on statement-terminating semicolons, in one pass.

    Both halves have to be quote-aware or they are wrong, and both were wrong in an earlier
    version of this file:

      * these query files are commented heavily so the client's own analyst can read them,
        and English prose contains semicolons -- splitting raw text put a syntax error into
        the middle of a working query;
      * the finding descriptions are string literals that also contain semicolons
        ('no usable address; matching falls back to ...') -- so stripping comments first and
        then splitting naively was still wrong.

    Doing it once, tracking comment and literal state together, is the only version that
    handles both.
    """
    statements: list[str] = []
    current: list[str] = []
    i, n = 0, len(sql)
    in_single = in_double = in_line = in_block = False

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_line:
            if ch == "\n":
                in_line = False
                current.append(ch)
            i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                i += 2
                continue
            i += 1
            continue
        if in_single:
            current.append(ch)
            if ch == "'":
                if nxt == "'":          # '' is an escaped quote in SQLite
                    current.append(nxt)
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if in_double:
            current.append(ch)
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block = True
            i += 2
            continue
        if ch == ";":
            statements.append("".join(current))
            current = []
            i += 1
            continue

        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        current.append(ch)
        i += 1

    statements.append("".join(current))
    return [s.strip() for s in statements if s.strip()]


def _run_sql_file(conn: sqlite3.Connection, path: Path) -> list[dict]:
    statements = split_statements(path.read_text(encoding="utf-8"))
    if len(statements) != 1:
        raise ValueError(
            f"{path.name} must contain exactly one statement, found {len(statements)}"
        )
    cursor = conn.execute(statements[0])
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _write_csv(rows: list[dict], path: Path) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def run(profile: Profile, log=print) -> dict:
    conn = connect(profile)
    out = output_dir(profile)
    findings_dir = out / "findings"
    findings_dir.mkdir(parents=True, exist_ok=True)

    findings: list[Finding] = []
    for filename, key, title, single in FINDINGS:
        path = SQL_DIR / filename
        if not path.exists():
            raise FileNotFoundError(f"missing query file: {path}")
        rows = _run_sql_file(conn, path)
        findings.append(Finding(key=key, title=title, sql_file=filename, rows=rows, single=single))
        _write_csv(rows, findings_dir / f"{key}.csv")
        log(f"  {title}: {len(rows)} row(s) -> findings/{key}.csv")

    build_meta = meta(conn)
    conn.close()

    results = {
        "profile": profile.name,
        "provenance": read_provenance(profile),
        "build": build_meta,
        "findings": {
            f.key: {"title": f.title, "sql_file": f.sql_file, "rows": f.rows} for f in findings
        },
    }

    summary = next((f.headline for f in findings if f.key == "duplicate_summary"), {})
    if summary:
        log(
            f"  headline: {summary.get('total_records', 0):,} records -> "
            f"{summary.get('distinct_identities', 0):,} distinct identities "
            f"({summary.get('inflation_pct', 0)}% inflation from exact duplicates alone)"
        )

    (out / "audit.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    log(f"  wrote {out / 'audit.json'}")
    return results


def load_results(profile: Profile) -> dict:
    path = output_dir(profile) / "audit.json"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found -- run the 'audit' step first")
    return json.loads(path.read_text(encoding="utf-8"))
