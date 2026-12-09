from datetime import datetime, timezone

from src.mapper import MessageMapper


def test_standard_telemetry_topic_full_payload():
    mapper = MessageMapper()
    payload = '{"value": 12, "ts": "2026-12-09T10:00:00Z", "type": "gauge", "unit": "users", "tags": {"env": "prod"}}'
    records = mapper.map_message("telemetry/ts3/main/clients_online", payload)

    assert len(records) == 1
    rec = records[0]
    assert rec.source == "ts3"
    assert rec.device == "main"
    assert rec.metric == "clients_online"
    assert rec.metric_type == "gauge"
    assert rec.unit == "users"
    assert rec.value == 12.0
    assert rec.timestamp == datetime(2026, 12, 9, 10, 0, 0, tzinfo=timezone.utc)
    assert rec.tags == {"env": "prod"}


def test_standard_telemetry_topic_defaults_timestamp():
    mapper = MessageMapper()
    fixed_now = datetime(2026, 12, 9, 12, 30, 0, tzinfo=timezone.utc)
    records = mapper.map_message("telemetry/ts3/main/collector_up", '{"value": 1}', now=fixed_now)

    assert len(records) == 1
    assert records[0].timestamp == fixed_now
    assert records[0].metric_type == "gauge"
    assert records[0].value == 1.0


def test_standard_telemetry_invalid_payloads_ignored():
    mapper = MessageMapper()
    assert mapper.map_message("telemetry/ts3/main/clients_online", "not-json") == []
    assert mapper.map_message("telemetry/ts3/main/clients_online", '{"unit": "users"}') == []
    assert mapper.map_message("telemetry/ts3/main/clients_online", '{"value": "abc"}') == []
    assert mapper.map_message("telemetry/ts3/main/clients_online", '{"value": 1, "type": "histogram"}') == []


def test_custom_mapping_shelly_raw_float():
    mapper = MessageMapper(
        [
            {
                "topic_pattern": "shellies/+/emeter/0/power",
                "source": "shelly",
                "device_from_topic_index": 1,
                "metric": "power_w",
                "metric_type": "gauge",
                "unit": "W",
                "payload_format": "raw_float",
            }
        ]
    )
    records = mapper.map_message("shellies/licznik-glowny/emeter/0/power", "342.5")
    assert len(records) == 1
    assert records[0].source == "shelly"
    assert records[0].device == "licznik-glowny"
    assert records[0].metric == "power_w"
    assert records[0].value == 342.5


def test_custom_mapping_tasmota_nested_json():
    mapper = MessageMapper(
        [
            {
                "topic_pattern": "tele/+/SENSOR",
                "source": "tasmota",
                "device_from_topic_index": 1,
                "payload_format": "json",
                "fields": [
                    {"json_path": "ENERGY.Power", "metric": "power_w", "metric_type": "gauge", "unit": "W"},
                    {"json_path": "ENERGY.Total", "metric": "energy_kwh", "metric_type": "counter", "unit": "kWh"},
                ],
            }
        ]
    )
    payload = '{"Time":"2026-12-09T10:00:00","ENERGY":{"Total":123.45,"Power":88}}'
    records = mapper.map_message("tele/gniazdko-biuro/SENSOR", payload)
    assert len(records) == 2
    by_metric = {r.metric: r for r in records}
    assert by_metric["power_w"].value == 88.0
    assert by_metric["power_w"].metric_type == "gauge"
    assert by_metric["energy_kwh"].value == 123.45
    assert by_metric["energy_kwh"].metric_type == "counter"
