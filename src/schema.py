"""Source profiles: the only place client-specific knowledge is allowed to live.

A profile is a JSON file declaring where the data comes from, which of its columns play which
canonical role, and how the match rule should be tuned. `src/` reads profiles; it never
contains dataset-specific branching. Onboarding a client is writing one of these files.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from pathlib import Path

# Canonical roles the pipeline understands. A column mapped to an unlisted role is still
# carried through the migration -- it is just not normalized or used for matching.
KNOWN_ROLES = frozenset(
    {
        "id",          # source system primary key. Required.
        "org_name",    # legal/registered name of an organization
        "dba",         # trading / doing-business-as name
        "person_name",
        "address",
        "city",
        "state",
        "postcode",
        "phone",
        "email",
        "date",        # the record's own date, used for survivorship
        "parent_id",   # foreign key to another record in this dataset, for orphan checks
        "passthrough",
    }
)


class ProfileError(ValueError):
    """Raised for a profile that cannot be used. Fail loudly and early, at load time."""


@dataclass
class MatchWeights:
    """Weights for the pair scorer. Must sum to something > 0; normalized at use.

    Defaults are tuned for organization records. Person-record datasets usually want
    name weighted lower and email weighted much higher.
    """

    name: float = 0.45
    address: float = 0.30
    postcode: float = 0.10
    phone: float = 0.10
    email: float = 0.05

    def as_dict(self) -> dict[str, float]:
        return {
            "name": self.name,
            "address": self.address,
            "postcode": self.postcode,
            "phone": self.phone,
            "email": self.email,
        }


@dataclass
class NameFrequency:
    """Inverse-frequency discounting of the name feature.

    A name shared by hundreds of records is weak evidence of identity; a name held by two
    records is strong evidence. This scales down the *weight* of the name feature (rather
    than its score) as the name gets more common, so the remaining weight shifts onto
    address, postcode, phone and email instead of simply lowering every score.

    ``min_records_to_discount`` is the point at which discounting begins -- below it a name
    is treated as fully distinctive. ``floor`` stops a very common name from being discounted
    into irrelevance, because a matching name is never *zero* evidence.

    **Off by default, deliberately.** Whether it helps depends on what a common name means in
    a given dataset, and that is not knowable in advance:

      * generic names shared by unrelated businesses ("Express Inc", "ABC Cleaning") -- it
        helps, and this is the case it was built for;
      * large legitimate chains with hundreds of records under one name -- it hurts, because
        frequency there is evidence of a big customer rather than of an uninformative name.

    On the Chicago sample it is the second case, and enabling it costs far more recall than
    it buys precision (measured in the README). Turn it on, measure with ``score-truth`` or
    ``score-review``, keep it only if the numbers improve. Do not turn it on because it
    sounds principled.
    """

    enabled: bool = False
    min_records_to_discount: int = 3
    floor: float = 0.25

    def as_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "min_records_to_discount": self.min_records_to_discount,
            "floor": self.floor,
        }


@dataclass
class NameProvenance:
    """How much a name match is worth, depending on *which* name fields agreed.

    ``best_name_match`` compares the legal and trading names of both records and takes the
    best pair. Untuned, that treats "their trading names are identical" as exactly as strong
    as "their registered legal names are identical" -- and those are not the same evidence.
    Franchises are the clearest case: two unrelated companies both trading as a well-known
    brand share a trading name and nothing else.

    Applied to the name **score**, not its weight -- deliberately the opposite choice from
    :class:`NameFrequency`. A common name is *uninformative*, so there the right move is to
    hand influence to the other fields. A trading-name match is *informative but weaker*, so
    here the right move is to discount the evidence itself and let it fall short of the merge
    threshold on its own.

    Factors are multipliers in [0, 1]. ``legal_to_legal`` is normally left at 1.0 and the
    others tuned below it. The defaults are the first point at which both sample policies
    reach their plateau, chosen from a sweep rather than by taste; anything below them
    measures identically, so the setting is not delicate.
    """

    enabled: bool = True
    legal_to_legal: float = 1.0
    legal_to_dba: float = 0.80
    dba_to_dba: float = 0.70

    def factor(self, kind_a: str, kind_b: str) -> float:
        if not self.enabled:
            return 1.0
        if kind_a == "legal" and kind_b == "legal":
            return self.legal_to_legal
        if kind_a == "dba" and kind_b == "dba":
            return self.dba_to_dba
        return self.legal_to_dba

    def as_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "legal_to_legal": self.legal_to_legal,
            "legal_to_dba": self.legal_to_dba,
            "dba_to_dba": self.dba_to_dba,
        }


@dataclass
class Cohesion:
    """Constraint on what a *cluster* is allowed to look like, not just a pair.

    Union-find takes the transitive closure of accepted pairs: merge A-B and B-C and you
    have also merged A-C, which was never scored and may not resemble a match at all. One
    record whose trading name bridges two unrelated name groups can therefore pull both into
    a single cluster. On the Chicago sample that accounted for roughly 34,000 of 35,123
    false merges under company-level matching -- far more than any scoring change could
    reach, because the offending pairs were never scored in the first place.

    So before two clusters are joined, every cross-cluster pair is scored and the weakest
    (``mode="min"``) or the average (``mode="mean"``) must clear ``floor``. A union that
    fails is refused and written to ``rejected_unions.csv`` with its reason -- which is a
    useful artifact in itself, being the list of merges that would have been wrong.

    ``floor`` defaults to the profile's ``review_threshold``: everything sharing a cluster
    should be at least similar enough to have been worth a human's attention.
    """

    enabled: bool = True
    mode: str = "min"
    floor: float | None = None
    max_cluster_size: int = 0        # 0 = no limit
    max_cross_pairs: int = 40_000    # refuse rather than spend forever verifying

    def as_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "floor": self.floor,
            "max_cluster_size": self.max_cluster_size,
            "max_cross_pairs": self.max_cross_pairs,
        }


@dataclass
class Profile:
    name: str
    source: dict
    columns: dict[str, str]          # source column -> canonical role
    merge_threshold: float = 0.92    # at or above: merged automatically
    review_threshold: float = 0.80   # between review and merge: human decides
    weights: MatchWeights = field(default_factory=MatchWeights)
    name_frequency: NameFrequency = field(default_factory=NameFrequency)
    name_provenance: NameProvenance = field(default_factory=NameProvenance)
    cohesion: Cohesion = field(default_factory=Cohesion)
    blocking: list[str] = field(default_factory=lambda: ["postcode_name4", "phone"])
    dayfirst: bool = False
    default_country: str = "1"
    notes: str = ""
    path: Path | None = None

    # -- derived views over the column map -------------------------------------------

    def columns_for(self, role: str) -> list[str]:
        return [col for col, r in self.columns.items() if r == role]

    def first_column_for(self, role: str) -> str | None:
        cols = self.columns_for(role)
        return cols[0] if cols else None

    @property
    def id_column(self) -> str:
        col = self.first_column_for("id")
        if col is None:  # pragma: no cover - guarded in validate()
            raise ProfileError("profile has no column mapped to role 'id'")
        return col

    @property
    def name_columns(self) -> list[str]:
        """Name-ish columns in matching priority order.

        Both the legal name and the trading name matter: Chicago's file has
        'NORTHWEST TOWING AND RECOVERY INC.' doing business as 'CHICAGO NORTHWEST TOWING',
        and a CRM will contain each of those as a separate record for the same company.
        """
        return self.columns_for("org_name") + self.columns_for("dba") + self.columns_for("person_name")

    @property
    def all_columns(self) -> list[str]:
        return list(self.columns.keys())

    def options(self) -> dict:
        return {"dayfirst": self.dayfirst, "default_country": self.default_country}

    @property
    def cohesion_floor(self) -> float:
        """Resolved cohesion floor: explicit if set, otherwise the review threshold."""
        if self.cohesion.floor is not None:
            return self.cohesion.floor
        return self.review_threshold

    # -- validation ------------------------------------------------------------------

    def validate(self) -> None:
        if not self.name or not self.name.replace("-", "").replace("_", "").isalnum():
            raise ProfileError(f"profile name must be a safe slug, got {self.name!r}")

        unknown = {r for r in self.columns.values() if r not in KNOWN_ROLES}
        if unknown:
            raise ProfileError(
                f"unknown role(s) {sorted(unknown)}; known roles are {sorted(KNOWN_ROLES)}"
            )

        if not self.columns_for("id"):
            raise ProfileError("exactly one column must be mapped to role 'id'")
        if len(self.columns_for("id")) > 1:
            raise ProfileError(
                f"multiple columns mapped to 'id': {self.columns_for('id')}. "
                "Composite keys must be concatenated upstream, so that the reconciliation "
                "report can tie one destination row to one source row."
            )
        if not self.name_columns:
            raise ProfileError(
                "no name-ish column mapped. Map at least one of org_name / dba / person_name"
            )

        if not 0 < self.review_threshold <= self.merge_threshold <= 1:
            raise ProfileError(
                "thresholds must satisfy 0 < review_threshold <= merge_threshold <= 1, got "
                f"review={self.review_threshold} merge={self.merge_threshold}"
            )

        if sum(self.weights.as_dict().values()) <= 0:
            raise ProfileError("match weights must sum to more than zero")

        nf = self.name_frequency
        if nf.min_records_to_discount < 1:
            raise ProfileError(
                "name_frequency.min_records_to_discount must be at least 1, got "
                f"{nf.min_records_to_discount}"
            )
        if not 0 <= nf.floor <= 1:
            raise ProfileError(
                f"name_frequency.floor must be between 0 and 1, got {nf.floor}"
            )

        np_ = self.name_provenance
        for label in ("legal_to_legal", "legal_to_dba", "dba_to_dba"):
            value = getattr(np_, label)
            if not 0 <= value <= 1:
                raise ProfileError(
                    f"name_provenance.{label} must be between 0 and 1, got {value}"
                )

        co = self.cohesion
        if co.mode not in ("min", "mean"):
            raise ProfileError(
                f"cohesion.mode must be 'min' or 'mean', got {co.mode!r}"
            )
        if co.floor is not None and not 0 <= co.floor <= 1:
            raise ProfileError(
                f"cohesion.floor must be between 0 and 1 (or null to inherit "
                f"review_threshold), got {co.floor}"
            )
        if co.max_cluster_size < 0:
            raise ProfileError("cohesion.max_cluster_size must be 0 (no limit) or positive")
        if co.max_cross_pairs < 1:
            raise ProfileError("cohesion.max_cross_pairs must be at least 1")

        kind = self.source.get("kind")
        if kind not in ("socrata", "csv_url", "local"):
            raise ProfileError(
                f"source.kind must be one of socrata / csv_url / local, got {kind!r}"
            )
        if kind in ("socrata", "csv_url") and not self.source.get("url"):
            raise ProfileError(f"source.kind={kind} requires source.url")
        if kind == "local" and not self.source.get("path"):
            raise ProfileError("source.kind=local requires source.path")


def _build(cls, data: dict, section: str):
    """Construct a settings dataclass from JSON, tolerating annotation keys.

    Keys beginning with an underscore are ignored, so a profile can carry the reasoning for
    a setting next to the setting itself ("_why": "disabled after measurement, see README").
    That has proved worth more than tidiness: a tuning knob with no record of why it is where
    it is gets changed back by the next person. Any *other* unrecognized key is an error --
    a typo'd setting that is silently ignored is how a match rule quietly stops doing what
    the profile says it does.
    """
    known = {f.name for f in fields(cls)}
    supplied = {k: v for k, v in data.items() if not k.startswith("_")}
    unknown = sorted(set(supplied) - known)
    if unknown:
        raise ProfileError(
            f"unknown key(s) {unknown} in '{section}'; valid keys are {sorted(known)}"
        )
    return cls(**supplied)


def load_profile(path: str | Path) -> Profile:
    path = Path(path)
    if not path.exists():
        raise ProfileError(f"profile not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProfileError(f"{path} is not valid JSON: {exc}") from exc

    weights = _build(MatchWeights, data.get("weights", {}), "weights")
    name_frequency = _build(NameFrequency, data.get("name_frequency", {}), "name_frequency")
    name_provenance = _build(
        NameProvenance, data.get("name_provenance", {}), "name_provenance"
    )
    cohesion = _build(Cohesion, data.get("cohesion", {}), "cohesion")
    profile = Profile(
        name=data.get("name", path.stem),
        source=data.get("source", {}),
        columns=data.get("columns", {}),
        merge_threshold=float(data.get("merge_threshold", 0.92)),
        review_threshold=float(data.get("review_threshold", 0.80)),
        weights=weights,
        name_frequency=name_frequency,
        name_provenance=name_provenance,
        cohesion=cohesion,
        blocking=data.get("blocking", ["postcode_name4", "phone"]),
        dayfirst=bool(data.get("dayfirst", False)),
        default_country=str(data.get("default_country", "1")),
        notes=data.get("notes", ""),
        path=path,
    )
    profile.validate()
    return profile


def output_dir(profile: Profile, root: str | Path = "output") -> Path:
    directory = Path(root) / profile.name
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def cache_dir(profile: Profile, root: str | Path = "data/raw") -> Path:
    directory = Path(root) / profile.name
    directory.mkdir(parents=True, exist_ok=True)
    return directory
