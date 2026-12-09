#!/usr/bin/env bash
set -euo pipefail

: "${INGEST_WRITER_PASSWORD:?INGEST_WRITER_PASSWORD must be set}"
: "${GRAFANA_READER_PASSWORD:?GRAFANA_READER_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 \
  --username "${POSTGRES_USER}" \
  --dbname "${POSTGRES_DB}" \
  -v ingest_pw="${INGEST_WRITER_PASSWORD}" \
  -v grafana_pw="${GRAFANA_READER_PASSWORD}" <<'EOSQL'
SELECT format('CREATE ROLE ingest_writer LOGIN PASSWORD %L', :'ingest_pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ingest_writer')\gexec

SELECT format('CREATE ROLE grafana_reader LOGIN PASSWORD %L', :'grafana_pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grafana_reader')\gexec

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO ingest_writer;
GRANT USAGE ON SCHEMA public TO grafana_reader;
EOSQL
