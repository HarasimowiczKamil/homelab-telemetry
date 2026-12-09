CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS metrics_catalog (
    metric_id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source TEXT NOT NULL,
    device TEXT NOT NULL,
    metric TEXT NOT NULL,
    metric_type TEXT NOT NULL CHECK (metric_type IN ('gauge', 'counter')),
    unit TEXT NOT NULL DEFAULT '',
    tags JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source, device, metric)
);

CREATE TABLE IF NOT EXISTS metric_samples (
    time TIMESTAMPTZ NOT NULL,
    metric_id INTEGER NOT NULL REFERENCES metrics_catalog(metric_id),
    value DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (metric_id, time)
);

SELECT create_hypertable(
    'metric_samples',
    by_range('time', INTERVAL '7 days'),
    if_not_exists => TRUE
);

CREATE TABLE IF NOT EXISTS events (
    time TIMESTAMPTZ NOT NULL,
    source TEXT NOT NULL,
    device TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb
);

SELECT create_hypertable(
    'events',
    by_range('time', INTERVAL '30 days'),
    if_not_exists => TRUE
);

CREATE INDEX IF NOT EXISTS idx_events_source_device_time
    ON events (source, device, time DESC);
