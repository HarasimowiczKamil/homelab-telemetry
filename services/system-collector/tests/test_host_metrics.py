from pathlib import Path

from src.host_metrics import (
    HostMetricsCollector,
    compute_cpu_percentages,
    parse_proc_loadavg,
    parse_proc_meminfo,
    parse_proc_net_dev,
    parse_proc_stat,
    parse_proc_uptime,
)


def test_parse_proc_stat_and_delta():
    s1 = parse_proc_stat("cpu  1000 0 500 8000 500 0 0 0 0 0\ncpu0 500 0 250 4000 250 0 0 0 0 0\n")
    s2 = parse_proc_stat("cpu  1200 0 600 8600 600 0 0 0 0 0\ncpu0 600 0 300 4300 300 0 0 0 0 0\n")
    # total delta = 200+100+600+100 = 1000; busy = 300 -> 30%, iowait = 100 -> 10%
    usage, iowait = compute_cpu_percentages(s1, s2)
    assert usage == 30.0
    assert iowait == 10.0


def test_parse_proc_meminfo():
    text = """MemTotal:       16384000 kB
MemFree:         2000000 kB
MemAvailable:    8192000 kB
SwapTotal:       4096000 kB
SwapFree:        3096000 kB
"""
    info = parse_proc_meminfo(text)
    assert info["MemTotal"] == 16384000 * 1024
    assert info["MemAvailable"] == 8192000 * 1024
    assert info["SwapTotal"] == 4096000 * 1024


def test_parse_proc_net_dev_ignores_virtual_interfaces():
    text = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 9999999   100    0    0    0     0          0         0  9999999   100    0    0    0     0       0          0
  eth0: 1000000    50    0    0    0     0          0         0  2000000    60    0    0    0     0       0          0
veth1a: 5555555    10    0    0    0     0          0         0  5555555    10    0    0    0     0       0          0
  cni0: 4444444    10    0    0    0     0          0         0  4444444    10    0    0    0     0       0          0
"""
    rx, tx = parse_proc_net_dev(text)
    assert rx == 1000000
    assert tx == 2000000


def test_host_metrics_collector_end_to_end(tmp_path: Path):
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "stat").write_text("cpu  100 0 100 700 100 0 0 0\n", encoding="utf-8")
    (proc / "meminfo").write_text(
        "MemTotal: 10000 kB\nMemAvailable: 2500 kB\nSwapTotal: 2000 kB\nSwapFree: 1500 kB\n",
        encoding="utf-8",
    )
    (proc / "loadavg").write_text("0.50 0.75 1.00 1/200 1234\n", encoding="utf-8")
    (proc / "uptime").write_text("3600.50 7200.00\n", encoding="utf-8")
    (proc / "net" / "dev").write_text(
        "Inter-|\n face |bytes\n eth0: 1000 0 0 0 0 0 0 0 2000 0 0 0 0 0 0 0\n",
        encoding="utf-8",
    )

    collector = HostMetricsCollector(proc_root=proc, rootfs_path=tmp_path)
    first = collector.collect(now_monotonic=100.0)
    assert first.cpu_usage_pct is None
    assert first.ram_used_pct == 75.0
    assert first.load_1m == 0.5
    assert first.uptime_seconds == 3600.5

    (proc / "stat").write_text("cpu  300 0 200 1100 200 0 0 0\n", encoding="utf-8")
    (proc / "net" / "dev").write_text(
        "Inter-|\n face |bytes\n eth0: 2000 0 0 0 0 0 0 0 5000 0 0 0 0 0 0 0\n",
        encoding="utf-8",
    )
    second = collector.collect(now_monotonic=110.0)
    assert second.cpu_usage_pct == 37.5
    assert second.cpu_iowait_pct == 12.5
    assert second.net_rx_bytes_per_sec == 100.0
    assert second.net_tx_bytes_per_sec == 300.0


def test_parse_loadavg_and_uptime():
    assert parse_proc_loadavg("1.25 2.50 3.75 2/300 999") == (1.25, 2.5, 3.75)
    assert parse_proc_uptime("12345.67 89012.34") == 12345.67
