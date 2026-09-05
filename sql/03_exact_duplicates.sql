-- Finding 3: exact duplicates.
--
-- Records identical on the normalized identity triple (name key + address + postcode).
-- These are the uncontroversial duplicates -- no fuzzy matching, no threshold, no judgement.
-- Reported separately from the fuzzy clusters on purpose: a client who distrusts fuzzy
-- matching can still act on this number today, and it makes the fuzzy finding easier to
-- accept because it is clearly additional to something undeniable.
--
-- Uses a window function to pick a survivor per group without a self-join: highest
-- completeness, then most recent date, then lowest id -- the same survivorship rule the
-- dedupe step applies, stated here in SQL so it is reviewable.

WITH keyed AS (
    SELECT
        source_id,
        name_key,
        address,
        postcode,
        completeness,
        date_value,
        name_key || '|' || address || '|' || postcode AS identity_key
    FROM normalized
    WHERE name_key <> ''          -- unmatchable rows are a separate finding, not a duplicate
      AND address <> ''
),
grouped AS (
    SELECT
        identity_key,
        source_id,
        name_key,
        postcode,
        COUNT(*)   OVER (PARTITION BY identity_key) AS group_size,
        ROW_NUMBER() OVER (
            PARTITION BY identity_key
            ORDER BY completeness DESC, date_value DESC, source_id ASC
        ) AS survivor_rank
    FROM keyed
)
SELECT
    identity_key,
    group_size,
    MIN(CASE WHEN survivor_rank = 1 THEN source_id END) AS survivor_id,
    group_size - 1                                      AS records_removable,
    MIN(name_key)                                       AS name_key,
    MIN(postcode)                                       AS postcode
FROM grouped
WHERE group_size > 1
GROUP BY identity_key, group_size
ORDER BY group_size DESC, identity_key
LIMIT 500;
