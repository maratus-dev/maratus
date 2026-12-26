WITH c AS (
  SELECT CASE split_part(LastItemPurchased, '_', 1)
           WHEN 'CLEANINGLIQUID' THEN 'Cleaning liquids'
           WHEN 'POWERWASHER' THEN 'Washers'
           WHEN 'EXTENSION' THEN 'Extensions'
           WHEN 'NOZZLE' THEN 'Nozzles'
           ELSE 'Cosmetics' END AS category,
         pid
  FROM read_parquet('{data}/item_purchased.parquet'))
SELECT category,
       count(*) AS purchases,
       count(DISTINCT pid) AS buyers,
       round(count(*) * 1.0 / sum(count(*)) OVER (), 4) AS share_of_purchases
FROM c
GROUP BY category
ORDER BY purchases DESC, category
