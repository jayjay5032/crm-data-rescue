"""Blocking, pair scoring, clustering, survivorship.

This is the module that can destroy a client's data, so it is built to be argued with:

  * The match rule is **declared** in the profile, not buried here.
  * Nothing above the review threshold and below the merge threshold is ever merged
    automatically. It goes to a human in ``match_review.csv``.
  * Every merge is recorded pair-by-pair with its score and per-feature contributions, so
    any individual decision can be inspected after the fact.
  * The rule's accuracy is **measured** against a held-out ground-truth column when one
    exists (``score-ground-truth``), rather than asserted.

Similarity uses ``difflib`` from the standard library. It is slower than rapidfuzz but needs
no install, and blocking keeps the comparison count low enough that it does not matter.
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from .load_db import connect
from .schema import Profile, output_dir

# A block bigger than this is almost always a data pathology rather than a real neighbourhood
# of similar records -- 4,000 records sharing a postcode and a name prefix means the name
# prefix is junk ('the ', 'city', an empty key). Comparing it fully costs O(n^2) for no
# benefit, so it is reported instead of silently eating the run.
MAX_BLOCK_SIZE = 400


@dataclass
class Record:
    source_id: str
    name_key: str
    name_key_alt: str
    address: str
    city: str
    state: str
    postcode: str
    phone: str
    email: str
    email_flag: str
    date_value: str
    completeness: float

    @property
    def name_keys(self) -> list[str]:
        return [k for k in (self.name_key, self.name_key_alt) if k]

    @property
    def keyed_names(self) -> list[tuple[str, str]]:
        """(kind, key) pairs, where kind is 'legal' or 'dba'.

        The scorer needs to know *which* field a match came from: two records agreeing on
        their registered legal name is stronger evidence than two records agreeing on a
        trading name, which franchisees of the same brand do by definition.
        """
        out: list[tuple[str, str]] = []
        if self.name_key:
            out.append(("legal", self.name_key))
        if self.name_key_alt:
            out.append(("dba", self.name_key_alt))
        return out


# ---------------------------------------------------------------------------
# similarity primitives
# ---------------------------------------------------------------------------

def token_set_ratio(a: str, b: str) -> float:
    """Order-independent token overlap (Jaccard).

    Catches the reordering that real records are full of: 'Smith and Sons Plumbing' vs
    'Plumbing by Smith and Sons'. A pure sequence ratio scores that pair far too low.
    """
    if not a or not b:
        return 0.0
    ta, tb = set(a.split()), set(b.split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def sequence_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def best_name_match(
    left: Record, right: Record, provenance=None
) -> tuple[float, str, str, str]:
    """Best similarity across the legal-name / trading-name cross product.

    A CRM holds 'NORTHWEST TOWING AND RECOVERY INC.' and 'CHICAGO NORTHWEST TOWING' as two
    records for one company. Comparing only legal-to-legal misses it entirely, so all four
    combinations are scored and the best is taken.

    When ``provenance`` is supplied, each combination is discounted by which fields produced
    it before the best is chosen -- **the best adjusted score, not the adjusted best score**.
    Those differ, and the distinction is the whole feature: a perfect trading-name match must
    be allowed to lose to a merely good legal-name match, which cannot happen if the winner
    is picked first and discounted afterwards.

    Returns (score, left key, right key, provenance label). The keys are returned because the
    frequency discount has to be applied to the names that actually produced the match.
    """
    best_score, best_a, best_b, best_kind = 0.0, "", "", ""
    for kind_a, a in left.keyed_names:
        for kind_b, b in right.keyed_names:
            if a == b:
                raw = 1.0
            else:
                raw = 0.6 * token_set_ratio(a, b) + 0.4 * sequence_ratio(a, b)
            factor = provenance.factor(kind_a, kind_b) if provenance is not None else 1.0
            adjusted = raw * factor
            if adjusted > best_score:
                best_score, best_a, best_b = adjusted, a, b
                best_kind = f"{kind_a}-{kind_b}"
    return best_score, best_a, best_b, best_kind


def name_similarity(left: Record, right: Record, provenance=None) -> float:
    """Score only. Thin wrapper over :func:`best_name_match`."""
    return best_name_match(left, right, provenance)[0]


class NameFrequencyIndex:
    """How common each name is in this corpus, and what that does to the name weight.

    Built once per run from the records themselves -- no external vocabulary, no training
    step, nothing to keep in sync with a client's data.

    The discount multiplies the *weight* of the name feature, not its score. That matters:
    lowering the score would just push every pair down uniformly, whereas lowering the
    weight redistributes influence onto address, postcode, phone and email, which is what
    should decide the case when the name itself is uninformative. Two records both called
    'Express Inc' at different addresses should be pulled apart by the address; two records
    called 'Zephyr Consulting Group' should not need the address to agree.
    """

    def __init__(self, records: list[Record], settings) -> None:
        self.enabled = settings.enabled
        self.min_records = max(1, settings.min_records_to_discount)
        self.floor = settings.floor
        self.counts: dict[str, int] = {}
        for record in records:
            # A name is counted once per record even if it appears as both the legal and the
            # trading name, so a record cannot inflate its own name's frequency.
            for key in set(record.name_keys):
                self.counts[key] = self.counts.get(key, 0) + 1
        self.total = max(1, len(records))
        # Precomputed so the multiplier is a constant-time lookup inside the pair loop.
        self._denominator = math.log(1 + self.total / self.min_records)

    def frequency(self, name_key: str) -> int:
        return self.counts.get(name_key, 0)

    def multiplier(self, *name_keys: str) -> float:
        """Discount factor in [floor, 1.0] for the name weight.

        Uses the **most common** of the supplied keys, which is the conservative choice: if
        either side of the pair has an uninformative name, the evidence is weak regardless
        of how distinctive the other one is.
        """
        if not self.enabled:
            return 1.0
        frequencies = [self.frequency(k) for k in name_keys if k]
        if not frequencies:
            return 1.0
        df = max(frequencies)
        if df <= self.min_records or self._denominator <= 0:
            return 1.0
        raw = math.log(1 + self.total / df) / self._denominator
        return max(self.floor, min(1.0, raw))


def score_pair(
    left: Record,
    right: Record,
    weights: dict[str, float],
    name_index: "NameFrequencyIndex | None" = None,
    provenance=None,
) -> tuple[float, dict]:
    """Return (score, per-feature detail).

    Weights are renormalized over the features that are actually comparable for this pair.
    Without that, a record with no phone and no email is permanently penalized and will
    never merge with its own duplicate -- which is the single most common way a naive
    matcher under-merges real data.
    """
    features: dict[str, float] = {}
    usable: dict[str, float] = {}

    name_score, key_left, key_right, kind = best_name_match(left, right, provenance)
    features["name"] = name_score
    if kind and kind != "legal-legal":
        # Recorded per pair so a merge driven by a trading-name match is visible in
        # merged_pairs.csv rather than having to be inferred.
        features["name_match_via"] = kind
    name_weight = weights.get("name", 0.0)
    if name_index is not None:
        discount = name_index.multiplier(key_left, key_right)
        if discount < 1.0:
            features["name_frequency_discount"] = round(discount, 4)
        name_weight *= discount
    usable["name"] = name_weight

    if left.address and right.address:
        features["address"] = 0.35 * token_set_ratio(left.address, right.address) + 0.65 * sequence_ratio(
            left.address, right.address
        )
        usable["address"] = weights.get("address", 0.0)

    if left.postcode and right.postcode:
        features["postcode"] = 1.0 if left.postcode == right.postcode else 0.0
        usable["postcode"] = weights.get("postcode", 0.0)

    if left.phone and right.phone:
        features["phone"] = 1.0 if left.phone == right.phone else 0.0
        usable["phone"] = weights.get("phone", 0.0)

    # Role addresses (info@, sales@) are shared legitimately across unrelated contacts.
    # Scoring on them manufactures false merges, so they are excluded as a feature.
    if (
        left.email
        and right.email
        and left.email_flag != "role"
        and right.email_flag != "role"
    ):
        features["email"] = 1.0 if left.email == right.email else 0.0
        usable["email"] = weights.get("email", 0.0)

    total_weight = sum(usable.values())
    if total_weight <= 0:
        return 0.0, features

    score = sum(features[k] * usable[k] for k in usable) / total_weight
    return round(score, 4), features


# ---------------------------------------------------------------------------
# blocking
# ---------------------------------------------------------------------------

def block_keys(record: Record, strategies: list[str]) -> set[str]:
    """Candidate-generation keys. A pair is only ever scored if it shares a key.

    Multiple strategies are unioned so a single dirty field cannot hide a duplicate: if the
    postcode is wrong the phone block may still catch it, and vice versa.
    """
    keys: set[str] = set()
    for strategy in strategies:
        if strategy == "postcode_name4":
            for key in record.name_keys:
                if record.postcode and len(key) >= 4:
                    keys.add(f"pn4:{record.postcode}:{key[:4]}")
        elif strategy == "name_key":
            for key in record.name_keys:
                if key:
                    keys.add(f"nk:{key}")
        elif strategy == "phone":
            if record.phone:
                keys.add(f"ph:{record.phone}")
        elif strategy == "email":
            if record.email and record.email_flag != "role":
                keys.add(f"em:{record.email}")
        elif strategy == "address_postcode":
            if record.address and record.postcode:
                keys.add(f"ap:{record.postcode}:{record.address[:12]}")
        else:
            raise ValueError(f"unknown blocking strategy: {strategy!r}")
    return keys


def build_blocks(records: list[Record], strategies: list[str], log=print) -> tuple[dict[str, list[int]], list[dict]]:
    blocks: dict[str, list[int]] = {}
    for index, record in enumerate(records):
        for key in block_keys(record, strategies):
            blocks.setdefault(key, []).append(index)

    oversized = []
    usable: dict[str, list[int]] = {}
    for key, members in blocks.items():
        if len(members) < 2:
            continue
        if len(members) > MAX_BLOCK_SIZE:
            oversized.append({"block_key": key, "size": len(members)})
            continue
        usable[key] = members

    if oversized:
        oversized.sort(key=lambda item: item["size"], reverse=True)
        log(
            f"  WARNING: {len(oversized)} block(s) exceeded {MAX_BLOCK_SIZE} records and were "
            f"skipped; largest was {oversized[0]['size']:,} ({oversized[0]['block_key']}). "
            "These are reported in oversized_blocks.csv and need a blocking-rule decision, "
            "not a silent skip."
        )
    return usable, oversized


# ---------------------------------------------------------------------------
# clustering
# ---------------------------------------------------------------------------

class UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))
        self.rank = [0] * size

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]   # path halving
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1


@dataclass
class Verdict:
    accepted: bool
    value: float | None      # the measured cohesion, or None when not evaluated
    reason: str


class CohesionGuard:
    """Decides whether two clusters may be joined, rather than trusting one good pair.

    Union-find takes the transitive closure of accepted pairs: A-B and B-C also merges A-C,
    which was never scored. Every cross-cluster pair is therefore scored here before the
    union is allowed, and the weakest (or mean) must clear the floor.

    Scores are memoized across the whole run, so a pair already compared during blocking
    costs nothing to re-check.
    """

    def __init__(
        self, records, weights, name_index, settings, floor: float, provenance=None
    ) -> None:
        self.records = records
        self.weights = weights
        self.name_index = name_index
        self.provenance = provenance
        self.settings = settings
        self.floor = floor
        self._cache: dict[tuple[int, int], float] = {}
        self.evaluations = 0
        self.cross_pairs_scored = 0

    def prime(self, pairs: dict) -> None:
        """Seed the cache with pairs already scored during blocking."""
        for pair, (score, _detail) in pairs.items():
            self._cache[pair] = score

    def score(self, i: int, j: int) -> float:
        key = (i, j) if i < j else (j, i)
        cached = self._cache.get(key)
        if cached is None:
            cached, _ = score_pair(
                self.records[key[0]], self.records[key[1]], self.weights, self.name_index,
                self.provenance,
            )
            self._cache[key] = cached
            self.cross_pairs_scored += 1
        return cached

    def evaluate(self, left: list[int], right: list[int]) -> Verdict:
        if not self.settings.enabled:
            return Verdict(True, None, "cohesion_disabled")

        self.evaluations += 1
        combined = len(left) + len(right)
        limit = self.settings.max_cluster_size
        if limit and combined > limit:
            return Verdict(False, None, f"would_exceed_max_cluster_size_{limit}")

        cross = len(left) * len(right)
        if cross > self.settings.max_cross_pairs:
            # Refuse rather than sample. A union this large that cannot be verified is
            # exactly the case where a silent guess is most expensive, and it lands in
            # rejected_unions.csv for a human instead.
            return Verdict(False, None, f"too_many_cross_pairs_{cross}")

        scores = [self.score(a, b) for a in left for b in right]
        if not scores:                                  # pragma: no cover - defensive
            return Verdict(True, None, "no_cross_pairs")

        value = min(scores) if self.settings.mode == "min" else sum(scores) / len(scores)
        value = round(value, 4)
        if value >= self.floor:
            return Verdict(True, value, "ok")
        return Verdict(False, value, f"{self.settings.mode}_cross_pair_below_floor")


def survivor_index(records: list[Record], members: list[int]) -> int:
    """Survivorship rule, stated in one place.

    Most complete record wins; ties broken by most recent date, then by lowest source id so
    the outcome is deterministic across runs. Determinism matters more than it sounds -- a
    client re-running the migration must get the same survivors.
    """
    # Sorted rather than max() so the "lowest source id" leg of the tie-break reads as what
    # it is. Descending on completeness and date, ascending on id.
    # A record with no date is not "the most recent": it sorts after every dated record, as
    # it does under `date_value DESC` in sql/03_exact_duplicates.sql.
    ordered = sorted(
        members,
        key=lambda i: (
            -records[i].completeness,
            not records[i].date_value,
            _desc_str(records[i].date_value),
            records[i].source_id,
        ),
    )
    return ordered[0]


def _desc_str(value: str) -> tuple:
    """Sort key that orders strings descending inside an otherwise-ascending tuple."""
    return tuple(-ord(c) for c in value)


# ---------------------------------------------------------------------------
# main entry point
# ---------------------------------------------------------------------------

def load_records(profile: Profile) -> list[Record]:
    conn = connect(profile)
    rows = conn.execute(
        "SELECT source_id, name_key, name_key_alt, address, city, state, postcode, phone, "
        "email, email_flag, date_value, completeness FROM normalized"
    ).fetchall()
    conn.close()
    return [Record(*tuple(row)) for row in rows]


def run(profile: Profile, log=print) -> dict:
    records = load_records(profile)
    out = output_dir(profile)
    log(f"  {len(records):,} records loaded")

    blocks, oversized = build_blocks(records, profile.blocking, log=log)
    log(f"  {len(blocks):,} usable blocks from strategies {profile.blocking}")

    weights = profile.weights.as_dict()
    merge_t, review_t = profile.merge_threshold, profile.review_threshold

    provenance = profile.name_provenance
    if provenance.enabled and records and any(r.name_key_alt for r in records):
        log(
            "  name-provenance weighting ON: legal-legal "
            f"x{provenance.legal_to_legal}, legal-dba x{provenance.legal_to_dba}, "
            f"dba-dba x{provenance.dba_to_dba}"
        )
    elif not provenance.enabled:
        log("  name-provenance weighting OFF -- a trading-name match counts as a legal one")

    name_index = NameFrequencyIndex(records, profile.name_frequency)
    if name_index.enabled:
        discounted = sum(
            1 for key, count in name_index.counts.items()
            if count > name_index.min_records
        )
        log(
            f"  name-frequency discounting ON (begins above {name_index.min_records} records, "
            f"floor {name_index.floor}): {discounted:,} of {len(name_index.counts):,} distinct "
            "names discounted"
        )
    else:
        log("  name-frequency discounting OFF")

    scored_pairs: dict[tuple[int, int], tuple[float, dict]] = {}
    comparisons = 0
    for members in blocks.values():
        for a_pos in range(len(members)):
            for b_pos in range(a_pos + 1, len(members)):
                i, j = members[a_pos], members[b_pos]
                pair = (i, j) if i < j else (j, i)
                if pair in scored_pairs:
                    continue
                comparisons += 1
                score, detail = score_pair(
                    records[pair[0]], records[pair[1]], weights, name_index, provenance
                )
                if score >= review_t:
                    scored_pairs[pair] = (score, detail)

    log(f"  {comparisons:,} pair comparisons; {len(scored_pairs):,} scored at or above {review_t}")

    guard = CohesionGuard(
        records, weights, name_index, profile.cohesion, profile.cohesion_floor, provenance
    )
    guard.prime(scored_pairs)
    if profile.cohesion.enabled:
        log(
            f"  cluster cohesion ON (mode={profile.cohesion.mode}, "
            f"floor={profile.cohesion_floor}): every cross-cluster pair is scored before a "
            "union is allowed"
        )
    else:
        log("  cluster cohesion OFF -- clusters are the raw transitive closure of merged pairs")

    uf = UnionFind(len(records))
    # Tracked alongside union-find because the guard needs the full membership of both
    # clusters, which find() alone does not give.
    membership: dict[int, list[int]] = {index: [index] for index in range(len(records))}

    merged_pairs = []
    review_pairs = []
    rejected_unions = []

    for (i, j), (score, detail) in sorted(scored_pairs.items(), key=lambda kv: -kv[1][0]):
        row = {
            "left_id": records[i].source_id,
            "right_id": records[j].source_id,
            "score": score,
            "left_name": records[i].name_key or records[i].name_key_alt,
            "right_name": records[j].name_key or records[j].name_key_alt,
            "left_address": records[i].address,
            "right_address": records[j].address,
            "postcode": records[i].postcode,
            **{f"f_{k}": (round(v, 4) if isinstance(v, (int, float)) else v)
               for k, v in detail.items()},
        }

        if score < merge_t:
            row["decision"] = ""      # for the human to fill in: merge / keep / unsure
            review_pairs.append(row)
            continue

        root_left, root_right = uf.find(i), uf.find(j)
        if root_left == root_right:
            # Already in one cluster via a stronger pair; nothing to verify.
            merged_pairs.append(row)
            continue

        verdict = guard.evaluate(membership[root_left], membership[root_right])
        row["cluster_cohesion"] = "" if verdict.value is None else verdict.value
        if verdict.accepted:
            uf.union(i, j)
            new_root = uf.find(i)
            joined = membership.pop(root_left) + membership.pop(root_right)
            membership[new_root] = joined
            merged_pairs.append(row)
        else:
            # The pair itself looked like a match; joining their clusters did not. Kept out
            # of the merge and surfaced -- this file is the list of merges that would have
            # been wrong.
            row["rejected_reason"] = verdict.reason
            row["left_cluster_size"] = len(membership[root_left])
            row["right_cluster_size"] = len(membership[root_right])
            row["decision"] = ""
            rejected_unions.append(row)

    clusters: dict[int, list[int]] = {}
    for index in range(len(records)):
        clusters.setdefault(uf.find(index), []).append(index)
    multi = {root: members for root, members in clusters.items() if len(members) > 1}

    if profile.cohesion.enabled:
        log(
            f"  cohesion: {guard.evaluations:,} unions evaluated, "
            f"{len(rejected_unions):,} refused, "
            f"{guard.cross_pairs_scored:,} extra cross-pairs scored"
        )

    survivors: dict[str, str] = {}
    cluster_rows = []
    for root, members in multi.items():
        keep = survivor_index(records, members)
        for index in members:
            survivors[records[index].source_id] = records[keep].source_id
        cluster_rows.append(
            {
                "cluster_id": f"c{root}",
                "size": len(members),
                "survivor_id": records[keep].source_id,
                "survivor_name": records[keep].name_key or records[keep].name_key_alt,
                "survivor_completeness": records[keep].completeness,
                "merged_ids": ";".join(records[i].source_id for i in members if i != keep),
            }
        )
    cluster_rows.sort(key=lambda r: -r["size"])

    removable = sum(len(m) - 1 for m in multi.values())
    log(
        f"  {len(multi):,} fuzzy clusters covering {sum(len(m) for m in multi.values()):,} "
        f"records; {removable:,} records removable"
    )
    log(f"  {len(review_pairs):,} pairs in the review band [{review_t}, {merge_t}) -- NOT merged")
    if rejected_unions:
        log(
            f"  {len(rejected_unions):,} pairs scored above {merge_t} but were refused by the "
            "cohesion check -> rejected_unions.csv"
        )

    _write_csv(rejected_unions, out / "rejected_unions.csv")
    _write_csv(merged_pairs, out / "merged_pairs.csv")
    _write_csv(review_pairs, out / "match_review.csv")
    _write_csv(cluster_rows, out / "clusters.csv")
    _write_csv(oversized, out / "oversized_blocks.csv")
    (out / "survivors.json").write_text(json.dumps(survivors, indent=0), encoding="utf-8")

    summary = {
        "records": len(records),
        "blocking": profile.blocking,
        "comparisons": comparisons,
        "merge_threshold": merge_t,
        "review_threshold": review_t,
        "weights": weights,
        "name_frequency": profile.name_frequency.as_dict(),
        "name_provenance": profile.name_provenance.as_dict(),
        "cohesion": {
            **profile.cohesion.as_dict(),
            "resolved_floor": profile.cohesion_floor,
            "unions_evaluated": guard.evaluations,
            "unions_refused": len(rejected_unions),
            "extra_cross_pairs_scored": guard.cross_pairs_scored,
        },
        "distinct_names": len(name_index.counts),
        "pairs_merged": len(merged_pairs),
        "pairs_in_review_band": len(review_pairs),
        "unions_refused_by_cohesion": len(rejected_unions),
        "clusters": len(multi),
        "records_in_clusters": sum(len(m) for m in multi.values()),
        "records_removable": removable,
        "records_after_dedupe": len(records) - removable,
        "oversized_blocks": len(oversized),
        "max_block_size": MAX_BLOCK_SIZE,
    }
    (out / "dedupe.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    log(f"  wrote {out / 'dedupe.json'}")
    return summary


def _write_csv(rows: list[dict], path: Path) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


# ---------------------------------------------------------------------------
# measuring the rule
# ---------------------------------------------------------------------------

def _cluster_map(profile: Profile) -> dict[str, str]:
    """source_id -> cluster label, for every record in a multi-record cluster.

    Singletons are absent, which is harmless: they form no pairs.

    Read back from clusters.csv rather than recomputed, so the thing being measured is the
    artifact that was actually shipped.
    """
    path = output_dir(profile) / "clusters.csv"
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        raise FileNotFoundError(f"{path} not found or empty -- run the 'dedupe' step first")

    assignment: dict[str, str] = {}
    with path.open("r", newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            label = row["cluster_id"]
            assignment[row["survivor_id"]] = label
            for merged in filter(None, row["merged_ids"].split(";")):
                assignment[merged] = label
    return assignment


def _pairs_within_groups(groups: dict[str, list[str]]) -> set[frozenset]:
    pairs: set[frozenset] = set()
    for members in groups.values():
        if len(members) < 2:
            continue
        for a_pos in range(len(members)):
            for b_pos in range(a_pos + 1, len(members)):
                pairs.add(frozenset((members[a_pos], members[b_pos])))
    return pairs


def score_against_ground_truth(profile: Profile, truth_column: str, log=print) -> dict:
    """Measure the match rule against a held-out column that identifies the real entity.

    This is only honest if the column is genuinely held out. ``truth_column`` must be mapped
    as ``passthrough`` in the profile, which means it is carried through the migration but is
    never a blocking key and never a scoring feature -- so a good result here is not the rule
    grading its own homework. The check below enforces that rather than trusting it.

    Metrics are pairwise: of all record pairs the rule merged, what share genuinely belong
    together (precision), and of all pairs that genuinely belong together, what share did the
    rule find (recall). Pairwise is the right unit because it is what a client feels -- one
    bad merge is one wrongly-combined customer.
    """
    role = profile.columns.get(truth_column)
    if role is None:
        raise ValueError(
            f"{truth_column!r} is not mapped in the profile, so it is not carried into the "
            "database and cannot be used as ground truth"
        )
    if role != "passthrough":
        raise ValueError(
            f"{truth_column!r} is mapped as role {role!r}. Ground truth must be mapped as "
            "'passthrough' or the measurement is circular: the rule would be scored against "
            "a column it was allowed to match on."
        )

    conn = connect(profile)
    # Column names in `raw` were made SQL-safe on load; apply the same transformation.
    from .load_db import safe_column

    # Keyed on the resolved _source_id, which is what clusters.csv holds. The source's own id
    # column repeats where the export repeated a primary key, which would turn each repeat
    # into a one-record "pair" that can never be predicted (a phantom missed duplicate) and
    # drop every real pair involving the suffixed record.
    rows = conn.execute(
        f'SELECT _source_id AS sid, "{safe_column(truth_column)}" AS truth FROM raw'
    ).fetchall()
    conn.close()

    truth_groups: dict[str, list[str]] = {}
    for row in rows:
        sid, truth = (row["sid"] or "").strip(), (row["truth"] or "").strip()
        if not sid or not truth:
            continue
        truth_groups.setdefault(truth, []).append(sid)

    predicted = _cluster_map(profile)
    predicted_groups: dict[str, list[str]] = {}
    for sid, label in predicted.items():
        predicted_groups.setdefault(label, []).append(sid)

    # Restrict predictions to records that carry a truth value, so rows with no truth value
    # cannot distort the denominators.
    known = {sid for members in truth_groups.values() for sid in members}
    truth_pairs = {p for p in _pairs_within_groups(truth_groups)}
    predicted_pairs = {
        p for p in _pairs_within_groups(predicted_groups) if all(sid in known for sid in p)
    }

    true_positive = len(predicted_pairs & truth_pairs)
    false_positive = len(predicted_pairs - truth_pairs)
    false_negative = len(truth_pairs - predicted_pairs)

    precision = true_positive / (true_positive + false_positive) if predicted_pairs else 0.0
    recall = true_positive / (true_positive + false_negative) if truth_pairs else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0

    result = {
        "truth_column": truth_column,
        "truth_groups": len(truth_groups),
        "truth_pairs": len(truth_pairs),
        "predicted_pairs": len(predicted_pairs),
        "true_positive_pairs": true_positive,
        "false_positive_pairs": false_positive,
        "false_negative_pairs": false_negative,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "merge_threshold": profile.merge_threshold,
        "review_threshold": profile.review_threshold,
        "blocking": profile.blocking,
    }

    out = output_dir(profile)
    (out / "match_accuracy.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    log(f"  ground truth column: {truth_column} ({len(truth_groups):,} real entities)")
    log(f"  truth pairs {len(truth_pairs):,} | predicted pairs {len(predicted_pairs):,}")
    log(f"  precision {precision:.1%}  recall {recall:.1%}  F1 {f1:.3f}")
    log(f"  false merges {false_positive:,} | missed duplicates {false_negative:,}")
    log(f"  wrote {out / 'match_accuracy.json'}")
    return result


def score_against_labels(profile: Profile, labels_path: Path, log=print) -> dict:
    """Measure the review band against a human's decisions.

    Expects ``match_review.csv`` with the ``decision`` column filled in as merge / keep
    (anything else is treated as undecided and excluded). This is how the threshold gets
    tuned for a client whose data has no ground-truth column: label 100 pairs, see where the
    score cuts cleanly, move the threshold there.
    """
    if not labels_path.exists():
        raise FileNotFoundError(f"labels file not found: {labels_path}")

    buckets: dict[str, dict[str, int]] = {}
    labelled = merges = keeps = 0
    with labels_path.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            decision = (row.get("decision") or "").strip().lower()
            if decision not in ("merge", "keep"):
                continue
            labelled += 1
            merges += decision == "merge"
            keeps += decision == "keep"
            try:
                score = float(row.get("score") or 0)
            except ValueError:
                continue
            bucket = f"{int(score * 20) / 20:.2f}"
            entry = buckets.setdefault(bucket, {"merge": 0, "keep": 0})
            entry[decision] += 1

    if not labelled:
        raise ValueError(
            f"{labels_path} contained no rows with decision=merge or decision=keep. "
            "Fill in the 'decision' column and re-run."
        )

    band_rows = []
    for bucket in sorted(buckets, reverse=True):
        entry = buckets[bucket]
        total = entry["merge"] + entry["keep"]
        band_rows.append(
            {
                "score_from": bucket,
                "labelled": total,
                "true_matches": entry["merge"],
                "non_matches": entry["keep"],
                "precision_if_merged_here": round(entry["merge"] / total, 4) if total else 0.0,
            }
        )

    result = {
        "labels_file": str(labels_path),
        "pairs_labelled": labelled,
        "labelled_merge": merges,
        "labelled_keep": keeps,
        "by_score_band": band_rows,
        "current_merge_threshold": profile.merge_threshold,
    }

    out = output_dir(profile)
    (out / "review_accuracy.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    log(f"  {labelled:,} pairs labelled ({merges:,} merge / {keeps:,} keep)")
    for row in band_rows:
        log(
            f"    score >= {row['score_from']}: {row['labelled']:>4} labelled, "
            f"precision {row['precision_if_merged_here']:.1%}"
        )
    log(f"  wrote {out / 'review_accuracy.json'}")
    return result


def load_summary(profile: Profile) -> dict:
    path = output_dir(profile) / "dedupe.json"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found -- run the 'dedupe' step first")
    return json.loads(path.read_text(encoding="utf-8"))
