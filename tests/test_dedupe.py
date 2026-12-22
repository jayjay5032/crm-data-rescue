"""Tests for the match rule.

This is the module that can silently combine two real customers into one, so the properties
tested here are the ones a client would want guaranteed:

  * a merge is never made on weak evidence just because a record is sparse;
  * shared role addresses (info@) never drive a merge;
  * survivorship is deterministic;
  * nothing in the review band is merged.
"""

import unittest

from src.dedupe import (
    CohesionGuard,
    best_name_match,
    NameFrequencyIndex,
    UnionFind,
    block_keys,
    build_blocks,
    name_similarity,
    score_pair,
    survivor_index,
    token_set_ratio,
    Record,
)
from src.schema import Cohesion, MatchWeights, NameFrequency, NameProvenance

WEIGHTS = MatchWeights().as_dict()


def make(
    source_id="1", name_key="acme widgets", name_key_alt="", address="100 n main st",
    city="Chicago", state="IL", postcode="60601", phone="", email="", email_flag="",
    date_value="2026-01-01", completeness=1.0,
):
    return Record(
        source_id=source_id, name_key=name_key, name_key_alt=name_key_alt, address=address,
        city=city, state=state, postcode=postcode, phone=phone, email=email,
        email_flag=email_flag, date_value=date_value, completeness=completeness,
    )


class TestSimilarity(unittest.TestCase):
    def test_token_set_is_order_independent(self):
        self.assertEqual(
            token_set_ratio("smith sons plumbing", "plumbing smith sons"), 1.0
        )

    def test_identical_names_score_one(self):
        self.assertEqual(name_similarity(make(), make(source_id="2")), 1.0)

    def test_dba_cross_match(self):
        # Legal name on one record, trading name on the other. Comparing only like-for-like
        # would miss this entirely.
        left = make(source_id="1", name_key="northwest towing recovery", name_key_alt="")
        right = make(source_id="2", name_key="", name_key_alt="northwest towing recovery")
        self.assertEqual(name_similarity(left, right), 1.0)

    def test_unrelated_names_score_low(self):
        left = make(name_key="acme widgets")
        right = make(source_id="2", name_key="zephyr consulting group")
        self.assertLess(name_similarity(left, right), 0.4)


class TestScoring(unittest.TestCase):
    def test_identical_records_score_one(self):
        score, _ = score_pair(make(), make(source_id="2"), WEIGHTS)
        self.assertEqual(score, 1.0)

    def test_sparse_records_are_not_penalised(self):
        """The bug this guards against under-merges real duplicates.

        Two records with no phone and no email but identical name, address and postcode are
        duplicates. If the missing features counted as zero rather than being excluded, the
        pair would score around 0.85 and never merge.
        """
        left = make(source_id="1", phone="", email="")
        right = make(source_id="2", phone="", email="")
        score, detail = score_pair(left, right, WEIGHTS)
        self.assertEqual(score, 1.0)
        self.assertNotIn("phone", detail)
        self.assertNotIn("email", detail)

    def test_role_email_is_not_a_matching_feature(self):
        """info@ is shared legitimately; matching on it manufactures false merges."""
        left = make(source_id="1", name_key="acme widgets", email="info@x.com", email_flag="role")
        right = make(
            source_id="2", name_key="zephyr consulting", address="900 s wabash ave",
            postcode="60605", email="info@x.com", email_flag="role",
        )
        score, detail = score_pair(left, right, WEIGHTS)
        self.assertNotIn("email", detail)
        self.assertLess(score, 0.5)

    def test_personal_email_match_does_count(self):
        left = make(source_id="1", email="jane@acme.com", email_flag="ok")
        right = make(source_id="2", email="jane@acme.com", email_flag="ok")
        _, detail = score_pair(left, right, WEIGHTS)
        self.assertEqual(detail["email"], 1.0)

    def test_same_name_different_address_stays_below_merge(self):
        """Location-level policy: one company at two addresses must not auto-merge."""
        left = make(source_id="1", address="100 n main st", postcode="60601")
        right = make(source_id="2", address="4500 s pulaski rd", postcode="60632")
        score, _ = score_pair(left, right, WEIGHTS)
        self.assertLess(score, 0.92)

    def test_no_comparable_features_scores_zero(self):
        left = make(source_id="1", name_key="", name_key_alt="", address="", postcode="")
        right = make(source_id="2", name_key="", name_key_alt="", address="", postcode="")
        score, _ = score_pair(left, right, {})
        self.assertEqual(score, 0.0)


class TestNameFrequency(unittest.TestCase):
    """Inverse-frequency discounting of the name feature."""

    @staticmethod
    def index(records, **kwargs):
        # Explicitly opted in: the shipped default is disabled, so these tests must turn it
        # on rather than inherit it.
        return NameFrequencyIndex(records, NameFrequency(**{"enabled": True, **kwargs}))

    def test_rare_name_is_not_discounted(self):
        records = [make(source_id="1"), make(source_id="2", name_key="zephyr consulting")]
        self.assertEqual(self.index(records).multiplier("zephyr consulting"), 1.0)

    def test_common_name_is_discounted(self):
        records = [make(source_id=str(i), name_key="express") for i in range(50)]
        records += [make(source_id="rare", name_key="zephyr consulting")]
        idx = self.index(records)
        self.assertLess(idx.multiplier("express"), 1.0)
        self.assertEqual(idx.multiplier("zephyr consulting"), 1.0)

    def test_discount_never_falls_below_floor(self):
        records = [make(source_id=str(i), name_key="express") for i in range(5000)]
        idx = self.index(records, floor=0.25)
        self.assertGreaterEqual(idx.multiplier("express"), 0.25)

    def test_discount_is_monotonic_in_frequency(self):
        records = ([make(source_id=f"a{i}", name_key="common") for i in range(200)]
                   + [make(source_id=f"b{i}", name_key="middling") for i in range(20)]
                   + [make(source_id="c", name_key="rare")])
        idx = self.index(records)
        self.assertLess(idx.multiplier("common"), idx.multiplier("middling"))
        self.assertLess(idx.multiplier("middling"), idx.multiplier("rare"))

    def test_most_common_of_the_pair_governs(self):
        records = ([make(source_id=f"a{i}", name_key="common") for i in range(200)]
                   + [make(source_id="c", name_key="rare")])
        idx = self.index(records)
        # A distinctive name on one side does not rescue an uninformative one on the other.
        self.assertEqual(idx.multiplier("rare", "common"), idx.multiplier("common"))

    def test_a_record_cannot_inflate_its_own_name_frequency(self):
        # The same string as both legal and trading name must count once, not twice.
        records = [make(source_id="1", name_key="acme", name_key_alt="acme")]
        self.assertEqual(self.index(records).frequency("acme"), 1)

    def test_disabled_is_a_no_op(self):
        records = [make(source_id=str(i), name_key="express") for i in range(500)]
        self.assertEqual(self.index(records, enabled=False).multiplier("express"), 1.0)

    def test_shipped_default_is_disabled(self):
        # Guards the decision, not the mechanism: enabling this by default would silently
        # change every client's match results, and whether it helps is dataset-specific.
        records = [make(source_id=str(i), name_key="express") for i in range(500)]
        default = NameFrequencyIndex(records, NameFrequency())
        self.assertFalse(default.enabled)
        self.assertEqual(default.multiplier("express"), 1.0)

    def test_unknown_name_is_not_discounted(self):
        idx = self.index([make()])
        self.assertEqual(idx.multiplier("never seen before"), 1.0)

    def test_generic_name_at_different_addresses_drops_below_merge(self):
        """The behaviour the feature exists for.

        Two records sharing a very common name at different addresses should not merge.
        Without discounting the name carries 0.45 of the weight and can drag the pair up;
        with it, the address disagreement decides.
        """
        corpus = [make(source_id=str(i), name_key="express") for i in range(400)]
        idx = self.index(corpus)
        left = make(source_id="x", name_key="express", address="100 n main st", postcode="60601")
        right = make(source_id="y", name_key="express", address="4500 s pulaski rd", postcode="60632")

        undiscounted, _ = score_pair(left, right, WEIGHTS)
        discounted, detail = score_pair(left, right, WEIGHTS, idx)
        self.assertLess(discounted, undiscounted)
        self.assertLess(discounted, 0.92)
        self.assertIn("name_frequency_discount", detail)

    def test_distinctive_name_at_same_address_still_merges(self):
        """And the behaviour it must not break."""
        corpus = [make(source_id="1"), make(source_id="2")]
        idx = self.index(corpus)
        score, _ = score_pair(make(source_id="1"), make(source_id="2"), WEIGHTS, idx)
        self.assertEqual(score, 1.0)


class TestBlocking(unittest.TestCase):
    def test_postcode_name4_key(self):
        keys = block_keys(make(), ["postcode_name4"])
        self.assertIn("pn4:60601:acme", keys)

    def test_short_name_produces_no_postcode_block(self):
        keys = block_keys(make(name_key="ab"), ["postcode_name4"])
        self.assertEqual(keys, set())

    def test_role_email_not_used_as_a_block(self):
        keys = block_keys(make(email="info@x.com", email_flag="role"), ["email"])
        self.assertEqual(keys, set())

    def test_unknown_strategy_raises(self):
        with self.assertRaises(ValueError):
            block_keys(make(), ["astrology"])

    def test_oversized_blocks_reported_not_silently_dropped(self):
        records = [make(source_id=str(i)) for i in range(450)]
        blocks, oversized = build_blocks(records, ["postcode_name4"], log=lambda *a, **k: None)
        self.assertEqual(blocks, {})
        self.assertEqual(len(oversized), 1)
        self.assertEqual(oversized[0]["size"], 450)

    def test_singleton_blocks_dropped(self):
        records = [make(source_id="1"), make(source_id="2", name_key="zephyr", postcode="99999")]
        blocks, _ = build_blocks(records, ["postcode_name4"], log=lambda *a, **k: None)
        self.assertEqual(blocks, {})


class TestNameProvenance(unittest.TestCase):
    """A trading-name match is weaker evidence than a legal-name match."""

    PV = NameProvenance()   # shipped defaults: 1.0 / 0.80 / 0.70

    def test_legal_to_legal_is_undiscounted(self):
        left = make(source_id="a", name_key="acme widgets")
        right = make(source_id="b", name_key="acme widgets")
        score, _, _, kind = best_name_match(left, right, self.PV)
        self.assertEqual(kind, "legal-legal")
        self.assertEqual(score, 1.0)

    def test_legal_to_dba_is_discounted(self):
        left = make(source_id="a", name_key="acme widgets")
        right = make(source_id="b", name_key="zephyr llc", name_key_alt="acme widgets")
        score, _, _, kind = best_name_match(left, right, self.PV)
        self.assertEqual(kind, "legal-dba")
        self.assertAlmostEqual(score, 0.80)

    def test_dba_to_dba_is_discounted_most(self):
        """Two franchisees of one brand: same trading name, unrelated companies."""
        left = make(source_id="a", name_key="north side food llc", name_key_alt="subway")
        right = make(source_id="b", name_key="lakeview dining inc", name_key_alt="subway")
        score, _, _, kind = best_name_match(left, right, self.PV)
        self.assertEqual(kind, "dba-dba")
        self.assertAlmostEqual(score, 0.70)

    def test_best_adjusted_beats_adjusted_best(self):
        """The ordering bug this feature is easy to write.

        Discounting after picking the winner would let a perfect trading-name match win and
        then be marked down. Discounting first lets a merely good legal-name match take it,
        which is the correct outcome.
        """
        left = make(source_id="a", name_key="acme widgets", name_key_alt="brand x")
        right = make(source_id="b", name_key="acme widgets co", name_key_alt="brand x")
        score, _, _, kind = best_name_match(left, right, self.PV)
        # dba-dba is a perfect string match but discounted to 1.0 * 0.70 = 0.70.
        # legal-legal is an imperfect 0.756 and undiscounted, so it should win.
        self.assertEqual(kind, "legal-legal")
        self.assertGreater(score, 0.70)

    def test_a_perfect_dba_match_wins_when_the_legal_pair_is_weak(self):
        """The converse, so the previous test is not just asserting 'legal always wins'."""
        left = make(source_id="a", name_key="northside catering", name_key_alt="brand x")
        right = make(source_id="b", name_key="zephyr consulting", name_key_alt="brand x")
        score, _, _, kind = best_name_match(left, right, self.PV)
        self.assertEqual(kind, "dba-dba")
        self.assertAlmostEqual(score, 0.70)

    def test_disabled_restores_undiscounted_behaviour(self):
        off = NameProvenance(enabled=False)
        left = make(source_id="a", name_key="north side food llc", name_key_alt="subway")
        right = make(source_id="b", name_key="lakeview dining inc", name_key_alt="subway")
        self.assertEqual(best_name_match(left, right, off)[0], 1.0)
        self.assertEqual(best_name_match(left, right, None)[0], 1.0)

    def test_franchise_pair_falls_below_merge_threshold(self):
        """The behaviour the feature exists for, at the score level."""
        left = make(source_id="a", name_key="north side food llc", name_key_alt="subway",
                    address="100 n main st", postcode="60601")
        right = make(source_id="b", name_key="lakeview dining inc", name_key_alt="subway",
                     address="4500 s pulaski rd", postcode="60632")
        undiscounted, _ = score_pair(left, right, WEIGHTS, None, None)
        discounted, detail = score_pair(left, right, WEIGHTS, None, self.PV)
        self.assertLess(discounted, undiscounted)
        self.assertLess(discounted, 0.92)
        self.assertEqual(detail["name_match_via"], "dba-dba")

    def test_same_legal_name_still_merges_cleanly(self):
        """And the behaviour it must not break."""
        left = make(source_id="a", name_key="acme widgets", name_key_alt="acme")
        right = make(source_id="b", name_key="acme widgets", name_key_alt="acme")
        score, detail = score_pair(left, right, WEIGHTS, None, self.PV)
        self.assertEqual(score, 1.0)
        self.assertNotIn("name_match_via", detail)

    def test_provenance_label_only_recorded_when_notable(self):
        left = make(source_id="a", name_key="acme widgets")
        right = make(source_id="b", name_key="acme widgets")
        _, detail = score_pair(left, right, WEIGHTS, None, self.PV)
        self.assertNotIn("name_match_via", detail)


class TestCohesionGuard(unittest.TestCase):
    """The cluster-level constraint.

    Union-find merges the transitive closure of accepted pairs, so A-B plus B-C also merges
    A-C without ever scoring it. These tests pin the behaviour that stops one bridging record
    from dragging two unrelated groups into a single cluster.
    """

    def build(self, records, mode="min", floor=0.8, **kwargs):
        settings = Cohesion(**{"enabled": True, "mode": mode, **kwargs})
        return CohesionGuard(records, WEIGHTS, None, settings, floor)

    def test_disabled_accepts_everything(self):
        records = [make(source_id="a"), make(source_id="b", name_key="totally unrelated")]
        guard = CohesionGuard(records, WEIGHTS, None, Cohesion(enabled=False), 0.9)
        verdict = guard.evaluate([0], [1])
        self.assertTrue(verdict.accepted)
        self.assertEqual(verdict.reason, "cohesion_disabled")

    def test_cohesive_cluster_is_accepted(self):
        records = [make(source_id=str(i)) for i in range(3)]
        verdict = self.build(records).evaluate([0, 1], [2])
        self.assertTrue(verdict.accepted)
        self.assertEqual(verdict.value, 1.0)

    def test_chaining_is_refused(self):
        """The case this exists for.

        'bridge' matches 'acme' on its legal name and 'zephyr' on its trading name, so both
        pairs score high. Joining the clusters would also merge acme with zephyr, which was
        never scored and is not a match.
        """
        acme = make(source_id="acme", name_key="acme widgets")
        bridge = make(source_id="bridge", name_key="acme widgets", name_key_alt="zephyr consulting")
        zephyr = make(source_id="zephyr", name_key="zephyr consulting")
        records = [acme, bridge, zephyr]

        # Each individual pair genuinely looks like a match...
        self.assertGreaterEqual(score_pair(acme, bridge, WEIGHTS)[0], 0.92)
        self.assertGreaterEqual(score_pair(bridge, zephyr, WEIGHTS)[0], 0.92)
        # ...but the pair the union would create does not.
        self.assertLess(score_pair(acme, zephyr, WEIGHTS)[0], 0.8)

        verdict = self.build(records).evaluate([0, 1], [2])
        self.assertFalse(verdict.accepted)
        self.assertEqual(verdict.reason, "min_cross_pair_below_floor")

    def test_mean_mode_tolerates_one_weak_pair(self):
        acme = make(source_id="acme", name_key="acme widgets")
        bridge = make(source_id="bridge", name_key="acme widgets", name_key_alt="zephyr consulting")
        zephyr = make(source_id="zephyr", name_key="zephyr consulting")
        records = [acme, bridge, zephyr]
        strict = self.build(records, mode="min", floor=0.6).evaluate([0, 1], [2])
        lenient = self.build(records, mode="mean", floor=0.6).evaluate([0, 1], [2])
        self.assertFalse(strict.accepted)
        self.assertTrue(lenient.accepted)

    def test_max_cluster_size_refuses(self):
        records = [make(source_id=str(i)) for i in range(6)]
        verdict = self.build(records, max_cluster_size=4).evaluate([0, 1, 2], [3, 4])
        self.assertFalse(verdict.accepted)
        self.assertIn("max_cluster_size", verdict.reason)

    def test_unverifiable_union_is_refused_not_sampled(self):
        """A union too large to check is refused and surfaced, never guessed at."""
        records = [make(source_id=str(i)) for i in range(10)]
        verdict = self.build(records, max_cross_pairs=5).evaluate([0, 1, 2], [3, 4, 5])
        self.assertFalse(verdict.accepted)
        self.assertIn("too_many_cross_pairs", verdict.reason)
        self.assertIsNone(verdict.value)

    def test_priming_avoids_rescoring(self):
        records = [make(source_id="a"), make(source_id="b")]
        guard = self.build(records)
        guard.prime({(0, 1): (0.97, {})})
        guard.evaluate([0], [1])
        self.assertEqual(guard.cross_pairs_scored, 0)
        self.assertEqual(guard.score(0, 1), 0.97)

    def test_scores_are_memoized_across_evaluations(self):
        records = [make(source_id=str(i)) for i in range(3)]
        guard = self.build(records)
        guard.evaluate([0], [1])
        first = guard.cross_pairs_scored
        guard.evaluate([0], [1])
        self.assertEqual(guard.cross_pairs_scored, first)

    def test_evaluation_count_is_tracked(self):
        records = [make(source_id=str(i)) for i in range(3)]
        guard = self.build(records)
        guard.evaluate([0], [1])
        guard.evaluate([0], [2])
        self.assertEqual(guard.evaluations, 2)


class TestUnionFind(unittest.TestCase):
    def test_transitive_clustering(self):
        uf = UnionFind(4)
        uf.union(0, 1)
        uf.union(1, 2)
        self.assertEqual(uf.find(0), uf.find(2))
        self.assertNotEqual(uf.find(0), uf.find(3))

    def test_idempotent(self):
        uf = UnionFind(3)
        uf.union(0, 1)
        uf.union(0, 1)
        roots = {uf.find(i) for i in range(3)}
        self.assertEqual(len(roots), 2)


class TestSurvivorship(unittest.TestCase):
    def test_most_complete_wins(self):
        records = [
            make(source_id="a", completeness=0.5),
            make(source_id="b", completeness=0.9),
        ]
        self.assertEqual(records[survivor_index(records, [0, 1])].source_id, "b")

    def test_ties_broken_by_most_recent_date(self):
        records = [
            make(source_id="a", completeness=0.9, date_value="2020-01-01"),
            make(source_id="b", completeness=0.9, date_value="2026-01-01"),
        ]
        self.assertEqual(records[survivor_index(records, [0, 1])].source_id, "b")

    def test_undated_record_does_not_count_as_most_recent(self):
        # Matches `date_value DESC` in sql/03_exact_duplicates.sql: an empty date sorts last.
        records = [
            make(source_id="a", completeness=0.9, date_value=""),
            make(source_id="b", completeness=0.9, date_value="2020-01-01"),
        ]
        self.assertEqual(records[survivor_index(records, [0, 1])].source_id, "b")

    def test_final_tie_broken_by_lowest_id_deterministically(self):
        records = [
            make(source_id="b", completeness=0.9, date_value="2026-01-01"),
            make(source_id="a", completeness=0.9, date_value="2026-01-01"),
        ]
        first = records[survivor_index(records, [0, 1])].source_id
        second = records[survivor_index(records, [1, 0])].source_id
        self.assertEqual(first, "a")
        self.assertEqual(first, second, "survivorship must not depend on input order")


if __name__ == "__main__":
    unittest.main(verbosity=2)
