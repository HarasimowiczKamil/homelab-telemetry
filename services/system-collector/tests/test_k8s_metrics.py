from src.k8s_metrics import (
    aggregate_k8s_metrics,
    normalize_workload_name,
    parse_k8s_cpu,
    parse_k8s_memory,
)


def test_parse_k8s_cpu():
    assert parse_k8s_cpu("250m") == 0.25
    assert parse_k8s_cpu("500000000n") == 0.5
    assert parse_k8s_cpu("100000u") == 0.1
    assert parse_k8s_cpu("2") == 2.0


def test_parse_k8s_memory():
    assert parse_k8s_memory("1024Ki") == 1024 * 1024
    assert parse_k8s_memory("256Mi") == 256 * 1024**2
    assert parse_k8s_memory("1Gi") == 1024**3
    assert parse_k8s_memory("500") == 500.0


def test_normalize_workload_name():
    assert normalize_workload_name(
        "n8n-7d9f8b6c4-x9k2p",
        [{"kind": "ReplicaSet", "name": "n8n-7d9f8b6c4"}],
    ) == "n8n"
    assert normalize_workload_name(
        "n8n-postgresql-0",
        [{"kind": "StatefulSet", "name": "n8n-postgresql"}],
    ) == "n8n-postgresql"
    assert normalize_workload_name(
        "nginx-ingress-microk8s-controller-abcde",
        [{"kind": "DaemonSet", "name": "nginx-ingress-microk8s-controller"}],
    ) == "nginx-ingress-microk8s-controller"


def test_aggregate_k8s_metrics():
    pods = {
        "items": [
            {
                "metadata": {
                    "namespace": "n8n",
                    "name": "n8n-6b7c8d9e1-aaaaa",
                    "ownerReferences": [{"kind": "ReplicaSet", "name": "n8n-6b7c8d9e1"}],
                }
            },
            {
                "metadata": {
                    "namespace": "n8n",
                    "name": "n8n-6b7c8d9e1-bbbbb",
                    "ownerReferences": [{"kind": "ReplicaSet", "name": "n8n-6b7c8d9e1"}],
                }
            },
            {
                "metadata": {
                    "namespace": "telemetry",
                    "name": "timescaledb-7f8a9b1c2-zzzzz",
                    "ownerReferences": [{"kind": "ReplicaSet", "name": "timescaledb-7f8a9b1c2"}],
                }
            },
        ]
    }
    metrics = {
        "items": [
            {
                "metadata": {"namespace": "n8n", "name": "n8n-6b7c8d9e1-aaaaa"},
                "containers": [{"name": "n8n", "usage": {"cpu": "100m", "memory": "200Mi"}}],
            },
            {
                "metadata": {"namespace": "n8n", "name": "n8n-6b7c8d9e1-bbbbb"},
                "containers": [{"name": "n8n", "usage": {"cpu": "150m", "memory": "300Mi"}}],
            },
            {
                "metadata": {"namespace": "telemetry", "name": "timescaledb-7f8a9b1c2-zzzzz"},
                "containers": [{"name": "timescaledb", "usage": {"cpu": "50m", "memory": "512Mi"}}],
            },
        ]
    }

    snap = aggregate_k8s_metrics(pods, metrics)
    assert snap.namespaces["n8n"].cpu_cores == 0.25
    assert snap.namespaces["n8n"].ram_bytes == 500 * 1024**2
    assert snap.namespaces["n8n"].pod_count == 2

    assert snap.workloads[("n8n", "n8n")].cpu_cores == 0.25
    assert snap.workloads[("n8n", "n8n")].pod_count == 2
    assert snap.workloads[("telemetry", "timescaledb")].cpu_cores == 0.05
    assert snap.workloads[("telemetry", "timescaledb")].ram_bytes == 512 * 1024**2
