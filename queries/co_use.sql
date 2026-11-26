-- LUMI native schema. Bind the two exact dependency names, then the maximum number of witnesses.
-- Read the two numeric IDs once and test the stored body lists without expanding every edge.
SELECT caller.name AS theorem_name, module.name AS module_name
FROM lumi_nodes AS first_dep
CROSS JOIN lumi_nodes AS second_dep
JOIN lumi_deps AS body
  ON list_contains(body.value_ids, first_dep.id)
 AND list_contains(body.value_ids, second_dep.id)
JOIN lumi_nodes AS caller ON caller.id = body.src
LEFT JOIN lumi_modules AS module ON module.id = caller.module_id
WHERE first_dep.name = ?
  AND second_dep.name = ?
  AND caller.kind = 'thm'
ORDER BY caller.name
LIMIT ?;
