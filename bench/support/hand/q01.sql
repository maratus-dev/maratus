SELECT opened_at::DATE AS day, count(DISTINCT number) AS incidents_opened
FROM read_parquet('{data}/incident_event_log.parquet')
WHERE opened_at >= DATE '2016-04-11' AND opened_at < DATE '2016-04-18'
GROUP BY 1
ORDER BY 1;
