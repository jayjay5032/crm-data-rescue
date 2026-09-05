-- Finding 3b: the headline duplicate numbers.
--
-- One row. This is the number that goes in the executive summary, and the reason it is a
-- separate query is that the report must not compute anything itself -- if a number appears
-- in the deliverable, a committed query produced it.
--
-- 'inflation_pct' is the finding stated the way a client feels it: how much their record
-- count overstates the number of real organizations. Every per-customer metric they have
-- is wrong by roughly this much.

WITH keyed AS (
    SELECT
        source_id,
        name_key || '|' || address || '|' || postcode AS identity_key,
        name_key
    FROM normalized
    WHERE name_key <> '' AND address <> ''
),
sizes AS (
    SELECT identity_key, COUNT(*) AS group_size
    FROM keyed
    GROUP BY identity_key
)
SELECT
    (SELECT COUNT(*) FROM normalized)                                   AS total_records,
    (SELECT COUNT(*) FROM keyed)                                        AS matchable_records,
    (SELECT COUNT(*) FROM normalized WHERE name_key = '')               AS unmatchable_no_name,
    (SELECT COUNT(*) FROM normalized WHERE address = '')                AS unmatchable_no_address,
    (SELECT COUNT(*) FROM sizes)                                        AS distinct_identities,
    (SELECT COUNT(*) FROM sizes WHERE group_size > 1)                   AS identities_with_duplicates,
    (SELECT COALESCE(SUM(group_size - 1), 0) FROM sizes WHERE group_size > 1)
                                                                        AS exact_duplicate_records,
    (SELECT MAX(group_size) FROM sizes)                                 AS largest_group,
    ROUND(
        100.0 * (SELECT COALESCE(SUM(group_size - 1), 0) FROM sizes WHERE group_size > 1)
        / NULLIF((SELECT COUNT(*) FROM keyed), 0), 2
    )                                                                   AS inflation_pct;
