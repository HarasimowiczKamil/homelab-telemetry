from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

VALID_METRIC_TYPES = {"gauge", "counter"}


@dataclass(frozen=True)
class SampleRecord:
    source: str
    device: str
    metric: str
    metric_type: str
    unit: str
    value: float
    timestamp: datetime
    tags: dict[str, Any] = field(default_factory=dict)


def parse_timestamp(raw_ts: Any, now: datetime | None = None) -> datetime:
    if raw_ts is None or raw_ts == "":
        return now or datetime.now(timezone.utc)
    if isinstance(raw_ts, (int, float)):
        return datetime.fromtimestamp(float(raw_ts), tz=timezone.utc)
    if isinstance(raw_ts, str):
        normalized = raw_ts.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    raise ValueError(f"Unsupported timestamp format: {raw_ts!r}")


def mqtt_topic_matches(pattern: str, topic: str) -> bool:
    p_parts = pattern.split("/")
    t_parts = topic.split("/")

    for i, p_part in enumerate(p_parts):
        if p_part == "#":
            return True
        if i >= len(t_parts):
            return False
        if p_part != "+" and p_part != t_parts[i]:
            return False

    return len(p_parts) == len(t_parts)


def extract_json_path(data: Any, path: str) -> Any:
    current = data
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


class MessageMapper:
    """Maps incoming MQTT messages (standard telemetry/# and custom YAML rules) to SampleRecords."""

    def __init__(self, mappings: list[dict[str, Any]] | None = None) -> None:
        self.mappings: list[dict[str, Any]] = mappings or []

    @classmethod
    def from_yaml(cls, path: str | Path) -> "MessageMapper":
        file_path = Path(path)
        if not file_path.exists():
            logger.warning("Mappings file %s not found; using standard telemetry/# contract only.", file_path)
            return cls([])
        with file_path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        mappings = raw.get("mappings") or []
        if not isinstance(mappings, list):
            raise ValueError("mappings.yaml must contain a 'mappings' list")
        return cls(mappings)

    def subscription_topics(self) -> list[str]:
        topics = ["telemetry/+/+/+"]
        for rule in self.mappings:
            pattern = rule.get("topic_pattern")
            if pattern and pattern not in topics:
                topics.append(pattern)
        return topics

    def map_message(
        self,
        topic: str,
        payload: bytes | str,
        now: datetime | None = None,
    ) -> list[SampleRecord]:
        text = payload.decode("utf-8", errors="strict").strip() if isinstance(payload, bytes) else payload.strip()
        if not text:
            return []

        parts = topic.split("/")
        if len(parts) == 4 and parts[0] == "telemetry":
            return self._map_standard(parts[1], parts[2], parts[3], text, now=now)

        results: list[SampleRecord] = []
        for rule in self.mappings:
            pattern = rule.get("topic_pattern", "")
            if pattern and mqtt_topic_matches(pattern, topic):
                results.extend(self._map_rule(rule, parts, text, now=now))
        return results

    def _map_standard(
        self,
        source: str,
        device: str,
        metric: str,
        text: str,
        now: datetime | None = None,
    ) -> list[SampleRecord]:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning("Invalid JSON on standard topic telemetry/%s/%s/%s: %s", source, device, metric, exc)
            return []

        if not isinstance(data, dict) or "value" not in data:
            logger.warning("Missing 'value' field on telemetry/%s/%s/%s", source, device, metric)
            return []

        try:
            value = float(data["value"])
        except (TypeError, ValueError):
            logger.warning("Non-numeric value %r on telemetry/%s/%s/%s", data.get("value"), source, device, metric)
            return []

        metric_type = str(data.get("type", "gauge")).lower()
        if metric_type not in VALID_METRIC_TYPES:
            logger.warning("Invalid metric type %r on telemetry/%s/%s/%s", metric_type, source, device, metric)
            return []

        unit = str(data.get("unit", ""))
        tags = data.get("tags") if isinstance(data.get("tags"), dict) else {}

        try:
            ts = parse_timestamp(data.get("ts"), now=now)
        except ValueError as exc:
            logger.warning("Invalid timestamp on telemetry/%s/%s/%s: %s", source, device, metric, exc)
            return []

        return [
            SampleRecord(
                source=source,
                device=device,
                metric=metric,
                metric_type=metric_type,
                unit=unit,
                value=value,
                timestamp=ts,
                tags=tags,
            )
        ]

    def _map_rule(
        self,
        rule: dict[str, Any],
        topic_parts: list[str],
        text: str,
        now: datetime | None = None,
    ) -> list[SampleRecord]:
        source = str(rule["source"])
        if "device_from_topic_index" in rule:
            idx = int(rule["device_from_topic_index"])
            if idx >= len(topic_parts):
                return []
            device = topic_parts[idx]
        else:
            device = str(rule.get("device", "default"))

        fmt = str(rule.get("payload_format", "json")).lower()
        ts = now or datetime.now(timezone.utc)

        if fmt == "raw_float":
            try:
                value = float(text)
            except ValueError:
                logger.warning("Non-numeric raw_float payload %r for rule %s", text, rule.get("topic_pattern"))
                return []
            metric_type = str(rule.get("metric_type", "gauge")).lower()
            if metric_type not in VALID_METRIC_TYPES:
                return []
            return [
                SampleRecord(
                    source=source,
                    device=device,
                    metric=str(rule["metric"]),
                    metric_type=metric_type,
                    unit=str(rule.get("unit", "")),
                    value=value,
                    timestamp=ts,
                    tags=dict(rule.get("tags") or {}),
                )
            ]

        if fmt == "json":
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                logger.warning("Invalid JSON payload for rule %s", rule.get("topic_pattern"))
                return []

            records: list[SampleRecord] = []
            for field_cfg in rule.get("fields", []):
                raw_val = extract_json_path(data, field_cfg["json_path"])
                if raw_val is None:
                    continue
                try:
                    value = float(raw_val)
                except (TypeError, ValueError):
                    continue
                metric_type = str(field_cfg.get("metric_type", "gauge")).lower()
                if metric_type not in VALID_METRIC_TYPES:
                    continue
                records.append(
                    SampleRecord(
                        source=source,
                        device=device,
                        metric=str(field_cfg["metric"]),
                        metric_type=metric_type,
                        unit=str(field_cfg.get("unit", "")),
                        value=value,
                        timestamp=ts,
                        tags=dict(field_cfg.get("tags") or {}),
                    )
                )
            return records

        return []
