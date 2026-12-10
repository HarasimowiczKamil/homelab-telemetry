from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ServiceRule:
    name: str
    manager: str = "other"
    comm_in: tuple[str, ...] = ()
    cmdline_contains: tuple[str, ...] = ()
    cgroup_contains: tuple[str, ...] = ()
    exclude_cmdline_contains: tuple[str, ...] = ()

    def matches(self, comm: str, cmdline: str, cgroup: str) -> bool:
        if self.exclude_cmdline_contains and any(ex in cmdline for ex in self.exclude_cmdline_contains):
            return False
        if self.comm_in and comm in self.comm_in:
            return True
        if self.cmdline_contains and any(sub in cmdline for sub in self.cmdline_contains):
            return True
        if self.cgroup_contains and any(sub in cgroup for sub in self.cgroup_contains):
            return True
        return False


@dataclass(frozen=True)
class ProcessSample:
    pid: int
    starttime: int
    comm: str
    cmdline: str
    cgroup: str
    cpu_ticks: int
    rss_bytes: int


@dataclass(frozen=True)
class ServiceSnapshot:
    name: str
    manager: str
    cpu_cores: float
    ram_rss_bytes: int
    process_count: int


def load_service_rules(path: str | Path) -> list[ServiceRule]:
    file_path = Path(path)
    if not file_path.exists():
        logger.warning("Services config %s not found; no host services will be tracked.", file_path)
        return []
    raw: dict[str, Any] = yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}
    entries = raw.get("services") or []
    rules: list[ServiceRule] = []
    for entry in entries:
        rules.append(
            ServiceRule(
                name=str(entry["name"]).replace("/", "-"),
                manager=str(entry.get("manager", "other")),
                comm_in=tuple(str(v) for v in (entry.get("comm_in") or [])),
                cmdline_contains=tuple(str(v) for v in (entry.get("cmdline_contains") or [])),
                cgroup_contains=tuple(str(v) for v in (entry.get("cgroup_contains") or [])),
                exclude_cmdline_contains=tuple(str(v) for v in (entry.get("exclude_cmdline_contains") or [])),
            )
        )
    return rules


def parse_pid_stat(text: str) -> tuple[str, int, int]:
    """Return (comm, utime+stime ticks, starttime) from /proc/<pid>/stat."""
    lparen = text.find("(")
    rparen = text.rfind(")")
    if lparen == -1 or rparen == -1 or rparen <= lparen:
        raise ValueError(f"Malformed /proc/<pid>/stat: {text!r}")
    comm = text[lparen + 1 : rparen]
    fields = text[rparen + 2 :].split()
    # After ')': field[0] = state (proc field 3)
    # utime = field 14 -> index 11; stime = field 15 -> index 12; starttime = field 22 -> index 19
    if len(fields) < 20:
        raise ValueError(f"Too few fields in /proc/<pid>/stat: {len(fields)}")
    utime = int(fields[11])
    stime = int(fields[12])
    starttime = int(fields[19])
    return comm, utime + stime, starttime


def parse_pid_rss_bytes(status_text: str) -> int:
    for line in status_text.splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2:
                return int(parts[1]) * 1024
    return 0


class ServiceMetricsCollector:
    def __init__(
        self,
        rules: list[ServiceRule],
        proc_root: str | Path = "/host/proc",
        clk_tck: int | None = None,
    ) -> None:
        self.rules = rules
        self.proc_root = Path(proc_root)
        self.clk_tck = clk_tck or int(os.sysconf("SC_CLK_TCK"))
        self._prev_ticks: dict[tuple[int, int], int] = {}
        self._prev_monotonic: float | None = None

    def _scan_processes(self) -> list[ProcessSample]:
        samples: list[ProcessSample] = []
        try:
            entries = list(self.proc_root.iterdir())
        except OSError as exc:
            logger.error("Cannot list %s: %s", self.proc_root, exc)
            return samples

        for entry in entries:
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
                comm, cpu_ticks, starttime = parse_pid_stat(stat_text)
                status_text = (entry / "status").read_text(encoding="utf-8", errors="replace")
                rss_bytes = parse_pid_rss_bytes(status_text)
                raw_cmd = (entry / "cmdline").read_bytes()
                cmdline = raw_cmd.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
                try:
                    cgroup = (entry / "cgroup").read_text(encoding="utf-8", errors="replace")
                except OSError:
                    cgroup = ""
            except (FileNotFoundError, ProcessLookupError, PermissionError, OSError, ValueError):
                continue

            samples.append(
                ProcessSample(
                    pid=pid,
                    starttime=starttime,
                    comm=comm,
                    cmdline=cmdline,
                    cgroup=cgroup,
                    cpu_ticks=cpu_ticks,
                    rss_bytes=rss_bytes,
                )
            )
        return samples

    def prime(self, now_monotonic: float | None = None) -> None:
        mono = time.monotonic() if now_monotonic is None else now_monotonic
        procs = self._scan_processes()
        self._prev_ticks = {(p.pid, p.starttime): p.cpu_ticks for p in procs}
        self._prev_monotonic = mono

    def collect(self, now_monotonic: float | None = None) -> list[ServiceSnapshot]:
        mono = time.monotonic() if now_monotonic is None else now_monotonic
        procs = self._scan_processes()
        curr_ticks = {(p.pid, p.starttime): p.cpu_ticks for p in procs}

        dt = (mono - self._prev_monotonic) if self._prev_monotonic is not None else 0.0

        grouped_cpu: dict[str, float] = {r.name: 0.0 for r in self.rules}
        grouped_ram: dict[str, int] = {r.name: 0 for r in self.rules}
        grouped_cnt: dict[str, int] = {r.name: 0 for r in self.rules}

        for proc in procs:
            matched_rule: ServiceRule | None = None
            for rule in self.rules:
                if rule.matches(proc.comm, proc.cmdline, proc.cgroup):
                    matched_rule = rule
                    break
            if matched_rule is None:
                continue

            grouped_ram[matched_rule.name] += proc.rss_bytes
            grouped_cnt[matched_rule.name] += 1

            key = (proc.pid, proc.starttime)
            if dt > 0 and key in self._prev_ticks:
                delta_ticks = max(0, proc.cpu_ticks - self._prev_ticks[key])
                grouped_cpu[matched_rule.name] += delta_ticks / (self.clk_tck * dt)

        self._prev_ticks = curr_ticks
        self._prev_monotonic = mono

        return [
            ServiceSnapshot(
                name=rule.name,
                manager=rule.manager,
                cpu_cores=round(grouped_cpu[rule.name], 4),
                ram_rss_bytes=grouped_ram[rule.name],
                process_count=grouped_cnt[rule.name],
            )
            for rule in self.rules
        ]
