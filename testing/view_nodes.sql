USE tpcc_bpg_testing;

SELECT replica_localities, count(*) AS ranges
FROM [SHOW RANGES FROM DATABASE tpcc_bpg_testing]
GROUP BY replica_localities ORDER BY replica_localities;

-- Group the loaded customer rows by the keys listed in placement.sql.
SELECT CASE WHEN c_w_id = 1 OR (c_w_id, c_d_id) = (2, 9)
            THEN 'site=1' ELSE 'site=2' END AS planned_site,
       count(*) AS customers
FROM customer GROUP BY planned_site ORDER BY planned_site;

-- Read two customer records and look up the physical primary-key range for each.
SELECT c.c_w_id, c.c_d_id, c.c_id, c.c_first, c.c_last, r.replica_localities
FROM customer AS c CROSS JOIN [SHOW RANGE FROM TABLE customer FOR ROW (1, 1, 1)] AS r
WHERE (c.c_w_id, c.c_d_id, c.c_id) = (1, 1, 1)
UNION ALL
SELECT c.c_w_id, c.c_d_id, c.c_id, c.c_first, c.c_last, r.replica_localities
FROM customer AS c CROSS JOIN [SHOW RANGE FROM TABLE customer FOR ROW (2, 1, 1)] AS r
WHERE (c.c_w_id, c.c_d_id, c.c_id) = (2, 1, 1)
ORDER BY c_w_id;
