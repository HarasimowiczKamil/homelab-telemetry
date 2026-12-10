from pathlib import Path

from src.service_metrics import (
    ServiceMetricsCollector,
    ServiceRule,
    load_service_rules,
    parse_pid_rss_bytes,
    parse_pid_stat,
)


def _make_stat(pid: int, comm: str, utime: int, stime: int, starttime: int) -> str:
    # fields 3..22 after (comm)
    fields = ["S"] + ["0"] * 10 + [str(utime), str(stime)] + ["0"] * 6 + [str(starttime)]
    return f"{pid} ({comm}) " + " ".join(fields) + "\n"


def test_parse_pid_stat_with_parens_and_spaces():
    stat = _make_stat(42, "factorio (srv)", utime=150, stime=50, starttime=9999)
    comm, ticks, starttime = parse_pid_stat(stat)
    assert comm == "factorio (srv)"
    assert ticks == 200
    assert starttime == 9999


def test_parse_pid_rss_bytes():
    status = "Name:\tmariadbd\nVmSize:\t1000000 kB\nVmRSS:\t204800 kB\n"
    assert parse_pid_rss_bytes(status) == 204800 * 1024


def test_service_metrics_collector_grouping_and_cpu_delta(tmp_path: Path):
    proc = tmp_path / "proc"
    p1 = proc / "101"
    p2 = proc / "102"
    p1.mkdir(parents=True)
    p2.mkdir(parents=True)

    (p1 / "stat").write_text(_make_stat(101, "factorio", 1000, 200, 500), encoding="utf-8")
    (p1 / "status").write_text("VmRSS:\t500000 kB\n", encoding="utf-8")
    (p1 / "cmdline").write_bytes(b"/home/factorio/factorio-green/bin/x64/factorio\x00--start-server")
    (p1 / "cgroup").write_text("0::/system.slice/supervisor.service\n", encoding="utf-8")

    (p2 / "stat").write_text(_make_stat(102, "mariadbd", 500, 100, 600), encoding="utf-8")
    (p2 / "status").write_text("VmRSS:\t300000 kB\n", encoding="utf-8")
    (p2 / "cmdline").write_bytes(b"/usr/sbin/mariadbd")
    (p2 / "cgroup").write_text("0::/system.slice/mariadb.service\n", encoding="utf-8")

    rules = [
        ServiceRule(name="factorio-green", manager="supervisor", cmdline_contains=("factorio-green",)),
        ServiceRule(name="mariadb", manager="systemd", comm_in=("mariadbd",)),
        ServiceRule(name="teamspeak", manager="supervisor", comm_in=("ts3server",)),
    ]
    collector = ServiceMetricsCollector(rules=rules, proc_root=proc, clk_tck=100)
    collector.prime(now_monotonic=100.0)

    # Advance 10s: factorio +500 ticks -> 0.5 cores; mariadb +100 ticks -> 0.1 cores
    (p1 / "stat").write_text(_make_stat(101, "factorio", 1400, 300, 500), encoding="utf-8")
    (p2 / "stat").write_text(_make_stat(102, "mariadbd", 580, 120, 600), encoding="utf-8")

    snaps = {s.name: s for s in collector.collect(now_monotonic=110.0)}
    assert snaps["factorio-green"].cpu_cores == 0.5
    assert snaps["factorio-green"].ram_rss_bytes == 500000 * 1024
    assert snaps["factorio-green"].process_count == 1

    assert snaps["mariadb"].cpu_cores == 0.1
    assert snaps["mariadb"].ram_rss_bytes == 300000 * 1024
    assert snaps["mariadb"].process_count == 1

    assert snaps["teamspeak"].process_count == 0
    assert snaps["teamspeak"].cpu_cores == 0.0
    assert snaps["teamspeak"].ram_rss_bytes == 0


def test_load_default_services_yaml():
    cfg = Path(__file__).resolve().parents[1] / "config" / "services.yaml"
    rules = load_service_rules(cfg)
    names = {r.name for r in rules}
    assert {"factorio-green", "factorio-red", "factorio-blue", "teamspeak", "mariadb", "hermes", "microk8s"} <= names
