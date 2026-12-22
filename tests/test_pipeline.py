"""End-to-end checks on a tiny export: build, migrate, and score against ground truth.

These guard the claims the reconciliation report and the README make, so each builds a real
analysis database in a temporary directory rather than mocking one.
"""

import csv
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src import dedupe, load_db, migrate
from src.schema import Profile, output_dir
from src.targets import hubspot

COLUMNS = {"id": "id", "name": "org_name", "zip": "postcode", "acct": "passthrough"}


def quiet(*_args, **_kwargs):
    pass


class PipelineCase(unittest.TestCase):
    def setUp(self):
        self._old_cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        self.profile = Profile(
            name="test-pipeline", source={"kind": "local", "path": "x.csv"}, columns=COLUMNS
        )

    def tearDown(self):
        os.chdir(self._old_cwd)
        self._tmp.cleanup()

    def build(self, lines):
        source = Path("source.csv")
        source.write_text("\n".join(lines) + "\n", encoding="utf-8")
        load_db.build(self.profile, source, log=quiet)

    def write_clusters(self, rows):
        path = output_dir(self.profile) / "clusters.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["cluster_id", "size", "survivor_id",
                                                        "merged_ids"])
            writer.writeheader()
            writer.writerows(rows)


class TestOverflowCells(PipelineCase):
    def test_surplus_cells_are_kept_in_raw_and_rollback(self):
        self.build([
            "id,name,zip,acct",
            "1,Acme,60601,A",
            "2,Bolt,60602,B,stray note",
        ])
        conn = sqlite3.connect(load_db.db_path(self.profile))
        overflow = conn.execute("SELECT _overflow FROM raw WHERE _source_id = '2'").fetchone()[0]
        conn.close()
        self.assertIn("stray note", overflow)

        self.write_clusters([])
        migrate.run(self.profile, log=quiet)
        with (output_dir(self.profile) / "rollback.csv").open(newline="", encoding="utf-8") as h:
            rows = {r["_record_id"]: r for r in csv.DictReader(h)}
        self.assertIn("stray note", rows["2"]["_overflow"])


class TestReconciliation(PipelineCase):
    def test_stale_clusters_file_fails_no_record_lost(self):
        # clusters.csv from another build names survivor '9', which is not in this one.
        # Record '1' is then in neither the import file nor merged into a record that is.
        self.build(["id,name,zip,acct", "1,Acme,60601,A", "2,Bolt,60602,B", "3,Coil,60603,C"])
        self.write_clusters([{"cluster_id": "c0", "size": 2, "survivor_id": "9",
                              "merged_ids": "1"}])
        result = migrate.run(self.profile, log=quiet)
        checks = {c["check"]: c for c in result["checks"]}
        self.assertFalse(checks["no_record_lost"]["passed"])
        self.assertFalse(result["all_checks_passed"])

    def test_clean_merge_passes(self):
        self.build(["id,name,zip,acct", "1,Acme,60601,A", "2,Acme,60601,A", "3,Coil,60603,C"])
        self.write_clusters([{"cluster_id": "c0", "size": 2, "survivor_id": "1",
                              "merged_ids": "2"}])
        result = migrate.run(self.profile, log=quiet)
        self.assertTrue(result["all_checks_passed"])


class TestGroundTruth(PipelineCase):
    def test_repeated_source_key_is_not_a_phantom_missed_pair(self):
        # Source key '1' appears twice (loaded as '1' and '1#dup1'), both account A, and the
        # rule merged them. That is one true pair, found.
        self.build(["id,name,zip,acct", "1,Acme,60601,A", "1,Acme,60601,A", "2,Bolt,60602,B"])
        self.write_clusters([{"cluster_id": "c0", "size": 2, "survivor_id": "1",
                              "merged_ids": "1#dup1"}])
        result = dedupe.score_against_ground_truth(self.profile, "acct", log=quiet)
        self.assertEqual(result["false_negative_pairs"], 0)
        self.assertEqual(result["true_positive_pairs"], 1)
        self.assertEqual(result["recall"], 1.0)


class TestHubSpotMapping(unittest.TestCase):
    def test_company_names_and_emails_never_go_into_domain_properties(self):
        # 'domain' and 'hs_additional_domains' hold website domains; 'domain' is also the key
        # HubSpot dedupes companies on.
        company = hubspot.properties("company")
        for role in ("dba", "email"):
            self.assertNotIn(company[role][0], ("domain", "hs_additional_domains"))


if __name__ == "__main__":
    unittest.main()
