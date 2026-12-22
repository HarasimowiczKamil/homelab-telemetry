from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt

from .mapper import MessageMapper, SampleRecord
from .spool import SqliteSpool
from .writer import TimescaleWriter

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("ingestor")

HEARTBEAT_FILE = Path("/tmp/ingestor.healthy")


def touch_heartbeat() -> None:
    try:
        HEARTBEAT_FILE.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


class IngestorService:
    def __init__(self) -> None:
        self.mqtt_host = os.getenv("MQTT_HOST", "mosquitto")
        self.mqtt_port = int(os.getenv("MQTT_PORT", "1883"))
        self.mqtt_user = os.getenv("MQTT_USER", "ingestor")
        self.mqtt_password = os.getenv("MQTT_PASSWORD", "")

        db_host = os.getenv("POSTGRES_HOST", "timescaledb")
        db_port = os.getenv("POSTGRES_PORT", "5432")
        db_name = os.getenv("POSTGRES_DB", "telemetry")
        db_user = os.getenv("POSTGRES_USER", "ingest_writer")
        db_password = os.getenv("POSTGRES_PASSWORD", "")
        dsn = f"host={db_host} port={db_port} dbname={db_name} user={db_user} password={db_password}"

        self.batch_size = int(os.getenv("BATCH_SIZE", "100"))
        self.flush_interval = float(os.getenv("FLUSH_INTERVAL_SECONDS", "5"))
        mappings_path = os.getenv("MAPPINGS_PATH", "/app/config/mappings.yaml")
        spool_path = os.getenv("SPOOL_DB_PATH", "/var/lib/ingestor/spool.db")
        spool_max = int(os.getenv("SPOOL_MAX_RECORDS", "100000"))

        self.mapper = MessageMapper.from_yaml(mappings_path)
        self.spool = SqliteSpool(spool_path, max_records=spool_max)
        self.writer = TimescaleWriter(dsn)

        self._lock = threading.Lock()
        self._buffer: list[SampleRecord] = []
        self._stop_event = threading.Event()
        self._flush_event = threading.Event()
        self._written_total = 0
        self._spooled_total = 0

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=os.getenv("MQTT_CLIENT_ID", "homelab-ingestor"),
        )
        if self.mqtt_user:
            self._client.username_pw_set(self.mqtt_user, self.mqtt_password)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.reconnect_delay_set(min_delay=2, max_delay=60)

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        if reason_code == 0:
            topics = self.mapper.subscription_topics()
            for topic in topics:
                client.subscribe(topic, qos=1)
            logger.info("Connected to MQTT %s:%d; subscribed to %s", self.mqtt_host, self.mqtt_port, topics)
        else:
            logger.error("MQTT connection failed with reason_code=%s", reason_code)

    def _on_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        disconnect_flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        if not self._stop_event.is_set():
            logger.warning("Disconnected from MQTT (reason_code=%s); will reconnect", reason_code)

    def _on_message(self, client: mqtt.Client, userdata: Any, msg: mqtt.MQTTMessage) -> None:
        records = self.mapper.map_message(msg.topic, msg.payload)
        if not records:
            return
        should_flush = False
        with self._lock:
            self._buffer.extend(records)
            if len(self._buffer) >= self.batch_size:
                should_flush = True
        if should_flush:
            self._flush_event.set()

    def flush(self) -> None:
        with self._lock:
            if not self._buffer:
                batch: list[SampleRecord] = []
            else:
                batch = self._buffer
                self._buffer = []

        if batch:
            try:
                written = self.writer.write_batch(batch)
                self._written_total += written
            except Exception as exc:
                logger.warning("TimescaleDB write failed (%s); spooling %d records", exc, len(batch))
                self.spool.push(batch)
                self._spooled_total += len(batch)
                return

        self._drain_spool()

    def _drain_spool(self) -> None:
        while not self._stop_event.is_set():
            pending = self.spool.peek_batch(limit=500)
            if not pending:
                return
            ids = [row_id for row_id, _ in pending]
            records = [rec for _, rec in pending]
            try:
                written = self.writer.write_batch(records)
                self.spool.delete_ids(ids)
                self._written_total += written
                logger.info("Drained %d records from spool (remaining: %d)", written, self.spool.count())
            except Exception as exc:
                logger.warning("Spool drain paused; TimescaleDB still unavailable: %s", exc)
                return

    def stop(self, *_: Any) -> None:
        logger.info("Shutdown requested")
        self._stop_event.set()
        self._flush_event.set()

    def _is_mqtt_thread_alive(self) -> bool:
        thread = getattr(self._client, "_thread", None)
        return thread is not None and thread.is_alive()

    def run(self) -> int:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)

        self._client.connect_async(self.mqtt_host, self.mqtt_port, keepalive=60)
        self._client.loop_start()

        exit_code = 0
        last_status = time.monotonic()
        try:
            while not self._stop_event.is_set():
                if not self._is_mqtt_thread_alive():
                    logger.error("MQTT network thread is not alive; exiting for restart")
                    exit_code = 1
                    break
                touch_heartbeat()
                self.flush()
                if time.monotonic() - last_status >= 60:
                    logger.info(
                        "Status: written_total=%d spooled_total=%d spool_pending=%d",
                        self._written_total,
                        self._spooled_total,
                        self.spool.count(),
                    )
                    last_status = time.monotonic()
                self._flush_event.wait(self.flush_interval)
                self._flush_event.clear()
        finally:
            self._client.loop_stop()
            self._client.disconnect()
            self.flush()
            self.writer.close()
            self.spool.close()
            logger.info("Ingestor stopped (exit_code=%d)", exit_code)
        return exit_code


def main() -> None:
    sys.exit(IngestorService().run())


if __name__ == "__main__":
    main()
