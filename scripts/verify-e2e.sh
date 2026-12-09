#!/usr/bin/env bash
set -euo pipefail

COMPOSE="docker compose -f docker-compose.test.yml"

cleanup() {
  ${COMPOSE} down -v >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "[1/7] Generating test Mosquitto passwd file..."
./scripts/init-mosquitto-auth.sh mosquitto/config/passwd

echo "[2/7] Starting E2E stack with TS3_MOCK=true..."
TS3_POLL_INTERVAL_SECONDS=2 ${COMPOSE} up -d --build

echo "[3/7] Waiting for mock samples to flow into TimescaleDB..."
sleep 12

echo "[4/7] Verifying anonymous MQTT connection is rejected..."
if ${COMPOSE} exec -T mosquitto mosquitto_pub -h 127.0.0.1 -p 1883 -t telemetry/test/anon/x -m '{"value":1}' >/dev/null 2>&1; then
  echo "FAIL: Anonymous MQTT publish succeeded!"
  exit 1
fi
echo "OK: Anonymous MQTT rejected."

echo "[5/7] Verifying TimescaleDB schema, samples, compression policy, and CAGG refresh..."
${COMPOSE} exec -T timescaledb psql -U postgres -d telemetry -v ON_ERROR_STOP=1 <<'SQL'
SELECT count(*) AS catalog_rows FROM metrics_catalog WHERE source = 'ts3';
SELECT count(*) AS sample_rows FROM metric_samples;
SELECT hypertable_name FROM timescaledb_information.hypertables WHERE hypertable_name IN ('metric_samples', 'events');
SELECT job_id, proc_name FROM timescaledb_information.jobs WHERE proc_name = 'policy_compression';
CALL refresh_continuous_aggregate('metric_samples_1h', NULL, NULL);
SELECT count(*) AS cagg_1h_rows FROM metric_samples_1h;
SQL

echo "[6/7] Verifying grafana_reader is strictly read-only..."
${COMPOSE} exec -T -e PGPASSWORD=test_grafana_pw timescaledb \
  psql -U grafana_reader -d telemetry -c "SELECT count(*) FROM v_latest_metrics;" >/dev/null
if ${COMPOSE} exec -T -e PGPASSWORD=test_grafana_pw timescaledb \
  psql -U grafana_reader -d telemetry -c "DELETE FROM metric_samples;" >/dev/null 2>&1; then
  echo "FAIL: grafana_reader was able to DELETE!"
  exit 1
fi
echo "OK: grafana_reader is read-only."

echo "[7/7] Verifying Grafana health, datasource, and TS3 Overview dashboard..."
curl -fsS http://127.0.0.1:3000/api/health | grep -q '"database": "ok"'
curl -fsS -u admin:test_grafana_admin http://127.0.0.1:3000/api/datasources | grep -q '"uid":"timescaledb"'
curl -fsS -u admin:test_grafana_admin http://127.0.0.1:3000/api/dashboards/uid/ts3-overview | grep -q 'TS3 Overview'

echo "ALL E2E CHECKS PASSED!"
