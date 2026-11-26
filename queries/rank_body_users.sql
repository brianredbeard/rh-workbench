-- Bind a candidate module prefix, a caller module prefix, and a top-k limit.
-- Count distinct direct body users of definitions and opaques. Use narrow
-- literal prefixes; top-k limits the output, not the scoped aggregation.
WITH candidates AS (
    SELECT n.id, n.name, m.name AS module_name
    FROM lumi_nodes n JOIN lumi_modules m ON m.id = n.module_id
    WHERE starts_with(m.name, ?) AND n.kind IN ('def', 'opaque')
),
scoped_bodies AS MATERIALIZED (
    SELECT d.src, d.value_ids
    FROM lumi_modules m JOIN lumi_nodes n ON n.module_id = m.id
    JOIN lumi_deps d ON d.src = n.id
    WHERE starts_with(m.name, ?) AND n.kind IN ('thm', 'def', 'opaque')
),
body_refs AS (
    SELECT src, unnest(value_ids) AS dst FROM scoped_bodies
)
SELECT c.name, c.module_name, count(DISTINCT r.src) AS body_users
FROM body_refs r JOIN candidates c ON c.id = r.dst
GROUP BY c.id, c.name, c.module_name
ORDER BY body_users DESC, c.name, c.module_name, c.id
LIMIT ?;
