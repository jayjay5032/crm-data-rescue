-- Finding 1: field completeness.
--
-- "What percentage of records actually have a usable value in each field."
-- This is the first thing to show a client, because it is the finding they can verify
-- against their own intuition in ten seconds, which buys credibility for the rest.
--
-- Reads the long-format `flags` table, so it works for any profile without modification:
-- the roles present are whatever the profile mapped.

WITH per_role AS (
    SELECT
        role,
        column_name,
        COUNT(*)                                             AS records,
        SUM(CASE WHEN flag = 'missing' THEN 1 ELSE 0 END)    AS missing,
        SUM(CASE WHEN flag = 'ok' THEN 1 ELSE 0 END)         AS clean,
        SUM(CASE WHEN flag NOT IN ('missing', 'ok') THEN 1 ELSE 0 END) AS repaired_or_suspect
    FROM flags
    GROUP BY role, column_name
)
SELECT
    role,
    column_name,
    records,
    missing,
    ROUND(100.0 * missing / NULLIF(records, 0), 2)              AS missing_pct,
    clean,
    repaired_or_suspect,
    ROUND(100.0 * (records - missing) / NULLIF(records, 0), 2)  AS populated_pct,
    -- Rank worst-first so the report's ordering is decided in SQL, not in a spreadsheet.
    RANK() OVER (ORDER BY 1.0 * missing / NULLIF(records, 0) DESC) AS severity_rank
FROM per_role
ORDER BY missing_pct DESC, role;
