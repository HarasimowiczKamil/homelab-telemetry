-- Compression policies
ALTER TABLE metric_samples SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'metric_id',
    timescaledb.compress_orderby = 'time DESC'
);

SELECT add_compression_policy(
    'metric_samples',
    INTERVAL '14 days',
    if_not_exists => TRUE
);

SELECT add_retention_policy(
    'metric_samples',
    INTERVAL '90 days',
    if_not_exists => TRUE
);

ALTER TABLE events SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'source, device',
    timescaledb.compress_orderby = 'time DESC'
);

SELECT add_compression_policy(
    'events',
    INTERVAL '30 days',
    if_not_exists => TRUE
);

-- Continuous Aggregate: 1-hour rollups (includes sum_val for exact weighted daily avg)
CREATE MATERIALIZED VIEW IF NOT EXISTS metric_samples_1h
WITH (timescaledb.continuous) AS
SELECT
    time_bucket('1 hour', time) AS bucket,
    metric_id,
    avg(value) AS avg_val,
    min(value) AS min_val,
    max(value) AS max_val,
    sum(value) AS sum_val,
    first(value, time) AS first_val,
    last(value, time) AS last_val,
    count(*) AS sample_count
FROM metric_samples
GROUP BY 1, 2
WITH NO DATA;

SELECT add_continuous_aggregate_policy(
    'metric_samples_1h',
    start_offset => INTERVAL '3 hours',
    end_offset => INTERVAL '1 minute',
    schedule_interval => INTERVAL '15 minutes',
    if_not_exists => TRUE
);

-- Hierarchical Continuous Aggregate: 1-day rollups built on top of 1h
CREATE MATERIALIZED VIEW IF NOT EXISTS metric_samples_1d
WITH (timescaledb.continuous) AS
SELECT
    time_bucket('1 day', bucket) AS bucket,
    metric_id,
    SUM(sum_val) / NULLIF(SUM(sample_count), 0) AS avg_val,
    MIN(min_val) AS min_val,
    MAX(max_val) AS max_val,
    SUM(sum_val) AS sum_val,
    first(first_val, bucket) AS first_val,
    last(last_val, bucket) AS last_val,
    SUM(sample_count) AS sample_count
FROM metric_samples_1h
GROUP BY 1, 2
WITH NO DATA;

SELECT add_continuous_aggregate_policy(
    'metric_samples_1d',
    start_offset => INTERVAL '3 days',
    end_offset => INTERVAL '1 hour',
    schedule_interval => INTERVAL '1 hour',
    if_not_exists => TRUE
);

-- Least-privilege grants
GRANT SELECT, INSERT, UPDATE ON metrics_catalog, metric_samples, events TO ingest_writer;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO ingest_writer;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO grafana_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT ON TABLES TO grafana_reader;
