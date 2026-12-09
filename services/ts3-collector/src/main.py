from __future__ import annotations

import json
import logging
import math
import os
import random
import signal
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt

from .parser import Ts3Snapshot
from .ts3_client import Ts3CollectorClient

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("ts3-collector")

HEARTBEAT_FILE = Path("/tmp/ts3-collector.healthy")


def touch_heartbeat() -> None:
    try:
        HEARTBEAT_FILE.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def mock_snapshot(now: datetime | None = None) -> Ts3Snapshot:
    dt = now or datetime.now(timezone.utc)
    hour_frac = dt.hour + dt.minute / 60.0
    # Smooth daily curve peaking around 20:00 UTC
    base = 7.0 + 6.0 * math.sin(((hour_frac - 14.0) / 24.0) * 2.0 * math.pi)
    clients = max(0, int(round(base + random.uniform(-1.0, 1.0))))
    channels = min(clients, max(0, int(math.ceil(clients / 3.0)))) if clients > 0 else 0
    return Ts3Snapshot(clients_online=clients, query_clients_online=1, channels_occupied=channels)


class Ts3CollectorService:
    def __init__(self) -> None:
        self.mqtt_host = os.getenv("MQTT_HOST", "mosquitto")
        self.mqtt_port = int(os.getenv("MQTT_PORT", "1883"))
        self.mqtt_user = os.getenv("MQTT_USER", "ts3_collector")
        self.mqtt_password = os.getenv("MQTT_PASSWORD", "")

        self.device = os.getenv("TS3_DEVICE_NAME", "main")
        self.poll_interval = float(os.getenv("TS3_POLL_INTERVAL_SECONDS", "60"))
        self.mock_mode = os.getenv("TS3_MOCK", "false").strip().lower() in {"1", "true", "yes"}

        sid_raw = os.getenv("TS3_SID", "").strip()
        voice_port_raw = os.getenv("TS3_VOICE_PORT", "9987").strip()

        self.ts3_client = Ts3CollectorClient(
            host=os.getenv("TS3_HOST", "51.75.241.59"),
            port=int(os.getenv("TS3_PORT", "10011")),
            protocol=os.getenv("TS3_PROTOCOL", "tcp"),
            username=os.getenv("TS3_QUERY_USER", ""),
            password=os.getenv("TS3_QUERY_PASS", ""),
            voice_port=int(voice_port_raw) if voice_port_raw else None,
            sid=int(sid_raw) if sid_raw else None,
            collect_channels=os.getenv("TS3_COLLECT_CHANNELS", "true").strip().lower() in {"1", "true", "yes"},
        )

        self._stop_event = threading.Event()
        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=os.getenv("MQTT_CLIENT_ID", "homelab-ts3-collector"),
        )
        if self.mqtt_user:
            self._client.username_pw_set(self.mqtt_user, self.mqtt_password)
        self._client.reconnect_delay_set(min_delay=2, max_delay=60)

    def _publish(self, metric: str, value: float, unit: str, ts: datetime, metric_type: str = "gauge") -> None:
        topic = f"telemetry/ts3/{self.device}/{metric}"
        payload = json.dumps(
            {
                "value": value,
                "ts": ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                "type": metric_type,
                "unit": unit,
                "tags": {"mock": self.mock_mode},
            },
            separators=(",", ":"),
        )
        info = self._client.publish(topic, payload, qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            logger.warning("MQTT publish returned rc=%s for %s", info.rc, topic)

    def stop(self, *_: Any) -> None:
        logger.info("Shutdown requested")
        self._stop_event.set()

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)

        self._client.connect_async(self.mqtt_host, self.mqtt_port, keepalive=60)
        self._client.loop_start()

        backoff = 15.0
        max_backoff = 300.0

        logger.info(
            "Starting TS3 collector (mock=%s, protocol=%s, target=%s:%d, interval=%.1fs)",
            self.mock_mode,
            self.ts3_client.protocol,
            self.ts3_client.host,
            self.ts3_client.port,
            self.poll_interval,
        )

        try:
            while not self._stop_event.is_set():
                touch_heartbeat()
                now = datetime.now(timezone.utc)
                started = time.monotonic()

                try:
                    snap = mock_snapshot(now) if self.mock_mode else self.ts3_client.collect()
                    duration_ms = round((time.monotonic() - started) * 1000.0, 2)

                    self._publish("clients_online", float(snap.clients_online), "users", now)
                    if snap.channels_occupied is not None:
                        self._publish("channels_occupied", float(snap.channels_occupied), "channels", now)
                    self._publish("collector_up", 1.0, "", now)
                    self._publish("scrape_duration_ms", duration_ms, "ms", now)

                    logger.info(
                        "Collected TS3 stats: clients_online=%d channels_occupied=%s duration_ms=%.1f",
                        snap.clients_online,
                        snap.channels_occupied,
                        duration_ms,
                    )
                    backoff = 15.0
                    sleep_for = self.poll_interval
                except Exception as exc:
                    duration_ms = round((time.monotonic() - started) * 1000.0, 2)
                    logger.error("TS3 scrape failed (%s); backing off %.0fs", exc, backoff)
                    self._publish("collector_up", 0.0, "", now)
                    self._publish("scrape_duration_ms", duration_ms, "ms", now)
                    sleep_for = max(self.poll_interval, backoff)
                    backoff = min(backoff * 2.0, max_backoff)

                self._stop_event.wait(sleep_for)
        finally:
            self._client.loop_stop()
            self._client.disconnect()
            logger.info("TS3 collector stopped cleanly")


def main() -> None:
    Ts3CollectorService().run()


if __name__ == "__main__":
    main()
