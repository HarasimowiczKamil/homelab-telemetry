from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_NET_IGNORE_PREFIXES = (
    "lo",
    "veth",
    "cni",
    "cali",
    "flannel",
    "docker",
    "br-",
    "virbr",
    "vxlan",
    "tunl",
)


@dataclass(frozen=True)
class CpuTimes:
    total: int
    idle: int
    iowait: int


@dataclass(frozen=True)
class HostSnapshot:
    cpu_usage_pct: float | None
    cpu_iowait_pct: float | None
    load_1m: float
    load_5m: float
    load_15m: float
    ram_total_bytes: float
    ram_available_bytes: float
    ram_used_bytes: float
    ram_used_pct: float
    swap_total_bytes: float
    swap_used_bytes: float
    disk_root_total_bytes: float
    disk_root_used_bytes: float
    disk_root_used_pct: float
    net_rx_bytes_per_sec: float | None
    net_tx_bytes_per_sec: float | None
    uptime_seconds: float


def parse_proc_stat(text: str) -> CpuTimes:
    for line in text.splitlines():
        if line.startswith("cpu "):
            parts = line.split()
            values = [int(v) for v in parts[1:]]
            # user, nice, system, idle, iowait, irq, softirq, steal, ...
            idle = values[3] if len(values) > 3 else 0
            iowait = values[4] if len(values) > 4 else 0
            total = sum(values)
            return CpuTimes(total=total, idle=idle, iowait=iowait)
    raise ValueError("Missing aggregate 'cpu ' line in /proc/stat")


def compute_cpu_percentages(prev: CpuTimes, curr: CpuTimes) -> tuple[float, float]:
    total_delta = curr.total - prev.total
    if total_delta <= 0:
        return 0.0, 0.0
    idle_delta = (curr.idle + curr.iowait) - (prev.idle + prev.iowait)
    iowait_delta = curr.iowait - prev.iowait
    busy_delta = max(0, total_delta - max(0, idle_delta))
    usage_pct = round(min(100.0, max(0.0, (busy_delta / total_delta) * 100.0)), 2)
    iowait_pct = round(min(100.0, max(0.0, (max(0, iowait_delta) / total_delta) * 100.0)), 2)
    return usage_pct, iowait_pct


def parse_proc_meminfo(text: str) -> dict[str, int]:
    info: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        fields = rest.strip().split()
        if not fields:
            continue
        try:
            value = int(fields[0])
        except ValueError:
            continue
        unit = fields[1].lower() if len(fields) > 1 else ""
        if unit == "kb":
            value *= 1024
        info[key.strip()] = value
    return info


def parse_proc_loadavg(text: str) -> tuple[float, float, float]:
    parts = text.strip().split()
    if len(parts) < 3:
        raise ValueError(f"Unexpected /proc/loadavg format: {text!r}")
    return float(parts[0]), float(parts[1]), float(parts[2])


def parse_proc_uptime(text: str) -> float:
    parts = text.strip().split()
    if not parts:
        raise ValueError(f"Unexpected /proc/uptime format: {text!r}")
    return float(parts[0])


def parse_proc_net_dev(
    text: str,
    ignore_prefixes: tuple[str, ...] = DEFAULT_NET_IGNORE_PREFIXES,
) -> tuple[int, int]:
    rx_total = 0
    tx_total = 0
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        iface_raw, rest = line.split(":", 1)
        iface = iface_raw.strip()
        if any(iface == p or iface.startswith(p) for p in ignore_prefixes):
            continue
        fields = rest.split()
        if len(fields) < 9:
            continue
        rx_total += int(fields[0])
        tx_total += int(fields[8])
    return rx_total, tx_total


class HostMetricsCollector:
    def __init__(
        self,
        proc_root: str | Path = "/host/proc",
        rootfs_path: str | Path = "/host/rootfs",
        net_ignore_prefixes: tuple[str, ...] = DEFAULT_NET_IGNORE_PREFIXES,
    ) -> None:
        self.proc_root = Path(proc_root)
        self.rootfs_path = Path(rootfs_path)
        self.net_ignore_prefixes = net_ignore_prefixes
        self._prev_cpu: CpuTimes | None = None
        self._prev_net: tuple[int, int, float] | None = None

    def prime(self) -> None:
        """Capture initial CPU and network counters so the first collect() has valid deltas."""
        try:
            self._prev_cpu = parse_proc_stat((self.proc_root / "stat").read_text(encoding="utf-8"))
        except OSError as exc:
            logger.warning("Failed to prime CPU stats: %s", exc)
        try:
            rx, tx = parse_proc_net_dev(
                (self.proc_root / "net" / "dev").read_text(encoding="utf-8"),
                ignore_prefixes=self.net_ignore_prefixes,
            )
            self._prev_net = (rx, tx, time.monotonic())
        except OSError as exc:
            logger.warning("Failed to prime net stats: %s", exc)

    def collect(self, now_monotonic: float | None = None) -> HostSnapshot:
        mono = time.monotonic() if now_monotonic is None else now_monotonic

        curr_cpu = parse_proc_stat((self.proc_root / "stat").read_text(encoding="utf-8"))
        cpu_usage_pct: float | None = None
        cpu_iowait_pct: float | None = None
        if self._prev_cpu is not None:
            cpu_usage_pct, cpu_iowait_pct = compute_cpu_percentages(self._prev_cpu, curr_cpu)
        self._prev_cpu = curr_cpu

        meminfo = parse_proc_meminfo((self.proc_root / "meminfo").read_text(encoding="utf-8"))
        ram_total = float(meminfo.get("MemTotal", 0))
        ram_avail = float(meminfo.get("MemAvailable", meminfo.get("MemFree", 0)))
        ram_used = max(0.0, ram_total - ram_avail)
        ram_used_pct = round((ram_used / ram_total) * 100.0, 2) if ram_total > 0 else 0.0
        swap_total = float(meminfo.get("SwapTotal", 0))
        swap_free = float(meminfo.get("SwapFree", 0))
        swap_used = max(0.0, swap_total - swap_free)

        load_1m, load_5m, load_15m = parse_proc_loadavg(
            (self.proc_root / "loadavg").read_text(encoding="utf-8")
        )
        uptime_seconds = parse_proc_uptime(
            (self.proc_root / "uptime").read_text(encoding="utf-8")
        )

        vfs = os.statvfs(self.rootfs_path)
        disk_total = float(vfs.f_blocks * vfs.f_frsize)
        disk_free = float(vfs.f_bfree * vfs.f_frsize)
        disk_avail = float(vfs.f_bavail * vfs.f_frsize)
        disk_used = max(0.0, disk_total - disk_free)
        usable_total = disk_used + disk_avail
        disk_used_pct = round((disk_used / usable_total) * 100.0, 2) if usable_total > 0 else 0.0

        rx_bytes, tx_bytes = parse_proc_net_dev(
            (self.proc_root / "net" / "dev").read_text(encoding="utf-8"),
            ignore_prefixes=self.net_ignore_prefixes,
        )
        net_rx_rate: float | None = None
        net_tx_rate: float | None = None
        if self._prev_net is not None:
            prev_rx, prev_tx, prev_mono = self._prev_net
            dt = mono - prev_mono
            if dt > 0:
                net_rx_rate = round(max(0.0, (rx_bytes - prev_rx) / dt), 2)
                net_tx_rate = round(max(0.0, (tx_bytes - prev_tx) / dt), 2)
        self._prev_net = (rx_bytes, tx_bytes, mono)

        return HostSnapshot(
            cpu_usage_pct=cpu_usage_pct,
            cpu_iowait_pct=cpu_iowait_pct,
            load_1m=load_1m,
            load_5m=load_5m,
            load_15m=load_15m,
            ram_total_bytes=ram_total,
            ram_available_bytes=ram_avail,
            ram_used_bytes=ram_used,
            ram_used_pct=ram_used_pct,
            swap_total_bytes=swap_total,
            swap_used_bytes=swap_used,
            disk_root_total_bytes=disk_total,
            disk_root_used_bytes=disk_used,
            disk_root_used_pct=disk_used_pct,
            net_rx_bytes_per_sec=net_rx_rate,
            net_tx_bytes_per_sec=net_tx_rate,
            uptime_seconds=uptime_seconds,
        )
