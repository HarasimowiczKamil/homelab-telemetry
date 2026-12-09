# Homelab Telemetry Stack

Lekki system zbierania szeregów czasowych (TimescaleDB + Mosquitto + Python Ingestor + TS3 Collector + Grafana) przeznaczony do wdrożenia w MicroK8s (`data.nolifer.pl`, rola Ansible `roles/telemetry`) z lokalnym środowiskiem testowym E2E.

## Struktura
- `postgres/` — `postgresql.conf` oraz skrypty inicjalizacyjne (`01_roles.sh`, `02_schema.sql`, `03_policies.sql`, `04_views.sql`).
- `mosquitto/` — konfiguracja brokera MQTT (`allow_anonymous false`).
- `services/ingestor/` — subskrybent MQTT -> TimescaleDB (batching, cache `metrics_catalog`, spool SQLite).
- `services/ts3-collector/` — kolektor TeamSpeak 3 (raw TCP `10011` / opcjonalnie SSH `10022`, `TS3_MOCK=true`).
- `grafana/provisioning/` — datasource TimescaleDB i dashboard `TS3 Overview`.
- `scripts/verify-e2e.sh` — lokalny test E2E z `TS3_MOCK=true`.

## Testy
```bash
make test
make verify-e2e
```
