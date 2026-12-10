from __future__ import annotations

import json
import logging
import re
import ssl
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
RS_HASH_RE = re.compile(r"-[0-9a-f]{7,10}$|-[bcdfghjklmnpqrstvwxz2456789]{8,10}$")

MEMORY_MULTIPLIERS: dict[str, float] = {
    "Ki": 1024.0,
    "Mi": 1024.0**2,
    "Gi": 1024.0**3,
    "Ti": 1024.0**4,
    "Pi": 1024.0**5,
    "K": 1000.0,
    "M": 1000.0**2,
    "G": 1000.0**3,
    "T": 1000.0**4,
    "P": 1000.0**5,
}


@dataclass(frozen=True)
class K8sAggregate:
    cpu_cores: float
    ram_bytes: float
    pod_count: int


@dataclass(frozen=True)
class K8sSnapshot:
    namespaces: dict[str, K8sAggregate]
    workloads: dict[tuple[str, str], K8sAggregate]


def parse_k8s_cpu(raw: str) -> float:
    text = raw.strip()
    if not text:
        return 0.0
    if text.endswith("n"):
        return float(text[:-1]) / 1e9
    if text.endswith("u"):
        return float(text[:-1]) / 1e6
    if text.endswith("m"):
        return float(text[:-1]) / 1e3
    return float(text)


def parse_k8s_memory(raw: str) -> float:
    text = raw.strip()
    if not text:
        return 0.0
    for suffix, mult in MEMORY_MULTIPLIERS.items():
        if text.endswith(suffix):
            return float(text[: -len(suffix)]) * mult
    return float(text)


def normalize_workload_name(pod_name: str, owner_references: list[dict[str, Any]] | None) -> str:
    if owner_references:
        owner = owner_references[0]
        kind = str(owner.get("kind", ""))
        name = str(owner.get("name", pod_name))
        if kind == "ReplicaSet":
            name = RS_HASH_RE.sub("", name)
        return name.replace("/", "-")
    return pod_name.replace("/", "-")


def aggregate_k8s_metrics(
    pods_payload: dict[str, Any],
    metrics_payload: dict[str, Any],
) -> K8sSnapshot:
    pod_to_workload: dict[tuple[str, str], str] = {}
    for pod in pods_payload.get("items") or []:
        meta = pod.get("metadata") or {}
        ns = str(meta.get("namespace", "default")).replace("/", "-")
        name = str(meta.get("name", ""))
        if not name:
            continue
        workload = normalize_workload_name(name, meta.get("ownerReferences"))
        pod_to_workload[(ns, name)] = workload

    ns_cpu: dict[str, float] = {}
    ns_ram: dict[str, float] = {}
    ns_cnt: dict[str, int] = {}

    wl_cpu: dict[tuple[str, str], float] = {}
    wl_ram: dict[tuple[str, str], float] = {}
    wl_cnt: dict[tuple[str, str], int] = {}

    for item in metrics_payload.get("items") or []:
        meta = item.get("metadata") or {}
        ns = str(meta.get("namespace", "default")).replace("/", "-")
        pod_name = str(meta.get("name", ""))
        if not pod_name:
            continue

        workload = pod_to_workload.get((ns, pod_name), normalize_workload_name(pod_name, None))

        pod_cpu = 0.0
        pod_ram = 0.0
        for container in item.get("containers") or []:
            usage = container.get("usage") or {}
            pod_cpu += parse_k8s_cpu(str(usage.get("cpu", "0")))
            pod_ram += parse_k8s_memory(str(usage.get("memory", "0")))

        ns_cpu[ns] = ns_cpu.get(ns, 0.0) + pod_cpu
        ns_ram[ns] = ns_ram.get(ns, 0.0) + pod_ram
        ns_cnt[ns] = ns_cnt.get(ns, 0) + 1

        wl_key = (ns, workload)
        wl_cpu[wl_key] = wl_cpu.get(wl_key, 0.0) + pod_cpu
        wl_ram[wl_key] = wl_ram.get(wl_key, 0.0) + pod_ram
        wl_cnt[wl_key] = wl_cnt.get(wl_key, 0) + 1

    namespaces = {
        ns: K8sAggregate(
            cpu_cores=round(ns_cpu[ns], 4),
            ram_bytes=round(ns_ram[ns], 0),
            pod_count=ns_cnt[ns],
        )
        for ns in ns_cnt
    }
    workloads = {
        key: K8sAggregate(
            cpu_cores=round(wl_cpu[key], 4),
            ram_bytes=round(wl_ram[key], 0),
            pod_count=wl_cnt[key],
        )
        for key in wl_cnt
    }
    return K8sSnapshot(namespaces=namespaces, workloads=workloads)


class K8sMetricsCollector:
    def __init__(
        self,
        api_url: str = "https://kubernetes.default.svc",
        token_path: str | Path = DEFAULT_SA_DIR / "token",
        ca_path: str | Path = DEFAULT_SA_DIR / "ca.crt",
        timeout_seconds: float = 10.0,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.token_path = Path(token_path)
        self.ca_path = Path(ca_path)
        self.timeout_seconds = timeout_seconds

    def _get_json(self, path: str) -> dict[str, Any]:
        token = self.token_path.read_text(encoding="utf-8").strip()
        ssl_ctx = ssl.create_default_context(cafile=str(self.ca_path))
        req = urllib.request.Request(
            f"{self.api_url}{path}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, context=ssl_ctx, timeout=self.timeout_seconds) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def collect(self) -> K8sSnapshot:
        pods_payload = self._get_json("/api/v1/pods")
        metrics_payload = self._get_json("/apis/metrics.k8s.io/v1beta1/pods")
        return aggregate_k8s_metrics(pods_payload, metrics_payload)
