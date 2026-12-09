-- Latest sample per metric enriched with catalog metadata
CREATE OR REPLACE VIEW v_latest_metrics AS
SELECT
    c.metric_id,
    c.source,
    c.device,
    c.metric,
    c.metric_type,
    c.unit,
    c.tags,
    s.time,
    s.value
FROM metrics_catalog c
LEFT JOIN LATERAL (
    SELECT time, value
    FROM metric_samples ms
    WHERE ms.metric_id = c.metric_id
    ORDER BY time DESC
    LIMIT 1
) s ON TRUE;

-- Hourly delta for monotonic counter metrics (e.g. energy_kwh) with counter-reset handling
CREATE OR REPLACE VIEW v_counter_hourly AS
WITH ordered AS (
    SELECT
        h.bucket,
        h.metric_id,
        c.source,
        c.device,
        c.metric,
        c.unit,
        h.first_val,
        h.last_val,
        LAG(h.last_val) OVER (PARTITION BY h.metric_id ORDER BY h.bucket) AS prev_last_val
    FROM metric_samples_1h h
    JOIN metrics_catalog c ON c.metric_id = h.metric_id
    WHERE c.metric_type = 'counter'
)
SELECT
    bucket,
    metric_id,
    source,
    device,
    metric,
    unit,
    CASE
        WHEN prev_last_val IS NULL THEN GREATEST(last_val - first_val, 0)
        WHEN last_val >= prev_last_val THEN last_val - prev_last_val
        ELSE GREATEST(last_val, 0)
    END AS delta,
    last_val AS cumulative_val
FROM ordered;

GRANT SELECT ON v_latest_metrics, v_counter_hourly TO grafana_reader;
GRANT SELECT ON v_latest_metrics, v_counter_hourly TO ingest_writer;
