-- Finding 4: orphans, referential breaks, and unmatchable records.
--
-- Three problems a client cannot see in a spreadsheet and which each break a migration in a
-- different way:
--
--   orphan            a record pointing at a parent that does not exist. In a CRM these are
--                     contacts whose company was deleted -- they import successfully and
--                     then sit invisible in the destination, which is worse than failing.
--   self_parent       a record that is its own parent. Import loops or silently truncates.
--   unmatchable       no usable name, so it can neither be de-duplicated nor merged. Every
--                     one of these needs a human decision before migration day.
--   duplicate_pk      the source primary key repeats. Reported because the loader had to
--                     suffix them, and the client's system of record believes they are one.
--
-- Emits one row per problem class with a count, so the report renders it as a table
-- regardless of which classes the profile can detect.

WITH parented AS (
    SELECT source_id, parent_id FROM normalized WHERE parent_id <> ''
),
orphans AS (
    SELECT p.source_id
    FROM parented p
    LEFT JOIN normalized n ON n.source_id = p.parent_id
    WHERE n.source_id IS NULL
),
self_parents AS (
    SELECT source_id FROM parented WHERE parent_id = source_id
),
counted AS (
    SELECT 'orphan' AS issue,
           'record references a parent id that does not exist in this export' AS description,
           (SELECT COUNT(*) FROM orphans) AS records
    UNION ALL
    SELECT 'self_parent',
           'record is its own parent',
           (SELECT COUNT(*) FROM self_parents)
    UNION ALL
    SELECT 'unmatchable_no_name',
           'no usable name after normalization; cannot be matched or merged',
           (SELECT COUNT(*) FROM normalized WHERE name_key = '')
    UNION ALL
    SELECT 'unmatchable_no_address',
           'no usable address; matching falls back to name and postcode alone',
           (SELECT COUNT(*) FROM normalized WHERE address = '')
    UNION ALL
    SELECT 'duplicate_source_pk',
           'source primary key appeared more than once and was suffixed on load',
           (SELECT COUNT(*) FROM normalized WHERE source_id LIKE '%#dup%')
    UNION ALL
    SELECT 'role_email_shared',
           'shared role address (info@, sales@); excluded from match scoring',
           (SELECT COUNT(*) FROM normalized WHERE email_flag = 'role')
)
SELECT
    issue,
    description,
    records,
    ROUND(100.0 * records / NULLIF((SELECT COUNT(*) FROM normalized), 0), 3) AS pct_of_records
FROM counted
ORDER BY records DESC;
