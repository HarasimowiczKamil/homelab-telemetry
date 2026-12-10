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

from .host_metrics import HostMetricsCollector, HostSnapshot
from .k8s_metrics import K8sAggregate, K8sMetricsCollector, K8sSnapshot
from .service_metrics import ServiceMetricsCollector, ServiceSnapshot, load_service_rules

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("system-collector")

HEARTBEAT_FILE = Path("/tmp/system-collector.healthy")


def touch_heartbeat() -> None:
    try:
        HEARTBEAT_FILE.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def mock_collect(now: datetime) -> tuple[HostSnapshot, list[ServiceSnapshot], K8sSnapshot]:
    phase = (now.minute / 60.0) * 2.0 * math.pi
    cpu = round(22.0 + 10.0 * math.sin(phase) + random.uniform(-2.0, 2.0), 2)
    ram_total = 32 * 1024**3
    ram_used = int(ram_total * (0.45 + 0.05 * math.cos(phase)))
    host = HostSnapshot(
        cpu_usage_pct=max(1.0, cpu),
        cpu_iowait_pct=1.2,
        load_1m=1.45,
        load_5m=1.30,
        load_15m=1.20,
        ram_total_bytes=float(ram_total),
        ram_available_bytes=float(ram_total - ram_used),
        ram_used_bytes=float(ram_used),
        ram_used_pct=round((ram_used / ram_total) * 100.0, 2),
        swap_total_bytes=float(4 * 1024**3),
        swap_used_bytes=float(128 * 1024**2),
        disk_root_total_bytes=float(500 * 1024**3),
        disk_root_used_bytes=float(180 * 1024**3),
        disk_root_used_pct=36.0,
        net_rx_bytes_per_sec=125_000.0,
        net_tx_bytes_per_sec=95_000.0,
        uptime_seconds=864_000.0,
    )
    services = [
        ServiceSnapshot("factorio-green", "supervisor", 0.35, 1_200_000_000, 1),
        ServiceSnapshot("teamspeak", "supervisor", 0.04, 85_000_000, 1),
        ServiceSnapshot("mariadb", "systemd", 0.08, 420_000_000, 1),
    ]
    k8s = K8sSnapshot(
        namespaces={
            "n8n": K8sAggregate(0.18, 850_000_000.0, 4),
            "telemetry": K8sAggregate(0.12, 620_000_000.0, 5),
        },
        workloads={
            ("n8n", "n8n"): K8sAggregate(0.12, 520_000_000.0, 1),
            ("telemetry", "timescaledb"): K8sAggregate(0.08, 410_000_000.0, 1),
        },
    )
    return host, services, k8s


class SystemCollectorService:
    def __init__(self) -> None:
        self.mqtt_host = os.getenv("MQTT_HOST", "mosquitto")
        self.mqtt_port = int(os.getenv("MQTT_PORT", "1883"))
        self.mqtt_user = os.getenv("MQTT_USER", "system_collector")
        self.mqtt_password = os.getenv("MQTT_PASSWORD", "")

        self.host_device = os.getenv("HOST_DEVICE_NAME", "nolifer").replace("/", "-")
        self.poll_interval = float(os.getenv("POLL_INTERVAL_SECONDS", "60"))
        self.mock_mode = os.getenv("SYSTEM_MOCK", "false").strip().lower() in {"1", "true", "yes"}
        self.enable_k8s = os.getenv("ENABLE_K8S_METRICS", "true").strip().lower() in {"1", "true", "yes"}

        proc_root = os.getenv("PROC_ROOT", "/host/proc")
        rootfs_path = os.getenv("ROOTFS_PATH", "/host/rootfs")
        services_cfg = os.getenv("SERVICES_CONFIG_PATH", "/app/config/services.yaml")

        self.host_collector = HostMetricsCollector(proc_root=proc_root, rootfs_path=rootfs_path)
        self.service_collector = ServiceMetricsCollector(
            rules=load_service_rules(services_cfg),
            proc_root=proc_root,
        )
        self.k8s_collector = K8sMetricsCollector(
            api_url=os.getenv("K8S_API_URL", "https://kubernetes.default.svc"),
        )

        self._stop_event = threading.Event()
        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=os.getenv("MQTT_CLIENT_ID", "homelab-system-collector"),
        )
        if self.mqtt_user:
            self._client.username_pw_set(self.mqtt_user, self.mqtt_password)
        self._client.reconnect_delay_set(min_delay=2, max_delay=60)

    def _publish(
        self,
        source: str,
        device: str,
        metric: str,
        value: float,
        unit: str,
        ts: datetime,
        tags: dict[str, Any] | None = None,
        metric_type: str = "gauge",
    ) -> None:
        safe_device = device.replace("/", "-")
        topic = f"telemetry/{source}/{safe_device}/{metric}"
        payload = json.dumps(
            {
                "value": value,
                "ts": ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                "type": metric_type,
                "unit": unit,
                "tags": tags or {},
            },
            separators=(",", ":"),
        )
        info = self._client.publish(topic, payload, qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            logger.warning("MQTT publish returned rc=%s for %s", info.rc, topic)

    def _publish_host(self, snap: HostSnapshot, ts: datetime) -> int:
        tags = {"role": "server", "mock": self.mock_mode}
        metrics: list[tuple[str, float | None, str]] = [
            ("cpu_usage_pct", snap.cpu_usage_pct, "%"),
            ("cpu_iowait_pct", snap.cpu_iowait_pct, "%"),
            ("load_1m", snap.load_1m, ""),
            ("load_5m", snap.load_5m, ""),
            ("load_15m", snap.load_15m, ""),
            ("ram_total_bytes", snap.ram_total_bytes, "B"),
            ("ram_available_bytes", snap.ram_available_bytes, "B"),
            ("ram_used_bytes", snap.ram_used_bytes, "B"),
            ("ram_used_pct", snap.ram_used_pct, "%"),
            ("swap_total_bytes", snap.swap_total_bytes, "B"),
            ("swap_used_bytes", snap.swap_used_bytes, "B"),
            ("disk_root_total_bytes", snap.disk_root_total_bytes, "B"),
            ("disk_root_used_bytes", snap.disk_root_used_bytes, "B"),
            ("disk_root_used_pct", snap.disk_root_used_pct, "%"),
            ("net_rx_bytes_per_sec", snap.net_rx_bytes_per_sec, "B/s"),
            ("net_tx_bytes_per_sec", snap.net_tx_bytes_per_sec, "B/s"),
            ("uptime_seconds", snap.uptime_seconds, "s"),
        ]
        count = 0
        for name, val, unit in metrics:
            if val is None:
                continue
            self._publish("host", self.host_device, name, val, unit, ts, tags=tags)
            count += 1
        return count

    def _publish_services(self, snaps: list[ServiceSnapshot], ts: datetime) -> int:
        count = 0
        for snap in snaps:
            tags = {"manager": snap.manager, "mock": self.mock_mode}
            self._publish("service", snap.name, "cpu_cores", snap.cpu_cores, "cores", ts, tags=tags)
            self._publish("service", snap.name, "ram_rss_bytes", float(snap.ram_rss_bytes), "B", ts, tags=tags)
            self._publish("service", snap.name, "process_count", float(snap.process_count), "processes", ts, tags=tags)
            count += 3
        return count

    def _publish_k8s(self, snap: K8sSnapshot, ts: datetime) -> int:
        count = 0
        for ns, agg in snap.namespaces.items():
            tags = {"namespace": ns, "mock": self.mock_mode}
            self._publish("k8s_ns", ns, "cpu_cores", agg.cpu_cores, "cores", ts, tags=tags)
            self._publish("k8s_ns", ns, "ram_bytes", agg.ram_bytes, "B", ts, tags=tags)
            self._publish("k8s_ns", ns, "pod_count", float(agg.pod_count), "pods", ts, tags=tags)
            count += 3

        for (ns, workload), agg in snap.workloads.items():
            device = f"{ns}.{workload}"
            tags = {"namespace": ns, "workload": workload, "mock": self.mock_mode}
            self._publish("k8s_workload", device, "cpu_cores", agg.cpu_cores, "cores", ts, tags=tags)
            self._publish("k8s_workload", device, "ram_bytes", agg.ram_bytes, "B", ts, tags=tags)
            self._publish("k8s_workload", device, "pod_count", float(agg.pod_count), "pods", ts, tags=tags)
            count += 3
        return count

    def stop(self, *_: Any) -> None:
        logger.info("Shutdown requested")
        self._stop_event.set()

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)

        self._client.connect_async(self.mqtt_host, self.mqtt_port, keepalive=60)
        self._client.loop_start()

        logger.info(
            "Starting system-collector (mock=%s, host=%s, k8s=%s, interval=%.1fs)",
            self.mock_mode,
            self.host_device,
            self.enable_k8s,
            self.poll_interval,
        )

        if not self.mock_mode:
            self.host_collector.prime()
            self.service_collector.prime()
            self._stop_event.wait(1.0)

        backoff = 15.0
        max_backoff = 300.0

        try:
            while not self._stop_event.is_set():
                touch_heartbeat()
                now = datetime.now(timezone.utc)
                started = time.monotonic()

                try:
                    published = 0
                    if self.mock_mode:
                        host_snap, svc_snaps, k8s_snap = mock_collect(now)
                        published += self._publish_host(host_snap, now)
                        published += self._publish_services(svc_snaps, now)
                        published += self._publish_k8s(k8s_snap, now)
                    else:
                        host_snap = self.host_collector.collect()
                        published += self._publish_host(host_snap, now)

                        svc_snaps = self.service_collector.collect()
                        published += self._publish_services(svc_snaps, now)

                        if self.enable_k8s:
                            try:
                                k8s_snap = self.k8s_collector.collect()
                                published += self._publish_k8s(k8s_snap, now)
                            except Exception as k8s_exc:
                                logger.warning("K8s metrics scrape failed: %s", k8s_exc)

                    duration_ms = round((time.monotonic() - started) * 1000.0, 2)
                    self._publish("host", self.host_device, "collector_up", 1.0, "", now, tags={"role": "server"})
                    self._publish("host", self.host_device, "scrape_duration_ms", duration_ms, "ms", now, tags={"role": "server"})
                    logger.info("Published %d system metrics in %.1fms", published + 2, duration_ms)
                    backoff = 15.0
                    sleep_for = self.poll_interval
                except Exception as exc:
                    duration_ms = round((time.monotonic() - started) * 1000.0, 2)
                    logger.error("System scrape failed (%s); backing off %.0fs", exc, backoff)
                    self._publish("host", self.host_device, "collector_up", 0.0, "", now, tags={"role": "server"})
                    self._publish("host", self.host_device, "scrape_duration_ms", duration_ms, "ms", now, tags={"role": "server"})
                    sleep_for = max(self.poll_interval, backoff)
                    backoff = min(backoff * 2.0, max_backoff)

                self._stop_event.wait(sleep_for)
        finally:
            self._client.loop_stop()
            self._client.disconnect()
            logger.info("System collector stopped cleanly")


def main() -> None:
    SystemCollectorService().run()


if __name__ == "__main__":
    main()
