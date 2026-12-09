# Dodawanie nowych źródeł metryk (Smart Home, liczniki prądu, serwery)

## 1. Standardowy kontrakt MQTT (dla własnych kolektorów)
Publikuj JSON na topic `telemetry/<source>/<device>/<metric>`:
```json
{
  "value": 142.5,
  "ts": "2026-12-09T16:00:00Z",
  "type": "gauge",
  "unit": "W",
  "tags": {"room": "salon"}
}
```
- `type`: `gauge` (wartość chwilowa, np. moc `W`, temperatura, liczba graczy) lub `counter` (wartość narastająca, np. energia `kWh` — automatycznie dostępna w widoku `v_counter_hourly`).
- `ts`: opcjonalny (domyślnie bieżący czas UTC).

## 2. Zewnętrzne urządzenia (Shelly, Tasmota, Zigbee2MQTT)
Dodaj regułę w `services/ingestor/config/mappings.yaml` (lub w ConfigMapie `telemetry-ingestor-config` zarządzanej przez rolę Ansible `roles/telemetry` w `data.nolifer.pl`), a następnie zrestartuj `deployment/ingestor`.
