-- Finding 2: format violations.
--
-- Every non-'ok', non-'missing' normalization outcome, grouped and named. These are the
-- rows that would either fail a destination-system import or land in it wrong, so the count
-- here is a direct estimate of "how many records break on migration day".
--
-- The distinction that matters to a client: 'missing' is a data-entry problem they already
-- know about; everything in this list is a problem they do not know about.

WITH violations AS (
    SELECT role, column_name, flag, COUNT(*) AS records
    FROM flags
    WHERE flag NOT IN ('ok', 'missing')
    GROUP BY role, column_name, flag
),
totals AS (
    SELECT COUNT(DISTINCT source_id) AS total_records FROM flags
)
SELECT
    v.role,
    v.column_name,
    v.flag,
    v.records,
    ROUND(100.0 * v.records / NULLIF(t.total_records, 0), 3) AS pct_of_records,
    -- Share of all violations, so the report can say "these three account for 90% of it".
    ROUND(100.0 * v.records / NULLIF(SUM(v.records) OVER (), 0), 2) AS pct_of_violations,
    SUM(v.records) OVER (ORDER BY v.records DESC
                         ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running_total
FROM violations v
CROSS JOIN totals t
ORDER BY v.records DESC;
